/**
 * Work-Portal – Einstieg für seitenbezogene Alpine-Komponenten (Hotspot-Zerlegung, #174).
 *
 * Wird in templates/work/base_work.html geladen. Jede Komponente lebt in
 * frontend/alpine/<name>.ts und wird hier mit Alpine.data() registriert; Templates
 * referenzieren sie per x-data="name" und liefern Daten per json_script.
 * Registrierung auf Top-Level: main.ts startet Alpine erst bei DOMContentLoaded.
 */

import Alpine from '@alpinejs/csp'

// Beispiel: import { taskBoard } from '../alpine/task-board'
// Alpine.data('taskBoard', taskBoard)

export { Alpine }

// ---- Satz A (#174): Dokumentenliste, Aufgaben-Kanban, Konto-Sicherheit ----------
import {
  documentManager,
  freigabeHerunterladen,
  papierkorbAuswahl,
  teilenHerunterladen,
} from '../alpine/document-manager'
import { securitySettings } from '../alpine/security-settings'
import { dropZone, kanbanBoard, labelPicker } from '../alpine/task-board'
import { fileImportManager, importManager } from '../alpine/task-import'

Alpine.data('documentManager', documentManager)
Alpine.data('papierkorbAuswahl', papierkorbAuswahl)
// Schalter „Herunterladen“ im Dialog „Freigeben“ (Liste und Editor), vorher Inline-Objekt (#172)
Alpine.data('freigabeHerunterladen', freigabeHerunterladen)
Alpine.data('teilenHerunterladen', teilenHerunterladen)
Alpine.data('kanbanBoard', kanbanBoard)
Alpine.data('dropZone', dropZone)
Alpine.data('labelPicker', labelPicker)
Alpine.data('importManager', importManager)
Alpine.data('fileImportManager', fileImportManager)
Alpine.data('securitySettings', securitySettings)

// ---- Dokument-Import (#620) ----------------------------------------------------------
import { documentImport } from '../alpine/document-import'

Alpine.data('documentImport', documentImport)

// ---- Recherche im neuen Erscheinungsbild (#853): Dokumentzeile von Insight (Text aufklappen) ----------------
import { documentText } from '../alpine/insight'

Alpine.data('documentText', documentText)

// ---- Satz B (#174): Fraktionssitzung, TOP-Panel, Fraktions-Einstellungen ----------
import { agendaItemPanel } from '../alpine/agenda-item-panel'
import { beschreibungGrenze } from '../alpine/beschreibung-grenze'
import { deleteConfirmation } from '../alpine/delete-confirmation'
import { factionDetail } from '../alpine/faction-detail'
import { factionTitlePreview } from '../alpine/faction-title-preview'
import { fsTagesordnung } from '../alpine/fs-tagesordnung'
import { fsTopEntwurf } from '../alpine/fs-top-entwurf'
import { fsVorlagenImport } from '../alpine/fs-vorlagen-import'
import { iosInstallHint } from '../alpine/ios-hinweis'
import { tagListe } from '../alpine/tag-liste'

Alpine.data('agendaItemPanel', agendaItemPanel)
Alpine.data('deleteConfirmation', deleteConfirmation)
Alpine.data('factionDetail', factionDetail)
Alpine.data('factionTitlePreview', factionTitlePreview)
Alpine.data('fsTagesordnung', fsTagesordnung)
Alpine.data('fsTopEntwurf', fsTopEntwurf)
// Auswahl im Dialog „Vorlagen in die Tagesordnung importieren“ (Issue #1819)
Alpine.data('fsVorlagenImport', fsVorlagenImport)
// Zähler unter der TOP-Beschreibung, vorher Inline-Objekt mit Methode (#172)
Alpine.data('beschreibungGrenze', beschreibungGrenze)
// Tags beim Anlegen einer Aufgabe, vorher Inline-Objekt mit JSON.parse (#172)
Alpine.data('tagListe', tagListe)
// Hinweis „Zum Home-Bildschirm“ in Safari auf iOS, vorher Inline-Skript (#172)
Alpine.data('iosInstallHint', iosInstallHint)

