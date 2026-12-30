# Mandatsrechte: was Mandatstragende an Nichtöffentlichem sehen

Stand: 2026-12-30 (Issue #761). Vorbereitet für docs.mandari.de unter `session/mandatsrechte/`. Code:
`mandari/apps/session/rechte/mandat.py` (die Regel), `services/mandatsrechte.py` (Nachweis von Beginn und Ende),
`befehle/mandatsrechte.py`, `views/mandatsrechte.py`.

Wer ein Mandat und ein [Mandatskonto](mandatskonten.md) hat, sieht die nichtöffentlichen Unterlagen der eigenen Gremien.
Das folgt allein aus der Besetzung, die der Sitzungsdienst ohnehin pflegt; niemand vergibt dafür Rollen. mandari rechnet
bei jedem Abruf neu: Endet die Mitgliedschaft, endet das Recht am selben Tag.

Es ist ein reines Leserecht. Es öffnet weder den Sitzungsdienst noch einen Weg zum Schreiben.

**Wo es heute wirkt:** im Sitzungsdienst für Personen, die dort zusätzlich lesen dürfen, und in der nichtöffentlichen
Ausgabe der Schnittstelle, sobald Sie Anwendungen für Mandatskonten zulassen. Eine eigene Ansicht für Mandatstragende,
„Meine Gremien“, folgt mit Issue #1903 und nutzt dieselben Rechte. Bis dahin sieht, wer nur ein Mandatskonto hat, in
mandari selbst noch keine Unterlagen.

## Wer was sieht

Zwei Stufen je Gremium: **Tagesordnung und Unterlagen** (Vorlagen, Anlagen, Niederschriften) oder **nur Ladung und
Tagesordnung** mit den Überschriften der nichtöffentlichen Punkte (Zuhörrecht).

| Funktion | Eigenes Gremium | Darüber hinaus |
|---|---|---|
| Mitglied, Vorsitz, Stellvertretung im Vorsitz, sachkundige Bürgerin oder Bürger | Unterlagen | – |
| Beratendes Mitglied, Grundmandat | Unterlagen (einstellbar) | – |
| Mitglied der Vertretung (Rat, Kreistag) | Unterlagen | die anderen Gremien der Körperschaft, je nach Einstellung |
| Hauptverwaltungsbeamtin oder -beamter, Gemeindedirektion | Unterlagen | alle Gremien der Körperschaft |
| Fraktionsvorsitz | Unterlagen der Fraktion | Gremien, in denen die Fraktion vertreten ist (einstellbar) |
| Ortsrat, Ortsvorsteherin, Ortsvorsteher | Unterlagen | Vorlagen mit „Betrifft Ortschaft“ |
| Persönliche Stellvertretung | nur die Sitzung, in der sie vertritt | – |
| Gast | nichts Nichtöffentliches | – |

Nie sieht jemand etwas aus einer anderen Körperschaft des Mandanten, etwa ein Mitglied des Samtgemeinderats aus einer
Mitgliedsgemeinde, wenn es dort kein Mandat hat.

Drei Regeln gehen allem vor:

- **Erst mit der Ladung.** Bis die Einladung versandt ist, bleibt die Tagesordnung ein Arbeitsstand der Verwaltung.
  Vorlagen gehören dazu, sobald sie auf der Tagesordnung einer geladenen Sitzung stehen oder dort beraten werden.
- **Mitwirkungsverbot.** Zu einem TOP mit vermerktem Mitwirkungsverbot sieht die Person keine Unterlagen.
- **Vertrauliches** sieht nur, wer dafür [benannt](vertraulich.md) ist.

## Vertretungsfall

Eine persönliche Stellvertretung (Feld „Vertretung für“ an der Mitgliedschaft) sieht zunächst nichts. Bittet das
ordentliche Mitglied um Vertretung und ist die Stellvertretung angefragt, oder nimmt sie teil, öffnet sich genau diese
Sitzung. Sie bleibt danach noch 14 Tage lesbar (einstellbar). Zieht das Mitglied die Bitte zurück, endet der Zugang.

## Einstellen

Session › Einstellungen › Benutzer und Rechte › **Mandatsrechte**, je Körperschaft. Jede leere Auswahl nennt in Klammern,
was dann gilt.

- **Vorgabe:** Für Niedersachsen sieht die Vertretung die Unterlagen der Ausschüsse und des Hauptausschusses, von
  Ausschüssen nach besonderen Rechtsvorschriften Ladung und Tagesordnung, von Ortsräten nichts (§ 72 Abs. 2, § 78 Abs. 2
  NKomVG; Handreichung der Landesbeauftragten für den Datenschutz für kommunale Abgeordnete, Oktober 2021). Für andere
  Länder ist nichts hinterlegt: Dann sehen Mandatstragende nur die eigenen Gremien.
- **Ausnahmen je Gremium** gelten nur für Personen, die dem Gremium nicht angehören.
- **Fristen:** wie lange die Sitzungen der eigenen Amtszeit nach dem Mandatsende lesbar bleiben (ab Werk 0 Tage) und wie
  lange eine Vertretung nachlesen kann.
- **Anwendungen für Mandatskonten:** ab Werk gesperrt. „Zulassen“ erlaubt freigegebenen Anwendungen, Nichtöffentliches im
  Namen der Person über die Schnittstelle abzurufen.

Speichern darf, wer „Einstellungen verwalten“ hat und nichtöffentliche Sitzungen und Vorlagen selbst sieht. Sonst könnte
jemand für andere öffnen, was ihm selbst nicht zusteht.

„**Betrifft Ortschaft**“ steht im Formular der Vorlage unter Zuordnung, sobald es einen Ortsrat gibt. Eine Ortschaft ohne
Ortsrat legen Sie als Gremium der Art „Ortsrat“ mit der Ortsvorsteherin oder dem Ortsvorsteher als einzigem Mitglied an.

## Einsicht ohne Mandat

Mitarbeitende einer Fraktion haben kein Mandat. Auf der Seite der Person führt **Einsicht zuweisen** zu einem Formular:
Gremien, Zeitraum (höchstens fünf Jahre), Tag der Verpflichtung zur Verschwiegenheit und der Nachweis dazu. Ohne
Verpflichtung vor dem Beginn gibt es keine Einsicht. Aufheben wirkt sofort.

Die Seite der Person zeigt mit „Benutzer verwalten“ auch, was sie kraft Mandats sieht und warum, schon vor der Einladung
zum Mandatskonto.

## Protokoll, Ereignis, Datenschutz

- Beginn, Änderung und Ende jedes Rechts stehen genau einmal im Prüfprotokoll der Person. Der tägliche Lauf
  `session_mandatsrechte` (00:10 Uhr) trägt nach, was allein durch ein Datum eintritt; auf die Rechte selbst hat er
  keinen Einfluss.
- Das Ereignis `session.mandate.changed` meldet dasselbe an die Datendrehscheibe, nur mit Kennungen.
- Die Auskunft nach Art. 15 DSGVO nennt Zeiträume und zugewiesene Einsichten. Anonymisieren löscht zugewiesene
  Einsichten und löst das Konto von den Nachweisen.

## Befehle

| Befehl | Recht | Zweck |
|---|---|---|
| `session.mandate_rules.save` | Einstellungen verwalten | Regeln einer Körperschaft und Ausnahmen ihrer Gremien |
| `session.mandate_api.save` | Einstellungen verwalten | Anwendungen für Mandatskonten zulassen oder sperren |
| `session.mandate_access.create`, `.revoke` | Benutzer verwalten | Einsicht zuweisen, aufheben |

Alle gehen nur mit der Anmeldung der Person selbst; bis auf das Aufheben verlangen sie eine frische Bestätigung.
