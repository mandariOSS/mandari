/**
 * Live-Stand öffentlicher Sitzungen im Bürgerportal (Issue #1821, docs/ECHTZEIT.md, Abschnitt „Bürgerportal“).
 *
 * Das Bürgerportal läuft in der Prozessrolle `web-public` ohne WebSockets. Statt einer offenen Verbindung fragt die
 * Sitzungsseite eine Versionsadresse ab (`insight_core/sitzung_stand.py`) und lädt bei neuer Version Kopfzeile,
 * Tagesordnung und Hinweise nach. Nur auf Seiten mit `data-sitzung-stand` (der Server setzt es, solange die Sitzung
 * heute stattfindet oder übertragen wird); ohne JavaScript bleibt die Seite, wie sie ist.
 *
 * Sparsam:
 * - Abruf alle `data-sitzung-intervall` Sekunden (Vorgabe 20), gestreut um ±25 %, mit `If-None-Match`: Ohne Änderung
 *   antwortet der Server mit 304 ohne Inhalt. Ohne Cookie (`credentials: 'omit'`).
 * - Im Hintergrund kein Abruf. Zurück im Vordergrund einmal fragen, gestreut über bis zu 3 Sekunden.
 * - Fehler (Netz, 5xx, 429): warten mit wachsendem, gestreutem Abstand (30 s, 1, 2, 5 min); 404 und 410 beenden das
 *   Nachfragen, ebenso `nachfragen: false` (die Sitzung ist vorbei).
 * - Nachladen holt alle Bereiche mit einem Abruf (`data-sitzung-teile`, für alle gleich und im Cache des Servers) und
 *   tauscht nur, was sich geändert hat. Rendert der Server die Teile gerade für einen anderen Abruf (503), fragt die
 *   Seite nach 3 Sekunden erneut.
 * - Keine Eingabe geht verloren: Ein Bereich, in dem jemand mit der Tastatur arbeitet oder ein Dialog offen ist
 *   (`istBeschaeftigt` wie bei der Echtzeit in Work), wartet und wird alle 3 Sekunden aus den schon geholten Teilen
 *   erneut versucht; aufgeklappte Abschnitte mit Kennung (namentliche Stimmen) bleiben nach dem Austausch aufgeklappt.
 *   Nachladen setzt keinen Fokus und sagt nichts an; HTMX setzt ihn auf Elemente mit Kennung zurück.
 */

import htmx from 'htmx.org'
import { istBeschaeftigt } from './echtzeit'

/** Bereiche der Sitzungsseite, die der Live-Stand austauscht (pages/meetings/_stand_teile.html) */
export const BEREICHE = ['sitzung-kopfzeile', 'sitzung-tagesordnung', 'sitzung-hinweise']
export const INTERVALL_S = 20
export const STREUUNG = 0.25
/** Zurück im Vordergrund: erste Frage gestreut über bis zu so viele Millisekunden */
export const ZURUECK_MS = 3000
/** Beschäftigter Bereich: so lange warten, dann erneut versuchen */
export const BESCHAEFTIGT_ERNEUT_MS = 3000
/** Wartezeiten nach Fehlern, jeweils ±50 % gestreut */
export const FEHLER_MS = [30_000, 60_000, 120_000, 300_000]

/** Abstand bis zum nächsten Abruf: Intervall ±`STREUUNG` (`zufall` in [0, 1)). */
export function naechsterAbruf(intervallS: number, zufall: number): number {
  return Math.round(intervallS * 1000 * (1 - STREUUNG + 2 * STREUUNG * zufall))
}

/** Wartezeit nach dem `versuch`-ten Fehler in Folge (ab 1), gestreut; mindestens `retryAfterS` Sekunden. */
export function fehlerWartezeit(versuch: number, zufall: number, retryAfterS = 0): number {
  const basis = FEHLER_MS[Math.min(Math.max(versuch - 1, 0), FEHLER_MS.length - 1)]
  return Math.max(Math.round(basis * (0.5 + zufall)), retryAfterS * 1000)
}

type Abruf = (url: string, optionen: RequestInit) => Promise<Response>

/** Geholte Teile, die noch nicht alle eingesetzt sind (ein Bereich war beschäftigt) */
interface Ausstehend {
  version: string
  etag: string
  teile: Map<string, string>
}

