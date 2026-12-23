/**
 * Ende-zu-Ende-Verschlüsselung im Browser (Issue #1697, ADR „Ende-zu-Ende-Verschlüsselung in Organisationen“).
 *
 * Kapselt `@matrix-org/matrix-sdk-crypto-wasm` (Olm/Megolm, vodozemac) hinter wenigen Funktionen: einrichten,
 * wiederherstellen, verschlüsseln, entschlüsseln, Geräte und Bestätigung. Die Bibliothek erzeugt Anfragen im Format
 * der Matrix-Schnittstelle; `sende` übersetzt sie in Befehle bzw. Abfragen des Schlüsseldienstes von mandari
 * (`schnittstelle.ts`). Private Schlüssel verlassen das Gerät nur im Tresor, verschlüsselt mit der
 * Wiederherstellungs-Passphrase (`tresor.ts`). Gesicherte Sitzungen bekommen zusätzlich eine symmetrische Hülle
 * (`huelle.ts`, Issue #1940).
 *
 * Das WebAssembly (1,8 MB gepackt) lädt erst der erste Aufruf; Seiten ohne verschlüsselte Inhalte laden es nie.
 */

import type * as Krypto from '@matrix-org/matrix-sdk-crypto-wasm'
import { auspacken, einhuellen, huellschluessel, istEingehuellt, VERFAHREN as SICHERUNG_HUELLE } from './huelle'
import {
  aufbauLesen,
  aufbauLoeschen,
  aufbauSchreiben,
  type LokaleDaten,
  lokalLesen,
  lokalLoeschen,
  lokalSchreiben,
  speicherLoeschen,
  speicherName,
} from './lokal'
import { abfrage, befehl, E2EAnfrageFehler } from './schnittstelle'
import { oeffnen, passphraseErzeugen, type TresorDaten, verschliessen } from './tresor'

/** Art des verschlüsselten Kommentars im Klartext (bindet ihn zusammen mit Aufgabe und Kennung an seine Stelle) */
export const KOMMENTAR_ART = 'de.mandari.kommentar'
/** Höchstlänge eines Kommentars (wie `work.task.comment`) */
export const MAX_TEXT = 10000
/** Höchstlänge der Bezeichnung einer Stelle im Klartext (TOP bzw. Vorlage) */
export const MAX_TITEL = 300
/**
 * Arten, deren Beiträge das Umhängen nach einer Neuveröffentlichung im RIS an einen Nachfolger setzen darf (Beiträge
 * am TOP, Kommentare an der Vorlage). Aufgaben und Dokumente ziehen nie um.
 */
const UMHAENGBAR: ReadonlySet<string> = new Set(['notiz', 'vorgang'])
/** Umstellen einer Sicherung ohne Hülle: so viele Sitzungen je Aufruf, und höchstens etwa so viele Zeichen */
const HUELLE_PAKET = 200
const HUELLE_ZEICHEN = 1_000_000

/** Gesicherte Sitzungen, wie Bibliothek und Schlüsseldienst sie austauschen */
type Raeume = Record<string, { sessions?: Record<string, { session_data?: unknown; [feld: string]: unknown }> }>
/** Sitzungswechsel nach 100 Nachrichten oder einer Woche (in Mikrosekunden) */
const WECHSEL_NACHRICHTEN = 100n
const WECHSEL_ZEIT = 7n * 24n * 3600n * 1000000n

let bibliothek: Promise<typeof Krypto> | null = null

/** Bibliothek laden und das WebAssembly übersetzen (einmal je Seite). */
export function krypto(): Promise<typeof Krypto> {
  if (!bibliothek) {
    bibliothek = import('@matrix-org/matrix-sdk-crypto-wasm').then(async (modul) => {
      await modul.initAsync()
      return modul
    })
  }
  return bibliothek
}

export interface Status {
  /** Frühere Sicherung nach einem Neueinrichten: gilt bis (ISO-Zeit), sonst null */
  vorherige?: string | null
  aktiv: boolean
  organisation: string
  kennung: string
  raum: string
  geraete: { device_id: string; bezeichnung: string; angelegt_am: string; zuletzt_am: string }[]
  /** Es gibt schon eine Identität; ohne Tresor wurde die Einrichtung nicht abgeschlossen (Issue #1943) */
  identitaet?: boolean
  tresor: boolean
  /** Identität oder Sicherung sind jünger als der Tresor: Ein Neueinrichten brach vor dem Tresor ab (Issue #1943) */
  tresor_veraltet?: boolean
  sicherung: string | null
  /** Die Sicherung nimmt nur noch eingehüllte Sitzungen an (`huelle.ts`) */
  sicherung_huelle?: boolean
  /** In der Sicherung liegen noch Sitzungen ohne Hülle */
  sicherung_ungehuellt?: boolean
}

export interface Mitglied {
  kennung: string
  name: string
  eingerichtet: boolean
}

/**
 * Stelle eines Kommentars: Art des Inhalts und Kennung des Objekts, an dem er steht; `bezug` die genaue Stelle darin
 * (`bezugFuer` in `kommentare.ts`, etwa Antwort auf, Marke, markierter Text). Alles wird mitverschlüsselt.
 */
export interface Ort {
  art: 'aufgabe' | 'dokument' | 'vorgang' | 'notiz'
  ort: string
  bezug?: Record<string, string>
  /** Nur beim Verschlüsseln: Bezeichnung der Stelle, wie die Oberfläche sie zeigt (etwa „TOP 3: Haushalt“) */
  titel?: string
  /**
   * Nur beim Entschlüsseln (`notiz`, `vorgang`): Stelle, an der der Beitrag laut Server verschlüsselt wurde, bevor das
   * Umhängen nach einer Neuveröffentlichung im RIS ihn an `ort` setzte. Gilt nur, wenn der Klartext genau diese Stelle
   * und ihre Bezeichnung nennt; das Ergebnis trägt dann `herkunft`, und die Oberfläche zeigt sie an (ADR-Nachtrag vom
   * 05.12.2026).
   */
  frueher?: string
}

/** Gleiche genaue Stelle: dieselben Angaben, keine fehlt, keine kommt dazu. */
function gleicherBezug(gelesen: unknown, erwartet: Record<string, string> = {}): boolean {
  const angaben = gelesen && typeof gelesen === 'object' ? (gelesen as Record<string, unknown>) : {}
  const schluessel = new Set([...Object.keys(angaben), ...Object.keys(erwartet)])
  for (const name of schluessel) if (angaben[name] !== erwartet[name]) return false
  return true
}

export interface Entschluesselt {
  text: string
  absender: string
  /** Farbe des Schutzstatus der Bibliothek: 0 = rot, 1 = grau, 2 = ohne Befund */
  farbe: number
  /** Code des Schutzstatus (`ShieldStateCode`), etwa 0 = Echtheit nicht gesichert (aus der Sicherung) */
  code: number | undefined
  /**
   * Nach einer Neuveröffentlichung im RIS umgehängt: Stelle beim Verschlüsseln und ihre Bezeichnung, beides aus dem
   * Klartext. Fehlt, wenn der Beitrag an der erwarteten Stelle steht.
   */
  herkunft?: { ort: string; titel: string }
}

/** Fehler mit einem Satz für die Oberfläche */
export class E2EHinweis extends Error {
  art: string
  /** Bei `neue-mitleser`: wer seit dem letzten Senden von diesem Gerät neu mitlesen kann */
  mitglieder: Mitglied[]

  constructor(art: string, meldung: string, mitglieder: Mitglied[] = []) {
    super(meldung)
    this.art = art
    this.mitglieder = mitglieder
  }
}

function zufallsGeraet(): string {
  const zeichen = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
  return Array.from(crypto.getRandomValues(new Uint8Array(10)), (b) => zeichen[b % 26]).join('')
}

function zufallsSpeicherwort(): string {
  return btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(32))))
}

function bezeichnung(): string {
  const ua = navigator.userAgent
  const browser = /Firefox\//.test(ua)
    ? 'Firefox'
    : /Edg\//.test(ua)
      ? 'Edge'
      : /Chrome\//.test(ua)
        ? 'Chrome'
        : /Safari\//.test(ua)
          ? 'Safari'
          : 'Browser'
  const system = /Windows/.test(ua)
    ? 'Windows'
    : /Android/.test(ua)
      ? 'Android'
      : /iPhone|iPad/.test(ua)
        ? 'iOS'
        : /Mac OS X/.test(ua)
          ? 'macOS'
          : /Linux/.test(ua)
            ? 'Linux'
            : ''
  return system ? `${browser} unter ${system}` : browser
}

