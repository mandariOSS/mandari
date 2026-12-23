/**
 * mandari – zentraler Frontend-Einstieg (Vite, django-vite).
 *
 * Reihenfolge: HTMX konfigurieren, Alpine-Komponenten und -Stores registrieren,
 * Icon-Observer starten, Alpine starten. Die Globals `htmx`, `Alpine`, `lucide`,
 * `showToast`, `confirmAction`, `bereinigeKiHtml` und `kiMarkdownHtml` bleiben für Templates erhalten.
 */

import collapse from '@alpinejs/collapse'
// CSP-Build: wertet Ausdrücke ohne eval aus, damit die Policy ohne 'unsafe-eval' auskommt (#172). Was er nicht
// ausführen kann, meldet npm run test:alpine-csp; Muster in docs/ENGINEERING_STANDARDS.md, Abschnitt 5.2.
import Alpine from '@alpinejs/csp'
import focus from '@alpinejs/focus'
import { chatApp } from '../alpine/chat-app'
import { dokumentRahmen } from '../alpine/dokument-ansicht'
import {
  documentText,
  kiBewertung,
  merklisteController,
  neighborhoodSubscription,
  questionForm,
} from '../alpine/insight'
import { insightKarte } from '../alpine/insight-karte'
import { insightShell } from '../alpine/insight-shell'
import { kommunenWahl } from '../alpine/kommunen-wahl'
import { meetingCockpit } from '../alpine/meeting-cockpit'
import { neighborhoodApp } from '../alpine/neighborhood'
import { nachAbmeldungVerdecken } from '../alpine/noe-sichtschutz'
import { workGruppe, workPerson, workRahmen } from '../alpine/work-rahmen'
import { installActions } from './actions'
import { confirmAction, confirmDialog } from './alpine/confirm-dialog'
import { registriereCspHelfer } from './alpine/csp-helfer'
import { einmalMeldung, showToast, toastManager } from './alpine/toast'
import { installHellDrucken } from './druck'
import { installEchtzeit } from './echtzeit'
import { alleLoeschen, aufraeumen } from './eingaben-sicherung'
import { installFormBehaviors } from './form-behaviors'
import { setupHtmx } from './htmx-setup'
import { installIconObserver, renderIcons } from './icons'
import { bereinigeKiHtml, kiMarkdownHtml } from './ki-ausgabe'
import { installKiFortschritt } from './ki-fortschritt'
import { initMeetingMap } from './meeting-map'
import { initPaperMap } from './paper-map'
import { initSearchPlaceMap } from './search-place-map'
import { installSitzungsStand } from './sitzung-stand'
import { registerBookmarksStore } from './stores/bookmarks'
import { installTagesordnungSortieren } from './tagesordnung-sortieren'
import { installWebmcpFormulare } from './webmcp'

// ---- HTMX --------------------------------------------------------------------
setupHtmx()

// ---- Echtzeit (Issue #1821): eine Verbindung je Tab, nur mit Live-Bereichen (data-echtzeit) ----
installEchtzeit()
// Bürgerportal ohne WebSocket: Live-Stand öffentlicher Sitzungen per Abruf mit Versionsprüfung (data-sitzung-stand)
installSitzungsStand()

// ---- Deklarative Aktionen (data-confirm, data-href, … statt Inline-Handlern, #172) ----
installActions()
// Formularhelfer (URL-Kürzel, abhängige Auswahl, Textbausteine, Fehlerbericht) statt Inline-Skripten
installFormBehaviors()
installHellDrucken()
// WebMCP (#1309): Ruft ein KI-Agent ein Formular-Werkzeug auf, schickt es gewöhnlich ab statt über HTMX/Alpine
installWebmcpFormulare()
// KI-Recherche in Work (#1823): Schritte zeigen, während die Antwort entsteht
installKiFortschritt()

// ---- Sicherung ungespeicherter Eingaben im Browser (#854) ---------------------------
// Nach dem Abmelden (Seite „Abgemeldet“) alle Sicherungen löschen, sonst die abgelaufenen (älter als 24 Stunden);
// angemeldet (Kennung des Kontos am body, Work) auch die Sicherungen anderer Konten
// Nach dem Abmelden auch offene Tabs mit eingeblendetem Nichtöffentlichem sofort verdecken (#1201)
if (document.querySelector('[data-eingaben-loeschen]')) {
  alleLoeschen()
  nachAbmeldungVerdecken()
} else aufraeumen(undefined, Date.now(), document.body?.dataset.konto || '')

// ---- Globals für Templates ----------------------------------------------------
window.Alpine = Alpine
window.lucide = { createIcons: () => renderIcons() }
window.showToast = showToast
window.confirmAction = confirmAction
// KI-Antworten nur bereinigt als HTML ausgeben (KI-Assistent, pages/chat.html)
window.bereinigeKiHtml = bereinigeKiHtml
window.kiMarkdownHtml = kiMarkdownHtml

// ---- Alpine: Plugins, Komponenten-Registry, Stores ---------------------------
Alpine.plugin(collapse)
Alpine.plugin(focus)

// Bausteine für Ausdrücke ohne globale Namen und Anweisungsfolgen (CSP-Build, #172)
registriereCspHelfer(Alpine)

