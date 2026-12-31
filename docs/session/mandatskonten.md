# Mandatskonten: Konten für Mandatstragende

Stand: 2026-12-30 (Issue #1899). Vorbereitet für docs.mandari.de unter `session/mandatskonten/`. Code:
`mandari/apps/session/services/mandatskonten.py`, `befehle/mandatskonten.py`, `views/mandatskonten.py`.

Mandatstragende arbeiten nicht im Sitzungsdienst, sollen aber die Unterlagen ihrer Gremien lesen. Dafür verknüpft der
Sitzungsdienst jede Person einmal mit ihrem Konto bei mandari. Dieses **Mandatskonto** bekommt keinen Zugang zum
Sitzungsdienst und keine Rolle. Was die Person damit an Nichtöffentlichem liest, folgt aus ihrer Besetzung und steht in
[Mandatsrechte](mandatsrechte.md).

## Einladen

Session › Einstellungen › Benutzer und Rechte › **Mandatskonten** zeigt alle Personen mit laufender Mitgliedschaft in
einem Gremium (Gäste nicht), geordnet nach dem, was zu tun ist:

- **Noch ohne Konto:** alle angekreuzt; „Ausgewählte einladen“ schickt jeder Person ihre eigene E-Mail.
- **Eingeladen:** offene und abgelaufene Einladungen, einzeln oder alle erneut senden, zurückziehen.
- **E-Mail-Adresse klären:** ohne Adresse, oder mehrere Personen teilen sich eine. Jede Person braucht eine eigene.
- **Verknüpft:** mit Adresse des Kontos und Datum; hier lässt sich die Verknüpfung lösen.

Eine einzelne Person lädt man auch auf ihrer Seite ein (Karte „Mandatskonto“). Die **Einrichtungshilfe** (Knopf oben,
`/session/invite/mandat/hilfe/`) beschreibt die Schritte für Mandatstragende zum Ausdrucken oder Weitergeben.

Einladen darf, wer „Benutzer verwalten“ hat **und** nichtöffentliche Sitzungen und Vorlagen selbst sehen darf: Sonst
könnte jemand über ein Mandatskonto mehr öffnen, als ihm selbst zusteht. Zurückziehen und Lösen braucht nur „Benutzer
verwalten“.

## Annehmen

Der Link in der E-Mail gilt 14 Tage und führt durch drei Schritte. Die Seite zeigt immer den nächsten offenen:

1. **Konto:** Passwort festlegen oder mit dem vorhandenen Konto zu dieser Adresse anmelden. Der Link kam per E-Mail,
   die Adresse ist damit bestätigt.
2. **Zweiter Faktor:** Authenticator-App einrichten und Backup-Codes sichern. Wer schon einen hat, überspringt das.
3. **Verknüpfen:** Name prüfen, Knopf drücken. Erst das verknüpft; ein Link-Prüfer im Mailprogramm löst nichts aus.

Danach verlangt mandari den zweiten Faktor bei jeder Anmeldung dieses Kontos ([Anmeldesicherheit](../ACCOUNT_SECURITY.md)).
Konten des [Anmeldedienstes](anmeldedienst.md) dieses Mandanten brauchen keinen eigenen, wenn der Mandant dessen
Mehr-Faktor-Anmeldung anerkennt.

## Meine Entschädigung

Mit dem Mandatskonto sieht die Person unter `/session/mandat/` ihr Sitzungsgeld, ihre Auslagen und Monatspauschalen, je
Jahr und Monat mit Stand („In Prüfung“, „Genehmigt“, „Auszahlung läuft“, „Ausgezahlt“ mit Tag, „Zurückgekommen“). Wer
nur ein Mandatskonto hat, landet nach der Anmeldung dort; in Work führt „Mein Profil“ hin, bei mehreren Mandaten erscheint
zuerst die Auswahl.

- **Abrechnungsmitteilung:** alle Posten eines Monats oder Jahres als PDF, nach dem Tag der Sitzung.
- **Bescheinigung:** was in einem Kalenderjahr ausgezahlt wurde, je Art und nach der steuerlichen Einordnung, die die
  Verwaltung hinterlegt hat. Es zählt der Tag der Auszahlung: Das Sitzungsgeld für Dezember steht, im Januar ausgezahlt,
  in der Bescheinigung des neuen Jahres. Im laufenden Jahr ist sie als Zwischenstand gekennzeichnet. Dieselbe
  Bescheinigung lädt die Verwaltung unter Sitzungsgelder › Jahresübersicht.
- **Rückläufer:** Kam eine Zahlung zurück, steht das oben mit der Bitte, dem Sitzungsdienst eine aktuelle Bankverbindung
  zu nennen. Vom hinterlegten Konto sieht die Person die letzten vier Zeichen.

### Angaben einreichen

Kilometer, ausgefallene Arbeitszeit und Belege reicht die Person über „Angaben einreichen“ selbst ein, zu einer Sitzung,
an der sie teilgenommen hat, zu einer Fraktionssitzung oder zu einem anderen Tag mit Beschreibung, bis zu ein Jahr
zurück. Den Knopf gibt es, sobald die Verwaltung unter Sitzungsgelder › Regeln eine Regel für Fahrtkosten,
Verdienstausfall, Haushaltsführung, Betreuung oder Auslagen angelegt hat; zur Wahl stehen nur diese Arten. Die Regel muss
am Tag des Anlasses gelten.

| Art | Angabe | Beleg |
|---|---|---|
| Fahrt mit dem Auto | Kilometer, hin und zurück | freiwillig |
| Verdienstausfall, Haushaltsführung | Stunden | freiwillig |
| Bus und Bahn, Betreuung und Pflege, Auslage | Betrag | nötig (PDF, PNG oder JPEG bis 10 MB) |

Die Verwaltung bearbeitet sie unter Sitzungsgelder › Eingereichte Angaben (Recht „Sitzungsgeld verwalten“). Zu jeder
Angabe stehen dort der Betrag nach der Regel und, was auffällt, etwa mehr Stunden, als die Anwesenheit ergibt.

- **Übernehmen** legt den ausstehenden Posten an oder ändert den offenen Posten derselben Sitzung. Menge, Betrag und beim
  Verdienstausfall die Postenart lassen sich vorher ändern. Genehmigen muss eine andere Person (Vier-Augen-Prinzip).
  Einen Hinweis dazu liest die Person unter „Meine Entschädigung“.
- **Mehrere Belege** derselben Art zu einer Sitzung ergeben einen Posten: Ein weiterer Beleg kommt zum Betrag dazu,
  höchstens bis zum Höchstbetrag der Regel. Ist der Posten schon genehmigt, reicht die Person den Beleg unter „Anderer
  Tag“ mit demselben Datum ein.
- **Ablehnen** braucht eine Begründung; die Person liest sie unter „Meine Entschädigung“.
- Solange niemand entschieden hat, zieht die Person die Angabe selbst zurück. Sie wird dann mit dem Beleg gelöscht.
- Fraktionssitzungen erkennt die Verwaltung zuerst an, dann übernimmt sie die Angaben dazu.

Stornierte Posten erscheinen nicht. Die Seite zeigt nur die eigenen Posten, auch wenn das Konto zusätzlich Zugang zum
Sitzungsdienst hat. Nach dem Mandatsende bleibt sie erreichbar, bis die Verknüpfung gelöst oder die Person anonymisiert
ist; wer danach noch eine Bescheinigung braucht, bekommt sie von der Verwaltung.

## Regeln

- Verknüpft wird **nur über die Einladung**. Eine gleiche E-Mail-Adresse allein verknüpft nichts.
- Je Mandant ist ein Konto höchstens eine Person. Mit mehreren Mandaten, etwa im Rat und im Kreistag, gehört dasselbe
  Konto in jedem Mandanten zu einer eigenen Person.
- Der Link gilt nicht mehr, wenn sich die Adresse der Person ändert, die Person inaktiv wird, die Einladung
  zurückgezogen oder erneut gesendet ist oder die einladende Person keinen Zugang mehr hat.
- Der Link ist signiert (HMAC-SHA256 über `SECRET_KEY`), die Datenbank enthält davon nichts.
- Einladen, erneut Senden, Zurückziehen, Verknüpfen und Lösen stehen im Prüfprotokoll der Person.
- Ladungen in Work: Ist eine Person verknüpft, bekommt nur dieses Konto ihre Ladungen. Ohne Verknüpfung gilt wie bisher
  die gleiche, bestätigte Adresse.
- Der Löschlauf löst die Verknüpfung, wenn er die Person anonymisiert, und löscht ihre Einladungen; das Konto selbst
  gehört der Person und bleibt. Die Auskunft nach Art. 15 DSGVO nennt Konto und Einladungen.

## Schnittstelle

`POST /api/mandari/v1/session/<mandant>/befehle/<befehl>/v1`, alle vier nur durch die Person selbst, nicht durch eine
Anwendung in ihrem Namen:

| Befehl | Wirkung |
|---|---|
| `session.mandate_account.invite` | bis zu 1.000 Personen einladen oder erneut einladen; die Quittung nennt Übergangene mit Grund. Vorher bestätigt sich die Person ([Bestätigung](../ACCOUNT_SECURITY.md)) |
| `session.mandate_account.withdraw` | offene Einladung zurückziehen |
| `session.mandate_account.accept` | Einladung mit dem Token aus dem Link annehmen |
| `session.mandate_account.unlink` | Verknüpfung lösen |
