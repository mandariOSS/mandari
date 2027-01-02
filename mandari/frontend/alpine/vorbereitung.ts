/**
 * Sitzungsvorbereitung (Alpine-Komponente `vorbereitung`, #856).
 *
 * Baut auf `preparationApp` auf (frontend/alpine/prepare-meeting.ts): Speichern, Position, Notizen,
 * Diskussion mit Echtzeit, Redebeitrag, Anlagen und Anmerkungen sind dieselben Methoden und Endpunkte
 * (#854 ersetzt die Speicherlogik später an einer Stelle). Hier kommt nur hinzu, was
 * die neue Anordnung braucht:
 *
 * - Unterlagen des TOPs als Reiter (Vorlage, Anlagen, eigene Anlagen; Überlauf „n weitere“) mit
 *   Blattansicht über pdf.js und Schriftgröße A−/A+ (frontend/alpine/pdf-blatt.ts)
 * - Reiter der Arbeitsspalte (Begründung, Notiz, Diskussion, Beratungsverlauf, Redebeitrag, Aufgaben), gemerkt im
 *   Browser
 * - Reiter „Beratungsverlauf“: Weg der Vorlage mit Positionen der Organisation, geladen erst beim Öffnen (#1855)
 * - Redebeitrag als Dokument: anlegen bzw. öffnen im Dokumenteditor, Inhalt beim Zurückkehren neu laden (#1861;
 *   `{{ rede_config|json_script:"vorbereitung-rede" }}`)
 * - Aufgaben aus dem TOP (Liste, Anlegen, Abhaken über das Aufgabenboard;
 *   `{{ aufgaben_config|json_script:"vorbereitung-aufgaben" }}`)
 * - Weg der Vorlage durch die Gremien (#1839): Position der letzten Beratung übernehmen, abweichendes Ergebnis bestätigen,
 *   „Es redet“ (Aufgabe „Rede vorbereiten“)
 * - Leiste unten: Position, voriger und nächster TOP, Stand der Vorbereitung
 * - Tagesordnung als Schublade bzw. Blatt, Unterlagen und Position als Blatt am Handy
 * - Sprungmarke `#top-<id>` in der Adresse (Neuladen bleibt beim TOP)
 *
 * Markup: templates/work/meetings/vorbereitung/ (seite.html und Partials). Konfiguration wie bisher aus
 * `{{ prepare_config|json_script:"prepare-config" }}`.
 */

import type { Magics, XDataContext } from 'alpinejs'
import { csrfToken } from '../js/csrf'
import { readJsonScript } from '../js/json-script'
import { type BlattZustand, PdfBlatt } from './pdf-blatt'
import {
  EIGENE_POSITION,
  type PositionsStand,
  type PreparedFile,
  type PreparedItem,
  preparationApp,
  type SupplementaryDoc,
} from './prepare-meeting'

// ---- Typen ---------------------------------------------------------------------------

/** Eine Unterlage des TOPs: Datei aus dem RIS oder eigene Anlage (Datei bzw. Link) */
export interface Unterlage {
  schluessel: string
  art: 'ris' | 'eigen'
  name: string
  istPdf: boolean
  istLink: boolean
  /** Adresse für die Blattansicht (gleiche Herkunft), leer ohne Vorschau */
  vorschau: string
  /** Adresse zum Öffnen im neuen Tab */
  oeffnen: string
  /** Anker der Anmerkungen: `oparl` (RIS-Datei) bzw. `doc` (eigene Anlage) */
  ankerArt: string | undefined
  ankerId: string | undefined
  /** Träger des Anmerkungs-Zählers */
  quelle: PreparedFile | SupplementaryDoc
  meta: string
  /** Eigene Anlage: wer sie angehängt hat, ob sie über die Vorlage geteilt ist, ob sie entfernt werden darf */
  eigene: SupplementaryDoc | null
}

export type Reiter = 'begruendung' | 'notiz' | 'diskussion' | 'verlauf' | 'rede' | 'aufgaben'
export type Blatt = '' | 'tagesordnung' | 'unterlagen' | 'position'

/** Reiter „Aufgaben“: Rechte, Zahl je TOP, Zuweisungsliste (aus dem View) */
export interface AufgabenConfig {
  darfSehen: boolean
  darfAnlegen: boolean
  zahlen: Record<string, number>
  ich: string
  /** Endpunkt des Aufgabenboards (Aktion `toggle_complete`) */
  abhaken: string
  mitglieder: Array<{ id: string; name: string }>
}

export interface Aufgabe {
  id: string
  title: string
  assignee: string
  due: string
  done: boolean
  /** Das Mitglied darf die Aufgabe bearbeiten und damit abhaken */
  canToggle: boolean
  url: string
  /** Abhaken läuft gerade (nur im Browser) */
  sendet?: boolean
}

/** Position der Organisation an einer Station des Beratungsverlaufs (`apps.work.meetings.verlauf`) */
export interface StationPosition {
  code: string
  label: string
  endgueltig: boolean
  ergebnis: string
  begruendung: string
  /** Wer in der Sitzung redet, leer ohne Festlegung (#1839) */
  rede: string
  /** Das Gremium hat anders entschieden als die Fraktion */
  abweichend: boolean
}

/** Beratung der Vorlage in einer Fraktionssitzung (`apps.work.faction.rueckfluss`, Issue #1826) */
export interface StationFraktion {
  /** „Angenommen“, leer ohne Abstimmung */
  beschluss: string
  beschlusstext: string
  notiz: string
  /** Position, die dem Beschluss entspricht; leer ohne Abstimmung */
  position: string
}

/** Eine Station der Vorlage im Reiter „Beratungsverlauf“ (`apps.work.ris.weg`) */
export interface Station {
  /** beratung, fraktion, fassung, stammvorlage, folgevorlage, antwort, bericht, luecke */
  art: string
  /** Gremium, Fraktionssitzung oder Art der verbundenen Vorlage */
  gremium: string
  datum: string
  voraussichtlich: string
  /** past, latest, upcoming, cancelled, undated, expected (`insight_core.services.paper_status.timeline`) */
  zustand: string
  zustandText: string
  /** „vertagt“, „verwiesen“, „abgesetzt“ oder „zurückgezogen“, sonst leer */
  sonderweg: string
  /** „TOP 5.1, Entscheidung, nichtöffentlich“ */
  detail: string
  ergebnis: string
  entscheidet: boolean
  oeffentlich: boolean
  /** „Die Position vom 03.02.2026 bezieht sich auf die frühere Fassung.“ */
  hinweis: string
  /** Wortlaut der Verwaltung */
  zitat: string
  /** Die Station dieser Sitzung */
  hier: boolean
  /** Vorbereitung der dortigen Sitzung (bei Fraktionssitzungen ihr TOP), leer für diese Sitzung */
  vorbereitungUrl: string
  /** Verbundene Vorlage in der Recherche */
  vorlageUrl: string
  position: StationPosition | null
  /** Nur bei Fraktionssitzungen */
  fraktion: StationFraktion | null
}

