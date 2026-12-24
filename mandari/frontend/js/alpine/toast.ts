/**
 * Kurzmeldungen (Toasts) unten rechts, als Stapel wie bei Sonner (shadcn/ui).
 *
 * Markup liegt im Layout (`x-data="toastManager"`, `templates/partials/toasts.html`), Django-Messages kommen als JSON
 * aus `<script type="application/json" id="django-messages">`. `showToast()` ist global. Eine Meldung des Servers kann
 * wie ein Hinweis auf eine Benachrichtigung `titel` und `link` tragen und mit `dauer` länger stehen.
 *
 * Eine Anzeige für alles: Rückmeldungen des Servers, Fehler von Anfragen, Hinweise auf neue Benachrichtigungen
 * (`static/js/notifications.js`, Ereignis `show-toast` mit `titel` und `link`) und die Ankündigung des Betriebs auf
 * Start (`#ankuendigung-meldung`, `apps/work/dashboard/hinweise.py`; jeder Browser zeigt sie einmal).
 *
 * Regeln (Issue #1987):
 * - Die neueste Meldung steht vorn, ältere schauen dahinter hervor. Zeiger, Tastaturfokus oder ein Tipp öffnen den
 *   Stapel.
 * - Eine Linie zeigt die restliche Zeit. Sie läuft nur an der vordersten Meldung: Was verdeckt ist, wartet, damit nichts
 *   ungelesen verschwindet. Im geöffneten Stapel und im verdeckten Reiter steht die Zeit still.
 * - Fehler bleiben, bis jemand sie schließt.
 * - Dieselbe Meldung noch einmal ergibt keine zweite: Sie rückt nach vorn und zählt mit. Eine aus dem Verlauf
 *   zurückgeholte Seite zeigt ihre Meldungen nicht erneut.
 */

import { csrfToken } from '../csrf'
import { defineComponent } from './component'

export type ToastType = 'success' | 'error' | 'warning' | 'info' | 'neuigkeit'

/** Weiterer Link unter dem Text; `gelesen`: Das Folgen erledigt die Meldung (`Toast.erledigt`) */
export interface ToastAktion {
  text: string
  link: string
  gelesen: boolean
}

export interface Toast {
  id: number
  message: string
  type: ToastType
  visible: boolean
  /** Überschrift über dem Text, etwa der Titel einer Benachrichtigung; sonst leer */
  titel: string
  /** Ziel beim Klick auf den Text (nur Adressen dieser Anwendung); sonst leer */
  link: string
  /** Anzeigedauer in Millisekunden; `BLEIBT`: bis zum Schließen */
  dauer: number
  /** Wie oft dieselbe Meldung kam */
  anzahl: number
  /** Zählt mit jeder Wiederholung hoch, damit die Linie neu beginnt */
  lauf: number
  /** Name eines Zustands, der sich wieder erledigen kann (`toast-erledigt`), etwa „verbindung“; sonst leer */
  kennung: string
  aktionen: ToastAktion[]
  /** POST-Adresse beim Schließen (Ankündigung gelesen); sonst leer */
  erledigt: string
}

/** Zusätze im Ereignis `show-toast` */
export interface ToastZusatz {
  titel?: unknown
  link?: unknown
  /** Anzeigedauer in Millisekunden für eine Meldung, die jemand lesen und anklicken soll; sonst die übliche */
  dauer?: unknown
  /** Siehe `Toast.kennung` */
  kennung?: unknown
}

/** Ankündigung des Betriebs, wie sie der Server liefert (`apps/work/dashboard/hinweise.py`) */
interface Ankuendigung {
  kennung: string
  titel: string
  message: string
  gelesen_url: string
  aktionen: ToastAktion[]
}

const TYPE_MAP: Record<string, ToastType> = {
  success: 'success',
  error: 'error',
  danger: 'error',
  warning: 'warning',
  info: 'info',
  debug: 'info',
}

