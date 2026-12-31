# Installationsprofile: Module schaltbar, Kriterien für eigene Dienste

- Status: vorgeschlagen (Entwurf). Stufe 1 ist im Code: Schalter, Katalog, Prüfung je Profil in der CI. Die
  Kandidaten sind bewertet (Abschnitt 5, Stand 02.12.2026).
- Datum: 2026-11-28
- Issue: #1594 (Teil von #495)
- Hängt ab von: [A1 Schichtenmodell](20260929-schichtenmodell.md),
  [A2 Ereignistechnik](20260929-ereignistechnik-postgres.md),
  [A4 Aufträge und Zeitpläne](20260929-auftraege-und-zeitplaene.md),
  [A6 Befehle](20260929-befehle-synchron.md),
  [A8 Fremdschlüssel](20260929-fremdschluessel-ris-bestand.md),
  [A10 Änderungsfeed](20260929-aenderungsfeed-format.md),
  [A11 Portal-Modul](20260929-portal-modul.md),
  [Eine Schnittstelle](20261105-eine-schnittstelle-api-first.md)

## Kontext

Jede Installation enthält heute Session, Work und das Bürgerportal. Eine Verwaltung, die nur den Sitzungsdienst
betreibt, bekommt trotzdem die Adressen, Menüs, Zeitpläne und Abonnements der beiden anderen Module. Das
Schichtenmodell (A1) nennt Installationsprofile wie „nur Session“ als Ziel; geprüft wurde es bisher nirgends.

Dazu kommt die Frage, welche Teile als eigene Dienste laufen sollen. Der Ingestor ist schon ein eigener Prozess,
Texterkennung und Live-Übertragung laufen in eigenen Workern. Für weitere Schnitte fehlt ein Maßstab: Eine
Zerlegung ohne Nutzen kostet Betrieb, Latenz und Konsistenz.

Hindernisse für ein echtes „nur Session“:

- Fremdschlüssel zwischen den Modulen: Anträge in Work verweisen auf Session, Beschluss-Abos des Bürgerportals auf
  Tagesordnungspunkte in Session (A11), Protokollierung auf beide.
- Bekannte Importe über Modulgrenzen, festgehalten als Bestand im Vertrag `module-unabhaengig` (import-linter).
- Das Bürgerportal liegt noch in `insight_core`, zusammen mit dem RIS-Bestand (A11 ist nicht umgesetzt).

## Entscheidung

### 1. Ein Schalter je Modul, Apps bleiben installiert (Stufe 1)

- `MODUL_SESSION`, `MODUL_WORK` und `MODUL_PORTAL` (`an` oder `aus`, Standard `an`) ergeben
  `settings.MANDARI_MODULE`. Compose liest sie aus der `.env`, Helm aus `module.*`.
- Ein abgeschaltetes Modul hat keine Adressen (HTTP und WebSocket), keine Menüeinträge (auch nicht in der
  Seitenleiste des Admins), keine Zeitpläne, keine Abonnements, keine Bereiche im Einstieg der Schnittstelle und
  keine Befehle. Middleware, die in seine Adressen weiterleitet, entfällt.
- Seine Apps bleiben in `INSTALLED_APPS`: Tabellen, Migrationen und Fremdschlüssel bleiben unverändert. Signale
  bleiben verbunden, der Admin zeigt die Modelle weiter, Verwaltungsbefehle lassen sich weiter aufrufen.
- **Katalog an einer Stelle** (`apps/common/module.py`): je Modul der Code, der es voraussetzt (Pakete, Module,
  Klassen, Funktionen, auch Stellen anderer Module wie die öffentlichen Fraktionsprotokolle von Work im Bürgerportal), die
  Anfänge seiner Adressen und die Apps, die ganz zu ihm gehören. Der Katalog kennt die Module nur als
  Zeichenketten; die Plattform importiert weiter keine Fachmodule.
