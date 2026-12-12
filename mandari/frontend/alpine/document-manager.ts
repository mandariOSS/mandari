/**
 * Dokumentenliste (Alpine-Komponente `documentManager`).
 *
 * Ansichtsmodus (Karten/Tabelle) und Ordner-Spalte werden in localStorage gemerkt,
 * Dokumente lassen sich einzeln oder per Mehrfachauswahl in Ordner verschieben, Ordner
 * werden über ein Modal angelegt/bearbeitet. Die URLs kommen aus dem View
 * (`document_manager_config`) per `{{ document_manager_config|json_script:"document-manager-config" }}`.
 *
 * Wie in einem Cloud-Speicher (Issue #1820): Menü je Dokument und Ordner, Dialog „Verschieben nach“ für Dokumente,
 * Auswahl und Ordner, Ziehen und Ablegen auf Ordner (Spalte, Unterordner, „Alle Dokumente“), Auswahl in den
 * Papierkorb (auch mit der Entf-Taste), alle auswählen, zentraler Dialog „Teilen“ (Inhalt per htmx aus
 * DocumentShareDialogView bzw. FolderShareDialogView). Welche Ziele gehen, prüft `zielPruefen` nur zur Anzeige; die
 * Befehle entscheiden und die Liste meldet nach dem Neuladen erledigte und abgelehnte Dokumente.
 *
 * Markup: `templates/work/motions/list.html` und die Partials unter `work/motions/partials/`; im neuen
 * Erscheinungsbild `work/motions/neu/liste.html` mit `neu/_liste_*.html`, `neu/_ordner_*.html`,
 * `neu/_dokument_menue.html`, `neu/_verschieben_dialog.html` und `neu/_teilen_dialog.html` (#951, #1820).
 * Der Papierkorb (`neu/papierkorb.html`) nutzt `papierkorbAuswahl`.
 *
 * Echtzeit (Issue #1821): `frontend/js/echtzeit.ts` tauscht die Ablage (`#dokumente-ablage` mit der Konfiguration) aus,
 * wenn andere etwas ändern. Alpine baut die Komponente dann mit der neuen Konfiguration neu auf (Ordnerbaum, Dokumente
 * der Seite). Solange eine Auswahl, ein Dialog, eine Rückfrage oder ein Ziehen läuft, hält `echtzeitHalt` den Austausch
 * an, damit nichts davon verloren geht.
 */

import { defineComponent } from '../js/alpine/component'
import { type ConfirmOptions, confirmAction } from '../js/alpine/confirm-dialog'
import { showToast } from '../js/alpine/toast'
import { csrfToken } from '../js/csrf'
import { readJsonScript } from '../js/json-script'
import { resolveSameOrigin } from '../js/navigation'

const CONFIG_ID = 'document-manager-config'
/** Platzhalter-UUID in den Ordner-URLs, wird clientseitig durch die echte ID ersetzt */
const FOLDER_PLACEHOLDER = '00000000-0000-0000-0000-000000000000'
const VIEW_MODE_KEY = 'docViewMode'
const FOLDER_PANEL_KEY = 'docFolderPanel'
/** Höchstens so viele Ordnerebenen (DocumentFolder.MAX_DEPTH) */
const MAX_TIEFE = 4
/** Datentyp beim Ziehen (nur innerhalb der Liste) */
const ZIEH_TYP = 'application/x-mandari-ablage'
/** Hervorhebung eines Ordners, über dem gerade etwas schwebt */
const ABLAGE_KLASSEN = ['ring-2', 'ring-primary-600', 'bg-primary-50', 'dark:bg-primary-900/30']

/** Ordner im Baum (ablage.ordner_daten) */
export interface OrdnerDaten {
  id: string
  /** '' = oberste Ebene */
  parent: string
  name: string
  color: string
  /** Im Bereich „Nichtöffentliche Vorgänge“: nimmt nichts per Verschieben auf */
  locked: boolean
  /** Darf die Person den Ordner verwalten (umbenennen, verschieben, löschen)? */
  manage: boolean
}

