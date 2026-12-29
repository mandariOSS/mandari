# OParl-Aggregations-API

mandari stellt die gespiegelten Ratsinformationen aller angebundenen Kommunen als
**eigene, OParl-1.1-konforme Datenquelle** bereit (Issue #17). Statt 50+ kommunale
OParl-Endpunkte einzeln abzufragen, genügt ein einziger Endpunkt — inklusive
mandari-Anreicherungen (KI-Zusammenfassungen, Volltexte, stabile Datei-Proxies).

- **Lesend, anonym, JSON** — keine Authentifizierung nötig
- **CORS offen** (`Access-Control-Allow-Origin: *`)
- **Rate-Limit**: standardmäßig 120 Anfragen/Minute je IP (HTTP 429 bei Überschreitung)
- **Spezifikation**: https://oparl.org/spezifikation/
- **Für Datenportale**: ein Katalog je Kommune nach DCAT-AP.de, der auf diese Schnittstelle verweist
  ([DCAT_KATALOG.md](DCAT_KATALOG.md))

## Basis-URL

Die Basis-URL ist über die Umgebungsvariable `OPARL_BASE_URL` konfigurierbar
(Standard: `SITE_URL` + `/oparl`). Alle Objekt-IDs und Listen-Links werden aus
dieser Basis gebaut — die API ist damit host-unabhängig und kann auch unter einer
eigenen Subdomain (z. B. `oparl.mandari.de`) ausgeliefert werden.

Einstiegspunkt ist das System-Objekt:

```bash
curl https://mandari.de/oparl/v1/system
```

Die öffentliche Instanz auf mandari.de setzt `OPARL_BASE_URL=https://oparl.mandari.de/oparl`. Ihr Einstieg und
die Kennungen aller Objekte lauten deshalb `https://oparl.mandari.de/oparl/v1/…`; dieselben Pfade unter
`https://mandari.de/oparl/` liefern dieselben Objekte mit denselben Kennungen.

## Kommunen finden (Issue #1282)

- **Übersicht `GET /oparl/` (bzw. `/oparl/v1/`)**: Das Feld `bodyIndex` nennt jede gelistete Kommune mit `name`,
  `displayName`, `slug`, `ags` (achtstellig, soweit gepflegt), `license` (der Kommune, sonst der Installation) und
  den Adressen `body`, `paper`, `meeting`, `organization`, `person` und `web`, alphabetisch nach `displayName`. Ein Abnehmer findet so mit einem Abruf die Vorlagen einer
  Kommune, ohne alle Bodies zu laden. `bodyDirectory` verweist auf dieselbe Liste als Seite.
- **Seite „Offene Daten“ `GET /insight/offene-daten/`**: Einstieg, Beispiel und Tabelle der Kommunen für Menschen
  und Suchmaschinen, mit `DataCatalog` (schema.org). Der Fuß jeder Seite des Bürgerportals verlinkt sie, auf Seiten
  einer Kommune gleich an deren Zeile.
  Steht die Übersicht auf einer anderen Seite des Auftritts, nennt der Betrieb deren vollständige Adresse in
  `INSIGHT_OFFENE_DATEN_URL` (#1309): Dann leitet `/insight/offene-daten/` dauerhaft dorthin weiter, Fuß und
  `bodyDirectory` verweisen dorthin, und die Seite einer Kommune wird unter `<Adresse><Name der Kommune>/` erwartet.
- **Seiten einer Kommune im Bürgerportal** tragen `<link rel="alternate" type="application/json">` auf ihren Body;
  umgekehrt zeigt `Body.web` auf die Seite der Kommune (`/insight/k/<slug>/`).

Es erscheinen dieselben Kommunen wie im Bürgerportal: gelistet, nicht gelöscht, nicht vorübergehend abgeschaltet
(`hub/api/verzeichnis.py`).

## Endpunkte

| Endpunkt | Inhalt |
|----------|--------|
| `GET /oparl/v1/` | JSON-Übersicht über die API |
| `GET /oparl/v1/system` | OParl-System-Objekt (Einstiegspunkt) |
| `GET /oparl/v1/bodies` | Externe Liste aller Kommunen (paginiert) |
| `GET /oparl/v1/body/<uuid>` | Einzelne Kommune |
| `GET /oparl/v1/body/<uuid>/organizations` | Gremien der Kommune (paginiert, filterbar) |
| `GET /oparl/v1/body/<uuid>/people` | Personen der Kommune (paginiert, filterbar) |
| `GET /oparl/v1/body/<uuid>/meetings` | Sitzungen der Kommune (paginiert, filterbar) |
| `GET /oparl/v1/body/<uuid>/papers` | Vorlagen/Drucksachen der Kommune (paginiert, filterbar) |
| `GET /oparl/v1/body/<uuid>/locations` | Orte der Kommune (paginiert; am Body im Standardfeld `locationList`) |
| `GET /oparl/v1/body/<uuid>/memberships` | Mitgliedschaften der Kommune (paginiert, filterbar; am Body im Feld `membership`) |
| `GET /oparl/v1/body/<uuid>/agendaitems` | Tagesordnungspunkte der Kommune (paginiert, filterbar; am Body im Feld `agendaItem`) |
| `GET /oparl/v1/body/<uuid>/consultations` | Beratungen der Kommune (paginiert, filterbar; am Body im Feld `consultation`) |
| `GET /oparl/v1/body/<uuid>/files` | Dateien der Kommune, ohne den erkannten Text (paginiert, filterbar; am Body im Feld `file`) |
| `GET /oparl/v1/body/<uuid>/legislativeterms` | Wahlperioden der Kommune (paginiert, filterbar; am Body im Feld `legislativeTermList`) |
| `GET /oparl/v1/body/<uuid>/kommparl/changes` | Änderungsfeed der Kommune nach dem kommParl-Profil (nur wenn eingeschaltet; Abschnitt „Änderungsfeed“) |
| `GET /oparl/v1/body/<uuid>/kommparl/snapshot` | Snapshot der Kommune nach dem kommParl-Profil (NDJSON, Einstieg in den Änderungsfeed) |
| `GET /oparl/v1/body/<uuid>/changes` | Änderungsfeed in der älteren Form, abgekündigt (Wegfall frühestens am 01.12.2027) |
| `GET /oparl/v1/body/<uuid>/snapshot` | Snapshot in der älteren Form, abgekündigt (Wegfall frühestens am 01.12.2027) |
| `GET /oparl/v1/<typ>/<uuid>` | Objekt-Endpunkte aller Typen (siehe unten) |

Objekttypen für `<typ>`: `body`, `organization`, `person`, `membership`, `meeting`,
`agendaitem`, `paper`, `consultation`, `file`, `location`, `legislativeterm`.

Einbettungen gemäß OParl 1.1: `Body.legislativeTerm`, `Person.membership`,
`Meeting.agendaItem`, `Meeting.location`, `Meeting.invitation`/`auxiliaryFile`,
`Paper.consultation`, `Paper.mainFile`/`auxiliaryFile` werden als vollständige
Objekte eingebettet; alle übrigen Referenzen sind URLs auf diese API.

Die eingebetteten Objekte gibt es je Kommune zusätzlich als externe Listen (OParl 1.1, optional):
`memberships`, `agendaitems`, `consultations`, `files` und `legislativeterms`. Sie nennen dieselben Objekte
wie die Objekt-Endpunkte, mit Blättern und Zeitfiltern wie die übrigen Listen. Wer alle Dateien oder
Tagesordnungspunkte einer Kommune braucht, muss sie so nicht aus Sitzungen und Vorlagen zusammensuchen.

- `files` liefert die Dateien ohne den erkannten Text; `text` steht nur am Objekt-Endpunkt. Anlagen
  zurückgenommener Vorlagen und Sitzungen fehlen in der Liste (der Objekt-Endpunkt gibt sie gekürzt aus);
  die Rücknahme selbst steht an der Vorlage bzw. Sitzung.
- `memberships` nennt eine Mitgliedschaft bei der Kommune ihrer Person und bei der ihres Gremiums.

## Konformität zu OParl 1.1

| Eigenschaft | Ausgabe |
|---|---|
| `Organization.organizationType` | einer der sieben Werte der Spezifikation (`Gremium`, `Partei`, `Fraktion`, `Verwaltungsbereich`, `externes Gremium`, `Institution`, `Sonstiges`). Angaben der Quelle werden zugeordnet (Tabelle unten); Unbekanntes gilt als `Sonstiges`. Weicht die Angabe der Quelle ab, steht sie zusätzlich in `mandari:originalOrganizationType` |
| Zeitpunkte (`created`, `modified`, `start`, `end`, `licenseValidSince` …) | `yyyy-mm-ddThh:mm:ss±hh:mm`, auf die Sekunde (OParl 1.1 und kommParl, Kapitel „JSON-Ausgabe“); Sekundenbruchteile der Quelle oder der eigenen Zeitstempel entfallen |
| Daten (`Paper.date`, `startDate`, `endDate` von Wahlperiode, Gremium und Mitgliedschaft) | Datum `yyyy-mm-dd`, auch wenn die Datenbank die Spalte als Zeitpunkt führt (Tabellen des Ingestors): dann gilt der Tag in der Zeitzone der Installation (Issue #1282) |
| `Body.ags`, `Body.rgs` | der gepflegte Schlüssel der Kommune (`resolve_body_geodata`, Verwaltung), sonst die Angabe der Quelle; `ags` aus der Pflege nur achtstellig (Kreise und Bezirke tragen ihn gekürzt). `modified` ändert sich dadurch nicht: Wer inkrementell abgleicht, lädt einmal neu |
| `Body.web` | die Seite der Kommune im Bürgerportal (`/insight/k/<slug>/`), für nicht gelistete Kommunen `/insight/` |
| `File.date` | Datum `yyyy-mm-dd`: der Tag, den die Quelle nennt. Nennt sie einen Zeitpunkt, gilt dessen Tag in der Zeitzone der Installation; der Zeitpunkt der Quelle steht in `created` |
| `Meeting.location` | immer ein Location-Objekt: das der Quelle oder, wenn der Ort im Bestand nur als Text an der Sitzung steht, eines mit der Kennung der Sitzung (`…/v1/location/<Kennung der Sitzung>`, `description` aus Ort und Anschrift). Das gilt für Quellen, die den Ort nur als Text nennen, und für Session-Mandanten (siehe „Orte aus Text“) |
| `Body.locationList` | URL der Orte-Liste (Standardfeld; zuvor nur `mandari:locationList`) |
| `Body.legislativeTerm` | immer vorhanden (Pflichtfeld), ohne Wahlperiode als leere Liste |
| `Body.membership`, `Body.agendaItem`, `Body.consultation`, `Body.file`, `Body.legislativeTermList` | URLs der externen Listen der sonst eingebetteten Objekte (Issue #1441) |
| `System.license` | nur, wenn der Betreiber `OPARL_LICENSE_URL` setzt; sonst gilt die Lizenz der Kommune am Body |
| `System.kommparl:conformsTo` | Kennungen aus kommParl, deren Anforderungen die Ausgabe vollständig erfüllt: die Fassung `https://schema.kommparl.de/0.1/`, mit eingeschaltetem Änderungsfeed auch die Profile Änderungsfeed und Snapshot (Abschnitt „Änderungsfeed“) |
| Bedingte Anfragen | `ETag` an jeder erfolgreichen Antwort, `If-None-Match` ergibt `304` |

Zuordnung von `organizationType` (Groß- und Kleinschreibung spielt keine Rolle):

| Angabe der Quelle | `organizationType` |
|---|---|
| einer der sieben Werte der Spezifikation | bleibt (Schreibweise vereinheitlicht) |
| Ausschuss, Rat, Beirat, Kommission, Hauptorgan, Hilfsorgan (auch Mehrzahl, z. B. „Ausschüsse“, „Gremien“) | `Gremium` |
| Fraktionen, Parteien, Institutionen | `Fraktion`, `Partei`, `Institution` |
| Amt, Fachbereich, Dezernat, Dienststelle, Organisationseinheit, Verwaltung (auch Mehrzahl) | `Verwaltungsbereich` |
| Schlüssel eines Session-Mandanten (`committee`, `council`, `advisory`, `commission`, `faction`, `department`, `other`) | wie in `SESSION_OPARL_API.md` |
| alles andere | `Sonstiges` |

Einige RIS ordnen ihre Gremien nach dem Kommunalrecht ein: „Hauptorgan“ (Rat, Kreistag) und
„Hilfsorgan“ (Ausschüsse, Beiräte) sind Gremien, „Amt“, „Dienststellen“ und „Organisationseinheit“
gehören zur Verwaltung. Die Zuordnung steht in `mandari/hub/ris/mapping/bestand.py`
(`_ORGANIZATION_TYPE_SYNONYMS`).

### Bedingte Anfragen (ETag, 304)

Jede erfolgreiche JSON-Antwort trägt einen `ETag` über ihren Inhalt und `Cache-Control: no-cache`.
Eine Anfrage mit `If-None-Match: <ETag>` erhält `304 Not Modified` ohne Inhalt, solange sich die
Antwort nicht geändert hat:

```bash
curl -i https://mandari.de/oparl/v1/system                       # ETag: "5f2c…"
curl -i -H 'If-None-Match: "5f2c…"' https://mandari.de/oparl/v1/system   # 304
```

Der `ETag` hängt am Inhalt, nicht an einem Zeitstempel. Anfragen mit `If-None-Match` zählen zum
Rate-Limit; für den laufenden Abgleich bleibt `modified_since` der richtige Weg.

### Hinweise für bestehende Abnehmer

Adressen und IDs bleiben unverändert. Geändert haben sich Werte zweier Felder: `organizationType`
reichte bisher die Angabe der Quelle unverändert durch (bei Session-Mandanten deren interne Schlüssel
wie `committee`) und `File.date` war ein Zeitpunkt. Wer die Angabe der Quelle braucht, liest
`mandari:originalOrganizationType`; wer den Zeitpunkt braucht, liest `created`. Die Felder
`mandari:locationName`, `mandari:locationAddress` und `mandari:locationList` sind **abgekündigt** und
entfallen frühestens am 01.10.2027; Ersatz sind `Meeting.location` und `Body.locationList`.

### Prüfung

`python scripts/oparl_validator.py --validator <Pfad zu oparl-validator-rs>` baut eine Instanz mit
Demo-Daten, startet sie auf dem eigenen Rechner und prüft Aggregator und Session-Schnittstelle:
mit dem externen Validator [oparl-validator-rs](https://github.com/konstin/oparl-validator-rs)
(Pflichtfelder, Feldtypen, externe Listen, Abrufbarkeit verlinkter Objekte) und mit einer eigenen
Typprüfung (Datums- und Zeitformate, `organizationType`, unbekannte Eigenschaften, gelöschte
Objekte; `mandari/hub/api/tests/konformitaet.py`, gegen die Schemas aus kommParl, dazu Feed und Snapshot
gegen die Schemas der Profile). Ohne `--validator` läuft nur die eigene
Prüfung. In der CI läuft beides im Job „OParl-Validator“ bei Änderungen an den Schnittstellen, in
der Merge-Queue und bei jedem Push auf `main`. Den Hinweis des Validators auf unverschlüsseltes HTTP wertet
das Skript nicht, weil die Testinstanz lokal läuft.

## Adressen und Weiterleitungen

Die Adresse eines Objekts ist seine Kennung (`id`) und ändert sich nicht. Die Adressen des Aggregators
haben keinen Schrägstrich am Ende (`/oparl/v1/system`, `/oparl/v1/paper/<uuid>`). Wer die Schreibweise
mit Schrägstrich abruft (`/oparl/v1/system/`), wird dauerhaft auf die gültige Adresse weitergeleitet
(`301`, Parameter der Anfrage bleiben erhalten) statt auf eine Fehlerseite zu laufen. Die
Weiterleitung nennt einen Pfad ohne Host; der Abnehmer bleibt auf dem Host, über den er die
Schnittstelle erreicht. Kennungen in Antworten nennen immer die gültige Schreibweise.

### Kurzadressen mit dem Namen der Kommune

Statt der Kennung darf in der Adresse einer Kommune ihr Name stehen (ihr `slug`, wie in `bodyIndex` und in den
Adressen des Bürgerportals):

```
https://oparl.mandari.de/oparl/v1/body/muenster
https://oparl.mandari.de/oparl/v1/body/muenster/papers?modified_since=2026-11-01T00:00:00Z
```

Die Kurzadresse leitet vorläufig (307) auf die gültige Adresse mit der UUID weiter, mit allem, was danach folgt, und mit
den Parametern der Anfrage. Die Kennung (`id`) der Kommune und aller Objekte bleibt die Adresse mit der UUID; auch die
Links zur nächsten Seite nennen sie. Ein Name kann sich ändern, eine Kennung nicht: Wer Daten dauerhaft abgleicht,
speichert die Kennung. Unbekannte Namen antworten mit 404 als JSON.

## Pagination

Externe Listen liefern 100 Objekte pro Seite (`?page=N`), sortiert nach `modified`
aufsteigend (stabil für inkrementelle Clients), im OParl-Listen-Envelope:

```json
{
  "data": ["..."],
  "pagination": {
    "totalElements": 150,
    "elementsPerPage": 100,
    "currentPage": 1,
    "totalPages": 2
  },
  "links": {
    "first": ".../meetings",
    "self": ".../meetings",
    "next": ".../meetings?page=2",
    "last": ".../meetings?page=2"
  }
}
```

Zusätzlich werden die Links als HTTP-`Link`-Header (`rel="first|prev|next|last"`)
ausgeliefert.

Seiten einer Liste ohne Zeitfilter und ihre Gesamtzahl (`totalElements`) liegen kurz im Cache
(`OPARL_API_CACHE_SECONDS`, Standard 60 Sekunden). Ein neues Objekt, das eine weitere Seite eröffnet,
erscheint deshalb mit dieser Verzögerung; Listen mit Zeitfilter sind immer aktuell.

## Zeitfilter (Zeitzonen-Pflicht!)

Alle externen Listen unterstützen `created_since`, `created_until`,
`modified_since`, `modified_until` (jeweils inklusiv, kombinierbar):

```bash
# Alle Sitzungen, die seit dem 1. 6. 2026 (UTC) geändert wurden
curl "https://mandari.de/oparl/v1/body/<uuid>/meetings?modified_since=2026-06-01T00%3A00%3A00%2B00%3A00"

# Auch das Z-Suffix ist gültig
curl "https://mandari.de/oparl/v1/body/<uuid>/meetings?modified_since=2026-06-01T00:00:00Z"
```

**Zeitstempel MÜSSEN eine explizite Zeitzone enthalten** (`+01:00`, `+00:00` oder
`Z`). Naive Zeitstempel sind mehrdeutig und werden mit HTTP 400 und einer klaren
Fehlermeldung abgelehnt — wir wiederholen den verbreiteten Zeitzonenfehler vieler
kommunaler OParl-Server bewusst nicht. Achtung: `+` in URLs als `%2B` kodieren.

Die Filter arbeiten auf denselben Werten, die als `created`/`modified`
ausgeliefert werden (OParl-Zeitstempel der Quelle, Fallback: Zeitpunkt der
Spiegelung in mandari).

## Gelöschte Objekte (Tombstones)

Objekte, die im Quellsystem gelöscht wurden (OParl `deleted: true`), werden in
mandari **nie physisch gelöscht**, sondern nur markiert. Die API verhält sich
dabei spec-konform (OParl 1.1, „Umgang mit gelöschten Objekten"):

- **Objekt-Endpunkte** liefern gelöschte Objekte weiterhin mit **HTTP 200** aus —
  als gekürztes Objekt mit ausschließlich den Pflichtfeldern:

  ```json
  {
    "id": "https://mandari.de/oparl/v1/paper/<uuid>",
    "type": "https://schema.oparl.org/1.1/Paper",
    "created": "2024-01-01T00:00:00+00:00",
    "modified": "2026-07-01T12:00:00+00:00",
    "deleted": true
  }
  ```

  `modified` entspricht dem Löschzeitpunkt; alle weiteren Attribute entfallen.
- **Externe Listen ohne Filter** (und mit rein `created_*`-/`modified_until`-Filtern)
  enthalten gelöschte Objekte **nicht**.
- **Externe Listen mit `modified_since`** enthalten die passenden gelöschten
  Objekte als Tombstones — inkrementelle Clients bekommen Löschungen so
  zuverlässig mit, ohne Voll-Sync.
- **Eingebettete Referenzen** (z. B. `Meeting.agendaItem`, `Paper.consultation`,
  `Person.membership`) lassen gelöschte Objekte aus; Tombstones erscheinen nur
  als Top-Level-Objekte.

Physische Löschung erfolgt ausschließlich manuell auf explizite Aufforderung
einer Kommune (`manage.py purge_deleted`, siehe Betrieb).

## Änderungsfeed (kompatible Erweiterung von OParl 1.1)

Wer eine Kommune laufend nachzieht, muss nicht alle Listen erneut abrufen: Der Änderungsfeed nennt,
was sich seit dem letzten Abruf geändert hat – einschließlich Löschungen und Rücknahmen
(ADR `docs/adr/20260929-aenderungsfeed-format.md`). OParl-1.1-Clients sind nicht betroffen;
`modified_since` bleibt erhalten.

### Zwei Formen: nach kommParl und die ältere (abgekündigt)

Seit #1216 gibt es Änderungsfeed und Snapshot nach den Profilen „Änderungsfeed“ und „Snapshot“ der
[kommParl-Spezifikation](https://github.com/mandariOSS/kommParl) (Entwurf 0.1). Der Body nennt sie in
`kommparl:changes` und `kommparl:snapshot`. Die ältere Form bleibt unter ihren bisherigen Adressen
(`mandari:changes`, `mandari:snapshot`) und ist **abgekündigt**: Wegfall frühestens am **01.12.2027**. Ihre
Antworten tragen `Deprecation: @1793836800` (05.11.2026), `Sunset: Wed, 01 Dec 2027 00:00:00 GMT` und
`Link: <Adresse nach kommParl>; rel="successor-version"`. Cursor gelten in beiden Formen; wer umstellt, setzt
mit seinem Cursor fort.

| | nach kommParl | ältere Form (abgekündigt) |
|---|---|---|
| Adressen | `…/body/<uuid>/kommparl/changes`, `…/body/<uuid>/kommparl/snapshot` | `…/body/<uuid>/changes`, `…/body/<uuid>/snapshot` |
| Eintrag `reason` | `deleted`, `withdrawn`, `nonPublic` (bei `delete`), `privacy` (bei `redact`) | `quelle_geloescht`, `zurueckgenommen`, `nichtoeffentlich`, `datenschutz` |
| Eintrag `modified` | auf die Sekunde, `yyyy-mm-ddThh:mm:ss+00:00` | mit Sekundenbruchteilen |
| `links` | `self`; `next` nur, solange weitere Einträge vorliegen | `self`, `next` (immer), `snapshot` |
| Abruf ohne `after` | ab dem ältesten aufbewahrten Eintrag, auch nach dem Aufräumen des Journals | von vorn; `410`, sobald das Journal aufgeräumt ist |
| Aktualität einer Quelle | `mandari:freshness` | `freshness` |
| `410` (abgelaufener Cursor, zurückgenommene Kommune) | Fehlerobjekt nach OParl 1.1 (`type` `https://schema.oparl.org/1.1/Error`, `message`, `debug`), beim Cursor mit `kommparl:snapshot` | Problem nach RFC 9457 (`application/problem+json`), beim Cursor mit `snapshot` |
| Snapshot | Kopfzeile `SnapshotHeader`, jedes öffentliche Objekt der Kommune in einer eigenen Zeile, Schlusszeile `SnapshotEnd` | Kopfzeile mit `snapshot_cursor` und `objects`, danach die Objekte der externen Listen |

Feed-Seite, Fehlerobjekt sowie Kopf- und Schlusszeile des Snapshots entsprechen den Schemas der Profile
(`mandari/hub/api/kommparl/0.1/profiles/`); die Tests und der OParl-Validator der CI prüfen das. Das System nennt in
`kommparl:conformsTo` die Fassung `https://schema.kommparl.de/0.1/` und, wenn die Installation den Feed anbietet
(`OPARL_CHANGES_ENABLED`), die Profile `…/profile/changes` und `…/profile/snapshot`: Alle Muss-Anforderungen sind
erfüllt (#1229, Einschränkungen unten). Die Session-Schnittstelle nennt sie nur, wenn der Mandant seine Änderungen selbst
meldet (`SESSION_EVENTS=aktiv`); ohne das fehlen Änderungen aus Session im Feed nicht sicher.

**Einbettende Objekte (nur nach kommParl, #1229):** Ändert sich ein Objekt, das ein anderes intern ausgibt, folgt
im Feed nach kommParl ein Eintrag `upsert` für das einbettende Objekt: die Sitzung zu einem Tagesordnungspunkt (bei
einem verschobenen beide Sitzungen), die Vorlage zu einer Beratung, Vorlage und Sitzung zu einer Datei, die Person
zu einer Mitgliedschaft, die Kommune zu einer Wahlperiode, die Sitzungen zu einem Ort. Das gilt auch für
Rücknahmen und Abstimmungen (die Sitzung ihres Tagesordnungspunkts). Der Sitzungsort unter der Kennung einer
Sitzung (`…/location/<Kennung der Sitzung>`) ändert sich mit ihr und bekommt einen Eintrag mit derselben Operation;
entfällt er, ein `delete`. Ein einbettendes Objekt, das gelöscht ist, bekommt keinen Eintrag. Die Einträge eines
Ereignisses stehen zusammen, zuerst das geänderte Objekt. Jeder hat einen eigenen Cursor: Endet eine Seite innerhalb
eines Ereignisses, ist er länger (60 statt 38 Zeichen) und die nächste Seite setzt dahinter fort. In einer Seite
steht ein gleicher Eintrag zu einem Objekt höchstens einmal, an der spätesten Stelle. Die ältere Form nennt
weiterhin nur das geänderte Objekt.

```bash
curl "https://mandari.de/oparl/v1/body/<uuid>/kommparl/changes?limit=100"
curl "https://mandari.de/oparl/v1/body/<uuid>/kommparl/changes?after=<cursor>"
curl --compressed "https://mandari.de/oparl/v1/body/<uuid>/kommparl/snapshot" -o musterstadt.ndjson
```

```json
{
  "data": [
    {
      "cursor": "k9Qa…",
      "operation": "delete",
      "type": "https://schema.oparl.org/1.1/File",
      "id": "https://mandari.de/oparl/v1/file/<uuid>",
      "modified": "2026-09-30T08:15:10+00:00",
      "reason": "nonPublic"
    }
  ],
  "cursor": "k9Qa…",
  "links": {
    "self": "https://mandari.de/oparl/v1/body/<uuid>/kommparl/changes?limit=100"
  }
}
```

```
{"type":"https://schema.kommparl.de/0.1/SnapshotHeader","body":"https://mandari.de/oparl/v1/body/<uuid>","cursor":"k9Qa…","generated":"2026-09-30T08:20:00+00:00"}
{"id":"https://mandari.de/oparl/v1/body/<uuid>","type":"https://schema.oparl.org/1.1/Body",…}
{"id":"https://mandari.de/oparl/v1/agendaitem/<uuid>","type":"https://schema.oparl.org/1.1/AgendaItem",…}
…
{"type":"https://schema.kommparl.de/0.1/SnapshotEnd","count":4127}
```

- **So liest ein Abnehmer:** wie unten beschrieben, aber bis eine Seite **kein** `links.next` mehr hat; dann ist er
  aktuell und fragt später mit dem gespeicherten `cursor` erneut.
- **Snapshot vollständig?** Fehlt die Schlusszeile oder stimmt `count` nicht mit der Zahl der Objektzeilen
  überein, ist der Abruf abgebrochen.
- **Objektzeilen:** der Body und jedes öffentliche Objekt der Kommune genau einmal: Wahlperioden, Gremien,
  Personen, Mitgliedschaften, Sitzungen, Tagesordnungspunkte, Vorlagen, Beratungen, Dateien und Orte (auch der
  Sitzungsort, den eine Quelle nur als Text nennt). Jedes wie unter seiner Adresse, eingebettete Objekte stehen
  zusätzlich in ihren Trägern. Dateien ohne den erkannten Text: Dateiinhalte gehören nach dem Profil nicht in den
  Snapshot; den Text liefert der Objekt-Endpunkt.

### Die ältere Form (abgekündigt)

Die folgenden Abschnitte beschreiben die ältere Form; Einschalten, Stände der Kommune, Cursor, Sichtbarkeit,
HTTP und Einschränkungen gelten für beide Formen gleich. Verschieden ist nur die Form der Fehlerantwort (Tabelle
oben, Zeile `410`).

**Einschalten:** Der Feed ist je Installation abgeschaltet, bis die Erzeuger der Ereignisse laufen
(`OPARL_CHANGES_ENABLED`, Abschnitt „Betrieb“). Eingeschaltet nennt jeder Body einer gelisteten
Kommune die Adressen von Feed und Snapshot in `kommparl:changes` und `kommparl:snapshot`, die der älteren Form in
`mandari:changes` und `mandari:snapshot`.

**Welche Kommunen:** Feed und Snapshot gibt es nur für Kommunen, die das Bürgerportal veröffentlicht
und in `/oparl/v1/bodies` listet. Es gelten dieselben Stände wie für die Seiten des Bürgerportals:

| Stand der Kommune | Feed und Snapshot | Cursor danach |
|---|---|---|
| veröffentlicht, gelistet (auch „Archiv“) | werden geliefert | – |
| nicht gelistet (etwa die Demo-Kommune) | `404` wie bei ausgeschaltetem Feed; der Body nennt die Adressen nicht | bleibt gültig, wenn sie wieder gelistet wird |
| vorübergehend abgeschaltet | `503` mit `Retry-After` | bleibt gültig: Es wird nichts gelöscht, Änderungen aus der Zwischenzeit folgen hinter dem Cursor |
| dauerhaft zurückgenommen | `410` ohne Snapshot, nach kommParl als Fehlerobjekt nach OParl 1.1 (`debug` `kommune-zurueckgenommen`), in der älteren Form als `application/problem+json` (Typ `…/kommune-zurueckgenommen`): ihre Einträge gelten als gelöscht | gilt nicht mehr: nach der Wiederveröffentlichung `410` mit Verweis auf den Snapshot |
| Body in der Quelle gelöscht | Feed wird geliefert und nennt die Löschung; Snapshot nach kommParl `410` (Fehlerobjekt nach OParl 1.1, `debug` `kommune-geloescht`), weil er keine gelöschten Objekte enthält; die ältere Form liefert den Body gekürzt | bleibt gültig |

Rücknahme und Wiederherstellung einer ganzen Kommune ändern den Bestand, ohne dass der Feed sie
nachzeichnen kann. Wer auf das `410` hin seine Kopie gelöscht hat, bekäme die wiederhergestellten
Einträge mit seinem alten Cursor nicht zurück; deshalb beginnt danach jeder Abnehmer über den Snapshot
neu. Das gilt auch, wenn ein Session-Mandant deaktiviert und wieder aktiviert wird. Die Absagen sind
feste Antworten ohne `ETag`: Sie verraten nichts darüber, ob oder wann sich in der Kommune etwas
ändert.

```bash
curl "https://mandari.de/oparl/v1/body/<uuid>/changes?limit=100"
curl "https://mandari.de/oparl/v1/body/<uuid>/changes?after=<cursor>"
```

```json
{
  "data": [
    {
      "cursor": "Zf3n…",
      "operation": "upsert",
      "type": "https://schema.oparl.org/1.1/Paper",
      "id": "https://mandari.de/oparl/v1/paper/<uuid>",
      "modified": "2026-09-30T08:14:03+00:00"
    },
    {
      "cursor": "k9Qa…",
      "operation": "delete",
      "type": "https://schema.oparl.org/1.1/File",
      "id": "https://mandari.de/oparl/v1/file/<uuid>",
      "modified": "2026-09-30T08:15:10+00:00",
      "reason": "nichtoeffentlich"
    }
  ],
  "cursor": "k9Qa…",
  "links": {
    "self": "https://mandari.de/oparl/v1/body/<uuid>/changes?limit=100",
    "next": "https://mandari.de/oparl/v1/body/<uuid>/changes?after=k9Qa…&limit=100",
    "snapshot": "https://mandari.de/oparl/v1/body/<uuid>/snapshot"
  }
}
```

| Feld | Inhalt |
|---|---|
| `data` | höchstens `limit` Einträge (Vorgabe 100, höchstens 1000) in aufsteigender Reihenfolge |
| `cursor` | Stand für die nächste Anfrage (`after`); `links.next` ist die fertige Adresse dazu |
| Eintrag `operation` | `upsert` (neu oder geändert), `delete` (entfernt oder nicht mehr öffentlich), `redact` (Inhalte sind aus Kopien zu entfernen) |
| Eintrag `type`, `id` | Typ und Adresse des Objekts. Inhalte stehen nicht im Feed; der Abnehmer ruft das Objekt unter `id` ab |
| Eintrag `modified` | Zeitpunkt der Änderung |
| Eintrag `reason` | bei `delete` immer: `quelle_geloescht`, `zurueckgenommen` oder `nichtoeffentlich` (nennt die Quelle keinen Grund, `quelle_geloescht`); bei `redact`: `datenschutz` |
| Eintrag `cursor` | Stand unmittelbar nach diesem Eintrag |
| `freshness` | nur bei Kommunen aus einem Fremd-RIS: `synced_at` und `full_synced_at`, der letzte vollständig erfolgreiche Abgleich bzw. Vollabgleich ihrer Quelle (`null` = noch keiner). Eine leere Seite heißt „nichts Neues seit diesem Stand der Quelle“ |

**So liest ein Abnehmer:**

1. Einstieg über den Snapshot der Kommune (`links.snapshot`); er nennt den Cursor, ab dem der Feed
   fortsetzt. Solange das Journal einer Installation noch vollständig ist, geht es auch ohne Cursor
   von vorn.
2. `links.next` abrufen, bis `data` leer ist – dann ist der Abnehmer aktuell. (Ausnahme: Hat eine
   Anfrage einen großen Block übersprungener Ereignisse gelesen, kann eine leere Seite einen
   vorgerückten Cursor tragen; der nächste Abruf setzt dort fort, verloren geht nichts.)
3. Den `cursor` **jeder** Antwort speichern, auch den einer leeren, und beim nächsten Abruf verwenden.
4. Einträge idempotent verarbeiten: Ein Objekt kann mehrfach erscheinen. Bei `upsert` das Objekt unter
   `id` neu abrufen, bei `delete` entfernen, bei `redact` auch aus Kopien, Caches und Weitergaben
   entfernen und die Operation weiterreichen.

**Cursor:** ein opakes Token – speichern, nicht deuten. Er gilt für die Kommune und die Installation,
die ihn ausgegeben haben, und zwar `OPARL_CHANGES_RETENTION_DAYS` Tage (mindestens 30) ab seiner
Ausgabe. Jede Antwort gibt einen frischen Cursor aus; wer regelmäßig abruft, bleibt also gültig, auch
wenn sich lange nichts ändert.

**Abgelaufener Cursor:** `410 Gone` mit einer Fehlerbeschreibung nach RFC 9457
(`application/problem+json`) und dem Verweis auf den Snapshot:

```json
{
  "type": "https://docs.mandari.de/api/probleme/cursor-abgelaufen",
  "title": "Nicht mehr verfügbar",
  "status": 410,
  "detail": "Der Cursor ist nicht mehr gültig: …",
  "instance": "/oparl/v1/body/<uuid>/changes",
  "snapshot": "https://mandari.de/oparl/v1/body/<uuid>/snapshot"
}
```

**Nur Öffentliches:** Der Feed enthält ausschließlich öffentliche Änderungen. Wird ein Objekt
nichtöffentlich, erscheint es einmal als `delete` mit dem Grund `nichtoeffentlich`; was danach mit ihm
geschieht, erscheint nicht. Nichtöffentliches ist auch nicht mittelbar erkennbar: Cursor und `ETag`
einer Antwort ändern sich nur durch öffentliche Einträge (und einmal am Tag durch den Ausgabetag des
Cursors), und der Cursor lässt keine Zählung der Ereignisse erkennen.

Einträge gibt es nur für Objekte, die die Ausgabe unter ihrer Adresse ausliefert (auch als gekürztes
Objekt). Ereignisse zu anderen Objekten werden übersprungen, ohne dass sich die Antwort ändert. Eine
Ausnahme hält den Feed in Gang: Liest eine Anfrage mehr als `max(limit × 10, 1000)` Ereignisse, ohne ihre
Seite zu füllen, rückt der Cursor bis zum zuletzt gelesenen vor. Daran ist nur erkennbar, dass viele als
öffentlich gemeldete Ereignisse ohne Adresse geschehen sind.

**HTTP:** wie die übrige Schnittstelle – `ETag` und `304` für unveränderte Seiten, Rate-Limit mit
`429` und `Retry-After`, `503` mit `Retry-After` bei vorübergehend abgeschalteter Kommune, `410` bei
dauerhaft zurückgenommener (Abschnitt „Welche Kommunen“). Die Schreibweise mit Schrägstrich am Ende
leitet weiter.

**Einschränkungen:**

- Einträge gibt es für Objekte mit eigener Adresse (die Objekttypen der Tabelle „Endpunkte“).
  Eine erfasste Abstimmung erscheint als `upsert` ihres Tagesordnungspunkts.
- Wird das Ergebnis eines öffentlichen Tagesordnungspunkts zurückgenommen, erscheint der Punkt als `upsert` (#538):
  Wer `mandari:vote` bzw. `mandari:rollCall` speichert, ruft ihn neu ab und entfernt Abstimmung und Einzelstimmen,
  die er nicht mehr enthält. Endet die Veröffentlichung des Punkts selbst, steht nur seine Rücknahme im Feed.
  Rücknahmen von Ergebnissen, die vor Version 0.15 erfasst wurden, ergeben keinen Eintrag.
- Eingebettete Objekte: Ändert sich ein Tagesordnungspunkt, eine Beratung oder eine Datei, nennt der
  Feed nach kommParl auch das einbettende Objekt (oben). Die ältere Form nennt nur das geänderte Objekt; wer sie
  nutzt und Sitzungen oder Vorlagen samt Einbettungen speichert, ruft das einbettende Objekt
  (`AgendaItem.meeting`, `Consultation.paper`, `File.paper`/`meeting`) mit ab.
- `modified` ändert sich nur mit einem Eintrag (#1229): Liefert die Quelle ein Objekt ohne inhaltliche Änderung,
  aber mit neuem `modified` (manche Quellen stempeln bei jedem Abruf neu), behält der Bestand seinen Zeitstempel.
  Das gilt, solange die Erzeuger Ereignisse schreiben (`INGESTOR_EVENTS_ENABLED`).
- Tagesordnungspunkte, die die Quelle nichtöffentlich kennzeichnet (`public: false`), gibt der Aggregator nicht aus,
  wie das Bürgerportal: Die Sitzung bettet sie nicht ein, keine Beratung verweist auf sie, und unter ihrer Adresse
  steht das gekürzte Objekt mit `deleted: true`. Wird ein öffentlicher Punkt nichtöffentlich, nennt der Feed ihn als
  `delete` (`nonPublic`).
- Hängt eine Datei in der Quelle an einer anderen Vorlage, Sitzung oder einem anderen Tagesordnungspunkt, nennt der
  Feed auch die frühere Vorlage bzw. Sitzung. Eine Datei, die an mehreren Vorlagen oder Sitzungen hängt, gibt der
  Bestand an der aus, an der er sie zuerst gefunden hat, solange diese sie nennt.
- Gespiegelte Session-Mandanten: Der Aggregator liest nur die Ereignisse, die seinen Bestand ändern (Mandant
  `source:` im Journal). Was mandari Session selbst meldet (`session:`), erscheint im Feed des Aggregators erst mit
  dem Abgleich, der es in den Bestand übernimmt; dessen Ereignis nennt es. So steht die Änderung unter `id`, sobald
  der Eintrag im Feed steht. Ein künftiger Erzeuger, der den Bestand aus den Ereignissen von Session fortschreibt
  (RIS-Projektor, Issue #537), muss seine Ereignisse ebenfalls unter der Quelle schreiben.
- Angaben, die mandari selbst ergänzt, ändern sich nur mit einem Eintrag (#1229): erkannter Text, Seitenzahl, Größe
  und Prüfsumme einer Datei (auch ihre Sperre im Löschabgleich) melden die Datei, die KI-Zusammenfassung und die
  Antragsteller einer Vorlage die Vorlage. Eine Datei an einem nichtöffentlichen Tagesordnungspunkt gibt der Aggregator
  aus (an Vorlage und Sitzung); ihre Änderung nennt der Feed, den Punkt nicht.
- `modified` ändert sich nur mit einem Eintrag. Nennt die Quelle keinen Zeitpunkt, gilt der, zu dem der Abgleich die
  Zeile zuletzt mit einem Ereignis geschrieben hat (`public_modified_at`); Arbeiten an der Zeile ohne Änderung der
  Ausgabe (Status der Texterkennung, Verortung) verschieben `modified` nicht mehr. Für Zeilen, die der Abgleich seitdem nicht geschrieben hat, hält
  `manage.py modified_festschreiben --ausfuehren` das bisherige `modified` einmal fest (Abschnitt „Betrieb“).
- Session-Schnittstelle: Eine erfasste Änderung, die nicht öffentlich ist (Sachverhalt, interne Angaben,
  nichtöffentlicher Teil), verschiebt `modified` nicht mehr; das bisherige gilt weiter, bis sich das Objekt wieder ändert
  (#1229). Jede andere Änderung zeigt sich wie bisher über `updated_at`, auch Änderungen ohne Ereignis (Verwaltung im
  Admin, Wartung); so bleibt der Abgleich in den RIS-Bestand vollständig. Ohne Ereignisse von Session
  (`SESSION_EVENTS` aus) gilt immer `updated_at`. Die Zeitfilter der Listen (`modified_since`) vergleichen `updated_at`,
  das nie älter ist als `modified`; schlimmstenfalls kommen Objekte mit, deren `modified` älter ist.

### Snapshot: Einstieg mit Cursor-Übergabe

Der Snapshot liefert den Gesamtstand einer Kommune und den Cursor, ab dem der Feed fortsetzt. Er ist
der Einstieg für neue Abnehmer und der Wiedereinstieg nach einem abgelaufenen Cursor. Der Body nennt
seine Adresse in `mandari:snapshot`.

```bash
curl --compressed "https://mandari.de/oparl/v1/body/<uuid>/snapshot" -o musterstadt.ndjson
```

Die Antwort ist NDJSON (`application/x-ndjson`): je Zeile ein JSON-Objekt.

```
{"snapshot_cursor":"k9Qa…","body":"https://mandari.de/oparl/v1/body/<uuid>","changes":"https://mandari.de/oparl/v1/body/<uuid>/changes?after=k9Qa…","created":"2026-09-30T08:20:00+00:00","objects":1843}
{"id":"https://mandari.de/oparl/v1/body/<uuid>","type":"https://schema.oparl.org/1.1/Body",…}
{"id":"https://mandari.de/oparl/v1/organization/<uuid>","type":"https://schema.oparl.org/1.1/Organization",…}
…
```

- **Erste Zeile:** `snapshot_cursor`, die Adresse des Body, die fertige Adresse für den Feed
  (`changes`), der Zeitpunkt des Cursors und die Zahl der folgenden Zeilen (`objects`). Der Cursor
  steht auch in der Kopfzeile `Snapshot-Cursor` (mit `HEAD` ohne den Inhalt abrufbar).
- **Vollständigkeit prüfen:** Folgen weniger Zeilen, als `objects` nennt, ist der Abruf abgebrochen –
  dann den Snapshot neu laden. Das gilt unabhängig von der Übertragung; `Content-Length` fehlt, wenn ein
  Proxy komprimiert.
- **Weitere Zeilen:** der Body und alle Objekte der externen Listen der Kommune (Gremien, Personen,
  Sitzungen, Vorlagen, Orte) – genau so, wie die Listen sie ausgeben, also mit denselben Einbettungen
  (Mitgliedschaften in Personen, Tagesordnungspunkte und Dateien in Sitzungen, Beratungen und Dateien
  in Vorlagen). Jedes Objekt steht einmal darin; Gelöschtes fehlt.
- **Übergabe ohne Verlust:** Der Cursor wird festgehalten, bevor das erste Objekt gelesen wird. Was
  sich währenddessen oder danach ändert, steht im Feed hinter dem Cursor. Ein Objekt kann deshalb nach
  dem Snapshot noch einmal als `upsert` erscheinen – idempotent verarbeiten.
- **Wiedereinstieg:** Wer nach `410` neu einsteigt, ersetzt seinen Stand durch den Snapshot: Was darin
  nicht mehr vorkommt, ist entfernt.
- **Große Kommunen (ab 0.16, #2007):** Der Snapshot entsteht einmal im Hintergrund und geht dann an alle
  Abnehmer. Liegt gerade keiner bereit, antwortet die Schnittstelle mit `503` und `Retry-After`: nach der
  genannten Zeit erneut abrufen, bis `200` kommt (meist wenige Minuten). Der fertige Snapshot ist höchstens
  drei Tage alt, in der Regel höchstens einen; den Rest liefert der Feed ab seinem Cursor. Nimmt der
  Herausgeber etwas zurück, gilt der vorhandene Snapshot sofort nicht mehr.
- **HTTP:** Der fertige Snapshot trägt `ETag` und `Cache-Control: no-cache`; ein Abruf mit `If-None-Match`
  ergibt `304`, solange es denselben noch gibt. Er wird gepackt übertragen (`Accept-Encoding: gzip`, bei
  `curl` mit `--compressed`), `Content-Length` nennt dann die gepackte Größe.
- **Kleine Kommunen** bekommen den Snapshot sofort, frisch gebaut: `Cache-Control: no-store`, kein `ETag`.
  Je Client-Adresse entsteht höchstens einer zugleich (sonst `429` mit `Retry-After`); entstehen insgesamt
  gerade zu viele, antwortet die Schnittstelle mit `503` und `Retry-After`.

## Dateien (File)

`accessUrl` und `downloadUrl` zeigen auf den mandari-Datei-Proxy
(`/insight/dokumente/<uuid>/preview/` bzw. `…?download=1`). Vorteile:

- stabil erreichbar, auch wenn der kommunale Quellserver offline ist
- DSGVO-freundlich (Client verbindet sich nicht mit dem RIS-Server)

Die Original-URL bleibt als `mandari:originalAccessUrl` erhalten. Der extrahierte
Volltext (`text`) wird nur am Objekt-Endpunkt `/oparl/v1/file/<uuid>` ausgeliefert,
nicht in eingebetteten Datei-Objekten (Payload-Größe), und umfasst höchstens 5.000.000 Zeichen
(Obergrenze der Texterkennung je Datei).

## Vendor-Attribute (Namespace `mandari:`)

| Attribut | Objekt | Inhalt |
|----------|--------|--------|
| `mandari:originalId` | alle | Original-URL des Objekts im kommunalen Quellsystem |
| `mandari:slug`, `mandari:displayName` | Body | URL-Slug / Anzeigename der Kommune |
| `mandari:freshness` | Body | Stand des Abrufs bei mandari: `synced_at` (letzter erfolgreicher Abgleich mit der Quelle) und `full_synced_at` (letzter vollständiger Abgleich). `modified` der Objekte stammt von der Quelle und sagt nichts über die Frische des Bestands. Dieselben Angaben stehen im Änderungsfeed |
| `mandari:locationList` | Body | abgekündigt: URL der Orte-Liste, jetzt im Standardfeld `locationList` |
| `mandari:changes` | Body | abgekündigt (Wegfall frühestens am 01.12.2027): Adresse des Änderungsfeeds in der älteren Form; Nachfolger `kommparl:changes` (nur wenn eingeschaltet und die Kommune gelistet ist) |
| `mandari:snapshot` | Body | abgekündigt (Wegfall frühestens am 01.12.2027): Adresse des Snapshots in der älteren Form; Nachfolger `kommparl:snapshot` |
| `mandari:originalOrganizationType` | Organization | Angabe der Quelle, wenn sie keiner der Werte der Spezifikation ist |
| `mandari:faction` | Person | laufende Fraktion wie in der Personenliste des Bürgerportals: `name`, `shortName`, `organization` (nur, wenn die Fraktion als Gremium im Bestand steht), `source` (`ris`: Mitgliedschaft in einer Fraktion laut RIS; `mandari`: bestätigte oder gepflegte Zuordnung in mandari, weil das RIS keine Fraktionen führt) und `note` (öffentlicher Quellenhinweis, etwa „redaktionell gepflegt“). Ohne erkennbare Fraktion entfällt das Attribut. Eine geänderte Zuordnung ändert `modified` der Person nicht |
| `mandari:originatorName` | Paper | Antragstellende Fraktionen ohne Organisationsobjekt im Bestand (Namen, siehe „Antragstellende Fraktionen“) |
| `mandari:originator` | Paper | alle antragstellenden Fraktionen mit `name`, `shortName`, `type` (`fraktion`, `gruppe`, `einzelmandat`) und `organization` (nur mit Organisationsobjekt) |
| `mandari:originatorSource` | Paper | Weg der Erkennung: `source`, `title`, `person`, `signature` |
| `mandari:summary` | Paper | KI-generierte Zusammenfassung (falls vorhanden) |
| `mandari:summaryAiGenerated` | Paper | `true`, wenn `mandari:summary` vorhanden ist: Der Text ist KI-erzeugt und nicht redaktionell geprüft (EU AI Act Art. 50, siehe `KI.md`, Abschnitt Kennzeichnung) |
| `mandari:originalAccessUrl` | File | Original-Datei-URL beim Quellserver |
| `mandari:sha256`, `mandari:pageCount` | File | SHA-256-Hash / Seitenzahl |
| `mandari:locationName`, `mandari:locationAddress` | Meeting | abgekündigt: Ortsangabe als Text, wenn die Quelle kein Location-Objekt liefert; steht jetzt in `Meeting.location` |
| `mandari:cancelledDerived` | Meeting | `true`, wenn mandari die Absage aus dem Namen der Sitzung abgeleitet hat: Die Quelle setzt `cancelled` nicht, schreibt aber „abgesagt“, „entfällt“ oder „fällt aus“ in den Namen. `cancelled` ist dann `true`, `name` steht ohne den Vermerk da (siehe „Geprüfte Angaben der Quelle“) |
| `mandari:cancelledNote` | Meeting | Absagevermerk aus dem Namen im Wortlaut der Quelle, etwa „Sitzung fällt aus und wurde auf den 24.06. verlegt“; ohne Verwaltungsvermerke hinter einem senkrechten Strich |
| `mandari:organizationNotPublished` | Meeting | Gremien, die die Quelle an der Sitzung nennt, aber nicht öffentlich ausgibt (etwa HTTP 401 auf das Objekt): die Adressen im Quellsystem. In `organization` stehen nur Gremien aus dem Bestand |
| `mandari:protocolApproval` | Meeting | Genehmigung der veröffentlichten Niederschrift: `mode` (`follow_up`, `direct`), `date`, `meeting` (genehmigende Sitzung, nur wenn sie im Bestand ist) |
| `mandari:resultFromFile` | AgendaItem | `true`, wenn die Quelle kein Ergebnis nennt und `result` aus dem Text des Beschlusses gelesen ist, den sie am Tagesordnungspunkt mitliefert (Beschlussdatei bei more! rubin, etwa Darmstadt; `resolutionText` bei ALLRIS in Herzogenrath; `SCRAPER_SOURCES.md`, Abschnitt 6) |
| `mandari:resolutionNumber` | AgendaItem | Beschlussnummer |
| `mandari:vote` | AgendaItem | Abstimmung: `method`, `methodLabel`, `result`, `resultLabel`, `yes`, `no`, `abstain` |
| `mandari:rollCall` | AgendaItem | Einzelstimmen (`name`, `vote`, `voteLabel`), nur bei namentlicher Abstimmung |
| `mandari:implementation` | AgendaItem | veröffentlichter Umsetzungsstand des Beschlusses: `status`, `statusLabel`, `deadline`, `note`, `modified` |

Die Felder der Beschlussfassung (Issue #525) liefern Quellen, die mandari Session betreiben. Der Bestand
speichert sie in eigenen Spalten (`mandari_oparl/extensions.py` übersetzt für Ingestor und Spiegel gleich);
die Schnittstelle gibt sie aus diesen Spalten aus, nicht aus den Rohdaten der Quelle.

## Geprüfte Angaben der Quelle (Meeting)

mandari gibt die Angaben der Quelle nicht ungeprüft weiter, wo sie erkennbar falsch sind (Issue #1441). Die Regeln
gelten für alle Quellen; der Ingestor wendet sie beim Schreiben an, die Ausgabe beim Lesen. Die Angabe der Quelle
bleibt über `mandari:originalId` nachvollziehbar.

- **Absage im Namen.** Viele Ratsinformationssysteme setzen `cancelled` nicht, sondern schreiben die Absage in den
  Namen der Sitzung („… - ENTFÄLLT -“, „… Sitzung wurde abgesagt“, „… fällt aus und wurde auf den 24.06. verlegt“).
  Nennt der Name „abgesagt“, „entfällt“ oder „fällt aus“ als ganzes Wort, ist `cancelled` `true`,
  `mandari:cancelledDerived` kennzeichnet die Ableitung, und `mandari:cancelledNote` trägt den Vermerk im Wortlaut.
  `name` steht ohne den Vermerk da. Hat die Sitzung laut `meetingState` stattgefunden („durchgeführt“,
  „abgeschlossen“), gilt das Wort im Namen nicht als Absage.
  Ebenso wenig gilt eine Verneinung direkt am Wort („nicht abgesagt“, „entfällt nicht“).
- **Verwaltungsvermerke.** Hinter einem senkrechten Strich führen Quellen interne Vermerke zur Absage. Dieser Teil
  steht weder in `name` noch in `mandari:cancelledNote`.
- **Ende vor dem Beginn.** Viele Quellen liefern als `end` das Datum ohne Uhrzeit; als Zeitpunkt gelesen liegt es
  vor dem Beginn. `end` steht nur in der Ausgabe, wenn es nach `start` liegt.

- **Gremium nicht veröffentlicht.** Nennt die Quelle an einer Sitzung ein Gremium, das sie nicht öffentlich ausgibt,
  fehlt es im Bestand. Der Verweis geht nicht verloren: `mandari:organizationNotPublished` nennt die Adressen im
  Quellsystem. Trägt die Sitzung keinen eigenen Namen, heißt sie in mandari „Sitzung eines nicht veröffentlichten
  Gremiums“ statt nur „Sitzung“.

Eine Ableitung aus dem Namen kann danebenliegen. Wer es genau wissen muss, prüft `mandari:cancelledDerived` und
sieht bei der Quelle nach.

## Antragstellende Fraktionen (Paper)

Keine Quelle liefert bisher `originatorOrganization`. Wir ermitteln deshalb selbst, welche Fraktion(en) oder
Ratsgruppe(n) einen Antrag oder eine Anfrage gestellt haben (Issue #1138), ohne KI und in dieser Reihenfolge; der erste
Weg mit Ergebnis gilt:

1. `source`: Die Quelle nennt `originatorOrganization`.
2. `title`: Vorlagenart oder Titel nennen die Fraktion beim Antrag („Antrag der CDU-Fraktion: …“, „(Antrag
   SPD-Fraktion)“, Vorlagenart „Antrag CDU“). Antworten und Stellungnahmen der Verwaltung zählen nicht.
3. `person`: Die Quelle nennt `originatorPerson`; gezählt wird deren Fraktion am Datum der Vorlage.
4. `signature`: Im Unterschriftenblock des Hauptdokuments stehen Personen mit Fraktion am Datum der Vorlage.

Abgeglichen wird nur mit den Fraktionen und Ratsgruppen der eigenen Kommune, über Schreibvarianten
(„Grüne“, „Bündnis 90/Die Grünen“, „GRÜNE“). Gemeinsame Anträge nennen mehrere; Mehrdeutiges bleibt leer.
Gezählt wird die Fraktion, nicht die Partei der Wahl. Kennt OParl in einer Kommune keine Fraktionsmitgliedschaften
(etwa Münster), gilt eine von uns gepflegte Liste mit Zeiträumen; der Name ist der zum Datum der Vorlage.

**Wo die Fraktion steht:**

- `originatorOrganization`: Verweise auf unsere Organization-Objekte, nur wenn es die Fraktion dort gibt.
- `mandari:originatorName`: die Namen der Fraktionen, für die es **kein** Organization-Objekt gibt. Wir verlinken in
  diesem Fall nicht künstlich. Wer nur Namen braucht (etwa für eine Anzeige), nimmt `mandari:originator`.
- `mandari:originator`: alle antragstellenden Fraktionen in einer Liste, je Eintrag `name` (Name zum Datum der
  Vorlage), `shortName` (Kurzform für Leser, z. B. „Grüne“), `type` (`fraktion`, `gruppe` für Ratsgruppen,
  `einzelmandat` für Mandate ohne Fraktionsstatus) und `organization` (Adresse des Organization-Objekts, falls es eines
  gibt).
- `mandari:originatorSource`: der Weg der Erkennung (`source`, `title`, `person`, `signature`).

```json
"originatorOrganization": ["https://mandari.de/oparl/v1/organization/…"],
"mandari:originatorName": ["Fraktion Volt"],
"mandari:originator": [
  {"name": "SPD-Fraktion", "shortName": "SPD", "type": "fraktion", "organization": "https://mandari.de/oparl/v1/organization/…"},
  {"name": "Fraktion Volt", "shortName": "Volt", "type": "fraktion"}
],
"mandari:originatorSource": "title"
```

Ohne erkannte Fraktion fehlen alle vier Felder. Die Erkennung läuft nach dem Abruf; ändert sich nur ihr Ergebnis,
ändert sich `modified` der Vorlage nicht.

## Einschränkungen (v1)

- **Nicht abgebildete Referenzen**: Felder ohne Fremdschlüssel im Datenmodell
  (`Meeting.participant`, `Paper.originatorPerson`/`underDirectionOf`/`relatedPaper`,
  `Organization.subOrganizationOf`,
  `AgendaItem.resolutionFile`) werden ausgelassen, statt Original-URLs
  durchzureichen. `Paper.originatorOrganization` steht dagegen aus der eigenen Erkennung bereit
  (siehe „Antragstellende Fraktionen“).
- **Lizenz**: Die Lizenz der Quelldaten wird — soweit von der Kommune angegeben —
  am Body-Objekt (`license`) durchgereicht. Eine übergreifende Angabe am System-Objekt gibt es
  nur, wenn der Betreiber `OPARL_LICENSE_URL` setzt; sie gilt laut Spezifikation für alle Objekte
  ohne eigene Angabe und setzt voraus, dass die Lizenzen der Quellen das zulassen.
- **Orte aus Text**: Location-Objekte, die aus der Textangabe einer Sitzung entstehen, stehen nicht
  in der Orte-Liste der Kommune; sie sind eingebettet und unter ihrer ID abrufbar. Dazu gehört der
  Sitzungsort eines Session-Mandanten: Er gehört zur Sitzung und steht im Bestand als Text an ihr,
  nicht als eigenes Objekt. Wird die Sitzung zurückgenommen, liefert seine Adresse nur noch ein
  gekürztes Objekt mit `"deleted": true`.
- Meetings-Protokolle (`invitation`, `resultsProtocol`, `verbatimProtocol`) und
  `Paper.mainFile` werden über die Original-Rohdaten zugeordnet; fehlt diese
  Zuordnung, erscheinen die Dateien unter `auxiliaryFile`.

## Betrieb

| Umgebungsvariable | Standard | Bedeutung |
|-------------------|----------|-----------|
| `OPARL_BASE_URL` | `SITE_URL` + `/oparl` | Basis-URL aller Objekt-IDs |
| `OPARL_API_PAGE_SIZE` | `100` | Objekte pro Listen-Seite |
| `OPARL_API_RATE_LIMIT` | `120` | Anfragen/Minute je IP (`0` = deaktiviert) |
| `OPARL_API_CACHE_SECONDS` | `60` | Cache-Dauer ungefilterter Listen-Seiten |
| `OPARL_LICENSE_URL` | leer | URL der Lizenz am System-Objekt (`license`); leer = keine übergreifende Angabe |
| `OPARL_CHANGES_ENABLED` | `false` | Änderungsfeed je Kommune einschalten (Aggregator und Session-Schnittstelle) |
| `OPARL_CHANGES_RETENTION_DAYS` | `90` | Gültigkeit eines Cursors des Änderungsfeeds in Tagen (mindestens 30) |
| `OPARL_SNAPSHOT_PARALLEL` | `2` | Snapshots, die gleichzeitig in der Anwendung entstehen dürfen (große baut der Worker); weitere Anfragen erhalten `503` mit `Retry-After`. Je Client-Adresse höchstens einer (`429`) |

**Änderungsfeed einschalten:** Der Feed liest die öffentlichen Ereignisse `ris.*` aus dem Journal der
Ereignistechnik. Er gehört erst eingeschaltet (`OPARL_CHANGES_ENABLED=true`), wenn in der Installation
der Sequenzierer läuft (`manage.py events_sequencer`) und die Erzeuger Ereignisse schreiben (Ingestor
bzw. Session) – sonst bliebe er leer und täuschte Abnehmern vor, es habe sich nichts geändert.
`INGESTOR_EVENTS_ENABLED=true` gehört dafür an Ingestor **und** Anwendung: Nimmt mandari Session ein
Objekt sofort aus dem Bürgerportal zurück (nichtöffentlich gestellt, gelöscht, zurück in den Entwurf),
markiert die Anwendung die Zeile im Bestand und meldet die Rücknahme selbst (`hub.ris.retraction`); der
Ingestor findet sie beim nächsten Abgleich schon markiert vor und meldet sie nicht noch einmal.
Mit `SESSION_EVENTS` meldet Session ihre Änderungen an Sitzungen, Tagesordnung, Vorlagen, Beratungsfolge,
Anlagen, Abstimmungen, Beschlüssen und Niederschriften zusätzlich sofort selbst (`docs/DATENDREHSCHEIBE.md`, Abschnitt „Session als Erzeuger“);
der Feed der Session-Schnittstelle nennt ein Objekt dann bis zur Ablösung des Spiegels zweimal. Der Aggregator liest
diese Ereignisse nicht, nur die des Abgleichs (Abschnitt „Einschränkungen“). Mit Docker Compose reicht
`docker-compose.yml` die Schalter aus der `.env` an Anwendung und Worker durch.
Ausgeschaltet gibt es die Adresse nicht, und kein Body weist auf sie hin. Das Journal muss seine Zeilen
mindestens `OPARL_CHANGES_RETENTION_DAYS` Tage behalten; ein Aufräumen darf nie kürzer greifen und
hält fest, was es gelöscht hat (`apps.events.pruning`) – nur daran erkennt der Feed, dass Abnehmern
Zeilen fehlen können. Der Schlüssel der Cursor ist aus `SECRET_KEY` abgeleitet: Nach einem Wechsel des
Schlüssels sind ausgegebene Cursor ungültig (`410`), und Abnehmer steigen über den Snapshot wieder ein; Schlüssel in
Djangos `SECRET_KEY_FALLBACKS` gelten weiter.

**`modified` der Session-Schnittstelle (ab 0.15, #1229):** Mit `SESSION_EVENTS` verschiebt eine erfasste Änderung, die
die Öffentlichkeit nicht erfährt, `modified` nicht (Spalten `public_modified_at`, `nonpublic_updated_at`, Migration
`session.0072`). Nichts nachzutragen: Ohne Markierung gilt wie bisher `updated_at`. Die Profile Änderungsfeed und
Snapshot nennt die Session-Schnittstelle nur im aktiven Betrieb (`SESSION_EVENTS=aktiv`, nicht im Schattenbetrieb).

**`modified` ohne Zeitstempel der Quelle (ab 0.15, #1229):** Nennt die Quelle für ein Objekt keinen `modified`, gab der
Aggregator bisher `updated_at` aus, das auch Arbeiten ohne Änderung der Ausgabe stempeln (Texterkennung, Verortung,
Löschabgleich). Seit 0.15 gilt `public_modified_at`: Der Abgleich setzt es, sobald er die Zeile mit einem Ereignis
schreibt, und hält es sonst fest; `oparl_modified` bleibt der Zeitstempel der Quelle. Ingestor und Anwendung gehören
zusammen auf 0.15 (die Migration `insight_core.0079` legt die Spalte an, bevor der Ingestor sie schreibt). Nach dem Update einmal `manage.py modified_festschreiben` (Probelauf, zählt je
Tabelle) und `manage.py modified_festschreiben --ausfuehren` (stapelweise, `--stapel`, `--pause`) ausführen: Das
schreibt das bisherige `modified` der übrigen Zeilen fest, ohne die Ausgabe zu ändern; idempotent.

**Snapshot im Betrieb:** Ein Snapshot liest den ganzen öffentlichen Bestand einer Kommune. Ab 500 Vorgängen baut ihn
deshalb der Worker (`oparl_snapshots_bauen`, ein eigener Prozess, immer nur
einer zugleich) und legt ihn gepackt unter `snapshots/` in der Dokumentablage ab. Das geschieht nur auf Abruf und je
Kommune und Form höchstens einmal am Tag, dazu nach einer Rücknahme. Was drei Tage alt ist, entfernt der Zeitplan
`snapshots_pflegen`. Voraussetzung ist die gemeinsame Dokumentablage von Anwendung und Worker (Standard,
`FILE_STORE_SHARED`).

Der Snapshot einer kleineren Kommune entsteht in der Anfrage, ebenso der eines Mandanten von Session und jeder in
einer Installation ohne laufenden Worker. Er wird in
eine temporäre Datei geschrieben (Platz im temporären Verzeichnis des Containers: bei großen Kommunen
einige hundert Megabyte) und danach in Blöcken übertragen; die Datenbank liest nur die Anfrage selbst,
ein langsamer Abnehmer hält keine Verbindung fest. `OPARL_SNAPSHOT_PARALLEL` begrenzt, wie viele
gleichzeitig entstehen (über den gemeinsamen Cache der Installation), und je Client-Adresse entsteht
höchstens einer: Ein einzelner Abnehmer belegt nicht alle Plätze, auch nicht mit abgebrochenen Abrufen,
deren Aufbau noch läuft. Bis die Datei fertig ist, fließt kein Byte zum Abnehmer. Vor dem Einschalten
Bauzeit und Größe für die größte Kommune der Installation messen und das Leerlauf-Zeitlimit
vorgeschalteter Proxys und Ingress-Komponenten darauf abstimmen:

```bash
python manage.py oparl_snapshot_messen              # die größte gelistete Kommune
python manage.py oparl_snapshot_messen --anzahl 3   # die drei größten
```

Der Befehl baut den Snapshot nach dem kommParl-Profil (den größeren: jedes Objekt in einer eigenen Zeile) auf demselben
Weg in eine temporäre Datei, misst und verwirft sie; er
braucht den Schalter nicht und gibt nichts an Abnehmer. Mit Docker Compose am besten in einem eigenen
Container (`docker compose run --rm --no-deps mandari python manage.py oparl_snapshot_messen`), damit die
Messung nicht am Speicherlimit der laufenden Anwendung zehrt. Ein Snapshot belegt beim Bauen CPU im
Anwendungsprozess. Läuft die Anwendung in einem einzigen Prozess, `OPARL_SNAPSHOT_PARALLEL=1` setzen,
damit gleichzeitige Snapshots die übrigen Anfragen nicht spürbar verlangsamen.

**Ereignismenge messen:** Wie viele Ereignisse ein Vollabgleich schreibt und wie viele Einträge der Feed daraus macht
(mit den einbettenden Objekten), zählt ein zweiter Befehl, ebenfalls nur lesend und ohne den Schalter. Ereignisse gibt
es erst mit eingeschalteten Erzeugern (`INGESTOR_EVENTS_ENABLED`): erst sie einschalten, einen Vollabgleich abwarten,
dann seinen Zeitraum messen:

```bash
python manage.py oparl_feed_messen                  # die fünf Kommunen mit den meisten Ereignissen, letzte 24 Stunden
python manage.py oparl_feed_messen --stunden 168    # eine Woche
python manage.py oparl_feed_messen --body <uuid>    # eine bestimmte Kommune
```

**Nach dem Einschalten prüfen:** `scripts/feed_abnehmer.py` liest eine Kommune wie ein Abnehmer – Body,
Snapshot, Feed ab dem Cursor des Snapshots bis zur leeren Seite, eine Stichprobe der Adressen, zuletzt
`304` mit `If-None-Match` – und meldet jede Abweichung von den Zusagen dieses Abschnitts (Exit-Code 1).
Nur lesend, mit Pausen unterhalb der Ratenbegrenzung:

```bash
python scripts/feed_abnehmer.py https://<installation>/oparl/v1/body/<uuid>
python scripts/feed_abnehmer.py https://<installation>/oparl/v1/body/<uuid> --von-vorn   # alle Einträge
```

**Eine Serialisierung für beide Ausgaben:** Aggregator und Session-Schnittstelle
(`SESSION_OPARL_API.md`) gehen denselben Weg – Abbildung auf das kanonische Modell, dann Ausgabe
(ADR `docs/adr/20260929-kanonisches-modell.md`):

| Schritt | Aggregator | Session-Schnittstelle |
|---|---|---|
| Was ist sichtbar, unter welcher Adresse? | `mandari/hub/api/aggregator.py`, Routen in `mandari/hub/api/urls.py` | `mandari/apps/session/api/oparl.py` |
| Abbildung auf das kanonische Modell | `mandari/hub/ris/mapping/bestand.py` | `mandari/hub/ris/mapping/session.py` |
| Bausteine des Modells (Typ-URLs, Datum und Zeit, gekürzte Objekte, `organizationType`) | `mandari/hub/ris/canonical.py` | dieselben |
| Serialisierung: Zeitfilter, Blättern, Listen-Hülle, Gelöschtes in inkrementellen Listen | `mandari/hub/api/serialization.py` | dieselbe |
| Änderungsfeed | `mandari/hub/api/changes.py` | derselbe |
| Snapshot | `mandari/hub/api/snapshot.py`, fertige Dateien in `mandari/hub/api/snapshot_ablage.py` | `mandari/hub/api/snapshot.py` |
| HTTP-Hülle: JSON, `ETag`/`304`, Fehler, CORS, Rate-Limit | `mandari/hub/api/http.py` | dieselbe |

Wer ein Feld ergänzt oder ändert, tut das in der Abbildung der Quelle; wer das Verhalten von Listen,
Filtern oder Fehlern ändert, in `hub/api` – es gilt dann für beide Ausgaben. Das frühere Paket
`oparl_api` ist darin aufgegangen.

**Kanonische Kennungen** (ADR `docs/adr/20260929-kanonisches-modell.md`): Jedes Objekt des
RIS-Bestands trägt die Kennung `uuid5(NS_MANDARI_RIS, URI)` aus `shared/mandari_oparl/ids.py`.
Die URI ist bei Fremd-RIS die `id` der Quelle, bei Session-Mandanten die öffentliche OParl-URL auf
der einmal festgeschriebenen Basisadresse der Installation (anfangs gleich `SITE_URL`; ein
Domainwechsel ändert keine Kennung, siehe `docs/SESSION_OPARL_API.md`, „Domainwechsel“). Der
Namensraum ist der URL-Namensraum aus RFC 9562 und ändert sich nie.
Ingestor und Django vergeben neue Kennungen mit derselben Funktion; beide Testsuiten prüfen die
gemeinsamen Testvektoren (`shared/mandari_oparl/ids_testvektoren.json`). Bestehende Kennungen bleiben
unverändert. Abweichungen im Bestand zählt ein lesender Befehl:

```bash
# je Quelle und Entität: abweichende Kennung, abweichende URI (Session), ohne URI, Kollisionen;
# dazu die festgeschriebene Basis der Kennungen im Vergleich zu SITE_URL
python manage.py check_ris_ids --dry-run
python manage.py check_ris_ids --dry-run --source <UUID oder URL der Quelle> --examples 5
```

**Physische Löschung auf Aufforderung einer Kommune** (`purge_deleted`):

```bash
# Dry-Run: zeigt markierte Objekte einer Kommune
python manage.py purge_deleted --body <slug>

# Nur Markierungen älter als 30 Tage / nur bestimmte Objekte
python manage.py purge_deleted --body <slug> --older-than 30
python manage.py purge_deleted --ids <uuid> <uuid>

# Endgültig löschen (inkl. Elasticsearch-Dokumente + lokale Dateikopien)
python manage.py purge_deleted --body <slug> --yes
```

Objekte mit Verweisen aus Work, Mandanten oder Session bleiben stehen, ebenso Personen mit Ratsfragen aus dem
Bürgerportal; der Dry-Run nennt sie je Art. Abgeleitete Geodaten gelöschter Vorgänge (Verortungen, Planbezüge) gehen
mit (Issue #524).

Smoke-Tests: `python scripts/smoke_oparl_api.py` (SQLite, synthetische Daten aller
zwölf Objekttypen, 95 Checks) und `python scripts/smoke_tombstones.py`
(Tombstone-Verhalten: Sync-Markierung, Portal-Ausblendung, API-Tombstones,
purge_deleted).