/** Sicherheitsnummer aus dem Hauptschlüssel einer Identität (JSON der Bibliothek): Gruppen zu vier Zeichen. */
export function sicherheitsnummer(hauptschluesselJson: string): string {
  try {
    const schluessel = JSON.parse(hauptschluesselJson) as { keys?: Record<string, string> }
    const wert = Object.values(schluessel.keys || {})[0] || ''
    return (wert.match(/.{1,4}/g) || []).join(' ')
  } catch {
    return ''
  }
}

const maschinen = new Map<string, Promise<E2EMaschine | null>>()

/**
 * Eigenes Gerät auf dem Server entfernen. Kennt der Server es nicht (404) oder ist die Kennung gar keine (422), gilt
 * es als entfernt. Jeder andere Fehler heißt, dass es vielleicht noch dort steht: keine Antwort, Dienst gestört oder
 * abgelehnt, bevor der Befehl lief (abgelaufene Sitzung, CSRF-Prüfung).
 */
async function geraetEntfernen(org: string, geraet: string): Promise<void> {
  try {
    await befehl(org, 'work.e2e_device.delete', { device_id: geraet })
  } catch (fehler) {
    if (fehler instanceof E2EAnfrageFehler && (fehler.status === 404 || fehler.status === 422)) return
    throw fehler
  }
}

/** So oft fragt der Browser nach einem Speichern ohne Antwort nach, mit wachsender Pause (1, 2 und 4 Sekunden) */
const NACHFRAGEN = 4
const NACHFRAGE_PAUSE_MS = 1000

/**
 * Liegt genau dieser Tresor auf dem Server? `null`, wenn es sich nicht klären lässt. Für den Fall, dass die Antwort
 * auf das Speichern verloren ging: Dann fehlt oft auch für die Nachfrage die Verbindung, deshalb mehrere Versuche.
 */
async function tresorGespeichert(org: string, tresor: TresorDaten, versuche = 1): Promise<boolean | null> {
  for (let versuch = 0; versuch < versuche; versuch++) {
    if (versuch > 0) await new Promise((weiter) => setTimeout(weiter, NACHFRAGE_PAUSE_MS * 2 ** (versuch - 1)))
    try {
      const gespeichert = await abfrage<{ vault: TresorDaten }>(org, 'tresor/')
      return !!gespeichert && gespeichert.vault.ciphertext === tresor.ciphertext && gespeichert.vault.iv === tresor.iv
    } catch {
      // Keine Antwort oder abgelehnt (Sitzung abgelaufen): geklärt ist damit nichts
    }
  }
  return null
}

/**
 * Einrichten und Wiederherstellen laufen je Browser nur in einem Tab (Web Locks, wo vorhanden): Ein zweiter räumte
 * sonst das Gerät weg, das der erste gerade aufbaut.
 */
function alsEinziger<T>(kennung: string, ablauf: () => Promise<T>): Promise<T> {
  const sperren = navigator.locks
  if (!sperren) return ablauf()
  return sperren.request(`mandari-e2e-aufbau-${kennung}`, { ifAvailable: true }, (sperre) => {
    if (!sperre) {
      throw new E2EHinweis(
        'anderer-tab',
        'In einem anderen Tab läuft gerade eine Einrichtung. Schließen Sie sie dort ab, oder schließen Sie den anderen Tab.',
      )
    }
    return ablauf()
  }) as Promise<T>
}

/**
 * Einrichtung, bei der nur noch offen ist, ob der Tresor auf dem Server liegt (keine Antwort auf das Speichern). Sie
 * lebt nur in diesem Tab: Die Passphrase steht nirgends sonst.
 */
interface OffenerAbschluss {
  maschine: E2EMaschine
  passphrase: string
  tresor: TresorDaten
  version: string
}

const offeneAbschluesse = new Map<string, OffenerAbschluss>()

export class E2EMaschine {
  readonly org: string
  readonly status: Status
  readonly k: typeof Krypto
  readonly m: Krypto.OlmMachine
  readonly lokal: LokaleDaten
  /** Noch in Einrichtung oder Wiederherstellung: Der Eintrag des eingerichteten Geräts gehört ihm noch nicht */
  private imAufbau = false
  private kette: Promise<unknown> = Promise.resolve()

  private constructor(org: string, status: Status, k: typeof Krypto, m: Krypto.OlmMachine, lokal: LokaleDaten) {
    this.org = org
    this.status = status
    this.k = k
    this.m = m
    this.lokal = lokal
  }

  get geraet(): string {
    return this.lokal.geraet
  }

  get raum(): Krypto.RoomId {
    return new this.k.RoomId(this.status.raum)
  }

  get ich(): Krypto.UserId {
    return new this.k.UserId(this.status.kennung)
  }

  /** Dieses Gerät kennt den Schlüssel der zusätzlichen Hülle um die Schlüsselsicherung. */
  get abgesichert(): boolean {
    return !!this.huelleLokal()
  }

  /**
   * Dieses Gerät sichert neue Schlüssel gerade nicht: Die Sicherung nimmt nur noch eingehüllte Sitzungen an (ein
   * anderes Gerät hat sie umgestellt), und den Schlüssel der Hülle kennt es erst nach Eingabe der Passphrase.
   */
  get sichertNicht(): boolean {
    return !!this.status.sicherung_huelle && !this.huelleLokal()
  }

  /** Schlüssel der Hülle; ein anderer Tab dieses Geräts kann ihn seit dem Laden der Seite abgelegt haben. */
  private huelleLokal(): string | undefined {
    if (!this.lokal.huelle) {
      const frisch = lokalLesen(this.status.kennung)
      if (frisch?.huelle && frisch.geraet === this.lokal.geraet) this.lokal.huelle = frisch.huelle
    }
    return this.lokal.huelle
  }

  /**
   * Die Maschine dieses Geräts für die Organisation, oder `null`, wenn das Gerät nicht eingerichtet ist (oder auf dem
   * Server entfernt wurde). Einmal je Seite.
   */
  static fuer(org: string, neu = false): Promise<E2EMaschine | null> {
    if (neu) {
      // Die vorige Maschine schließen, sobald ihre Abläufe fertig sind: Sonst holt sie weiter Nachrichten ab und hält
      // die Verbindung zum Speicher der Bibliothek offen
      const vorige = maschinen.get(org)
      maschinen.delete(org)
      if (vorige) void vorige.then((m) => m?.schliessen()).catch(() => undefined)
    }
    let maschine = maschinen.get(org)
    if (!maschine) {
      maschine = E2EMaschine.oeffnen(org)
      maschinen.set(org, maschine)
      // Ein Fehlschlag bleibt nicht hängen: Der nächste Aufruf versucht es neu
      maschine.catch(() => maschinen.delete(org))
    }
    return maschine
  }

  static async status(org: string): Promise<Status> {
    const status = await abfrage<Status>(org, 'status/')
    if (!status) throw new E2EHinweis('status', 'Die Ende-zu-Ende-Verschlüsselung ist nicht erreichbar.')
    return status
  }

  private static async oeffnen(org: string): Promise<E2EMaschine | null> {
    const status = await E2EMaschine.status(org)
    const lokal = lokalLesen(status.kennung)
    if (!lokal) return null
    if (!status.geraete.some((g) => g.device_id === lokal.geraet)) {
      // Auf dem Server entfernt (anderes Gerät, Deaktivierung): Schlüssel auf diesem Gerät löschen
      await speicherLoeschen(speicherName(status.kennung, lokal.geraet))
      lokalLoeschen(status.kennung, lokal.geraet)
      return null
    }
    // Ohne Tresor wurde die Einrichtung nie abgeschlossen (Gerät aus der Zeit, als ein halbes schon hier stand)
    if (!status.tresor) return null
    const k = await krypto()
    const m = await k.OlmMachine.initialize(
      new k.UserId(status.kennung),
      new k.DeviceId(lokal.geraet),
      speicherName(status.kennung, lokal.geraet),
      lokal.speicher,
    )
    const maschine = new E2EMaschine(org, status, k, m, lokal)
    await maschine.synchronisieren()
    // Unterbrochene Umstellung der Sicherung nachholen (oder Sitzungen ohne Hülle von einem älteren Stand)
    if (lokal.huelle && status.sicherung && (!status.sicherung_huelle || status.sicherung_ungehuellt)) {
      await maschine
        .nacheinander(() => maschine.sicherungUmstellen())
        .catch((fehler) => console.warn('Ende-zu-Ende-Verschlüsselung: Umstellen der Sicherung gescheitert', fehler))
    }
    return maschine
  }