export interface DocumentManagerConfig {
  /** ID des aktuell geöffneten Ordners ('' = Wurzel) */
  currentFolderId: string
  urls: {
    folderCreate: string
    folderUpdate: string
    folderDelete: string
    moveToFolder: string
    trashSelected?: string
    shareDialog?: string
    folderShareDialog?: string
  }
  /** Ordnerbaum (Issue #1820) */
  folders?: OrdnerDaten[]
  /** Dokumente dieser Seite, für „alle auswählen“ */
  documents?: string[]
}

export type ViewMode = 'grid' | 'list'
export type FolderModalMode = 'create' | 'edit'
export type Ablageart = 'dokumente' | 'ordner'

export interface FolderModalState {
  open: boolean
  mode: FolderModalMode
  id: string
  action: string
  deleteAction: string
  name: string
  color: string
  parent: string
  parentName: string
  /** Als Quelle für KI-Entwürfe freigegeben (Wissensbasis, #1488) */
  kiQuelle: boolean
}

export interface VerschiebenState {
  offen: boolean
  art: Ablageart
  ids: string[]
  /** Jetziger Ort ('' = oberste Ebene, null = unbekannt, etwa bei einer Auswahl aus mehreren Ordnern) */
  aktuell: string | null
  titel: string
  /** Gewähltes Ziel ('' = oberste Ebene, null = noch keins) */
  ziel: string | null
}

interface Gezogen {
  art: Ablageart
  ids: string[]
}

function readConfig(): DocumentManagerConfig {
  const config = readJsonScript<DocumentManagerConfig>(CONFIG_ID)
  if (!config) throw new Error(`Dokumentenlisten-Konfiguration #${CONFIG_ID} fehlt`)
  return config
}

function closedFolderModal(): FolderModalState {
  return {
    open: false,
    mode: 'create',
    id: '',
    action: '',
    deleteAction: '',
    name: '',
    color: '',
    parent: '',
    parentName: 'Alle Dokumente',
    kiQuelle: false,
  }
}

function geschlossenesVerschieben(): VerschiebenState {
  return { offen: false, art: 'dokumente', ids: [], aktuell: null, titel: '', ziel: null }
}

function dokumente(anzahl: number): string {
  return anzahl === 1 ? '1 Dokument' : `${anzahl} Dokumente`
}

/** Ordnerbaum mit Tiefe (oberste Ebene = 1) und Höhe des Teilbaums (Ordner allein = 1) */
export class Ordnerbaum {
  private readonly ordner = new Map<string, OrdnerDaten>()

  constructor(liste: OrdnerDaten[]) {
    for (const eintrag of liste) this.ordner.set(eintrag.id, eintrag)
  }

  get(id: string): OrdnerDaten | undefined {
    return this.ordner.get(id)
  }

  tiefe(id: string): number {
    let tiefe = 0
    let knoten = this.ordner.get(id)
    while (knoten && tiefe <= MAX_TIEFE + 1) {
      tiefe += 1
      knoten = knoten.parent ? this.ordner.get(knoten.parent) : undefined
    }
    return tiefe
  }

  /** Liegt `id` in `vorfahr` (oder ist er es)? */
  liegtIn(id: string, vorfahr: string): boolean {
    let knoten = this.ordner.get(id)
    let schritte = 0
    while (knoten && schritte <= MAX_TIEFE + 1) {
      if (knoten.id === vorfahr) return true
      knoten = knoten.parent ? this.ordner.get(knoten.parent) : undefined
      schritte += 1
    }
    return false
  }

  hoehe(id: string): number {
    let hoehe = 1
    for (const kind of this.ordner.values()) {
      if (kind.parent === id) hoehe = Math.max(hoehe, 1 + this.hoehe(kind.id))
    }
    return hoehe
  }
}

/**
 * Kann `ziel` ('' = oberste Ebene) die gezogenen bzw. gewählten Dokumente oder den Ordner aufnehmen? Nicht der
 * jetzige Ort, nie „Nichtöffentliche Vorgänge“, ein Ordner nie in sich selbst oder einen eigenen Unterordner und
 * nur, solange die vier Ebenen reichen. Die Befehle prüfen dasselbe und dazu die Rechte.
 */