// ---- Ausgelagerte Inline-Skripte (#172, CSP ohne unsafe-inline) ----------------------------
import { letterheadForm } from '../alpine/letterhead-form'
import { createMotion } from '../alpine/motion-create'
import { colorPicker, logoPreview, partyManager, permissionsManager } from '../alpine/organization-settings'
import { changeRequestForm, dataExport, profilBild } from '../alpine/profile'
import { ticketForm, ticketVerlauf } from '../alpine/support'
import { assignmentHandler } from '../alpine/task-assignment'

Alpine.data('colorPicker', colorPicker)
Alpine.data('logoPreview', logoPreview)
Alpine.data('permissionsManager', permissionsManager)
Alpine.data('partyManager', partyManager)
Alpine.data('letterheadForm', letterheadForm)
Alpine.data('createMotion', createMotion)
Alpine.data('changeRequestForm', changeRequestForm)
Alpine.data('dataExport', dataExport)
Alpine.data('profilBild', profilBild)
Alpine.data('ticketForm', ticketForm)
Alpine.data('ticketVerlauf', ticketVerlauf)
Alpine.data('assignmentHandler', assignmentHandler)

// ---- Sichtschutz für Nichtöffentliches in ganz Work (#1201): Store `noe`, Knopf in der Kopfleiste ------------------
import { registerNoeStore } from '../alpine/noe-sichtschutz'

registerNoeStore(Alpine)

// ---- Neuer Rahmen (#852): Leiste, Raum-Dialog, Blatt „Mehr“, Glocke, Personenmenü -----------------
import { workAltRahmen } from '../alpine/dokument-ansicht'
import { workGlocke, workGruppe, workNeu, workPerson, workRahmen } from '../alpine/work-rahmen'

Alpine.data('workRahmen', workRahmen)
Alpine.data('workGruppe', workGruppe)
Alpine.data('workGlocke', workGlocke)
Alpine.data('workPerson', workPerson)
Alpine.data('workNeu', workNeu)
// Bisheriger Rahmen (templates/work/base_work_alt.html): Seitenleiste und Dokumentansicht, vorher Inline-Objekt (#172)
Alpine.data('workAltRahmen', workAltRahmen)

// ---- Anzeige automatisch speichernder htmx-Formulare (Aufgaben-Panel, #854) ----------------------
import { autosaveAnzeige } from '../alpine/autosave-anzeige'

Alpine.data('autosaveAnzeige', autosaveAnzeige)

// ---- Einstellungen › Fraktionssitzungen: sofort speichern, Rückfrage vor dem Verlassen (#1071) -------------------
import { einstellungenSofort } from '../alpine/einstellungen-sofort'

Alpine.data('einstellungenSofort', einstellungenSofort)

// ---- Recherche: Karte mit Kachel-Proxy, Zeitraum und Ausschnitt (#853) ------------------------------------
import { risKarte } from '../alpine/ris-karte'

Alpine.data('risKarte', risKarte)

// Sitzungskalender (#951) registriert main.ts, Insight nutzt ihn auch (#172)

// ---- Terminumfrage (#1489): weitere Zeile für einen Vorschlag ---------------------------------------------------
import { terminVorschlaege } from '../alpine/termin-umfrage'

Alpine.data('terminVorschlaege', terminVorschlaege)

// ---- Ende-zu-Ende-Verschlüsselung (#1697): Kommentare, Eingabe, Einrichtung; Bibliothek erst bei Bedarf ----------
import { e2eEinrichtung, e2eKommentar, e2eKommentarFormular } from '../alpine/e2e'
import { abmeldenBeobachten } from '../e2e/lokal'

Alpine.data('e2eKommentar', e2eKommentar)
Alpine.data('e2eKommentarFormular', e2eKommentarFormular)
Alpine.data('e2eEinrichtung', e2eEinrichtung)
abmeldenBeobachten()

// ---- Push-Mitteilungen auf diesem Gerät (#1987): Einstellungen; nach einer neuen Anmeldung still erneuern ---------
import { benachrichtigungsWege } from '../alpine/benachrichtigungs-wege'
import { pushGeraet, pushHinweis } from '../alpine/push-geraet'
import { installPushErneuern } from './push'

Alpine.data('pushGeraet', pushGeraet)
Alpine.data('pushHinweis', pushHinweis)
Alpine.data('benachrichtigungsWege', benachrichtigungsWege)
installPushErneuern()
