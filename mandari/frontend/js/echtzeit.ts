/**
 * Echtzeit-Aktualisierung (Issue #1821, Anleitung docs/ECHTZEIT.md): Bereiche der Seite laden sich neu, sobald andere
 * etwas ändern, ohne dass jemand die Seite neu lädt.
 *
 * Markup: Ein Live-Bereich trägt `data-echtzeit="<thema> …"` (etwa `fraktionssitzung.<uuid>`, `ich.benachrichtigungen`)
 * und sagt, wie er sich auffrischt:
 *
 * - `data-echtzeit-url="…"` (mit `id`): holt diesen Teil per HTMX (`hx-get`), Austausch nach `data-echtzeit-swap`
 *   (Vorgabe `outerHTML`). Der Server antwortet mit den Rechten der Person; mit 204 bleibt alles, wie es ist.
 * - `data-echtzeit-seite="1"` (mit `id`): holt die Seite selbst einmal für alle betroffenen Bereiche und tauscht jeden
 *   Bereich über seine Kennung aus. Fehlt er in der neuen Seite (die Sitzung hat etwa begonnen), bietet die Seite
 *   „Neu laden“ an, statt selbst neu zu laden.
 * - Immer: Ereignis `echtzeit` am Bereich (für Alpine-Komponenten wie die Glocke oder `hx-trigger="echtzeit"`).
 *
 * Verbindung: höchstens eine je Tab (`/ws/echtzeit/`), nur solange die Seite Live-Bereiche hat. Sie trägt keine Inhalte,
 * nur „Thema geändert“ (apps/common/echtzeit/consumer.py). Sparsam:
 *
 * - Hinweise sammeln (`SAMMELN_MS`) und streuen (`STREUUNG_MS`): Eine Aktion vor 30 offenen Seiten ergibt 30 Abrufe
 *   über eine halbe Sekunde verteilt statt auf einen Schlag; je Seite höchstens ein Abruf je `MIN_ABSTAND_MS`.
 * - Im Hintergrund nichts abrufen; nach `VERBORGEN_SCHLIESSEN_MS` die Verbindung schließen. Zurück im Vordergrund
 *   verbindet die Seite neu und lädt einmal alle Bereiche (verpasste Hinweise).
 * - Der Tab, der eine Änderung selbst geschickt hat (Kopf `X-Echtzeit-Tab` an jeder HTMX-Anfrage), bekommt ihren
 *   Hinweis nicht: Er hat die Antwort schon.
 * - Nicht austauschen, während jemand im Bereich tippt oder ein Dialog darin offen ist; danach nachholen.
 * - Wiederverbinden mit wachsender, gestreuter Wartezeit (kein Ansturm nach einem Neustart des Servers).
 */

import htmx from 'htmx.org'

export const PFAD = '/ws/echtzeit/'
export const SAMMELN_MS = 150
export const STREUUNG_MS = 500
export const MIN_ABSTAND_MS = 1500
/** Nach dem Wiederverbinden alle Bereiche laden, weiter gestreut (alle Tabs verbinden nach einem Neustart zugleich) */
export const NACHHOLEN_STREUUNG_MS = 3000
export const BESCHAEFTIGT_ERNEUT_MS = 3000
export const VERBORGEN_SCHLIESSEN_MS = 120_000
/** Abos auffrischen: Die Kanalschicht vergisst Gruppenmitglieder nach einem Tag */
export const AUFFRISCHEN_MS = 30 * 60_000
export const WIEDERHOLEN_MS = [1000, 2000, 5000, 10_000, 30_000, 60_000]
/** Nicht angemeldet, kein Zugang, zu viele Nachrichten: kein neuer Versuch bis zum Neuladen */
const KEIN_NEUVERSUCH = new Set([4401, 4403, 4429])
/** Sitzung beendet (apps/accounts/websocket.py): einmal mit dem aktuellen Cookie neu versuchen */
const SITZUNG_ENDE = 4440
const SELEKTOR = '[data-echtzeit]'
export const EREIGNIS = 'echtzeit'
/** Ereignis aus dem `HX-Trigger` eines Teils, der nicht mehr zur offenen Seite passt */
export const VERALTET = 'echtzeit-veraltet'
const EINGABEN =
  'input:not([type=hidden]):not([type=radio]):not([type=checkbox]):not([type=button]):not([type=submit]),' +
  ' select, textarea, [contenteditable=""], [contenteditable="true"]'