export function zielPruefen(
  baum: Ordnerbaum,
  art: Ablageart,
  ids: string[],
  aktuell: string | null,
  ziel: string,
): boolean {
  if (!ids.length) return false
  if (aktuell !== null && ziel === aktuell) return false
  if (ziel !== '') {
    const ordner = baum.get(ziel)
    if (!ordner || ordner.locked) return false
  }
  if (art === 'ordner') {
    const quelle = ids[0] ?? ''
    if (ziel !== '' && baum.liegtIn(ziel, quelle)) return false
    const tiefe = ziel === '' ? 0 : baum.tiefe(ziel)
    if (tiefe + baum.hoehe(quelle) > MAX_TIEFE) return false
  }
  return true
}

/**
 * Unsichtbares Formular per POST absenden (Weiterleitung und Meldung wie bei einem normalen Formular). Nur an Adressen
 * derselben Herkunft; die Adressen stehen in der Konfiguration der Seite.
 */
function absenden(url: string, felder: Record<string, string>): void {
  const ziel = resolveSameOrigin(url)
  if (!ziel) return
  const formular = document.createElement('form')
  formular.method = 'post'
  formular.action = ziel
  formular.hidden = true
  const werte: Record<string, string> = { csrfmiddlewaretoken: csrfToken(), ...felder }
  for (const [name, wert] of Object.entries(werte)) {
    const feld = document.createElement('input')
    feld.type = 'hidden'
    feld.name = name
    feld.value = wert
    formular.append(feld)
  }
  document.body.append(formular)
  formular.submit()
}

/** Adresse der Seite, auf die eine Aktion zurückführt (ohne Seitenzahl) */
function hier(): string {
  const url = new URL(window.location.href)
  url.searchParams.delete('page')
  return url.pathname + url.search
}

/** Ein Feld, das Entf und Escape selbst braucht; Kästchen und Optionsfelder nicht (sonst greift Entf nach dem Ankreuzen nie) */
function istEingabe(ziel: EventTarget | null): boolean {
  if (ziel instanceof HTMLInputElement && (ziel.type === 'checkbox' || ziel.type === 'radio')) return false
  return ziel instanceof HTMLElement && (ziel.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(ziel.tagName))
}

/** Kleines Etikett neben dem Mauszeiger beim Ziehen („3 Dokumente“) */
function ziehbild(text: string): HTMLElement {
  const bild = document.createElement('div')
  bild.textContent = text
  bild.className =
    'rounded-md bg-primary-600 px-2.5 py-1 text-sm font-medium text-white shadow-md dark:bg-primary-500 dark:text-gray-950'
  bild.style.position = 'fixed'
  bild.style.top = '-100px'
  bild.style.left = '-100px'
  document.body.append(bild)
  window.setTimeout(() => bild.remove(), 0)
  return bild
}