  /** Die Maschine schließen (nach den laufenden Abläufen); danach ist sie nicht mehr zu benutzen. */
  schliessen(): Promise<void> {
    return this.nacheinander(async () => this.m.close())
  }

  /**
   * Nacheinander ausführen: Bibliothek und Schlüsseldienst sehen nie zwei Abläufe gleichzeitig, auch nicht aus zwei
   * Tabs desselben Browsers (sie teilen den Speicher der Bibliothek; Web Locks, wo vorhanden). Abläufe dürfen
   * `nacheinander` nicht selbst aufrufen.
   */
  private nacheinander<T>(ablauf: () => Promise<T>): Promise<T> {
    const sperren = navigator.locks
    const gesperrt = sperren
      ? () => sperren.request(`mandari-e2e-${this.status.kennung}`, ablauf) as Promise<T>
      : ablauf
    const ergebnis = this.kette.then(gesperrt, gesperrt)
    this.kette = ergebnis.catch(() => undefined)
    return ergebnis
  }

  // ---------------------------------------------------------------------------
  // Anfragen der Bibliothek an den Schlüsseldienst
  // ---------------------------------------------------------------------------

  private async sende(anfrage: Krypto.OutgoingRequest | Krypto.ToDeviceRequest | Krypto.SignatureUploadRequest) {
    const k = this.k
    let antwort: unknown = {}
    switch (anfrage.type) {
      case k.RequestType.KeysUpload: {
        const daten = await befehl(this.org, 'work.e2e_device.upload_keys', {
          device_id: this.geraet,
          display_name: bezeichnung(),
          keys: anfrage.body,
        })
        antwort = { one_time_key_counts: daten.one_time_key_counts || {} }
        break
      }
      case k.RequestType.KeysQuery: {
        const inhalt = JSON.parse(anfrage.body) as { device_keys?: Record<string, unknown> }
        const parameter = new URLSearchParams()
        for (const kennung of Object.keys(inhalt.device_keys || {})) parameter.append('user', kennung)
        antwort = (await abfrage(this.org, 'schluessel/', parameter)) || {}
        break
      }
      case k.RequestType.KeysClaim: {
        const inhalt = JSON.parse(anfrage.body) as { one_time_keys?: Record<string, unknown> }
        const daten = await befehl(this.org, 'work.e2e_key.claim', {
          request: JSON.stringify({ one_time_keys: inhalt.one_time_keys || {} }),
        })
        antwort = { one_time_keys: daten.one_time_keys || {}, failures: {} }
        break
      }
      case k.RequestType.ToDevice: {
        const anDevices = anfrage as Krypto.ToDeviceRequest
        const inhalt = JSON.parse(anDevices.body) as { messages?: Record<string, unknown> }
        if (Object.keys(inhalt.messages || {}).length > 0) {
          await befehl(this.org, 'work.e2e_to_device.send', {
            event_type: anDevices.event_type,
            messages: JSON.stringify(inhalt.messages),
          })
        }
        break
      }
      case k.RequestType.SignatureUpload: {
        if (anfrage.body && anfrage.body !== '{}') {
          await befehl(this.org, 'work.e2e_identity.upload', { signatures: anfrage.body })
        }
        antwort = { failures: {} }
        break
      }
      case k.RequestType.KeysBackup: {
        const sicherung = anfrage as Krypto.KeysBackupRequest
        const inhalt = JSON.parse(sicherung.body) as { rooms?: Raeume }
        const daten = await befehl(this.org, 'work.e2e_backup.store_keys', {
          version: Number(sicherung.version),
          rooms: JSON.stringify(await this.eingehuellt(inhalt.rooms || (inhalt as Raeume))),
        })
        antwort = { etag: daten.etag, count: daten.count }
        break
      }
      default:
        // Raumnachrichten verschickt mandari selbst (als Befehl der Inhaltsart), nie über die Bibliothek
        break
    }
    if (anfrage.id) await this.m.markRequestAsSent(anfrage.id, anfrage.type, JSON.stringify(antwort))
  }

  /** Alle offenen Anfragen der Bibliothek abarbeiten (Schlüssel hochladen, abfragen, Nachrichten an Geräte). */
  private async ausgehend(): Promise<void> {
    for (let runde = 0; runde < 5; runde++) {
      const anfragen = await this.m.outgoingRequests()
      if (anfragen.length === 0) return
      for (const anfrage of anfragen) await this.sende(anfrage)
    }
  }

  /** Nachrichten an dieses Gerät und geänderte Identitäten abholen, dann offene Anfragen senden. */
  synchronisieren(): Promise<void> {
    return this.nacheinander(() => this.synchronisierenJetzt())
  }

  private async synchronisierenJetzt(): Promise<void> {
    // Der Schlüsseldienst liefert höchstens 200 Nachrichten je Abruf: abholen, bis das Postfach leer ist
    for (let runde = 0; runde < 20; runde++) {
      if ((await this.einmalAbholen()) < 200) break
    }
    await this.ausgehend()
  }

  private async einmalAbholen(): Promise<number> {
    const k = this.k
    const parameter = new URLSearchParams({ device: this.geraet, seit: String(this.lokal.stand || 0) })
    const stand = await abfrage<{
      to_device: unknown[]
      bis: number
      device_lists: { changed: string[]; left: string[] }
      stand: number
      one_time_key_counts: Record<string, number>
      unused_fallback_key_types: string[]
    }>(this.org, 'sync/', parameter)
    if (!stand) throw new E2EHinweis('geraet-entfernt', 'Dieses Gerät ist nicht mehr eingerichtet.')
    await this.m.receiveSyncChanges(
      JSON.stringify(stand.to_device),
      new k.DeviceLists(
        stand.device_lists.changed.map((kennung) => new k.UserId(kennung)),
        stand.device_lists.left.map((kennung) => new k.UserId(kennung)),
      ),
      new Map(Object.entries(stand.one_time_key_counts)),
      new Set(stand.unused_fallback_key_types),
    )
    if (stand.bis) {
      await befehl(this.org, 'work.e2e_to_device.acknowledge', { device_id: this.geraet, up_to: stand.bis })
    }
    this.lokal.stand = stand.stand
    this.merken()
    return stand.to_device.length
  }

  /** Wozu ein gesichertes Paket gehört (Zusatzdaten der Hülle). */
  private huellOrt(raum: string, sitzung: string) {
    return { organisation: this.status.organisation, kennung: this.status.kennung, raum, sitzung }
  }

  /**
   * Pakete der Bibliothek vor dem Hochladen einhüllen. Ein Gerät ohne Schlüssel der Hülle (eingerichtet vor #1940)
   * lädt wie bisher hoch, solange die Sicherung das annimmt.
   */
  private async eingehuellt(raeume: Raeume): Promise<Raeume> {
    const schluessel = this.huelleLokal()
    if (!schluessel) return raeume
    for (const [raum, eintrag] of Object.entries(raeume)) {
      for (const [sitzung, daten] of Object.entries(eintrag.sessions || {})) {
        if (!istEingehuellt(daten.session_data)) {
          daten.session_data = await einhuellen(daten.session_data, schluessel, this.huellOrt(raum, sitzung))
        }
      }
    }
    return raeume
  }

