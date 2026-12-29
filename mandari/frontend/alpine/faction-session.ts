/**
 * Sitzungsansicht der laufenden Fraktionssitzung (Issue #874).
 *
 * Komponenten (registriert im Editor-Bundle `frontend/editor/index.ts`):
 * - `fraktionssitzung`: Seite – aktueller TOP, Anwesenheit (ab 2200 px als Spalte), Tagesordnung am Handy, Tasten J/K,
 *   Fehlermeldungen, Einblenden des nichtöffentlichen Teils (Zustand im Store `noe`, Issues #1166, #1201)
 * - `topKopf`: Kopf des TOPs, „Mehr“ nur, wenn eine Zeile gekürzt ist
 * - `sitzungsUnterlagen`: Reiter der Unterlagen (Überlauf in „n weitere“), Schriftgröße, Pfeiltasten
 * - `unterlageAnhaengen`: Unterlage in der Sitzung anhängen (Datei, RIS-Vorlage, eigenes Dokument)
 * - `beschlussLeiste`: Stimmenzähler der Leiste unten
 * - `anwesenheitsListe`: Anwesenheit je Person mit einem Klick (vor Ort, online, entschuldigt), Sitzungsleitung und
 *   Schriftführung
 * - `topNeu`: Dialog „TOP hinzufügen“ mit Warnung, wenn es den Titel schon gibt
 * - `zustaendigAuswahl`: Personen und Personengruppen für Aufgaben (Suche und Auswahl kombiniert)
 *
 * Markup: `templates/work/faction/sitzung/`. Server-Daten per `json_script` (`fs-sitzung-config`,
 * `fs-zustaendig-config`) bzw. `data-*` am Element.
 */

import { defineComponent } from '../js/alpine/component'
import { dialogOeffnen } from '../js/alpine/csp-helfer'
import { showToast } from '../js/alpine/toast'
import { autosaveFormular } from '../js/autosave'
import { csrfTokenAktuell } from '../js/csrf'
import { readJsonScript } from '../js/json-script'
import type { NoeStore } from './noe-sichtschutz'

interface SitzungUrls {
  aktion: string
  top: string
  seite: string
  platzhalter: string
}

function urls(): SitzungUrls {
  return readJsonScript<SitzungUrls>('fs-sitzung-config') ?? { aktion: '', top: '', seite: '', platzhalter: '' }
}

// ---- Notizen vor TOP-Wechsel sichern -----------------------------------------------------------

export interface NotizenSicherung {
  /** Liefert `false`, wenn noch ungespeicherter Text im Editor steht. */
  sichern(): Promise<boolean>
}

// Alle Notiz-Editoren der Seite: die Sitzungsansicht hat einen, das Protokoll nach der Sitzung einen je TOP (Issue #1071)
const aktiveNotizen = new Set<NotizenSicherung>()

export function notizenAnmelden(notizen: NotizenSicherung): void {
  aktiveNotizen.add(notizen)
}

export function notizenAbmelden(notizen: NotizenSicherung): void {
  aktiveNotizen.delete(notizen)
}

/**
 * Ausstehende Notizen aller Editoren speichern (vor einem TOP-Wechsel oder einem Neuaufbau). Liefert, ob danach alles
 * gespeichert ist; Fehler zeigt die Notizen-Komponente selbst an.
 */
export async function notizenSichern(): Promise<boolean> {
  const ergebnisse = await Promise.all(
    [...aktiveNotizen].map(async (notizen) => {
      try {
        return (await notizen.sichern()) !== false
      } catch {
        return false
      }
    }),
  )
  return ergebnisse.every(Boolean)
}

/** Pause bis zum nächsten Versuch, wenn die Notizen vor einem Neuaufbau nicht gespeichert werden konnten */
const ERNEUT_SICHERN_MS = 2000

let sichernAngemeldet = false
/** Elemente, deren Anfrage auf das Speichern der Notizen wartet (je Element nur eine) */
const wartend = new WeakSet<Element>()

/**
 * Anfrage erst senden, wenn die Notizen gespeichert sind: Der Neuaufbau ersetzt den Editor, ungespeicherter Text wäre
 * verloren. Klappt das Speichern nicht, bleibt die Ansicht stehen und der Versuch wiederholt sich.
 */
