# Rollen und Rechte: wer was darf

Stand: 2026-12-31 (Issue #775). Vorbereitet für docs.mandari.de unter `session/rollen-und-rechte/`. Code:
`mandari/apps/session/rechte/katalog.py` (die Rechte), `services/role_service.py` (Matrix), `befehle/rollen.py`,
`views/roles.py`. Warum es so gebaut ist, steht im
[ADR Rechte mit Geltungsbereich](../adr/20261003-rechte-mit-geltungsbereich.md).

Eine Rolle bündelt Rechte, und jede Person bekommt eine oder mehrere Rollen. Seit Version 0.16 besteht eine Rolle aus
einzelnen Rechten je Aufgabe statt aus breiten Häkchen: Wer lädt, muss keine Sitzung bearbeiten dürfen, und wer
Kontaktdaten sieht, sieht damit noch keine Bankdaten.

## Eine Rolle anlegen oder ändern

„Einstellungen › Benutzer und Rechte › Rollen und Rechte“ verlangt das Recht „Rollen verwalten und zuweisen“.

1. Namen eintragen, etwa „Kämmerei“, und beschreiben, wofür die Rolle da ist.
2. Rechte ankreuzen. Sie stehen nach Objekt geordnet: Sitzung, Tagesordnung, Vorlage, Antrag, Niederschrift und so
   weiter.
3. „Rolle speichern“. Zugewiesen wird die Rolle unter „Benutzer“.

„Administrator“ gibt alle Rechte unabhängig von der Matrix, bis auf die beiden Rechte am Prüfprotokoll. Die sieht nur,
wer sie ausdrücklich angekreuzt bekommt.

**Niemand vergibt mehr, als er selbst darf.** Rechte, die Sie nicht haben, sind gesperrt; hat eine Rolle solche Rechte,
behält sie sie beim Speichern. Administrator-Rollen und das Prüfprotokoll ändern nur Administratoren. Der letzte
Administrator-Zugang lässt sich weder entmachten noch löschen.

## Eine Rolle löschen

Eine zugewiesene Rolle lässt sich nicht löschen; ändern Sie zuerst die Zuweisungen. War die Rolle früher einmal
zugewiesen, deaktiviert mandari sie statt sie zu löschen. So bleibt nachvollziehbar, wer wann welche Rolle hatte. Eine
deaktivierte Rolle gibt keine Rechte und steht nirgends zur Auswahl; „Reaktivieren“ holt sie mit ihren Rechten zurück,
zugewiesen ist sie dann noch niemandem. Standardrollen bleiben immer erhalten.

## Beispiele für getrennte Aufgaben

| Aufgabe | Rechte | Was die Person damit nicht kann |
|---|---|---|
| Nur einladen | Sitzungen sehen, Zur Sitzung laden | Sitzung oder Tagesordnung ändern, absagen |
| Tagesordnung pflegen | Sitzungen sehen, Tagesordnung bearbeiten | Sitzung ändern, laden |
| Anträge verteilen | Anträge sehen, zuweisen | beantworten, Eingang bearbeiten |
| Sitzungsgeld prüfen, nicht anordnen | Sitzungsgeld erfassen, prüfen | anordnen, exportieren, Sätze ändern |
| Sätze pflegen | Sätze und Zahlungsempfänger verwalten | Positionen mit Namen und Beträgen sehen |
| Konten pflegen, ohne Rechte zu vergeben | Konten und Einladungen verwalten | Rollen zuweisen, auch nicht mit der Einladung |
| Schnittstellen betreuen | Schnittstellen und API-Schlüssel verwalten | übrige Einstellungen ändern |

Die Seiten der Sitzungsgelder öffnen sich mit jedem dieser Rechte. Sie zeigen nur die Schritte, die das eigene Recht
erlaubt.

Wer Rollen vergibt, Konten, Einstellungen oder Schnittstellen verwaltet oder das Prüfprotokoll liest, braucht einen
zweiten Faktor, auch wenn es nur eines dieser Rechte ist.

## Für ein Amt zuständig sein

Eine Rolle sagt, was jemand darf. Für welches Amt er mitzeichnet, Stellungnahmen abgibt und an Vorgänge erinnert wird,
sagt die Zuständigkeit. Es gibt zwei Wege:

- **Dauerhaft:** „Einstellungen › Benutzer und Rechte › Benutzer › Rollen und Ämter“, Amt wählen, „Zuordnen“. Dasselbe
  geht unter „Einstellungen › Vorlagen › Mitzeichnung“.
- **Befristet oder mit Anlass:** auf der Seite „Rechte mit Geltungsbereich“ der Person eine Rolle für das Amt zuweisen und
  „Zuständig für das Amt“ ankreuzen. Nach dem letzten Tag endet die Zuständigkeit von selbst. Dafür schaltet die
  Administration „Rechte mit Geltungsbereich“ ein.

Zuständig ist man für genau dieses Amt. Die Rechte einer Rolle für das Bauamt reichen auch in die Sachgebiete darunter,
deren Stellungnahme gibt aber das Sachgebiet selbst ab. Sich selbst macht niemand zuständig, außer Administratoren.

## Nach dem Update auf 0.16

Niemand gewinnt oder verliert ein Recht. mandari übersetzt jedes bisherige Häkchen in alle Einzelrechte, die es bisher
umfasst hat. Erst wenn Sie eine Rolle öffnen und einzelne Rechte abwählen, ändert sich etwas. Prüfen lohnt sich bei
Rollen, die bisher „Sitzungen bearbeiten“ oder „Einstellungen verwalten“ hatten; darin steckten am meisten verschiedene
Aufgaben.

## Schnittstelle und Protokoll

- `session.role.create` und `session.role.update` nehmen Einzelrechte in `rights` (`["sitzung.sehen", "sitzung.laden"]`).
  Die bisherige Angabe `permissions` mit Sammelrechten (`edit_meetings`) gilt weiter: Ein neu genanntes Sammelrecht gibt
  alle seine Einzelrechte, bei einem schon vergebenen bleibt die Auswahl, wie sie ist. Beides zugleich geht nicht.
- `session.role_assignment.create` nimmt `responsible` für die Zuständigkeit für ein Amt.
- `session.role.delete` antwortet mit `status`: `geloescht` oder `deaktiviert`.
- Jede Änderung steht mit erteilten und entzogenen Rechten im Prüfprotokoll. Das Ereignis `session.role.changed` meldet
  sie an angebundene Dienste, ohne Namen von Personen.

## Betrieb

- Die Migrationen `session.0110` und `session.0111` ergänzen Spalten. Das vorige Image läuft damit weiter: Es liest und schreibt die
  bisherigen Häkchen, und weichen sie von den gespeicherten Einzelrechten ab, gelten die Häkchen.
- Die Häkchen entfallen frühestens zwei Versionen später.
- Rechte je Körperschaft, Gremium oder Amt sowie befristete Rechte vergibt die Seite „Rechte mit Geltungsbereich“ je
  Person; ihren Schalter findet die Administration unter „Benutzer“.