  /**
   * Sicherung auf die Hülle umstellen: alle Sitzungen ohne Hülle einhüllen (das Paket der Bibliothek bleibt, wie es
   * ist) und dem Schlüsseldienst sagen, dass er ab jetzt nur noch eingehüllte annimmt. Liefert die Anzahl. Läuft
   * innerhalb von `nacheinander`.
   *
   * Nur für die Sicherung, die dieses Gerät selbst nutzt: Nach einem Neueinrichten auf einem anderen Gerät gehört der
   * Schlüssel der Hülle hier noch zur früheren Passphrase, und was er einhüllt, öffnet die neue nicht.
   */
  private async sicherungUmstellen(): Promise<number> {
    const schluessel = this.huelleLokal()
    const info = await abfrage<{ version: string; algorithm: string }>(this.org, 'sicherung/')
    if (!schluessel || !info) return 0
    if ((await this.m.getBackupKeys()).backupVersion !== info.version) return 0
    const gesichert = await abfrage<{ rooms: Raeume }>(
      this.org,
      'sicherung/sitzungen/',
      new URLSearchParams({ version: info.version }),
    )
    const umstellen = info.algorithm !== SICHERUNG_HUELLE
    let paket: Raeume = {}
    let imPaket = 0
    let zeichen = 0
    let anzahl = 0
    const senden = async (abschluss: boolean) => {
      await befehl(this.org, 'work.e2e_backup.store_keys', {
        version: Number(info.version),
        rooms: JSON.stringify(paket),
        ...(abschluss ? { require_envelope: true } : {}),
      })
      paket = {}
      imPaket = 0
      zeichen = 0
    }
    for (const [raum, eintrag] of Object.entries(gesichert?.rooms || {})) {
      for (const [sitzung, daten] of Object.entries(eintrag.sessions || {})) {
        if (istEingehuellt(daten.session_data)) continue
        const sitzungen = paket[raum]?.sessions || {}
        paket[raum] = { sessions: sitzungen }
        const eingehuellt = {
          ...daten,
          session_data: await einhuellen(daten.session_data, schluessel, this.huellOrt(raum, sitzung)),
        }
        sitzungen[sitzung] = eingehuellt
        anzahl += 1
        imPaket += 1
        zeichen += JSON.stringify(eingehuellt).length + sitzung.length
        if (imPaket >= HUELLE_PAKET || zeichen >= HUELLE_ZEICHEN) await senden(false)
      }
    }
    if (imPaket > 0 || umstellen) await senden(umstellen)
    this.status.sicherung_huelle = this.status.sicherung_huelle || umstellen
    this.status.sicherung_ungehuellt = false
    return anzahl
  }

  /**
   * Schon eingerichtetes Gerät: mit der Wiederherstellungs-Passphrase den Schlüssel der Hülle ableiten, auf dem Gerät
   * merken und die Sicherung umstellen. Die Passphrase gilt als richtig, wenn sie den Tresor öffnet.
   */
  sicherungAbsichern(passphrase: string): Promise<number> {
    return this.nacheinander(async () => {
      const gespeichert = await abfrage<{ vault: TresorDaten }>(this.org, 'tresor/')
      if (!gespeichert) throw new E2EHinweis('kein-tresor', 'Für Sie ist noch keine Schlüsselsicherung angelegt.')
      try {
        await oeffnen(gespeichert.vault, passphrase, this.status.organisation, this.status.kennung)
      } catch {
        throw new E2EHinweis('passphrase', 'Die Wiederherstellungs-Passphrase passt nicht.')
      }
      // Die Passphrase gehört zur aktuellen Sicherung; dieses Gerät muss dieselbe nutzen (siehe `sicherungUmstellen`)
      const info = await abfrage<{ version: string }>(this.org, 'sicherung/')
      const eigene = await this.m.getBackupKeys()
      if (!info || !eigene.decryptionKey || eigene.backupVersion !== info.version) {
        throw new E2EHinweis(
          'sicherung',
          'Die Schlüsselsicherung auf dem Server passt nicht zu diesem Gerät. Entfernen Sie es unter „Ihre Geräte“ und stellen Sie es mit Ihrer Passphrase wieder her.',
        )
      }
      this.lokal.huelle = await huellschluessel(passphrase, this.status.organisation, this.status.kennung)
      this.merken()
      const nachholen = async (was: string, ablauf: () => Promise<unknown>) => {
        // Schlüssel und Umstellung stehen dann schon; der Rest holt das nächste Öffnen oder Senden nach
        await ablauf().catch((fehler) => console.warn(`Ende-zu-Ende-Verschlüsselung: ${was} gescheitert`, fehler))
      }
      // Eingehüllte Sitzungen anderer Geräte, die dieses bisher nicht öffnen konnte
      await nachholen('Einlesen der Sicherung', () =>
        this.sitzungenEinlesen(eigene.decryptionKey as Krypto.BackupDecryptionKey, info.version, this.lokal.huelle),
      )
      const anzahl = await this.sicherungUmstellen()
      // Was dieses Gerät seit der Umstellung nicht sichern konnte
      await nachholen('Schlüsselsicherung', () => this.sichern())
      return anzahl
    })
  }

  /** Neue Megolm-Sitzungen in die Schlüsselsicherung (eingepackt mit dem öffentlichen Sicherungsschlüssel). */
  private async sichern(): Promise<void> {
    // Ohne Schlüssel der Hülle nimmt eine umgestellte Sicherung nichts an: erst nach „Absichern“ auf diesem Gerät
    if (this.status.sicherung_huelle && !this.huelleLokal()) return
    for (let runde = 0; runde < 20; runde++) {
      const anfrage = await this.m.backupRoomKeys()
      if (!anfrage) return
      try {
        await this.sende(anfrage)
      } catch (fehler) {
        // Ein anderes Gerät hat die Sicherung inzwischen umgestellt: bis zum „Absichern“ hier nicht erneut versuchen
        if (fehler instanceof E2EAnfrageFehler && fehler.art.endsWith('huelle-noetig')) {
          this.status.sicherung_huelle = true
        }
        throw fehler
      }
    }
  }

  // ---------------------------------------------------------------------------
  // Einrichten und Wiederherstellen
  // ---------------------------------------------------------------------------

  /**
   * Neues Gerät dieser Identität: Kennung und Speicher erzeugen, Bibliothek öffnen. Es steht im Browser „im Aufbau“
   * (`lokal.ts`), bis Einrichtung oder Wiederherstellung durch sind (`abgeschlossen`). Ein schon eingerichtetes Gerät
   * dieses Browsers bleibt bis dahin unberührt. Nur unter `alsEinziger` aufrufen.
   */
  private static async neuesGeraet(org: string, status: Status, gemeinsam: boolean): Promise<E2EMaschine> {
    const k = await krypto()
    await E2EMaschine.aufbauRaeumen(org, status.kennung)
    const lokal: LokaleDaten = {
      geraet: zufallsGeraet(),
      speicher: zufallsSpeicherwort(),
      stand: 0,
      gemeinsam,
      org,
      mitglieder: [],
    }
    // Erst merken, dann den Speicher anlegen: Schließt der Tab dazwischen, räumt der nächste Versuch beides weg
    aufbauSchreiben(status.kennung, lokal)
    const m = await k.OlmMachine.initialize(
      new k.UserId(status.kennung),
      new k.DeviceId(lokal.geraet),
      speicherName(status.kennung, lokal.geraet),
      lokal.speicher,
    )
    const maschine = new E2EMaschine(org, status, k, m, lokal)
    maschine.imAufbau = true
    return maschine
  }

  /**
   * Stand dieses Geräts im Browser festhalten. Ein Gerät im Aufbau schreibt nur an seinen eigenen Platz. Nennt der
   * Platz inzwischen ein anderes Gerät (ein anderer Tab hat dieses ersetzt oder entfernt), schreibt es nichts mehr.
   */
  private merken(): void {
    const kennung = this.status.kennung
    if (this.imAufbau) {
      if (aufbauLesen(kennung)?.geraet === this.geraet) aufbauSchreiben(kennung, this.lokal)
    } else if (lokalLesen(kennung)?.geraet === this.geraet) {
      lokalSchreiben(kennung, this.lokal)
    }
  }

  /**
   * Gerät im Aufbau verwerfen, damit ein neuer Versuch sauber beginnt. Scheitert das Entfernen auf dem Server, bleibt
   * die Kennung im Browser gemerkt: Der nächste Versuch entfernt das Gerät dann (`aufbauRaeumen`).
   */
  private async verwerfen(): Promise<void> {
    const entfernt = await geraetEntfernen(this.org, this.geraet).then(
      () => true,
      () => false,
    )
    this.m.close()
    await speicherLoeschen(speicherName(this.status.kennung, this.geraet))
    if (entfernt) {
      aufbauLoeschen(this.status.kennung, this.geraet)
      return
    }
    delete this.lokal.huelle
    this.merken()
  }