async function erstSichern(elt: Element, senden: () => void): Promise<void> {
  if (wartend.has(elt)) return
  wartend.add(elt)
  try {
    let gemeldet = false
    while (!(await notizenSichern())) {
      if (!elt.isConnected) return
      if (!gemeldet) showToast('Die Notizen sind noch nicht gespeichert. Danach geht es von selbst weiter.', 'warning')
      gemeldet = true
      await new Promise((weiter) => window.setTimeout(weiter, ERNEUT_SICHERN_MS))
    }
    senden()
  } finally {
    wartend.delete(elt)
  }
}

/**
 * Anfragen von Elementen mit `data-top-wechsel` oder `data-sichern-vorher` erst senden, wenn alle Notizen gespeichert
 * sind (sonst lädt ein Neuaufbau den alten Stand, und das Speichern danach endet im Konflikt). Einmal je Seite.
 * Der TOP-Wechsel geht auch weiter, wenn das Speichern scheitert; der Editor versucht es dann beim Verlassen erneut.
 */
export function vorAnfragenSichern(): void {
  if (sichernAngemeldet) return
  sichernAngemeldet = true
  document.body.addEventListener('htmx:confirm', (event) => {
    const detail = (event as CustomEvent<HtmxDetail>).detail
    const elt = detail.elt
    if (!elt?.closest('[data-top-wechsel], [data-sichern-vorher]') || detail.question) return
    event.preventDefault()
    const senden = () => detail.issueRequest?.(true)
    if (elt.closest('[data-sichern-vorher]')) void erstSichern(elt, senden)
    else void notizenSichern().then(senden)
  })
}

/** POST an den Aktions-Endpunkt mit Formularwerten; liefert die Antwort (JSON oder Text). */
export async function aktion(werte: Record<string, string>, keepalive = false): Promise<Response> {
  const body = new FormData()
  for (const [key, value] of Object.entries(werte)) body.append(key, value)
  return fetch(urls().aktion, {
    method: 'POST',
    body,
    credentials: 'same-origin',
    keepalive,
    // Token aus dem Cookie zuerst: Nach einer neuen Anmeldung in einem anderen Tab ist nur das Cookie aktuell, und
    // ein wiederholtes Speichern der Notizen käme mit dem Token der offenen Seite nicht mehr an
    headers: { 'X-CSRFToken': csrfTokenAktuell(), 'X-Requested-With': 'XMLHttpRequest' },
  })
}

function tippt(target: EventTarget | null): boolean {
  const el = target instanceof HTMLElement ? target : null
  if (!el) return false
  return el.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName)
}

// ---- Seite ----------------------------------------------------------------------------------------

interface HtmxDetail {
  elt?: Element
  target?: Element
  xhr?: XMLHttpRequest
  issueRequest?: (skip: boolean) => void
  question?: string
}

/** Ab dieser Breite steht die Anwesenheit als eigene Spalte rechts (Prototyp Fassung 2), darunter klappt sie auf */
const BREIT = '(min-width: 2200px)'
/** Unterlagen ausgeblendet und ihre Breite in Prozent der Arbeitsfläche, für alle Sitzungen im Browser (Issue #1289) */
const UNT_ZU_KEY = 'fs-unterlagen-zu'
const UNT_BREITE_KEY = 'fs-unterlagen-breite'
const UNT_MIN = 25
const UNT_MAX = 70
const UNT_STANDARD = 46

function untBreiteBegrenzt(wert: number): number {
  return Math.round(Math.max(UNT_MIN, Math.min(UNT_MAX, wert)) * 10) / 10
}

function gespeicherteUntBreite(): number {
  const wert = Number(window.localStorage.getItem(UNT_BREITE_KEY))
  return Number.isFinite(wert) && wert > 0 ? untBreiteBegrenzt(wert) : UNT_STANDARD
}

// ---- Sichtschutz für den nichtöffentlichen Teil (Issues #1166, #1201) ------------------------------
//
// Titel, Beschreibung und Inhalte nichtöffentlicher TOPs sind verdeckt, bis jemand Nichtöffentliches aktiv einblendet.
// Der Zustand gilt für ganz Work (Alpine-Store `noe`, frontend/alpine/noe-sichtschutz.ts): Die Schalter der
// Sitzungsansicht schalten denselben Zustand wie der Knopf in der Kopfleiste.

function noeStore(stores: Record<string | symbol, unknown>): NoeStore {
  return stores.noe as NoeStore
}