export class SitzungsStand {
  private version: string
  private etag: string
  private readonly standUrl: string
  private readonly teileUrl: string
  private readonly intervallS: number
  private timer: number | null = null
  private wartenTimer: number | null = null
  private fehler = 0
  private gestoppt = false
  private laeuft = false
  /** Zuletzt eingesetztes HTML je Bereich: Unverändertes nicht austauschen */
  private readonly letztesHtml = new Map<string, string>()
  private ausstehend: Ausstehend | null = null
  /** Nach einem Fehler nicht vor diesem Zeitpunkt fragen (`Retry-After` gilt auch nach dem Tabwechsel) */
  private fruehestens = 0

  constructor(
    wurzel: HTMLElement,
    private readonly dokument: Document = document,
    private readonly zufall: () => number = Math.random,
    private readonly abruf: Abruf = (url, optionen) => fetch(url, optionen),
  ) {
    const daten = wurzel.dataset
    this.standUrl = daten.sitzungStand ?? ''
    this.teileUrl = daten.sitzungTeile ?? ''
    this.version = daten.sitzungVersion ?? ''
    this.etag = daten.sitzungEtag ?? ''
    const intervall = Number(daten.sitzungIntervall)
    this.intervallS = Number.isFinite(intervall) && intervall >= 5 ? intervall : INTERVALL_S
  }

  starten(): void {
    if (!this.standUrl || !this.teileUrl) return
    this.dokument.addEventListener('visibilitychange', () => this.sichtbarkeit())
    this.planen(naechsterAbruf(this.intervallS, this.zufall()))
  }

  /** Nachfragen beendet (Sitzung vorbei, nicht mehr öffentlich)? */
  get beendet(): boolean {
    return this.gestoppt
  }

  private planen(ms: number): void {
    if (this.timer !== null) window.clearTimeout(this.timer)
    this.timer = null
    if (this.gestoppt || this.dokument.hidden) return
    this.timer = window.setTimeout(() => {
      this.timer = null
      void this.fragen()
    }, ms)
  }

  private stoppen(): void {
    this.gestoppt = true
    if (this.timer !== null) window.clearTimeout(this.timer)
    if (this.wartenTimer !== null) window.clearTimeout(this.wartenTimer)
    this.timer = null
    this.wartenTimer = null
  }

  private sichtbarkeit(): void {
    if (this.dokument.hidden) {
      if (this.timer !== null) window.clearTimeout(this.timer)
      this.timer = null
      return
    }
    if (this.gestoppt || this.timer !== null || this.laeuft) return
    // Einmal fragen, gestreut (viele Tabs kehren zugleich zurück); nach einem Fehler nicht vor dessen Wartezeit
    const gestreut = Math.round(this.zufall() * ZURUECK_MS)
    this.planen(this.fehler ? Math.max(gestreut, this.fruehestens - Date.now()) : gestreut)
  }

  private fehlgeschlagen(retryAfterS = 0): void {
    this.fehler += 1
    const warten = fehlerWartezeit(this.fehler, this.zufall(), retryAfterS)
    this.fruehestens = Date.now() + warten
    this.planen(warten)
  }

  /** Einmal nach der Version fragen und bei Bedarf nachladen (öffentlich für Tests). */
  async fragen(): Promise<void> {
    if (this.gestoppt || this.laeuft || this.dokument.hidden) return
    this.laeuft = true
    try {
      await this.fragenOhneSperre()
    } finally {
      this.laeuft = false
    }
  }

  private async fragenOhneSperre(): Promise<void> {
    let antwort: Response
    try {
      antwort = await this.abruf(this.standUrl, {
        cache: 'no-store',
        credentials: 'omit',
        headers: { Accept: 'application/json', ...(this.etag ? { 'If-None-Match': this.etag } : {}) },
      })
    } catch {
      this.fehlgeschlagen()
      return
    }
    if (antwort.status === 304) {
      this.fehler = 0
      this.planen(naechsterAbruf(this.intervallS, this.zufall()))
      return
    }
    if (antwort.status === 404 || antwort.status === 410) {
      this.stoppen()
      return
    }
    if (!antwort.ok) {
      this.fehlgeschlagen(Number(antwort.headers.get('Retry-After')) || 0)
      return
    }
    let daten: { version?: unknown; nachfragen?: unknown }
    try {
      daten = (await antwort.json()) as { version?: unknown; nachfragen?: unknown }
    } catch {
      this.fehlgeschlagen()
      return
    }
    this.fehler = 0
    const version = typeof daten.version === 'string' ? daten.version : ''
    const etag = antwort.headers.get('ETag') ?? ''
    let aktuell = version === this.version
    if (!aktuell && version) {
      // Schon geholt, nur ein Bereich war beschäftigt: nicht noch einmal holen
      aktuell = this.ausstehend?.version === version ? this.tauschen() : await this.nachladen(version, etag)
    }
    // Erst nach gelungenem Austausch als bekannt merken: sonst fragte die Seite danach mit dem neuen Prüfwert und
    // bekäme 304, obwohl sie den alten Stand zeigt
    if (aktuell) this.etag = etag
    // Die Sitzung ist vorbei: aufhören, sobald die Seite ihren letzten Stand zeigt
    if (daten.nachfragen === false && aktuell) {
      this.stoppen()
      return
    }
    this.planen(naechsterAbruf(this.intervallS, this.zufall()))
  }