  /**
   * Was ein früherer Versuch hinterlassen hat, wegräumen (Tab während der Einrichtung geschlossen, oder das Entfernen
   * auf dem Server scheiterte): das halbe Gerät auf dem Server, seinen Speicher und seinen Platz im Browser. Unter
   * `alsEinziger` gehört ein Gerät im Aufbau keinem laufenden Versuch eines anderen Tabs.
   */
  private static async aufbauRaeumen(org: string, kennung: string): Promise<void> {
    const offen = offeneAbschluesse.get(org)
    if (offen) {
      offeneAbschluesse.delete(org)
      offen.maschine.m.close()
    }
    const rest = aufbauLesen(kennung)
    if (!rest) return
    try {
      await geraetEntfernen(org, rest.geraet)
    } catch (fehler) {
      // Der Platz bleibt: Sonst stünde das Gerät weiter auf dem Server, und niemand kennte mehr seine Kennung.
      // Eine Ablehnung zeigt die Seite mit dem Satz des Servers (etwa: Seite neu laden)
      if (fehler instanceof E2EAnfrageFehler && fehler.status < 500 && fehler.status !== 429) throw fehler
      throw new E2EHinweis(
        'nicht-erreichbar',
        'Der Schlüsseldienst ist nicht erreichbar. Bitte später erneut versuchen.',
      )
    }
    await speicherLoeschen(speicherName(kennung, rest.geraet))
    aufbauLoeschen(kennung, rest.geraet)
  }

  /**
   * Einrichtung oder Wiederherstellung ist durch: Das Gerät im Aufbau wird das eingerichtete Gerät dieses Browsers.
   * Erst jetzt weicht das bisherige. Bleibt es auf dem Server stehen (keine Antwort), lässt es sich unter „Ihre
   * Geräte“ entfernen.
   */
  private async abgeschlossen(): Promise<void> {
    const kennung = this.status.kennung
    const bisher = lokalLesen(kennung)
    // Die Maschine des bisherigen Geräts in diesem Tab schließen, bevor sein Speicher gelöscht wird
    const vorige = maschinen.get(this.org)
    maschinen.set(this.org, Promise.resolve(this))
    if (vorige) await vorige.then((m) => (m === this ? undefined : m?.schliessen())).catch(() => undefined)
    this.imAufbau = false
    lokalSchreiben(kennung, this.lokal)
    aufbauLoeschen(kennung, this.geraet)
    if (bisher && bisher.geraet !== this.geraet) {
      await geraetEntfernen(this.org, bisher.geraet).catch(() => undefined)
      await speicherLoeschen(speicherName(kennung, bisher.geraet))
    }
  }

  /** Blieb der letzte Schritt einer Einrichtung in diesem Tab ohne Antwort? `einrichten` setzt dann dort fort. */
  static abschlussOffen(org: string): boolean {
    return offeneAbschluesse.has(org)
  }

  /**
   * Erstes Gerät: Identität (Cross-Signing), Schlüsselsicherung und Tresor anlegen. Liefert die
   * Wiederherstellungs-Passphrase, die die Oberfläche genau einmal zeigt.
   */
  static async einrichten(org: string, gemeinsam: boolean, passwort = ''): Promise<string> {
    const status = await E2EMaschine.status(org)
    if (!status.aktiv)
      throw new E2EHinweis('aus', 'Die Organisation hat die Ende-zu-Ende-Verschlüsselung nicht eingeschaltet.')
    return alsEinziger(status.kennung, async () => {
      // Bestehende Schlüssel ersetzt der Schlüsseldienst nur mit dem Passwort des Kontos
      const mitPasswort = passwort ? { password: passwort } : {}
      let offen = offeneAbschluesse.get(org)
      if (offen && aufbauLesen(status.kennung)?.geraet !== offen.maschine.geraet) {
        // Ein anderer Tab hat inzwischen neu begonnen und das Gerät weggeräumt: von vorn
        offeneAbschluesse.delete(org)
        offen.maschine.m.close()
        offen = undefined
      }
      if (!offen) {
        // Nach dem Stand von jetzt, nicht nach dem der Seite: Ohne das Passwort lehnt der Schlüsseldienst das Ersetzen
        // ab, und bis dahin wäre schon ein Gerät angelegt und ein früherer Rest weggeräumt
        if ((status.identitaet || status.sicherung || status.tresor) && !passwort)
          throw new E2EHinweis('passwort', 'Bitte bestätigen Sie mit dem Passwort Ihres Kontos.')
        offen = await E2EMaschine.schluesselAnlegen(org, status, gemeinsam, mitPasswort)
      }
      await E2EMaschine.tresorAblegen(org, offen, mitPasswort)
      const { maschine, passphrase, version } = offen
      // Mit dem Tresor steht die Einrichtung. Was jetzt noch scheitert, holt das nächste Öffnen oder Senden nach: Ein
      // Verwerfen an dieser Stelle ließe einen Tresor zurück, dessen Passphrase die Person nie gesehen hat.
      await maschine.abgeschlossen()
      Object.assign(maschine.status, {
        identitaet: true,
        tresor: true,
        tresor_veraltet: false,
        sicherung: version,
        sicherung_huelle: true,
        sicherung_ungehuellt: false,
      })
      try {
        await maschine.sichern()
        maschine.mitleserMerken(await maschine.mitglieder())
      } catch (fehler) {
        console.warn('Ende-zu-Ende-Verschlüsselung: Abschluss der Einrichtung gescheitert', fehler)
      }
      return passphrase
    })
  }

  /**
   * Gerät, Identität und Schlüsselsicherung anlegen und den Tresor packen; gespeichert ist er danach noch nicht.
   * Scheitert ein Schritt, kann auf dem Server ein halber Stand bleiben (Identität oder Sicherung ohne Tresor): Die
   * Statusabfrage nennt ihn, und der nächste Versuch beginnt mit dem Passwort des Kontos von vorn.
   */
  private static async schluesselAnlegen(
    org: string,
    status: Status,
    gemeinsam: boolean,
    mitPasswort: { password?: string },
  ): Promise<OffenerAbschluss> {
    const k = await krypto()
    const maschine = await E2EMaschine.neuesGeraet(org, status, gemeinsam)
    const { m } = maschine
    // Passphrase zuerst: Aus ihr entsteht der Schlüssel der Hülle, mit der schon die erste Sitzung gesichert wird
    const passphrase = passphraseErzeugen()
    try {
      maschine.lokal.huelle = await huellschluessel(passphrase, status.organisation, status.kennung)
      maschine.merken()
      await maschine.ausgehend()
      // Identität: Haupt-, Selbst- und Nutzer-Signierschlüssel; das Gerät signiert sich damit selbst
      const start = await m.bootstrapCrossSigning(true)
      if (start.uploadKeysRequest) await maschine.sende(start.uploadKeysRequest)
      await befehl(org, 'work.e2e_identity.upload', {
        signing_keys: start.uploadSigningKeysRequest.body,
        ...mitPasswort,
      })
      await maschine.sende(start.uploadSignaturesRequest)
      // Schlüsselsicherung mit neuem Schlüsselpaar
      const sicherungsschluessel = k.BackupDecryptionKey.createRandomKey()
      const oeffentlich = sicherungsschluessel.megolmV1PublicKey.publicKeyBase64
      const authData: Record<string, unknown> = { public_key: oeffentlich }
      const signaturen = await m.sign(JSON.stringify(authData))
      authData.signatures = JSON.parse(signaturen.asJSON())
      const daten = await befehl(org, 'work.e2e_backup.create', {
        algorithm: SICHERUNG_HUELLE,
        auth_data: JSON.stringify(authData),
        ...mitPasswort,
      })
      const version = String(daten.version)
      await m.saveBackupDecryptionKey(sicherungsschluessel, version)
      await m.enableBackupV1(oeffentlich, version)
      // Tresor: Geheimnisse der Identität, verschlüsselt mit der neuen Passphrase
      const bundle = await await m.exportSecretsBundle()
      const tresor = await verschliessen(
        JSON.stringify(bundle.to_json()),
        passphrase,
        status.organisation,
        status.kennung,
      )
      return { maschine, passphrase, tresor, version }
    } catch (fehler) {
      await maschine.verwerfen()
      throw fehler
    }
  }

