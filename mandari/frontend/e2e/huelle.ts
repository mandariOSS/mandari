/**
 * Zusätzliche Hülle um die Schlüsselsicherung (Issue #1940, ADR „Ende-zu-Ende-Verschlüsselung“, Nachtrag vom
 * 14.12.2026).
 *
 * Die Bibliothek packt jede Megolm-Sitzung mit dem öffentlichen Sicherungsschlüssel ein (Curve25519). Die Sicherung
 * liegt dauerhaft auf dem Server; wer sie heute kopiert, könnte sie mit einem künftigen Quantenrechner öffnen. Deshalb
 * legt der Browser eine zweite, symmetrische Hülle um jedes Paket: AES-256-GCM, zufälliger 96-Bit-IV je Paket, Raum und
 * Sitzung als Zusatzdaten. Den Schlüssel leitet HKDF-SHA-256 aus der Wiederherstellungs-Passphrase ab (160 Bit Zufall),
 * mit eigenem Zweck in `info` und gebunden an Organisation und Identität. Er ist damit ein anderer als der des Tresors.
 * Das Paket der Bibliothek bleibt unverändert in der Hülle.
 *
 * Keine eigene Kryptografie: Ableitung und AEAD sind genormte Bausteine des Browsers, zusammengesetzt wie beim Tresor.
 */

import { ausBase64, zuBase64 } from './tresor'

/** Verfahren einer Sicherung, die nur eingehüllte Sitzungen enthält (so nennt es der Schlüsseldienst) */
export const VERFAHREN = 'de.mandari.megolm_backup.v1.a256gcm.curve25519-aes-sha2'
/** Kennzeichen der Hülle am Paket */
export const HUELLE = 'A256GCM'
export const FORMAT = 1

/** Eingehülltes Paket, wie es im Feld `session_data` der Sicherung steht */
export interface Huelle {
  huelle: string
  v: number
  iv: string
  ciphertext: string
}

/** Wozu ein Paket gehört: bindet die Hülle an Organisation, Identität, Raum und Sitzung. */
export interface HuellOrt {
  organisation: string
  kennung: string
  raum: string
  sitzung: string
}

function bytes(text: string): Uint8Array<ArrayBuffer> {
  const kodiert = new TextEncoder().encode(text)
  const kopie = new Uint8Array(new ArrayBuffer(kodiert.length))
  kopie.set(kodiert)
  return kopie
}

export function istEingehuellt(daten: unknown): daten is Huelle {
  if (!daten || typeof daten !== 'object') return false
  const paket = daten as Record<string, unknown>
  return (
    paket.huelle === HUELLE &&
    paket.v === FORMAT &&
    typeof paket.iv === 'string' &&
    typeof paket.ciphertext === 'string'
  )
}

/**
 * Schlüssel der Hülle aus der Passphrase: 32 Byte als Base64, damit das Gerät ihn sich merken kann (neben dem
 * Zufallswert für den Speicher der Bibliothek). Ohne Salz: Die Passphrase ist selbst Zufall, `info` trennt Zweck,
 * Organisation und Identität.
 */
export async function huellschluessel(passphrase: string, organisation: string, kennung: string): Promise<string> {
  const roh = await crypto.subtle.importKey('raw', bytes(passphrase), 'HKDF', false, ['deriveBits'])
  const bits = await crypto.subtle.deriveBits(
    {
      name: 'HKDF',
      hash: 'SHA-256',
      salt: new Uint8Array(new ArrayBuffer(0)),
      info: bytes(`mandari-e2e-sicherung-huelle|v${FORMAT}|${organisation}|${kennung}`),
    },
    roh,
    256,
  )
  return zuBase64(bits)
}

function zusatzdaten(ort: HuellOrt): Uint8Array<ArrayBuffer> {
  return bytes(`mandari-e2e-sicherung|v${FORMAT}|${ort.organisation}|${ort.kennung}|${ort.raum}|${ort.sitzung}`)
}

function aes(schluessel: string): Promise<CryptoKey> {
  return crypto.subtle.importKey('raw', ausBase64(schluessel), { name: 'AES-GCM' }, false, ['encrypt', 'decrypt'])
}

/** Paket der Bibliothek (`session_data`) einhüllen. */
export async function einhuellen(paket: unknown, schluessel: string, ort: HuellOrt): Promise<Huelle> {
  const iv = crypto.getRandomValues(new Uint8Array(new ArrayBuffer(12)))
  const chiffrat = await crypto.subtle.encrypt(
    { name: 'AES-GCM', iv, additionalData: zusatzdaten(ort) },
    await aes(schluessel),
    bytes(JSON.stringify(paket)),
  )
  return { huelle: HUELLE, v: FORMAT, iv: zuBase64(iv), ciphertext: zuBase64(chiffrat) }
}

/** Hülle öffnen; falscher Schlüssel, andere Sitzung oder verändertes Chiffrat ergeben einen Fehler. */
export async function auspacken(huelle: Huelle, schluessel: string, ort: HuellOrt): Promise<unknown> {
  if (!istEingehuellt(huelle)) throw new Error('Unbekanntes Format der Hülle.')
  const klar = await crypto.subtle.decrypt(
    { name: 'AES-GCM', iv: ausBase64(huelle.iv), additionalData: zusatzdaten(ort) },
    await aes(schluessel),
    ausBase64(huelle.ciphertext),
  )
  return JSON.parse(new TextDecoder().decode(klar))
}