/** Themen eines Bereichs (durch Leerzeichen getrennt). */
export function themenVon(el: Element): string[] {
  return (el.getAttribute('data-echtzeit') || '').split(/\s+/).filter(Boolean)
}

/** Alle Themen der Seite, sortiert und ohne Doppelte. */
export function alleThemen(root: ParentNode): string[] {
  const themen = new Set<string>()
  for (const el of Array.from(root.querySelectorAll(SELEKTOR))) for (const t of themenVon(el)) themen.add(t)
  return [...themen].sort()
}

/** Wartezeit vor dem nächsten Verbindungsversuch: wachsend, gestreut um ±50 % (`zufall` in [0, 1)). */
export function wartezeit(versuch: number, zufall: number): number {
  const basis = WIEDERHOLEN_MS[Math.min(Math.max(versuch, 0), WIEDERHOLEN_MS.length - 1)]
  return Math.round(basis * (0.5 + zufall))
}

/** Tippt jemand im Bereich, oder ist darin ein Dialog bzw. Menü offen? Dann später austauschen. */
export function istBeschaeftigt(region: Element, aktiv: Element | null): boolean {
  if (aktiv && region.contains(aktiv) && aktiv.matches(EINGABEN)) return true
  return region.querySelector('dialog[open], [aria-expanded="true"]') !== null
}

/** Tauscht der Bereich Inhalt aus (sonst bekommt er nur das Ereignis)? */
function tauschtAus(region: HTMLElement): boolean {
  return Boolean(region.dataset.echtzeitUrl || region.dataset.echtzeitSeite)
}

/** WebSocket-Adresse auf demselben Host (ws/wss wie die Seite). */
export function socketUrl(location: Pick<Location, 'protocol' | 'host'>): string {
  return `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}${PFAD}`
}

function neueKennung(): string {
  const zahlen = new Uint8Array(12)
  crypto.getRandomValues(zahlen)
  return Array.from(zahlen, (z) => z.toString(16).padStart(2, '0')).join('')
}

/** Ist der Tab gerade verbunden? (Glocke: Polling nur ohne Verbindung) */
export function echtzeitVerbunden(): boolean {
  return document.documentElement.dataset.echtzeit === 'verbunden'
}

interface Nachricht {
  type?: string
  thema?: string
}

/** „Diese Seite hat sich geändert“ mit „Neu laden“, einmal je Seite; lädt nie von selbst (Eingaben bleiben). */
export function zeigeNeuLaden(dokument: Document = document): void {
  if (dokument.getElementById('echtzeit-veraltet')) return
  const leiste = dokument.createElement('div')
  leiste.id = 'echtzeit-veraltet'
  leiste.setAttribute('role', 'status')
  leiste.className =
    'fixed bottom-[calc(4.75rem+env(safe-area-inset-bottom,0px))] lg:bottom-4 left-4 z-100 max-w-[calc(100vw-2rem)] ' +
    'flex items-center gap-3 rounded-lg bg-band-hell px-4 py-3 text-sm shadow-xl ring-1 ring-gray-900/10 dark:ring-white/10'
  const text = dokument.createElement('p')
  text.textContent = 'Diese Seite hat sich inzwischen geändert.'
  const knopf = dokument.createElement('button')
  knopf.type = 'button'
  knopf.className = 'wf-knopf wf-klein'
  knopf.textContent = 'Neu laden'
  knopf.addEventListener('click', () => dokument.defaultView?.location.reload())
  leiste.append(text, knopf)
  dokument.body.appendChild(leiste)
}