  /**
   * Bereiche holen und austauschen. `true`, wenn die Seite danach den neuen Stand zeigt; `false` bei Fehlern oder
   * wenn ein Bereich beschäftigt war (dann setzt `tauschen` ihn später ohne neuen Abruf ein).
   */
  private async nachladen(version: string, etag: string): Promise<boolean> {
    let antwort: Response
    try {
      antwort = await this.abruf(this.teileUrl, {
        cache: 'no-store',
        credentials: 'omit',
        headers: { Accept: 'text/html' },
      })
    } catch {
      return false
    }
    // Ein anderer Abruf rendert die Teile gerade: gleich noch einmal fragen statt erst im nächsten Intervall
    if (antwort.status === 503) {
      this.spaeter(() => void this.fragen())
      return false
    }
    if (!antwort.ok) return false
    const neu = new DOMParser().parseFromString(await antwort.text(), 'text/html')
    const teile = new Map<string, string>()
    for (const kennung of BEREICHE) {
      const ersatz = neu.getElementById(kennung)
      if (ersatz) teile.set(kennung, ersatz.outerHTML)
    }
    this.ausstehend = { version: antwort.headers.get('X-Sitzung-Version') ?? version, etag, teile }
    return this.tauschen()
  }

  /**
   * Ausstehende Teile einsetzen. `true`, wenn danach alle eingesetzt sind (dann gilt ihr Prüfwert); sonst wartet
   * ein beschäftigter Bereich und kommt nach `BESCHAEFTIGT_ERNEUT_MS` noch einmal dran, ohne neuen Abruf.
   */
  private tauschen(): boolean {
    const ausstehend = this.ausstehend
    if (!ausstehend) return false
    for (const [kennung, html] of ausstehend.teile) {
      const bereich = this.dokument.getElementById(kennung)
      if (!bereich || this.letztesHtml.get(kennung) === html) {
        ausstehend.teile.delete(kennung)
        continue
      }
      if (istBeschaeftigt(bereich, this.dokument.activeElement)) continue
      // Aufgeklappte Abschnitte mit Kennung (namentliche Stimmen) bleiben aufgeklappt
      const offen = Array.from(bereich.querySelectorAll<HTMLDetailsElement>('details[open][id]'), (d) => d.id)
      htmx.swap(
        bereich,
        html,
        { swapStyle: 'outerHTML', swapDelay: 0, settleDelay: 0, ignoreTitle: true },
        { eventInfo: { echtzeit: true } },
      )
      this.letztesHtml.set(kennung, html)
      ausstehend.teile.delete(kennung)
      for (const id of offen) {
        const abschnitt = this.dokument.getElementById(id)
        if (abschnitt) abschnitt.setAttribute('open', '')
      }
    }
    if (ausstehend.teile.size) {
      this.spaeter(() => this.tauschen())
      return false
    }
    this.ausstehend = null
    this.version = ausstehend.version
    this.etag = ausstehend.etag
    return true
  }

  /** Einmal nach `BESCHAEFTIGT_ERNEUT_MS` (nicht im Hintergrund; dann fragt die Rückkehr in den Vordergrund). */
  private spaeter(aufgabe: () => void): void {
    if (this.wartenTimer !== null) return
    this.wartenTimer = window.setTimeout(() => {
      this.wartenTimer = null
      if (!this.gestoppt && !this.dokument.hidden) aufgabe()
    }, BESCHAEFTIGT_ERNEUT_MS)
  }
}

/** Einmal je Seite aus main.ts: nur auf Sitzungsseiten mit Live-Stand. */
export function installSitzungsStand(dokument: Document = document): SitzungsStand | null {
  const wurzel = dokument.querySelector<HTMLElement>('[data-sitzung-stand]')
  if (!wurzel) return null
  const stand = new SitzungsStand(wurzel, dokument)
  stand.starten()
  return stand
}
