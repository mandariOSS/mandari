/**
 * Dokumenteditor (Alpine-Komponente `documentEditor`).
 *
 * TipTap über `window.MandariEditor`, Kollaboration (Yjs) mit Solo-Fallback, Autosave,
 * Kommentare (Sidebar + Inline-Marks), Suchen & Ersetzen, Links, Bilder, Briefkopf,
 * KI-Panel und Versionsverlauf. Die Konfiguration kommt aus dem View
 * (`editor_config`) per `{{ editor_config|json_script:"document-editor-config" }}`.
 *
 * Markup: `templates/work/motions/editor.html` und die `_editor_*`-Partials.
 */

import type { Editor } from '@tiptap/core'
import type { E2EAngaben } from '../e2e/kommentare'
import { type AiTarget, applyAiSuggestion, captureAiTarget, textOfRange } from '../editor/ai-range'
import type { CollabUser, FlushErgebnis } from '../editor/collaboration'
import type { FormatState } from '../editor/index'
import { type GliederungsEintrag, gliederungAus, randAnordnen, zuUeberschriftSpringen } from '../editor/rand'
import {
  entscheidungAusfuehren,
  inEinemAbsatz,
  markenBereich,
  vorschlagPasst,
  vorschlagUebernehmen,
} from '../editor/vorschlag'
import { defineComponent } from '../js/alpine/component'
import { confirmAction } from '../js/alpine/confirm-dialog'
import { showToast } from '../js/alpine/toast'
import { csrfToken, csrfTokenAktuell } from '../js/csrf'
import { zeigeNeuLaden } from '../js/echtzeit'
import { readJsonScript } from '../js/json-script'
import { bereinigeKiHtml } from '../js/ki-ausgabe'
import { installMotionTracking } from '../js/motion-tracking'
import { navigateTo } from '../js/navigation'
import type { SatzSteuerung } from '../satz/steuerung'
import type { SatzKonfig } from '../satz/vertrag'
import { mmZuPx } from '../satz/vertrag'

// ---- Konfiguration aus dem View -------------------------------------------------

export interface LetterheadMargins {
  top: number
  right: number
  bottom: number
  left: number
}

/** Aktuell zugewiesener Briefkopf (Hintergrund beim Laden) */
export interface ActiveLetterheadConfig {
  kind: 'generated' | 'pdf'
  previewUrl: string
  pdfUrl: string
  margins: LetterheadMargins
}

/** Eintrag der Briefkopf-Auswahl (Dropdown) */
export interface LetterheadOption {
  id: string
  name: string
  kind: string
  pdf_url: string
  preview_url: string
  margin_top: number
  margin_right: number
  margin_bottom: number
  margin_left: number
  font_family: string
  font_size: number
  /** Satz-Konfiguration für die Seitenansicht (apps/work/motions/satz.py) */
  satz?: SatzKonfig
}

/** Eintrag der Schriftauswahl (apps/common/schriften.py, fuer_editor) */
export interface SchriftEintrag {
  schluessel: string
  name: string
  stapel: string
  art: string
  hinweis: string
}

export interface InlineCommentReply {
  id: string
  content: string
  /** Ende-zu-Ende verschlüsselt (Issue #1697): Angaben zum Entschlüsseln; `content` füllt der Browser */
  e2e?: E2EAngaben | null
  e2e_hinweis?: string
  author_name: string
  author_initials: string
  created_at: string
}

export interface InlineComment {
  id: string
  /** Ende-zu-Ende verschlüsselt (Issue #1697): Angaben zum Entschlüsseln; `content` füllt der Browser */
  e2e?: E2EAngaben | null
  e2e_hinweis?: string
  /** Mitgliedschaft der Verfasserin bzw. des Verfassers (erledigen darf sie bzw. er) */
  author_id?: string
  mark_id: string
  content: string
  selected_text: string
  author_name: string
  author_initials: string
  created_at: string
  is_resolved: boolean
  replies: InlineCommentReply[]
  /** Änderungsvorschlag (#856): Ersatz für `selected_text` (leer = streichen); fehlt bzw. null = Kommentar */
  vorschlag?: string | null
  vorschlag_angenommen?: boolean | null
  /** Eigene Notiz zum Vorschlag (leer, wenn der Kommentartext nur den Vorschlag beschreibt) */
  notiz?: string
  /** Den Vorschlag hat der KI-Assistent formuliert (#1584) */
  ki?: boolean
}

export interface DocumentEditorConfig {
  motionId: string
  title: string
  visibility: string
  /** Fingerabdruck des gespeicherten Inhalts für die Konflikterkennung (#184) */
  contentHash: string
  /** Stand von Titel, Dokumenttyp und Briefpapier auf dem Server; geht mit jedem POST dieser Felder mit (#1199) */
  metaVersion?: number
  motionType: string
  documentTypeId: string
  documentTypeName: string
  letterheadId: string
  letterheadName: string
  accessLevel: string
  aiQuotaLimit: number | null
  aiQuotaUsed: number
  collabUserName: string
  collabUserColor: string
  letterhead: ActiveLetterheadConfig | null
  letterheads: LetterheadOption[]
  /** Satz ohne Briefpapier (Seitenansicht, Issue #1584) */
  satzOhne?: SatzKonfig
  /** Schriftauswahl und Größen für die Werkzeugleiste */
  schriften?: { liste: SchriftEintrag[]; groessen: number[] }
  inlineComments: InlineComment[]
  /** Ende-zu-Ende-Verschlüsselung der Kommentare (Issue #1697): aktiv = diese Person schreibt nur verschlüsselt */
  e2e?: { aktiv: boolean; org: string; ort: string } | null
  /** „neu“: Antragseditor mit Kommentaren am Rand und Ablauf in der Kopfzeile (Teil von #856); sonst „bisher“ */
  ansicht?: 'neu' | 'bisher'
  /** Status des Dokuments beim Laden */
  status?: string
  /** Eigene Mitgliedschaft und ob sie alle Kommentare erledigen darf (motions.edit_all) */
  membershipId?: string
  erledigenAlle?: boolean
  urls: {
    /** POST: Kommentar anlegen; `<id>/resolve/` darunter: erledigen */
    comment: string
    /** POST: Statuswechsel */
    status: string
    /** Dokumentliste (Ziel nach dem Löschen) */
    documents: string
    /** POST: KI-Aktionen */
    ai: string
    /** GET: Versionsliste; `<id>/` und `<id>/restore/` darunter */
    revisions: string
    /** POST: Checkliste (Tracking-Sidebar) */
    checklist: string
    /** POST: Zustimmung (Freigabe) bei einem Mitglied anfragen */
    approvalRequest?: string
    /** Befehle von Work über die Schnittstelle (`<befehl>/v1` darunter, Browser-Sitzung mit CSRF-Token) */
    befehle?: string
    /** Vorlagen der Organisation (Einstellungen) */
    vorlagen?: string
  }
  /** Als Entwurf gekennzeichnet: Wasserzeichen „Entwurf“ auf jeder Seite (#1600) */
  draftMark?: boolean
  /** Darf die Kennzeichnung ändern (Befehl work.document.set_draft_mark) */
  entwurfKennzeichnen?: boolean
  /** „Als Vorlage speichern“ (Befehl work.template.create_from_document); null ohne das Recht dazu */
  vorlageSpeichern?: {
    eigenesBriefpapier: boolean
    /** Textzeilen des Briefpapiers; `vermerk`: von der Verwaltung ergänzt (Antragsnummer), vorab abgewählt */
    briefpapierTexte: { text: string; vermerk: boolean }[]
  } | null
}

/** Antwort eines Befehls der Schnittstelle: Quittung oder Problem (RFC 9457) mit einem Satz für die Oberfläche */
type BefehlsAntwort = { ok: true; quittung: { reference?: string } } | { ok: false; meldung: string }

/** Befehl von Work über die Schnittstelle senden, mit der Browser-Sitzung (#1590) */
async function befehlSenden(basis: string, name: string, inhalt: Record<string, unknown>): Promise<BefehlsAntwort> {
  try {
    const antwort = await fetch(`${basis}${name}/v1`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRFToken': csrfTokenAktuell(),
        'Idempotency-Key': crypto.randomUUID(),
      },
      credentials: 'same-origin',
      body: JSON.stringify(inhalt),
    })
    const daten = await antwort.json().catch(() => null)
    if (antwort.ok) return { ok: true, quittung: daten ?? {} }
    return { ok: false, meldung: daten?.detail || daten?.title || 'Die Aktion konnte gerade nicht ausgeführt werden.' }
  } catch {
    return { ok: false, meldung: 'Keine Verbindung zum Server. Bitte später erneut versuchen.' }
  }
}

/** Bereiche der rechten Spalte im neuen Editor: leer = Kommentare am Rand */
export type EditorPanel = '' | 'kommentare' | 'details' | 'aufgaben' | 'ki' | 'verlauf'
/** Schritte des Ablaufs, die einen Dialog öffnen */
export type AblaufDialog = '' | 'abstimmung' | 'freigeben' | 'einreichen' | 'vorlage'
/** Modus des neuen Editors: Text ändern, Änderungen vorschlagen (am Rand annehmen/ablehnen) oder nur lesen */
export type EditorModus = 'bearbeiten' | 'vorschlagen' | 'ansehen'
/** Speichern gestört und wird wiederholt (#927-Muster): Verbindung, Server oder abgelaufene Anmeldung */
export type SpeicherStoerung = '' | 'verbindung' | 'server' | 'anmeldung'

// ---- Zustandstypen ----------------------------------------------------------------

export interface ChatMessage {
  role: 'user' | 'ai'
  content: string
  hasAction?: boolean
  actionContent?: string | null
  /** Markierte Stelle, für die der Vorschlag gilt (Schlüssel in `aiTargets`) */
  targetId?: number | null
  /** Hinweis unter dem Vorschlag, z. B. warum er sich nicht übernehmen lässt */
  hint?: string
  /** Recherche in den Ratsdaten (#1488): Absätze mit [1] und Quellenverzeichnis für den Editor (vom Server bereinigt) */
  einfuegen?: string | null
  /** Recherche in den Ratsdaten: dieselbe Antwort als Text mit Quellen (zum Kopieren) */
  kopiertext?: string
  /** Recherche in den Ratsdaten: Antwort in einem Absatz mit Quellen für einen Änderungsvorschlag am Rand */
  vorschlag?: string | null
  /** Recherche in den Ratsdaten: Notiz am Vorschlag (Zeile „Belegprüfung“) */
  notiz?: string
}

export interface Revision {
  id: string
  version: number
  [key: string]: unknown
}

type CollabStatus = 'connecting' | 'connected' | 'disconnected'

// biome-ignore lint/suspicious/noExplicitAny: Antworten der JSON-Endpunkte sind nicht schematisiert
type JsonResponse = Record<string, any>

const CONFIG_ID = 'document-editor-config'
/** Echtzeit (Issue #1821): Schreibt die Person gerade einen Kommentar, so oft erneut prüfen */
const KOMMENTAR_RUHE_MS = 2000
const PLACEHOLDER = 'Beginnen Sie hier mit dem Schreiben...'
/** Vorauswahl „Wer stimmt ab“ im Dialog „Zur Abstimmung geben“ (json_script im neuen Editor) */
const ABSTIMMUNG_ID = 'editor-abstimmung-vorauswahl'
/** Mitglieder, die das Dokument erst durch die Anfrage sehen (Freigabe „Kommentieren“) */
const ABSTIMMUNG_OHNE_ZUGANG_ID = 'editor-abstimmung-ohne-zugang'
/** Einstellungen des neuen Editors je Browser */
const SPEICHER_GLIEDERUNG = 'mandari.editor.gliederung'
// Seit den echten Seiten (#1584) ist die Seitenansicht der Standard; der neue Schlüssel setzt frühere Abwahlen zurück
const SPEICHER_SEITENANSICHT = 'mandari.editor.seiten'
/** Zoom der Seitenansicht in Prozent; 0 = Seitenbreite (passt sich der Spalte an) */
const SPEICHER_ZOOM = 'mandari.editor.zoom'
const ZOOM_STUFEN = [50, 75, 90, 100, 110, 125, 150, 200]
/** Abstand zwischen zwei Seiten in der Seitenansicht (px) */
const SEITEN_LUECKE = 24
/** Namen der Absatzformate (wie editor_neu.ABSATZFORMATE) für die Werkzeugleiste */
const ABSATZ_NAMEN: Record<string, string> = {
  p: 'Text',
  h1: 'Überschrift 1',
  h2: 'Überschrift 2',
  h3: 'Überschrift 3',
  quote: 'Zitat',
}
/** Ab dieser Breite stehen Kommentare am Rand neben dem Text (Tailwind lg) */
const RAND_AB = '(min-width: 1024px)'
/** Status, in denen der neue Editor im Modus „Vorschlagen“ öffnet (Abstimmung in der Fraktion) */
const ABSTIMMUNG_STATUS = ['internal_review', 'external_review']

// Speichern mit Wiederholung wie in der Sitzungsvorbereitung (frontend/js/speichern.ts, #927): Störungen werden
// mit steigender Wartezeit wiederholt, solange die Seite offen ist, 500 bis zu dreimal, bei abgelaufener Anmeldung
// alle 30 s und sobald die Seite wieder Fokus hat. Jeder Versuch schickt den aktuellen Stand.
const WARTEZEITEN_MS = [1000, 2000, 4000, 8000, 15000, 30000]
const ANMELDUNG_WARTEZEIT_MS = 30000
const ZEITLIMIT_MS = 30000
const VORUEBERGEHEND = new Set([408, 425, 429, 502, 503, 504])
const VERSUCHE_BEI_500 = 3
// Kommt der gespeicherte Stand nicht über die Verbindung, wechselt der Editor nach dieser Zeit in den Solo-Modus mit
// dem gespeicherten Text: Bis zum Anfangsstand ist er nicht bearbeitbar, niemand soll dauerhaft gesperrt sein (#1018)
const ANFANGSSTAND_ZEITLIMIT_MS = 10000
/** Automatisches Speichern: Abstand der Versuche */
const AUTOSAVE_MS = 60000
// Lehnt der Server einen POST ab, weil Titel, Dokumenttyp oder Briefpapier inzwischen gespeichert wurden, geht er mit
// dem Stand des Servers sofort noch einmal, höchstens so oft (#1199)
const VERSUCHE_BEI_UEBERHOLT = 3

type SpeicherAntwort =
  | { art: 'ok'; daten: JsonResponse }
  | { art: 'konflikt'; daten: JsonResponse }
  | { art: 'ueberholt'; daten: JsonResponse }
  | { art: 'stoerung' | 'server' | 'anmeldung' | 'fehler' }

/** Titel, Dokumenttyp und Briefpapier mit den Feldnamen des Speicher-POST (laufen nicht über Yjs, #1018) */
type MetaWerte = { title: string; document_type_id: string; letterhead_id: string }

async function speicherAntwort(response: Response): Promise<SpeicherAntwort> {
  const json = (response.headers.get('Content-Type') || '').includes('application/json')
  const daten: JsonResponse | null = json ? await response.json().catch(() => null) : null
  // Abgelaufene Anmeldung: Django leitet auf die Anmeldeseite um, fetch folgt und liefert HTML
  if ((response.redirected && !json) || response.status === 401) return { art: 'anmeldung' }
  if (response.status === 403 && daten?.error === 'two_factor_setup_required') return { art: 'anmeldung' }
  // Der Server hat nichts geschrieben: Der mitgeschickte Stand von Titel, Dokumenttyp und Briefpapier passt nicht mehr
  if (response.status === 409 && daten?.error === 'meta_ueberholt') return { art: 'ueberholt', daten: daten ?? {} }
  if (response.status === 409) return { art: 'konflikt', daten: daten ?? {} }
  if (VORUEBERGEHEND.has(response.status)) return { art: 'stoerung' }
  if (response.status === 500) return { art: 'server' }
  if (response.ok && daten?.success) return { art: 'ok', daten }
  return { art: 'fehler' }
}

function gespeicherteEinstellung(key: string, standard: boolean): boolean {
  try {
    const wert = window.localStorage.getItem(key)
    return wert === null ? standard : wert === 'an'
  } catch {
    return standard
  }
}

function einstellungMerken(key: string, wert: boolean): void {
  try {
    window.localStorage.setItem(key, wert ? 'an' : 'aus')
  } catch {
    // Privater Modus o. Ä.: Einstellung gilt nur für diese Seite
  }
}

function gespeicherteZahl(key: string, standard: number): number {
  try {
    const roh = window.localStorage.getItem(key)
    const wert = Number(roh)
    return roh !== null && Number.isFinite(wert) ? wert : standard
  } catch {
    return standard
  }
}

function zahlMerken(key: string, wert: number): void {
  try {
    window.localStorage.setItem(key, String(wert))
  } catch {
    // Privater Modus o. Ä.: Einstellung gilt nur für diese Seite
  }
}

/**
 * Kennung dieses Editorfensters (#1018): hängt an der Kollaborationsverbindung und geht beim Statuswechsel mit. Der
 * Server schickt dem auslösenden Fenster dann keine Aufforderung zum Neuladen – es lädt selbst neu, und sein letztes
 * Sichern beim Verlassen gilt nicht als veraltet.
 */
function neueFensterKennung(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`
}

/** Link auf eine andere Seite derselben Site, den ein normaler Klick in dieser Registerkarte öffnet */
function linkZumVerlassen(event: MouseEvent): HTMLAnchorElement | null {
  if (event.defaultPrevented || event.button !== 0) return null
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return null
  const link = (event.target as Element | null)?.closest<HTMLAnchorElement>('a[href]')
  const roh = link?.getAttribute('href') ?? ''
  if (!link || !roh || roh.startsWith('#')) return null
  // Links im Text (Popover), eigene Aktionen und Links mit eigenem Verhalten (HTMX, Rückfrage, neues Fenster)
  if (link.closest('.ProseMirror, [data-ohne-sichern]')) return null
  if (link.matches('[hx-get], [hx-post], [data-confirm], [data-action], [data-post]')) return null
  if (link.target && link.target !== '_self') return null
  let ziel: URL
  try {
    ziel = new URL(link.href, window.location.href)
  } catch {
    return null
  }
  if (ziel.origin !== window.location.origin) return null
  // Sprung innerhalb der Seite
  if (ziel.pathname === window.location.pathname && ziel.search === window.location.search && ziel.hash) return null
  return link
}

function readConfig(): DocumentEditorConfig {
  const config = readJsonScript<DocumentEditorConfig>(CONFIG_ID)
  if (!config) throw new Error(`Editor-Konfiguration #${CONFIG_ID} fehlt`)
  return config
}

function escapeHtml(text: string): string {
  return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}

function formHeaders(): Record<string, string> {
  return {
    'Content-Type': 'application/x-www-form-urlencoded',
    'X-Requested-With': 'XMLHttpRequest',
    'X-CSRFToken': csrfToken(),
  }
}

