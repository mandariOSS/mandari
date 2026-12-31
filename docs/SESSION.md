# Session: Nummernkreise, Vier-Augen-Prinzip, Sitzungscockpit, Erinnerungen, Beschlusskontrolle, Vorlageneditor, Ablage

Implementierungsnotizen zu Funktionen des Sitzungsdienstes (mandari Session). Mandanten, Körperschaften und
Leitstelle stehen in [SESSION_MANDANTEN.md](SESSION_MANDANTEN.md), Umstieg und Stammdaten in
[SESSION_STAMMDATEN_IMPORT.md](SESSION_STAMMDATEN_IMPORT.md), Sitzungsformate in
[SESSION_SITZUNGSFORMAT_LANDESRECHT.md](SESSION_SITZUNGSFORMAT_LANDESRECHT.md).

## 1. Nummernkreise für Vorlagen und Drucksachen

Issue #150 (Teil Nummernkreise), Körperschaften: #756.

Jede Vorlage bekommt ihre Nummer automatisch aus einem **Nummernkreis** des Mandanten. Die
Nummer ist eindeutig, wird nach der Vergabe nicht mehr verändert und nie ein zweites Mal
vergeben. Einstellungen → **Nummernkreise** legt fest, wie sie aussieht und wann sie entsteht.

### Begriffe der Nummernkreise

| Begriff | Bedeutung |
|---|---|
| **Vorlagen- bzw. Drucksachennummer** | Öffentliche Nummer einer Vorlage (`reference`, OParl `reference`). Die Bezeichnung ist je Mandant einstellbar: „Drucksache“ (Bezirksversammlungen), „Vorlagen-Nr.“ (NRW-Kommunen). |
| **Eingangsnummer** | Interne Nummer eines Antrags beim Eingang (`A/<Jahr>/0001`), unabhängig von der Drucksachennummer. |
| **Unternummer** | Ergänzung, Neufassung, Änderungsantrag, Antwort oder Beschlussempfehlung zu einer Vorlage, z. B. `22-0593.1` oder `V/0599/2026/1`. |
| **Zählerbereich** | Wann der Zähler neu beginnt: jährlich, je Wahlperiode oder nie. |

### Muster

| Platzhalter | Wert |
|---|---|
| `{lfd}` / `{lfd:4}` | laufende Nummer, mit `:4` auf vier Stellen aufgefüllt |
| `{jahr}` / `{jj}` | Jahr der Vergabe, vier- bzw. zweistellig |
| `{wp}` | Nummer der Wahlperiode (Einstellungen → Wahlperioden, Feld „Nr.“) |
| `{prefix}` | Präfix des Kreises, z. B. `AN` |
| `{gremium}` | Kurzname des federführenden Gremiums (eigener Zähler je Gremium) |
| `{amt}` | Kurzname des federführenden Amts (eigener Zähler je Amt) |
| `{koerperschaft}` | Kurzname der Körperschaft der Vorlage (eigener Zähler je Körperschaft) |

Unternummern: `{parent}` (Nummer der Bezugsvorlage) und `{sub}` bzw. `{sub:2}`.

Das Muster muss den Zählerbereich enthalten – jährlich also `{jahr}` oder `{jj}`, je
Wahlperiode `{wp}`. Sonst entstünden in jedem Jahr dieselben Nummern; die Einstellungsseite
lehnt solche Muster ab.

### Mehrere Körperschaften in einem Mandanten

Ein Nummernkreis gilt für alle Körperschaften des Mandanten oder für eine (`SessionNumberRange.body`). Für eine
Vorlage gilt zuerst ein Kreis ihrer Körperschaft, dann der Kreis für alle; innerhalb davon der Kreis der
Vorlagenart vor dem für alle Arten. Kreise anderer Körperschaften gelten nie. Vorlagennummern bleiben je Mandant
eindeutig: Gleiche Muster in zwei Körperschaften brauchen `{koerperschaft}` oder ein eigenes Präfix, sonst
überspringt die Vergabe belegte Nummern. Presets verwalten nur die Kreise für alle Körperschaften. Hintergrund:
[ADR Körperschaften im Mandanten](adr/20261002-koerperschaften-im-mandanten.md).

### Presets für verbreitete Praxis

Recherchiert an öffentlichen Ratsinformationssystemen (Stand 09/2026):

| Preset | Beispiel | Zählerbereich |
|---|---|---|
| Bezirksversammlung (Stadtstaat) | `22-0593`, Unternummer `22-0593.1`; ein Zähler je Bezirk über alle Drucksachenarten | Wahlperiode |
| Verwaltung und Politik getrennt (z. B. Köln) | `1344/2026`, `AN/1492/2026`, Fortschreibung `/1` | Jahr |
| Präfix je Vorlagenart (z. B. Münster) | `V/0599/2026`, `A/0012/2026`, `AF/0003/2026` | Jahr |
| VO mit zweistelligem Jahr (z. B. Wuppertal) | `VO/1044/26`, `VO/1044/26/1` | Jahr |
| Fünfstellig mit Jahr (z. B. Dortmund) | `22957-26`, `22957-26-E1` | Jahr |
| Kleine Gemeinde | `126/2026` | Jahr |
| Standard | `V/2026/0001` | Jahr |

Mehrere Bezirke einer Stadt können je ein eigener Mandant mit eigenem Zähler sein – so wie in
einem Stadtstaat jede Bezirksversammlung ihre Drucksachen unabhängig nummeriert. Liegen mehrere Körperschaften
in einem Mandanten, gelten die Regeln oben.

### Zeitpunkt der Vergabe

- **Beim Anlegen:** Die Nummer entsteht mit dem ersten Speichern (Anträge der Politik,
  Drucksachen der Bezirksversammlungen).
- **Bei der Freigabe:** Entwürfe bleiben ohne Nummer („Nummer folgt“) und erhalten sie erst mit
  der Freigabe. Verworfene Entwürfe hinterlassen keine Lücken.

Ein Antrag, den die Verwaltung in eine Vorlage umwandelt, gilt als angenommene Drucksache und
bekommt sofort seine Nummer aus dem Kreis seiner Art (z. B. `AN/…`).

### Nummern beim Umstieg aus einem Altsystem

1. Preset wählen und bei Mustern mit Wahlperiode (`{wp}`) die Wahlperiode mit Nummer pflegen.
2. Beim Kreis „Nächste laufende Nummer setzen“: zuletzt im Altsystem vergebene Nummer + 1
   (z. B. `2615`, wenn dort bis `22-2614` vergeben ist). Der Zähler lässt sich nur erhöhen.
3. Altbestände mit ihrer Originalnummer übernehmen: Nutzer mit Einstellungsrecht dürfen beim
   Anlegen eine Nummer von Hand setzen. Kollidiert eine automatisch gebildete Nummer mit dem
   Altbestand, wird sie übersprungen.

### Garantien und technische Umsetzung

- Eindeutig je Mandant (Datenbank-Constraint, auch für Unternummern je Bezugsvorlage).
- Atomar: Zeilensperre auf dem Zählerstand (`SessionNumberCounter`), Vergabe in derselben
  Transaktion wie das Speichern der Vorlage – scheitert das Speichern, verfällt keine Nummer.
- Jahreswechsel nach deutscher Ortszeit, nicht UTC.
- Ein Kreis, aus dem schon Nummern vergeben wurden, behält Muster und Zählerbereich; für ein
  neues Schema wird ein neuer Kreis angelegt und der alte deaktiviert (nie gelöscht).
