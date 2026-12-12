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
 * - Nicht austauschen, während jemand im Bereich tippt, ein Dialog darin offen ist, ein Formular darin (oder um ihn)
 *   ungespeicherte Eingaben hat oder eine Komponente ihn anhält (`data-echtzeit-halt` am Bereich, darüber oder darin);
 *   danach nachholen. Geprüft wird vor dem Abruf und noch einmal unmittelbar vor dem Austausch, auch für Teile, die
 *   die Antwort mitbringt (`hx-swap-oob`).
 * - Scheitert ein Abruf (Server nicht erreichbar, 5xx), versucht die Seite es mit wachsendem Abstand bis zu
 *   `FEHLVERSUCHE` Mal erneut. Gibt es die Ergebnisseite einer Liste nicht mehr (404 im Seitenmodus), wechselt sie mit
 *   denselben Filtern auf die letzte gültige Seite (`ersatzSeiten`) und zieht die Adresse mit.
 * - Beim ersten Abo nennt die Seite, seit wann ihr Stand gilt (`seit`, Serverzeit): Was sich zwischen dem Ausliefern der
 *   Seite und dem Abo geändert hat, meldet der Server sofort. Nach einem Austausch über die Seite
 *   bekommt der neue Bereich das Ereignis `echtzeit:getauscht`.
 * - Wiederverbinden mit wachsender, gestreuter Wartezeit (kein Ansturm nach einem Neustart des Servers).
 *
 * Anwesenheit (Stufe 4): Trägt die Seite `data-echtzeit-da="<thema>"` (ein Thema der Seite, etwa die Sitzung), meldet sie
 * sich dort an, solange sie sichtbar ist, mit einem Lebenszeichen alle `DA_TAKT_MS`. Die Zeile zeigt „Gerade hier: …“
 * (nur Namen anderer aus demselben Kreis, nie das eigene Konto). Formulare mit ungespeicherten Eingaben meldet sie als
 * Prüfsumme aus Thema und Formular (`formularSchluessel`); bearbeitet jemand anderes dasselbe Formular, steht darin
 * „… bearbeitet das gerade auch.“ Ohne Verbindung bleibt die Zeile leer und verborgen.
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
/** Gescheiterte Abrufe eines Bereichs so oft wiederholen (Abstand 2, 4, 8 … s, höchstens 30 s, gestreut) */
export const FEHLVERSUCHE = 5
/** Sicherheitsabstand für `seit`: lieber einmal zu viel nachladen als eine Änderung verpassen */
const SEIT_PUFFER_MS = 1000
/** Nicht angemeldet, kein Zugang, zu viele Nachrichten: kein neuer Versuch bis zum Neuladen */
const KEIN_NEUVERSUCH = new Set([4401, 4403, 4429])
/** Sitzung beendet (apps/accounts/websocket.py): einmal mit dem aktuellen Cookie neu versuchen */
const SITZUNG_ENDE = 4440
const SELEKTOR = '[data-echtzeit]'
const HALT = '[data-echtzeit-halt]'
/** Offene Dialoge und Popups, die ein Austausch schlösse, aufgeklappte Eingaben und Komponenten, die anhalten */
const OFFEN = `dialog[open], details[open][data-echtzeit-halt-offen], [aria-haspopup][aria-expanded="true"], ${HALT}`
/** Formular, in das die Person etwas eingegeben hat (gelöscht beim Absenden oder nach der HTMX-Anfrage) */
const GEAENDERT = 'data-echtzeit-geaendert'
export const EREIGNIS = 'echtzeit'
/** Ereignis aus dem `HX-Trigger` eines Teils, der nicht mehr zur offenen Seite passt */
export const VERALTET = 'echtzeit-veraltet'
/** Ereignis am neuen Bereich nach dem Austausch über die Seite (bubbelt; etwa SortableJS neu einrichten) */
export const GETAUSCHT = 'echtzeit:getauscht'
/** Lebenszeichen der Anwesenheit (der Server vergisst eine Verbindung nach 70 s ohne) */
export const DA_TAKT_MS = 25_000
/** Eingaben in Formulare gesammelt melden (höchstens einmal je Abstand) */
export const DA_FORMULARE_MS = 1500
/**
 * Mindestabstand zwischen zwei Meldungen der Anwesenheit: Schnelles Wechseln zwischen Fenstern bleibt so unter der
 * Grenze des Servers (30 Nachrichten je Minute, sonst 4429 ohne neuen Versuch)
 */
export const DA_ABSTAND_MS = 3000
const DA = '[data-echtzeit-da]'
/** Hinweis „bearbeitet das gerade auch“ in einem Formular (setzt die Seite selbst) */
const AUCH = 'data-echtzeit-auch'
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

