# Eigene Word-Vorlagen für Einladung, Niederschrift und Beschlussauszug

Die Verwaltung kann drei Dokumente in ihrem eigenen Layout ausgeben: Einladung mit Tagesordnung, Niederschrift und
Beschlussauszug (Issue #1902). Sie lädt dafür je Art ein Word-Dokument mit Platzhaltern hoch. Ohne eigene Vorlage bleibt
das Layout von mandari. Das Aussehen der Beschlussvorlagen selbst regelt die Hausvorlage im Editor (Issue #1774).

## Einrichten

Einstellungen › Vorlagen › Hausvorlagen, Abschnitt „Einladung, Niederschrift und Beschlussauszug“. Nötig ist das Recht
„Einstellungen verwalten“.

1. „Muster in Word“ herunterladen. Es enthält alle üblichen Platzhalter und besteht die Prüfung.
2. Briefkopf, Schrift, Fußzeile und Texte anpassen. Logos als Bild einfügen, nicht verknüpfen.
3. Hochladen und mit „Vorschau als PDF“ oder „Vorschau in Word“ ansehen. Die Vorschau zeigt Beispielangaben.

Mit mehreren Körperschaften gilt eine Vorlage für die gewählte. Bei Beschlussauszügen aus Gremien verschiedener
Körperschaften in einem Dokument bleibt das Layout von mandari.

## Platzhalter

Platzhalter stehen in geschweiften Klammern, etwa `{sitzung_datum}`. Die Seite in den Einstellungen nennt alle mit ihrer
Bedeutung. Groß- und Kleinschreibung, Leerzeichen und Umlaute sind gleichgültig: `{Sitzung Datum}` gilt genauso.

- **Je Tagesordnungspunkt:** Platzhalter mit `top_` und `{teil}` stehen in einer Tabellenzeile; mandari wiederholt sie für
  jeden Punkt. Für Fließtext schließen ein Absatz `{je_top}` und ein Absatz `{ende_top}` den Teil ein, der sich wiederholt.
- **Leere Angaben:** Ein Absatz oder eine Tabellenzeile, deren Platzhalter alle leer sind, entfällt mit seiner Beschriftung.
- **Nichtöffentliches:** Was im Dokument steht, entscheidet nie die Vorlage. Sie bekommt nur, was die abrufende Person sehen
  darf. In der internen Fassung ist Nichtöffentliches gekennzeichnet.

## Was mandari beim Hochladen ablehnt

Die Meldung nennt jeden Grund als Satz: unbekannte Platzhalter (mit einem Vorschlag bei Tippfehlern), fehlende Platzhalter,
ohne die das Dokument unvollständig wäre, falsch gesetzte Wiederholungen, Makros, eingebettete Dateien, verknüpfte Bilder,
Kommentare und nachverfolgte Änderungen. Fehlen nur empfohlene Platzhalter, nimmt mandari die Datei an und zeigt einen Hinweis.

## Ausgabe

| Dokument | Wo | PDF | Word |
|---|---|---|---|
| Einladung, Nachtrag | Sitzung und Ladung; Anhang der versandten Ladung (PDF) | ja | ja |
| Niederschrift | Seite der Niederschrift, öffentliche und interne Fassung; Veröffentlichung (PDF) | ja | ja |
| Beschlussauszug | Beschlüsse und Sitzung | ja | ja |

- **Word** entsteht immer aus der eigenen Vorlage, ohne eigene aus dem Muster.
- **PDF** entsteht aus der eigenen Vorlage, wenn der PDF-Dienst läuft (Compose-Profil `pdf` oder `gotenberg.enabled` in Helm,
  `DEPLOYMENT.md`, „PDF der Dokumente über Chromium“). Es ist getaggt und nach PDF/UA-1 gekennzeichnet. Ohne den Dienst oder
  bei einem Fehler nimmt mandari das eigene Layout, damit eine Ladung nie liegen bleibt; das Protokoll nennt den Fall.
- **Gesamtexport:** Niederschriften und Beschlussauszüge liegen dort als PDF/A im Layout von mandari.

## Schnittstelle

`session.documenttemplate.save` (Datei als Anlage, `kind`: `invitation`, `protocol` oder `resolution_extract`, `body`
optional) und `session.documenttemplate.delete`. Ablehnungen kommen als 422 mit denselben Sätzen wie in der Oberfläche.

## Unterschriftenliste

Die Seite der Sitzung bietet im Abschnitt „Anwesenheit“ eine Unterschriftenliste zum Ausdrucken (Recht „Anwesenheit führen“).
Sie entsteht aus der Besetzung am Tag der Sitzung: Mitglieder, beratende Mitglieder, Stellvertretungen mit „für …“ und
weitere Personen, dazu freie Zeilen. Absagen und Zugeschaltete sind vermerkt, Gründe nicht. Schon erfasste Zeiten für Kommen
und Gehen stehen darin.