- **Ausblenden an der Quelle:** `mandari/urls.py`, `insight_core/urls.py` und `mandari/routing.py` binden Adressen
  nur eingeschalteter Module ein und importieren deren Ansichten erst dann. Die Ereignistechnik lädt
  `schedules.py` und `subscribers.py` abgeschalteter Apps nicht und registriert keinen Zeitplan und kein
  Abonnement, dessen Code ein abgeschaltetes Modul voraussetzt. Verweise in ein anderes Modul stehen in Vorlagen
  nur unter `{% if "<modul>"|modul_aktiv %}`.
- **Gemeinsam genutzt:** Was im Code oder unter den Adressen eines Moduls liegt, aber auch ohne es gebraucht wird,
  steht in `gemeinsam` des Katalogs (heute Dokumentvorschau und Kartenkacheln unter `/insight/`, die die Recherche
  in Work nutzt). Die Liste soll nur kürzer werden: Jeder Eintrag ist eine Stelle, die in die Drehscheibe gehört.

### 2. Prüfung je Profil in der CI

Der Job „Installationsprofile“ startet vier Profile (alle, nur Session, nur Work, nur Bürgerportal) gegen
PostgreSQL: `manage.py check`, `migrate` und `manage.py installationsprofil_pruefen`. Ein Befund ist

- eine Adresse (HTTP oder WebSocket), deren Ansicht oder Pfad ein abgeschaltetes Modul voraussetzt (zugleich
  Systemprüfung `module.E002`),
- ein registrierter Zeitplan oder ein registriertes Abonnement eines abgeschalteten Moduls,
- eine Probeseite mit Fehler, die Probeadresse eines abgeschalteten Moduls ohne 404, ein Verweis auf eine
  Adresse eines abgeschalteten Moduls, ein Bereich eines abgeschalteten Moduls im Einstieg `/api/`,
- ein geladener Einstieg (`urls`, `views`, `routing`, `consumers`, `schedules`, `subscribers`, `commands`,
  `api`) einer App, die ganz zu einem abgeschalteten Modul gehört.

Zugriffe auf Modelle eines anderen Moduls prüft weiter import-linter (`module-unabhaengig`); dessen Bestand ist
die Arbeitsliste für Stufe 2.

### 3. Stufe 2: abgeschaltete Module ohne Tabellen

Ein abgeschaltetes Modul verlässt `INSTALLED_APPS` erst, wenn kein anderes Modul mehr Fremdschlüssel auf seine
Tabellen hat und der Bestand im Vertrag `module-unabhaengig` für dieses Modul leer ist. Für das Bürgerportal setzt
das A11 voraus (eigene App `apps/portal`). Bis dahin prüft die CI beim Bürgerportal Adressen, Zeitpläne,
Abonnements und Probeseiten, nicht die geladenen Einstiege.

**Arbeitsliste:** `manage.py installationsprofil_stufe2` zählt je Modul mit eigenen Apps, was das Abschalten ohne
Tabellen verhindert: Fremdschlüssel von außerhalb, Migrationen von außerhalb, die von einer Migration des Moduls
abhängen, und Importe von außerhalb aus dem Bestand der import-linter-Verträge. Stand 31.12.2026 (Work seit #1732,
Session unverändert seit 02.12.2026):

| Modul | Fremdschlüssel | Migrationen | Importe | Größte Brocken |
|---|---:|---:|---:|---|
| Session | 3 | 2 | 23 | Anträge in Work (`work.Motion.session_application`, Einreichung, Rückmeldung der Verwaltung), Ladungen der Verwaltung in Work, Beschluss-Abos und Beschlussverfolgung im Bürgerportal, Verbindung Work ↔ Session-Mandant |
| Work | 0 | 0 | 7 | Anträge in Session-Diensten, Kontoseiten (`apps.accounts.views`), Demo- und Lastdaten |
| Bürgerportal | – | – | – | noch keine eigene App (A11) |