/** Alpine-Komponente: `x-data="documentManager"` */
export const documentManager = defineComponent(() => {
  const config = readConfig()
  const baum = new Ordnerbaum(config.folders ?? [])
  const seite = config.documents ?? []
  let gezogen: Gezogen | null = null
  // Zähler der Anfragen an den Dialog „Teilen“: Nur die zuletzt angeforderte Antwort füllt ihn (teilenOeffnen)
  let teilenAnfrage = 0

  return {
    viewMode: 'list' as ViewMode,

    // Teilen-Modal (work/motions/partials/_share_modal.html)
    showShareModal: false,
    shareMotionId: null as string | null,
    shareMotionTitle: '',
    shareVisibility: 'private',
    addUserEmail: '',

    // Ordner-Ablage
    folderPanelOpen: true,
    selectedIds: [] as string[],
    bulkTargetFolder: '',
    folderModal: closedFolderModal(),

    // Cloud-Speicher (#1820)
    verschieben: geschlossenesVerschieben(),
    teilen: { offen: false, geaendert: false },
    /** Eine Rückfrage ist offen: Entf und Escape gehören dann ihr */
    fragt: false,
    /** Gerade wird ein Dokument oder Ordner gezogen */
    zieht: false,

    init(): void {
      const stored = localStorage.getItem(VIEW_MODE_KEY)
      if (stored === 'grid' || stored === 'list') {
        this.viewMode = stored
      } else {
        this.viewMode = 'list'
        localStorage.setItem(VIEW_MODE_KEY, 'list')
      }
      this.folderPanelOpen = localStorage.getItem(FOLDER_PANEL_KEY) !== 'closed'
      this.ziehenEinrichten(this.$root as HTMLElement)
    },

    /**
     * `data-echtzeit-halt` an der Ablage: Solange etwas davon läuft, tauscht die Seite sie nicht aus (Issue #1821).
     * `null` entfernt das Attribut.
     */
    get echtzeitHalt(): string | null {
      const laeuft =
        this.selectedIds.length > 0 ||
        this.verschieben.offen ||
        this.teilen.offen ||
        this.folderModal.open ||
        this.showShareModal ||
        this.fragt ||
        this.zieht
      return laeuft ? '1' : null
    },

    setViewMode(mode: ViewMode): void {
      this.viewMode = mode
      localStorage.setItem(VIEW_MODE_KEY, mode)
    },

    toggleFolderPanel(): void {
      this.folderPanelOpen = !this.folderPanelOpen
      localStorage.setItem(FOLDER_PANEL_KEY, this.folderPanelOpen ? 'open' : 'closed')
    },

    openFolderCreate(): void {
      this.folderModal = {
        ...closedFolderModal(),
        open: true,
        mode: 'create',
        action: config.urls.folderCreate,
        parent: config.currentFolderId,
      }
    },

    openFolderEdit(
      id: string,
      name: string,
      color: string,
      parentId: string,
      parentName: string,
      kiQuelle = false,
    ): void {
      this.folderModal = {
        open: true,
        mode: 'edit',
        id,
        action: config.urls.folderUpdate.replace(FOLDER_PLACEHOLDER, id),
        deleteAction: config.urls.folderDelete.replace(FOLDER_PLACEHOLDER, id),
        name,
        color,
        parent: parentId,
        parentName,
        kiQuelle,
      }
    },

    /**
     * Kleines Menü („In Ordner verschieben“) fest am Knopf ausrichten: In der Tabelle mit waagerechtem Scrollen schnitt
     * deren Rahmen es in den unteren Zeilen ab (#1018). Reicht der Platz unten nicht, öffnet es nach oben.
     */
    menueAnKnopf(knopf: HTMLElement | undefined, menue: HTMLElement | undefined): void {
      if (!knopf || !menue) return
      const rand = 8
      const k = knopf.getBoundingClientRect()
      const breite = menue.offsetWidth
      const hoehe = menue.offsetHeight
      const passtUnten = window.innerHeight - k.bottom - rand >= hoehe + 4
      const oben = passtUnten || k.top - rand < hoehe + 4 ? k.bottom + 4 : k.top - hoehe - 4
      menue.style.top = `${Math.max(rand, Math.min(oben, window.innerHeight - hoehe - rand))}px`
      menue.style.left = `${Math.max(rand, Math.min(k.right - breite, window.innerWidth - breite - rand))}px`
    },

    moveDocuments(ids: string[], folderId: string): void {
      if (!ids.length) return
      const formData = new FormData()
      for (const id of ids) formData.append('motion_ids', id)
      formData.append('folder', folderId || '')
      fetch(config.urls.moveToFolder, {
        method: 'POST',
        headers: { 'X-Requested-With': 'XMLHttpRequest', 'X-CSRFToken': csrfToken() },
        body: formData,
      })
        .then((r) => r.json())
        .then(() => window.location.reload())
        .catch(() => window.location.reload())
    },

    // ---------------------------------------------------------------------------------------------------------------
    // Auswahl
    // ---------------------------------------------------------------------------------------------------------------

    /** Sind alle Dokumente dieser Seite ausgewählt? */
    get alleAusgewaehlt(): boolean {
      return seite.length > 0 && seite.every((id) => this.selectedIds.includes(id))
    },

    get teilweiseAusgewaehlt(): boolean {
      return this.selectedIds.length > 0 && !this.alleAusgewaehlt
    },

    get auswahlText(): string {
      return `${this.selectedIds.length} ausgewählt`
    },

    alleUmschalten(an: boolean): void {
      this.selectedIds = an ? [...seite] : []
    },

    /** „Alle auswählen“ zeigt eine Teilauswahl als Strich (nur als Eigenschaft setzbar, `x-effect`) */
    teilweiseZeigen(feld: HTMLInputElement): void {
      feld.indeterminate = this.teilweiseAusgewaehlt
    },

    auswahlAufheben(): void {
      this.selectedIds = []
    },

    /** Entf legt die Auswahl in den Papierkorb, Escape hebt sie auf (nicht in Feldern und offenen Dialogen). */
    taste(event: KeyboardEvent): void {
      if (!this.selectedIds.length || istEingabe(event.target)) return
      if (this.fragt || this.verschieben.offen || this.teilen.offen || this.folderModal.open) return
      // Tasten aus einem Menü (Knopf oder Eintrag) gehören dem Menü: Escape schließt es, die Auswahl bleibt
      if (event.target instanceof Element && event.target.closest('[role="menu"], [aria-haspopup="menu"]')) return
      if (event.key === 'Delete') {
        event.preventDefault()
        this.inDenPapierkorb([...this.selectedIds])
      } else if (event.key === 'Escape') {
        this.selectedIds = []
      }
    },

    /** Im geöffneten Ordner auch die Dokumente der Unterordner zeigen (``?unterordner=1``) oder nicht */
    unterordnerUmschalten(an: boolean): void {
      const url = new URL(window.location.href)
      if (an) url.searchParams.set('unterordner', '1')
      else url.searchParams.delete('unterordner')
      url.searchParams.delete('page')
      window.location.assign(url.toString())
    },

    // ---------------------------------------------------------------------------------------------------------------
    // Papierkorb und Ordner löschen
    // ---------------------------------------------------------------------------------------------------------------

    inDenPapierkorb(ids: string[]): void {
      const url = config.urls.trashSelected
      if (!ids.length || !url) return
      this.fragt = true
      void confirmAction({
        title: 'In den Papierkorb legen',
        message: `${dokumente(ids.length)} ${ids.length === 1 ? 'kommt' : 'kommen'} in den Papierkorb. Dort lässt sich alles wiederherstellen.`,
        confirmText: 'In den Papierkorb',
        variant: 'warning',
      }).then((ok) => {
        this.fragt = false
        if (!ok) return
        const daten = new FormData()
        for (const id of ids) daten.append('motion_ids', id)
        fetch(url, {
          method: 'POST',
          headers: { 'X-Requested-With': 'XMLHttpRequest', 'X-CSRFToken': csrfToken() },
          body: daten,
        })
          .then(() => window.location.reload())
          .catch(() => showToast('Die Dokumente konnten nicht in den Papierkorb gelegt werden.', 'error'))
      })
    },

    ordnerLoeschen(id: string, name: string, parentName: string): void {
      // Solange die Rückfrage offen ist, gehören Entf und Escape ihr (taste), nicht der Auswahl
      this.fragt = true
      void confirmAction({
        title: 'Ordner löschen',
        message: `„${name}“ wird gelöscht. Dokumente und Unterordner darin wandern nach „${parentName}“.`,
        confirmText: 'Ordner löschen',
        variant: 'danger',
      }).then((ok) => {
        this.fragt = false
        if (!ok) return
        // Den geöffneten Ordner gibt es danach nicht mehr: dann führt die Antwort in den übergeordneten
        const zurueck = config.currentFolderId === id ? '' : hier()
        absenden(config.urls.folderDelete.replace(FOLDER_PLACEHOLDER, id), zurueck ? { next: zurueck } : {})
      })
    },

    // ---------------------------------------------------------------------------------------------------------------
    // Verschieben nach (Dialog)
    // ---------------------------------------------------------------------------------------------------------------

    /**
     * Dialog für Dokumente: ein Dokument (Titel und jetziger Ordner) oder die Auswahl (ohne Titel; ``aktuell`` nur,
     * wenn alle ausgewählten Dokumente in einem Ordner liegen, also im geöffneten Ordner ohne Unterordner).
     */
    verschiebenOeffnen(ids: string[], titel = '', aktuell: string | null = null): void {
      if (!ids.length) return
      this.verschieben = {
        offen: true,
        art: 'dokumente',
        ids: [...ids],
        aktuell,
        titel: ids.length === 1 && titel ? `„${titel}“ verschieben` : `${dokumente(ids.length)} verschieben`,
        ziel: null,
      }
    },

    verschiebenOrdnerOeffnen(id: string): void {
      const ordner = baum.get(id)
      if (!ordner) return
      this.verschieben = {
        offen: true,
        art: 'ordner',
        ids: [id],
        aktuell: ordner.parent,
        titel: `Ordner „${ordner.name}“ verschieben`,
        ziel: null,
      }
    },

    zielErlaubt(ziel: string): boolean {
      const v = this.verschieben
      return zielPruefen(baum, v.art, v.ids, v.aktuell, ziel)
    },

    verschiebenBereit(): boolean {
      return this.verschieben.ziel !== null && this.zielErlaubt(this.verschieben.ziel)
    },

    verschiebenAusfuehren(): void {
      if (!this.verschiebenBereit()) return
      const { art, ids, ziel } = this.verschieben
      this.verschieben.offen = false
      this.ablegen(art, ids, ziel ?? '')
    },

    ablegen(art: Ablageart, ids: string[], ziel: string): void {
      if (art === 'ordner') this.ordnerVerschieben(ids[0] ?? '', ziel)
      else this.moveDocuments(ids, ziel)
    },

    /**
     * Ordner unter ein anderes Ziel hängen (Befehl work.folder.update). Nur das Ziel: Name und Farbe bleiben, wie sie
     * gespeichert sind, auch wenn jemand sie nach dem Laden der Liste geändert hat.
     */
    ordnerVerschieben(id: string, ziel: string): void {
      if (!baum.get(id)) return
      absenden(config.urls.folderUpdate.replace(FOLDER_PLACEHOLDER, id), { parent: ziel, next: hier() })
    },

    // ---------------------------------------------------------------------------------------------------------------
    // Ziehen und Ablegen
    // ---------------------------------------------------------------------------------------------------------------

    /**
     * Ziehen per Delegation am Rahmen der Liste: Zeilen und Kacheln (`data-dokument`, mit der Auswahl, wenn die Zeile
     * dazugehört) und Ordner (`data-ordner`) auf Ordner (`data-ziel-ordner`, '' = „Alle Dokumente“). Ohne Maus (Handy,
     * Tastatur) bleibt „Verschieben nach …“ im Menü.
     */
    ziehenEinrichten(rahmen: HTMLElement): void {
      const markieren = (el: Element | null, an: boolean): void => {
        if (el) for (const klasse of ABLAGE_KLASSEN) el.classList.toggle(klasse, an)
      }
      const zielVon = (event: Event): HTMLElement | null =>
        event.target instanceof Element ? event.target.closest<HTMLElement>('[data-ziel-ordner]') : null
      const passt = (el: HTMLElement): boolean =>
        gezogen !== null && zielPruefen(baum, gezogen.art, gezogen.ids, null, el.dataset.zielOrdner ?? '')

      rahmen.addEventListener('dragstart', (event) => {
        const el = event.target instanceof Element ? event.target : null
        const dokument = el?.closest<HTMLElement>('[data-dokument]')
        const ordner = el?.closest<HTMLElement>('[data-ordner]')
        if (dokument?.dataset.dokument) {
          const id = dokument.dataset.dokument
          gezogen = { art: 'dokumente', ids: this.selectedIds.includes(id) ? [...this.selectedIds] : [id] }
        } else if (ordner?.dataset.ordner) {
          gezogen = { art: 'ordner', ids: [ordner.dataset.ordner] }
        } else {
          return
        }
        this.zieht = true
        const daten = event.dataTransfer
        if (!daten) return
        daten.effectAllowed = 'move'
        daten.setData(ZIEH_TYP, JSON.stringify(gezogen))
        const text =
          gezogen.art === 'ordner' ? (baum.get(gezogen.ids[0] ?? '')?.name ?? 'Ordner') : dokumente(gezogen.ids.length)
        daten.setData('text/plain', text)
        daten.setDragImage(ziehbild(text), -12, -8)
      })

      rahmen.addEventListener('dragover', (event) => {
        const ziel = zielVon(event)
        if (!ziel || !passt(ziel)) return
        event.preventDefault()
        if (event.dataTransfer) event.dataTransfer.dropEffect = 'move'
        markieren(ziel, true)
      })

      rahmen.addEventListener('dragleave', (event) => {
        const ziel = zielVon(event)
        if (ziel && !(event.relatedTarget instanceof Node && ziel.contains(event.relatedTarget))) markieren(ziel, false)
      })

      rahmen.addEventListener('drop', (event) => {
        const ziel = zielVon(event)
        if (!ziel || !gezogen || !passt(ziel)) return
        event.preventDefault()
        markieren(ziel, false)
        const { art, ids } = gezogen
        gezogen = null
        this.zieht = false
        this.ablegen(art, ids, ziel.dataset.zielOrdner ?? '')
      })

      rahmen.addEventListener('dragend', () => {
        gezogen = null
        this.zieht = false
        for (const el of rahmen.querySelectorAll('[data-ziel-ordner]')) markieren(el, false)
      })
    },

    // ---------------------------------------------------------------------------------------------------------------
    // Teilen (Dialog)
    // ---------------------------------------------------------------------------------------------------------------

    teilenDokument(id: string): void {
      if (config.urls.shareDialog) this.teilenOeffnen(config.urls.shareDialog.replace(FOLDER_PLACEHOLDER, id))
    },

    teilenOrdner(id: string): void {
      if (config.urls.folderShareDialog)
        this.teilenOeffnen(config.urls.folderShareDialog.replace(FOLDER_PLACEHOLDER, id))
    },

    /** Inhalt laden, dann öffnen (die Fokusfalle braucht einen Inhalt mit Bedienelementen); Fokus ins Adressfeld. */
    teilenOeffnen(url: string): void {
      const inhalt = document.getElementById('teilen-inhalt')
      if (!inhalt) return
      // Wer schnell nacheinander zwei Einträge teilt, bekommt den zweiten: Ältere Antworten und Fehler zählen nicht
      teilenAnfrage += 1
      const anfrage = teilenAnfrage
      fetch(url, { headers: { 'HX-Request': 'true' }, credentials: 'same-origin' })
        .then((antwort) => (antwort.ok ? antwort.text() : Promise.reject(new Error(String(antwort.status)))))
        .then((html) => {
          if (anfrage !== teilenAnfrage) return
          inhalt.innerHTML = html
          window.htmx.process(inhalt)
          this.teilen = { offen: true, geaendert: false }
          this.$nextTick(() => inhalt.querySelector<HTMLElement>('[autofocus]')?.focus())
        })
        .catch(() => {
          if (anfrage === teilenAnfrage) showToast('Die Freigaben konnten nicht geladen werden.', 'error')
        })
    },

    /** Schließen; nach einer Änderung lädt die Liste neu, damit Sichtbarkeit und Symbole stimmen. */
    teilenSchliessen(): void {
      this.teilen.offen = false
      if (this.teilen.geaendert) window.location.reload()
    },

    openShareModal(motionId: string, title: string, visibility: string): void {
      this.shareMotionId = motionId
      this.shareMotionTitle = title
      this.shareVisibility = visibility
      this.showShareModal = true
    },

    closeShareModal(): void {
      this.showShareModal = false
      this.shareMotionId = null
      this.shareMotionTitle = ''
      this.addUserEmail = ''
    },
  }
})

