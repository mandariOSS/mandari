# Vektorsuche: pgvector in PostgreSQL, bge-m3, Rangfusion mit den Wörtern

- Status: angenommen
- Datum: 2026-12-03
- Issue: #1694 (mit #940, nach #527); Bezug #1114 (Sortierung der C-Bibliothek), #1689 (KI-Anbieter Hetzner),
  #1698 (Suche über die eigenen Inhalte in Work, nutzt die Bausteine dieser Entscheidung)
- Hängt ab von: [A1 Schichtenmodell](20260929-schichtenmodell.md),
  [A2 Ereignistechnik](20260929-ereignistechnik-postgres.md), [A7 Kanonisches Modell](20260929-kanonisches-modell.md)

## Kontext

Die Suche findet heute nur Wörter: Elasticsearch 8.19 mit deutscher Analyse, Synonymen und der Abfrage v2, die alle
Wörter verlangt. Wer „Radwege an Schulen“ sucht, findet „Sichere Schulwege für den Fahrradverkehr“ nicht. Sven
(30.11. und 02.12.2026): „Wir brauchen eine verbesserte Suche, insbesondere hinsichtlich Vektor-Suche!“, „Auch
thematisch ähnliche Wörter usw.!! Und auch der OCR-Text muss betrachtet werden!“

Anforderungen:

- Der Text der Texterkennung jeder Datei geht vollständig ein, nicht nur Titel und Vorschau.
- Sichtbarkeit (öffentlich, nur eine Organisation) und Kommune filtern in derselben Abfrage wie die Ähnlichkeit,
  damit nichts Unerlaubtes in eine Trefferliste oder eine KI-Antwort gerät.
- Nichtöffentliches verlässt den Betrieb nicht; eine Suchanfrage ruft keinen externen Dienst (AGENTS.md: keine
  synchronen externen Aufrufe in der Anfrage).
