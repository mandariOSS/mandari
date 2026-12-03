/**
 * Emoji-Vergleich zweier Mitglieder (Issue #1697): SAS-Verifizierung der Matrix-Krypto (`m.sas.v1`), ganz in der
 * Bibliothek. Beide Browser tauschen über den Schlüsseldienst Nachrichten an Geräte aus (`m.key.verification.*`) und
 * zeigen danach dieselben sieben Symbole. Stimmen sie überein, bestätigt die Bibliothek das Gerät und die Identität der
 * anderen Person (Hauptschlüssel im MAC) und signiert sie mit dem eigenen Nutzer-Signierschlüssel; ein eingreifender
 * Server fiele auf, weil die Symbole dann abweichen. Ergänzt den Vergleich der Sicherheitsnummer.
 *
 * Ablauf: Wer anfragt, schickt eine Anfrage an jedes Gerät der anderen Person; das erste Gerät, das annimmt, zählt.
 * Die Anfragende startet den Vergleich, die andere Seite nimmt ihn an; dann erscheinen die Symbole. Die Seite ruft
 * `weiter()` in kurzem Takt, solange ein Vergleich läuft.
 */

import type * as Krypto from '@matrix-org/matrix-sdk-crypto-wasm'
import type { E2EMaschine } from './maschine'

// biome-ignore format: Tabelle in Zeilen zu acht, wie in der Spezifikation
/** Deutsche Namen der 64 Symbole in der Reihenfolge der Matrix-Spezifikation (Index aus `emojiIndex()`) */
const NAMEN = [
  'Hund', 'Katze', 'Löwe', 'Pferd', 'Einhorn', 'Schwein', 'Elefant', 'Hase',
  'Panda', 'Hahn', 'Pinguin', 'Schildkröte', 'Fisch', 'Oktopus', 'Schmetterling', 'Blume',
  'Baum', 'Kaktus', 'Pilz', 'Globus', 'Mond', 'Wolke', 'Feuer', 'Banane',
  'Apfel', 'Erdbeere', 'Mais', 'Pizza', 'Kuchen', 'Herz', 'Smiley', 'Roboter',
  'Hut', 'Brille', 'Schraubenschlüssel', 'Weihnachtsmann', 'Daumen hoch', 'Regenschirm', 'Sanduhr', 'Wecker',
  'Geschenk', 'Glühbirne', 'Buch', 'Bleistift', 'Büroklammer', 'Schere', 'Schloss', 'Schlüssel',
  'Hammer', 'Telefon', 'Flagge', 'Zug', 'Fahrrad', 'Flugzeug', 'Rakete', 'Pokal',
  'Ball', 'Gitarre', 'Trompete', 'Glocke', 'Anker', 'Kopfhörer', 'Ordner', 'Stecknadel',
]

/** Stand für die Oberfläche */
export type Schritt = 'anfrage' | 'wartet' | 'emojis' | 'bestaetigt' | 'fertig' | 'abgebrochen'

export interface Zeichen {
  symbol: string
  name: string
}

type Nachricht = Krypto.ToDeviceRequest | Krypto.RoomMessageRequest | undefined

export class Vergleich {
  /** Kennung (Matrix) der anderen Person */
  readonly kennung: string
  private readonly maschine: E2EMaschine
  /** Anfragen an die Geräte der anderen Person (wer anfragt) bzw. die eine eingegangene Anfrage */
  private anfragen: Krypto.VerificationRequest[]
  private anfrage: Krypto.VerificationRequest | null
  private sas: Krypto.Sas | null = null
  symbole: Zeichen[] = []
  /** Bei `abgebrochen`: Satz für die Oberfläche */
  grund = ''

  private constructor(maschine: E2EMaschine, kennung: string, anfragen: Krypto.VerificationRequest[]) {
    this.maschine = maschine
    this.kennung = kennung
    this.anfragen = anfragen
    this.anfrage = anfragen.length === 1 && !anfragen[0].weStarted() ? anfragen[0] : null
  }

  /** Vergleich mit einem Mitglied anfragen. */
  static async anfragen(maschine: E2EMaschine, kennung: string): Promise<Vergleich> {
    return new Vergleich(maschine, kennung, await maschine.vergleichAnfragen(kennung))
  }

  /** Eingegangene Anfragen anderer Mitglieder an dieses Gerät, noch unbeantwortet. */
  static eingegangen(maschine: E2EMaschine, kennungen: string[]): Vergleich[] {
    return maschine.vergleichEingegangen(kennungen).map((a) => new Vergleich(maschine, a.otherUserId.toString(), [a]))
  }

