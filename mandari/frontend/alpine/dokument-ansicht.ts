/**
 * Dokumentansicht der Rahmen (templates/components/document_viewer.html): Zustand und Rahmen für die Vorschau.
 *
 * Insight (`insightShell`), Work (`workRahmen`) und der bisherige Work-Rahmen (`workAltRahmen`) halten denselben
 * Zustand; `openDoc(url, name, meta, quelle)` öffnet die Ansicht, `closeDoc` schließt sie. Der CSP-Build von Alpine
 * wertet an einem `<iframe>` keine Ausdrücke aus (Issue #172). Deshalb legt `x-data="dokumentRahmen"` das iframe
 * selbst an, sobald `docViewerUrl` gesetzt ist, und meldet das Laden zurück.
 */

import { defineComponent } from '../js/alpine/component'
import { gemerktLesen, gemerktSchreiben } from '../js/alpine/csp-helfer'

/** Nach dieser Zeit ohne Ladeereignis zeigt die Dokumentansicht einen Fehler statt eines Ladekreises. */
export const DOC_TIMEOUT_MS = 30_000

interface DokumentAnsicht {
  docViewerUrl: string
  docViewerName: string
  docViewerMeta: string
  docViewerQuelle: string
  docViewerLoading: boolean
  docViewerError: boolean
  _docTimeout: ReturnType<typeof setTimeout> | undefined
}

/**
 * Felder und Methoden der Dokumentansicht zum Einmischen in einen Rahmen (`...dokumentAnsichtZustand()`). Mit
 * `{ quelle: false }` übergeht `openDoc` den Link ins Ratsinformationssystem (Work zeigt ihn bisher nicht).
 */
export function dokumentAnsichtZustand({ quelle: mitQuelle = true }: { quelle?: boolean } = {}) {
  return {
    docViewerUrl: '',
    docViewerName: '',
    docViewerMeta: '',
    /** Original im Ratsinformationssystem (Issue #1259); leer, wenn die Zeile keine Adresse mitgibt */
    docViewerQuelle: '',
    docViewerLoading: false,
    docViewerError: false,
    _docTimeout: undefined as ReturnType<typeof setTimeout> | undefined,

    openDoc(this: DokumentAnsicht, url: string, name?: string, meta?: string, quelle?: string) {
      this.docViewerUrl = url
      this.docViewerName = name || 'Dokument'
      this.docViewerMeta = meta || ''
      this.docViewerQuelle = mitQuelle ? quelle || '' : ''
      this.docViewerLoading = true
      this.docViewerError = false
      clearTimeout(this._docTimeout)
      this._docTimeout = setTimeout(() => {
        if (this.docViewerLoading) {
          this.docViewerLoading = false
          this.docViewerError = true
        }
      }, DOC_TIMEOUT_MS)
    },

    closeDoc(this: DokumentAnsicht) {
      this.docViewerUrl = ''
      clearTimeout(this._docTimeout)
    },
  }
}

/**
 * Rahmen der Vorschau: legt das iframe an, solange `docViewerUrl` gesetzt ist (ohne `sandbox`, damit der
 * PDF-Viewer des Browsers funktioniert), und beendet nach dem Laden den Ladezustand.
 */
export const dokumentRahmen = defineComponent(() => ({
  init() {
    const behaelter = this.$el as HTMLElement
    const ansicht = this as unknown as DokumentAnsicht
    const zeigen = (url: string) => {
      behaelter.replaceChildren()
      if (!url) return
      const rahmen = document.createElement('iframe')
      rahmen.title = 'Dokumentvorschau'
      rahmen.className = 'w-full h-full border-0'
      rahmen.loading = 'eager'
      rahmen.addEventListener('load', () => {
        ansicht.docViewerLoading = false
        clearTimeout(ansicht._docTimeout)
      })
      rahmen.src = url
      behaelter.append(rahmen)
    }
    this.$watch('docViewerUrl', zeigen)
    zeigen(ansicht.docViewerUrl)
  },
}))

/** Bisheriger Work-Rahmen (templates/work/base_work_alt.html): Seitenleiste und Dokumentansicht. */
export const workAltRahmen = defineComponent(() => ({
  sidebarOpen: false,
  sidebarCollapsed: gemerktLesen('sidebarCollapsed') === 'true',
  ...dokumentAnsichtZustand({ quelle: false }),

  init() {
    this.$watch('sidebarCollapsed', (wert: boolean) => gemerktSchreiben('sidebarCollapsed', String(wert)))
  },

  /** Seitenleiste am Handy schließen, Fokus zurück auf den Menüknopf. */
  leisteSchliessen() {
    if (!this.sidebarOpen) return
    this.sidebarOpen = false
    ;(this.$refs.menuButton as HTMLElement | undefined)?.focus()
  },
}))