/** Anzeigedauer einer Meldung, die bis zum Schließen steht */
export const BLEIBT = 0
const DURATION_MS = 5000
const WARNUNG_MS = 10000
/** Längere Texte stehen länger: je Zeichen über der Grenze, höchstens bis `LANGER_TEXT_MS` */
const KURZER_TEXT = 80
const JE_ZEICHEN_MS = 50
const LANGER_TEXT_MS = 15000
/** Länger steht auch eine Meldung mit eigener Dauer nicht von selbst */
const HOECHSTDAUER_MS = 30000
const LEAVE_MS = 300
/** Mehr Meldungen stehen nie gleichzeitig; die älteste weicht. Fehler zählen nicht mit und weichen nie. */
export const MAX_SICHTBAR = 4
/** So viele schauen im geschlossenen Stapel hervor (die vorderste mitgezählt) */
const IM_STAPEL = 3
/** So weit schaut eine Meldung hinter der nächsten hervor, und so weit stehen sie im offenen Stapel auseinander */
const VORSTAND_PX = 10
const ABSTAND_PX = 8
/** Ab diesem Weg gilt Wischen als Schließen */
const WISCHWEG_PX = 72
/** Im Browser gemerkte Seitenstände, deren Meldungen schon gezeigt wurden */
const GEZEIGT_SCHLUESSEL = 'mandari:meldungen-gezeigt'
/** Im Browser gemerkte Ankündigungen, die schon dastanden */
const ANKUENDIGUNG_SCHLUESSEL = 'mandari:ankuendigungen-gezeigt'
/** Eine Ankündigung hat mehr Text und zwei Links, deshalb steht sie länger als eine Rückmeldung */
export const ANKUENDIGUNG_MS = 20000
/** Erst danach gilt sie als gesehen: Nach der Anmeldung wechselt man oft sofort von Start auf eine andere Seite */
export const ANKUENDIGUNG_GESEHEN_MS = 5000
const GEZEIGT_HOECHSTENS = 20
/** Eine feste Leiste endet höchstens so weit über dem Fensterrand; darunter liegt am Handy nur die Leiste „Hauptbereiche“ */
const BEREICH_UNTEN_PX = 120
const ABSTAND_ZUR_LEISTE_PX = 12
/** Höher wird der offene Stapel nicht; darüber hinaus lässt er sich scrollen */
const RAND_OBEN_PX = 140

export function normalizeType(type: string | undefined): ToastType {
  if (!type) return 'info'
  for (const tag of type.split(/\s+/)) {
    const mapped = TYPE_MAP[tag]
    if (mapped) return mapped
  }
  return 'info'
}

/**
 * Anzeigedauer einer Meldung: Fehler bleiben, Warnungen und lange Texte stehen länger als eine kurze Rückmeldung. Eine
 * eigene `dauer` verlängert nur (höchstens 30 s).
 */
export function anzeigedauer(dauer: unknown, type: ToastType = 'info', text = ''): number {
  if (type === 'error') return BLEIBT
  const ueblich = Math.max(
    type === 'warning' ? WARNUNG_MS : DURATION_MS,
    Math.min(LANGER_TEXT_MS, DURATION_MS + Math.max(0, text.length - KURZER_TEXT) * JE_ZEICHEN_MS),
  )
  if (typeof dauer !== 'number' || !Number.isFinite(dauer) || dauer <= ueblich) return ueblich
  return Math.min(dauer, HOECHSTDAUER_MS)
}

export function showToast(message: string, type = 'info', zusatz: ToastZusatz = {}): void {
  window.dispatchEvent(new CustomEvent('show-toast', { detail: { ...zusatz, message, type: normalizeType(type) } }))
}

/** Ein Zustand hat sich erledigt: Meldungen mit dieser Kennung gehen, `message` steht dafür kurz da (sonst nichts) */
export function toastErledigt(kennung: string, message = ''): void {
  window.dispatchEvent(new CustomEvent('toast-erledigt', { detail: { kennung, message } }))
}

