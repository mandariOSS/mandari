/**
 * Sitzungsvorbereitung (Alpine-Komponente `preparationApp`).
 *
 * TOP-Navigation, Position/Ergebnis, private Notiz, Redebeitrag (TipTap über
 * `window.MandariEditor`), Diskussions-Thread mit WebSocket/Polling, PDF-Vorschau mit
 * Anmerkungen, Anhänge, Zusammenfassung und Autosave. Die Konfiguration kommt aus dem
 * View (`prepare_config`) per `{{ prepare_config|json_script:"prepare-config" }}`.
 *
 * Gespeichert wird über den Speicherdienst (frontend/js/speichern.ts, #854). Was der Server noch nicht bestätigt
 * hat, wird zusätzlich im Browser gesichert (frontend/js/eingaben-sicherung.ts, je Konto und Organisation) und nach
 * einem Neuladen angeboten; was inzwischen anderweitig geändert wurde, nennt der Hinweis als Konflikt.
 *
 * Markup: `templates/work/meetings/prepare.html` und die `_prepare_*`-Partials.
 * Icons werden vom MutationObserver (frontend/js/icons.ts) nachgezogen.
 */

import type { Editor } from '@tiptap/core'
import type { E2EAngaben } from '../e2e/kommentare'
import type { FormatState } from '../editor/index'
import { defineComponent } from '../js/alpine/component'
import { confirmAction } from '../js/alpine/confirm-dialog'
import { showToast } from '../js/alpine/toast'
import {
  type AngebotenesFeld,
  beiAbmeldungSperren,
  Eingabensicherung,
  type Felder,
  type SicherungsZiel,
  uebernehmbar,
  vergleichen,
} from '../js/eingaben-sicherung'
import { readJsonScript } from '../js/json-script'
import { type JsonAntwort, type SpeicherAuftrag, Speicherdienst, type SpeicherStand } from '../js/speichern'

// ---- Konfiguration aus dem View -------------------------------------------------

export interface PreparedPaper {
  id: string
  name: string
  reference: string
  paperType: string
  consultationCount: number
  consultations: Array<Record<string, unknown>>
}

export interface PreparedFile {
  id: string
  name: string
  url: string
  previewUrl: string
  mimeType: string
  isPdf: boolean
  size: string
  pageCount: number
  /** Anzahl Anmerkungen (wird nach dem Laden der Anmerkungen aktualisiert) */
  annotations: number
}

export interface PreparedDocument {
  id: string
  title: string
  url: string
  type: string
  addedBy: string
  paperId: string | null
  sharedAcrossCommittees: boolean
}

export interface PreparedItem {
  id: string
  number: string
  name: string
  /** Öffentlicher Teil der Tagesordnung (nur die neue Vorbereitung gliedert danach, #856) */
  isPublic?: boolean
  /** „Zurückgezogen“ bzw. „In der Quelle gelöscht“, leer solange es den TOP im RIS gibt (Issue #524) */
  withdrawn: string
  /** Erklärung, wenn die Arbeitsdaten nach einer Neuveröffentlichung nicht sicher zu diesem TOP gehören (Issue #547) */
  withdrawnHint: string
  position: string
  /** Eigene Position bei „Andere“ (`other`), sonst leer */
  positionText: string
  isFinal: boolean
  reasoning: string
  outcome: string
  setBy: string | null
  crossPositions: Array<Record<string, unknown>>
  privateNote: string
  hasSpeechNote: boolean
  speechTitle: string
  speechContent: string
  speechDuration: number
  speechShared: boolean
  speechLinkedDocument: { id: string; title: string } | null
  sharedSpeeches: Array<{ author: string; content: string }>
  paper: PreparedPaper | null
  hasFiles: boolean
  files: PreparedFile[]
  documents: PreparedDocument[]
  documentLinks: Array<{ id: string; title: string; url: string }>
  notesCount: number
}

export interface PrepareConfig {
  orgSlug: string
  /** Ende-zu-Ende-Verschlüsselung der Diskussion (Issue #1697): aktiv = diese Person schreibt nur verschlüsselt */
  e2e?: { aktiv: boolean; org: string }
  meetingId: string
  /** Gremium und Datum der Sitzung („Rat, 12.03.2026“) für den Klartext verschlüsselter Beiträge am TOP */
  sitzung?: string
  /** Kennung des Kontos für die Sicherung im Browser (nie der Name) */
  accountId: string
  /** Kennung der Organisation: Die Sicherung im Browser gilt je Organisation wie die Vorbereitung selbst */
  orgId: string
  currentUser: string
  positionLabels: Record<string, string>
  orgNotes: string
  items: PreparedItem[]
  urls: {
    /** GET: HTML der Zusammenfassung */
    summary: string
  }
}

// ---- Zustandstypen ----------------------------------------------------------------

type JsonResponse = JsonAntwort

export interface ThreadNote {
  id: string
  content: string
  source?: string
  /** Ende-zu-Ende verschlüsselt (Issue #1697): Angaben zum Entschlüsseln; `content` füllt der Browser */
  e2e?: E2EAngaben | null
  e2e_hinweis?: string
  /** Nach einer Neuveröffentlichung im RIS umgehängt: Herkunft aus dem Klartext */
  e2e_herkunft?: string
  [key: string]: unknown
}

/** Anlage aus der Supplementary-API (Link oder Datei) */
export interface SupplementaryDoc {
  id: string
  title: string
  url?: string
  document_type?: string
  added_by?: string
  is_from_other_item?: boolean
  preview_kind?: string
  preview_id?: string
  preview_url?: string
  annotations?: number
  [key: string]: unknown
}

export interface Annotation {
  id: string
  page: number
  content: string
  created_at: string
  [key: string]: unknown
}

/** Quelle der Vorschau (RIS-Datei oder eigene Anlage) — trägt den Anmerkungs-Zähler */
interface PreviewSource {
  annotations?: number
}

interface PreviewState {
  open: boolean
  kind: string | null
  id: string | null
  title: string
  baseSrc: string
  frameSrc: string
  externalUrl: string
  source: PreviewSource | null
}

interface RealtimeMessage {
  type?: string
  event?: string
  comment?: ThreadNote
  comment_id?: string
  agenda_item_id?: string
  position?: {
    position?: string
    position_text?: string
    is_final?: boolean
    outcome?: string
    reasoning?: string
  }
}

type RealtimeMode = 'ws' | 'poll' | 'off'

/** Nicht gespeicherte Eingaben aus einem früheren Aufruf, zur Übernahme angeboten */
export interface SicherungsAngebot {
  /** TOP-Kennung bzw. `SITZUNGSNOTIZEN` */
  top: string
  /** „TOP 2“ bzw. „Sitzungsnotizen“ */
  titel: string
  /** Angebotene Felder je Bereich, mit Zeitpunkt der Eingabe und Konflikt */
  bereiche: Record<string, Record<string, AngebotenesFeld>>
}

const CONFIG_ID = 'prepare-config'

/** Entschlüsselte Beiträge der Diskussion (Issue #1697), je Kennung; nur im Speicher dieser Seite */
const gelesen = new Map<string, { content: string; hinweis: string; herkunft: string; ok: boolean; zeit: number }>()
/** Nicht Lesbares (etwa Schlüssel noch nicht da) frühestens nach einer Minute erneut versuchen */
const NEU_VERSUCHEN_NACH = 60_000

/** Position „Andere“: eigener Text in `positionText` (`AgendaItemPosition.POSITION_TEXT_MAX`, 200 Zeichen) */
export const EIGENE_POSITION = 'other'
export const EIGENE_POSITION_MAX = 200

const POSITION_DOTS: Record<string, string> = {
  for: 'bg-green-500',
  against: 'bg-red-500',
  abstain: 'bg-gray-400',
  defer: 'bg-purple-500',
  refer: 'bg-indigo-500',
  amended: 'bg-amber-500',
  info: 'bg-blue-500',
  open: 'bg-gray-400 dark:bg-gray-500',
}

const POSITION_CHIPS: Record<string, string> = {
  for: 'bg-green-50 dark:bg-green-900/30 text-green-700 dark:text-green-300',
  against: 'bg-red-50 dark:bg-red-900/30 text-red-700 dark:text-red-300',
  abstain: 'bg-gray-100 dark:bg-gray-700 text-gray-600 dark:text-gray-300',
  defer: 'bg-purple-50 dark:bg-purple-900/30 text-purple-700 dark:text-purple-300',
  refer: 'bg-indigo-50 dark:bg-indigo-900/30 text-indigo-700 dark:text-indigo-300',
  amended: 'bg-amber-50 dark:bg-amber-900/30 text-amber-700 dark:text-amber-300',
  info: 'bg-blue-50 dark:bg-blue-900/30 text-blue-700 dark:text-blue-300',
}

/** Bezeichnung der Positionsfelder in Speichermeldungen („Begründung zu TOP 2 nicht gespeichert …“) */
const POSITIONSFELDER: Record<string, string> = {
  position: 'Position',
  position_text: 'Eigene Position',
  reasoning: 'Begründung',
  outcome: 'Ergebnis',
  is_final: 'Endgültig-Markierung',
}