/** „Anna“, „Anna und Ben“, „Anna, Ben und Cem“; ab fünf Namen „Anna, Ben, Cem und 2 weitere“. */
export function aufzaehlen(namen: string[]): string {
  if (namen.length <= 1) return namen.join('')
  if (namen.length > 4) return `${namen.slice(0, 3).join(', ')} und ${namen.length - 3} weitere`
  return `${namen.slice(0, -1).join(', ')} und ${namen[namen.length - 1]}`
}

/**
 * Woran zwei Seiten dasselbe Formular erkennen: `data-echtzeit-formular`, sonst `id`, sonst Ziel der HTMX-Anfrage oder
 * `action` mit `hx-vals` und den verborgenen Feldern (Name und Wert, etwa `action=add_item` und `visibility=internal`):
 * Viele Formulare einer Seite schicken an dasselbe Ziel (die Fraktionssitzung an `faction_action`) und unterscheiden sich
 * nur darin. Felder, die je Seitenaufruf anders sind (`FLUECHTIG`), zählen nicht. Ohne Ziel keines (ein Formular ohne
 * Ziel sendet an die Seite selbst und ist nicht eindeutig).
 */
export function formularSchluessel(form: Element): string {
  for (const name of ['data-echtzeit-formular', 'id']) {
    const wert = form.getAttribute(name)?.trim()
    if (wert) return `${name}=${wert}`
  }
  for (const name of ['hx-post', 'hx-put', 'hx-patch', 'action']) {
    const wert = form.getAttribute(name)?.trim()
    if (!wert) continue
    const werte = form.getAttribute('hx-vals')?.trim()
    return `${name}=${wert}${werte ? `|hx-vals=${werte}` : ''}${verborgeneFelder(form)}`
  }
  return ''
}

/** Verborgene Felder, die je Seitenaufruf anders sind: Schutz vor Fälschung, Idempotenz, geladener Stand. */
const FLUECHTIG = /^(csrfmiddlewaretoken$|idempotency_key$|geladen_)/

/** `|name=wert&…` der verborgenen Felder eines Formulars (sortiert, ohne `FLUECHTIG`), leer ohne solche. */
function verborgeneFelder(form: Element): string {
  const felder: string[] = []
  for (const element of Array.from((form as HTMLFormElement).elements ?? [])) {
    const feld = element as HTMLInputElement
    if (feld.type !== 'hidden' || !feld.name || FLUECHTIG.test(feld.name)) continue
    felder.push(`${feld.name}=${feld.value}`)
  }
  return felder.length ? `|${felder.sort().join('&')}` : ''
}

/**
 * Prüfsumme eines Formulars im Raum (16 Hexziffern, SHA-256 aus Thema und Schlüssel): Server und Seiten, auf denen das
 * Formular fehlt (etwa ein nichtöffentlicher TOP), erfahren den Schlüssel nicht. Ohne Web Crypto keine.
 */
export async function pruefsumme(raum: string, schluessel: string): Promise<string | null> {
  const subtle = globalThis.crypto?.subtle
  if (!subtle) return null
  try {
    const summe = new Uint8Array(await subtle.digest('SHA-256', new TextEncoder().encode(`${raum}|${schluessel}`)))
    return Array.from(summe.slice(0, 8), (z) => z.toString(16).padStart(2, '0')).join('')
  } catch {
    return null
  }
}

/** Wartezeit vor dem nächsten Verbindungsversuch: wachsend, gestreut um ±50 % (`zufall` in [0, 1)). */
export function wartezeit(versuch: number, zufall: number): number {
  const basis = WIEDERHOLEN_MS[Math.min(Math.max(versuch, 0), WIEDERHOLEN_MS.length - 1)]
  return Math.round(basis * (0.5 + zufall))
}

/**
 * Tippt jemand im Bereich, geht jemand mit der Tastatur hindurch, ist darin ein Dialog bzw. Menü offen oder hält eine
 * Komponente den Austausch an (`data-echtzeit-halt`, etwa während Drag & Drop)? Dann später austauschen.
 *
 * Mit der Tastatur heißt: Der Fokus liegt sichtbar (`:focus-visible`) auf einem Element im Bereich. Der Austausch nähme
 * ihn sonst mit, und wer per Tastatur oder Screenreader unterwegs ist, stünde wieder am Anfang der Seite. Nach einem
 * Mausklick ist der Fokus nicht sichtbar; dann tauscht der Bereich aus.
 *
 * Offen heißt: ein Popup (`aria-haspopup` mit `aria-expanded="true"`, also Menü, Liste oder Dialog), das der Austausch
 * schlösse. Aufklapper ohne Popup halten nicht an: Ihr Zustand kommt vom Server (der aufgeklappte TOP) oder liegt in
 * einer Komponente außerhalb (die Anwesenheit im Kopf). Wer einen Aufklapper schützen will, setzt `data-echtzeit-halt`
 * (immer) oder an `<details>` `data-echtzeit-halt-offen` (solange aufgeklappt, etwa ein Formular zum Eintragen).
 */
