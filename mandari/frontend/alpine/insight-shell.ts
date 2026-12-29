/**
 * Rahmen des Bürgerportals (Issue #783): Dunkelmodus, Blatt „Mehr“ der mobilen Leiste unten, Kommunenwechsel und
 * Dokumentansicht. Vorher ein Inline-Objekt am `<html>` von `templates/base_insight.html`.
 *
 * Markup: `<html x-data="insightShell" data-active-body="<uuid>">`, Knopf „Mehr“ mit `x-ref="mehrButton"`.
 * Das Blatt ist ein modaler Dialog: Escape schließt es, der Fokus kehrt auf „Mehr“ zurück. Ab `lg` gibt es weder
 * Leiste unten noch Blatt, dort steht die Seitenleiste fest.
 */

import { defineComponent } from '../js/alpine/component'
import { dokumentAnsichtZustand } from './dokument-ansicht'
import { zuletztMerken } from './kommunen-wahl'

function readDarkMode(): boolean {
  // Kommunenportal ohne dunklen Modus (Epic #2040): die gespeicherte Wahl gilt nur in den übrigen Portalen
  if (document.documentElement.dataset.dunkelmodus === 'aus') return false
  try {
    return localStorage.getItem('darkMode') === 'true'
  } catch {
    return false
  }
}

function storeDarkMode(value: boolean): void {
  try {
    localStorage.setItem('darkMode', String(value))
  } catch {
    // Speicher gesperrt (privater Modus): der Schalter wirkt dann nur auf dieser Seite
  }
}

export const insightShell = defineComponent(() => ({
  darkMode: readDarkMode(),
  mehrOffen: false,
  /** Aufklappmenü „Mehr“ der Kopfleiste (components/portal_kopf.html) */
  kopfMehrOffen: false,
  cityModalOpen: false,
  /** Inhalt des Kommunenwechsels erst beim ersten Öffnen aufbauen (`x-if` im Dialog), danach bleibt er stehen */
  kommunenWahlBereit: false,
  activeBodyId: '',
  ...dokumentAnsichtZustand(),

  init() {
    const data = (this.$el as HTMLElement).dataset
    this.activeBodyId = data.activeBody ?? ''
    this.$watch('darkMode', (value: boolean) => storeDarkMode(value))
    // Besuchte Kommune für „Zuletzt besucht“ im Kommunenwechsel merken (nur im Browser)
    if (data.kommuneUrl && data.kommuneName) {
      zuletztMerken({ name: data.kommuneName, ort: data.kommuneOrt ?? '', url: data.kommuneUrl })
    }
  },

  openMehr() {
    this.mehrOffen = true
  },

  /** Schließt das Blatt „Mehr“ und gibt den Fokus an den Knopf in der Leiste zurück. */
  closeMehr() {
    if (!this.mehrOffen) return
    this.mehrOffen = false
    this.$nextTick(() => (this.$refs.mehrButton as HTMLElement | undefined)?.focus())
  },

  /** Escape im Aufklappmenü der Kopfleiste: schließen und den Fokus an „Mehr“ zurückgeben. */
  closeKopfMehr() {
    if (!this.kopfMehrOffen) return
    this.kopfMehrOffen = false
    this.$nextTick(() => (this.$refs.kopfMehrButton as HTMLElement | undefined)?.focus())
  },

  openCityModal() {
    // Aus dem Blatt „Mehr“ heraus: erst das Blatt schließen, sonst liegen zwei Dialoge übereinander. Den Fokus ins
    // Suchfeld setzt der Kommunenwechsel selbst (frontend/alpine/kommunen-wahl.ts).
    this.mehrOffen = false
    this.kommunenWahlBereit = true
    this.cityModalOpen = true
  },

  closeCityModal() {
    this.cityModalOpen = false
  },
}))