  get kennungDerAnfrage(): string {
    return (this.anfrage || this.anfragen[0])?.flowId || ''
  }

  /** Eingegangene Anfrage annehmen (nur `m.sas.v1`). */
  async annehmen(): Promise<void> {
    if (this.anfrage) await this.senden(this.anfrage.acceptWithMethods([this.maschine.k.VerificationMethod.SasV1]))
  }

  /** Die Symbole stimmen überein: bestätigen (MAC senden; Signatur der anderen Identität lädt `synchronisieren`). */
  async bestaetigen(): Promise<void> {
    if (!this.sas) return
    for (const nachricht of await this.sas.confirm()) await this.senden(nachricht)
    await this.maschine.synchronisieren()
  }

  /** Abbrechen; `abweichend`: Die Symbole stimmen nicht überein (die andere Seite erfährt es). */
  async abbrechen(abweichend = false): Promise<void> {
    if (this.sas) await this.senden(abweichend ? this.sas.cancelWithCode('m.mismatched_sas') : this.sas.cancel())
    for (const anfrage of this.anfrage ? [this.anfrage] : this.anfragen) {
      if (!anfrage.isCancelled() && !anfrage.isDone()) await this.senden(anfrage.cancel())
    }
  }

  /** Einen Schritt weiter: Nachrichten abholen, Stand der Bibliothek auswerten, nötige Antworten senden. */
  async weiter(): Promise<Schritt> {
    await this.maschine.synchronisieren()
    const k = this.maschine.k
    if (!this.anfrage) {
      const bereit = this.anfragen.find((a) => a.isReady() || a.phase() === k.VerificationRequestPhase.Transitioned)
      if (!bereit) {
        if (this.anfragen.every((a) => a.isCancelled() || a.timedOut())) return this.abgebrochen(this.anfragen[0])
        return 'wartet'
      }
      // Ein Gerät hat angenommen: Anfragen an die übrigen Geräte zurückziehen
      for (const andere of this.anfragen) if (andere !== bereit) await this.senden(andere.cancel())
      this.anfrage = bereit
    }
    const anfrage = this.anfrage
    if (anfrage.isDone()) return 'fertig'
    if (anfrage.isCancelled() || anfrage.timedOut()) return this.abgebrochen(anfrage)
    if (anfrage.phase() === k.VerificationRequestPhase.Requested) return 'anfrage'
    if (!this.sas) {
      const laufend = anfrage.getVerification()
      if (laufend && 'emojiIndex' in laufend) this.sas = laufend
      else if (anfrage.weStarted() && anfrage.isReady()) {
        const gestartet = await anfrage.startSas()
        if (gestartet) {
          this.sas = gestartet[0]
          await this.senden(gestartet[1])
        }
      }
    }
    const sas = this.sas
    if (!sas) return 'wartet'
    if (sas.isDone()) return 'fertig'
    if (sas.isCancelled()) return this.abgebrochen(anfrage)
    // Den Start der anderen Seite annehmen (nichts zu tun, wenn schon angenommen oder selbst gestartet)
    if (!anfrage.weStarted()) await this.senden(sas.accept())
    if (!this.symbole.length && sas.canBePresented()) {
      const symbole = sas.emoji() || []
      const index = sas.emojiIndex() || new Uint8Array()
      this.symbole = symbole.map((e, i) => ({ symbol: e.symbol, name: NAMEN[index[i]] || e.description }))
    }
    if (sas.haveWeConfirmed()) return 'bestaetigt'
    return this.symbole.length ? 'emojis' : 'wartet'
  }

  private abgebrochen(anfrage: Krypto.VerificationRequest | undefined): Schritt {
    const info = anfrage?.cancelInfo || this.sas?.cancelInfo()
    if (info?.cancelCode() === 'm.mismatched_sas')
      this.grund = 'Die Symbole stimmten nicht überein. Niemand wurde bestätigt.'
    else if (anfrage?.timedOut()) this.grund = 'Der Vergleich ist abgelaufen. Bitte neu starten.'
    else if (info && !info.cancelledbyUs())
      this.grund = 'Die andere Person hat den Vergleich abgelehnt oder abgebrochen.'
    else this.grund = 'Der Vergleich wurde abgebrochen.'
    return 'abgebrochen'
  }

  private senden(nachricht: Nachricht): Promise<void> {
    return this.maschine.senden(nachricht)
  }
}
