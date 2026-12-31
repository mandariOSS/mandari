# Betriebsmonitor (Admin)

Der Betriebsmonitor macht Ausfälle sichtbar, die vorher still blieben — etwa eine OParl-Quelle, die über
Monate nur noch HTTP 403 lieferte, ohne dass es jemand bemerkte.

## Wo

- **Admin-Dashboard** (`/admin/`): Panel „Betriebsstatus“ ganz oben mit Gesamtstatus, kritischen
  Quellen und Handlungsbedarf.
- **Betriebsmonitor** (`/admin/monitoring/`, Sidebar „Sync & Quellen“): alle Quellen mit Bewertung,
  Systemchecks (Datenbank, Cache, Elasticsearch, Ingestor-Daemon, Sync-Läufe 24 h), Handlungsbedarf,
  letzte Sync-Läufe.
- **OParl-Quellen-Liste**: Spalte „Gesundheit“, Filter nach Status, Felder *Letzter Fehler*,
  *Fehlversuche in Folge*, *Alarm gesendet am*.
- **Insight-Portal**: Ist die Quelle einer Kommune länger als die kritische Schwelle nicht
  synchronisiert, sehen Besucher:innen einen Hinweis „Datenstand: TT.MM.JJJJ“. Kennt der Betrieb den
  Grund – etwa weil die Kommune ihre OParl-Schnittstelle abgeschaltet hat –, trägt er ihn im Admin
  unter *Kommunen → Anzeige im Frontend → Hinweis im Bürgerportal* ein. Der Text erscheint auf
  Einstieg und Listenseiten der Kommune und ersetzt den automatischen Datenstand-Hinweis;
  leer heißt kein Hinweis.

## Bewertung einer Quelle

