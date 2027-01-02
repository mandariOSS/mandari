/**
 * Tresor der Ende-zu-Ende-Verschlüsselung (Issue #1697, ADR „Ende-zu-Ende-Verschlüsselung“, Abschnitt
 * „Schlüsselsicherung und Wiederherstellung“).
 *
 * Inhalt ist das `SecretsBundle` der Bibliothek (private Cross-Signing-Schlüssel und Sicherungsschlüssel), als JSON.
 * Verschlüsselt mit AES-256-GCM aus WebCrypto, zufälliger 96-Bit-IV bei jedem Schreiben, Organisation, Mitgliedschaft,
 * Zweck und Formatversion als Zusatzdaten. Den Schlüssel leitet HKDF-SHA-256 (16 Byte Salz) aus der
 * Wiederherstellungs-Passphrase ab. Die Passphrase erzeugt der Browser: 32 Zeichen aus 32 (160 Bit Zufall). Bei so
 * viel Zufall bringt eine langsame Ableitung keinen Schutz, deshalb HKDF; eine selbst gewählte Passphrase gibt es nicht.
 *
 * Keine eigene Kryptografie: Ableitung und AEAD sind genormte Bausteine des Browsers, hier nur zusammengesetzt.
 */

/** 32 Zeichen ohne leicht Verwechselbares (kein I, O, 0, 1): 5 Bit je Zeichen */
export const ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
const ZEICHEN = 32
export const FORMAT = 1
export const KDF = 'HKDF-SHA-256'

/** Passphrase mit 160 Bit Zufall erzeugen (32 Zeichen aus 32). */
export function passphraseErzeugen(): string {
  const zufall = crypto.getRandomValues(new Uint8Array(ZEICHEN))
  // 256 ist ein Vielfaches von 32: jedes Zeichen ist gleich wahrscheinlich
  return Array.from(zufall, (b) => ALPHABET[b % ALPHABET.length]).join('')
}

/** In Gruppen zu vier für die Anzeige: ABCD EFGH … */
export function passphraseAnzeigen(passphrase: string): string {
  return (passphrase.match(/.{1,4}/g) || []).join(' ')
}

/** Eingabe vereinheitlichen: Groß, ohne Leerraum und Bindestriche; ungültig ergibt ``null``. */
export function passphraseLesen(eingabe: string): string | null {
  const sauber = eingabe.toUpperCase().replace(/[\s-]/g, '')
  if (sauber.length !== ZEICHEN || [...sauber].some((z) => !ALPHABET.includes(z))) return null
  return sauber
}

export interface TresorDaten {
  v: number
  kdf: string
  salt: string
  iv: string
  ciphertext: string
}

export function zuBase64(daten: ArrayBuffer | Uint8Array): string {
  const bytes = daten instanceof Uint8Array ? daten : new Uint8Array(daten)
  let text = ''
  for (const b of bytes) text += String.fromCharCode(b)
  return btoa(text)
}

export function ausBase64(text: string): Uint8Array<ArrayBuffer> {
  const roh = atob(text)
  const bytes = new Uint8Array(new ArrayBuffer(roh.length))
  for (let i = 0; i < roh.length; i++) bytes[i] = roh.charCodeAt(i)
  return bytes
}

/** Zusatzdaten: binden den Tresor an Organisation, Mitgliedschaft (Kennung), Zweck und Formatversion. */
export function zusatzdaten(organisation: string, kennung: string): Uint8Array<ArrayBuffer> {
  const text = `mandari-e2e-tresor|v${FORMAT}|${organisation}|${kennung}`
  const kodiert = new TextEncoder().encode(text)
  const bytes = new Uint8Array(new ArrayBuffer(kodiert.length))
  bytes.set(kodiert)
  return bytes
}

async function schluessel(passphrase: string, salz: Uint8Array<ArrayBuffer>, info: Uint8Array<ArrayBuffer>) {
  const roh = await crypto.subtle.importKey('raw', new TextEncoder().encode(passphrase), 'HKDF', false, ['deriveKey'])
  return crypto.subtle.deriveKey(
    { name: 'HKDF', hash: 'SHA-256', salt: salz, info },
    roh,
    { name: 'AES-GCM', length: 256 },
    false,
    ['encrypt', 'decrypt'],
  )
}

/** Inhalt mit der Passphrase verschlüsseln. */
export async function verschliessen(
  inhalt: string,
  passphrase: string,
  organisation: string,
  kennung: string,
): Promise<TresorDaten> {
  const salz = crypto.getRandomValues(new Uint8Array(new ArrayBuffer(16)))
  const iv = crypto.getRandomValues(new Uint8Array(new ArrayBuffer(12)))
  const aad = zusatzdaten(organisation, kennung)
  const key = await schluessel(passphrase, salz, aad)
  const chiffrat = await crypto.subtle.encrypt(
    { name: 'AES-GCM', iv, additionalData: aad },
    key,
    new TextEncoder().encode(inhalt),
  )
  return { v: FORMAT, kdf: KDF, salt: zuBase64(salz), iv: zuBase64(iv), ciphertext: zuBase64(chiffrat) }
}

/** Tresor mit der Passphrase öffnen; falsche Passphrase oder fremder Tresor ergibt einen Fehler. */
export async function oeffnen(
  tresor: TresorDaten,
  passphrase: string,
  organisation: string,
  kennung: string,
): Promise<string> {
  if (tresor.v !== FORMAT || tresor.kdf !== KDF) throw new Error('Unbekanntes Format des Tresors.')
  const aad = zusatzdaten(organisation, kennung)
  const key = await schluessel(passphrase, ausBase64(tresor.salt), aad)
  const klar = await crypto.subtle.decrypt(
    { name: 'AES-GCM', iv: ausBase64(tresor.iv), additionalData: aad },
    key,
    ausBase64(tresor.ciphertext),
  )
  return new TextDecoder().decode(klar)
}