export class Echtzeit {
  readonly tab = neueKennung()
  private socket: WebSocket | null = null
  private themen: string[] = []
  private gesendet = ''
  private verbunden = false
  private gestoppt = false
  private sitzungsendeVersucht = false
  private versuch = 0
  /** Die Verbindung war weg, während die Seite Themen hatte: nach dem Verbinden alles einmal laden */
  private verpasst = false
  private wiederTimer: number | null = null
  private verborgenTimer: number | null = null
  private sammelTimer: number | null = null
  private pruefTimer: number | null = null
  private auffrischTimer: number | null = null
  private zuletzt = 0
  private readonly schmutzig = new Set<HTMLElement>()
  /** Laufende Abrufe je Kennung des Bereichs; ein Hinweis währenddessen lädt danach noch einmal */
  private readonly laufend = new Set<string>()
  private readonly nochmal = new Set<string>()
  /** Zuletzt eingesetztes HTML je Bereich (Seitenabruf): Unverändertes nicht austauschen */
  private readonly letztesHtml = new Map<string, string>()

  constructor(
    private readonly dokument: Document = document,
    private readonly zufall: () => number = Math.random,
  ) {}

  starten(): void {
    const body = this.dokument.body
    body.addEventListener('htmx:configRequest', (event) => {
      const detail = (event as CustomEvent<{ headers: Record<string, string> }>).detail
      if (detail?.headers) detail.headers['X-Echtzeit-Tab'] = this.tab
    })
    // Neue oder entfernte Bereiche nach jedem Austausch
    body.addEventListener('htmx:afterSettle', () => this.pruefenBald())
    body.addEventListener(VERALTET, () => zeigeNeuLaden(this.dokument))
    this.dokument.addEventListener('visibilitychange', () => this.sichtbarkeit())
    this.dokument.addEventListener('focusout', () => {
      if (this.schmutzig.size) window.setTimeout(() => this.planen(), 0)
    })
    window.addEventListener('online', () => {
      if (!this.socket && this.themen.length) {
        this.versuch = 0
        this.verbinden()
      }
    })
    this.pruefen()
  }

  /** Themen der Seite neu bestimmen: verbinden, abonnieren oder schließen. */
  pruefen(): void {
    this.themen = alleThemen(this.dokument)
    if (!this.themen.length) {
      this.schliessen()
      return
    }
    if (!this.socket) this.verbinden()
    else if (this.verbunden) this.abonnieren()
  }

  private pruefenBald(): void {
    if (this.pruefTimer !== null) return
    this.pruefTimer = window.setTimeout(() => {
      this.pruefTimer = null
      this.pruefen()
    }, 50)
  }

  private verbinden(): void {
    if (this.socket || this.gestoppt || this.dokument.hidden || typeof WebSocket === 'undefined') return
    if (this.wiederTimer !== null) {
      window.clearTimeout(this.wiederTimer)
      this.wiederTimer = null
    }
    let ws: WebSocket
    try {
      ws = new WebSocket(socketUrl(window.location))
    } catch {
      return
    }
    this.socket = ws
    ws.onmessage = (event: MessageEvent) => {
      let nachricht: Nachricht = {}
      try {
        nachricht = JSON.parse(String(event.data)) as Nachricht
      } catch {
        return
      }
      this.empfangen(nachricht)
    }
    ws.onclose = (event: CloseEvent) => this.geschlossen(ws, event.code)
  }

  /** Nachricht des Servers verarbeiten (öffentlich für Tests). */
  empfangen(nachricht: Nachricht): void {
    if (nachricht.type === 'verbunden') {
      this.verbunden = true
      this.versuch = 0
      this.sitzungsendeVersucht = false
      this.gesendet = ''
      this.dokument.documentElement.dataset.echtzeit = 'verbunden'
      this.abonnieren()
      this.auffrischen()
      if (this.verpasst) {
        this.verpasst = false
        for (const region of this.regionen()) this.vormerken(region)
        this.planen(this.zufall() * NACHHOLEN_STREUUNG_MS)
      }
    } else if (nachricht.type === 'geaendert' && typeof nachricht.thema === 'string') {
      for (const region of this.regionen(nachricht.thema)) this.vormerken(region)
      this.planen()
    }
  }

