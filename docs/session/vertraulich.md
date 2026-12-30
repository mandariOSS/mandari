# Vertraulich: Unterlagen für einen benannten Kreis

Stand: 2026-12-30 (Issue #774). Vorbereitet für docs.mandari.de unter `session/vertraulich/`. Code:
`mandari/apps/session/rechte/kreis.py` (wer sieht), `services/vertraulichkeit.py` (Regeln beim Schreiben),
`befehle/vertraulichkeit.py`, `views/vertraulichkeit.py`.

Vorlagen, Tagesordnungspunkte und Anlagen haben drei Stufen:

| Stufe | Wer sieht sie |
|---|---|
| öffentlich | alle, auch über Bürgerportal und OParl |
| nichtöffentlich | wer das Recht auf Nichtöffentliches hat |
| vertraulich | nur, wer für diese Unterlage benannt ist |

Vertraulich geht allen anderen Leserechten vor. Allgemeine Rechte auf Nichtöffentliches reichen nicht, auch nicht die
der Administration. Umgekehrt ersetzt die Benennung nur das Recht auf Nichtöffentliches: Vorlagen bzw. Sitzungen
ansehen zu dürfen bleibt nötig. Bestehende Unterlagen bleiben, was sie sind.

„Geheimhaltungspflichtig“ (Issue #754) ist etwas anderes: Es regelt, ob mit Zugeschalteten beraten werden darf, und
ändert nichts daran, wer liest. Auch der „vertrauliche Teil“ einer Vorlage ist nur ein nichtöffentliches Textfeld.

## Stufe setzen

In den Formularen von Vorlage und TOP und beim Hochladen einer Anlage steht die Auswahl **Sichtbarkeit**. Wer
„Vertraulich“ wählt, ist als Erstes selbst benannt und kommt danach auf die Seite **Wer darf das sehen?**. Dort stehen

- der Kreis mit Datum und der Person, die benannt hat,
- Vorschläge aus dem Ablauf: federführendes Amt, mitzeichnende Ämter, beratende Gremien. Aufgenommen wird, wen die
  Person bestätigt,
- eine Auswahl für alle anderen Personen, Rollen, Ämter und Gremien.

Der Kreis folgt dem heutigen Stand: Ein **Amt** steht für die Personen, die ihm zugeordnet sind (untergeordnete
Sachgebiete eigens benennen), ein **Gremium** für seine aktuellen Mitglieder mit [Mandatskonto](mandatskonten.md), eine
**Rolle** für alle, die sie im ganzen Mandanten haben. Eine Vertretung erbt den Kreis nicht. Den Kreis ändert, wer die
Unterlage sieht und bearbeiten darf; leer bleiben darf er nicht.

Kann im Kreis niemand Vorlagen freigeben, sagt das die Seite: Sonst bliebe die Vorlage im Freigabelauf stehen.

## Was zusammengehört

- Ein TOP mit vertraulicher Vorlage und die Unterpunkte eines vertraulichen TOP sind von selbst vertraulich. Es gilt der
  Kreis der Vorlage bzw. des Oberpunkts; ein eigener kommt nur dazu.
- Eine Anlage sieht, wer die Vorlage oder den TOP sieht; ist sie selbst vertraulich, zusätzlich nur ihr Kreis.
- Eine Unternummer (Ergänzung, Neufassung) einer vertraulichen Vorlage übernimmt Stufe und Kreis.
- Vertrauliches ist nie öffentlich. Eine Vorlage im Umlaufverfahren kann nicht vertraulich sein, weil dessen
  Beschlusstext alle mit Recht auf nichtöffentliche Sitzungen sehen.
- Wird die Stufe aufgehoben, bleiben Fassungen aus der vertraulichen Zeit dem Kreis vorbehalten.

## Was andere sehen

- **Tagesordnung, Ladung, Niederschrift, Cockpit:** Der TOP steht mit seiner Nummer und „Vertraulicher
  Tagesordnungspunkt“ da, damit die Zählung stimmt; Betreff, Vorlage, Beschluss und Ergebnis fehlen. Ladung,
  Niederschrift und Sitzungsmappe entstehen je Person.
- **Listen, Suche, Beschlussregister, Exporte, Leitstelle, E-Mails und Schnittstellen:** Die Unterlage kommt nicht vor.
  Ihre Adresse antwortet wie bei einer unbekannten Kennung (404).
- **Ereignisse der Datendrehscheibe** nennen wie bei allem Nichtöffentlichen nur Kennungen und Feldnamen.
- **Öffentliche Ausgaben** (OParl, kommParl, Bürgerportal) enthalten sie nie.

Zwei Stellen führen den vollständigen Bestand, weil sie sonst unvollständig wären: die Übergabe an das DMS, dort mit der
Angabe „vertraulich“, und der [Gesamtexport](../EXPORTFORMAT.md) der Kommune. Den Zugriff im DMS regelt das DMS; wer
Vertrauliches ablegt, richtet dort die passenden Rechte ein.

Anwendungen, die Dokumente über die Schnittstelle der Ablage abholen, sehen `"vertraulich": true`; `vertraulichkeit` steht
dann auf `nichtoeffentlich`, damit auch Anwendungen richtig handeln, die das neue Feld noch nicht kennen.

## Wenn niemand mehr herankommt

Einstellungen › Datenschutz und Zugänge › **Vertrauliches** zeigt der Administration alle vertraulichen Unterlagen mit
Nummer und Kreis, ohne Titel. Unterlagen, deren Benannte alle keinen Zugang mehr haben, stehen oben. Mit „Person
aufnehmen“ benennt sie eine **andere** Person und gibt einen Grund an; sich selbst kann sie nicht aufnehmen. Vorher
bestätigt sie sich ([Bestätigung](../ACCOUNT_SECURITY.md)).

## Befehle

| Befehl | Wirkung |
|---|---|
| `session.paper.*`, `session.agendaitem.*`, `session.file.*` mit `is_confidential` | Stufe setzen und aufheben |
| `session.confidential_access.save` | Kreis einer Unterlage ganz neu festlegen |
| `session.confidential_access.recover` | eine andere Person aufnehmen, ohne den Inhalt zu sehen (Recht „Einstellungen verwalten“) |

Die beiden letzten sendet nur die Person selbst, nie eine Anwendung in ihrem Namen. Jede Änderung des Kreises steht mit
Namen im Prüfprotokoll, nie mit dem Titel.

## Für die Entwicklung

- Gelesen wird die Stufe nur in `rechte/pruefung.py` über `Zugriff.kreis`. Eine bloße Menge von Rechtenamen
  (`Zugriff(rechte)` ohne Person, Dienste) sieht nichts Vertrauliches.
- Dokumente mit Tagesordnung bekommen den Kreis (`kreis=`); ohne Angabe gilt `NIEMAND`. `ALLE` ist nur für Ablage und
  Gesamtexport.
- `tests/test_vertraulich_lesewege.py` ruft jede lesbare Adresse von Session als Administration ohne Benennung auf und
  sucht in HTML, JSON, CSV, PDF und ZIP nach Vertraulichem. Eine neue Seite ist damit automatisch geprüft.
- **Rückweg:** Ein älteres Image kennt die Stufe nicht und behandelt Vertrauliches wie Nichtöffentliches.