- Code: `apps/session/services/numbering_service.py`, Tests: `apps/session/tests/test_numbering.py`.

## 2. Vier-Augen-Prinzip und Vertretungen

Issue #222 (Teil von #217).

Freigaben und Genehmigungen lassen sich organisatorisch trennen: Wer einen Vorgang erstellt oder
zuletzt inhaltlich bearbeitet hat, gibt ihn nicht selbst frei. Für Abwesenheiten tragen
Administratoren Vertretungen ein, die nur im Zeitraum wirken und nie mehr erlauben als die
vertretene Person darf.

### Vier-Augen-Prinzip

Einstellungen → **Vier-Augen-Prinzip & Vertretungen** (Recht `manage_settings`), je Mandant und
Vorgangsart:

| Vorgangsart | „Selbst“ (darf nicht freigeben) | Standard |
|---|---|---|
| Vorlagenfreigabe | Ersteller:in und letzte:r inhaltliche:r Bearbeiter:in (Betreff, Art, Sachverhalt, Beschlussvorschlag, vertraulicher Teil, finanzielle Auswirkungen, Anlagen) | aus; wahlweise „nur bei finanziellen Auswirkungen“ oder „immer“ |
| Genehmigung der Niederschrift | Ersteller:in und letzte:r inhaltliche:r Bearbeiter:in (allgemeiner Teil, Unterschriften, Protokoll der TOPs, Beschlussergebnisse) | aus |
| Sitzungsgeld und Pauschalen | wer den Abrechnungs- bzw. Monatslauf erzeugt hat | **an** |
| Übergabe von Beschlussauszügen | Ersteller:in und letzte:r inhaltliche:r Bearbeiter:in der Niederschrift der Sitzung | aus |