export function istBeschaeftigt(region: Element, aktiv: Element | null): boolean {
  if (aktiv && region.contains(aktiv) && (aktiv.matches(EINGABEN) || perTastatur(aktiv))) return true
  if (region.closest(HALT) !== null) return true
  if (region.querySelector(OFFEN) !== null) return true
  return ungespeichert(region)
}

/** Fokus per Tastatur gesetzt? Ohne `:focus-visible` (sehr alte Browser) nein. */
function perTastatur(el: Element): boolean {
  try {
    return el.matches(':focus-visible')
  } catch {
    return false
  }
}

/**
 * Hat ein Formular im Bereich oder um ihn herum Eingaben der Person, die noch nicht gespeichert sind? Nur Formulare, in
 * die sie selbst etwas eingegeben hat (`GEAENDERT`), damit Werte aus Komponenten nicht zählen. Stimmt wieder alles mit
 * dem geladenen Stand überein, ist das Formular frei.
 */
function ungespeichert(region: Element): boolean {
  const formulare = [region.closest(`form[${GEAENDERT}]`), ...Array.from(region.querySelectorAll(`form[${GEAENDERT}]`))]
  for (const form of formulare) {
    if (!form) continue
    if (weichtAb(form as HTMLFormElement)) return true
    form.removeAttribute(GEAENDERT)
  }
  return false
}

/** Beginn des Seitenaufrufs (Uhr des Browsers): Ab dann gilt der Stand, den der Server ausgeliefert hat. */
function ladezeit(): number {
  const beginn = typeof performance !== 'undefined' ? performance.timeOrigin : undefined
  return typeof beginn === 'number' && beginn > 0 ? beginn : Date.now()
}

/** Weicht ein Feld vom geladenen Wert ab? Eine Auswahlliste ohne `selected` beginnt mit ihrer ersten Option. */
export function weichtAb(form: HTMLFormElement): boolean {
  for (const element of Array.from(form.elements)) {
    const feld = element as HTMLInputElement
    if (feld.tagName === 'SELECT') {
      const liste = element as HTMLSelectElement
      const optionen = Array.from(liste.options)
      const gesetzt = optionen.filter((option) => option.defaultSelected)
      const vorgabe = gesetzt.length || liste.multiple ? gesetzt : optionen.slice(0, 1)
      if (optionen.some((option) => option.selected !== vorgabe.includes(option))) return true
    } else if (feld.type === 'checkbox' || feld.type === 'radio') {
      if (feld.checked !== feld.defaultChecked) return true
    } else if (typeof feld.defaultValue === 'string' && feld.value !== feld.defaultValue) {
      return true
    }
  }
  return false
}

/** Speichert das Formular über HTMX (dann löscht erst die erfolgreiche Anfrage die Markierung)? */
function perHtmx(form: Element): boolean {
  return ['hx-post', 'hx-put', 'hx-patch', 'hx-delete'].some((name) => form.hasAttribute(name))
}

/**
 * Formular, dessen Eingaben der Bereich schützt: zum Speichern (POST, HTMX) oder eine Such- und Filterzeile mit
 * ausdrücklichem `method="get"`. Formulare ohne Methode (Alpine mit `@submit.prevent`) zählen nicht: Nach einem
 * abgebrochenen Dialog hielten sie den Bereich sonst bis zum Neuladen an.
 */