/** Meldung des Servers; `titel`, `link` und `dauer` sind selten (siehe `ToastZusatz`) */
type ServerMeldung = { message: string; tags?: string } & ToastZusatz

function jsonAusSeite(id: string): unknown {
  const inhalt = document.getElementById(id)?.textContent
  if (!inhalt) return null
  try {
    return JSON.parse(inhalt)
  } catch {
    return null
  }
}

function djangoMessages(): ServerMeldung[] {
  const meldungen = jsonAusSeite('django-messages')
  return Array.isArray(meldungen) ? (meldungen as ServerMeldung[]) : []
}

/**
 * Ob die Meldungen dieses Seitenstands schon gezeigt wurden; merkt ihn sich sonst. Holt der Browser eine Seite aus dem
 * Verlauf zurück („Zurück“), zeigt er die gespeicherte Antwort samt ihrer Meldungen noch einmal: „Gespeichert“ erschien
 * so erneut, obwohl nichts gespeichert wurde. Ohne Kennung oder ohne Speicher gilt die Meldung als neu. Mit `merken`
 * = false fragt sie nur.
 */
export function schonGezeigt(
  marke: string,
  speicher: Pick<Storage, 'getItem' | 'setItem'> | null,
  schluessel = GEZEIGT_SCHLUESSEL,
  merken = true,
): boolean {
  if (!marke || !speicher) return false
  try {
    const gemerkt: unknown = JSON.parse(speicher.getItem(schluessel) ?? '[]')
    const liste = Array.isArray(gemerkt)
      ? gemerkt.filter((eintrag): eintrag is string => typeof eintrag === 'string')
      : []
    if (liste.includes(marke)) return true
    if (merken) speicher.setItem(schluessel, JSON.stringify([...liste, marke].slice(-GEZEIGT_HOECHSTENS)))
  } catch {
    // Speicher gesperrt oder voll: lieber einmal zu viel zeigen als gar nicht
  }
  return false
}

function sitzungsspeicher(): Storage | null {
  try {
    return window.sessionStorage
  } catch {
    return null
  }
}

function dauerspeicher(): Storage | null {
  try {
    return window.localStorage
  } catch {
    return null
  }
}

/** Adresse innerhalb dieser Anwendung als Pfad, sonst leer (kein Sprung zu fremden Seiten über eine Meldung) */
export function sichererLink(link: unknown, herkunft: string): string {
  if (typeof link !== 'string' || !link) return ''
  try {
    const ziel = new URL(link, herkunft)
    if (ziel.origin !== herkunft) return ''
    const pfad = `${ziel.pathname}${ziel.search}${ziel.hash}`
    // Ein Pfad mit zwei Schrägstrichen am Anfang wäre als href eine Adresse ohne Protokoll: „https://hier//fremd.example/x“
    // führte zu einer fremden Seite, „https://hier//hier/x“ zu einem anderen Pfad. Solche Ziele gibt es hier nicht.
    return pfad.startsWith('//') ? '' : pfad
  } catch {
    return ''
  }
}

/** Dieselbe Meldung, die gerade schon dasteht: gleicher Text, gleiche Art, gleiche Überschrift, gleiches Ziel */
export function gleicheMeldung(
  toasts: Toast[],
  message: string,
  type: ToastType,
  titel: string,
  link: string,
): Toast | undefined {
  return toasts.find(
    (t) => t.visible && t.message === message && t.type === type && t.titel === titel && t.link === link,
  )
}

/**
 * Abstand der Meldungen vom unteren Fensterrand, wenn dort eine feste Leiste steht (`data-meldungen-darueber`), sonst
 * `null`. Meldungen nehmen Klicks an: Auf der Leiste blockierten sie für 5 s deren Knöpfe, etwa „Nächster TOP“ (#1018).
 * Gemessen statt fest eingetragen, weil die Leisten ihre Höhe ändern (Umbruch am Handy, aufgeklappter Beschluss).
 */