Berichtigungen einer genehmigten Niederschrift (Issue #318) folgen der Einstellung für die
Niederschrift: Ist sie an, wird eine Berichtigung erst wirksam, wenn eine zweite Person mit
`approve_protocols` sie bestätigt – wer sie beantragt hat, auch in Vertretung, bestätigt sie nicht
selbst. Ist sie aus, wird die Berichtigung sofort wirksam und protokolliert. Ohne
Genehmigungsschritt (Einstellung „Genehmigungsweg der Niederschrift“: direkte Veröffentlichung)
gilt das Vier-Augen-Prinzip für die Niederschrift beim Freigeben und Veröffentlichen.

Die Migration `session.0029_vier_augen_vertretung` setzt diese Standardwerte auch für bestehende
Mandanten; damit ändert sich nichts an bisherigen Abläufen (Sitzungsgeld galt schon im
Vier-Augen-Prinzip).

**Warum Ersteller:in und letzte:r Bearbeiter:in:** Wer erstellt, trägt die fachliche
Verantwortung; wer zuletzt inhaltlich geändert hat, hat genau den Stand geschaffen, der zur
Freigabe steht. Frühere Zwischenbearbeitungen sperren bewusst nicht dauerhaft – ihr Ergebnis
hat danach eine andere Person weiterbearbeitet, und sonst schlösse schon eine
Tippfehler-Korrektur die Freigabe durch diese Person für immer aus. Wer in der Prüfung selbst
ändert, gibt danach nicht mehr frei; der vorgesehene Weg ist die Zurückweisung mit Anmerkung.

Umsetzung:

- Prüfung auf Service-Ebene: `apps/session/services/four_eyes_service.py` (`evaluate`,
  `authorize`). Die Oberfläche zeigt statt des Freigabeknopfs einen Hinweis, der Server lehnt
  aber auch direkte Anfragen ab.
- Letzte inhaltliche Bearbeitung: `SessionPaper.content_edited_by`,
  `SessionProtocol.content_edited_by`, gesetzt über Signal-Hooks (`track_*`, angebunden in
  `apps/session/signals.py`) aus dem Altzustand des Audit-Logs. Speichern ohne inhaltliche
  Änderung zählt nicht. Bestehende Vorlagen haben das Feld zunächst leer; es füllt sich mit der
  nächsten Bearbeitung.
- Sitzungsgeld: `allowance_service.approve_allowances(..., four_eyes=...)` bzw.
  `approve_monthly_allowances`, Schalter aus `four_eyes_service.required`.

### Vertretungen

Benutzer → **Vertretungen** (Recht `manage_users`): vertretene Person, Vertretung (anderer
aktiver Nutzer desselben Mandanten), Zeitraum (erster bis einschließlich letzter Tag, höchstens
ein Jahr) und Umfang:

| Umfang | Wirkung |
|---|---|
| Freigaben und Genehmigungen | Vorlagen freigeben/zurückweisen, Niederschriften genehmigen/zurückweisen/veröffentlichen – soweit die vertretene Person es selbst darf (`approve_papers`, `approve_protocols`) |
| Arbeitsvorrat | Offene Mitzeichnungen der Ämter der vertretenen Person erscheinen unter „Mitzeichnungen“ und lassen sich in Vertretung erledigen |
| Benachrichtigungen | Freigabe-Aufforderungen und die Zurückweisung eigener Vorlagen gehen in Kopie an die Vertretung |

Regeln gegen Rechteausweitung (Tests: `apps/session/tests/test_vier_augen_vertretung.py`):

- Wirksam nur im Zeitraum; aufgehobene Vertretungen wirken sofort nicht mehr und bleiben als
  Nachweis in der Übersicht.
- Nur im eigenen Mandanten – auch ein unmittelbar in der Datenbank angelegter Datensatz mit
  fremder Person bleibt wirkungslos.
- Nie mehr als die vertretene Person: gerechnet aus deren eigenen Rollen
  (`permissions.role_permissions`). Sichtrechte werden nicht übertragen – eine nichtöffentliche
  Vorlage gibt in Vertretung nur frei, wer sie selbst sehen darf und wessen vertretene Person
  sie sehen darf. Bankdaten (`manage_allowances`) und Sitzungsbearbeitung (`edit_meetings`)
  sind nicht übertragbar.
- Keine Kettenvertretung: Rechte aus einer Vertretung werden nicht weitergereicht. Beim
  Eintragen weist die Oberfläche darauf hin, wenn die Vertretung im Zeitraum selbst abwesend ist.
- Das Vier-Augen-Prinzip gilt für Handelnde **und** vertretene Person.
- Wer ein Recht selbst hat, handelt im eigenen Namen.

Nachweis: `SessionAuditLog.on_behalf_of` („in Vertretung für …“ in der Audit-Log-Ansicht) für
jede Handlung aus einer Vertretung, dazu `approved_on_behalf_of` an Vorlage und Niederschrift.
Die Vertretung selbst (Eintragen, Aufheben) steht ebenfalls im Audit-Log.

Umsetzung: `apps/session/services/delegation_service.py`, Rechteprüfung in
`SessionPermissionChecker` (eine Abfrage je Anfrage, nur für Nutzer ohne die Freigaberechte),
Oberfläche `apps/session/views/approvals.py`.

### Abgrenzung

- Mitzeichnungsstationen (parallel, Fristen, Eskalation, automatische Weiterleitung bei
  Abwesenheit) gehören nicht dazu (#151).
- Fristen-Erinnerungen gehen weiterhin an alle mit dem jeweiligen Recht, nicht zusätzlich an
  Vertretungen.

## 3. Sitzungscockpit

Issue: #140. Grundlagen: #138 (Sitzungsformat, Landesprofile), #139 (Teilnahmeart, Störungen).
Nicht enthalten: Selbst-Abstimmung am eigenen Gerät (#141).

### Zweck

Sitzungsleitung und Protokollführung steuern die laufende Sitzung auf einer Seite; alle anderen mit
Sichtrecht verfolgen denselben Stand als **Mitlese-Ansicht**. Die Zeitmarken landen ohne Nacharbeit in der
Niederschrift.

Aufruf: Sitzungsseite → „Cockpit“ (mit Steuerungsrecht) bzw. „Live-Ansicht“,
`/session/<mandant>/meetings/<sitzung>/cockpit/`.

### Funktionen des Cockpits

| Bereich | Verhalten |
|---------|-----------|
| Sitzung | Eröffnen (tatsächlicher Beginn, Status „Laufend“), schließen (Ende, Status „Abgeschlossen“), fortsetzen. Beim Schließen enden der laufende TOP und andauernde Störungen mit der aktuellen Uhrzeit. Unterbrechen und Unterbrechung beenden (`SessionMeeting.interrupted_at`, Beginn und Ende im Prüfprotokoll): Der aufgerufene TOP bleibt, abgestimmt wird erst danach; ein TOP-Aufruf und das Schließen beenden die Unterbrechung. |
| TOP | Aufrufen füllt `start_time`, ein neuer Aufruf beendet den laufenden TOP (`end_time`). „Weiter mit TOP …“ springt zum nächsten offenen, nicht abgesetzten TOP. Der erste Aufruf eröffnet die Sitzung. Wiederaufruf behält den Beginn. |
| Anwesenheit | Anwesend, kommt (verspätet, mit Uhrzeit), geht (vorzeitig, mit Uhrzeit), zurück, abwesend. „Zurück“ vermerkt die Unterbrechung als Zeitraum (`SessionAttendance.interruptions`), auch mehrfach; die Niederschrift nennt sie im Teilnahmevermerk („abwesend 18:30–18:50 Uhr“, bei Zugeschalteten „getrennt …“). Beschlussfähigkeit live, für den aufgerufenen TOP nach den Regeln des Landesprofils. |
| Störungsprotokoll | Störung Zugeschalteter „ab jetzt“ mit Ursache und internem Vermerk (z. B. „telefonisch gemeldet“ als zweiter Meldeweg), Ende „jetzt“. Während der Störung zählt die Person nicht zur Beschlussfähigkeit. |
| Abstimmung | Öffnen zum aufgerufenen TOP (Art, Wahl), schließen mit Ergebnis. Summen: bei „Nur Summen“ und „Geheim“ aus dem Formular (Prüfung gegen die stimmberechtigten Anwesenden; ohne eine einzige Stimme kein Ergebnis), bei „Offen“ und „Namentlich“ aus den Einzelstimmen der Abstimmungserfassung. Abbrechen ohne Ergebnis möglich. |

Während eine Abstimmung offen ist, lassen sich weder TOP wechseln noch die Sitzung schließen oder unterbrechen.
Abgesagte Sitzungen und Sitzungen mit genehmigter Niederschrift zeigt das Cockpit nur an.

Ist der Mandant an einen Protokolldienst angebunden, meldet das Cockpit TOP-Aufruf, Unterbrechung und festgestelltes
Ergebnis an dessen Postausgang; zugestellt wird im Hintergrund ([PROTOKOLLDIENST.md](PROTOKOLLDIENST.md)).

### Rechte im Cockpit

- Steuern: Recht **„Sitzungen leiten (Cockpit)“** (`can_conduct_meetings`) plus Sichtrecht für Sitzungen.
  Standardrollen „Sachbearbeiter“ und „Protokollant“ haben es; Migration `session.0050_sitzungscockpit`
  gibt es allen Bestandsrollen, die Anwesenheit verwalten und Protokolle bearbeiten dürfen.
- Mitlesen: Sichtrecht für Sitzungen. Nichtöffentliche TOPs und Sitzungen nur mit dem NÖ-Recht; ohne es
  zeigt das Cockpit „Nichtöffentlicher Teil“. Interne Störungsvermerke sehen nur Steuernde.
- Steuern ohne NÖ-Recht greift nicht in den nichtöffentlichen Teil ein: Ist dort ein TOP aufgerufen, lassen
  sich weder ein anderer TOP aufrufen noch die Sitzung schließen (Meldung ohne Nummer des TOP); beenden kann
  ihn nur, wer ihn sieht.
- Der Service prüft das Steuerungsrecht selbst (`cockpit_service.perform`), die View zusätzlich.

### Echtzeit

- Gemeinsame Verbindung der Echtzeit-Aktualisierung `ws/echtzeit/` (Issue #1821, `docs/ECHTZEIT.md`), Thema
  `gremiensitzung.<sitzung>` (`apps/session/echtzeit.py`). Abonnieren darf, wer die Sitzung sieht (wie die Seite:
  aktives Konto im aktiven Mandanten, Sichtrecht, nichtöffentliche Sitzungen nur mit dem NÖ-Recht). Nach jeder
  Änderung (nach dem Commit) geht nur der Hinweis „Thema geändert“ hinaus – nie Inhalt. Der Tab, der die Aktion
  ausgelöst hat, bekommt ihn nicht (er hat die Antwort schon).
  Auslöser sind die Modell-Signale von Sitzung, TOP, Anwesenheit, Störung und Niederschrift
  (`apps/session/signals.py`, `cockpit_service.notify_on_commit`): Änderungen über die Sitzungsseite, die
  Abstimmungserfassung oder den Admin erscheinen ebenso sofort wie Cockpit-Aktionen. Je Transaktion und
  Sitzung geht ein Hinweis hinaus.
- Jede Ansicht holt daraufhin ihren Stand per HTMX mit den eigenen Rechten
  (`…/cockpit/stand/?v=<Merkmal>`). Ist das Merkmal (`state_version`, eine Abfrage) unverändert, antwortet
  der Server mit 204.
- Rückfall ohne Verbindung: Polling alle zwei Sekunden, nur solange die Seite sichtbar ist. Mit Verbindung fragt
  das Cockpit nicht ab; nach einem Wiederverbinden und für Änderungen zwischen Seitenaufbau und Abo meldet die
  Verbindung den Bereich einmal. Alpine-Komponente `meetingCockpit` (`frontend/alpine/meeting-cockpit.ts`).
- Eingaben gehen beim Nachladen nicht verloren: Formulare im Stand tragen `data-cockpit-form`; nach der ersten
  Eingabe gelten sie als ungespeichert, und das neue Formular gleichen Schlüssels übernimmt Stimmenzahlen,
  Ergebnis, Vermerk und Auswahl. Nur das gerade abgeschickte Formular erscheint frisch. Eine abgewiesene
  Aktion tauscht den Stand nicht aus (`HX-Reswap: none`, Meldung per Toast), die Ansicht lädt danach selbst
  nach. Feste ids halten den Fokus. Während jemand in einem Textfeld tippt, wartet die Aktualisierung.

### Nebenläufigkeit

Cockpit, Abstimmungserfassung und Niederschrift schreiben dieselben TOPs, oft gleichzeitig (Leitung im
Cockpit, Protokollführung in der Erfassung bzw. Niederschrift):

- Alle drei nehmen dieselbe Zeilensperre auf der Sitzung (`cockpit_service.lock_meeting`) und laden den TOP
  erst darunter.
- Erfassung und Niederschrift speichern nur ihre Felder (`update_fields`), nie Zeiten oder
  Abstimmungszeitpunkte des Cockpits.
- Ergebnis, Art, Wahl und Summen übernehmen sie nur, wenn sie im Formular geändert wurden – verglichen mit dem
  Stand beim Laden (versteckte Felder `geladen_…`, `voting_service.form_value`). Ein im Cockpit inzwischen
  festgestelltes Ergebnis bleibt so stehen.

### Audit und Niederschrift

- Jede Aktion erzeugt Einträge über die Modell-Signale (Sitzung, TOP, Anwesenheit, Störung); das Schließen
  einer Abstimmung zusätzlich „Abstimmungsergebnis festgestellt“ mit Quelle „Sitzungscockpit“.
- Niederschrift (PDF, Ansicht, öffentliche Fassung): „Verlauf: eröffnet …, geschlossen …“ und je TOP
  „Behandelt 18:03–18:20 Uhr“, im Teilnehmerverzeichnis die Unterbrechungen. Nach der Genehmigung sind die
  TOP-Zeiten gesperrt (`protocol_lock`).
- Bestand: Verlauf und Behandlungszeiten erscheinen nur, wenn `SessionProtocol.show_timings` gesetzt ist –
  für neue Niederschriften und solche, die bei der Einführung im Entwurf oder in der Prüfung waren. Bereits
  genehmigte bzw. veröffentlichte behalten ihren genehmigten Inhalt (Migration `session.0050`, DB-Default
  `false`); der Schalter gehört nach der Genehmigung zum gesperrten Inhalt.

### Dateien des Cockpits

- Service: `apps/session/services/cockpit_service.py`
- Views: `apps/session/views/cockpit.py`, Templates `templates/session/cockpit/`
- Tests: `apps/session/tests/test_sitzungscockpit.py`, E2E `tests_e2e/test_sitzungscockpit.py`
  (zwei Browser, Wechsel binnen zwei Sekunden, Polling-Rückfall, Eingaben überstehen das Nachladen)
- Performance-Budget: `session_cockpit_stand` und `session_cockpit_stand_204` in
  `scripts/performance_budgets.json`; ein Test sichert, dass die Abfragen des Stands nicht mit Tagesordnung
  und Anwesenheitsliste wachsen.

## 4. Fristen-Erinnerungen und Erinnerung zur Ladung

Fristen-Erinnerungen (Issue #83): Der tägliche Lauf `send_session_reminders` (Zeitplan im Worker um 07:00,
`DEPLOYMENT.md`, „Geplante Aufgaben“) erinnert an Ladungs-, Vorlagen- und Erledigungsfristen der
Beschlusskontrolle, an fehlende Rückmeldungen zur Ladung und an Antwortfristen von Anträgen samt den
Stellungnahmen der Ämter ([Geschäftsgang](session/geschaeftsgang.md)). Er ist idempotent: Jede Erinnerung geht je Objekt
und Frist genau einmal hinaus (Protokoll in `session_reminder_logs`); `--dry-run` versendet nichts. Typen,
Vorlaufzeiten und An/Aus stellt jeder Mandant unter **Einstellungen → Fristen-Erinnerungen** ein; die
Beschreibung für die Verwaltung steht auf docs.mandari.de (Session → Fristen-Erinnerungen).

### Erinnerung zur Ladung (Issues #225, #619)

Pflicht ist nur die Ladung; die Anwesenheit wird vor Ort per Unterschrift nachgewiesen. Ob und
wie an Rückmeldungen erinnert wird, stellt deshalb jeder Mandant unter **Einstellungen →
Fristen-Erinnerungen → Erinnerung zur Ladung** ein:

| Einstellung | Möglichkeiten | Standard |
|-------------|---------------|----------|
| An/aus | Aus: weder täglicher Lauf noch Knopf; die Ladung selbst bleibt unberührt | an |
| Anlass | Zu- oder Absage fehlt · Empfangsbestätigung fehlt (und keine Rückmeldung) · eines von beiden fehlt | Zu- oder Absage fehlt |
| Empfängerkreis | alle Geladenen · Mitglieder der Gremien (ohne Gäste) · nur stimmberechtigte Mitglieder und ihre Vertretungen | alle Geladenen |
| Zeitpunkte | bis zu drei, z. B. „7, 2“ Tage vor der Sitzung | 5 |

**Eine Regel für beide Wege** (`apps/session/services/rsvp_reminders.py`): Der tägliche Lauf und
der Knopf „Jetzt erinnern“ in der Übersicht *Sitzung → Ladung → Rückmeldungen* erinnern dieselben
Personen. Der Knopf sendet sofort (ohne Zeitpunkte); die Übersicht nennt Anlass, Empfängerkreis
und die Zahl der zu Erinnernden. Die Mail nennt, was fehlt, und enthält den persönlichen
Rückmeldelink aus dem jüngsten Versand; Personen nur auf der Anwesenheitsliste (ohne Versand)
erhalten eine Textmail mit Verweis auf den Sitzungsdienst.

**Zeitpunkte im täglichen Lauf:** Je Person und Zeitpunkt wird höchstens einmal erinnert. Fällig
ist der kleinste Zeitpunkt, den die Sitzung erreicht hat – bei „7, 2“ ab sieben Tagen vorher die
erste, ab zwei Tagen die zweite Erinnerung; wird die Ladung erst spät versandt, geht nur die
jeweils fällige raus. Erinnerungen aus der Zeit vor den Zeitpunkten gelten für den ersten weiter.

Für die automatische Erinnerung genügt der tägliche Lauf oben; ein zusätzlicher Zeitplan ist
nicht nötig.

## 5. Beschlusskontrolle

Issue #37. Nach der Beschlussfassung dokumentiert die Verwaltung im Session-RIS je Beschluss
(`SessionAgendaItem` mit `vote_result`) den Umsetzungsstand: zuständige Stelle, Erledigungsfrist,
Status (offen / in Umsetzung / erledigt / zurückgestellt) und Erledigungsvermerk.

### Verwaltung (Session)

- Beschlussregister: `<tenant>/resolutions/` mit Ampel (offen, in Umsetzung, überfällig, erledigt),
  Filtern nach Gremium, Jahr, Ergebnis, Umsetzungsstand, CSV-Export
- Pflege je Beschluss: `<tenant>/agenda/<top>/tracking/` (Recht `edit_meetings`), Audit-Eintrag
- Wiedervorlage: Erinnerung bei nahender oder überschrittener Frist (Abschnitt 4)

### Mandatsträger (Work)

- Seite *Ratsinformation → Beschlüsse* (`/work/<org>/ris/decisions/`, Recht `ris.view`)
- Datenquelle: alle aktiven Session-Mandanten, deren `oparl_body` mit den Kommunen der
  Organisation verknüpft ist (`Organization.get_all_bodies()`)
- **Nur öffentliche Inhalte**: TOP und Sitzung müssen `is_public` sein, abgesetzte TOPs und TOPs
  ohne Ergebnis fehlen. Nicht-öffentliche Beschlüsse erscheinen weder in der Liste noch in der Suche.
- Ampel-Kacheln (offen / in Umsetzung / überfällig / erledigt), Filter nach Gremium, Jahr,
  Umsetzungsstand, „nur überfällig“ und Volltext (Betreff, Beschlusstext, Nummer, zuständiges Amt)
- Je Beschluss: Nummer, Ergebnis, Betreff, Beschlusstext, Gremium und Sitzungsdatum, Umsetzungsstand
  mit Erledigungsvermerk und Stand-Datum, zuständige Stelle, Frist (überfällig rot), Link zur
  Sitzung im RIS (wenn die Sitzung per OParl verknüpft ist)
- Ohne Session-Mandant zur Kommune zeigt die Seite einen Hinweis statt Daten.

Test: `scripts/smoke_work_decisions.py`.

### Veröffentlichung im Bürgerportal „Was wurde aus …?“

Issue #48. Bürgerinnen und Bürger sehen im Insight-Portal, was aus einem Beschluss geworden ist,
und können einzelne Beschlüsse abonnieren. Grundlage ist die Beschlusskontrolle oben.

#### Freigabe durch die Verwaltung (Opt-in)

1. **Mandant:** *Einstellungen → Bürgerportal → „Umsetzungsstand veröffentlichen“*
   (`SessionTenant.implementation_publish`, setzt `insight_publish` voraus). Audit-Eintrag.
2. **Je Beschluss:** Im Beschlussregister erhält das Tracking-Formular zwei zusätzliche Felder:
   *Öffentliche Statusmeldung* (`implementation_public_note`, Freitext ohne Interna) und
   *öffentlich zeigen* (`implementation_public`, Standard an). Der interne Erledigungsvermerk
   (`implementation_note`) wird **nie** veröffentlicht.

Sichtbar sind nur Beschlüsse, die alle Bedingungen erfüllen: Mandant aktiv und beide Schalter an,
Sitzung und TOP öffentlich, Ergebnis „angenommen“, nicht abgesetzt, Beschluss freigegeben
(`decision_tracking.is_publicly_visible`).

Hat der Mandant die Veröffentlichung im Bürgerportal beendet (Issue #618, siehe
`docs/SESSION_OPARL_API.md`), folgen die Beschlussseiten der gewählten Möglichkeit
(`decision_tracking.visibility`): als Archiv lesbar mit Hinweis, aber ohne neue Abos und ohne
E-Mails; vorübergehend abgeschaltet mit Hinweis (503); dauerhaft zurückgenommen „nicht mehr
verfügbar“ (410).

#### Seiten im Bürgerportal

- Reiter „Umsetzung“ der Beschlüsse, `/insight/beschluesse/umsetzung/`: Kacheln je Status (Umsetzung
  steht an / in Umsetzung / umgesetzt / zurückgestellt), Filter Gremium, Jahr, „nur offene“, Volltext
  (Betreff, Beschlusstext, Nummer, öffentliche Statusmeldung). Seit Issue #1270 ist „Beschlüsse“
  (`/insight/beschluesse/`, je Kommune `/insight/k/<slug>/beschluesse/`) die Liste der Entscheidungen aus
  dem RIS-Bestand und steht immer in der Navigation; den Reiter „Umsetzung“ zeigt sie erst, wenn
  mindestens ein Beschluss lesbar ist (`decision_tracking.has_public_decisions`), nicht schon mit
  eingeschaltetem Schalter. Alte Adressen der Liste mit `?status=`, `?offen=`, `?jahr=` oder `?q=` leiten
  auf den Reiter weiter. Ohne lesbare Beschlüsse zeigt der Reiter einen Hinweis, die zuletzt beratenen
  Punkte der Kommune und Wege zu Beschlüssen, Sitzungen und Vorgängen, mit `noindex, follow` (Issue #1261).
- Detail `/insight/beschluesse/<id>/`: Status-Zeitleiste beschlossen → in Umsetzung → umgesetzt
  (bzw. zurückgestellt), Beschlusstext, öffentliche Statusmeldung mit Stand-Datum, zuständige
  Stelle, geplante Umsetzung (überschritten rot), Links zu Sitzung und Vorlage (Beratungsverlauf)
  im Insight-Portal, Abo-Formular. Die aktive Kommune folgt dem Beschluss (Deep-Links aus E-Mails).

#### Abo und Benachrichtigung

- `DecisionSubscription` (E-Mail, Beschluss, Token, Double-Opt-In wie beim Insight-Digest).
  Bestätigung `/insight/beschluesse/abo/bestaetigen/<token>/`, Abmeldung `/insight/beschluesse/abo/abmelden/<token>/`.
- Signal auf `SessionAgendaItem` (`insight_core/signals.py`): ändert sich Umsetzungsstand **oder**
  öffentliche Statusmeldung eines sichtbaren Beschlusses, erhalten bestätigte Abonnent:innen eine
  E-Mail mit neuem Stand, Statusmeldung, Link zur Zeitleiste und Abmeldelink
  (`emails/decisions/status.html`). Nur interne Änderungen (Vermerk, Frist, Stelle) lösen keine Mail aus;
  ausgeblendete oder nicht mehr freigegebene Beschlüsse ebenfalls nicht.
- Absender: `INSIGHT_DIGEST_FROM_EMAIL` bzw. `DEFAULT_FROM_EMAIL`, Basis-URL `SITE_URL`.

#### Dateien des Beschluss-Trackings

- Service `insight_core/services/decision_tracking.py`, Views `insight_core/views/decisions.py`
- Templates `pages/decisions/{list,detail,subscription_status}.html`, `emails/decisions/{confirm,status}.html`
- Session: `views/settings.py` (`ImplementationPublishView`), `views/resolutions.py`, `session/neu/beschlussregister.html`
- Migrationen `session/0024_beschluss_tracking_veroeffentlichung`, `insight_core/0026_decision_subscription`
- Test `scripts/smoke_insight_decisions.py`

## 6. Vorlageneditor, Vorlagenarten und Hausvorlagen

Issues #150 und #1774 (Vorlagenteil), Konzept im ADR zu Entschädigung, Vorlagen und Ablage (Teil B). Der Text einer
Vorlage ist ein Dokument wie in Word: eine Seite im Hauslayout mit Briefkopf und echten Seiten. Die Angaben der Vorlage
(Betreff, Art, Federführung, Beratungsfolge, Öffentlichkeit) pflegt weiter das Formular „Angaben“.

### Dokument

- Aufbau: Briefkopf, Infoblock und Betreff kommen aus der Hausvorlage und den Angaben (`hausvorlage_service.kopf_html`),
  die Beratungsfolge steht als Tabelle darunter. Eine Station, die die lesende Person nicht sehen darf
  (nichtöffentliche Sitzung ohne NÖ-Sichtrecht), steht dort nur als „Nichtöffentliche Beratung“, wie auf der
  Vorlagenseite und in OParl. Darunter folgen die Abschnitte der Gliederung.
- Abschnitte sind feste Blöcke (`<section data-abschnitt="…">` mit gesperrter Überschrift `<h2 data-abschnitt-titel>`).
  Im Editor lassen sie sich weder löschen noch verschieben oder umbenennen (TipTap, `frontend/editor/vorlage.ts`,
  Strukturschutz per `filterTransaction`); geschrieben wird nur im Inhalt. Neue Abschnitte kommen aus der Gliederung,
  nicht aus dem Editor.
- Platzhalter (`<span data-platzhalter="vorlagennummer">`) zeigen im Editor und in jeder Ausgabe den echten Wert
  (`hausvorlage_service.platzhalter_werte`); gespeichert wird nur die Kennung.
- Abgeleitete Felder (`vorlagen_inhalt.ableiten`): `resolution_text` aus „Beschlussvorschlag“
  (`beschlussvorschlag`), `financial_impact_note` aus „Finanzielle Auswirkungen“ (`finanzen`, nur wenn die
  Gliederung ihn hat), `main_text` aus allen übrigen Abschnitten. Suche, OParl, Beschlüsse und Work lesen diese
  Felder wie bisher. Platzhalter stehen darin mit dem aktuellen Wert (`vorlage_ausgabe.felder_ableiten`): neu
  abgeleitet beim Speichern im Editor, bei geänderten Angaben vor der Festschreibung und bei der Vergabe der Nummer
  (`SessionPaper.save`), sodass Niederschrift und OParl die Nummer statt „Nummer folgt“ tragen. Hat eine Vorlage
  ein Dokument, blendet das Formular „Angaben“ diese Textfelder aus, und `session.paper.update` lehnt geänderte
  Textfelder ab (422), statt Dokument und Felder auseinanderlaufen zu lassen.
- Speichern: Befehl `session.paper.save_content` (Recht `edit_papers`, Schema
  `hub/contracts/schemas/session.paper.save_content/v1.json`). Der Server bereinigt das HTML
  (`apps/common/editor_html.py`), setzt die Gliederung neu zusammen (`vorlagen_inhalt.normalisieren`) und lehnt
  gesperrte Vorlagen ab (409, der Editor schaltet dann auf Lesen). Eingaben, die nicht aus Abschnitten bestehen oder
  Inhalt außerhalb eines Abschnitts haben, lehnt er ab (422), statt Text still zu verwerfen. Der Editor nennt den
  Stand, auf dem er aufbaut (`stand`, Prüfwert mit Schlüssel über Dokument und Textfelder aus
  `vorlagen_inhalt.stand`, der neue steht in der Quittung); hat inzwischen jemand anderes gespeichert, im Editor oder
  bei einer Vorlage ohne Dokument im Formular „Angaben“, lehnt der Server ebenfalls mit 409 ab, statt dessen
  Änderung zu überschreiben, und der Editor sagt das dauerhaft an.
  Das Dokument liegt verschlüsselt in `SessionPaper.content_html`, Fassungen in `SessionPaperVersion.content_html`;
  der Fassungsvergleich vergleicht Abschnitt für Abschnitt (`paper_version_diff`).
- Pflichtabschnitte: `session.paper.submit` lehnt die Freigabe ab, solange ein Pflichtabschnitt leer ist
  (`vorlagen_inhalt.pflichtluecken`); der Editor zeigt das vorher in der Kopfzeile und in der Gliederung.

### Editor

- Adresse `<tenant>/papers/<id>/dokument/` (Lesen mit `view_papers`, Schreiben mit `edit_papers`)
  (`templates/session/neu/vorlage_editor.html`, Alpine-Komponente `vorlagenEditor` in
  `frontend/alpine/vorlagen-editor.ts`).
- Seiten wie im Druck über die Satz-Kette (`frontend/satz/`), dieselbe Seitenaufteilung wie im PDF. Unter 900 px Breite
  startet der Editor ohne Seiten (Textansicht); der Knopf „Seiten“ schaltet um.
- Eine Werkzeugleiste: Fett, Kursiv, Unterstrichen, Listen, Tabelle, Platzhalter, Textbausteine des Mandanten,
  Rückgängig, Word-Import. Links die Gliederung (Sprung zum Abschnitt, „Pflicht, leer“).
- Speichern 1,5 s nach der letzten Eingabe, mit Strg+S und beim Verlassen der Seite; der Stand steht in der Kopfzeile
  („Gespeichert“, „Nicht gespeichert“, „Speichert …“, Fehler mit „Erneut versuchen“). Größer, als Django eine
  Anfrage liest (`DATA_UPLOAD_MAX_MEMORY_SIZE`, 2,5 MB, wie die Befehlsschnittstelle), antwortet der Server mit 413
  und einer Meldung; meist sind eingebettete Bilder der Grund.
- Word-Import (`<…>/dokument/import/`, nur `.docx`, höchstens 25 MB, `validate_upload`): Überschriften, die wie ein
  Abschnitt heißen, teilen den Text auf die Abschnitte auf; Text davor landet an der Schreibmarke
  (`vorlage_ausgabe.word_import`, Umwandlung in `apps/common/dokumentimport.py` wie in Work).

### Ausgabe

- `<…>/dokument/pdf/`, `docx/`, `odt/` (`vorlage_ausgabe.datei`). PDF über die Satz-Kette (Chromium), ohne sie über
  xhtml2pdf mit derselben Gliederung. DOCX und ODT mit Briefkopf und Fußzeile aus der Hausvorlage
  (`apps/common/dokumentformate/`, gemeinsam mit Work).
- `?drucken=1` öffnet die Druckansicht des Browsers.
- Vorlagenseite und Sitzungsmappe zeigen die Abschnitte mit ihren Überschriften (`vorlage_ausgabe.mappe_abschnitte`);
  Vorlagen ohne Dokument wie bisher mit Sachverhalt und Beschlussvorschlag.

### Vorlagenarten (Einstellungen → Vorlagenarten)

- `SessionPaperKind` je Mandant: Name, Kürzel, Grundart (`paper_type` der Vorlage, für OParl und Auswertungen),
  Nummernkreis, Hausvorlage, Reihenfolge, aktiv. Regeln verschlüsselt in `rules`: Abschnitte samt Reihenfolge und
  Pflicht, Pflichtangaben, Standard-Beratungsfolge (Gremium und Rolle).
- Migration `session.0090` legt je Mandant die zwölf Grundarten an (`vorlagenart_service.VORGABEN`); neue Mandanten
  bekommen sie beim Anlegen (`vorlagenart_service.ensure_defaults`).
- Die Vorlage verweist mit `kind` auf ihre Art. Gibt es zu einer Grundart mehrere Arten, wählt das Formular
  „Angaben“ sie aus; sonst gilt die Art der Grundart.
- Befehle `session.paperkind.create` und `session.paperkind.update` (Recht `manage_settings`).

### Hausvorlagen (Einstellungen → Hausvorlagen)

- `SessionHouseTemplate` je Mandant: Logo im Briefkopf, Absenderzeile, Kopf- und Fußtext, Schrift (aus den
  Schriften der Satz-Kette), Schriftgröße, Ränder, Felder des Infoblocks und Gliederung (Kennung, Überschrift,
  Pflicht, Mustertext mit `{platzhalter}`). Texte verschlüsselt. Ohne eigene gilt die eingebaute Hausvorlage
  (`hausvorlage_service.standard`).
- Vorschau mit Beispielwerten (`<…>/settings/hausvorlagen/<id|standard>/vorschau/`).
- Befehle `session.housetemplate.create`, `update` und `delete` (Recht `manage_settings`); nach dem Löschen nehmen
  die Vorlagenarten, die sie nutzten, die Standard-Hausvorlage des Mandanten.

### Noch nicht umgesetzt

- Gemeinsames Schreiben in Echtzeit im Dokument. Heute schützt der Stand vor dem Überschreiben; wer später
  speichert, kopiert seine Änderung und lädt neu.
- Dokumentenablage (eigene Spur).
- Mustertexte der Hausvorlage zählen als Inhalt: Ein Pflichtabschnitt mit unverändertem Mustertext gilt nicht als
  leer. Mustertexte sind als Vorgabetext gedacht, nicht als Ausfüllhinweis.

## 7. Ablage und DMS-Anbindung

Issue #154, ADR „Ausbau Session“ Teil C (Phasenmodell). Bis zum Abschluss eines Vorgangs führt mandari: Entwurf,
Beratung, Sitzungsmappe und Veröffentlichung laufen über die Ablage in Session mit einem Rechtemodell. Mit dem Abschluss
geht das Original samt Metadaten an die E-Akte im DMS; in mandari bleibt eine schreibgeschützte, verknüpfte Kopie. Ohne
DMS bleibt mandari führend. Teil 1 bringt Ablage, Aktenplan, Fachregeln und die Schnittstelle zum Abholen, Teil 2 die
Übergabe an das DMS über die Ausgangsadapter der Datendrehscheibe (CMIS, xdomea, Datei) und das Aussonderungspaket.

### Akten

- **Automatisch:** jede Vorlage ihre Vorgangsakte, jede Sitzung ihre Sitzungsakte, jedes Gremium seine Gremienakte. Sie
  entstehen mit dem Objekt (Signal, auf jedem Weg: Befehle, Import, Demodaten), den Bestand legt die Migration
  `session.0091` an. Für Bestände an den Signalen vorbei (`bulk_create`, Lastdaten) gibt es
  `manage.py session_akten_anlegen [--mandant <kurzname>]`; er lässt sich gefahrlos wiederholen.
- **Freie Ordner** legt die Verwaltung an (Satzungen, Geschäftsordnung, Schriftverkehr). Gelöscht werden nur leere
  Ordner; die übrigen Akten gehören zu ihrem Objekt.
- **Dokumente:** In Vorgangs- und Sitzungsakten liegen die Anlagen der Vorlage bzw. der Sitzung und ihrer TOPs (eine
  Anlage an Vorlage und TOP gehört zur Vorgangsakte). In Gremienakten und Ordnern liegen die dort abgelegten Dokumente.
  Anhänge eingereichter Anträge gehören erst mit ihrer Vorlage dazu. Abgelegte Dokumente erscheinen nie in OParl.
- **Sichtbarkeit** nach der zentralen Prüfung: Vorgangsakten wie Vorlagen, Sitzungsakten wie Sitzungen, Gremienakten
  und Ordner mit „Vorlagen ansehen“ oder „Sitzungen ansehen“. Abgelegte Dokumente zählen wie Anlagen an einer Vorlage
  (Nichtöffentliches nur mit dem NÖ-Recht für Vorlagen). Bearbeiten: Vorgangsakten mit „Vorlagen bearbeiten“,
  Sitzungsakten mit „Sitzungen bearbeiten“, Gremienakten und Ordner mit einem der beiden.

### Metadaten und Aktenplan

Je Dokument: Dokumentart (gesetzt, sonst „Anlage“ bzw. „Sonstiges“), Status Entwurf oder endgültig (endgültig auch,
wenn die Vorlage freigegeben ist oder das Original im DMS liegt), Vertraulichkeit nach der Regel für Anlagen und
Aufbewahrungsfrist (die des Dokuments, sonst der Akte, sonst des Aktenplans).

Den Aktenplan pflegt die Verwaltung unter Einstellungen › Ablage und DMS › Aktenplan: Einträge mit Kennzeichen (je
Mandant eindeutig), Titel, Aufbewahrungsfrist und Aussonderung. Zuordnungsregeln ordnen Akten einer Art, wahlweise nur
einer Vorlagenart oder eines Gremiums, einem Eintrag zu. Es gilt die genaueste Regel (Vorlagenart und Gremium vor
Vorlagenart vor Gremium vor keinem), Regeln inaktiver Einträge zählen nicht. Eine Zuordnung von Hand an der Akte geht
vor. Das Aktenzeichen ist das Kennzeichen des Eintrags; es folgt Änderungen am Plan und wird erst bei der Übergabe an
das DMS festgeschrieben.

### Führungsstatus

| Status | Bedeutung | Kopie in mandari |
|---|---|---|
| mandari führt | bis zum Abschluss | ändern, ersetzen, löschen wie bisher |
| Übergabe läuft | Abschluss erreicht, Übergabe ausgelöst | schreibgeschützt, auch keine neue Fassung |
| Original im DMS | Das DMS hat das Dokument unter seiner Kennung übernommen | schreibgeschützt, „Im DMS öffnen“ (nur `https`) |

Eine Änderung nach der Übergabe geht nur als neue Fassung (Anlage ersetzen); dann führt wieder mandari, bis die neue
Fassung übergeben ist. Öffentlich oder nichtöffentlich bleibt umstellbar, das betrifft nur die Veröffentlichung in
mandari. Die Befehle der Anlagen lehnen Umbenennen, Löschen und Einordnen schreibgeschützter Kopien mit 409 ab.

### Fachregeln je Mandant

Unter Einstellungen › Ablage und DMS › DMS-Anbindung: Zielsystem (kein DMS, CMIS 1.1 Browser Binding, xdomea-Nachricht
über WebDAV, Dateien mit Metadaten-XML über WebDAV, Abholen über die Schnittstelle), Zeitpunkt der Übergabe je
Dokumentart (Vorlage bei Freigabe oder Beschluss, Niederschrift bei Genehmigung, Beschluss bei Beschluss oder
Genehmigung, Einladung und Sitzungsanlagen bei Genehmigung oder Ladung, jeweils auch „nicht übergeben“) und Löschfrist
der Kopie (Standard: keine). Adresse und Zugang des DMS sind keine Fachregel: Sie liegen bei der Anbindung des
Ausgangsadapters in der Datendrehscheibe (`hub_adapter_anbindung`, verschlüsselt, nur `https` auf freigegebene Hosts).
Dieselbe Seite richtet sie ein, sobald ein liefernder Weg gewählt ist (Adresse, Zielordner, Benutzer und Kennwort; bei
CMIS Repository und Adressmuster „Im DMS öffnen“ mit `{id}`, bei xdomea die empfangende Stelle), prüft die Verbindung
(liest nur, legt nichts an) und zeigt die letzten Übergaben. Das Kennwort erscheint nie wieder, nur ob es hinterlegt
ist.

### Übergabe an das DMS

- **Auslöser** sind die Abschlüsse nach den Fachregeln: Freigabe der Vorlage (`session.paper.approve`), Ergebnis eines
  TOP (beschlossen, abgelehnt, zur Kenntnis genommen), Genehmigung der Niederschrift, Versand der Ladung oder
  Nachladung. Je Akte entsteht eine Übergabe (`SessionAblageUebergabe`) mit den Dokumenten, die mandari führt und deren
  Fassung noch nicht im DMS liegt (bei mehr als 1.000 Dokumenten mehrere). Sie sind ab da schreibgeschützt
  („Übergabe läuft“).
- **Eingefroren** werden dabei Niederschrift (interne Fassung), Einladung (ohne Einwahldaten; nur bei verschickter
  Ladung) und Beschlussauszug, mit den vorhandenen PDF-Erzeugern, als nichtöffentliche Dokumente der Akte. Der
  Beschlussauszug gehört zur Vorgangsakte seiner Vorlage, ohne Vorlage zur Sitzungsakte. Ein geänderter Inhalt (etwa
  nach der Nachladung) ergibt eine neue Fassung. Liegt die Einladung bei einer Nachladung gerade in einer Übergabe,
  folgt ihre neue Fassung nach der Bestätigung. Scheitert das Erzeugen, bleibt der fachliche Schritt gültig, und
  „An das DMS übergeben“ holt die Fassung nach. Noch nicht dabei sind die Sitzungsmappe und der Vorlagentext als PDF
  (#1863).
- **Liefern** (CMIS, xdomea, Datei): Ereignis `session.record.transfer_requested`, zugestellt vom Ausgangsadapter
  `dms.cmis`, `dms.xdomea` oder `dms.datei` mit Wiederholung bei vorübergehenden Fehlern. Er liest Angaben und Inhalte
  über die Abfragen `session.record_transfer.export|file` (nur für die Adapter) und meldet mit
  `session.record.confirm_transfer` oder `session.record.reject` zurück. Die Rückmeldung gehört zur Zustellung:
  Scheitert sie vorübergehend, wird die Zustellung wiederholt, ohne doppelt abzulegen; nimmt Session sie nicht an
  (etwa eine zu lange Kennung), gilt die Übergabe als abgelehnt. Solange eine Übergabe wiederholt wird, lassen sich
  Repository und Zielordner der Anbindung nicht ändern, Adresse und Zugangsdaten schon.
  - **CMIS 1.1 Browser Binding:** je Akte ein Ordner im Zielordner (Aktenzeichen, Titel, Kurzkennung), je Fassung ein
    Dokument mit der Marke `mandari:<Kennung>:<Fassung>`; eine erneute Zustellung legt nichts doppelt an.
  - **xdomea 4.0.0:** je Übergabe eine Abgabe `Abgabe.Abgabe.0401` als ZIP im Austauschordner
    (`<Übergabe>_Abgabe.Abgabe.0401.zip`); übernommen, sobald das Paket dort liegt. Kennung im DMS ist die
    `xdomeaUUID`. Eine Wiederholung legt ein Paket mit derselben Prozess-ID und denselben `xdomeaUUID` erneut ab;
    bei der Einrichtung prüfen, dass das DMS eine schon eingelesene Prozess-ID nicht ein zweites Mal importiert.
  - **Datei:** je Akte ein Ordner mit `akte.xml`, je Dokument die Datei der Fassung und eine XML mit den Metadaten
    (`urn:mandari:ablage:1`).
- **Abholen:** kein Ereignis. Die Schnittstelle nennt je Akte die laufende Übergabe (`uebergabe`); das DMS meldet
  über die beiden Befehle mit dem Recht „Einstellungen verwalten“.
- **Ergebnis:** Übernommen heißt „Original im DMS“ mit Kennung und, wenn bekannt, „Im DMS öffnen“ (nur `https`).
  Abgelehnt heißt: Es führt wieder mandari, der Grund steht im Übergabeprotokoll, und „An das DMS übergeben“ auf der
  Akte (`session.record.transfer`) startet eine neue Übergabe. Die holt auch fehlende eingefrorene Dokumente nach.
- **Aussonderung:** Auf der Akte gibt es das Aussonderungspaket `Aussonderung.Aussonderung.0503` (ZIP, alle Dokumente)
  für das Archiv, mit „Einstellungen verwalten“ und Sicht auf jedes Dokument; der Abruf steht immer im
  Prüfprotokoll (sonst kein Paket). Dokumente, deren Inhalt aus Datenschutzgründen gelöscht ist, fehlen darin; ist ein
  gespeicherter Inhalt nicht lesbar, entsteht kein Paket.

### Befehle

`session.file_plan.create|update|delete`, `session.file_plan_rule.create|delete` (Recht „Einstellungen verwalten“),
`session.record.create|update|delete` (Ordner, Eintrag im Aktenplan von Hand, Frist), `session.record.upload`
(Dokument in Gremienakte oder Ordner, Datei als Anlage des Befehls wie bei `session.file.upload`),
`session.file.classify` (Akte, Dokumentart, Status, Frist) und `session.filing_settings.save` (Fachregeln, nur die
Person selbst). Für die Übergabe `session.dms_connection.configure` (nur die Person selbst) und
`session.dms_connection.check` (Recht „Einstellungen verwalten“), `session.record.transfer` (Recht zum Bearbeiten der
Akte), `session.record.confirm_transfer` und `session.record.reject` (Adapter im Prozess oder „Einstellungen
verwalten“; Wiederholungen ändern nichts, eine Rückmeldung gegen den Stand ergibt 409). Verträge unter
`hub/contracts/schemas/`, Katalog in `docs/EREIGNISKATALOG.md`.

### Nachweis gegen Schema und CMIS-Server

`python scripts/dms_nachweis.py --ablage .cache/dms-nachweis` prüft die Abgabe 0401 und das Aussonderungspaket 0503
gegen die amtlichen Schemadateien von xdomea 4.0.0 (XRepository) und legt eine Vorgangs- und eine Sitzungsakte über CMIS
1.1 in Apache Chemistry OpenCMIS ab. Danach sieht es von außen nach: Ordner je Akte, Inhalt jedes Dokuments, nichts
doppelt nach einem Ausfall, neue Fassung im selben Ordner. Nötig sind Java (ab Version 8) und beim ersten Lauf das
Internet; weitere Läufe nehmen die Dateien aus dem Verzeichnis von `--ablage`, ohne die Angabe lädt jeder Lauf neu. In
der CI läuft es bei Änderungen an der Anbindung und einmal im Monat (`.github/workflows/dms-nachweis.yml`). Die
Eigenheiten eines bestimmten DMS (Pflichtfelder, eigene Dokumenttypen, Rechte) prüft die Einrichtung mit der Kommune.

### Schnittstelle zum Abholen

Bereich `ablage` unter `/api/mandari/v1/ablage/{tenant_slug}/` (OpenAPI unter `/api/openapi.json`): Akten mit
Aktenzeichen und Frist, Dokumente einer Akte mit allen Metadaten und SHA-256 der aktuellen Fassung, Inhalt der aktuellen
Fassung und ein Änderungsfeed (`aenderungen/?after=<cursor>`; Akte oder Dokument geändert oder gelöscht, nie Inhalte;
fremder Cursor oder einer, der älter als zwölf Monate ist, 410; `manage.py ablage_feed_aufraeumen` löscht ältere
Einträge täglich). Der Feed meldet auch abgeleitete Änderungen: Ändern sich Titel, Vorlagenart, Federführung, Status
oder Öffentlichkeit einer Vorlage, Sitzung, eines TOPs oder Gremiums, ein Eintrag im Aktenplan oder eine
Zuordnungsregel, stehen die betroffenen Akten und Dokumente im Feed. Die Folgenummern folgen der Reihenfolge des
Festschreibens (Sperre je Mandant), ein Cursor überspringt also nie einen Eintrag. Jede Akte nennt eine laufende
Übergabe (`uebergabe`). Anmeldung nur mit einem Dienstkonto (Client Credentials mit `private_key_jwt`), das an genau diesen
Mandanten gebunden ist und den Scope `ablage:lesen` hat, und nur bei gewähltem Zielsystem. Das Dienstkonto sieht auch
Nichtöffentliches; jeder Abruf von Akten, Dokumenten und Inhalten steht im Prüfprotokoll des Mandanten (Dienst,
Anwendung, Kennungen). Höchstens 120 Anfragen je Mandant und Minute.

### Dateien

- Fachlogik `apps/session/ablage/` (`akten`, `fuehrung`, `einstellungen`, `aenderungen`, `signale`, `api`,
  `uebergabe`)
- Befehle `apps/session/befehle/ablage.py`, `apps/session/befehle/dms.py`, Views `apps/session/views/ablage.py`
- Ausgangsadapter `hub/adapters/dms/` (`gemeinsam`, `cmis`, `webdav`, `xdomea`, `xdomea_paket`, `datei`)
- Templates `templates/session/neu/ablage.html`, `ablage_akte.html`, `_uebergaben.html`,
  `einstellungen/aktenplan.html`, `einstellungen/dms.html`
- Migrationen `session/0091_ablage_akten_dms`, `session/0093_ablage_uebergaben`, Verwaltungsbefehle
  `session_akten_anlegen`, `ablage_feed_aufraeumen`
- Tests `test_befehle_ablage.py`, `test_ablage_api.py`, `test_ablage_oberflaeche.py`, `test_ablage_migration.py`,
  `test_ablage_dms.py`