/** Antwort von `AgendaVerlaufAPIView`: Weg der Vorlage eines TOPs */
export interface WegDerVorlage {
  vorlage: { name: string; reference: string; paperType: string; url: string } | null
  stand: string
  eingebracht: {
    datum: string
    art: string
    von: string
    dokument: { titel: string; status: string; url: string } | null
  } | null
  stationen: Station[]
}

/** Reiter „Redebeitrag“: Recht, Dokumente anzulegen (aus dem View) */
export interface RedeConfig {
  darfDokument: boolean
}

const KEINE_AUFGABEN: AufgabenConfig = {
  darfSehen: false,
  darfAnlegen: false,
  zahlen: {},
  ich: '',
  abhaken: '',
  mitglieder: [],
}

interface Gruppe {
  titel: string
  items: PreparedItem[]
}

// ---- Konstanten ----------------------------------------------------------------------

/** Zoomfaktoren relativ zur Seitenbreite; Stufe 3 = Seitenbreite */
export const ZOOM = [0.6, 0.75, 0.9, 1, 1.15, 1.3, 1.5, 1.75, 2, 2.5]
const ZOOM_NORMAL = 3
const SPEICHER_ZOOM = 'mandari.vorbereitung.zoom'
const SPEICHER_REITER = 'mandari.vorbereitung.reiter'
/** Zahl der Beratungen je Vorlage beim letzten Öffnen des Reiters „Beratungsverlauf“ */
const SPEICHER_VERLAUF = 'mandari.vorbereitung.verlauf'
/** So viele Vorlagen merkt sich der Browser dafür */
const VERLAUF_GEMERKT = 200
const REITER: Reiter[] = ['begruendung', 'notiz', 'diskussion', 'verlauf', 'rede', 'aufgaben']
/** Höchstens so lange wartet „Redebeitrag schreiben“ auf laufendes Speichern des Redetexts */
const SPEICHERN_WARTEN_MS = 5000
/** So lange wartet „Fertig“ im Editorfenster auf das Sichern (laufendes Speichern und den aktuellen Stand) */
const SPEICHERN_FENSTER_MS = 10000

type RahmenFenster = Window & { Alpine?: { $data: (el: Element) => unknown } }
type EditorImRahmen = { hasUnsavedChanges?: () => boolean; vorDemSchliessenSichern?: () => Promise<boolean> }

/**
 * Letzte Eingaben des Dokumenteditors im Fenster sichern (Rahmen derselben Herkunft, Alpine-Komponente
 * `documentEditor`): Der Editor wartet ein laufendes Speichern ab und sichert dann den aktuellen Stand; ein Erfolg für
 * einen älteren Stand genügt nicht. true: nichts offen oder gesichert; mit Verbindung zählt wie im Editor die
 * Bestätigung des Servers.
 */
async function editorImRahmenSichern(): Promise<boolean> {
  const rahmen = document.querySelector<HTMLIFrameElement>('.vb-editor-rahmen iframe')
  let fenster: RahmenFenster | null = null
  try {
    fenster = rahmen?.contentWindow as RahmenFenster | null
  } catch {
    return true
  }
  const el = fenster?.document?.querySelector('[x-data="documentEditor"]')
  if (!fenster?.Alpine || !el) return true // Editor noch nicht geladen: nichts zu sichern
  const editor = fenster.Alpine.$data(el) as EditorImRahmen
  if (!editor.vorDemSchliessenSichern) return !editor.hasUnsavedChanges?.()
  const frist = new Promise<boolean>((fertig) => window.setTimeout(() => fertig(false), SPEICHERN_FENSTER_MS))
  return Promise.race([editor.vorDemSchliessenSichern(), frist])
}
/** Unter dieser Breite der Fläche (CSS: 60rem) gilt die Handy-Anordnung: ein TOP je Bildschirm */
const SCHMAL = 960
/**
 * Positionen hinter „Andere …“ (vier gleichrangige Werte stehen als Knöpfe in der Leiste): ein Auswahlfeld mit den
 * festen Werten und „Eigener Text …“ (`other`). Bei diesem steht daneben ein Textfeld, das fest an den gewählten TOP
 * gebunden ist (#1856).
 */
export const ANDERE_POSITIONEN = ['defer', 'refer', 'amended', 'info', EIGENE_POSITION]
/** Ungefähre Breite eines Unterlagen-Reiters für die Berechnung des Überlaufs */
const REITER_BREITE = 168

/** Farbklasse des Positionspunkts (immer zusammen mit dem Text) */
export function positionsKlasse(code: string | undefined): string {
  if (code === 'for') return 'zustimmung'
  if (code === 'against') return 'ablehnung'
  if (code === 'abstain') return 'enthaltung'
  if (!code || code === 'open') return 'offen'
  return 'andere'
}

function lesen(schluessel: string): string | null {
  try {
    return window.localStorage.getItem(schluessel)
  } catch {
    return null
  }
}

function merken(schluessel: string, wert: string): void {
  try {
    window.localStorage.setItem(schluessel, wert)
  } catch {
    /* privater Modus: ohne Merken weiter */
  }
}

/** Unterlagen eines TOPs: erst die Dateien aus dem RIS, dann die eigenen Anlagen */
export function unterlagenFuer(item: PreparedItem | null, docs: SupplementaryDoc[]): Unterlage[] {
  if (!item) return []
  const ris: Unterlage[] = (item.files || []).map((f) => ({
    schluessel: `ris:${f.id}`,
    art: 'ris',
    name: f.name,
    istPdf: f.isPdf,
    istLink: false,
    vorschau: f.isPdf ? f.previewUrl : '',
    oeffnen: f.url,
    ankerArt: 'oparl',
    ankerId: f.id,
    quelle: f,
    meta: ['Aus dem Ratsinformationssystem', f.isPdf ? 'PDF' : '', f.size].filter(Boolean).join(', '),
    eigene: null,
  }))
  const eigene: Unterlage[] = docs.map((d) => {
    const istPdf = !!d.is_pdf
    const istLink = d.document_type === 'link'
    return {
      schluessel: `eigen:${d.id}`,
      art: 'eigen',
      name: d.title,
      istPdf,
      istLink,
      vorschau: istPdf ? String(d.preview_url || '') : '',
      // PDF im neuen Tab ansehen: Die Adresse ohne `?vorschau` liefert die Datei als Download
      oeffnen: istPdf && d.preview_url ? String(d.preview_url) : String(d.url || ''),
      ankerArt: d.preview_kind,
      ankerId: d.preview_id,
      quelle: d,
      meta: [istLink ? 'Link' : 'Eigene Anlage', d.added_by ? `von ${d.added_by}` : ''].filter(Boolean).join(' '),
      eigene: d,
    }
  })
  return [...ris, ...eigene]
}

