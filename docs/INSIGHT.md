# Bürgerportal: Kommunenwechsel, Fraktionen, Ratsfragen, Personenfotos, Suche, Stand der Anträge, E-Mail bei Neuem, Stadtteile, Themen, Mitreden

Kleinere Funktionen des Bürgerportals (mandari Insight). Verortung und Karten stehen in [INSIGHT_GEO.md](INSIGHT_GEO.md),
der KI-Assistent in [KI.md](KI.md), Live-Übertragungen in [LIVE_UEBERTRAGUNG.md](LIVE_UEBERTRAGUNG.md).

## 1. Kommunenwechsel und Kommunenverzeichnis

In Deutschland gibt es rund 11.000 Gemeinden, dazu Gemeindeverbände wie Samtgemeinden, Verbandsgemeinden und
Ämter. Das Bürgerportal zeigt deshalb nie eine Liste aller Kommunen. Wer die Kommune wechselt (Seitenleiste,
Kopfzeile am Handy oder Auswahlseite `/insight/`), hat vier Wege:

1. **Suchfeld „Kommune oder Postleitzahl“.** Während der Eingabe kommen höchstens acht Vorschläge vom Server,
   unscharf (Tippfehler) und umlauttolerant („Ubungsheim“ findet „Übungsheim“). Gefunden wird über den Namen, einen
   Ortsteil oder eine Postleitzahl. Kreis und Land stehen in der zweiten Zeile, damit gleichnamige Orte
   unterscheidbar sind; ein zweites Wort filtert danach („Beispielstadt Hessen“).
2. **„In meiner Nähe“.** Nur auf Klick fragt der Browser den Standort. An den Server geht ausschließlich eine
   Zelle von 0,1 Grad (etwa 11 km), die genaue Entfernung rechnet der Browser. Gespeichert wird nichts. Dafür
   muss der Proxy den Standort für die eigene Seite erlauben (siehe „Proxy und Standortfreigabe“ unten).
3. **„Zuletzt besucht“.** Bis zu fünf Kommunen merkt sich der Browser selbst (`localStorage`, kein Cookie).
4. **Stöbern** Land → Kreis → (Gemeindeverband →) Kommune. Kreisfreie Städte sind auf der Ebene des Landes direkt
   wählbar; Kreise mit mehr als 40 Einträgen gliedern sich zuerst nach Gemeindeverbänden.

Wählbar sind nur Kommunen mit Daten, also mit einer gelisteten Körperschaft (`OParlBody.is_listed`) desselben
Regionalschlüssels oder AGS. Alle übrigen erscheinen mit dem Hinweis „noch nicht verfügbar“. Jede Kommune behält
ihre direkte Adresse `/insight/k/<slug>/`.

Ohne JavaScript leistet die Seite `/insight/kommunen/` dasselbe mit Formular und Links. Am Handy öffnet sich der
Wechsel als Blatt über den ganzen Bildschirm mit dem Fokus im Suchfeld; Pfeiltasten wandern zwischen Suchfeld und
Vorschlägen, Escape führt zurück bzw. schließt den Dialog.

### Schnittstellen des Kommunenwechsels

Keine der drei Antworten hängt von der gewählten Kommune ab oder legt eine Sitzung an; der Browser darf sie
zwischenspeichern (`Cache-Control: public`). Weil die Anmeldeprüfung jede Anfrage sieht, tragen sie `Vary: Cookie`:
Ein gemeinsamer Cache teilt sie nur zwischen Anfragen mit demselben Cookie. Stammt das Verzeichnis aus einer Datei,
nennt jede Antwort zusätzlich ihre Quellen (`quellen`: Name, Adresse, Lizenz, Adresse der Lizenz).

| Adresse | Zweck |
|---|---|
| `GET /insight/kommunen/vorschlaege/?q=…` | höchstens acht Vorschläge (`name`, `ort`, `hinweis`, `verfuegbar`, `url`) |
| `GET /insight/kommunen/naehe/?zelle=51.9,7.6` | Kandidaten rund um die Zelle mit Koordinaten, dazu die nächste Kommune mit Daten |
| `GET /insight/kommunen/stoebern/?land=05&kreis=05999&verband=…` | eine Stufe des Stöberns |

Code: `insight_core/services/kommunenverzeichnis.py` (Suche, Nähe, Stöbern), `insight_core/views/kommunen.py`,
`frontend/alpine/kommunen-wahl.ts`, `templates/components/kommunen_wahl.html`.

### Verzeichnis füllen

Das Verzeichnis (`Municipality`, Suchbegriffe in `MunicipalityTerm`) wird per CSV-Datei befüllt. In PostgreSQL
legt die Migration die Erweiterung `pg_trgm` und einen Trigramm-Index auf die Suchbegriffe an; die Suche antwortet
damit auch bei Zehntausenden Begriffen in wenigen Millisekunden.

```bash
python manage.py kommunenverzeichnis_importieren --datei kommunen.csv            # anlegen bzw. aktualisieren
python manage.py kommunenverzeichnis_importieren --datei kommunen.csv --ersetzen # Einträge außerhalb der Datei entfernen
python manage.py kommunenverzeichnis_importieren --aus-koerperschaften           # gelistete Kommunen ergänzen
```