/** Sicherung im Browser: Ziel der Sitzungsnotizen (kein TOP) */
const SITZUNGSNOTIZEN = 'sitzung'

type GesicherteEigenschaft =
  | 'position'
  | 'positionText'
  | 'reasoning'
  | 'outcome'
  | 'isFinal'
  | 'privateNote'
  | 'speechContent'
  | 'speechTitle'
  | 'speechDuration'
  | 'speechShared'

/** Gesicherte Felder („Bereich.Feld“ wie gesendet) mit ihrem Platz am TOP und ihrer Bezeichnung */
const GESICHERTE_FELDER: Record<string, { eigenschaft: GesicherteEigenschaft; name: string }> = {
  'position.position': { eigenschaft: 'position', name: 'Position' },
  'position.position_text': { eigenschaft: 'positionText', name: 'Eigene Position' },
  'position.reasoning': { eigenschaft: 'reasoning', name: 'Begründung' },
  'position.outcome': { eigenschaft: 'outcome', name: 'Ergebnis' },
  'position.is_final': { eigenschaft: 'isFinal', name: 'Endgültig-Markierung' },
  'notiz.content': { eigenschaft: 'privateNote', name: 'Notiz' },
  'rede.content': { eigenschaft: 'speechContent', name: 'Redebeitrag' },
  'rede.title': { eigenschaft: 'speechTitle', name: 'Titel des Redebeitrags' },
  'rede.estimated_duration': { eigenschaft: 'speechDuration', name: 'Redezeit' },
  'rede.is_shared': { eigenschaft: 'speechShared', name: 'Teilen des Redebeitrags' },
}

/** Bezeichnung eines gesicherten Felds im Hinweis */
function feldname(bereich: string, feld: string): string {
  return GESICHERTE_FELDER[`${bereich}.${feld}`]?.name || 'Sitzungsnotizen'
}

/** „TOP 2 (Begründung, Notiz)“ bzw. „Sitzungsnotizen“; nur Konflikte oder alle Felder */
function angebotTeil(angebot: SicherungsAngebot, nurKonflikte: boolean): string {
  if (angebot.top === SITZUNGSNOTIZEN) return angebot.titel
  const namen = Object.entries(angebot.bereiche).flatMap(([bereich, felder]) =>
    Object.entries(felder)
      .filter(([, feld]) => !nurKonflikte || feld.konflikt)
      .map(([feld]) => feldname(bereich, feld)),
  )
  return `${angebot.titel} (${namen.join(', ')})`
}

/** Höchstens drei Teile nennen, den Rest zählen */
function aufzaehlung(teile: string[]): string {
  const genannt = teile.slice(0, 3)
  if (teile.length > 3) genannt.push(`${teile.length - 3} weitere`)
  return genannt.join('; ')
}

/** „vom 10.10. um 14:32“; bei mehreren Eingaben der Zeitraum vom ältesten bis zum jüngsten Feld */
function zeitraum(zeiten: number[]): string {
  const formatiert = (ms: number) => {
    const zeit = new Date(ms)
    return {
      datum: zeit.toLocaleDateString('de-DE', { day: '2-digit', month: '2-digit' }),
      uhrzeit: zeit.toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' }),
    }
  }
  const von = formatiert(Math.min(...zeiten))
  const bis = formatiert(Math.max(...zeiten))
  if (von.datum !== bis.datum) return `vom ${von.datum} um ${von.uhrzeit} bis ${bis.datum} um ${bis.uhrzeit}`
  if (von.uhrzeit !== bis.uhrzeit) return `vom ${von.datum} zwischen ${von.uhrzeit} und ${bis.uhrzeit}`
  return `vom ${von.datum} um ${von.uhrzeit}`
}

const SUMMARY_ERROR = '<p class="text-sm text-red-600">Zusammenfassung konnte nicht geladen werden.</p>'

function readConfig(): PrepareConfig {
  const config = readJsonScript<PrepareConfig>(CONFIG_ID)
  if (!config) throw new Error(`Vorbereitungs-Konfiguration #${CONFIG_ID} fehlt`)
  return config
}

/**
 * Objekt von Alpines Reaktivität ausnehmen (entspricht Vues `markRaw`, auf dem Alpine aufbaut).
 *
 * TipTap-/ProseMirror-Instanzen dürfen nicht in einen reaktiven Proxy gewickelt werden:
 * ProseMirror prüft beim Anwenden einer Transaktion, ob sie auf *demselben* Dokument-Objekt
 * aufbaut. Über den Proxy entstehen Transaktionen auf Proxy-Objekten, und `setContent` bzw.
 * die Toolbar-Befehle scheitern mit „Applying a mismatched transaction".
 */
function markRaw<T extends object>(value: T): T {
  Object.defineProperty(value, '__v_skip', { value: true, configurable: true })
  return value
}

