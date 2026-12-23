/**
 * Neuer Rahmen von Work (Issue #852, templates/work/base_work_neu.html): Dunkelmodus, schmale Seitenleiste,
 * Raum-Dialog, Blatt „Mehr“ am Handy, Suche mit Strg+K, Tastaturkürzel, Glocke und Personenmenü. Vorher Inline-Objekte im Layout
 * (templates/work/base_work_alt.html); die Engineering Standards verlangen Alpine.data() in frontend/.
 *
 * Markup: `<html x-data="workRahmen" data-rahmen="neu">`. Dialoge und Blätter sind modal: Escape schließt sie, der
 * Fokus kehrt auf den auslösenden Knopf zurück (Fokusfalle per x-trap im Markup).
 */

import { defineComponent } from '../js/alpine/component'
import { csrfToken } from '../js/csrf'
import { EREIGNIS, echtzeitVerbunden } from '../js/echtzeit'
import { dokumentAnsichtZustand } from './dokument-ansicht'

/** Abstand der Abfrage ungelesener Benachrichtigungen (wie im bisherigen Rahmen). */
export const GLOCKE_INTERVALL_MS = 30_000
/** So lange gleitet die Leiste nach einem Klick höchstens; danach gelten Änderungen wieder sofort. */
const LEISTE_GLEITET_MS = 300