export const fraktionssitzung = defineComponent(() => ({
  aktuell: '',
  anwesenheitOffen: false,
  tagesordnungOffen: false,
  breit: false,
  /** Unterlagen ausgeblendet: Protokoll über die ganze Breite (Issue #1289) */
  unterlagenZu: false,
  /** Breite der Unterlagen in Prozent der Arbeitsfläche (Trenner) */
  untBreite: UNT_STANDARD,

  /** Breite der Unterlagen als ganze Zahl (aria-valuenow des Trenners) */
  get untBreiteGerundet(): number {
    return Math.round(this.untBreite)
  },

  init() {
    this.aktuell = this.$el.dataset.aktuell ?? ''
    this.unterlagenZu = window.localStorage.getItem(UNT_ZU_KEY) === '1'
    this.untBreite = gespeicherteUntBreite()
    const breite = window.matchMedia(BREIT)
    this.breit = breite.matches
    breite.addEventListener('change', (event) => {
      this.breit = event.matches
    })
    const body = document.body
    // Vor einem TOP-Wechsel (und vor Aktionen, die den TOP neu aufbauen) die Notizen speichern
    vorAnfragenSichern()
    // Neuer TOP: aktuellen TOP merken, Blatt am Handy schließen, Überschrift fokussieren
    body.addEventListener('htmx:afterSwap', (event) => {
      const target = (event as CustomEvent<HtmxDetail>).detail.target
      if (!(target instanceof HTMLElement) || target.id !== 'fs-fokus') return
      const neu = document.getElementById('fs-fokus')
      if (neu?.dataset.top && neu.dataset.top !== this.aktuell) {
        this.aktuell = neu.dataset.top
        this.tagesordnungOffen = false
        document.getElementById('fs-top-titel')?.focus({ preventScroll: true })
      }
    })
    // Feste Fehlermeldungen des Servers (4xx) als Hinweis zeigen; 5xx meldet htmx-setup.ts
    body.addEventListener('htmx:responseError', (event) => {
      const xhr = (event as CustomEvent<HtmxDetail>).detail.xhr
      // Automatisches Speichern im Panel des TOPs erklärt den Fehler dort selbst (autosave-anzeige.ts)
      if (!xhr || xhr.status >= 500 || autosaveFormular(event)) return
      // Sätze des Servers kommen als text/plain (etwa „enthält Unterpunkte, die Sie nicht sehen dürfen“)
      const satz = (xhr.getResponseHeader('Content-Type') ?? '').startsWith('text/plain') ? xhr.responseText.trim() : ''
      const text = xhr.status === 403 ? satz || 'Dafür fehlt Ihnen die Berechtigung.' : xhr.responseText
      showToast(text && text.length < 200 ? text : 'Die Aktion war nicht möglich.', 'error')
    })
  },

  istAktuell(id: string | undefined): boolean {
    return !!id && id === this.aktuell
  },

  // ---------- Arbeitsfläche: Unterlagen und Protokoll (Issue #1289) ----------

  unterlagenUmschalten() {
    this.unterlagenZu = !this.unterlagenZu
    window.localStorage.setItem(UNT_ZU_KEY, this.unterlagenZu ? '1' : '0')
    // Der Fokus bleibt bei einem sichtbaren Knopf: nach dem Ausblenden „Unterlagen (n)“, nach dem Einblenden der Trenner
    this.$nextTick(() => {
      const ziel = this.unterlagenZu ? '[data-testid="fs-unterlagen-einblenden"]' : '[data-testid="fs-trenner"]'
      document.querySelector<HTMLElement>(ziel)?.focus({ preventScroll: true })
    })
  },

  untBreiteSetzen(wert: number, speichern = true) {
    this.untBreite = untBreiteBegrenzt(wert)
    if (speichern) window.localStorage.setItem(UNT_BREITE_KEY, String(this.untBreite))
  },

  /** Trenner ziehen: Breite folgt dem Zeiger, gespeichert beim Loslassen */
  trennerGreifen(event: PointerEvent) {
    const trenner = event.currentTarget instanceof HTMLElement ? event.currentTarget : null
    const flaeche = trenner?.closest<HTMLElement>('.fs-arbeit')
    if (!trenner || !flaeche || event.button !== 0) return
    event.preventDefault()
    trenner.focus({ preventScroll: true })
    trenner.setPointerCapture(event.pointerId)
    const rahmen = flaeche.getBoundingClientRect()
    document.body.classList.add('fs-trennt')
    const bewegen = (e: PointerEvent) => this.untBreiteSetzen(((e.clientX - rahmen.left) / rahmen.width) * 100, false)
    const loslassen = () => {
      trenner.removeEventListener('pointermove', bewegen)
      trenner.removeEventListener('pointerup', loslassen)
      trenner.removeEventListener('pointercancel', loslassen)
      document.body.classList.remove('fs-trennt')
      this.untBreiteSetzen(this.untBreite)
    }
    trenner.addEventListener('pointermove', bewegen)
    trenner.addEventListener('pointerup', loslassen)
    trenner.addEventListener('pointercancel', loslassen)
  },

  /** Pfeil links und rechts: 2 Prozentpunkte, Pos1 und Ende: schmalste und breiteste Fassung */
  trennerTaste(event: KeyboardEvent) {
    const schritte: Record<string, number> = {
      ArrowLeft: this.untBreite - 2,
      ArrowRight: this.untBreite + 2,
      Home: UNT_MIN,
      End: UNT_MAX,
    }
    const wert = schritte[event.key]
    if (wert === undefined) return
    event.preventDefault()
    this.untBreiteSetzen(wert)
  },

  trennerZurueck() {
    this.untBreiteSetzen(UNT_STANDARD)
  },

  anwesenheitUmschalten() {
    this.anwesenheitOffen = !this.anwesenheitOffen
  },

  /** Klick außerhalb der Anwesenheit schließt sie – außer auf den Knopf im Kopf, der sie umschaltet. */
  anwesenheitAussen(event: Event) {
    const ziel = event.target instanceof Element ? event.target : null
    if (ziel?.closest('[aria-controls="fs-anwesenheit"]')) return
    this.anwesenheitOffen = false
  },

  schliessen() {
    this.anwesenheitOffen = false
    this.tagesordnungOffen = false
  },

  /** J: nächster TOP, K: voriger TOP (nicht beim Schreiben) */
  taste(event: KeyboardEvent) {
    if (event.altKey || event.ctrlKey || event.metaKey || tippt(event.target)) return
    // Offener Dialog (etwa „TOP hinzufügen“): kein TOP-Wechsel dahinter, sonst ginge die Auswahl im Dialog verloren;
    // ebenso im Panel des TOPs und unter „Sitzung bearbeiten“ (Fokus liegt darin)
    if (document.querySelector('dialog[open]')) return
    if (event.target instanceof Element && event.target.closest('[role="dialog"]')) return
    const richtung =
      event.key === 'j' || event.key === 'J' ? 'nach' : event.key === 'k' || event.key === 'K' ? 'vor' : ''
    if (!richtung) return
    const link = document.querySelector<HTMLElement>(`#fs-unten [data-nav="${richtung}"]`)
    if (link) {
      event.preventDefault()
      link.click()
    }
  },

  /** „Unterpunkt“ im Panel des TOPs: der Dialog „TOP hinzufügen“ mit diesem TOP als Auswahl (Issue #1773) */
  unterpunktHinzufuegen(detail: { parent_id?: string }) {
    const auswahl = document.getElementById('fs-top-neu-unter')
    if (auswahl instanceof HTMLSelectElement) auswahl.value = detail.parent_id ?? ''
    dialogOeffnen('fs-top-neu', 'fs-top-neu-titel')
  },

  /** Knopf in der Abdeckung: einblenden; die Abdeckung verschwindet, der Fokus geht auf die Überschrift des TOPs */
  noeEinblenden() {
    noeStore(this.$store).einblenden()
    this.$nextTick(() => document.getElementById('fs-top-titel')?.focus({ preventScroll: true }))
  },

  /** Kurzinfo eines Links zu einem NÖ-TOP: mit Titel nur, wenn Nichtöffentliches eingeblendet ist */
  noeTitel(el: HTMLElement): string {
    return (noeStore(this.$store).sichtbar ? el.dataset.noeTitel : el.dataset.noeKurz) ?? ''
  },
}))