Alpine.data('toastManager', toastManager)
Alpine.data('einmalMeldung', einmalMeldung)
// Vorschau der Dokumentansicht (Insight, Work): iframe ohne Alpine-Ausdrücke (#172)
Alpine.data('dokumentRahmen', dokumentRahmen)
Alpine.data('confirmDialog', confirmDialog)
// Session RIS: Sitzungscockpit (Issue #140) – das Session-Layout lädt nur dieses Bundle
Alpine.data('meetingCockpit', meetingCockpit)

if (document.documentElement.dataset.portal === 'insight') {
  // Rahmen (Menü, Kommunenwechsel, Dokumentansicht; Issue #783) und Seitenkomponenten (vorher Inline-Skripte, #172)
  Alpine.data('insightShell', insightShell)
  Alpine.data('kommunenWahl', kommunenWahl)
  Alpine.data('merklisteController', merklisteController)
  Alpine.data('questionForm', questionForm)
  Alpine.data('neighborhoodSubscription', neighborhoodSubscription)
  Alpine.data('documentText', documentText)
  // KI-Assistent, vorher Inline-Skript mit Werten aus dem Template (#172)
  Alpine.data('chatApp', chatApp)
  Alpine.data('kiBewertung', kiBewertung)
  Alpine.data('neighborhoodApp', neighborhoodApp)
  // Karte (gemeinsames Kartenmodul mit Work, frontend/js/vorgangskarte.ts, Issue #853)
  Alpine.data('insightKarte', insightKarte)
  registerBookmarksStore(Alpine)
  // Vorgangsseite: Orte und amtliche Umringe; Sitzungsseite: Sitzungsort (Leaflet als Vendor-Skript, läuft vor diesem Modul).
  // Ein Fehler in einer Karte darf den Rest der Seite (Alpine, Icons, Dunkelmodus) nicht mitreißen.
  try {
    initPaperMap()
  } catch (error) {
    console.warn('Vorgangskarte nicht gezeichnet', error)
  }
  try {
    initMeetingMap()
  } catch (error) {
    console.warn('Sitzungskarte nicht gezeichnet', error)
  }
  // Suche: Karte im Ortsband (auch nach HTMX-Austausch, siehe search-place-map.ts)
  try {
    initSearchPlaceMap()
  } catch (error) {
    console.warn('Karte im Ortsband nicht gezeichnet', error)
  }
}

if (document.documentElement.dataset.portal === 'session') {
  // Neuer Rahmen des Sitzungsdienstes (Issue #944): dieselben Komponenten wie der Rahmen von Work (Leiste, Mandant
  // wechseln, Blatt „Mehr“, Personenmenü)
  Alpine.data('workRahmen', workRahmen)
  Alpine.data('workGruppe', workGruppe)
  Alpine.data('workPerson', workPerson)
}
// Tagesordnung per Ziehen umsortieren, in beiden Rahmen des Sitzungsdienstes (der bisherige setzt kein data-portal);
// wirkt nur auf Elemente mit data-tagesordnung-reihenfolge, vorher Inline-Skript (#172)
installTagesordnungSortieren()

// Teleprompter für Redenotizen (eigene Seite ohne Rahmen und ohne data-portal), vorher Inline-Skript (#172)
import { teleprompter } from '../alpine/teleprompter'

Alpine.data('teleprompter', teleprompter)

// Sitzungskalender (FullCalendar) in Work und Insight, beide Rahmen; vorher Inline-Skripte mit Inline-CSS (#951, #172)
import { sitzungsKalender } from '../alpine/sitzungs-kalender'

Alpine.data('sitzungsKalender', sitzungsKalender)

// Mobile: Seitenleiste nach Navigation schließen (Layouts halten `sidebarOpen` am <html>)
document.addEventListener('click', (event) => {
  const link = (event.target as Element | null)?.closest('aside a[href]')
  if (!link) return
  const data = Alpine.$data(document.documentElement) as { sidebarOpen?: boolean } | undefined
  if (data && 'sidebarOpen' in data) data.sidebarOpen = false
})

// ---- Icons ---------------------------------------------------------------------
installIconObserver()

// ---- Start ---------------------------------------------------------------------
// Vite-Einstiege sind Module: Sie laufen erst, wenn document.readyState bereits
// "interactive" ist – aber vor DOMContentLoaded und in Dokumentreihenfolge. Startete
// Alpine hier sofort, hätten work.ts und das Editor-Bundle ihre Komponenten noch nicht
// registriert, und jedes x-data dieser Seiten bliebe leer. Deshalb bis
// DOMContentLoaded warten; nur wenn das Ereignis schon ausgelöst wurde (Skript
// nachträglich eingefügt), sofort starten. Gestartet wird in einer eigenen Aufgabe:
// Sonst liefen Auswertung der Module, HTMX und der Aufbau aller Komponenten als eine
// lange Aufgabe, die den Hauptthread blockiert (Total Blocking Time).
const navigation = performance.getEntriesByType('navigation')[0] as PerformanceNavigationTiming | undefined
const domContentLoadedStarted = document.readyState === 'complete' || (navigation?.domContentLoadedEventStart ?? 0) > 0
if (domContentLoadedStarted) {
  Alpine.start()
} else {
  document.addEventListener('DOMContentLoaded', () => setTimeout(() => Alpine.start()), { once: true })
}