  /**
   * Tresor speichern, der letzte Schritt der Einrichtung. Bleibt die Antwort aus (Verbindung weg, Dienst gestört), kann
   * er trotzdem gespeichert sein: Der Browser fragt dann nach. Lässt sich auch das nicht klären, bleibt der Abschluss
   * offen, und der nächste Aufruf von `einrichten` setzt hier fort. Verworfen wird nur, wenn der Tresor sicher nicht
   * auf dem Server liegt: Sonst läge dort einer, dessen Passphrase niemand gesehen hat.
   */
  private static async tresorAblegen(
    org: string,
    offen: OffenerAbschluss,
    mitPasswort: { password?: string },
  ): Promise<void> {
    const { maschine, tresor } = offen
    const fortgesetzt = offeneAbschluesse.get(org) === offen
    // Nach einem Versuch ohne Antwort zuerst nachsehen: Liegt der Tresor schon dort, ist nichts mehr zu speichern
    let liegt = fortgesetzt ? await tresorGespeichert(org, tresor) : false
    if (liegt === false) {
      try {
        await befehl(org, 'work.e2e_vault.store', { vault: JSON.stringify(tresor), ...mitPasswort })
        liegt = true
      } catch (fehler) {
        const abgelehnt = fehler instanceof E2EAnfrageFehler && fehler.status < 500
        // Beim Fortsetzen abgelehnt (Sitzung abgelaufen, zu viele Anfragen): Der Abschluss bleibt offen
        if (abgelehnt && fortgesetzt) throw fehler
        liegt = abgelehnt ? false : await tresorGespeichert(org, tresor, NACHFRAGEN)
        if (liegt === false) {
          offeneAbschluesse.delete(org)
          await maschine.verwerfen()
          throw fehler
        }
      }
    }
    if (liegt === null) {
      offeneAbschluesse.set(org, offen)
      throw new E2EHinweis(
        'abschluss-offen',
        'Die Verbindung zum Schlüsseldienst brach beim letzten Schritt ab. Lassen Sie diese Seite geöffnet und wählen Sie „Erneut versuchen“.',
      )
    }
    offeneAbschluesse.delete(org)
  }

  /** Neues Gerät mit der Wiederherstellungs-Passphrase: Identität, Sicherungsschlüssel und frühere Sitzungen. */
  static async wiederherstellen(org: string, passphrase: string, gemeinsam: boolean): Promise<E2EMaschine> {
    const status = await E2EMaschine.status(org)
    const gespeichert = await abfrage<{ vault: TresorDaten }>(org, 'tresor/')
    if (!gespeichert) throw new E2EHinweis('kein-tresor', 'Für Sie ist noch keine Schlüsselsicherung angelegt.')
    let inhalt: string
    try {
      inhalt = await oeffnen(gespeichert.vault, passphrase, status.organisation, status.kennung)
    } catch {
      throw new E2EHinweis('passphrase', 'Die Wiederherstellungs-Passphrase passt nicht.')
    }
    const k = await krypto()
    const bundle = k.SecretsBundle.from_json(JSON.parse(inhalt))
    return alsEinziger(status.kennung, async () => {
      const maschine = await E2EMaschine.neuesGeraet(org, status, gemeinsam)
      const { m, lokal } = maschine
      try {
        lokal.huelle = await huellschluessel(passphrase, status.organisation, status.kennung)
        maschine.merken()
        await maschine.ausgehend()
        await m.updateTrackedUsers([maschine.ich])
        await maschine.ausgehend()
        // Vor dem Import lesen: Die Bibliothek übernimmt das Bündel, danach ist es leer
        const sicherung = bundle.backupBundle
        const teil = sicherung ? { key: sicherung.key, version: sicherung.backup_version } : null
        // Prüft selbst, dass die privaten Schlüssel zur veröffentlichten Identität passen (sonst Fehler)
        await m.importSecretsBundle(bundle)
        const eigenes = await m.getDevice(maschine.ich, new k.DeviceId(lokal.geraet))
        if (eigenes) await maschine.sende(await eigenes.verify())
        await maschine.sicherungLaden(teil)
        // Sicherung aus der Zeit vor der Hülle: jetzt umstellen, die Passphrase liegt ohnehin vor
        if (status.sicherung && (!status.sicherung_huelle || status.sicherung_ungehuellt)) {
          await maschine
            .sicherungUmstellen()
            .catch((fehler) =>
              console.warn('Ende-zu-Ende-Verschlüsselung: Umstellen der Sicherung gescheitert', fehler),
            )
        }
        maschine.mitleserMerken(await maschine.mitglieder())
        await maschine.abgeschlossen()
        return maschine
      } catch (fehler) {
        await maschine.verwerfen()
        if (status.tresor_veraltet) {
          // Der Tresor ging auf, die Passphrase stimmt: Er gehört aber zur Identität vor einem abgebrochenen
          // Neueinrichten
          console.warn('Ende-zu-Ende-Verschlüsselung: Tresor älter als Identität oder Sicherung', fehler)
          throw new E2EHinweis(
            'tresor-veraltet',
            'Ihre Passphrase stimmt. Ein Neueinrichten wurde aber begonnen und nicht abgeschlossen, deshalb lässt sich gerade nicht wiederherstellen. Richten Sie unter „Passphrase verloren?“ neu ein.',
          )
        }
        if (fehler instanceof E2EHinweis) throw fehler
        console.warn('Ende-zu-Ende-Verschlüsselung: Wiederherstellung gescheitert', fehler)
        throw new E2EHinweis(
          'wiederherstellen',
          'Die Wiederherstellung ist gescheitert. Bitte später erneut versuchen.',
        )
      }
    })
  }

  /**
   * Gesicherte Sitzungen laden. Den öffentlichen Sicherungsschlüssel leitet der Browser aus dem privaten im Tresor ab
   * und vergleicht ihn mit der Angabe des Servers; einen vom Server genannten Schlüssel allein übernimmt er nie.
   */
  private async sicherungLaden(teil: { key: string; version: string } | null): Promise<void> {
    const k = this.k
    const info = await abfrage<{ version: string; auth_data: { public_key?: string } }>(this.org, 'sicherung/')
    if (!info || !teil) return
    const schluessel = k.BackupDecryptionKey.fromBase64(teil.key)
    const oeffentlich = schluessel.megolmV1PublicKey.publicKeyBase64
    if (info.auth_data.public_key !== oeffentlich || info.version !== teil.version) {
      throw new E2EHinweis('sicherung', 'Die Schlüsselsicherung auf dem Server passt nicht zu Ihrem Tresor.')
    }
    // Eigenes Objekt zum Speichern: Die Bibliothek übernimmt es, `schluessel` braucht es unten noch
    await this.m.saveBackupDecryptionKey(k.BackupDecryptionKey.fromBase64(teil.key), info.version)
    await this.m.enableBackupV1(oeffentlich, info.version)
    await this.sitzungenEinlesen(schluessel, info.version, this.lokal.huelle)
  }

  /**
   * Sitzungen einer Version der Sicherung auspacken und übernehmen: erst die Hülle (mit `huelle`, dem Schlüssel aus
   * der Passphrase dieser Sicherung), dann das Paket der Bibliothek mit dem privaten Sicherungsschlüssel. Sitzungen aus
   * der Zeit vor der Hülle haben nur das Paket.
   */
  private async sitzungenEinlesen(
    schluessel: Krypto.BackupDecryptionKey,
    version: string,
    huelle?: string,
  ): Promise<number> {
    const k = this.k
    const parameter = new URLSearchParams({ version })
    const gesichert = await abfrage<{ rooms: Raeume }>(this.org, 'sicherung/sitzungen/', parameter)
    const raeume = new Map<Krypto.RoomId, Map<string, unknown>>()
    for (const [raum, eintrag] of Object.entries(gesichert?.rooms || {})) {
      const sitzungen = new Map<string, unknown>()
      for (const [sitzung, daten] of Object.entries(eintrag.sessions || {})) {
        try {
          let paket = daten.session_data
          if (istEingehuellt(paket)) {
            if (!huelle) continue
            paket = await auspacken(paket, huelle, this.huellOrt(raum, sitzung))
          }
          const sd = paket as Record<string, string>
          sitzungen.set(sitzung, JSON.parse(schluessel.decryptV1(sd.ephemeral, sd.mac, sd.ciphertext)))
        } catch {
          // Unlesbare Sitzung (fremder Schlüssel, beschädigt): überspringen, der Rest zählt
        }
      }
      raeume.set(new k.RoomId(raum), sitzungen)
    }
    if (raeume.size === 0) return 0
    const ergebnis = await this.m.importBackedUpRoomKeys(raeume, () => undefined, version)
    return ergebnis.importedCount
  }

