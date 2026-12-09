/**
 * Vorlageneditor in Session (Alpine-Komponente `vorlagenEditor`, Issue #150): die Vorlage als ein Dokument wie in
 * Word, im Hauslayout mit echten Seiten.
 *
 * Das Dokument besteht aus den festen Abschnitten der Hausvorlage (frontend/editor/vorlage.ts): Überschriften sind
 * gesperrt, Platzhalter zeigen echte Werte. Seiten, Briefkopf, Infoblock und Beratungsfolge setzt die Satz-Kette
 * (frontend/satz/) wie im PDF. Auf schmalen Bildschirmen beginnt der Editor in der Textansicht ohne Seiten.
 *
 * Gespeichert wird nach kurzer Pause, mit Strg+S sofort und beim Verlassen der Seite (Befehl
 * `session.paper.save_content`, apps/session/views/vorlageneditor.py). Die Leiste zeigt den Stand; die Gliederung
 * zeigt, welche Pflichtabschnitte noch leer sind.
 *
 * Konfiguration per `{{ editor_daten|json_script:"vorlage-editor-daten" }}`; Markup:
 * templates/session/neu/vorlage_editor.html.
 */

import { Editor } from '@tiptap/core'
import type { Node as PMNode } from '@tiptap/pm/model'
import { TextSelection } from '@tiptap/pm/state'
import { dokumentErweiterungen, dokumentStarterKit } from '../editor/basis'
import { cleanPastedHtml } from '../editor/paste-cleanup'
import { ladePdfJs } from '../editor/pdfjs-laden'
import { abschnittBei, vorlagenErweiterungen } from '../editor/vorlage'
import { defineComponent } from '../js/alpine/component'
import { showToast } from '../js/alpine/toast'
import { csrfToken } from '../js/csrf'
import { readJsonScript } from '../js/json-script'
import { SatzSteuerung } from '../satz/steuerung'
import { mmZuPx, type SatzKonfig } from '../satz/vertrag'

interface Platzhalter {
  key: string
  label: string
  wert: string
}

interface Baustein {
  titel: string
  html: string
}

interface VorlagenDaten {
  inhalt: string
  /** Prüfwert des gespeicherten Dokuments; das Speichern nennt ihn, damit nichts Fremdes überschrieben wird */
  stand: string
  konfig: SatzKonfig
  nurLesen: boolean
  platzhalter: Platzhalter[]
  bausteine: Baustein[]
  speichern: string
  import: string
}

interface GliederungsEintrag {
  key: string
  titel: string
  pflicht: boolean
  leer: boolean
}

type Zustand = 'gespeichert' | 'ungespeichert' | 'speichert' | 'fehler'

/** Pause nach der letzten Eingabe bis zum Speichern */
const SPEICHERN_NACH_MS = 1500
/** keepalive-Anfragen dürfen höchstens 64 KiB mitnehmen (Fetch-Standard); darüber normal senden */
const KEEPALIVE_MAX_BYTES = 60_000
/** Abstand zwischen den Seiten im Editor */
const SEITEN_LUECKE = 24
/** Ab dieser Breite beginnt der Editor in der Seitenansicht */
const SEITEN_AB_PX = 900

/** Hat der Abschnitt (ohne Überschrift) Text oder ein Bild, eine Tabelle …? */
function abschnittLeer(abschnitt: PMNode): boolean {
  let leer = true
  abschnitt.forEach((kind, _offset, index) => {
    if (index === 0 || !leer) return
    if (kind.textContent.trim() || (!kind.isTextblock && kind.type.name !== 'paragraph')) leer = false
  })
  return leer
}