Work kommt Stufe 2 damit am nächsten: kein Fremdschlüssel und keine Migration von außerhalb mehr, sieben Importe. Die
Reihenfolge der Arbeit folgt dieser Liste und wird hier mit neuem Stand fortgeschrieben.

**Kontaktanfrage und Support-Ticket (#1594, 06.12.2026):** Die Kontaktanfrage des Bürgerportals verwies mit einem
Fremdschlüssel auf ein Support-Ticket in Work (`insight_core.ContactRequest.linked_ticket`, im Admin von Hand
gesetzt); ihre Migration `insight_core.0010` hing deshalb an `work.0019`. Der Verweis ist jetzt eine Kennung in
derselben Spalte (`linked_ticket_id`), ohne Fremdschlüssel: `0010` legt neue Datenbanken gleich so an und hängt nicht
mehr an Work, `insight_core.0081` entfernt Fremdschlüssel und Index in bestehenden Datenbanken (PostgreSQL; ältere
SQLite-Datenbanken baut sie dafür neu auf), die Werte bleiben. Der Admin verlinkt die Ticketseite über ihren Namen (`admin:work_supportticket_change`), ohne Modell
von Work; ist Work abgeschaltet, zeigt er nur die Kennung. Wird ein Ticket gelöscht, bleibt die Kennung stehen
(vorher `SET_NULL`): Sie verweist dann ins Leere, mehr nicht. Ein Ereignis oder Befehl war nicht nötig, weil kein
Code Tickets aus Anfragen anlegt; legt ihn jemand an, gehört er als Befehl zu Work.

Die sieben Importe bleiben vorerst, mit Grund: Die Kontoseiten (Selbstregistrierung, 2) und die Anträge in
Session-Diensten (2) brauchen einen Befehl bzw. eine Abfrage von Work über die gemeinsame Schnittstelle (#1591);
die Befehle für Demo- und Lastdaten (3) verbinden bewusst alle Module und laufen nur auf Demo- und Lastinstanzen. Die
öffentlichen Fraktionsprotokolle sind seit #1732 Seiten von Work in der Hülle des Bürgerportals. Dass die Zahlen nicht steigen, halten
Obergrenzen in `test_installationsprofil_stufe2.py` fest (Fremdschlüssel und Migrationen); die Importe bewacht
der Ratchet der import-linter-Verträge.

### 4. Kriterien für einen eigenen Dienst

Ein Teil von mandari wird ein eigener Dienst (eigener Container mit eigenem Prozess, eigener Rolle und eigenem
Rückfall), wenn **alle** Bedingungen erfüllt sind:

| Nr. | Kriterium | Woran man es misst |
|---|---|---|
| D1 | **Eigener Lastverlauf:** Die Last kommt zu anderen Zeiten oder in anderer Größe als die der Webanfragen, und getrennte Prozessrollen im selben Image reichen nicht. | Metriken je Rolle (`docs/MONITORING.md`): CPU, Speicher, Warteschlangen; Antwortzeiten des Webprozesses während der Spitzen des Teils |
| D2 | **Eigene Ausfallgrenze:** Fällt der Teil aus, laufen die übrigen weiter, und er läuft mit einem älteren Stand der übrigen weiter. | Ausfallprobe in Staging: Teil anhalten, Kernseiten und Worker prüfen; Wiederanlauf ab Cursor |
| D3 | **Eigener Datenbestand:** Der Teil schreibt nur eigene Tabellen oder Speicher; fremde Daten liest er nur über den Änderungsfeed (A10) oder die offene Schnittstelle. Keine Fremdschlüssel in fremde Tabellen (A8). | Kennzahl K1 (Funktionen, die fremde Daten schreiben) für den Teil gleich 0; keine Fremdschlüssel über die Grenze |
| D4 | **Kommunikation nur über Feed und Befehle:** Ereignisse und Feed hinein, Befehle mit Idempotenzschlüssel hinaus (A6, HTTP-Client). Gemeinsamer Code nur aus `shared/` und den Verträgen (`hub/contracts`). | import-linter-Vertrag für den Teil ohne Ausnahmen; Befehle des Teils im Register |
| D5 | **Belegter Nutzen:** Eine Kennzahl verbessert sich nachweisbar: Antwortzeit des Webprozesses bei Spitzen, Wiederanlaufzeit, Betrieb beim Kunden (etwa Texterkennung auf eigener Hardware), Kosten. | Messung vor und nach dem Schnitt, festgehalten im Issue |
| D6 | **Betrieb tragbar:** eigener Container je Rolle, Gesundheitsprüfung, Metriken, dokumentierter Rückfall auf den gemeinsamen Prozess. | `DEPLOYMENT.md`, `docs/MONITORING.md`, Helm-Chart |

D1 bis D4 sagen, ob ein Schnitt möglich ist, D5, ob er sich lohnt, D6, ob er betreibbar ist. Fehlt D5, bleibt der
Teil im Monolithen, auch wenn D1 bis D4 erfüllt sind. Getrennte Prozessrollen (Worker je Warteschlange, eigener
Server für die Texterkennung) sind der erste Schritt und oft genug.

### 5. Kandidaten und Bewertung

Stand 02.12.2026 (`dev`, Release 0.14.3). „ja“ heißt erfüllt und belegt, „teilweise“ nennt, was fehlt, „nein“ ist
nicht erfüllt. Belege: Kennzahlen aus `docs/DATENDREHSCHEIBE.md`, Abschnitt 5 (K1, K2a, K5, K5b, K7), die Dienste
je Rolle in `docs/MONITORING.md` und die genannten ADRs und Issues.

| Kandidat | D1 Last | D2 Ausfall | D3 Daten | D4 Feed und Befehle | D5 Nutzen | D6 Betrieb | Ergebnis |
|---|---|---|---|---|---|---|---|
| **Ingestor** | ja: eigener Takt je Quelle, nachts Vollabgleiche, Spitzen durch Dateiabrufe und Texterkennung (eigenes Speicherlimit, `INGESTOR_MEM_LIMIT` bzw. `ingestor.resources`) | teilweise: Ohne ihn kommt nur kein neuer Bestand; er schreibt aber die Tabellen der Anwendung über den Schema-Vertrag und muss während jeder Migration stehen | nein: schreibt den RIS-Bestand (`insight_core`) und das Journal direkt über SQLAlchemy ([Schema-Vertrag](20260909-schema-contract-django-ingestor.md)) | nein: liest Quellen und Einstellungen aus den Tabellen der Anwendung, kein Befehl | ja: als eigener Prozess mit eigenem Speicherlimit treffen Abrufe und ihre Speicherspitzen die Webprozesse nicht | ja: eigenes Image und eigener Container, `/health` und `/metrics` an 9090, Lebenszeichen in Redis, Betriebsmonitor und Alarm | **bleibt eigener Dienst** (ist es seit Beginn). Offen bis zu einem sauberen Schnitt: D3 und D4, also Schreiben über die Adapter und Befehle der Drehscheibe statt direkt in die Tabellen (Epic #476); bis dahin hält der Schema-Vertrag die Kopplung prüfbar |
| **Suchindex** | teilweise: Indexlast folgt dem Abruf, läuft aber schon in der Warteschlange `index` des Workers | ja: ohne Elasticsearch sucht die Anwendung in der Datenbank, das Abonnement `suchindex` holt ab seinem Cursor nach | teilweise: eigenes Ziel (Elasticsearch); vier Schreibwege (K2a = 4), nach dem Umschalten auf `SEARCH_INDEX_SUBSCRIPTION=aktiv` nur noch einer | teilweise: Abonnement auf die `ris.*`-Ereignisse, liest die Dokumente aber über die Modelle des RIS-Bestands | nein: kein Engpass gemessen; die Indexierung im Worker kostet die Webprozesse nichts | ja als Worker-Rolle (Warteschlange `index`, Metriken des Workers) | **kein eigener Dienst.** Die Rolle im Worker genügt. Wieder prüfen, wenn K2a bei 1 ist und das Abonnement nur über die Fassade liest |
| **Dokumentkette mit Texterkennung** (#919) | ja: Tesseract braucht bis 3 GB und bis 30 Minuten je Datei, unabhängig von Webanfragen | ja: Aufträge bleiben im Journal, der Text kommt später; Abruf und Seiten laufen weiter | teilweise: liest Ablage und Objektspeicher, schreibt den erkannten Text aber über den Auftrag `file.extract_text` in den RIS-Bestand | ja: Aufträge über das Journal, Ergebnis als Ereignis `ris.file.text_extracted` | ja: seit dem eigenen Container `worker-heavy` (#932) warten Mails und Suchindex nicht mehr auf die Texterkennung; die Erkennung läuft auch auf einem eigenen Server (DEPLOYMENT.md, „Mehrere Server“) | ja: Container `worker-heavy`, Metriken je Warteschlange, Rückfall auf den Hauptworker | **eigene Prozessrolle im selben Image, kein eigener Code-Dienst.** Der Nutzen von D5 ist mit der Rolle erreicht; ein eigener Dienst brächte nur mehr Betrieb |
| **Bürgerportal** (#491) | ja: öffentliche Last, Suchmaschinen und Spitzen an Sitzungstagen, getrennt von Work und Session | nein: derselbe Prozess und dieselbe Datenbank wie Work und Session | nein: 39 direkte Zugriffe auf den RIS-Bestand im Code des Portals (K5b), Beschluss-Abos mit Fremdschlüssel auf Tagesordnungspunkte in Session | nein: liest über Modelle und die Fassade, nicht über Feed und Schnittstelle | offen: zu messen ist die Antwortzeit von Work und Session während Spitzen des Portals | teilweise: `MODUL_PORTAL` schaltet es ab, eigener Host über `PORTAL_HOSTS`, aber kein eigener Container | **nicht jetzt.** Erst A11 (eigene App `apps/portal`), K5b auf 0, Bezug nur über Fassade und offene Schnittstelle; dann D5 messen. Bis dahin trägt Skalierung der Webprozesse (`APP_PROCESSES`, mehrere web-Server) die Last |
| **Externe Sitzungsdienste** (Live-Übertragung, externer Protokolldienst) | ja: Statusabfragen und Leseaufträge rund um Sitzungen | ja: ohne sie fehlt nur die Funktion (Schalter `LIVE_UEBERTRAGUNG_AKTIV`, Protokolldienst je Mandant) | ja: eigene Tabellen bzw. eigener Speicher beim Dienst | ja: Live über eigene Aufträge, der Protokolldienst nur über Schnittstelle und Befehle mit Idempotenzschlüssel | ja: Lesungen laufender Übertragungen warten nicht auf OCR oder Mails (`worker-live`, #915) | ja: Container `worker-live` bzw. eigener Dienst außerhalb, eigene Freigabeliste der Hosts | **bleiben außerhalb bzw. eigene Rolle.** Neue externe Dienste binden wir nach diesem Muster an: Schnittstelle und Befehle hinein, eigene Rolle für Abrufe |

**Ergebnis:** Ein neuer eigener Dienst ist derzeit nicht belegt. Der Ingestor bleibt der einzige eigene Dienst mit
eigenem Code; Texterkennung und Live-Übertragungen sind eigene Prozessrollen im selben Image. Die nächsten Schritte
liegen bei D3 und D4 (Ingestor über die Drehscheibe, Bürgerportal nach A11), nicht in neuen Containern.

**Messplan für D5** (vor jedem künftigen Schnitt, festgehalten im Issue des Schnitts):

1. Antwortzeit p95 der Webprozesse (`mandari_http_request_duration_seconds`) je Modul während der Spitzen des
   Kandidaten, gegen eine ruhige Woche.
2. Wiederanlaufzeit nach Ausfall des Kandidaten (Ausfallprobe in Staging, D2), Rückstand bis null (K8).
3. Speicher und CPU je Rolle aus den Metriken der Container (`docs/MONITORING.md`, „Dienste je Rolle“).

## Alternativen

- **Module aus `INSTALLED_APPS` nehmen.** Bricht Migrationen und Fremdschlüssel anderer Module; erst Stufe 2.
- **Adressen registriert lassen und per Middleware mit 404 beantworten.** Menüs, Zeitpläne und Abonnements
  liefen weiter, Verweise fielen erst beim Klick auf. Verworfen: Was es nicht gibt, soll nicht registriert sein.
- **Ein Profilname statt drei Schalter** (`INSTALLATIONSPROFIL=session`). Weniger flexibel (Session mit
  Bürgerportal), und jeder neue Mix bräuchte einen Namen. Verworfen; die CI prüft die vier Grundprofile.
- **Sofort Dienste schneiden.** Ohne Kriterien und Messung entscheidet der Geschmack. Verworfen.

## Folgen

**Positiv**

- Installationen nur mit Session, nur mit Work oder nur mit Bürgerportal sind möglich und in der CI geprüft.
- Neue Kopplungen fallen auf: Ein Verweis, eine Adresse oder ein Zeitplan in ein abgeschaltetes Modul macht den
  Job rot.
- Für eigene Dienste gibt es einen Maßstab statt Einzelfallentscheidungen.

**Negativ**

- Stufe 1 lässt Tabellen, Signale, Admin und Verwaltungsbefehle abgeschalteter Module stehen. Seiten eines
  eingeschalteten Moduls, die Tabellen eines abgeschalteten lesen (Bestand in `module-unabhaengig`, etwa
  „Ladungen der Verwaltung“ in Work), zeigen dann nichts.
- Der Katalog muss gepflegt werden: Neue Stellen, die ein anderes Modul voraussetzen, gehören in dessen `code`.
- Der Job „Installationsprofile“ braucht einen Läufer mit PostgreSQL; die vier Profile migrieren darin gleichzeitig,
  jedes in seiner eigenen Datenbank (anfangs je Profil ein Läufer, zusammengelegt mit Issue #1113).

## Prüfung (Fitnessfunktion)

- CI-Job „Installationsprofile“ (`manage.py installationsprofil_pruefen`) für alle, nur Session, nur Work, nur
  Bürgerportal.
- Systemprüfung `module.E001` (unbekanntes Modul) und `module.E002` (Adresse eines abgeschalteten Moduls).
- `mandari/apps/common/tests/test_module.py`: Schalter, Katalog, Filter der Register, Vorlagenfilter.
- `manage.py installationsprofil_stufe2` (Arbeitsliste für Stufe 2, Abschnitt 3) mit
  `mandari/apps/common/tests/test_installationsprofil_stufe2.py` (Obergrenzen, für Work seit #1594 null) und
  `mandari/insight_core/tests/test_kontaktanfrage_ticket_kennung.py` (Kontaktanfrage ohne Fremdschlüssel).
- import-linter `module-unabhaengig`: Bestand darf nur kürzer werden.

## Bezug

- `apps/common/module.py`, `mandari/routing.py`, `apps/common/management/commands/installationsprofil_pruefen.py`,
  `apps/common/management/commands/installationsprofil_stufe2.py`
- `docs/MONITORING.md`, „Dienste je Rolle: Gesundheit, Metriken, Rückfall“ (D6 je Rolle)
- `DEPLOYMENT.md`, „Installationsprofile: Module abschalten“
- `docs/DATENDREHSCHEIBE.md`, Abschnitt 5 (Architektur-Kennzahlen)
