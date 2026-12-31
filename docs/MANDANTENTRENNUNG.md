# Mandantentrennung: Wie Organisationen getrennt bleiben

Alle Organisationen einer mandari-Instanz teilen sich Anwendung und Datenbank. Ratsdaten, Suche und Mehrfachmandate
leben von diesem gemeinsamen Bestand. Getrennt bleiben die Daten einer Fraktion oder Verwaltung deshalb nicht durch
eigene Server, sondern durch drei Wände (Issue #1883):

1. **Im Code:** Jede Ansicht lädt Objekte nur über die Organisation der Anfrage. Ein Prüflauf in der CI ruft jede
   Route mit Objekten einer fremden Organisation auf (diese Seite).
2. **In der Datenbank:** Row-Level Security und getrennte Datenbankrollen (#1884).
3. **In der Verschlüsselung:** ein Schlüssel je Organisation (#1695, [`KRYPTOKONZEPT.md`](KRYPTOKONZEPT.md)).

Diese Seite beschreibt die erste Wand: wie man eine Route richtig anlegt und wie der Prüflauf sie kontrolliert.

## Regeln für jede Route

| Regel | So | Nicht so |
|---|---|---|
| Objekte über die Organisation laden | `get_object_or_404(Motion, pk=pk, organization=self.organization)` oder über das Elternobjekt (`meeting.items.get(pk=…)`) | `Motion.objects.get(pk=pk)` und danach prüfen |
| Fremde und unbekannte Objekte gleich behandeln | 404 | 403 (verrät, dass es das Objekt gibt) |
| Listen, Suche, Export | Abfrage beginnt bei der Organisation (`organization=self.organization`) | alle Objekte laden und im Template filtern |
| Schreiben | erst das Objekt über die Organisation laden, dann den Befehl senden | Kennung aus dem Formular ungeprüft an den Befehl geben |
| Gemeinsame Daten (Ratsinformationen) | öffentlich und für alle gleich; was eine Organisation daran hängt (Notizen, Positionen), filtert nach ihr | Notizen über die Kennung des Ratsobjekts allein laden |

## Der Prüflauf

`scripts/smoke_mandantentrennung.py` läuft mit den Smoke-Tests in jeder CI:

```bash
python scripts/smoke_mandantentrennung.py [--bericht /tmp/trennung.txt]
```

1. **Daten:** Die Demo-Umgebung (`setup_demo_environment`) ist die Organisation B: Musterfraktion in Work,
   Stadtverwaltung Musterstadt in Session. Dazu kommt eine leere Organisation A. In beiden gibt es ein Konto mit
   allen Rechten (vereidigt, Administration).
2. **Routen:** Alle Routen unter `/work/<org_slug>/` und `/session/<tenant_slug>/`.
3. **Gegenprobe:** Für jeden Objektparameter (`<uuid:motion_id>`) sucht der Lauf ein Objekt aus B, mit dem das Konto
   von B die Route lesend erreicht. Die Antwort muss sich von einer Leerprobe mit einer Kennung unterscheiden, die es
   nicht gibt; sonst hängt die Antwort gar nicht vom Objekt ab. Reine Schreibrouten (`…/delete/`) übernehmen die
   Objekte der lesenden Route mit demselben Pfad bis zum letzten Objekt.
4. **Probe:** Das Konto von A ruft dieselbe Route mit den Objekten aus B auf, unter der eigenen Organisation und unter
   der von B, lesend (GET) und schreibend (leeres POST). Ein Fund ist:
   - eine Antwort, die eine Kennung eines Objekts aus B enthält (Inhalt oder Weiterleitung),
   - eine Schreibanweisung (`INSERT`, `UPDATE`, `DELETE`), die ein Objekt aus B nennt,
   - eine erfolgreiche Antwort (200, 302), die sich von der Leerprobe unterscheidet.
5. **Routen ohne Objektparameter** (Listen, Suche, Übersichten) ruft A ebenfalls auf; keine Antwort enthält eine
   Kennung aus B.

Lesende Anfragen laufen in einer Transaktion, die danach zurückgerollt wird. Schreibende Anfragen sendet nur A; eine
abgewiesene Anfrage ändert nichts.

Der Lauf meldet außerdem Antworten, die die Existenz eines fremden Objekts verraten (403 oder 400, wo die Leerprobe
404 liefert). Sie lassen den Lauf noch nicht scheitern; das Ziel ist überall 404.

## Neue Route

Meldet der Lauf `neue Route ohne Prüfung`, findet er kein passendes Objekt aus B. Dann, in dieser Reihenfolge:

1. **Parametername:** Der Name endet auf den Modellnamen (`motion_id` → `Motion`, `faction_meeting_id` →
   `FactionMeeting`). Passt er nicht, ordnet `ALIASE` im Skript ihn zu.
2. **Demo-Daten:** Die Demo hat kein Objekt dieser Art. Dann gehört eines in `setup_demo_environment` bzw.
   `setup_demo_work` oder `setup_demo_session`; davon profitieren auch Demo und Vorführung.
3. **Weitere Parameter:** Reicht ein gültiger Wert (Art eines Schreibens, Schritt im Ablauf), steht er in
   `FESTE_WERTE` oder für eine einzelne Route in `FESTE_WERTE_ROUTE`. Andere (Format, Token) kann der Lauf noch nicht
   befüllen.

Erst wenn nichts davon geht, kommt die Route in `scripts/smoke_mandantentrennung_offen.txt`, mit Begründung im Pull
Request. Die Liste soll nur kürzer werden: Wird eine Route dort prüfbar, meldet der Lauf das, und der Eintrag fällt
weg.

## Entzug wirkt sofort

Über HTTP gelten Rechte je Anfrage neu. Offene Seiten halten daneben Echtzeit-Verbindungen; auch dort endet der Zugriff
mit dem Entzug, nicht erst beim nächsten Seitenaufruf: aus der Organisation entfernt, Rolle entzogen oder geändert,
Konto oder Organisation gesperrt, Demo abgelaufen. Verbindungen, die einer Organisation gehören (gemeinsames Dokument,
Sitzungsvorbereitung, Notizen der laufenden Sitzung), werden getrennt; die Verbindung für Hinweise gehört dem Konto und
verliert nur die Themen dieser Organisation. Wie man eine neue Änderung an Rechten meldet:
[`ECHTZEIT.md`](ECHTZEIT.md#themen). Tests: `apps/work/tests/test_websocket_zugriff.py`,
`apps/session/tests/test_rechte_entzug.py`.

## Funde

Findet der Lauf ein Leck, steht es nicht in Issues, Pull Requests oder Commit-Nachrichten. Meldung und Behebung
laufen über [`SECURITY.md`](../SECURITY.md).

## Was noch folgt (Issue #1883)

- Schnittstellen (Ninja-API, OParl der Verwaltung, CalDAV), Echtzeit-Kanäle und der MCP-Server im selben Lauf
- eine zentrale Abfrage `Modell.objects.fuer_organisation(org)` und eine Prüfregel gegen ungefilterte Zugriffe per
  Kennung in Ansichten