export function abstandUeberLeisten(leisten: Iterable<Element>, fensterhoehe: number): number | null {
  let oben = Number.POSITIVE_INFINITY
  for (const leiste of leisten) {
    const { top, bottom, height } = leiste.getBoundingClientRect()
    if (height > 0 && top < fensterhoehe && bottom >= fensterhoehe - BEREICH_UNTEN_PX) oben = Math.min(oben, top)
  }
  return Number.isFinite(oben) ? fensterhoehe - oben + ABSTAND_ZUR_LEISTE_PX : null
}

/** Verbleibende Zeit einer Meldung; `uhr` ist gesetzt, solange sie läuft */
interface Frist {
  rest: number
  seit: number
  uhr?: number
}

/** Alpine-Komponente: `x-data="toastManager"` */
export const toastManager = defineComponent(() => {
  /** Außerhalb des beobachteten Zustands, weil die Anzeige nicht davon abhängt */
  const fristen = new Map<number, Frist>()
  /** Letzte Lage im Stapel: Eine gehende Meldung blendet dort aus, wo sie stand */
  const lagen = new Map<number, Record<string, string>>()
  let griff: { id: number; x: number } | null = null
  /** `$root` gilt für das Element, das die Methode aufruft; ist seine Meldung schon weg, fehlt es */
  let behaelter: HTMLElement | null = null
  const wurzel = (komponente: { $root: HTMLElement }) => (behaelter ??= komponente.$root)

  return {
    toasts: [] as Toast[],
    nextId: 1,
    /** Gemessene Höhe je Meldung (`messen`) */
    hoehen: {} as Record<number, number>,
    zeiger: false,
    fokus: false,
    getippt: false,
    /** Der Reiter ist verdeckt */
    verdeckt: false,
    /** Meldung, die gerade zur Seite gewischt wird */
    zugId: 0,
    zugWeg: 0,

    init() {
      this.verdeckt = document.visibilityState === 'hidden'
      this.ankuendigungZeigen()
      const meldungen = djangoMessages()
      // Kennung des Seitenstands am Container (`data-marke`), nur wenn die Seite Meldungen trägt
      const marke = wurzel(this).dataset.marke ?? ''
      if (meldungen.length && !schonGezeigt(marke, sitzungsspeicher())) {
        for (const item of meldungen) this.addToast(item.message, item.tags, item)
      }
      // Eine Leiste kann per HTMX wechseln oder im schmaleren Fenster umbrechen, während eine Meldung steht
      const nachfuehren = () => {
        if (this.toasts.length) this.ueberLeistenLegen()
      }
      document.body.addEventListener('htmx:afterSettle', nachfuehren)
      window.addEventListener('resize', nachfuehren)
      document.addEventListener('visibilitychange', () => {
        this.verdeckt = document.visibilityState === 'hidden'
        this.zeitRegeln()
      })
      // Ein Tipp daneben schließt den Stapel, den ein Tipp geöffnet hat
      document.addEventListener('pointerdown', (ereignis) => {
        if (!this.getippt || wurzel(this).contains(ereignis.target as Node)) return
        this.getippt = false
        this.zeitRegeln()
      })
      // Erst nach diesem Durchlauf hört der Container auf „show-toast“. Hinweise auf neue Benachrichtigungen, die
      // schon vorher fertig waren, warten auf diese Meldung (static/js/notifications.js).
      this.$nextTick(() => {
        document.documentElement.dataset.meldungen = 'bereit'
        window.dispatchEvent(new Event('meldungen-bereit'))
      })
    },

    ueberLeistenLegen() {
      const abstand = abstandUeberLeisten(document.querySelectorAll('[data-meldungen-darueber]'), window.innerHeight)
      wurzel(this).style.bottom = abstand === null ? '' : `${abstand}px`
    },

    addToast(message: string, type = 'info', zusatz: ToastZusatz | null = null) {
      const art = normalizeType(type)
      const titel = typeof zusatz?.titel === 'string' ? zusatz.titel : ''
      const link = sichererLink(zusatz?.link, window.location.origin)
      const dauer = anzeigedauer(zusatz?.dauer, art, titel + message)
      const vorhanden = gleicheMeldung(this.toasts, message, art, titel, link)
      if (vorhanden) {
        this.wiederholen(vorhanden, dauer)
        return
      }
      const kennung = typeof zusatz?.kennung === 'string' ? zusatz.kennung : ''
      this.aufnehmen({ message, type: art, titel, link, dauer, kennung, aktionen: [], erledigt: '' })
    },

    aufnehmen(neu: Omit<Toast, 'id' | 'visible' | 'anzahl' | 'lauf'>): number {
      this.ueberLeistenLegen()
      const id = this.nextId++
      this.toasts.push({ ...neu, id, visible: true, anzahl: 1, lauf: 0 })
      fristen.set(id, { rest: neu.dauer, seit: 0 })
      // Fehler weichen nie: Sie stehen, bis jemand sie schließt
      const weichbar = this.toasts.filter((t) => t.visible && t.dauer !== BLEIBT)
      for (const aelteste of weichbar.slice(0, Math.max(0, weichbar.length - MAX_SICHTBAR)))
        this.removeToast(aelteste.id)
      this.zeitRegeln()
      return id
    },

    /** Dieselbe Meldung noch einmal (etwa der Fehler jedes regelmäßigen Abrufs): rückt nach vorn und beginnt neu */
    wiederholen(toast: Toast, dauer: number) {
      this.ueberLeistenLegen()
      const uebrige = this.toasts.filter((t) => t.id !== toast.id)
      this.toasts = [...uebrige, { ...toast, dauer, anzahl: toast.anzahl + 1, lauf: toast.lauf + 1 }]
      window.clearTimeout(fristen.get(toast.id)?.uhr)
      fristen.set(toast.id, { rest: dauer, seit: 0 })
      this.zeitRegeln()
    },

    /** Die neueste Ankündigung des Betriebs, einmal je Browser; steht hinter den Rückmeldungen dieser Seite */
    ankuendigungZeigen() {
      const daten = jsonAusSeite('ankuendigung-meldung') as Ankuendigung | null
      if (!daten || schonGezeigt(daten.kennung, dauerspeicher(), ANKUENDIGUNG_SCHLUESSEL, false)) return
      const id = this.aufnehmen({
        message: daten.message,
        type: 'neuigkeit',
        titel: daten.titel,
        link: '',
        dauer: ANKUENDIGUNG_MS,
        kennung: 'ankuendigung',
        aktionen: daten.aktionen,
        erledigt: daten.gelesen_url,
      })
      const merken = () => {
        window.setTimeout(() => {
          // Verdeckt oder hinter einer anderen Meldung hat sie noch niemand gesehen
          if (this.laeuft(id) || this.offen) schonGezeigt(daten.kennung, dauerspeicher(), ANKUENDIGUNG_SCHLUESSEL)
          else if (fristen.has(id)) merken()
        }, ANKUENDIGUNG_GESEHEN_MS)
      }
      merken()
    },

    // ---------- Zeit ----------

    /** Sichtbare Meldungen, die vorderste (neueste) zuerst */
    get reihe(): Toast[] {
      return this.toasts.filter((t) => t.visible).reverse()
    },

    /** Jemand geht mit den Meldungen um: Stapel offen, Zeit steht */
    get offen(): boolean {
      return this.reihe.length > 0 && (this.zeiger || this.fokus || this.getippt)
    },

    laeuft(id: number): boolean {
      const vorn = this.reihe[0]
      return vorn?.id === id && vorn.dauer !== BLEIBT && !this.offen && !this.verdeckt
    },

    zeitRegeln() {
      for (const [id, frist] of fristen) {
        const soll = this.laeuft(id)
        if (soll && frist.uhr === undefined) {
          frist.seit = performance.now()
          frist.uhr = window.setTimeout(() => this.removeToast(id), frist.rest)
        } else if (!soll && frist.uhr !== undefined) {
          window.clearTimeout(frist.uhr)
          frist.uhr = undefined
          frist.rest = Math.max(0, frist.rest - (performance.now() - frist.seit))
        }
      }
    },

    // ---------- Umgang: Zeiger, Fokus, Tipp, Wischen ----------

    /** Am Touch-Gerät zählt der Zeiger nicht: Er bliebe dort nach einem Tipp bis zum nächsten Tipp „darauf“ */
    zeigerWechsel(ereignis: PointerEvent, darauf: boolean) {
      this.zeiger = darauf && ereignis.pointerType !== 'touch'
      this.zeitRegeln()
    },

    fokusPruefen() {
      this.fokus = wurzel(this).matches(':focus-within')
      this.zeitRegeln()
    },

    /** Beim Verlassen steht der neue Fokus noch nicht fest */
    fokusVerlassen() {
      this.$nextTick(() => this.fokusPruefen())
    },

    tippen(ereignis: Event) {
      if (this.offen || (ereignis.target as Element | null)?.closest('a, button')) return
      this.getippt = true
      this.zeitRegeln()
    },

    greifen(ereignis: PointerEvent, id: number) {
      if (ereignis.pointerType === 'mouse') return
      griff = { id, x: ereignis.clientX }
    },

    ziehen(ereignis: PointerEvent) {
      if (!griff) return
      const quer = ereignis.clientX - griff.x
      if (!this.zugId && Math.abs(quer) < 8) return
      this.zugId = griff.id
      this.zugWeg = quer
    },

    loslassen() {
      const id = this.zugId
      const weit = Math.abs(this.zugWeg) >= WISCHWEG_PX
      griff = null
      if (id && weit) {
        // Sie geht in der Richtung, in die gewischt wurde
        lagen.set(id, { ...lagen.get(id), '--zug': `${this.zugWeg * 3}px` })
        this.removeToast(id)
      }
      this.zugId = 0
      this.zugWeg = 0
    },

    // ---------- Lage im Stapel ----------

    /** Höhe einer Meldung beobachten: Text bricht um, Icons laden nach */
    messen(id: number, meldung: HTMLElement) {
      const inhalt = meldung.firstElementChild as HTMLElement | null
      if (!inhalt || typeof ResizeObserver === 'undefined') return
      new ResizeObserver(() => {
        // Ausgeblendet misst sie 0: Dann gilt die letzte Höhe
        if (inhalt.offsetHeight) this.hoehen[id] = inhalt.offsetHeight + meldung.offsetHeight - meldung.clientHeight
      }).observe(inhalt)
    },

    lage(toast: Toast): Record<string, string> {
      const reihe = this.reihe
      const stelle = reihe.findIndex((t) => t.id === toast.id)
      if (stelle < 0) return lagen.get(toast.id) ?? {}
      const hoehe = (t: Toast) => this.hoehen[t.id] ?? 0
      const davor = reihe.slice(0, stelle)
      const gilt = this.offen || stelle === 0 ? hoehe(toast) : hoehe(reihe[0])
      const lage = {
        '--weg': `${this.offen ? davor.reduce((summe, t) => summe + hoehe(t) + ABSTAND_PX, 0) : stelle * VORSTAND_PX}px`,
        '--mass': this.offen ? '1' : String(1 - Math.min(stelle, IM_STAPEL) * 0.05),
        '--hoehe': gilt ? `${gilt}px` : 'auto',
        '--zug': `${this.zugId === toast.id ? this.zugWeg : 0}px`,
        'z-index': String(100 - stelle),
      }
      lagen.set(toast.id, lage)
      return lage
    },

    /** Platz des ganzen Stapels: Der Zeiger bleibt auch zwischen zwei Meldungen „darauf“ */
    stapelhoehe(): string {
      const reihe = this.reihe
      const hoehen = reihe.map((t) => this.hoehen[t.id] ?? 0)
      const hoehe = this.offen
        ? hoehen.reduce((summe, h) => summe + h, 0) + Math.max(0, reihe.length - 1) * ABSTAND_PX
        : (hoehen[0] ?? 0) + Math.max(0, Math.min(reihe.length, IM_STAPEL) - 1) * VORSTAND_PX
      return `${hoehe}px`
    },

    /** Passt der offene Stapel nicht ins Fenster, lässt er sich scrollen */
    get ueberlang(): boolean {
      return this.offen && Number.parseFloat(this.stapelhoehe()) > window.innerHeight - RAND_OBEN_PX
    },

    /** Lage für die Darstellung: vorn, hinten (Inhalt verdeckt) oder ganz verborgen */
    platz(toast: Toast): 'vorn' | 'hinten' | 'verborgen' {
      const stelle = this.reihe.findIndex((t) => t.id === toast.id)
      if (this.offen || stelle <= 0) return 'vorn'
      return stelle < IM_STAPEL ? 'hinten' : 'verborgen'
    },

    // ---------- Schließen ----------

    /** Schließen von Hand; mit der Tastatur geht der Fokus zur nächsten Meldung statt an den Seitenanfang */
    schliessen(toast: Toast, ereignis: Event) {
      const perTastatur = (ereignis.target as Element | null)?.matches?.(':focus-visible') ?? false
      this.gelesenMelden(toast)
      this.removeToast(toast.id)
      const naechste = this.reihe[0]
      if (!perTastatur || !naechste) return
      const knopf = `[data-meldung="${naechste.id}"] button`
      this.$nextTick(() => wurzel(this).querySelector<HTMLElement>(knopf)?.focus())
    },

    alleSchliessen() {
      for (const toast of this.reihe) {
        this.gelesenMelden(toast)
        this.removeToast(toast.id)
      }
    },

    aktionFolgen(toast: Toast, aktion: ToastAktion) {
      if (aktion.gelesen) this.gelesenMelden(toast)
      this.removeToast(toast.id)
    },

    gelesenMelden(toast: Toast) {
      if (!toast.erledigt) return
      // keepalive: Die Anfrage geht auch hinaus, wenn der Klick zugleich die Seite wechselt
      void fetch(toast.erledigt, { method: 'POST', keepalive: true, headers: { 'X-CSRFToken': csrfToken() } }).catch(
        () => {},
      )
    },

    /** Ereignis `toast-erledigt`: Der gemeldete Zustand besteht nicht mehr */
    zustandErledigt(detail: { kennung?: unknown; message?: unknown }) {
      const betroffen = this.reihe.filter((t) => t.kennung && t.kennung === detail.kennung)
      for (const toast of betroffen) this.removeToast(toast.id)
      if (betroffen.length && typeof detail.message === 'string' && detail.message)
        this.addToast(detail.message, 'success')
    },

    removeToast(id: number) {
      window.clearTimeout(fristen.get(id)?.uhr)
      fristen.delete(id)
      const toast = this.toasts.find((t) => t.id === id)
      if (!toast?.visible) return
      toast.visible = false
      if (!this.reihe.length) {
        this.zeiger = false
        this.getippt = false
      }
      window.setTimeout(() => {
        this.toasts = this.toasts.filter((t) => t.id !== id)
        lagen.delete(id)
        delete this.hoehen[id]
        // Mit dem Knopf verschwindet der Fokus, ohne dass der Browser es meldet
        this.fokusPruefen()
      }, LEAVE_MS)
      this.zeitRegeln()
    },
  }
})