| Status | Bedingung |
|--------|-----------|
| OK | letzter erfolgreicher Sync jünger als `INSIGHT_SOURCE_STALE_WARNING_HOURS` (Standard 48 h) |
| Warnung | älter als Warnschwelle **oder** letzter Versuch fehlgeschlagen |
| Kritisch | älter als `INSIGHT_SOURCE_STALE_CRITICAL_DAYS` (Standard 7 Tage) **oder** ≥ 3 Fehlversuche in Folge **oder** seit > 7 Tagen angelegt und nie synchronisiert **oder** Fehlerklasse „User-Agent gesperrt“ / „5xx-Serie“ **oder** eine Kommune im [Datenabgleich](#datenabgleich-mit-den-kommunen) kritisch (auffällig: Warnung) |
| Inaktiv | `is_active = false` — erscheint nur im Admin-Filter der Quellenliste, nicht im Betriebsmonitor |

Der **Ingestor** schreibt bei jedem fehlgeschlagenen Versuch `last_error`, `last_error_at` und
zählt `consecutive_failures` hoch (`storage.record_source_failure`); ein erfolgreicher Sync setzt
die Werte zurück. So ist der konkrete Grund (z. B. `HTTP 403`) direkt im Admin sichtbar.

Ab `INSIGHT_SOURCE_BACKOFF_FAILURES` (Standard 3) Fehlversuchen greift die **Quellen-Schonung**:
Dokument-Cache und Datei-Proxy pausieren für diese Quelle, der Ingestor verdoppelt den Abstand
zwischen den Versuchen bis auf 6 Stunden (siehe `docs/FILE_CACHE.md`).

### Sperren und 5xx-Serien (Fehlerklassen)

Drei Störungsbilder erkennt der Ingestor selbst und ordnet sie einer **Fehlerklasse**
(`last_error_kind`) zu; der Betriebsmonitor zeigt dazu Grund und Handlungsempfehlung, die
Alarmmail nennt beides (Issue #123):

| Fehlerklasse | Erkennung | Was der Ingestor tut |
|---|---|---|
| `ua_blocked` — „User-Agent gesperrt“ | Ein Endpunkt antwortet mit HTTP 403. Der Client stellt daraufhin **genau eine** Vergleichsanfrage mit neutralem Client-Header (`python-httpx/<Version>`) an die Adresse, die 403 geliefert hat, ohne einer Weiterleitung zu folgen. Kommt darauf eine erfolgreiche Antwort (2xx), filtert die Quelle gezielt auf unseren User-Agent. Eine Weiterleitung (3xx) ist kein Befund: Was am Ziel käme, bleibt offen; der Fehlertext nennt Status und Ziel (ohne Query-String) mit dem Vermerk „Sperre unklar“. | Befund mit Zeitstempel in Sync-Log und Quellenstatus; die Quelle wird ab dem ersten Befund geschont (frühestens nach 60 Minuten wieder, danach wachsend bis 6 Stunden). Der Regelbetrieb läuft weiter mit unserem User-Agent — **keine Umgehung**. |
| `robots_blocked` — „robots.txt sperrt“ | Die robots.txt des Hosts verbietet unserem User-Agent den Abruf (RFC 9309, alle Quellen seit #793; Scraper seit #116). Als Befund der Quelle zählt nur eine vollständige Sperre; einzelne gesperrte Listen stehen im Sync-Log. | Kein Crawl, keine Umgehung. Fehlerklasse mit Grund und Empfehlung an der Quelle; Schonung mit täglicher Nachprüfung (robots.txt ändert sich selten). Handlungsempfehlung: Betreiber um Freigabe unseres User-Agents in der robots.txt oder um die OParl-Schnittstelle bitten (Textvorschlag unten, sinngemäß). |
| `server_error_series` — „5xx-Serie“ | Ab `OPARL_SERVER_ERROR_SERIES_THRESHOLD` (Standard 5) aufeinanderfolgenden 5xx-Antworten je Host. | Sync-Warnung mit Statistik (Anzahl, Zeitraum, letzte Statuscodes, **betroffene Objektlisten**) statt stiller Lücke; Schonung ab dem ersten Befund (frühestens nach 30 Minuten). Eine erfolgreiche Antwort beendet die Serie. |

Die Statistik steht im Feld *Letzter Fehler* der Quelle und in den Details des Sync-Protokolls
(`error_kind`, `host_findings`). Nicht abrufbare Objektlisten (etwa die Sitzungsliste einer
Kommune) tauchen seit #123 als Fehler des Laufs auf, auch wenn der Rest der Quelle durchkam.

Eine Quelle schreibt nur Objekte ihrer eigenen Kommunen (Kommune → `oparl_bodies.source_id`). Liefert sie
eine Kennung, die im Bestand unter einer Kommune einer anderen Quelle steht, bleibt das Objekt unverändert:
kein Upsert, keine Löschmarkierung, kein Verweis darauf. Die Details des Sync-Protokolls zählen solche
Kennungen je Art unter `foreign` (etwa `paper`, `paper (Löschung)`, `meeting (Verweis)`,
`consultation (Verweis)`), das Log des Ingestors nennt die ersten fünf je Art. Nennt das Body-Objekt einer
Quelle die Kennung einer Kommune, die zu einer anderen Quelle gehört, bricht ihr Abgleich mit einem Fehler im
Sync-Protokoll ab. Die Anwendung verbindet Beratungen nur mit Sitzungen und Tagesordnungspunkten derselben
Quelle (`hub/ris/selectors.py`).

Verweise, die sich im Bestand nicht auflösen lassen, zählen die Details des Sync-Protokolls je Art unter
`unresolved` (Issue #1441): `meeting.organization` für Gremien, die eine Sitzung nennt, die die Quelle aber nicht
ausgibt (gesperrt, HTTP 401) oder die einer anderen Quelle gehören, `membership.person` und
`membership.organization` für Mitgliedschaften ohne Person bzw. Gremium im Bestand. Die Sitzung bleibt
gespeichert und behält den Verweis in den Rohdaten (die Ausgabe kennzeichnet sie mit
`mandari:organizationNotPublished`); eine solche Mitgliedschaft wird nicht gespeichert. Gezählt wird je
geschriebenem Objekt eines Laufs. Eine dauerhaft hohe Zahl zeigt, dass die Quelle Objekte nennt, die sie nicht
veröffentlicht, und ist ein Hinweis an die Kommune, kein Fehler des Abgleichs.

Gehört eine Kommune tatsächlich zu der Quelle, die sie abgleicht (etwa nach einer doppelt angelegten Quelle),
wird sie im Admin bei der Kommune der richtigen Quelle zugeordnet; ihre Objekte folgen ihr. Vorher prüfen,
welche Quelle die Objekte der Kommune bisher geschrieben hat (Sync-Protokolle beider Quellen, Adressen der
Objekte), und nur umhängen, wenn beide Quellen dasselbe Ratsinformationssystem sind.

Ist ein Wert mit dem Betreiber vereinbart, lässt sich der User-Agent **je Quelle** im Admin
setzen (Feld *User-Agent*, leer = Standard). Den Standard beschreibt
[ABRUFREGELN.md, „Kennung“](ABRUFREGELN.md#kennung). Die Vergleichsanfrage lässt sich mit
`OPARL_UA_PROBE_ENABLED=false` abschalten.

Häufiger Grund sind Wortfilter: Manche Server sperren Wörter wie „crawler“ oder „bot“ im User-Agent.
Bis Oktober 2026 hieß unsere Infoseite `https://mandari.de/crawler/` und stand so seit #795 im
User-Agent; mindestens ein Ratsinformationssystem antwortete deshalb mit 403. Seit #1061 heißt sie
`https://mandari.de/ingestor/` (die alte Adresse leitet weiter), und der Standard-User-Agent enthält
das Wort „crawler“ nicht mehr. Ein Test sichert das ab.

Handlungsempfehlung bei „User-Agent gesperrt“: den Betreiber ansprechen. Neutraler Textvorschlag
(Angaben in spitzen Klammern ersetzen):

> Sehr geehrte Damen und Herren,
>
> wir betreiben mit mandari (https://mandari.de) eine offene Plattform, die Ratsinformationen
> über die OParl-Schnittstelle Ihres Ratsinformationssystems bereitstellt. Seit dem <Datum>
> beantwortet Ihr System unsere Abrufe unter <URL des OParl-Endpunkts> mit HTTP 403, während
> derselbe Abruf mit anderen Clients funktioniert. Wir vermuten daher eine Regel, die auf
> unseren User-Agent „<User-Agent>“ reagiert.
>
> Unsere Abrufe sind bewusst sparsam (kleine Parallelität, Pausen zwischen Anfragen,
> Abruf nur geänderter Objekte); den Abstand passen wir gern an Ihre Vorgaben an. Könnten Sie
> unseren User-Agent freischalten oder uns mitteilen, unter welcher Kennung wir die
> Schnittstelle abrufen dürfen? Für Rückfragen erreichen Sie uns unter support@mandari.de.
>
> Mit freundlichen Grüßen
> <Name>, mandari

### robots.txt: Regeln, Ausnahmen, Bericht

Jeder automatische Abruf prüft vorher die robots.txt des Hosts nach RFC 9309 (`mandari_oparl.robots`):
OParl-Schnittstelle und HTML-Seiten im Ingestor, Dateien in Textextraktion, Dokument-Cache, Vorschau,
Löschabgleich und bei Personenfotos, dazu RIS-Sondierung (`probe-ris`) und `manage.py add_oparl_source`.
Platzhalter (`*`, `$`) gelten, die längste passende Regel entscheidet. `Disallow: /*.pdf$` sperrt also nur
Dokumente; die Schnittstelle bleibt erreichbar. Eine fehlende robots.txt (4xx) erlaubt alles. Die Datei liegt
24 Stunden im Zwischenspeicher, je Host und User-Agent; geprüft wird mit dem User-Agent, mit dem auch abgerufen
wird (Quelle bzw. `download_headers`).

Maßgeblich ist die Gruppe für unser Produkt-Token `mandari-ingestor` (bei einem abweichenden User-Agent der
Quelle zusätzlich dessen Token), sonst `*`. Gruppen für unsere früheren Kennungen `mandari-file-cache` und
`mandari` gelten zusätzlich, wenn es sie gibt, und können nur sperren. Weiterleitungen folgen alle Abrufe selbst
(Issue #1027): Vor jeder Weiterleitung prüfen sie die robots.txt des Ziel-Hosts und reservieren einen Zeitpunkt
in der Drossel je Host; ein gesperrtes Ziel wird nicht angefragt und zählt wie eine gesperrte Adresse. Höchstens
fünf Weiterleitungen je Abruf, auch für die robots.txt selbst. Die Drossel zählt je Hostname: Port und
Schreibweise ergeben keinen eigenen Takt.

**Nicht erreichbar ist keine Sperre.** Liefert `/robots.txt` 5xx, 408, 429 oder einen Netzfehler, gilt die
letzte gültige Fassung. Gibt es keine, stellen wir den Abruf zurück und fragen nach 15 Minuten erneut. Der
Ingestor wertet das als Störung (`server_error_series`, kurze Schonung), nicht als `robots_blocked`.
Textextraktion, Dokument-Cache und Personenfotos lassen die Dateien in der Warteschlange, statt sie zu
überspringen.

- **Bericht:** `manage.py robots_report` (`--nur-gesperrte`, `--json`, `--refresh`) nennt je Quelle
  Schnittstelle und Datei-Hosts, die entscheidende Regel und eingetragene Ausnahmen. Die robots.txt wird
  immer ausgewertet: Quellen, die wir per Ausnahme gegen die robots.txt laden, stehen als `[AUSNAHME]`
  („gesperrt (Disallow: …), Ausnahme aktiv“) mit auf der Liste, im JSON mit `robots_sperrt`. Das ist die
  Liste der gesperrten Quellen für Freigabe-Anfragen.
- **Ausnahme nur mit Freigabe der Stelle:** `manage.py robots_override <quelle> --scope files --note "…"`
  (`api`, `files` oder `all`). Ohne Vermerk (wer hat wann was freigegeben, Stand der Anfrage) wirkt
  die Ausnahme nicht. Das Setzen reiht übersprungene Dateien neu ein; `--entfernen` hebt sie auf.
- **Nach geänderter robots.txt:** `manage.py robots_report --refresh --requeue` reiht übersprungene
  Dateien der Quellen neu ein, deren Dateien jetzt erlaubt sind.

Der User-Agent nennt Infoseite und Kontakt (`mandari-ingestor/<Version> (+https://mandari.de/ingestor/;
support@mandari.de)`). Quellen, die ein Wort unserer Kennung im User-Agent filtern (#123), bekommen im
Admin einen User-Agent je Quelle.

## CSP-Verstoßmeldungen

Die Anwendung erzwingt ihre Policy ab Werk (#172, #1948); der Browser blockiert Verstöße und meldet sie an
`/csp-report/`. Stört das eine Seite, geht die Policy mit `CSP_ERZWINGEN=false` (`.env`, danach `docker compose up -d`)
nur noch als Report-Only hinaus, bis die Ursache behoben ist. Der Endpunkt gehört zur Anwendung, nicht zur Website: In der Caddy-Konfiguration muss der Pfad in der App-Pfadliste
stehen (`Caddyfile`, Matcher `@mandari`), sonst landen die Meldungen auf der Marketing-
Website (403). Auswertung: `journalctl CONTAINER_NAME=mandari | grep CSP-Verstoß` und die
Metrik `mandari_csp_violations_total{directive}`; Limit 60 Meldungen je Adresse und Minute.

### Scraper-Quellen: Parse-Quote und Zufluss (Pilot #53)

Für Quellen mit `source_type: scraper:*` bewertet der Betriebsmonitor zusätzlich den letzten
Lauf (`sync_config.scraper_state.last_run`, vom Ingestor nach jedem Lauf abgelegt):

| Befund | Schwelle | Status |
|---|---|---|
| Parse-Quote unter der Pilot-Schwelle | `INSIGHT_SCRAPER_QUOTA_WARN` (Standard 0,95), ab 5 Detailseiten | Warnung |
| Parse-Quote eingebrochen | `INSIGHT_SCRAPER_QUOTA_CRITICAL` (Standard 0,80) | Kritisch – typisch für ein Frontend-Redesign der Instanz (Parser-Bruch) |
| Voll-Lauf ohne gespeicherte oder erkannte Entitäten | – | Warnung (robots, Sperren, Kalenderfenster prüfen) |

Die Befunde erscheinen mit Empfehlung im Betriebsmonitor und in der Alarmmail von
`check_source_health`; die Ingestor-Metriken `mandari_ingestor_scraper_parse_quota` und
`mandari_ingestor_scraper_parse_failures_total` liefern den Verlauf für Grafana.

## Datenabgleich mit den Kommunen

Ein Abgleich kann „erfolgreich“ laufen und trotzdem Lücken hinterlassen: Im November 2026 fehlten in mehreren Kommunen
die Verknüpfungen zwischen Tagesordnungspunkten und Vorlagen, obwohl Datenstand und Sync-Läufe grün waren (wechselnde
Kennungen von Beratungen, `modified` ohne Änderung bei Freigabe oder Verknüpfung, Platzhalter in Listen, hängendes
Änderungsfenster). Der Datenabgleich (Issue #1525) prüft deshalb den **Inhalt** je Kommune und bewertet ihn mit einer
Ampel; „kritisch“ macht die Quelle im Betriebsmonitor kritisch und erscheint in der täglichen Übersicht der
Datenlücken (siehe [Alarmierung](#alarmierung)), „auffällig“ ist eine Warnung.

**Interne Konsistenz** (`befehl:datenabgleich`, täglich 06:05, vor dem Prüflauf um 06:15; nur Datenbank,
`insight_core/services/datenabgleich.py`). Messfenster: Sitzungen 14 Tage zurück bis 60 Tage voraus.

| Befund | auffällig | kritisch |
|---|---|---|
| TOPs mit Beratungsverweis (`raw_json.consultation`), deren Beratung fehlt **oder** für die Work keine Vorlage findet (Work sucht über `OParlConsultation.agenda_item_external_id` mit Vorlage) | ab 3 und 3 % | ab 10 und 10 % |
| Beratungen der TOPs im Fenster ohne Vorlage | ab 5 und 3 % | – |
| Vorlagen dieser Beratungen ohne Dateien, obwohl die Rohdaten `mainFile`/`auxiliaryFile` nennen | ab 3 und 3 % | ab 10 und 10 % |
| Datenstand der Kommune: späterer Zeitpunkt aus Beginn des Änderungsfensters (`sync_config.body_sync_started`, rückt nur nach einem lückenlosen Abgleich vor) und letztem lückenlosen Vollabgleich der Quelle, bei Quellen ohne OParl auch der letzte vollständige Lauf | älter als 3 Tage | älter als 7 Tage: Weiter fragt der Änderungsabgleich nicht zurück, ältere Änderungen holt nur ein Vollabgleich |

Als Hinweis ohne Einfluss auf die Ampel: Werte unter der Schwelle und lückenhaft vermerkte Listen (ausgesetzte langsame
Listen, offene Fortsetzung eines Vollabgleichs, offene Zeitscheiben, nicht freigegebene Listen).

**Abgleich mit der Quelle** (Ingestor, `ingestor/src/sync/datenabgleich.py`): Nach einem erfolgreichen Lauf holt der
Daemon höchstens einmal täglich je Quelle die erste Seite der Listen Vorlagen, Sitzungen, Beratungen, TOPs und Dateien
jeder Kommune und vergleicht `pagination.totalElements` mit dem Bestand (nicht gelöschte Objekte). Höchstens fünf
Anfragen je Kommune, ein Versuch je Liste, mit Takt, robots.txt, Kennung und Abruffenster der Quelle
(`docs/ABRUFREGELN.md`, „Werkzeuge“). Fehlen uns mindestens 20 Objekte und 10 % einer Liste, ist die Kommune
auffällig, ab 100 und 20 % kritisch. Als fehlend zählt nur, was auch mit den als gelöscht markierten Objekten nicht im
Bestand steht (ob `totalElements` Löschmarkierungen mitzählt, legt OParl nicht fest). Decken erst Löschmarkierungen
mindestens 100 Objekte und 10 % der Liste, ist die Kommune auffällig („falsche Löschmarken?“, siehe
`loeschmarken_reife_stunden` in `docs/ABRUFREGELN.md`). Kleine Abweichungen, mehr
Objekte als die Quelle (nicht nachgezogene Löschungen), nicht abrufbare Listen und die Dateiliste von Quellen mit
mehreren Kommunen (eine Datei steht im Bestand nur bei einer Kommune) erscheinen als Hinweis. more! rubin
(Darmstadt, Kreis Recklinghausen, Regionalverband Ruhr) nennt eine Vorlage je Beratung einmal, Darmstadt so 20.894
Einträge für 7.404 Vorlagen. Jeder Vollabgleich zählt deshalb Einträge und verschiedene Objekte
(`sync_config.listenzaehlung`), und der Datenabgleich rechnet die Wiederholungen heraus. Dieselbe Zählung gilt 45 Tage
für Server ohne `totalElements` (die Angabe ist optional). Weitere Schritte vertagter Beratungen zählen nicht mit.

Befunde stehen an der Quelle in `sync_config.datenabgleich` (Anwendung) und `sync_config.datenabgleich_quelle`
(Ingestor), je Kennung der Kommune. Ältere als 48 Stunden bzw. 3 Tage zählen nicht mehr; dann steht der Hinweis
„veraltet“ (Zeitplan bzw. Daemon prüfen). Scheitert die interne Prüfung einer Kommune, bleibt ihr bisheriger Befund stehen und die
Kommune wird mindestens auffällig („interne Prüfung gescheitert“).

```bash
# Tabelle aller Kommunen mit Ampel, Gründen, Hinweisen und Beispielen (Kennungen betroffener TOPs)
docker compose exec worker python manage.py datenabgleich --report
docker compose exec worker python manage.py datenabgleich --kommune Münster --trotz-zeitplan  # ablegen
# Abgleich mit der Quelle sofort (Ingestor; respektiert Abruffenster und Schonung)
docker compose exec ingestor python -m src.main datenabgleich --source <Basis-URL> [--kommune <Text>]
```

Statusseite: Die Prüfung `datenabgleich` unter `/health/worker/` scheitert, solange eine Kommune kritisch ist (Text:
nur Anzahlen). Als eigener Endpunkt, damit ein anhaltender Befund andere Prüfungen nicht verdeckt:

```yaml
  - name: datenabgleich
    group: betrieb
    url: https://mandari.example.org/health/worker/?pruefung=datenabgleich
    interval: 30m
    conditions:
      - "[STATUS] == 200"
    alerts:
      - type: email
        failure-threshold: 1
        send-on-resolved: true
```

Typische Ursachen und erste Schritte: Beratung fehlt bei more! rubin (`*.gremien.info`) → Kennungen der Beratungen
wechseln, erst der nächste Vollabgleich holt die Vorlagen; Work findet keine Vorlage bei SD.NET RIM → Beratung ohne
Rückverweis auf den TOP (`modified` unverändert); Vorlagen fehlen an TOPs vertagter Beratungen (SessionNet, ALLRIS) →
Vollabgleich (`ingestor/src/storage/beratungsschritte.py`); Datenstand alt → im Sync-Protokoll `unstored` (Objekte, die das
Fenster halten) und Abbrüche durch Zeitüberschreitung oder Schutzschalter ansehen; Fehlbestand an der Quelle →
Vollabgleich vollständig? (`last_successful_full_sync`, Zeitscheiben, Fortsetzung).

## Dienste je Rolle: Gesundheit, Metriken, Rückfall

Jede Rolle läuft als eigener Container aus einem der drei Images (Anwendung, Ingestor, Website) oder aus einem
fremden Image; Compose und Helm-Chart haben dieselben Dienste (`deploy/kubernetes/dienste_abgleichen.py` prüft das
in jeder Änderung am Chart). Die Tabelle nennt je Rolle, woran der Betrieb ihren Zustand sieht und was ohne sie
geschieht. Wann ein Teil ein eigener Dienst wird, regelt die
[ADR Installationsprofile](adr/20261128-installationsprofile.md), Abschnitt 4 (Kriterien D1 bis D6).

| Rolle | Compose-Dienst / Helm | Gesundheit | Metriken | Ohne sie (Rückfall) |
|---|---|---|---|---|
| Anwendung | `mandari` / Deployment `mandari` | `/health/live/` (Neustart), `/health/ready/` (keine Anfragen zuteilen), unten | `/metrics/` an Port 8000 (Abschnitt „Metriken“) | keine Seiten; Rückfall des Images mit `update.sh --rollback` bzw. `deploy.sh rollback` |
| Bürgerportal (optional) | `web-public`, Profil `web-public` / `mandari-web-public` (`webPublic.enabled`) | wie die Anwendung (`/health/live/`, `/health/ready/`) | `/metrics/` an Port 8000 dieses Dienstes | Caddy schickt das Portal an `mandari` (zweites Ziel in `PORTAL_UPSTREAMS`); Helm: Ingress ohne `webPublic.enabled` wie bisher (DEPLOYMENT.md, „Eigene Prozessrolle für das Bürgerportal“) |
| Webserver | `caddy` / Container `proxy` im Pod der Anwendung (`proxy.enabled`) | Compose: Prozess läuft; Helm: TCP-Probe | Compose: Zugriffslog (`/data/access.log`, 14 Tage); Helm: keines (Zugriffe protokolliert der Ingress-Controller) | Helm: `proxy.enabled=false`, der Service zeigt direkt auf die Anwendung (ohne Scanner-Sperre und Header) |
| Worker | `worker` / `mandari-worker` | Heartbeat-Datei (jünger als 60 s), `/health` an Port 9091; `/health/worker/` der Anwendung | `/metrics` an Port 9091 (Aufträge, Rückstand, Lebenszeichen je Rolle) | keine Zeitpläne, Ereignisse, Mails aus der Warteschlange; `/health/` meldet „degraded“ |
| Texterkennung und KI | `worker-heavy` / `mandari-worker-heavy` | wie Worker | wie Worker; `mandari_tasks_*` mit `queue="ocr"`, `"ai"`; Abschnitt „Dokumentkette“ | Hauptworker bedient `ocr` und `ai` (Helm `worker.heavy.enabled=false`, Compose `--queues` des Dienstes `worker` ergänzen) |
| Live-Übertragungen | `worker-live` / `mandari-worker-live` | wie Worker | wie Worker, `queue="live"` | Hauptworker bedient `live` (Helm `worker.live.enabled=false`, Compose `live` in `--queues` des Dienstes `worker` ergänzen) |
| Abruf der RIS | `ingestor` / `mandari-ingestor` | Lebenszeichen in Redis (`mandari:ingestor:heartbeat`), `/health` an Port 9090; Abschnitt „Ingestor-Daemon und Sync-Läufe“ | `/metrics` an Port 9090 | kein neuer Bestand, alles andere läuft weiter; Betriebsmonitor und Alarm nach 6 Stunden |
| Datenbank | `postgres` / StatefulSet `mandari-postgres` | `pg_isready` | `pg_stat_statements` (DEPLOYMENT.md, „Teuerste Abfragen“) | keiner: Ausfall der Installation |
| Cache | `redis` / StatefulSet `mandari-redis` | `ping` | – | `/health/ready/` rot; Sitzungen bleiben in der Datenbank (`cached_db`) |
| Suchindex | `elasticsearch` / StatefulSet `mandari-elasticsearch` | `/_cluster/health`; `manage.py doctor --nur suchindex` | – | Suche über die Datenbank (langsamer); Helm `elasticsearch.enabled=false` setzt `HEALTH_READY_OPTIONAL=elasticsearch` |
| PDF (optional) | `gotenberg`, Profil `pdf` / `mandari-gotenberg` (`gotenberg.enabled`) | `/health` | – | PDF über xhtml2pdf wie vor #1584 (ohne `GOTENBERG_URL` oder bei Fehler von selbst); Word-Hausvorlagen gelten dann nur für die Ausgabe in Word |
| Website (optional) | `website` / `mandari-website` | `/health/` an Port 8001 | – | Marketing-Seiten fehlen, die Anwendung läuft |
| Sicherung | Host-Cron mit `backup.sh` / Deployment `mandari-backup` | Compose: `backup.sh --verify`; Helm: Bereitschaft des Pods (nicht bereit, wenn die letzte gelungene Sicherung älter als 26 Stunden ist), Protokoll mit `kubectl logs deploy/mandari-backup` | – | keine neue Sicherung; die Anwendung läuft weiter |

Alle Prüfungen auf einmal, samt Mailserver, Objektspeicher, KI und Geodiensten: `manage.py doctor` bzw. im Admin
**System › Integrationen** (DEPLOYMENT.md, „Konfiguration prüfen“).

## Liveness und Readiness

Zwei Endpunkte, zwei Fragen (Issue #231):

| Endpunkt | Frage | Prüft | Bei Fehler |
|---|---|---|---|
| `/health/live/` | Antwortet der Prozess? | nichts weiter | Prozess neu starten (Liveness-Probe) |
| `/health/ready/` | Kann die Instanz Anfragen bedienen? | Datenbank, Cache (Redis), Elasticsearch, Medienspeicher, je 2 s Zeitlimit | keine Anfragen zuteilen (Readiness-Probe), **kein** Neustart |
| `/health/` | bisheriger Check (Datenbank) | Datenbank | bleibt für Compose-Healthcheck und Statusseite |

`/health/ready/` liefert 503 und `"status": "error"`, sobald eine Prüfung scheitert oder ins
Zeitlimit läuft; die Antwort nennt je Prüfung Ergebnis, Detail und Dauer. Ein Ausfall von
Redis oder Elasticsearch macht die Readiness rot, die Liveness bleibt davon unberührt.
Prüfungen, die für eine Installation nicht kritisch sind, lassen sich mit
`HEALTH_READY_OPTIONAL=elasticsearch` (kommagetrennt) als optional erklären: Sie werden
weiter gemeldet (`"status": "degraded"`), die Antwort bleibt 200.

Die Prüfung `worker` ist immer optional. Jede Installation braucht einen Worker mit den Rollen
`tasks` und `scheduler` (Zeitpläne und Aufträge laufen im Worker); schreiben Ingestor
(`INGESTOR_EVENTS_ENABLED=true`) oder Session (`SESSION_EVENTS` nicht `aus`) Ereignisse, dazu
`sequencer` (`apps/events/presence.py`, `required_roles`). Bedient keiner die nötigen Rollen, mit
`tasks` jede Warteschlange, melden `/health/ready/` und `/health/` (Feld `worker`) `"degraded"`;
Admin-Startseite und Betriebsmonitor zeigen einen Hinweis. Nur mit `EVENTS_WORKER_REQUIRED=false`
(etwa eine Vorführinstanz ohne Worker) steht dort „nicht erforderlich“, nichts wird gemeldet, und die
Prüfung fragt die Datenbank nicht (DEPLOYMENT.md, „Worker“).

Das Helm-Chart nutzt `live` für Startup- und Liveness-Probe und `ready` für die
Readiness-Probe. Die Statusseite (Gatus) kann `/health/ready/` als Bedingung nehmen.

## Ingestor-Daemon und Sync-Läufe

Zwei Systemchecks des Betriebsmonitors betreffen den Ingestor (`insight_core/services/source_health.py`,
`_ingestor_checks`):

| Prüfung | Status | Bedingung |
|---|---|---|
| Ingestor-Daemon | OK | Lebenszeichen in Redis (`mandari:ingestor:heartbeat`): „Daemon aktiv (Lebenszeichen), letzter Lauf vor …“; ohne Redis ein Sync-Protokoll der letzten 30 Minuten: „Daemon aktiv (Sync-Protokoll)“ |
| | Warnung | kein Lebenszeichen, letzter Lauf höchstens 6 Stunden alt, oder noch kein Lauf |
| | Kritisch | kein Lebenszeichen, letzter Lauf älter als 6 Stunden (Alarm, siehe unten) |
| Sync-Läufe (24 h) | OK | mindestens ein Lauf erfolgreich; Quellen, deren Läufe alle scheiterten, nennt der Text („ohne Erfolg: …“) |
| | Warnung | keine Läufe in den letzten 24 Stunden |
| | Kritisch | kein Lauf erfolgreich |

Seit Issue #1026 hat jede Quelle ihren eigenen Takt und schreibt je Lauf ein eigenes Protokoll; nachts und am
Wochenende liegt der letzte Lauf bis zu 2 Stunden zurück. Die Sync-Läufe bewertet der Monitor deshalb für den
Ingestor als Ganzes. Eine einzelne dauerhaft gestörte Quelle bewertet die Quellentabelle (siehe
[Bewertung einer Quelle](#bewertung-einer-quelle), mit Alarm-Mail); sie hält den Systemstatus nicht auf Warnung.

## Lastgrenze

Damit niemand die Installation allein auslastet, hat jedes Konto und jede Adresse ein Guthaben an Bearbeitungszeit je
Minute (`apps/common/lastgrenze.py`). Jede Anfrage kostet ihre Bearbeitungszeit, mindestens 100 ms. Ist das Guthaben
aufgebraucht, antwortet die Anwendung bis zum Ende der Minute mit 429 und `Retry-After`; das kostet keinen
Datenbankzugriff.

| Variable | Standard | Wirkung |
|---|---|---|
| `LASTGRENZE_KONTO_SEKUNDEN` | `120` | Sekunden je Minute und Konto, höchstens also 1.200 Anfragen; `0` = ohne Grenze |
| `LASTGRENZE_GAST_SEKUNDEN` | `180` | Sekunden je Minute und Adresse ohne Anmeldung (IPv6 je /64-Netz), höchstens 1.800 Anfragen; `0` = ohne Grenze |
| `LASTGRENZE_AUSNAHMEN` | private Netze | Netze (CIDR, kommagetrennt), die ohne Anmeldung nicht zählen |

- **Viele Menschen hinter einem Anschluss** (Rathaus, Ratssaal): Angemeldete zählen je Konto und teilen sich nichts. Für
  Besucher ohne Anmeldung reicht das Guthaben bei einer großen Veranstaltung womöglich nicht; dann die Adresse des
  Anschlusses in `LASTGRENZE_AUSNAHMEN` aufnehmen (die privaten Netze dabei wieder nennen).
- **Vorgelagerter Proxy:** Er muss `X-Forwarded-For` durch die Adresse des Besuchers ersetzen. Reicht er sie nicht
  durch, sieht mandari nur seine private Adresse, und die Grenze für Gäste wirkt nicht.
- **Beobachten:** `mandari_lastgrenze_abgewiesen_total{wer="konto|gast"}`; die Adresse steht im Zugriffslog des
  Webservers (Status 429). Dauerhaft abgewiesene Konten deuten auf ein Skript oder eine Seite, die zu oft nachlädt.
- **Ohne Cache** (Redis nicht erreichbar) wird nicht gezählt; die Anwendung bleibt offen.
- **Grenze der Grenze:** Angriffe aus sehr vielen Netzen zugleich oder mit mehr Verkehr, als die Leitung trägt, hält
  sie nicht auf. Dagegen hilft nur der Schutz beim Netz- oder Serveranbieter.

## Alarmierung

Zeitplan im Worker `befehl:check_source_health`, stündlich um :15 (`DEPLOYMENT.md`, „Geplante
Aufgaben“).

Je Lauf höchstens **eine Sammelmail** mit allen fälligen Meldungen (Betreff etwa „[mandari] 2 Quellen gestört;
Datenlücken in 16 Quellen“). Bis November 2026 kam je Quelle eine eigene Mail; Quellen, die im selben Lauf kritisch
wurden, kamen dann auch mit jeder Wiederholung alle in derselben Minute (28.11.2026: 17 Mails um 00:15).

- **Störung des Abrufs** (Fehlerklasse, ≥ 3 Fehlversuche, veralteter oder nie gelungener Abgleich, Parse-Quote) →
  sofort, Wiederholung frühestens nach 7 Tagen (`health_alert_sent_at`); Abruf wieder OK → Entwarnung, Zeitstempel
  wird gelöscht
- **Datenlücken** (eine Kommune im [Datenabgleich](#datenabgleich-mit-den-kommunen) kritisch, der Abruf selbst läuft)
  → kein Ausfall, deshalb nur im täglichen Übersichtslauf um 07:15 (`INSIGHT_DATENABGLEICH_MAIL_HOUR`, Standard 7,
  Ortszeit; nach `befehl:datenabgleich` um 06:05), Wiederholung je Quelle frühestens nach 7 Tagen
  (`datenabgleich_alert_sent_at`, eigener Zeitstempel: ein Hinweis auf Lücken schaltet eine spätere Störung nicht
  stumm); keine Kommune mehr kritisch → Entwarnung im nächsten Übersichtslauf
- Ingestor-Daemon > 6 h ohne Lauf → Alarm, max. einmal je 24 h. Als Lauf zählt das Lebenszeichen des Daemons
  in Redis (`mandari:ingestor:heartbeat`, alle 30 Sekunden erneuert), sonst ein Sync-Protokoll; nachts und am
  Wochenende gleicht jede Quelle nur alle 1 bis 2 Stunden ab (Issue #1026)
- Empfänger: `INSIGHT_ALERT_EMAILS` (kommagetrennt), sonst `INSIGHT_MODERATION_EMAILS`, sonst Superuser

Bericht ohne Versand: `python manage.py check_source_health --report`; fällige Meldungen ohne Versand:
`--dry-run`; Datenlücken unabhängig von der Uhrzeit mitmelden: `--uebersicht`

## Metriken

`/metrics/` liefert Anwendungsmetriken im Prometheus-Textformat (Issue #231; Code in
`apps/common/metrics.py`). Alle Werte gelten je Prozess und beginnen beim Neustart bei null –
das ist für Prometheus normal (`rate()`/`increase()` rechnen Neustarts heraus).

Mit mehreren Anwendungsprozessen (`APP_PROCESSES`, `DEPLOYMENT.md`, „Mehrere Anwendungsprozesse“)
beantwortet ein beliebiger Prozess den Abruf. Zähler und Histogramme sind dann über alle Prozesse
summiert (prometheus_client im Mehrprozessbetrieb, `PROMETHEUS_MULTIPROC_DIR`) und beginnen erst mit
einem Neustart des Containers bei null, nicht mit dem Neustart eines einzelnen Prozesses. Die Werte, die
erst beim Abruf gemessen werden, gelten weiter für den antwortenden Prozess: `mandari_db_pool_*` zeigt
den Pool eines Prozesses (die Belegung aller Pools zusammen zeigt `pg_stat_activity` bzw. PgBouncer).
Die Prozesskennzahlen von prometheus_client (`process_*`, `python_*`) entfallen dann.

| Metrik | Labels | Bedeutung |
|---|---|---|
| `mandari_http_request_duration_seconds` (Histogramm) | `view`, `status_class` | Antwortzeit je View |
| `mandari_http_requests_total` | `view`, `status_class` | Anfragen je View und Statusklasse (`2xx` … `5xx`) |
| `mandari_http_request_errors_total` | `view` | Antworten mit Status 5xx |
| `mandari_lastgrenze_abgewiesen_total` | `wer` (`konto`, `gast`) | von der [Lastgrenze](#lastgrenze) abgewiesene Anfragen |
| `mandari_db_pool_connections` | `state` (`in_use`, `available`, `min`, `max`) | Belegung des psycopg-Pools |
| `mandari_db_pool_requests_waiting` | – | Anfragen, die auf eine Pool-Verbindung warten |
| `mandari_db_connections_open` | – | nur ohne Pool: offene Verbindungen laut `pg_stat_activity` |
| `mandari_cache_keyspace_hits_total`, `…_misses_total`, `mandari_cache_hit_ratio` | – | Redis `INFO stats` (serverweit); ohne Redis-Backend nicht vorhanden |
| `mandari_emails_total` | `result` (`sent`, `failed`) | Versandversuche über den Mail-Dienst (`apps.common.mail`) |
| `mandari_mail_total` | `kind`, `route`, `result` | Mails des Mail-Dienstes je Mailart (z. B. `work.fraktion.einladung`) und Weg (`plattform`, `organisation`, `ersatzweg` = eigenes SMTP gescheitert, Versand über die Plattform; `postausgang` beim Einreihen). `result`: `sent`, `failed` (je Versuch), `queued` (als Auftrag eingereiht), `expired` (Inhalt im Postausgang nicht lesbar), `dropped` (vor dem Versand verworfen, weil die Prüfung des Fachmoduls ablehnt, etwa eine Benachrichtigung an eine inzwischen deaktivierte Person). Den Rückstand des Postausgangs zeigen `mandari_tasks_queued{queue="mail"}` und `mandari_tasks_oldest_queued_seconds{queue="mail"}`, endgültig gescheiterte Mails `mandari_tasks_dead{queue="mail"}` |
| `mandari_pdf_documents_total`, `mandari_pdf_generation_seconds` | `result` | PDF-Erzeugung an der zentralen Stelle `apps.common.pdf.html_to_pdf` |
| `mandari_events_sequencer_blocked_seconds` | – | Ereignistechnik: wie lange eine offene Transaktion den Sequenzierer schon aufhält, auch aus einer anderen Datenbank desselben PostgreSQL-Clusters; 0 = nichts aufgehalten. Alarm ab 300 s (`apps/events/metrics.py`, beim Abruf aus der Datenbank gemessen) |
| `mandari_events_sequencer_lag_seconds` | – | Rückstand des Sequenzierers: Alter (ab Erfassung) des ältesten Ereignisses, das eine Folgenummer bekommen könnte, aber noch keine hat; 0 = kein Rückstand. Wächst, wenn kein Sequenzierer läuft oder er hängt – das zeigt `…_blocked_seconds` nicht. Direkt nach dem Commit einer langen Transaktion kurz hoch, Alarme deshalb mit Mindestdauer. Läuft kein Worker mit der Rolle `sequencer` (`manage.py events_worker`), wächst der Wert, sobald Ereignisse geschrieben werden |
| `mandari_events_oldest_transaction_seconds` | – | Alter der ältesten offenen Transaktion mit Transaktionskennung im Cluster, soweit die Datenbankrolle sie sehen darf |
| `mandari_events_sequenced_total` | – | vergebene Folgenummern; nur im Prozess des Sequenzierers (`events_worker` bzw. `events_sequencer`) |
| `mandari_events_published_total` | `type` | veröffentlichte Ereignisse je Typ, gezählt beim Vergeben der Folgenummer. So zählt jedes festgeschriebene Ereignis genau einmal, auch die des Ingestors (dessen eigene Zählung: `mandari_ingestor_events_published_total`). Die Summe über alle Typen entspricht `…_sequenced_total`; nur im Prozess des Sequenzierers |
| `mandari_events_listener_up` | – | 1, solange der Weckruf per `LISTEN` ankommt (Selbstprüfung alle 30 s), 0 bei Rückfall auf reine Abfrage, etwa hinter PgBouncer ohne `EVENTS_DB_DIRECT_URL`; nur in Prozessen mit Weckruf (`events_worker` mit `sequencer` oder `dispatch`, `events_sequencer`, `events_dispatch`) |
| `mandari_events_parked` | `subscription`, `state` (`wiederholen`, `blockiert`, `tot`) | geparkte Ereignisse der Zustellung je Abonnement, beim Abruf aus `events_parked` gezählt. `tot` = nach acht Versuchen aufgegeben; Alarm bei `tot` > 0. `blockiert` = Folgeereignisse eines Objekts, das auf ein geparktes Ereignis wartet |
| `mandari_events_lag_seconds` | `subscription` | Rückstand eines Abonnements: Alter (ab Erfassung) des ältesten nummerierten Ereignisses hinter seinem Cursor, das es zugestellt bekommt; 0 = aktuell. Nur für Abonnements, die im Code registriert sind (eine Zeile ohne Handler bekommt nie wieder etwas zugestellt). Beim Abruf aus der Datenbank gemessen (`apps/events/metrics.py`); Alarm ab 300 s, außer das Abonnement ist pausiert |
| `mandari_events_subscription_paused` | `subscription` | 1, solange ein Abonnement pausiert ist (Admin-Seite „Ereignistechnik → Abonnements“); sein Rückstand wächst dann bewusst |
| `mandari_events_delivered_total`, `mandari_events_delivery_failures_total`, `mandari_events_dead_total` | `subscription` | zugestellte Ereignisse, gescheiterte Zustellversuche und tot gewordene Ereignisse; nur im Prozess der Zustellung (`events_worker` bzw. `events_dispatch`) |
| `mandari_search_subscription_documents_total` | `target`, `result` | Dokumente des Abonnements `suchindex` (Issue #526) je Ziel (`schatten`, `live`) und Ergebnis: `indexed`, `deleted`, `absent` (zu löschendes Dokument stand nicht im Index), `stale` (neuerer Stand schon im Index, externe Version), `skipped_body` (Kommune nicht gewählt), `skipped_limit` (Obergrenze des Schattenindex erreicht), `rejected` (von Elasticsearch abgelehnt, Ereignis geparkt), `unavailable`; nur im Prozess der Zustellung bzw. von `suchindex_schatten aufbauen` |
| `mandari_mail_subscription_total` | `subscription`, `type`, `result` | Abonnements `session.benachrichtigung` und `insight.benachrichtigung` (Issue #529): je Ereignistyp `eingereiht` (Auftrag angelegt), im Auftrag `versendet` bzw. `entfallen` (Bezug gelöscht oder nicht mehr im passenden Stand), im Schattenbetrieb `gleich` bzw. `fehlt` (das Abonnement fände den Bezug nicht; vor dem Umschalten klären) oder `unlesbar` (eine Adresse war beim Vergleich nicht zu entschlüsseln, Tresor; mit `aktiv` würde der Auftrag wiederholt) |
| `mandari_notification_subscription_total` | `type`, `result` | Abonnement `benachrichtigung` (Issue #529): je Ereignistyp `angelegt` bzw. `keine` (nichts zu benachrichtigen), im Schattenbetrieb `gleich` bzw. `fehlt` (der bisherige Weg hat die Benachrichtigung nicht angelegt; Alarm vor dem Umschalten) |
| `mandari_georef_subscription_total` | `target`, `result` | Abonnement `insight.verortung` (Issue #919): Vorgänge je Ziel (`schatten`, `live`) und Ergebnis `markiert` (nach neuem Text zurück auf `pending`) bzw. `eingereiht` (Auftrag `verortung_vorgang`, nur mit `TASKS_BACKEND=journal`); nur im Prozess der Zustellung |
| `mandari_summary_subscription_total` | `target`, `result` | Abonnement `insight.zusammenfassung` (Issue #919): KI-Zusammenfassungen, die neuer Text verworfen hat (`result="verworfen"`) bzw. im Schattenbetrieb verworfen hätte; nur im Prozess der Zustellung |
| `mandari_tasks_queued` | `queue` | Aufträge (`events_task`, Backend `JournalBackend`): fällige wartende Aufträge je Warteschlange, also der Rückstand des Runners (`events_worker` mit der Rolle `tasks` bzw. `events_tasks`; `apps/events/task_metrics.py`, beim Abruf aus der Datenbank gemessen) |
| `mandari_tasks_oldest_queued_seconds` | `queue` | wie lange der älteste fällige Auftrag schon wartet; wächst, wenn kein Runner läuft |
| `mandari_tasks_running` | `queue` | laufende Aufträge |
| `mandari_tasks_dead` | `queue` | tote (alle Versuche gescheitert) und endgültig fehlgeschlagene Aufträge, die in den letzten 24 Stunden beendet wurden; Alarm bei mehr als null (erlischt nach einem Tag von selbst), die Ursache steht im Protokoll des Runners |
| `mandari_tasks_duration_seconds` | `queue` | Laufzeit je Auftragsversuch; nur im Prozess des Runners |
| `mandari_tasks_failed_total` | `queue`, `grund` | gescheiterte Versuche: `fehler` (wird wiederholt), `endgueltig`, `zeitgrenze`, `sperre_abgelaufen` (Runner abgestürzt); nur im Prozess des Runners |
| `mandari_worker_rss_bytes` | `role` | belegter Arbeitsspeicher des Runners (`role="tasks"`); oberhalb von `TASKS_MAX_MEMORY_MB` startet er neu; nur im Prozess des Runners |
| `mandari_worker_role_up` | `role` | 1, solange die Rolle im Worker arbeitet (Faden lebt und hat sich innerhalb von `--stale-after`, Standard 300 s, gemeldet), sonst 0; nur im Worker (`manage.py events_worker`) |
| `mandari_worker_role_beat_age_seconds` | `role` | Sekunden seit dem letzten Lebenszeichen der Rolle, bei `dispatch` das älteste ihrer Abonnements; nur im Worker |
| `mandari_files_*` | | Abruf, Ablage und Texterkennung der RIS-Dateien, Abschnitt „Dokumentkette“ |

`view` ist der URL-Name samt Namensraum (z. B. `session:meeting_detail`), nie der konkrete
Pfad – sonst würde jede ID ein neues Label erzeugen. Nicht auflösbare Pfade laufen unter
`unresolved`; der Abruf von `/metrics/` selbst wird nicht gezählt.

**Zugriff:** Der Endpunkt antwortet nur Absendern aus `METRICS_ALLOWED_NETWORKS`
(kommagetrennte CIDRs; Vorgabe Loopback und private Netze, also auch das Compose-Netz) oder
mit `Authorization: Bearer <METRICS_TOKEN>`. Alle anderen bekommen **404**, nicht 403 – der
Endpunkt soll von außen nicht einmal bestätigt werden. Die Absenderadresse kommt aus
`X-Forwarded-For`, das Caddy vor der Anwendung durch die echte Adresse ersetzt; ein anderer
Reverse-Proxy muss das genauso tun, sonst darf `METRICS_ALLOWED_NETWORKS` nur das Proxy-Netz
enthalten und Prometheus nutzt das Token.

**Worker:** `manage.py events_worker` liefert die Metriken seines Prozesses (Runner, Zustellung,
Sequenzierer, Rollen) auf einem eigenen Port, Standard 9091 (`--metrics-port`), unter `/metrics`
mit denselben Zugriffsregeln, und unter `/health` (ohne Zugriffsbeschränkung, nur Rollen und
Zustand) 200 bzw. 503, wenn eine Rolle hängt. Vorschläge für Alarme:

```promql
# Rolle ausgefallen oder hängt (Heartbeat des Workers fehlt)
min by (role) (mandari_worker_role_up) == 0
absent(mandari_worker_role_up{role="tasks"})
# Aufträge scheitern an der Zeitgrenze oder ihr Runner ist abgestürzt
increase(mandari_tasks_failed_total{grund=~"zeitgrenze|sperre_abgelaufen"}[1h]) > 0
# Tote Aufträge bzw. Ereignisse, Rückstand
max by (queue) (mandari_tasks_dead) > 0
max by (queue) (mandari_tasks_oldest_queued_seconds) > 300
```

Die Werte, die beim Abruf aus der Datenbank gemessen werden (`mandari_tasks_queued`,
`mandari_events_parked`, `mandari_events_lag_seconds`, …), liefern Anwendung und Worker
gleichermaßen; Alarme fassen sie deshalb mit `max by (…)` zusammen, wie die Regeln in
`deploy/monitoring/prometheus-alerts.example.yml`.

Beispiel-Scrape-Konfiguration: `deploy/monitoring/prometheus-scrape.example.yml`;
Grafana-Vorlage (p95-Latenz je View, Fehlerquote, Pool-Belegung, Cache-Trefferquote):
`deploy/monitoring/grafana-mandari.json`. Der Ingestor liefert seine eigenen Metriken
(`mandari_ingestor_*`) weiterhin über seinen Port. Je Quelle (Label `source` = Name der Quelle, Takt je Quelle,
Issue #1026, `docs/ABRUFREGELN.md`, „Rhythmus“):

| Metrik | Labels | Bedeutung |
|---|---|---|
| `mandari_ingestor_sync_runs_total` | `source`, `sync_type`, `status` | Läufe des Daemons (`incremental`/`full`, `success`/`failed`) |
| `mandari_ingestor_sync_duration_seconds` (Histogramm) | `source`, `sync_type` | Dauer der Läufe |
| `mandari_ingestor_sync_requests_total` | `source`, `sync_type` | HTTP-Abrufe der Läufe |
| `mandari_ingestor_sync_next_run_timestamp_seconds` | `source` | Unix-Zeit des nächsten fälligen Laufs, nach der Schonung und dem Abruffenster |
| `mandari_ingestor_sync_window_open` | `source` | nur Quellen mit Abruffenster (`sync_window`): 1 offen, 0 zu (kein Abruf bis zum Beginn des nächsten Fensters) |
| `mandari_ingestor_sync_last_run_timestamp_seconds` | `source` | Unix-Zeit, zu der der letzte Lauf endete |
| `mandari_ingestor_sync_interval_seconds` | `source` | aktueller Abstand zwischen zwei Läufen (Grundtakt, nach Ruhe verlängert) |
| `mandari_ingestor_sync_idle_runs` | `source` | Läufe ohne Änderung in Folge |
| `mandari_ingestor_active_syncs` | – | laufende Abgleiche im Daemon |

Ein Lauf, dessen nächster Termin deutlich überschritten ist
(`time() - mandari_ingestor_sync_next_run_timestamp_seconds > 900`), deutet auf einen vollen Pool oder einen
hängenden Daemon. Außerdem
`mandari_ingestor_events_published_total{type, source}`: ins Journal geschriebene Ereignisse je Typ
und Kommune (`source` wie bei `mandari_ingestor_entities_synced_total`), sobald
`INGESTOR_EVENTS_ENABLED` eingeschaltet ist (gezählt beim Schreiben, vor dem Commit). Bleibt der
Wert einer Kommune nach Vollabgleichen ohne Änderung hoch, liefert ihre Quelle eingebettete und
einzeln abgerufene Objekte unterschiedlich; `sync_config["events_enabled"] = false` an der Quelle
nimmt nur sie von den Ereignissen aus.

### Alarmregeln (Prometheus)

Fertige Regeln: `deploy/monitoring/prometheus-alerts.example.yml` (in Prometheus per `rule_files`
einbinden, Empfänger über Alertmanager). Schwellen und Begründung:

| Alarm | Ausdruck (gekürzt) | Dauer | Bedeutung, erster Schritt |
|---|---|---|---|
| Rückstand eines Abonnements | `mandari_events_lag_seconds > 300 unless on (subscription) mandari_events_subscription_paused == 1`, für `vektorindex` `> 7200` | 5 min | Die Zustellung läuft nicht oder kommt nicht nach. Admin-Seite „Abonnements“, Protokoll von `events_dispatch` |
| Tote Ereignisse | `mandari_events_parked{state="tot"} > 0` | sofort | Ein Ereignis wurde nach acht Versuchen aufgegeben; seine Folgeereignisse warten. Admin-Seite „Geparkte Ereignisse“: Ursache beheben, dann erneut versuchen oder verwerfen. Die Mail über `check_service_levels` geht zusätzlich |
| Viele blockierte Ereignisse | `mandari_events_parked{state="blockiert"} > 1000` | 15 min | Hinter einem geparkten Ereignis eines häufig geänderten Objekts stauen sich Folgeereignisse (ohne Obergrenze, die Reihenfolge je Objekt bleibt erhalten). Hinweis, kein Notfall |
| Sequenzierer aufgehalten | `mandari_events_sequencer_blocked_seconds > 300` | 5 min | Eine lange offene Transaktion (auch einer anderen Datenbank im Cluster) hält die Vergabe auf. `pg_stat_activity` nach der ältesten Transaktion durchsehen |
| Sequenzierer im Rückstand | `mandari_events_sequencer_lag_seconds > 300` | 5 min | Kein Sequenzierer läuft oder er hängt; ohne Folgenummer stellt niemand zu |
| Tote Aufträge | `mandari_tasks_dead > 0` | sofort | Ein Auftrag ist endgültig gescheitert; Ursache im Protokoll des Runners |
| Auftragsrückstand | `mandari_tasks_oldest_queued_seconds{queue!="ocr"} > 900` | 10 min | Kein Runner bedient die Warteschlange oder sie kommt nicht nach. `ocr` misst „Texterkennung steht“: Dort wartet jeder Auftrag hinter den vorigen (Parallelität 1, bis zu `TEXT_EXTRACTION_QUEUE_DEPTH`), lange Wartezeiten sind bei vielen Scans normal |
| Weckruf gestört | `mandari_events_listener_up == 0` | 15 min | Nur Hinweis: Die Abfrage alle paar Sekunden trägt weiter, die Zustellung ist nur langsamer |
| Abruffehler je Quelle | Fehler der letzten 6 h > 20 und mehr als dreimal so viele wie zur selben Zeit am Vortag | 30 min | Die Quelle ist gestört oder bremst uns; Betriebsmonitor (Gesundheit, Schonung) und Fehlercodes in `mandari_files_fetch_errors_total` |
| Texterkennung steht | je Warteschlange `text` bzw. `ocr`: `mandari_tasks_oldest_queued_seconds > 900` und `mandari_tasks_running` 0 | 15 min | Aufträge der Texterkennung warten, aber keiner läuft: in `text` (erste Stufe, Issue #1107) `worker` gesund und bedient er `text`? In `ocr` `worker-heavy` gesund, bedient er `ocr`, Speicherabbrüche? |
| Rückstand der Texterkennung wächst | `mandari_files_stored_without_text` > 100 und höher als vor 6 h | 3 h | Erwartet nach `dokumentkette nacharbeiten`; sonst `worker-heavy`, `mandari_tasks_running{queue="ocr"}` und die Prüfungen `texterkennung` und `dokumenttext` |
| Fällige Wiederholungen des Abrufs stauen sich | `mandari_files_fetch_retry_due` > 50 und höher als vor 6 h | 3 h | Abrufe warten auf Worker, Drossel je Host oder Quellen-Schonung |

Die Dauer fängt kurze Spitzen ab: Direkt nach dem Commit einer langen Transaktion sind Rückstand und
Sequenzierer-Rückstand kurz hoch, ohne dass etwas klemmt. Die Werte der Ereignistechnik misst jeder
Webprozess beim Abruf aus der Datenbank; bei mehreren Instanzen in Abfragen `max` statt `sum` nehmen.

### Admin-Seite „Ereignistechnik“

Nur für Administratoren (Superuser); Eingriffe stehen im Sicherheitsprotokoll (Ereignis „Eingriff in
den Betrieb“, mit Konto, Adresse, Aktion und Kennungen, ohne Inhalte):

- **Abonnements:** Zustand, Warteschlange, Cursor, Rückstand (wie `mandari_events_lag_seconds`, rot ab
  300 s, `vektorindex` ab 2 h) und geparkte Ereignisse je Zustand. Aktionen: Pausieren (nichts mehr zustellen, der Cursor
  bleibt stehen), Fortsetzen (aktiv) und Fortsetzen im Schattenbetrieb – beide nur für pausierte –
  sowie Nachspielen ab Folgenummer oder Zeitpunkt (Zwischenseite; setzt den Cursor nur zurück und hebt
  geparkte Ereignisse ab dieser Folgenummer auf, der laufende Worker stellt erneut zu; der Handler muss
  das vertragen).
- **Geparkte Ereignisse:** standardmäßig der Kopf jeder Kette je Objekt (wiederholen oder tot) mit der
  Zahl seiner Folgeereignisse; „Alle Ereignisse“ bzw. der Filter nach Zustand zeigt auch die
  blockierten. Aktionen: Erneut versuchen (nur das erste Ereignis eines Objekts, mit allen Versuchen) und
  Verwerfen (mit Bestätigung; das nächste Ereignis desselben Objekts rückt nach und wird sofort
  zugestellt).
- **Aufträge:** nur lesend, Filter nach Status und Warteschlange.
- **Worker:** die Prozesse von `events_worker` mit Rollen, Warteschlangen, Start und letzter Meldung,
  nur lesend. „lebt“ heißt gemeldet innerhalb von 60 s; ein Prozess meldet sich nur, solange jede seiner
  Rollen arbeitet. Zeilen abgestürzter Prozesse erscheinen als „veraltet“ und werden nach einem Tag
  aufgeräumt.

Dieselben Eingriffe gibt es auf der Kommandozeile (`manage.py events_dispatch --list`,
`--retry-parked`, `--discard-parked`, `--replay`); auch sie stehen im Sicherheitsprotokoll (Quelle
`kommandozeile`, ohne Konto).

**DSGVO-Löschung im Journal** (Issue #511): `manage.py events_neutralize --person <uuid> [--dry-run]` leert die
Nutzlast aller Journaleinträge mit Sichtbarkeit `personenbezogen`, deren Objekt die Person ist (Objekttyp
`User`) oder deren Personenfeld (`x-person` im Vertrag, im Ereigniskatalog „Person“) sie nennt. Die Kennung
bleibt (Zeile, Ereignis-ID, Objekt, Folgenummer); der Eingriff steht im Sicherheitsprotokoll (Aktion
`journal_neutralisiert` mit Anzahl). Mit `EVENTS_REDACT_NEUTRALIZE=true` (Standard aus) legt ein veröffentlichtes
Ereignis mit `operation=redact` in derselben Transaktion je Person, die es nennt (Objekt vom Typ `User` oder
Personenfeld seines Vertrags), den Auftrag `apps.events.datenschutz.journal_neutralisieren` an. Der Auftrag
landet immer in `events_task` (Warteschlange `default`) und läuft im Worker, auch ohne `TASKS_BACKEND=journal`;
nie in der Anfrage. Ein `redact` ohne Person (etwa öffentliche RIS-Daten) legt keinen Auftrag an. Einschalten:
zuerst einmal von Hand mit `--dry-run` für eine Test-Kennung, dann den Schalter; messen über
`mandari_tasks_dead` und das Protokoll des Workers (`… personenbezogene Nutzlasten neutralisiert`). Rückweg:
Schalter aus; Geleertes kommt nur aus der Sicherung zurück.

Ereignisse, die ein Auftrag veröffentlicht, tragen die Kennung des Auftrags als Korrelations-ID und
`system:<auftrag>` als Auslöser; so findet man im Journal, was ein Auftrag ausgelöst hat.

### Nachspielen und Aufräumen des Journals (Issue #511)

**Nachspielen** (`manage.py events_dispatch --replay <abonnement> --from-seq N` bzw. `--since 2026-10-01T00:00`,
im Admin „Nachspielen“): setzt den Cursor auf N − 1 zurück, auch im Schattenbetrieb und pausiert, und hebt
geparkte Ereignisse des Abonnements ab N auf. Zugestellt wird im laufenden Worker in Folgenummer-Reihenfolge;
was weiter scheitert, wird neu geparkt. Ein laufender Batch eines externen Ziels verwirft sein Ergebnis, eine
Datenbank-Sicht wartet auf die Zeilensperre. Ein zweiter Aufruf mit derselben Folgenummer ändert nichts.
Liegt N im aufgeräumten Teil, weist der Befehl darauf hin; nachgespielt wird, was das Journal noch enthält.
Mit einem gleichzeitig laufenden Aufräumen stimmt sich das Nachspielen über eine Transaktionssperre ab: Es
wartet höchstens auf einen Löschstapel, danach löscht das Aufräumen nichts mehr, was der zurückgesetzte Cursor
braucht.
Ablauf für eine Datenbank-Sicht: Abonnement pausieren, Sicht leeren, nachspielen ab 1 (solange das Journal
nicht aufgeräumt ist, sonst Vollaufbau der Sicht), fortsetzen, Rückstand (`mandari_events_lag_seconds`) beobachten.

**Aufräumen** (`manage.py events_purge`, Probelauf mit `--dry-run`): löscht Zeilen des Journals, die vor
`EVENTS_JOURNAL_RETENTION_DAYS` (Standard und Minimum 90, nie kürzer als `OPARL_CHANGES_RETENTION_DAYS`; ein
kleinerer Wert ist ein Konfigurationsfehler, der Lauf bricht ab und löscht nichts) Tagen erfasst
wurden, ab Tagesbeginn in UTC. Es löscht nie über den kleinsten Cursor eines Abonnements hinaus (auch pausiert
und im Schatten), nie das neueste Ereignis, keine geparkten und keine unnummerierten Zeilen. Die Ausgabe nennt
die Grenze und was sie setzt (Frist, ein Abonnement, das neueste Ereignis). Bleibt ein pausiertes oder
verwaistes Abonnement lange stehen, hält es das Aufräumen auf: In der Ausgabe steht es als Grenze, dann
fortsetzen oder (nach Prüfung) die Zeile des Abonnements löschen. Gelöscht wird in Stapeln (`--batch`, Standard
5000 Zeilen je Transaktion, `--pause` zwischen den Stapeln); jedes Aufräumen steht in `events_pruning`, das
der Änderungsfeed für seine `410`-Prüfung liest. Beendete Aufträge räumt der Zeitplan `auftraege_aufraeumen`
täglich (erledigte nach `EVENTS_TASKS_DONE_RETENTION_DAYS`, Standard 14, tote und fehlgeschlagene nach
`EVENTS_TASKS_DEAD_RETENTION_DAYS`, Standard 90 Tagen); `events_purge --nur auftraege` tut dasselbe von Hand.

Das Journal räumt der Zeitplan `befehl:events_purge` täglich um 04:10 Uhr nur mit
`EVENTS_JOURNAL_PURGE_ENABLED=true` (Standard aus). Ein Lauf hört nach 50 Minuten auf, der nächste setzt fort.
Einschalten gestuft: erst `events_purge --dry-run` (Grenze und Anzahl plausibel?), dann ein Lauf von Hand mit
`--max-seconds 600 --pause 0.2` und Blick auf Datenbanklast und Rückstand der Abonnements, dann der Schalter.
Messen: Ausgabe des Laufs im Protokoll des Workers (`Journal aufgeräumt: … Zeilen`), Größe von
`events_event`, `select max(through_seq), max(recorded_before) from events_pruning`. Rückweg: Schalter aus
oder `EVENTS_SCHEDULES_DISABLED=befehl:events_purge`; Gelöschtes kommt nur aus der Sicherung zurück.

### Worker für die Statusseite (Issue #574)

`GET /health/worker/` fasst den Zustand von Worker, Ereignissen, Aufträgen und Dokumenten in den
Prüfungen der Tabelle unten zusammen und antwortet mit **200**, wenn alle bestehen, sonst mit **503**. Gemessen wird in der
Datenbank, die Anwendung antwortet also auch, wenn der Worker steht. Gerechnet werden nur die
gewählten Prüfungen, das Ergebnis gilt je Prüfung 15 s (Cache); ein neuer Befund zeigt sich also
spätestens 15 s später.

- `?pruefung=<name>` (kommagetrennt) lässt nur die genannten Prüfungen über den Status
  entscheiden; ein unbekannter Name ergibt 400. **Für Alarme je Prüfung einen eigenen Endpunkt
  anlegen:** `gescheitert` bleibt nach einem einzigen gescheiterten Auftrag 24 h rot (etwa ein
  Verwaltungsbefehl mit Exit-Code ungleich 0). Mit nur einem Endpunkt für alles bliebe der Alarm
  so lange ausgelöst, und ein späterer Rückstau käme ohne neue Mail.
- Die Texte der Prüfungen (Zahlen, Rollen, Warteschlangen) stehen nur für die eigene Überwachung
  in der Antwort: aus `METRICS_ALLOWED_NETWORKS` oder mit `Authorization: Bearer <METRICS_TOKEN>`,
  wie bei `/metrics/`. Von außen kommt je Prüfung nur `ok`.

| Prüfung | besteht, wenn |
|---|---|
| `lebenszeichen` | lebende Worker alle Rollen und Warteschlangen bedienen, die die Installation braucht (wie `/health/` Feld `worker`) |
| `rueckstau` | Sequenzierer (auch aufgehalten) und Zustellung je nicht pausiertem Abonnement höchstens 5 min (`vektorindex` 2 h: Er läuft beim nächtlichen Abgleich der Quellen planmäßig nach), ältester fälliger Auftrag höchstens 15 min. `ocr` und `text` zählen gesondert (Issues #953, #1107): In `ocr` wartet jeder Auftrag hinter den vorigen (Parallelität 1, bis zu `TEXT_EXTRACTION_QUEUE_DEPTH` Aufträge, bis 30 min je Scan), `text` wird bewusst mit `TEXT_LAYER_QUEUE_DEPTH` Aufträgen im Voraus gefüllt. Beide scheitern deshalb nur, wenn der älteste fällige Auftrag länger als 15 min wartet und keiner läuft (Status „läuft“ mit gültiger Sperre; der Auftrag eines abgestürzten Runners zählt nicht), wie der Beispielalarm „Texterkennung steht“. Der Text nennt „Aufträge“ für die übrigen Warteschlangen und, solange in `text` bzw. `ocr` Aufträge fällig sind, deren Wartezeit und die Zahl der laufenden |
| `fehlerquote` | höchstens 20 % der in der letzten Stunde beendeten Aufträge gescheitert (erst ab 5 beendeten) |
| `gescheitert` | kein Auftrag in den letzten 24 h endgültig gescheitert und kein totes Ereignis |
| `dokumentabruf` | Abruf der RIS-Dateien (Issue #919): keine fällige Wiederholung (`local_status = retry`) liegt länger als `DOCUMENT_FETCH_RETRY_ALERT_HOURS` (Standard 6) unbearbeitet; Quellen in Schonung, nicht abzulegende und von der Obergrenze verdrängte Dateien (`evicted`, Issue #961) zählen nicht. Mit abgeschaltetem Zeitplan `befehl:cache_files` immer in Ordnung |
| `dokumenttext` | Texterkennung aus der Ablage (Issue #919): kein abgelegtes Dokument (`local_status = ok`, nicht gelöscht, gesperrt oder geleert) wartet länger als `TEXT_EXTRACTION_BACKLOG_ALERT_HOURS` (Standard 24) seit dem Ablegen auf seinen Text (Erkennung `pending` bzw. `processing`). Rot heißt: Die Erkennung steht oder kommt nicht nach. Nach `dokumentkette nacharbeiten` erwartet, bis der Rückstand abgearbeitet ist (`mandari_files_stored_without_text`). Von der Obergrenze verdrängte Dokumente (`evicted`, Issue #961) gelten nicht als abgelegt und zählen nicht. Scharf nur mit `TEXT_EXTRACTION_RUNNER=worker`; mit `ingestor` immer grün |
| `texterkennung` | Texterkennung (OCR-Worker des Ingestors bzw. Aufträge `file.read_text_layer` und `file.extract_text`, je nach `TEXT_EXTRACTION_RUNNER`): keine Datei länger als `TEXT_EXTRACTION_STALE_MINUTES` (Standard 60) plus 15 min in `processing` (Dateien, deren Auftrag noch wartet, zählen nicht; das meldet `rueckstau`) und weniger als `TEXT_EXTRACTION_GIVE_UP_ALERT` (Standard 5) Dateien in den letzten 24 h nach wiederholtem Abbruch aufgegeben (Speichergrenze, Issue #817; einzelne übergroße Scans lösen keinen Alarm aus, #842). Der Text nennt zusätzlich, wie viele Dateien nach einem Abbruch erneut eingeplant sind |

Dazu meldet sich der Worker mit dem Scheduler selbst („Worker lebt“, `apps/events/push.py`), wenn
`WORKER_PUSH_URL` gesetzt ist: alle `WORKER_PUSH_INTERVAL` Sekunden (Standard 60) `success=true`,
solange jede Rolle arbeitet, sonst sofort `success=false`. Bleibt die Meldung aus, weil der Prozess,
der Container oder der Server weg ist, alarmiert die Statusseite. Die Meldung trägt das Token im
Kopf `Authorization`; steht die Statusseite hinter einer Anmeldung (Basic Auth), muss der Pfad
`/api/v1/endpoints/*/external` davon ausgenommen sein. Beispiel für Gatus (Mail an die Empfänger
der Statusseite, je Prüfung ein Endpunkt):

```yaml
endpoints:
  - name: worker-lebenszeichen
    group: betrieb
    url: https://mandari.example.org/health/worker/?pruefung=lebenszeichen
    interval: 1m
    conditions:
      - "[STATUS] == 200"
    alerts:
      - type: email
        failure-threshold: 3
        send-on-resolved: true
  - name: worker-rueckstau
    group: betrieb
    url: https://mandari.example.org/health/worker/?pruefung=rueckstau
    interval: 1m
    conditions:
      - "[STATUS] == 200"
    alerts:
      - type: email
        failure-threshold: 3
        send-on-resolved: true
  - name: worker-fehlerquote
    group: betrieb
    url: https://mandari.example.org/health/worker/?pruefung=fehlerquote
    interval: 5m
    conditions:
      - "[STATUS] == 200"
    alerts:
      - type: email
        failure-threshold: 2
        send-on-resolved: true
  # Bleibt nach einem Fehlschlag 24 h rot: eine Mail beim Auftreten, eine beim Erlöschen
  - name: worker-gescheitert
    group: betrieb
    url: https://mandari.example.org/health/worker/?pruefung=gescheitert
    interval: 5m
    conditions:
      - "[STATUS] == 200"
    alerts:
      - type: email
        failure-threshold: 1
        send-on-resolved: true
  # OCR-Worker: hängende bzw. nach wiederholtem Abbruch aufgegebene Dateien; nach einer aufgegebenen Datei 24 h rot
  - name: worker-texterkennung
    group: betrieb
    url: https://mandari.example.org/health/worker/?pruefung=texterkennung
    interval: 5m
    conditions:
      - "[STATUS] == 200"
    alerts:
      - type: email
        failure-threshold: 1
        send-on-resolved: true
  # Abruf der RIS-Dateien: fällige Wiederholungen bleiben liegen (cache_files steht, Platte voll, Rückstau)
  - name: worker-dokumentabruf
    group: betrieb
    url: https://mandari.example.org/health/worker/?pruefung=dokumentabruf
    interval: 15m
    conditions:
      - "[STATUS] == 200"
    alerts:
      - type: email
        failure-threshold: 2
        send-on-resolved: true
  # Texterkennung aus der Ablage: abgelegte Dokumente warten länger als 24 h auf ihren Text (Warnung)
  - name: worker-dokumenttext
    group: betrieb
    url: https://mandari.example.org/health/worker/?pruefung=dokumenttext
    interval: 30m
    conditions:
      - "[STATUS] == 200"
    alerts:
      - type: email
        failure-threshold: 2
        send-on-resolved: true

external-endpoints:
  - name: worker-lebt          # WORKER_PUSH_URL=https://<statusseite>/api/v1/endpoints/betrieb_worker-lebt/external
    group: betrieb
    token: "<zufälliges Token, auch in WORKER_PUSH_TOKEN>"
    heartbeat:
      interval: 10m
    alerts:
      - type: email
        send-on-resolved: true
```

Das Grafana-Dashboard (`deploy/monitoring/grafana-mandari.json`) zeigt dieselben Größen als
Verlauf: Rückstand von Sequenzierer und Abonnements, wartende Aufträge und Wartezeit, Gescheitertes,
Fehlversuche je Grund, Rollen und Speicher des Workers.

## Dokumentkette

Abruf, Ablage und Texterkennung der RIS-Dateien (Issue #919, `docs/adr/20261007-dokumentkette.md`, Abschnitt 10).
Einschalten, Prüfen und Abbruchkriterien beim Umschalten: `DEPLOYMENT.md`, „Dokumentkette einschalten“.

| Metrik | Labels | Bedeutung |
|---|---|---|
| `mandari_files_fetch_queued` | – | Dateien, die abgelegt werden und deren Abruf jetzt ansteht (`none`, fällige `retry` bzw. `error`, verfallene Beanspruchung). Von der Obergrenze des Dokument-Caches verdrängte (`evicted`, Issue #961) zählen nicht: Sie holt kein Lauf von selbst |
| `mandari_files_fetch_retry_due` | – | davon fällige Wiederholungen (Abrufzustand `retry`). Wiederholt wird nach 15 min, 1 h, 6 h, 24 h und 72 h, danach gilt `error` (wöchentlich ein neuer Versuch) |
| `mandari_files_fetch_errors_total` | `source`, `code` | gescheiterte Abrufe je Quelle (Kennung der Quelle) und Fehlercode (`fetch_error`): `timeout`, `verbindung`, `http_429`, `http_5xx`, `http_4xx`, `leer`, `robots_unerreichbar`, `nicht_gefunden` (404/410), `html` (HTML statt Datei), `robots`, `zu_gross`, `ziel_gesperrt`, `keine_adresse`; zählt im Prozess, der abruft, Alarme deshalb mit `sum` |
| `mandari_files_stored_without_text` | – | abgelegte Inhalte (`local_status = ok`), deren Erkennung wartet oder läuft: der Rückstand der Erkennung. Gelöschte, gesperrte und geleerte Dateien zählen nicht, ebenso wenig verdrängte (`evicted`): Sie gelten nicht als abgelegt, und die Erkennung beansprucht sie nicht |
| `mandari_files_awaiting_ocr` | – | davon die, deren Textebene nicht reicht (Vermerk der ersten Stufe, Issue #1107): der Rückstand der Erkennung aus dem Bild in `ocr` (`worker-heavy`). Der Rest von `…_stored_without_text` wartet auf die erste Stufe in `text` (`worker`). Kein eigener Alarm |
| `mandari_files_text_outdated` | – | abgelegte Inhalte mit Text aus einer älteren Version der Erkennung (`text_extraction_version`) bzw. mit angeforderter Neuerkennung (`extract_texts --reprocess`). Das Sicherheitsnetz plant sie nach den wartenden schrittweise neu ein; der alte Text bleibt bis dahin stehen. Kein Alarm |

Die Zustandszahlen (`…_queued`, `…_retry_due`, `…_stored_without_text`, `…_awaiting_ocr`, `…_text_outdated`) misst
jeder Prozess beim Abruf von `/metrics/` aus der Datenbank (eine Minute zwischengespeichert), Anwendung und Worker
also gleichermaßen; Alarme fassen sie mit `max` zusammen. Dazu gehören die Größen der Warteschlangen je Stufe der
Erkennung (Issue #1107): `mandari_tasks_queued`, `mandari_tasks_running` und `mandari_tasks_dead` mit
`queue="text"` (erste Stufe, nur Textebene, Dienst `worker`) und `queue="ocr"` (Erkennung aus dem Bild, Dienst
`worker-heavy`) sowie dessen Speicher (`docker stats`, Limit `WORKER_HEAVY_MEM_LIMIT`).

**Warnschwellen**

| Schwelle | Wo | Bedeutung, erster Schritt |
|---|---|---|
| fällige Wiederholungen des Abrufs liegen länger als 6 h | `/health/worker/?pruefung=dokumentabruf` (`DOCUMENT_FETCH_RETRY_ALERT_HOURS`; Gatus `worker-dokumentabruf`) | Der Abruf kommt nicht nach oder steht: läuft `cache_files`, ist die Platte voll, ist die Obergrenze des Dokument-Caches erreicht (`cache_files` meldet `limit`), ist der Takt je Host belegt? Quellen in Schonung zählen nicht |
| abgelegte Inhalte warten länger als 24 h auf ihren Text | `/health/worker/?pruefung=dokumenttext` (`TEXT_EXTRACTION_BACKLOG_ALERT_HOURS`, nur mit `TEXT_EXTRACTION_RUNNER=worker`; Gatus `worker-dokumenttext`) | Die Erkennung steht: `worker-heavy` gesund, `mandari_tasks_running{queue="ocr"}`, Prüfung `texterkennung` |
| Aufträge in `text` oder `ocr` warten, keiner läuft | Prometheus `MandariTexterkennungSteht` | wie die Zeile davor; für `text` den Dienst `worker` prüfen (bedient er `text`?) |
| Abruffehler einer Quelle mehr als dreimal so häufig wie am Vortag (und über 20 in 6 h) | Prometheus `MandariAbrufFehlerJeQuelle` | Quelle gestört oder sperrt uns; Fehlercodes ansehen, Betriebsmonitor |
| `mandari_files_stored_without_text` wächst über Stunden | Prometheus `MandariTexterkennungRueckstauWaechst` | nach `dokumentkette nacharbeiten` oder einer neuen Erkennungsversion erwartet, sonst wie oben |
| `mandari_files_fetch_retry_due` wächst über Stunden | Prometheus `MandariAbrufWiederholungenStauen` | wie die erste Zeile |

Ein Abruffehler ändert den Zustand der Texterkennung nie; `failed` bei der Erkennung heißt nur noch „Inhalt
nicht lesbar“ oder „Speichergrenze“. Steigt die Zahl gescheiterter Erkennungen, liegt es also an den Dateien oder
am Speicher von `worker-heavy`, nicht an der Quelle. Die Erkennung ruft nie bei der Quelle ab: Lädt der Ingestor
nach dem Umschalten noch Dateien, ist `TEXT_EXTRACTION_RUNNER` nicht überall gleich gesetzt.

## Service-Level-Alarme

Zeitplan im Worker `befehl:check_service_levels`, täglich 06:30. Er läuft im Worker und liest die
Metriken der Anwendung über `METRICS_URL` (Compose: `http://mandari:8000/metrics/`).

`check_service_levels` prüft täglich und meldet Unterschreitungen per E-Mail an
`INSIGHT_ALERT_EMAILS` (Code in `apps/common/service_levels.py`):

| Prüfung | Schwelle (Einstellung) | Quelle |
|---|---|---|
| Speicherplatz Medienverzeichnis und Wurzeldateisystem | frei ≥ 10 % **und** ≥ 2 GB (`SERVICE_LEVEL_DISK_MIN_FREE_PERCENT`, `…_GB`) | `shutil.disk_usage` |
| TLS-Zertifikate der eigenen Domains | Restlaufzeit ≥ 14 Tage (`SERVICE_LEVEL_TLS_MIN_DAYS`); auch „nicht prüfbar“ ist ein Alarm | TLS-Handschlag mit dem Host aus `SITE_URL` und `MONITOR_TLS_HOSTS` |
| Hybrider Schlüsselaustausch der eigenen Domains | X25519MLKEM768 wird angeboten (`SERVICE_LEVEL_TLS_HYBRID`, Vorgabe an). Ein nicht erreichbarer Host zählt hier nicht, den meldet die Zeile darüber | ein einzelnes ClientHello je Host aus `SITE_URL` und `MONITOR_TLS_HOSTS`, ohne Verbindungsaufbau (`apps/common/tls_hybrid.py`); von Hand `manage.py tls_hybrid_pruefen`. Hintergrund: `docs/KRYPTOKONZEPT.md`, Abschnitt 9 |
| Fehlerquote 5xx | ≤ 1 % bei mindestens 100 Anfragen (`SERVICE_LEVEL_ERROR_RATE_MAX_PERCENT`, `…_MIN_REQUESTS`) | `/metrics/` der laufenden Instanz (`METRICS_URL`, Vorgabe `http://127.0.0.1:8000/metrics/`) |
| Tote Ereignisse | keine; ein Alarm je Abonnement mit Fehlerklassen. Die Zustellung löst dieselbe Prüfung sofort aus, wenn ein Ereignis tot wird (gemeinsame 24-h-Sperre) | `events_parked` (`manage.py events_dispatch --list`, danach `--retry-parked` bzw. `--discard-parked`) |

Zur Fehlerquote ehrlich: Die Zähler leben im Web-Prozess und beginnen bei jedem Neustart bei
null. Der Lauf merkt sich deshalb den letzten Zählerstand im Cache und bewertet die Differenz
seit dem letzten Lauf – beim täglichen Zeitplan die letzten ~24 h. Liegt der Zähler unter dem
gemerkten Stand (Neustart), gilt der Stand seit dem Start. Der Abruf versucht es dreimal (je 10 s
Zeitlimit, 5 s Pause), damit eine kurze Lastspitze im Web-Prozess keinen Fehlalarm auslöst. Scheitern
alle Versuche, ist das selbst ein Alarm.

Den Rückstand der Aufträge und Zeitpläne im Journal (`mandari_tasks_*`) prüft diese Liste nicht; ihn meldet
`/health/worker/` (Prüfung `rueckstau`). Tote Ereignisse stehen in der Tabelle oben.

Jeder Alarm geht **höchstens einmal je 24 h** hinaus (Sperre im Cache je Prüfobjekt);
alle fälligen Alarme eines Laufs stehen in einer Sammelmail. Entwarnungen werden nicht
verschickt. `--report` zeigt alle Befunde ohne Versand, `--dry-run` zeigt fällige Alarme,
ohne die Sperre zu setzen.

## Verfügbarkeitsbericht

Zeitplan im Worker `befehl:availability_report`, am 1. jedes Monats um 00:15, nur mit `GATUS_URL`.
Er schreibt `verfuegbarkeit-<YYYY-MM>.md` nach `REPORTS_ROOT` (Vorgabe `<MEDIA_ROOT>/berichte`, in
der Sicherung, nie über `/media/` abrufbar).

`availability_report --month YYYY-MM [--gatus-url URL] [--out datei.md] [--target 99.5]`
stellt aus der Statusseite (Gatus, `GATUS_URL`) die Verfügbarkeit je überwachtem Dienst –
Bürgerportal, Work, Session, OParl-API, je nachdem, was die Statusseite überwacht – als
Markdown zusammen: Verfügbarkeit, Zielwert (99,5 % laut Konzept), Anzahl und Dauer der
Störungen, Gesamtverfügbarkeit als Mittel über die Dienste. Ohne `--month` gilt der Vormonat;
ohne erreichbare Statusseite endet der Lauf mit Exit-Code 1.

Grenzen, die im Bericht selbst stehen:

- Gatus kennt Verfügbarkeit nur für 1 h, 24 h, 7 d und 30 d, keinen Kalendermonat. Der
  Bericht nimmt den 30-Tage-Wert als Näherung; am Monatsersten für den Vormonat erzeugt,
  weicht er höchstens um einen Tag ab. Störungen und Ausfallzeit werden dagegen exakt aus den
  Ereignissen des Monats berechnet (`UNHEALTHY` → `HEALTHY`), daraus auch eine zweite
  Verfügbarkeitszahl „aus Ereignissen“.
- **Je Mandant** lässt sich nichts trennen: Alle Dienste laufen auf derselben Instanz, ein
  Ausfall trifft alle Mandanten gleich. Der Bericht gilt je Dienst und für alle Mandanten
  gemeinsam; für einen SLA-Nachweis gegenüber einem einzelnen Mandanten ist er damit
  vollständig, nur nicht mandantenspezifisch beschriftet.