- Produktion ist eine VM mit 6 Kernen (Ryzen 5 3600, Zen 2), 15 GB Arbeitsspeicher und knappem Plattenplatz.
- Die Spur „Suche in Work“ (#1698) nutzt dieselben Bausteine für eigene Inhalte.

## Optionen

**Speicher:**

1. **pgvector in der vorhandenen PostgreSQL** (eigenes Image auf `postgres:16-alpine`, `deploy/postgres`). Ein Image
   auf Debian (etwa `pgvector/pgvector:pg16`) scheidet aus: glibc statt musl ändert die Sortierung, Textindizes wären
   ungültig (#1114).
2. **`dense_vector`/kNN im vorhandenen Elasticsearch 8.19** (`int8_hnsw`, `bbq_hnsw`).
3. Ein eigener Vektordienst (Qdrant, Weaviate …): nicht weiter verfolgt, ein Dienst mehr ohne Vorteil, den 1 oder 2
   nicht auch hätte.

**Einbettungsmodell** (alle mit freier Lizenz, auf dem Prozessor lauffähig): `BAAI/bge-m3` (MIT, 568 Mio.
Parameter, 1024 Dimensionen, 8.192 Token; bietet auch der KI-Anbieter Hetzner an), `Qwen/Qwen3-Embedding-0.6B`
(Apache-2.0, 1024 Dimensionen, kürzbar), `ibm-granite/granite-embedding-278m-multilingual` (Apache-2.0, 768),
`intfloat/multilingual-e5-small` (MIT, 384).

## Messung

Workflow `.github/workflows/vektor-messung.yml` (Skripte `scripts/vektorsuche_messung/`), Läufer mit 4 vCPU
(Xeon 6975P) und 16 GB, Läufe 46964403671 und 46968964033 (02.12.2026). Beide Läufe sind wiederholbar.

### Speicher: pgvector 0.8.7 gegen Elasticsearch 8.19.26

200.000 Vektoren mit 1024 Dimensionen (künstlich: Häufungen um 2.000 Themen, Kosinus des nächsten Nachbarn 0,74,
zufälliger Paare 0,35), 200 Anfragen, Recall@10 gegen die exakte Suche, Antwortzeit warm. Kommune = Filter auf 10 %
bzw. 1 % der Vektoren.

| Variante | Platz (200.000) | Bau | p50 alle | Recall alle | p50 10 % | Recall 10 % | p50 1 % | Recall 1 % |
|---|---|---|---|---|---|---|---|---|
| pg `halfvec` + HNSW (ef 100) | 568 MB + 521 MB Index | 45 s | 2,3 ms | 0,78 | 2,7 ms | 0,77 | 30 ms | 1,00 |
| pg Bits (HNSW, 400 Kandidaten) + Nachsortierung | 568 MB + 83 MB Index | 21 s | 11 ms | 0,96 | 28 ms | 0,94 | 8 ms | 0,90 |
| ES `int8_hnsw` (200 Kandidaten) | 3.612 MB | 122 s + 56 s | 4,1 ms | 0,90 | 10 ms | 0,99 | 3,6 ms | 0,96 |
| ES `bbq_hnsw` (100 Kandidaten) | 3.208 MB | 123 s + 79 s | 4,1 ms | 0,98 | 8,9 ms | 1,00 | 3,4 ms | 0,99 |

Auf der Platte belegt Elasticsearch die Vektoren als `float32` und zusätzlich als `_recovery_source` (bis zum
Ablauf der Aufbewahrung); dauerhaft rund 5,5 KB je Vektor gegen rund 3,3 KB bei pgvector (`halfvec` 2 KB plus
Verwaltung, Bits 128 Byte, Index 0,4 KB). Die künstlichen Vektoren sind für die Vorzeichen-Bits ungünstiger als
echte: An echten Einbettungen (unten) erreicht die Bit-Suche mit 400 Kandidaten Recall@10 0,99.

### Qualität: Münster, 523 Vorgänge mit Text der Texterkennung

Öffentlicher Datensatz über die OParl-Schnittstelle von mandari (4,17 Mio. Zeichen, 4.869 Einheiten: Titel je
Vorgang und Abschnitte der Dateien mit Kopfzeile). Zwei Sätze von Anfragen:

- **bedeutung:** die 61 Pflichtfälle aus `mandari/insight_search/bewertung/semantisch.json` (50 umschriebene Titel
  wie „Radwege an Schulen“, 11 Stellen im Text der Texterkennung wie „Verbot von Schottergärten“).
- **wörtlich:** 25 Aktenzeichen und 25 genaue Titel aus dem Datensatz (hier darf nichts schlechter werden).

Wörter wie im Betrieb: Abbildung `papers`, Abfrage v2 mit Mindestrelevanz und unscharfem Rückfall. Treffer@10 = ein
erwarteter Vorgang unter den ersten zehn.

| Verfahren | bedeutung Treffer@10 | bedeutung MRR | wörtlich Treffer@10 | wörtlich MRR | Einheiten/s (4 vCPU) | Bits 400: Recall |
|---|---|---|---|---|---|---|
| Wörter (v2, heute) | 0,03 | 0,03 | 0,98 | 0,97 | – | – |
| **bge-m3**, Bedeutung | **0,87** | **0,69** | 0,92 | 0,71 | 0,95 | 0,997 |
| **bge-m3, hybrid** | **0,87** | **0,69** | **0,98** | **0,97** | | |
| Qwen3-Embedding-0.6B, Bedeutung | 0,85 | 0,65 | 0,78 | 0,63 | 1,1 | 1,00 |
| Qwen3-Embedding-0.6B, hybrid | 0,85 | 0,64 | 0,98 | 0,96 | | |
| granite-278m, Bedeutung | 0,85 | 0,66 | 0,96 | 0,89 | 15,3 | 0,99 |
| granite-278m, hybrid | 0,85 | 0,65 | 0,98 | 0,96 | | |
| e5-small, Bedeutung (erster Lauf) | 0,84 | 0,57 | – | – | 8,0 | 0,38 |

Weitere Werte: bge-m3 braucht 271 Token je Abschnitt (Qwen3 384), 57 ms je Anfrage und 3,8 GB Speicher mit PyTorch
auf dem Prozessor. Die Ähnlichkeit (Kosinus) des erwarteten Vorgangs liegt bei bge-m3 im Median bei 0,56, im
unteren Zehntel bei 0,48; eine Mindestähnlichkeit von 0,45 kostete einen Pflichtfall, 0,5 schon vier.

Die Wortsuche v2 findet die Pflichtfälle praktisch nie (sie verlangt alle Wörter). Die Rangfusion behält beides:
bei den Pflichtfällen so gut wie die Bedeutung allein, beim wörtlichen Satz so gut wie die Wörter. Eine einfache
Fusion mit einer Wortsuche, die jedes Wort einzeln zählt (BM25 mit ODER), verwässerte im ersten Lauf die Bedeutung
(0,68 statt 0,84): Sie gehört deshalb zur genauen Abfrage v2, nicht zu einer zweiten, lockeren Wortsuche. Das Gewicht
der Bedeutung (0,5 bis 1,0) änderte nichts Messbares; die Mindestähnlichkeit hängt am Modell (siehe bge-m3
oben). Die Vorzeichen-Bits taugen nur für Modelle
mit ausgeglichenen Vorzeichen: e5 nicht (Recall 0,38).

## Entscheidung

### 1. pgvector in der PostgreSQL von mandari

Tabelle `suche_abschnitt` (Modell `insight_search.Abschnitt`): je Abschnitt Art und Kennung des Objekts, Nummer, Lage
im Quelltext (`anfang`, `ende`), Vorgang, Sitzung, Kommune, Sichtbarkeit, Organisation, Datum, Prüfsumme, Modell.
Daneben `vektor halfvec(1024)` und die gespeicherte Spalte `bits bit(1024)` (`binary_quantize(vektor)`) mit einem
HNSW-Index (`bit_hamming_ops`). Gesucht wird über die Bits, nachsortiert über den vollen Vektor (400 Kandidaten,
`hnsw.iterative_scan = relaxed_order`), Sichtbarkeit, Kommune, Art und Zeitraum in derselben Abfrage.

Gegen Elasticsearch sprechen der doppelte Platz, die Abfrage über zwei Systeme für die Sichtbarkeit nichtöffentlicher
Inhalte (#1698) und dass Vektoren aus der Texterkennung ohne Kopie des Texts auskommen sollen: Ein Abschnitt merkt
sich nur seine Lage, der Text steht schon in `oparl_files`. Elasticsearch filtert enge Kommunen etwas genauer; die
Bits erreichen an echten Einbettungen dieselbe Genauigkeit, und eine kleine Kommune vergleicht PostgreSQL ohnehin
exakt (die Bits stehen im Tabellenblock, der Vektor in TOAST).

Das Image `ghcr.io/mandarioss/mandari-postgres:16-pgvector0.8.7` baut pgvector aus der geprüften Quelle auf
`postgres:16-alpine` (portabel ohne `-march=native`; Workflow `postgres-image.yml`, wöchentlich neu). Die Migration
legt Erweiterung, Spalten und Index nur an, wenn pgvector da ist; ohne bleibt die Suche bei Wörtern.

### 2. Einbettungsmodell bge-m3

bge-m3 findet die meisten Pflichtfälle (0,87) und am weitesten vorn (MRR 0,69), kennt deutsche Verwaltungssprache,
liest bis 8.192 Token und steht unter MIT-Lizenz. Den Ausschlag gibt der Betrieb: Dasselbe Modell bietet der
KI-Anbieter der Plattform an (Hetzner Inference, 0,01 € je Million Token), läuft aber auch im eigenen Betrieb
(text-embeddings-inference). Öffentliche Dokumente bettet der Anbieter in Stunden ein, Suchanfragen und alles
Nichtöffentliche der eigene Dienst, und beide Vektoren passen zueinander (`vektorindex pruefen` vergleicht sie).
Qwen3 ist bei wörtlichen Anfragen schwächer und braucht 40 % mehr Token, granite ist schneller, aber bei keinem
Anbieter zu haben. Die Vorzeichen-Bits taugen für bge-m3 (Recall 0,997).

Auf dem Prozessor schafft bge-m3 rund einen Abschnitt je Sekunde (4 vCPU): Die Erstbefüllung von einigen Millionen
Abschnitten dauerte so Monate. Sie läuft deshalb über den Anbieter (rund 270 Token je Abschnitt, bei 5 Mio.
Abschnitten etwa 1,4 Mrd. Token oder 14 € netto); der eigene Dienst bettet Anfragen ein (unter 0,1 s) und hält
mit dem täglichen Zuwachs nur Schritt, wenn er nicht auch die Dokumente übernimmt.

### 3. Abschnitte

Rund 1.200 Zeichen (höchstens 1.600), an Absätzen und Satzenden, 200 Zeichen Überlappung, Trennstriche verbunden
(`insight_search.vektor.abschnitte`, ohne Django, auch in der Messung). Jeder Abschnitt bekommt eine Kopfzeile (Art,
Aktenzeichen, Titel, Dokument). Der Text der Texterkennung geht vollständig ein (bis zur Grenze der Texterkennung,
5 Mio. Zeichen). Ein Vorgang ist ein Abschnitt, eine Sitzung einer plus ihre öffentlichen Tagesordnungspunkte in
Abschnitten mit der Kopfzeile der Sitzung (Änderungen an Punkten gleichen die Sitzung ab). Personen und Gremien
bekommen keine. **Geändert am 06.12.2026:** Jeder öffentliche Tagesordnungspunkt hat einen eigenen Abschnitt, die
Sitzung nur noch ihre Kopfzeile (Nachtrag unten).

### 4. Woher die Vektoren kommen

- **Suchanfragen** bettet nur der eigene Dienst ein (`VEKTOR_LOKAL_URL`, Compose-Profil `vektor` mit
  text-embeddings-inference und bge-m3 auf dem Prozessor). Keine Anfrage verlässt den Betrieb.
- **Öffentliche Dokumente des RIS** dürfen über den KI-Anbieter des Bürgerportals laufen (`VEKTOR_DOKUMENTE=anbieter`,
  Positivliste, Verarbeitung nur in der EU): Bei Millionen Abschnitten ist ein Anbieter mit Grafikkarten Tage bis
  Monate schneller als ein Prozessor. Ohne Anbieter bettet der eigene Dienst ein.
- **Nichtöffentliches** (#1698) bettet nur der eigene Dienst ein.

### 5. Hybride Suche per Rangfusion

Die Treffer nach Bedeutung (je Vorgang bzw. Sitzung der beste Abschnitt) gehen in die vorhandene Rangfusion der
gruppierten Suche ein wie ein weiterer Index (Reciprocal Rank Fusion, k = 60, Gewicht `SUCHE_HYBRID_GEWICHT` = 1,0
neben Vorgängen 1,0, Dateien 0,9, Sitzungen 0,6). Ein Abschnitt zählt bis zum Kosinus-Abstand 0,6 (Ähnlichkeit 0,4,
unter dem unteren Zehntel der erwarteten Treffer). Ein Vorgang, den nur die Bedeutung findet, zeigt den passenden
Abschnitt als Ausschnitt. Filter ohne Gegenstück in den Abschnitten (Gremium, Art) und „Neueste“ bleiben bei Wörtern.
Schalter `SUCHE_HYBRID`; dieselbe Funktion dient Bürgerportal, Recherche in Work und KI-Assistent.

### 6. Aktualität über die Drehscheibe

Das Abonnement `vektorindex` nutzt dieselbe Auswahl wie `suchindex` (`affected`, Suchdokument als Grundlage):
Gelöschtes, Zurückgenommenes, nicht mehr Öffentliches und Dateien mit Angaben zu Privatpersonen im Vorgang verlieren
ihre Abschnitte. Prüfsummen verhindern, dass Unverändertes neu eingebettet wird. Fehlt der Dienst oder pgvector,
wartet die Zustellung (nichts geht verloren). Die Erstbefüllung schreibt zuerst alle Abschnitte und bettet dann ein
(`manage.py vektorindex aufbauen`, `einbetten`).

### 7. Sicherung

Die Dumps lassen die Daten von `suche_abschnitt` aus (abgeleitet, bei Millionen Abschnitten viele Gigabyte); nach
einer Wiederherstellung baut `vektorindex` sie neu.

### 8. Für die Suche in Work (#1698)

Wiederverwendbar sind `abschnitte.zerlege`/`einbettungstext`, `Einbettungsdienst` (jede OpenAI-kompatible Adresse),
die Tabelle mit `sichtbarkeit = organisation` und `organisation_id`, `speicher.suche(…, organisation_id=…)` und die
Rangfusion. Vektoren verschlüsselter Inhalte sind so schutzbedürftig wie die Inhalte selbst (aus Einbettungen lässt
sich Text annähernd zurückgewinnen): nur der eigene Dienst, Löschen mit dem Inhalt bzw. dem Schlüssel, nie in
Elasticsearch.

## Folgen

- Platz rund 3,4 KB je Abschnitt, ein Abschnitt je rund 1.000 Zeichen Text; den Bestand vorher mit SQL schätzen
  (DEPLOYMENT.md, „Vektorsuche“). Der Index über die Bits (rund 0,4 KB je Abschnitt) soll in den Arbeitsspeicher.
- Ein Dienst mehr (`einbettung`, rund 3 GB Arbeitsspeicher, 2 Kerne), der für jede Suchanfrage einmal rechnet;
  Vektoren von Anfragen liegen eine Woche im Cache.
- Elasticsearch bleibt für die Wörter. Ob die Wortsuche später in PostgreSQL wandert, ist eine eigene Entscheidung.
- Offen: Abfrageerweiterung um verwandte Begriffe und Komposita im Wortteil (#940), kürzere Vektoren (Matryoshka),
  ein kleineres lokales Modell (int8).

## Nachtrag 2026-12-06: Tagesordnungspunkte als eigene Abschnitte

Bisher standen die öffentlichen Punkte einer Sitzung gebündelt in Abschnitten der Sitzung (rund 1.200 Zeichen, also
oft zehn und mehr Punkte je Abschnitt). Die Bedeutung eines einzelnen Punkts ging darin unter, und ein Treffer konnte
nicht sagen, welcher Punkt gemeint war. Jetzt:

- **Abschnitt je Punkt** (Art `top`): Kopfzeile der Sitzung (Name, Datum, Gremien), „TOP 5.1 Name“ und bis zu drei
  Vorlagen, die unter dem Punkt beraten werden (Aktenzeichen und Titel, ohne zurückgenommene und gelöschte), höchstens
  ein Abschnitt lang. `sitzung_id` ist die Sitzung, `vorgang_id` die erste Vorlage, `datum` der Beginn der Sitzung.
  Die Sitzung behält nur ihre Kopfzeile. Keine Migration (`art` hat keine feste Auswahl).
- **Nichtöffentliches nie:** Nur öffentliche, nicht gelöschte Punkte mit Namen einer nicht gelöschten Sitzung
  bekommen einen Abschnitt (`search_projection.iter_agenda_items`). Wird ein Punkt nichtöffentlich oder gelöscht,
  verschwindet sein Abschnitt: Das Abonnement `vektorindex` wertet die Ereignisse eines Punkts auch mit der
  Sichtbarkeit `nichtoeffentlich` aus (nur als Auslöser, gebaut wird aus dem Bestand).
- **Aktuell über die Drehscheibe:** Ein Punkt folgt seinen eigenen Ereignissen, denen seiner Sitzung (Name, Datum,
  Gremien), seiner Vorlagen (Aktenzeichen, Titel) und der Beratungen, die ihn mit einer Vorlage verbinden (Punkt und
  Sitzung aus der Nutzlast; so verliert auch der bisherige Punkt derselben Sitzung eine umgehängte Vorlage). Dazu die
  Punkte, deren gespeicherter Abschnitt eine der betroffenen Vorlagen nennt (die Verbindung kann im Bestand schon
  fehlen). Unveränderte Abschnitte behalten ihren Vektor (Prüfsumme). `vektorindex aufbauen --index tops` nimmt
  zusätzlich die Punkte mit, die noch Abschnitte haben, aber keinen mehr bekommen (etwa ohne Ereignis nichtöffentlich
  geworden), und entfernt diese Abschnitte.
- **Hybride Suche:** Ein Punkt zählt für seine **Sitzung**, nicht für seine Vorlage: Die Vorlage hat ihren eigenen
  Abschnitt, und ein Punkt ohne Vorlage (Bericht, Anfrage, Anregung) hätte sonst keine Gruppe. Die Sitzung zeigt den
  Punkt als Ausschnitt („TOP 5: …“) und springt zu ihm (`#top-<Kennung>`, Bürgerportal und Work in beiden
  Erscheinungsbildern). Betrifft er eine Eingabe aus der Einwohnerschaft oder einen Bauantrag, lässt das Bürgerportal
  die Hausnummer aus (Issue #1269), Work zeigt den vollen Text. Der Reiter „Sitzungen“ sucht Sitzungen und Punkte.
- **„Ähnliche Vorgänge“:** Ein Punkt mit Vorlage zählt für die Vorlage. Bis zu drei ähnliche Punkte ohne Vorlage
  stehen als eigene Einträge unter den Vorgängen („Tagesordnungspunkt · Gremium · Datum“, Sprung zum Punkt). Punkte
  aus Sitzungen, in denen der Vorgang selbst beraten wird, fehlen dort: Fehlt in der Quelle die Verknüpfung zwischen
  Beratung und Punkt, wäre sonst der eigene Punkt des Vorgangs „ähnlich“ (dafür fehlt auch ein anderer Punkt
  derselben Sitzung; das nehmen wir hin). Die
  mittlere Richtung eines Vorgangs nimmt nur seinen eigenen Abschnitt und seine Dateien, nicht die Punkte (sonst zögen
  Sitzung und Gremium mit).
- **Messung:** `semantisch.json` hat zwölf Pflichtfälle der Art `top` (Münster, Punkte ohne Vorlage, umschriebener
  Name); es zählt die Sitzung (`erwartet_sitzung`). Die Messung der Modelle (`scripts/vektorsuche_messung`) kennt nur
  Vorgänge und lässt diese Fälle aus. Das Ergebnis gegen den Bestand steht noch aus (DEPLOYMENT.md, „Vektorsuche“,
  Schritt 5) und entscheidet mit über `SUCHE_HYBRID=aktiv`.
- **Platz:** ein Abschnitt je öffentlichem Punkt, rund 3,4 KB; Punkte sind kurz, das Einbetten ist billig.

Umkehrbar: Die Punkte wieder in die Abschnitte der Sitzung zu legen hieße `vektorindex aufbauen --index meetings`
und die Abschnitte der Art `top` löschen.

## Nachtrag 2026-12-29: Schalter und Index je Kommune

Ein gebuchtes Kommunenportal (#2040) schaltet die Suche nach Bedeutung für seine Kommune ein, ohne dass
`SUCHE_HYBRID` für alle gilt. Das betrifft nur Suchen in genau dieser Kommune: Bürgerportal, „Ähnliche Vorgänge“,
KI-Assistent und die Recherche von Fraktionen, die nur dieser Kommune zugeordnet sind.

Der gemeinsame HNSW-Index kennt keine Kommunen. Bei einem mittleren Anteil liest PostgreSQL deshalb lieber alle Abschnitte
der Kommune, was mit ihrem Bestand wächst. Ein Teilindex je Kommune (`vektorindex einrichten --kommune`) behebt das.
Messung mit 40.000 erzeugten Vektoren (1.024 Dimensionen, 40 Anfragen, je 400 Kandidaten nach Vorzeichen-Bits, dann genaue
Sortierung):

| Anteil der Kommune | gemeinsamer Index | eigener Index | Recall@10 (vorher, nachher) |
|---:|---:|---:|---|
| 40 % | 20,1 ms | 12,9 ms | 0,78, 0,77 |
| 10 % | 84,5 ms | 11,7 ms | 0,81, 0,82 |
| 1 % | 10,5 ms | 8,5 ms | 1,00, 1,00 (alle Abschnitte gelesen) |

Erzeugte Vektoren sind schwerer zu trennen als echte; die Recall-Werte vergleichen nur die beiden Wege miteinander. Für
kleine Kommunen bringt der eigene Index nichts, deshalb entsteht er nur auf Befehl.