/** Alpine-Komponente: `x-data="preparationApp"` */
export const preparationApp = defineComponent(() => {
  const config = readConfig()
  const base = `/work/${config.orgSlug}/meetings`
  // Außerhalb der Reaktivität; meldet seinen Stand an die Komponente, sobald init() die Wache startet
  let speicherstandMelden: (stand: SpeicherStand) => void = () => {}
  // Ungespeicherte Eingaben je Konto, Organisation, Sitzung und TOP im Browser, bis der Server sie bestätigt
  const sicherung = new Eingabensicherung(config.accountId || '', config.orgId || '', config.meetingId)
  beiAbmeldungSperren(sicherung)
  const speicher = new Speicherdienst({ beiAenderung: (stand) => speicherstandMelden(stand), sicherung })

  return {
    // ---------- Daten ----------
    items: config.items,
    search: '',
    selectedItemId: null as string | null,
    selectedItem: null as PreparedItem | null,
    mobileTab: 'tops',

    // Konstanten
    orgSlug: config.orgSlug,
    meetingId: config.meetingId,
    currentUser: config.currentUser,
    positionLabels: config.positionLabels,

    // Auto-Save-Status (Speicherdienst, #854)
    pendingSaves: 0,
    lastSavedAt: null as string | null,
    saveError: false,
    /** Aufträge, die nach einer Störung automatisch wiederholt werden */
    saveRetrying: 0,
    saveOffline: false,
    saveAnmeldung: '' as SpeicherStand['anmeldung'],
    saveAnmeldungZiel: '',
    /** Endgültig gescheitert (wird nicht wiederholt) */
    saveErrorText: '',
    /** Nicht gespeicherte Eingaben aus einem früheren Aufruf (Sicherung im Browser), zur Übernahme angeboten */
    sicherungAngebot: [] as SicherungsAngebot[],
    _timers: {} as Record<string, number>,
    _pending: {} as Record<string, () => void>,

    // Org-Sitzungsnotizen
    orgNotesOpen: false,
    orgNotes: config.orgNotes,

    // Diskussions-Thread
    thread: [] as ThreadNote[],
    threadLoading: false,
    newComment: '',
    commentVisibility: 'organization',
    commentIsPosition: false,
    realtime: 'off' as RealtimeMode,
    _sockets: [] as WebSocket[],
    _pollTimer: null as number | null,
    _wsWatchdog: null as number | null,

    // Redebeitrag
    speechOpen: false,
    // Die Templates greifen direkt auf `speechEditor` zu (Toolbar-Buttons)
    speechEditor: null as Editor | null,
    speechFormats: {} as Partial<FormatState>,
    speechDurationText: '',
    speechReadonly: false,
    _suppressEditorSave: false,
    _editorItem: null as PreparedItem | null,

    // Anhänge
    docs: [] as SupplementaryDoc[],
    docsLoading: false,
    newLinkTitle: '',
    newLinkUrl: '',
    uploading: false,

    // PDF-Vorschau (Muster RIS-Dokumentvorschau) + Anmerkungen
    preview: {
      open: false,
      kind: null,
      id: null,
      title: '',
      baseSrc: '',
      frameSrc: '',
      externalUrl: '',
      source: null,
    } as PreviewState,
    previewLoading: false,
    annotations: [] as Annotation[],
    annotationsLoading: false,
    newAnnotationText: '',
    newAnnotationPage: 1 as number | string,

    // Modals
    showLegend: false,
    showSummary: false,
    summaryHtml: '',
    summaryLoading: false,
    docModalOpen: false,
    docQuery: '',
    docResults: [] as Array<Record<string, unknown> & { id: string }>,
    docSearching: false,

    // ---------- Computed ----------
    get filteredItems(): PreparedItem[] {
      const q = this.search.trim().toLowerCase()
      if (!q) return this.items
      return this.items.filter(
        (i) => (i.name || '').toLowerCase().includes(q) || String(i.number).toLowerCase().includes(q),
      )
    },
    get positionedCount(): number {
      return this.items.filter((i) => i.position && i.position !== 'open').length
    },
    /** Ausführlicher Speicherstand (bisherige Ansicht; in der neuen Ansicht als Tooltip und Hinweis) */
    get saveStatusText(): string {
      if (this.saveRetrying > 0) {
        // Nicht in der Vorbereitung weiterarbeiten: der neue Tab dient nur der Anmeldung, sonst überschreibt
        // die hier wartende (ältere) Eingabe später eine dort neu getroffene Entscheidung
        if (this.saveAnmeldung === 'zweiter_faktor') {
          return 'Nicht gespeichert: Ihr Konto muss zuerst einen zweiten Faktor einrichten. Bitte in einem neuen Tab erledigen, ihn dann schließen und hier weiterarbeiten. Ihre Eingabe wird danach automatisch gespeichert.'
        }
        if (this.saveAnmeldung) {
          return 'Nicht gespeichert: Ihre Anmeldung ist abgelaufen. Bitte in einem neuen Tab anmelden, ihn dann schließen und hier weiterarbeiten. Ihre Eingabe wird danach automatisch gespeichert.'
        }
        if (this.saveOffline) {
          return 'Nicht gespeichert: keine Verbindung. Bitte die Seite offen lassen, gespeichert wird, sobald die Verbindung wieder steht.'
        }
        return 'Nicht gespeichert: Server gerade nicht erreichbar. Bitte die Seite offen lassen, es wird automatisch erneut versucht.'
      }
      if (this.pendingSaves > 0) return 'Wird gespeichert …'
      if (this.saveErrorText) return this.saveErrorText
      if (this.lastSavedAt) return 'Gespeichert um ' + this.lastSavedAt
      return 'Änderungen werden automatisch gespeichert'
    },
    /**
     * Hinweis auf nicht gespeicherte Eingaben aus einem früheren Aufruf; leer, wenn es keine gibt. Nennt den Zeitpunkt
     * der angebotenen Eingaben und, was inzwischen anderweitig geändert wurde (Übernehmen ersetzt diesen Stand).
     */
    get sicherungText(): string {
      const angebot = this.sicherungAngebot
      if (angebot.length === 0) return ''
      const felder = angebot.flatMap((a) => Object.values(a.bereiche).flatMap((b) => Object.values(b)))
      const teile = aufzaehlung(angebot.map((a) => angebotTeil(a, false)))
      const text = `Nicht gespeicherte Eingaben ${zeitraum(felder.map((f) => f.zeit))}: ${teile}.`
      const konflikte = angebot.filter((a) =>
        Object.values(a.bereiche).some((b) => Object.values(b).some((f) => f.konflikt)),
      )
      if (konflikte.length === 0) return text
      const geaendert = aufzaehlung(konflikte.map((a) => angebotTeil(a, true)))
      return `${text} Inzwischen anderweitig geändert: ${geaendert}. Übernehmen ersetzt diesen Stand.`
    },
    /** Ziel des Hinweises bei abgelaufener Anmeldung bzw. fehlendem zweiten Faktor (öffnet im neuen Tab) */
    get anmeldeAdresse(): string {
      if (this.saveAnmeldung === 'zweiter_faktor' && this.saveAnmeldungZiel) {
        // Nur Ziele derselben Herkunft
        try {
          const ziel = new URL(this.saveAnmeldungZiel, window.location.origin)
          if (ziel.origin === window.location.origin) return ziel.pathname + ziel.search
        } catch {
          /* ungültig: Anmeldeseite */
        }
      }
      // Ohne Rücksprung in die Vorbereitung (siehe saveStatusText)
      return '/accounts/login/'
    },
    get annotationGroups(): Array<{ page: number; entries: Annotation[] }> {
      const byPage: Record<number, Annotation[]> = {}
      for (const a of this.annotations) {
        if (!byPage[a.page]) byPage[a.page] = []
        byPage[a.page].push(a)
      }
      return Object.keys(byPage)
        .map(Number)
        .sort((x, y) => x - y)
        .map((page) => ({ page, entries: byPage[page] }))
    },

    // ---------- Init ----------
    init(): void {
      if (this.items.length > 0) {
        this.selectItem(this.items[0].id)
        if (window.innerWidth >= 1280) this.mobileTab = 'main'
      }
      this.startSpeicherwache()
    },

    // ---------- TOP-Auswahl & Navigation ----------
    selectItem(itemId: string): void {
      if (this.selectedItemId === itemId) return
      this.flushTimers()
      this.closePreview()
      this.selectedItemId = itemId
      this.selectedItem = this.items.find((i) => i.id === itemId) || null
      if (!this.selectedItem) return

      const item = this.selectedItem
      this.speechOpen = !!(item.hasSpeechNote || item.speechLinkedDocument)
      this.speechDurationText = this.formatDuration(item.speechDuration || 0)
      this.speechReadonly = !!item.speechLinkedDocument
      this.thread = []
      this.docs = []

      void this.loadThread()
      void this.loadDocs()
      this.connectRealtime()
      void this.syncSpeechEditor()
      void this.$nextTick(() => {
        const el = document.getElementById('nav-item-' + itemId)
        if (el) el.scrollIntoView({ block: 'nearest' })
      })
    },

    selectByOffset(offset: number): void {
      const list = this.filteredItems
      if (!list.length) return
      const idx = list.findIndex((i) => i.id === this.selectedItemId)
      const next = list[Math.min(list.length - 1, Math.max(0, idx + offset))]
      if (next && next.id !== this.selectedItemId) this.selectItem(next.id)
    },

    handleKeydown(e: KeyboardEvent): void {
      if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return
      if (this.showLegend || this.showSummary || this.docModalOpen) return
      const t = e.target as HTMLElement | null
      const tag = (t?.tagName || '').toLowerCase()
      if (['input', 'textarea', 'select'].includes(tag) || t?.isContentEditable) return
      e.preventDefault()
      this.selectByOffset(e.key === 'ArrowDown' ? 1 : -1)
    },

    // ---------- Auto-Save-Infrastruktur ----------
    queue(key: string, fn: () => void, delay = 800): void {
      window.clearTimeout(this._timers[key])
      this._pending[key] = fn
      this._timers[key] = window.setTimeout(() => {
        delete this._timers[key]
        delete this._pending[key]
        fn()
      }, delay)
    },

    // Debounce pro TOP: die Item-Referenz wird beim Tippen eingefangen,
    // damit ein TOP-Wechsel während der Wartezeit nichts Falsches speichert.
    queueItemSave(prefix: string, item: PreparedItem, fn: (item: PreparedItem) => void, delay = 800): void {
      this.queue(prefix + '-' + item.id, () => fn(item), delay)
    },

    /** Eigene Eingabe in diesem Feld des TOPs wartet noch auf das verzögerte Speichern (`queueItemSave`) */
    eingabeWartet(prefix: string, item: PreparedItem): boolean {
      return `${prefix}-${item.id}` in this._timers
    },

    // ---------- Eingaben aus dem Template (CSP-Build von Alpine: ein Ausdruck, keine Pfeilfunktion, #172) ----------
    /** Feld „Position“ (eigener Text) geändert */
    positionTextGeaendert(): void {
      const item = this.selectedItem
      if (item)
        this.queueItemSave('position-text', item, (it) =>
          this.savePositionFields(it, { position_text: it.positionText }),
        )
    },

    /** Begründung geändert; mit Feld und Höhe wächst es mit (bisheriges Erscheinungsbild) */
    begruendungGeaendert(feld?: HTMLElement, maxRem?: number): void {
      if (feld) this.autoGrow(feld, maxRem)
      const item = this.selectedItem
      if (item) this.queueItemSave('reasoning', item, (it) => this.savePositionFields(it, { reasoning: it.reasoning }))
    },

    /** Titel des Redebeitrags geändert */
    redetitelGeaendert(): void {
      const item = this.selectedItem
      if (item) this.queueItemSave('speech-title', item, (it) => this.saveSpeechFields(it, { title: it.speechTitle }))
    },

    /** Private Notiz geändert; mit Feld und Höhe wächst es mit */
    privateNotizGeaendert(feld?: HTMLElement, maxRem?: number): void {
      if (feld) this.autoGrow(feld, maxRem)
      const item = this.selectedItem
      if (item) this.queueItemSave('private-note', item, (it) => this.savePrivateNote(it))
    },

    /** Notizen der Fraktion zur Sitzung geändert; mit Feld wächst es mit */
    orgNotizenGeaendert(feld?: HTMLElement): void {
      if (feld) this.autoGrow(feld)
      this.queue('org-notes', () => this.saveOrgNotes())
    },

    /** Feld nach dem nächsten Rendern an den Inhalt anpassen (aufgeklappte Notizen) */
    spaeterAnpassen(feld: HTMLElement): void {
      this.$nextTick(() => this.autoGrow(feld))
    },

    /** Suche im Dialog „Dokument verknüpfen“ geändert */
    dokumentSucheGeaendert(): void {
      this.queue('doc-search', () => this.searchDocs(), 300)
    },

    /** Dialog „Dokument verknüpfen“ leer öffnen und die ersten Treffer laden */
    dokumentWahlOeffnen(): void {
      this.docModalOpen = true
      this.docQuery = ''
      this.docResults = []
      void this.searchDocs()
    },

    /** Escape: Legende, Zusammenfassung, Dokumentwahl und Vorschau schließen */
    ueberlagerungenSchliessen(): void {
      this.showLegend = false
      this.showSummary = false
      this.docModalOpen = false
      this.closePreview()
    },

    /** TOP am Handy wählen und zur Bearbeitung wechseln */
    topMobilWaehlen(itemId: string): void {
      this.selectItem(itemId)
      this.mobileTab = 'main'
    },

    /** Anhang: PDFs in der Vorschau statt im neuen Tab */
    anhangOeffnen(event: Event, doc: SupplementaryDoc): void {
      if (!doc.is_pdf) return
      event.preventDefault()
      this.previewDoc(doc)
    },

    /** Enter sendet den Kommentar, Umschalt+Enter macht eine neue Zeile */
    kommentarTaste(event: KeyboardEvent): void {
      if (event.shiftKey) return
      event.preventDefault()
      void this.postComment()
    },

    /** Enter speichert die Anmerkung, Umschalt+Enter macht eine neue Zeile */
    anmerkungTaste(event: KeyboardEvent): void {
      if (event.shiftKey) return
      event.preventDefault()
      void this.addAnnotation()
    },

    /** Vorbereitung einer anderen Sitzung */
    vorbereitungUrl(meetingId: string): string {
      return `${base}/${meetingId}/prepare/`
    },

    /** Dokument in Work (Editor; die alte Adresse /motions/<id>/ leitete nur weiter und verlor dabei die Parameter) */
    dokumentUrl(dokumentId: string): string {
      return `/work/${this.orgSlug}/documents/${dokumentId}/`
    },

    /** Breite des Fortschrittsbalkens „positioniert“ */
    get fortschrittStil(): { width: string } {
      const anteil = this.items.length ? Math.round((this.positionedCount / this.items.length) * 100) : 0
      return { width: `${anteil}%` }
    },

    // Anstehende Debounce-Saves beim TOP-Wechsel NICHT verwerfen, sondern
    // sofort ausfuehren — die Callbacks halten ihre TOP-Referenz, sodass die
    // Eingabe am korrekten (alten) TOP gespeichert wird.
    flushTimers(): void {
      for (const key of Object.keys(this._timers)) {
        window.clearTimeout(this._timers[key])
        delete this._timers[key]
      }
      const pending = this._pending
      this._pending = {}
      for (const key of Object.keys(pending)) {
        try {
          pending[key]()
        } catch (e) {
          console.error('Flush-Save fehlgeschlagen:', key, e)
        }
      }
    },

    /**
     * Speicherstand übernehmen und die Seite bewachen: beim Verbergen bzw. Verlassen sofort senden (keepalive),
     * beim Verlassen mit ungespeicherten Eingaben nachfragen, nach Verbindungsverlust bzw. neuer Anmeldung
     * sofort wiederholen. Einmal je Seite (aus init der bisherigen und der neuen Ansicht).
     */
    startSpeicherwache(): void {
      speicherstandMelden = (stand) => this.uebernehmeSpeicherstand(stand)
      this.serverstandMerken()
      this.sicherungPruefen()
      // Echtzeit erst beim tatsächlichen Verlassen abbauen (nicht in beforeunload: bricht man dort ab, bliebe die
      // Seite ohne Echtzeit); aus dem Zurück-Speicher des Browsers wieder verbinden
      window.addEventListener('pagehide', () => this.teardownRealtime())
      window.addEventListener('pageshow', (e: PageTransitionEvent) => {
        if (e.persisted) this.connectRealtime()
      })
      const verbergen = () => {
        speicher.verbergen = true
        this.flushTimers()
        // Noch nicht Bestätigtes in den localStorage: übersteht so auch das Schließen oder Beenden der Seite
        sicherung.festschreiben()
      }
      document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden') {
          verbergen()
        } else {
          speicher.verbergen = false
          speicher.jetztWiederholen()
        }
      })
      window.addEventListener('pagehide', verbergen)
      window.addEventListener('beforeunload', (e: BeforeUnloadEvent) => {
        // Getipptes sofort senden statt nach 0,8 s; kleine Anfragen überleben das Verlassen (keepalive)
        verbergen()
        // Bleibt die Seite (Verlassen abgebrochen), wieder normal senden
        window.setTimeout(() => {
          speicher.verbergen = document.visibilityState === 'hidden'
        }, 0)
        if (speicher.mussWarnen()) {
          e.preventDefault()
          e.returnValue = ''
        }
      })
      window.addEventListener('online', () => speicher.jetztWiederholen())
      window.addEventListener('focus', () => speicher.jetztWiederholen())
    },

    uebernehmeSpeicherstand(stand: SpeicherStand): void {
      this.pendingSaves = stand.sendet
      this.saveRetrying = stand.wiederholt
      this.saveOffline = stand.offline
      this.saveAnmeldung = stand.anmeldung
      this.saveAnmeldungZiel = stand.anmeldungZiel
      this.saveErrorText = stand.fehler
      this.saveError = stand.wiederholt > 0 || !!stand.fehler
      if (stand.zuletztGespeichert) {
        this.lastSavedAt = stand.zuletztGespeichert.toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' })
      }
    },

    // ---------- Sicherung im Browser (#854) ----------
    /** Wert eines gesicherten Felds auf der Seite (beim Laden der Stand des Servers); `undefined`, wenn es nicht passt */
    feldWert(item: PreparedItem | null, bereich: string, feld: string): unknown {
      if (bereich === SITZUNGSNOTIZEN) return feld === 'notes' ? this.orgNotes : undefined
      const platz = GESICHERTE_FELDER[`${bereich}.${feld}`]
      if (!item || !platz) return undefined
      // Mit verknüpftem Dokument kommt der Redetext aus dem Dokument
      if (platz.eigenschaft === 'speechContent' && item.speechLinkedDocument) return undefined
      return item[platz.eigenschaft]
    },

    /** Stand des Servers beim Laden: Grundlage, auf der die Eingaben dieser Seite beruhen */
    serverstandMerken(): void {
      for (const item of this.items) {
        for (const schluessel of Object.keys(GESICHERTE_FELDER)) {
          const [bereich, feld] = schluessel.split('.')
          sicherung.serverstandSetzen({ top: item.id, bereich }, { [feld]: this.feldWert(item, bereich, feld) })
        }
      }
      sicherung.serverstandSetzen({ top: SITZUNGSNOTIZEN, bereich: SITZUNGSNOTIZEN }, { notes: this.orgNotes })
    },

    /**
     * Gesicherte Eingaben aus einem früheren Aufruf prüfen: Was der Server schon hat (z. B. beim Verlassen noch
     * angekommen) und was nicht mehr passt (TOP weg, unbekanntes Feld), wird vergessen; der Rest wird angeboten,
     * als Konflikt, wenn der Server inzwischen anderweitig geändert wurde.
     */
    sicherungPruefen(): void {
      const angebot: SicherungsAngebot[] = []
      for (const { top, eintrag } of sicherung.alle()) {
        const item = this.items.find((i) => i.id === top) || null
        if (!item && top !== SITZUNGSNOTIZEN) {
          sicherung.entfernen(top)
          continue
        }
        const bereiche: SicherungsAngebot['bereiche'] = {}
        for (const [bereich, felder] of Object.entries(eintrag.bereiche)) {
          const ergebnis = vergleichen(felder, (feld) => this.feldWert(item, bereich, feld))
          sicherung.vergessen({ top, bereich }, ergebnis.erledigt)
          if (Object.keys(ergebnis.angebot).length > 0) bereiche[bereich] = ergebnis.angebot
        }
        if (Object.keys(bereiche).length === 0) continue
        angebot.push({ top, titel: item ? `TOP ${item.number}` : 'Sitzungsnotizen', bereiche })
      }
      // In der Reihenfolge der Tagesordnung, Sitzungsnotizen zuerst
      const rang = (top: string) => this.items.findIndex((i) => i.id === top)
      this.sicherungAngebot = angebot.sort((a, b) => rang(a.top) - rang(b.top))
    },

    /** Felder nicht mehr anbieten, die auf dieser Seite bearbeitet bzw. gespeichert werden (ohne `felder`: alle) */
    angebotOhne(ziel: SicherungsZiel, felder?: string[]): void {
      if (this.sicherungAngebot.length === 0) return
      this.sicherungAngebot = this.sicherungAngebot.flatMap((a) => {
        const bereich = a.bereiche[ziel.bereich]
        if (a.top !== ziel.top || !bereich) return [a]
        const rest = Object.fromEntries(Object.entries(bereich).filter(([feld]) => felder && !felder.includes(feld)))
        const bereiche = { ...a.bereiche, [ziel.bereich]: rest }
        if (Object.keys(rest).length === 0) delete bereiche[ziel.bereich]
        return Object.keys(bereiche).length > 0 ? [{ ...a, bereiche }] : []
      })
    },

    /**
     * Angebotene Eingaben in die Felder übernehmen und speichern. Felder, deren Wert sich auf der Seite seit dem
     * Angebot geändert hat (per Echtzeit von anderen), bleiben stehen und werden als Konflikt erneut angeboten.
     */
    sicherungUebernehmen(): void {
      const angebot = this.sicherungAngebot
      this.sicherungAngebot = []
      const zurueck: SicherungsAngebot[] = []
      for (const eintrag of angebot) {
        const { top, bereiche } = eintrag
        const item = top === SITZUNGSNOTIZEN ? null : this.items.find((i) => i.id === top)
        if (item === undefined) continue
        const offen: SicherungsAngebot['bereiche'] = {}
        for (const [bereich, felder] of Object.entries(bereiche)) {
          const { setzen, zurueck: rest } = uebernehmbar(felder, (feld) => this.feldWert(item, bereich, feld))
          if (Object.keys(rest).length > 0) offen[bereich] = rest
          if (!item) {
            if (typeof setzen.notes === 'string') {
              this.orgNotes = setzen.notes
              void this.saveOrgNotes()
            }
            continue
          }
          const gesetzt: Felder = {}
          for (const [feld, wert] of Object.entries(setzen)) {
            const platz = GESICHERTE_FELDER[`${bereich}.${feld}`]
            // Nur Werte der erwarteten Art (die Sicherung liegt im Browser und könnte verändert sein)
            if (!platz || typeof item[platz.eigenschaft] !== typeof wert) continue
            Object.assign(item, { [platz.eigenschaft]: wert })
            gesetzt[feld] = wert
          }
          if (Object.keys(gesetzt).length === 0) continue
          if (bereich === 'position') void this.savePositionFields(item, gesetzt)
          else if (bereich === 'notiz') void this.savePrivateNote(item)
          else if (bereich === 'rede') {
            item.hasSpeechNote = true
            void this.saveSpeechFields(item, gesetzt)
            if (item.id === this.selectedItemId) {
              this.speechDurationText = this.formatDuration(item.speechDuration || 0)
              this.speechOpen = true
              void this.syncSpeechEditor()
            }
          }
        }
        if (Object.keys(offen).length > 0) zurueck.push({ ...eintrag, bereiche: offen })
      }
      this.sicherungAngebot = zurueck
    },

    /** Angebotene Eingaben verwerfen (nur genau diese Werte; neuere Eingaben dieser Seite bleiben gesichert) */
    sicherungVerwerfen(): void {
      for (const { top, bereiche } of this.sicherungAngebot) {
        for (const [bereich, felder] of Object.entries(bereiche)) {
          const werte = Object.fromEntries(Object.entries(felder).map(([feld, angeboten]) => [feld, angeboten.wert]))
          sicherung.vergessen({ top, bereich }, werte)
        }
      }
      this.sicherungAngebot = []
    },

    /**
     * Einmal senden (Anlegen, Löschen, Hochladen, Verknüpfen): eine Wiederholung könnte doppelt anlegen.
     * Reiht sich hinter laufende bzw. wartende Aktualisierungen derselben Adresse ein.
     */
    async apiSave(url: string, body?: unknown, method = 'POST'): Promise<JsonResponse | null> {
      const ergebnis = await speicher.senden({ url, body, method })
      if (ergebnis.ok) return ergebnis.daten
      if (!ergebnis.ersetzt) console.error('Speichern fehlgeschlagen:', url, ergebnis.meldung)
      return null
    },

    /**
     * Felder eines Ziels aktualisieren (Position, Notiz, Redebeitrag …): je Adresse der Reihe nach, Felder einer
     * wartenden Aktualisierung werden zusammengeführt, bei Störung wird automatisch wiederholt. Mit `ziel` liegen
     * die Felder bis zur Bestätigung zusätzlich im Browser. `null` auch, wenn ein späterer Stand diesen übernommen
     * hat.
     */
    async apiSaveStand(
      url: string,
      fields: Record<string, unknown>,
      bezeichnung: SpeicherAuftrag['bezeichnung'],
      ziel?: SicherungsZiel,
    ): Promise<JsonResponse | null> {
      // Hier bearbeitet: ein älterer Stand dieser Felder wird nicht mehr angeboten
      if (ziel) this.angebotOhne(ziel, Object.keys(fields))
      const ergebnis = await speicher.senden({ url, body: fields, wiederholbar: true, bezeichnung, sicherung: ziel })
      if (ergebnis.ok) return ergebnis.daten
      if (!ergebnis.ersetzt) console.error('Speichern fehlgeschlagen:', url, ergebnis.meldung)
      return null
    },

    // ---------- Sichtschutz für Nichtöffentliches (Issue #1201) ----------
    /** Nichtöffentlicher TOP, solange Nichtöffentliches verdeckt ist (Store `noe`, gilt für ganz Work) */
    noeVerdeckt(item: PreparedItem | null | undefined): boolean {
      const sichtschutz = this.$store.noe as { sichtbar?: boolean } | undefined
      return !!item && item.isPublic === false && sichtschutz?.sichtbar !== true
    },
    /** „TOP 3: Titel“ für Kurzinfos und Vorleser; bei verdecktem nichtöffentlichem TOP nur die Nummer */
    topBeschriftung(item: PreparedItem | null | undefined, trenner = ': '): string {
      if (!item) return ''
      return this.noeVerdeckt(item) ? `TOP ${item.number}` : `TOP ${item.number}${trenner}${item.name}`
    },

    // ---------- Position & Ergebnis ----------
    posLabel(code: string): string {
      return this.positionLabels[code] || code
    },
    /** Position eines TOPs als Text: bei „Andere“ der eigene Text, außer bei verdecktem Nichtöffentlichem (#1201) */
    posText(item: PreparedItem | null | undefined): string {
      if (!item) return ''
      if (item.position === EIGENE_POSITION && item.positionText && !this.noeVerdeckt(item)) return item.positionText
      return this.posLabel(item.position)
    },
    posDot(code: string): string {
      return POSITION_DOTS[code] || 'bg-gray-400'
    },
    posChip(code: string): string {
      return POSITION_CHIPS[code] || 'bg-gray-100 dark:bg-gray-700 text-gray-600 dark:text-gray-300'
    },

    setPosition(code: string): void {
      if (!this.selectedItem) return
      this.selectedItem.position = code
      // Der eigene Text gilt nur für „Andere“; der Server leert ihn bei jeder anderen Position. Zurück zu „Andere“
      // (bisherige Ansicht) geht der stehende Text mit, damit Anzeige und Server übereinstimmen.
      if (code !== EIGENE_POSITION) this.selectedItem.positionText = ''
      const felder: Record<string, unknown> = { position: code }
      if (code === EIGENE_POSITION) felder.position_text = this.selectedItem.positionText || ''
      void this.savePositionFields(this.selectedItem, felder)
    },
    saveOutcome(): void {
      if (!this.selectedItem) return
      void this.savePositionFields(this.selectedItem, { outcome: this.selectedItem.outcome })
    },
    async savePositionFields(item: PreparedItem, fields: Record<string, unknown>): Promise<void> {
      const benenne = (body: Record<string, unknown>) =>
        `${Object.keys(body)
          .map((feld) => POSITIONSFELDER[feld] || feld)
          .join(', ')} zu TOP ${item.number}`
      await this.apiSaveStand(`${base}/${this.meetingId}/position/${item.id}/`, fields, benenne, {
        top: item.id,
        bereich: 'position',
      })
    },

    // ---------- Private Notiz ----------
    async savePrivateNote(item: PreparedItem): Promise<void> {
      await this.apiSaveStand(
        `${base}/${this.meetingId}/private-note/${item.id}/`,
        { content: item.privateNote || '' },
        `Notiz zu TOP ${item.number}`,
        { top: item.id, bereich: 'notiz' },
      )
    },

    // ---------- Org-Sitzungsnotizen ----------
    async saveOrgNotes(): Promise<void> {
      await this.apiSaveStand(`${base}/${this.meetingId}/prepare/`, { notes: this.orgNotes || '' }, 'Sitzungsnotizen', {
        top: SITZUNGSNOTIZEN,
        bereich: SITZUNGSNOTIZEN,
      })
    },

    // ---------- Redebeitrag ----------
    speechUrl(item: PreparedItem): string {
      return `${base}/${this.meetingId}/speech/${item.id}/`
    },
    teleprompterUrl(): string {
      return `${base}/${this.meetingId}/teleprompter/${this.selectedItemId}/`
    },

    openSpeech(): void {
      this.speechOpen = true
      void this.syncSpeechEditor(true)
    },

    ensureSpeechEditor(): void {
      const MandariEditor = window.MandariEditor
      if (this.speechEditor || !MandariEditor) return
      const el = this.$refs.speechEditorEl
      if (!el) return
      // Nicht reaktiv ablegen, siehe markRaw()
      this.speechEditor = markRaw(
        MandariEditor.createEditor({
          element: el,
          content: '',
          editable: true,
          // Redetext ist Fließtext: ohne A4-Seitenlücken, sonst scrollt das Feld nicht (Redebeitrag-Reiter)
          ohneSeiten: true,
          placeholder: 'Redetext verfassen — mit / öffnen Sie das Einfüge-Menü...',
          onUpdate: (html) => {
            if (this._suppressEditorSave) return
            const item = this._editorItem
            if (!item || this.speechReadonly) return
            item.speechContent = html
            item.hasSpeechNote = true
            this.queueItemSave('speech-content', item, (it) => {
              void this.saveSpeechFields(it, { content: it.speechContent })
            })
          },
          onSelectionUpdate: (state) => {
            this.speechFormats = state
          },
        }),
      )
    },

    // Editorinhalt auf den aktuellen TOP setzen (bei verknüpftem Dokument
    // wird der Inhalt frisch von der API geholt, da er read-only aus dem
    // Dokument kommt).
    async syncSpeechEditor(focus = false): Promise<void> {
      await this.$nextTick()
      this.ensureSpeechEditor()
      if (!this.speechEditor) return
      const item = this.selectedItem
      if (!item) return
      this._editorItem = item
      let content = item.speechContent || ''
      if (item.speechLinkedDocument) {
        const data = await this.fetchJson(this.speechUrl(item))
        // Stale-Response-Schutz: wurde inzwischen der TOP gewechselt,
        // darf diese Antwort den Editor des neuen TOP nicht ueberschreiben.
        if (this.selectedItemId !== item.id) return
        if (data?.own) content = data.own.content || ''
      }
      this._suppressEditorSave = true
      this.speechEditor.commands.setContent(content)
      this._suppressEditorSave = false
      // Ohne Update-Ereignis: setEditable meldet sonst eine Änderung, und das Öffnen eines TOPs speicherte einen
      // (leeren) Redebeitrag (#887)
      this.speechEditor.setEditable(!this.speechReadonly, false)
      if (focus && !this.speechReadonly) this.speechEditor.commands.focus()
    },

    async saveSpeechFields(item: PreparedItem, fields: Record<string, unknown>): Promise<void> {
      const data = await this.apiSaveStand(this.speechUrl(item), fields, `Redebeitrag zu TOP ${item.number}`, {
        top: item.id,
        bereich: 'rede',
      })
      if (data?.success) {
        item.hasSpeechNote = true
        if (data.speech) {
          item.speechShared = data.speech.is_shared
          item.speechLinkedDocument = data.speech.linked_document
        }
      }
    },

    saveSpeechDuration(): void {
      const item = this.selectedItem
      if (!item) return
      const seconds = this.parseDuration(this.speechDurationText)
      item.speechDuration = seconds
      this.speechDurationText = this.formatDuration(seconds)
      void this.saveSpeechFields(item, { estimated_duration: seconds })
    },

    async deleteSpeech(): Promise<void> {
      if (
        !(await confirmAction({
          title: 'Redebeitrag löschen',
          message: 'Möchten Sie den Redebeitrag zu diesem TOP wirklich löschen?',
          confirmText: 'Löschen',
          variant: 'danger',
        }))
      )
        return
      const item = this.selectedItem
      if (!item) return
      const data = await this.apiSave(this.speechUrl(item), undefined, 'DELETE')
      if (data?.success) {
        // Gelöscht: keine alte Eingabe mehr anbieten; der Server hat jetzt keinen Redebeitrag
        sicherung.verwerfen({ top: item.id, bereich: 'rede' })
        this.angebotOhne({ top: item.id, bereich: 'rede' })
        sicherung.serverstandSetzen(
          { top: item.id, bereich: 'rede' },
          { content: '', title: '', estimated_duration: 0, is_shared: false },
        )
        item.speechTitle = ''
        item.speechContent = ''
        item.speechDuration = 0
        item.speechShared = false
        item.hasSpeechNote = false
        item.speechLinkedDocument = null
        this.speechReadonly = false
        this.speechDurationText = this.formatDuration(0)
        if (this.speechEditor) {
          this._suppressEditorSave = true
          this.speechEditor.commands.setContent('')
          this._suppressEditorSave = false
          // Ohne Update-Ereignis, sonst legt das Löschen sofort wieder einen leeren Redebeitrag an (#887)
          this.speechEditor.setEditable(true, false)
        }
      }
    },

    // Dokument-Verknüpfung
    async searchDocs(): Promise<void> {
      this.docSearching = true
      try {
        const data = await this.fetchJson(`${base}/speech-documents/?q=${encodeURIComponent(this.docQuery)}`)
        this.docResults = data?.documents || []
      } finally {
        this.docSearching = false
      }
    },

    async linkDocument(doc: { id: string }): Promise<void> {
      const item = this.selectedItem
      if (!item) return
      const data = await this.apiSave(this.speechUrl(item), { linked_document: doc.id })
      if (data?.success) {
        this.docModalOpen = false
        item.speechLinkedDocument = data.speech.linked_document
        item.hasSpeechNote = true
        this.speechReadonly = true
        this.applyEditorContent(data.speech.content || '')
      }
    },

    async unlinkDocument(): Promise<void> {
      const item = this.selectedItem
      if (!item) return
      const data = await this.apiSave(this.speechUrl(item), { linked_document: null })
      if (data?.success) {
        item.speechLinkedDocument = null
        this.speechReadonly = false
        this.applyEditorContent(data.speech.content || '')
      }
    },

    applyEditorContent(html: string): void {
      this.ensureSpeechEditor()
      if (!this.speechEditor) return
      this._suppressEditorSave = true
      this.speechEditor.commands.setContent(html)
      this._suppressEditorSave = false
      this.speechEditor.setEditable(!this.speechReadonly, false)
      if (this._editorItem) {
        this._editorItem.speechContent = this.speechReadonly ? this._editorItem.speechContent : html
      }
    },

    // ---------- Diskussion (einheitlicher Thread) ----------
    notesUrl(item: PreparedItem): string {
      return `${base}/${this.meetingId}/notes/${item.id}/`
    },

    async loadThread(silent = false): Promise<void> {
      const item = this.selectedItem
      if (!item) return
      if (!silent) this.threadLoading = true
      try {
        const data = await this.fetchJson(this.notesUrl(item))
        if (data && this.selectedItemId === item.id) {
          this.thread = data.notes || []
          item.notesCount = this.thread.length
          this._threadEntschluesseln(item)
        }
      } finally {
        this.threadLoading = false
      }
    },

    async postComment(): Promise<void> {
      const item = this.selectedItem
      const text = this.newComment.trim()
      if (!item || !text) return
      let angaben: Record<string, unknown> = {
        content: text,
        visibility: this.commentVisibility,
        is_decision: this.commentIsPosition,
      }
      if (config.e2e?.aktiv) {
        // Ende-zu-Ende verschlüsselt (Issue #1697): nur Chiffrat und Kennung gehen an den Server
        try {
          const { bezugFuer, kommentarVerschluesseln } = await import('../e2e/kommentare')
          const ort = {
            ...this._e2eOrt(item, null),
            // Bezeichnung der Stelle mitverschlüsseln: Hängt ein Umzug im RIS den Beitrag um, nennt sie die Herkunft
            titel: this._e2eTitel(item),
            bezug: await bezugFuer({ entscheidung: this.commentIsPosition }),
          }
          const ergebnis = await kommentarVerschluesseln(config.e2e.org, ort, text)
          if (!ergebnis) return
          angaben = {
            e2e: true,
            comment: ergebnis.kommentar,
            ciphertext: ergebnis.chiffrat,
            is_decision: this.commentIsPosition,
            // Mit dieser Vorlage verschlüsselt (leer: am TOP); weicht die des Servers ab, lehnt er ab (409)
            paper: ort.art === 'vorgang' ? ort.ort : '',
          }
        } catch (fehler) {
          showToast(fehler instanceof Error ? fehler.message : 'Verschlüsseln gescheitert.', 'error')
          return
        }
      }
      const data = await this.apiSave(this.notesUrl(item), angaben)
      if (data?.success) {
        this.newComment = ''
        this.commentIsPosition = false
        if (data.note && angaben.e2e) data.note.content = text
        this.addThreadEntry(data.note, item)
      }
    },

    /**
     * Stelle eines Beitrags, wie die Oberfläche ihn gerade zeigt (Issue #1697): am TOP mit Vorlage die Vorlage, sonst
     * der TOP. Nie die Angabe des Servers zum Beitrag, sonst fiele ein verschobenes Chiffrat nicht auf.
     */
    _e2eOrt(item: PreparedItem, note: ThreadNote | null): { art: 'vorgang' | 'notiz'; ort: string } {
      if (note ? note.source === 'paper_comment' : item.paper) {
        return { art: 'vorgang', ort: item.paper?.id || '' }
      }
      return { art: 'notiz', ort: item.id }
    },

    /**
     * Bezeichnung der Stelle für den Klartext: „V/2026/0001: Radweg“ bzw. „Rat, 12.03.2026 – TOP 3: Haushalt“. Beim TOP
     * mit Gremium und Datum, denn Punkte wie „Mitteilungen“ heißen in jeder Sitzung gleich; eine Vorlage nennt ihr
     * Aktenzeichen (ihre Kommentare gelten über die Sitzung hinaus).
     */
    _e2eTitel(item: PreparedItem): string {
      if (item.paper) return [item.paper.reference, item.paper.name].filter(Boolean).join(': ')
      const top = [item.number ? `TOP ${item.number}` : '', item.name].filter(Boolean).join(': ')
      return [config.sitzung || '', top].filter(Boolean).join(' – ')
    },

    /**
     * Verschlüsselte Beiträge des Threads im Browser entschlüsseln (der Text landet in `content`). Gelesenes bleibt im
     * Speicher der Seite: Die Ersatzabfrage lädt den Thread alle paar Sekunden neu, entschlüsselt wird nur Neues (nicht
     * Lesbares frühestens nach einer Minute erneut).
     */
    _threadEntschluesseln(item: PreparedItem): void {
      const neu: ThreadNote[] = []
      // Gelesenes gilt nur für dieselbe Stelle und dieselbe Kennzeichnung „Position der Fraktion“
      const schluessel = (note: ThreadNote): string => {
        const ort = this._e2eOrt(item, note)
        return `${note.id}|${ort.art}|${ort.ort}|${note.e2e?.umgehaengt?.von || ''}|${note.is_decision ? 1 : 0}`
      }
      for (const note of this.thread.filter((n) => n.e2e)) {
        const bekannt = gelesen.get(schluessel(note))
        if (bekannt && (bekannt.ok || Date.now() - bekannt.zeit < NEU_VERSUCHEN_NACH)) {
          note.content = bekannt.content
          note.e2e_hinweis = bekannt.hinweis
          note.e2e_herkunft = bekannt.herkunft
        } else neu.push(note)
      }
      if (neu.length === 0) return
      const org = config.e2e?.org || config.orgSlug
      void import('../e2e/kommentare').then(async ({ bezugFuer, kommentareEntschluesseln }) => {
        await kommentareEntschluesseln(org, neu, async (n) => ({
          ...this._e2eOrt(item, n as ThreadNote),
          bezug: await bezugFuer({ entscheidung: Boolean((n as ThreadNote).is_decision) }),
          // Nach einer Neuveröffentlichung im RIS umgehängt (ADR-Nachtrag 05.12.2026): Die Stelle laut Server gilt nur,
          // wenn der Klartext dieselbe nennt; die Herkunft steht dann sichtbar am Beitrag
          frueher: (n as ThreadNote).e2e?.umgehaengt?.von || undefined,
        }))
        for (const note of neu) {
          const hinweis = note.e2e_hinweis || ''
          const ok = !hinweis || note.content !== hinweis
          const herkunft = note.e2e_herkunft || ''
          gelesen.set(schluessel(note), { content: note.content, hinweis, herkunft, ok, zeit: Date.now() })
        }
      })
    },

    async deleteComment(noteId: string): Promise<void> {
      if (
        !(await confirmAction({
          title: 'Beitrag löschen',
          message: 'Möchten Sie diesen Beitrag wirklich löschen?',
          confirmText: 'Löschen',
          variant: 'danger',
        }))
      )
        return
      const item = this.selectedItem
      const data = await this.apiSave(`${base}/notes/${noteId}/delete/`, undefined, 'DELETE')
      if (data?.success) {
        this.thread = this.thread.filter((n) => n.id !== noteId)
        if (item) item.notesCount = this.thread.length
      }
    },

    addThreadEntry(note: ThreadNote | null | undefined, item: PreparedItem | null): void {
      if (!note || this.thread.some((n) => n.id === note.id)) return
      this.thread.unshift(note)
      if (item) item.notesCount = this.thread.length
      // Über die Live-Verbindung kommt nur Chiffrat: im Browser entschlüsseln
      if (note.e2e && !note.content && item) this._threadEntschluesseln(item)
    },

    // ---------- Echtzeit: WebSocket + Polling-Fallback ----------
    connectRealtime(): void {
      this.teardownRealtime()
      const item = this.selectedItem
      if (!item || typeof WebSocket === 'undefined') {
        this.startPolling()
        return
      }

      const proto = window.location.protocol === 'https:' ? 'wss' : 'ws'
      const wsBase = `${proto}://${window.location.host}/ws/preparation/${this.orgSlug}`
      const urls = [`${wsBase}/item/${item.id}/`]
      if (item.paper) urls.push(`${wsBase}/paper/${item.paper.id}/`)

      let openCount = 0
      for (const url of urls) {
        try {
          const ws = new WebSocket(url)
          ws.onopen = () => {
            openCount++
            this.realtime = 'ws'
            this.stopPolling()
          }
          ws.onmessage = (ev) => {
            try {
              this.handleRealtimeEvent(JSON.parse(ev.data) as RealtimeMessage, item)
            } catch {
              /* ignorieren */
            }
          }
          ws.onclose = () => {
            openCount = Math.max(0, openCount - 1)
            if (openCount === 0 && this.selectedItemId === item.id) {
              this.realtime = 'off'
              this.startPolling()
            }
          }
          this._sockets.push(ws)
        } catch (e) {
          console.warn('WebSocket nicht verfügbar:', e)
        }
      }
      // Wächter: wenn nach 4s keine Verbindung steht, aufs Polling ausweichen
      this._wsWatchdog = window.setTimeout(() => {
        if (this.realtime !== 'ws' && this.selectedItemId === item.id) this.startPolling()
      }, 4000)
    },

    teardownRealtime(): void {
      if (this._wsWatchdog) {
        window.clearTimeout(this._wsWatchdog)
        this._wsWatchdog = null
      }
      for (const ws of this._sockets) {
        ws.onclose = null
        try {
          ws.close()
        } catch {
          /* ignorieren */
        }
      }
      this._sockets = []
      this.realtime = 'off'
      this.stopPolling()
    },

    startPolling(): void {
      if (this._pollTimer) return
      this.realtime = 'poll'
      this._pollTimer = window.setInterval(() => {
        if (this.selectedItemId) void this.loadThread(true)
      }, 5000)
    },

    stopPolling(): void {
      if (this._pollTimer) {
        window.clearInterval(this._pollTimer)
        this._pollTimer = null
      }
    },

    handleRealtimeEvent(msg: RealtimeMessage, item: PreparedItem): void {
      if (!msg || this.selectedItemId !== item.id) return

      if (msg.type === 'comment' && msg.event === 'created' && msg.comment) {
        this.addThreadEntry(msg.comment, item)
      } else if (msg.type === 'comment' && msg.event === 'deleted' && msg.comment_id) {
        this.thread = this.thread.filter((n) => n.id !== msg.comment_id)
        item.notesCount = this.thread.length
      } else if (msg.type === 'position' && msg.event === 'updated') {
        if (msg.agenda_item_id === item.id && msg.position) {
          // Eigene TOP-Position von anderem Org-Mitglied aktualisiert
          const p = msg.position
          const active = document.activeElement
          // Neuer Stand des Servers: Grundlage weiterer Eingaben (Konflikte erkennt die Sicherung im Browser)
          const stand: Record<string, unknown> = {}
          if (p.position) stand.position = p.position
          if ('position_text' in p) stand.position_text = p.position_text || ''
          if ('is_final' in p) stand.is_final = !!p.is_final
          if ('outcome' in p) stand.outcome = p.outcome || ''
          if ('reasoning' in p) stand.reasoning = p.reasoning || ''
          sicherung.serverstandSetzen({ top: item.id, bereich: 'position' }, stand)
          if (p.position) item.position = p.position
          // Eigenen Text und Begründung nicht überschreiben, während hier getippt wird oder die Eingabe noch auf das
          // verzögerte Speichern wartet: Auch das Echo der eigenen Speicherung (etwa „endgültig“ direkt nach dem
          // Tippen) trägt den alten Stand, und das Speichern danach schriebe ihn zurück (#1856)
          const tipptEigene = active instanceof HTMLElement && active.matches('[data-eigene-position]')
          if ('position_text' in p && !tipptEigene && !this.eingabeWartet('position-text', item)) {
            item.positionText = p.position_text || ''
          }
          if ('is_final' in p) item.isFinal = !!p.is_final
          if ('outcome' in p) item.outcome = p.outcome || ''
          if ('reasoning' in p && active?.id !== 'reasoning-input' && !this.eingabeWartet('reasoning', item)) {
            item.reasoning = p.reasoning || ''
          }
        } else {
          // Position aus anderem Gremium zur selben Vorlage: Verlauf auffrischen
          void this.refreshCrossPositions(item)
        }
      }
    },

    async refreshCrossPositions(item: PreparedItem): Promise<void> {
      const data = await this.fetchJson(`${base}/${this.meetingId}/position/${item.id}/`)
      if (data?.cross_positions && this.selectedItemId === item.id) {
        item.crossPositions = data.cross_positions
      }
    },

    // ---------- PDF-Vorschau + Anmerkungen ----------
    openPreview(
      kind: string | undefined,
      id: string | undefined,
      title: string | undefined,
      src: string | undefined,
      externalUrl?: string,
      source?: PreviewSource | null,
    ): void {
      if (!kind || !id || !src) return
      this.preview = {
        open: true,
        kind,
        id,
        title: title || 'Dokument',
        baseSrc: src,
        frameSrc: src,
        externalUrl: externalUrl || src,
        source: source || null,
      }
      this.previewLoading = true
      this.annotations = []
      this.newAnnotationText = ''
      this.newAnnotationPage = 1
      void this.loadAnnotations()
    },

    previewDoc(doc: SupplementaryDoc): void {
      this.openPreview(doc.preview_kind, doc.preview_id, doc.title, doc.preview_url, doc.url, doc)
    },

    closePreview(): void {
      this.preview.open = false
      this.preview.frameSrc = ''
      this.previewLoading = false
    },

    // Seitensprung über den PDF-Anker #page=N (funktioniert in den
    // eingebetteten Viewern von Chrome/Firefox; das PDF kommt aus dem Cache)
    previewGotoPage(page: number | string): void {
      const p = Math.max(1, Number.parseInt(String(page), 10) || 1)
      this.newAnnotationPage = p
      this.previewLoading = true
      this.preview.frameSrc = this.preview.baseSrc.split('#')[0] + '#page=' + p
    },

    annotationsUrl(): string {
      return `${base}/annotations/${this.preview.kind}/${this.preview.id}/`
    },

    async loadAnnotations(): Promise<void> {
      const kind = this.preview.kind
      const id = this.preview.id
      this.annotationsLoading = true
      try {
        const data = await this.fetchJson(this.annotationsUrl())
        if (data && this.preview.kind === kind && this.preview.id === id) {
          this.annotations = data.annotations || []
          this.syncAnnotationCount(data.count)
        }
      } finally {
        this.annotationsLoading = false
      }
    },

    // Zähler-Badge an der Datei (RIS-Karte bzw. eigene Anlage) aktuell halten
    syncAnnotationCount(count: unknown): void {
      if (typeof count !== 'number' || !this.preview.source) return
      this.preview.source.annotations = count
    },

    async addAnnotation(): Promise<void> {
      if (!this.preview.open || !this.newAnnotationText.trim()) return
      const data = await this.apiSave(this.annotationsUrl(), {
        page: Math.max(1, Number.parseInt(String(this.newAnnotationPage), 10) || 1),
        content: this.newAnnotationText.trim(),
      })
      if (data?.success) {
        this.newAnnotationText = ''
        this.annotations.push(data.annotation)
        this.annotations.sort((a, b) => a.page - b.page || (a.created_at < b.created_at ? -1 : 1))
        this.syncAnnotationCount(data.count)
      }
    },

    async deleteAnnotation(a: Annotation): Promise<void> {
      if (
        !(await confirmAction({
          title: 'Anmerkung löschen',
          message: 'Möchten Sie diese Anmerkung wirklich löschen?',
          confirmText: 'Löschen',
          variant: 'danger',
        }))
      )
        return
      const data = await this.apiSave(`${base}/annotations/${a.id}/delete/`, undefined, 'DELETE')
      if (data?.success) {
        this.annotations = this.annotations.filter((x) => x.id !== a.id)
        this.syncAnnotationCount(this.annotations.length)
      }
    },

    // ---------- Anhänge ----------
    supplementaryUrl(item: PreparedItem): string {
      return `${base}/${this.meetingId}/supplementary/${item.id}/`
    },

    async loadDocs(): Promise<void> {
      const item = this.selectedItem
      if (!item) return
      this.docsLoading = true
      try {
        const data = await this.fetchJson(this.supplementaryUrl(item))
        if (data && this.selectedItemId === item.id) {
          this.docs = data.documents || []
        }
      } finally {
        this.docsLoading = false
      }
    },

    /**
     * Vorlage des TOPs als Anker der Anlage. Geteilt ist jede Anlage an einem TOP mit Vorlage ohnehin: Sie steht in
     * allen Gremien der Organisation, die die Vorlage beraten (#1875, entscheidet der Server).
     */
    _paperAnchorPayload(): { paper_id?: string } {
      const item = this.selectedItem
      return item?.paper ? { paper_id: item.paper.id } : {}
    },

    async addLink(): Promise<void> {
      const item = this.selectedItem
      if (!item || !this.newLinkTitle.trim() || !this.newLinkUrl.trim()) return
      const data = await this.apiSave(this.supplementaryUrl(item), {
        document_type: 'link',
        title: this.newLinkTitle.trim(),
        url: this.newLinkUrl.trim(),
        ...this._paperAnchorPayload(),
      })
      if (data?.success) {
        this.newLinkTitle = ''
        this.newLinkUrl = ''
        this.docs.push({
          ...data.document,
          document_type: data.document.document_type || 'link',
          added_by: this.currentUser,
          is_from_other_item: false,
        })
      }
    },

    async uploadFile(event: Event): Promise<void> {
      const item = this.selectedItem
      const input = event.target as HTMLInputElement
      const file = input.files?.[0]
      input.value = ''
      if (!item || !file) return
      this.uploading = true
      try {
        const form = new FormData()
        form.append('file', file)
        form.append('title', file.name)
        const anchor = this._paperAnchorPayload()
        if (anchor.paper_id) form.append('paper_id', anchor.paper_id)
        const data = await this.apiSave(this.supplementaryUrl(item), form)
        if (data?.success) {
          this.docs.push({
            ...data.document,
            added_by: this.currentUser,
            is_from_other_item: false,
          })
        }
      } finally {
        this.uploading = false
      }
    },

    async deleteDoc(doc: SupplementaryDoc): Promise<void> {
      if (
        !(await confirmAction({
          title: 'Anlage entfernen',
          message: `„${doc.title}" wirklich entfernen?`,
          confirmText: 'Entfernen',
          variant: 'danger',
        }))
      )
        return
      const data = await this.apiSave(`${base}/supplementary/${doc.id}/delete/`, undefined, 'DELETE')
      if (data?.success) {
        this.docs = this.docs.filter((d) => d.id !== doc.id)
      }
    },

    // ---------- Zusammenfassung ----------
    async openSummary(): Promise<void> {
      this.showSummary = true
      this.summaryLoading = true
      try {
        const resp = await fetch(config.urls.summary)
        this.summaryHtml = resp.ok ? await resp.text() : SUMMARY_ERROR
      } catch {
        this.summaryHtml = SUMMARY_ERROR
      } finally {
        this.summaryLoading = false
      }
    },

    // ---------- Hilfsfunktionen ----------
    async fetchJson(url: string): Promise<JsonResponse | null> {
      try {
        const resp = await fetch(url)
        if (!resp.ok) return null
        return (await resp.json()) as JsonResponse
      } catch {
        return null
      }
    },

    autoGrow(el: HTMLElement, maxRem = 20): void {
      el.style.height = 'auto'
      // In einem zugeklappten Bereich misst der Browser 0. Dann bleibt die Höhe offen (es gilt `rows`), sonst
      // wäre das Feld nach dem Aufklappen nur ein Strich.
      if (!el.scrollHeight) return
      const max = maxRem * 16
      el.style.height = Math.min(max, el.scrollHeight) + 'px'
      el.style.overflowY = el.scrollHeight > max ? 'auto' : 'hidden'
    },

    stripHtml(html: string | null | undefined): string {
      // DOMParser statt innerHTML: inertes Dokument, Bilder laden und Ereignis-Attribute feuern nicht
      return new DOMParser().parseFromString(html || '', 'text/html').body.textContent || ''
    },

    fmtDateTime(iso: string | null | undefined): string {
      if (!iso) return ''
      const d = new Date(iso)
      if (Number.isNaN(d.getTime())) return ''
      return (
        d.toLocaleDateString('de-DE', { day: '2-digit', month: '2-digit', year: '2-digit' }) +
        ' ' +
        d.toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' })
      )
    },

    formatDuration(seconds: number | string | null | undefined): string {
      const s = Math.max(0, Number.parseInt(String(seconds || 0), 10))
      const m = Math.floor(s / 60)
      return m + ':' + String(s % 60).padStart(2, '0')
    },

    parseDuration(text: string | number | null | undefined): number {
      const t = String(text || '').trim()
      if (!t) return 0
      if (t.includes(':')) {
        const [m, s] = t.split(':')
        return Math.max(0, (Number.parseInt(m, 10) || 0) * 60 + (Number.parseInt(s, 10) || 0))
      }
      return Math.max(0, Number.parseInt(t, 10) || 0)
    },
  }
})
