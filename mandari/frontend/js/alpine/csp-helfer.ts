/**
 * Bausteine für Alpine-Ausdrücke, die der CSP-Build von Alpine ausführen kann (Issue #172).
 *
 * Der CSP-Build wertet Ausdrücke ohne `eval` aus. Er kennt keine globalen Namen (`document`, `localStorage`,
 * `navigator`, `encodeURIComponent` …), keine Anweisungsfolgen, keine Pfeilfunktionen und kein `x-html`, und er
 * verbietet Zuweisungen an DOM-Objekte. Was Templates dafür bisher inline schrieben, steht hier einmal:
 *
 * Komponenten
 * - `x-data="hellDunkel"`: Dunkelmodus der einfachen Layouts (Anmeldung, Fehlerseiten, bisherige Rahmen), gemerkt
 *   im Browser unter `darkMode`.
 * - `x-data="seitenleiste" data-merken="<Schlüssel>"`: Seitenleiste der bisherigen Rahmen (`sidebarOpen`, die im
 *   Browser gemerkte `sidebarCollapsed`).
 * - `x-data="dateiAblage"`: Ablagefläche für Dateien (`dragging`, `fileCount`); `@drop.prevent="ablegen"` übernimmt
 *   die gezogenen Dateien in das Dateifeld `x-ref="fileInput"`.
 * - `x-data="menue"`: Aufklappmenü (`offen`, `umschalten`, `schliessen`); `melden(name, detail)` und
 *   `dialog(id)` schließen das Menü und lösen ein Ereignis aus bzw. öffnen einen Dialog.
 *
 * Magics
 * - `$kopieren(text?)`: Text (ohne Angabe die Adresse der Seite) in die Zwischenablage; setzt `copied` der
 *   umgebenden Komponente für zwei Sekunden auf `true`.
 * - `$dialogOeffnen(id, fokusId?)`: `<dialog id>` modal öffnen, optional danach ein Feld fokussieren.
 * - `$url(basis, parameter)`: Adresse mit kodierten Suchparametern (statt Template-Literal und `encodeURIComponent`).
 * - `$gehe(url)`: zur Adresse wechseln (statt `window.location.href = …`).
 * - `$dateinamen(dateien)`: Namen einer `FileList` als Liste.
 * - `$bestaetigtAbsenden(optionen, formular?)`: Bestätigungsdialog (`confirmAction`), bei „Ja“ das Formular absenden
 *   (ohne Angabe das Formular, an dem der Ausdruck steht, bzw. das umgebende).
 * - `$aufzaehlen(werte, trenner?)`: nicht leere Werte verbunden (Standard „, “).
 *
 * Direktiven
 * - `x-ki-html="ausdruck"`: Markdown einer KI-Antwort bereinigt als HTML (statt `x-html`, frontend/js/ki-ausgabe.ts).
 */

import type { Alpine as AlpineTyp } from 'alpinejs'
import { inZwischenablage } from '../actions'
import { kiMarkdownHtml } from '../ki-ausgabe'
import { defineComponent } from './component'
import { type ConfirmOptions, confirmAction } from './confirm-dialog'

/** So lange zeigt ein Kopieren-Knopf „Kopiert“. */
export const KOPIERT_MS = 2000

export function gemerktLesen(schluessel: string): string | null {
  try {
    return localStorage.getItem(schluessel)
  } catch {
    return null
  }
}

export function gemerktSchreiben(schluessel: string, wert: string): void {
  try {
    localStorage.setItem(schluessel, wert)
  } catch {
    // Speicher gesperrt (privater Modus): die Einstellung wirkt dann nur auf dieser Seite
  }
}

/** Adresse mit Suchparametern; `null` und `undefined` entfallen, alles andere wird als Text kodiert. */
export function adresseMitParametern(basis: string, parameter: Record<string, unknown> = {}): string {
  const suche = new URLSearchParams()
  for (const [name, wert] of Object.entries(parameter)) {
    if (wert !== null && wert !== undefined) suche.append(name, String(wert))
  }
  const text = suche.toString()
  if (!text) return basis
  return `${basis}${basis.includes('?') ? '&' : '?'}${text}`
}