Die gelisteten Kommunen ergänzt der Worker selbst: Der Zeitplan `insight_core.schedules.kommunenverzeichnis_abgleichen`
übernimmt stündlich jede gelistete Kommune mit Regionalschlüssel oder AGS, die im Verzeichnis fehlt (idempotent,
wie `--aus-koerperschaften`). Nach einem Deploy und nach dem Listen einer neuen Kommune ist der Wechsel damit
spätestens nach einer Stunde vollständig, ohne Handgriff. Wer nicht warten will, ruft den Befehl einmal von Hand auf.

Format: UTF-8, Semikolon, Kopfzeile, je Gemeinde, Gemeindeverband oder kreisfreie Stadt eine Zeile.

```
schluessel;name;art;kreis;breite;laenge;plz;ortsteile
059990000000;Beispielstadt;Kreisfreie Stadt;;51.9625;7.6256;48143|48145;Nordviertel|Heidekamp
039995401000;Samtgemeinde Heideland;Samtgemeinde;Landkreis Musterkreis;52.62;10.24;;
039995401014;Moorbach;Gemeinde;Landkreis Musterkreis;52.61;10.24;29331;Unterdorf
```

| Spalte | Inhalt |
|---|---|
| `schluessel` | Regionalschlüssel (12 Stellen) oder, wenn nicht bekannt, Amtlicher Gemeindeschlüssel (8 Stellen); Land und Kreis ergeben sich daraus |
| `name` | Name ohne Zusatz „Stadt“ bzw. „Gemeinde“ |
| `art` | z. B. Stadt, Gemeinde, Kreisfreie Stadt, Samtgemeinde; Samtgemeinde, Verbandsgemeinde, Amt und Verwaltungsgemeinschaft bilden im Stöbern eine eigene Stufe |
| `kreis` | Name des Kreises, bei kreisfreien Städten leer |
| `breite`, `laenge` | Mittelpunkt in Dezimalgrad (für „In meiner Nähe“), optional |
| `plz`, `ortsteile` | mit `|` getrennt, optional |

Der Import ist idempotent und läuft in einer Transaktion; fehlerhafte Zeilen werden mit Zeilennummer gemeldet und
übersprungen. Ohne Import findet der Wechsel weiterhin alle gelisteten Kommunen über ihren Namen; „noch nicht
verfügbar“, Ortsteile, Postleitzahlen und das Stöbern brauchen das Verzeichnis.

**Quellen und Namensnennung.** Schlüssel, Namen, Kreise und Mittelpunkte enthält das Gemeindeverzeichnis des
Statistischen Bundesamts (GV-ISys, Datenlizenz Deutschland – Namensnennung 2.0). Postleitzahlen und Ortsteile lassen
sich aus OpenStreetMap ableiten (ODbL, Namensnennung „© OpenStreetMap-Mitwirkende“). Einträge aus der Datei tragen
das Merkmal `imported`; sobald es einen solchen Eintrag gibt, nennen der Kommunenwechsel, die Seite
`/insight/kommunen/` und die drei Schnittstellen beide Quellen mit Lizenz. Die Antworten der Schnittstellen sind
damit Auszüge einer abgeleiteten Datenbank unter ODbL. Wer andere Quellen nutzt, setzt die Nennung in den
Einstellungen (`INSIGHT_KOMMUNENVERZEICHNIS_QUELLEN`, Liste mit `name`, `url`, `lizenz`, `lizenz_url`). Die
Umwandlung der Quellen in das Format oben übernimmt der Betreiber.

### Proxy und Standortfreigabe

„In meiner Nähe“ braucht die Standortfreigabe des Browsers. Das mitgelieferte `Caddyfile` erlaubt sie nur für die
eigene Seite (`Permissions-Policy: camera=(), microphone=(), geolocation=(self)`). Es setzt die Policy nur als
Vorgabe (`?Permissions-Policy`), wenn die Antwort keine eigene mitbringt: Die Website unter derselben Domain schickt
eine strengere Policy, die der Proxy sonst überschriebe. Wer einen eigenen Proxy betreibt,
darf `geolocation` nicht ganz sperren (`geolocation=()`): Der Browser lehnt die Abfrage dann ohne Rückfrage ab, und
der Wechsel meldet nur, dass der Standort nicht freigegeben wurde.

## 2. Fraktionen ohne OParl-Fraktion

Issue #916. Viele Ratsinformationssysteme liefern über OParl keine Fraktionsmitgliedschaften; die Fraktionen
erscheinen dort nicht als Gremium (Beispiel: eine Kommune mit 160 Gremien, keines als Fraktion gekennzeichnet).
Das Personenverzeichnis konnte dann keine Fraktion zeigen. Insight pflegt die Zuordnung deshalb selbst.

### Datenmodell der Fraktionszuordnung

`insight_core.PersonFraktion` (Tabelle `insight_person_fraktionen`, Migration `insight_core/0053_person_fraktion`),
eine Zeile je Zuordnung einer Person in einer Körperschaft:

| Feld | Bedeutung |
|------|-----------|
| `person`, `body` | Person und Körperschaft (`PROTECT`, ADR [Fremdschlüssel](adr/20260929-fremdschluessel-ris-bestand.md)) |
| `bezeichnung` | Name der Fraktion, z. B. „Fraktion A“ |
| `organisation` | optional: die Fraktion als Gremium im RIS (`SET_NULL`) |
| `partei` | optional, Text |
| `gueltig_ab`, `gueltig_bis` | Zeitraum; leer = offen |
| `quelle` | `einblendung` (Live-Übertragung), `hand` (Admin), `oparl` |
| `status` | `bestaetigt`, `vorschlag`, `abgelehnt` |
| `belege`, `zuletzt_gesehen` | Zahl und Zeitpunkt der Lesungen aus der Einblendung |