function zuMerken(form: HTMLFormElement): boolean {
  return form.method === 'post' || perHtmx(form) || form.getAttribute('method')?.toLowerCase() === 'get'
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

/** Verbunden und hat der Server das Thema angenommen? (Cockpit: Polling, solange nicht, etwa ohne Recht) */
export function echtzeitAbonniert(thema: string, dokument: Document = document): boolean {
  const wurzel = dokument.documentElement.dataset
  return wurzel.echtzeit === 'verbunden' && (wurzel.echtzeitThemen ?? '').split(' ').includes(thema)
}

interface Person {
  name: string
  /** Prüfsummen der Formulare, die die Person gerade bearbeitet */
  bearbeitet: string[]
}

/** Gültige Personen aus `anwesend` (alles andere fällt weg). */
function personenAus(werte: unknown): Person[] {
  if (!Array.isArray(werte)) return []
  return werte
    .filter((p): p is Person => typeof p?.name === 'string' && Array.isArray(p?.bearbeitet))
    .map((p) => ({ name: p.name, bearbeitet: p.bearbeitet.filter((s) => typeof s === 'string') }))
}

interface Nachricht {
  type?: string
  thema?: string
  /** Wer außer dem eigenen Konto da ist (`anwesend`), und in welchem Raum */
  personen?: unknown
  raum?: unknown
  /** Vom Server angenommene Themen (`abonniert`) */
  themen?: string[]
  /** Serverzeit in Millisekunden (`verbunden`) */
  zeit?: number
}

interface SwapDetail {
  target?: HTMLElement
  shouldSwap?: boolean
  requestConfig?: { headers?: Record<string, string> }
  xhr?: XMLHttpRequest
  elt?: HTMLElement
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

/** Die Seite selbst holen (Seitenmodus), mit dem Kopf `X-Echtzeit`. */
function seiteHolen(adresse: string): Promise<Response> {
  return fetch(adresse, { credentials: 'same-origin', headers: { 'X-Echtzeit': '1', Accept: 'text/html' } })
}

/**
 * Gültige Ergebnisseiten, wenn die aktuelle Seite einer Liste nicht mehr besteht (404): dieselben Filter mit der
 * letzten Seite (`page=last`, Django-Listen), sonst ohne Seitenzahl (die erste). Ohne `page` in der Adresse keine.
 */
export function ersatzSeiten(adresse: string): string[] {
  const url = new URL(adresse)
  const seite = url.searchParams.get('page')
  if (seite === null) return []
  const seiten: string[] = []
  if (seite !== 'last') {
    url.searchParams.set('page', 'last')
    seiten.push(url.toString())
  }
  url.searchParams.delete('page')
  seiten.push(url.toString())
  return seiten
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
  /** Gescheiterte Abrufe je Kennung des Bereichs (für den erneuten Versuch) */
  private readonly fehlversuche = new Map<string, number>()
  /** Kennung des Bereichs, dessen Antwort HTMX gerade einsetzt (für mitgebrachte Teile, `hx-swap-oob`) */
  private tauschVon: string | null = null
  /** Bereich → mitgebrachter Teil, der beim letzten Austausch beschäftigt war: Erst wenn er frei ist, erneut abrufen */
  private readonly teilWartet = new Map<string, string>()
  /** Serverzeit minus Uhr des Browsers (aus `verbunden`) */
  private versatz = 0
  /** Seit dann (Uhr des Browsers) gilt der Stand von Bereichen, die noch nicht abonniert sind; null: keine neuen */
  private seitOffen: number | null = ladezeit()
  /** Anwesenheit: zuletzt gemeldeter Raum mit Formularen (leer: keiner), wer sonst da ist */
  private daGesendet = ''
  private daTimer: number | null = null
  private formularTimer: number | null = null
  /** Zeit der letzten Meldung, offenes Lebenszeichen, laufende Meldung (eine spätere ersetzt eine noch rechnende) */
  private daZuletzt = 0
  private daPuls = false
  private daLauf = 0
  private personen: Person[] = []
  /** Raum, für den `personen` gilt: Nach einem Wechsel zeigt die Seite die Liste des alten Raums nicht */
  private personenRaum: string | null = null
  /** Zählt die Anzeigen der Anwesenheit (eine spätere ersetzt eine noch rechnende) */
  private anzeige = 0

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
    // Ausgetauschte Teile bringen Zeile und Formulare ohne Anwesenheit mit
    body.addEventListener(GETAUSCHT, () => void this.personenZeigen())
    // Bereiche aus dieser Anfrage gelten ab ihrem Beginn (seit, falls sie neue Themen bringen)
    body.addEventListener('htmx:beforeRequest', () => {
      if (this.seitOffen === null) this.seitOffen = Date.now()
    })
    // Unmittelbar vor dem Austausch noch einmal prüfen: Während des Abrufs kann jemand zu tippen begonnen haben
    body.addEventListener('htmx:beforeSwap', (event) => this.vorDemTausch(event as CustomEvent<SwapDetail>))
    body.addEventListener('htmx:oobBeforeSwap', (event) => this.vorDemTeil(event as CustomEvent<SwapDetail>))
    const gescheitert = (event: Event) => {
      const detail = (event as CustomEvent<SwapDetail>).detail
      if (detail?.requestConfig?.headers?.['X-Echtzeit'] && detail.elt?.id) this.nochmalVersuchen([detail.elt.id])
    }
    body.addEventListener('htmx:responseError', gescheitert)
    body.addEventListener('htmx:sendError', gescheitert)
    body.addEventListener(VERALTET, () => zeigeNeuLaden(this.dokument))
    this.dokument.addEventListener('visibilitychange', () => this.sichtbarkeit())
    this.dokument.addEventListener('focusout', () => {
      if (this.schmutzig.size) window.setTimeout(() => this.planen(), 0)
    })
    // Eingaben in Formulare zum Speichern und in Such- oder Filterzeilen merken: Der Bereich wartet, bis sie
    // gespeichert oder abgeschickt sind (oder wieder dem Stand der Seite entsprechen)
    const merken = (event: Event) => {
      const form = event.isTrusted ? (event.target as Element | null)?.closest?.('form') : null
      if (form && zuMerken(form)) {
        form.setAttribute(GEAENDERT, '')
        this.formulareBald()
      }
    }
    this.dokument.addEventListener('input', merken, true)
    this.dokument.addEventListener('change', merken, true)
    const absenden = (event: Event) => {
      const form = event.target as Element | null
      if (form && !perHtmx(form)) form.removeAttribute?.(GEAENDERT)
      this.formulareBald()
    }
    this.dokument.addEventListener('submit', absenden, true)
    this.dokument.addEventListener('reset', absenden, true)
    body.addEventListener('htmx:afterRequest', (event) => {
      const detail = (event as CustomEvent<{ elt?: Element; successful?: boolean }>).detail
      if (detail?.successful) detail.elt?.closest?.('form')?.removeAttribute(GEAENDERT)
      this.formulareBald()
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
    void this.daMelden()
    void this.personenZeigen()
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
      if (typeof nachricht.zeit === 'number') this.versatz = nachricht.zeit - Date.now()
      this.dokument.documentElement.dataset.echtzeit = 'verbunden'
      const nachholen = this.verpasst
      // Lädt ohnehin alles nach: kein Abgleich über seit
      if (nachholen) this.seitOffen = null
      // Neue Verbindung, neuer Stand beim Server: Anwesenheit nach dem Abo neu melden, bis dahin niemand
      this.daGesendet = ''
      this.daZuletzt = 0
      this.personenSetzen([])
      this.abonnieren()
      this.auffrischen()
      if (nachholen) {
        this.verpasst = false
        for (const region of this.regionen()) this.vormerken(region)
        this.planen(this.zufall() * NACHHOLEN_STREUUNG_MS)
      }
    } else if (nachricht.type === 'abonniert' && Array.isArray(nachricht.themen)) {
      this.dokument.documentElement.dataset.echtzeitThemen = nachricht.themen.join(' ')
      void this.daMelden()
    } else if (nachricht.type === 'anwesend') {
      this.personenSetzen(personenAus(nachricht.personen), typeof nachricht.raum === 'string' ? nachricht.raum : null)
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
    delete this.dokument.documentElement.dataset.echtzeitThemen
    if (this.auffrischTimer !== null) window.clearInterval(this.auffrischTimer)
    this.auffrischTimer = null
    if (this.daTimer !== null) window.clearInterval(this.daTimer)
    this.daTimer = null
    this.personenSetzen([])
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
    delete this.dokument.documentElement.dataset.echtzeitThemen
    if (this.auffrischTimer !== null) window.clearInterval(this.auffrischTimer)
    this.auffrischTimer = null
    if (this.daTimer !== null) window.clearInterval(this.daTimer)
    this.daTimer = null
    this.personenSetzen([])
    if (this.themen.length) this.verpasst = true
    ws.onclose = null
    ws.close(1000)
  }

  private abonnieren(erzwingen = false): void {
    const text = this.themen.join(' ')
    if (!this.socket || !this.verbunden || (!erzwingen && text === this.gesendet)) return
    const nachricht: { type: string; themen: string[]; tab: string; seit?: number } = {
      type: 'abonnieren',
      themen: this.themen,
      tab: this.tab,
    }
    if (this.seitOffen !== null) nachricht.seit = Math.floor(this.seitOffen + this.versatz - SEIT_PUFFER_MS)
    this.seitOffen = null
    this.socket.send(JSON.stringify(nachricht))
    this.gesendet = text
  }

  private auffrischen(): void {
    if (this.auffrischTimer !== null) window.clearInterval(this.auffrischTimer)
    this.auffrischTimer = window.setInterval(() => this.abonnieren(true), AUFFRISCHEN_MS)
    if (this.daTimer === null) this.daTimer = window.setInterval(() => void this.daMelden(true), DA_TAKT_MS)
  }

  // -- Anwesenheit ---------------------------------------------------------------------------------------------------

  /** Raum der Seite: das Thema an `data-echtzeit-da`, wenn die Seite es abonniert. */
  private raum(): string | null {
    const thema = this.dokument.querySelector<HTMLElement>(DA)?.getAttribute('data-echtzeit-da') ?? ''
    return thema && this.themen.includes(thema) ? thema : null
  }

  /** Prüfsummen der Formulare, in denen die Person gerade Ungespeichertes hat. */
  private async bearbeitete(raum: string): Promise<string[]> {
    const summen = new Set<string>()
    for (const form of Array.from(this.dokument.querySelectorAll<HTMLFormElement>(`form[${GEAENDERT}]`))) {
      const schluessel = formularSchluessel(form)
      if (!schluessel || !weichtAb(form)) continue
      const summe = await pruefsumme(raum, schluessel)
      if (summe) summen.add(summe)
    }
    return Array.from(summen).sort().slice(0, 10)
  }

  /**
   * Anwesenheit melden: der Raum (im Hintergrund keiner) mit den bearbeiteten Formularen, nur wenn sich etwas
   * geändert hat; `lebenszeichen` meldet einen Raum auch unverändert.
   */
  private async daMelden(lebenszeichen = false): Promise<void> {
    if (lebenszeichen) this.daPuls = true
    if (!this.socket || !this.verbunden) return
    const lauf = ++this.daLauf
    const raum = this.dokument.hidden ? null : this.raum()
    const bearbeitet = raum ? await this.bearbeitete(raum) : []
    // Eine spätere Meldung läuft schon: Sie sendet den neueren Stand (und ein offenes Lebenszeichen)
    if (lauf !== this.daLauf || !this.socket || !this.verbunden) return
    const text = raum ? [raum, ...bearbeitet].join(' ') : ''
    if (text === this.daGesendet && !(this.daPuls && raum)) return
    const warten = this.daZuletzt + DA_ABSTAND_MS - Date.now()
    if (warten > 0) {
      this.formulareBald(warten)
      return
    }
    this.socket.send(JSON.stringify({ type: 'da', raum, bearbeitet }))
    this.daGesendet = text
    this.daPuls = false
    this.daZuletzt = Date.now()
    if (!raum) this.personenSetzen([])
  }

  /** Anwesenheit bald melden: Eingaben, Sichtbarkeit und gedrosselte Meldungen sammeln sich in einem Zeitgeber. */
  private formulareBald(verzoegerung = DA_FORMULARE_MS): void {
    if (this.formularTimer !== null) return
    this.formularTimer = window.setTimeout(() => {
      this.formularTimer = null
      void this.daMelden()
    }, verzoegerung)
  }

  private personenSetzen(personen: Person[], raum: string | null = null): void {
    if (!personen.length && !this.personen.length) return
    this.personen = personen
    this.personenRaum = personen.length ? raum : null
    void this.personenZeigen()
  }

  /** „Gerade hier: …“ in der Zeile und „… bearbeitet das gerade auch.“ in Formularen, die andere bearbeiten. */
  private async personenZeigen(): Promise<void> {
    const lauf = ++this.anzeige
    // Nur die Liste des Raums, in dem die Seite gerade ist (nach einem Wechsel kommt die neue erst vom Server)
    const raum = this.personen.length && this.personenRaum === this.raum() ? this.personenRaum : null
    // Erst alle Prüfsummen bilden, dann auf einmal einsetzen: Eine spätere Anzeige ersetzt eine noch rechnende
    const hinweise: [Element, string[]][] = []
    if (raum && this.personen.some((p) => p.bearbeitet.length)) {
      for (const form of Array.from(this.dokument.querySelectorAll('form'))) {
        const schluessel = formularSchluessel(form)
        const summe = schluessel ? await pruefsumme(raum, schluessel) : null
        const namen = summe ? this.personen.filter((p) => p.bearbeitet.includes(summe)).map((p) => p.name) : []
        if (namen.length) hinweise.push([form, namen])
      }
    }
    if (lauf !== this.anzeige) return
    const zeile = this.dokument.querySelector<HTMLElement>(DA)
    if (zeile) {
      const namen = raum ? this.personen.map((p) => p.name) : []
      zeile.textContent = namen.length ? `Gerade hier: ${aufzaehlen(namen)}` : ''
      zeile.hidden = !namen.length
    }
    for (const alt of Array.from(this.dokument.querySelectorAll(`[${AUCH}]`))) alt.remove()
    for (const [form, namen] of hinweise) {
      const hinweis = this.dokument.createElement('p')
      hinweis.setAttribute(AUCH, '')
      hinweis.setAttribute('role', 'status')
      hinweis.className = 'mb-2 text-xs text-amber-800 dark:text-amber-300'
      hinweis.textContent = `${aufzaehlen(namen)} ${namen.length > 1 ? 'bearbeiten' : 'bearbeitet'} das gerade auch.`
      form.prepend(hinweis)
    }
  }

  private sichtbarkeit(): void {
    // Im Hintergrund nicht „gerade hier“; zurück im Vordergrund wieder
    void this.daMelden()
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
    let ersetzt = false
    for (const region of Array.from(this.schmutzig)) {
      if (!region.isConnected) {
        this.schmutzig.delete(region)
        // Inzwischen ausgetauscht (etwa vom laufenden Abruf): Der Hinweis gilt für den neuen Bereich
        const neu = region.id ? this.dokument.getElementById(region.id) : null
        if (neu && neu !== region && neu.getAttribute('data-echtzeit') !== null) {
          this.schmutzig.add(neu)
          ersetzt = true
        }
        continue
      }
      if ((tauschtAus(region) && istBeschaeftigt(region, aktiv)) || this.teilBeschaeftigt(region, aktiv)) {
        beschaeftigt = true
        continue
      }
      this.schmutzig.delete(region)
      region.dispatchEvent(new CustomEvent(EREIGNIS, { detail: { themen: themenVon(region) } }))
      if (region.dataset.echtzeitUrl && region.id) this.teilLaden(region)
      else if (region.dataset.echtzeitSeite && region.id) seite.push(region)
    }
    if (seite.length) void this.seiteLaden(seite)
    if (ersetzt) this.planen()
    if (beschaeftigt) window.setTimeout(() => this.planen(), BESCHAEFTIGT_ERNEUT_MS)
  }

  /** `htmx:beforeSwap` einer Echtzeit-Antwort: nicht austauschen, wenn der Bereich inzwischen beschäftigt ist. */
  private vorDemTausch(event: CustomEvent<SwapDetail>): void {
    const detail = event.detail
    const region = detail?.target
    if (!detail?.requestConfig?.headers?.['X-Echtzeit'] || !region) return
    const status = detail.xhr?.status ?? 200
    if (status >= 200 && status < 300 && region.id) this.fehlversuche.delete(region.id)
    if (detail.shouldSwap && istBeschaeftigt(region, this.dokument.activeElement)) {
      detail.shouldSwap = false
      this.spaeter(region)
      return
    }
    // Mitgebrachte Teile (hx-swap-oob) folgen im selben Durchlauf: dann gilt dieser Bereich als ihre Quelle
    this.tauschVon = region.id || null
    queueMicrotask(() => {
      this.tauschVon = null
    })
  }

  /** `htmx:oobBeforeSwap` aus einer Echtzeit-Antwort: Ein beschäftigter Teil (offenes Menü) bleibt stehen. */
  private vorDemTeil(event: CustomEvent<SwapDetail>): void {
    const detail = event.detail
    const quelle = this.tauschVon ? this.dokument.getElementById(this.tauschVon) : null
    if (!quelle || !detail?.target || !detail.shouldSwap) return
    if (istBeschaeftigt(detail.target, this.dokument.activeElement)) {
      detail.shouldSwap = false
      // Die ganze Antwort noch einmal holen, sobald der Teil frei ist (nicht vorher: sonst alle paar Sekunden ein Abruf)
      if (quelle.id && detail.target.id) this.teilWartet.set(quelle.id, detail.target.id)
      this.spaeter(quelle)
    }
  }

  /** Wartet der Bereich auf einen mitgebrachten Teil, der noch beschäftigt ist (offenes Menü im Kopf)? */
  private teilBeschaeftigt(region: HTMLElement, aktiv: Element | null): boolean {
    const teil = region.id ? this.teilWartet.get(region.id) : undefined
    if (teil === undefined) return false
    const element = this.dokument.getElementById(teil)
    if (element && istBeschaeftigt(element, aktiv)) return true
    this.teilWartet.delete(region.id)
    return false
  }

  /** Bereich vormerken und nach `BESCHAEFTIGT_ERNEUT_MS` erneut versuchen. */
  private spaeter(region: HTMLElement): void {
    this.vormerken(region)
    window.setTimeout(() => this.planen(), BESCHAEFTIGT_ERNEUT_MS)
  }

  /** Gescheiterte Abrufe mit wachsendem, gestreutem Abstand wiederholen, höchstens `FEHLVERSUCHE` Mal. */
  private nochmalVersuchen(kennungen: string[]): void {
    for (const kennung of kennungen) {
      const versuch = (this.fehlversuche.get(kennung) ?? 0) + 1
      this.fehlversuche.set(kennung, versuch)
      if (versuch > FEHLVERSUCHE) continue
      const warten = Math.min(30_000, 2000 * 2 ** (versuch - 1)) * (0.5 + this.zufall())
      window.setTimeout(() => {
        const region = this.dokument.getElementById(kennung)
        if (region) {
          this.vormerken(region)
          this.planen()
        }
      }, warten)
    }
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

  /** Die `regionen` und alle übrigen Bereiche im Seitenmodus (`data-echtzeit-seite` mit `id`). */
  private seitenbereiche(regionen: HTMLElement[]): HTMLElement[] {
    const alle = new Set(regionen)
    for (const region of this.regionen()) if (region.dataset.echtzeitSeite && region.id) alle.add(region)
    return Array.from(alle)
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
      let adresse = window.location.href
      let antwort = await seiteHolen(adresse)
      // Die Ergebnisseite einer Liste gibt es nicht mehr (Einträge haben die Filter verlassen): eine gültige mit
      // denselben Filtern holen
      for (const ersatz of antwort.status === 404 ? ersatzSeiten(adresse) : []) {
        antwort = await seiteHolen(ersatz)
        if (antwort.status === 404) continue
        adresse = ersatz
        break
      }
      // Server gestört: später noch einmal; abgemeldet oder umgeleitet (etwa zur Anmeldung): nichts austauschen
      if (antwort.status >= 500 || antwort.status === 429) {
        this.nochmalVersuchen(regionen.map((region) => region.id))
        return
      }
      if (!antwort.ok || new URL(antwort.url).pathname !== window.location.pathname) return
      const wechsel = adresse !== window.location.href
      const neu = new DOMParser().parseFromString(await antwort.text(), 'text/html')
      const aktiv = this.dokument.activeElement
      // Kam die Antwort von einer anderen Ergebnisseite, tauschen alle Bereiche der Seite zusammen oder gar nicht:
      // Adresse und Liste sollen zusammenpassen
      const bereiche = wechsel ? this.seitenbereiche(regionen) : regionen
      // Während des Abrufs mit einer Eingabe begonnen: diesen Bereich später
      const belegt = bereiche.filter((region) => region.isConnected && istBeschaeftigt(region, aktiv))
      if (wechsel && belegt.length) {
        // Warten, bis die belegten Bereiche frei sind; dann bestimmt der nächste Versuch die Ersatzseite neu
        for (const region of belegt) this.vormerken(region)
        window.setTimeout(() => this.planen(), BESCHAEFTIGT_ERNEUT_MS)
        return
      }
      for (const region of bereiche) {
        this.fehlversuche.delete(region.id)
        if (!region.isConnected) continue
        if (belegt.includes(region)) {
          this.vormerken(region)
          continue
        }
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
        this.dokument.getElementById(region.id)?.dispatchEvent(new CustomEvent(GETAUSCHT, { bubbles: true }))
      }
      // Auf eine andere Ergebnisseite gewechselt: Adresse erst nach dem Austausch mitziehen (Neuladen, Teilen, die
      // nächsten Hinweise)
      if (wechsel) window.history?.replaceState?.(window.history.state, '', adresse)
      if (belegt.length) window.setTimeout(() => this.planen(), BESCHAEFTIGT_ERNEUT_MS)
    } catch {
      // Netz weg: später noch einmal (bleibt die Verbindung weg, lädt die Seite beim Wiederverbinden alles nach)
      this.nochmalVersuchen(regionen.map((region) => region.id))
    } finally {
      this.laufend.delete(kennung)
      if (this.nochmal.delete(kennung)) this.planen()
    }
  }
}

let laufend: Echtzeit | null = null

/**
 * Kopf mit der Kennung des Tabs für eigene `fetch`-Aufrufe (HTMX bekommt ihn von selbst): Der Tab bekommt den Hinweis
 * auf seine eigene Änderung dann nicht und lädt nicht doppelt.
 */
export function echtzeitKoepfe(): Record<string, string> {
  return laufend ? { 'X-Echtzeit-Tab': laufend.tab } : {}
}

/** Einmal je Seite aus main.ts. */
export function installEchtzeit(): Echtzeit {
  if (!laufend) {
    laufend = new Echtzeit()
    laufend.starten()
  }
  return laufend
}