  /**
   * Frühere Schlüsselsicherung nach einem Neueinrichten einlesen (30 Tage): Der frühere Tresor öffnet mit der
   * früheren Passphrase; übernommen werden nur die Sitzungen, nicht die frühere Identität. Liefert die Anzahl.
   */
  vorherigeEinlesen(passphrase: string): Promise<number> {
    return this.nacheinander(async () => {
      const gespeichert = await abfrage<{ vorher: { vault: TresorDaten; version: string | null } | null }>(
        this.org,
        'tresor/',
      )
      const vorher = gespeichert?.vorher
      if (!vorher?.version) throw new E2EHinweis('keine-vorherige', 'Es gibt keine frühere Schlüsselsicherung mehr.')
      let inhalt: string
      try {
        inhalt = await oeffnen(vorher.vault, passphrase, this.status.organisation, this.status.kennung)
      } catch {
        throw new E2EHinweis('passphrase', 'Die frühere Passphrase passt nicht.')
      }
      // Format der Bibliothek lesen, nicht selbst deuten; nur der Sicherungsschlüssel wird gebraucht
      const schluesselText = this.k.SecretsBundle.from_json(JSON.parse(inhalt)).backupBundle?.key
      if (!schluesselText) throw new E2EHinweis('sicherung', 'Der frühere Tresor enthält keinen Sicherungsschlüssel.')
      // Die frühere Sicherung hat ihre eigene Hülle: Schlüssel aus der früheren Passphrase
      const huelle = await huellschluessel(passphrase, this.status.organisation, this.status.kennung)
      return this.sitzungenEinlesen(this.k.BackupDecryptionKey.fromBase64(schluesselText), vorher.version, huelle)
    })
  }

  // ---------------------------------------------------------------------------
  // Gruppe, Identitäten, Bestätigung
  // ---------------------------------------------------------------------------

  async mitglieder(): Promise<Mitglied[]> {
    const gruppe = await abfrage<{ mitglieder: Mitglied[] }>(this.org, 'mitglieder/')
    return gruppe?.mitglieder || []
  }

  async eigeneSicherheitsnummer(): Promise<string> {
    const identitaet = await this.m.getIdentity(this.ich)
    return identitaet ? sicherheitsnummer(identitaet.masterKey) : ''
  }

  /** Stand einer fremden Identität für die Liste „Wer mitlesen kann“. */
  async identitaet(kennung: string): Promise<{
    nummer: string
    bestaetigt: boolean
    geaendert: boolean
    verletzt: boolean
  } | null> {
    const identitaet = (await this.m.getIdentity(new this.k.UserId(kennung))) as Krypto.OtherUserIdentity | undefined
    if (!identitaet || !('identityNeedsUserApproval' in identitaet)) return null
    return {
      nummer: sicherheitsnummer(identitaet.masterKey),
      bestaetigt: identitaet.isVerified(),
      geaendert: identitaet.identityNeedsUserApproval(),
      verletzt: identitaet.hasVerificationViolation(),
    }
  }

  /** Mitglieder der Gruppe abfragen und ihre Schlüssel aktuell halten. */
  async gruppeLaden(): Promise<Mitglied[]> {
    const gruppe = await this.mitglieder()
    const eingerichtet = gruppe.filter((m) => m.eingerichtet).map((m) => new this.k.UserId(m.kennung))
    await this.nacheinander(async () => {
      await this.m.updateTrackedUsers(eingerichtet)
      await this.ausgehend()
    })
    return gruppe
  }

  /** Schritt eines Emoji-Vergleichs an den Schlüsseldienst senden (`vergleich.ts`); nur Nachrichten an Geräte. */
  senden(anfrage: Krypto.ToDeviceRequest | Krypto.RoomMessageRequest | undefined): Promise<void> {
    if (!anfrage || anfrage.type !== this.k.RequestType.ToDevice) return Promise.resolve()
    return this.nacheinander(() => this.sende(anfrage as Krypto.ToDeviceRequest))
  }

  /** Emoji-Vergleich mit einem Mitglied anfragen: je eine Anfrage an jedes seiner Geräte. */
  vergleichAnfragen(kennung: string): Promise<Krypto.VerificationRequest[]> {
    return this.nacheinander(async () => {
      await this.m.updateTrackedUsers([new this.k.UserId(kennung)])
      await this.ausgehend()
      const geraete = (await this.m.getUserDevices(new this.k.UserId(kennung))).devices()
      if (geraete.length === 0) throw new E2EHinweis('kein-geraet', 'Für dieses Mitglied ist kein Gerät eingerichtet.')
      const anfragen: Krypto.VerificationRequest[] = []
      for (const geraet of geraete) {
        const [anfrage, nachricht] = geraet.requestVerification([this.k.VerificationMethod.SasV1])
        await this.sende(nachricht)
        anfragen.push(anfrage)
      }
      return anfragen
    })
  }

  /** Eingegangene, noch unbeantwortete Anfragen zum Emoji-Vergleich von diesen Mitgliedern. */
  vergleichEingegangen(kennungen: string[]): Krypto.VerificationRequest[] {
    return kennungen
      .flatMap((kennung) => this.m.getVerificationRequests(new this.k.UserId(kennung)))
      .filter((a) => !a.weStarted() && a.phase() === this.k.VerificationRequestPhase.Requested && !a.timedOut())
  }

  /** Sicherheitsnummer verglichen: fremde Identität mit dem eigenen Nutzer-Signierschlüssel bestätigen. */
  bestaetigen(kennung: string): Promise<void> {
    return this.nacheinander(async () => {
      const identitaet = (await this.m.getIdentity(new this.k.UserId(kennung))) as Krypto.OtherUserIdentity | undefined
      if (!identitaet) throw new E2EHinweis('unbekannt', 'Für dieses Mitglied ist keine Identität bekannt.')
      await this.sende(await identitaet.verify())
    })
  }

  /** Geänderte, unbestätigte Identität zur Kenntnis nehmen (danach gehen wieder Schlüssel an sie). */
  quittieren(kennung: string): Promise<void> {
    return this.nacheinander(async () => {
      const identitaet = (await this.m.getIdentity(new this.k.UserId(kennung))) as Krypto.OtherUserIdentity | undefined
      if (identitaet && 'pinCurrentMasterKey' in identitaet) await identitaet.pinCurrentMasterKey()
    })
  }

  /** Bestätigung einer geänderten Identität zurückziehen (sonst blockiert sie das Senden). */
  zurueckziehen(kennung: string): Promise<void> {
    return this.nacheinander(async () => {
      const identitaet = (await this.m.getIdentity(new this.k.UserId(kennung))) as Krypto.OtherUserIdentity | undefined
      if (identitaet) await identitaet.withdrawVerification()
    })
  }

  /** Wer seit dem letzten Mal neu mitlesen kann (gemerkt auf diesem Gerät). */
  neueMitleser(gruppe: Mitglied[]): Mitglied[] {
    const bekannt = new Set(this.lokal.mitglieder)
    const neu = this.lokal.mitglieder.length > 0 ? gruppe.filter((m) => m.eingerichtet && !bekannt.has(m.kennung)) : []
    return neu.filter((m) => m.kennung !== this.status.kennung)
  }

  mitleserMerken(gruppe: Mitglied[]): void {
    this.lokal.mitglieder = gruppe.filter((m) => m.eingerichtet).map((m) => m.kennung)
    this.merken()
  }

  // ---------------------------------------------------------------------------
  // Inhalte
  // ---------------------------------------------------------------------------