// ---- Kopf des TOPs --------------------------------------------------------------------------------

export const topKopf = defineComponent(() => {
  let beobachter: ResizeObserver | null = null
  let wurzel: HTMLElement | null = null
  return {
    offen: false,
    gekuerzt: false,
    init() {
      wurzel = this.$el
      const messen = () => {
        const zeilen = wurzel ? Array.from(wurzel.querySelectorAll<HTMLElement>('.fs-top-zeile2, .wf-verlauf li')) : []
        this.gekuerzt = zeilen.some((el) => el.scrollWidth > el.clientWidth + 1)
      }
      beobachter = new ResizeObserver(messen)
      beobachter.observe(this.$el)
      this.$nextTick(messen)
    },
    destroy() {
      beobachter?.disconnect()
    },
  }
})

// ---- Unterlagen -------------------------------------------------------------------------------------

const SCHRIFT_KEY = 'fs-dok-groesse'

interface WeitereUnterlage {
  schluessel: string
  titel: string
}

/** Von hinten Reiter verstecken, bis die Zeile nicht mehr überläuft; der gewählte Reiter bleibt sichtbar. */
function kuerzen(liste: HTMLElement, reiter: HTMLElement[], gewaehlt: string, versteckt: WeitereUnterlage[]): void {
  for (let i = reiter.length - 1; i >= 0 && liste.scrollWidth > liste.clientWidth + 1; i--) {
    const r = reiter[i]
    if (r.hidden || r.dataset.schluessel === gewaehlt) continue
    r.hidden = true
    versteckt.unshift({ schluessel: r.dataset.schluessel ?? '', titel: r.dataset.titel ?? '' })
  }
}

