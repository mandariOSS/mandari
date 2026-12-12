# Suche über die eigenen Inhalte einer Organisation, trotz Verschlüsselung

- Status: angenommen
- Datum: 2026-12-03
- Issue: #1698
- Bezug: #1694 (Vektorsuche und hybride Suche, Einbettungen), #1695 (alle Daten einer Organisation verschlüsselt),
  #1696 (Schlüssel je Person, Löschung in Sicherungen), #1697 (Ende-zu-Ende-Verschlüsselung),
  [A2 Ereignistechnik](20260929-ereignistechnik-postgres.md), [A5 Ereignisverträge](20260929-ereignisvertraege.md),
  `docs/KRYPTOKONZEPT.md`, `docs/WORK.md` (Abschnitt 4)

## Kontext

Die Suche in Work (Strg K, „/“) durchsucht nur die Ratsdaten. Die eigenen Inhalte einer Organisation – Dokumente,
Dateien, Aufgaben, Notizen, Positionen, interne Sitzungen mit Protokollen, Kommentare, Termine – lassen sich nicht
übergreifend finden. Gesucht werden soll nach Wörtern und nach Bedeutung, auch im Text hochgeladener Dateien.

Zugleich gilt: Alle Inhalte einer Organisation liegen verschlüsselt (#1695), Personenbezogenes zusätzlich mit einem
Schlüssel je Person (#1696), Nachrichten und Kommentare teils Ende-zu-Ende (#1697). **Ein Suchindex darf diese
Verschlüsselung nicht unterlaufen**: Kein Index mit Inhalten der Organisation liegt im Klartext auf dem Server im
Ruhezustand – nicht in PostgreSQL, nicht in Elasticsearch, nicht in Valkey, nicht im Dateisystem, nicht in Sicherungen
und WAL-Archiven.

Zwei Eigenschaften der Daten prägen die Entscheidung:

- **Rechte hängen nicht am Inhalt.** Ob jemand ein Dokument sieht, entscheiden Rollen, Freigaben, Ordner,
  Vereidigung, Teilnehmende einer Sitzungsart, der Papierkorb. Das ändert sich ohne Änderung am Inhalt.
- **Die Mengen sind klein.** Eine große Fraktion hat etwa 20.000 Objekte; die meisten sind kurz (Aufgaben,
  Kommentare, Notizen), einige Hundert bis wenige Tausend sind Dateien mit mehreren Seiten Text.

## Entscheidung

**Index je Organisation, verschlüsselt mit dem Mandantenschlüssel in der Datenbank, entschlüsselt und durchsucht nur
im Arbeitsspeicher der Anwendung. Rechte zur Suchzeit mit den Abfragen der Ansichten.**

1. **Ablage.** Je durchsuchbarem Objekt eine Zeile in `work_sucheintrag` mit zwei Teilen, beide AES-256-GCM mit dem
   Mandantenschlüssel (`TenantEncryption`): der **Suchteil** (Stämme mit Häufigkeit, Titel, Angaben für Anzeige und
   Adresse, Vektoren) und der **Text** (für Ausschnitte und Phrasen). Lesbar bleiben Organisation, Art, Kennung und
   Zeitpunkt der Änderung. Dazu je Organisation ein **Schnappschuss** des fertigen Index (`work_suchschnappschuss`, in
   Teilen bis 32 MB, jeder Teil für sich verschlüsselt). Beide stehen im Verzeichnis der verschlüsselten Felder; der
   Schlüsselwechsel erfasst sie.
2. **Suche im Speicher.** Ein Anwendungsprozess lädt den Index einer Organisation beim ersten Suchen (Schnappschuss
   plus Zeilen, die seither geändert wurden), danach bei jeder Suche nur die Änderungen (eine Abfrage auf Generation
   und jüngste Änderung). Gesucht wird in einem invertierten Index (Stamm → Einträge) nach BM25 und, mit Einbettung,
   über Vektoren; beides verschmilzt nach Reciprocal Rank Fusion. Nachladen und Suchen einer Organisation laufen im
   Prozess unter einer Sperre nacheinander. Ungenutzte Bestände verwirft der Prozess nach
   `WORK_SUCHE_LEERLAUF_MINUTEN`, über `WORK_SUCHE_SPEICHER_MB` die am längsten ungenutzten.
3. **Rechte zur Suchzeit.** Für die besten 300 Kandidaten je Art prüft jede Art die Rechte mit den Abfragen der Ansicht, zu
   der der Treffer führt (`Motion.visible_to`, `visible_tasks`, `sitzungsarten.sichtbar_fuer`,
   `can_view_item_with_parents`, `lesbare_eintraege`, `readable_notes_q`, `PaperComment.is_visible_to`,
   `termine.sichtbare` …). Der Index kennt keine Rechte. Gelöschtes und Entzogenes verschwindet deshalb sofort, auch
   bevor der Index nachgezogen ist.
4. **Aktualisierung über die Drehscheibe.** Work meldet jede Änderung an einem durchsuchbaren Inhalt als Ereignis
   `work.content.changed` (Organisation, Art, Kennung; Operation `upsert` oder `delete`; Sichtbarkeit `intern`), über
   Signale der Modelle. Das Abonnement `work.suche` schreibt die Einträge aus dem aktuellen Bestand neu, nie aus der
   Nutzlast; ein gelöschtes Objekt hinterlässt einen Grabstein. Jede Zeile trägt den Zeitpunkt, zu dem ihre Quelle
   gelesen wurde (`quelle_stand`): Ein älterer Stand (langer Aufbau, Texterkennung) überschreibt nie einen jüngeren
   (ein Befehl `INSERT … ON CONFLICT … DO UPDATE … WHERE`). Rechteänderungen brauchen kein Ereignis (Punkt 3).
   Ein täglicher Zeitplan löscht alte Grabsteine.
5. **Texterkennung.** Den Text hochgeladener Dateien erkennt der Auftrag `suchindex_dateien` in der Warteschlange
   `ocr` (`worker-heavy`) mit der gemeinsamen Texterkennung, nur im eigenen Betrieb. Er landet ausschließlich im
   verschlüsselten Index, nie als Klartextspalte.
6. **Bedeutung.** Kommunale Synonyme immer; Vektoren nur mit einer Einbettung aus dem eigenen Betrieb
   (Standard: der lokale Dienst und die Abschnitte von #1694, `VEKTOR_LOKAL_URL`; eine Einbettung, die nicht `lokal`
   meldet, wird abgelehnt). Anders als im Bürgerportal wird der Vektor einer Suchanfrage nicht in Valkey gehalten.
   Weder Inhalte noch Suchanfragen gehen an Dritte. Vektoren liegen als Vorzeichenbits (Vorauswahl über die
   Hamming-Distanz) und 8-Bit-Werte (genauer Kosinus) im verschlüsselten Suchteil.
7. **Ende-zu-Ende-Inhalte** (#1697) indiziert der Server nicht; sie durchsucht der Browser mit seinen Schlüsseln.
   `work.content.changed` meldet sie nicht, sobald eine Inhaltsart Ende-zu-Ende verschlüsselt ist.
8. **Schlüssel je Person** (#1696): Ein Eintrag trägt denselben Schutz wie seine Quelle. Sobald Felder mit einem
   Personenschlüssel verschlüsselt werden, schreibt die Ablage deren Text mit diesem Schlüssel (oder lässt ihn aus dem
   Index), damit das Vernichten des Schlüssels auch den Index in alten Sicherungen unlesbar macht. Bis dahin gilt
   der Stand der Quelle: Mandantenschlüssel.

## Sicherheit

**Bedrohungsmodell.** Geschützt wird gegen alle, die Daten **im Ruhezustand** sehen, ohne den Hauptschlüssel zu
haben: entwendete Datenbank, Sicherung (restic, Dump), WAL-Archiv, Replikat, Datenbankadministration, ein Valkey-Abbild.
Sie sehen Organisation, Art, Kennung, Zeitpunkt der Änderung und die Größe der Geheimtexte, nie Wörter, Stämme, Titel
oder Vektoren. Nicht geschützt ist der laufende Anwendungsprozess: Er entschlüsselt dieselben Inhalte ohnehin, um
Seiten zu zeigen; wer ihn kontrolliert, liest sie auch ohne Index. Der entschlüsselte Bestand bleibt dort nur so lange
im Speicher, wie er gebraucht wird.

**Was bewusst lesbar bleibt.** Art und Kennung braucht die Rechteprüfung, den Zeitpunkt das Nachladen. Die Größe eines
Geheimtexts verrät ungefähr die Länge des Textes; das gilt für jedes verschlüsselte Feld gleich.

**Kein Umweg in den Klartext.** Treffer und Suchbegriffe werden nicht protokolliert und nicht in Valkey zwischen-
gespeichert. Das Ereignis enthält keine Inhalte. Die Ausgabe von `work_suchindex` nennt nur Anzahlen. Der Betrieb
sorgt dafür, dass der Arbeitsspeicher der Anwendung nicht unverschlüsselt ausgelagert wird (kein Swap oder
verschlüsselter Swap, wie für jeden Prozess, der Mandantenschlüssel hält).

**Nichtöffentliches.** Treffer aus nichtöffentlichen Tagesordnungspunkten und dem Ordner für Vereidigte erscheinen mit
Sichtschutz. Dokumente im Ordner „Nichtöffentliche Vorgänge“ zeigen keinen Ausschnitt: Jedes Lesen ihres Inhalts wird
protokolliert (`motions/non_public.py`), ein Ausschnitt wäre ein Lesen ohne Protokoll.

## Leistung

Messung mit `scripts/work_suche_messung.py` (künstlicher Bestand, gleiche Zerlegung, Packung und Verschlüsselung
wie im Betrieb; zufällige Vektoren, gemessen wird die Rechenzeit). Gerechnet auf einem Arbeitsplatzrechner mit
niedriger Priorität auf vier Kernen (`gedrosselt.py`), also eher langsamer als ein Server.

Große Fraktion, 20.000 Objekte: 6.000 Aufgaben, 5.000 Kommentare, 3.000 Notizen, 2.500 Dokumente (je etwa 600 Wörter),
1.500 Protokolleinträge und 2.000 Dateien mit je etwa 3.000 Wörtern Text (sechs Seiten) – ein Bestand am oberen Rand.

| | ohne Vektoren | 512 Dimensionen | 1024 Dimensionen |
|---|---|---|---|
| Abschnitte mit Vektor | – | 111.000 | 110.000 |
| In der Datenbank, Suchteil / Text | 26 / 34 MB | 94 / 35 MB | 156 / 35 MB |
| Speicher im Prozess | 57 MB | 147 MB | 210 MB |
| Laden Zeile für Zeile | 10,0 s | 11,2 s | 11,8 s |
| Schnappschuss (verschlüsselt) | 13 MB | 79 MB | – |
| Laden aus dem Schnappschuss | 0,7 s | 2,6 s | – |
| Suche nach Wörtern, Median / p95 | 19 / 87 ms | 28 / 132 ms | 23 / 71 ms |
| Suche nach Bedeutung, Median / p95 | – | 114 / 151 ms | 135 / 166 ms |
| Beides verschmolzen, Median / p95 | – | 172 / 460 ms | 176 / 337 ms |
| Ausschnitte für 25 Treffer | 4 ms | 3 ms | 3 ms |
| Phrase (am Text geprüft), Median | 237 ms | 758 ms | 656 ms |
| Eintrag schreiben | 10 ms | 11 ms | 10 ms |

Ein **üblicher** Bestand derselben Größe (Dateien mit je etwa 600 Wörtern, ohne Vektoren): 17 MB Suchteil, 47 MB im
Prozess, Laden aus dem Schnappschuss 0,4 s, nach Wörtern 17 / 69 ms (Median / p95), Phrase 18 ms im Median.

Die Zeilen „Phrase“ sind bei großen Dateien teuer, weil für bis zu 100 Kandidaten der Text nachgeladen und geprüft
wird; Phrasen sind selten, die Grenze `MAX_PHRASE` hält es beschränkt. Die Messungen liefen teils parallel zu anderen
Prüfungen; die Abweichungen zwischen den Spalten liegen in diesem Rauschen.

Folgerungen:

- **Antwortzeit:** Nach Wörtern deutlich unter 100 ms im Median, mit Bedeutung unter 200 ms. Dazu kommen die
  Rechteprüfung (eine Abfrage je Art mit Treffern) und das Nachladen der Texte für die gezeigten Treffer.
- **Erstes Laden** ist der teure Schritt: Zeile für Zeile baut der Prozess den Index Wort für Wort auf. Der
  Schnappschuss übernimmt den fertigen Index; ein neuer entsteht nach jedem Aufbau und wenn beim Laden mehr als 500
  Zeilen einzeln nachgeladen werden mussten (Auftrag `suchindex_schnappschuss`).
- **Speicher:** Vektoren bestimmen den Bedarf. Empfehlung für #1694: höchstens 512 Dimensionen für Work-Inhalte
  (Matryoshka-Modelle wie Qwen3-Embedding erlauben das ohne neues Modell). `WORK_SUCHE_SPEICHER_MB` (Standard 512)
  begrenzt den Bedarf je Prozess; große Bestände verdrängen dann ungenutzte.
- **Schreiben** kostet etwa 10 ms je Eintrag ohne Einbettung; mit Einbettung kommt deren Rechenzeit dazu, im
  Abonnement, nicht in der Anfrage.

## Erwogene Alternativen

- **Elasticsearch mit einem Index je Organisation.** Abgelehnt: Elasticsearch speichert Felder, Begriffe und Vektoren
  im Klartext auf der Platte; Verschlüsselung auf Datenträgerebene schützt nicht gegen Sicherungen und Kopien des
  Index. Ein Index je Organisation bringt außerdem viele kleine Shards.
- **PostgreSQL mit `tsvector` und pgvector (wie #1694 für den öffentlichen Bestand).** Abgelehnt für Inhalte der
  Organisation: `tsvector` und Vektorspalten liegen im Klartext in Tabelle, Sicherung und WAL. Für den öffentlichen
  RIS-Bestand bleibt das richtig.
- **Blinde Indizes (HMAC je Wort) plus Vektoren.** Abgelehnt: Ein blinder Index findet nur ganze, gleich geschriebene
  Wörter – keine Wortanfänge, keine Teilwörter, keine Tippfehler, keine Gewichtung nach Häufigkeit – und verrät, welche
  Objekte dieselben Wörter enthalten und wie häufig ein Wort ist (Häufigkeitsanalyse). Vektoren lassen sich so gar
  nicht schützen: Für die Ähnlichkeit braucht der Server sie im Klartext, und aus Einbettungen lässt sich Text
  teilweise zurückgewinnen.
- **Suche ganz im Browser.** Für Ende-zu-Ende-Inhalte (#1697) der einzige Weg, sonst abgelehnt: Jeder Browser müsste
  den Index der Organisation laden (bis über 100 MB) und Rechte selbst prüfen, die nur der Server kennt.
- **Ein eigener Suchdienst** (ein Prozess hält die Bestände aller Organisationen, die Anwendung fragt ihn). Vertagt:
  Er spart Speicher bei vielen Anwendungsprozessen und hält Bestände warm, ist aber ein weiterer Dienst mit eigenem
  Zugriff auf Mandantenschlüssel. Die Ablage ist so geschnitten, dass er später denselben Kern (`kern.Bestand`) nutzen
  kann.

## Folgen

- Neues Ereignis `work.content.changed` v1 (Eigentümer `apps.work`), neues Abonnement `work.suche`, neue Aufträge
  `suchindex_aufbauen`, `suchindex_dateien`, `suchindex_schnappschuss`, drei neue verschlüsselte Felder.
- Schalter `WORK_SUCHE` (Standard `aus`). Mit `aktiv` entsteht der Index einer Organisation bei ihrer ersten Suche
  oder per `manage.py work_suchindex aufbauen`.
- Jeder Anwendungsprozess hält die Bestände der Organisationen, in denen gerade gesucht wird. Bei vielen Prozessen
  und großen Organisationen ist der Speicher zu beobachten (Grenze je Prozess, siehe oben).
- Neue Inhaltsarten kommen über `apps/work/suche/arten.py` dazu: Text, Rechte wie in ihrer Ansicht, Adresse.
- Rückweg: `WORK_SUCHE=aus` (Strg K öffnet wieder die Recherche), Index entfernen mit `work_suchindex leeren`.