export const vorlagenEditor = defineComponent(() => {
  let editor: Editor | null = null
  let satz: SatzSteuerung | null = null
  let daten: VorlagenDaten | null = null
  let speicherPlan: number | undefined
  let nochmal = false
  let beobachter: ResizeObserver | null = null

  return {
    zustand: 'gespeichert' as Zustand,
    meldung: '',
    /** Warum der Editor nachträglich nur noch liest (festgeschrieben, inzwischen fremd gespeichert) */
    sperrgrund: '',
    nurLesen: true,
    seitenansicht: window.innerWidth >= SEITEN_AB_PX,
    seiten: 1,
    zoomProzent: 100,
    menue: '' as '' | 'platzhalter' | 'bausteine',
    gliederung: [] as GliederungsEintrag[],
    platzhalter: [] as Platzhalter[],
    bausteine: [] as Baustein[],
    fett: false,
    kursiv: false,
    unterstrichen: false,
    aufzaehlung: false,
    nummerierung: false,
    importLaeuft: false,

    init(): void {
      daten = readJsonScript<VorlagenDaten>('vorlage-editor-daten')
      const rahmen = this.$el.querySelector<HTMLElement>('#editor-container')
      if (!daten || !rahmen) return
      this.nurLesen = daten.nurLesen
      this.platzhalter = daten.platzhalter
      this.bausteine = daten.bausteine
      const werte = Object.fromEntries(daten.platzhalter.map((p) => [p.key, p.wert]))
      editor = new Editor({
        element: rahmen,
        editable: !daten.nurLesen,
        content: daten.inhalt,
        editorProps: {
          attributes: { 'aria-label': 'Text der Vorlage', 'aria-multiline': 'true' },
          transformPastedHTML: (html: string) => cleanPastedHtml(html),
        },
        extensions: [
          dokumentStarterKit(false, true),
          ...vorlagenErweiterungen({ werte }),
          ...dokumentErweiterungen({ satz: true, placeholder: '' }),
        ],
        onUpdate: () => {
          this._gliederungLesen()
          if (!this.nurLesen) this._geaendert()
        },
        onTransaction: () => this._formatLesen(),
      })
      this._gliederungLesen()
      satz = new SatzSteuerung(editor, rahmen, {
        luecke: SEITEN_LUECKE,
        pdfjs: ladePdfJs,
        onSeiten: (seiten) => {
          this.seiten = seiten
        },
      })
      this._ansichtAnwenden()
      const blatt = this.$el.querySelector<HTMLElement>('[data-vorlage-blatt]')
      if (blatt && typeof ResizeObserver !== 'undefined') {
        beobachter = new ResizeObserver(() => this._zoomAnwenden())
        beobachter.observe(blatt)
      }
      window.addEventListener('keydown', (ereignis) => this._taste(ereignis))
      window.addEventListener('beforeunload', (ereignis) => {
        // Auch nach einem Fehler: Was nicht gespeichert ist, ginge beim Verlassen verloren
        if (this.zustand !== 'gespeichert') ereignis.preventDefault()
      })
      document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden' && this.zustand === 'ungespeichert') void this.speichern(true)
      })
    },

    destroy(): void {
      window.clearTimeout(speicherPlan)
      beobachter?.disconnect()
      satz?.beenden()
      editor?.destroy()
      editor = null
      satz = null
    },

    // ---- Anzeige -------------------------------------------------------------------------------------------------

    get zustandText(): string {
      if (this.nurLesen) return 'Nur lesen'
      return {
        gespeichert: 'Gespeichert',
        ungespeichert: 'Nicht gespeichert',
        speichert: 'Speichert …',
        fehler: 'Nicht gespeichert',
      }[this.zustand]
    },

    get wiederholbar(): boolean {
      return this.zustand === 'fehler' && !this.nurLesen
    },

    get leerePflicht(): GliederungsEintrag[] {
      return this.gliederung.filter((eintrag) => eintrag.pflicht && eintrag.leer)
    },

    get pflichtText(): string {
      const anzahl = this.leerePflicht.length
      if (!anzahl) return ''
      return anzahl === 1 ? '1 Pflichtabschnitt leer' : `${anzahl} Pflichtabschnitte leer`
    },

    get seitenText(): string {
      return this.seiten === 1 ? '1 Seite' : `${this.seiten} Seiten`
    },

    ansichtWechseln(): void {
      this.seitenansicht = !this.seitenansicht
      this._ansichtAnwenden()
    },

    _ansichtAnwenden(): void {
      if (!satz || !daten) return
      void satz.setzen(this.seitenansicht ? daten.konfig : null).then(() => this._zoomAnwenden())
    },

    /** Seitenansicht: Seitenbreite, höchstens 100 % */
    _zoomAnwenden(): void {
      if (!satz || !daten || !this.seitenansicht) return
      const blatt = this.$el.querySelector<HTMLElement>('[data-vorlage-blatt]')
      const verfuegbar = blatt?.clientWidth ?? 0
      const skala = verfuegbar > 0 ? Math.min(1, verfuegbar / mmZuPx(daten.konfig.seite.breite_mm)) : 1
      satz.setzeSkala(skala)
      this.zoomProzent = Math.round(skala * 100)
    },

    _formatLesen(): void {
      if (!editor) return
      this.fett = editor.isActive('bold')
      this.kursiv = editor.isActive('italic')
      this.unterstrichen = editor.isActive('underline')
      this.aufzaehlung = editor.isActive('bulletList')
      this.nummerierung = editor.isActive('orderedList')
    },

    _gliederungLesen(): void {
      if (!editor) return
      const eintraege: GliederungsEintrag[] = []
      editor.state.doc.forEach((abschnitt) => {
        eintraege.push({
          key: String(abschnitt.attrs.key),
          titel: String(abschnitt.firstChild?.attrs.titel ?? ''),
          pflicht: Boolean(abschnitt.attrs.pflicht),
          leer: abschnittLeer(abschnitt),
        })
      })
      this.gliederung = eintraege
    },

    /** Schreibmarke an den Anfang des Abschnitts und dorthin blättern */
    zuAbschnitt(key: string): void {
      if (!editor) return
      const { state, view } = editor
      let abschnittPos = -1
      let textPos = -1
      state.doc.forEach((abschnitt, offset) => {
        if (abschnittPos >= 0 || abschnitt.attrs.key !== key) return
        abschnittPos = offset
        // Erste Stelle im ersten Block nach der Überschrift
        textPos = offset + 1 + (abschnitt.firstChild?.nodeSize ?? 0) + 1
      })
      if (abschnittPos < 0) return
      view.dispatch(state.tr.setSelection(TextSelection.near(state.doc.resolve(textPos))))
      const element = view.nodeDOM(abschnittPos)
      if (element instanceof HTMLElement) element.scrollIntoView({ block: 'start', behavior: 'smooth' })
      if (!this.nurLesen) view.focus()
    },

    // ---- Werkzeugleiste ------------------------------------------------------------------------------------------

    format(art: string): void {
      if (!editor || this.nurLesen) return
      const kette = editor.chain().focus()
      if (art === 'fett') kette.toggleBold().run()
      else if (art === 'kursiv') kette.toggleItalic().run()
      else if (art === 'unterstrichen') kette.toggleUnderline().run()
      else if (art === 'aufzaehlung') kette.toggleBulletList().run()
      else if (art === 'nummerierung') kette.toggleOrderedList().run()
      else if (art === 'tabelle') kette.insertTable({ rows: 3, cols: 3, withHeaderRow: true }).run()
      else if (art === 'rueckgaengig') kette.undo().run()
      else if (art === 'wiederholen') kette.redo().run()
    },

    menueUmschalten(name: 'platzhalter' | 'bausteine'): void {
      this.menue = this.menue === name ? '' : name
    },

    menueSchliessen(): void {
      this.menue = ''
    },

    platzhalterEinfuegen(key: string): void {
      this.menue = ''
      const eintrag = this.platzhalter.find((p) => p.key === key)
      if (!editor || this.nurLesen || !eintrag) return
      if (!abschnittBei(editor.state.doc, editor.state.selection.from)) return
      editor
        .chain()
        .focus()
        .insertContent({ type: 'platzhalter', attrs: { key, wert: eintrag.wert } })
        .run()
    },

    bausteinEinfuegen(index: number): void {
      this.menue = ''
      const baustein = this.bausteine[index]
      if (!editor || this.nurLesen || !baustein) return
      editor.chain().focus().insertContent(baustein.html).run()
    },

    // ---- Word-Import ---------------------------------------------------------------------------------------------

    wordWaehlen(): void {
      if (this.nurLesen) return
      ;(this.$refs.wordDatei as HTMLInputElement | undefined)?.click()
    },

    async wordImportieren(ereignis: Event): Promise<void> {
      const feld = ereignis.target as HTMLInputElement
      const datei = feld.files?.[0]
      feld.value = ''
      if (!datei || !editor || !daten || this.nurLesen) return
      this.importLaeuft = true
      try {
        const formular = new FormData()
        formular.append('datei', datei)
        const antwort = await fetch(daten.import, {
          method: 'POST',
          body: formular,
          headers: { 'X-CSRFToken': csrfToken() },
          credentials: 'same-origin',
        })
        const ergebnis = (await antwort.json()) as {
          ok: boolean
          meldung?: string
          rest?: string
          abschnitte?: Record<string, string>
        }
        if (!antwort.ok || !ergebnis.ok) {
          showToast(ergebnis.meldung || 'Die Word-Datei ließ sich nicht übernehmen.', 'error')
          return
        }
        const anzahl = this._abschnitteErsetzen(ergebnis.abschnitte ?? {})
        if (ergebnis.rest) editor.chain().focus().insertContent(ergebnis.rest).run()
        showToast(
          anzahl
            ? `Word-Datei übernommen (${anzahl} ${anzahl === 1 ? 'Abschnitt' : 'Abschnitte'}). Rückgängig mit Strg+Z.`
            : 'Word-Datei an der Schreibmarke eingefügt. Rückgängig mit Strg+Z.',
          'success',
        )
      } catch {
        showToast('Die Word-Datei ließ sich nicht übernehmen.', 'error')
      } finally {
        this.importLaeuft = false
      }
    },

    /** Inhalt der Abschnitte (ohne Überschrift) durch das HTML der Word-Datei ersetzen; Anzahl der ersetzten */
    _abschnitteErsetzen(abschnitte: Record<string, string>): number {
      if (!editor) return 0
      const bereiche: { von: number; bis: number; html: string }[] = []
      editor.state.doc.forEach((abschnitt, offset) => {
        const html = abschnitte[String(abschnitt.attrs.key)]
        if (!html) return
        const von = offset + 1 + (abschnitt.firstChild?.nodeSize ?? 0)
        bereiche.push({ von, bis: offset + abschnitt.nodeSize - 1, html })
      })
      // Von hinten nach vorn, damit die Positionen davor gültig bleiben
      for (const bereich of bereiche.reverse()) {
        editor.chain().insertContentAt({ from: bereich.von, to: bereich.bis }, bereich.html).run()
      }
      return bereiche.length
    },

    // ---- Speichern -----------------------------------------------------------------------------------------------

    _geaendert(): void {
      this.zustand = this.zustand === 'speichert' ? 'speichert' : 'ungespeichert'
      if (this.zustand === 'speichert') nochmal = true
      window.clearTimeout(speicherPlan)
      speicherPlan = window.setTimeout(() => void this.speichern(), SPEICHERN_NACH_MS)
    },

    _taste(ereignis: KeyboardEvent): void {
      if ((ereignis.ctrlKey || ereignis.metaKey) && ereignis.key.toLowerCase() === 's') {
        ereignis.preventDefault()
        void this.speichern()
      } else if (ereignis.key === 'Escape' && this.menue) {
        this.menue = ''
      }
    },

    async speichern(beimVerlassen = false): Promise<void> {
      if (!editor || !daten || this.nurLesen) return
      window.clearTimeout(speicherPlan)
      if (this.zustand === 'speichert') {
        nochmal = true
        return
      }
      if (this.zustand === 'gespeichert') return
      this.zustand = 'speichert'
      nochmal = false
      const inhalt = JSON.stringify({ content_html: editor.getHTML(), stand: daten.stand })
      try {
        const antwort = await fetch(daten.speichern, {
          method: 'POST',
          body: inhalt,
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken() },
          credentials: 'same-origin',
          keepalive: beimVerlassen && new TextEncoder().encode(inhalt).length < KEEPALIVE_MAX_BYTES,
        })
        // Fehlerseiten des Servers (etwa vor der View) sind kein JSON
        const istJson = (antwort.headers.get('Content-Type') || '').includes('application/json')
        const ergebnis = (istJson ? await antwort.json() : { ok: false }) as {
          ok: boolean
          meldung?: string
          stand?: string
        }
        if (!antwort.ok || !ergebnis.ok) {
          this.zustand = 'fehler'
          const meldung =
            ergebnis.meldung ||
            `Speichern fehlgeschlagen (Fehler ${antwort.status}). Ihre Änderungen sind noch nicht gespeichert.`
          if (antwort.status === 409) {
            // Inzwischen festgeschrieben oder von jemand anderem gespeichert: nur noch lesen, Grund bleibt stehen
            this.nurLesen = true
            this.sperrgrund = meldung
            editor.setEditable(false)
          }
          // Dieselbe Meldung bei jedem weiteren Versuch nur einmal als Hinweis
          if (meldung !== this.meldung) showToast(meldung, 'error')
          this.meldung = meldung
          return
        }
        if (ergebnis.stand) daten.stand = ergebnis.stand
        this.meldung = ''
        this.zustand = nochmal ? 'ungespeichert' : 'gespeichert'
      } catch {
        this.zustand = 'fehler'
        this.meldung = 'Keine Verbindung. Ihre Änderungen sind noch nicht gespeichert.'
      }
      if (nochmal) {
        nochmal = false
        this.zustand = 'ungespeichert'
        speicherPlan = window.setTimeout(() => void this.speichern(), SPEICHERN_NACH_MS)
      }
    },
  }
})