/**
 * Objekte zusammenführen, ohne Getter auszuwerten (Spread würde `filteredItems` usw. einfrieren).
 * Die Methoden von `erweiterung` sehen per ThisType alle Felder beider Teile.
 */
function erweitere<B extends object, E extends object>(
  basis: B,
  erweiterung: E & ThisType<B & E & XDataContext & Magics<B & E>>,
): B & E {
  const ziel = {}
  Object.defineProperties(ziel, Object.getOwnPropertyDescriptors(basis))
  Object.defineProperties(ziel, Object.getOwnPropertyDescriptors(erweiterung))
  return ziel as B & E
}

/** Gemerkte Zahl der Beratungen je Vorlage; Unlesbares zählt als nichts gemerkt */
function gemerkteBeratungen(wert: string | null): Record<string, number> {
  try {
    const daten: unknown = JSON.parse(wert || '{}')
    return daten && typeof daten === 'object' && !Array.isArray(daten) ? (daten as Record<string, number>) : {}
  } catch {
    return {}
  }
}

// ---- Komponente ----------------------------------------------------------------------

/** Alpine-Komponente: `x-data="vorbereitung"` */
export function vorbereitung() {
  const basis = preparationApp()
  // Methoden der Grundkomponente, die hier erweitert werden
  const basisSelectItem = basis.selectItem
  const basisLoadDocs = basis.loadDocs
  const basisKeydown = basis.handleKeydown
  const basisAddLink = basis.addLink
  const basisUploadFile = basis.uploadFile
  const basisDeleteDoc = basis.deleteDoc

  // Außerhalb der Reaktivität: pdf.js-Ansicht und Wurzelelement
  let blatt: PdfBlatt | null = null
  let wurzel: HTMLElement | null = null
  let reiterBeobachter: ResizeObserver | null = null
  let arbeitBeobachter: ResizeObserver | null = null
  let zurueckBeobachter: (() => void) | null = null
  /** Weg der Vorlage je TOP; zeigt beim erneuten Öffnen sofort den letzten Stand, während neu geladen wird */
  const verlaufGemerkt = new Map<string, WegDerVorlage>()

  const gespeicherterZoom = Number.parseInt(lesen(SPEICHER_ZOOM) || '', 10)
  const gespeicherterReiter = lesen(SPEICHER_REITER) as Reiter | null
  const aufgabenConfig = readJsonScript<AufgabenConfig>('vorbereitung-aufgaben') || KEINE_AUFGABEN
  const reiterListe = REITER.filter((r) => r !== 'aufgaben' || aufgabenConfig.darfSehen)
  const meetingsBasis = `/work/${basis.orgSlug}/meetings`
  const redeConfig = readJsonScript<RedeConfig>('vorbereitung-rede') || { darfDokument: false }

  return erweitere(basis, {
    unterlageIndex: 0,
    _gezeigt: '',
    zoomStufe: Number.isInteger(gespeicherterZoom)
      ? Math.min(ZOOM.length - 1, Math.max(0, gespeicherterZoom))
      : ZOOM_NORMAL,
    zoomMax: ZOOM.length - 1,
    blattZustand: '' as '' | BlattZustand,
    seite: 1,
    seitenzahl: 0,
    anmerkungenOffen: false,
    reiter: (gespeicherterReiter && reiterListe.includes(gespeicherterReiter)
      ? gespeicherterReiter
      : 'notiz') as Reiter,
    durchlaufSendet: false,
    aufgabenConfig,
    aufgaben: [] as Aufgabe[],
    aufgabenLaden: false,
    aufgabeTitel: '',
    aufgabeZustaendig: aufgabenConfig.ich,
    aufgabeFaellig: '',
    aufgabeFehler: '',
    aufgabeSendet: false,
    verlaufDaten: null as WegDerVorlage | null,
    verlaufLaedt: false,
    verlaufFehler: '',
    verlaufStand: gemerkteBeratungen(lesen(SPEICHER_VERLAUF)),
    redeConfig,
    /** „Hier kurz notieren“ gewählt: der Editor in der Vorbereitung statt eines Dokuments */
    redeHier: false,
    redeDokumentSendet: false,
    redeFehler: '',
    /** Dokumenteditor im Fenster: Adresse der eingebetteten Editorseite, leer = Fenster zu */
    editorFenster: '',
    editorFensterTitel: '',
    editorFensterSichert: false,
    editorFensterFehler: '',
    blatt: '' as Blatt,
    menueOffen: false,
    weitereOffen: false,
    sitzungsnotizenOffen: false,
    anlageOffen: false,
    sichtbareReiter: 3,

    // ---------- Berechnet ----------
    get unterlagen(): Unterlage[] {
      return unterlagenFuer(this.selectedItem, this.docs)
    },
    get aktiveUnterlage(): Unterlage | null {
      return this.unterlagen[this.unterlageIndex] || null
    },
    /** Zeigt pdf.js die PDF-Unterlage nicht (ältere Browser, Ladefehler), übernimmt der PDF-Betrachter des Browsers */
    get ersatzVorschau(): string {
      const u = this.aktiveUnterlage
      return this.blattZustand === 'fehler' && u?.istPdf ? u.vorschau : ''
    },
    get sichtbareUnterlagen(): Unterlage[] {
      const alle = this.unterlagen
      // Passt alles bis auf eine, zeigt „1 weitere“ nicht mehr Platz als der Reiter selbst
      const zahl = alle.length <= this.sichtbareReiter + 1 ? alle.length : this.sichtbareReiter
      return alle.slice(0, zahl)
    },
    get weitereUnterlagen(): Unterlage[] {
      return this.unterlagen.slice(this.sichtbareUnterlagen.length)
    },
    get aktiveIstWeitere(): boolean {
      return this.unterlageIndex >= this.sichtbareUnterlagen.length
    },
    get istAndere(): boolean {
      return !!this.selectedItem && ANDERE_POSITIONEN.includes(this.selectedItem.position)
    },
    /** Wert des Auswahlfelds „Andere …“: die gewählte weitere Position des TOPs, sonst leer („Andere …“) */
    get andereWahl(): string {
      return this.istAndere && this.selectedItem ? this.selectedItem.position : ''
    },
    /**
     * Textfeld der eigenen Position zeigen: nur bei „Eigener Text …“ und nicht bei verdecktem nichtöffentlichem TOP
     * (#1201, das Auswahlfeld nennt dann nur „Eigener Text …“)
     */
    get eigenerTextSichtbar(): boolean {
      const item = this.selectedItem
      return !!item && item.position === EIGENE_POSITION && !this.noeVerdeckt(item)
    },
    /** Nur TOPs mit Vorlage zählen („2 von 9 Vorlagen mit Position“); ohne Vorlagen alle TOPs */
    get standText(): string {
      const mitVorlage = this.items.filter((i) => i.paper)
      if (mitVorlage.length === 0) {
        return `${this.positionedCount} von ${this.items.length} TOPs mit Position`
      }
      const gesetzt = mitVorlage.filter((i) => i.position && i.position !== 'open').length
      return `${gesetzt} von ${mitVorlage.length} Vorlagen mit Position`
    },
    get standKurz(): string {
      const mitVorlage = this.items.filter((i) => i.paper)
      const basis = mitVorlage.length ? mitVorlage : this.items
      const gesetzt = basis.filter((i) => i.position && i.position !== 'open').length
      return `${gesetzt} von ${basis.length} mit Position`
    },
    /** Kurzer Speicherstand für den Kopf; die ganze Meldung steht im Tooltip (`saveStatusText`) */
    get speicherText(): string {
      if (this.saveRetrying > 0) {
        if (this.saveAnmeldung) return 'Nicht gespeichert – bitte anmelden'
        if (this.saveOffline) return 'Nicht gespeichert – offline'
        return 'Nicht gespeichert – wird wiederholt'
      }
      if (this.pendingSaves > 0) return 'Wird gespeichert …'
      if (this.saveError) return 'Nicht gespeichert'
      if (this.lastSavedAt) return `Gespeichert um ${this.lastSavedAt}`
      return 'Automatisch gespeichert'
    },
    get aufgabenZahl(): number {
      return (this.selectedItemId && this.aufgabenConfig.zahlen[this.selectedItemId]) || 0
    },
    get topIndex(): number {
      return this.items.findIndex((i) => i.id === this.selectedItemId)
    },
    get vorigerTop(): PreparedItem | null {
      return this.topIndex > 0 ? this.items[this.topIndex - 1] : null
    },
    get naechsterTop(): PreparedItem | null {
      const i = this.topIndex
      return i >= 0 && i < this.items.length - 1 ? this.items[i + 1] : null
    },
    get gruppen(): Gruppe[] {
      const liste = this.filteredItems
      if (liste.every((i) => i.isPublic !== false)) return [{ titel: '', items: liste }]
      return [
        { titel: 'Öffentlicher Teil', items: liste.filter((i) => i.isPublic !== false) },
        { titel: 'Nichtöffentlicher Teil', items: liste.filter((i) => i.isPublic === false) },
      ].filter((g) => g.items.length > 0)
    },
    /** Rolle dieser Sitzung in der Beratungsfolge (z. B. „Entscheidung“) */
    get rolleHier(): string {
      const folge = (this.selectedItem?.paper?.consultations || []) as Array<Record<string, unknown>>
      const hier = folge.find((c) => c.isCurrent)
      return hier ? String(hier.role || '') : ''
    },
    /** Art, Aktenzeichen und Rolle dieser Sitzung; der Titel der Vorlage nur, wenn er vom TOP abweicht */
    get vorlageZeile(): string {
      const item = this.selectedItem
      const paper = item?.paper
      if (!item || !paper) return ''
      const titel = paper.name && paper.name.trim() !== item.name.trim() ? paper.name : ''
      return [titel, paper.paperType, paper.reference, this.rolleHier].filter(Boolean).join(' · ')
    },
    get verlauf(): Array<Record<string, unknown>> {
      return (this.selectedItem?.crossPositions || []) as Array<Record<string, unknown>>
    },
    /**
     * Reiter „Redebeitrag“ ohne Inhalt: Auswahl zeigen (als Dokument schreiben, Dokument verknüpfen, hier notieren).
     * Ohne Recht auf Dokumente gleich der Editor hier.
     */
    get redeStart(): boolean {
      const item = this.selectedItem
      return (
        !!item && this.redeConfig.darfDokument && !this.redeHier && !item.hasSpeechNote && !item.speechLinkedDocument
      )
    },

    // ---------- Start ----------
    init(): void {
      wurzel = this.$el
      // Wie preparationApp.init, aber mit Sprungmarke: Neuladen bleibt beim TOP
      const ziel = this.topAusAdresse()
      if (ziel) this.selectItem(ziel)
      else if (this.items.length > 0) this.selectItem(this.items[0].id)
      this.startSpeicherwache()
      this.beobachteReiterleiste()
      this.beobachteRueckkehr()
    },

    destroy(): void {
      blatt?.beenden()
      blatt = null
      reiterBeobachter?.disconnect()
      arbeitBeobachter?.disconnect()
      if (zurueckBeobachter) {
        document.removeEventListener('visibilitychange', zurueckBeobachter)
        window.removeEventListener('focus', zurueckBeobachter)
        zurueckBeobachter = null
      }
      this.teardownRealtime()
    },

    topAusAdresse(): string | null {
      const treffer = /^#top-([0-9a-f-]{36})$/i.exec(window.location.hash)
      if (!treffer) return null
      return this.items.some((i) => i.id === treffer[1]) ? treffer[1] : null
    },

    istSchmal(): boolean {
      return !!wurzel && wurzel.clientWidth < SCHMAL
    },

    // ---------- TOP-Auswahl ----------
    selectItem(itemId: string): void {
      const wechsel = this.selectedItemId !== itemId
      basisSelectItem.call(this, itemId)
      if (!wechsel) return
      this.unterlageIndex = 0
      this._gezeigt = ''
      this.weitereOffen = false
      this.redeHier = false
      this.redeFehler = ''
      this.verlaufDaten = null
      this.verlaufFehler = ''
      this.verlaufLaedt = false
      if (this.reiter === 'verlauf') void this.ladeVerlauf()
      if (this.blatt === 'tagesordnung' || this.blatt === 'position') this.blatt = ''
      this.zeigeUnterlage()
      this.aufgaben = []
      this.aufgabeFehler = ''
      if (this.reiter === 'aufgaben') void this.ladeAufgaben()
      try {
        window.history.replaceState(null, '', `#top-${itemId}`)
      } catch {
        /* ohne Sprungmarke weiter */
      }
    },

    zuTop(item: PreparedItem | null): void {
      if (item) this.selectItem(item.id)
    },

    handleKeydown(e: KeyboardEvent): void {
      const ziel = e.target as HTMLElement | null
      // In der Blattansicht scrollen die Pfeiltasten das Dokument
      if (ziel?.closest?.('[data-eigene-tasten]')) return
      if (this.blatt || this.sitzungsnotizenOffen || this.anlageOffen || this.menueOffen || this.weitereOffen) return
      // Im Fenster des Dokumenteditors wechseln Tasten nicht den TOP dahinter
      if (this.editorFenster) return
      basisKeydown.call(this, e)
    },

    // ---------- Unterlagen ----------
    async loadDocs(): Promise<void> {
      await basisLoadDocs.call(this)
      // Kamen eigene Anlagen dazu, zeigt die Fläche die gewählte (bei TOPs ohne RIS-Dateien die erste)
      this.zeigeUnterlage()
    },

    waehleUnterlage(index: number): void {
      this.unterlageIndex = index
      this.weitereOffen = false
      this.zeigeUnterlage()
    },

    /** Unterlage am Handy als Blatt öffnen */
    unterlageAlsBlatt(index: number): void {
      this.blatt = 'unterlagen'
      this.waehleUnterlage(index)
    },

    zeigeUnterlage(): void {
      if (this.unterlageIndex >= this.unterlagen.length) this.unterlageIndex = 0
      const u = this.aktiveUnterlage
      // Am Handy lädt die Unterlage erst, wenn das Blatt offen ist (kein Download je TOP-Wechsel)
      const aufgeschoben = this.istSchmal() && this.blatt !== 'unterlagen'
      const schluessel = u && !aufgeschoben ? u.schluessel : ''
      if (schluessel === this._gezeigt) return
      this._gezeigt = schluessel
      if (!u || aufgeschoben || !u.istPdf || !u.vorschau) {
        blatt?.schliessen()
        this.blattZustand = ''
        this.seitenzahl = 0
        this.closePreview()
        return
      }
      this.openPreview(u.ankerArt, u.ankerId, u.name, u.vorschau, u.oeffnen, u.quelle)
      void this.$nextTick(() => {
        const flaeche = this.$refs.blatt
        if (!flaeche) return
        if (!blatt) {
          blatt = new PdfBlatt(flaeche, {
            seite: (seite, seiten) => {
              this.seite = seite
              this.seitenzahl = seiten
              // Neue Anmerkung bezieht sich auf die sichtbare Seite, solange dort nicht getippt wird
              const aktiv = document.activeElement
              if (!aktiv?.closest?.('#anmerkung-neu')) this.newAnnotationPage = seite
            },
            zustand: (zustand) => {
              this.blattZustand = zustand
            },
          })
        }
        void blatt.oeffnen(u.vorschau, ZOOM[this.zoomStufe])
      })
    },

    zoomen(richtung: number): void {
      const stufe = Math.min(ZOOM.length - 1, Math.max(0, this.zoomStufe + richtung))
      if (stufe === this.zoomStufe) return
      this.zoomStufe = stufe
      merken(SPEICHER_ZOOM, String(stufe))
      blatt?.zoom(ZOOM[stufe])
    },

    // Seitensprung der Anmerkungen: in der Blattansicht scrollen statt die Vorschau neu zu laden
    previewGotoPage(page: number | string): void {
      const nr = Math.max(1, Number.parseInt(String(page), 10) || 1)
      this.newAnnotationPage = nr
      blatt?.zurSeite(nr)
    },

    async addLink(): Promise<void> {
      const vorher = this.docs.length
      await basisAddLink.call(this)
      if (this.docs.length > vorher) this.nachHinzufuegen()
    },

    async uploadFile(event: Event): Promise<void> {
      const vorher = this.docs.length
      await basisUploadFile.call(this, event)
      if (this.docs.length > vorher) this.nachHinzufuegen()
    },

    nachHinzufuegen(): void {
      this.anlageOffen = false
      this.waehleUnterlage(this.unterlagen.length - 1)
    },

    async deleteDoc(doc: SupplementaryDoc): Promise<void> {
      await basisDeleteDoc.call(this, doc)
      if (!this.docs.some((d) => d.id === doc.id)) {
        this.unterlageIndex = Math.min(this.unterlageIndex, Math.max(0, this.unterlagen.length - 1))
        this._gezeigt = ''
        this.zeigeUnterlage()
      }
    },

    /** Pfeiltasten zwischen den sichtbaren Unterlagen-Reitern (Muster „Tabs“) */
    unterlagenTaste(e: KeyboardEvent): void {
      const letzte = this.sichtbareUnterlagen.length - 1
      const jetzt = Math.min(this.unterlageIndex, letzte)
      let neu = jetzt
      if (e.key === 'ArrowRight') neu = Math.min(letzte, jetzt + 1)
      else if (e.key === 'ArrowLeft') neu = Math.max(0, jetzt - 1)
      else if (e.key === 'Home') neu = 0
      else if (e.key === 'End') neu = letzte
      else return
      e.preventDefault()
      e.stopPropagation()
      this.waehleUnterlage(neu)
      void this.$nextTick(() => document.getElementById(`unterlage-${neu}`)?.focus())
    },

    /**
     * Anzahl sichtbarer Unterlagen-Reiter aus der Breite der Leiste; wird die Reiterleiste der Arbeitsspalte schmaler
     * als ihre Reiter (Handy, schmales Fenster), bleibt der gewählte Reiter im Blick
     */
    beobachteReiterleiste(): void {
      if (typeof ResizeObserver === 'undefined') return
      const arbeit = wurzel?.querySelector<HTMLElement>('.vb-reiter')
      if (arbeit) {
        arbeitBeobachter = new ResizeObserver(() => this.reiterInDenBlick())
        arbeitBeobachter.observe(arbeit)
      }
      const leiste = this.$refs.unterlagenleiste
      if (!leiste) return
      reiterBeobachter = new ResizeObserver(() => {
        // Platz für Werkzeuge (A−, A+, Anmerkungen, Öffnen, Anlage) und „n weitere“
        const frei = leiste.clientWidth - 260
        this.sichtbareReiter = Math.max(1, Math.floor(frei / REITER_BREITE))
      })
      reiterBeobachter.observe(leiste)
    },

    // ---------- Arbeitsspalte ----------
    reiterWaehlen(reiter: Reiter): void {
      this.reiter = reiter
      merken(SPEICHER_REITER, reiter)
      if (reiter === 'rede') void this.syncSpeechEditor()
      if (reiter === 'aufgaben') void this.ladeAufgaben()
      if (reiter === 'verlauf') void this.ladeVerlauf()
      // Am Handy passen nicht alle Reiter in die Breite: den gewählten in den Blick holen
      void this.$nextTick(() =>
        document.getElementById(`reiter-${reiter}`)?.scrollIntoView({ block: 'nearest', inline: 'nearest' }),
      )
    },

    /** Gewählten Reiter der Arbeitsspalte waagerecht in den Blick holen, ohne die Seite zu scrollen */
    reiterInDenBlick(): void {
      const tab = document.getElementById(`reiter-${this.reiter}`)
      const leiste = tab?.parentElement
      if (!tab || !leiste || leiste.scrollWidth <= leiste.clientWidth) return
      const rand = leiste.getBoundingClientRect()
      const lage = tab.getBoundingClientRect()
      if (lage.left < rand.left) leiste.scrollLeft -= rand.left - lage.left + 8
      else if (lage.right > rand.right) leiste.scrollLeft += lage.right - rand.right + 8
    },

    /** Pfeiltasten in der Reiterleiste (Muster „Tabs“ der WAI-ARIA-Praxis) */
    reiterTaste(e: KeyboardEvent): void {
      const i = reiterListe.indexOf(this.reiter)
      let neu = i
      if (e.key === 'ArrowRight') neu = (i + 1) % reiterListe.length
      else if (e.key === 'ArrowLeft') neu = (i - 1 + reiterListe.length) % reiterListe.length
      else if (e.key === 'Home') neu = 0
      else if (e.key === 'End') neu = reiterListe.length - 1
      else return
      e.preventDefault()
      e.stopPropagation()
      this.reiterWaehlen(reiterListe[neu])
      void this.$nextTick(() => document.getElementById(`reiter-${reiterListe[neu]}`)?.focus())
    },

    // ---------- Beratungsverlauf (#1855) ----------
    /** Weg der Vorlage des gewählten TOPs laden; der zuletzt geladene Stand steht sofort da */
    async ladeVerlauf(): Promise<void> {
      const item = this.selectedItem
      if (!item) return
      const gemerkt = verlaufGemerkt.get(item.id)
      if (gemerkt) this.verlaufDaten = gemerkt
      this.verlaufLaedt = true
      this.verlaufFehler = ''
      try {
        const data = await this.fetchJson(`${meetingsBasis}/${this.meetingId}/verlauf/${item.id}/`)
        if (this.selectedItemId !== item.id) return
        if (!data) {
          if (!gemerkt) this.verlaufFehler = 'Der Beratungsverlauf ließ sich nicht laden. Bitte erneut versuchen.'
          return
        }
        const weg = data as WegDerVorlage
        verlaufGemerkt.set(item.id, weg)
        this.verlaufDaten = weg
        this.verlaufGesehen(item)
      } finally {
        if (this.selectedItemId === item.id) this.verlaufLaedt = false
      }
    },

    /** Neues aus dem RIS oder eine Position aus einem anderen Gremium: den geöffneten Reiter auffrischen */
    verlaufAuffrischen(): void {
      if (this.reiter === 'verlauf') void this.ladeVerlauf()
    },

    /** Merken, wie viele Beratungen die Vorlage beim Öffnen des Reiters hatte (Punkt am Reiter bei einer neuen) */
    verlaufGesehen(item: PreparedItem): void {
      const vorlage = item.paper
      if (!vorlage) return
      const { [vorlage.id]: _, ...uebrige } = this.verlaufStand
      const bisher = Object.entries(uebrige).slice(1 - VERLAUF_GEMERKT)
      this.verlaufStand = { ...Object.fromEntries(bisher), [vorlage.id]: vorlage.consultationCount }
      merken(SPEICHER_VERLAUF, JSON.stringify(this.verlaufStand))
    },

    /**
     * Wartet im Reiter etwas? Ein Vorschlag aus der letzten Beratung, ein abweichendes Ergebnis oder eine Beratung, die
     * seit dem letzten Öffnen dazugekommen ist. Als Text für Vorleser, leer ohne Anlass.
     */
    get verlaufHinweis(): string {
      const item = this.selectedItem
      if (!item) return ''
      if (item.carried) return 'Vorschlag wartet'
      if (item.deviation) return 'Ergebnis weicht ab'
      const gesehen = item.paper ? this.verlaufStand[item.paper.id] : undefined
      return gesehen !== undefined && (item.paper?.consultationCount ?? 0) > gesehen ? 'neue Beratung' : ''
    },

    /** „20.02.2026“, „voraussichtlich 12.03.2026“ oder „Termin unbekannt“ */
    stationDatum(s: Station): string {
      if (s.datum) return s.datum
      if (s.voraussichtlich) return `voraussichtlich ${s.voraussichtlich}`
      return 'Termin unbekannt'
    },

    /** Zustand als Wort neben dem Datum; „beraten“ und „voraussichtlich“ (steht schon am Datum) ohne */
    stationZustand(s: Station): string {
      if (s.sonderweg) return s.sonderweg
      if (s.zustand === 'past' || s.zustand === 'expected' || s.zustand === 'undated') return ''
      return s.zustandText
    },

    /**
     * Position an einer Station als Text. Für diese Sitzung gilt die Position aus der Leiste (auch ungespeichert
     * aktuell), sonst die gespeicherte Position der dortigen Vorbereitung.
     */
    stationPosition(s: Station): { code: string; text: string } | null {
      if (s.hier) {
        const item = this.selectedItem
        if (!item?.position || item.position === 'open') return null
        const zusatz = item.isFinal ? ', endgültig' : ''
        return { code: item.position, text: `${this.posText(item)}${zusatz}` }
      }
      const p = s.position
      if (!p?.code || p.code === 'open') return null
      return { code: p.code, text: `${p.label}${p.endgueltig ? ', endgültig' : ''}` }
    },

    /** „. Anders entschieden. Rede: Dana Kaya“ hinter der Position einer Station */
    stationZusatz(s: Station): string {
      if (s.hier || !s.position) return ''
      const teile = [
        s.position.abweichend ? 'Anders entschieden' : '',
        s.position.rede ? `Rede: ${s.position.rede}` : '',
      ]
      return teile
        .filter(Boolean)
        .map((teil) => `. ${teil}`)
        .join('')
    },

    /** Nichtöffentlicher TOP einer Fraktionssitzung, solange Nichtöffentliches verdeckt ist (#1201) */
    stationVerdeckt(s: Station): boolean {
      const sichtschutz = this.$store.noe as { sichtbar?: boolean } | undefined
      return !!s.fraktion && !s.oeffentlich && sichtschutz?.sichtbar !== true
    },

    /** Lässt sich der Beschluss der Fraktion noch als Position übernehmen? */
    beschlussUebernehmbar(s: Station): boolean {
      const code = s.fraktion?.position
      return !!code && !this.stationVerdeckt(s) && this.selectedItem?.position !== code
    },

    /** Beschluss der Fraktion als Position dieses TOPs setzen; gespeichert wird wie aus der Leiste */
    beschlussUebernehmen(s: Station): void {
      if (s.fraktion?.position) this.setPosition(s.fraktion.position)
    },

    // ---------- Redebeitrag als Dokument (#1861) ----------
    /**
     * Redebeitrag im Dokumenteditor schreiben: legt beim ersten Mal ein Dokument „Redebeitrag zu TOP …“ in
     * „Redebeiträge / <Sitzung>“ an (Text aus der Vorbereitung wird übernommen) und verknüpft es; danach öffnet es das
     * verknüpfte Dokument. Der Editor öffnet im Fenster über der Vorbereitung.
     */
    async redebeitragAlsDokument(): Promise<void> {
      const item = this.selectedItem
      if (!item || this.redeDokumentSendet || !this.redeConfig.darfDokument) return
      this.redeDokumentSendet = true
      this.redeFehler = ''
      try {
        // Eben getippter Redetext gehört ins Dokument: laufendes Speichern abwarten
        await this.speichernAbwarten()
        const resp = await fetch(`${meetingsBasis}/${this.meetingId}/speech/${item.id}/dokument/`, {
          method: 'POST',
          headers: { 'X-CSRFToken': csrfToken() },
        })
        const data = (await resp.json().catch(() => null)) as {
          speech?: { linked_document: { id: string; title: string } | null; content: string; is_shared: boolean }
          editor_url?: string
          error?: string
        } | null
        if (!resp.ok || !data?.speech || !data.editor_url) {
          this.redeFehler = data?.error || 'Das Dokument konnte nicht angelegt werden. Bitte erneut versuchen.'
          return
        }
        item.speechLinkedDocument = data.speech.linked_document
        item.speechShared = data.speech.is_shared
        item.hasSpeechNote = true
        if (this.selectedItemId === item.id) {
          this.speechReadonly = true
          this.redeHier = false
          this.applyEditorContent(data.speech.content || '')
        }
        if (this.selectedItemId === item.id) {
          this.editorImFensterOeffnen(data.editor_url, data.speech.linked_document?.title || 'Redebeitrag')
        }
      } catch {
        this.redeFehler = 'Keine Verbindung. Bitte erneut versuchen.'
      } finally {
        this.redeDokumentSendet = false
      }
    },

    /** Anstehendes Speichern sofort senden und abwarten (höchstens einige Sekunden) */
    async speichernAbwarten(): Promise<void> {
      this.flushTimers()
      const ende = Date.now() + SPEICHERN_WARTEN_MS
      while (this.pendingSaves > 0 && Date.now() < ende) {
        await new Promise((fertig) => window.setTimeout(fertig, 100))
      }
    },

    /** Verknüpftes Dokument des Redebeitrags im Editor-Fenster bearbeiten */
    redeDokumentBearbeiten(): void {
      const dokument = this.selectedItem?.speechLinkedDocument
      if (dokument?.title) this.editorImFensterOeffnen(this.dokumentUrl(dokument.id), dokument.title)
    },

    /** Klick auf den Titel des verknüpften Dokuments: im Fenster; mit Strg/Umschalt/⌘ wie gewohnt im neuen Tab */
    dokumentLinkKlick(e: MouseEvent): void {
      if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || e.button !== 0) return
      e.preventDefault()
      this.redeDokumentBearbeiten()
    },

    /**
     * Dokumenteditor im Fenster über der Vorbereitung: die Editorseite derselben Herkunft im Rahmen, ohne Seitenleiste
     * (?eingebettet=1). Die Vorbereitung bleibt dahinter offen.
     */
    editorImFensterOeffnen(url: string, titel: string): void {
      const adresse = new URL(url, window.location.origin)
      adresse.searchParams.set('eingebettet', '1')
      this.editorFensterTitel = titel || 'Redebeitrag'
      this.editorFensterFehler = ''
      this.editorFenster = adresse.pathname + adresse.search
      // Geladen: Fokus in den Rahmen, damit die Tastatur gleich im Editor ist
      void this.$nextTick(() => {
        const rahmen = document.querySelector<HTMLIFrameElement>('.vb-editor-rahmen iframe')
        rahmen?.addEventListener('load', () => rahmen.focus(), { once: true })
      })
    },

    /**
     * „Fertig“: erst die letzten Eingaben im Editor sichern (sonst gingen sie mit dem Rahmen verloren), dann schließen
     * und die Vorschau im Reiter neu laden.
     */
    async editorFensterSchliessen(): Promise<void> {
      if (!this.editorFenster || this.editorFensterSichert) return
      this.editorFensterSichert = true
      this.editorFensterFehler = ''
      let gesichert = false
      try {
        gesichert = await editorImRahmenSichern()
      } finally {
        this.editorFensterSichert = false
      }
      if (!gesichert) {
        this.editorFensterFehler =
          'Die letzten Änderungen sind noch nicht gespeichert. Bitte erneut auf „Fertig“ klicken.'
        return
      }
      this.editorFenster = ''
      if (this.selectedItem?.speechLinkedDocument) void this.syncSpeechEditor()
    },

    /** Redebeitrag ohne Dokument in der Vorbereitung notieren */
    redeHierNotieren(): void {
      this.redeHier = true
      void this.syncSpeechEditor(true)
    },

    /**
     * Zurück aus dem Dokumenteditor (Tab wieder sichtbar): Inhalt des verknüpften Dokuments neu laden, damit Vorschau
     * und Teleprompter-Link den geschriebenen Text zeigen.
     */
    beobachteRueckkehr(): void {
      zurueckBeobachter = () => {
        if (document.visibilityState !== 'visible') return
        if (this.reiter === 'rede' && this.selectedItem?.speechLinkedDocument) void this.syncSpeechEditor()
      }
      document.addEventListener('visibilitychange', zurueckBeobachter)
      window.addEventListener('focus', zurueckBeobachter)
    },

    // ---------- Aufgaben aus dem TOP ----------
    aufgabenUrl(itemId: string): string {
      return `${meetingsBasis}/${this.meetingId}/tasks/${itemId}/`
    },

    async ladeAufgaben(): Promise<void> {
      const item = this.selectedItem
      if (!item || !this.aufgabenConfig.darfSehen) return
      this.aufgabenLaden = true
      try {
        const data = await this.fetchJson(this.aufgabenUrl(item.id))
        if (this.selectedItemId !== item.id) return
        if (!data) {
          this.aufgabeFehler = 'Die Aufgaben ließen sich nicht laden. Bitte die Seite neu laden.'
          return
        }
        this.aufgaben = (data.tasks || []) as Aufgabe[]
        this.aufgabenConfig.zahlen[item.id] = this.aufgaben.length
      } finally {
        this.aufgabenLaden = false
      }
    },

    async aufgabeAnlegen(): Promise<void> {
      const item = this.selectedItem
      const titel = this.aufgabeTitel.trim()
      if (!item || !titel || this.aufgabeSendet) return
      this.aufgabeSendet = true
      this.aufgabeFehler = ''
      try {
        const resp = await fetch(this.aufgabenUrl(item.id), {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken() },
          body: JSON.stringify({ title: titel, assigned_to: this.aufgabeZustaendig, due_date: this.aufgabeFaellig }),
        })
        const data = (await resp.json().catch(() => null)) as { task?: Aufgabe; error?: string } | null
        if (!resp.ok || !data?.task) {
          this.aufgabeFehler = data?.error || 'Die Aufgabe konnte nicht angelegt werden.'
          return
        }
        if (this.selectedItemId === item.id) {
          this.aufgaben = [data.task, ...this.aufgaben]
          this.aufgabenConfig.zahlen[item.id] = this.aufgaben.length
        }
        this.aufgabeTitel = ''
        this.aufgabeFaellig = ''
      } catch {
        this.aufgabeFehler = 'Keine Verbindung. Bitte erneut versuchen.'
      } finally {
        this.aufgabeSendet = false
      }
    },

    /**
     * Erledigt umschalten wie die Karte im Aufgabenboard (ohne Protokolleintrag, wieder offen = „Zu erledigen“).
     * `x-model` hat `done` beim Klick schon umgestellt; misslingt die Anfrage, gilt wieder der vorige Stand.
     */
    async aufgabeUmschalten(a: Aufgabe): Promise<void> {
      const vorher = !a.done
      if (!a.canToggle || a.sendet || !this.aufgabenConfig.abhaken) {
        a.done = vorher
        return
      }
      a.sendet = true
      this.aufgabeFehler = ''
      try {
        const resp = await fetch(this.aufgabenConfig.abhaken, {
          method: 'POST',
          headers: { 'X-CSRFToken': csrfToken() },
          body: new URLSearchParams({ action: 'toggle_complete', task_id: a.id }),
        })
        const data = (await resp.json().catch(() => null)) as { is_completed?: boolean } | null
        if (!resp.ok || typeof data?.is_completed !== 'boolean') {
          a.done = vorher
          this.aufgabeFehler = 'Die Aufgabe ließ sich nicht ändern. Bitte erneut versuchen.'
          return
        }
        a.done = data.is_completed
      } catch {
        a.done = vorher
        this.aufgabeFehler = 'Keine Verbindung. Bitte erneut versuchen.'
      } finally {
        a.sendet = false
      }
    },

    // ---------- Position ----------
    /**
     * Auswahlfeld „Andere …“ geändert: feste Position übernehmen, bei „Eigener Text …“ das Textfeld daneben fokussieren,
     * leer zurück auf „Noch offen“ (der Platzhalter „Andere …“ ist nicht wählbar, nur zur Sicherheit). Den Text speichert
     * das Textfeld selbst je TOP (`positionTextGeaendert`).
     */
    andereGewaehlt(event: Event): void {
      const auswahl = event.target as HTMLSelectElement
      if (!this.selectedItem) return
      const code = auswahl.value
      this.setPosition(code || 'open')
      if (code !== EIGENE_POSITION) return
      void this.$nextTick(() => {
        auswahl.parentElement?.querySelector<HTMLInputElement>('input[data-eigene-position]')?.focus()
      })
    },

    // ---------- Weg der Vorlage durch die Gremien (#1839) ----------
    get vorschlagBegruendung(): string {
      const text = this.selectedItem?.carried?.reasoning.trim() || ''
      return text ? `. „${text.length > 200 ? `${text.slice(0, 200).trimEnd()} …` : text}“` : ''
    },
    get ergebnisHerkunft(): string {
      return this.selectedItem?.outcomeSource === 'ris' ? 'aus dem Ratsinformationssystem' : 'nach der Sitzung'
    },
    get ergebnisText(): string {
      return this.outcomeLabels[this.selectedItem?.outcome || ''] || ''
    },
    /**
     * Vorschlag übernehmen oder verwerfen bzw. abweichendes Ergebnis bestätigen. „Übernehmen“ bringt auch die eigenen
     * Redenotizen mit; ein hier schon geschriebener Redetext bleibt.
     */
    async durchlaufEntscheiden(aktion: 'uebernehmen' | 'verwerfen' | 'kenntnis'): Promise<void> {
      const item = this.selectedItem
      if (!item || this.durchlaufSendet) return
      this.durchlaufSendet = true
      try {
        // Eben Getipptes (etwa die Begründung) geht vor: erst sichern, dann entscheiden
        await this.speichernAbwarten()
        const url = `${meetingsBasis}/${this.meetingId}/position/${item.id}/${aktion}/`
        const daten = (await this.apiSave(url)) as
          | (PositionsStand & { speech?: { content: string; title: string; estimated_duration: number } })
          | null
        if (!daten) return
        this.positionAnwenden(item, daten)
        if (aktion !== 'uebernehmen' || !daten.speech?.content || item.hasSpeechNote) return
        item.hasSpeechNote = true
        item.speechTitle = daten.speech.title
        item.speechContent = daten.speech.content
        item.speechDuration = daten.speech.estimated_duration
        if (this.selectedItemId === item.id) this.applyEditorContent(daten.speech.content)
      } finally {
        this.durchlaufSendet = false
      }
    },
    /** „Es redet“ geändert: Die Person bekommt die Aufgabe „Rede vorbereiten“ */
    rednerGeaendert(): void {
      const item = this.selectedItem
      if (item) void this.savePositionFields(item, { speaker: item.speaker })
    },

    endgueltigSetzen(): void {
      const item = this.selectedItem
      if (item) void this.savePositionFields(item, { is_final: item.isFinal })
    },

    positionsKlasse(code: string | undefined): string {
      return positionsKlasse(code)
    },

    /** Zeile „Im Beratungsverlauf“: Ergebnis, endgültig und Begründung als Text */
    verlaufZusatz(cp: Record<string, unknown>): string {
      const teile: string[] = []
      if (cp.outcome_display) teile.push(`Ergebnis: ${String(cp.outcome_display).toLowerCase()}`)
      if (cp.is_final) teile.push('endgültig')
      let text = teile.length ? `, ${teile.join(', ')}.` : '.'
      if (cp.reasoning) text += ` „${String(cp.reasoning)}“`
      return text
    },

    // ---------- Blätter und Menüs ----------
    oeffneBlatt(art: Blatt): void {
      this.blatt = art
      if (art === 'unterlagen') {
        this._gezeigt = ''
        this.zeigeUnterlage()
      }
    },

    schliesseBlatt(): void {
      this.blatt = ''
    },

    sitzungsnotizenOeffnen(): void {
      this.menueOffen = false
      this.sitzungsnotizenOffen = true
    },

    zusammenfassungOeffnen(): void {
      this.menueOffen = false
      void this.openSummary()
    },

    legendeOeffnen(): void {
      this.menueOffen = false
      this.showLegend = true
    },

    /** Blatt „Position“ schließen und die Begründung schreiben */
    zurBegruendung(): void {
      this.schliesseBlatt()
      this.reiterWaehlen('begruendung')
    },
  })
}