export const sitzungsUnterlagen = defineComponent(() => {
  let beobachter: ResizeObserver | null = null
  let reiterListe: HTMLElement | null = null
  return {
    gewaehlt: '',
    weitere: [] as WeitereUnterlage[],
    weitereOffen: false,
    groesse: 0,

    init() {
      this.gewaehlt = this.$el.dataset.aktiv ?? ''
      reiterListe = this.$refs.reiter ?? null
      const gespeichert = Number(window.localStorage.getItem(SCHRIFT_KEY) ?? '0')
      this.groesse = Number.isFinite(gespeichert) ? Math.max(-2, Math.min(4, gespeichert)) : 0
      this.anwenden()
      beobachter = new ResizeObserver(() => this.messen())
      if (reiterListe?.parentElement) beobachter.observe(reiterListe.parentElement)
      this.$nextTick(() => this.messen())
    },

    destroy() {
      beobachter?.disconnect()
    },

    istGewaehlt(schluessel: string | undefined): boolean {
      return !!schluessel && schluessel === this.gewaehlt
    },

    waehle(schluessel: string | undefined) {
      if (!schluessel) return
      this.gewaehlt = schluessel
      this.weitereOffen = false
      this.$nextTick(() => this.messen())
    },

    /** Reiter aus „n weitere“ wählen: denselben Knopf auslösen (lädt den Inhalt per HTMX) */
    zeige(schluessel: string) {
      const knopf = reiterListe?.querySelector<HTMLElement>(`[data-schluessel="${CSS.escape(schluessel)}"]`)
      knopf?.click()
    },

    /** Reiter, die nicht in die Zeile passen, ins Menü „n weitere“; der gewählte bleibt sichtbar. */
    messen() {
      const liste = reiterListe
      if (!liste) return
      const reiter = Array.from(liste.querySelectorAll<HTMLElement>('[role="tab"]'))
      for (const r of reiter) r.hidden = false
      const versteckt: WeitereUnterlage[] = []
      kuerzen(liste, reiter, this.gewaehlt, versteckt)
      this.weitere = versteckt
      // Der Knopf „n weitere“ erscheint erst nach Alpines Aktualisierung und nimmt der Zeile Platz: im nächsten
      // Frame noch einmal kürzen, sonst würde der letzte sichtbare Reiter abgeschnitten
      window.requestAnimationFrame(() => {
        const vorher = versteckt.length
        kuerzen(liste, reiter, this.gewaehlt, versteckt)
        if (versteckt.length !== vorher) this.weitere = [...versteckt]
      })
    },

    schrift(schritt: number) {
      this.groesse = Math.max(-2, Math.min(4, this.groesse + schritt))
      window.localStorage.setItem(SCHRIFT_KEY, String(this.groesse))
      this.anwenden()
    },

    anwenden() {
      const seite = reiterListe?.closest<HTMLElement>('.fs-sitzung')
      seite?.style.setProperty('--fs-dok-plus', `${this.groesse}px`)
    },

    /** Pfeiltasten, Pos1 und Ende wechseln zwischen den sichtbaren Reitern (ARIA-Reiter) */
    reiterTaste(event: KeyboardEvent) {
      if (!reiterListe || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
      const sichtbar = Array.from(reiterListe.querySelectorAll<HTMLElement>('[role="tab"]')).filter((r) => !r.hidden)
      const jetzt = sichtbar.findIndex((r) => r.dataset.schluessel === this.gewaehlt)
      let ziel = jetzt
      if (event.key === 'ArrowLeft') ziel = jetzt <= 0 ? sichtbar.length - 1 : jetzt - 1
      if (event.key === 'ArrowRight') ziel = jetzt >= sichtbar.length - 1 ? 0 : jetzt + 1
      if (event.key === 'Home') ziel = 0
      if (event.key === 'End') ziel = sichtbar.length - 1
      event.preventDefault()
      sichtbar[ziel]?.focus()
      sichtbar[ziel]?.click()
    },
  }
})

interface Treffer {
  id: string
  titel: string
  nummer?: string
  art?: string
  datum?: string
}

type AnhangArt = '' | 'datei' | 'vorlage' | 'dokument'

export const unterlageAnhaengen = defineComponent(() => {
  let item = ''
  let ziel = 'unterlagen'
  let anfrage = 0
  return {
    menue: false,
    dialog: '' as AnhangArt,
    suche: '',
    treffer: [] as Treffer[],
    hinweis: '',

    init() {
      item = this.$el.dataset.item ?? ''
      ziel = this.$el.dataset.ziel ?? 'unterlagen'
    },

    /** Für c-ui.alpine-modal: offen, solange eine Art gewählt ist; Escape und Klick daneben schließen */
    get dialogOffen(): boolean {
      return this.dialog !== ''
    },
    set dialogOffen(offen: boolean) {
      if (!offen) this.dialog = ''
    },

    titel(): string {
      if (this.dialog === 'datei') return 'Datei hochladen'
      if (this.dialog === 'vorlage') return 'RIS-Vorlage verknüpfen'
      return 'Eigenes Dokument verknüpfen'
    },

    oeffne(art: AnhangArt) {
      this.menue = false
      this.dialog = art
      this.suche = ''
      this.treffer = []
      this.hinweis = art === 'vorlage' ? 'Geben Sie mindestens zwei Zeichen ein.' : ''
      if (art === 'dokument') void this.suchen()
    },

    async suchen() {
      const art = this.dialog
      if (art !== 'vorlage' && art !== 'dokument') return
      const text = this.suche.trim()
      if (art === 'vorlage' && text.length < 2) {
        this.treffer = []
        this.hinweis = 'Geben Sie mindestens zwei Zeichen ein.'
        return
      }
      const nummer = ++anfrage
      const res = await aktion({ action: `${art}_suchen`, item_id: item, q: text })
      if (nummer !== anfrage) return
      const daten = res.ok ? ((await res.json()) as { treffer?: Treffer[] }) : { treffer: [] }
      this.treffer = daten.treffer ?? []
      this.hinweis = this.treffer.length ? '' : 'Keine Treffer.'
    },

    async verknuepfen(id: string) {
      const art = this.dialog
      if (art !== 'vorlage' && art !== 'dokument') return
      this.dialog = ''
      if (ziel === 'fokus') await notizenSichern()
      const werte: Record<string, string> = { action: art, item_id: item, ziel }
      werte[art === 'vorlage' ? 'paper_id' : 'motion_id'] = id
      void window.htmx.ajax('post', urls().aktion, {
        target: ziel === 'fokus' ? '#fs-fokus' : '#fs-unterlagen',
        swap: 'outerHTML',
        values: werte,
      })
    },
  }
})

// ---- Beschluss und Anwesenheit ---------------------------------------------------------------------

type Stimme = 'ja' | 'nein' | 'enthaltung'

export const beschlussLeiste = defineComponent(() => ({
  offen: false,
  stimmen: { ja: 0, nein: 0, enthaltung: 0 } as Record<Stimme, number>,

  init() {
    const d = this.$el.dataset
    this.stimmen = { ja: Number(d.ja) || 0, nein: Number(d.nein) || 0, enthaltung: Number(d.enthaltung) || 0 }
  },

  plus(feld: Stimme) {
    this.stimmen[feld] = Math.min(999, (this.stimmen[feld] || 0) + 1)
  },

  minus(feld: Stimme) {
    this.stimmen[feld] = Math.max(0, (this.stimmen[feld] || 0) - 1)
  },
}))

/** Nach dem Austausch der Anwesenheit den Fokus auf dasselbe Bedienelement zurücksetzen (Tastaturbedienung) */
let fokusNachAustausch = ''
/**
 * Die Liste ist ihr eigener Rollbereich und kommt nach jedem Klick neu vom Server: ohne das Merken spränge sie an den
 * Anfang, und wer weiter unten steht, müsste nach jeder Person neu suchen (Issue #1436).
 */
let rollstandNachAustausch = 0

export const anwesenheitsListe = defineComponent(() => ({
  init() {
    const auswahl = fokusNachAustausch
    const rollstand = rollstandNachAustausch
    fokusNachAustausch = ''
    rollstandNachAustausch = 0
    if (!auswahl && !rollstand) return
    // Erst nach dem Aufbau: Beim Einfügen ist die Liste noch verborgen (x-cloak, x-show), focus() ginge sonst ins
    // Leere und der Rollstand ließe sich nicht setzen. Vor dem nächsten Bild, also ohne sichtbaren Sprung.
    const liste = this.$el
    window.requestAnimationFrame(() => {
      if (rollstand) liste.scrollTop = rollstand
      if (auswahl) liste.querySelector<HTMLElement>(auswahl)?.focus({ preventScroll: true })
    })
  },

  senden(werte: Record<string, string>) {
    const aktiv = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const id = aktiv?.dataset.id
    const mitglied = aktiv?.dataset.mitglied
    const wahl = aktiv?.dataset.wahl ? `[data-wahl="${CSS.escape(aktiv.dataset.wahl)}"]` : ''
    if (id) {
      const feld = aktiv?.dataset.feld ? `[data-feld="${CSS.escape(aktiv.dataset.feld)}"]` : ''
      fokusNachAustausch = `${aktiv?.tagName.toLowerCase()}[data-id="${CSS.escape(id)}"]${wahl}${feld}`
    } else if (mitglied) {
      // Mitglied ohne Einladung: Nach dem Eintragen steht es mit neuer Kennung in seiner Gruppe
      fokusNachAustausch = `button[data-mitglied="${CSS.escape(mitglied)}"]${wahl}`
    } else if (aktiv?.dataset.feld) {
      fokusNachAustausch = `select[data-feld="${CSS.escape(aktiv.dataset.feld)}"]`
    }
    void window.htmx.ajax('post', urls().aktion, { target: '#fs-anwesenheit', swap: 'outerHTML', values: werte })
  },

  /**
   * Unmittelbar vor dem Austausch der Liste (`htmx:beforeSwap`, auch nach „Gast hinzufügen“): wo sie gerade steht.
   * Nicht schon beim Absenden, sonst zöge eine späte Antwort die Liste dorthin zurück, wo sie beim Klick stand.
   */
  rollstandMerken() {
    rollstandNachAustausch = (this.$root as HTMLElement).scrollTop
  },

  /**
   * Ein Klick je Person (Issue #1166): „vor Ort“ und „online“ setzen anwesend samt Teilnahmeart, „entschuldigt“ den
   * Status; ein Klick auf die schon gewählte Angabe setzt auf abwesend. Mitglieder ohne Einladung (`data-mitglied`
   * ohne `data-id`, Issue #1436) trägt derselbe Klick in die Anwesenheit ein.
   */
  waehlen(el: HTMLElement) {
    const id = el.dataset.id ?? ''
    const mitglied = el.dataset.mitglied ?? ''
    const wahl = el.dataset.wahl ?? ''
    if ((!id && !mitglied) || !wahl) return
    let werte: Record<string, string>
    if (el.getAttribute('aria-pressed') === 'true') werte = { status: 'absent' }
    else if (wahl === 'excused') werte = { status: 'excused' }
    else werte = { status: 'present', participation_type: wahl }
    this.senden({ action: 'anwesenheit', ...(id ? { attendance_id: id } : { membership_id: mitglied }), ...werte })
  },

  rolle(el: HTMLSelectElement) {
    const feld = el.dataset.feld ?? ''
    if (!feld) return
    this.senden({ action: 'rollen', [feld]: el.value })
  },
}))

// ---- TOP hinzufügen: Warnung bei gleichem Titel -------------------------------------------------------

interface AntwortDetail {
  xhr?: XMLHttpRequest
}

/**
 * Dialog „TOP hinzufügen“ (Issue #1436): Gibt es den Titel schon, antwortet der Server mit 409 und der Kennung
 * `X-Top-Doppelt`. Der Dialog bleibt dann offen und zeigt die Warnung; „Trotzdem hinzufügen“ sendet erneut mit
 * `doppelt=1`. Jede andere Antwort schließt den Dialog wie bisher vor dem Austausch, damit der Fokus auf den neuen
 * TOP gehen kann; nach Erfolg ist das Formular leer, nach einem Fehler bleiben die Eingaben für die Meldung stehen.
 */
export const topNeu = defineComponent(() => ({
  doppelt: '',
  /** Titel der laufenden Anfrage: Die Warnung gilt nur ihm, das Feld bleibt währenddessen bearbeitbar */
  gesendet: '',

  titel(): string {
    return (this.$root as HTMLElement).querySelector<HTMLInputElement>('input[name="title"]')?.value ?? ''
  },

  merken() {
    this.gesendet = this.titel()
  },

  antwort(event: Event) {
    const xhr = (event as CustomEvent<AntwortDetail>).detail?.xhr
    if (!xhr) return
    if (xhr.status === 409 && xhr.getResponseHeader('X-Top-Doppelt')) {
      // htmx verarbeitet die Antwort nicht weiter: kein Austausch, keine Fehlermeldung, die Warnung steht im Dialog
      event.preventDefault()
      // Wurde der Titel inzwischen geändert, gehört die Warnung nicht mehr zu ihm: Der nächste Versuch prüft neu
      this.doppelt = this.titel() === this.gesendet ? xhr.responseText : ''
      return
    }
    const formular = this.$root as HTMLFormElement
    formular.closest('dialog')?.close()
    if (xhr.status < 400) {
      formular.reset()
      this.doppelt = ''
    }
  },
}))

// ---- Zuständig: Personen und Gruppen -----------------------------------------------------------------

interface Option {
  id: string
  name: string
  art?: string
  anzahl?: number
}

interface Auswahl {
  id: string
  name: string
  anzeige: string
  gruppe: boolean
}

interface ZustaendigConfig {
  personen: Option[]
  gruppen: Option[]
}

export const zustaendigAuswahl = defineComponent(() => {
  const config = readJsonScript<ZustaendigConfig>('fs-zustaendig-config') ?? { personen: [], gruppen: [] }
  const passt = (name: string, suche: string) => !suche || name.toLocaleLowerCase('de').includes(suche)
  return {
    suche: '',
    offen: false,
    aktiv: -1,
    wahl: [] as Auswahl[],

    gefilterteGruppen(): Option[] {
      const q = this.suche.trim().toLocaleLowerCase('de')
      return config.gruppen.filter((g) => passt(g.name, q))
    },

    gefiltertePersonen(): Option[] {
      const q = this.suche.trim().toLocaleLowerCase('de')
      return config.personen.filter((p) => passt(p.name, q))
    },

    alle(): Option[] {
      return [...this.gefilterteGruppen(), ...this.gefiltertePersonen()]
    },

    istGewaehlt(id: string): boolean {
      return this.wahl.some((w) => w.id === id)
    },

    umschalten(o: Option) {
      if (this.istGewaehlt(o.id)) {
        this.entferne(o.id)
        return
      }
      const gruppe = config.gruppen.some((g) => g.id === o.id)
      this.wahl.push({ id: o.id, name: o.name, gruppe, anzeige: gruppe ? `${o.name} (${o.anzahl ?? 0})` : o.name })
      this.suche = ''
    },

    entferne(id: string) {
      this.wahl = this.wahl.filter((w) => w.id !== id)
    },

    oeffne() {
      this.offen = true
      if (this.aktiv >= this.alle().length) this.aktiv = -1
    },

    schliessen() {
      this.offen = false
      this.aktiv = -1
    },

    taste(event: KeyboardEvent) {
      const optionen = this.alle()
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault()
        this.offen = true
        const schritt = event.key === 'ArrowDown' ? 1 : -1
        this.aktiv = optionen.length ? (this.aktiv + schritt + optionen.length) % optionen.length : -1
      } else if (event.key === 'Enter' && this.offen && this.aktiv >= 0 && optionen[this.aktiv]) {
        event.preventDefault()
        this.umschalten(optionen[this.aktiv])
      } else if (event.key === 'Escape' && this.offen) {
        event.stopPropagation()
        this.schliessen()
      } else if (event.key === 'Backspace' && !this.suche && this.wahl.length) {
        this.wahl = this.wahl.slice(0, -1)
      }
    },
  }
})