Die Datenbank erzwingt höchstens eine laufende bestätigte Zuordnung (ohne Ende) je Person und Körperschaft und
einen offenen Vorschlag je Bezeichnung (ohne Groß-/Kleinschreibung). Eigene Tabelle statt Spalten an `oparl_*`:
Der Ingestor schreibt diese Tabellen und kennt die Zuordnung nicht.

Gespeichert werden nur Bezeichnung, Zeitpunkte und Zahl der Lesungen, nie Bild- oder Tondaten.

### Regeln der automatischen Übernahme

`insight_core/services/fraktionen.py`, Schnittstelle für die Live-Erkennung (#915):

```python
fraktion_aus_einblendung(*, person, body, bezeichnung, zeitpunkt, eindeutig) -> PersonFraktion | None
aktuelle_fraktion(person, body, *, stichtag=None) -> PersonFraktion | None
```

- Gleiche bestätigte Zuordnung: eine Lesung mehr (`belege`), `zuletzt_gesehen` geht nie zurück.
- Keine bestätigte Zuordnung: bei `eindeutig=True` (Person eindeutig zugeordnet, Fraktion mehrfach gleich gelesen)
  entsteht eine bestätigte Zuordnung mit Quelle `einblendung` und Beginn am Tag der Lesung, sonst ein Vorschlag.
  Ein Vorschlag gleicher Bezeichnung zählt hoch bzw. wird bestätigt.
- Abweichende Bezeichnung bei bestehender bestätigter Zuordnung: nur ein Vorschlag, nie ein Überschreiben. Von Hand
  gepflegte Werte ändert der automatische Weg damit nie; bei der Anzeige gehen sie vor.
- Abgelehnte Bezeichnungen und beendete Zuordnungen gleicher Bezeichnung kommen nicht von selbst zurück.
- Funktionsbezeichnungen („Oberbürgermeisterin“, „Beigeordneter“, „Kämmerer“) sind keine Fraktion. Der Aufrufer
  filtert sie; der Dienst fängt die üblichen zusätzlich ab und gibt `None` zurück.
- Nebenläufig: Sperre der Zuordnungen von Person und Körperschaft, Unique-Constraints und neuer Versuch, wenn eine
  gleichzeitige Lesung die Zuordnung eben angelegt hat.

### Aus Live-Übertragungen

Das Abonnement `insight.fraktionen_live` (`insight_core/services/fraktionen_live.py`, registriert in
`insight_core/subscribers.py`) ruft `fraktion_aus_einblendung` für jede neue Wortmeldung einer Live-Übertragung
auf (`ris.broadcast.speaker_changed`, [Live-Übertragungen](LIVE_UEBERTRAGUNG.md)):

- Angaben über `hub.live.selectors.wortmeldung`; nur Wortmeldungen mit zugeordneter Person und gelesener Fraktion,
  Funktionen zählen nicht.
- `eindeutig`: Person eindeutig zugeordnet und mindestens zweimal gleich gelesen; sonst ein Vorschlag.
- Idempotent: `insight_core.PersonFraktionBeleg` (Tabelle `insight_person_fraktion_belege`, Migration
  `insight_core/0054_person_fraktion_beleg`) hält jede verbuchte Wortmeldung fest, nur mit Kennungen. Erneute
  Zustellung und Nachholen zählen sie nicht noch einmal.
- Registriert, solange `LIVE_UEBERTRAGUNG_AKTIV` an ist; transaktional, ohne Schattenbetrieb (es gibt keinen
  bisherigen Weg). Abschalten: Abonnement im Admin pausieren.
- Nachholen für vorhandene Wortmeldungen, etwa aus eingespielten Protokollen (die schreiben keine Ereignisse):

  ```bash
  python manage.py fraktionen_aus_wortmeldungen --meeting <uuid> --probelauf   # nur zählen
  python manage.py fraktionen_aus_wortmeldungen --meeting <uuid>               # oder --body <uuid>, ohne: alle
  ```

### Anzeige der Fraktion

Personenverzeichnis und Personenseite zeigen die bestätigte Zuordnung nur, wenn OParl keine Fraktion nennt
(`services/personen_liste.py`, `angaben_fuer`; eine zusätzliche Abfrage je Seite). Die Quelle bleibt erkennbar: in
der Liste gepunktet unterstrichen mit Tooltip („laut Einblendung der Live-Übertragung“ bzw. „redaktionell
gepflegt“) und Text für Bildschirmleser, auf der Personenseite als kleiner Zusatz hinter der Fraktion.
Vorschläge erscheinen nirgends öffentlich.

### Pflege im Admin

Admin → Insight → Fraktionszuordnungen (Filter Körperschaft, Quelle, Status; Suche nach Person, Fraktion, Partei).

- **Anlegen:** immer `quelle=hand`, `status=bestaetigt`; ohne Körperschaft gilt die der Person.
- **Bestätigen** (Aktion): Vorschlag wird bestätigt; eine bisherige laufende Zuordnung derselben Person endet am
  Vortag des Beginns.
- **Ablehnen** (Aktion): auch für bestätigte Zuordnungen, etwa nach falscher Personenzuordnung.
- Wer Bezeichnung, Partei oder Gremium ändert, macht die Zuordnung zur Handpflege (`quelle=hand`).

Personen und Körperschaften mit Fraktionszuordnungen werden beim Aufräumen (`purge_deleted`) und beim Entfernen einer
Kommune nicht gelöscht; die Verweisprüfung (`services/external_references.py`) führt sie wie Arbeitsdaten.

### Meldung an die Datendrehscheibe

Jede Änderung an einer bestätigten Zuordnung und die Ablehnung einer bisher bestätigten meldet
`ris.person.faction_assigned` v1 (`oeffentlich`, Aggregat `Person`, Erzeuger `hub/ris/faction_assignment.py`) im
selben `transaction.atomic`-Block. Nutzlast nur mit Kennungen, Codes und Daten (siehe
[Ereigniskatalog](EREIGNISKATALOG.md)); Bezeichnung und Partei stehen nie darin. Schalter wie beim Ingestor:
`INGESTOR_EVENTS_ENABLED`, eine Quelle mit `sync_config["events_enabled"] = false` bleibt ausgenommen.

## 3. Ratsfragen

Bürger:innen stellen Mandatsträger:innen öffentliche Fragen; Fragen und Antworten sind
für alle sichtbar. Eigener Reiter **Ratsfragen** im Insight-Portal (`/insight/fragen/`).

**Pausiert (Standard).** Bis zum Neuaufbau sind die Ratsfragen über `INSIGHT_QUESTIONS_ENABLED=false`
eingefroren (Issue #734):

- Portal, Detailseiten und der Reiter „Fragen“ der Personen zeigen die bisherigen Fragen und Antworten mit
  einem Hinweis. Antwortquoten und Antwortzeiten je Person und Fraktion sind ausgeblendet; offene Fragen
  tragen „Ohne Antwort“ statt „Offen seit … Tagen“.
- Stellen, Bestätigen, Antworten und die Bestätigungsseite antworten mit 404.
- Keine Mails (Bestätigung, Moderation, Ratsmitglied, Fragesteller:in), keine Erinnerungen;
  `send_question_reminders` endet mit Hinweis. Die Admin-Aktionen zum Freischalten und Erinnern ändern
  nichts; Ablehnen bleibt möglich.

Mit `INSIGHT_QUESTIONS_ENABLED=true` gilt der folgende Ablauf.

**Ablauf**

1. Frage stellen (`/insight/fragen/stellen/` → Person wählen → Formular mit Themenbereich)
2. E-Mail-Verifizierung durch die Fragesteller:in
3. Moderation im Django-Admin (`/admin/insight_core/publicquestion/`) — Moderator:innen
   erhalten bei jeder verifizierten Frage und jeder eingereichten Antwort eine Hinweis-Mail
4. Freischaltung: Ratsmitglied erhält Antwort-Link (Token, kein Login), Fragesteller:in den
   öffentlichen Link
5. Antwort → Moderation → Veröffentlichung; Fragesteller:in wird informiert

**Wer darf gefragt werden?** `question_service.is_mandate_holder()`: aktive Mitgliedschaft in
einem Hauptorgan (Rat, Stadtrat, Kreistag, Regionalrat, …; Verwaltungs-/Protokollrollen
ausgenommen) **oder** in einer Fraktion. Damit funktioniert die Erkennung unabhängig von den
RIS-spezifischen Rollenbezeichnungen.

**Konfiguration**

| Variable | Bedeutung |
|----------|-----------|
| `INSIGHT_QUESTIONS_ENABLED` | `true` schaltet die Ratsfragen ein; Standard `false` (pausiert, siehe oben) |
| `INSIGHT_MODERATION_EMAILS` | Kommagetrennte Empfänger der Moderations-Hinweise; leer → alle aktiven Superuser mit E-Mail |
| `SITE_URL` | Basis für alle Links in E-Mails |

**Zeitplan im Worker** `befehl:send_question_reminders` (täglich 07:30, erinnert Ratsmitglieder
14 Tage nach Veröffentlichung, danach alle 14 Tage; `DEPLOYMENT.md`, „Geplante Aufgaben“).

## 4. Personenfotos

**Abgeschaltet (Issue #1560, Datensparsamkeit):** mandari zeigt keine Fotos von Personen mehr (überall Initialen),
der Zeitplan entfällt, und `/media/persons/photos/` wird nicht mehr ausgeliefert. Gespeicherte Fotos bleiben im
Bestand. Der Rest dieses Abschnitts beschreibt den Abruf, wie er für den Handbetrieb weiter vorhanden ist.

Fotos werden aus dem Ratsinformationssystem geladen und **lokal zwischengespeichert**
(`OParlPerson.photo`, max. 400 px JPEG). Vorteile: keine kaputten Hotlinks bei RIS-Umzügen oder
Bot-Schutz, keine 404-Requests im Browser, klarer Initialen-Fallback bei „kein Foto“.

**Konfiguration je Kommune** (Admin → Kommunen → „Personenfotos“): URL-Template mit `{id}` und
Regex mit einer Capture-Group auf die `external_id`. Für bekannte RIS greifen Presets automatisch
(`insight_core/services/person_photos.py`, z. B. SessionNet Stadt Münster:
`https://www.stadt-muenster.de/sessionnet/sessionnetbi/im/pe{id}.jpg` + `/people/(\d+)$`).

Manuell im Admin hochgeladene Fotos (`photo_status = manual`) werden nie überschrieben.

Einmalig alles neu laden: `python manage.py fetch_person_photos --body <kurzname> --force`

Wie die Fotos abgerufen werden (Kennung, robots.txt, Takt, Schonung abgeschalteter oder gestörter Quellen),
steht in den [Abrufregeln](ABRUFREGELN.md#personenfotos).

## 5. Suche: Komposita und Absicht der Eingabe

Ergänzungen der Volltextsuche (Issue #940), alle zur Suchzeit; Abbildung und Analyzer der Indizes bleiben
unverändert (Einstellungen und Rückfall: [DEPLOYMENT.md](../DEPLOYMENT.md), „Abfrage der Volltextsuche“).

**Komposita** (`insight_search/komposita.py`): gepflegte Liste kommunaler Komposita mit Teilen und
Gleichbedeutungen, etwa Radweg (Rad + Weg, Fahrradweg, „Rad- und Gehweg“), Bebauungsplan (B-Plan),
Haushaltssatzung, Kreisverkehr (Kreisel). `search_ranking.parse` hängt der Eingabe Lesarten mit geringerem Gewicht
an: getrennt oder mit Bindestrich Geschriebenes zusammen („Rad weg“, „Haushalts Satzung“, Fugenlaute inklusive),
Wörter, die mit dem Kompositum beginnen („Radwegenetz“), Titel mit allen Teilen und die Gleichbedeutungen. Gebeugte
Formen („Radwege“, „Spielplätze“) zählen wie die Grundform. Neue Einträge: Wort, Teile, Gleichbedeutungen; nur
Wörter, die in Ratsunterlagen wirklich in beiden Schreibweisen vorkommen.

**Absicht der Eingabe** (`insight_core/services/search_absicht.py`, nur Bürgerportal):

| Erkannt | Quelle | Wirkung | Abwählen |
|---|---|---|---|
| Gremium | Name oder Kurzname eines öffentlichen Gremiums der Kommune mit Sitzungen (ein Wort nur, wenn es nach Gremium aussieht: „Bauausschuss“, „HFWA“) | Filter auf die Beratung, die Wörter entfallen | `ohne=gremium` |
| Art | „Antrag“, „Anfrage“, „Niederschrift“, „Mitteilung“ … (nicht „Vorlage“, „Bericht“) | Filter „Art“, das Wort entfällt | `ohne=art` |
| Jahr | 1990 bis heute | Treffer aus dem Jahr stehen weiter oben | `ohne=jahr` |
| Stadtteil | Ortsteile des Kommunenverzeichnisses, Bezirke der Bezirksvertretungen und Ortsbeiräte | Treffer mit dem Namen im Titel oder aus dem Bezirksgremium stehen weiter oben | `ohne=stadtteil` (auch `ort=aus`) |

Über der Liste steht „Aus Ihrer Eingabe erkannt: …“ mit einem Link je Angabe; die Abwahl geht mit dem Formular mit.
Filter wirken nur, wenn danach noch ein Suchwort bleibt und unter den Treffern ein Vorgang dieses Gremiums bzw. dieser
Art ist. Ohne Treffer führt „Ohne Filter“ auch ohne die erkannten Filter weiter. Gewichtung ändert nie die
Treffermenge oder die Zahlen. Selbst gewählte Filter haben Vorrang; wer die Art selbst wählt, dem nimmt der Filter
das Wort ab („Anträge“ bei „Antrag“). Das Kästchen der Art in der Filterspalte bleibt bei einer Erkennung leer, sonst
ginge es mit dem Formular mit. Keine Erkennung bei Vorlagennummern, in der Suche über alle Kommunen, für die Art auf
Reitern ohne Vorgänge, für das Gremium bei Personen und Gremien, für Jahr und Stadtteil bei „Neueste“. Der Feed der
Suche wendet Gremium und Art wie die Seite an.

**Stadtteile über Flächen** (Abbildung 3, „Ortsband über Flächen“): Das Feld `orte` der Vorgänge nennt außer den
Stadtteilen aus Titel und Bezirksgremium auch die, in deren Fläche ein Ort des Vorgangs liegt
(`services/stadtteile.py`, Flächen aus `import_stadtteile`, [INSIGHT_GEO.md](INSIGHT_GEO.md)). Heißt eine Fläche wie
ein Ortsteil des Kommunenverzeichnisses, steht dessen Schreibweise im Feld. Mit `INSIGHT_SEARCH_ORTSBAND_FLAECHEN`
(Standard aus) und der Abbildung 3 zeigt die Suche ohne eindeutige Straße ein Ortsband für einen Stadtteil aus der
Eingabe: die neuesten Vorgänge mit ihm im Feld `orte`, je Zeile der Grund (nennt den Stadtteil, Ort im Stadtteil, im
Bezirk beraten), auf der Karte die Fläche mit den Orten. „Stadtteil … zuerst“ zieht dann auch Vorgänge mit einem Ort
in der Fläche nach vorn. Die Straße hat Vorrang; ohne Schalter oder mit der Abbildung 2 bleibt alles wie bisher.

**Messen:** Bewertungssatz `insight_search/bewertung/anfragen.json` (je Kommune fünf Anfragen zu Komposita), lokal
mit `manage.py suchqualitaet messen`, ohne Betrieb mit dem Workflow „Suchqualität messen“ (dev gegen Zweig auf
einer öffentlichen Stichprobe, `scripts/suchqualitaet_messung/`).

## 6. „Was wurde daraus?“: Stand der Anträge

Issue #2024 · Code: `insight_core/services/bearbeitungsstand*.py`, `vorgang_weg.py`

Verweist der Rat einen Antrag, endet der Beratungsverlauf oft dort. Wie es weitergeht, steht in einem eigenen Bericht
der Verwaltung. Die Stadt Münster legt ihn halbjährlich vor („Bearbeitungsstand der Ratsanträge“). mandari hängt jeden
Eintrag daraus an seinen Antrag.

Auf der Vorgangsseite steht:

- **im Kopf** der Stand nach dem letzten Bericht. Ist der Antrag verwiesen, steht dabei, dass noch nichts entschieden
  ist. Nach einer neueren Beratung gilt wieder deren Ergebnis.
- **in der Zeitleiste** je Bericht ein Eintrag mit Verweis auf Datei und Seite, beim letzten mit dem Wortlaut der
  Verwaltung.
- **„Als Nächstes“** der von der Verwaltung genannte Zeitpunkt, solange die Sache offen und keine Beratung angesetzt
  ist. Ist er verstrichen, heißt es „Angekündigt war“. Nennt die Verwaltung keinen, steht das da. mandari schätzt nie.
  Diesen Eintrag gibt es in allen Kommunen, auch ohne Bericht.

Der Feed „Neues zu diesem Vorgang“ enthält je Bericht einen Eintrag.

**Leseregel** (`bearbeitungsstand_lesen.py`): feste Regeln für den Aufbau des Berichts, kein Sprachmodell. Ein Eintrag
zählt nur, wenn die Antragsnummer in derselben Kommune genau einmal vorkommt und der Titel passt. Widersprüche im
Bericht und nicht sicher lesbare Angaben bleiben weg. Eine Vorlage mit anderem Aufbau ergibt keine Einträge; eine
weitere Kommune braucht eine eigene Regel.

**Daten:** Tabelle `insight_bearbeitungsstand`, eine Zeile je Antrag und Bericht. Sie entsteht jederzeit neu aus dem Text
der Berichte. Ist der Bericht oder seine Datei gelöscht oder zurückgenommen, zeigt mandari auch die Einträge nicht mehr.
Neue Berichte liest das Abonnement `insight.bearbeitungsstand`, vorhandene `manage.py bearbeitungsstand_einlesen`
([DEPLOYMENT.md](../DEPLOYMENT.md)).

## 7. E-Mail bei Neuem zu einem Vorgang

Issue #2025 · Code: `insight_core/services/vorgang_abo.py`, `views/vorgang_abo.py`

Auf der Vorgangsseite trägt man seine E-Mail-Adresse ein, bestätigt sie über einen Link aus dem Postfach und bekommt eine
Mail, wenn eine Beratung angesetzt ist, ein Ergebnis vorliegt, ein Dokument dazukommt oder die Verwaltung über den Antrag
berichtet. Ein Konto braucht es nicht. Was als neu gilt, sagen dieselben Ereignisse wie im Feed „Neues zu diesem Vorgang“.

**Einschalten:** `INSIGHT_VORGANG_MAILS_ENABLED=true` in der `.env` (Standard aus). Vorher:

1. Mailversand einrichten; Absender ist `INSIGHT_DIGEST_FROM_EMAIL`, sonst der Absender der Plattform.
2. Datenschutzerklärung ergänzen ([DATENSCHUTZ.md](DATENSCHUTZ.md), Abschnitt 3.9).

Ohne den Schalter gibt es weder Formular noch Mails. Abmelden geht immer.

**Versand:** täglich um 07:15 Uhr im Worker (`vorgang_abos_versenden`). Je Adresse geht höchstens eine Mail am Tag raus,
auch bei mehreren Vorgängen. Was bei der Bestätigung schon bekannt war, meldet mandari nicht, ebenso Ereignisse, die mehr
als 180 Tage zurückliegen (nachgeholter Bestand). Scheitert eine Mail, kommt der Inhalt mit dem nächsten Lauf.
Zurückgenommene Vorgänge und Kommunen, die pausiert, zurückgenommen oder im Archiv sind, bleiben still.

**Abmelden:** über den Link in jeder Mail, für einen Vorgang oder für alle; der Abmeldeknopf vieler Mailprogramme
(RFC 8058) beendet alle, auch wenn der Vorgang der Mail schon einzeln abbestellt ist. Die Zeile wird dabei gelöscht;
was für sie noch im Postausgang liegt, verschickt mandari nicht mehr. Der Aufruf eines Links allein ändert nichts, erst
der Klick auf der Seite dahinter, damit Mail-Scanner niemanden an- oder abmelden.

**Schutz vor Missbrauch:** Drosselung je IP-Adresse und je Empfängeradresse wie bei den übrigen Formularen
(`insight_core/throttle.py`). Die Antwort ist dieselbe, ob eine Adresse schon eingetragen ist oder nicht.

## 8. Seiten je Stadtteil

Issue #2030 · Code: `insight_core/services/stadtteilseiten.py`, `vorgangsauswahl.py` (gemeinsam mit den Themen),
`views/districts.py`

`/insight/k/<slug>/stadtteile/` nennt die Stadtteile einer Kommune nach Stadtbezirk, `/insight/k/<slug>/stadtteile/<name>/`
zeigt einen davon: angesetzte Beratungen, die Vorgänge der letzten 24 Monate mit ihrem Ergebnis, eine Karte mit den Orten
und die nächsten Sitzungen der Bezirksvertretung oder des Ortsbeirats. Unter `…/feed.atom` gibt es den Feed dazu. Dorthin
führen die Startseite der Kommune, das Ortsband der Suche, die Nachbarschaft und die Angaben am Vorgang.

**Voraussetzung:** geladene Stadtteilflächen ([INSIGHT_GEO.md](INSIGHT_GEO.md), `import_stadtteile`). Seiten gibt es erst ab
60 zugeordneten Vorgängen in mindestens drei Stadtteilen, sonst antworten sie mit 404 und nichts verlinkt dorthin. Einen
Schalter gibt es nicht.

**Zuordnung** (`zuordnen`), der erste Treffer gilt:

1. Der Titel nennt den Stadtteil. „Porz-Eil“ meint Eil, „Bezirksvertretung Porz“ keinen Stadtteil. Sehr kurze Namen
   („Weiß“, „Poll“) zählen nur nach „Köln-“, „in“ und Ähnlichem, Namen wie „Mitte“ oder „Nord“ nie.
2. Ein verlässlicher Ort liegt darin: Straße im Titel, Angabe der Kommune, amtlicher Umring, von Hand oder von der
   KI-Prüfung bestätigt. Vorlagen mit 20 oder mehr Orten zählen nicht.
3. Ein Ort, der nur im Dokument steht, wenn auch das Bezirksgremium des Stadtteils beraten hat. Bei drei oder mehr Bezirken
   gilt der Vorgang als stadtweit. Gibt es keine Bezirksgremien, müssen alle Orte in einem Stadtteil liegen.
4. Ein Name im Titel, der auch der des Stadtbezirks ist („Radwege in Porz“).

**Zeitplan:** `stadtteile_zuordnen` rechnet stündlich je Kommune und merkt sich nur Kennungen. Titel, Ergebnisse und Orte
liest jeder Aufruf frisch über die öffentlichen Selektoren; was eine Kommune zurücknimmt, verschwindet sofort. Nach dem
ersten Laden der Flächen erscheinen die Verweise auf den anderen Seiten mit dem nächsten Lauf.

**Suchmaschinen:** In der Sitemap stehen Stadtteile ab drei Vorgängen, alle anderen Seiten und die Folgeseiten tragen
`noindex`.

## 9. Seiten je Thema

Issue #2032 · Code: `insight_core/services/themen.py` (Regeln), `themenseiten.py`, `vorgangsauswahl.py`, `views/topics.py`

`/insight/k/<slug>/themen/` nennt die Themen einer Kommune, `/insight/k/<slug>/themen/<thema>/` zeigt eines davon:
angesetzte Beratungen und die Vorgänge der letzten 24 Monate mit ihrem Ergebnis. Unter `…/feed.atom` gibt es den Feed
dazu. Dorthin führen die Startseite der Kommune und die Angaben am Vorgang.

**Zuordnung:** feste Regeln am Titel, kein Sprachmodell. `finde(titel)` nennt höchstens drei der 16 Themen, die mit den
meisten Nennungen zuerst, und die Wörter, die dafür sprechen. Diese stehen als Begründung am Vorgang („Im Titel: Radweg“).
Nicht zählen:

- Straßennamen („Schulstraße“, „Kanalstraße 12“)
- Namen von Ausschüssen, Ämtern und Fraktionen („Schulausschuss“, „Amt für Umwelt“, „Tierschutzpartei“). Fachämter und
  Beiräte zählen („KI im Jugendamt“, „Einrichtung eines Inklusionsbeirates“), dort geht es meist um die Sache selbst
- Formalien („Umbesetzung im Schulausschuss“, Niederschriften, Tagesordnungen)

Ein Vorgang ohne passendes Wort hat kein Thema; an 34.000 Titeln aus 16 Kommunen gemessen betrifft das rund vier von zehn,
darunter Formalien, reine Ortsangaben und Titel ohne Sachwort. Er bleibt über Suche und Vorgangsliste erreichbar.

**Regeln ändern:** Wortanfänge in `THEMEN` ergänzen (Schreibweise im Kopf von `themen.py`), den Titel als Fall in
`test_themen_im_titel` aufnehmen und die Regel an echten Titeln mehrerer Kommunen prüfen. Kurze Wortanfänge treffen
schnell Fremdes: „ring“ steckt in „Monitoring“, „nachhaltig“ sagt nichts über das Klima.

**Seiten:** Eine Kommune hat Themenseiten samt Übersicht, sobald mindestens drei Themen je fünf Vorgänge haben; mit
weniger Themen gibt es auch keine einzelnen Seiten. Alles andere antwortet mit 404, und nichts verlinkt dorthin. Einen
Schalter gibt es nicht.

**Zeitplan und Suchmaschinen:** wie bei den Stadtteilen. `themen_zuordnen` rechnet stündlich und merkt sich nur Kennungen,
die Seiten lesen frisch über die öffentlichen Selektoren. In der Sitemap stehen die Themen mit eigener Seite, Folgeseiten
tragen `noindex`.

## 10. Mitreden

Issue #2034 · Code: `insight_core/services/mitreden.py`, `views/participation.py`

`/insight/k/<slug>/mitreden/` nennt zwei Wege: die nächsten Sitzungen mit Einwohnerfragestunde und das Recht auf
Anregungen und Beschwerden. Dorthin führen der Seitenfuß der Kommune, eine Sitzung mit Einwohnerfragestunde, der Verlauf
eines Vorgangs, der in einer solchen Sitzung beraten wird, und die Seite eines Stadtteils. Die Texte nennen Wege und
fordern zu nichts auf.

**Einwohnerfragestunde:** Es gibt keine gepflegte Angabe, mandari liest sie aus den Tagesordnungen. `ist_fragestunde`
erkennt den Punkt am Titel; einzelne Einwohnerfragen („Einwohnerfrage: Radweg am Fluss“) und Fragestunden der
Ratsmitglieder zählen nicht.

- Steht die Tagesordnung fest, gilt nur sie: „Einwohnerfragestunde: TOP 2“ oder nichts.
- Vorher heißt es „in der Regel“, wenn das Gremium den Punkt in den letzten 24 Monaten in mindestens drei von vier
  Sitzungen hatte (ab drei Sitzungen mit Tagesordnung, die letzte höchstens ein Jahr her).
- Auch eine Tagesordnung nur aus nichtöffentlichen Punkten liegt vor; dann gilt „in der Regel“ nicht mehr.

Rückblickend an Dortmund, Neuss und dem Rhein-Kreis Neuss geprüft: Von 151 Ankündigungen waren 2 falsch, verpasst wurde
keine. Nur die letzten vier Sitzungen zu zählen, ist nicht genauer.

`fragestunden_zaehlen` rechnet das alle sechs Stunden je Kommune und merkt sich auch, bis wann eine Einwohnerfragestunde
angesetzt ist. Andere Seiten lesen nur diesen Stand und zeigen vor dem ersten Lauf keinen Hinweis. Wer fragen darf und
ob die Frage vorher eingereicht werden muss, regelt die Geschäftsordnung; das steht so auf der Seite.

**Anregungen und Beschwerden:** `anregungsweg` wählt den Text nach dem Gemeindeschlüssel, nur für Länder, deren Gesetz im
Wortlaut geprüft ist: Nordrhein-Westfalen (§ 24 GO, § 21 KrO) und Niedersachsen (§ 34 NKomVG), Stand Dezember 2026.
Für andere Länder fehlt der Abschnitt. **Ein Land ergänzen:** das Gesetz an der amtlichen Fundstelle lesen, Kreis und
Gemeinde unterscheiden, die Fundstelle verlinken und den Fall in `test_anregungsweg_nach_landesrecht` aufnehmen.

Ohne beide Angaben gibt es die Seite nicht (404), und nichts verlinkt dorthin.

## 11. Anfragen in Zahlen

Issue #1769 · Code: `insight_core/services/anfragenzahlen.py`, `views/inquiries.py`

`/insight/k/<slug>/anfragen/` zeigt je Jahr, wie viele Anfragen die Politik stellt, wie viele beantwortet sind, wie lange
das dauert und was heute offen ist, dazu die Zahlen je Gremium. Drei Jahre stehen zur Wahl. Dorthin führen die Liste der
Vorgänge und der Verlauf jeder Anfrage. Personen und Fraktionen wertet die Seite nicht aus.

Es gibt zwei Quellen, die sich nie mischen (`portal.antragszahlen_quelle`):

| Quelle | Wann | Inhalt |
|---|---|---|
| Ratsinformationssystem | die Kommune veröffentlicht nicht über mandari Session | Anfragen, abgeleitet aus den OParl-Daten |
| Verwaltung | sie veröffentlicht über mandari Session **und** hat den Schalter gesetzt | Anträge und Anfragen aus dem [Geschäftsgang](session/geschaeftsgang.md#kennzahlen) |

Nutzt die Verwaltung mandari Session ohne den Schalter, gibt es keine Seite, auch keine abgeleitete. Der Schalter wirkt
sofort; Verweise auf anderen Seiten folgen nach höchstens fünf Minuten.

**Ableitung:** Was eine Anfrage ist, was als Antwort gilt und wann sie aussteht, entscheidet dieselbe Regel wie auf der
Seite des Vorgangs (`vorgang_weg`). Zurückgezogene und erledigte Anfragen zählen nicht mit. Das Gremium ist das der ersten
Beratung.

- Eine Kommune braucht mindestens fünf Anfragen im Jahr. Anteil und Dauer stehen ab fünf Anfragen da, kleinere Gremien
  zusammen in einer Zeile.
- Hat von den Anfragen, die älter als 90 Tage sind, weniger als ein Viertel eine erkennbare Antwort, nennt die Seite nur
  die Eingänge und sagt, warum. Sonst sähe es so aus, als antwortete die Verwaltung nicht.
- „Übliche Dauer“ ist der Median. Er zählt nach dem Jahr der Antwort, sonst stünden im laufenden Jahr nur die schnellen da.
- Nach einem Jahr ohne Antwort heißt es „keine Antwort bekannt“ statt „offen“.

`anfragen_zaehlen` rechnet alle sechs Stunden für jede gelistete Kommune. Vor dem ersten Lauf rechnet die Seite selbst;
Verweise erscheinen erst danach.