  /**
   * Kommentar verschlüsseln. Der Klartext enthält Stelle (samt Bezeichnung, falls angegeben) und Kennung des
   * Kommentars, damit der Server ihn nicht unbemerkt an eine andere Stelle setzen oder verdoppeln kann. Liefert den
   * Megolm-Inhalt als JSON-Text.
   */
  verschluesseln(text: string, ort: Ort, kommentar: string, bestaetigt: string[] = []): Promise<string> {
    return this.nacheinander(async () => {
      const k = this.k
      if (text.length > MAX_TEXT) throw new E2EHinweis('laenge', 'Der Kommentar ist zu lang.')
      await this.synchronisierenJetzt()
      const gruppe = await this.mitglieder()
      // Je Aufruf neue Kennungen: Die Bibliothek übernimmt die übergebenen Objekte (danach sind sie leer)
      const kennungen = gruppe.filter((m) => m.eingerichtet).map((m) => m.kennung)
      const empfaenger = () => kennungen.map((kennung) => new k.UserId(kennung))
      await this.m.updateTrackedUsers(empfaenger())
      await this.ausgehend()
      const geaendert: string[] = []
      const verletzt: string[] = []
      for (const mitglied of gruppe.filter((m) => m.eingerichtet && m.kennung !== this.status.kennung)) {
        const stand = await this.identitaetJetzt(mitglied.kennung)
        if (stand?.verletzt) verletzt.push(mitglied.name)
        else if (stand?.geaendert) geaendert.push(mitglied.name)
      }
      if (verletzt.length > 0) {
        throw new E2EHinweis(
          'bestaetigung-verletzt',
          `Die bestätigte Identität von ${verletzt.join(', ')} hat sich geändert. Bitte auf der Seite „Ende-zu-Ende-Verschlüsselung“ neu bestätigen oder die Bestätigung zurückziehen.`,
        )
      }
      if (geaendert.length > 0) {
        throw new E2EHinweis(
          'identitaet-geaendert',
          `Die Identität von ${geaendert.join(', ')} hat sich geändert. Bitte auf der Seite „Ende-zu-Ende-Verschlüsselung“ zur Kenntnis nehmen.`,
        )
      }
      // Wer seit dem letzten Senden neu mitliest, bekommt Schlüssel erst nach ausdrücklicher Bestätigung
      const neu = this.neueMitleser(gruppe).filter((m) => !bestaetigt.includes(m.kennung))
      if (neu.length > 0) {
        throw new E2EHinweis(
          'neue-mitleser',
          `Neu in der Gruppe und künftig mitlesend: ${neu.map((m) => m.name).join(', ')}.`,
          neu,
        )
      }
      const fehlend = await this.m.getMissingSessions(empfaenger())
      if (fehlend) await this.sende(fehlend)
      const einstellungen = new k.EncryptionSettings()
      einstellungen.historyVisibility = k.HistoryVisibility.Joined
      einstellungen.sharingStrategy = k.CollectStrategy.identityBasedStrategy()
      einstellungen.rotationPeriodMessages = WECHSEL_NACHRICHTEN
      einstellungen.rotationPeriod = WECHSEL_ZEIT
      for (const anfrage of await this.m.shareRoomKey(this.raum, empfaenger(), einstellungen)) await this.sende(anfrage)
      const inhalt = await this.m.encryptRoomEvent(
        this.raum,
        KOMMENTAR_ART,
        JSON.stringify({
          text,
          art: ort.art,
          ort: ort.ort,
          ...(ort.titel ? { ort_titel: ort.titel.slice(0, MAX_TITEL) } : {}),
          kommentar,
          ...(ort.bezug && Object.keys(ort.bezug).length > 0 ? { bezug: ort.bezug } : {}),
        }),
      )
      this.mitleserMerken(gruppe)
      try {
        await this.sichern()
      } catch (fehler) {
        // Die Sicherung holt das nächste Senden nach; der Kommentar geht trotzdem
        console.warn('Ende-zu-Ende-Verschlüsselung: Schlüsselsicherung gescheitert', fehler)
      }
      return inhalt
    })
  }

  private async identitaetJetzt(kennung: string) {
    const identitaet = (await this.m.getIdentity(new this.k.UserId(kennung))) as Krypto.OtherUserIdentity | undefined
    if (!identitaet || !('identityNeedsUserApproval' in identitaet)) return null
    return { geaendert: identitaet.identityNeedsUserApproval(), verletzt: identitaet.hasVerificationViolation() }
  }

  /**
   * Kommentar entschlüsseln und prüfen, dass er an diese Stelle gehört (Art, Aufgabe, Kennung). Fehlt der Schlüssel,
   * holt der Browser einmal neue Nachrichten ab und versucht es erneut.
   */
  entschluesseln(ereignis: Record<string, unknown>, ort: Ort, kommentar: string): Promise<Entschluesselt> {
    return this.nacheinander(async () => {
      const k = this.k
      const einstellungen = new k.DecryptionSettings(k.TrustRequirement.Untrusted)
      let ergebnis: Krypto.DecryptedRoomEvent
      try {
        ergebnis = await this.m.decryptRoomEvent(JSON.stringify(ereignis), this.raum, einstellungen)
      } catch {
        await this.synchronisierenJetzt()
        try {
          ergebnis = await this.m.decryptRoomEvent(JSON.stringify(ereignis), this.raum, einstellungen)
        } catch {
          throw new E2EHinweis(
            'schluessel-fehlt',
            'Für diesen Kommentar fehlt auf diesem Gerät der Schlüssel (geschrieben, bevor Sie hier eingerichtet waren).',
          )
        }
      }
      // Gerät des Absenders noch unbekannt (etwa ein Mitglied, das sich später eingerichtet hat): Schlüssel abfragen
      // und neu bewerten, statt „Gerät unbekannt“ zu melden
      if (ergebnis.shieldState(false).code === k.ShieldStateCode.UnknownDevice) {
        await this.m.updateTrackedUsers([new k.UserId(ergebnis.sender.toString())])
        // Schon verfolgte Mitglieder ändert das nicht: neue Geräte kommen über den Abruf der Änderungen
        await this.synchronisierenJetzt()
        ergebnis = await this.m.decryptRoomEvent(JSON.stringify(ereignis), this.raum, einstellungen)
      }
      const klar = JSON.parse(ergebnis.event) as { type?: string; content?: Record<string, unknown> }
      const inhalt = klar.content || {}
      // Erstes Format der Kommentare an Aufgaben: {"aufgabe", "kommentar", "text"}
      const art = inhalt.art ?? (typeof inhalt.aufgabe === 'string' ? 'aufgabe' : undefined)
      const stelle = inhalt.ort ?? inhalt.aufgabe
      const titel = typeof inhalt.ort_titel === 'string' ? inhalt.ort_titel.slice(0, MAX_TITEL).trim() : ''
      // Umgehängt: nur von genau der Stelle, die der Server meldet, nur bei Beiträgen am TOP bzw. an der Vorlage und
      // nur mit Bezeichnung im Klartext (sonst könnte die Leserin nicht prüfen, wozu der Beitrag geschrieben wurde)
      const umgehaengt =
        UMHAENGBAR.has(ort.art) &&
        typeof ort.frueher === 'string' &&
        ort.frueher !== '' &&
        ort.frueher !== ort.ort &&
        stelle === ort.frueher &&
        titel !== ''
      if (
        klar.type !== KOMMENTAR_ART ||
        art !== ort.art ||
        (stelle !== ort.ort && !umgehaengt) ||
        inhalt.kommentar !== kommentar ||
        !gleicherBezug(inhalt.bezug, ort.bezug)
      ) {
        throw new E2EHinweis(
          'falsche-stelle',
          'Dieser Kommentar gehört nicht an diese Stelle und wird nicht angezeigt.',
        )
      }
      if (typeof inhalt.text !== 'string' || inhalt.text.length > MAX_TEXT) {
        throw new E2EHinweis('form', 'Der Kommentar hat nicht das erwartete Format.')
      }
      const schild = ergebnis.shieldState(false)
      return {
        text: inhalt.text,
        absender: ergebnis.sender.toString(),
        farbe: schild.color,
        code: schild.code ?? undefined,
        ...(umgehaengt ? { herkunft: { ort: String(stelle), titel } } : {}),
      }
    })
  }

  /**
   * Klartext für genau eine KI-Anfrage (ADR, Abschnitt „KI und Suche“): entschlüsselt die übergebenen Kommentare und
   * gibt sie nur an den Aufrufer zurück, der sie unmittelbar mit der Anfrage sendet. Nichts davon wird gespeichert.
   */
  async klartextFuerKi(
    kommentare: { ereignis: Record<string, unknown>; ort: Ort; kommentar: string }[],
  ): Promise<string[]> {
    const texte: string[] = []
    for (const eintrag of kommentare) {
      try {
        texte.push((await this.entschluesseln(eintrag.ereignis, eintrag.ort, eintrag.kommentar)).text)
      } catch {
        // Nicht lesbar: fehlt in der Anfrage
      }
    }
    return texte
  }

  // ---------------------------------------------------------------------------
  // Geräte
  // ---------------------------------------------------------------------------

  /** Gerät entfernen; das eigene löscht zusätzlich alle Schlüssel auf diesem Gerät. */
  async geraetEntfernen(deviceId: string): Promise<void> {
    await befehl(this.org, 'work.e2e_device.delete', { device_id: deviceId })
    if (deviceId === this.geraet) {
      this.m.close()
      await speicherLoeschen(speicherName(this.status.kennung, this.geraet))
      lokalLoeschen(this.status.kennung, this.geraet)
      maschinen.delete(this.org)
    }
  }
}
