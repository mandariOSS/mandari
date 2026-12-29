# Abrufregeln: Wie mandari Ratsinformationssysteme abruft

Diese Seite beschreibt, wann und wie mandari Ratsinformationssysteme (RIS) abruft: mit welcher Kennung, in
welchem Takt, welche Inhalte und wie Sie den Abruf drosseln, ausschließen oder uns erreichen. Sie richtet sich an
Betreiber von Ratsinformationssystemen und an alle, die mandari selbst betreiben. Eine Kurzfassung für
IT-Verantwortliche der Kommunen steht unter <https://mandari.de/ingestor/>.

Jede Aussage auf dieser Seite stammt aus dem Code oder der Konfiguration; die Fundstelle steht jeweils dabei. Die
Seite beschreibt den Code der Version, in der sie liegt; Änderungen an den Regeln nennt das Änderungsprotokoll
([`CHANGELOG.md`](../CHANGELOG.md)).

## Auf einen Blick

| Punkt | Regel |
|---|---|
| Kennung | `mandari-ingestor/<Version> (+https://mandari.de/ingestor/; support@mandari.de)` |
| robots.txt | RFC 9309; für uns gilt die Gruppe `mandari-ingestor`, ohne sie `*`; je Hostname 24 Stunden zwischengespeichert |
| Takt | bei Ratsinformationssystemen höchstens eine Anfrage je Sekunde und Server, über alle Abrufe von mandari zusammen; je Quelle nur langsamer |
| Gleichzeitig | höchstens zwei offene Anfragen je Server und Ingestor-Prozess, auch am Ziel einer Weiterleitung |
| Weiterleitungen | höchstens fünf je Abruf, jede erst nach der robots.txt ihres Ziels und mit eigenem Zeitpunkt im Takt |
| Abgleich | je Quelle nach Bedarf: werktags 7–19 Uhr im Grundtakt der Installation (ohne Einstellung alle 10 Minuten, siehe [Rhythmus](#rhythmus)), sonst stündlich, am Wochenende alle 2 Stunden, an Sitzungstagen und am Vortag (7–22 Uhr) alle 5 Minuten; nach Läufen ohne Änderung seltener, an Sitzungstagen bis alle 10 Minuten, sonst bis alle 2 Stunden; gefragt wird nur nach Änderungen (`modified_since`) |
| Abruffenster | je Quelle auf Wunsch: Abrufe nur in einem festen Zeitfenster, etwa 23:00 bis 01:00 Uhr; außerhalb ruft der Ingestor bei dieser Quelle nichts ab (siehe [Abruffenster](#abruffenster)) |
| Vollabgleich | geplant je Quelle einmal je Nacht in ihrem Zeitfenster, je Quelle auch seltener; für Server, deren vollständige Listen abbrechen, nur in Zeitscheiben (`modified_since`/`modified_until`); im Admin von Hand angefordert sofort, auch tagsüber, außer eine Quelle mit OParl-Schnittstelle hat ein eigenes Zeitfenster, Zeitscheiben oder einen noch nicht erreichten Mindestabstand (`full_sync_every_days`) (siehe [Vollabgleich](#vollabgleich)) |
| Langsame Listen | eine optionale Liste, die in eine Zeitüberschreitung läuft, ruht 1 Stunde, danach jeweils doppelt so lange, höchstens 24 Stunden |
| Neue Quellen | inaktiv angelegt; regelmäßig abgefragt wird eine Quelle erst, wenn sie aktiv ist. Ausnahme: die eigene Schnittstelle eines Session-Mandanten. Neu entdeckte Kommunen bleiben ungelistet, bis wir sie listen (siehe [Neue Quellen und Kommunen](#neue-quellen-und-kommunen)) |
| Dokumente | geladen, wenn sie fehlen oder die Quelle sie geändert hat; dazu Stichproben per `HEAD` |
| Abruf-Adresse | derzeit `144.76.153.200`, nur IPv4 (die von uns betriebene Instanz mandari.de); sie kann sich ändern, erkennen Sie uns am User-Agent |
| Andere Dienste | Live-Übertragung und Geodienste mit derselben Kennung und eigenem Takt je Server, Kartenkacheln bis zu 20 Anfragen je Sekunde (siehe [Andere Abrufe](#andere-abrufe)) |
| Kontakt | support@mandari.de |

## Drosseln, ausschließen, Kontakt

- **Ausschließen:** per robots.txt, ganz oder nur für Dokumente (Beispiele im Abschnitt [robots.txt](#robotstxt)).
  Änderungen wirken spätestens nach 24 Stunden.
- **Langsamer oder zu anderen Zeiten:** Schreiben Sie uns. Wir können für Ihre Quelle den Abstand je Anfrage
  erhöhen (`request_interval`, bis 30 Sekunden), seltener abgleichen (`sync_schedule`), alle Abrufe des Ingestors in
  ein Zeitfenster legen (`sync_window`), den Vollabgleich in ein Zeitfenster legen (`full_sync_window`), seltener
  ausführen (`full_sync_every_days`), nur in Zeitscheiben ausführen (`full_sync_slices`) oder den Dateiabruf
  abschalten (`file_downloads`). Liegen mehrere Quellen auf Ihrem Server, setzen wir den Abstand bei allen.
- **Kontakt:** support@mandari.de. Infoseite: <https://mandari.de/ingestor/>.

## Opt-out und Entfernen von Inhalten

Kommunen und Betroffene erreichen uns über support@mandari.de oder die Infoseite <https://mandari.de/ingestor/>. So
gehen wir vor:

1. **Abruf beenden oder drosseln:** Eine Quelle schalten wir im Admin ab (`is_active`). Dann gleicht der Ingestor sie
   nicht mehr ab, und Dokument-Cache und Personenfotos fragen sie nicht an. Vorschau, Löschabgleich und der
   OCR-Worker `extract-daemon` richten sich nicht nach `is_active`, sondern nach `file_downloads` (siehe
   [Dokument-Cache und Vorschau der Anwendung](#dokument-cache-und-vorschau-der-anwendung)); für einen vollständigen
   Stopp setzen wir deshalb zusätzlich `file_downloads = false`. Langsamer wird der Abruf über `request_interval`
   (OParl-Quellen) bzw. `scraper.rate_limit_seconds` (Scraper-Quellen), seltener über `sync_schedule`, auf feste
   Zeiten begrenzt über `sync_window` (siehe [Einstellungen je Quelle](#einstellungen-je-quelle)). Der Ingestor liest
   die Einstellungen zu Beginn jedes Laufs der Quelle, die Anwendung bei jedem Abruf. Eine Sperre in der robots.txt
   wirkt auch ohne uns, spätestens nach 24 Stunden.
2. **Inhalte entfernen:** Was die Kommune in ihrem System löscht, markiert der Abgleich als gelöscht
   (`deleted = true`): bei OParl-Quellen über die Löschmarkierung der Quelle, bei Scraper-Quellen nach drei
   vollständigen Vollabgleichen ohne das Objekt (`SCRAPER_TOMBSTONE_FULL_CRAWLS`, je Adapter nur bestimmte
   Objektarten, siehe [`SCRAPER_SOURCES.md`](SCRAPER_SOURCES.md)), Dokumente über den [Löschabgleich](#löschabgleich).
   Markierte Objekte verschwinden aus Bürgerportal und Suche; die Daten bleiben für Prüfzwecke. Endgültig löschen wir
   sie nur auf Wunsch der Kommune mit `python manage.py purge_deleted` (`--body <Kurzname>` oder `--ids <UUID …>`,
   optional `--older-than <Tage>`); ohne `--yes` zeigt der Befehl nur, was er löschen würde. Objekte, auf die Daten
   anderer Module verweisen, löscht er nicht (`mandari/insight_core/management/commands/purge_deleted.py`).
3. **Abwägung:** Opt-out-Wünsche prüfen wir, statt sie ungeprüft umzusetzen, weil an amtlichen Informationen ein
   Transparenzinteresse besteht. Drosseln und ein Abruffenster bieten wir immer an. Wir antworten innerhalb von fünf
   Werktagen.

## Abruf-Adresse

Die von uns betriebene Instanz (mandari.de) ruft derzeit von der Adresse `144.76.153.200` ab, ausschließlich über
IPv4. Erkennen Sie uns bitte vor allem am User-Agent: Die Adresse kann sich ändern, etwa bei einem Serverumzug.

Wer mandari selbst betreibt, ruft von der Adresse des eigenen Servers ab. Für solche Installationen gilt die
Adresse oben nicht.

Die folgenden Abschnitte sind die technische Referenz für den Betrieb und für Selbstbetreiber.

## Wer ruft ab

Zwei Programmteile rufen bei Ratsinformationssystemen ab: der Ingestor (eigener Container) und die
Django-Anwendung.

| Programmteil | Was | Wann |
|---|---|---|
| Ingestor: Abgleich | OParl-Schnittstelle: System, Kommunen und je Kommune bis zu neun Listen (Gremien, Personen, Mitgliedschaften, Sitzungen, Vorlagen, Orte, Tagesordnungspunkte, Dateien, Beratungen) | im Takt der Quelle (5 Minuten bis 2 Stunden, siehe [Rhythmus](#rhythmus)), geplanter Vollabgleich nachts ([Vollabgleich](#vollabgleich)) |
| Ingestor: Scraper | HTML-Seiten von RIS ohne OParl-Schnittstelle ([`SCRAPER_SOURCES.md`](SCRAPER_SOURCES.md)) | mit dem Abgleich |
| Ingestor: Texterkennung | Dateien (meist PDF), deren Text noch fehlt | mit dem Abgleich je Kommune bzw. im OCR-Worker `extract-daemon` |
| Anwendung: Dokument-Cache | Dateien, die noch nicht in der Ablage liegen | stündlich um :40 |
| Anwendung: Vorschau | ein Dokument, das jemand öffnet und das noch nicht in der Ablage liegt | auf Anforderung |
| Anwendung: Löschabgleich | geänderte Dokumente, Stichproben per `HEAD`, gesperrte Dokumente | stündlich um :15 |
| Anwendung: Personenfotos | Fotos von Ratsmitgliedern, nur für Kommunen mit hinterlegtem Fotomuster | kein Zeitplan mehr (Issue #1560), nur von Hand |

Zeitpläne der Anwendung: `mandari/apps/common/schedules.py` (`cache_files --limit 400`, `loeschabgleich`), Zeiten in `TIME_ZONE` (`Europe/Berlin`). Mit `TEXT_EXTRACTION_RUNNER=worker` lädt statt des
Ingestors die Anwendung die Dateien für die Texterkennung, über denselben Weg wie der Dokument-Cache
(`mandari/hub/ris/abruf.py`).

Alle Abrufe der Tabelle nutzen dieselbe Kennung (abweichend nur je Quelle, siehe [Kennung](#kennung)), dieselbe
Auswertung der robots.txt und denselben Takt je Server.

### HTTPS zuerst

Nennt eine Quelle eine `http://`-Adresse, geht die Anfrage zuerst an dieselbe Adresse über HTTPS
(`shared/mandari_oparl/https_zuerst.py`, gilt für Ingestor und Anwendung):

- Antwortet der Server über HTTPS, bleibt es bis zum Neustart des Prozesses dabei. Scheitert später eine Anfrage, ist
  das ein Abruffehler; auf HTTP fällt der Abruf nicht zurück.
- Nimmt der Server keine HTTPS-Verbindung an, ist sein Zertifikat ungültig oder liefert er dort nicht denselben Inhalt,
  geht der Abruf über HTTP. Nach 24 Stunden versucht der nächste Abruf wieder HTTPS. Nur bei diesem ersten Kontakt
  können zwei Anfragen direkt aufeinander folgen.
- Eine `https://`-Adresse wird nie zu `http://`.

HTTP bleibt nur für Quellen, die nichts anderes anbieten: Es geht um öffentliche Daten, ohne Anmeldung und ohne
personenbezogene Angaben der Nutzer:innen. Die Quellenliste im Admin zeigt solche Quellen in der Spalte „Verbindung“
als „nur HTTP“. Adressen mit eigenem Port, IP-Adressen und Namen ohne Punkt (Dienste im internen Netz) bleiben, wie sie
sind.

### Werkzeuge

Von Hand kommen zwei Werkzeuge hinzu, ebenfalls nach der robots.txt und im selben Takt je Server:

- **Quelle anlegen** (`manage.py add_oparl_source`): fragt nach Prüfung der robots.txt System und Kommunenliste ab
  (höchstens 20 Seiten, `MAX_BODY_PAGES`), mit der Kennung der Anwendung. Ist die Quelle schon angelegt, gelten ihr
  Abstand (`request_interval`) und ihre Ausnahme von der robots.txt (`robots_override`), auch für den Abruf der
  robots.txt selbst. Hat eine registrierte Quelle auf demselben Server einen größeren Abstand, gilt dieser
  (`mandari/insight_core/management/commands/add_oparl_source.py`, `_config_for`). Kann der Server HTTPS, legt das
  Werkzeug die Quelle mit der `https://`-Adresse an, auch wenn `http://` angegeben war. Eine neue Quelle legt das
  Werkzeug inaktiv an, neue Kommunen nicht gelistet (siehe [Neue Quellen und Kommunen](#neue-quellen-und-kommunen)).
- **Sondierung** (`python -m src.main probe-ris`): erkennt vor dem Anbinden einer Kommune ihr System mit höchstens
  fünf Anfragen je Kommune (`ingestor/src/probe/ris_probe.py`, `MAX_REQUESTS`): robots.txt, Startseite, bei HTTP 403
  eine Vergleichsanfrage (siehe [Kennung](#kennung)), danach mögliche OParl-Adressen. Weiterleitungen und die
  robots.txt eines weiteren Servers zählen gegen die fünf. Gesperrte Pfade fragt sie nicht an; ist die robots.txt
  nicht erreichbar, endet die Prüfung nach dieser einen Anfrage. Abstand je Server wie im Abgleich
  (`INGESTOR_REQUEST_INTERVAL`); hat eine registrierte Quelle auf dem Server einen größeren Abstand, gilt dieser.
  Zwischen zwei Kommunen liegen zusätzlich 2 Sekunden Pause (`ingestor/src/main.py`, `probe_ris`).
- **Datenabgleich** (Issue #1525, `ingestor/src/sync/datenabgleich.py`): höchstens einmal täglich je Quelle nach
  einem erfolgreichen Abgleich, von Hand mit `python -m src.main datenabgleich`. Je Kommune die erste Seite von
  Vorlagen, Sitzungen, Beratungen, TOPs und Dateien (höchstens fünf Anfragen, ohne Wiederholung), um
  `pagination.totalElements` mit dem Bestand zu vergleichen. Kennung, Takt je Server, robots.txt und Abruffenster
  wie im Abgleich; Listen aus `skip_lists` und vermerkte fehlende Listen fragt er nicht an, Quellen in der Schonung
  und Scraper-Quellen gar nicht. Abschalten im Daemon: `INGESTOR_DATENABGLEICH=false`.

Der lokale Spiegel `manage.py sync_session_insight` (`mandari/insight_sync/session_mirror.py`) ruft dagegen ohne
robots.txt und ohne Takt je Server ab, mit der Kennung `mandari-session-mirror/1.0`. Er gleicht deshalb nur
Session-Quellen ab, also die eigene Schnittstelle eines Session-Mandanten (`sync_config["session_tenant"]`); andere
Quellen lehnt er auch mit `--source-url` ab und verweist auf `python -m src.main sync --source`.

### Neue Quellen und Kommunen

Eine neue Quelle fragt der Ingestor regelmäßig erst ab, wenn sie aktiv ist (Issue
[#555](https://github.com/mandariOSS/mandari/issues/555)). Eine neue Quelle ist inaktiv (`is_active = false`), und es
gibt dafür einen Weg und eine Liste:

- **Registrieren:** das Werkzeug „Quelle anlegen“ (`add_oparl_source`, Ausgabe „Quelle inaktiv angelegt …“). Hängt
  eine Kommune aus der Antwort des Servers schon an einer anderen Quelle, bricht es ab, ohne etwas zu schreiben: Eine
  andere Schreibweise der Adresse wird so nicht zur zweiten Quelle ohne die Einstellungen der ersten. Zieht eine Quelle
  um, wird ihre Adresse an der vorhandenen Quelle geändert. Für Quellen, die das Werkzeug nicht abfragen kann, etwa
  Scraper-Quellen, gibt es das Formular „Quelle hinzufügen“ im Admin. Dort ist „Aktiv“ nicht vorbelegt; wer den Haken
  setzt, entscheidet sich bewusst dafür (`OParlSourceAdmin`, `mandari/insight_core/admin.py`). Das Modell behält den
  Standardwert `True`: Wer eine Quelle per Shell anlegt, setzt `is_active` selbst.
- **Bekannte Quellen:** `manage.py import_oparl_sources` legt die einzige Liste bekannter Quellen an, inaktiv und ohne
  Abruf (`mandari/insight_core/management/commands/import_oparl_sources.py`).
- **Der Ingestor legt keine Quellen an:** `sync --source` und `sync --body` lehnen eine Adresse ab, die keine
  registrierte Quelle ist, ohne Abruf (`ingestor/src/main.py`, `print_unknown_source`). Die Meldung nennt die registrierte
  Adresse, wenn die Quelle erkennbar dieselbe ist, und sonst die Quellen desselben Servers; bei einer inaktiven Quelle
  schlägt sie keinen Abgleich vor. Auch die Adresse einer einzelnen Kommune wird abgelehnt; dafür gibt es
  `sync --source <Adresse der Quelle> --filter <Kommune>`, das die Einstellungen der Quelle beachtet.
- **Angelegte Quellen behalten ihren Status:** Keines der Werkzeuge ändert `is_active` einer vorhandenen Quelle; eine
  abgeschaltete bleibt abgeschaltet (`import_oparl_sources --update` ändert nur den Namen). `add_oparl_source`
  übernimmt dann nur Name, Kontakt, Website, OParl-Version und Rohdaten aus dem System-Objekt („Status
  unverändert: …“). Anders beim Session-Mandanten: Seine Quelle schaltet mandari beim Veröffentlichen wieder ein.
- **Regelmäßig** gleichen der Daemon und `sync --all` nur aktive Quellen ab (`get_all_sources`); aktiviert wird im
  Admin. Von Hand im Container `ingestor` laufen Abgleiche registrierter Quellen auch dann, wenn sie inaktiv sind:
  `sync --source` und `sync --body`. Die Sync-Aktionen im Admin gleichen eine inaktive Quelle nicht ab; sie nennen
  den Befehl für einen Probelauf (siehe [Rhythmus](#rhythmus)).
- **Neue Kommunen sind nicht gelistet** (`is_listed = false`), ob der Abgleich sie findet (`upsert_body`, auch bei
  Scraper-Quellen) oder `add_oparl_source` sie anlegt (Ausgabe „Nicht gelistet: …“). Vorhandene Kommunen behalten ihre
  Sichtbarkeit; der Abgleich überschreibt `is_listed` nie (`ENRICHMENT_FIELDS`). Bis wir eine Kommune im Admin
  listen, erscheint sie nicht in Kommunenauswahl, Übersichten, Sitemaps und öffentlichen Listen; über ihre direkte
  Adresse bleibt sie erreichbar (`mandari/insight_core/models.py`, `OParlBody.is_listed`).
- **Dokumente ungelisteter Kommunen** legt der Ingestor nicht ab (`body_stores_files`). Für die Texterkennung lädt er
  ihre Dateien wie bei jeder Kommune, nach robots.txt und `file_downloads` (`ingestor/src/extraction/extractor.py`).
  Was die Anwendung ablegt, steht in [`FILE_CACHE.md`](FILE_CACHE.md).
- **Ausnahme:** die eigene OParl-Schnittstelle eines Session-Mandanten (`sync_config["session_tenant"]`). Der
  Mandant hat die Veröffentlichung im Bürgerportal selbst eingeschaltet. mandari legt seine Quelle dann aktiv an und
  schaltet eine abgeschaltete wieder ein (`register_source`, `mandari/apps/session/services/insight_service.py`);
  seine Kommune ist gleich gelistet (`lists_new_bodies`, [`SESSION_OPARL_API.md`](SESSION_OPARL_API.md)).
- **Kommunenliste beim Anlegen:** `add_oparl_source` liest höchstens 20 Seiten (`MAX_BODY_PAGES`). Das Werkzeug
  meldet „Kommunenliste unvollständig ab Seite …“, wenn eine Folgeseite nicht lesbar ist, und „Kommunenliste nach
  20 Seiten nicht weiter gelesen“, wenn danach noch eine folgt. War nur eine Folgeseite nicht lesbar, legt später
  der Abgleich die fehlenden Kommunen an, ebenfalls ungelistet. Nach 20 Seiten liest auch der Abgleich nicht weiter;
  er gilt dann als unvollständig (siehe [Rhythmus](#rhythmus)).

## Kennung

| Abruf | User-Agent |
|---|---|
| Ingestor: Abgleich, Scraper, Texterkennung, Sondierung | `mandari-ingestor/<Version> (+https://mandari.de/ingestor/; support@mandari.de)` |
| Anwendung: Dokument-Cache, Vorschau, Löschabgleich, Personenfotos, Texterkennung, Quellenanlage | `mandari-ingestor (+https://mandari.de/ingestor/; support@mandari.de)` |
| Anwendung: Live-Übertragung und Geodienste ([Andere Abrufe](#andere-abrufe)) | `mandari-ingestor (+https://mandari.de/ingestor/; support@mandari.de)` |

- Die Version ist die Paketversion des Ingestors (`ingestor/pyproject.toml`, derzeit `0.1.0`;
  `ingestor/src/config.py`, `DEFAULT_USER_AGENT`). Aufbau, Infoseite und Kontaktadresse:
  `shared/mandari_oparl/crawler.py`. Die Anwendung sendet dieselbe Kennung ohne Version
  (`mandari/insight_core/services/robots.py`, `USER_AGENT`); Dokument-Cache und Personenfotos übernehmen sie von
  dort.
- Anfragen an die Schnittstelle senden `Accept: application/json`, Abrufe der robots.txt `Accept: text/plain`.
- **Vergleichsanfrage nach HTTP 403:** Antwortet ein Server dem Abgleich mit 403, stellt der Ingestor je Server und
  Lauf einer Quelle genau eine Vergleichsanfrage mit der Standardkennung der HTTP-Bibliothek, `python-httpx/<Version>`
  (`ingestor/src/client/oparl_client.py`, `NEUTRAL_USER_AGENT`, `_diagnose_forbidden`). Sie geht im Takt und mit
  einem Platz in der Grenze gleichzeitiger Anfragen an die Adresse, die 403 geliefert hat, und folgt keiner
  Weiterleitung. Nur eine erfolgreiche Antwort (2xx) gilt als Sperre unseres User-Agents. Eine Weiterleitung (3xx)
  und eine Vergleichsanfrage ohne Antwort (Netzfehler, Zeitüberschreitung) lassen das offen („Sperre unklar“), jede
  andere Antwort heißt „Zugriff verweigert, auch für neutralen Client“. Das dient nur der
  Diagnose: Weiter abgerufen wird mit unserer Kennung, die Quelle wird geschont (siehe
  [Fehler und Schonung](#fehler-und-schonung)). Dieselbe Vergleichsanfrage stellt `probe-ris` nach HTTP 403 auf die
  Startseite. Beide schaltet `OPARL_UA_PROBE_ENABLED=false` ab.
- **Abweichende Kennung je Quelle:** Für Schnittstelle und Scraper gibt es das Feld „User-Agent“ der Quelle im Admin
  (`OParlSource.user_agent`), für Dateien `User-Agent` in `sync_config["download_headers"]` (Texterkennung,
  Dokument-Cache, Vorschau, Löschabgleich, Personenfotos). Das ist für Ausnahmen gedacht, etwa wenn ein Server Wörter
  im User-Agent filtert. Die robots.txt wird dann mit dieser Kennung abgerufen und für ihr Token ausgewertet; Regeln
  für `mandari-ingestor` gelten trotzdem (siehe nächster Abschnitt).

## robots.txt

Ausgewertet nach RFC 9309 mit eigenem Parser, für Ingestor und Anwendung gemeinsam
(`shared/mandari_oparl/robots.py`):

- **Gruppen:** Für ein Token gelten alle Gruppen, deren `User-agent` ihm entspricht (ohne Unterscheidung von Groß-
  und Kleinschreibung); gibt es keine, alle `*`-Gruppen; gibt es auch die nicht, ist alles erlaubt. Eine Gruppe für
  `mandari-ingestor` gilt also anstelle von `*`, nicht zusätzlich.
- **Regeln:** Die längste passende Regel entscheidet, bei gleicher Länge `Allow`. `*` steht für beliebig viele
  Zeichen, `$` verankert das Ende. Verglichen werden Pfad und Abfrage, Groß- und Kleinschreibung zählt.
- **Token:** Geprüft wird das Token der gesendeten Kennung und immer zusätzlich `mandari-ingestor`; beide müssen den
  Abruf erlauben. Gruppen für unsere früheren Kennungen `mandari-file-cache` und `mandari` gelten zusätzlich, aber nur,
  wenn es sie gibt, und sie können nur sperren (`shared/mandari_oparl/crawler.py`, `LEGACY_TOKENS`).
- **Geltung:** für Schnittstelle, HTML-Seiten und Dateien, auch für das Ziel jeder Weiterleitung (siehe
  [Weiterleitungen](#weiterleitungen)). Viele Systeme sperren nur Dokumente, etwa mit `Disallow: /*.pdf$`; dann rufen
  wir die Schnittstelle ab, die Dateien nicht. `/robots.txt` selbst ist immer erlaubt.
- **Abruf:** mit der Kennung des jeweiligen Abrufs und `Accept: text/plain`, im [Takt je Server](#takt-je-server).
  Weiterleitungen folgen wir bis zu fünfmal, jede mit eigenem Zeitpunkt im Takt. Ausgewertet werden höchstens
  500 KiB (`MAX_BYTES`). Zeitgrenze je Verbindungsaufbau und Lesevorgang im Ingestor 15 Sekunden
  (`ingestor/src/client/robots.py`, `ROBOTS_TIMEOUT`), in der Anwendung 5 Sekunden für den Verbindungsaufbau und
  10 Sekunden zum Lesen.
- **Zwischenspeicher:** 24 Stunden (`CACHE_SECONDS`) je Hostname und Kennung (`host_key`): Schema, Port und
  Schreibweise ergeben keinen eigenen Eintrag. `https://RIS.example.de:443/`, `http://ris.example.de/` und
  `https://ris.example.de:8443/` teilen sich eine robots.txt, so wie sie sich den [Takt](#takt-je-server) teilen.
  Geladen wird sie mit Schema und Port der ersten Anfrage, die sie braucht. RFC 9309 sieht eine robots.txt je Schema,
  Host und Port vor; bei Ratsinformationssystemen ist ein Hostname ein Server, deshalb fragen wir sie nur einmal an.
  Im Ingestor gilt der Zwischenspeicher je Prozess (`ingestor/src/client/robots.py`), in der Anwendung im
  gemeinsamen Cache aller Prozesse (`mandari/insight_core/services/robots.py`). Änderungen an Ihrer robots.txt wirken
  also spätestens nach 24 Stunden.
- **Nicht vorhanden:** 4xx (auch 401, 403, 406) gilt als „keine robots.txt“, also alles erlaubt.
- **Nicht erreichbar:** 5xx, 408, 429, ein Netzfehler oder mehr als fünf Weiterleitungen. Gab es vorher eine gültige
  Fassung, gilt sie weiter, bis ein Abruf wieder gelingt. Gab es keine, fragen wir nicht an, sondern stellen den Abruf
  zurück. Die robots.txt rufen wir frühestens nach 15 Minuten erneut ab (`RETRY_UNREACHABLE_SECONDS`). Der Abgleich
  wertet das als Störung, nicht als Sperre (Schonung mindestens 30 Minuten).
- **Gesperrt:** Wir stellen die Anfrage nicht. Lässt die robots.txt einer Quelle an einem Server keine einzige
  Anfrage zu, versucht der Abgleich es frühestens nach 24 Stunden wieder.
- **Nicht ausgewertet:** `Crawl-delay` und `Sitemap`. Für einen langsameren Takt schreiben Sie uns; wir setzen dann
  `request_interval` für Ihre Quellen.
- **Ausnahmen** gibt es nur mit Freigabe der Stelle und Vermerk in `sync_config["robots_override"]`
  (mindestens zehn Zeichen, Bereich `api`, `files` oder `all`, ohne Angabe `all`; `MIN_NOTE_LENGTH`,
  `OVERRIDE_SCOPES`, `robots_override`). Ohne gültigen Vermerk gilt die robots.txt.

Beispiele für Betreiber:

```text
# mandari ganz ausschließen
User-agent: mandari-ingestor
Disallow: /

# Schnittstelle erlauben, Dokumente sperren
User-agent: mandari-ingestor
Disallow: /*.pdf$
```

Gibt es eine Gruppe für `mandari-ingestor`, gelten die Regeln unter `User-agent: *` für uns nicht mehr. Wiederholen
Sie in unserer Gruppe, was auch für uns gelten soll.

## Takt je Server

Vor jeder Anfrage reserviert ein Abruf einen Zeitpunkt für den Server, auch vor jeder Weiterleitung und vor dem
Abruf einer robots.txt. Server heißt hier: der Hostname, ohne Port und ohne Unterschied in der Schreibweise
(`shared/mandari_oparl/pacing.py`, `host_of`); `https://RIS.example.de:443/` und `http://ris.example.de/` teilen
sich einen Takt. Der Zeitstempel liegt in Redis und gilt damit über alle Quellen, Abrufplätze und Prozesse hinweg,
für Ingestor, Anwendung und beide Werkzeuge gemeinsam (`RESERVE_SCRIPT`, mit der Uhr des Redis-Servers). Liegen
mehrere Kommunen auf demselben Server, teilen sie sich diesen Takt. Jede Reservierung schiebt den nächsten freien
Zeitpunkt um den Abstand des Abrufs weiter, der sie vornimmt; ein langsamerer Abstand einer Quelle gilt also für ihre
eigenen Abrufe (siehe „Je Quelle nur langsamer“).

| Abruf | Abstand je Server | Gleichzeitig | Fundstelle |
|---|---|---|---|
| Ingestor: Schnittstelle, Texterkennung | 1 s; je Quelle 1 bis 30 s | höchstens 2 offene Anfragen je Server und Prozess | `pacing.py` `DEFAULT_INTERVAL`; `ingestor/src/config.py` `request_interval`, `host_max_concurrent` |
| Ingestor: Scraper (RIS ohne OParl) | 2 s, nie unter 1 s | je Quelle streng nacheinander; zusammen mit Abgleich und Texterkennung höchstens 2 offene Anfragen je Server und Prozess | `ingestor/src/scrapers/base.py` `rate_limit_seconds`, `ingestor/src/scrapers/politeness.py` |
| Anwendung: Dokument-Cache, Löschabgleich, Personenfotos, Texterkennung, robots.txt | 1 s; je Quelle 1 bis 30 s | je Lauf nacheinander | `mandari/mandari/settings.py` `RIS_REQUEST_INTERVAL` |
| Anwendung: Vorschau | 1 s; je Quelle 1 bis 30 s | höchstens 4 Abrufe je Prozess (`FILE_PROXY_MAX_CONCURRENT`), 20 je Besucher-Adresse und Minute | `mandari/insight_core/throttle.py` |
| Löschabgleich zusätzlich | mindestens 2 s zwischen zwei Prüfungen je Server innerhalb eines Laufs; die `GET`-Nachprüfung nach einer `HEAD`-Stichprobe nur im gemeinsamen Takt | nacheinander | `loeschabgleich --interval` |
| Werkzeug `add_oparl_source` | 1 s; bei einer schon angelegten Quelle deren Abstand; ein größerer Abstand einer registrierten Quelle auf dem Server gilt | nacheinander | `add_oparl_source.py` (`RIS_REQUEST_INTERVAL`) |
| Werkzeug `probe-ris` | 1 s; ein größerer Abstand einer registrierten Quelle auf dem Server gilt; zwischen zwei Kommunen 2 s Pause | nacheinander | `ris_probe.py`, `ingestor/src/main.py` (`INGESTOR_REQUEST_INTERVAL`) |

- **Je Quelle nur langsamer:** `sync_config["request_interval"]` von 1 bis 30 Sekunden. Werte unter einer Sekunde,
  auch `0`, gelten als eine Sekunde, mit Warnung im Protokoll (`MIN_REQUEST_INTERVAL`, `at_least_minimum`). Werte
  über 30 Sekunden, negative Werte oder keine Zahl gelten als nicht gesetzt (`MAX_REQUEST_INTERVAL`,
  `request_interval`). Für Scraper gilt `scraper.rate_limit_seconds` mit derselben Untergrenze. Der Wert gilt für
  die Abrufe dieser Quelle. Andere Quellen auf demselben Server halten ihren eigenen Abstand; nur die Werkzeuge
  `add_oparl_source` und `probe-ris` übernehmen den größten. Für einen langsameren Takt des ganzen Servers setzen wir
  den Wert bei allen Quellen dort.
- **Drossel aus:** `0` in `INGESTOR_REQUEST_INTERVAL` bzw. `RIS_REQUEST_INTERVAL` schaltet die Drossel des jeweiligen
  Prozesses ab; ein `request_interval` der Quelle gilt weiter. Das ist nur für Tests und Notfälle gedacht.
- **Gleichzeitig im Ingestor:** Die Grenze von zwei offenen Anfragen je Server und Prozess
  (`INGESTOR_HOST_MAX_CONCURRENT`, `ingestor/src/client/host_pacing.py`) gilt für Abgleich, Vergleichsanfrage,
  Texterkennung und Scraper zusammen. Folgt ein Abruf einer Weiterleitung auf einen anderen Server, zieht sein Platz
  vorher dorthin mit (`HostSlot.move_to`), auch für den Abruf der robots.txt des Ziels; am Ziel gelten also Takt und
  Grenze. Nur der Abruf der robots.txt vor der ersten Anfrage an einen Server zählt allein im Takt (je Server und
  Kennung höchstens einmal in 24 Stunden, nach einer Störung alle 15 Minuten).
- **Ohne Redis** drosselt jeder Prozess für sich und versucht es nach 60 Sekunden wieder mit Redis
  (`REDIS_RETRY_SECONDS` in `ingestor/src/client/host_pacing.py` und `mandari/insight_core/services/host_pacing.py`).
  Mehrere Prozesse können dann zusammen schneller abrufen als eine Anfrage je Sekunde.
- **Wartezeit der Vorschau:** Eine Frist von höchstens 5 Sekunden für die ganze Anfrage
  (`FILE_PROXY_PACE_MAX_WAIT_SECONDS`): auf einen der vier Abrufplätze des Prozesses (davon höchstens 2 Sekunden,
  `_SLOT_MAX_WAIT_SECONDS`), auf robots.txt und freie Zeitpunkte, alle Weiterleitungen eingeschlossen. Jeder Schritt
  wartet nur die Restzeit. Ist kein Platz oder kein Zeitpunkt frei, bittet sie mit HTTP 503 und `Retry-After: 30` um
  einen neuen Versuch, statt den Takt zu überziehen (`mandari/insight_core/views/files.py`).
- **Zeitgrenzen** gelten je Verbindungsaufbau und je Lesevorgang (Warten auf das nächste Datenpaket), nicht für die
  ganze Anfrage: 60 Sekunden an der Schnittstelle (`OPARL_REQUEST_TIMEOUT`; nach einer Zeitüberschreitung im nächsten
  Versuch 120, dann 180 Sekunden, `_extend_timeout`: SD.NET RIM braucht für manche Seiten länger als eine Minute, und
  ein abgebrochener Versuch kostet den Server dieselbe Arbeit), 30 Sekunden bei den Scrapern,
  120 Sekunden bei Dateien der Texterkennung im Ingestor (`TEXT_EXTRACTION_TIMEOUT`); in der Anwendung im
  Dokument-Cache und im Löschabgleich 10 Sekunden für den Verbindungsaufbau und 30 Sekunden zum Lesen
  (`mandari/hub/ris/abruf.py`, `http_timeout`), bei Personenfotos 15 Sekunden, in der Vorschau 5 Sekunden für den
  Verbindungsaufbau und 15 Sekunden zum Lesen (`FILE_PROXY_TIMEOUT_SECONDS`). Eine Gesamtgrenze hat nur die Vorschau:
  60 Sekunden (`FILE_PROXY_TOTAL_SECONDS`).

## Weiterleitungen

Weiterleitungen folgen Ingestor, Anwendung und beide Werkzeuge selbst, höchstens fünfmal je Abruf
(`ingestor/src/client/redirects.py` und `mandari/insight_core/services/redirects.py`, `MAX_REDIRECTS`). Vor jeder
Weiterleitung:

1. In der Anwendung, außer beim Anlegen einer Quelle: Ist das Ziel eine öffentliche Adresse? Sonst endet der Abruf
   ohne weitere Anfrage (`safe_fetch.check_url`).
2. robots.txt des Ziel-Servers, mit derselben Kennung und Ausnahme der Quelle wie die erste Anfrage. Ist sie noch
   nicht bekannt, laden wir sie im Takt.
3. Ein eigener Zeitpunkt im Takt des Ziel-Servers.

Im Ingestor zieht der Platz des Abrufs in der Grenze gleichzeitiger Anfragen vorher zum Ziel-Server um (Abgleich,
Texterkennung, Scraper): Am Ziel gelten Takt und Grenze wie am Ausgangsserver.

Sperrt die robots.txt das Ziel, folgen wir nicht. Ist sie nicht erreichbar, stellen wir den Abruf zurück. Mehr als
fünf Weiterleitungen beenden den Abruf mit einem Fehler. Die robots.txt selbst folgt ihren Weiterleitungen ebenfalls
nur im Takt, ohne Prüfung, weil sie immer erlaubt ist.

| Abruf | Ziel gesperrt | robots.txt des Ziels nicht erreichbar |
|---|---|---|
| Ingestor: Abgleich | Befund „robots.txt sperrt“ für den Ziel-Server | Störung wie eine 5xx-Serie |
| Ingestor: Texterkennung | Datei übersprungen | Datei bleibt offen, Kommune 15 Minuten zurückgestellt |
| Ingestor: Scraper | wie eine gesperrte Seite (Schonung 24 Stunden) | Störung (Schonung 30 Minuten) |
| Anwendung: Dokument-Cache | verweigert, erst nach Freigabe erneut | Wiederholung nach dem Plan unten |
| Anwendung: Vorschau | Hinweis mit Link auf das Original | Hinweis mit Link, HTTP 503 mit `Retry-After: 900` |
| Anwendung: Löschabgleich | keine Aussage über das Dokument | ebenso |
| Anwendung: Personenfotos | Fehler vermerkt | nichts vermerkt, nächster Lauf |
| Werkzeuge | nicht gefolgt, Hinweis im Ergebnis | ebenso |

Bei `probe-ris` zählt jede Weiterleitung, auch die robots.txt eines neuen Ziel-Servers, gegen die fünf Anfragen je
Kommune.

## Abgleich und Änderungsfenster

### Rhythmus

Jede Quelle hat ihren eigenen Takt; einen gemeinsamen Durchlauf über alle Quellen gibt es im Daemon des Ingestors
nicht mehr (`ingestor/src/scheduler/__init__.py`, `ingestor/src/scheduler/takt.py`, Issue
[#1026](https://github.com/mandariOSS/mandari/issues/1026)). Die Uhrzeiten gelten in Ortszeit `Europe/Berlin`. Die
Anwendung gleicht seit Issue [#554](https://github.com/mandariOSS/mandari/issues/554) selbst nicht mehr ab; ihr
Kommando `manage.py sync_daemon` und der Abgleich im Worker sind entfallen.

| Wann | Abstand zwischen zwei Läufen einer Quelle | Schlüssel in `sync_config["sync_schedule"]` |
|---|---|---|
| Sitzungstag und Vortag, 07:00–22:00 Uhr | 5 Minuten, ohne Änderung höchstens 10 | `meeting_minutes`, `meeting_hours`, `meeting_days_before`, `meeting_idle_max_minutes` |
| werktags (Montag bis Freitag) 07:00–19:00 Uhr | Grundtakt (`daemon --interval`), ohne Einstellung 10 Minuten | `workday_minutes`, `workday_hours` |
| werktags außerhalb dieser Zeit | 60 Minuten | `off_hours_minutes` |
| Samstag und Sonntag | 120 Minuten | `weekend_minutes` |

- **Grundtakt:** `--interval` setzt den Takt werktags in der Arbeitszeit. Ohne Angabe gilt 10 Minuten
  (`ingestor/src/main.py`, `daemon --interval`), ebenso in `docker-compose.yml`, solange `INGESTOR_INTERVAL` fehlt.
  Die Vorlagen setzen ihn selbst: `.env.example` und `install.sh` auf 15 Minuten, das Helm-Chart
  (`ingestor.syncInterval`) in `values.yaml` und `values-production.yaml` auf 15, in `values-minimal.yaml` auf
  60 Minuten. Die Beispiele auf dieser Seite rechnen mit 10 Minuten. Die übrigen Werte sind fest
  (`WORKDAY_MINUTES`, `OFF_HOURS_MINUTES`, `WEEKEND_MINUTES`, `MEETING_MINUTES`) und je Quelle einstellbar.
  Feiertage behandelt der Takt wie Werktage.
- **Sitzungstage:** Tage, an denen laut eigenem Bestand eine Sitzung einer Kommune der Quelle beginnt
  (`oparl_meetings`, ohne abgesagte und ohne von der Quelle gelöschte; `get_meeting_starts`), und der Tag davor; der
  Tag zählt in Ortszeit (`SyncSchedule.meeting_days`). Diese Regel geht den übrigen vor, auch am Wochenende. Die
  Sitzungstage liest der Daemon am Ende jedes Laufs der Quelle neu.
- **Ruhe:** Nach je drei Läufen in Folge ohne Änderung verdoppelt sich der Abstand, höchstens bis 120 Minuten
  (`idle_runs`, `idle_max_minutes`; `IDLE_RUNS`, `IDLE_MAX_MINUTES`). Beim Grundtakt von 10 Minuten also in der
  Arbeitszeit 10 Minuten, nach drei Läufen ohne Änderung 20, nach sechs 40, nach neun 80, ab zwölf 120. Ein längerer Grundtakt bleibt, wie er ist.
  An Sitzungstagen und am Vortag gilt in der Sitzungszeit eine eigene Grenze von 10 Minuten
  (`meeting_idle_max_minutes`, `MEETING_IDLE_MAX_MINUTES`): 5 Minuten, nach drei Läufen ohne Änderung 10. Der kurze
  Takt hält so den ganzen Tag, auch bei einer Sitzung am Abend nach einem ruhigen Tag.
  Ein Lauf mit Änderung (mindestens ein neues oder geändertes Objekt) setzt den Abstand auf den Grundtakt der Stunde
  zurück, ebenso der Wechsel in einen anderen Grundtakt, etwa um 07:00 Uhr. Vollabgleiche und gescheiterte Läufe
  zählen nicht (`SyncState.after_run`).
- **Nächster Lauf:** einen Abstand nach dem Ende des letzten Laufs. Wechselt vorher der Grundtakt zu einem kürzeren
  als diesem Abstand, ist der Lauf zu dessen Beginn fällig: etwa um 07:00 Uhr statt um 07:30 Uhr, am Montag um
  00:00 Uhr nach dem Wochenende (`SyncSchedule.next_due`). Der Zeitpunkt steht in
  `sync_config["sync_state"]["next_due"]` und gilt auch nach einem Neustart des Ingestors; eine Quelle ohne diesen
  Zeitpunkt ist sofort fällig.
- **Schonung geht vor:** Eine Quelle in Schonung startet nicht, auch nicht auf einen Auslöser hin (siehe
  [Fehler und Schonung](#fehler-und-schonung)). Danach gilt der spätere von Schonungsende und nächstem Lauf.
- **Abruffenster:** Eine Quelle mit `sync_window` startet nur in ihrem Fenster; liegt der nächste Lauf außerhalb,
  ist er zu Beginn des nächsten Fensters fällig (siehe [Abruffenster](#abruffenster)).
- **Ohne Änderung** sind das je Quelle am Wochenende 12 Läufe am Tag, werktags von 19 bis 7 Uhr 7 Läufe (19, 20,
  21, 23, 1, 3 und 5 Uhr) und in der Arbeitszeit 14 Läufe (Grundtakt 10 Minuten), in einer Woche 131
  (`ingestor/tests/test_takt.py`).
- **Gleichzeitig:** Eine Schleife prüft alle 30 Sekunden (`TICK_SECONDS`), sofort nach einem Auslöser und nach dem
  Ende jedes Laufs, welche Quellen fällig sind. Höchstens 4 Quellen laufen zugleich (`INGESTOR_SYNC_POOL_SIZE`,
  `daemon --pool`), je Quelle höchstens ein Lauf. Vollabgleiche belegen höchstens alle Plätze bis auf einen (bei 4
  also 3), damit Änderungsabgleiche anderer Quellen nie auf einen Vollabgleich warten. Einen freien Platz für einen
  Vollabgleich bekommt die Quelle, deren letzter begonnener Vollabgleich am längsten zurückliegt (siehe
  [Vollabgleich](#vollabgleich)). Je Quelle laufen 2 Kommunen und je Kommune 2 Listen gleichzeitig
  (`SYNC_BODY_CONCURRENCY`, `SYNC_ENTITY_CONCURRENCY`). Der Takt je Server gilt unabhängig davon; Quellen auf
  demselben Server teilen ihn. Je Datenbank arbeitet genau ein Daemon (PostgreSQL-Sperre,
  `ingestor/src/scheduler/singleton.py`).
- Je Lauf und Quelle fragt der Ingestor die eingetragene Adresse (System, Kommunenliste oder Kommune) und
  gegebenenfalls die Kommunenliste ab, danach je Kommune die Listen in fester Reihenfolge: Gremien und Personen,
  Mitgliedschaften, Sitzungen und Vorlagen, dann Orte, Tagesordnungspunkte, Dateien und Beratungen.
- Die Kommunenliste liest der Ingestor wie jede Liste über alle Seiten (`links.next`), Seite für Seite im Takt; ist
  die eingetragene Adresse selbst die Kommunenliste, fragt er ihre erste Seite nur einmal an (Issue #869,
  `ingestor/src/sync/orchestrator.py`, `_fetch_body_list`). Bricht eine Folgeseite ab (Fehler, Teilantwort), gleicht
  der Lauf die bis dahin gelesenen Kommunen ab, nennt die Seite im Sync-Log und gilt als nicht vollständig. Ebenso
  nach höchstens 20 Seiten (`MAX_BODY_PAGES`, wie beim Werkzeug „Quelle anlegen“) und wenn `links.next` auf eine schon
  gelesene Seite zeigt: Eine fehlerhafte Liste läuft so nicht endlos. Ist schon die erste Seite nicht lesbar, findet
  der Lauf keine Kommune und gilt als fehlgeschlagen (siehe [Fehler und Schonung](#fehler-und-schonung)). Eine Liste,
  die im Kreis läuft, bricht bei jeder Liste ab, nicht nur bei der Kommunenliste (`OParlClient.fetch_list`). Im Kreis
  läuft auch eine Liste, deren Folgeseiten unter immer neuer Adresse dieselben Einträge liefern (Sammelserver von
  OWL-IT, Issue [#1088](https://github.com/mandariOSS/mandari/issues/1088)): Bringen zwei Seiten in Folge keine
  Kennung, die nicht schon auf ihrer vorigen Seite stand, und nennt die Quelle noch eine Folgeseite, bricht die Liste
  ab; Seiten ohne Kennungen zählen nicht, verglichen wird nur mit der vorigen Seite. Steht dieselbe Kennung mehrmals
  auf einer Seite, ist sie ein Platzhalter und zählt über den Inhalt des Eintrags: Die Stadt Münster liefert gelöschte
  Beratungen seitenweise als `…/consultations/0` (13.11.2026); jede dieser Seiten bringt andere Einträge und ist keine
  Wiederholung (`page_keys`).
- Neu entdeckte Kommunen sind nicht gelistet (`upsert_body`, siehe
  [Neue Quellen und Kommunen](#neue-quellen-und-kommunen)).
- **Auslöser:** „Jetzt synchronisieren“ auf der Startseite des Admins (alle aktiven Quellen) und die Aktionen
  „Inkrementeller Sync“ und „Vollständiger Sync“ an einer Quelle gehen über Redis (Kanal `mandari:sync:trigger`, mit
  `source_id` für eine Quelle) an den Daemon. Die Quelle ist sofort fällig und beginnt, sobald ein Platz frei ist;
  läuft sie gerade, direkt danach. Ein angeforderter Vollabgleich wartet auf einen freien Platz für Vollabgleiche.
  robots.txt, Takt je Server, das eigene Zeitfenster der Quelle (`full_sync_window`), `full_sync_every_days` und
  Schonung gelten auch dann. Ohne eigenes Fenster beginnt ein angeforderter Vollabgleich sofort, auch tagsüber, und
  läuft zu Ende; ein Vollabgleich in Zeitscheiben nur im Standardfenster, außerhalb läuft stattdessen ein
  Änderungsabgleich (`SourceFetchOptions.full_sync_plan`, siehe [Vollabgleich](#vollabgleich)). Ausnahme
  Scraper-Quellen (`source_type = "scraper:*"`): `sync_body_url` gibt sie vor `_full_sync_plan` an
  `ScraperSyncRunner.run(full=full)` ab (`SyncOrchestrator._scraper_runner`); Zeitfenster und
  `full_sync_every_days` gelten für sie nur im geplanten Vollabgleich (`full_sync_due`). Auslöser für
  unbekannte oder inaktive Quellen verwirft der Daemon (`mandari/insight_sync/daemon.py`, `trigger_sync`;
  `SyncScheduler._expand_triggers`), ebenso Auslöser für eine Quelle außerhalb ihres Abruffensters, für alle
  Abgleiche, auch Scraper-Quellen (siehe [Abruffenster](#abruffenster)).
- **Nur über den Ingestor:** Einen Rückfall auf den Worker der Anwendung gibt es seit Issue
  [#554](https://github.com/mandariOSS/mandari/issues/554) nicht mehr. Nimmt kein Daemon den Auslöser an, meldet der
  Admin einen Fehler: bei „Jetzt synchronisieren“, wenn die Nachricht keinen Empfänger fand
  (`mandari/insight_sync/admin.py`, `trigger_sync_view`), bei den Aktionen an einer Quelle auch, wenn kein Daemon als
  laufend gilt (weder sein Lebenszeichen in Redis, siehe unten, noch ein Sync-Protokoll der letzten 30 Minuten;
  `is_ingestor_active`; `mandari/insight_core/admin.py`, `request_source_sync`). Für eine inaktive Quelle schicken die
  Aktionen keinen Auslöser; der Admin warnt und nennt den Befehl für einen Probelauf von Hand,
  `python -m src.main sync --source <Basis-URL>` im Container `ingestor` (`manual_sync_command`). Eine neue Quelle
  wird so erst nach ihrer Prüfung regelmäßig abgefragt (siehe [Neue Quellen und Kommunen](#neue-quellen-und-kommunen)).
  Vor dem Deploy eingereihte Aufträge `quelle_synchronisieren` tun nichts außer einer Warnung im Log.
- Solange irgendein Sync-Protokoll den Status „läuft“ hat, lehnt „Jetzt synchronisieren“ mit „Ein Sync läuft
  bereits.“ ab; der Zeitplan `haengende_syncs_bereinigen` markiert solche Protokolle nach 15 Minuten als
  fehlgeschlagen (prüft alle 5 Minuten; `mandari/insight_sync/schedules.py`; `cleanup_stale_syncs`, `STALE_AFTER`).
  Seit Issue [#554](https://github.com/mandariOSS/mandari/issues/554) schreibt kein Weg mehr diesen Status: Daemon und
  Kommandozeile schreiben ihr Protokoll erst am Ende eines Laufs.
- **Von Hand:** `python -m src.main sync --source <Basis-URL>` bzw. `--body` im Container `ingestor` gleicht eine
  registrierte Quelle über denselben Einstieg ab wie der Daemon (`SyncOrchestrator.sync_body_url`), auch eine inaktive.
  Die Adresse muss genau die der Quelle sein (`list-sources`); eine andere lehnt der Befehl ab (siehe
  [Neue Quellen und Kommunen](#neue-quellen-und-kommunen)). Der Abgleich beachtet
  robots.txt, Takt je Server, das eigene Zeitfenster der Quelle und `full_sync_every_days`, aber nicht die
  [Schonung](#fehler-und-schonung); ohne eigenes Fenster beginnt ein Vollabgleich sofort. Scraper-Quellen gleicht es
  wie der Daemon über den Scraper ab (`SyncOrchestrator._scraper_runner`), ohne Zeitfenster und Mindestabstand.
  `--filter` (nur mit `--source`) beschränkt den Abgleich auf Kommunen, deren Name oder Kennung passt; er gilt dann
  nicht als vollständig. Passt keine Kommune, endet der Befehl mit einem Fehler (Rückgabewert 1), und die Quelle bleibt
  unverändert, auch ihr Fehlerzustand und damit eine laufende [Schonung](#fehler-und-schonung). Für Scraper-Quellen wirkt
  der Filter nicht. Das [Abruffenster](#abruffenster) gilt auch von Hand: Außerhalb ruft der Befehl nichts ab.
  `python -m src.main sync --all` gleicht alle aktiven Quellen einmal ab, höchstens 2 zugleich
  (`SYNC_SOURCE_CONCURRENCY`), mit Schonung und Abruffenster, aber ohne den Abgleichrhythmus der Quelle
  (`sync_schedule`); Abstand je Quelle (`request_interval`) und Takt je Server gelten.
- **Protokoll und Metriken:** Jeder Lauf des Daemons schreibt ein Sync-Protokoll für seine Quelle
  (`insight_sync_synclog` mit `source_id`, `triggered_by` `daemon` oder `admin` und `sync_type` so, wie der Lauf
  tatsächlich lief) mit den Zählern, höchstens 20 Fehlern, der Zahl der Abrufe (`details.requests`) und dem Takt
  (`details.takt`: Art, Abstand, Läufe ohne Änderung, nächster Lauf, mit Abruffenster auch `window` und, wenn es den
  nächsten Lauf verschoben hat, `reason` = `abruffenster`), dazu gegebenenfalls ausgesetzte Listen
  (`details.suspended_lists`) und den Stand der Zeitscheiben (`details.full_sync_slices`; `SyncScheduler._write_log`).
  Status: `success`, `failed` oder `partial` („Unvollständig“) für einen Vollabgleich, der nicht alle Listen ganz
  gelesen hat (Zeitüberschreitung, Schutzschalter, Fensterende, ausgesetzte Liste, gestörter Server; `sync_log_status`,
  Issue [#1523](https://github.com/mandariOSS/mandari/issues/1523)). Admin, Betriebsmonitor und Dashboard zeigen ihn
  gelb; die Prüfung „Sync-Läufe (24 h)“ zählt ihn als Lauf mit Erfolg und nennt die Quellen.
  Ein Lauf über die Kommandozeile schreibt eines für den ganzen Aufruf, ohne `source_id`, mit `triggered_by` `cli`,
  dem angeforderten `sync_type` und höchstens 20 Fehlern (`write_results_to_synclog`); `sync --source` schreibt seit
  Issue [#554](https://github.com/mandariOSS/mandari/issues/554) kein zweites Protokoll der Quelle mit `triggered_by`
  `daemon` mehr. Metriken je Quelle stehen in [`MONITORING.md`](MONITORING.md#metriken).
- **Lebenszeichen:** Der Daemon schreibt bei jeder Prüfung `mandari:ingestor:heartbeat` in Redis (läuft nach
  180 Sekunden ab, `HEARTBEAT_TTL_SECONDS`). Daran erkennt die Anwendung, dass er läuft, auch wenn nachts eine Stunde
  lang kein Lauf beginnt (`mandari/insight_sync/daemon.py`, `is_ingestor_active`).

### Abruffenster

Manche Kommunen erlauben Abrufe nur zu bestimmten Zeiten, etwa nur zwischen 23:00 und 01:00 Uhr. Dafür
gibt es je Quelle `sync_config["sync_window"]`, etwa `{"start": "23:00", "end": "01:00"}`, im selben Format wie
`full_sync_window`: Ortszeit, Standard `Europe/Berlin`, abweichend mit `"tz"`, über Mitternacht erlaubt, Beginn und
Ende verschieden; ungültige Werte gelten als nicht gesetzt (`ingestor/src/client/source_options.py`,
`FullSyncWindow`; Issue [#1186](https://github.com/mandariOSS/mandari/issues/1186)). Das Fenster gilt für alle
Abgleiche der Quelle, Änderungs- und Vollabgleiche, in Zeitscheiben und als Scraper:

- **Ränder:** Der Beginn gehört zum Fenster, das Ende nicht. Bei 23:00 bis 01:00 Uhr startet ein Lauf um 23:00 Uhr,
  um 00:59 Uhr noch, um 01:00 Uhr nicht mehr. Das Fenster gilt in seiner Ortszeit, auch über die Zeitumstellung.
- **Start nur im Fenster:** Der Daemon startet die Quelle nur im Fenster. Liegt der nach dem
  [Rhythmus](#rhythmus) berechnete nächste Lauf außerhalb, ist er zu Beginn des nächsten Fensters fällig
  (`SyncState.after_run`); der Abstand des Takts bleibt dabei stehen. Dasselbe gilt für den ersten Lauf einer Quelle
  (ohne `next_due`), nach dem Ende einer [Schonung](#fehler-und-schonung) und für Vollabgleiche. Beispiel: eine Quelle mit
  Fenster 23:00 bis 01:00 Uhr an einem Werktag: Lauf um 23:00 Uhr, nach dem Takt (nachts 60 Minuten) wieder um 00:00 Uhr, der nächste wäre um
  01:00 Uhr fällig und ist deshalb um 23:00 Uhr des nächsten Tages fällig. Mehr Läufe im Fenster gibt es nur mit
  kürzerem Takt (`sync_schedule`, etwa `{"off_hours_minutes": 20, "weekend_minutes": 20}`).
- **Vollabgleich:** Mit Abruffenster beginnt der Vollabgleich nie im Standardfenster des Daemons
  (`--full-sync-hour`), sondern einmal je Abruffenster in dessen Fenster. Ein eigenes `full_sync_window` muss im
  Abruffenster liegen; sonst begrenzt der Ingestor es auf die Schnittmenge: Eine solche Quelle mit `full_sync_window`
  00:00 bis 06:00 Uhr gleicht von 00:00 bis 01:00 Uhr vollständig ab, von 23:00 bis 00:00 Uhr nur Änderungen.
  Liegt es ganz außerhalb oder in einer anderen Zeitzone, gilt es als nicht gesetzt und das Abruffenster gilt.
  Zerfällt die Schnittmenge in zwei Stücke (etwa `full_sync_window` 22:00 bis 06:00 Uhr in einem Abruffenster von
  05:00 bis 23:00 Uhr), gilt das längere, bei gleicher Länge das, das nach dem Beginn des Abruffensters zuerst beginnt
  (`FullSyncWindow.within`, `SourceFetchOptions.from_sync_config`).
- **Ende mit dem Fenster:** Ein laufender Abgleich holt nach dem Ende des Fensters keine weitere Seite; der Ingestor
  prüft das vor jeder Seite (`OParlClient.fetch_list`, `FetchWindowClosedError`; Frist aus
  `SourceFetchOptions.fetch_deadline`, das frühere Ende von Abruffenster und Fenster des Vollabgleichs). Offene Listen
  gelten als Lücke: Der Lauf zählt nicht als vollständig, das Änderungsfenster rückt nicht vor, der nächste Lauf holt
  die Änderungen nach. Die Prüfung des Filters nach einem Vollabgleich unterbleibt dann. Ein Scraper-Crawl bricht am
  Fensterende ab (`PoliteFetcher`, `CrawlWindowClosedError`); er zählt nicht als Abgleich und nicht als Fehlversuch, und
  seine Monatsübersichten zählen nicht für den Vergleich im nächsten Lauf. Ein Fensterende zählt nie als Fehlversuch
  der Quelle.
- **Auslöser und Kommandozeile:** Ein Auslöser aus dem Admin für eine Quelle außerhalb ihres Fensters verfällt, wie
  in der Schonung; der Daemon schreibt die Meldung mit dem Beginn des nächsten Fensters in sein Protokoll
  (`SyncScheduler.tick`). `sync --source` und `sync --body` rufen außerhalb nichts ab, melden das nächste Fenster,
  schreiben kein Sync-Protokoll und enden mit Rückgabewert 1; `sync --all` überspringt die Quelle mit Meldung
  (`SyncResult.outside_window`, `SyncOrchestrator.sync_body_url`, `sync_all`). Eine Übersteuerung gibt es nicht, wie
  bei der Schonung und beim Fenster des Vollabgleichs.
- **Texterkennung im Ingestor:** Dateien der Quelle lädt sie nur im Fenster. Außerhalb beansprucht sie nichts; eine
  schon beanspruchte Datei bleibt `pending`, ohne Anfrage (`ingestor/src/extraction/extractor.py`). Das gilt auch für
  den getrennt betriebenen `extract-daemon`. Die Abrufe der Anwendung (Texterkennung mit
  `TEXT_EXTRACTION_RUNNER=worker`, Dokument-Cache, Vorschau, Löschabgleich, Personenfotos, siehe
  [Dokumente](#dokumente)) richten sich derzeit nicht nach dem Abruffenster; für eine Quelle mit Abruffenster bei
  Bedarf `file_downloads` abschalten.
- **Protokoll und Metriken:** `sync_config["sync_state"]["reason"]` ist `abruffenster`, wenn das Fenster den nächsten
  Lauf verschoben hat; das Sync-Protokoll nennt Fenster und Grund unter `details.takt`. Die Metrik
  `mandari_ingestor_sync_next_run_timestamp_seconds` zeigt den Beginn des nächsten Fensters,
  `mandari_ingestor_sync_window_open` (nur Quellen mit Fenster), ob es offen ist (siehe
  [`MONITORING.md`](MONITORING.md#metriken)). Wartet eine Quelle auf ihr Fenster, meldet der Daemon das einmal je
  Fenster in seinem Protokoll.

### Eigener Abholweg

Betreibt eine Installation einen eigenen Dienst, der Ratsinformationssysteme abholt, soll der Ingestor dieselben Server
nicht noch einmal fragen. Dann nennt `sync_config["fetch_via"]` der Quelle den Weg, etwa `"mein-dienst"`, und ein
Python-Modul aus `INGESTOR_MODULES` bringt ihn mit (`ingestor/src/sync/abholwege.py`, Protokoll `Abholweg`). Ohne beides
ändert sich nichts.

- Der Weg ersetzt nur das Abrufen. Speichern, Ereignisse, Löschmarken, Suchindex, Texterkennung, Rhythmus und Schonung
  bleiben, `source_type` beschreibt weiter die Kommune.
- Kein stiller Rückfall: Fehlt der Weg oder bricht er ab, zählt das als Fehlversuch der Quelle. Der Ingestor fragt die
  Kommune nicht ersatzweise selbst, sonst riefen zwei Dienste denselben Server ab. Zurück zum eigenen Abruf geht es,
  indem man `fetch_via` entfernt.
- Kennung, Takt, robots.txt und Abruffenster der Kommune hält der abholende Dienst ein. `sync_window` begrenzt beim
  Ingestor nur noch das Laden der Dateien, der tägliche Datenabgleich bei der Kommune entfällt.
- Der Admin zeigt den Weg in der Spalte „Art“ („oparl über mein-dienst“).

### Änderungsfenster

Inkrementelle Läufe fragen jede Liste mit `modified_since` ab (`ingestor/src/sync/orchestrator.py`):

- **Beginn des Fensters:** der Beginn des letzten vollständig erfolgreichen Abgleichs der Kommune, abzüglich eines
  Sicherheitsabstands von 120 Minuten (`modified_since_for`; `INGESTOR_MODIFIED_SINCE_MARGIN_MINUTES`, je Quelle
  `modified_since_margin_minutes`, 0 bis 10080). Der Abstand fängt abweichende Uhren und spät sichtbare Änderungen
  der Quelle ab. Mit `loeschmarken_reife_stunden` ist er mindestens zwei Stunden länger als die Reifezeit.
- **Höchstens sieben Tage:** Das Fenster beginnt nie früher als sieben Tage zurück um Mitternacht
  (`MODIFIED_SINCE_FALLBACK_DAYS`, `fallback_modified_since`). Dieses Fenster gilt auch ohne einen vollständigen
  Abgleich (etwa bei einer neuen Kommune) und wenn der letzte vollständige Abgleich länger zurückliegt. Den Tag
  bestimmt die Ortszeit des Ingestors, gesendet wird die Uhrzeit aber als 00:00 UTC (`…T00:00:00+00:00`), in
  Deutschland also 01:00 bzw. 02:00 Uhr Ortszeit.
- **Kurzes Fenster nur mit Uhrzeit:** Das kurze Fenster bekommen nur Listen, deren `modified` nachweislich eine
  Uhrzeit trägt (`sync_config["timed_lists"]`, `TimedLists`). Alle übrigen Listen, etwa mit reinen Tagesstempeln,
  mit gemischten Stempeln oder ohne bisher gesehene Änderung, fragt der Lauf ab Tagesbeginn an: Der Fensterbeginn
  wird auf den früheren von 00:00 Uhr Ortszeit (`Europe/Berlin`) und 00:00 Uhr UTC abgerundet, nie früher als das
  Fenster von sieben Tagen (`day_start_window`). Sonst fände das kurze Fenster in einer Liste mit reinen
  Tagesstempeln ab etwa 02:00 Uhr nichts mehr vom selben Tag.
- **Vermerk „mit Uhrzeit“:** Der Ingestor vermerkt eine Liste, sobald ein Lauf dort Änderungen der letzten sieben
  Tage sieht und alle eine Uhrzeit tragen. Er löscht den Vermerk, sobald ein Lauf dort eine solche Änderung nur mit
  Datum sieht (00:00:00 Uhr, ohne Uhrzeit oder 00:00 Uhr Ortszeit in UTC wie `22:00:00Z`). Sieht ein Lauf dort keine
  Änderung, bleibt es, wie es ist (`_settle_timed_lists`).
- **Beginn festhalten:** Den Beginn eines Laufs halten wir vor der ersten Anfrage fest und speichern ihn in
  `sync_config["body_sync_started"]`, aber nur, wenn der Lauf jede Liste der Kommune ganz gelesen hat. Nach einem
  Lauf mit Lücke bleibt der alte Zeitpunkt stehen (`_advance_window`).
- **Nicht gespeicherte Objekte:** Konnte ein Lauf einzelne Objekte nicht speichern (Fehler beim Speichern, eine
  Mitgliedschaft ohne auflösbare Person oder Gremium, ein Tagesordnungspunkt ohne Sitzung), rückt das Fenster
  höchstens bis zu ihrem ältesten `modified` vor, ohne lesbares `modified` gar nicht (`BodyItemCheck.window_start`).
  Der nächste Lauf fragt diese Objekte also wieder ab. Ausgenommen sind Objekte, die die Quelle trotz Filter liefert
  (`modified` mehr als einen Tag vor dem Fenster); sie halten das Fenster nicht.
- **Zurückgestellte Objekte:** Ein Objekt, das das Fenster seit mindestens vier vollständigen Läufen und zwölf
  Stunden hält, ist zurückgestellt (`settle_unstored_holds`): Es hält das Fenster nicht mehr, das Log nennt es
  („Zurückgestellt …“), das Sync-Log zählt es je Typ unter `unstored_deferred`. Verloren geht es nicht: Der nächste
  Vollabgleich und jede Änderung an der Quelle liefern es wieder, und gespeichert wird es, sobald sich seine Verweise
  auflösen lassen. Anlass waren Mitgliedschaften mit Personen, die die Quelle nicht veröffentlicht; sie hielten das
  Fenster einer Kommune eine Woche lang fest. Den Stand hält `sync_config["unstored_holds"]`.
- **Format:** Parameter `modified_since` mit Zeitzone, auf die Sekunde, etwa `2026-10-15T06:00:00+00:00` (in der
  Adresse prozentkodiert; `ingestor/src/client/oparl_client.py`, `_append_modified_since`). Beispiel: Begann der
  letzte vollständige Abgleich am 15.10.2026 um 08:00:00 UTC, fragt der nächste Lauf eine Liste mit Uhrzeiten nach
  Änderungen ab `2026-10-15T06:00:00+00:00`, eine Liste ohne nachgewiesene Uhrzeit ab `2026-10-14T22:00:00+00:00`
  (00:00 Uhr Ortszeit).
- **Ohne Änderungen** kostet ein Lauf bei einer Quelle, die den Filter auswertet, eine Seite je Liste. Liefert eine
  Liste fünf Seiten in Folge ohne Änderung, bricht der inkrementelle Lauf sie ab (`stale_pages_to_stop`).

Wertet Ihre Schnittstelle `modified_since` aus, bleibt unsere Last am kleinsten.

### Quellen ohne Filter

Der Vermerk „filtert nicht“ gilt je Liste und nur für die Quelle, bei der er entstand
(`ingestor/src/client/filter_notes.py`, Issue [#1041](https://github.com/mandariOSS/mandari/issues/1041)):

- **Je Liste:** Lehnt eine Liste den Filter ab (HTTP 400, 401 oder 403 auf die gefilterte erste Seite), liest der
  Ingestor diese eine Liste ohne Filter. Alle übrigen Listen der Quelle fragt er weiter mit Filter an. Beispiele vom
  16.10.2026: Bei der Stadt Hamm und der Bezirksregierung Köln lehnt nur `body/1/location` den Filter ab (HTTP 400),
  bei der Stadt Münster nur `organization` und `agendaitem` (HTTP 401). Dasselbe gilt, wenn eine Liste nur auf die
  gefilterte Anfrage mit HTTP 404 oder einem OParl-Fehlerobjekt antwortet und ohne Filter lesbar ist.
- **HTTP 401 oder 404 ohne Treffer:** SessionNet beantwortet eine gefilterte Liste ohne Treffer mit HTTP 401 (Köln,
  Münster) oder 404 (ITK Rheinland: Neuss, Düsseldorf, Mönchengladbach, Grevenbroich, Rhein-Kreis Neuss), dieselbe Liste
  mit Treffern normal. Darauf folgt deshalb eine Gegenprobe mit `modified_since` 1990: Liefert sie eine Liste, ist der
  Filter in Ordnung und das Ergebnis leer; die Liste bekommt keinen Vermerk (`_filter_accepted`). Bis dahin las jeder
  Lauf solche Listen ohne Filter. Bei HTTP 404 gibt es die Gegenprobe nur, wenn der Körper `"title": "Not Found"` und
  `"status": 404` nennt (`problem_not_found`); jede andere 404 heißt wie bisher „nur mit Filter nicht gefunden“.
- **Folgeseiten mit rohem `+`:** ITK Rheinland nennt in `links.next` die Zeitzone des Filters unkodiert (`+00:00`). Der
  Ingestor fragt die Folgeseite mit `%2B` an (`encode_filter_offset`); wörtlich übernommen verlöre die Liste ab der
  nächsten Seite ihren Filter.
- **Vermerk:** Die Liste steht mit Grund und Zeitpunkt der letzten Prüfung in `sync_config["unfiltered_lists"]` der
  Quelle. Folgeläufe fragen sie gleich ohne Filter an, ohne die abgelehnte Anfrage. Der inkrementelle Lauf vergleicht
  selbst und bricht wie oben nach fünf Seiten ohne Änderung ab.
- **Tägliche Prüfung:** Liegt die letzte Prüfung einen Tag zurück (`UNFILTERED_LIST_RECHECK`), fragt der nächste
  inkrementelle Lauf die Liste wieder mit Filter an. Nimmt der Server den Filter jetzt an, endet der Vermerk und die
  Liste läuft wieder gefiltert. Lehnt er weiter ab, gilt der Vermerk ab dann einen weiteren Tag.
- **Je Server nur bei nachweislich ignoriertem Filter:** Lässt der Server den Parameter aus den Links der Liste weg
  (OParl 1.0, more! rubin auf gremien.info) oder findet die Prüfung nach einem Vollabgleich ihn wirkungslos, gilt der
  Vermerk für alle Listen dieses Servers in dieser Quelle (`sync_config["unfiltered_hosts"]`). Mit
  `carry_modified_since` gilt er nicht.
- **Prüfung nach dem Vollabgleich:** Nach jedem Vollabgleich prüft der Ingestor mit einer Anfrage an die Vorlagen der
  ersten Kommune (sonst ihre Sitzungen; Fenster von sieben Tagen, `MODIFIED_SINCE_PROBE_DAYS`), ob die Quelle filtert.
  Filtert sie, enden die Vermerke für den Server und für diese Liste. Lehnt sie ab, wird die Liste vermerkt; liefert
  sie ungefiltert, der Server. Bringt die Prüfung keine Aussage, wiederholt er sie einmal nach 60 Sekunden
  (`MODIFIED_SINCE_RETRY_SECONDS`). Das Ergebnis steht in `sync_config["modified_since_check"]`.
- **Keine Übertragung auf andere Quellen:** Ein Vermerk gilt nie für eine andere Quelle, auch nicht für eine auf
  demselben Server. Bis Issue #1041 galt jeder Befund für den ganzen Server und für alle Quellen
  (`modified_since_unsupported_hosts`). Diese Einträge übernimmt der Ingestor beim ersten Lauf einer Quelle und
  löscht den alten Schlüssel. Ein Server bleibt nur vermerkt, wenn die Quelle den Filter dort nachweislich ignoriert
  (letzte Prüfung `ignored` für diesen Server, oder OParl 1.0 und eigener Server). Listen, die den Filter ablehnen,
  vermerkt der nächste Lauf mit einer abgelehnten Anfrage je Liste neu.
- SD.NET RIM beantwortet eine gefilterte Liste ohne Treffer mit HTTP 404 und Fehlercode 802. Das gilt als leere,
  vollständige Liste, ohne Nachfrage ohne Filter (`sdnet_empty_list`), und als Nachweis, dass die Liste filtert.
- Filtert eine Quelle, verliert den Parameter aber in `links.next`, hängt der Ingestor ihn mit
  `carry_modified_since` an jede Folgeseite an.

### Fehlende Listen

- Antwortet schon die erste Seite einer optionalen Liste (Mitgliedschaften, Tagesordnungspunkte, Beratungen,
  Dateien, Orte; `OPTIONAL_LIST_TYPES`) ohne Filter mit HTTP 404 oder einem OParl-Fehlerobjekt, gibt es die Liste
  bei dieser Quelle nicht. Wahlperioden liest der Ingestor aus der Kommune selbst (`legislativeTerm`) und aus ihrer
  Liste `legislativeTermList` auf eigenem Weg (siehe unten, [Wahlperioden](#wahlperioden)). Der Ingestor vermerkt
  fehlende Listen am Ende des
  Laufs mit Grund und Zeitpunkt der Prüfung in
  `sync_config["missing_lists"]`, aber nur, wenn mindestens eine andere Liste der Kommune lesbar war. Sonst gilt das
  als Störung der Schnittstelle: Lücke im Abgleich, kein Vermerk (`_settle_missing_lists`).
- Pflichtlisten (Gremien, Personen, Sitzungen, Vorlagen) vermerkt er nie als fehlend. Ein HTTP 404 bleibt dort eine
  Lücke, und der nächste Lauf fragt die Liste wieder an. Ein Fehlerobjekt gilt dort als leere Liste, solange eine
  andere Liste der Kommune lesbar war, sonst ebenfalls als Lücke.
- **Nicht freigegeben:** Listen, die die Kommune mit HTTP 403 für alle sperrt (auch ohne Filter, und die
  Vergleichsanfrage mit neutralem Client bekommt ebenfalls eine Absage), etwa Personen und Mitgliedschaften, gelten
  als nicht freigegeben. Sie werden wie fehlende Listen vermerkt (Grund „nicht freigegeben“),
  auch Pflichtlisten, und täglich neu geprüft; der Lauf bleibt vollständig, ein Vermerk „filtert nicht“ entfällt. Ist
  nur unser User-Agent gesperrt oder bleibt die Vergleichsanfrage unklar, bleibt es eine Lücke (Issue
  [#1086](https://github.com/mandariOSS/mandari/issues/1086)).
- Vermerkte Listen fragt der inkrementelle Lauf einmal am Tag an (`MISSING_LIST_RECHECK`), dann mit dem Fenster von
  sieben Tagen; der Vollabgleich fragt sie jedes Mal an, der Vollabgleich in Zeitscheiben nicht. Gibt es die Liste
  wieder, löscht der Ingestor den Vermerk. Antwortet SD.NET RIM auf die Prüfung nur mit „keine Treffer“ (HTTP 404,
  Code 802), sagt das nichts über die Liste: Der Vermerk bleibt, die nächste Prüfung folgt nach einem Tag
  (`_list_pages`, Issue [#1034](https://github.com/mandariOSS/mandari/issues/1034)).
- HTTP 404 zählt nie als Fehlversuch für den Schutzschalter je Server.

### Wahlperioden

Viele Kommunen nennen die Liste `legislativeTermList`, betten aber keine Wahlperiode ein; beobachtet wurden leere
Listen (auch als JSON-Array ohne Hülle), HTTP 401 und HTTP 503 (Issue
[#1453](https://github.com/mandariOSS/mandari/issues/1453), `ingestor/src/sync/wahlperioden.py`):

- Der inkrementelle Lauf fragt die Liste höchstens einmal am Tag je Kommune an, der Vollabgleich jedes Mal. Ergebnis
  und Zeitpunkt jeder Prüfung stehen in `sync_config["legislative_term_lists"]`.
- Je Seite eine Anfrage ohne Wiederholung, höchstens zehn Seiten. Der Abruf ist leise (`OParlClient.fetch_optional`):
  kein Befund am Server, kein Fehlversuch für den Schutzschalter, keine Serie von Serverfehlern, keine
  Vergleichsanfrage bei HTTP 403. Ein Fehler macht den Abgleich nicht lückenhaft.
- Löschmarken (`deleted: true`) übernimmt der Ingestor; eine Wahlperiode, die in der Liste nur fehlt, bleibt.
- Nennen mehrere Kommunen einer Quelle dieselbe Wahlperiode (gleiche Kennung), bleibt sie eine Zeile bei der ersten
  Kommune und wird mit den übrigen verknüpft (`oparl_legislative_terms_shared_bodies`).

### Langsame Listen

Manche Server brauchen für einzelne Listen länger als die Zeitgrenze (`OPARL_REQUEST_TIMEOUT`, 60 bis 180 Sekunden), etwa
für die Beratungen der Stadt Hamm (`body/1/consultation?modified_since=…`, gemessen am 15.10.2026). Für optionale
Listen (Mitgliedschaften, Tagesordnungspunkte, Beratungen, Dateien, Orte; `OPTIONAL_LIST_TYPES`) gilt deshalb,
mit Eintrag in `sync_config["slow_lists"]` (`ingestor/src/sync/slices.py`; `ingestor/src/sync/orchestrator.py`,
`_suspend_slow_list`; Issue [#1033](https://github.com/mandariOSS/mandari/issues/1033)):

- **Zeitüberschreitung:** Bricht die Liste ab, weil die letzte Anfrage in eine Zeitüberschreitung lief oder mit
  HTTP 504 endete, setzt der Ingestor sie aus, statt sie im nächsten Lauf wieder dreimal anzufragen.
  Andere Fehler (etwa HTTP 500 oder ein Verbindungsfehler) bleiben wie bisher eine Lücke.
- **Wachsender Abstand:** 1 Stunde nach der ersten Zeitüberschreitung, nach jeder weiteren in Folge doppelt so lange:
  1, 2, 4, 8, 16, dann höchstens 24 Stunden (`slow_backoff`, `SLOW_LIST_BASE`, `SLOW_LIST_MAX`). Hat ein Versuch
  mindestens eine Scheibe ganz gelesen, beginnt die Reihe wieder bei 1 Stunde. Nach zehn Zeitüberschreitungen in Folge
  ohne Fortschritt gilt die Liste als festgefahren (`SLOW_LIST_STUCK_AFTER`): einmalige Warnung im Log, `stuck_since`
  im Eintrag, nächster Versuch erst nach einer Woche (`SLOW_LIST_STUCK_RETRY`) und ein Hinweis in jedem Sync-Protokoll,
  solange sie ausgesetzt ist (Issue [#1523](https://github.com/mandariOSS/mandari/issues/1523)). Während der Aussetzung fragt kein Lauf
  die Liste an, auch kein Vollabgleich.
- **Kein Datenverlust:** Die Liste behält ihren eigenen Fensteranfang: Änderungen ab dort hat noch kein Lauf ganz
  gelesen. Nach der Aussetzung holt der inkrementelle Lauf sie in Scheiben zu einem Tag nach (`SLOW_LIST_SLICE`,
  `slow_windows`), jede mit `modified_since` und `modified_until`, die letzte nur mit `modified_since`. Beginn ist der
  frühere von ihrem Fensteranfang und dem Fenster des Laufs. Nach jeder ganz gelesenen Scheibe rückt der Fensteranfang
  der Liste vor; bricht eine spätere Scheibe ab, beginnt der nächste Versuch bei ihr. Listen ohne nachgewiesene Uhrzeit
  in `modified` beginnen am Tagesbeginn (der frühere von 00:00 Uhr UTC und 00:00 Uhr `Europe/Berlin`, `day_floor`).
- **Nur bei Servern, die filtern:** Tagesscheiben gibt es nur, wenn der Server die Liste mit `modified_since` filtert
  (kein Vermerk für die Liste in `unfiltered_lists` und keiner für ihren Server in `unfiltered_hosts`, außer mit
  `carry_modified_since`; `OParlClient.filters_list`, siehe [Quellen ohne Filter](#quellen-ohne-filter)). Sonst kommt
  die Liste wie jede andere ab ihrem Fensteranfang, ohne Scheiben. Lehnt der Server den Filter einer Scheibe ab (HTTP
  400, 401, 403, 404), findet er die Liste mit Filter nicht oder liefert er Objekte außerhalb der Scheibe
  (`modified_until` ignoriert), liest der Lauf die Liste ab der offenen Scheibe ebenso ohne Scheiben weiter
  (`_slice_fallback`). Das ist keine Lücke und kein Befund gegen den
  [Vollabgleich in Zeitscheiben](#vollabgleich-in-zeitscheiben); den Filter prüft nur dieser.
- **Keine Lücke:** Eine ausgesetzte optionale Liste macht den Lauf nicht unvollständig. Das Änderungsfenster der
  Kommune rückt vor, und die Quelle gilt als aktuell (`last_successful_sync`); die Liste holt ihre Änderungen über
  ihren eigenen Fensteranfang nach. Ist sie ganz gelesen, endet die Aussetzung. Lässt sich die Aussetzung nicht
  speichern, bleibt die Liste wie bisher eine Lücke: Ohne gespeicherten Fensteranfang gingen sonst ihre Änderungen
  verloren, sobald das Fenster der Kommune vorrückt.
- **Vollabgleich bleibt fällig:** Ist eine Liste im Vollabgleich ausgesetzt (auch ohne Zeitscheiben), zählt er nicht
  als vollständig: `last_successful_full_sync` rückt nicht vor, mit `full_sync_every_days` ist er in der nächsten
  Nacht wieder fällig, und ein Durchgang in Zeitscheiben ist nicht fertig (`details.full_pending`,
  `full_sync_finished`).
- **Sichtbar:** Die Aussetzung steht mit Ende und Fensteranfang unter den Fehlern des Sync-Protokolls des Laufs, in dem
  sie beginnt; jeder Lauf nennt ausgesetzte Listen unter `details.suspended_lists`. Pflichtlisten (Gremien, Personen,
  Sitzungen, Vorlagen) setzt der Ingestor nie aus: Dort bleibt eine Zeitüberschreitung eine Lücke.

### Löschmarken mit Reifezeit

ALLRIS meldet Objekte zeitweise als gelöscht und nimmt es still zurück: In Bonn und Osnabrück stand am 26.12.2026 alle
zwei Stunden ein anderer Teil der Tagesordnungspunkte und Dateien für Minuten mit `deleted: true` in den Listen, danach
wieder regulär mit altem `modified`. Der Änderungsabgleich sah nur die Löschmarke. Mit
`sync_config["loeschmarken_reife_stunden"]` (1 bis 48) übergeht er eine Löschmarke, deren `modified` jünger ist; das
Änderungsfenster reicht weit genug zurück, dass eine echte Löschung in einem der nächsten Läufe zählt.

Manche Marken bleiben Tage stehen und verschwinden dann ebenso still. Bei Quellen mit Reifezeit fragt der Abgleich deshalb
Vorlagen und Sitzungen einzeln ab, die gelöscht sind oder zu denen gelöschte Beratungen, Punkte oder Dateien gehören:
Löschungen der letzten 14 Tage alle sechs Stunden, alle übrigen einmal je Woche, höchstens 60 Abrufe je Lauf. Bietet die
Quelle das Objekt wieder an, nimmt mandari die Löschung zurück; nennt sie es weiter gelöscht oder gibt es nicht heraus,
ändert sich nichts. Rücknahmen aus Datenschutzgründen fragt er nie ab (`ingestor/src/sync/loeschmarken_pruefen.py`).

### Vertagte Beratungen

Eine vertagte Vorlage steht auf den Tagesordnungen mehrerer Sitzungen, die Quelle führt dafür aber nur eine Beratung.
SessionNet nennt sie in der Vorlage je Sitzung einmal unter derselben Kennung; ALLRIS hängt sie an den Punkt der neuen
Sitzung um, meist ohne neues `modified`. Jeder Punkt bekommt eine eigene Zeile: die erste unter der Kennung der Quelle,
jede weitere unter `<Beratung>#agendaItem=<Punkt>` (`ingestor/src/storage/beratungsschritte.py`). Nach den Listen ergänzt
der Abgleich Punkte, die eine Beratung nennen und keine Zeile haben, und markiert überholte als gelöscht: inkrementell
für Sitzungen ab 90 Tagen zurück, im Vollabgleich für alle. Keine zusätzlichen Abrufe. Den ganzen Bestand einer Quelle
trägt `python -m src.main beratungsschritte --source <URL>` nach (Probelauf, `--ausfuehren` schreibt).

### Sitzung unter neuer Kennung

more! rubin führt eine Sitzung nach dem Termin unter neuer Kennung (`…/meeting/ni_<alte Kennung>`). Ihre Beratungen nennen
in `meeting` weiter die alte, in `agendaItem` aber den Punkt der neuen Fassung. Gehören beide zur selben Sitzung, gilt für
die Beratung die neue Kennung (`consultation_meeting` in `ingestor/src/client/oparl_compat.py`); die Rohdaten bleiben, wie
die Quelle sie liefert. Sonst stünde an der Vorlage eine Beratung ohne Sitzung und Datum. Jeder Abgleich stellt so um, was
er liest. Den Bestand holt `python -m src.main sitzungsverweise` ohne Abrufe nach (Probelauf, `--ausfuehren` schreibt,
`--source <URL>` für eine Quelle). Derselbe Befehl verbindet Beratungen, die vor ihrer Vorlage in den Bestand kamen, mit
ihr; Scraper-Quellen holen das nach jedem Vollabgleich nach (`link_consultations_to_papers`).

### Inhaltsvergleich

Liefert eine Quelle keine verlässlichen Zeitstempel (OParl 1.0: `modified` fehlt, oder `created` und `modified`
sind gleich und stehen auf Mitternacht), vergleicht der Ingestor den Inhalt. Die Reihenfolge eingebetteter Listen
zählt dabei nicht (`ingestor/src/storage/ris_events.py`, `content_fingerprint`). Das ändert nichts an den
Anfragen, verhindert aber, dass unveränderte Objekte in jedem Lauf neu geschrieben werden.

## Vollabgleich

- **Nicht mehr gelistete Objekte:** Hat der Vollabgleich eine Liste ganz und ohne Filter gelesen, fragt er Sitzungen,
  Vorlagen, Punkte, Beratungen und Dateien des Bestands, die darin fehlen, einzeln ab (höchstens 100 je Liste; fehlen
  mehr als 100 und mehr als 5 %, nennt die Liste nur einen Teil, und er prüft nichts) und markiert sie als gelöscht,
  wenn die Quelle sie verneint (`ingestor/src/sync/nicht_mehr_gelistet.py`). Davor und danach muss sie ein gelistetes
  Objekt liefern.
- **Fehlende Gremien:** Nennen Sitzungen Gremien, die nicht in der Gremienliste stehen, lädt der Vollabgleich sie
  einzeln nach (höchstens 100, Ende nach zehn Absagen in Folge; `ingestor/src/sync/fehlende_gremien.py`).
- **Wann:** je Quelle einmal je Zeitfenster, sobald das Fenster beginnt und ein Platz frei ist
  (`ingestor/src/scheduler/takt.py`, `full_sync_due`). Ohne eigenes `full_sync_window` gilt das Standardfenster ab
  `--full-sync-hour` für 5 Stunden (`default_full_sync_window`, `FULL_SYNC_DEFAULT_HOURS`), in Ortszeit
  `Europe/Berlin`: Standard 03:00 bis 08:00 Uhr (`ingestor/src/main.py`; `docker-compose.yml`:
  `INGESTOR_FULL_SYNC_HOUR`; `.env.example` und Helm `ingestor.fullSyncHour` ebenfalls 3). Die von uns betriebene
  Instanz beginnt um 01:00 Uhr, ihr Standardfenster reicht also bis 06:00 Uhr. Werte außerhalb von 0 bis 23 schalten
  geplante Vollabgleiche ab, auch in eigenen Fenstern der Quellen; im Admin angeforderte bleiben möglich.
- **Von Hand angefordert:** Ein im Admin angeforderter Vollabgleich hält das eigene `full_sync_window` der Quelle und
  `full_sync_every_days` ein (`SourceFetchOptions.full_sync_plan`, `SyncOrchestrator._full_sync_plan`); bei
  Scraper-Quellen gelten beide nur für den geplanten Vollabgleich. Ohne eigenes Fenster beginnt er sofort, auch
  tagsüber, und läuft zu Ende; das Standardfenster bindet nur den Vollabgleich in Zeitscheiben (siehe „Auslöser“
  unter [Rhythmus](#rhythmus) und [Vollabgleich in Zeitscheiben](#vollabgleich-in-zeitscheiben)). Hat die Quelle ein
  [Abruffenster](#abruffenster), verfällt ein Auslöser außerhalb davon; im Abruffenster, aber außerhalb des Fensters
  des Vollabgleichs läuft er als Änderungsabgleich.
- **Einmal je Fenster:** Den Beginn hält der Daemon in `sync_config["sync_state"]["full_attempted"]` fest. Ein
  abgebrochener oder unvollständiger Vollabgleich wird im nächsten Fenster wiederholt, nicht in derselben Nacht;
  auch ein Neustart des Ingestors startet ihn nicht ein zweites Mal.
- **Umfang:** alle Seiten aller Listen ohne Filter, auch die als fehlend vermerkten; mit `full_sync_slices` nur in
  Zeitscheiben (siehe [Vollabgleich in Zeitscheiben](#vollabgleich-in-zeitscheiben)). Löschmarkierungen der Quelle
  (`deleted: true`) übernehmen wir als Löschvermerk.
- **Später Beginn:** Läuft zu Beginn des Fensters noch ein Änderungsabgleich der Quelle, folgt der Vollabgleich
  direkt danach. Sind alle Plätze für Vollabgleiche belegt, wartet er auf einen freien Platz, solange das Fenster
  offen ist; die Quelle gleicht derweil Änderungen in ihrem Takt ab. Während der Vollabgleich einer Quelle läuft,
  entfallen nur ihre eigenen Änderungsabgleiche; die anderen Quellen laufen in ihrem Takt weiter.
- **Reihenfolge:** Einen freien Platz bekommt zuerst ein im Admin angeforderter Vollabgleich, dann die Quelle, deren
  letzter begonnener Vollabgleich (`full_attempted`) am längsten zurückliegt, eine ohne zuerst. Belegen lange
  Vollabgleiche die Plätze bis zum Fensterende, kommen in der nächsten Nacht die Quellen zuerst dran, die leer
  ausgingen, nicht wieder dieselben (`SyncScheduler.tick`).
- **Zeitumstellung:** Fenster und Takt gelten in Ortszeit, Abstände in echter Zeit. Bei der Umstellung auf die
  Winterzeit beginnt in der doppelten Stunde kein zweiter Vollabgleich; ein Fenster ab 02:00 Uhr öffnet beim ersten
  02:00 Uhr. Bei der Umstellung auf die Sommerzeit gibt es 02:00 Uhr nicht; ein Fenster ab 02:00 Uhr öffnet dann um
  03:00 Uhr Sommerzeit (`ingestor/tests/test_takt.py`).
- **Ende:** Das Standardfenster begrenzt nur den Beginn; ein begonnener Vollabgleich läuft zu Ende. Ausnahme: Ein
  [Vollabgleich in Zeitscheiben](#vollabgleich-in-zeitscheiben) endet immer mit dem Fenster.
- **Je Quelle seltener:** `full_sync_every_days` (ganze Zahl von 1 bis 365) verlangt so viele Tage Abstand zum
  letzten vollständig erfolgreichen Vollabgleich (`last_successful_full_sync`), mit einer Stunde Spielraum. Ist er
  nicht fällig, gleicht die Quelle nur Änderungen ab. Ein Vollabgleich mit Lücke zählt nicht; er wird im nächsten
  Fenster wiederholt (`ingestor/src/client/source_options.py`, `full_sync_plan`), nach einem Abbruch am Fensterende
  als Fortsetzung (siehe unten).
- **Je Quelle in eigenem Zeitfenster:** `full_sync_window`, etwa `{"start": "00:00", "end": "06:00"}` (Ortszeit,
  Standard `Europe/Berlin`, abweichend mit `"tz"`, über Mitternacht erlaubt, Beginn und Ende verschieden). Der
  Vollabgleich der Quelle beginnt dann in ihrem Fenster, unabhängig von `--full-sync-hour`. Außerhalb des Fensters
  läuft ein Vollabgleich als inkrementeller Abgleich, ob aus dem Admin oder per `sync --full`. Reicht das Fenster
  nicht für einen ganzen Vollabgleich, setzt der nächste fort (siehe unten); er braucht dann mehrere Fenster.
- **Nach dem Ende des eigenen Fensters** holt ein laufender Vollabgleich keine weitere Seite; der Ingestor prüft das
  vor jeder Seite (`FetchWindowClosedError`). Offene Listen gelten als Lücke: Der Vollabgleich zählt nicht als
  vollständig, und das Änderungsfenster rückt nicht vor.
- **Fortsetzung über mehrere Fenster** (`ingestor/src/sync/fortsetzung.py`): Der nächste Vollabgleich beginnt nicht
  wieder bei Seite 1. Eine am Fensterende offene Liste holt er zuerst mit `modified_since` ab dem Beginn ihres ersten
  Laufs (abzüglich Sicherheitsabstand) nach, denn die schon gelesenen Seiten können sich seitdem geändert haben, und
  liest sie dann ab ihrer zuletzt ganz gelesenen Folgeseite (eine Seite Überlappung) bis zum Ende. Endete das Fenster
  schon nach der ersten Seite, gibt es keine Fortsetzungsseite, und die Liste beginnt wieder bei Seite 1. Trägt die
  Fortsetzungsseite keine der gemerkten Kennungen mehr (gemerkt werden nur Kennungen, die genau einmal auf ihr
  stehen, keine Platzhalter), hat sich die Liste um mehr als eine Seite verschoben, und er liest sie ganz; ebenso,
  wenn sich keine Kennung merken ließ. Listen, die
  der Durchgang schon ganz gelesen hat, holt er nur mit `modified_since` ab demselben Zeitpunkt, damit sie aktuell
  bleiben, ohne das Fenster zu verbrauchen. Diese Nachführung übernimmt jedes gelieferte Objekt und bricht nicht nach
  Seiten ohne Änderung ab. Scheitert sie (die Stadt Köln lehnte gefilterte Folgeseiten zeitweise mit HTTP 401 ab),
  liest er die Liste ganz; das kann einen großen Teil des Fensters kosten. Eine Liste, die es bei der Quelle nicht gibt (404,
  Fehlerobjekt), gilt nicht als gelesen. Eine Störung der Quelle zählt wie das Fensterende: Zeitüberschreitung,
  Serverfehler oder Verbindungsfehler nach allen Versuchen oder ein offener Schutzschalter (Issue
  [#1523](https://github.com/mandariOSS/mandari/issues/1523); bei der Stadt Bochum hing jede Nacht eine einzelne Seite,
  der Schutzschalter riss die übrigen Listen mit, und der Vollabgleich begann sie wieder bei Seite 1). Scheitert eine
  Liste aus anderem Grund (Folgeseite fehlt, Teilantwort, Liste im Kreis), fällt ihr Eintrag weg. Den Stand hält `sync_config["full_sync_resume"]`. Ist ein Lauf vollständig, endet der Durchgang:
  `last_successful_full_sync` rückt vor, der Stand wird gelöscht. Einträge gelten 14 Tage, danach liest der
  Vollabgleich die Liste wieder ganz. Anlass: Die Stadt Köln erlaubt Abrufe nur von 23 bis 1 Uhr; der Vollabgleich las
  jede Nacht dieselben gut tausend Seiten der Tagesordnungspunkte und Dateien und erreichte die Beratungen nie. Ohne
  Abbruch am Fensterende schreibt der Vollabgleich keinen Stand; ein Stand, der älter ist als der letzte
  vollständige Vollabgleich, gilt nicht. Vollabgleiche in Zeitscheiben (`full_sync_slices`) nutzen diese Fortsetzung
  nicht, sie setzen über `full_sync_progress` fort.
  Scraper-Quellen kennen diese Frist des Vollabgleichs nicht: Ein begonnener Vollabgleich läuft bei ihnen zu Ende,
  auch nach dem Ende ihres eigenen Fensters; nur das [Abruffenster](#abruffenster) beendet einen Crawl.
- Das Zeitfenster begrenzt nur die Listen des Vollabgleichs. Inkrementelle Läufe, Dateiabrufe der Texterkennung
  und die Abrufe der Anwendung richten sich nicht danach. Alle Abrufe des Ingestors einer Quelle begrenzt das
  [Abruffenster](#abruffenster) (`sync_window`); mit ihm liegt auch das Fenster des Vollabgleichs immer darin.

### Vollabgleich in Zeitscheiben

Manche Server liefern ihre vollständigen Listen nicht aus: Bei der Stadt Hamm (SD.NET RIM) brechen die ungefilterten
Listen der Vorlagen und Sitzungen nach 60 Sekunden mit HTTP 504 ab, mit Zeitfilter antworten sie in 3 bis 25
Sekunden (gemessen am 15.10.2026). Für solche Quellen gibt es `full_sync_slices`, etwa
`{"days": 30, "since": "2010-01-01"}` (`ingestor/src/client/source_options.py`, `FullSyncSlices`;
`ingestor/src/sync/slices.py`; Issue [#1033](https://github.com/mandariOSS/mandari/issues/1033)):

- **Nie ohne Filter:** Der Vollabgleich fragt jede Liste nur mit `modified_since` und `modified_until` an (OParl 1.1,
  Abschnitt 2.5.5), auf jeder Seite. Verliert `links.next` einen Filter, hängt der Ingestor ihn wieder an. Lehnt der
  Server den Filter ab (HTTP 400, 401, 403), fällt er nicht auf die ungefilterte Liste zurück und vermerkt die Liste
  auch nicht als „filtert nicht“; die Liste bleibt eine Lücke (`OParlClient.fetch_list`, `strict_filter`).
- **Scheiben von alt nach neu:** zuerst alles, was bis `since` geändert wurde (nur `modified_until`), dann Scheiben zu
  `days` Tagen ab `since` (je `modified_since` und `modified_until`), zuletzt alles ab der letzten Grenze (nur
  `modified_since`). Jede Scheibe vor der letzten endet spätestens zu dem Zeitpunkt, an dem der Lauf die Liste
  beginnt (`full_windows`). Beispiel: `{"days": 30, "since": "2010-01-01"}` ergibt am 16.10.2026 je Liste
  206 Scheiben: die erste, 204 zu 30 Tagen und die letzte (`ingestor/tests/test_zeitscheiben.py`). Jede Scheibe kostet
  mindestens eine Anfrage, auch wenn sie leer ist; SD.NET RIM meldet eine leere Scheibe mit HTTP 404 und Code 802, das
  gilt als leer.
- **Einstellung:** `since` ist ein Datum (00:00 Uhr UTC) oder ein Zeitpunkt in ISO 8601 und muss in der Vergangenheit
  liegen; `days` eine ganze Zahl von 1 bis 366, ohne Angabe 30. `lists` beschränkt die Scheiben auf einzelne Listen
  (`organization`, `person`, `membership`, `meeting`, `paper`, `location`, `agendaitem`, `file`, `consultation`); die
  übrigen liest der Vollabgleich wie bisher ohne Filter. Unbekannte Namen zählen nicht; ohne gültigen Namen gelten
  alle Listen. Ungültige Einstellungen gelten als nicht gesetzt, der Vollabgleich läuft dann ohne Scheiben.
- **Fortsetzung:** Nach jeder ganz gelesenen Scheibe steht der Beginn der nächsten in
  `sync_config["full_sync_progress"]` (je Liste). Bricht der Vollabgleich ab (Ende des Zeitfensters, Fehler), macht
  der nächste Vollabgleich dort weiter, nicht wieder bei `since`. Listen, die schon fertig waren, fragen dann nur ihre
  letzte Scheibe noch einmal an. Ein Fortschritt vor `since` oder in der Zukunft gilt nicht; dann beginnt die Liste von
  vorn.
- **Fortsetzung innerhalb einer Scheibe:** Bricht eine Scheibe mittendrin ab (Fensterende, Zeitüberschreitung,
  Serverfehler, Schutzschalter), merkt sich der Lauf die zuletzt ganz gelesene Folgeseite der Scheibe und ihre
  Kennungen (`sync_config["full_sync_slice_page"]`). Der nächste Vollabgleich liest dieselbe Scheibe ab dieser Seite
  weiter, mit einer Seite Überlappung; trägt die Seite keine der gemerkten Kennungen mehr (verschoben) oder ist der
  Stand älter als 14 Tage, kommt die Scheibe ganz (Issue [#1523](https://github.com/mandariOSS/mandari/issues/1523);
  bei der Stadt Hamm passte die Scheibe mit dem Massenstempel der Quelle in kein Fenster).
- **Fertig:** Hat jede Liste der Kommune in einem Lauf ihre letzte Scheibe gelesen und fehlt nichts, ist der
  Durchgang fertig. Der Fortschritt dieser Listen wird gelöscht, der nächste Vollabgleich beginnt wieder bei `since`.
  Erst dann zählt der Vollabgleich als vollständig (`last_successful_full_sync`, `full_sync_every_days`). Ist eine
  [langsame Liste](#langsame-listen) ausgesetzt, ist der Durchgang nicht fertig: Alle Listen behalten ihren
  Fortschritt, fertige fragen im nächsten Vollabgleich nur ihre letzte Scheibe noch einmal an, und die ausgesetzte setzt
  nach ihrer Aussetzung an ihrer letzten vollständigen Scheibe fort.
- **Zeitfenster:** Ein Vollabgleich in Zeitscheiben endet immer mit dem Zeitfenster der Quelle: dem eigenen
  `full_sync_window` (mit [Abruffenster](#abruffenster) darauf begrenzt, sonst dem Abruffenster), sonst dem
  Standardfenster des Daemons (ab `--full-sync-hour` für 5 Stunden, `SourceFetchOptions.full_window`). Weil jede
  Scheibe mindestens eine Anfrage kostet, kann ein Durchgang mehrere
  Fenster brauchen; der Fortschritt bleibt dazwischen erhalten. Außerhalb des Fensters, und wenn kein Fenster bekannt
  ist (Aufruf über die Kommandozeile ohne eigenes `full_sync_window`,
  geplanter Vollabgleich abgeschaltet), läuft statt seiner ein Änderungsabgleich (`SourceFetchOptions.full_sync_plan`).
  Für Hamm empfiehlt sich ein eigenes Fenster, etwa `{"start": "00:00", "end": "06:00"}`.
- **Fehlende Listen:** Listen mit Vermerk in `missing_lists` fragt der Vollabgleich in Zeitscheiben nicht an; SD.NET
  RIM beantwortet jede leere Scheibe wie eine fehlende Liste. Sie prüft weiter der inkrementelle Lauf einmal am Tag.
  Auf die erste Scheibe eines neuen Durchgangs gelten HTTP 404 (ohne Code 802) und ein OParl-Fehlerobjekt wie unter
  [Fehlende Listen](#fehlende-listen): Eine optionale Liste gilt dann als fehlend, eine Pflichtliste mit HTTP 404 als
  Lücke, mit Fehlerobjekt als leer, wenn eine andere Liste der Kommune lesbar war.
- **Lücke statt leerer Scheibe:** Auf jede spätere Scheibe, und wenn eine Liste an ihrem Fortschritt fortsetzt, sind
  dieselben Antworten eine Lücke: Frühere Scheiben haben die Liste nachgewiesen. Der Fortschritt bleibt vor der
  Scheibe, der Durchgang bleibt offen. Leer ist eine Scheibe dort nur, wenn der Server eine leere Liste liefert oder,
  bei SD.NET RIM, HTTP 404 mit Code 802 (`_slice_pages`).
- **Filter ignoriert:** Liefert eine Scheibe ein Objekt, dessen `modified` mehr als einen Tag vor ihrem Beginn oder
  nach ihrem Ende liegt (`SLICE_TOLERANCE`, fängt falsch angegebene Zeitzonen und Tagesstempel ab), beachtet der
  Server den Filter nicht. Der Vollabgleich übernimmt nichts aus dieser Seite und bricht ab: diese Liste sofort, jede
  andere vor ihrer nächsten Scheibe. So holt er nicht in jeder Scheibe dieselbe vollständige Liste. Die Meldung steht
  im Sync-Protokoll, der Befund in `sync_config["full_sync_filter_ignored"]`. 30 Tage lang (`FILTER_IGNORED_RECHECK`)
  läuft der Vollabgleich der Quelle dann nur als Änderungsabgleich, mit Hinweis im Protokoll; danach versucht er die
  Zeitscheiben erneut.
- **Objekte ohne `modified`** erfasst ein Abgleich in Zeitscheiben nicht, wenn der Server sie in keiner Scheibe
  liefert. Das Sync-Protokoll nennt das bei jedem Vollabgleich in Zeitscheiben (`details.full_sync_slices.note`) und
  zählt Objekte ohne `modified`, die der Server trotzdem liefert, je Listentyp
  (`details.full_sync_slices.without_modified`). Unter `details.full_sync_slices.lists` steht je Liste, wie viele
  Scheiben der Lauf gelesen hat, ob sie fertig ist und wo die nächste beginnt (`BodySlices.summary`).
- Abstand (`full_sync_every_days`) und Takt je Server gelten unverändert.
- Nur bei Quellen mit OParl-Schnittstelle: Bei Scraper-Quellen bleibt `full_sync_slices` ohne Wirkung, ihr
  Vollabgleich ist ein vollständiger Crawl (`SyncOrchestrator._scraper_runner` vor `_slice_run`).

## Dokumente

Dateien (Vorlagen, Anlagen, Niederschriften, fast immer PDF) laden Ingestor und Anwendung unter folgenden Regeln.
Für alle gilt: robots.txt wie oben (Ausnahme: Abruf auf Anforderung, unten), Takt je Server wie oben, Weiterleitungen wie oben, und
`sync_config["file_downloads"] = false` schaltet den Dateiabruf einer Quelle ganz ab. Die Vorschau verweist dann auf
das Original, ohne einen Grund zu nennen: Der Schalter steht bei einer Zugangsprüfung für Menschen ebenso wie nach
einem Opt-out (`mandari/insight_core/views/files.py`, `_deliver_file`).

**Abruf auf Anforderung** (`file_downloads = "bei_bedarf"`, #1582): Vorab laden wir nichts, Ingestor, Dokument-Cache,
Löschabgleich und Personenfotos behandeln die Quelle wie bei `false`. Öffnet eine Person ein Dokument, holt die
Vorschau es einmal bei der Quelle, liefert es aus und legt es ab, auch bei ungelisteten Kommunen. Weitere Aufrufe
kommen aus der Kopie. Abgelegt wird nur, solange der Dokument-Cache Platz hat (`FILE_CACHE_MIN_FREE_GB`); sonst holt
jeder Aufruf das Dokument erneut bei der Quelle. Die Obergrenze des Caches darf diese Kopien verdrängen, das nächste
Öffnen holt sie wieder. Den Abruf löst nur eine Person aus: angemeldet oder über den Knopf „Dokument laden“ (POST mit
CSRF-Token), Crawler sehen nur die Seite mit dem Knopf. Die robots.txt gilt für diese Dateiabrufe nicht, weil sie
automatische Abrufe regelt (RFC 9309) und jeder dieser Abrufe auf eine Person zurückgeht. Takt je Server, Schonung der
Quelle und die Grenze je IP-Adresse gelten weiter; eine Zugangsprüfung (HTML statt Datei) umgehen wir auch hier nicht.
Den Wert erst setzen, wenn die Version mit #1582 läuft: Ältere Versionen werten jeden Wert außer `false` als „an“ und
laden alle Dateien der Quelle vorab.
Für Absprachen mit einer Kommune (etwa Abrufe nur nachts) bleibt `false` richtig.

### Texterkennung im Ingestor

- Der Ingestor lädt jede neu erfasste Datei, deren Text fehlt, einmal (Zustand `pending`). Geänderte Fassungen
  holt der Löschabgleich der Anwendung.
- Je Kommune und Lauf höchstens 500 Dateien (`TEXT_EXTRACTION_BATCH_SIZE`), 4 gleichzeitig
  (`TEXT_EXTRACTION_CONCURRENCY`), je Server aber im Takt von höchstens einer Anfrage je Sekunde mit höchstens
  zwei offenen Anfragen.
- Dateien über 50 MB lädt er nicht (`TEXT_EXTRACTION_MAX_SIZE_MB`); er prüft die angegebene Größe und bricht den
  Download darüber ab.
- Bricht die Bearbeitung einer Datei ab (etwa Speichermangel), versucht er es höchstens dreimal
  (`TEXT_EXTRACTION_MAX_ATTEMPTS`). Ein fehlgeschlagener Download wird hier nicht wiederholt.
- Sperrt die robots.txt die Datei, überspringt er sie. Ist die robots.txt nicht erreichbar, bleibt die Datei offen,
  und er stellt die Dateien der Kommune 15 Minuten zurück (`ingestor/src/extraction/extractor.py`).
- Hat die Quelle ein [Abruffenster](#abruffenster), lädt er ihre Dateien nur darin; außerhalb bleiben sie offen.
- Mit `TEXT_EXTRACTION_RUNNER=worker` lädt der Ingestor keine Dateien mehr; dann holt sie nur die Anwendung
  ([`FILE_CACHE.md`](FILE_CACHE.md)).

### Dokument-Cache und Vorschau der Anwendung

- **Dokument-Cache:** stündlich um :40 höchstens 400 Dateien, je Quelle höchstens 200 (`DOCUMENT_FETCH_MAX_QUEUED`),
  fällige Wiederholungen und die neuesten Dateien zuerst (`mandari/hub/ris/abruf.py`, `nachladen`). Welche Kommunen
  ablegen, steht in [`FILE_CACHE.md`](FILE_CACHE.md).
- **Vorschau:** Öffnet jemand ein Dokument, das nicht in der Ablage liegt, lädt die Anwendung es bei der Quelle und
  legt es dabei ab, sofern die Kommune ablegt. Läuft für die Datei gerade ein Abruf des Dokument-Caches, fragt die
  Vorschau nicht ein zweites Mal an, sondern bittet um einen neuen Versuch.
- **Wiederholungen** nach Zeitüberschreitung, Verbindungsfehler, 429, 5xx, leerer Antwort oder nicht erreichbarer
  robots.txt: nach 15 Minuten, 1, 6, 24 und 72 Stunden (`BACKOFF`). Danach gilt die Datei als Fehler. Fehler, auch
  HTTP 403, versucht die Anwendung nach sieben Tagen erneut (`ERROR_RETRY`).
- **HTTP 404/410** in den ersten sieben Tagen nach unserer Erfassung gilt als vorläufig (`NOT_FOUND_GRACE`):
  Quellen veröffentlichen das Objekt oft vor der Datei. Danach übernimmt der Löschabgleich.
- **Gesperrt per robots.txt** oder **Bot-Schutz** (eine HTML-Seite statt der Datei): Diese Datei laden wir erst nach
  einer Freigabe wieder. Zugangsprüfungen umgehen wir nicht.
- **Größe:** höchstens 80 MB je Datei (`FILE_CACHE_MAX_MB`).
- **Abgeschaltet und Schonung:** Eine abgeschaltete Quelle (`is_active`) fragen Dokument-Cache und Personenfotos
  nicht an. Vorschau und Löschabgleich richten sich nur nach `file_downloads` und der Schonung, nicht nach
  `is_active`. Sollen gar keine Abrufe beim Ratsinformationssystem mehr stattfinden, gehört zur Abschaltung deshalb
  auch `file_downloads = false`; eine Sperre per robots.txt wirkt ohnehin bei allen Abrufen bei
  Ratsinformationssystemen, außer bei Dateiabrufen auf Anforderung einer Person (`"bei_bedarf"`). Umringe vom Geoportal (`PlanBoundarySource.is_active`) und Live-Übertragung
  (`BroadcastSource.active`) werten die robots.txt nicht aus und werden getrennt abgeschaltet (siehe
  [Andere Abrufe](#andere-abrufe)). Nach drei fehlgeschlagenen
  Läufen des Abgleichs in Folge fragen Dokument-Cache, Vorschau, Löschabgleich und Personenfotos die Quelle nicht
  an, bis ein Lauf sie wieder erreicht (`INSIGHT_SOURCE_BACKOFF_FAILURES`; was als fehlgeschlagen zählt, steht unter
  [Fehler und Schonung](#fehler-und-schonung)).

### Löschabgleich

Stündlich um :15 gleicht die Anwendung die Ablage mit den Quellen ab
(`mandari/insight_core/management/commands/loeschabgleich.py`, [`FILE_CACHE.md`](FILE_CACHE.md#löschabgleich)):

- Dokumente, die die Quelle nach unserer Kopie geändert hat (`modified`), lädt sie neu und vergleicht die Prüfsumme;
  höchstens 200 je Lauf (`--changed-limit`).
- Stichproben per `HEAD`, nur bei öffentlich gelisteten Kommunen, höchstens 30 je Kommune und Lauf
  (`--head-limit`, `sample_heads`).
- Wegen 404/410 gesperrte Dokumente prüft sie bei öffentlich gelisteten Kommunen nach 1, 7 und 25 Tagen erneut,
  zusammen mit den Stichproben (`mandari/insight_core/services/file_reconcile.py`, `RECHECK_DAYS`, `sample_heads`).
  Bevor sie Kopie und Text eines nicht mehr
  abrufbaren Dokuments nach Ablauf der Frist löscht (Standard 30 Tage, `FILE_PURGE_AFTER_DAYS`), fragt sie es noch
  einmal per `GET` ab.
- Mindestens 2 Sekunden zwischen zwei Prüfungen an demselben Server (`--interval`), zusätzlich im gemeinsamen
  Takt. Bringt eine `HEAD`-Stichprobe keine klare Antwort (etwa 404 oder 405, HTML statt Datei, andere Größe),
  folgt die Nachprüfung per `GET` nur im gemeinsamen Takt (Standard 1 s). Nach HTTP 429 oder 503 fragt der Lauf diesen
  Server nicht weiter an, nach 5 Fehlern in Folge ebenso (`MAX_ERRORS_PER_HOST`).
- Liefern in einem Lauf mehr als 10 Dokumente einer Quelle neu 404/410, sperrt sie keines und lässt die Quelle für
  diesen Lauf ruhen (`FILE_RECONCILE_MAX_MISSING`).
- Die robots.txt wertet der Löschabgleich wie alle anderen Abrufe aus (`mandari/insight_core/services/file_robots.py`).

### Personenfotos

- **Zeitplan:** keiner mehr. Fotos von Personen zeigt mandari seit Issue #1560 nicht mehr und ruft sie nicht mehr
  nach Plan ab; der Befehl bleibt für den Handbetrieb
  (`mandari/insight_core/management/commands/fetch_person_photos.py`).
- **Menge:** höchstens 500 Personen je Kommune und Lauf (`--limit`); geladen werden Fotos, die noch nie geprüft
  wurden oder deren letzte Prüfung mehr als 30 Tage zurückliegt (`--max-age-days`). Zwischen zwei Fotos liegen
  0,1 Sekunden Pause, dazu der Takt je Server.
- **Wiederholung:** Ein fehlendes Foto (404/410 oder kein Bild) und ein Fehler werden vermerkt und frühestens nach
  30 Tagen wieder angefragt. Ist die robots.txt nicht erreichbar, wird nichts vermerkt; der nächste Lauf versucht es
  erneut.
- **Ruhen:** Ist die Quelle abgeschaltet, steht `file_downloads` auf `false` oder wird die Quelle geschont, lädt die
  Anwendung keine Fotos und vermerkt nichts (`mandari/insight_core/services/person_photos.py`, `_source_blocked`).

## Fehler und Schonung

| Lage | Verhalten | Fundstelle |
|---|---|---|
| Netzfehler, Zeitüberschreitung, HTTP 5xx | höchstens 3 Versuche, Pausen 1 s und 2 s, jeder Versuch im Takt | `ingestor/src/config.py` `oparl_max_retries`, `oparl_retry_backoff` |
| HTTP 404 | keine Wiederholung, kein Fehlversuch für den Schutzschalter | `ingestor/src/client/oparl_client.py` |
| HTTP 403 | keine Wiederholung; eine Vergleichsanfrage je Server und Lauf einer Quelle | wie oben |
| andere 4xx, auch 429 | keine Wiederholung dieser Anfrage | wie oben |
| 5 Serverfehler in Folge an einen Server | Quelle gilt als gestört (5xx-Serie) | `config.py` `oparl_server_error_series_threshold` |
| 5 Fehlversuche an einen Server im Lauf einer Quelle (Netzfehler, Zeitüberschreitung, 4xx außer 404, 5xx) | Schutzschalter: 60 s keine Anfragen an diesen Server; ein Abruf in dieser Zeit wartet einmal, bis der Schalter halb öffnet, und bricht erst ab, wenn er dann wieder offen ist (Issue #1523) | `config.py` `circuit_breaker_failure_threshold`, `circuit_breaker_recovery_timeout`, `circuit_breaker_half_open_wait` |
| 3 fehlgeschlagene Läufe einer Quelle in Folge | Pause 10 Minuten, je weiterem Fehlversuch doppelt so lang, höchstens 360 Minuten (10, 20, 40 … 360) | `ingestor/src/sync/orchestrator.py` `BACKOFF_*`, `source_backoff_until` |
| User-Agent gesperrt | Pause 60 Minuten; ist die Pause aus der Reihe darüber länger, gilt sie (ab dem 6. Fehlversuch in Folge 80, 160, 320, 360 Minuten) | `BACKOFF_MIN_MINUTES_BY_KIND` |
| 5xx-Serie oder robots.txt nicht erreichbar | Pause 30 Minuten; ab dem 5. Fehlversuch in Folge die längere Pause aus der Reihe (40, 80 … 360 Minuten) | wie oben |
| robots.txt sperrt | Pause 24 Stunden | wie oben |

Als fehlgeschlagen zählt ein Lauf, wenn die eingetragene Adresse oder die Kommunenliste nicht abrufbar ist (keine
Kommune gefunden; bricht erst eine Folgeseite der Kommunenliste ab, ist der Lauf nur unvollständig), wenn der Lauf
abbricht oder wenn ein Befund vorliegt: User-Agent-Sperre, 5xx-Serie oder ein Server, an den wegen seiner robots.txt
keine einzige Anfrage ging, weil sie sperrt oder nicht erreichbar ist
(`ingestor/src/sync/orchestrator.py`, `_apply_host_findings`; `ingestor/src/storage/database.py`,
`record_source_failure`). Andere Fehler in einzelnen Listen zählen nicht, auch nicht HTTP 429 oder
Zeitüberschreitungen: Der Lauf fragt die übrigen Listen weiter im Takt an, nur der Schutzschalter pausiert nach
fünf Fehlversuchen an einem Server 60 Sekunden. Einen `Retry-After`-Header werten wir nicht aus.

Bei OParl-Quellen setzt jeder Lauf, der Adresse und Kommunenliste erreicht und nicht abbricht, den Zähler der
Fehlversuche zurück (`update_source_sync_time`). Ein Befund in einem solchen Lauf zählt danach wieder als erster
Fehlversuch. Im Abgleich greifen die Pausen wegen User-Agent-Sperre, 5xx-Serie und robots.txt deshalb schon beim
ersten Befund; die längeren Pausen ab dem 5. bzw. 6. Fehlversuch treten nur ein, wenn Adresse oder Kommunenliste
mehrmals in Folge nicht abrufbar sind oder der Lauf mehrmals in Folge abbricht. Bei Quellen ohne OParl (Scraper)
setzt nur ein vollständiger Crawl den Zähler zurück (`ingestor/src/scrapers/runner.py`). Sperrt die robots.txt, ist
sie nicht erreichbar oder schlägt der Crawl aus einem anderen Grund fehl, bricht er ab und der Zähler steigt weiter;
dort werden die Pausen länger, und die Anwendung ruht nach drei solchen Läufen in Folge. Eine Sperre unseres
User-Agents umgehen wir nicht; wir versuchen es nur in den genannten Abständen wieder.

Die Pausen der Tabelle gelten für den Abgleich samt Texterkennung und für die Scraper. Die Abrufe der Anwendung
(Dokument-Cache, Vorschau, Löschabgleich, Personenfotos) ruhen erst bei drei fehlgeschlagenen Läufen in Folge im
obigen Sinn (`INSIGHT_SOURCE_BACKOFF_FAILURES`) und bis ein Lauf den Zähler wieder zurücksetzt. Bei OParl-Quellen
ruhen sie wegen einer User-Agent-Sperre oder 5xx-Serie also nur, wenn auch Adresse oder Kommunenliste betroffen sind
oder der Lauf abbricht. Eine Sperre per robots.txt beachten sie unabhängig davon bei jedem Abruf. Der getrennt betriebene OCR-Worker
`extract-daemon` richtet sich nur nach `file_downloads`, der robots.txt und dem [Abruffenster](#abruffenster), nicht
nach der Schonung und nicht danach, ob die Quelle abgeschaltet ist.

## Einstellungen je Quelle

Jede Quelle hat im Admin ein JSON-Feld `sync_config`. Ungültige Werte gelten als nicht gesetzt. Der Ingestor liest
es zu Beginn jedes Laufs der Quelle, die Texterkennung spätestens nach 5 Minuten
(`ingestor/src/extraction/extractor.py`, `SOURCE_OPTIONS_TTL_SECONDS`), die Anwendung bei jedem Abruf.

| Schlüssel | Bedeutung | Beispiel |
|---|---|---|
| `request_interval` | Abstand der Abrufe dieser Quelle in Sekunden, 1 bis 30; nur langsamer als der Standard, kleinere Werte gelten als 1 | `2.0` |
| `sync_schedule` | Takt der Quelle (siehe [Rhythmus](#rhythmus)): `workday_minutes`, `off_hours_minutes`, `weekend_minutes`, `meeting_minutes`, `idle_max_minutes`, `meeting_idle_max_minutes` (ganze Minuten von 5 bis 1440, kleinere gelten als 5), `workday_hours`, `meeting_hours` (`{"start": "07:00", "end": "19:00"}`, Beginn vor Ende am selben Tag), `meeting_days_before` (0 bis 7), `idle_runs` (0 bis 100, 0 = nie verlängern), `tz` | `{"weekend_minutes": 240}` |
| `sync_window` | Abruffenster für alle Abgleiche und die Texterkennung des Ingestors (Ortszeit, optional `tz`, siehe [Abruffenster](#abruffenster)) | `{"start": "23:00", "end": "01:00"}` |
| `full_sync_window` | Zeitfenster des Vollabgleichs (Ortszeit, optional `tz`); mit `sync_window` nur, soweit es darin liegt | `{"start": "00:00", "end": "06:00"}` |
| `full_sync_every_days` | Mindestabstand zwischen vollständigen Vollabgleichen in Tagen, ganze Zahl von 1 bis 365 | `7` |
| `full_sync_slices` | Vollabgleich nur in Zeitscheiben (siehe [Vollabgleich in Zeitscheiben](#vollabgleich-in-zeitscheiben)): `since` (Pflicht), `days` (1 bis 366, Standard 30), optional `lists` | `{"days": 30, "since": "2010-01-01"}` |
| `modified_since_margin_minutes` | Sicherheitsabstand des Änderungsfensters in Minuten, ganze Zahl von 0 bis 10080 | `60` |
| `loeschmarken_reife_stunden` | So viele Stunden gilt eine Löschmarke im Änderungsabgleich noch nicht (siehe [Löschmarken mit Reifezeit](#löschmarken-mit-reifezeit)), ganze Zahl von 1 bis 48; für ALLRIS 4 | `4` |
| `list_params` | Parameter für die erste Seite jeder Liste (nicht `modified_since`, Werte bis 100 Zeichen) | `{"size": 100}` |
| `carry_modified_since` | Quelle filtert, verliert den Filter aber in `links.next`; hebt einen Vermerk „filtert nicht“ für den Server auf, nicht den für einzelne Listen | `true` |
| `file_downloads` | `false`: keine Dateien dieser Quelle abrufen; nur ein ausdrückliches `false` schaltet ab. `"bei_bedarf"`: nichts vorab, die Vorschau holt und speichert ein Dokument, wenn eine Person es öffnet (erst setzen, wenn die Version mit #1582 läuft) | `false`, `"bei_bedarf"` |
| `download_headers` | zusätzliche Header für Datei-Downloads (z. B. `Referer`, `Cookie`, `User-Agent`) | `{"Referer": "https://rat.example.de/bi/"}` |
| `robots_override` | Ausnahme von der robots.txt, nur mit Freigabe und Vermerk | `{"scope": "files", "note": "Freigabe per E-Mail vom …"}` |
| `fetch_via` | Eigener Abholweg: Ein Dienst der Installation holt die Quelle ab, der Ingestor liest sie dort und fragt die Kommune nicht selbst (siehe [Eigener Abholweg](#eigener-abholweg)) | `"mein-dienst"` |
| `source_type`, `scraper` | Quelle ohne OParl-Schnittstelle, mit `scraper.rate_limit_seconds` (Standard 2, mindestens 1) | siehe [`SCRAPER_SOURCES.md`](SCRAPER_SOURCES.md) |
| `sessionnet_kalender` | Adresse des öffentlichen SessionNet-Frontends: Für Sitzungen, deren Gremium die OParl-Schnittstelle nicht herausgibt (HTTP 401), liest der Abgleich den Namen aus dem Monatskalender `si0040` (eine Seite je Monat, höchstens sechs Monate je Lauf für alle Kommunen der Quelle zusammen, Takt und robots.txt wie beim OParl-Abruf; Sitzungen ohne Eintrag oder mit unlesbarer Seite erst nach einem Tag erneut; `ingestor/src/sync/gremien_kalender.py`). Mit `sessionnet_kalender_endung` `"asp"` für ältere Installationen | `"https://www.stadt-muenster.de/sessionnet/sessionnetbi/"` |
| `beratungen_nachladen` | Abrufe je Lauf einer Kommune, mit denen der Abgleich Beratungen einzeln nachlädt, die Tagesordnungspunkte der Sitzungen von vor 14 bis in 60 Tagen nennen und die es nicht gibt, samt unbekannter Vorlage (Standard 60, `0` schaltet aus; Takt und robots.txt wie beim OParl-Abruf, nicht ladbare Beratungen erst nach einem Tag erneut; `ingestor/src/sync/beratungen_nachladen.py`, Issue #1523) | `0` |
| `luecken_nachladen` | Abrufe je Lauf einer Kommune, mit denen der Abgleich Sitzungen und Beratungen einzeln nachlädt, die der Bestand nennt und die ihm fehlen, weil die Liste der Quelle unvollständig ist (Vorlagen nennen ihre Sitzungen, Tagesordnungspunkte ihre Beratung; mit der Beratung kommt ihre unbekannte Vorlage). Der Reihe nach, der Stand steht je Kommune unter `luecken_nachladen_stand`; ist eine Runde durch, beginnt die nächste nach sieben Tagen. Eine Störung beendet das Nachladen für diesen Lauf. Standard 60, `0` schaltet aus, höhere Werte schließen große Lücken schneller; Takt und robots.txt wie beim OParl-Abruf (`ingestor/src/sync/luecken_nachladen.py`, Issue #2000) | `300` |
| `beratungen_per_titel` | Zuordnung über den Titel: Nennt ein Tagesordnungspunkt der Sitzungen von vor 14 bis in 60 Tagen keine Beratung und hat keine, ordnet der Abgleich ihm eine Beratung derselben Kommune ohne Sitzung und Punkt zu, deren Vorlage seinen Titel trägt (Groß- und Kleinschreibung und Leerraum egal, mindestens 10 Zeichen) und deren Gremium in der Sitzung tagt, wenn das in beide Richtungen eindeutig ist. Für ALLRIS, das Sitzung und Punkt einer Beratung erst nach der Sitzung nennt. Markiert (`agenda_item_inferred`); Angaben der Quelle haben Vorrang, überholte Zuordnungen nimmt der nächste Lauf zurück. Keine Abrufe (Standard an, `false` schaltet aus; `ingestor/src/sync/beratungen_per_titel.py`, Issue #1578) | `false` |
| `ersetzte_sitzungen` | Sitzungen, die die Quelle unter neuer Kennung weiterführt, ohne die alte als gelöscht zu melden (more! rubin auf gremien.info: nach dem Termin `…/meeting/ni_<alte Kennung>`, ebenso die Punkte): Nach den Listen markiert der Abgleich die alte Fassung samt Punkten wie einen Tombstone der Quelle (Grund `quelle_geloescht`, Ereignis, Suchindex), wenn die neue am selben Tag beginnt und die Quelle die alte zuletzt vor der neuen geändert hat. Work hängt seine Daten danach mit `WORK_RIS_RELINK` um. Keine Abrufe (Standard an, `false` schaltet aus; `ingestor/src/sync/ersetzte_sitzungen.py`, Issue #868) | `false` |
| `document_since`, `document_backfill` | Stichtag und Altbestand der Ablage (nur mit `TEXT_EXTRACTION_RUNNER=worker`) | siehe [`FILE_CACHE.md`](FILE_CACHE.md) |

Bedeutung der Schlüssel im Code: `ingestor/src/client/source_options.py`, `shared/mandari_oparl/pacing.py`,
`shared/mandari_oparl/robots.py`. Beispiel einer Quelle, die langsamer, seltener und nur nachts vollständig abgerufen
werden soll:

```json
{
  "request_interval": 2.0,
  "sync_schedule": {"workday_minutes": 30, "off_hours_minutes": 120, "weekend_minutes": 240},
  "full_sync_window": {"start": "22:00", "end": "05:00"},
  "full_sync_every_days": 7
}
```

Diese Schlüssel pflegt der Ingestor selbst (`ingestor/src/storage/database.py`); von Hand nur löschen, um einen
Befund zurückzusetzen:

| Schlüssel | Inhalt |
|---|---|
| `sync_state` | Takt der Quelle: nächster fälliger Lauf (`next_due`), Läufe ohne Änderung in Folge (`idle_runs`), Abstand und Art des Grundtakts (`interval_minutes`, `base_minutes`, `period`), letzter Lauf und seine Änderungen (`last_run`, `last_changes`), Beginn des letzten Vollabgleichs (`full_attempted`), Grund für einen späteren nächsten Lauf (`reason`, `abruffenster`); Zeitpunkte in UTC. Löschen macht die Quelle sofort fällig und erlaubt einen Vollabgleich im laufenden Fenster |
| `body_sync_started` | Beginn des letzten vollständig erfolgreichen Abgleichs je Kommune (UTC), Anfang des Änderungsfensters; nach nicht gespeicherten Objekten höchstens deren ältestes `modified`. Löschen setzt das Änderungsfenster auf sieben Tage zurück |
| `unstored_holds` | Nicht gespeicherte Objekte, die das Änderungsfenster halten oder zurückgestellt sind, je Kommune (Kennung der Kommune → Kennung des Objekts → `type`, erster Lauf ohne Speichern `since`, letzter `seen`, Läufe `runs`, zurückgestellt seit `deferred`; Zeitpunkte UTC). Zurückgestellte bleiben 30 Tage nach dem letzten Lauf vermerkt, der sie nicht speichern konnte. Löschen setzt die Zählung zurück: Objekte, die ein Lauf erneut liefert, halten das Fenster wieder, bis sie erneut zurückgestellt sind. `body_sync_started` bleibt dabei stehen; Objekte, die schon vor dem Fenster liegen, prüft erst der nächste Vollabgleich wieder |
| `timed_lists` | Listen, deren `modified` nachweislich eine Uhrzeit trägt, mit dem Zeitpunkt des Nachweises (Adresse → Zeitpunkt UTC); nur sie bekommen das kurze Fenster. Löschen lässt die Listen ab Tagesbeginn laufen, bis ein Lauf die Uhrzeit wieder nachweist |
| `missing_lists` | Optionale Listen, die es bei der Quelle nicht gibt, und Listen, die sie nicht freigibt (HTTP 403 für alle), mit Zeitpunkt der letzten Prüfung und Grund (Adresse → `checked_at` UTC, `reason`; ältere Einträge Adresse → Zeitpunkt UTC). Löschen lässt den nächsten Lauf die Listen wieder anfragen |
| `slow_lists` | Optionale Listen, die nach Zeitüberschreitungen ausgesetzt sind: Zeitüberschreitungen in Folge (`failures`), ausgesetzt bis (`until`), eigener Fensteranfang (`since`), Grund (`reason`); Zeitpunkte in UTC. Löschen beendet die Aussetzung; die Liste läuft dann wieder mit dem Fenster der Kommune. Das ist während der Aussetzung weitergerückt: Änderungen ab `since` bis zum Fenster der Kommune holen inkrementelle Läufe dann nicht mehr nach, erst der nächste Vollabgleich der Quelle. Besser `until` auf einen vergangenen Zeitpunkt setzen: Dann holt der nächste Lauf die Liste ab `since` nach |
| `full_sync_progress` | Fortschritt des Vollabgleichs in Zeitscheiben: je Liste der Beginn der nächsten Scheibe (Adresse → Zeitpunkt UTC). Löschen lässt den nächsten Vollabgleich wieder bei `since` beginnen |
| `full_sync_slice_page` | Fortsetzung innerhalb einer abgebrochenen Zeitscheibe: je Liste Grenzen der Scheibe (`since`, `until`), zuletzt ganz gelesene Seite (`page`) mit ihren Kennungen (`ids`) und Zeitpunkt des Abbruchs (`at`, UTC). Gilt 14 Tage und nur für genau diese Scheibe. Löschen lässt die Scheibe wieder ganz lesen |
| `full_sync_resume` | Fortsetzung eines am Fensterende abgebrochenen Vollabgleichs ohne Zeitscheiben: je Liste die zuletzt ganz gelesene Seite (`page`) mit ihren Kennungen (`ids`) oder „im Durchgang ganz gelesen“ (`done`), jeweils mit dem Beginn des ersten Laufs der Liste im Durchgang (`at`, UTC). Einträge gelten 14 Tage. Löschen lässt den nächsten Vollabgleich alle Listen wieder ganz lesen |
| `full_sync_filter_ignored` | Befund „Server ignoriert den Filter einer Zeitscheibe“ (`checked_at`, `list`, `detail`). Solange er jünger als 30 Tage ist, läuft der Vollabgleich nur als Änderungsabgleich; Löschen lässt den nächsten Vollabgleich die Zeitscheiben wieder versuchen |
| `unfiltered_lists` | Listen, die `modified_since` ablehnen oder nur gefiltert nicht finden, mit Grund und letzter Prüfung (Adresse → `reason`, `checked_at` UTC). Sie laufen ohne Filter, die übrigen Listen der Quelle mit; nach einem Tag fragt der nächste Lauf wieder mit Filter. Löschen lässt den nächsten Lauf die Listen gleich wieder mit Filter anfragen |
| `unfiltered_hosts` | Server, auf denen die Quelle den Filter nachweislich ganz ignoriert (Host → `reason`, `checked_at` UTC); gilt nur für diese Quelle und nicht mit `carry_modified_since`. Löschen lässt den nächsten Lauf wieder mit Filter anfragen; ignoriert der Server ihn weiter, steht er danach wieder hier |
| `modified_since_unsupported_hosts` | Bisheriger Befund je Server über alle Quellen (bis Issue #1041). Übernimmt der Ingestor beim nächsten Lauf der Quelle und löscht den Schlüssel |
| `modified_since_check` | Ergebnis der letzten Prüfung des Filters (`checked_at`, `host`, `result`) |
| `scraper_state` | Zustand der Scraper |
| `probe` | Ergebnis von `probe-ris --store` |

Weitere Schlüssel wie `events_enabled`, `id_address`, `id_base`, `id_rules`, `session_tenant` oder `portal_state`
betreffen nicht den Abruf.

## Einstellungen per Umgebungsvariable

Ingestor (`ingestor/src/config.py`; Groß- und Kleinschreibung egal):

| Variable | Standard | Wirkung |
|---|---|---|
| `INGESTOR_REQUEST_INTERVAL` | `1.0` | Abstand je Server in Sekunden; `0` = Drossel aus (nur Tests und Notfälle) |
| `INGESTOR_HOST_MAX_CONCURRENT` | `2` | offene Anfragen je Server und Prozess; `0` = ohne Grenze |
| `INGESTOR_MODIFIED_SINCE_MARGIN_MINUTES` | `120` | Sicherheitsabstand des Änderungsfensters |
| `INGESTOR_USER_AGENT` (älter: `SCRAPER_USER_AGENT`) | siehe [Kennung](#kennung) | User-Agent des Ingestors (Abgleich, Scraper, Texterkennung, Sondierung) |
| `INGESTOR_OPARL_MAX_RESPONSE_MB` | `64` | höchstens so viele MiB liest der Ingestor entpackt je Antwort einer Quelle (OParl-JSON, HTML-Seiten); eine größere Antwort zählt als Abruffehler |
| `OPARL_REQUEST_TIMEOUT` | `60` | Zeitgrenze in Sekunden je Verbindungsaufbau und Lesevorgang |
| `OPARL_MAX_RETRIES`, `OPARL_RETRY_BACKOFF` | `3`, `2.0` | Versuche bei Netzfehler und 5xx; Pausen `OPARL_RETRY_BACKOFF` hoch 0, 1, … Sekunden |
| `OPARL_UA_PROBE_ENABLED` | `true` | Vergleichsanfrage nach HTTP 403 (Abgleich und `probe-ris`) |
| `OPARL_SERVER_ERROR_SERIES_THRESHOLD` | `5` | Serverfehler in Folge bis zur 5xx-Serie |
| `CIRCUIT_BREAKER_FAILURE_THRESHOLD`, `CIRCUIT_BREAKER_RECOVERY_TIMEOUT` | `5`, `60` | Schutzschalter je Server |
| `CIRCUIT_BREAKER_HALF_OPEN_WAIT` | `90` | so viele Sekunden wartet ein Abruf bei offenem Schutzschalter höchstens einmal auf „halb offen“; `0` = sofort abbrechen |
| `INGESTOR_SYNC_POOL_SIZE` | `4` | Quellen gleichzeitig im Daemon, je Quelle ein Lauf; Vollabgleiche auf höchstens allen Plätzen bis auf einen |
| `INGESTOR_SYNC_RUN_DEADLINE_MINUTES`, `INGESTOR_SYNC_FULL_DEADLINE_MINUTES` | `180`, `1440` | Gesamtfrist je Lauf im Daemon (Änderungsabgleich, Vollabgleich) in Minuten; danach endet der Lauf, zählt als Fehlversuch der Quelle und gibt seinen Platz frei. `0` schaltet ab |
| `INGESTOR_MODULES` | leer | Module der Installation, die einen eigenen Abholweg anmelden (Kommaliste importierbarer Python-Module, siehe [Eigener Abholweg](#eigener-abholweg)) |
| `INGESTOR_DATENABGLEICH` | `true` | Täglicher Datenabgleich je Quelle im Daemon (`totalElements` der Hauptlisten gegen den Bestand, Issue #1525); `false` schaltet ihn ab, der Befehl `datenabgleich` bleibt |
| `SYNC_BODY_CONCURRENCY`, `SYNC_ENTITY_CONCURRENCY` | `2`, `2` | Kommunen je Quelle und Listen je Kommune gleichzeitig |
| `SYNC_SOURCE_CONCURRENCY` | `2` | Quellen gleichzeitig bei `sync --all` (nicht im Daemon) |
| `TEXT_EXTRACTION_ENABLED` | `true` | Texterkennung im Abgleich |
| `TEXT_EXTRACTION_BATCH_SIZE`, `TEXT_EXTRACTION_CONCURRENCY`, `TEXT_EXTRACTION_MAX_SIZE_MB` | `500`, `4`, `50` | Dateien je Kommune und Lauf, gleichzeitig, Größe |
| `TEXT_EXTRACTION_RUNNER` | `ingestor` | `worker`: Ingestor lädt keine Dateien |
| `REDIS_URL` | `redis://localhost:6379` | gemeinsamer Takt je Server |

Daemon (Argumente von `python -m src.main daemon`, in `docker-compose.yml` aus der `.env`): `--interval`
(`INGESTOR_INTERVAL`, Grundtakt werktags 07–19 Uhr), `--full-sync-hour` (`INGESTOR_FULL_SYNC_HOUR`, Beginn des
Standardfensters für Vollabgleiche), `--concurrent` (`INGESTOR_CONCURRENT`, Abrufplätze je Quelle; je Server gilt
trotzdem `INGESTOR_HOST_MAX_CONCURRENT`), `--pool` (Standard `INGESTOR_SYNC_POOL_SIZE`). Der Dienst `ingestor` in
`docker-compose.yml` reicht jede Variable dieser Tabelle aus der `.env` durch (nur diese, keine Schlüssel der Anwendung) und setzt die Speichergrenze des Dienstes über `INGESTOR_MEM_LIMIT` (Standard
`512m`).

Anwendung (`mandari/mandari/settings.py`):

| Variable | Standard | Wirkung |
|---|---|---|
| `RIS_REQUEST_INTERVAL` | `1.0` | Abstand je Server in Sekunden; `0` = Drossel aus (nur Tests und Notfälle) |
| `FILE_PROXY_PACE_MAX_WAIT_SECONDS` | `5` | höchste Wartezeit der Vorschau insgesamt: auf Abrufplatz, robots.txt und Takt, Weiterleitungen eingeschlossen |
| `FILE_CACHE_MAX_MB` | `80` | größte Datei für die Ablage |
| `DOCUMENT_FETCH_MAX_QUEUED` | `200` | Abrufe je Quelle und Lauf des Dokument-Caches |
| `INSIGHT_SOURCE_BACKOFF_FAILURES` | `3` | ab so vielen fehlgeschlagenen Läufen in Folge ruhen Dokument-Cache, Vorschau, Löschabgleich und Personenfotos für die Quelle |
| `INSIGHT_FETCH_ALLOW_PRIVATE_NETWORKS` | `false` | Dokumentabrufe auch an private Adressen (RIS im eigenen Netz) |

Unter Docker Compose erreichen einen Dienst nur die Variablen, die `docker-compose.yml` in seinem Abschnitt
`environment` nennt. Die übrigen Variablen der Tabellen tragen Sie dort oder in einer zusätzlichen Compose-Datei
nach. Im Helm-Chart: `ingestor.extraEnv` bzw. `app.extraEnv`.

## Für Selbstbetreiber

- Ihre Abrufe kommen von Ihrem Server, mit Ihrer Verantwortung gegenüber den Betreibern der Quellen.
- Setzen Sie `INGESTOR_USER_AGENT` auf eine Kennung mit Ihrer Kontaktadresse, etwa
  `mandari-ingestor/0.1.0 (+https://ris.example.de/abruf/; it@example.de)`. Unter Docker Compose gehört die
  Variable in den Abschnitt `environment` des Dienstes `ingestor`, im Helm-Chart in `ingestor.extraEnv`; ein
  Eintrag nur in der `.env` wirkt nicht. Regeln der robots.txt für `mandari-ingestor` gelten weiter, weil mandari
  dieses Token immer zusätzlich prüft.
- Die Sync-Aktionen im Admin gehen nur an den Daemon des Ingestors (siehe [Rhythmus](#rhythmus)); die Anwendung
  gleicht seit Issue [#554](https://github.com/mandariOSS/mandari/issues/554) selbst nicht mehr ab.
  Abrufvariablen des Ingestors wie `INGESTOR_USER_AGENT` wirken deshalb nur im Dienst `ingestor`; für den Abgleich
  müssen sie nicht mehr zusätzlich in `x-app-environment` bzw. `app.extraEnv` stehen.
- Die Abrufe der Anwendung (Dokument-Cache, Vorschau, Löschabgleich, Personenfotos, Quellenanlage, Live-Übertragung
  und Geodienste) melden sich mit der festen Kennung
  `mandari-ingestor (+https://mandari.de/ingestor/; support@mandari.de)`. Eine Umgebungsvariable dafür gibt es nicht;
  abweichend nur je Quelle über `sync_config["download_headers"]` (nicht für Quellenanlage, Live-Übertragung und
  Geodienste).
- Das ältere Kommando `manage.py sync_daemon` der Anwendung samt Sync-Einstellung im Admin (`SyncConfig`,
  `SYNC_INTERVAL_MINUTES`, `SYNC_FULL_HOUR`) gibt es seit Issue
  [#554](https://github.com/mandariOSS/mandari/issues/554) nicht mehr; Docker Compose und das Helm-Chart starteten es
  nie. Abgeglichen wird nur im Daemon des Ingestors.
- Den gemeinsamen Takt über alle Prozesse gibt es nur mit Redis, das Ingestor und Anwendung beide erreichen.
- Liegt ein RIS im eigenen Netz, braucht die Anwendung `INSIGHT_FETCH_ALLOW_PRIVATE_NETWORKS=true`.

## Andere Abrufe

Diese Abrufe gehen nicht an Ratsinformationssysteme. Sie melden sich mit derselben Kennung,
`mandari-ingestor (+https://mandari.de/ingestor/; support@mandari.de)`, und halten einen eigenen Takt je Server ein
(`mandari/insight_core/services/dienste.py`, `ABSTAND`), vor jeder Anfrage und vor jeder Weiterleitung. Der Takt
nutzt denselben Zeitstempel in Redis wie die Abrufe bei Ratsinformationssystemen: Liegt ein Dienst auf dem Server
eines RIS, etwa das Geoportal einer Kommune, teilen sich beide den Takt. Hat eine registrierte Quelle (auch eine
inaktive) auf demselben Hostnamen einen größeren Abstand (`request_interval`), halten Live-Übertragung und Geoportale
diesen ebenfalls ein (`dienste.NEBEN_RIS`, `quellen_takte`); ein neuer Abstand wirkt dort spätestens nach fünf
Minuten (`QUELLEN_TAKTE_SEKUNDEN`). Ohne Redis drosselt jeder Prozess für sich.

Eine robots.txt werten diese Abrufe nicht aus, auch nicht bei Geoportalen von Kommunen: Sie durchsuchen keine
Seiten, sondern fragen Schnittstellen ab; es gelten die Nutzungsregeln des jeweiligen Dienstes. Eine Gruppe für
`mandari-ingestor` in der robots.txt eines Geoportals stoppt den täglichen Abruf der Umringe also nicht. Wer ihn
nicht möchte, schreibt uns; wir schalten die Quelle dann ab (Umring-Quelle im Admin, „Aktiv“,
`PlanBoundarySource.is_active`).

| Abruf | Ziel | Abstand je Server | Wann | Fundstelle |
|---|---|---|---|---|
| Live-Übertragung | Streaming-Anbieter (3Q, HLS-Server) | 1 s; ein größerer Abstand einer registrierten Quelle auf dem Server gilt | nur mit `LIVE_UEBERTRAGUNG_AKTIV`: Status einmal je Minute rund um Sitzungen (ab 45 Minuten vor bis längstens 10 Stunden nach ihrem Beginn; nach dem Ende einer Übertragung noch höchstens 3 Stunden, ohne Beginn einer Übertragung bis 3 Stunden nach dem Beginn der Sitzung; `mandari/hub/live/services.py`, `VORLAUF`, `FENSTER`, `WIEDERAUFNAHME`, `NICHT_UEBERTRAGEN_NACH`); während einer Übertragung ein Einzelbild im Takt der Quelle (Standard 10 Sekunden, 5 bis 60), je Einzelbild 2 bis 4 Anfragen | `mandari/hub/live/anbieter/http.py`, `dienste.LIVE` |
| Umringe von Bebauungsplänen | Geoportale von Kommunen und Land (WFS, OGC API – Features) | 1 s; ein größerer Abstand einer registrierten Quelle auf dem Server gilt; dazu 1 s Pause zwischen zwei Seiten | täglich um 04:50 (`sync_plan_boundaries`) | `mandari/insight_core/services/plan_boundaries.py`, `dienste.GEOPORTAL` |
| Nominatim (OpenStreetMap) | `nominatim.openstreetmap.org` | 1 s (Nutzungsregeln: höchstens eine Anfrage je Sekunde) | Geodaten einer Kommune von Hand (`fetch_osm_geodata`, `resolve_body_geodata`); Ersatz in der Georeferenzierung von Vorgängen, wenn Photon nichts findet | `fetch_osm_geodata.py`, `georeferencing.py`, `dienste.NOMINATIM` |
| Overpass (OpenStreetMap) | `overpass-api.de`, Ersatz `overpass.kumi.systems` | 1 s | Straßen, Adressen und Grenzen von Hand (`import_streets`, `resolve_body_geodata`) | `mandari/insight_core/services/overpass.py`, `dienste.OVERPASS` |
| Photon | `photon.komoot.io` (`PHOTON_API_URL`) | 1 s; in der Adresssuche höchstens 2 s Wartezeit, sonst keine Vorschläge | Georeferenzierung von Vorgängen für Orte, die das eigene Straßenverzeichnis nicht kennt; Adresssuche nur ohne eigenes Straßenverzeichnis | `georeferencing.py`, `neighborhood.py`, `dienste.PHOTON` |
| Kartenkacheln | `tile.openstreetmap.org` | 0,05 s (bis zu 20 Kacheln je Sekunde); höchstens 5 s Wartezeit, sonst HTTP 503 mit `Retry-After: 5` | nur Kacheln, die nicht im eigenen Zwischenspeicher liegen; dazu je Besucher-Adresse höchstens 300 und insgesamt 1200 Abrufe je Minute | `mandari/insight_core/views/maps.py`, `dienste.KACHELN` |
| Kacheln vorab laden | `tile.openstreetmap.org` | 0,5 s | nur von Hand (`prefetch_tiles`) | `prefetch_tiles.py`, `dienste.KACHELN_VORAB` |
| Vorschlag für ein Kommunenportal | Website der Kommune | 1 s, höchstens zwölf Anfragen samt Weiterleitungen (Startseite, sechs Stylesheets, zwei Bilder) | nur von Hand im Admin („Vorschlag holen“, [KOMMUNENPORTAL.md](KOMMUNENPORTAL.md)) | `mandari/insight_core/services/designvorschlag.py` |

`DIENSTE_DROSSEL` schaltet den Takt dieser Abrufe ab; die Einstellung gibt es nur im Code für Tests
(`mandari/mandari/settings_test.py`), nicht als Umgebungsvariable.