/**
 * Auswahl im Papierkorb (`x-data="papierkorbAuswahl"` am Formular in `work/motions/neu/papierkorb.html`, #1820):
 * alle auswählen, Auswahl wiederherstellen oder endgültig löschen, jeweils nach Rückfrage. Das Formular geht an
 * TrashSelectionView (je Dokument der Befehl, Rückmeldung als Meldung auf der Seite).
 */
export const papierkorbAuswahl = defineComponent(() => ({
  ausgewaehlt: [] as string[],

  ids(): string[] {
    const felder = (this.$root as HTMLElement).querySelectorAll<HTMLInputElement>('input[name="motion_ids"]')
    return Array.from(felder, (feld) => feld.value)
  },

  get alleAusgewaehlt(): boolean {
    const ids = this.ids()
    return ids.length > 0 && ids.every((id) => this.ausgewaehlt.includes(id))
  },

  get teilweiseAusgewaehlt(): boolean {
    return this.ausgewaehlt.length > 0 && !this.alleAusgewaehlt
  },

  get auswahlText(): string {
    return `${this.ausgewaehlt.length} ausgewählt`
  },

  alleUmschalten(an: boolean): void {
    this.ausgewaehlt = an ? this.ids() : []
  },

  teilweiseZeigen(feld: HTMLInputElement): void {
    feld.indeterminate = this.teilweiseAusgewaehlt
  },

  wiederherstellen(): void {
    this.ausfuehren('restore', {
      title: 'Auswahl wiederherstellen',
      message: `${dokumente(this.ausgewaehlt.length)} ${this.ausgewaehlt.length === 1 ? 'kehrt' : 'kehren'} als Entwurf zurück.`,
      confirmText: 'Wiederherstellen',
      variant: 'info',
    })
  },

  endgueltigLoeschen(): void {
    this.ausfuehren('purge', {
      title: 'Endgültig löschen',
      message: `${dokumente(this.ausgewaehlt.length)} ${this.ausgewaehlt.length === 1 ? 'wird' : 'werden'} unwiderruflich gelöscht. Diese Aktion kann nicht rückgängig gemacht werden.`,
      confirmText: 'Endgültig löschen',
      variant: 'danger',
    })
  },

  ausfuehren(aktion: string, frage: ConfirmOptions): void {
    if (!this.ausgewaehlt.length) return
    const formular = this.$root as HTMLFormElement
    void confirmAction(frage).then((ok) => {
      if (!ok) return
      const feld = formular.querySelector<HTMLInputElement>('input[name="aktion"]')
      if (feld) feld.value = aktion
      formular.submit()
    })
  },
}))