export const hellDunkel = defineComponent(() => ({
  darkMode: gemerktLesen('darkMode') === 'true',

  init() {
    this.$watch('darkMode', (wert: boolean) => gemerktSchreiben('darkMode', String(wert)))
  },
}))

export const seitenleiste = defineComponent(() => ({
  sidebarOpen: false,
  sidebarCollapsed: false,

  init() {
    const schluessel = (this.$el as HTMLElement).dataset.merken
    if (!schluessel) return
    this.sidebarCollapsed = gemerktLesen(schluessel) === 'true'
    this.$watch('sidebarCollapsed', (wert: boolean) => gemerktSchreiben(schluessel, String(wert)))
  },
}))

export const dateiAblage = defineComponent(() => ({
  dragging: false,
  fileCount: 0,

  /** Gezogene Dateien in das Dateifeld `x-ref="fileInput"` übernehmen. */
  ablegen(event: DragEvent) {
    this.dragging = false
    const feld = this.$refs.fileInput as HTMLInputElement | undefined
    const dateien = event.dataTransfer?.files
    if (!feld || !dateien) return
    feld.files = dateien
    this.fileCount = feld.files?.length ?? 0
  },
}))

/** `<dialog id>` modal öffnen (falls nicht schon offen), danach optional ein Feld fokussieren. */
export function dialogOeffnen(id: string, fokusId?: string): void {
  const dialog = document.getElementById(id)
  if (dialog instanceof HTMLDialogElement && !dialog.open) dialog.showModal()
  if (fokusId) document.getElementById(fokusId)?.focus()
}

/** Nicht leere Werte mit Trenner verbinden. */
export function aufzaehlen(werte: unknown[], trenner = ', '): string {
  return werte.filter(Boolean).join(trenner)
}

export const menue = defineComponent(() => ({
  offen: false,

  umschalten() {
    this.offen = !this.offen
  },

  schliessen() {
    this.offen = false
  },

  /** Menü schließen und ein Ereignis auslösen (`@click="melden('open-edit-meeting')"`). */
  melden(name: string, detail?: unknown) {
    this.offen = false
    this.$dispatch(name, detail)
  },

  /** Menü schließen und einen Dialog öffnen. */
  dialog(id: string, fokusId?: string) {
    this.offen = false
    dialogOeffnen(id, fokusId)
  },
}))

/** Komponenten, Magics und Direktiven registrieren (vor `Alpine.start()`, siehe main.ts). */
export function registriereCspHelfer(Alpine: AlpineTyp): void {
  Alpine.data('hellDunkel', hellDunkel)
  Alpine.data('seitenleiste', seitenleiste)
  Alpine.data('dateiAblage', dateiAblage)
  Alpine.data('menue', menue)

  Alpine.magic('kopieren', (el) => (text?: string) => {
    void inZwischenablage(text ?? window.location.href).then((ok) => {
      if (!ok) return
      const daten = Alpine.$data(el) as { copied?: boolean }
      daten.copied = true
      setTimeout(() => {
        daten.copied = false
      }, KOPIERT_MS)
    })
  })

  Alpine.magic('dialogOeffnen', () => dialogOeffnen)

  // Nur ohne zweites Argument das eigene bzw. umgebende Formular: Ist ein übergebenes Formular (etwa ein $refs) leer,
  // wird nichts abgesendet statt eines anderen Formulars
  Alpine.magic(
    'bestaetigtAbsenden',
    (el) =>
      (optionen: ConfirmOptions, ...formular: (HTMLFormElement | undefined)[]) => {
        const ziel = formular.length ? formular[0] : el instanceof HTMLFormElement ? el : el.closest('form')
        void confirmAction(optionen).then((ok) => {
          if (ok) ziel?.submit()
        })
      },
  )

  Alpine.magic('aufzaehlen', () => aufzaehlen)

  Alpine.magic('url', () => adresseMitParametern)

  Alpine.magic('gehe', () => (url: string) => window.location.assign(url))

  Alpine.magic('dateinamen', () => (dateien?: FileList | null) => Array.from(dateien ?? [], (datei) => datei.name))

  Alpine.directive('ki-html', (el, { expression }, { effect, evaluateLater }) => {
    const lesen = evaluateLater(expression)
    effect(() => {
      lesen((wert) => {
        el.innerHTML = kiMarkdownHtml(wert as string | null | undefined)
      })
    })
  })
}
