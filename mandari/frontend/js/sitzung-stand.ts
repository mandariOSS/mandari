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
 *   tauscht nur, was sich geändert hat.
 * - Keine Eingabe geht verloren: Ein Bereich, in dem jemand mit der Tastatur arbeitet oder ein Dialog offen ist
 *   (`istBeschaeftigt` wie bei der Echtzeit in Work), wartet; aufgeklappte Abschnitte mit Kennung (namentliche
 *   Stimmen) bleiben nach dem Austausch aufgeklappt. Nachladen setzt keinen Fokus und sagt nichts an.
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
    // Einmal fragen, gestreut (viele Tabs kehren zugleich zurück); nach einem Fehler mit dessen Wartezeit
    this.planen(this.fehler ? fehlerWartezeit(this.fehler, this.zufall()) : Math.round(this.zufall() * ZURUECK_MS))
  }

  private fehlgeschlagen(retryAfterS = 0): void {
    this.fehler += 1
    this.planen(fehlerWartezeit(this.fehler, this.zufall(), retryAfterS))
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
    let aktuell = version === this.version
    if (!aktuell && version) aktuell = await this.nachladen()
    // Erst nach gelungenem Nachladen als bekannt merken: sonst fragte die Seite danach mit dem neuen Prüfwert und
    // bekäme 304, obwohl sie den alten Stand zeigt
    if (aktuell) this.etag = antwort.headers.get('ETag') ?? ''
    // Die Sitzung ist vorbei: aufhören, sobald die Seite ihren letzten Stand zeigt
    if (daten.nachfragen === false && aktuell) {
      this.stoppen()
      return
    }
    this.planen(naechsterAbruf(this.intervallS, this.zufall()))
  }

  /**
   * Bereiche holen und austauschen. `true`, wenn die Seite danach den neuen Stand zeigt; `false` bei Fehlern oder
   * wenn ein Bereich beschäftigt war (dann in `BESCHAEFTIGT_ERNEUT_MS` noch einmal).
   */
  private async nachladen(): Promise<boolean> {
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
    if (!antwort.ok) return false
    const neu = new DOMParser().parseFromString(await antwort.text(), 'text/html')
    let beschaeftigt = false
    for (const kennung of BEREICHE) {
      const bereich = this.dokument.getElementById(kennung)
      const ersatz = neu.getElementById(kennung)
      if (!bereich || !ersatz) continue
      const html = ersatz.outerHTML
      if (this.letztesHtml.get(kennung) === html) continue
      if (istBeschaeftigt(bereich, this.dokument.activeElement)) {
        beschaeftigt = true
        continue
      }
      // Aufgeklappte Abschnitte mit Kennung (namentliche Stimmen) bleiben aufgeklappt
      const offen = Array.from(bereich.querySelectorAll<HTMLDetailsElement>('details[open][id]'), (d) => d.id)
      htmx.swap(
        bereich,
        html,
        { swapStyle: 'outerHTML', swapDelay: 0, settleDelay: 0, ignoreTitle: true },
        { eventInfo: { echtzeit: true } },
      )
      this.letztesHtml.set(kennung, html)
      for (const id of offen) {
        const abschnitt = this.dokument.getElementById(id)
        if (abschnitt) abschnitt.setAttribute('open', '')
      }
    }
    if (beschaeftigt) {
      this.spaeterNachladen()
      return false
    }
    this.version = antwort.headers.get('X-Sitzung-Version') ?? this.version
    return true
  }

  private spaeterNachladen(): void {
    if (this.wartenTimer !== null) return
    this.wartenTimer = window.setTimeout(() => {
      this.wartenTimer = null
      if (!this.gestoppt && !this.dokument.hidden) void this.fragen()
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