  private geschlossen(ws: WebSocket, code: number): void {
    if (this.socket !== ws) return
    this.socket = null
    this.verbunden = false
    delete this.dokument.documentElement.dataset.echtzeit
    if (this.auffrischTimer !== null) window.clearInterval(this.auffrischTimer)
    this.auffrischTimer = null
    if (this.themen.length) this.verpasst = true
    if (KEIN_NEUVERSUCH.has(code)) {
      this.gestoppt = true
      return
    }
    if (code === SITZUNG_ENDE) {
      // Einmal mit dem Cookie, das der Browser jetzt hat (neu angemeldet); sonst bleibt die Seite ohne Echtzeit
      if (this.sitzungsendeVersucht) {
        this.gestoppt = true
        return
      }
      this.sitzungsendeVersucht = true
    }
    if (!this.themen.length || this.dokument.hidden) return
    const warten = wartezeit(this.versuch, this.zufall())
    this.versuch += 1
    this.wiederTimer = window.setTimeout(() => {
      this.wiederTimer = null
      this.verbinden()
    }, warten)
  }

  private schliessen(): void {
    if (this.wiederTimer !== null) window.clearTimeout(this.wiederTimer)
    this.wiederTimer = null
    const ws = this.socket
    if (!ws) return
    this.socket = null
    this.verbunden = false
    delete this.dokument.documentElement.dataset.echtzeit
    if (this.auffrischTimer !== null) window.clearInterval(this.auffrischTimer)
    this.auffrischTimer = null
    if (this.themen.length) this.verpasst = true
    ws.onclose = null
    ws.close(1000)
  }

  private abonnieren(erzwingen = false): void {
    const text = this.themen.join(' ')
    if (!this.socket || !this.verbunden || (!erzwingen && text === this.gesendet)) return
    this.socket.send(JSON.stringify({ type: 'abonnieren', themen: this.themen, tab: this.tab }))
    this.gesendet = text
  }

  private auffrischen(): void {
    if (this.auffrischTimer !== null) window.clearInterval(this.auffrischTimer)
    this.auffrischTimer = window.setInterval(() => this.abonnieren(true), AUFFRISCHEN_MS)
  }

  private sichtbarkeit(): void {
    if (this.dokument.hidden) {
      if (this.verborgenTimer === null && this.socket) {
        this.verborgenTimer = window.setTimeout(() => {
          this.verborgenTimer = null
          if (this.dokument.hidden) this.schliessen()
        }, VERBORGEN_SCHLIESSEN_MS)
      }
      return
    }
    if (this.verborgenTimer !== null) window.clearTimeout(this.verborgenTimer)
    this.verborgenTimer = null
    if (!this.socket && this.themen.length) {
      this.versuch = 0
      this.verbinden()
    }
    if (this.schmutzig.size) this.planen()
  }

  private regionen(thema?: string): HTMLElement[] {
    return Array.from(this.dokument.querySelectorAll<HTMLElement>(SELEKTOR)).filter(
      (el) => thema === undefined || themenVon(el).includes(thema),
    )
  }

  private vormerken(region: HTMLElement): void {
    this.schmutzig.add(region)
  }

  /** Abruf planen: gesammelt, gestreut, höchstens einmal je `MIN_ABSTAND_MS`. */
  private planen(zusaetzlich = 0): void {
    if (this.sammelTimer !== null || !this.schmutzig.size) return
    const jetzt = Date.now()
    const warten = Math.max(
      SAMMELN_MS + this.zufall() * STREUUNG_MS + zusaetzlich,
      this.zuletzt + MIN_ABSTAND_MS - jetzt,
    )
    this.sammelTimer = window.setTimeout(() => {
      this.sammelTimer = null
      this.abarbeiten()
    }, warten)
  }

