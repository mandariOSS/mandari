# Nicht-OParl-Quellen: Scraper & Bridges

Mandari kann neben echten OParl-APIs auch Ratsinformationssysteme ohne
OParl-Schnittstelle anbinden. Zwei Wege:

1. **Scraper-Adapter im Ingestor** (`ingestor/src/scrapers/`) — für
   **SessionNet** (Somacos) und **ALLRIS 3** (CC e-gov, klassische
   ASP-Oberfläche, Abschnitt 7). Der Adapter erzeugt synthetisches
   OParl-1.1-JSON und speist es in die unveränderte Pipeline ein
   (OParlProcessor → Upserts → OCR-Queue → Elasticsearch → Tombstones).
2. **Externer OParl-Proxy** — z. B. **ALLRIS 4** via
   [Aeroid/oparl-bridge](https://github.com/Aeroid/oparl-bridge) (MIT).
   Der Proxy läuft als eigener Container; Mandari konsumiert seine
   OParl-Ausgabe als ganz normale OParl-Quelle. Der Ingestor-Kern bleibt
   unberührt.

Die Art einer Quelle steht in `OParlSource.sync_config["source_type"]`
(JSONB, additiv — bewusst keine eigene Spalte, um Schema-Drift zwischen
Django und Ingestor zu vermeiden):

| `source_type` | Bedeutung |
|---|---|
| `oparl` (Default, Schlüssel fehlt) | echte OParl-API |
| `bridge:allris` | oparl-bridge-Proxy vor ALLRIS (normaler OParl-Sync, nur Provenienz-Label) |
| `scraper:sessionnet` | SessionNet-HTML-Scraper im Ingestor |
| `scraper:allris3` | ALLRIS-3-HTML-Scraper im Ingestor (klassische Oberfläche unter `/bi/*.asp`, Abschnitt 7) |

Im Django-Admin (OParl-Quellen) sind Art, Parse-Quote und robots.txt-Status
je Quelle sichtbar; der Filter "Quellen-Art" trennt OParl/Bridge/Scraper.

---

## 0. Zensus vor dem Anbinden: `probe-ris`

Bevor ein Adapter entsteht, klärt der Zensus je Kommune vier Fragen mit **höchstens fünf
Anfragen** (robots.txt, Startseite, bei 403 eine Vergleichsanfrage mit neutralem Client,
danach OParl-Kandidaten) und ohne jede Umgehung: Welcher Hersteller (SessionNet, ALLRIS 3/4,
Sternberg RIM, more! rubin, regisafe, komuna)? Erlaubt die robots.txt unseren User-Agent
(RFC 9309, Produkt-Token)? Liegt ein Bot-Gate oder eine WAF davor
(Browser-Verifikation, Proof-of-Work) oder sperrt die Quelle nur unseren User-Agent? Gibt es
längst einen OParl-Endpunkt (herstellertypische Pfade zuerst, Fehlerobjekte werden erkannt)?
Die robots.txt gilt schon beim Zensus: Gesperrte Pfade (Startseite, OParl-Kandidaten) fragt er
nicht an. Ist die robots.txt nicht erreichbar (5xx, 408, 429, Netzfehler), endet die Prüfung
nach dieser einen Anfrage mit dem Befund `nicht_erreichbar`.

Auch der Takt gilt wie im Abgleich (#1027): Vor jeder Anfrage, auch vor jeder Weiterleitung, reserviert
der Zensus einen Zeitpunkt in der Drossel je Host (`src/client/host_pacing.py`, Redis über alle Prozesse),
also höchstens eine Anfrage je `INGESTOR_REQUEST_INTERVAL` (Standard eine Sekunde) an denselben Host; ist
für den Host eine Quelle mit größerem `request_interval` registriert, gilt deren Abstand. Jede
Weiterleitung zählt als eigene Anfrage gegen die fünf. Einer Weiterleitung folgt der Zensus nur, wenn die
robots.txt des Ziel-Hosts das Ziel erlaubt; die robots.txt eines neuen Hosts kostet dabei eine Anfrage. Die
Vergleichsanfrage trägt dieselbe Kennung wie im Abgleich (`python-httpx/<Version>`, siehe
`docs/MONITORING.md`), geht an die Adresse, die 403 geliefert hat, folgt keiner Weiterleitung und entfällt mit
`OPARL_UA_PROBE_ENABLED=false`; nur eine Antwort 2xx darauf ergibt „User-Agent gesperrt“, eine Weiterleitung
steht als unklar in den Hinweisen. `manage.py add_oparl_source` hält den Takt ebenso ein, bei einer schon
registrierten Quelle mit deren `request_interval`, bei einer anderen registrierten Quelle auf demselben Host
mit deren größerem Abstand, und folgt Weiterleitungen ebenfalls nur nach der robots.txt des Ziels.

```bash
mandari-ingestor probe-ris https://buergerinfo.example.org/bi/            # eine Kommune, JSON
mandari-ingestor probe-ris --batch kommunen.txt --format csv --out zensus.csv
mandari-ingestor probe-ris --batch kommunen.txt --store                     # Ergebnis an registrierte Quellen
```

Das Ergebnis enthält einen Vorschlag für `sync_config` (OParl-Systemadresse mit Version,
SessionNet- oder ALLRIS-3-Basis-URL) beziehungsweise die Begründung, warum kein Adapter sinnvoll ist (robots,
Gate, Hersteller ohne Scraping-Pfad, siehe ADR 2026-09-17). Der Batch-Lauf liefert zwei
Listen: **ohne OParl, robots-frei** (Scraper-Kandidaten) und **OParl vorhanden, nicht
registriert** (Aktivierung und Registrierung anstoßen). Mit `--store` landet das Ergebnis in
`sync_config["probe"]` der passenden Quelle und ist im Django-Admin sichtbar. Fixtures und
Tests: `ingestor/tests/fixtures/ris/`, `ingestor/tests/test_probe_ris.py`.

## 1. SessionNet-Kommune anbinden (Schritt für Schritt)

SessionNet-Bürgerinfo-Frontends sind mandantenfähige Standard-Templates.
Der Adapter unterstützt die klassische `*.asp`-Variante und die neuere
`*.php`-Variante (identisches Markup, verifiziert an
buergerinfo.luedenscheid.de und rat.eschweiler.de/bi).

### Schritt 1: Basis-URL ermitteln

Die Basis-URL ist das Verzeichnis, in dem die SessionNet-Seiten liegen —
erkennbar an Seiten wie `si0040.asp` (Sitzungskalender), `vo0050.asp`
(Vorlage), `gr0040.asp` (Gremien). Beispiele:

- `https://buergerinfo.luedenscheid.de/` (Kürzel direkt im Root, `.asp`)
- `https://rat.eschweiler.de/bi/` (Unterverzeichnis `bi/`, `.php`)
- `https://sessionnet.owl-it.de/unna/bi/` (Hoster mit Mandanten-Pfad)

Kurz prüfen: `<basis-url>si0040.asp` (oder `.php`) muss den
Sitzungskalender liefern und der Seitentitel „SessionNet | …" sein.

### Schritt 2: robots.txt prüfen

Der Ingestor prüft robots.txt automatisch vor jedem Crawl und überspringt
die Quelle bei einem Disallow. Seit #116 ist das kein stiller Parse-Fehler mehr:
Die Quelle bekommt die Fehlerklasse `robots_blocked` („robots.txt sperrt“), der
Betriebsmonitor und die Alarmmail zeigen Grund und Handlungsempfehlung, und die
Quellen-Schonung fragt nur noch täglich nach (`docs/MONITORING.md`). Manche
Hoster sperren alle Mandanten bis auf einen — dann hilft nur das Gespräch mit
dem Betreiber, keine Umgehung. Vorab manuell prüfen schadet nicht:
`https://<host>/robots.txt`.

### Schritt 3: Quelle im Django-Admin anlegen

Admin → Insight → OParl-Quellen → Hinzufügen:

- **Aktiv**: nicht vorbelegt; erst setzen, wenn die Quelle geprüft ist (Issue #555)
- **Name**: z. B. „Stadt Eschweiler (SessionNet)"
- **URL**: die Basis-URL (dient als eindeutiger Quellen-Schlüssel), z. B.
  `https://rat.eschweiler.de/bi/`
- **Sync config**:

```json
{
  "source_type": "scraper:sessionnet",
  "scraper": {
    "base_url": "https://rat.eschweiler.de/bi/",
    "body_name": "Stadt Eschweiler",
    "variant": "php",
    "rate_limit_seconds": 2.0,
    "calendar_window_days": [-60, 430],
    "full_window_days": [-365, 430]
  }
}
```

Alle `scraper`-Schlüssel außer `base_url` sind optional:

| Schlüssel | Default | Bedeutung |
|---|---|---|
| `body_name` | "Unbekannte Kommune" | Anzeigename des Bodies |
| `variant` | Auto-Detect | `"asp"` oder `"php"` |
| `rate_limit_seconds` | `2.0` | Mindestabstand zwischen zwei Anfragen dieser Quelle an ihren Server, nie unter 1 s (kleinere Werte werden angehoben, Warnung im Log); andere Quellen auf demselben Server halten ihren eigenen Abstand ([Takt je Server](ABRUFREGELN.md#takt-je-server)) |
| `max_concurrent` | `1` | immer 1 (Serialisierung, RIS-Server schonen) |
| `calendar_window_days` | `[-60, 430]` | Kalenderfenster inkrementeller Läufe; 14 Monate voraus, damit der Sitzungskalender des Folgejahrs vollständig ist |
| `full_window_days` | `[-365, 430]` | Fenster des Full-Crawls (Historie) |
| `max_detail_pages` | unbegrenzt | Obergrenze Detailseiten je Lauf (Onboarding/Pilot) |
| `members_on_full_only` | `true` | Gremien-Mitglieder nur im Full-Crawl crawlen |
| `bodies` | – (eine Körperschaft) | Mehrere Körperschaften je Instanz: `"auto"` oder Liste `[{"cpanr": 1, "name": "…", "short_name": "…"}]`, siehe Schritt 3a |

Außerhalb von `scraper` (auf oberster Ebene der Sync config) gelten dieselben Schlüssel wie bei OParl-Quellen.
Bedeutung, Grenzen und die Schlüssel, die der Ingestor selbst pflegt, stehen in
[`ABRUFREGELN.md`, Einstellungen je Quelle](ABRUFREGELN.md#einstellungen-je-quelle). Für die Quellen dieser Seite
wichtig:

| Schlüssel | Wirkung bei Scraper- und Bridge-Quellen |
|---|---|
| `download_headers` | Zusätzliche HTTP-Header für Datei-Downloads (Texterkennung, Dokument-Cache, Vorschau), z. B. `{"Referer": "https://rat.example.de/bi/", "Cookie": "consent=1"}` für RIS, die Anlagen nur mit Referer oder Consent-Cookie ausliefern (#116). Werte sind Klartext im Admin; keine persönlichen Sitzungs-Cookies hinterlegen. |
| `file_downloads` | `false`: Dateien dieser Quelle nicht abrufen, etwa wenn das RIS Dokumente nur hinter einer Zugangsprüfung für Menschen ausliefert (z. B. ALTCHA); die Vorschau verweist dann auf das Original. Offene Dateien holt der Abruf nach, sobald der Schalter fällt. `"bei_bedarf"`: nichts vorab laden, die Vorschau holt und speichert ein Dokument, wenn eine Person es öffnet (`docs/ABRUFREGELN.md`, #1582). |
| `request_interval` | Abstand der Dateiabrufe dieser Quelle und, bei Bridge-Quellen, der Schnittstelle (1 bis 30 s, nie schneller als eine Anfrage je Sekunde). Den Crawl der Scraper taktet `scraper.rate_limit_seconds`. |
| `sync_window` | Abruffenster: außerhalb kein Crawl und keine Texterkennung im Ingestor, ein laufender Crawl endet am Fensterende ohne Fehlversuch der Quelle ([Abruffenster](ABRUFREGELN.md#abruffenster), #1186). |
| `full_sync_window`, `full_sync_every_days` | Bei Scraper-Quellen nur für den geplanten Vollabgleich, nicht für einen angeforderten. Ein begonnener Vollabgleich läuft auch nach dem Ende von `full_sync_window` zu Ende; nur das Abruffenster beendet ihn. `full_sync_window` wirkt nur, soweit es im Abruffenster liegt ([Vollabgleich](ABRUFREGELN.md#vollabgleich)). |
| `list_params`, `carry_modified_since`, `modified_since_margin_minutes`, `full_sync_slices` | Nur für OParl- und Bridge-Quellen; Scraper lesen sie nicht. |

Zieht eine Quelle um und ändert dabei die Form ihrer Adressen, behalten die Objekte im Bestand ihre Kennungen
über `id_address`, `id_base` und `id_rules` (Abbildungsregeln vom Rest der neuen Adresse auf den der alten,
`shared/mandari_oparl/ids.py`, ADR `docs/adr/20260929-kanonisches-modell.md`). Ungültige Regeln halten den Abgleich
der Quelle an, statt Objekte mit anderen Kennungen anzulegen.

Eigenheiten der OParl-Schnittstelle von ALLRIS (`…/oparl/system`, gesehen Oktober 2026) gleicht der Ingestor
selbst aus: Organisationen mit `"type": "gr"`/`"at"` und der Typ-URL in `Type`, Beratungen mit `agendaitem` statt
`agendaItem`, in Vorlagen eingebettete Beratungen ohne Sitzung und Tagesordnungspunkt (vorhandene Bezüge bleiben
erhalten).

### Schritt 3a: Instanzen mit mehreren Körperschaften

Eine SessionNet-Instanz kann mehrere Körperschaften führen, typisch die Samtgemeinde mit ihren
Mitgliedsgemeinden, manchmal auch eine kommunale Gesellschaft. Erkennbar ist das an der Auswahl
„Mandant“ in der Filterleiste der Gremienliste (`gr0040`) und an der Spalte „Mandant“ im
Sitzungskalender; die Links tragen den Parameter `__cpanr`. Ohne weitere Angabe liest der Adapter
nur die vorausgewählte Körperschaft und meldet im Log, wie viele die Instanz führt.

Mit `scraper.bodies` wird je Körperschaft ein eigener Body angelegt, mit eigenen Gremien, Personen,
Sitzungen, Vorlagen und Wahlperioden:

```json
{
  "source_type": "scraper:sessionnet",
  "scraper": {
    "base_url": "https://ratsinfo.example.de/bi/",
    "body_name": "Samtgemeinde Musterheide",
    "bodies": [
      {"cpanr": 1, "name": "Samtgemeinde Musterheide"},
      {"cpanr": 2, "name": "Gemeinde Musterdorf", "short_name": "Musterdorf"}
    ]
  }
}
```

- `"bodies": "auto"` übernimmt alle Mandanten der Auswahl mit ihren Namen (eine zusätzliche Anfrage,
  um die Nummer des vorausgewählten Mandanten zu ermitteln). Mit einer Liste wählt man aus, etwa
  ohne die kommunale Gesellschaft; fehlt `name`, gilt der Name aus der Auswahl.
- Kennung eines Bodies: Basis-URL mit `?__cpanr=<n>`. Gremien, Sitzungen, Vorlagen und Dateien
  behalten ihre instanzweiten Kennungen (`__kgrnr`, `__ksinr`, `__kvonr`); Personen und Orte gibt es
  je Körperschaft (`pe0051.asp?__cpanr=<n>&__kpenr=<k>`), damit wer im Samtgemeinderat und im Rat
  einer Mitgliedsgemeinde sitzt, in beiden Körperschaften vollständig erscheint.
- Gremienliste und Kalender werden je Körperschaft mit `__cpanr` abgerufen, Detailseiten einmal je
  Lauf. Sitzungen, die laut Spalte „Mandant“ zu einer anderen Körperschaft gehören, ordnet der
  Adapter nicht zu (Gegenprobe, falls die Instanz den Parameter nicht beachtet).
- Eine Vorlage, die in Gremien mehrerer Körperschaften beraten wird, gehört zur ersten Körperschaft
  in der Reihenfolge von `bodies`, in der sie im Lauf vorkommt.
- `bodies` vor dem ersten Lauf setzen. Der Upsert ändert die Körperschaft eines vorhandenen Objekts
  nicht: Wird eine schon gecrawlte Quelle umgestellt, bleiben ihre Gremien, Sitzungen und Vorlagen
  beim bisherigen Body (Basis-URL). Dann den Bestand der Quelle vorher entfernen.
- Jeder neue Body startet ungelistet (`is_listed` aus, Issue #555). Erst nach der Freigabe die
  gewünschten Bodies im Admin listen – bei mehreren Körperschaften jeden einzeln. Vorhandene Bodies
  behalten ihre Einstellung.

### Schritt 4: Probe-Crawl mit Limit

Beim Onboarding zunächst mit strengem Limit fahren (`"max_detail_pages": 20`). Die Quelle ist noch inaktiv; den
Probelauf startet der Betrieb von Hand im Container `ingestor`:

```bash
python -m src.main sync --source <Basis-URL der Quelle>
```

Die Adresse muss genau die der Quelle sein (`python -m src.main list-sources`). Ergebnis im Admin prüfen
(Scraper-Status: Parse-Quote, gespeicherte Entitäten), Stichproben gegen die Live-Seiten vergleichen. Danach das
Limit entfernen, die Quelle aktivieren und einen Vollabgleich auslösen: Admin-Aktion „Vollständiger Sync“ (sie
schickt erst bei einer aktiven Quelle einen Auslöser) oder von Hand mit `--full`. Regeln für Abläufe von Hand:
[`ABRUFREGELN.md`, Rhythmus](ABRUFREGELN.md#rhythmus).

### Was der Adapter extrahiert

| SessionNet-Seite | OParl-Entität | external_id (kanonische URL) |
|---|---|---|
| Basis-URL | Body | `https://<host>/<prefix>/` (mehrere Körperschaften: `…/?__cpanr=N`) |
| `gr0040` (Auswahl Wahlperiode, `__cwpnr`) | LegislativeTerm (am Body) | `…/gr0040.asp?__cwpnr=N` |
| `si0057?__ksinr=` | Meeting inkl. TOPs (Ö/NÖ, Beschlüsse) | `…/si0057.asp?__ksinr=N` |
| TOP in `si0057` | AgendaItem | `…/si0057.asp?__ksinr=N#agendaitem/kvonr-K` (mit Vorlage), sonst `…#agendaitem/nr-3.2` bzw. `nr-N1` (nichtöffentlich), ohne Nummer `…#agendaitem/pos-7` |
| `si0050?__ksinr=` | Sitzungsdokumente (Einladung/Niederschrift) | `…/getfile.asp?id=N&type=do` |
| `vo0050?__kvonr=` | Paper (Betreff, Nummer, Art) + Anlagen-PDFs | `…/vo0050.asp?__kvonr=N` |
| `gr0040` | Organizations (Gremien) | `…/kp0040.asp?__kgrnr=N` |
| `kp0040?__kgrnr=` | Persons + Memberships (inkl. Stimmrecht, Beginn/Ende beendeter Mitgliedschaften) | `…/pe0051.asp?__kpenr=N` |
| TOP ↔ Vorlage | Consultation | `…/vo0050.asp?__kvonr=N#consultation/<ksinr>` |

Eigenheiten, die der Adapter ausgleicht (Issue #1075, geprüft an zwei weiteren Instanzen mit SessionNet 5.4.5
und 5.5.0):

- **Gremien ohne Mitgliederseite.** Gremien, deren Mitglieder nicht veröffentlicht sind (etwa Samtgemeinde-,
  Verwaltungs- oder Grundstücksverkehrsausschuss), führt `gr0040` ohne Link auf `kp0040`. Ihre Nummer steht im
  Link auf die Sitzungsliste (`si0046…__ksigrnr=N`, dieselbe Nummer); der Adapter legt das Gremium unter
  derselben Kennung an (`kp0040…?__kgrnr=N`, ohne `web`) und fragt keine Mitgliederliste an. Ohne beide Links
  hat ein Gremium keine stabile Kennung und fehlt. Bei gleichnamigen Gremien ordnet der Kalender eine Sitzung
  dem mit Mitgliederseite zu.
- **Beendete Mitgliedschaften.** `kp0040` zeigt frühere Mitglieder unter „Mitgliedschaft beendet:“ in einer
  eigenen Tabelle mit „von“ und „bis“. Sie erscheinen als Mitgliedschaft mit `endDate` (und `startDate`, falls
  angegeben), nicht als aktuelle; ohne Ende fehlt die Zeile. Steht dieselbe Person auch aktuell im Gremium, trägt
  die beendete Zeile das Ende in der Kennung (`…#membership/<kpenr>-bis-<Ende>`), die aktuelle behält ihre.
  Abschnitte „Verwaltung“ und „zur Beratung
  hinzugezogen“ haben wie „beratende Mitglieder“ kein Stimmrecht. Mitglieder liest der Adapter weiter nur für
  die vorausgewählte Wahlperiode.
- **Angekündigte Sitzungen.** Solange die Tagesordnung nicht veröffentlicht ist, verweist der Kalendereintrag
  nicht auf `si0057`; die Nummer steht nur im Link „Termin übernehmen“ (`yvcs…key=N&uid=siN`). Der Adapter legt
  die Sitzung aus dem Kalender an (Gremium, Datum, Zeit, Ort), ohne weitere Seite abzurufen, unter der Kennung
  `si0057…?__ksinr=N`, die sie auch mit Tagesordnung behält. Einträge ohne Termin-Link (etwa vergangene
  nichtöffentliche Sitzungen) haben keine Kennung und fehlen weiterhin.
- **Öffentlich oder nicht.** Das Kennzeichen am Punkt („Ö 1“, „N 1“) entscheidet; nur ohne Kennzeichen gilt die
  Abschnittsüberschrift. Nicht jede Tagesordnung hat eine.
- **Fehlerseite.** Nicht öffentliche Vorgänge beantwortet SessionNet mit Status 200 und einer Fehlerseite im
  eigenen Layout („SessionNet Fehlermeldung“, `smc_page_error_layout`). Sie wird nie ausgewertet. Fehlercode
  1104 („Zum Öffnen des Vorgangs fehlt die Berechtigung“) zählt wie ein toter Verweis, nicht als Störung und nicht
  gegen die Parse-Quote; eine Sitzung mit nicht öffentlicher Seite entsteht dann aus dem Kalender. Andere
  Fehlercodes sind eine Störung. Die Gegenprobe „Mandant“ gilt auch für angekündigte Sitzungen.

PDF-Anlagen laufen automatisch durch die bestehende Texterkennung (`text_extraction_status='pending'`: zuerst die
Textebene mit pypdf, reicht sie nicht, die Mistral-OCR, sofern eingerichtet, sonst Tesseract) und werden in
Elasticsearch indexiert.

### Kennung der Tagesordnungspunkte

Die Sitzungsseite (`si0057`) nennt je Punkt weder eine eigene Kennung noch einen Link auf eine Detailseite
(geprüft an den Golden Files aus Lüdenscheid und Eschweiler). Stabil ist nur die Vorlage (Issue #863):

- **Punkt mit Vorlage:** `…#agendaitem/kvonr-<__kvonr>`, gleich unter welcher Nummer und in welchem Teil der Sitzung
  er steht. Fügt die Verwaltung davor einen Punkt ein oder nummeriert um, bleibt die Kennung. Berät die Sitzung
  dieselbe Vorlage an mehreren Punkten, zählen die späteren weiter (`kvonr-<__kvonr>-2`).
- **Punkt ohne Vorlage** (Eröffnung, Mitteilungen, Anfragen, Gliederungspunkte wie „Bauordnung“): keine stabile
  Quelle der Kennung. Er heißt nach seiner Nummer (`nr-3.2`, im nichtöffentlichen Teil `nr-N1` wie „N 1“ auf der
  Seite), ohne Nummer nach seiner Position (`pos-7`). Nach einer Einfügung davor trägt die Kennung einen anderen
  Punkt; Work hängt seine Daten über den fachlichen Anker um (#547). Bekommt ein Punkt nachträglich eine Vorlage,
  erhält er eine neue Kennung.
- **Punkte, die die Tagesordnung nicht mehr liefert** (abgesetzt, nachträglich mit Vorlage, umnummeriert ohne
  Vorlage), markiert der Abruf nach derselben Regel wie Sitzungen und Gremien als gelöscht (`quelle_geloescht`,
  Ereignis `ris.object.depublished`, nichtöffentliche Punkte nur nichtöffentlich): nur in Vollabgleichen ohne
  Fehler, nur für Sitzungen, deren Tagesordnung der Lauf gelesen hat (Seite lesbar, mindestens ein Punkt), und erst
  nach `SCRAPER_TOMBSTONE_FULL_CRAWLS` solchen Läufen in Folge. Liest ein Vollabgleich die Sitzung nicht (oder gar
  keine Tagesordnung), beginnt die Zählung ihrer Punkte von vorn. Nur Punkte in der Form seit #863; Zähler in
  `scraper_state.missing.agendaitem`. Taucht ein Punkt wieder auf, hebt der Upsert die Markierung auf.
- **Bremse je Sitzung:** Für Tagesordnungspunkte gilt nicht die Bremse je Quelle (`SCRAPER_TOMBSTONE_MAX_MISSING`),
  sondern je Sitzung: Fehlt mehr als die Hälfte ihrer Punkte, etwa weil ein ganzer Teil der Seite fehlt, zählt für
  diese Sitzung nichts, und ihre Zähler bleiben stehen. Was der Abruf vor #863 nie gelöscht hat, hält so den Abgleich
  der übrigen Sitzungen nicht an. `last_run.agenda_braked` nennt gebremste Sitzungen und fehlende Punkte; die Quelle
  bekommt dafür keine Warnung im Betriebsmonitor.

**Umstellung des Bestands.** Bis Issue #863 war die Nummer die Kennung (`…#agendaitem/3.2`, `N1`). Der erste Abruf
einer Sitzung mit der neuen Form schreibt ihre Punkte in place um: `external_id` neu, `id` bleibt (wie beim Umzug
einer Quelle, ADR `docs/adr/20260929-kanonisches-modell.md`). Mit um ziehen die Kennung in `raw_json` des Punkts, die
Verweise der Beratungen (Spalte `agenda_item_external_id` und `raw_json.agendaItem`) und die Tagesordnung in
`raw_json` der Sitzung; der Änderungsfeed meldet dabei nichts, und Ereignisse verweisen auf die Zeile im Bestand.
Notizen, Positionen und Suchindex hängen an der Zeile und bleiben gültig; `check_ris_ids` zählt die Punkte danach
als „Kennung abweichend“, das ist gewollt. Zuordnung:

1. Punkt mit Vorlage: die Zeile mit derselben Beratung, auch wenn die Nummer sich seit dem letzten Abruf geändert hat.
2. Punkt ohne Vorlage: die Zeile ohne Vorlage mit demselben Namen und gleich öffentlich, wenn der Name auf beiden
   Seiten nur einmal vorkommt; sonst die Zeile unter seiner bisherigen Nummer (ohne Vorlage, gleich öffentlich),
   die der Abruf bisher überschrieben hätte.
3. Übrige Zeilen (der Punkt steht nicht mehr auf der Tagesordnung) bekommen die Kennung nach ihren eigenen Angaben
   (`kvonr-…`, `nr-…`, bei Bedarf mit Zählung) und fallen dann unter den Löschabgleich.

Die abgelöste Kennung bleibt als `mandari:previousId` an Punkt und Tagesordnung stehen; der Abruf schreibt sie bei
jedem Speichern wieder dazu. Sitzungen, die kein Abruf mehr liest (außerhalb des Kalenderfensters), behalten ihre
Kennungen. Eine Kennung der alten Form vergibt der Adapter nie wieder; die behaltene `id` stößt deshalb mit keiner
neuen Zeile zusammen.

**Nicht ohne Rückweg zurückfallen.** Ein Ingestor von vor #863 vergibt wieder die Nummer als Kennung und will mit der
`id` einer umgeschriebenen Zeile eine neue anlegen: Der Primärschlüssel ist vergeben, und der ganze Abruf der Quelle
bricht ab. Vor einem Rückfall je SessionNet-Quelle den Daemon für die Quelle anhalten (`is_active = false`) und

```bash
docker compose exec ingestor python -m src.main top-kennungen-zurueck --source <URL der Quelle>              # zählt
docker compose exec ingestor python -m src.main top-kennungen-zurueck --source <URL der Quelle> --ausfuehren # schreibt
```

ausführen. Der Befehl gibt umgeschriebenen Zeilen genau ihre abgelöste Kennung zurück (`mandari:previousId`); danach
passt jede `id` wieder zu ihrer Kennung. Er endet mit Fehler, wenn Zeilen ohne Rückweg bleiben; dann nicht
zurückfallen. Punkte, die seit der Umstellung neu angelegt wurden, bleiben in der neuen Form, und der ältere Abruf
legt sie ein zweites Mal an (Dublette, kein Abbruch).

`--neue-punkte` schreibt auch diese Punkte auf die Kennung um, die der ältere Abruf vergäbe, sofern frei. Ihre `id`
passt danach nicht mehr zur Kennung. Nur für einen dauerhaften Rückfall verwenden: **Wird nach einem Rückweg mit
`--neue-punkte` wieder auf den neuen Abruf umgestellt, kann er solchen Zeilen eine andere als ihre ursprüngliche
Kennung geben; liefert die Seite später die ursprüngliche, scheitert der Abruf am Primärschlüssel.** Ohne
`--neue-punkte` ist ein späteres erneutes Umstellen sicher: Es läuft wie die erste Umstellung.

### Änderungserkennung & Löschungen

- **Listen-Diffing**: Je Kalendermonat wird ein Hash der Sitzungsliste in
  `sync_config["scraper_state"]["list_snapshots"]` gehalten; unveränderte
  Monate werden im inkrementellen Lauf übersprungen.
- **Content-Hash je Entität**: `mandari:contentHash` im `raw_json`;
  Upsert nur bei Differenz. `modified` ist die Crawl-Zeit des letzten
  echten Updates — unsere eigene OParl-Ausgabe bleibt damit inkrementell
  konsumierbar.
- **Verschwinden ≠ Löschen**: Objekte, die in **3 aufeinanderfolgenden
  Full-Crawls** (konfigurierbar: `SCRAPER_TOMBSTONE_FULL_CRAWLS`) nicht
  mehr gesehen wurden, werden per `mark_entity_deleted` tombstoned
  (`deleted=true`, ES-Dokument entfernt) — nie physisch gelöscht.
  Taucht ein Objekt wieder auf, hebt der Upsert-Pfad den Tombstone
  automatisch auf. Erfasst werden derzeit Sitzungen im Crawl-Fenster und
  Gremien (konservativ, um Historie außerhalb des Fensters nie fälschlich
  zu tombstonen).
- **Nur vollständige Full-Crawls zählen** (Issue #556): Ist eine Seite
  nicht lesbar (Netzfehler, Zeitüberschreitung, 4xx, 5xx) oder keine
  SessionNet-Seite, endet der Crawl am Detailseiten-Budget oder fehlt ein
  Kalendermonat, bleibt der betroffene Typ in diesem Lauf unvollständig:
  Seine Zähler bleiben stehen. Eine Sitzung, die der Kalender nennt, deren
  Seite aber nicht lesbar ist, gilt als gesehen. `scraper_state.last_run`
  nennt `complete`, `failed_pages` (davon tote Verweise: `gone_pages`) und
  je Typ den Grund (`incomplete`).
- **Keine SessionNet-Seite** ist jede Seite ohne das SessionNet-Layout
  (Klassen `smc…`), also Sperr-, Prüf- und Hinweisseiten mit Status 200 –
  auch wenn sie den Produktnamen nennen: Prüfseiten übernehmen die
  angefragte Adresse (üblicher Installationspfad `/sessionnet/…`) in
  Formular, Weiterleitung oder Titel. Eine Kalenderseite muss zudem die
  Tageszeilen des Monats tragen (`td.silink`, auch an Tagen ohne Sitzung);
  fehlen sie, ist der Monat nicht lesbar und ergibt keine leere Liste.
  Die Fehlerseite von SessionNet trägt dessen Layout und wird eigens
  erkannt (siehe „Was der Adapter extrahiert“, Issue #1075).
- **Bremse**: Fehlen in einem Lauf mehr als 10 Objekte eines Typs
  (`SCRAPER_TOMBSTONE_MAX_MISSING`), zählt der Lauf keines davon
  (`last_run.tombstone_braked`, Konsole „gebremst“) – Quelle prüfen. Der
  Betriebsmonitor zeigt die Quelle dann als „Warnung“ („Löschabgleich
  gebremst“), der Admin nennt unter „Scraper-Status“ gebremste und
  unvollständige Typen.
- **Aktualität**: Der Admin zeigt je Quelle den letzten vollständigen
  Abgleich („Vollständig abgeglichen“). Vollständig heißt: jede Liste ganz
  gelesen und keine Seite gestört (Netzfehler, Zeitüberschreitung, 4xx außer
  404/410, 5xx, Sperr- oder fremde Seite). Ein toter Verweis auf eine
  Detailseite (die Quelle antwortet selbst mit 404/410) und eine einzelne
  nicht auswertbare Detailseite (etwa eine Vorlage ohne Betreff) zählen
  nicht, sonst rückte die Aktualität bei einem dauerhaft toten Verweis nie
  vor; gehäuft fallen sie über die Parse-Quote auf (unter 80 % gilt der
  Lauf als fehlerhaft und damit nicht als vollständig). Ein abgebrochener
  Crawl setzt `last_sync` und den Fehlerstatus der Quelle nicht mehr
  zurück; nach mehreren Fehlschlägen greift die Schonung wie bei
  OParl-Quellen.

### Monitoring

- Prometheus: `mandari_ingestor_scraper_pages_fetched_total`,
  `mandari_ingestor_scraper_parse_failures_total{page_type=…}`,
  `mandari_ingestor_scraper_parse_quota` je Quelle.
- Fällt die Parse-Quote eines Laufs unter 80 %
  (`SCRAPER_PARSE_QUOTA_WARN`), wird gewarnt und der Lauf als fehlerhaft
  im SyncLog vermerkt — typisches Symptom eines Frontend-Redesigns der
  Instanz (Parser-Bruch).
- Golden-File-Tests (`ingestor/tests/test_sessionnet_parser.py`) mit
  eingefrorenen HTML-Fixtures zweier realer Instanzen und einer pseudonymisierten Instanz mit
  mehreren Körperschaften (`tests/test_sessionnet_mehrere_koerperschaften.py`) sichern die Parser
  in CI ab; anonymisierte Ausschnitte weiterer Instanzen stehen in `tests/test_sessionnet_luecken.py`.
- robots-Sperren erscheinen als Fehlerklasse `robots_blocked` im
  Betriebsmonitor (Admin → Monitoring) und in der Alarmmail, mit Grund und
  Empfehlung; die Quelle wird täglich erneut geprüft (#116).

---

## 2. ALLRIS via oparl-bridge (externer Container)

**ALLRIS 4/net** (CC e-gov) rendert sein Frontend per Apache-Wicket/Ajax —
klassisches HTML-Scraping reicht dort nicht. Bietet die Instanz OParl, gilt Abschnitt 8: OParl liefert die
Struktur, die Detailseiten (feste Adressen, serverseitig gerendert) ergänzen Beschlüsse und Texte. Für die klassische Oberfläche von
ALLRIS 3 (`/bi/*.asp`) gibt es den Adapter `scraper:allris3` (Abschnitt 7).
[Aeroid/oparl-bridge](https://github.com/Aeroid/oparl-bridge) (MIT,
FastAPI + Playwright + SQLite) scrapt eine ALLRIS-Instanz (Wicket-UI plus
die XML-API der ALLRIS-Windows-App, `/app01`) und publiziert die Daten als
OParl-1.1-API. Mandari konsumiert diese API als **ganz normale
OParl-Quelle** — null Änderungen am Ingestor-Kern.

**Gepinnte Version: `v0.2.0`**
(Commit `930d0a6a9005c79758dfaaa6ea52b044158e17a0`, 2026-06-14).
Kein Fork im Mandari-Repo — die Bridge ist eine externe Abhängigkeit;
Updates bewusst durch Neu-Pinnen übernehmen.

Bewertungs-Kurzfassung (Code-Review 2026-07-20):

- Funktionsfähig und aktiv gepflegt; eigene Tests + OParl-Validierungs-
  Skript (`scripts/validate_oparl.py`); saubere Struktur
  (scraper/normalizer/db/api getrennt).
- Ein Deployment je ALLRIS-Instanz (keine Mandantenfähigkeit).
- OParl-Ausgabe: Listen ohne Pagination (`links: {}`) und ohne
  `modified_since`-Filter — für unseren Ingestor unkritisch: er folgt
  `links.next` nur wenn vorhanden und vergleicht Objekte ohnehin
  client-seitig (`batch_check_entities_exist`); überzählige
  Query-Parameter ignoriert die Bridge.
- Initial-Sync historischer Daten dauert je nach Kommune 10–40 Minuten
  (Playwright); PDFs werden on-demand geproxiet, nicht gespeichert.
- Kein offizielles Docker-Image → eigenes Dockerfile nötig (Beispiel
  unten). Playwright/Chromium bleiben damit aus dem Ingestor-Container
  heraus.

### Deployment (Beispiel)

Beispieldateien: [`docs/examples/oparl-bridge.Dockerfile`](examples/oparl-bridge.Dockerfile)
und [`docs/examples/docker-compose.oparl-bridge.yml`](examples/docker-compose.oparl-bridge.yml).

```bash
# Image einmalig aus der gepinnten Upstream-Version bauen
docker build -f docs/examples/oparl-bridge.Dockerfile \
  -t mandari/oparl-bridge:v0.2.0 \
  https://github.com/Aeroid/oparl-bridge.git#v0.2.0
```

```yaml
# Auszug: ein Bridge-Container je ALLRIS-Kommune
services:
  oparl-bridge-musterstadt:
    image: mandari/oparl-bridge:v0.2.0
    environment:
      OPARL_ALLRIS_BASE_URL: "https://ratsinfo.musterstadt.de/allris"
      OPARL_API_BASE_URL: "https://oparl-bridge.musterstadt.example"
      OPARL_BODY_NAME: "Stadt Musterstadt"
      OPARL_SCRAPER_DELAY_MS: "2000"
    volumes:
      - oparl_bridge_musterstadt:/data
    restart: unless-stopped
```

### Anbindung in Mandari

1. Bridge-Container starten, initialen Sync abwarten
   (`oparl-bridge-sync`-CLI bzw. UI der Bridge), OParl-Ausgabe prüfen:
   `curl https://<bridge-host>/` (System-Objekt) und `/bodies`.
2. Quelle im Django-Admin anlegen:
   - **URL**: System-Endpoint der Bridge (z. B. `https://<bridge-host>/`)
   - **Sync config**: `{"source_type": "bridge:allris"}`
3. Sync auslösen — die Quelle verhält sich wie jede OParl-API. Da die
   Bridge kein `modified_since` filtert, greift automatisch der
   client-seitige Abgleich des Ingestors (vorhandene Mechanik, Issue #22).

---

## 3. Abrufregeln

Kennung, robots.txt, Takt je Server, Weiterleitungen sowie Fehler und Schonung gelten für Scraper wie für jede andere
Quelle; verbindlich beschreibt sie [`ABRUFREGELN.md`](ABRUFREGELN.md). Für Scraper heißt das vor allem:

- Takt `scraper.rate_limit_seconds` (Standard 2 s, nie unter 1 s), je Quelle streng nacheinander
  ([Takt je Server](ABRUFREGELN.md#takt-je-server)).
- Eine abweichende Kennung je Quelle steht im Feld „User-Agent“ der Quelle ([Kennung](ABRUFREGELN.md#kennung)).
- Ausnahmen von der robots.txt nur mit Freigabe und Vermerk (`manage.py robots_override`), Überblick mit
  `manage.py robots_report` ([robots.txt](ABRUFREGELN.md#robotstxt), `docs/MONITORING.md`).
- Keine Umgehung von Logins, CAPTCHAs oder Session-Schranken, nur öffentliche Bürgerinfo-Bereiche.
- Vollabgleiche laufen nachts im Zeitfenster ([Vollabgleich](ABRUFREGELN.md#vollabgleich)). Beim Onboarding einer
  Kommune wächst der Rückstand der Texterkennung sprunghaft; Kommunen deshalb einzeln aufschalten.

## 4. Ausgeschlossene Systeme

Für gehostetes **Sternberg RIM** (JavaScript-verifizierende WAF, opake Kennungen),
**regisafe** und **komuna** (`Disallow: /`, Single-Page-Apps) bauen wir keinen
Adapter und umgehen nichts; robots.txt ist nach § 44b UrhG ein Nutzungsvorbehalt.
Stattdessen bieten wir der Kommune den Kooperationspfad an (OParl aktivieren oder
unseren User-Agent per robots.txt erlauben). Begründung je System, Wiedervorlage und
Textvorlage: [ADR 2026-09-17](adr/20260917-kein-scraping-sternberg-regisafe-komuna.md).

## 5. Opt-out und Entfernen von Inhalten

Wie wir eine Quelle drosseln oder abschalten, Inhalte entfernen und Opt-out-Wünsche abwägen, steht in
[`ABRUFREGELN.md`, Opt-out und Entfernen von Inhalten](ABRUFREGELN.md#opt-out-und-entfernen-von-inhalten). Bei
Scraper-Quellen drosselt `scraper.rate_limit_seconds`, nicht `request_interval`.

## 6. OParl 1.0 anbinden (more! rubin auf gremien.info)

Streng genommen keine Nicht-OParl-Quelle, aber der gleiche Anbindungsweg:
more! rubin liefert auf `*.gremien.info` standardmäßig **OParl 1.0** — auch
ohne Registrierung bei der Kommune. Der Ingestor toleriert die 1.0-Eigenheiten
seit Issue #122; die Kommune muss nichts freischalten.

### Erkennungsmerkmale

| Merkmal | Beobachtung (drei geprüfte Mandanten, September 2026) |
|---|---|
| System-URL | `https://<mandant>.gremien.info/oparl/system` (auch `/oparl` liefert das System) |
| Namespace | `oparlVersion` und alle `type`-URLs unter `https://schema.oparl.org/1.0/` |
| 1.1-Pfade | `/oparl/v1.1/...` antwortet mit **HTTP 200** und einem Fehlerobjekt `{"type": ".../1.0/Error", "message": "Requested class doesn't exist."}` |
| Body-Liste | `system.body` zeigt auf `/oparl/Body` (Standard-Liste mit `data[]`, `pagination`, `links`) |
| Body-Felder | nur `organization`, `person`, `meeting`, `paper`; **keine** Listen für Membership, AgendaItem, File, Location; `legislativeTerm` und `location` eingebettet |
| Eingebettete Objekte | Membership im Person-Objekt, AgendaItem/Dateien in Meeting, `mainFile`/`auxiliaryFile`/`consultation` in Paper (inkl. Volltext im Feld `text`) |
| Zeitstempel | `created` = `modified` = Abrufdatum um Mitternacht bei **allen** Objekten; Organisationen ganz ohne Stempel |
| `modified_since` | wird stillschweigend ignoriert (Parameter fehlt in `links.self`/`links.next`, `totalElements` unverändert) |
| Sortierung | Paper aufsteigend (neueste auf der letzten Seite), Meetings absteigend |
| Vendor-Felder | `more-it-solutions:internal`, `more-software-gmbh:faction_id`, … werden ignoriert, bleiben im `raw_json` |
| robots.txt | `Disallow: /config/` und `/documents.php` — die OParl-Pfade sind erlaubt |

### Was der Ingestor daraus macht

- **Autodiscovery**: Fehlerobjekt oder 404 auf einem 1.1-Pfad → Rückfall auf
  die 1.0-Pfadvarianten (`/oparl/system`, dann `/oparl`). Die erkannte Version
  landet in `OParlSource.oparl_version` (Admin, schreibgeschützt). Nur bei
  "Pfad existiert nicht"-Signalen, nie bei Timeouts oder 5xx.
- **Fehlerobjekte** werden nie als Datensatz verarbeitet.
- **Ignoriertes `modified_since`** wird an den Listen-Links erkannt; der Host
  steht dann als „filtert nicht“ in `sync_config["unfiltered_hosts"]` dieser
  Quelle, ihre Folgelisten senden den Parameter nicht mehr. Andere Quellen,
  auch auf demselben Server, betrifft der Vermerk nicht (Issue #1041).
- **Änderungserkennung ohne Zeitstempel**: Objekte mit synthetischem oder
  fehlendem `modified` bekommen wie Scraper-Quellen einen Content-Hash
  (`mandari:contentHash` im `raw_json`). Der inkrementelle Lauf upsertet nur
  bei Inhaltsänderung; die Early-Stop-Regel (fünf unveränderte Seiten) greift
  damit wieder.
- **Ergebnis aus der Beschlussdatei** (Issue #2041): more! rubin füllt
  `AgendaItem.result` nicht. Nach der Sitzung hängt am Punkt eine
  Beschlussdatei, deren Text OParl mitliefert (`resolutionFile.text`). Der
  Ingestor übernimmt daraus den förmlichen Beschlusssatz im Wortlaut als
  Ergebnis und markiert ihn (`result_from_file`, in der Schnittstelle
  `mandari:resultFromFile`). Das Datum im Beschlussfeld muss der Sitzungstag
  sein; ein Auszug aus der Niederschrift muss die Nummer des Punkts nennen und
  dazu seinen Titel oder eine Vorlagennummer. Teilabstimmungen, Änderungsanträge
  und Texte mit mehreren Beschlüssen ohne eindeutige Schlussabstimmung bleiben
  ohne Ergebnis
  (`shared/mandari_oparl/beschlussdatei.py`). In Darmstadt gelingt das bei 92 %
  der Punkte mit Vorlage seit 2014 (Bestand vom 29.12.2026).
  Die übrigen Mandanten (Castrop-Rauxel, Gladbeck, Mettmann, Ochtrup, Altenbeken,
  Kreis Recklinghausen, Regionalverband Ruhr) und Herzogenrath (ALLRIS, dort in
  `resolutionText`) nennen das Ergebnis in einer festen Formel:
  „Abstimmungsergebnis: 20 Ja-Stimmen, 12 Nein-Stimmen“, „Der Kreistag
  beschließt einstimmig: …“, „nimmt den Bericht zur Kenntnis“. Sie liest
  `shared/mandari_oparl/abstimmungsformel.py` und gibt einen kurzen Text aus wie
  „mehrheitlich angenommen (20 Ja-Stimmen, 12 Nein-Stimmen)“.
  „Einstimmig“ sagt allein nichts über den Ausgang. Was entschieden wurde, liest
  `shared/mandari_oparl/entscheidungssatz.py` aus dem Beschluss davor:

  | Beschluss und Abstimmung | Ergebnis |
  | --- | --- |
  | „Dem Antrag wird nicht zugestimmt.“ einstimmig | einstimmig abgelehnt |
  | „Der Anregung wird nicht gefolgt.“ 14 Ja, 2 Nein | mehrheitlich abgelehnt (14 Stimmen für die Ablehnung, 2 dagegen) |
  | „Die Vorlage wird in den Rat verwiesen.“ einstimmig | einstimmig in den Rat verwiesen |
  | „Der Punkt wird auf die nächste Sitzung verschoben.“ | auf die nächste Sitzung vertagt |
  | „Der Ausschuss empfiehlt einstimmig, den Antrag abzulehnen.“ | einstimmig Ablehnung empfohlen |

  Ohne Ergebnis bleiben Änderungsanträge, abgelehnte Anträge zu einer Vorlage
  (die Vorlage selbst ist damit nicht abgelehnt), mehrere Abstimmungen mit
  verschiedenem Ausgang und Beschlüsse, die teils zustimmen und teils ablehnen.
  Zurückgewiesene Stellungnahmen zu einem Plan ändern nichts am Beschluss über den
  Plan. more! rubin liefert Beschlüsse von vor 2014 durchgehend kleingeschrieben;
  aus ihnen nennt das Ergebnis nur „in den Ausschuss“, nicht dessen Namen.

  In Herzogenrath nennt die Quelle zu rund 6.660 Punkten selbst ein Ergebnis. Der
  Vergleich: 79 % gleich, 6 % „zur Kenntnis genommen“ statt „beschlossen“ oder
  umgekehrt, 14 % leer. In 35 Fällen steht dort „beschlossen“ oder „zur Kenntnis
  genommen“, im Text aber eine Ablehnung: Die Quelle meint den Beschluss, den
  Antrag abzulehnen. Ihre eigene Angabe geht immer vor.
  Weitere Schreibweisen vor einer Erweiterung am Bestand der Kommune messen. Den
  vorhandenen Bestand trägt ohne einen Abruf nach:
  `manage.py ergebnisse_aus_beschlussdateien --kommune <Kennung>` (vorher mit
  `--nur-zaehlen`).

### Grenzen

- Aufsteigend sortierte Listen (Paper): neue Vorlagen stehen am Ende, der
  inkrementelle Lauf bricht vorher ab. Sie kommen spätestens mit dem
  nächsten Vollabgleich, geplant einmal je Nacht im Zeitfenster der Quelle
  ([`ABRUFREGELN.md`, Vollabgleich](ABRUFREGELN.md#vollabgleich)).
- Ein Voll-Sync zieht die komplette Liste (Beispiel: 34 Paper-Seiten à
  100 Objekte mit Volltext, ca. 0,6 MB je Seite). Kommunen einzeln
  aufschalten, nicht Dutzende an einem Tag.
- Volltexte kommen bereits im JSON (`text`); PDFs müssen dafür nicht geladen
  werden. Die OCR-Queue behandelt sie wie sonst auch.
- Löschungen werden über `deleted: true` geliefert; ob more! rubin gelöschte
  Objekte in den Listen behält, ist nicht belegt.

### Quelle anlegen

1. System-URL prüfen (eine Anfrage, unser User-Agent):

   ```bash
   curl -sS -A "mandari-ingestor (+https://mandari.de/ingestor/; support@mandari.de)" \
     https://<mandant>.gremien.info/oparl/system | head -c 400
   ```

   Erwartet: `"oparlVersion":"https://schema.oparl.org/1.0/"` und `"body":".../oparl/Body"`.

2. Quelle und Bodies anlegen — das Kommando folgt der Body-Liste inklusive
   Paginierung und speichert `oparl_version`:

   ```bash
   python manage.py add_oparl_source "https://<mandant>.gremien.info/oparl/system"
   ```

   Die Quelle ist danach inaktiv, alle neuen Bodies sind ungelistet (Issue #555).
   Verbandsgemeinden liefern mehrere Bodies (Ortsgemeinden, Zweckverbände);
   die gewünschten Bodies nach der Prüfung im Admin listen (`is_listed`), die
   übrigen ungelistet lassen oder löschen. Ist die Quelle schon registriert,
   bleibt ihr Status (aktiv oder abgeschaltet) unverändert. Hängt eine Kommune
   schon an einer anderen Quelle, bricht der Befehl ab, ohne etwas zu schreiben.

3. Erstlauf als Vollabgleich von Hand im Container `ingestor`:
   `python -m src.main sync --source <Adresse der Quelle> --full` (Adresse wie in
   `list-sources`). Die Admin-Aktion „Vollständiger Sync“ schickt erst bei einer
   aktiven Quelle einen Auslöser, und regelmäßig gleicht der Daemon die Quelle erst
   ab, wenn sie im Admin aktiviert ist. Nach dem Vollabgleich prüft der Ingestor
   den Filter; im Log steht
   „modified_since-Prüfung für <mandant>.gremien.info: ignored".

4. Nach dem ersten inkrementellen Lauf im Admin prüfen: `oparl_version = 1.0`,
   `sync_config.unfiltered_hosts` enthält den Host (Vermerk „filtert nicht“,
   gilt nur für diese Quelle, Issue #1041), im SyncLog stehen nur noch
   wenige neue/aktualisierte Objekte.

5. Geo-Daten zuordnen (OSM-Grenze, Gemeindeschlüssel, Kartenausschnitt,
   Straßen, Adressen; Zweckverbände und Gesellschaften als „keine
   Gebietskörperschaft“), erst als Probelauf:

   ```bash
   python manage.py resolve_body_geodata --source <mandant>.gremien.info --dry-run
   python manage.py resolve_body_geodata --source <mandant>.gremien.info
   ```

   more! rubin liefert keinen Gemeindeschlüssel; die Ortsgemeinden werden per
   Name im Gebiet der Verbandsgemeinde gefunden. Mehrdeutiges steht danach im
   Admin unter „Geo-Vorschläge“. Einzelheiten: `docs/INSIGHT_GEO.md`.

## 7. ALLRIS 3 anbinden (klassische ASP-Oberfläche)

Der Adapter `scraper:allris3` (`ingestor/src/scrapers/allris3.py`, Issue #121) liest die klassische
Oberfläche von ALLRIS 3 (CC e-gov). Sie ist serverseitig gerendert, mit dreistelligen Seitenkürzeln
unter `/bi/`: `si010_e.asp` (Sitzungskalender), `to010.asp?SILFDNR=…` (Sitzung),
`vo020.asp?VOLFDNR=…` (Drucksache). Geprüft ist der Adapter an Seiten von ALLRIS net 3.9.5; Vorbild für
Seitenauswahl und Selektoren ist das Projekt [bv-hh](https://github.com/bv-hh/bv-hh) (MIT), von dort
stammen auch die Testseiten (`ingestor/tests/fixtures/scrapers/allris3/`). ALLRIS 4 (Wicket-Oberfläche
unter `/public/`) ist ein anderes Produkt, siehe Abschnitt 2.

### Vor dem Anlegen

- **Zensus:** `probe-ris <Adresse>` erkennt ALLRIS 3 und schlägt ohne OParl und ohne robots-Sperre
  `{"scraper": "allris3", "base_url": "…/bi"}` vor; die Basis-URL kommt aus den Verweisen der Startseite (nach
  Weiterleitungen), die robots-Prüfung gilt für sie.
  Bietet die Instanz OParl, hat OParl Vorrang.
- **robots.txt:** verbindlich wie bei jeder Quelle ([`ABRUFREGELN.md`, robots.txt](ABRUFREGELN.md#robotstxt)). Sperrt sie die Basis-URL, ruft der
  Ingestor nichts ab, und die Quelle bekommt die Fehlerklasse `robots_blocked`. Eine solche Quelle wird erst
  nach einer Zustimmung des Betreibers eingeschaltet, mit Vermerk:
  `manage.py robots_override <quelle> --scope api --note "…"` (wer hat wann zugestimmt, `docs/MONITORING.md`).
- **Neue Quellen starten inaktiv:** „Aktiv“ erst nach dem Probelauf setzen (Abschnitt 1, Schritt 3 und 4).

### Quelle anlegen

Admin → Insight → OParl-Quellen → Hinzufügen, die URL ist die Basis-URL:

```json
{
  "source_type": "scraper:allris3",
  "scraper": {
    "base_url": "https://ratsinfo.example.org/bi/",
    "body_name": "Stadt Musterstadt",
    "max_detail_pages": 50,
    "oldest_paper_id": 1000000
  }
}
```

| Schlüssel | Default | Bedeutung |
|---|---|---|
| `base_url` | – (Pflicht) | Verzeichnis der `*.asp`-Seiten, meist `…/bi/` |
| `body_name` | "Unbekannte Kommune" | Anzeigename des Bodies (eine Körperschaft je Basis-URL) |
| `oldest_paper_id` | – (kein Rückwärtszählen) | Untergrenze der Drucksachen-Kennung (`VOLFDNR`), bis zu der Vollabgleiche von der neuesten Drucksache rückwärts zählen |
| `paper_backfill_per_run` | `200` | Höchstens so viele Kennungen fragt ein Vollabgleich beim Rückwärtszählen ab, auch ohne `max_detail_pages`; der nächste setzt beim gemerkten Stand fort |
| `max_detail_pages` | unbegrenzt | Obergrenze der Detailseiten je Lauf: Sitzungen, Tagesordnungspunkte (`to020`), Drucksachen, Mitgliederlisten. Eine angefangene Sitzung liest der Lauf zu Ende |
| `rate_limit_seconds`, `calendar_window_days`, `full_window_days`, `members_on_full_only` | wie bei SessionNet | siehe Abschnitt 1, Schritt 3 |

`variant` und `bodies` gibt es bei ALLRIS 3 nicht. Die Schlüssel außerhalb von `scraper`
(`request_interval`, `sync_window`, `robots_override` …) gelten wie bei jeder Quelle.

### Was der Adapter liest

| ALLRIS-Seite | OParl-Entität | external_id |
|---|---|---|
| Basis-URL | Body | `https://<host>/bi/` |
| `si010_e.asp?MM=…&YY=…` | Sitzungen des Monats; ohne veröffentlichte Tagesordnung nur Name, Zeit und Raum aus dem Kalender | – |
| `to010.asp?SILFDNR=` | Meeting: Bezeichnung, Gremium, Datum, Zeit, Raum, Ort, Tagesordnung | `…/to010.asp?SILFDNR=N` |
| TOP in `to010` | AgendaItem: Nummer, Titel, öffentlich (Kennzeichen Ö/N), Beschlussart (`result`) | `…/to020.asp?TOLFDNR=N` |
| `to020.asp?TOLFDNR=` (nur vergangene Sitzungen) | am AgendaItem: `resolutionText` (Beschluss und Abstimmungsergebnis), `mandari:minutes` (Wortprotokoll) | – |
| `vo020.asp?VOLFDNR=` | Paper: Nummer (`reference`), Betreff, Art, `mandari:explanation` (Sachverhalt), `mandari:proposal` (Beschlussvorschlag, Petitum) | `…/vo020.asp?VOLFDNR=N` |
| TOP ↔ Drucksache | Consultation | `…/vo020.asp?VOLFDNR=N#consultation/<TOLFDNR>` |
| Gremium einer Sitzung (`au020`, `pa020`) | Organization „Gremium“ (Ausschuss bzw. Hauptorgan) | `…/au020.asp?AULFDNR=N`, `…/pa020.asp?PALFDNR=N` |
| `fr010.asp`, `fr020.asp?FRLFDNR=` | Organization „Fraktion“ | `…/fr020.asp?FRLFDNR=N` |
| Mitglieder in `au020`, `pa020`, `fr020` (Vollabgleich) | Person, Membership (Art der Mitarbeit, Stimmrecht) | `…/kp020.asp?KPLFDNR=N`, ohne Personenseite `<Basis-URL>#person/<Name>` |

- **Drucksachen** findet der Adapter über die Tagesordnungen der gelesenen Sitzungen und über die Liste
  `vo040.asp` (erste Seite, neueste zuerst): im Änderungsabgleich nur Drucksachen, die neuer sind als beim
  letzten Lauf (`scraper_state.list_snapshots.vo040`), im Vollabgleich alle der Liste. Die neueste Kennung
  rückt nur vor, wenn alle Drucksachen gelesen sind.
- **Rückwärtszählen** (nur Vollabgleich, nur mit `oldest_paper_id`): Kennungen von der neuesten bzw. vom
  gemerkten Stand abwärts bis zur Untergrenze, je Lauf höchstens `paper_backfill_per_run` Abrufe (Standard 200)
  und nie über `max_detail_pages`. Der Stand (nächste Kennung) steht in
  `scraper_state.list_snapshots.vo020_backfill` und rückt erst vor, wenn der Läufer die Drucksachen davor
  gespeichert hat; der nächste Vollabgleich setzt dort fort. Unter der Untergrenze ist das Rückwärtszählen
  fertig; eine tiefere Untergrenze setzt es fort, Löschen des Stands beginnt es neu. Lücken, die ALLRIS nicht
  herausgibt, zählen wie tote Verweise; bei einer gestörten Kennung endet es für diesen Lauf (nach ihr).
- **Gremien** kennt ALLRIS 3 ohne eigene Liste nur aus den Sitzungen; ein Gremium erscheint mit seiner ersten
  Sitzung im Fenster. Fraktionen stehen in `fr010.asp`.
- **Text:** ALLRIS 3 deklariert ISO-8859-1, schreibt aber Windows-1252; der Adapter dekodiert die Rohbytes.
  Inhalte aus Word werden Text mit Zeilenumbrüchen, Zeichen der Schriften Symbol und Wingdings werden lesbar.
  Wie in bv-hh entscheidet die Bezeichnung am Anfang eines Blocks über Sachverhalt oder Beschlussvorschlag
  („Petitum/Beschluss:“, „Beschluss:“); Bezeichnungen entfallen, Platzhalter („keine“, „---“) gelten als leer,
  Blöcke ohne Bezeichnung gehören zum Sachverhalt.

### Änderungserkennung und Löschungen

- **Listen-Diffing** je Kalendermonat und **Content-Hash** je Objekt wie bei SessionNet. Ein Kalendermonat
  ändert sich auch, wenn eine Niederschrift erscheint; dann liest der Änderungsabgleich den Monat neu. Als
  gelesen gilt ein Monat erst, wenn keine seiner Seiten gestört war und das Budget reichte; sonst liest ihn der
  nächste Änderungsabgleich wieder.
- **Nicht öffentlich:** Leitet ALLRIS auf die Anmeldung (`noauth.asp`) um oder zeigt die angefragte Seite
  „Keine Information verfügbar“ außerhalb der Abschnitte aus Word (im Wortprotokoll darf der Satz stehen), zählt
  die Seite wie ein toter Verweis, nicht als Störung. Sperrt die robots.txt die Anmeldeseite, folgt der Abruf der
  Weiterleitung nicht und wertet die Seite ebenso. Eine Sitzung, deren Tagesordnung ALLRIS nicht herausgibt,
  schreibt der Lauf nicht neu: Sie bleibt im Bestand, wie sie ist (mit Gremium und Anschrift), und gilt als
  gesehen; neu angelegt wird sie erst mit öffentlicher Tagesordnung.
- **Fremde Seiten:** Jede Seite muss den Rahmen von ALLRIS (`div#allriscontainer`) mit genau der angefragten
  Seitenart tragen (der Kalender `si010_e` trägt `si010`), der Kalender die Tageszeilen des angefragten Monats;
  sonst ist sie nicht lesbar und ergibt nie eine leere Liste. Eine Sitzungsseite auf eine Anfrage nach einem
  Tagesordnungspunkt ist eine Störung, nicht „nicht öffentlich“.
- **Löschabgleich** nur für Sitzungen im Fenster und Tagesordnungspunkte gelesener Sitzungen, nach denselben
  Regeln wie bei SessionNet (nur vollständige Vollabgleiche, Bremse, `SCRAPER_TOMBSTONE_FULL_CRAWLS`). Gremien,
  Fraktionen, Personen und Drucksachen markiert der Adapter nie als gelöscht.
- **Gestörter Tagesordnungspunkt:** Ist eine `to020`-Seite gestört, schreibt der Lauf die ganze Sitzung nicht,
  damit gespeicherte Protokolle nicht verloren gehen; der nächste Lauf liest sie wieder.

### Grenzen

- **Keine Dateien:** ALLRIS 3 gibt Dokumente (Einladung, Niederschrift, Drucksache als PDF) nur über das
  POST-Formular `do027.asp` mit Sitzungs-Cookie heraus, Anlagen nur als befristete Kopie unter `___tmp/`. Die
  Datei-Pipeline lädt per GET von einer dauerhaften Adresse und wertet `404`/`410` als Löschsignal; eine
  befristete Adresse würde nach Ablauf gesperrt. Der Adapter legt deshalb keine Dateien an. Den Text der
  Drucksachen liest er aus der Seite selbst.
- Sachverhalt, Beschlussvorschlag und Wortprotokoll stehen im Rohdatensatz (`mandari:explanation`,
  `mandari:proposal`, `mandari:minutes`); Suche und Bürgerportal zeigen sie noch nicht.
- Kein Datum an Drucksachen (`vo020` nennt keines), keine Wahlperioden, keine Personenseiten (`kp020`).
- Protokolle (`to020`) nur für vergangene Sitzungen.

## 8. ALLRIS 4 mit OParl: Ergänzung aus den Detailseiten

Viele ALLRIS-4-Instanzen bieten OParl 1.1 unter `/public/oparl/system`. Die Schnittstelle liefert die Struktur
vollständig, aber nicht die Inhalte (Stand Herzogenrath, 11/2026, Issue #1431):

| Inhalt | OParl | Detailseite |
|---|---|---|
| Beschlusstext des Tagesordnungspunkts | leer | `to020?TOLFDNR=…`, Abschnitt „Beschluss“ |
| Abstimmungsergebnis | fehlt | `to020`, Abschnitt „Abstimmungsergebnis“ |
| Wortprotokoll je Tagesordnungspunkt | fehlt | `to020`, Abschnitt „Wortprotokoll“ |
| Beschlussvorschlag, Sachverhalt der Vorlage | fehlen | `vo020?VOLFDNR=…` |

Die Detailseiten sind serverseitig gerendert und unter der Adresse abrufbar, die im OParl-Objekt als `web` steht.
Mit `sync_config["html_ergaenzung"] = "allris4"` liest der normale OParl-Abgleich sie mit
(`ingestor/src/sync/html_ergaenzung.py`, Parser `ingestor/src/scrapers/allris4.py`):

- **Felder:** am Tagesordnungspunkt `resolutionText` (Beschluss, darunter das Abstimmungsergebnis als Text),
  `mandari:vote` (Summen `yes`/`no`/`abstain`, Art `summary`, Ergebnis aus der Beschlussart) und `mandari:minutes`;
  an der Vorlage `mandari:proposal` und `mandari:explanation`. Was OParl selbst liefert, hat Vorrang.
- **Einmal je Änderung:** Den Abruf vermerkt der Rohdatensatz (`mandari:htmlErgaenzung`: Seite, `modified` beim
  Abruf, ergänzte Felder). Jeder weitere Upsert übernimmt die gespeicherte Ergänzung, statt die Seite neu zu laden;
  eingebettete und gelistete Tagesordnungspunkte schreiben so denselben Rohdatensatz. Neu geladen wird nur, wenn
  `modified` des Objekts neuer ist und die Stempel verlässlich sind.
- **Kontingent:** höchstens `html_ergaenzung_je_lauf` Seiten je Lauf (Standard 1.500, `0` = nur Übernahme aus dem
  Bestand). Der Bestand kommt so über mehrere Läufe nach; für einen schnellen Erstabgleich den Wert einmalig
  erhöhen. Mit dem Ende des Abruffensters lädt die Ergänzung nichts mehr.
- **Abruf:** gleicher Takt je Host, gleiche Kennung und dieselbe robots.txt-Prüfung (Art `api`, Ausnahme der
  Quelle) wie der OParl-Abruf; nur Seiten auf dem Host der Quelle und nur `to020`/`vo020`. Eine gestörte Seite
  bricht den Lauf nicht ab, das Objekt behält die bisherige Ergänzung.

Weitere Eigenheiten von ALLRIS 4, die der Ingestor ohne Einstellung behandelt:

- **Kennungen mit `http://`:** Kennungen und Folgeseiten nennen `http://`, der Server leitet jede Anfrage auf
  `https://` um. Nach der ersten Weiterleitung, die nur das Schema ändert, fragt der Client den Host gleich per
  `https://` an (`OParlClient.https_hosts`); die Kennungen bleiben, wie die Quelle sie nennt.
- **Stempel des Abrufs:** Mitgliedschaften und ältere Tagesordnungspunkte tragen als `created` und `modified` die
  Uhrzeit des Abrufs, und die Liste der Mitgliedschaften ignoriert `modified_since`. Solche Objekte vergleicht der
  Abgleich am Inhalt (`timestamps_unreliable`), sonst schriebe jeder Lauf alle Mitgliedschaften neu.
- **Listen `files`, `consultations`, `locations`** antworten mit HTTP 500; Dateien und Beratungen stecken
  eingebettet in Vorlagen und Sitzungen. Die Fehlversuche öffneten den Schutzschalter des Hosts und brachen
  parallel laufende Listen ab (im Erstabgleich die Tagesordnungspunkte nach Seite 6). Abhilfe je Quelle:
  `sync_config["skip_lists"] = ["file", "consultation", "location"]` – diese optionalen Listen fragt kein Lauf an
  (nur Typen aus `OPTIONAL_LIST_TYPES`, Pflichtlisten nie).
- **Personenliste ohne frühere Mandatsträger:** Die Liste der Personen enthält nur einen Teil der Personen, auf
  die Mitgliedschaften verweisen (Herzogenrath: 189 Personen, 2.344 Mitgliedschaften, davon 1.446 zu nicht
  gelisteten Personen). Solche Mitgliedschaften speichert der Abgleich nicht; die Personen einzeln nachzuladen
  ist bewusst nicht vorgesehen (ihre Datensätze enthalten teils private Anschriften).

### Grenzen

- **Keine einzelnen Anlagen:** ALLRIS 4 verlinkt Anlagen nur über sitzungsgebundene Wicket-Adressen
  (`…attachment-link`). Ohne Sitzung liefert der Server dafür eine HTML-Seite statt der Datei; die Datei-Pipeline
  kann sie nicht abrufen. Ihr Inhalt steckt im Sammeldokument, das OParl als `mainFile` der Vorlage liefert.
- Den Sitzungsort nennen weder OParl noch die Detailseiten.
- Wie bei ALLRIS 3 zeigen Suche und Bürgerportal Sachverhalt, Beschlussvorschlag und Wortprotokoll noch nicht;
  Beschlusstext und Abstimmung stehen in den Spalten des Tagesordnungspunkts.