function lesen(key: string): string | null {
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

function schreiben(key: string, value: string): void {
  try {
    localStorage.setItem(key, value)
  } catch {
    // Speicher gesperrt (privater Modus): die Einstellung wirkt dann nur auf dieser Seite
  }
}

/** Ctrl+K bzw. ⌘K: öffnet die Suche, auch wenn gerade ein Feld den Fokus hat. */
export function istSuchKuerzel(event: KeyboardEvent): boolean {
  return (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === 'k'
}

/**
 * Darf ein Kürzel aus einem einzelnen Zeichen gelten (Issue #1492)? Nicht mit Strg, Alt oder ⌘, nicht während einer
 * Eingabe (Felder, Editor, Auswahllisten) und nicht in Dialogen und Menüs: Dort gehört jede Taste dem Inhalt.
 */
export function kuerzelErlaubt(event: KeyboardEvent): boolean {
  if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey || event.isComposing) return false
  const ziel = event.target
  if (!(ziel instanceof Element)) return true
  return !ziel.closest(
    'input, textarea, select, [contenteditable], [role="textbox"], [role="dialog"], [role="menu"], [role="listbox"]',
  )
}

/**
 * Liegt gerade etwas über der Seite? Dialoge (auch ohne Fokus darin), der Bestätigungsdialog und die Dokumentvorschau
 * (beide mit `data-ueberlagerung`). Dann ruhen die Kürzel, gleich welches Element den Fokus hat.
 */
export function ueberlagerungOffen(wurzel: ParentNode = document): boolean {
  for (const element of wurzel.querySelectorAll<HTMLElement>('[role="dialog"], [data-ueberlagerung]')) {
    if (element.getClientRects().length > 0) return true
  }
  return false
}

/** Stelle des Bereichs in der Seitenleiste zu einer Zifferntaste („1“ ist der erste), sonst null. */
export function bereichZurTaste(taste: string, anzahl: number): number | null {
  if (!/^[1-9]$/.test(taste)) return null
  const stelle = Number(taste) - 1
  return stelle < anzahl ? stelle : null
}

function fokusZurueck(element: HTMLElement | null): void {
  if (element && document.contains(element)) element.focus()
}

export const workRahmen = defineComponent(() => ({
  darkMode: lesen('darkMode') === 'true',
  /** Seitenleiste eingeklappt (gleicher Schlüssel wie im bisherigen Rahmen, die Wahl bleibt erhalten) */
  leisteSchmal: lesen('sidebarCollapsed') === 'true',
  mehrOffen: false,
  raumOffen: false,
  _raumAusloeser: null as HTMLElement | null,
  /** Übersicht der Tastaturkürzel (templates/work/rahmen/_kuerzel_dialog.html) */
  kuerzelOffen: false,
  /** Kürzel aus einem einzelnen Zeichen; abschaltbar in der Übersicht, gemerkt je Browser (WCAG 2.1.4) */
  kuerzelAn: lesen('workKuerzelAus') !== 'true',
  _kuerzelAusloeser: null as HTMLElement | null,
  ...dokumentAnsichtZustand({ quelle: false }),

  init() {
    const html = this.$el as HTMLElement
    html.dataset.leiste = this.leisteSchmal ? 'schmal' : 'breit'
    this.$watch('darkMode', (value: boolean) => schreiben('darkMode', String(value)))
    this.$watch('leisteSchmal', (value: boolean) => {
      html.dataset.leiste = value ? 'schmal' : 'breit'
      schreiben('sidebarCollapsed', String(value))
    })
    this.$watch('kuerzelAn', (value: boolean) => schreiben('workKuerzelAus', String(!value)))
    window.addEventListener('keydown', (event: KeyboardEvent) => {
      if (!istSuchKuerzel(event)) {
        this.kuerzel(event)
        return
      }
      event.preventDefault()
      this.sucheOeffnen()
    })
  },

  /** Kürzel aus einem Zeichen: „?“ Übersicht, „/“ Suche, „n“ Neu, Ziffern für die Bereiche der Seitenleiste. */
  kuerzel(event: KeyboardEvent) {
    // Nur wo es die Übersicht gibt (Work): Der Sitzungsdienst nutzt denselben Rahmen ohne diese Kürzel
    if (!document.getElementById('kuerzel-dialog')) return
    if (!kuerzelErlaubt(event) || ueberlagerungOffen()) return
    // Solange der Bereich „Neu“ offen ist, gehört die Tastatur ihm (Tab wechselt, Escape schließt)
    if (document.querySelector('[aria-controls="neu-menue"][aria-expanded="true"]')) return
    // Die Übersicht öffnet sich immer: Dort lassen sich die Kürzel wieder einschalten
    if (event.key === '?') {
      event.preventDefault()
      this.kuerzelOeffnen()
      return
    }
    if (!this.kuerzelAn) return
    if (event.key === '/') {
      event.preventDefault()
      this.sucheOeffnen()
      return
    }
    if (event.key.toLowerCase() === 'n' && !event.shiftKey) {
      const knopf = document.querySelector<HTMLElement>('[aria-controls="neu-menue"]')
      if (!knopf || knopf.offsetParent === null) return
      event.preventDefault()
      knopf.click()
      return
    }
    const bereiche = document.querySelectorAll<HTMLAnchorElement>(
      '#work-navigation nav[aria-label="Bereiche"] > ul > li > a',
    )
    const stelle = bereichZurTaste(event.key, bereiche.length)
    if (stelle === null) return
    event.preventDefault()
    bereiche[stelle].click()
  },

  kuerzelOeffnen(ausloeser?: HTMLElement) {
    this._kuerzelAusloeser = ausloeser ?? (document.activeElement as HTMLElement | null)
    this.kuerzelOffen = true
  },

  kuerzelSchliessen() {
    if (!this.kuerzelOffen) return
    this.kuerzelOffen = false
    const ausloeser = this._kuerzelAusloeser
    this.$nextTick(() => fokusZurueck(ausloeser))
  },

  /** Leiste schmal oder breit; nur jetzt gleitet sie (static/css/bewegung.css), beim Laden steht sie sofort richtig. */
  leisteUmschalten() {
    const html = document.documentElement
    html.dataset.leisteGleitet = ''
    window.setTimeout(() => delete html.dataset.leisteGleitet, LEISTE_GLEITET_MS)
    this.leisteSchmal = !this.leisteSchmal
  },

  /** Suchfeld der Kopfzeile fokussieren; am Handy (Feld verborgen) zur Suchseite wechseln. */
  sucheOeffnen() {
    const feld = document.getElementById('kopf-suche') as HTMLInputElement | null
    if (feld && feld.offsetParent !== null) {
      feld.focus()
      feld.select()
      return
    }
    const ziel = feld?.form?.action
    if (ziel) window.location.assign(ziel)
  },

  openMehr() {
    this.mehrOffen = true
  },

  /** Schließt das Blatt „Mehr“ und gibt den Fokus an den Knopf in der Leiste zurück. */
  closeMehr() {
    if (!this.mehrOffen) return
    this.mehrOffen = false
    this.$nextTick(() => fokusZurueck((this.$refs.mehrButton as HTMLElement | undefined) ?? null))
  },

  /** Raum wechseln; aus dem Blatt „Mehr“ heraus erst das Blatt schließen, sonst liegen zwei Dialoge übereinander. */
  raumOeffnen(ausloeser?: HTMLElement) {
    this._raumAusloeser = ausloeser ?? (document.activeElement as HTMLElement | null)
    if (this.mehrOffen) {
      this.mehrOffen = false
      this._raumAusloeser = (this.$refs.mehrButton as HTMLElement | undefined) ?? this._raumAusloeser
    }
    this.raumOffen = true
  },

  raumSchliessen() {
    if (!this.raumOffen) return
    this.raumOffen = false
    const ausloeser = this._raumAusloeser
    this.$nextTick(() => fokusZurueck(ausloeser))
  },
}))

/** Speicherschlüssel einer aufklappbaren Gruppe der Seitenleiste (z. B. „Recherche“). */
export function gruppenSchluessel(gruppe: string): string {
  return `workLeisteGruppe:${gruppe}`
}

/**
 * Ob eine Gruppe der Seitenleiste offen ist: auf ihren eigenen Seiten immer (``serverOffen``), sonst so, wie die
 * Person sie zuletzt auf- oder zugeklappt hat (Standard zu, damit die Leiste kompakt bleibt).
 */
export function gruppeOffen(serverOffen: boolean, gespeichert: string | null): boolean {
  return serverOffen || gespeichert === 'true'
}

/**
 * Aufklappbare Gruppe der Seitenleiste (templates/work/rahmen/_leiste.html): Unterpunkte der Recherche.
 * Markup: `<li x-data="workGruppe" data-gruppe="recherche" data-offen="true|false">` mit Knopf (aria-expanded) und Liste.
 */
export const workGruppe = defineComponent(() => ({
  offen: false,
  _schluessel: '',

  init() {
    const daten = (this.$el as HTMLElement).dataset
    this._schluessel = gruppenSchluessel(daten.gruppe ?? '')
    this.offen = gruppeOffen(daten.offen === 'true', lesen(this._schluessel))
  },

  umschalten() {
    this.offen = !this.offen
    schreiben(this._schluessel, String(this.offen))
  },
}))

/** Zahl an der Navigation: leer bei null, ab hundert „99+“ (die Marke bleibt schmal). */
export function zaehlerText(zahl: number): string {
  if (!Number.isFinite(zahl) || zahl <= 0) return ''
  return zahl > 99 ? '99+' : String(Math.trunc(zahl))
}

/**
 * Zahlen an der Navigation setzen (Issue #1492): Marken `<span data-zaehler="aufgaben" hidden>` in der Leiste. Für
 * Bildschirmleser liest sich der Eintrag als „Aufgaben, 3 offen“.
 */
export function zaehlerSetzen(zaehler: Record<string, number>, wurzel: ParentNode = document): void {
  for (const marke of wurzel.querySelectorAll<HTMLElement>('[data-zaehler]')) {
    const text = zaehlerText(Number(zaehler[marke.dataset.zaehler ?? ''] ?? 0))
    marke.hidden = !text
    marke.replaceChildren()
    if (!text) continue
    const davor = document.createElement('span')
    davor.className = 'sr-only'
    davor.textContent = ', '
    const danach = document.createElement('span')
    danach.className = 'sr-only'
    danach.textContent = ' offen'
    marke.append(davor, text, danach)
  }
}

/**
 * Knopf „Neu“ oben in der Leiste (Issue #1492): Menü mit den Dingen, die die Person anlegen darf. Das Menü liegt
 * fest am Fenster (die schmale Leiste schnitte es sonst ab) und wird beim Öffnen unter den Knopf gesetzt.
 */
export const workNeu = defineComponent(() => ({
  offen: false,

  umschalten() {
    if (this.offen) {
      this.schliessen(false)
      return
    }
    const knopf = this.$refs.knopf as HTMLElement | undefined
    const menue = this.$refs.menue as HTMLElement | undefined
    if (knopf && menue) menue.style.top = `${Math.round(knopf.getBoundingClientRect().bottom + 4)}px`
    this.offen = true
    // Gewöhnliche Links statt Menürollen: Der Fokus geht auf den ersten Eintrag, Tab wechselt weiter
    this.$nextTick(() => menue?.querySelector<HTMLElement>('a')?.focus())
  },

  schliessen(fokus = true) {
    if (!this.offen) return
    this.offen = false
    if (fokus) this.$nextTick(() => fokusZurueck((this.$refs.knopf as HTMLElement | undefined) ?? null))
  },
}))

/**
 * Glocke in der Kopfzeile: Zahl ungelesener Benachrichtigungen, Liste beim Öffnen, „Alle gelesen“.
 * Adressen aus data-zahl-url, data-liste-url, data-gelesen-url am Element.
 *
 * Die Zahl kommt per Echtzeit-Hinweis (`data-echtzeit="ich.benachrichtigungen"`, Ereignis `echtzeit`, Issue #1821).
 * Alle 30 s fragt die Glocke nur noch ohne Verbindung und nie im Hintergrund (vorher jeder offene Tab, immer).
 * Ein Hinweis, während die Liste lädt, lädt sie danach noch einmal; eine ältere Antwort überschreibt nie die Zahl einer
 * neueren (Abrufe sind nummeriert).
 */
export const workGlocke = defineComponent(() => ({
  offen: false,
  anzahl: 0,
  laedt: false,
  geladen: false,
  /** Liste nach dem laufenden Abruf noch einmal laden (Hinweis kam währenddessen) */
  _nochmal: false,
  /** Nummer des letzten Abrufs und des Abrufs, dessen Zahl gilt */
  _folge: 0,
  _gilt: 0,
  _urls: { zahl: '', liste: '', gelesen: '' },

  init() {
    const data = (this.$el as HTMLElement).dataset
    this._urls = { zahl: data.zahlUrl ?? '', liste: data.listeUrl ?? '', gelesen: data.gelesenUrl ?? '' }
    void this.zahlLaden()
    this.$el.addEventListener(EREIGNIS, () => {
      void this.zahlLaden()
      if (this.offen) void this.listeLaden()
    })
    setInterval(() => {
      if (!document.hidden && !echtzeitVerbunden()) void this.zahlLaden()
    }, GLOCKE_INTERVALL_MS)
    window.addEventListener('notification:marked-read', () => void this.listeLaden())
    this.$el.addEventListener('click', (ereignis: Event) => this._angeklickt(ereignis))
  },

  get beschriftung(): string {
    if (this.anzahl <= 0) return 'Benachrichtigungen'
    return this.anzahl === 1 ? 'Benachrichtigungen, 1 ungelesen' : `Benachrichtigungen, ${this.anzahl} ungelesen`
  },

  umschalten() {
    if (this.offen) {
      this.schliessen(false)
      return
    }
    this.offen = true
    void this.listeLaden()
  },

  schliessen(fokus = true) {
    if (!this.offen) return
    this.offen = false
    if (fokus) this.$nextTick(() => fokusZurueck((this.$refs.knopf as HTMLElement | undefined) ?? null))
  },

  /** Zahl aus dem Abruf ``nummer`` übernehmen, außer ein späterer Abruf hat sie schon gesetzt. */
  _zahlSetzen(nummer: number, anzahl: number): boolean {
    if (nummer < this._gilt) return false
    this._gilt = nummer
    this.anzahl = anzahl
    return true
  },

  async zahlLaden() {
    if (!this._urls.zahl) return
    const nummer = ++this._folge
    try {
      const antwort = await fetch(this._urls.zahl, { headers: { Accept: 'application/json' } })
      if (!antwort.ok) return
      const daten = (await antwort.json()) as { count?: number; zaehler?: Record<string, number> }
      if (this._zahlSetzen(nummer, Number(daten.count ?? 0))) zaehlerSetzen(daten.zaehler ?? {})
    } catch (error) {
      console.warn('Benachrichtigungen: Zahl nicht geladen', error)
    }
  },

  async listeLaden() {
    if (!this._urls.liste) return
    if (this.laedt) {
      this._nochmal = true
      return
    }
    this.laedt = true
    const nummer = ++this._folge
    try {
      const antwort = await fetch(this._urls.liste, { headers: { Accept: 'application/json' } })
      if (antwort.ok) {
        const daten = (await antwort.json()) as { html?: string; unread_count?: number }
        // Fertiges Markup des Servers (templates/work/notifications/partials/…), wie im bisherigen Rahmen
        ;(this.$refs.liste as HTMLElement).innerHTML = daten.html ?? ''
        this._zahlSetzen(nummer, Number(daten.unread_count ?? 0))
        this.geladen = true
      }
    } catch (error) {
      console.warn('Benachrichtigungen: Liste nicht geladen', error)
    }
    this.laedt = false
    if (this._nochmal) {
      this._nochmal = false
      void this.listeLaden()
    }
  },

  /**
   * Ungelesener Eintrag angeklickt: als gelesen melden, dem Link folgt der Browser selbst. `keepalive` hält die Anfrage
   * am Leben, wenn die Seite dabei wechselt; bleibt sie stehen (neuer Tab, Eintrag ohne Ziel), lädt die Liste neu.
   */
  _angeklickt(ereignis: Event) {
    const ziel = ereignis.target
    const adresse = ziel instanceof Element ? ziel.closest<HTMLElement>('[data-gelesen]')?.dataset.gelesen : undefined
    if (!adresse) return
    fetch(adresse, { method: 'POST', headers: { 'X-CSRFToken': csrfToken() }, keepalive: true })
      .then((antwort) => (antwort.ok ? this.listeLaden() : undefined))
      .catch((error: unknown) => console.warn('Benachrichtigungen: nicht als gelesen markiert', error))
  },

  async alleGelesen() {
    if (!this._urls.gelesen) return
    try {
      const antwort = await fetch(this._urls.gelesen, { method: 'POST', headers: { 'X-CSRFToken': csrfToken() } })
      if (antwort.ok) {
        this.anzahl = 0
        await this.listeLaden()
      }
    } catch (error) {
      console.warn('Benachrichtigungen: nicht als gelesen markiert', error)
    }
  },
}))

interface InstallPrompt {
  prompt: () => void
  userChoice: Promise<{ outcome?: string } | undefined>
}

/** Personenmenü unten in der Leiste: Profil, Sicherheit, Benachrichtigungen, App installieren, Abmelden. */
export const workPerson = defineComponent(() => ({
  offen: false,
  canInstall: !!(window as unknown as { mandariInstallPrompt?: InstallPrompt }).mandariInstallPrompt,
  installHidden: lesen('pwaInstallHidden') === '1',

  umschalten() {
    this.offen = !this.offen
  },

  schliessen(fokus = true) {
    if (!this.offen) return
    this.offen = false
    if (fokus) this.$nextTick(() => fokusZurueck((this.$refs.knopf as HTMLElement | undefined) ?? null))
  },

  /** Menü schließen und die Übersicht der Tastaturkürzel des Rahmens öffnen (Fokus kehrt auf den Knopf zurück). */
  kuerzelZeigen() {
    this.schliessen(false)
    const rahmen = this as unknown as { kuerzelOeffnen?: (ausloeser?: HTMLElement) => void }
    rahmen.kuerzelOeffnen?.(this.$refs.knopf as HTMLElement | undefined)
  },

  async installApp() {
    const fenster = window as unknown as { mandariInstallPrompt?: InstallPrompt | null }
    const prompt = fenster.mandariInstallPrompt
    if (!prompt) return
    prompt.prompt()
    const choice = await prompt.userChoice
    fenster.mandariInstallPrompt = null
    this.canInstall = false
    if (choice && choice.outcome === 'dismissed') this.hideInstall()
  },

  hideInstall() {
    this.installHidden = true
    schreiben('pwaInstallHidden', '1')
  },
}))