/**
 * Schalter „Herunterladen erlauben“ im Dialog „Freigeben“ (templates/work/motions/partials/_share_modal.html,
 * Issue #582): Das Feld geht nur mit, wenn jemand den Schalter bedient hat; beim Öffnen des Dialogs steht er wieder
 * auf „an“ und unberührt. Vorher Inline-Objekt mit Pfeilfunktion im `x-init` (CSP-Build, #172).
 */
/**
 * „Gäste dürfen herunterladen“ im Dialog „Teilen“ (Issue #1820): Das versteckte Feld geht nur mit, wenn jemand den
 * Schalter bedient hat (``freigaben.download_update``). Wer eine Person nur mit neuer Stufe erneut einträgt, schaltet
 * ein abgeschaltetes Herunterladen so nicht wieder an. ``data-wert`` und ``data-geaendert`` übernehmen die Wahl, wenn
 * der Dialog nach einer Rückfrage neu zeichnet.
 */
export const teilenHerunterladen = defineComponent(() => ({
  wert: '1',
  geaendert: false,

  init() {
    this.wert = this.$el.dataset.wert === '0' ? '0' : '1'
    this.geaendert = this.$el.dataset.geaendert === '1'
  },

  umschalten(event: Event): void {
    if (!(event.target instanceof HTMLInputElement)) return
    this.wert = event.target.checked ? '1' : '0'
    this.geaendert = true
  },
}))

export const freigabeHerunterladen = defineComponent(() => ({
  herunterladen: true,
  herunterladenGeaendert: false,

  init() {
    this.$watch('showShareModal', (offen: boolean) => {
      if (!offen) return
      this.herunterladen = true
      this.herunterladenGeaendert = false
    })
  },
}))
