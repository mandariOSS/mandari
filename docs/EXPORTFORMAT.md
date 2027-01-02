# Format des Gesamtexports

Jede Organisation in Work und jeder Mandant in Session kann den ganzen Datenbestand mitnehmen: als ein Paket, ohne
mandari lesbar, kostenlos (Issue #1795, AVV § 7, Art. 25 Data Act). Diese Seite beschreibt das Paket für alle, die es
auswerten oder in ein anderes System übernehmen. Wie man einen Export anstößt, steht unter
[Einen Export anstoßen](#einen-export-anstoßen).

## Aufbau

Das Paket ist ein ZIP-Archiv (ab 4 GB im Format ZIP64) mit einem Ordner nach BagIt ([RFC 8493](https://www.rfc-editor.org/rfc/rfc8493)):

```text
mandari-export-stadt-musterstadt-2026-12-30/
├── LIESMICH.html               Übersicht zum Öffnen im Browser: Inhalt, Zahlen, Auslassungen mit Grund
├── mandari-export.json         dieselbe Übersicht für Programme
├── schema/<bereich>/<Art>.schema.json
├── data/
│   ├── <bereich>/<Art>.json    Datensätze: „organisation“, „work“ oder „session“
│   ├── <bereich>/dateien/<Art>/…   hochgeladene Dateien im Original
│   ├── konten.json             Namen und E-Mail-Adressen der Konten, auf die Datensätze verweisen
│   ├── tabellen/*.csv          die wichtigsten Listen für die Tabellenkalkulation
│   ├── niederschriften/*.pdf   PDF/A-2b
│   ├── dokumente/*.html        nur Work: Anträge, Anfragen und andere Dokumente
│   ├── beschluesse/*.pdf       nur Session: Beschlüsse je Sitzung, PDF/A-2b
│   └── ratsdaten/ratsdaten.ndjson   nur Session: OParl 1.1 mit kommParl
├── bagit.txt, bag-info.txt
└── manifest-sha256.txt, tagmanifest-sha256.txt
```

Alle Texte sind UTF-8, Zeitpunkte ISO 8601. Dateinamen lassen sich unter Windows, macOS und Linux entpacken; gleiche
Namen bekommen eine Nummer.

**Prüfen:** Jedes Programm für BagIt vergleicht Vollständigkeit und Prüfsummen, etwa
[bagit-python](https://github.com/LibraryOfCongress/bagit-python): `bagit.py --validate <Ordner>`.

## Datensätze

Zu jeder Art von Datensatz gibt es eine JSON-Datei und daneben ihr JSON Schema (Fassung 2020-12). Die Datei ist eine Liste
mit einem Datensatz je Zeile, sie lässt sich also am Stück und zeilenweise lesen.

```json
{"type":"mandari:session.SessionAgendaItem","id":"a869f597-…","meeting":"c79cfe01-…","number":"2",
 "name":"Grundstück","is_public":false,"paper":"d7a3bfca-…","resolution_text_nonpublic":"Das Grundstück wird verkauft."}
```

- `type` ist `mandari:<bereich>.<Art>`; die übrigen Schlüssel sind die Felder des Datenmodells. `title` und `description`
  im Schema nennen ihre deutsche Bezeichnung.
- **Alles steht im Klartext**, auch was mandari verschlüsselt speichert. Der Zusatz `_encrypted` entfällt im Namen. Wo es
  ein gleichnamiges öffentliches Feld gibt, heißt das nichtöffentliche `…_nonpublic`.
- **Verweise** sind die `id` des Ziels. Zeigt ein Verweis auf Ratsdaten aus einem Ratsinformationssystem, steht dessen
  dauerhafte Adresse daneben: `{"id": "…", "external_id": "https://ris.example/oparl/paper/1"}`. Verweise in Verzeichnisse
  von mandari (Rechte, Parteien, Landesprofile) tragen den Namen: `{"id": 3, "name": "…"}`.
- **Konten:** Ein Verweis auf eine Person mit Konto ist deren `id`; Name und E-Mail-Adresse stehen in `data/konten.json`.
- **Dateien:** Ein Dateifeld enthält den Pfad im Paket (`data/session/dateien/SessionFile/Lageplan.pdf`). Derselbe Inhalt
  liegt nur einmal im Paket, auch wenn mehrere Datensätze auf ihn zeigen.
- **Persönliches:** Private Notizen, private Dokumente, Aufgaben und Termine gehören der Person, die sie angelegt hat. Der
  Datensatz nennt nur Kennung, Inhaber und Zeitpunkte und trägt `"withheld": "personal"`. Jede Person bekommt ihren Teil
  in Work unter „Daten & Datenschutz“.
- Dezimalzahlen und Kennungen sind Zeichenketten, Binärwerte Base64.

## Übersicht `mandari-export.json`

| Schlüssel | Inhalt |
|---|---|
| `format`, `version` | `mandari-export` und die Fassung dieses Formats |
| `created_at`, `created_with` | Stand der Daten und Version von mandari |
| `tenant` | Art, Kennung und Name der Organisation oder des Mandanten |
| `models` | je Art: `file`, `schema`, Zahl der Datensätze (`records`), davon persönlich (`withheld`), Zahl der Dateien (`files`) |
| `additions` | die zusätzlichen Ordner (Tabellen, Niederschriften, Ratsdaten) |
| `omitted_models`, `omitted_fields` | was fehlt, jeweils mit Grund |
| `errors` | was nicht lesbar war: `object`, `id`, `reason` |

Es fehlen nur Zugangsdaten, Token und Schlüssel (sie gelten allein in dieser Installation), aus anderen Daten Berechnetes
wie der Suchindex, laufende Zustellungen und frühere Exporte. Ohne das Recht, das Prüfprotokoll zu exportieren, fehlt in
Session auch dieses. Ende-zu-Ende verschlüsselte Kommentare kann mandari nicht lesen; sie stehen verschlüsselt im Paket.

Ein unlesbarer Wert oder eine fehlende Datei hält den Export nicht auf, sondern steht unter `errors`. Eine leere Liste
heißt: Der Export ist vollständig.

Alle Datensätze stammen aus einem Augenblick (eine Transaktion). Dateien, Tabellen, PDF und Ratsdaten entstehen danach und
können bei laufender Arbeit schon eine neuere Fassung zeigen.

## Tabellen

CSV mit Semikolon, UTF-8 mit Byte Order Mark und CRLF, damit Excel sie ohne Import öffnet. Die erste Spalte ist die
Kennung aus der JSON-Datei. Beginnt ein Text mit `=`, `+`, `-` oder `@`, steht ein Apostroph davor: Tabellenprogramme
führten ihn sonst als Formel aus.

## Ratsdaten (Session)

`data/ratsdaten/ratsdaten.ndjson` enthält den Bestand des Mandanten nach OParl 1.1 mit der Erweiterung
[kommParl](https://kommparl.de), im Aufbau des Profils Snapshot: ein Objekt je Zeile, zuerst die Beschreibung des Bestands.
Nichtöffentliche Objekte und Angaben tragen `kommparl:nonPublic`. Entwürfe stehen nur bei den Datensätzen. Die Dateien zu
den `File`-Objekten liegen unter `data/session/dateien/`; den Pfad nennt der Datensatz mit derselben Kennung in
`data/session/SessionFile.json`.

## Versionen

Die Fassung steht als `version` in der Übersicht, zurzeit `1.0`. Neue Arten, Felder und Ordner erhöhen die zweite Stelle;
Programme übergehen, was sie nicht kennen. Entfällt etwas oder ändert es seine Bedeutung, erhöht sich die erste Stelle.
Das Datenmodell wächst mit mandari: Maßgeblich ist immer das Schema im Paket.

## Einen Export anstoßen

| Weg | Wer |
|---|---|
| Work: Organisation → Gesamtexport | Administration mit Verpflichtungserklärung |
| Session: Einstellungen → Gesamtexport | Administration |
| Schnittstelle: `work.full_export.create`, `session.full_export.create` | dieselben Personen über eine Anwendung |
| Kundenkonto des Betreibers | [Provisioning v2](SCHNITTSTELLE.md#provisioning-v2-gesamtexport), ab Werk aus |

Der Export läuft im Hintergrund, einer zur Zeit je Organisation. Das fertige Paket liegt verschlüsselt auf dem Server und
wird nach sieben Tagen gelöscht. Anstoßen und Herunterladen verlangen eine frische Bestätigung
([ACCOUNT_SECURITY.md](ACCOUNT_SECURITY.md)), stehen im Prüfprotokoll und lösen einen Hinweis an die übrige Administration
aus.

**Zusätzlich verschlüsselt:** Wer beim Anstoßen einen öffentlichen OpenPGP-Schlüssel hinterlegt, bekommt das Archiv damit
verschlüsselt (`….zip.gpg`). Öffnen: `gpg --decrypt --output export.zip mandari-export-….zip.gpg`. Ohne den
privaten Schlüssel kommt niemand mehr an den Inhalt, auch der Betreiber nicht.

## Implementierung

Code in `mandari/hub/export/`; `regeln.py` nennt jede Auslassung mit Grund. Jedes neue Modell eines Mandanten kommt von
selbst in den Export. `tests/test_vollstaendigkeit.py` schlägt fehl, wenn es keinen Weg zum Mandanten hat oder ein Feld
nach einem Geheimnis klingt. Tabellen, PDF und Ratsdaten tragen die Fachmodule bei (`apps/<modul>/gesamtexport.py`,
`@beitrag`). OpenPGP übernimmt GnuPG (`gpg`, im Image enthalten); fehlt es, bietet mandari den Schlüssel nicht an.