  private abarbeiten(): void {
    // Im Hintergrund nichts abrufen: beim Zurückkehren (sichtbarkeit) nachholen
    if (this.dokument.hidden) return
    this.zuletzt = Date.now()
    const aktiv = this.dokument.activeElement
    const seite: HTMLElement[] = []
    let beschaeftigt = false
    for (const region of Array.from(this.schmutzig)) {
      if (!region.isConnected) {
        this.schmutzig.delete(region)
        continue
      }
      if (tauschtAus(region) && istBeschaeftigt(region, aktiv)) {
        beschaeftigt = true
        continue
      }
      this.schmutzig.delete(region)
      region.dispatchEvent(new CustomEvent(EREIGNIS, { detail: { themen: themenVon(region) } }))
      if (region.dataset.echtzeitUrl && region.id) this.teilLaden(region)
      else if (region.dataset.echtzeitSeite && region.id) seite.push(region)
    }
    if (seite.length) void this.seiteLaden(seite)
    if (beschaeftigt) window.setTimeout(() => this.planen(), BESCHAEFTIGT_ERNEUT_MS)
  }

  private teilLaden(region: HTMLElement): void {
    const kennung = region.id
    if (this.laufend.has(kennung)) {
      this.nochmal.add(kennung)
      return
    }
    this.laufend.add(kennung)
    const url = region.dataset.echtzeitUrl ?? ''
    const swap = region.dataset.echtzeitSwap || 'outerHTML'
    void htmx
      .ajax('get', url, { source: region, target: region, swap, headers: { 'X-Echtzeit': '1' } })
      .catch(() => undefined)
      .finally(() => this.fertig(kennung))
  }

  private fertig(kennung: string): void {
    this.laufend.delete(kennung)
    if (!this.nochmal.delete(kennung)) return
    const region = this.dokument.getElementById(kennung)
    if (region) {
      this.vormerken(region)
      this.planen()
    }
  }

  private async seiteLaden(regionen: HTMLElement[]): Promise<void> {
    const kennung = '#seite'
    if (this.laufend.has(kennung)) {
      for (const region of regionen) this.vormerken(region)
      this.nochmal.add(kennung)
      return
    }
    this.laufend.add(kennung)
    try {
      const antwort = await fetch(window.location.href, {
        credentials: 'same-origin',
        headers: { 'X-Echtzeit': '1', Accept: 'text/html' },
      })
      // Abgemeldet oder umgeleitet (etwa zur Anmeldung): nichts austauschen
      if (!antwort.ok || new URL(antwort.url).pathname !== window.location.pathname) return
      const neu = new DOMParser().parseFromString(await antwort.text(), 'text/html')
      for (const region of regionen) {
        if (!region.isConnected) continue
        const ersatz = neu.getElementById(region.id)
        if (!ersatz) {
          zeigeNeuLaden(this.dokument)
          continue
        }
        const html = ersatz.outerHTML
        if (this.letztesHtml.get(region.id) === html) continue
        this.letztesHtml.set(region.id, html)
        htmx.swap(
          region,
          html,
          { swapStyle: 'outerHTML', swapDelay: 0, settleDelay: 0, ignoreTitle: true },
          { eventInfo: { echtzeit: true } },
        )
      }
    } catch {
      // Netz weg: Beim Wiederverbinden lädt die Seite alles nach
    } finally {
      this.laufend.delete(kennung)
      if (this.nochmal.delete(kennung)) this.planen()
    }
  }
}

let laufend: Echtzeit | null = null

/** Einmal je Seite aus main.ts. */
export function installEchtzeit(): Echtzeit {
  if (!laufend) {
    laufend = new Echtzeit()
    laufend.starten()
  }
  return laufend
}
