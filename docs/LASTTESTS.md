# Lasttests, Mengengerüste und Größenempfehlungen

Stand: Oktober 2026 (Issue #228). Betreiber planen mit einem Mengengerüst —
Mandanten, Gremien, Sitzungen pro Jahr, Vorlagen, Dokumente, gleichzeitige
Nutzung. Dafür braucht es Nachweise, die sich wiederholen lassen. Diese Seite
hält fest, **was** wir messen, **womit** und **was dabei herauskam**; sie
kennzeichnet, welche Zahl gemessen und welche abgeleitet ist.

Bausteine:

| Baustein | Ort |
|---|---|
| Datengenerator nach Mengengerüst | `manage.py generate_load_data --profile klein\|mittel\|gross` |
| Lastszenarien (Locust) | `loadtest/locustfile.py`, Befehle in Abschnitt 7 |
| Bericht und Zeit-Budgets | `loadtest/auswerten.py`, Budgets und Laufparameter in `loadtest/budgets.json` |
| Lasttest in der CI | Workflow `Lasttest` (`.github/workflows/lasttest.yml`): werktags auf `dev`, von Hand, Pfadfilter |
| Abfrage-Budgets der Kernseiten | `scripts/check_performance_budgets.py`, Budgets in `scripts/performance_budgets.json` (jeder Pull Request) |

Dateien im Ordner `loadtest/`:

| Datei | Zweck |
|---|---|
| `locustfile.py` | Szenarien (Portal, Sitzungsdienst, Fraktion, OParl, Live-Abstimmung, Sitzungsgeldlauf) |
| `budgets.json` | je Mengengerüst: Laufparameter, PostgreSQL-Einstellungen, Budgets für p95 und Fehlerquote |
| `auswerten.py` | Bericht aus den Locust-Ergebnissen, Prüfung der Budgets (Status 1 bei Verletzung) |
| `ressourcen.py` | CPU und Speicher der Anwendung, Datenbank, Suche und des Lastgebers mitschreiben (Linux) |
| `Caddyfile` | vorgeschalteter Webserver wie im Betrieb (TLS, Kompression, mehrere Anwendungsprozesse) |

**Nur gegen eigene Test- oder Entwicklungsinstanzen.** Niemals gegen eine Produktionsinstanz
oder fremde Systeme: Der Generator legt Konten mit bekanntem Passwort an, die Szenarien
schreiben Stimmen und Sitzungsgeld-Positionen.

## 1. Referenz-Mengengerüste

Die drei Klassen orientieren sich an typischen Vergaben: eine kreisangehörige
Gemeinde, eine Mittelstadt mit Eigenbetrieb und eine Großstadt mit
Bezirksvertretungen. Die Zahlen sind bewusst am oberen Rand der jeweiligen
Klasse, damit ein bestandener Test den Regelfall abdeckt.

| Kennzahl | klein | mittel | groß | Begründung |
|---|---:|---:|---:|---|
| Einwohner (Orientierung) | 20.000 | 100.000 | 500.000+ | typische Größenklassen von Kommunen |
| Mandanten (Session) | 1 | 2 | 3 | Stadt; dazu Eigenbetrieb bzw. Zweckverband mit eigenem Sitzungsdienst |
| Gremien je Hauptmandant | 6 | 20 | 60 | Rat, Haupt- und Fachausschüsse; groß: dazu 9 Bezirksvertretungen, Beiräte, Kommissionen |
| Personen (Mandatsträger, sachkundige Bürger) | 60 | 250 | 900 | Ratsgröße nach Gemeindeordnung plus Ausschuss- und Bezirksbesetzung |
| Sitzungen pro Jahr | 40 | 200 | 800 | Rat monatlich, Ausschüsse 6- bis 10-mal, Bezirksvertretungen monatlich |
| Tagesordnungspunkte je Sitzung | 8 | 12 | 12 | Ratssitzungen einer Großstadt haben 20 bis 40, der Mittelwert über alle Gremien liegt darunter |
| Vorlagen pro Jahr | 300 | 1.500 | 6.000 | Köln: 42.247 Vorgänge über rund zehn Jahre im Ingestor-Bestand |
| Dokumente (Anlagen, PDF) | 600 | 4.000 | 20.000 | zwei bis drei Anlagen je Vorlage, zwei Jahre Historie |
| Gleichzeitige Nutzer | 20 | 100 | 400 | Sitzungsdienst plus Fraktionen plus Publikum während einer Ratssitzung |
| Abstimmungsteilnehmer (Rat) | 30 | 60 | 90 | Ratsgröße; Köln hat 90 Ratsmitglieder plus Oberbürgermeisterin |
| Fraktionsmitglieder (Work, je Fraktion) | 8 | 15 | 25 | größte Fraktion im Rat |
| Anträge je Fraktion (zwei Jahre) | 100 | 400 | 1.500 | Anträge, Anfragen, Entwürfe im Editor |

Der Generator erzeugt zwei Jahre Historie (die Tabelle nennt Werte pro Jahr),
Nebenmandanten erhalten ein Zehntel der Mengen des Hauptmandanten. Das Profil
`klein` legt zum Beispiel 80 Sitzungen, 640 Tagesordnungspunkte, 600 Vorlagen,
600 Dateien, 1.340 Anwesenheiten und 2.412 Einzelstimmen an, das Profil `gross`
1.920 Sitzungen, 23.040 Tagesordnungspunkte, 14.400 Vorlagen, 24.000 Dateien,
73.596 Anwesenheiten und 263.560 Einzelstimmen — jeweils mit der Spiegelung im
Bürgerportal (Insight), einer Fraktion je Mandant mit Anträgen, einem
Standard-Sitzungsgeld je Gremium und der freigeschalteten OParl-Schnittstelle
je Mandant. Auf dem CI-Läufer dauert das Profil `gross` rund 105 s, der
Suchindex danach rund 140 s.

Alle Daten sind synthetisch, mit `last-<profil>` gekennzeichnet und mit
`--reset` rückstandslos zu entfernen. Außerhalb von `DEBUG` bricht das Kommando
ab, sofern nicht `--ich-weiss-was-ich-tue` gesetzt ist: Die Konten haben ein
bekanntes Passwort und gehören nie in eine Produktionsdatenbank.

## 2. Lastszenarien

Locust-Szenarien mit Gewichtung; die Mischung bildet eine Ratssitzung mit
Publikum nach (viele Lesezugriffe, wenige Schreibvorgänge):

| Szenario | Gewicht | Was passiert |
|---|---:|---|
| Portal | 5 | Einstieg der Kommune, Startseite, Sitzungsliste, Vorgangsliste, Detailseiten, Suche (Seite und Ergebnis-Partial, Elasticsearch) |
| Sitzungsdienst | 3 | Anmeldung, Sitzungsliste, Sitzungsdetail, Sitzungsmappe (PDF), Vorlagenliste, Vorlage, übergreifende Suche |
| Fraktion | 2 | Anmeldung, Dashboard, Dokumentliste, Editor-Seite |
| OParl | 1 | anonyme Abnehmer beider Ausgaben (Aggregator `/oparl/v1/…` und Session-Schnittstelle `/session/<slug>/api/oparl/…`): Listen lesen, weiterblättern, Einzelobjekte, Listen erneut mit `If-None-Match` |
| Live-Abstimmung | genau 1 | Protokollführung der laufenden Ratssitzung: Abstimmungsseite, Einzelstimmen aller Anwesenden per Formular |
| Sitzungsgeldlauf | genau 1 | Abrechnungslauf je Monat, rückwärts durch die Historie, während die übrigen Szenarien laufen |

Ein Locust-Nutzer wartet ein bis vier Sekunden zwischen zwei Aufrufen und
erzeugt damit gemessen 0,37 Anfragen je Sekunde — deutlich mehr als ein
Mensch, der liest. Die Größenempfehlungen (Abschnitt 6) rechnen deshalb über
Anfragen je Sekunde, nicht über Locust-Nutzer.

Nicht abgebildet: die Synchronisation durch den Ingestor. Sie greift nicht
über HTTP auf die Anwendung zu, sondern schreibt in die Datenbank; ihre Last
steht in den Betriebsdaten (Verbindungsbudget in Abschnitt 6).

## 3. Kennzahlen und Bericht

`loadtest/auswerten.py` macht aus einem Lauf einen Bericht (Markdown, in der
CI als Zusammenfassung des Laufs, dazu Rohdaten als Artefakt):

- Anfragen, **Durchsatz** (Anfragen/s) und **Fehlerquote** gesamt und je Szenario
- **p95** (dazu Median, p99, Maximum) je Szenario aus allen Einzelwerten und je Endpunkt
- Trefferquote der **bedingten Anfragen** (`304 Not Modified` auf `If-None-Match`)
- **Ressourcen**: CPU und Speicher der Anwendungsprozesse, von PostgreSQL, Redis,
  Elasticsearch, Caddy und des Lastgebers, offene Datenbankverbindungen
- bei einer **Kapazitätsmessung** (Stufenlast) je Stufe Durchsatz, p95,
  Fehlerquote und CPU sowie die höchste Stufe innerhalb der Zielwerte
  (p95 bis 1 s, Fehlerquote bis 1 %)

## 4. Performance-Budgets in der CI

Zwei Stufen, damit die CI nicht bei jedem Pull Request einen Lasttest fährt:

### 4.1 Abfrage-Budgets je Kernseite (jeder Pull Request)

`scripts/check_performance_budgets.py` misst im Job „Smoke-Tests“ die Kernseiten aus
`scripts/performance_budgets.json` (Insight, Session, OParl-Ausgaben und Work; je Seite eine
Beschreibung, die erlaubte Zahl der Abfragen und eine Zeitgrenze) mit dem Django-Test-Client
gegen die Daten des Profils `klein` (kalter Cache, Minimum aus drei Läufen, wenige Sekunden):

- **Abfragen** sind hart: mehr Abfragen als im Budget lassen den CI-Lauf scheitern. Budgets
  dürfen nur sinken (`--update` zieht nach unten nach).
- **Zeit** ist hier nur eine Warnung (500 ms bei gemessenen 10–200 ms), weil einzelne Aufrufe
  auf CI-Läufern stark schwanken. Die harte Zeitprüfung macht der Lasttest (4.2).

Die Zahlen sind mit Paginierung konstant; ein N+1-Zugriff würde sofort als Sprung sichtbar.
Maßgeblich sind die Werte in der JSON-Datei; diese Seite wiederholt sie bewusst nicht.

### 4.2 Lasttest mit Zeit-Budgets (werktags auf `dev`, von Hand, Pfadfilter)

Der Workflow `Lasttest` startet die Anwendung wie im Betrieb — Daphne hinter
Caddy (TLS, Kompression), mit der gewählten Zahl Prozesse über
`mandari.app_processes` wie im Container (#718), PostgreSQL mit den
Einstellungen der Größenklasse, Redis, Elasticsearch —, erzeugt die Daten und
lässt die Szenarien laufen
(Profil `klein`: rund sieben Minuten). Der Lauf scheitert, wenn

- die Fehlerquote gesamt oder in einem Szenario über 1 % liegt,
- das p95 eines Szenarios oder einer Kernseite sein Budget überschreitet,
- ein Szenario mit Budget nichts gemessen hat (Anmeldung gescheitert, Adresse geändert).

Wann er läuft und wann eine Zeit-Regression damit auffällt:

| Auslöser | Profil | Geprüfter Stand | Regression fällt auf |
|---|---|---|---|
| Zeitplan, werktags | `klein` | Zweig `dev`, in den die Pull Requests gehen | am Werktag nach dem Merge |
| Pull Request, der `loadtest/`, den Workflow, den Datengenerator oder den Code der Szenarien OParl (`mandari/hub/api/`, Session-Schnittstelle), Live-Abstimmung oder Sitzungsgeldlauf (je View und Service) ändert | `klein` | der Pull Request | vor dem Merge |
| von Hand, auch auf einem Branch (`gh workflow run lasttest.yml --ref <branch>`) | wählbar | der gewählte Branch | vor dem Merge, wenn jemand ihn startet |

Bewusst **nicht** im Pfadfilter: Views und Templates der übrigen Kernseiten
(Insight-Listen und Suche, Sitzungsdienst, Fraktion). Sie ändern sich in rund
zwei Dritteln aller Pull Requests; ein Lasttest dort belegte bei jedem einen
weiteren Läufer, und Läufer sind der Engpass paralleler Arbeit. Für diese
Seiten gilt vor dem Merge das Abfrage-Budget (4.1) als harte Prüfung — ein
N+1-Zugriff, die häufigste Ursache einer langsamen Liste, fällt dort sofort
auf —, die Zeit prüft der Lauf auf `dev` am nächsten Werktag. Wer eine
Kernseite grundlegend umbaut, startet den Lasttest vor dem Merge von Hand auf
seinem Branch. Der Pfadfilter nennt nur Dateien, die es gibt; das prüft ein
Test (`apps/common/tests/test_lasttest_auswertung.py`).

Budgets des Profils `klein` (p95 in ms, rund das 2,5-Fache von zwei
Referenzläufen; dürfen nur sinken):

| Szenario | Budget | | Kernseite | Budget |
|---|---:|---|---|---:|
| Portal | 900 | | `/insight/` | 400 |
| Sitzungsdienst | 900 | | `/insight/termine/` | 600 |
| Fraktion | 1.000 | | `/insight/vorgaenge/` | 600 |
| OParl | 800 | | `/insight/suche/partials/results/` | 1.800 |
| Live-Abstimmung | 2.100 | | `/session/meetings/` | 800 |
| Sitzungsgeldlauf | 6.500 | | `/session/meetings/<id>/` | 700 |
| | | | `/session/papers/` | 800 |
| | | | `/work/` | 700 |
| | | | `/work/documents/` | 1.000 |

### 4.3 Budgets ändern

Budgets dürfen nur sinken. Nennt der Bericht unter „Hinweise“ ein Budget mit großer
Reserve, kann es im selben Pull Request gesenkt werden. Ein neues Szenario oder ein
neuer Endpunkt bekommt sein Budget aus einem Lauf in der CI (etwa doppelter p95,
auf 100 ms gerundet). Ein Test (`mandari/apps/common/tests/test_lasttest_auswertung.py`)
prüft, dass `budgets.json` nur Szenarien und Endpunkte nennt, die `locustfile.py` misst.

## 5. Gemessene Ergebnisse

Alle Läufe in diesem Abschnitt: GitHub-Läufer `ubuntu-latest` mit **4 vCPU und
16 GB RAM** für Anwendung, PostgreSQL 16, Redis, Elasticsearch 8.17, Caddy
**und** den Lastgeber zusammen; `DEBUG=false`, Python 3.14, gleicher Seed. Ein
Zielsystem trennt Lastgeber und Anwendung; die Zahlen sind deshalb eher
vorsichtig. Wiederholen: Workflow `Lasttest`, Eingaben wie angegeben.

### 5.1 Profil `klein` — Budget-Gate (1. Oktober 2026)

20 Nutzer, Anlauf 5/s, 3 Minuten, ein Daphne-Prozess. Zwei Läufe:
1.278 bzw. 1.319 Anfragen, 7,2 bzw. 7,4 Anfragen/s, **0 Fehler**, p95 gesamt
jeweils 350 ms. p95 je Szenario in ms (Lauf 1 / Lauf 2):

| Szenario | p95 | Median (Lauf 2) |
|---|---:|---:|
| Portal | 307 / 334 | 27 |
| Sitzungsdienst | 359 / 313 | 62 |
| Fraktion | 371 / 367 | 104 |
| OParl | 288 / 318 | 38 |
| Live-Abstimmung (30 Stimmen je Abstimmung) | 817 / 819 | 128 |
| Sitzungsgeldlauf (ein Monat) | 2.560 / 2.567 | 260 |

Ausgewählte Endpunkte (Lauf 2): Startseite p95 74 ms, Suchergebnisse
(Elasticsearch) 460 ms, Sitzungsliste im Sitzungsdienst 280 ms,
Sitzungsmappe (PDF) 500 ms, Anmeldung (POST) 1.900 ms. Ressourcen: Anwendung
im Mittel 0,5 Kerne (Spitze 2), 290 MB; PostgreSQL 0,1 Kerne, 11 Verbindungen;
Elasticsearch 1,65 GB.

### 5.2 Kapazität je Anwendungsprozess — Profil `klein`, ein Prozess

Stufenlast 10 bis 80 Nutzer, je Stufe 2 Minuten (die ersten 20 s nach dem
Wechsel zählen nicht):

| Nutzer | Anfragen/s | Fehlerquote | Median | p95 | CPU Anwendung | CPU Datenbank |
|---:|---:|---:|---:|---:|---:|---:|
| 10 | 3,2 | 0 % | 47 | 232 | 19 % | 5 % |
| 20 | 7,1 | 0 % | 55 | 246 | 42 % | 10 % |
| 30 | 10,7 | 0 % | 64 | 318 | 67 % | 15 % |
| **40** | **14,6** | **0 %** | **74** | **300** | **87 %** | **18 %** |
| 60 | 19,8 | 0 % | 295 | 1.003 | 146 % | 33 % |
| 80 | 22,0 | 1,0 % | 912 | 1.620 | 164 % | 34 % |

Ein Daphne-Prozess trägt **rund 15 Anfragen/s** innerhalb der Zielwerte und
sättigt bei rund 20 Anfragen/s (etwa 1,5 Kerne; Datenbanktreiber und
PDF-Erzeugung geben die Interpreter-Sperre frei). Je Anfrage kostet der
Bestand `klein` rund **0,06 CPU-Sekunden** in der Anwendung und 0,012 in der
Datenbank.

### 5.3 Kapazität — Profil `gross`, vier Prozesse

Stufenlast 25 bis 200 Nutzer, je Stufe 2 Minuten, Datenbank mit den
Einstellungen der Klasse „groß“. Gemessen vor #718 mit vier Daphne-Prozessen
an eigenen Ports, verteilt durch Caddy (`least_conn`); seitdem startet der
Workflow die Prozesse wie der Container (Abschnitt 5.6):

| Nutzer | Anfragen/s | Fehlerquote | Median | p95 | CPU Anwendung | CPU Datenbank |
|---:|---:|---:|---:|---:|---:|---:|
| 25 | 9,2 | 0 % | 62 | 292 | 119 % | 29 % |
| **50** | **18,5** | **0 %** | **84** | **419** | **222 %** | **55 %** |
| 75 | 25,8 | 0 % | 187 | 1.427 | 339 % | 80 % |
| 100 | 29,3 | 0 % | 604 | 2.398 | 409 % | 82 % |
| 150 | 30,2 | 0 % | 1.956 | 6.609 | 475 % | 86 % |
| 200 | 32,0 | 9,4 % | 3.468 | 7.661 | 465 % | 82 % |

Der Läufer sättigt bei rund 30 Anfragen/s: Ab 75 Nutzern sind alle vier
Kerne belegt. Je Anfrage kostet der Bestand `gross` rund **0,12 CPU-Sekunden**
in der Anwendung und **0,03** in der Datenbank — doppelt so viel wie `klein`
(längere Listen, mehr Anwesende je Sitzung, größerer Suchindex).

### 5.4 Lauf „Großstadt“ mit fester Nutzerzahl

Profil `gross`, 400 Nutzer, Anlauf 2/s, 10 Minuten, vier Prozesse: 39.671
Anfragen, 66 Anfragen/s, **Fehlerquote 61 %**, p95 7,1 s. Der Läufer ist mit
dem Mengengerüst „groß“ um ein Mehrfaches überlastet (400 Locust-Nutzer
fordern rund 150 Anfragen/s, der Läufer trägt 30); die Fehler sind
`503`-Antworten der Anwendung, wenn der Datenbank-Pool keine Verbindung mehr
frei hat. Der Lauf ist reproduzierbar und liefert den vollständigen Bericht
mit p95 je Szenario; als Nachweis für die Klasse „groß“ taugt nur ein Lauf auf
Hardware nach Abschnitt 6 (Abschnitt 7.5).

Ein früherer Lauf mit dem Profil `mittel` (100 Nutzer, Anlauf 10/s, zwei
Prozesse) war ebenfalls über der Grenze des Läufers: 25 Anfragen/s, p95 2,9 s,
1,1 % Fehler — alle in den ersten 30 Sekunden, als die Anmeldungen gleichzeitig
eintrafen.

### 5.5 Befunde

- **Anmeldewellen** sind der teuerste Einzelvorgang: Eine Anmeldung kostet
  rund 1,5 bis 2 s CPU (PBKDF2 mit 1,2 Mio. Runden, Django-Standard). Treffen
  viele zugleich ein, halten sie Datenbankverbindungen, bis der Pool leer ist;
  die Anwendung antwortet dann mit 503 statt zu hängen (gewollt). Die
  Laufparameter verteilen den Anlauf deshalb (2 Nutzer/s bei `mittel` und `gross`).
- **Sitzungsgeldlauf**: Die Positionen wurden einzeln gespeichert, je
  Position rund acht Abfragen samt Eintrag in die Hash-Kette des Protokolls.
  Ein Monat dauerte bei `klein` 0,3 bis 2,6 s, bei `mittel` unter Last 45 bis
  52 s, bei `gross` unter Last bis 82 s. Seit #715 gesammelt gespeichert, mit
  einer Sperre des Kettenkopfs für alle Einträge: Ein Jahreslauf `klein`
  (570 Positionen, Entwicklerrechner, SQLite) braucht 15 statt 4.565 Abfragen
  und 0,23 statt 1,3 bis 1,5 s; die Abfragen hängen nicht mehr von der Zahl der
  Positionen ab.
- **OParl, Sitzungsliste der Session-Schnittstelle**: 100 Sitzungen je Seite
  mit eingebetteten Tagesordnungspunkten und Einzelstimmen (Profil `klein`
  rund 600 KB je Seite, p95 570 bis 830 ms). Bedingte Anfragen sparen die
  Übertragung, nicht die Rechenzeit — das ETag entsteht aus der fertigen
  Antwort. Während einer Live-Abstimmung ändert sich die Liste mit jeder
  Stimme; dann antworten nur 17 bis 25 % der bedingten Anfragen mit 304, bei
  den übrigen Listen rund 94 bis 100 %.
- **Live-Abstimmung**: 30 Einzelstimmen in einem Formular: p95 rund 0,9 s
  (seit #291 gesammelt gespeichert; vorher rund 2,7 s auf dem Entwicklerrechner).

### 5.6 Ein Prozess gegen vier im Container — Profil `gross` (19. Oktober 2026)

Stufenlast 10 bis 100 Nutzer, je Stufe 2 Minuten, Datenbank mit den
Einstellungen der Klasse „groß“; die Anwendung startet wie im Container über
`mandari.app_processes` (`APP_PROCESSES`, #718), alle Prozesse an einem Port.
Zwei Läufe auf demselben Stand, nur die Prozesszahl verschieden:

| Nutzer | 1 Prozess: Anfragen/s | p95 | Fehler | 4 Prozesse: Anfragen/s | p95 | Fehler |
|---:|---:|---:|---:|---:|---:|---:|
| 10 | 3,4 | 171 | 0 % | 3,4 | 250 | 0 % |
| 25 | **8,8** | **276** | 0 % | 9,2 | 312 | 0 % |
| 50 | 16,5 | 1.287 | 0 % | 17,7 | 630 | 0 % |
| 75 | 20,5 | 2.248 | 4,9 % | **27,0** | **700** | 0 % |
| 100 | 25,5 | 2.357 | 17,3 % | 28,4 | 2.626 | 0 % |

Getragen (p95 bis 1 s, höchstens 1 % Fehler) sind mit einem Prozess **25
Nutzer bei 8,8 Anfragen/s**, mit vier Prozessen **75 Nutzer bei 27,0
Anfragen/s**: dreimal so viel. Ein Prozess bleibt ab 75 Nutzern bei rund 1,6
Kernen stehen (CPU der Stufen), vier Prozesse belegen bei 100 Nutzern 4,25
Kerne; dann ist der Läufer mit seinen 4 vCPU für alles zusammen voll. Die Fehler mit einem Prozess sind
`503`-Antworten bei erschöpftem Datenbank-Pool; mit vier Prozessen gab es
keine. Speicher: ein Prozess im Mittel 430 MB (Spitze 512), vier zusammen
1.364 MB (Spitze 1.705); PostgreSQL höchstens 42 Verbindungen. Läufe:
Workflow `Lasttest`, Stand `8e73102`, Aufruf in Abschnitt 7.

## 6. Größenempfehlungen

**Wichtig:** Ein Anwendungsprozess sättigt bei rund 20 Anfragen/s, egal wie
viele Kerne der Server hat. Weitere Kerne nutzt die Anwendung nur mit weiteren
Prozessen: in Docker Compose `APP_PROCESSES` (Vorgabe 1, `DEPLOYMENT.md`,
„Mehrere Anwendungsprozesse“, #718), im Helm-Chart `app.replicas`. Mit einem
Prozess liegt die Klasse „mittel“ an der Grenze, „groß“ ist mit einem Prozess
nicht zu tragen.

Rechenweg: Bedarf in Anfragen je Sekunde × gemessene CPU-Sekunden je Anfrage
(Abschnitte 5.2 und 5.3) ÷ Zielauslastung 60 %. Für den Bedarf nehmen wir an,
dass ein gleichzeitig aktiver Mensch **alle zehn Sekunden** eine Seite oder ein
Teilstück abruft (0,1 Anfragen/s, ein Locust-Nutzer erzeugt 0,37). Wer andere
Nutzungszahlen hat, rechnet mit derselben Formel nach.

| Klasse | Gleichzeitige Nutzer | Bedarf | CPU je Anfrage (Anwendung / Datenbank) | Anwendung | Datenbank |
|---|---:|---:|---|---:|---:|
| klein | 20 | 2 Anfragen/s | 0,06 / 0,012 s (gemessen) | 0,2 Kerne | 0,05 Kerne |
| mittel | 100 | 10 Anfragen/s | 0,09 / 0,02 s (zwischen klein und groß) | 1,5 Kerne | 0,4 Kerne |
| groß | 400 | 40 Anfragen/s | 0,12 / 0,03 s (gemessen) | 8 Kerne | 2 Kerne |

| Empfehlung | klein | mittel | groß | Status |
|---|---|---|---|---|
| vCPU (gesamt) | 2 | 4 | 12 | Rechenweg oben; dazu Suche, Cache, System. groß bisher 8 (abgeleitet), jetzt aus der Messung |
| RAM (gesamt) | 8 GB | 16 GB | 32 GB | aus den gemessenen Belegungen mit Reserve; die Speichergrenzen der mitgelieferten `docker-compose.yml` ergeben zusammen rund 10,8 GB, werden aber selten gleichzeitig ausgeschöpft (`README.md`) |
| Anwendungsprozesse (Daphne) | 1 | 2 | 8 | ein Prozess trägt rund 15 Anfragen/s beim Bestand `klein` (gemessen, 5.2), beim Bestand `gross` etwa die Hälfte (doppelte Kosten je Anfrage, 5.3), und nutzt bis 1,5 Kerne. Docker Compose: `APP_PROCESSES` (#718); Helm-Chart: `app.replicas` |
| RAM je Anwendungsprozess | 1 GB | 1 GB | 1 GB | gemessen 300 bis 480 MB je Prozess unter Last; Docker Compose: `MANDARI_MEM_LIMIT` = Prozesse × 1 GB (Grenze für den ganzen Container: 1g, 2g, 8g) |
| PostgreSQL `mem_limit` | 1 GB | 4 GB | 8 GB | Bestand: 0,1 / 0,5 / 2 GB je Mandant und Jahr, Index soll in den Cache passen |
| `shared_buffers` / `effective_cache_size` | 256 MB / 768 MB | 1 GB / 3 GB | 2 GB / 6 GB | Faustregel ein Viertel / drei Viertel (`DEPLOYMENT.md`); so auch im Lasttest |
| `work_mem` | 8 MB | 8 MB | 16 MB | gilt je Sortiervorgang; mit `max_connections` gemeinsam ändern |
| `max_connections` | 150 | 200 | 300 | Summe der Dienstgrenzen plus Reserve, siehe unten |
| `DB_POOL_MAX` je Anwendungsprozess | 10 | 10 | 10 | mehr Prozesse statt größerer Pools; im Lasttest nie mehr als 42 Verbindungen bei vier Prozessen. Jeder Prozess hat einen eigenen Pool; ab zwei Prozessen PgBouncer (`DEPLOYMENT.md`), dann sieht PostgreSQL von der Anwendung höchstens `PGBOUNCER_DEFAULT_POOL_SIZE` |
| Elasticsearch Heap | 1 GB | 2 GB | 4 GB | 1 GB Heap reichte im Lasttest auch für `gross` (1,8 GB Container); Reserve für echte Volltexte |
| Redis | 256 MB | 512 MB | 1 GB | Cache, Sessions, Channel-Layer; gemessen unter 30 MB |
| Ingestor (nur mit Bürgerportal) | 1 GB | 2 GB | 4 GB | OCR-Worker je nach Dokumentvolumen zusätzlich |

Verbindungsbudget je Klasse (Rechnung wie in `DEPLOYMENT.md`, „Datenbankverbindungen: Budget“):

| Dienst | klein | mittel | groß |
|---|---:|---:|---:|
| Anwendung (Prozesse × `DB_POOL_MAX`; mit PgBouncer `DEFAULT_POOL_SIZE`) | 10 | 20 | 80 |
| übrige Dienste der mitgelieferten `docker-compose.yml` (Ingestor 30, `worker` 22, `worker-heavy` 7, `worker-live` 7, Verwaltungsbefehle der Zeitpläne 8, Website 10, Sicherung 2, Reserve Superuser 3) | 89 | 89 | 89 |
| **Summe** | **99** | **109** | **169** |
| `max_connections` | 150 | 200 | 300 |

Ein eigener OCR-Worker aus dem Ingestor-Image kommt mit 30 Verbindungen hinzu. Die Vorgabe
`POSTGRES_MAX_CONNECTIONS=100` der Compose-Datei reicht für „klein“ nur knapp (99 mit den Plätzen der
Texterkennung in `text`). Wer einen Dienst hinzufügt, trägt ihn ein und prüft die
Summe; dieselbe Regel wie in `DEPLOYMENT.md`.

Offen: ein Lauf „Großstadt“ auf Hardware nach dieser
Tabelle, mit Lastgeber auf einem eigenen Rechner (Anleitung in
Abschnitt 7.5). Er bestätigt oder korrigiert die Annahme von 0,1
Anfragen/s je Nutzer nicht — die gehört aus Betriebsdaten (Zugriffsprotokoll
während einer Ratssitzung) —, aber die Kosten je Anfrage auf Zielhardware.

## 7. Befehle

### 7.1 In der CI (empfohlen)

Der Workflow [`Lasttest`](../.github/workflows/lasttest.yml) baut die Umgebung
auf einem GitHub-Läufer auf (Daphne hinter Caddy, PostgreSQL mit den
Einstellungen der Größenklasse, Redis, Elasticsearch), erzeugt die Daten, lässt
Locust laufen und prüft die Budgets. Er läuft

- werktags auf `dev` mit dem Profil `klein` (Budget-Gate),
- von Hand: *Actions → Lasttest → Run workflow*, Profil `klein`, `mittel` oder
  `gross` (der Lauf „Großstadt“), Nutzerzahl, Laufzeit und Zahl der
  Anwendungsprozesse optional (höchstens 2.000 Nutzer, 16 Prozesse, 60 Minuten);
  mit **Stufen** (z. B. `25,50,75,100,150,200`) eine Kapazitätsmessung statt
  fester Nutzerzahl,
- in Pull Requests, die `loadtest/`, den Workflow, den Datengenerator oder den
  Code der Szenarien OParl, Live-Abstimmung und Sitzungsgeldlauf ändern (Liste
  unter `pull_request.paths` im Workflow).

Ein Pull Request, der eine andere Kernseite umbaut (etwa eine Liste in Insight
oder im Sitzungsdienst), löst den Lasttest nicht aus. Vor dem Merge von Hand auf
seinem Branch starten: `gh workflow run lasttest.yml --ref <branch>` (ohne
weitere Eingaben: Profil `klein` mit Budget-Gate). Abdeckung im Einzelnen: Abschnitt 4.2.

Ergebnis: Bericht in der Zusammenfassung des Laufs, Rohdaten (CSV, HTML-Bericht
von Locust, Ressourcen, Protokolle der Anwendung) als Artefakt `lasttest-<profil>`
bzw. `lasttest-<profil>-kapazitaet`. Der Läufer hat 4 vCPU für alles zusammen; das
Profil `gross` mit 400 Nutzern überlastet ihn (Einordnung in Abschnitt 5.4).

Ein Prozess gegen vier (Abschnitt 5.6, #718), nacheinander auf demselben Stand:

```bash
gh workflow run lasttest.yml --ref dev -f profil=gross -f prozesse=1 -f stufen=10,25,50,75,100 -f stufendauer=120
gh workflow run lasttest.yml --ref dev -f profil=gross -f prozesse=4 -f stufen=10,25,50,75,100 -f stufendauer=120
```

### 7.2 Kapazitätsmessung (Stufenlast)

`LOADTEST_STUFEN=25,50,100` (und optional `LOADTEST_STUFENDAUER`, Vorgabe 120 s)
ersetzt die feste Nutzerzahl durch Stufen; `-u`/`-r` sind dann wirkungslos. Der
Bericht nennt je Stufe Durchsatz, p95, Fehlerquote und CPU (ohne die ersten 20 s
nach jedem Wechsel) und die höchste Stufe mit p95 bis 1 s und höchstens 1 %
Fehlern. Budgets gelten dabei nicht — die Messung überschreitet die Grenze absichtlich.

```bash
LOADTEST_PROFILE=gross LOADTEST_STUFEN=25,50,75,100 locust -f loadtest/locustfile.py --headless --host http://127.0.0.1:8000 --csv loadtest/results/gross-kapazitaet
python loadtest/auswerten.py bericht --profil gross --ergebnisse loadtest/results/gross-kapazitaet
```

### 7.3 Lokal gegen den Entwicklungsserver

Alle Befehle aus `mandari/` (die Anwendung) bzw. dem Repo-Root (Locust). Der
Entwicklungsserver ist Daphne (ASGI), genau wie im Betrieb — nur mit einem Prozess.

```bash
cd mandari
npm ci --no-audit --no-fund && npm run build          # Vite-Manifest für die Seiten

export DEBUG=true
export DATABASE_URL=sqlite:///$PWD/../.lasttest.sqlite3   # oder eine PostgreSQL-URL
export ENCRYPTION_MASTER_KEY=$(python -c 'import base64,secrets;print(base64.b64encode(secrets.token_bytes(32)).decode())')
export ELASTICSEARCH_AUTO_INDEX=False
export ELASTICSEARCH_URL=                              # leer: Suche fällt sofort auf die Datenbank zurück
export REDIS_URL=                                     # leer: Cache im Prozess, Channel-Layer im Speicher
export ALLOWED_HOSTS=localhost,127.0.0.1
export OPARL_API_RATE_LIMIT=0                         # alle simulierten Abnehmer kommen von einer Adresse
export LASTGRENZE_GAST_SEKUNDEN=0 LASTGRENZE_KONTO_SEKUNDEN=0
export DJANGO_LOG_LEVEL=WARNING

python manage.py migrate --noinput
python manage.py generate_load_data --profile klein   # letzte Zeile: LOADTEST_BODY_ID=<uuid>
python manage.py runserver 127.0.0.1:8000 --noreload
```

Hinweis zu `ELASTICSEARCH_URL`: Zeigt die URL auf einen Server, der nicht
antwortet, wartet der Client seine Wiederholungen ab (bis über eine Minute je
Suche). Leer lassen oder Elasticsearch tatsächlich starten.

In einem zweiten Terminal (Repo-Root):

```bash
python -m venv .locust && .locust/bin/pip install -r loadtest/requirements.txt
export LOADTEST_PROFILE=klein
.locust/bin/locust -f loadtest/locustfile.py --headless --host http://127.0.0.1:8000 \
       -u 20 -r 5 -t 3m --csv loadtest/results/klein --html loadtest/results/klein.html
python loadtest/auswerten.py bericht --profil klein --ergebnisse loadtest/results/klein
```

`-u` ist die Zahl gleichzeitiger Nutzer aus dem Mengengerüst (klein 20, mittel 100,
groß 400), `-r` die Anlaufrate je Sekunde, `-t` die Laufzeit; die Werte je Profil
stehen in `budgets.json`. Ohne `--headless` öffnet Locust eine Web-Oberfläche auf
http://localhost:8089.

Voraussetzungen auf dem Zielsystem:

- Daten aus `manage.py generate_load_data` (Profil `klein`, `mittel` oder `gross`).
  Das Kommando läuft nur mit `DEBUG=true` oder mit `--ich-weiss-was-ich-tue` und
  nur gegen eine leere Datenbank ohne echten Bestand.
- Die Konten des Generators melden sich per Passwort an, der Sitzungsgeldlauf mit
  dem Verwaltungskonto (Administrator). Die 2FA-Pflicht muss dafür aus sein
  (`DEBUG=true` oder `TWO_FACTOR_ENFORCEMENT=false`).
- Die Ratenbegrenzung der OParl-Schnittstelle (`OPARL_API_RATE_LIMIT=0`) und die Lastgrenze
  (`LASTGRENZE_GAST_SEKUNDEN=0`, `LASTGRENZE_KONTO_SEKUNDEN=0`) müssen aus sein, sonst antworten sie mit 429.
- Über HTTPS mit eigener Zertifizierungsstelle (z. B. Caddy mit `tls internal`):
  `LOADTEST_TLS_PRUEFEN=0`.

Das Budget-Gate der Abfragen (4.1) lokal: `python scripts/check_performance_budgets.py`
(Daten des Profils `klein` vorher mit `generate_load_data` erzeugen).

### 7.4 Ergebnisse

Locust schreibt nach `loadtest/results/` (gitignored):

| Datei | Inhalt |
|---|---|
| `<name>_stats.csv` | je Endpunkt: Anfragen, Fehler, Median, p95, p99, Durchsatz |
| `<name>_szenarien.json` | je Szenario: p50, p95, p99 aus allen Einzelwerten; Antworten bedingter Anfragen (304) |
| `<name>_failures.csv` | Fehler mit Ursache |
| `<name>_stats_history.csv` | Verlauf über die Laufzeit |
| `<name>.html` | Bericht von Locust mit Diagrammen |
| `<name>_ressourcen.csv` | CPU und Speicher je Komponente (nur mit `ressourcen.py`, in der CI) |

`auswerten.py bericht` fasst das als Markdown zusammen: Kennzahlen gesamt (Durchsatz,
Fehlerquote, p95), p95 je Szenario und Endpunkt, ETag-Trefferquote, Ressourcen und
das Ergebnis der Budgetprüfung. Mit `--budgets` und dem Profil aus `budgets.json`
endet es mit Status 1, wenn ein Budget verletzt ist.

### 7.5 Lauf „Großstadt“ auf eigener Hardware

Der Workflow mit Profil `gross` ist reproduzierbar, teilt sich aber einen Läufer
mit vier Kernen zwischen Anwendung, Datenbank, Suche und Lastgeber. Für einen
Nachweis auf Zielhardware:

1. Zielsystem wie in `DEPLOYMENT.md` aufsetzen (Docker Compose, PostgreSQL, Redis),
   Ressourcen laut Größenklasse „groß“ (Abschnitt 6).
2. Im Anwendungs-Container: `python manage.py generate_load_data --profile gross --ich-weiss-was-ich-tue`
   (leere Datenbank, kein Produktionsbestand; der Lauf dauert einige Minuten).
3. Lastgeber auf einem anderen Rechner im selben Netz, Laufparameter aus `budgets.json`
   (`python loadtest/auswerten.py parameter --profil gross`: 400 Nutzer, Anlauf 2/s).
   Den Anlauf nicht erhöhen: Anmeldewellen sind der teuerste Vorgang und leeren den Pool
   (Abschnitt 5.5); der Lauf mäße sonst vor allem die Anmeldung.
   `LOADTEST_PROFILE=gross locust -f loadtest/locustfile.py --headless --host https://<host> -u 400 -r 2 -t 15m --csv loadtest/results/gross --html loadtest/results/gross.html`
4. Während des Laufs `docker stats` und `pg_stat_activity` mitschreiben (Verbindungsbudget, siehe `DEPLOYMENT.md`).
5. `python loadtest/auswerten.py bericht --profil gross --ergebnisse loadtest/results/gross --umgebung "<Hardware>"`
   und das Ergebnis in Abschnitt 5 eintragen.