/** Alpine-Komponente: `x-data="documentEditor"` */
export const documentEditor = defineComponent(() => {
  const config = readConfig()

  // WICHTIG: Der TipTap-Editor liegt außerhalb des reaktiven Alpine-Zustands.
  // Alpine verpackt Komponentenfelder in Proxies; das bricht die
  // Identitätsprüfungen von ProseMirror ("Applying a mismatched transaction").
  let editor: Editor | null = null
  /** Satz-Kette der Seitenansicht (nur neuer Editor) */
  let satz: SatzSteuerung | null = null
  let zoomBeobachter: ResizeObserver | null = null
  let tippTimer = 0
  let autoSaveInterval: number | null = null
  // Markierte Stellen der KI-Vorschläge (Teil von #856): außerhalb des reaktiven Zustands, weil sie
  // Editor-Positionen und Ereignis-Abos halten
  const aiTargets = new Map<number, AiTarget>()
  let aiTargetSeq = 0
  // Neuer Editor: Gliederung und Rand nach Änderungen gebündelt neu berechnen
  let nachAenderungTimer: number | null = null
  let randFrame: number | null = null
  // Speichern mit Wiederholung: geplanter Versuch, Zahl der Versuche (500 zählt getrennt)
  let wiederholTimer: number | null = null
  let speicherVersuche = 0
  let serverfehler = 0
  // Laufendes Speichern (Aufrufer warten darauf statt still abzubrechen) und das baldige Sichern von Titel, Dokumenttyp
  // und Briefpapier mit Verbindung (#1018)
  let speicherLauf: Promise<boolean> | null = null
  let metaTimer: number | null = null
  // Wartezeit auf den Anfangsstand der Kollaboration (#1018)
  let anfangsstandTimer: number | null = null
  // Zuletzt gesicherte Werte von Titel, Dokumenttyp und Briefpapier (per POST gehen nur Änderungen, #1018)
  let metaGesichert: MetaWerte = {
    title: config.title,
    document_type_id: config.documentTypeId,
    letterhead_id: config.letterheadId,
  }
  // Felder, die ein Versuch ohne Bestätigung geschickt hat: Ob der Server sie geschrieben hat, ist offen. Sie gehen
  // beim nächsten Sichern mit, auch wenn sie wieder dem gesicherten Wert gleichen (#1018).
  const metaOffen = new Set<keyof MetaWerte>()
  // Stand dieser Felder auf dem Server, von dem das Fenster ausgeht. Er geht mit jedem POST der Felder mit: Ein nach
  // dem Zeitlimit abgebrochener POST, den der Server erst nach dem Wiederholversuch verarbeitet, passt dann nicht mehr
  // und schreibt nichts (#1199). null: Der Server nennt keinen Stand, dann wird nichts mitgeschickt.
  let metaVersion: number | null = typeof config.metaVersion === 'number' ? config.metaVersion : null
  const fensterId = neueFensterKennung()
  // Stellen offener Änderungsvorschläge im Text anders hervorheben als Kommentare (die Marke selbst kennt den
  // Unterschied nicht): eigenes Stylesheet mit den Marken-IDs, ohne Inline-Stil im Template
  let vorschlagStil: CSSStyleSheet | null = null

  function releaseAiTargets(): void {
    for (const target of aiTargets.values()) target.release()
    aiTargets.clear()
  }

  return {
    updatedAt: Date.now(),
    title: config.title,
    wordCount: 0,
    charCount: 0,
    pageCount: 1,
    currentPage: 1,
    lastSaved: null as string | null,
    saveError: false,
    // Der Stand ist zu groß für die Verbindung und bleibt ungesichert (Daphne nimmt höchstens MAX_NACHRICHT_BYTES).
    // _zuGrossStand: Änderungszähler dieses Stands; erst eine Bestätigung ab ihm hebt den Fehler auf
    _zuGross: false,
    _zuGrossStand: 0,
    // Speichern ohne Verbindung traf auf einen neueren Stand (#184)
    saveConflict: false,
    contentHash: config.contentHash,
    saving: false,
    // Ungespeicherte Änderungen (#185): Zähler statt Boolean, damit Eingaben während eines
    // laufenden Speicherns nicht als gesichert gelten – gesichert ist erst der Stand, der beim
    // Absenden vorlag und den der Server bestätigt hat.
    _changeSeq: 0,
    _savedSeq: 0,
    // Titel, Dokumenttyp und Briefpapier laufen nicht über Yjs: eigener Zähler, gesichert nur per POST (#1018)
    _metaSeq: 0,
    _metaSavedSeq: 0,
    // Bewusstes Verlassen (Löschen, Statuswechsel, Neu laden, eigene Formulare): keine Rückfrage
    _leavingIntentionally: false,
    // Eigener Statuswechsel oder eigenes Wiederherstellen läuft (#1018): Das Fenster lädt danach selbst neu; eine
    // Aufforderung des Servers zum Neuladen (herabgestufter Zugriff nach der Sperre, die Wiederherstellung selbst)
    // wird bis dahin nur vorgemerkt, ohne Meldung
    _eigenerStatuswechsel: false,
    _neuladenVorgemerkt: false,
    // Die Anmeldung endete, während Ungesichertes offen war: Der Text bleibt stehen, das Speichern ohne Verbindung
    // sichert ihn nach der erneuten Anmeldung; erst danach lädt das Fenster neu
    _sitzungBeendet: false,
    // Suchen & Ersetzen
    searchOpen: false,
    searchTerm: '',
    replaceTerm: '',
    searchMatchCase: false,
    searchCurrent: 0,
    searchTotal: 0,
    // Link-Dialog & -Popover
    showLinkModal: false,
    linkUrl: '',
    linkPopupVisible: false,
    linkPopupHref: '',
    linkPopupTop: 0,
    linkPopupLeft: 0,
    _globalKeydownHandler: null as ((e: KeyboardEvent) => void) | null,
    showMobileSidebar: false,
    showShareModal: false,
    shareMotionId: config.motionId,
    shareMotionTitle: config.title,
    shareVisibility: config.visibility,
    addUserEmail: '',
    sidebarTab: 'comments',
    aiLoading: false,
    aiQuotaLimit: config.aiQuotaLimit,
    aiQuotaUsed: config.aiQuotaUsed,
    chatMessages: [] as ChatMessage[],
    userMessage: '',
    /** Schreibhilfe antwortet aus den Ratsdaten mit Fundstellen; dann geht nur die Frage an den KI-Dienst (#1488) */
    kiRatsdaten: false,
    aiPreviewActive: false,
    aiPreviewContent: '',
    aiOriginalContent: '',
    aiPreviewTargetId: null as number | null,
    // Markierter Text, auf den sich KI-Aktionen beziehen (Anzeige im KI-Bereich)
    aiSelectionText: '',
    previewMode: 'suggested',
    // Kommentar-Sidebar
    showResolvedComments: false,
    replyingToComment: null as string | null,
    newCommentContent: '',
    commentSubmitting: false,
    selectedText: '',
    selectionStart: 0,
    selectionEnd: 0,
    // Aktiver Kommentar (Sidebar <-> Editor-Mark in beide Richtungen)
    activeCommentId: null as string | null,
    // Popup zum Anlegen eines Inline-Kommentars (bei Textauswahl)
    commentPopupVisible: false,
    commentPopupExpanded: false,
    commentPopupTop: 0,
    commentPopupLeft: 0,
    inlineCommentText: '',
    inlineSelectedText: '',
    _selectionFrom: 0,
    _selectionTo: 0,
    // Popup mit Kommentardetails (Klick auf bestehende Markierung)
    markCommentPopup: false,
    markCommentData: null as InlineComment | null,
    markCommentTop: 0,
    markCommentLeft: 0,
    markReplyText: '',
    markReplySubmitting: false,
    inlineCommentsData: config.inlineComments,
    // Kollaboration
    collabEnabled: false,
    collabStatus: 'disconnected' as CollabStatus,
    collabUsers: [] as CollabUser[],
    collabUserName: config.collabUserName,
    collabUserColor: config.collabUserColor,
    collabDestroy: null as (() => void) | null,
    /** Kollaborationsstand sofort speichern und auf die Bestätigung des Servers warten (false: keine Bestätigung) */
    collabFlush: null as ((timeoutMs?: number) => Promise<FlushErgebnis>) | null,
    _everConnected: false,
    // Versionsverlauf
    historyMode: false,
    revisions: [] as Revision[],
    revisionsLoading: false,
    selectedRevision: null as Revision | null,
    revisionContent: '',
    revisionDiff: '',
    revisionLoading: false,
    revisionViewMode: 'diff',
    // Bild einfügen
    showImageModal: false,
    imageUrl: '',
    imageAlt: '',
    formats: {
      bold: false,
      italic: false,
      underline: false,
      strike: false,
      header: false,
      list: false,
      blockquote: false,
      link: false,
      textAlign: 'left',
      textColor: false,
      highlight: false,
      table: false,
      fontFamily: '',
      fontSize: '',
    } as FormatState,
    schriftListe: (config.schriften?.liste ?? []) as SchriftEintrag[],
    schriftGroessen: (config.schriften?.groessen ?? []) as number[],
    zoom: gespeicherteZahl(SPEICHER_ZOOM, 0),
    zoomProzent: 100,
    zoomStufen: ZOOM_STUFEN,
    zuHoch: 0,
    /** Vorschläge der Reihe nach prüfen (Leiste „Vorschlag x von y“) und Ansage für Bildschirmleser (#1584) */
    pruefen: false,
    ansage: '',
    /** KI an der Markierung: Menü offen, Anfrage läuft (#1584) */
    kiMenueOffen: false,
    kiArbeitet: false,
    /** Gruppen der Werkzeugleiste, die im Menü „Mehr“ stehen (werkzeugBeobachten) */
    wzVerborgen: [] as string[],
    /** „Mehr“ sichtbar: ausgelagerte Gruppen oder keine Menüleiste (unter 1024 px, dort liegt der Rest von „Format“) */
    wzMehr: false,
    /** Lage des geöffneten Menüs der Werkzeugleiste (fest über der Seite) */
    menuePos: { top: 0, left: 0 as number | null, right: null as number | null },
    /** Kurzinfo eines Knopfs der Werkzeugleiste */
    tipp: { text: '', kuerzel: '', stil: {} as Record<string, string> },
    motionId: config.motionId,
    motionType: config.motionType,
    documentTypeId: config.documentTypeId,
    documentTypeName: config.documentTypeName,
    letterheadId: config.letterheadId,
    letterheadName: config.letterheadName,
    letterheadsData: config.letterheads,
    accessLevel: config.accessLevel,
    // Wasserzeichen „Entwurf“ (#1600)
    draftMark: !!config.draftMark,
    entwurfKennzeichnen: !!config.entwurfKennzeichnen,
    entwurfLaeuft: false,
    // „Als Vorlage speichern“ (#1600): Angaben des Dialogs
    vorlageName: '',
    vorlageBriefpapierName: '',
    vorlageTexte: [] as { text: string; vermerk: boolean; behalten: boolean }[],
    vorlageLaeuft: false,
    vorlageFehler: '',
    vorlageAngelegt: '',
    vorlageMoeglich: !!config.vorlageSpeichern,
    vorlageEigenesBriefpapier: !!config.vorlageSpeichern?.eigenesBriefpapier,
    // ---- Neuer Antragseditor (Teil von #856) ----
    ansicht: config.ansicht ?? 'bisher',
    panel: '' as EditorPanel,
    // Geöffnetes Menü der Kopfzeile (datei, bearbeiten, ansicht, einfuegen, format, ablauf, weitere, stand)
    menue: '',
    dialog: '' as AblaufDialog,
    // Modus des Textes; „Vorschlagen“ (Änderungen nachverfolgen) gibt es noch nicht
    // Während der Abstimmung öffnet der neue Editor im Modus „Vorschlagen“; „Bearbeiten“ bleibt wählbar
    modus: (config.ansicht === 'neu' && ABSTIMMUNG_STATUS.includes(config.status ?? '')
      ? 'vorschlagen'
      : 'bearbeiten') as EditorModus,
    vorschlagOffen: false,
    vorschlagText: '',
    vorschlagNotiz: '',
    vorschlagSendet: false,
    speicherStoerung: '' as SpeicherStoerung,
    abstimmungAuswahlOffen: false,
    gliederung: [] as GliederungsEintrag[],
    gliederungAn: gespeicherteEinstellung(SPEICHER_GLIEDERUNG, true),
    // Am Handy schreibt es sich im Fließtext besser; ab Tablet-Breite sind echte Seiten der Standard
    seitenansicht: gespeicherteEinstellung(SPEICHER_SEITENANSICHT, window.matchMedia('(min-width: 768px)').matches),
    randAntwort: '',
    randSendet: false,
    // Echtzeit (Issue #1821): ein Abruf zur Zeit; ein Hinweis währenddessen lädt danach noch einmal
    _echtzeitLaeuft: false,
    _echtzeitNochmal: false,
    _echtzeitTimer: 0,
    abstimmungAuswahl: [] as string[],
    abstimmungArt: 'council',
    ablaufLaeuft: false,
    ablaufFehler: '',
    _editorInitialized: false,
    _collabFailed: false,
    // Kollaboration: Der Anfangsstand (Zustand vom Server bzw. gespeicherter Text) steht noch nicht im Editor. Bis
    // dahin ist er nicht bearbeitbar (#1018)
    _anfangsstandOffen: false,
    _recoveringEditor: false,

    init(): void {
      if (this._editorInitialized) return
      this._editorInitialized = true
      this._kommentareEntschluesseln()
      // Aktionen der Seitenleiste laden neu: vorher sichern und ohne Rückfrage gehen (#1018)
      installMotionTracking(config.urls.checklist, {
        sichern: () => this._vorNeuladenSichern(),
        verlassen: () => this.leaveIntentionally(),
      })

      const canEdit = this.accessLevel === 'edit' || this.accessLevel === 'admin'
      const MandariEditor = window.MandariEditor

      if (canEdit && MandariEditor) {
        // Initialer Inhalt aus dem versteckten Template
        const tpl = document.getElementById('editor-initial-content')
        const initialContent = tpl ? tpl.innerHTML : ''
        const editorEl = document.getElementById('editor-container') as HTMLElement

        // WebSocket-URL für die Kollaboration
        const wsProtocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
        const wsUrl = `${wsProtocol}//${window.location.host}/ws/documents/${this.motionId}/?fenster=${fensterId}`

        // Kollaboration ist Standard für alle Bearbeiter (Google-Docs-Modus).
        // Schlägt die erste WebSocket-Verbindung fehl, wechselt der Editor
        // automatisch in den Solo-Modus (_switchToSoloMode).
        if (typeof MandariEditor.createCollaborativeEditor === 'function') {
          this.collabEnabled = true
          this._initCollabEditor(editorEl, initialContent, wsUrl)
        } else {
          this.collabEnabled = false
          this._initSoloEditor(editorEl, initialContent)
        }
        this._bindToolbarCommands()
        this._bindExtendedToolbar()

        // Globale Tastenkürzel: Strg+S = Speichern, Strg+F = Suchen & Ersetzen
        this._globalKeydownHandler = (e: KeyboardEvent) => {
          if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
            e.preventDefault()
            void this.save()
          } else if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === 'f') {
            e.preventDefault()
            this.openSearch()
          } else if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === 'p' && this.ansicht === 'neu') {
            // Strg+P druckt die Seiten wie im PDF (Druckansicht der Satz-Kette, #1584), nicht die Oberfläche
            const druck = document.querySelector<HTMLAnchorElement>('a[href*="format=druck"]')
            if (druck) {
              e.preventDefault()
              void this.vorschauOeffnen(druck.href)
            }
          } else if (
            e.altKey &&
            !e.ctrlKey &&
            (e.key === 'ArrowDown' || e.key === 'ArrowUp') &&
            this.pruefLeisteSichtbar
          ) {
            // Alt+↓/↑: nächster bzw. vorheriger Vorschlag (#1584)
            e.preventDefault()
            this.vorschlagGehe(e.key === 'ArrowDown' ? 1 : -1)
          } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
            // Strg+K = Link einfügen (nur wenn der Editor den Fokus hat)
            if (editor?.isFocused) {
              e.preventDefault()
              this.openLinkDialog()
            }
          } else if ((e.ctrlKey || e.metaKey) && e.altKey && e.key.toLowerCase() === 'm' && this.ansicht === 'neu') {
            // Strg+Alt+M = Kommentar zur markierten Stelle (wie in Google Docs)
            e.preventDefault()
            this.kommentarStarten()
          } else if (e.key === 'Escape' && this.searchOpen) {
            this.closeSearch()
          }
        }
        document.addEventListener('keydown', this._globalKeydownHandler)

        // Titel, Dokumenttyp und Briefpapier werden mitgespeichert – sie zählen als Änderung (eigener Zähler, #1018)
        this.$watch('title', () => this._metaGeaendert())

        // Rückfrage beim Verlassen mit ungespeicherten Änderungen (#185). Der Handler bleibt
        // wie der Keydown-Handler bewusst registriert: destroy() läuft auch in den
        // Recovery-Pfaden, und beim Verlassen wird die Seite ohnehin komplett neu geladen.
        window.addEventListener('beforeunload', (e: BeforeUnloadEvent) => {
          if (this._leavingIntentionally || !this.hasUnsavedChanges()) return
          e.preventDefault()
          // Ältere Browser zeigen die Rückfrage nur mit gesetztem returnValue
          e.returnValue = ''
        })
        // Eigene Formulare im Editor (z. B. „Kommentar erledigen“) verlassen die Seite
        // absichtlich; per fetch abgeschickte Formulare haben preventDefault gesetzt. Formulare der Seitenleiste
        // (data-submit-handler) schickt motion-tracking.ts per fetch und sichert vorher (#1018).
        this.$el.addEventListener('submit', (e: Event) => {
          if (e.defaultPrevented || (e.target as HTMLElement | null)?.dataset?.submitHandler) return
          this.leaveIntentionally()
        })

        // Links auf andere Seiten derselben Site (Kopf, Menüs, Bezug, Seitenleisten, Rahmen): erst sichern, dann
        // ohne Rückfrage gehen. Links zum Herunterladen (download) laden die Datei nach dem Sichern (#1018).
        document.addEventListener('click', (e: MouseEvent) => {
          const link = linkZumVerlassen(e)
          if (!link) return
          e.preventDefault()
          if (link.hasAttribute('download')) void this.herunterladen(link.href)
          else void this.sichernUndGehen(link.href)
        })

        // Antworten mit HX-Refresh (Teilen-Dialog, Freigaben) laden die Seite neu: vorher sichern (#1018)
        document.addEventListener('htmx:beforeOnLoad', (e: Event) => {
          const xhr = (e as CustomEvent<{ xhr?: XMLHttpRequest }>).detail?.xhr
          if (xhr?.getResponseHeader('HX-Refresh') !== 'true' || this._leavingIntentionally) return
          e.preventDefault()
          void this._sichernUndNeuLaden()
        })
        // Der Teilen-Dialog sichert schon vor dem Absenden: Lässt sich nicht sichern, unterbleibt die Änderung
        document.addEventListener('htmx:confirm', (e: Event) => {
          const detail = (e as CustomEvent<{ elt?: Element; issueRequest?: (bestaetigt?: boolean) => void }>).detail
          if (!detail?.elt?.closest('[data-vorher-sichern]') || !detail.issueRequest) return
          e.preventDefault()
          void this._vorNeuladenSichern().then((gesichert) => {
            if (gesichert) detail.issueRequest?.(true)
          })
        })

        this.updateWordCount()

        // Speichern mit Wiederholung: wieder online bzw. wieder im Vordergrund → wartenden Versuch sofort senden
        window.addEventListener('online', () => this.speichernNachholen())
        window.addEventListener('focus', () => this.speichernNachholen())
        document.addEventListener('visibilitychange', () => {
          if (document.visibilityState === 'visible') this.speichernNachholen()
        })
      }

      // Briefkopf-Hintergrund rendern, falls vorhanden (der neue Editor zeigt ihn über die Satz-Kette, #1584)
      const letterhead = config.ansicht === 'neu' ? null : config.letterhead
      if (letterhead) {
        if (letterhead.kind === 'generated') {
          // Generierter Briefkopf: HTML-Vorschau über dem Inhalt (statt pdfjs-Overlay)
          void this._renderGeneratedLetterhead(letterhead.previewUrl, letterhead.margins)
        } else if (MandariEditor?.renderLetterhead) {
          void MandariEditor.renderLetterhead({
            pdfUrl: letterhead.pdfUrl,
            container: document.getElementById('editor-container') as HTMLElement,
            opacity: 0.25,
            margins: letterhead.margins,
          })
        }
      }

      // Klick-Handler für bestehende Inline-Kommentar-Markierungen und Links
      const editorClickEl = document.getElementById('editor-container')
      if (editorClickEl) {
        editorClickEl.addEventListener('click', (e) => {
          const target = e.target as Element
          const mark = target.closest<HTMLElement>('[data-comment-id]')
          const link = mark ? null : target.closest<HTMLAnchorElement>('.tiptap a[href]')
          if (mark) {
            e.stopPropagation()
            this._handleMarkClick(mark)
          } else if (link) {
            // Link-Popover (öffnen/bearbeiten/entfernen)
            e.preventDefault()
            e.stopPropagation()
            this._handleLinkClick(link)
            return
          } else if (!target.closest('.comment-popup')) {
            this.hideMarkPopup()
          }
          this.linkPopupVisible = false
        })
      }

      // Inline-Kommentar-Popup beim Scrollen des Editors ausblenden
      const scrollContainer = document.querySelector('.editor-container, .ke-scroll')
      if (scrollContainer) {
        scrollContainer.addEventListener(
          'scroll',
          () => {
            if (!this.commentPopupExpanded) {
              this.commentPopupVisible = false
            }
          },
          { passive: true },
        )
      }

      // Versionen laden, sobald der Verlauf-Tab geöffnet wird
      this.$watch('sidebarTab', (val) => {
        if (val === 'history' && this.revisions.length === 0) {
          void this.loadRevisions()
        }
      })

      // Neuer Editor: Gliederung und Rand nach dem Laden, nach Schriftladen und bei Größenänderung. Ändert sich die
      // Höhe des Textes (Bilder, Kollaboration), werden Gliederung und Rand neu berechnet.
      if (this.ansicht === 'neu') {
        this._nachAenderung()
        window.addEventListener('resize', () => this.randNeuAnordnen(), { passive: true })
        const textEl = document.querySelector<HTMLElement>('[data-ke-text]')
        if (textEl && typeof ResizeObserver !== 'undefined') {
          new ResizeObserver(() => this._nachAenderung()).observe(textEl)
        }
        void document.fonts?.ready.then(() => this.randNeuAnordnen())
        this._vorschlagStileSetzen()
        this.$watch('inlineCommentsData', () => {
          this._vorschlagStileSetzen()
          void this.$nextTick(() => this.randNeuAnordnen())
        })
        this.$watch('activeCommentId', () => this.randNeuAnordnen())
        // Titel im Kopf der ersten Seite (generierter Briefkopf) beim Tippen nachführen
        let titelPlan = 0
        this.$watch('title', () => {
          window.clearTimeout(titelPlan)
          titelPlan = window.setTimeout(() => this._satzAnwenden(), 400)
        })
      }

      // Bidirektionale Kommentar-Hervorhebung: CSS-Klasse auf der Editor-Markierung
      this.$watch('activeCommentId', (newId, oldId) => {
        const editorEl = document.getElementById('editor-container')
        if (!editorEl) return
        if (oldId) {
          const oldMark = editorEl.querySelector(`[data-comment-id="${oldId}"]`)
          if (oldMark) oldMark.classList.remove('comment-mark--active')
        }
        if (newId) {
          const newMark = editorEl.querySelector(`[data-comment-id="${newId}"]`)
          if (newMark) newMark.classList.add('comment-mark--active')
        }
      })
    },

    _initSoloEditor(editorEl: HTMLElement, initialContent: string): void {
      // Der Solo-Editor beginnt mit dem Text: kein Warten auf einen Anfangsstand (#1018)
      this._anfangsstandOffen = false
      if (anfangsstandTimer) {
        window.clearTimeout(anfangsstandTimer)
        anfangsstandTimer = null
      }
      editor = window.MandariEditor.createEditor({
        element: editorEl,
        content: initialContent,
        editable: true,
        placeholder: PLACEHOLDER,
        satz: config.ansicht === 'neu',
        onUpdate: () => {
          this.updatedAt = Date.now()
          this._markChanged()
          this.updateWordCount()
          this._nachAenderung()
        },
        onSelectionUpdate: (state) => {
          this.updatedAt = Date.now()
          this.formats = state
          this._checkTextSelection()
          this._updateAiSelection()
        },
        onPageCount: (count, currentPage) => {
          this.pageCount = count
          this.currentPage = currentPage
        },
        onSearchUpdate: (current, total) => {
          this.searchCurrent = current
          this.searchTotal = total
        },
      })
      // Der Anfangsinhalt löst kein onUpdate aus: Gliederung und Rand nach dem Start nachführen (auch nach dem
      // Wechsel aus der Kollaboration in den Solo-Modus, bei dem die Höhe des Blatts gleich bleibt)
      this._nachAenderung()
      this._modusAnwenden()
      this._autoSaveStarten()
      this._satzStarten()
    },

    _initCollabEditor(editorEl: HTMLElement, initialContent: string, wsUrl: string): void {
      this._everConnected = false
      // Bis zum Anfangsstand nicht bearbeitbar: Eine Eingabe in das noch leere Dokument verhinderte das Auffüllen aus
      // dem gespeicherten Text, und die nächste Sicherung ersetzte ihn (#1018)
      this._anfangsstandOffen = true
      if (anfangsstandTimer) window.clearTimeout(anfangsstandTimer)
      anfangsstandTimer = window.setTimeout(() => {
        anfangsstandTimer = null
        if (this._anfangsstandOffen && this.collabEnabled) {
          this._switchToSoloMode('Der gespeicherte Stand kam nicht über die Verbindung. Solo-Modus aktiv.')
        }
      }, ANFANGSSTAND_ZEITLIMIT_MS)
      try {
        const result = window.MandariEditor.createCollaborativeEditor({
          element: editorEl,
          content: initialContent,
          editable: false,
          placeholder: PLACEHOLDER,
          satz: config.ansicht === 'neu',
          wsUrl: wsUrl,
          user: {
            name: this.collabUserName,
            color: this.collabUserColor,
          },
          onUpdate: (_html, anfangsstand) => {
            this.updatedAt = Date.now()
            // Der Anfangsstand (Zustand vom Server, Auffüllen aus dem gespeicherten Text) ist gespeichert: keine
            // Änderung, keine Rückfrage beim Verlassen. Eingaben zählen vom ersten Zeichen an (#1018).
            if (!anfangsstand) this._markChanged()
            this.updateWordCount()
            this._nachAenderung()
          },
          onSelectionUpdate: (state) => {
            this.updatedAt = Date.now()
            this.formats = state
            this._checkTextSelection()
            this._updateAiSelection()
          },
          onPageCount: (count, currentPage) => {
            this.pageCount = count
            this.currentPage = currentPage
          },
          onSearchUpdate: (current, total) => {
            this.searchCurrent = current
            this.searchTotal = total
          },
          onPresenceChange: (users) => {
            this.collabUsers = users
          },
          onStatusChange: (status) => {
            this.collabStatus = status
            if (status === 'connected') {
              this._everConnected = true
            } else if (status === 'disconnected' && !this._everConnected) {
              // Erste Verbindung fehlgeschlagen → stabiler Solo-Fallback
              this._switchToSoloMode('Echtzeit-Kollaboration nicht verfügbar — Solo-Modus aktiv.')
            }
          },
          onAnfangsstandGeladen: () => this._anfangsstandDa(),
          // Stand beim Senden einer Sicherung; die Bestätigung gilt nur für ihn (#1018)
          sicherungsMarke: () => this._changeSeq,
          onPersisted: (contentHash, marke) => {
            // Der Server hat unseren Kollaborationsstand gespeichert: Das ist ab jetzt
            // der Stand, von dem ein späteres Speichern ohne Verbindung ausgeht (#184).
            this.contentHash = contentHash
            this.saveConflict = false
            // Gesichert ist der Stand beim Senden; Eingaben danach erst mit einer späteren Bestätigung (#1018)
            if (marke !== undefined) this._savedSeq = marke
            // Eine ältere Bestätigung hebt den Größenfehler eines neueren Stands nicht auf
            if (this._zuGross && marke !== undefined && marke >= this._zuGrossStand) {
              this._zuGross = false
              this.saveError = false
            }
          },
          onZuGross: (bytes) => {
            // Ungesichert bleibt ungesichert: Anzeige „Nicht gespeichert“, Rückfrage beim Verlassen; Hinweis nur einmal
            this.saveError = true
            this.speicherStoerung = ''
            this._zuGrossStand = this._changeSeq
            if (this._zuGross) return
            this._zuGross = true
            const mb = (bytes / (1024 * 1024)).toLocaleString('de-DE', { maximumFractionDigits: 1 })
            showToast(
              `Das Dokument ist mit ${mb} MB zu groß zum Speichern. Bitte große Bilder verkleinern oder entfernen.`,
              'error',
            )
          },
          onReloadRequired: (reason) => {
            // Server hat einen neuen Stand (Versions-Wiederherstellung oder Speichern
            // ohne Verbindung durch eine andere Person) oder die Berechtigung hat sich
            // geändert (#582) → frisch laden
            if (this._eigenerStatuswechsel) {
              // Gesichert ist schon, und dieses Fenster lädt gleich selbst neu (#1018)
              this._neuladenVorgemerkt = true
              return
            }
            if (reason === 'session_ended' && this.hasUnsavedChanges()) {
              // Ungesichertes ginge mit dem Neuladen verloren: Es käme die Anmeldeseite, und über die beendete Sitzung
              // lässt sich nichts mehr sichern. Der Text bleibt stehen, die Rückfrage beim Verlassen gilt weiter, und
              // das Speichern ohne Verbindung übernimmt: Es zeigt die abgelaufene Anmeldung an und sichert, sobald sie
              // in einem anderen Tab erneuert ist. Danach lädt das Fenster neu und ist wieder verbunden.
              this.collabStatus = 'disconnected'
              this._sitzungBeendet = true
              void this.save()
              return
            }
            if (reason === 'session_ended') {
              // Abgemeldet, Sitzung beendet oder Passwort an anderer Stelle neu gesetzt: Der Zugriff ist nicht entzogen
              showToast('Ihre Anmeldung gilt nicht mehr. Die Seite wird neu geladen.', 'info')
            } else if (reason === 'access_revoked') {
              showToast('Ihr Zugriff auf dieses Dokument wurde entzogen. Die Seite wird neu geladen.', 'info')
            } else if (reason === 'access_changed') {
              showToast('Ihre Berechtigung für dieses Dokument wurde geändert. Die Seite wird neu geladen.', 'info')
            } else {
              showToast('Das Dokument wurde an anderer Stelle gespeichert — es wird neu geladen.', 'info')
            }
            this.leaveIntentionally()
            window.setTimeout(() => window.location.reload(), 800)
          },
        })
        editor = result.editor
        this.collabDestroy = result.collab.destroy
        this.collabFlush = result.collab.flushErgebnis
        this._modusAnwenden()
        this._autoSaveStarten()
        this._satzStarten()
      } catch (e) {
        console.error('Kollaborations-Editor konnte nicht gestartet werden, Solo-Fallback:', e)
        this.collabEnabled = false
        this.collabStatus = 'disconnected'
        this._initSoloEditor(editorEl, initialContent)
      }
    },

    /**
     * Automatisches Speichern starten. Jeder Aufbau des Editors startet es: destroy() beendet es, und beim Wechsel in
     * den Solo-Modus wird der Editor abgebaut und neu aufgebaut. Ohne Neustart sicherte dort nur noch Strg+S (#1199).
     */
    _autoSaveStarten(): void {
      if (autoSaveInterval) window.clearInterval(autoSaveInterval)
      autoSaveInterval = window.setInterval(() => this.autoSave(), AUTOSAVE_MS)
    },

    destroy(): void {
      // Hinweis: der globale Keydown-Handler bleibt bewusst registriert —
      // destroy() wird auch von den Editor-Recovery-Pfaden aufgerufen und
      // die Seite wird bei Navigation ohnehin komplett neu geladen.
      if (autoSaveInterval) {
        window.clearInterval(autoSaveInterval)
        autoSaveInterval = null
      }
      if (anfangsstandTimer) {
        window.clearTimeout(anfangsstandTimer)
        anfangsstandTimer = null
      }
      if (this.collabDestroy) {
        this.collabDestroy()
        this.collabDestroy = null
      }
      // Gemerkte Stellen gehören zum alten Editor und lassen sich nicht mehr übernehmen
      releaseAiTargets()
      if (editor) {
        editor.destroy()
        editor = null
      }
    },

    _switchToSoloMode(reason = 'Kollaboration vorübergehend deaktiviert'): void {
      if (this._collabFailed) return
      this._collabFailed = true

      // Vor dem Anfangsstand war der Editor gesperrt: Er enthält keine Eingabe, nur Geladenes. Dann den gespeicherten
      // Text nehmen, nicht den reinen Text des Editors (#1018)
      let currentText = ''
      if (editor && !editor.isDestroyed && !this._anfangsstandOffen) {
        try {
          currentText = editor.getText() || ''
        } catch {
          currentText = ''
        }
      }

      this.destroy()
      this.collabEnabled = false
      this.collabStatus = 'disconnected'
      this.collabUsers = []

      const editorEl = document.getElementById('editor-container')
      if (!editorEl) return
      editorEl.innerHTML = ''

      const escaped = escapeHtml(currentText || '')
      const fallbackContent = escaped
        ? `<p>${escaped.replace(/\n/g, '<br>')}</p>`
        : document.getElementById('editor-initial-content')?.innerHTML || '<p></p>'
      this._initSoloEditor(editorEl, fallbackContent)
      showToast(reason, 'warning')
    },

    _rebuildSoloEditorFromText(): void {
      if (this._recoveringEditor) return
      this._recoveringEditor = true
      try {
        let text = ''
        if (editor && !editor.isDestroyed) {
          try {
            text = editor.getText() || ''
          } catch {
            text = ''
          }
        }
        this.destroy()
        this.collabEnabled = false
        this.collabStatus = 'disconnected'
        this.collabUsers = []

        const editorEl = document.getElementById('editor-container')
        if (!editorEl) return
        editorEl.innerHTML = ''

        const escaped = escapeHtml(text || '')
        const safeHtml = escaped ? `<p>${escaped.replace(/\n/g, '<br>')}</p>` : '<p></p>'
        this._initSoloEditor(editorEl, safeHtml)
      } finally {
        this._recoveringEditor = false
      }
    },

    closeShareModal(): void {
      this.showShareModal = false
      this.addUserEmail = ''
      // Abgebrochen: wieder die gespeicherte Sichtbarkeit (auch nach einem Vorschlag)
      this.shareVisibility = config.visibility
    },

    /**
     * Vorschlag aus dem Bezug (Issue #735): Teilen-Dialog mit der Sichtbarkeit des Bezugsantrags
     * vorausgewählt öffnen. Gespeichert wird erst mit „Speichern“ im Dialog.
     */
    suggestVisibility(visibility: string | undefined): void {
      if (visibility !== 'private' && visibility !== 'shared' && visibility !== 'organization') return
      this.shareVisibility = visibility
      this.showShareModal = true
    },

    scrollToCommentInContent(commentId: string): void {
      if (!editor) return
      // Aktiven Kommentar setzen (bidirektionale Hervorhebung)
      this.activeCommentId = commentId
      this.sidebarTab = 'comments'

      const editorEl = document.getElementById('editor-container')
      if (!editorEl) return
      const mark = editorEl.querySelector(`[data-comment-id="${commentId}"]`)
      if (mark) {
        mark.scrollIntoView({ behavior: 'smooth', block: 'center' })
      }
    },

    replyToComment(commentId: string): void {
      this.replyingToComment = this.replyingToComment === commentId ? null : commentId
    },

    clearSelection(): void {
      this.selectedText = ''
      this.selectionStart = 0
      this.selectionEnd = 0
    },

    // === Inline-Kommentar-Popup ===

    _checkTextSelection(): void {
      if (!editor) return
      // Nicht aktualisieren, solange ein Kommentar getippt oder ein Mark-Kommentar angezeigt wird
      if (this.commentPopupExpanded) return
      if (this.markCommentPopup) return
      // Während ein Änderungsvorschlag geschrieben wird, gilt die Stelle von damals
      if (this.vorschlagOffen) return

      const { from, to, empty } = editor.state.selection

      if (empty || from === to) {
        this.commentPopupVisible = false
        return
      }

      const selectedText = editor.state.doc.textBetween(from, to, ' ')
      if (!selectedText.trim()) {
        this.commentPopupVisible = false
        return
      }

      // Popup-Position berechnen (viewport-relativ für position: fixed)
      try {
        const endCoords = editor.view.coordsAtPos(to)
        this.commentPopupTop = endCoords.bottom + 8
        // Überlauf rechts vermeiden
        this.commentPopupLeft = Math.min(endCoords.left, window.innerWidth - 350)
        // Überlauf unten vermeiden — über die Auswahl klappen
        if (this.commentPopupTop + 200 > window.innerHeight) {
          const startCoords = editor.view.coordsAtPos(from)
          this.commentPopupTop = startCoords.top - 48
        }
      } catch {
        return
      }

      this.inlineSelectedText = selectedText
      this._selectionFrom = from
      this._selectionTo = to
      this.commentPopupVisible = true
    },

    expandCommentPopup(): void {
      this.commentPopupExpanded = true
      void this.$nextTick(() => {
        const input = this.$refs.inlineCommentInput
        if (input) input.focus()
      })
    },

    hideCommentPopup(): void {
      this.commentPopupVisible = false
      this.commentPopupExpanded = false
      this.inlineCommentText = ''
      this.inlineSelectedText = ''
    },

    /** Markierten Text für den KI-Bereich nachführen (bleibt stehen, wenn der Fokus in den Chat wechselt) */
    _updateAiSelection(): void {
      if (!editor) return
      const { from, to, empty } = editor.state.selection
      this.aiSelectionText = empty ? '' : textOfRange(editor.state.doc, from, to).trim()
    },

    // === Kommentardetails (Klick auf bestehende Markierung) ===

    _handleMarkClick(markEl: HTMLElement): void {
      const markId = markEl.getAttribute('data-comment-id')
      if (!markId) return

      const comment = this.inlineCommentsData.find((c) => c.mark_id === markId)
      if (!comment) return

      // Neuer Editor: Kommentare stehen am Rand – Karte aktivieren statt Popup (am Handy bleibt das Popup)
      if (this.ansicht === 'neu' && !this.panel && window.matchMedia(RAND_AB).matches) {
        this.randKarteAktivieren(markId)
        return
      }

      // Erneuter Klick auf dieselbe Markierung schaltet aus
      if (this.activeCommentId === markId) {
        this.activeCommentId = null
        this.hideMarkPopup()
        return
      }

      this.activeCommentId = markId

      // Erstellungs-Popup ausblenden, falls sichtbar
      this.commentPopupVisible = false

      // Popup nahe der Markierung positionieren
      const rect = markEl.getBoundingClientRect()
      this.markCommentTop = rect.bottom + 8
      this.markCommentLeft = Math.min(rect.left, window.innerWidth - 340)
      if (this.markCommentTop + 300 > window.innerHeight) {
        this.markCommentTop = rect.top - 280
      }

      this.markCommentData = comment
      this.markCommentPopup = true
      this.markReplyText = ''

      // Zum Kommentar-Tab wechseln und Sidebar zu diesem Kommentar scrollen
      this.sidebarTab = 'comments'
      void this.$nextTick(() => {
        const sidebarComment = document.getElementById(`comment-sidebar-${comment.id}`)
        if (sidebarComment) {
          sidebarComment.scrollIntoView({ behavior: 'smooth', block: 'center' })
        }
      })
    },

    hideMarkPopup(): void {
      this.markCommentPopup = false
      this.markCommentData = null
      this.markReplyText = ''
      this.activeCommentId = null
    },

    async submitMarkReply(): Promise<void> {
      if (!this.markReplyText.trim() || this.markReplySubmitting || !this.markCommentData) return
      this.markReplySubmitting = true
      // Antwort wird lokal ergänzt, damit das Popup sofort aktuell ist
      if (await this._kommentarAntworten(this.markCommentData, this.markReplyText.trim())) this.markReplyText = ''
      this.markReplySubmitting = false
    },

    async resolveMarkComment(): Promise<void> {
      if (!this.markCommentData) return
      // Erledigt: Markierung im Editor entfernen, Kommentarliste neu laden
      if (await this._kommentarErledigen(this.markCommentData)) this.hideMarkPopup()
    },

    async submitInlineComment(): Promise<void> {
      if (!this.inlineCommentText.trim() || this.commentSubmitting) return
      this.commentSubmitting = true

      // mark_id clientseitig erzeugen und Markierung SYNCHRON setzen — nach einem
      // await wären die Positionen veraltet ("mismatched transaction")
      const markId = crypto.randomUUID()
      let markApplied = false

      if (editor) {
        try {
          editor
            .chain()
            .focus()
            .setTextSelection({ from: this._selectionFrom, to: this._selectionTo })
            .setCommentMark({ commentId: markId })
            .run()
          markApplied = true
        } catch (e) {
          console.warn('Failed to apply comment mark:', e)
        }
      }

      const formData = new URLSearchParams()
      formData.append('csrfmiddlewaretoken', csrfToken())
      formData.append('content', this.inlineCommentText.trim())
      formData.append('selected_text', this.inlineSelectedText)
      formData.append('selection_start', String(this._selectionFrom))
      formData.append('selection_end', String(this._selectionTo))
      formData.append('mark_id', markId)
      const inlineText = this.inlineCommentText.trim()

      const revertMark = () => {
        if (markApplied && editor) {
          try {
            editor.commands.unsetCommentMark(markId)
          } catch {
            /* ignorieren */
          }
        }
      }

      try {
        if (!(await this._e2eVorbereiten(formData, inlineText))) {
          revertMark()
          this.commentSubmitting = false
          return
        }
        const response = await fetch(config.urls.comment, {
          method: 'POST',
          headers: formHeaders(),
          body: formData,
        })
        const data: JsonResponse = await response.json()
        if (data.success && data.comment) {
          // Neue Markierung sofort anklickbar machen: Die Popup-Daten kommen sonst erst
          // mit dem nächsten Seitenaufbau aus dem View (#185)
          this.inlineCommentsData.push({
            id: String(data.comment.id),
            mark_id: markId,
            content: String(data.comment.content) || inlineText,
            selected_text: this.inlineSelectedText,
            author_name: String(data.comment.author),
            author_initials: String(data.comment.author).substring(0, 2).toUpperCase(),
            created_at: String(data.comment.created_at),
            is_resolved: false,
            replies: [],
          })
          this.hideCommentPopup()
          this.sidebarTab = 'comments'
          await this.reloadCommentsSidebar()
        } else {
          revertMark()
          showToast('Fehler beim Speichern des Kommentars.', 'error')
        }
      } catch (error) {
        console.error('Inline comment error:', error)
        revertMark()
        showToast('Fehler beim Speichern des Kommentars.', 'error')
      }

      this.commentSubmitting = false
    },

    async submitComment(): Promise<void> {
      if (!this.newCommentContent.trim() || this.commentSubmitting) return
      this.commentSubmitting = true

      const formData = new URLSearchParams()
      formData.append('csrfmiddlewaretoken', csrfToken())
      formData.append('content', this.newCommentContent.trim())
      if (this.selectedText) {
        formData.append('selected_text', this.selectedText)
        formData.append('selection_start', String(this.selectionStart))
        formData.append('selection_end', String(this.selectionEnd))
      }

      try {
        if (!(await this._e2eVorbereiten(formData, this.newCommentContent.trim()))) {
          this.commentSubmitting = false
          return
        }
        const response = await fetch(config.urls.comment, {
          method: 'POST',
          headers: formHeaders(),
          body: formData,
        })
        const data: JsonResponse = await response.json()
        if (data.success && data.comment) {
          // Inline-Kommentar mit mark_id: Markierung im Editor setzen
          if (data.comment.mark_id && editor && this.selectedText) {
            editor.chain().focus().setCommentMark({ commentId: data.comment.mark_id }).run()
          }
          this.newCommentContent = ''
          this.clearSelection()
          await this.reloadCommentsSidebar()
        } else {
          showToast('Fehler beim Speichern des Kommentars.', 'error')
        }
      } catch (error) {
        console.error('Comment error:', error)
        showToast('Fehler beim Speichern des Kommentars.', 'error')
      }

      this.commentSubmitting = false
    },

    /**
     * Ende-zu-Ende verschlüsselte Kommentare im Browser entschlüsseln (Issue #1697); die Randspalte zeichnet der
     * Server, dort entschlüsselt die Komponente e2eKommentar.
     */
    _kommentareEntschluesseln(): void {
      if (!config.e2e || !this.inlineCommentsData.some((c) => c.e2e || c.replies.some((a) => a.e2e))) return
      const { org, ort } = config.e2e
      void import('../e2e/kommentare').then(({ bezugFuer, kommentareEntschluesseln }) =>
        kommentareEntschluesseln(org, this.inlineCommentsData, async (c, eltern) => ({
          art: 'dokument',
          ort,
          // Genaue Stelle, wie der Rand sie zeigt: Antworten unter ihrem Kommentar, sonst Marke, Text, Vorschlag
          bezug: await bezugFuer(
            eltern
              ? { antwortAuf: eltern.id }
              : { stelle: c.mark_id, markiert: c.selected_text, vorschlag: c.vorschlag },
          ),
        })),
      )
    },

    /** Schreibt die Person gerade einen Kommentar oder eine Antwort (oder schickt sie ab)? */
    _kommentarInArbeit(): boolean {
      const aktiv = document.activeElement
      const imFeld =
        aktiv instanceof HTMLElement &&
        aktiv.matches('textarea, input:not([type=checkbox]):not([type=radio])') &&
        !aktiv.closest('#editor-container')
      const entwurf = [this.randAntwort, this.inlineCommentText, this.markReplyText, this.newCommentContent]
      return (
        imFeld ||
        entwurf.some((text) => text.trim() !== '') ||
        this.commentSubmitting ||
        this.randSendet ||
        this.markReplySubmitting
      )
    },

    /**
     * Echtzeit (Issue #1821, `data-echtzeit="dokument.<id>"`): Andere haben kommentiert, eine Freigabe beantwortet oder
     * den Status geändert. Kommentare am Rand und in der Liste laden nach; ändern sich Status oder die eigene Stufe,
     * bietet die Seite „Neu laden“ an (der Editor lädt nie von selbst neu). Der Text läuft über die Kollaboration.
     */
    async dokumentGeaendert(): Promise<void> {
      if (this._echtzeitLaeuft) {
        this._echtzeitNochmal = true
        return
      }
      window.clearTimeout(this._echtzeitTimer)
      if (this._kommentarInArbeit()) {
        this._echtzeitTimer = window.setTimeout(() => void this.dokumentGeaendert(), KOMMENTAR_RUHE_MS)
        return
      }
      this._echtzeitLaeuft = true
      try {
        const antwort = await fetch(window.location.href, {
          headers: { 'X-Requested-With': 'XMLHttpRequest', 'X-Echtzeit': '1' },
          credentials: 'same-origin',
        })
        // Kein Zugriff mehr oder umgeleitet (etwa zur Leseansicht): nichts austauschen
        if (!antwort.ok || new URL(antwort.url).pathname !== window.location.pathname) return
        const neu = new DOMParser().parseFromString(await antwort.text(), 'text/html')
        const stand = (wurzel: ParentNode) => wurzel.querySelector('[data-stand]')?.getAttribute('data-stand') ?? ''
        const rohKonfig = neu.getElementById(CONFIG_ID)?.textContent
        const neueKonfig = rohKonfig ? (JSON.parse(rohKonfig) as DocumentEditorConfig) : null
        if (stand(neu) !== stand(document) || (neueKonfig && neueKonfig.accessLevel !== this.accessLevel)) {
          zeigeNeuLaden()
        }
        // Während des Abrufs mit einem Kommentar begonnen: später
        if (this._kommentarInArbeit()) {
          this._echtzeitNochmal = true
          return
        }
        const liste = neu.querySelector('[data-kommentar-liste]')
        const jetzt = document.querySelector('[data-kommentar-liste]')
        if (liste && jetzt && liste.innerHTML !== jetzt.innerHTML) jetzt.innerHTML = liste.innerHTML
        if (neueKonfig?.inlineComments) {
          this.inlineCommentsData = neueKonfig.inlineComments
          this._kommentareEntschluesseln()
        }
      } catch {
        // Netz weg: Beim Wiederverbinden kommt ein neuer Hinweis
      } finally {
        this._echtzeitLaeuft = false
        if (this._echtzeitNochmal) {
          this._echtzeitNochmal = false
          void this.dokumentGeaendert()
        }
      }
    },

    async reloadCommentsSidebar(): Promise<void> {
      try {
        const response = await fetch(window.location.href, {
          headers: { 'X-Requested-With': 'XMLHttpRequest' },
        })
        if (!response.ok) return
        const html = await response.text()
        const parser = new DOMParser()
        const doc = parser.parseFromString(html, 'text/html')
        const selector = '[data-kommentar-liste]'
        const nextSidebar = doc.querySelector(selector)
        const currentSidebar = document.querySelector(selector)
        if (nextSidebar && currentSidebar) {
          currentSidebar.innerHTML = nextSidebar.innerHTML
        }
      } catch (error) {
        console.warn('Could not refresh comments sidebar:', error)
      }
    },

    updateWordCount(): void {
      if (!editor) return
      const text = editor.getText().trim()
      this.wordCount = text ? text.split(/\s+/).length : 0
      try {
        this.charCount = editor.storage.characterCount ? editor.storage.characterCount.characters() : text.length
      } catch {
        this.charCount = text.length
      }
    },

    /* === Formatvorlagen-Label (folgt dem Cursor) === */
    get styleLabel(): string {
      if (this.formats.header) return 'Überschrift ' + this.formats.header
      if (this.formats.blockquote) return 'Zitat'
      return 'Standard'
    },

    /* === Suchen & Ersetzen === */
    toggleSearch(): void {
      if (this.searchOpen) {
        this.closeSearch()
      } else {
        this.openSearch()
      }
    },

    openSearch(): void {
      this.searchOpen = true
      void this.$nextTick(() => {
        const input = this.$refs.searchInput as HTMLInputElement | undefined
        if (input) {
          input.focus()
          input.select()
        }
      })
      if (this.searchTerm) this.runSearch()
    },

    closeSearch(): void {
      this.searchOpen = false
      this.searchCurrent = 0
      this.searchTotal = 0
      if (editor && !editor.isDestroyed) {
        editor.commands.clearSearch()
      }
    },

    runSearch(): void {
      if (!editor || editor.isDestroyed) return
      if (!this.searchTerm) {
        editor.commands.clearSearch()
        this.searchCurrent = 0
        this.searchTotal = 0
        return
      }
      editor.commands.setSearchTerm(this.searchTerm, this.searchMatchCase)
    },

    findNext(): void {
      if (!editor || editor.isDestroyed) return
      editor.commands.findNext()
    },

    findPrev(): void {
      if (!editor || editor.isDestroyed) return
      editor.commands.findPrevious()
    },

    replaceCurrent(): void {
      if (!editor || editor.isDestroyed || !this.searchTotal) return
      editor.commands.replaceCurrent(this.replaceTerm)
    },

    replaceAll(): void {
      if (!editor || editor.isDestroyed || !this.searchTotal) return
      editor.commands.replaceAll(this.replaceTerm)
    },

    /* === Links: Dialog + Popover === */
    openLinkDialog(): void {
      if (!editor || editor.isDestroyed) return
      this.linkPopupVisible = false
      this.linkUrl = editor.getAttributes('link').href || ''
      this.showLinkModal = true
      void this.$nextTick(() => {
        if (this.$refs.linkUrlInput) this.$refs.linkUrlInput.focus()
      })
    },

    insertLink(): void {
      if (!editor || editor.isDestroyed) return
      let url = this.linkUrl.trim()
      if (!url) return
      if (!/^(https?:|mailto:|tel:)/i.test(url)) {
        url = 'https://' + url
      }
      try {
        editor.chain().focus().extendMarkRange('link').setLink({ href: url }).run()
      } catch (err) {
        console.error('Link insert failed:', err)
      }
      this.showLinkModal = false
      this.linkUrl = ''
    },

    removeLink(): void {
      if (!editor || editor.isDestroyed) return
      try {
        editor.chain().focus().extendMarkRange('link').unsetLink().run()
      } catch (err) {
        console.error('Link remove failed:', err)
      }
      this.showLinkModal = false
      this.linkUrl = ''
    },

    _handleLinkClick(linkEl: HTMLAnchorElement): void {
      this.linkPopupHref = linkEl.getAttribute('href') || ''
      const rect = linkEl.getBoundingClientRect()
      this.linkPopupTop = rect.bottom + 6
      this.linkPopupLeft = Math.max(8, rect.left)
      this.linkPopupVisible = true
    },

    editLinkFromPopup(): void {
      this.linkPopupVisible = false
      this.linkUrl = this.linkPopupHref
      this.showLinkModal = true
      void this.$nextTick(() => {
        if (this.$refs.linkUrlInput) this.$refs.linkUrlInput.focus()
      })
    },

    removeLinkFromPopup(): void {
      this.linkPopupVisible = false
      this.removeLink()
    },

    runEditorCommand(commandFn: (editor: Editor) => void): void {
      if (!editor || editor.isDestroyed) return
      try {
        commandFn(editor)
      } catch (error) {
        console.error('Editor command failed:', error)
      }
    },

    isEditorReady(): boolean {
      return !!editor && !editor.isDestroyed
    },

    _bindToolbarCommands(): void {
      const toolbar = document.getElementById('editor-toolbar')
      if (!toolbar) return

      toolbar.addEventListener('mousedown', (event) => {
        const button = (event.target as Element | null)?.closest<HTMLElement>('[data-editor-cmd]')
        if (!button) return
        event.preventDefault()
        if (!editor || editor.isDestroyed) return

        const cmd = button.getAttribute('data-editor-cmd') || ''
        const level = Number.parseInt(button.getAttribute('data-editor-level') || '0', 10)
        const value = button.getAttribute('data-editor-value') || ''
        this._executeToolbarCommand(cmd, level, value)
      })
    },

    _executeToolbarCommand(cmd: string, level = 0, value = ''): void {
      if (!editor || editor.isDestroyed) return
      try {
        switch (cmd) {
          case 'bold':
            editor.chain().focus().toggleBold().run()
            break
          case 'italic':
            editor.chain().focus().toggleItalic().run()
            break
          case 'underline':
            editor.chain().focus().toggleUnderline().run()
            break
          case 'strike':
            editor.chain().focus().toggleStrike().run()
            break
          case 'highlight':
            editor.chain().focus().toggleHighlight().run()
            break
          case 'paragraph':
            editor.chain().focus().setParagraph().run()
            break
          case 'align':
            if (!value) break
            editor.chain().focus().setTextAlign(value).run()
            break
          case 'pageBreak':
            editor.chain().focus().setPageBreak().run()
            break
          case 'heading':
            if (!level) break
            editor
              .chain()
              .focus()
              .toggleHeading({ level: level as 1 | 2 | 3 })
              .run()
            break
          case 'bulletList':
            editor.chain().focus().toggleBulletList().run()
            break
          case 'orderedList':
            editor.chain().focus().toggleOrderedList().run()
            break
          case 'taskList':
            editor.chain().focus().toggleTaskList().run()
            break
          case 'blockquote':
            editor.chain().focus().toggleBlockquote().run()
            break
          case 'horizontalRule':
            editor.chain().focus().setHorizontalRule().run()
            break
          case 'indent':
            // Listen: Listenelement einrücken; sonst Absatz-Einzug
            if (editor.isActive('listItem') && editor.can().sinkListItem('listItem')) {
              editor.chain().focus().sinkListItem('listItem').run()
            } else {
              editor.chain().focus().indent().run()
            }
            break
          case 'outdent':
            if (editor.isActive('listItem') && editor.can().liftListItem('listItem')) {
              editor.chain().focus().liftListItem('listItem').run()
            } else {
              editor.chain().focus().outdent().run()
            }
            break
          case 'undo':
            editor.commands.undo()
            break
          case 'redo':
            editor.commands.redo()
            break
        }
      } catch (error) {
        console.error('Editor command failed:', error)
      }
    },

    _bindExtendedToolbar(): void {
      const wrapper = this.$el

      // Tabellenbefehle per Custom-Event ($dispatch steigt bis zum Wrapper auf)
      wrapper.addEventListener('editor-table-cmd', (e) => {
        if (!editor || editor.isDestroyed) return
        const cmd = (e as CustomEvent<string>).detail
        try {
          switch (cmd) {
            case 'insertTable':
              editor.chain().focus().insertTable({ rows: 3, cols: 3, withHeaderRow: true }).run()
              break
            case 'addColumnBefore':
              editor.chain().focus().addColumnBefore().run()
              break
            case 'addColumnAfter':
              editor.chain().focus().addColumnAfter().run()
              break
            case 'addRowBefore':
              editor.chain().focus().addRowBefore().run()
              break
            case 'addRowAfter':
              editor.chain().focus().addRowAfter().run()
              break
            case 'deleteColumn':
              editor.chain().focus().deleteColumn().run()
              break
            case 'deleteRow':
              editor.chain().focus().deleteRow().run()
              break
            case 'deleteTable':
              editor.chain().focus().deleteTable().run()
              break
          }
        } catch (err) {
          console.error('Table command failed:', err)
        }
      })

      // Textfarbe per Custom-Event
      wrapper.addEventListener('editor-color-cmd', (e) => {
        if (!editor || editor.isDestroyed) return
        const color = (e as CustomEvent<string>).detail
        try {
          if (color) {
            editor.chain().focus().setColor(color).run()
          } else {
            editor.chain().focus().unsetColor().run()
          }
        } catch (err) {
          console.error('Color command failed:', err)
        }
      })

      // Bild einfügen aus dem Slash-Menü (Event vom Editor-Bundle auf window)
      window.addEventListener('slash-insert-image', () => {
        this.showImageModal = true
      })
    },

    insertImage(): void {
      if (!editor || !this.imageUrl.trim()) return
      try {
        editor
          .chain()
          .focus()
          .setImage({
            src: this.imageUrl.trim(),
            alt: this.imageAlt.trim() || undefined,
          })
          .run()
      } catch (err) {
        console.error('Image insert failed:', err)
      }
      this.showImageModal = false
      this.imageUrl = ''
      this.imageAlt = ''
    },

    getContent(): string {
      if (!editor) return ''
      return editor.getHTML()
    },

    setContent(html: string): void {
      if (!editor) return
      editor.commands.setContent(html)
    },

    /**
     * Speichern (Strg+S, Knopf, automatisch, vor dem Verlassen). Läuft schon ein Speichern, bekommen Aufrufer dessen
     * Ergebnis. true: Der Stand beim Aufruf ist gesichert (mit Verbindung: Yjs hat ihn bestätigt und Titel, Dokumenttyp
     * und Briefpapier sind per POST gespeichert).
     */
    save(force = false): Promise<boolean> {
      if (!editor) return Promise.resolve(false)
      if (speicherLauf) return speicherLauf
      speicherLauf = this._speichern(force).finally(() => {
        speicherLauf = null
      })
      return speicherLauf
    },

    async _speichern(force: boolean): Promise<boolean> {
      if (wiederholTimer) {
        window.clearTimeout(wiederholTimer)
        wiederholTimer = null
      }
      this.saving = true
      try {
        // Mit Kollaborationsverbindung sichert Yjs den Text: erst den gemeinsamen Stand sichern und auf die
        // Bestätigung warten. Per POST gehen dann nur Titel, Dokumenttyp und Briefpapier (#1018). Ein POST mit dem
        // Text forderte alle Fenster – auch dieses – zum Neuladen auf, sobald er vom gespeicherten Stand abwich.
        let mitText = true
        // Der Text ist zu groß für die Verbindung: Wiederholen hilft nicht. Titel, Dokumenttyp und Briefpapier gehen
        // trotzdem per POST; der Text bleibt „Nicht gespeichert“, und das Ergebnis ist false
        let textZuGross = false
        if (this._anfangsstandOffen) {
          // Vor dem Anfangsstand enthält der Editor keine Eingabe, nur Geladenes (oft nichts): Der Text bleibt, wie er
          // gespeichert ist. Titel, Dokumenttyp und Briefpapier gehen trotzdem (#1018).
          mitText = false
        } else if (this._verbunden() && this.collabFlush) {
          const ergebnis = await this.collabFlush()
          if (ergebnis === 'gesichert') {
            mitText = false
          } else if (ergebnis === 'zu_gross' && this._verbunden()) {
            // Gerade abgelehnt, weil zu groß; ein kleinerer Stand ohne Bestätigung ist dagegen eine Störung
            mitText = false
            textZuGross = true
          } else if (this._verbunden()) {
            // Verbunden, aber keine Bestätigung in der Zeit: nicht per POST überschreiben, später erneut versuchen
            this._speichernWiederholen('stoerung', force)
            return false
          }
          // Verbindung inzwischen weg: wie ohne Verbindung per POST, mit dem Stand, von dem wir ausgehen
        }
        // Stand, den diese Anfrage sichert; spätere Eingaben bleiben „ungespeichert“
        const seq = this._changeSeq
        const metaSeq = this._metaSeq
        if (!mitText && metaSeq === this._metaSavedSeq) {
          return this._gelungen(textZuGross)
        }

        // Mit und ohne Verbindung nur die Felder schicken, die sich seit dem letzten Sichern in diesem Fenster
        // geändert haben: Titel, Dokumenttyp und Briefpapier laufen nicht über Yjs, andere Fenster kennen deren
        // Änderungen erst nach dem Neuladen. Sonst setzte ein anderes Fenster beim Wechsel des Briefpapiers oder beim
        // Sichern des Textes den neuen Titel zurück. Felder eines Versuchs ohne Bestätigung gehen in jedem Fall mit:
        // Der Server kann sie geschrieben haben, auch wenn sie inzwischen wieder auf dem alten Wert stehen (#1018).
        const metaWerte: MetaWerte = {
          title: this.title,
          document_type_id: this.documentTypeId,
          letterhead_id: this.letterheadId,
        }
        const metaFelder = (Object.keys(metaWerte) as Array<keyof MetaWerte>).filter(
          (feld) => metaOffen.has(feld) || metaWerte[feld] !== metaGesichert[feld],
        )
        if (!mitText && !metaFelder.length) {
          // Zurückgeändert: nichts zu senden
          this._metaSavedSeq = metaSeq
          return this._gelungen(textZuGross)
        }

        const formData = new FormData()
        // Token aus dem Cookie: Nach einer neuen Anmeldung in einem anderen Tab ist nur das Cookie aktuell
        formData.append('csrfmiddlewaretoken', csrfTokenAktuell())
        formData.append('action', 'save')
        // Ohne „content“ lässt der Server Text und Kollaborationsstand unberührt (#1018)
        if (mitText) formData.append('content', this.getContent())
        formData.append('motion_type', this.motionType)
        for (const feld of metaFelder) formData.append(feld, metaWerte[feld])
        // Ohne Kollaborationsverbindung den Stand mitschicken, von dem wir ausgehen:
        // Der Server überschreibt dann keinen neueren Stand still (#184). Kam ein
        // gestörter Versuch doch an, ist die Wiederholung kein Konflikt (gleicher Inhalt).
        if (mitText && this.contentHash) formData.append('base_content_hash', this.contentHash)
        if (force) formData.append('force', '1')

        let antwort: SpeicherAntwort
        for (let versuch = 1; ; versuch += 1) {
          // Stand von Titel, Dokumenttyp und Briefpapier, von dem dieser Versuch ausgeht (#1199)
          if (metaFelder.length && metaVersion !== null) formData.set('meta_version', String(metaVersion))
          try {
            const zeitlimit = typeof AbortSignal.timeout === 'function' ? AbortSignal.timeout(ZEITLIMIT_MS) : undefined
            const response = await fetch(window.location.href, {
              method: 'POST',
              headers: { 'X-Requested-With': 'XMLHttpRequest' },
              body: formData,
              credentials: 'same-origin',
              ...(zeitlimit ? { signal: zeitlimit } : {}),
            })
            antwort = await speicherAntwort(response)
          } catch (error) {
            console.error('Save error:', error)
            antwort = { art: 'stoerung' }
          }
          // Überholt: Der Server hat nichts geschrieben und nennt seinen Stand. Entweder kam der eigene abgebrochene
          // Versuch doch an, oder ein anderes Fenster hat gespeichert. Dieser Versuch trägt die aktuellen Werte und
          // geht mit dem Stand des Servers sofort noch einmal (#1199).
          if (antwort.art !== 'ueberholt') break
          if (typeof antwort.daten.meta_version === 'number') metaVersion = antwort.daten.meta_version
          if (versuch >= VERSUCHE_BEI_UEBERHOLT) break
        }

        if (antwort.art === 'ok') {
          if (typeof antwort.daten.meta_version === 'number') metaVersion = antwort.daten.meta_version
          if (!this._gelungen(textZuGross)) {
            this._metaSavedSeq = metaSeq
            metaGesichert = { ...metaGesichert, ...metaWerte }
            for (const feld of metaFelder) metaOffen.delete(feld)
            return false
          }
          this._metaSavedSeq = metaSeq
          metaGesichert = { ...metaGesichert, ...metaWerte }
          for (const feld of metaFelder) metaOffen.delete(feld)
          if (mitText) {
            this._savedSeq = seq
            if (typeof antwort.daten.content_hash === 'string') this.contentHash = antwort.daten.content_hash
            // Ohne Verbindung per POST gesichert: Ein früherer Größenfehler der Verbindung gilt nicht mehr
            if (this._zuGross && !this.hasUnsavedChanges()) {
              this._zuGross = false
              this.saveError = false
            }
          }
          if (this._sitzungBeendet && !this.hasUnsavedChanges()) {
            // Nach dem Ende der Anmeldung ohne Verbindung gesichert: neu laden, damit die Zusammenarbeit wieder steht.
            // Wer in der kurzen Wartezeit weiterschreibt, behält die Eingabe: Dann sichert erst der nächste Lauf, und
            // die Rückfrage beim Verlassen gilt bis unmittelbar vor dem Neuladen.
            window.setTimeout(() => {
              if (!this._sitzungBeendet) return
              if (this.hasUnsavedChanges()) {
                void this.save()
                return
              }
              this._sitzungBeendet = false
              this.leaveIntentionally()
              window.location.reload()
            }, 800)
          }
          return true
        }
        // Ohne Bestätigung ist offen, ob der Server die Felder geschrieben hat (Zeitüberschreitung nach dem Speichern)
        for (const feld of metaFelder) metaOffen.add(feld)
        if (antwort.art === 'konflikt') {
          this.saveConflict = true
          this.saveError = true
          this.speicherStoerung = ''
          showToast(antwort.daten.message || 'Das Dokument wurde inzwischen an anderer Stelle geändert.', 'warning')
        } else if (antwort.art === 'ueberholt') {
          // Mehrmals hintereinander überholt (andere Fenster speichern gerade): später erneut, wie bei einer Störung
          this._speichernWiederholen('stoerung', force)
        } else if (
          antwort.art === 'stoerung' ||
          antwort.art === 'anmeldung' ||
          (antwort.art === 'server' && serverfehler + 1 < VERSUCHE_BEI_500)
        ) {
          this._speichernWiederholen(antwort.art, force)
        } else {
          this.saveError = true
          this.speicherStoerung = ''
          speicherVersuche = 0
          serverfehler = 0
        }
        return false
      } finally {
        this.saving = false
      }
    },

    /**
     * Speichern ist gelungen. War der Text zu groß für die Verbindung, gilt das nur für Titel, Dokumenttyp und
     * Briefpapier: Der Text bleibt „Nicht gespeichert“, das Ergebnis ist false.
     */
    _gelungen(textZuGross: boolean): boolean {
      this._gespeichertMelden()
      // Auch ein neuerer Stand, der während des Wartens auf die Bestätigung zu groß war, bleibt „Nicht gespeichert“,
      // und das Ergebnis ist false: Verlassen und Neuladen fragen dann nach
      if (!textZuGross && !this._zuGross) return true
      this.saveError = true
      return false
    },

    /** Speichern ist gelungen: Anzeige und Wiederholungszähler zurücksetzen */
    _gespeichertMelden(): void {
      this.lastSaved = new Date().toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' })
      this.saveError = false
      this.saveConflict = false
      this.speicherStoerung = ''
      speicherVersuche = 0
      serverfehler = 0
    },

    /** Eingabe behalten und später erneut senden (#927-Muster); jeder Versuch schickt den dann aktuellen Stand */
    _speichernWiederholen(art: 'stoerung' | 'anmeldung' | 'server', force: boolean): void {
      this.saveError = true
      speicherVersuche += 1
      if (art === 'server') serverfehler += 1
      this.speicherStoerung = art === 'anmeldung' ? 'anmeldung' : art === 'server' ? 'server' : 'verbindung'
      const basis =
        art === 'anmeldung'
          ? ANMELDUNG_WARTEZEIT_MS
          : WARTEZEITEN_MS[Math.min(speicherVersuche - 1, WARTEZEITEN_MS.length - 1)]
      // Etwas Streuung, damit nach einem Neustart nicht alle offenen Seiten im selben Moment senden
      const wartezeit = Math.round(basis * (0.85 + Math.random() * 0.3))
      wiederholTimer = window.setTimeout(() => {
        wiederholTimer = null
        void this.save(force)
      }, wartezeit)
    },

    /** Wartet ein Speicherversuch (Störung, Anmeldung), jetzt senden: wieder online, Seite wieder im Vordergrund */
    speichernNachholen(): void {
      if (wiederholTimer && !this.saving) void this.save()
    },

    autoSave(): void {
      // Mit Kollaborationsverbindung sichert der Server den Text (yjs_save inkl. HTML und gedrosselte Revisionen).
      // Titel, Dokumenttyp und Briefpapier laufen nicht über Yjs und gehen per POST (#1018).
      if (this._verbunden()) {
        if (this._metaUngesichert() && !this.saving) void this.save()
        return
      }
      // Nach einem Konflikt nicht blind weiterversuchen: Die Person entscheidet
      // über "Neu laden" oder "Trotzdem speichern" (#184).
      if (this.saveConflict) return
      // Ohne Änderung keine Anfrage: spart Revisionen und Last (#185)
      if (!this.hasUnsavedChanges()) return
      if (!this.saving && editor) void this.save()
    },

    /** Steht die Kollaborationsverbindung? */
    _verbunden(): boolean {
      return this.collabEnabled && this.collabStatus === 'connected'
    },

    /** Liegen seit dem letzten erfolgreichen Speichern Änderungen vor (Text oder Titel, Dokumenttyp, Briefpapier)? */
    hasUnsavedChanges(): boolean {
      return this._changeSeq !== this._savedSeq || this._metaUngesichert()
    },

    _metaUngesichert(): boolean {
      return this._metaSeq !== this._metaSavedSeq
    },

    /**
     * Anzeige „Gespeichert“: Titel, Dokumenttyp und Briefpapier sind per POST gesichert und der Text ist gespeichert
     * oder läuft über die Verbindung (Yjs sichert laufend).
     */
    get standGesichert(): boolean {
      return !this._metaUngesichert() && (this._changeSeq === this._savedSeq || this._verbunden())
    },

    _markChanged(): void {
      this._changeSeq += 1
    },

    /** Titel, Dokumenttyp oder Briefpapier geändert: mit Verbindung bald per POST sichern (ohne: automatisch) */
    _metaGeaendert(): void {
      this._metaSeq += 1
      if (metaTimer) window.clearTimeout(metaTimer)
      metaTimer = window.setTimeout(() => {
        metaTimer = null
        if (this._verbunden() && this._metaUngesichert()) void this.save()
      }, 1500)
    },

    /** Vor gewollter Navigation aufrufen: Die Rückfrage gilt nur für unbeabsichtigtes Verlassen. */
    leaveIntentionally(): void {
      this._leavingIntentionally = true
    },

    /**
     * Den Editor über einen Link verlassen (Menüs, Kopf, Seitenleisten, „Bei der Verwaltung einreichen“ mit
     * vorbelegten Feldern): erst sichern, dann ohne Rückfrage gehen. Mit Kollaborationsverbindung speichert der Server
     * sonst nur alle zehn Sekunden; die Zielseite hätte den letzten Satz nicht, und der Browser fragte „Website
     * verlassen?“. Lässt sich nicht sichern, entscheidet die Person, ob sie trotzdem geht.
     * Im Fenster der Sitzungsvorbereitung (eingebettet, #1881) öffnet das Ziel eine neue Registerkarte: Im Rahmen ließe
     * sich die Zielseite nicht anzeigen, und der Editor bleibt mit seinem Stand offen (er speichert weiter selbst).
     */
    async sichernUndGehen(ziel: string): Promise<void> {
      if (window.self !== window.top) {
        window.open(ziel, '_blank', 'noopener')
        return
      }
      if (!(await this._vorNeuladenSichern(null))) {
        const trotzdem = await confirmAction({
          title: 'Änderungen nicht gespeichert',
          message:
            'Ihre letzten Änderungen ließen sich gerade nicht speichern. Wenn Sie die Seite jetzt verlassen, gehen sie verloren.',
          confirmText: 'Trotzdem verlassen',
          variant: 'danger',
        })
        if (!trotzdem) return
      }
      this.leaveIntentionally()
      window.location.href = ziel
    },

    /** „Herunterladen“ (PDF, Word, ODT, Markdown, Text): erst sichern, dann laden, ohne die Seite zu verlassen (#1018) */
    async herunterladen(url: string): Promise<void> {
      this.menueSchliessen()
      const gesichert = await this._vorNeuladenSichern(
        'Ihre Änderungen ließen sich nicht speichern. Die Datei wurde nicht erstellt.',
      )
      if (!gesichert) return
      const link = document.createElement('a')
      link.href = url
      link.download = ''
      link.hidden = true
      link.dataset.ohneSichern = ''
      document.body.appendChild(link)
      link.click()
      link.remove()
    },

    /** „Vorschau (PDF)“: erst sichern, dann den gespeicherten Stand in einer neuen Registerkarte anzeigen (#1018) */
    async vorschauOeffnen(url: string): Promise<void> {
      this.menueSchliessen()
      // Die Registerkarte sofort öffnen: Nach dem Warten aufs Sichern ließe der Browser sie sonst nicht mehr zu
      const fenster = window.open('', '_blank')
      if (fenster) fenster.opener = null
      const gesichert = await this._vorNeuladenSichern(
        'Ihre Änderungen ließen sich nicht speichern. Die Vorschau wurde deshalb nicht geöffnet.',
      )
      if (!gesichert) {
        fenster?.close()
        return
      }
      if (fenster) fenster.location.href = url
      else window.open(url, '_blank', 'noopener')
    },

    /** Konflikt (#184): den eigenen Stand bewusst über den neueren schreiben. */
    async saveOverwrite(): Promise<void> {
      if (speicherLauf) await speicherLauf
      await this.save(true)
    },

    /** Konflikt (#184): den neueren Stand vom Server holen; eigene Änderungen gehen verloren. */
    reloadFromServer(): void {
      // Die Person verwirft ihre Änderungen bewusst – keine zusätzliche Rückfrage
      this.leaveIntentionally()
      window.location.reload()
    },

    setDocumentType(id: string, name: string): void {
      this.documentTypeId = id
      this.documentTypeName = name
      this._metaGeaendert()
    },

    setLetterhead(id: string, name: string): void {
      this.letterheadId = id
      this.letterheadName = name
      this._metaGeaendert()
      if (this.ansicht === 'neu') {
        // Neuer Editor: Seiten, Ränder, Schrift und Briefpapier kommen aus der Satz-Kette
        this._satzAnwenden()
        return
      }

      // Briefkopf-Hintergrund neu rendern
      const container = document.getElementById('editor-container')
      if (!container) return

      // Vorhandenes Canvas und HTML-Vorschau entfernen
      const existingCanvas = container.querySelector('.letterhead-canvas')
      if (existingCanvas) existingCanvas.remove()
      this._removeGeneratedLetterhead(container)

      // Editor-Padding + Schrift auf Standard zurücksetzen (WYSIWYG-Fallback)
      const tiptapEl = container.querySelector<HTMLElement>('.tiptap')
      if (tiptapEl) {
        tiptapEl.style.padding = '30mm 25mm 25mm 25mm'
        tiptapEl.style.fontFamily = 'Arial, Helvetica, sans-serif'
        tiptapEl.style.fontSize = '11pt'
      }

      if (!id) return // "Kein Briefpapier" gewählt

      const lhData = this.letterheadsData.find((lh) => lh.id === id)
      if (!lhData) return

      // Schrift aus dem Briefkopf anwenden (WYSIWYG = Export)
      if (tiptapEl) {
        if (lhData.font_family) {
          tiptapEl.style.fontFamily = `"${lhData.font_family}", Arial, Helvetica, sans-serif`
        }
        if (lhData.font_size) {
          tiptapEl.style.fontSize = `${lhData.font_size}pt`
        }
        // Ränder direkt setzen — auch wenn keine Vorschau geladen werden kann
        tiptapEl.style.padding = `${lhData.margin_top}mm ${lhData.margin_right}mm ${lhData.margin_bottom}mm ${lhData.margin_left}mm`
      }

      const margins: LetterheadMargins = {
        top: lhData.margin_top,
        right: lhData.margin_right,
        bottom: lhData.margin_bottom,
        left: lhData.margin_left,
      }

      if (lhData.kind === 'generated') {
        // Generierter Briefkopf: HTML-Vorschau statt pdfjs-Overlay
        void this._renderGeneratedLetterhead(lhData.preview_url, margins)
        return
      }

      const MandariEditor = window.MandariEditor
      if (!MandariEditor?.renderLetterhead) return

      void MandariEditor.renderLetterhead({
        pdfUrl: lhData.pdf_url,
        container: container,
        opacity: 0.25,
        margins,
      })
    },

    async _renderGeneratedLetterhead(previewUrl: string, margins: LetterheadMargins): Promise<void> {
      const container = document.getElementById('editor-container')
      if (!container || !previewUrl) return

      this._removeGeneratedLetterhead(container)

      try {
        const response = await fetch(previewUrl)
        if (!response.ok) return
        const html = await response.text()

        const wrapper = document.createElement('div')
        wrapper.className = 'letterhead-html-preview'
        wrapper.style.padding = `12mm ${margins.right}mm 0 ${margins.left}mm`
        wrapper.innerHTML = html
        container.insertBefore(wrapper, container.firstChild)

        // Inhalt rückt unter den Briefkopf: oberes Padding reduzieren
        const tiptapEl = container.querySelector<HTMLElement>('.tiptap')
        if (tiptapEl) {
          tiptapEl.style.padding = `6mm ${margins.right}mm ${margins.bottom}mm ${margins.left}mm`
        }
      } catch {
        // Vorschau ist optional — Fehler still ignorieren
      }
    },

    _removeGeneratedLetterhead(container: Element): void {
      const existing = container.querySelector('.letterhead-html-preview')
      if (existing) existing.remove()
    },

    async changeStatus(newStatus: string): Promise<void> {
      // Nach dem Wechsel lädt die Seite neu, und ein gesperrter Status nimmt keine Eingaben mehr an: vorher sichern
      // (mit Verbindung den gemeinsamen Stand über Yjs, #1018), sonst fehlten die letzten Eingaben in der Fassung
      if (!(await this._vorNeuladenSichern())) return
      this._eigenerStatuswechsel = true
      try {
        const response = await fetch(config.urls.status, {
          method: 'POST',
          headers: formHeaders(),
          // Kennung dieses Fensters: Der Server fordert es nicht zum Neuladen auf, es lädt selbst neu (#1018)
          body: new URLSearchParams({ status: newStatus, fenster: fensterId }),
        })
        const data: JsonResponse = await response.json()
        if (data.success) {
          this.leaveIntentionally()
          location.reload()
        } else {
          showToast('Fehler: ' + (data.error || 'Unbekannter Fehler'), 'error')
        }
      } catch {
        showToast('Fehler beim Statuswechsel', 'error')
      } finally {
        if (!this._leavingIntentionally) this._statuswechselBeendet()
      }
    },

    /** Eigener Statuswechsel ohne Neuladen beendet: eine inzwischen vorgemerkte Aufforderung jetzt befolgen */
    _statuswechselBeendet(): void {
      this._eigenerStatuswechsel = false
      if (!this._neuladenVorgemerkt) return
      showToast('Der Stand des Dokuments hat sich geändert — die Seite wird neu geladen.', 'info')
      this.leaveIntentionally()
      window.setTimeout(() => window.location.reload(), 800)
    },

    async confirmDelete(): Promise<void> {
      const ok = await confirmAction({
        title: 'Dokument löschen',
        message: 'Möchten Sie dieses Dokument wirklich löschen? Es wird für 30 Tage im Papierkorb aufbewahrt.',
        confirmText: 'Löschen',
        variant: 'danger',
      })
      if (!ok) return

      const formData = new FormData()
      formData.append('csrfmiddlewaretoken', csrfToken())
      formData.append('action', 'delete')

      try {
        const response = await fetch(window.location.href, {
          method: 'POST',
          headers: { 'X-Requested-With': 'XMLHttpRequest' },
          body: formData,
        })
        const data: JsonResponse = await response.json()
        if (data.success) {
          this.leaveIntentionally()
          navigateTo(config.urls.documents)
        } else {
          showToast('Fehler beim Loeschen: ' + (data.error || 'Unbekannter Fehler'), 'error')
        }
      } catch {
        showToast('Fehler beim Loeschen des Dokuments.', 'error')
      }
    },

    sendMessage(): void {
      if (!this.userMessage.trim() || this.aiLoading) return
      const msg = this.userMessage.trim()
      this.chatMessages.push({ role: 'user', content: escapeHtml(msg) })
      this.userMessage = ''
      void this.aiAction(this.kiRatsdaten ? 'ratsdaten' : 'chat', msg)
    },

    async aiAction(action: string, instruction = ''): Promise<void> {
      this.aiLoading = true
      void this.$nextTick(() => {
        const container = this.$refs.chatMessages
        if (container) container.scrollTop = container.scrollHeight
      })

      // Vorschläge (alles außer dem Chat) gelten für die markierte Stelle: Nur sie geht an die KI, und nur
      // sie wird beim Übernehmen ersetzt. Ohne Markierung liest die KI den ganzen Text wie bisher, ihr
      // Vorschlag lässt sich dann aber nicht übernehmen (nie das ganze Dokument ersetzen, Teil von #856).
      // Recherche in den Ratsdaten (#1488, Schritt 3): An den KI-Dienst geht nur die Frage, weder das Dokument noch
      // die Markierung noch der bisherige Verlauf
      const recherche = action === 'ratsdaten'
      const isSuggestion = action !== 'chat' && !recherche
      const target = editor && !recherche ? captureAiTarget(editor) : null
      const text = recherche ? '' : isSuggestion && target ? target.text : editor ? this.getContent() : ''
      const selectedText = target ? target.text : ''
      let targetUsed = false
      const historyPayload = recherche
        ? []
        : this.chatMessages
            .filter((m) => m.role === 'user' || m.role === 'ai')
            .slice(-8)
            .map((m) => ({
              role: m.role === 'ai' ? 'assistant' : 'user',
              content: String(m.content || '')
                .replace(/<[^>]+>/g, ' ')
                .replace(/\s+/g, ' ')
                .trim(),
            }))

      try {
        const response = await fetch(config.urls.ai, {
          method: 'POST',
          headers: formHeaders(),
          body: new URLSearchParams({
            action: action,
            text: text,
            instruction: instruction,
            motion_type: this.motionType,
            selected_text: selectedText,
            history: JSON.stringify(historyPayload),
          }),
        })

        const data: JsonResponse = await response.json()
        if (data.success) {
          // Kontingent-Anzeige aktualisieren
          if (data.quota) {
            this.aiQuotaLimit = data.quota.limit === undefined ? this.aiQuotaLimit : data.quota.limit
            this.aiQuotaUsed = data.quota.used === undefined ? this.aiQuotaUsed : data.quota.used
          }
          let content = ''
          let hasAction = false
          let actionContent: string | null = null
          let targetId: number | null = null
          let hint = ''

          if (recherche) {
            // Vom Server gerendert und maskiert wie jede Seite (partials/_ki_ratsdaten.html); Fußnoten, Belegprüfung
            // und Verzeichnis brauchen ihre Klassen, die bereinigeKiHtml entfernen würde
            if (data.html) {
              this.chatMessages.push({
                role: 'ai',
                content: String(data.html),
                einfuegen: data.einfuegen ? String(data.einfuegen) : null,
                kopiertext: data.text ? String(data.text) : '',
                vorschlag: data.vorschlag ? String(data.vorschlag) : null,
                notiz: data.notiz ? String(data.notiz) : '',
              })
            } else {
              this.chatMessages.push({ role: 'ai', content: escapeHtml(String(data.hinweis || 'Keine Antwort.')) })
            }
          } else if (data.content) {
            content = bereinigeKiHtml(String(data.content).replace(/\n/g, '<br>'))
            actionContent = data.content
            if (isSuggestion && target) {
              hasAction = true
              targetId = ++aiTargetSeq
              aiTargets.set(targetId, target)
              targetUsed = true
            } else if (isSuggestion) {
              hint = 'Zum Übernehmen markieren Sie die Stelle im Text und wählen die Aktion erneut.'
            }
          }
          if (Array.isArray(data.suggestions) && data.suggestions.length > 0) {
            content += '<ul class="mt-2 space-y-1">'
            for (const s of data.suggestions) {
              content += `<li class="text-sm">${escapeHtml(String(s))}</li>`
            }
            content += '</ul>'
          }
          if (!recherche) {
            if (!content) content = 'Keine Vorschlaege verfuegbar.'
            this.chatMessages.push({ role: 'ai', content, hasAction, actionContent, targetId, hint })
          }
        } else {
          this.chatMessages.push({
            role: 'ai',
            content:
              'Entschuldigung, es ist ein Fehler aufgetreten: ' +
              escapeHtml(String(data.error || 'Unbekannter Fehler')),
          })
        }
      } catch {
        this.chatMessages.push({
          role: 'ai',
          content: 'Entschuldigung, die Verbindung zum KI-Service ist fehlgeschlagen.',
        })
      }

      // Stelle ohne übernehmbaren Vorschlag (Fehler, Chat, leere Antwort) nicht weiter verfolgen
      if (target && !targetUsed) target.release()

      this.aiLoading = false
      void this.$nextTick(() => {
        const container = this.$refs.chatMessages
        if (container) container.scrollTop = container.scrollHeight
      })
    },

    applyAiContent(content: string | null | undefined, targetId: number | null = null): void {
      const target = targetId === null ? undefined : aiTargets.get(targetId)
      if (!content || !editor || !target) {
        showToast(
          'Dieser Vorschlag lässt sich nicht mehr übernehmen. Markieren Sie die Stelle und fragen Sie erneut.',
          'warning',
        )
        return
      }
      // Original ist nur die markierte Stelle (Text), nicht das ganze Dokument
      this.aiOriginalContent = escapeHtml(target.text).replace(/\n/g, '<br>')
      // Vorschau per x-html: nur bereinigt (frontend/js/ki-ausgabe.ts)
      this.aiPreviewContent = bereinigeKiHtml(content)
      this.aiPreviewTargetId = targetId
      this.previewMode = 'suggested'
      this.aiPreviewActive = true
    },

    /**
     * Antwort der Recherche als Änderungsvorschlag der KI an der markierten Stelle (#1488, wie jedes KI-Ergebnis seit
     * #1584): eine Fassung in einem Absatz mit Fußnoten und Quellen, die Zeile „Belegprüfung“ als Notiz. Markiert wird
     * erst jetzt; die Markierung ging nie an den KI-Dienst.
     */
    async kiBelegAlsVorschlag(index: number): Promise<void> {
      const nachricht = this.chatMessages[index]
      if (!nachricht?.vorschlag || !editor || editor.isDestroyed) return
      const target = captureAiTarget(editor)
      if (!target) {
        showToast(
          'Markieren Sie die Stelle, an der die Antwort stehen soll, und wählen Sie dann „Als Vorschlag“.',
          'info',
        )
        return
      }
      try {
        if (await this._kiAlsVorschlag(target, escapeHtml(nachricht.vorschlag), nachricht.notiz ?? '')) {
          nachricht.vorschlag = null
          nachricht.einfuegen = null
          this.chatMessages.push({
            role: 'ai',
            content: 'Der Vorschlag steht jetzt am Rand und wartet auf Ihre Entscheidung.',
          })
        }
      } finally {
        target.release()
      }
    },

    /**
     * Antwort der Recherche an der Schreibmarke einfügen: Absätze mit Fußnoten [1] und Quellenverzeichnis (#1488;
     * im neuen Editor „Direkt übernehmen“). Nur im Modus „Bearbeiten“; sonst bleiben Vorschlag und Kopieren.
     */
    kiBelegEinfuegen(index: number): void {
      const nachricht = this.chatMessages[index]
      if (!nachricht?.einfuegen || !editor || editor.isDestroyed) return
      if (!editor.isEditable) {
        showToast('Übernehmen geht nur beim Bearbeiten. Sie können die Antwort kopieren.', 'info')
        return
      }
      // An der Schreibmarke: Eine Markierung (etwa für „Als Vorschlag“) wird nicht überschrieben
      const ende = editor.state.selection.to
      editor.chain().focus().setTextSelection(ende).insertContent(bereinigeKiHtml(nachricht.einfuegen)).run()
      nachricht.einfuegen = null
      nachricht.vorschlag = null
      this.chatMessages.push({ role: 'ai', content: 'Die Antwort steht mit Quellenverzeichnis an der Schreibmarke.' })
    },

    /** Antwort der Recherche als Text mit Quellen in die Zwischenablage */
    async kiBelegKopieren(index: number): Promise<void> {
      const text = this.chatMessages[index]?.kopiertext
      if (!text) return
      try {
        await navigator.clipboard.writeText(text)
        showToast('Antwort mit Quellen kopiert.', 'success')
      } catch {
        showToast('Kopieren war nicht möglich.', 'error')
      }
    },

    closeAiPreview(): void {
      this.aiPreviewActive = false
      this.aiPreviewContent = ''
      this.aiOriginalContent = ''
      this.aiPreviewTargetId = null
      this.previewMode = 'suggested'
    },

    /** Vorschlag verwerfen: Nachricht entfernen, Stelle nicht weiter verfolgen */
    discardAiMessage(index: number): void {
      const message = this.chatMessages[index]
      if (!message) return
      if (message.targetId != null) {
        aiTargets.get(message.targetId)?.release()
        aiTargets.delete(message.targetId)
      }
      this.chatMessages.splice(index, 1)
    },

    /**
     * Vorschlag nur an der markierten Stelle einsetzen (nie das ganze Dokument). Hat jemand die Stelle
     * inzwischen geändert, bleibt alles, wie es ist, und der Vorschlag lässt sich neu anfragen.
     */
    applyAiPreview(): void {
      const targetId = this.aiPreviewTargetId
      const target = targetId === null ? undefined : aiTargets.get(targetId)
      if (!this.aiPreviewContent || !editor || !target || targetId === null) {
        this.closeAiPreview()
        return
      }
      let result: ReturnType<typeof applyAiSuggestion> = 'failed'
      try {
        result = applyAiSuggestion(editor, target, this.aiPreviewContent)
      } catch (error) {
        console.error('KI-Vorschlag konnte nicht eingesetzt werden:', error)
      }
      if (result === 'applied') {
        aiTargets.delete(targetId)
        for (const message of this.chatMessages) {
          if (message.targetId === targetId) message.hasAction = false
        }
        this.chatMessages.push({ role: 'ai', content: 'Der Vorschlag wurde an der markierten Stelle übernommen.' })
      } else {
        const text =
          result === 'changed'
            ? 'Die markierte Stelle wurde inzwischen geändert. Der Vorschlag wurde nicht übernommen.'
            : 'Der Vorschlag ließ sich nicht einsetzen, ohne anderen Text zu ändern. Es wurde nichts übernommen.'
        showToast(text, 'warning')
        this.chatMessages.push({ role: 'ai', content: text })
      }
      this.closeAiPreview()
    },

    /**
     * Vor dem Schließen des Editorfensters der Sitzungsvorbereitung (Redebeitrag als Dokument, #1881): ein laufendes
     * Speichern abwarten, danach den aktuellen Stand sichern. true nur, wenn er gesichert ist; ohne eigenen Hinweis,
     * das Fenster meldet selbst.
     */
    vorDemSchliessenSichern(): Promise<boolean> {
      return this._vorNeuladenSichern(null)
    },

    /**
     * Vor einem Neuladen oder Verlassen sichern (Statuswechsel, Seitenleiste, Links, Teilen, Herunterladen): mit
     * Kollaborationsverbindung den gemeinsamen Stand über Yjs und Titel, Dokumenttyp und Briefpapier per POST, ohne
     * Verbindung den Text und diese Felder per POST, jeweils nur die geänderten (#1018). false: nicht gesichert, der
     * Schritt soll unterbleiben; ``meldung`` erscheint dann als Hinweis (null: keiner, der Aufrufer fragt selbst).
     */
    async _vorNeuladenSichern(
      meldung: string | null = 'Ihre Änderungen ließen sich nicht speichern. Der Schritt wurde nicht ausgeführt.',
    ): Promise<boolean> {
      if (!editor) return true
      if (metaTimer) {
        window.clearTimeout(metaTimer)
        metaTimer = null
      }
      // Ein laufendes Speichern abwarten; danach mit dem aktuellen Stand noch einmal
      if (speicherLauf) await speicherLauf
      const verbunden = this._verbunden()
      if (!verbunden && !this.hasUnsavedChanges()) return true
      const ok = await this.save()
      // Mit Verbindung entscheidet die Bestätigung des Servers: Eingaben anderer zählen bis zum nächsten bestätigten
      // Stand als „ungesichert“, die sichern deren Fenster. Ohne Verbindung muss alles gesichert sein.
      const gesichert = verbunden ? ok || !this.hasUnsavedChanges() : ok && !this.hasUnsavedChanges()
      if (!gesichert && meldung) showToast(meldung, 'error')
      return gesichert
    },

    /** Nach einer Antwort mit HX-Refresh: erst sichern, dann ohne Rückfrage neu laden (#1018) */
    async _sichernUndNeuLaden(): Promise<void> {
      const gesichert = await this._vorNeuladenSichern(
        'Die Änderung ist gespeichert, Ihre letzten Eingaben im Text aber nicht. Die Seite wird deshalb nicht neu geladen.',
      )
      if (!gesichert) return
      this.leaveIntentionally()
      window.location.reload()
    },

    // === Neuer Antragseditor (Teil von #856): Menüs, Rand, Gliederung, Ablauf ===

    /** Offene Inline-Kommentare für den Rand */
    get randKarten(): InlineComment[] {
      return this.inlineCommentsData.filter((c) => !c.is_resolved)
    },

    menueUmschalten(key: string): void {
      this.menue = this.menue === key ? '' : key
    },

    /**
     * Menü der Werkzeugleiste an seinem Knopf öffnen (fest über der Seite, nichts schneidet es ab). Per Tastatur
     * geöffnet, liegt der Fokus danach auf dem gewählten bzw. ersten Eintrag.
     */
    menueAmKnopf(key: string, event: MouseEvent): void {
      const knopf = event.currentTarget as HTMLElement | null
      if (this.menue === key || !knopf) {
        this.menue = ''
        return
      }
      const r = knopf.getBoundingClientRect()
      const rechts = r.left + r.width / 2 > window.innerWidth / 2
      // Am Handy rückt das Menü so weit zur anderen Seite, dass es seine volle Breite (22rem) bekommt
      const hoechstens = Math.max(8, window.innerWidth - 360)
      this.menuePos = rechts
        ? { top: r.bottom + 4, left: null, right: Math.min(hoechstens, Math.max(8, window.innerWidth - r.right)) }
        : { top: r.bottom + 4, left: Math.min(hoechstens, Math.max(8, r.left)), right: null }
      this.menue = key
      if (event.detail === 0) {
        void this.$nextTick(() => {
          const menu = document.querySelector<HTMLElement>(`[data-menue="${key}"]`)
          const ziel =
            menu?.querySelector<HTMLElement>('[aria-checked="true"]') ??
            menu?.querySelector<HTMLElement>('[role^="menuitem"], button')
          ziel?.focus()
        })
      }
    },

    /** Lage des Menüs als Objekt: Alpine führt es mit dem display von x-show zusammen (ein Text ersetzte es) */
    get menueStil(): Record<string, string> {
      const pos = this.menuePos
      const stil: Record<string, string> = {
        top: `${pos.top}px`,
        maxHeight: `calc(100dvh - ${Math.round(pos.top) + 16}px)`,
      }
      if (pos.left !== null) stil.left = `${pos.left}px`
      else stil.right = `${pos.right ?? 8}px`
      return stil
    },

    // ---- Werkzeugleiste: Überlauf, Tastatur, Kurzinfos (Issue #1584) ----

    /** Breite beobachten und Gruppen, die nicht passen, nach Vorrang ins Menü „Mehr“ legen */
    werkzeugBeobachten(leiste: HTMLElement): void {
      const gruppen = leiste.querySelector<HTMLElement>('[data-wz-gruppen]')
      const rechts = leiste.querySelector<HTMLElement>('[data-wz-rechts]')
      if (!gruppen) return
      const breiten = new Map<string, { breite: number; vorrang: number }>()
      const messen = (): void => {
        for (const g of Array.from(gruppen.children) as HTMLElement[]) {
          const name = g.dataset.gruppe ?? ''
          if (g.offsetWidth > 0) {
            const abstand = Number.parseFloat(getComputedStyle(g).marginRight) || 0
            breiten.set(name, { breite: g.offsetWidth + abstand, vorrang: Number(g.dataset.vorrang ?? 9) })
          }
        }
        const stil = getComputedStyle(leiste)
        const innen = leiste.clientWidth - Number.parseFloat(stil.paddingLeft) - Number.parseFloat(stil.paddingRight)
        const platz = innen - (rechts?.offsetWidth ?? 0) - 16
        let summe = [...breiten.values()].reduce((a, b) => a + b.breite, 0)
        const verborgen: string[] = []
        const mehr = 44
        const ohneMenueleiste = !window.matchMedia(RAND_AB).matches
        if (summe > (ohneMenueleiste ? platz - mehr : platz)) {
          // Platz für „Mehr“ lassen, dann die Gruppen mit dem niedrigsten Vorrang zuerst auslagern
          const reihenfolge = [...breiten.entries()].sort((a, b) => b[1].vorrang - a[1].vorrang)
          for (const [name, wert] of reihenfolge) {
            if (summe <= platz - mehr) break
            verborgen.push(name)
            summe -= wert.breite
          }
        }
        if (verborgen.join() !== this.wzVerborgen.join()) this.wzVerborgen = verborgen
        this.wzMehr = ohneMenueleiste || verborgen.length > 0
        this._werkzeugTabstopp(leiste)
      }
      if (typeof ResizeObserver !== 'undefined') {
        new ResizeObserver(() => window.requestAnimationFrame(messen)).observe(leiste)
      }
      messen()
      // Alt+F10 springt in die Leiste (wie in gängigen Textverarbeitungen)
      document.addEventListener('keydown', (e: KeyboardEvent) => {
        if (e.altKey && e.key === 'F10') {
          e.preventDefault()
          leiste.querySelector<HTMLElement>('[tabindex="0"]')?.focus()
        }
      })
    },

    _werkzeugKnoepfe(leiste: HTMLElement): HTMLElement[] {
      return Array.from(leiste.querySelectorAll<HTMLElement>('button')).filter(
        (b) => !b.hasAttribute('disabled') && b.getClientRects().length > 0,
      )
    },

    /** Ein Tab-Halt je Leiste: der zuletzt fokussierte (sonst der erste) Knopf */
    _werkzeugTabstopp(leiste: HTMLElement, aktiv?: HTMLElement): void {
      const knoepfe = this._werkzeugKnoepfe(leiste)
      const ziel = aktiv ?? knoepfe.find((b) => b.tabIndex === 0) ?? knoepfe[0]
      for (const b of Array.from(leiste.querySelectorAll<HTMLElement>('button'))) b.tabIndex = b === ziel ? 0 : -1
    },

    werkzeugFokus(event: FocusEvent): void {
      const leiste = event.currentTarget as HTMLElement
      const knopf = (event.target as HTMLElement).closest('button')
      if (knopf && leiste.contains(knopf)) this._werkzeugTabstopp(leiste, knopf)
      if (knopf?.matches(':focus-visible')) this._tippFuer(knopf, 0)
    },

    /** Pfeiltasten wandern zwischen den Knöpfen, Pos1/Ende springen, Escape kehrt in den Text zurück */
    werkzeugTaste(event: KeyboardEvent): void {
      const leiste = event.currentTarget as HTMLElement
      const knopf = (event.target as HTMLElement).closest('button')
      if (!knopf) return
      if (event.key === 'Escape' && !this.menue) {
        event.preventDefault()
        editor?.commands.focus()
        return
      }
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
      const knoepfe = this._werkzeugKnoepfe(leiste)
      const index = knoepfe.indexOf(knopf)
      if (index < 0) return
      let ziel = index
      if (event.key === 'ArrowRight') ziel = (index + 1) % knoepfe.length
      else if (event.key === 'ArrowLeft') ziel = (index - 1 + knoepfe.length) % knoepfe.length
      else if (event.key === 'Home') ziel = 0
      else ziel = knoepfe.length - 1
      event.preventDefault()
      knoepfe[ziel].focus()
    },

    tippZeigen(event: MouseEvent): void {
      const knopf = (event.target as HTMLElement).closest<HTMLElement>('[data-tipp]')
      if (!knopf) return
      this._tippFuer(knopf, 350)
    },

    tippVerbergen(): void {
      window.clearTimeout(tippTimer)
      this.tipp = { text: '', kuerzel: '', stil: {} }
    },

    _tippFuer(knopf: HTMLElement, verzoegerung: number): void {
      window.clearTimeout(tippTimer)
      const text = knopf.dataset.tipp
      if (!text || this.menue) return
      tippTimer = window.setTimeout(() => {
        const r = knopf.getBoundingClientRect()
        const mitte = Math.min(window.innerWidth - 80, Math.max(80, r.left + r.width / 2))
        this.tipp = {
          text,
          kuerzel: knopf.dataset.kuerzel ?? '',
          stil: { top: `${Math.round(r.bottom + 6)}px`, left: `${Math.round(mitte)}px` },
        }
      }, verzoegerung)
    },

    get absatzformatName(): string {
      return ABSATZ_NAMEN[this.absatzformatWert] ?? 'Text'
    },

    menueSchliessen(): void {
      this.menue = ''
    },

    // ---------- Ausdrücke aus dem Template (CSP-Build von Alpine: ein Ausdruck je Handler, #172) ----------
    /** Menüpunkt: Menü schließen, dann eine Methode des Editors aufrufen (`@click="ausMenue('save')"`) */
    ausMenue(methode: string, ...argumente: unknown[]): void {
      this.menueSchliessen()
      const ziel = (this as unknown as Record<string, unknown>)[methode]
      if (typeof ziel === 'function') ziel.apply(this, argumente)
      else console.error(`Alpine Expression Error: ${methode} is not defined (ausMenue)`)
    },

    /** Menüpunkt: Menü schließen und ein Feld setzen (Dialog öffnen, Dunkelmodus des Rahmens) */
    ausMenueSetzen(feld: string, wert: unknown): void {
      this.menueSchliessen()
      ;(this as unknown as Record<string, unknown>)[feld] = wert
    },

    /** Menüpunkt: Menü schließen und einen Befehl an den Editor senden (Farbe, Tabelle) */
    ausMenueMelden(name: string, detail?: unknown): void {
      this.menueSchliessen()
      this.$dispatch(name, detail)
    },

    /** Namen der anderen im Dokument, für das Menü „Weitere“ unter 1024 px (sonst stehen Kürzel in der Kopfzeile) */
    get mitImDokument(): string {
      if (!this.collabEnabled) return ''
      return this.collabUsers
        .map((person) => person.name)
        .filter((name) => name !== this.collabUserName)
        .join(', ')
    },

    /** Initialen einer Person in der Leiste der Mitarbeitenden („Anna Beispiel“ → „AB“) */
    initialen(name: string): string {
      return name
        .split(/[\s@.]+/)
        .filter(Boolean)
        .slice(0, 2)
        .map((teil) => teil.charAt(0))
        .join('')
        .toUpperCase()
    },

    /** Schrift im Knopf „Schriftart“ in ihrer eigenen Gestalt */
    schriftStil(name: string): { fontFamily: string } {
      return { fontFamily: JSON.stringify(name) }
    },

    /** Schriften einer Art (ohne Serifen, mit Serifen, gleiche Zeichenbreite) für das Menü */
    schriftenDerArt(art: string): SchriftEintrag[] {
      return this.schriftListe.filter((schrift) => schrift.art === art)
    },

    /** Schriftgröße mit deutschem Komma („10,5“) */
    punktText(pt: number): string {
      return String(pt).replace('.', ',')
    },

    /** Werkzeugleiste beobachten, sobald sie gerendert ist */
    werkzeugBeobachtenSpaeter(leiste: HTMLElement): void {
      this.$nextTick(() => this.werkzeugBeobachten(leiste))
    },

    /** Dialog „Bild einfügen“ schließen und leeren */
    bildDialogSchliessen(): void {
      this.showImageModal = false
      this.imageUrl = ''
      this.imageAlt = ''
    },

    /** Suche: Groß- und Kleinschreibung beachten umschalten und neu suchen */
    grossKleinUmschalten(): void {
      this.searchMatchCase = !this.searchMatchCase
      this.runSearch()
    },

    /** Verbleibende KI-Credits als Satz (leer ohne Grenze) */
    get aiCreditsText(): string {
      if (this.aiQuotaLimit === null) return ''
      return `KI-Credits: ${Math.max(0, this.aiQuotaLimit - this.aiQuotaUsed).toLocaleString('de-DE')} übrig`
    },

    /** Pfeiltasten in der Menüleiste und in geöffneten Menüs (Fokus wandert, Escape schließt) */
    menueTaste(event: KeyboardEvent): void {
      const target = event.target as HTMLElement | null
      if (!target) return
      if (event.key === 'Escape' && this.menue) {
        // Sichtbarer Auslöser (eine Gruppe der Werkzeugleiste steht womöglich nur im Menü „Mehr“), sonst „Mehr“
        const sichtbar = (sel: string) =>
          Array.from(document.querySelectorAll<HTMLElement>(sel)).find((el) => el.getClientRects().length > 0)
        const knopf = sichtbar(`[data-menue-knopf="${this.menue}"]`) ?? sichtbar('[data-menue-knopf="mehr"]')
        this.menueSchliessen()
        knopf?.focus()
        event.preventDefault()
        return
      }
      const liste = target.closest<HTMLElement>('[role="menu"], [role="menubar"]')
      if (!liste || !['ArrowDown', 'ArrowUp', 'ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
      const punkte = Array.from(
        liste.querySelectorAll<HTMLElement>(':scope > [role^="menuitem"], :scope > * > [role^="menuitem"]'),
      ).filter((el) => !el.hasAttribute('disabled') && el.offsetParent !== null)
      if (!punkte.length) return
      const quer = liste.getAttribute('role') === 'menubar'
      const vor = quer ? 'ArrowRight' : 'ArrowDown'
      const zurueck = quer ? 'ArrowLeft' : 'ArrowUp'
      const index = punkte.indexOf(target)
      let ziel = index
      if (event.key === vor) ziel = (index + 1) % punkte.length
      else if (event.key === zurueck) ziel = (index - 1 + punkte.length) % punkte.length
      else if (event.key === 'Home') ziel = 0
      else if (event.key === 'End') ziel = punkte.length - 1
      else return
      event.preventDefault()
      punkte[ziel].focus()
      // In der Menüleiste folgt ein offenes Menü dem Fokus
      if (quer && this.menue) this.menue = punkte[ziel].dataset.menueKnopf ?? ''
    },

    /** Formatbefehl aus Menü oder Werkzeugleiste (Tastatur und Maus; der Editor behält seine Auswahl) */
    befehl(cmd: string, level = 0, value = ''): void {
      this._executeToolbarCommand(cmd, level, value)
      this.menueSchliessen()
    },

    /** Absatzformat aus der Auswahlliste der Werkzeugleiste (p, h1, h2, h3, quote) */
    absatzformat(wert: string): void {
      if (wert === 'quote') this.befehl('blockquote')
      else if (wert.startsWith('h')) this.befehl('heading', Number(wert.slice(1)))
      else this.befehl('paragraph')
    },

    get absatzformatWert(): string {
      if (this.formats.header) return `h${this.formats.header}`
      if (this.formats.blockquote) return 'quote'
      return 'p'
    },

    panelOeffnen(key: EditorPanel): void {
      this.menueSchliessen()
      this.panel = this.panel === key ? '' : key
      if (key === 'verlauf' && this.panel && this.revisions.length === 0) void this.loadRevisions()
      void this.$nextTick(() => {
        if (!this.panel) this.randNeuAnordnen()
        const kopf = document.querySelector<HTMLElement>('[data-panel-titel]')
        if (this.panel && kopf) kopf.focus()
      })
    },

    panelSchliessen(): void {
      this.panel = ''
      void this.$nextTick(() => this.randNeuAnordnen())
    },

    /** Kommentar zur markierten Stelle (Werkzeugleiste, Menü „Einfügen“, Strg+Alt+M) */
    kommentarStarten(): void {
      this.menueSchliessen()
      if (!editor || editor.state.selection.empty) {
        showToast('Markieren Sie zuerst die Textstelle, die Sie kommentieren möchten.', 'info')
        return
      }
      this._checkTextSelection()
      this.expandCommentPopup()
    },

    modusSetzen(modus: EditorModus): void {
      this.menueSchliessen()
      this.modus = modus
      if (modus !== 'vorschlagen') this.vorschlagAbbrechen()
      this._modusAnwenden()
    },

    /**
     * Nur „Bearbeiten“ ändert den Text direkt; „Vorschlagen“ und „Ansehen“ lassen markieren, aber nicht tippen. Vor dem
     * Anfangsstand der Kollaboration ist der Editor nicht bearbeitbar (#1018).
     */
    _modusAnwenden(): void {
      const bearbeitbar = this.modus === 'bearbeiten' && !this._anfangsstandOffen
      // Ohne Update-Ereignis: Der Moduswechsel ist keine Änderung am Text (sonst gälte der Text als ungespeichert
      // und würde beim nächsten Speichern neu geschrieben)
      if (editor && !editor.isDestroyed && editor.isEditable !== bearbeitbar) {
        editor.setEditable(bearbeitbar, false)
      }
    },

    /** Der Anfangsstand steht im Editor: ab jetzt bearbeitbar (#1018) */
    _anfangsstandDa(): void {
      if (anfangsstandTimer) {
        window.clearTimeout(anfangsstandTimer)
        anfangsstandTimer = null
      }
      this._anfangsstandOffen = false
      this._modusAnwenden()
    },

    /** Änderung zur markierten Stelle vorschlagen (Werkzeugleiste, Menü „Einfügen“, Knopf an der Auswahl) */
    vorschlagStarten(): void {
      this.menueSchliessen()
      if (!editor || editor.state.selection.empty) {
        showToast('Markieren Sie zuerst die Textstelle, die Sie ändern möchten.', 'info')
        return
      }
      const { from, to } = editor.state.selection
      if (!inEinemAbsatz(editor.state.doc, from, to)) {
        showToast('Ein Vorschlag gilt für eine Stelle innerhalb eines Absatzes. Markieren Sie weniger Text.', 'info')
        return
      }
      this._checkTextSelection()
      if (!this.inlineSelectedText) return
      this.commentPopupVisible = false
      this.vorschlagText = this.inlineSelectedText
      this.vorschlagNotiz = ''
      this.vorschlagOffen = true
      void this.$nextTick(() => {
        const feld = this.$refs.vorschlagFeld as HTMLTextAreaElement | undefined
        feld?.focus()
        feld?.select()
      })
    },

    /** Markierte Stelle im Formular „Änderung vorschlagen“ (gekürzt) */
    get vorschlagZitat(): string {
      const t = this.inlineSelectedText
      return t.length > 120 ? `${t.slice(0, 119)}…` : t
    },

    vorschlagAbbrechen(): void {
      this.vorschlagOffen = false
      this.vorschlagText = ''
      this.vorschlagNotiz = ''
    },

    /**
     * Vorschlag als Kommentar an der Stelle speichern; der Text selbst bleibt bis zur Entscheidung unverändert.
     * ``ki``: Den Vorschlag hat der KI-Assistent formuliert (#1584). true, wenn er gespeichert ist.
     */
    async vorschlagSenden(ki = false): Promise<boolean> {
      if (this.vorschlagSendet || !editor || !config.urls.comment) return false
      const alt = this.inlineSelectedText
      // Ein Vorschlag gilt innerhalb eines Absatzes: Zeilenumbrüche werden zu Leerzeichen
      const neu = this.vorschlagText.replace(/\s*\n\s*/g, ' ')
      if (neu === alt) {
        showToast('Der Vorschlag ändert nichts an der markierten Stelle.', 'info')
        return false
      }
      this.vorschlagSendet = true
      // Marke SYNCHRON setzen, bevor sich Positionen ändern (wie bei Kommentaren)
      const markId = crypto.randomUUID()
      let markGesetzt = false
      try {
        editor
          .chain()
          .setTextSelection({ from: this._selectionFrom, to: this._selectionTo })
          .setCommentMark({ commentId: markId })
          .run()
        markGesetzt = true
      } catch (e) {
        console.warn('Vorschlag: Marke ließ sich nicht setzen', e)
      }
      const notiz = this.vorschlagNotiz.trim()
      const daten = new URLSearchParams({
        content: notiz,
        vorschlag: neu,
        selected_text: alt,
        selection_start: String(this._selectionFrom),
        selection_end: String(this._selectionTo),
        mark_id: markId,
        ...(ki ? { ki: '1' } : {}),
      })
      let gespeichert = false
      const zuruecknehmen = (): void => {
        if (markGesetzt && editor) editor.commands.unsetCommentMark(markId)
      }
      try {
        if (!(await this._e2eVorbereiten(daten, notiz))) {
          zuruecknehmen()
          this.vorschlagSendet = false
          return false
        }
        const response = await fetch(config.urls.comment, { method: 'POST', headers: formHeaders(), body: daten })
        const antwort: JsonResponse = await response.json().catch(() => ({}))
        if (antwort.success && antwort.comment) {
          this.inlineCommentsData.push({
            id: String(antwort.comment.id),
            author_id: config.membershipId ?? '',
            mark_id: markId,
            content: String(antwort.comment.content) || notiz,
            selected_text: alt,
            author_name: String(antwort.comment.author),
            author_initials: String(antwort.comment.author).substring(0, 2).toUpperCase(),
            created_at: String(antwort.comment.created_at),
            is_resolved: false,
            replies: [],
            vorschlag: neu,
            vorschlag_angenommen: null,
            ki,
            notiz,
          })
          gespeichert = true
          this.vorschlagAbbrechen()
          this.activeCommentId = markId
          await this.reloadCommentsSidebar()
        } else {
          zuruecknehmen()
          showToast(
            typeof antwort.error === 'string' ? antwort.error : 'Der Vorschlag ließ sich nicht speichern.',
            'error',
          )
        }
      } catch {
        zuruecknehmen()
        showToast('Der Vorschlag ließ sich nicht speichern. Bitte versuchen Sie es erneut.', 'error')
      }
      this.vorschlagSendet = false
      return gespeichert
    },

    // ---- KI als Änderungsvorschlag (Issue #1584) ----
    // Ergebnisse des KI-Assistenten überschreiben den Text nicht mehr: Sie stehen als Änderungsvorschlag am Rand,
    // gekennzeichnet als „Änderungsvorschlag der KI“, und Menschen nehmen sie an oder lehnen sie ab. Direkt einsetzen
    // bleibt über die Vorschau möglich („Direkt übernehmen“).

    /** Antwort der KI als Text eines Absatzes (Vorschläge gelten innerhalb eines Absatzes) */
    _kiAlsText(inhalt: string): string {
      const html = bereinigeKiHtml(inhalt.replace(/\n/g, '<br>'))
      const dokument = new DOMParser().parseFromString(`<div>${html}</div>`, 'text/html')
      for (const umbruch of Array.from(dokument.querySelectorAll('br, p, li, div'))) umbruch.append(' ')
      return (dokument.body.textContent ?? '').replace(/\s+/g, ' ').trim()
    },

    /** Vorschlag der KI für die gemerkte Stelle anlegen; false, wenn es nicht ging (mit Hinweis) */
    async _kiAlsVorschlag(target: AiTarget, inhalt: string, notiz = ''): Promise<boolean> {
      if (!editor || target.editor !== editor || editor.isDestroyed) return false
      const from = target.from.position
      const to = target.to.position
      if (from >= to || textOfRange(editor.state.doc, from, to) !== target.text) {
        showToast(
          'Die markierte Stelle wurde inzwischen geändert. Markieren Sie sie neu und fragen Sie erneut.',
          'warning',
        )
        return false
      }
      if (!inEinemAbsatz(editor.state.doc, from, to)) {
        showToast(
          'Ein Vorschlag gilt innerhalb eines Absatzes. Wählen Sie „Direkt übernehmen“ oder markieren Sie weniger Text.',
          'info',
        )
        return false
      }
      const neu = this._kiAlsText(inhalt)
      if (!neu || neu === target.text) {
        showToast('Die KI schlägt für diese Stelle keine Änderung vor.', 'info')
        return false
      }
      this._selectionFrom = from
      this._selectionTo = to
      this.inlineSelectedText = target.text
      this.vorschlagText = neu
      this.vorschlagNotiz = notiz
      return this.vorschlagSenden(true)
    },

    /** „Als Vorschlag“ an einer Antwort im KI-Bereich */
    async kiNachrichtAlsVorschlag(index: number): Promise<void> {
      const nachricht = this.chatMessages[index]
      const target = nachricht?.targetId == null ? undefined : aiTargets.get(nachricht.targetId)
      if (!nachricht?.actionContent || !target) {
        showToast(
          'Dieser Vorschlag lässt sich nicht mehr anlegen. Markieren Sie die Stelle und fragen Sie erneut.',
          'warning',
        )
        return
      }
      if (await this._kiAlsVorschlag(target, nachricht.actionContent)) {
        nachricht.hasAction = false
        aiTargets.delete(nachricht.targetId as number)
        target.release()
        this.chatMessages.push({
          role: 'ai',
          content: 'Der Vorschlag steht jetzt am Rand und wartet auf Ihre Entscheidung.',
        })
      }
    },

    /**
     * KI an der Markierung (Menü am Auswahlfeld): Die KI bearbeitet nur die markierte Stelle, das Ergebnis erscheint
     * als Änderungsvorschlag am Rand.
     */
    async kiAnStelle(anweisung: string): Promise<void> {
      if (!editor || this.kiArbeitet || !config.urls.ai) return
      const target = captureAiTarget(editor)
      this.kiMenueOffen = false
      this.hideCommentPopup()
      if (!target) {
        showToast('Markieren Sie zuerst die Stelle, die die KI bearbeiten soll.', 'info')
        return
      }
      this.kiArbeitet = true
      try {
        const response = await fetch(config.urls.ai, {
          method: 'POST',
          headers: formHeaders(),
          body: new URLSearchParams({
            action: 'improve',
            text: target.text,
            instruction: anweisung,
            motion_type: this.motionType,
            selected_text: target.text,
            history: '[]',
          }),
        })
        const daten: JsonResponse = await response.json().catch(() => ({}))
        if (daten.quota) {
          this.aiQuotaLimit = daten.quota.limit === undefined ? this.aiQuotaLimit : daten.quota.limit
          this.aiQuotaUsed = daten.quota.used === undefined ? this.aiQuotaUsed : daten.quota.used
        }
        if (!daten.success || !daten.content) {
          showToast(
            typeof daten.error === 'string' ? daten.error : 'Die KI konnte die Stelle gerade nicht bearbeiten.',
            'error',
          )
        } else {
          await this._kiAlsVorschlag(target, String(daten.content))
        }
      } catch {
        showToast('Die Verbindung zur KI ist fehlgeschlagen. Bitte versuchen Sie es erneut.', 'error')
      } finally {
        target.release()
        this.kiArbeitet = false
      }
    },

    istVorschlag(comment: InlineComment): boolean {
      return comment.vorschlag !== null && comment.vorschlag !== undefined
    },

    /** Annehmen ändert den Text: nur mit Schreibrecht im Editor */
    darfAnnehmen(): boolean {
      return this.accessLevel === 'edit' || this.accessLevel === 'admin'
    },

    /** Ablehnen: wer annehmen darf, wer den Vorschlag gemacht hat oder wer alle Dokumente bearbeiten darf */
    darfAblehnen(comment: InlineComment): boolean {
      return this.darfAnnehmen() || this.darfErledigen(comment)
    },

    /**
     * Vorschlag annehmen oder ablehnen. Annehmen prüft zuerst, ob die Stelle noch den markierten Text trägt,
     * speichert dann die Entscheidung und ersetzt die Stelle. Hat sich die Stelle geändert, wird nichts ersetzt.
     */
    /**
     * Vorschlag annehmen oder ablehnen. Ergebnis: die wirksame Entscheidung des Servers (true = angenommen), auch wenn
     * eine andere Sitzung schon anders entschieden hatte; null, wenn nichts gespeichert wurde.
     */
    async vorschlagEntscheiden(comment: InlineComment, annehmen: boolean): Promise<boolean | null> {
      if (this.randSendet) return null
      if (annehmen && (!editor || !vorschlagPasst(editor, comment.mark_id, comment.selected_text))) {
        showToast(
          'Die Stelle wurde inzwischen geändert. Der Vorschlag lässt sich nicht mehr übernehmen; lehnen Sie ihn ab oder ändern Sie den Text von Hand.',
          'warning',
        )
        return null
      }
      this.randSendet = true
      try {
        const response = await fetch(`${config.urls.comment}${comment.id}/resolve/`, {
          method: 'POST',
          headers: formHeaders(),
          body: new URLSearchParams({ entscheidung: annehmen ? 'annehmen' : 'ablehnen' }),
        })
        const antwort: JsonResponse = await response.json().catch(() => ({}))
        if (!antwort.success) {
          showToast('Die Entscheidung ließ sich nicht speichern.', 'error')
          return null
        }
        comment.is_resolved = true
        if (!entscheidungAusfuehren(antwort, annehmen)) {
          // Schon entschieden (veraltete Seite): Karte mit dem Stand des Servers schließen, Text nicht anfassen
          const gespeichert = antwort.vorschlag_angenommen === true
          comment.vorschlag_angenommen = typeof antwort.vorschlag_angenommen === 'boolean' ? gespeichert : null
          showToast(
            `Über den Vorschlag wurde bereits entschieden: ${gespeichert ? 'angenommen' : 'abgelehnt'}. Am Text hat sich hier nichts geändert.`,
            'info',
          )
          if (this.activeCommentId === comment.mark_id) this.activeCommentId = null
          await this.reloadCommentsSidebar()
          return gespeichert
        }
        comment.vorschlag_angenommen = annehmen
        if (editor) {
          const ergebnis = annehmen
            ? vorschlagUebernehmen(editor, comment.mark_id, comment.selected_text, comment.vorschlag ?? '')
            : 'abgelehnt'
          if (ergebnis !== 'applied') editor.commands.unsetCommentMark(comment.mark_id)
          if (ergebnis === 'changed') {
            showToast(
              'Angenommen, aber die Stelle hatte sich gerade geändert. Bitte übernehmen Sie den Text von Hand.',
              'warning',
            )
          }
          // Geänderten Text gleich sichern (mit Kollaborationsverbindung speichert der Server)
          if (ergebnis === 'applied') this.autoSave()
        }
        if (this.activeCommentId === comment.mark_id) this.activeCommentId = null
        await this.reloadCommentsSidebar()
        return annehmen
      } catch {
        showToast('Die Entscheidung ließ sich nicht speichern.', 'error')
        return comment.is_resolved ? annehmen : null
      } finally {
        this.randSendet = false
        this.randNeuAnordnen()
      }
    },

    // ---- Vorschläge der Reihe nach prüfen (Issue #1584) ----

    /** Offene Änderungsvorschläge in der Reihenfolge ihrer Stellen im Text */
    get offeneVorschlaege(): InlineComment[] {
      const offen = this.randKarten.filter((c) => this.istVorschlag(c))
      if (!editor) return offen
      const doc = editor.state.doc
      const lage = new Map(
        offen.map((c) => [c.mark_id, markenBereich(doc, c.mark_id)?.from ?? Number.MAX_SAFE_INTEGER]),
      )
      return [...offen].sort((a, b) => (lage.get(a.mark_id) ?? 0) - (lage.get(b.mark_id) ?? 0))
    },

    /** Position des aktiven Vorschlags in der Liste (0-basiert), -1 ohne */
    get vorschlagPosition(): number {
      return this.offeneVorschlaege.findIndex((c) => c.mark_id === this.activeCommentId)
    },

    /** Leiste „Vorschlag x von y“: beim Prüfen oder wenn ein Vorschlag aktiv ist */
    get pruefLeisteSichtbar(): boolean {
      return (
        this.ansicht === 'neu' && this.offeneVorschlaege.length > 0 && (this.pruefen || this.vorschlagPosition >= 0)
      )
    },

    _zuVorschlag(comment: InlineComment): void {
      this.randKarteAktivieren(comment.mark_id)
      const marke = document.querySelector<HTMLElement>(`[data-comment-id="${CSS.escape(comment.mark_id)}"]`)
      marke?.scrollIntoView({ block: 'center', behavior: 'smooth' })
      const liste = this.offeneVorschlaege
      this.ansage = `Vorschlag ${liste.indexOf(comment) + 1} von ${liste.length}: ${this.vorschlagZeile(comment)}`
    },

    /** Prüfen starten: zum ersten offenen Vorschlag */
    pruefenStarten(): void {
      this.menueSchliessen()
      const erster = this.offeneVorschlaege[0]
      if (!erster) {
        showToast('Es gibt keine offenen Änderungsvorschläge.', 'info')
        return
      }
      this.pruefen = true
      this._zuVorschlag(erster)
    },

    pruefenBeenden(): void {
      this.pruefen = false
      this.activeCommentId = null
    },

    vorschlagGehe(richtung: 1 | -1): void {
      const liste = this.offeneVorschlaege
      if (!liste.length) return
      const jetzt = this.vorschlagPosition
      const ziel = jetzt < 0 ? (richtung > 0 ? 0 : liste.length - 1) : (jetzt + richtung + liste.length) % liste.length
      this.pruefen = true
      this._zuVorschlag(liste[ziel])
    },

    /** Den aktiven Vorschlag annehmen oder ablehnen und zum nächsten offenen weitergehen */
    async vorschlagAktuellEntscheiden(annehmen: boolean): Promise<void> {
      const liste = this.offeneVorschlaege
      const index = this.vorschlagPosition
      const aktuell = liste[index]
      if (!aktuell) return
      if (annehmen ? !this.darfAnnehmen() : !this.darfAblehnen(aktuell)) {
        showToast(
          annehmen
            ? 'Annehmen darf, wer das Dokument bearbeiten darf.'
            : 'Ablehnen darf, wer das Dokument bearbeiten darf oder den Vorschlag gemacht hat.',
          'info',
        )
        return
      }
      const naechster = liste[index + 1] ?? liste[index - 1] ?? null
      // Angesagt wird, was der Server gespeichert hat (eine andere Sitzung kann schon anders entschieden haben)
      const wirksam = await this.vorschlagEntscheiden(aktuell, annehmen)
      if (wirksam === null || !aktuell.is_resolved) return
      const ergebnis = wirksam ? 'Angenommen' : 'Abgelehnt'
      const rest = this.offeneVorschlaege.length
      if (naechster && !naechster.is_resolved) {
        this._zuVorschlag(naechster)
        this.ansage = `${ergebnis}. ${this.ansage}`
      } else {
        this.pruefen = rest > 0
        this.ansage = `${ergebnis}. ${rest ? `${rest} Vorschläge offen.` : 'Alle Vorschläge sind entschieden.'}`
        if (!rest) showToast('Alle Vorschläge sind entschieden.', 'success')
      }
    },

    /** Offene Vorschläge im Text grün statt gelb hervorheben (Regeln je Marken-ID) */
    _vorschlagStileSetzen(): void {
      if (typeof CSSStyleSheet === 'undefined' || !('adoptedStyleSheets' in document)) return
      const ids = this.inlineCommentsData
        .filter((c) => !c.is_resolved && this.istVorschlag(c))
        .map((c) => CSS.escape(c.mark_id))
      if (!vorschlagStil) {
        if (!ids.length) return
        vorschlagStil = new CSSStyleSheet()
        document.adoptedStyleSheets = [...document.adoptedStyleSheets, vorschlagStil]
      }
      // Mit #editor-container: Die Grundstile der Kommentarmarken hängen an dieser ID (sonst gewinnen sie)
      const auswahl = ids
        .map(
          (id) =>
            `.ke-editor [data-ke-text] span[data-comment-id="${id}"],.ke-editor #editor-container .tiptap span[data-comment-id="${id}"]`,
        )
        .join(',')
      vorschlagStil.replaceSync(
        auswahl
          ? `${auswahl}{background-color:var(--ke-vorschlag) !important;border-bottom:1.5px dashed var(--ke-gruen) !important}`
          : '',
      )
    },

    /** „Ersetzen: „alt“ durch „neu““ bzw. „Streichen: „alt““ für die Karte am Rand */
    vorschlagZeile(comment: InlineComment): string {
      const kurz = (t: string): string => (t.length > 160 ? `${t.slice(0, 159)}…` : t)
      if (!comment.vorschlag) return `Streichen: „${kurz(comment.selected_text)}“`
      return `Ersetzen: „${kurz(comment.selected_text)}“ durch „${kurz(comment.vorschlag)}“`
    },

    gliederungUmschalten(): void {
      this.gliederungAn = !this.gliederungAn
      einstellungMerken(SPEICHER_GLIEDERUNG, this.gliederungAn)
      this.menueSchliessen()
      void this.$nextTick(() => this.randNeuAnordnen())
    },

    seitenansichtUmschalten(): void {
      this.seitenansicht = !this.seitenansicht
      einstellungMerken(SPEICHER_SEITENANSICHT, this.seitenansicht)
      this.menueSchliessen()
      this._satzAnwenden()
      void this.$nextTick(() => this.randNeuAnordnen())
    },

    // ---- Seitenansicht mit echten Seiten (Satz-Kette, Issue #1584) ----

    /** Satz-Steuerung für den (neu erzeugten) Editor anlegen; nur im neuen Editor */
    _satzStarten(): void {
      satz?.beenden()
      satz = null
      const rahmen = document.getElementById('editor-container')
      if (this.ansicht !== 'neu' || !editor || !rahmen || !window.MandariEditor?.satzSteuerung) return
      satz = window.MandariEditor.satzSteuerung(editor, rahmen, {
        luecke: SEITEN_LUECKE,
        onSeiten: (seiten, zuHoch) => {
          this.pageCount = seiten
          this.zuHoch = zuHoch
          this._seiteMelden()
          void this.$nextTick(() => this.randNeuAnordnen())
        },
      })
      if (!zoomBeobachter && typeof ResizeObserver !== 'undefined') {
        const blatt = rahmen.closest('.ke-blatt')
        zoomBeobachter = new ResizeObserver(() => {
          if (this.zoom === 0) this._zoomAnwenden()
        })
        if (blatt) zoomBeobachter.observe(blatt)
        rahmen.closest('.ke-scroll')?.addEventListener('scroll', () => this._seiteMelden(), { passive: true })
      }
      this._satzAnwenden()
    },

    /** Satz-Konfiguration des gewählten Briefpapiers (bzw. ohne Briefpapier) */
    _satzKonfig(): SatzKonfig | null {
      const gewaehlt = this.letterheadsData.find((lh) => lh.id === this.letterheadId)
      return gewaehlt?.satz ?? config.satzOhne ?? null
    },

    _satzAnwenden(): void {
      if (!satz) return
      const konfig = this.seitenansicht ? this._satzKonfig() : null
      const wasserzeichen = this.draftMark ? 'Entwurf' : ''
      void satz.setzen(konfig ? { ...konfig, titel: this.title, wasserzeichen } : null).then(() => {
        this._zoomAnwenden()
        void this.$nextTick(() => this.randNeuAnordnen())
      })
    },

    /** Zoom der Seitenansicht: feste Stufe oder Seitenbreite (höchstens 100 %) */
    _zoomAnwenden(): void {
      const konfig = this._satzKonfig()
      if (!satz || !this.seitenansicht || !konfig) return
      let skala = this.zoom / 100
      if (this.zoom === 0) {
        const blatt = document.getElementById('editor-container')?.closest('.ke-blatt') as HTMLElement | null
        const verfuegbar = blatt?.clientWidth ?? 0
        skala = verfuegbar > 0 ? Math.min(1, verfuegbar / mmZuPx(konfig.seite.breite_mm)) : 1
      }
      satz.setzeSkala(skala)
      this.zoomProzent = Math.round(skala * 100)
    },

    zoomSetzen(prozent: number): void {
      this.zoom = prozent
      zahlMerken(SPEICHER_ZOOM, prozent)
      this._zoomAnwenden()
      void this.$nextTick(() => this.randNeuAnordnen())
    },

    zoomSchritt(richtung: 1 | -1): void {
      const aktuell = this.zoomProzent
      const naechste =
        richtung > 0 ? ZOOM_STUFEN.find((z) => z > aktuell) : [...ZOOM_STUFEN].reverse().find((z) => z < aktuell)
      if (naechste) this.zoomSetzen(naechste)
    },

    _seiteMelden(): void {
      if (!satz?.aktiv) return
      const scroll = document.getElementById('editor-container')?.closest('.ke-scroll') as HTMLElement | null
      if (!scroll) return
      const box = scroll.getBoundingClientRect()
      this.currentPage = satz.seiteBei(box.top + box.height / 3)
    },

    zurSeite(nr: number): void {
      satz?.zurSeite(nr)
    },

    // ---- Schriftart und -größe (Issue #1584) ----

    /** Name der Schrift, die an der Auswahl gilt (eigene Angabe oder Schrift des Dokuments) */
    get schriftName(): string {
      return this.formats.fontFamily || this._satzKonfig()?.schriften[0]?.name || 'Arimo'
    },

    /** Größe an der Auswahl in pt (eigene Angabe oder Größe des Dokuments), mit Komma */
    get schriftGroesse(): string {
      const eigene = this.formats.fontSize?.endsWith('pt') ? Number.parseFloat(this.formats.fontSize) : Number.NaN
      const wert = Number.isFinite(eigene) ? eigene : (this._satzKonfig()?.schrift.groesse_pt ?? 11)
      return String(wert).replace('.', ',')
    },

    schriftSetzen(name: string): void {
      if (!editor || this.modus === 'ansehen') return
      const basis = this._satzKonfig()?.schriften[0]?.name
      const kette = editor.chain().focus()
      if (!name || name === basis) kette.unsetFontFamily().run()
      else kette.setFontFamily(`"${name}"`).run()
      this.menueSchliessen()
    },

    groesseSetzen(pt: number | null): void {
      if (!editor || this.modus === 'ansehen') return
      const basis = this._satzKonfig()?.schrift.groesse_pt
      const kette = editor.chain().focus()
      // Ohne Seitenansicht erbt der Text die Grundgröße nicht (Fließtext in Bildschirmgröße): dann ausdrücklich setzen
      if (pt === null || (pt === basis && this.seitenansicht)) kette.unsetFontSize().run()
      else kette.setFontSize(`${pt}pt`).run()
      this.menueSchliessen()
    },

    groesseSchritt(richtung: 1 | -1): void {
      const aktuell = Number.parseFloat(this.schriftGroesse.replace(',', '.'))
      const liste = this.schriftGroessen
      const naechste = richtung > 0 ? liste.find((g) => g > aktuell) : [...liste].reverse().find((g) => g < aktuell)
      if (naechste !== undefined) this.groesseSetzen(naechste)
    },

    zuUeberschrift(index: number): void {
      const text = document.querySelector<HTMLElement>('[data-ke-text]')
      if (text) zuUeberschriftSpringen(text, index)
    },

    /** Klick im Editor: offene Menüs schließen, außer der Klick gilt einem Menü oder seinem Knopf */
    menueKlick(event: MouseEvent): void {
      if (!this.menue) return
      const ziel = event.target as Element | null
      if (ziel?.closest('[data-menue-knopf], [role="menu"]')) return
      this.menueSchliessen()
    },

    /** Kommentar erledigen dürfen Verfasserin bzw. Verfasser und wer alle Dokumente bearbeiten darf */
    darfErledigen(comment: InlineComment): boolean {
      return !!config.erledigenAlle || (!!comment.author_id && comment.author_id === config.membershipId)
    },

    /** Nach jeder Änderung (gebündelt): Gliederung und Kommentare am Rand nachführen */
    _nachAenderung(): void {
      if (this.ansicht !== 'neu') return
      if (nachAenderungTimer) window.clearTimeout(nachAenderungTimer)
      nachAenderungTimer = window.setTimeout(() => {
        nachAenderungTimer = null
        const text = document.querySelector<HTMLElement>('[data-ke-text]')
        if (text) this.gliederung = gliederungAus(text)
        this.randNeuAnordnen()
      }, 150)
    },

    /** Karten am Rand neben ihre Textstelle setzen (nur Desktop, nur wenn der Rand sichtbar ist) */
    randNeuAnordnen(): void {
      if (this.ansicht !== 'neu') return
      if (randFrame) window.cancelAnimationFrame(randFrame)
      randFrame = window.requestAnimationFrame(() => {
        randFrame = null
        const rand = document.querySelector<HTMLElement>('[data-rand]')
        const text = document.querySelector<HTMLElement>('[data-ke-text]')
        if (!rand || !text) return
        if (this.panel || !window.matchMedia(RAND_AB).matches) {
          rand.style.minHeight = ''
          return
        }
        const hoehe = randAnordnen(rand, text, this.activeCommentId)
        rand.style.minHeight = hoehe ? `${hoehe + 24}px` : ''
      })
    },

    randKarteAktivieren(markId: string): void {
      if (this.activeCommentId !== markId) this.randAntwort = ''
      this.activeCommentId = markId
      this.randNeuAnordnen()
    },

    async randAntworten(comment: InlineComment): Promise<void> {
      const text = this.randAntwort.trim()
      if (!text || this.randSendet) return
      this.randSendet = true
      if (await this._kommentarAntworten(comment, text)) this.randAntwort = ''
      this.randSendet = false
      this.randNeuAnordnen()
    },

    async randErledigen(comment: InlineComment): Promise<void> {
      if (await this._kommentarErledigen(comment)) {
        if (this.activeCommentId === comment.mark_id) this.activeCommentId = null
        this.randNeuAnordnen()
      }
    },

    /**
     * Ende-zu-Ende-Verschlüsselung (Issue #1697): Schreibt diese Person verschlüsselt, ersetzt der Browser den Text im
     * Formular durch Chiffrat und Kennung des Kommentars. ``false``: abgebrochen oder gescheitert (mit Meldung).
     */
    async _e2eVorbereiten(daten: URLSearchParams, text: string): Promise<boolean> {
      if (!config.e2e?.aktiv) return true
      daten.delete('content')
      daten.set('e2e', '1')
      if (!text) {
        // Vorschlag ohne Notiz: nichts zu verschlüsseln, die Beschreibung entsteht aus dem Dokumenttext
        daten.set('comment', crypto.randomUUID())
        return true
      }
      // Die Marke vergibt der Browser, damit sie mitverschlüsselt werden kann (sonst vergäbe sie der Server)
      if (daten.get('selected_text')?.trim() && !daten.get('mark_id')) daten.set('mark_id', crypto.randomUUID())
      try {
        const { bezugFuer, kommentarVerschluesseln } = await import('../e2e/kommentare')
        const bezug = await bezugFuer({
          antwortAuf: daten.get('parent'),
          stelle: daten.get('selected_text')?.trim() ? daten.get('mark_id') : null,
          markiert: daten.get('selected_text'),
          vorschlag: daten.has('vorschlag') ? daten.get('vorschlag') : null,
        })
        const ergebnis = await kommentarVerschluesseln(
          config.e2e.org,
          { art: 'dokument', ort: config.e2e.ort, bezug },
          text,
        )
        if (!ergebnis) return false
        daten.set('comment', ergebnis.kommentar)
        daten.set('ciphertext', ergebnis.chiffrat)
        return true
      } catch (fehler) {
        showToast(fehler instanceof Error ? fehler.message : 'Verschlüsseln gescheitert.', 'error')
        return false
      }
    },

    /**
     * Antwortformular der Kommentarliste (`_comments_sidebar.html`): Schreibt diese Person verschlüsselt, sendet der
     * Browser statt des Formulars Chiffrat und lädt die Liste neu; sonst geht das Formular wie bisher.
     */
    async antwortFormular(event: SubmitEvent): Promise<void> {
      if (!config.e2e?.aktiv) return
      event.preventDefault()
      const formular = event.target as HTMLFormElement
      // Doppelklick während des Verschlüsselns: nur einmal senden
      if (formular.dataset.sendet) return
      formular.dataset.sendet = '1'
      try {
        await this._antwortSenden(formular)
      } finally {
        delete formular.dataset.sendet
      }
    },

    async _antwortSenden(formular: HTMLFormElement): Promise<void> {
      const daten = new URLSearchParams()
      for (const [name, wert] of new FormData(formular)) if (typeof wert === 'string') daten.append(name, wert)
      const text = (daten.get('content') || '').trim()
      if (!text || !(await this._e2eVorbereiten(daten, text))) return
      try {
        const response = await fetch(formular.action, { method: 'POST', headers: formHeaders(), body: daten })
        const data: JsonResponse = await response.json().catch(() => ({}))
        if (data.success) {
          this.replyingToComment = null
          await this.reloadCommentsSidebar()
          return
        }
      } catch (error) {
        console.error('Reply error:', error)
      }
      showToast('Fehler beim Speichern der Antwort.', 'error')
    },

    /** Antwort auf einen Inline-Kommentar speichern und lokal ergänzen */
    async _kommentarAntworten(comment: InlineComment, text: string): Promise<boolean> {
      const formData = new URLSearchParams()
      formData.append('csrfmiddlewaretoken', csrfToken())
      formData.append('content', text)
      formData.append('parent', comment.id)
      try {
        if (!(await this._e2eVorbereiten(formData, text))) return false
        const response = await fetch(config.urls.comment, { method: 'POST', headers: formHeaders(), body: formData })
        const data: JsonResponse = await response.json()
        if (data.success && data.comment) {
          comment.replies.push({
            id: data.comment.id,
            content: data.comment.content || text,
            author_name: data.comment.author,
            author_initials: String(data.comment.author).substring(0, 2).toUpperCase(),
            created_at: data.comment.created_at,
          })
          return true
        }
      } catch (error) {
        console.error('Reply error:', error)
      }
      showToast('Fehler beim Speichern der Antwort.', 'error')
      return false
    },

    /** Inline-Kommentar erledigen: Server, Markierung im Text, Kommentarliste */
    async _kommentarErledigen(comment: InlineComment): Promise<boolean> {
      try {
        const response = await fetch(`${config.urls.comment}${comment.id}/resolve/`, {
          method: 'POST',
          headers: { 'X-Requested-With': 'XMLHttpRequest', 'X-CSRFToken': csrfToken() },
        })
        const data: JsonResponse = await response.json()
        if (data.success) {
          comment.is_resolved = true
          if (editor) editor.commands.unsetCommentMark(comment.mark_id)
          await this.reloadCommentsSidebar()
          return true
        }
      } catch {
        // Meldung unten
      }
      showToast('Fehler beim Erledigen.', 'error')
      return false
    },

    /** Dialog eines Ablaufschritts öffnen (Kopfzeile, Infozeile, Menü „Ablauf“) */
    ablaufDialog(key: AblaufDialog): void {
      this.menueSchliessen()
      this.ablaufFehler = ''
      if (key === 'abstimmung' && !this.abstimmungAuswahl.length) {
        this.abstimmungAuswahl = readJsonScript<string[]>(ABSTIMMUNG_ID) ?? []
        // Ohne Stimmberechtigte (Recht „Stimmrecht“ nicht vergeben) gleich die Auswahl zeigen
        this.abstimmungAuswahlOffen = !this.abstimmungAuswahl.length
      }
      this.dialog = key
    },

    ablaufDialogSchliessen(): void {
      if (!this.ablaufLaeuft) this.dialog = ''
    },

    // ---- Wasserzeichen „Entwurf“ und „Als Vorlage speichern“ (#1600, Befehle von Work #1590) ----

    /** Dokument als Entwurf kennzeichnen oder die Kennzeichnung aufheben; wirkt sofort im Editor und im PDF */
    async entwurfUmschalten(): Promise<void> {
      if (this.entwurfLaeuft || !config.urls.befehle) return
      this.entwurfLaeuft = true
      const neu = !this.draftMark
      const antwort = await befehlSenden(config.urls.befehle, 'work.document.set_draft_mark', {
        document: this.motionId,
        draft_mark: neu,
      })
      this.entwurfLaeuft = false
      if (!antwort.ok) {
        showToast(antwort.meldung, 'error')
        return
      }
      this.draftMark = neu
      this._satzAnwenden()
      showToast(neu ? 'Als Entwurf gekennzeichnet.' : 'Kennzeichnung als Entwurf aufgehoben.', 'success')
    },

    vorlageDialogOeffnen(): void {
      const angaben = config.vorlageSpeichern
      if (!angaben) return
      this.menueSchliessen()
      this.vorlageName = this.title
      this.vorlageBriefpapierName = ''
      // Vermerke der Verwaltung (Antragsnummer, Eingang) gehören nicht in eine Vorlage: vorab abgewählt
      this.vorlageTexte = angaben.briefpapierTexte.map(({ text, vermerk }) => ({ text, vermerk, behalten: !vermerk }))
      this.vorlageFehler = ''
      this.vorlageAngelegt = ''
      this.dialog = 'vorlage'
    },

    vorlageDialogSchliessen(): void {
      if (!this.vorlageLaeuft) this.dialog = ''
    },

    /** Erst sichern (die Vorlage nimmt den gespeicherten Text), dann den Befehl senden */
    async vorlageSpeichern(): Promise<void> {
      if (this.vorlageLaeuft || !config.urls.befehle) return
      const name = this.vorlageName.trim()
      if (!name) {
        this.vorlageFehler = 'Bitte einen Namen für die Vorlage angeben.'
        return
      }
      this.vorlageLaeuft = true
      this.vorlageFehler = ''
      if (this.hasUnsavedChanges() && !(await this.save())) {
        this.vorlageLaeuft = false
        this.vorlageFehler = 'Das Dokument ließ sich gerade nicht speichern. Bitte erneut versuchen.'
        return
      }
      const inhalt: Record<string, unknown> = { document: this.motionId, name }
      const briefpapierName = this.vorlageBriefpapierName.trim()
      if (briefpapierName) inhalt.letterhead_name = briefpapierName
      const weglassen = this.vorlageTexte.filter((t) => !t.behalten).map((t) => t.text)
      if (weglassen.length) inhalt.omit_letterhead_texts = weglassen
      const antwort = await befehlSenden(config.urls.befehle, 'work.template.create_from_document', inhalt)
      this.vorlageLaeuft = false
      if (!antwort.ok) {
        this.vorlageFehler = antwort.meldung
        return
      }
      this.vorlageAngelegt = name
    },

    /** „Wer stimmt ab“: die Stimmberechtigten (Vorauswahl) oder die geänderte Auswahl */
    get abstimmungWer(): string {
      const vorauswahl = readJsonScript<string[]>(ABSTIMMUNG_ID) ?? []
      const anzahl = this.abstimmungAuswahl.length
      const gleich = anzahl === vorauswahl.length && vorauswahl.every((id) => this.abstimmungAuswahl.includes(id))
      if (!anzahl) return 'Noch niemand ausgewählt'
      if (gleich) return anzahl === 1 ? '1 stimmberechtigtes Mitglied' : `${anzahl} stimmberechtigte Mitglieder`
      return anzahl === 1 ? '1 Mitglied ausgewählt' : `${anzahl} Mitglieder ausgewählt`
    },

    /** Hinweis, wenn Ausgewählte das Dokument erst durch die Anfrage sehen (der Freigabe-Weg gibt es ihnen frei) */
    get abstimmungFreigabeHinweis(): string {
      const ohneZugang = readJsonScript<string[]>(ABSTIMMUNG_OHNE_ZUGANG_ID) ?? []
      const anzahl = this.abstimmungAuswahl.filter((id) => ohneZugang.includes(id)).length
      if (!anzahl) return ''
      return anzahl === 1
        ? 'Eine ausgewählte Person sieht das Dokument bisher nicht und erhält Zugriff zum Lesen und Kommentieren.'
        : `${anzahl} Ausgewählte sehen das Dokument bisher nicht und erhalten Zugriff zum Lesen und Kommentieren.`
    },

    /**
     * „Zur Abstimmung geben“: Status „Interne Absprache“ (falls noch nicht) und je ausgewähltem Mitglied eine
     * Zustimmungsanfrage über den vorhandenen Freigabe-Weg; danach lädt die Seite neu.
     */
    async abstimmungStarten(): Promise<void> {
      if (this.ablaufLaeuft || !config.urls.approvalRequest) return
      if (!this.abstimmungAuswahl.length) {
        this.ablaufFehler = 'Wählen Sie mindestens ein Mitglied aus.'
        return
      }
      if (!(await this._vorNeuladenSichern())) return
      this.ablaufLaeuft = true
      this.ablaufFehler = ''
      this._eigenerStatuswechsel = true
      try {
        if (config.status !== 'internal_review' && config.status !== 'external_review') {
          const response = await fetch(config.urls.status, {
            method: 'POST',
            headers: formHeaders(),
            body: new URLSearchParams({ status: 'internal_review', fenster: fensterId }),
          })
          const data: JsonResponse = await response.json()
          if (!data.success) {
            this.ablaufFehler = data.error || 'Die Abstimmung ließ sich nicht starten.'
            return
          }
        }
        let fehler = 0
        for (const approver of this.abstimmungAuswahl) {
          const response = await fetch(config.urls.approvalRequest, {
            method: 'POST',
            headers: formHeaders(),
            body: new URLSearchParams({ approver, approval_type: this.abstimmungArt }),
          })
          const data: JsonResponse = await response.json().catch(() => ({}))
          if (!response.ok || !data.success) fehler += 1
        }
        if (fehler) {
          showToast(
            fehler === 1
              ? 'Eine Anfrage ließ sich nicht stellen; sie fehlt in der Abstimmung.'
              : `${fehler} Anfragen ließen sich nicht stellen; sie fehlen in der Abstimmung.`,
            'warning',
          )
        }
        this.leaveIntentionally()
        window.setTimeout(() => location.reload(), fehler ? 1500 : 0)
      } catch {
        this.ablaufFehler = 'Die Abstimmung ließ sich nicht starten. Bitte versuchen Sie es erneut.'
      } finally {
        this.ablaufLaeuft = false
        if (!this._leavingIntentionally) this._statuswechselBeendet()
      }
    },

    async ablaufStatus(status: string): Promise<void> {
      this.ablaufLaeuft = true
      await this.changeStatus(status)
      this.ablaufLaeuft = false
    },

    // === Versionsverlauf ===

    async loadRevisions(): Promise<void> {
      if (this.revisionsLoading) return
      this.revisionsLoading = true

      try {
        const response = await fetch(config.urls.revisions, {
          headers: { 'X-Requested-With': 'XMLHttpRequest' },
        })
        const data: JsonResponse = await response.json()
        if (data.success) {
          this.revisions = data.revisions
        }
      } catch (error) {
        console.error('Error loading revisions:', error)
      }

      this.revisionsLoading = false
    },

    async viewRevision(rev: Revision): Promise<void> {
      this.selectedRevision = rev
      this.historyMode = true
      this.revisionLoading = true
      this.revisionViewMode = 'diff'

      try {
        const response = await fetch(`${config.urls.revisions}${rev.id}/`, {
          headers: { 'X-Requested-With': 'XMLHttpRequest' },
        })
        const data: JsonResponse = await response.json()
        if (data.success) {
          this.revisionContent = data.revision.content
          // Diff zwischen Version und aktuellem Inhalt erzeugen
          const currentContent = editor ? this.getContent() : ''
          const MandariEditor = window.MandariEditor
          if (MandariEditor?.renderDiff) {
            this.revisionDiff = MandariEditor.renderDiff(data.revision.content, currentContent)
          } else {
            this.revisionDiff = data.revision.content
          }
        }
      } catch (error) {
        console.error('Error loading revision:', error)
      }

      this.revisionLoading = false
    },

    exitHistoryMode(): void {
      this.historyMode = false
      this.selectedRevision = null
      this.revisionDiff = ''
      this.revisionContent = ''
    },

    async restoreRevision(rev: Revision): Promise<void> {
      const ok = await confirmAction({
        title: 'Version wiederherstellen',
        message: `Moechten Sie Version ${rev.version} wiederherstellen? Der aktuelle Inhalt wird als neue Version gesichert.`,
        confirmText: 'Wiederherstellen',
        variant: 'info',
      })
      if (!ok) return
      // Der aktuelle Stand wird als Version gesichert: vorher die letzten Eingaben sichern (#1018)
      if (!(await this._vorNeuladenSichern())) return

      // Der Server fordert auch dieses Fenster zum Neuladen auf: keine Meldung „an anderer Stelle gespeichert“ (#1018)
      this._eigenerStatuswechsel = true
      try {
        const response = await fetch(`${config.urls.revisions}${rev.id}/restore/`, {
          method: 'POST',
          headers: {
            'X-Requested-With': 'XMLHttpRequest',
            'X-CSRFToken': csrfToken(),
          },
        })
        const data: JsonResponse = await response.json()
        if (data.success) {
          // Neu laden, um den wiederhergestellten Inhalt zu bekommen
          this.leaveIntentionally()
          location.reload()
        } else {
          showToast('Fehler: ' + (data.error || 'Unbekannter Fehler'), 'error')
        }
      } catch {
        showToast('Fehler beim Wiederherstellen', 'error')
      } finally {
        if (!this._leavingIntentionally) this._statuswechselBeendet()
      }
    },

    formatTimeAgo(isoDate: string): string {
      const date = new Date(isoDate)
      const now = new Date()
      const diffMs = now.getTime() - date.getTime()
      const diffMin = Math.floor(diffMs / 60000)
      const diffHours = Math.floor(diffMs / 3600000)
      const diffDays = Math.floor(diffMs / 86400000)

      if (diffMin < 1) return 'gerade eben'
      if (diffMin < 60) return `vor ${diffMin} Min.`
      if (diffHours < 24) return `vor ${diffHours} Std.`
      if (diffDays < 7) return `vor ${diffDays} Tagen`
      return date.toLocaleDateString('de-DE', { day: '2-digit', month: '2-digit', year: 'numeric' })
    },
  }
})
