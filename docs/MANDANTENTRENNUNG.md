# Mandantentrennung: Wie Organisationen getrennt bleiben

Alle Organisationen einer mandari-Instanz teilen sich Anwendung und Datenbank. Ratsdaten, Suche und Mehrfachmandate
leben von diesem gemeinsamen Bestand. Getrennt bleiben die Daten einer Fraktion oder Verwaltung deshalb nicht durch
eigene Server, sondern durch drei Wände (Issue #1883):

1. **Im Code:** Jede Ansicht lädt Objekte nur über die Organisation der Anfrage. Ein Prüflauf in der CI ruft jede
   Route mit Objekten einer fremden Organisation auf (diese Seite).
2. **In der Datenbank:** Row-Level Security und getrennte Datenbankrollen (#1884).
3. **In der Verschlüsselung:** ein Schlüssel je Organisation (#1695, [`KRYPTOKONZEPT.md`](KRYPTOKONZEPT.md)).

Diese Seite beschreibt die erste Wand: wie man eine Route richtig anlegt und wie die Prüfläufe sie kontrollieren.

## Regeln für jede Route

| Regel | So | Nicht so |
|---|---|---|
| Objekte über die Organisation laden | `get_object_or_404(Motion, pk=pk, organization=self.organization)` oder über das Elternobjekt (`meeting.items.get(pk=…)`) | `Motion.objects.get(pk=pk)` und danach prüfen |
| Fremde und unbekannte Objekte gleich behandeln | 404 | 403 (verrät, dass es das Objekt gibt) |
| Listen, Suche, Export | Abfrage beginnt bei der Organisation (`organization=self.organization`) | alle Objekte laden und im Template filtern |
| Schreiben | erst das Objekt über die Organisation laden, dann den Befehl senden | Kennung aus dem Formular ungeprüft an den Befehl geben |
| Gemeinsame Daten (Ratsinformationen) | öffentlich und für alle gleich; was eine Organisation daran hängt (Notizen, Positionen), filtert nach ihr | Notizen über die Kennung des Ratsobjekts allein laden |

## Die Prüfläufe

Drei Prüfungen laufen in jeder CI. Zusammen erfassen sie jeden Weg, auf dem eine Anfrage ein Objekt nennen kann:

| Prüfung | Was sie abdeckt |
|---|---|
| `scripts/smoke_mandantentrennung.py` | jede Route unter `/work/<org_slug>/` und `/session/<tenant_slug>/` |
| `scripts/smoke_mandantentrennung_befehle.py` | jeden freigegebenen Befehl von Work und Session, wie ihn Schnittstelle, App und MCP-Server senden |
| `apps/common/tests/test_mandantentrennung_schnittstellen.py` | jede Route der Schnittstellen: Ninja-APIs, OParl der Verwaltung, CalDAV, Kalender- und Abo-Adressen |

```bash
python scripts/smoke_mandantentrennung.py [--bericht /tmp/trennung.txt] [--nur documents/ tasks/]
python scripts/smoke_mandantentrennung_befehle.py [--bericht /tmp/befehle.txt] [--nur work.task]
```

Die beiden Skripte arbeiten mit denselben Daten (`scripts/_trennung_aufbau.py`): Die Demo-Umgebung
(`setup_demo_environment`) ist die Organisation B, Musterfraktion in Work und Stadtverwaltung Musterstadt in Session.
Dazu kommt eine leere Organisation A. In beiden gibt es ein Konto mit allen Rechten (vereidigt, Administration). Was
die Demo nicht hat, baut `scripts/_trennung_objekte.py` als kleinstes gültiges Objekt von B. Jede Anfrage läuft in einer
Transaktion, die danach zurückgerollt wird.

### Routen

1. **Welches Objekt?** Eine Anfrage von B mit zufälligen Kennungen zeigt an ihren Datenbankabfragen, in welcher Tabelle
   die Ansicht einen Parameter sucht. Der Name des Parameters spielt keine Rolle.
2. **Gegenprobe:** Mit den Objekten aus B muss das Konto von B die Route erreichen, lesend, sonst schreibend (POST,
   DELETE), und eine andere Antwort bekommen als mit den zufälligen Kennungen. Ohne Gegenprobe wäre eine Absage an A
   nichts wert: Sie könnte an einer fehlenden Angabe liegen.
3. **Probe:** Das Konto von A ruft dieselbe Route mit den Objekten aus B auf, unter der eigenen Organisation und unter
   der von B, lesend und schreibend. Ein Fund ist:
   - eine Antwort, die eine Kennung eines Objekts aus B enthält (Inhalt oder Weiterleitung),
   - eine Schreibanweisung (`INSERT`, `UPDATE`, `DELETE`), die ein Objekt aus B nennt,
   - eine erfolgreiche Antwort (200, 302), die sich von der mit zufälligen Kennungen unterscheidet,
   - eine Absage, die sich davon unterscheidet (403 oder 400 statt 404): Sie verrät, dass es das Objekt gibt,
   - ein Serverfehler, denn er sagt nichts darüber, ob der Zugriff gesperrt ist.
4. **Routen ohne Objekt** (Listen, Suche, Übersichten) ruft A ebenfalls auf; keine Antwort enthält eine Kennung aus B.

### Befehle

Der Lauf nimmt die Beispiele aus dem Vertrag jedes Befehls, setzt Objekte aus B ein und sendet ihn als B (Gegenprobe),
als A in der eigenen Organisation und als A in der von B. Dazu tauscht er in einem gelungenen Befehl jedes Objekt einzeln
gegen eines der anderen Organisation: So fällt auch auf, wenn der Befehl das eigene Dokument prüft, aber nicht die
Person, der er es zuweist. Neue Befehle nimmt er von selbst auf.

### Schnittstellen

Die Tabelle `FAELLE` im Test nennt je Route den Zugang (Token, Anmeldung, Abo-Adresse) und das Objekt. Der Zugang von A
erreicht weder das Objekt von B noch dessen Organisation. Eine Route ohne Fall lässt `test_jede_route_hat_einen_fall`
scheitern.

## Neue Route

Meistens ist nichts zu tun: Der Lauf findet die Route und ihr Objekt selbst. Meldet er `Route ohne Prüfung`, fehlt ihm
eine Angabe. Die Meldung nennt die gefundenen Modelle und die Antworten auf seine Versuche. Alle Tabellen stehen oben in
`scripts/smoke_mandantentrennung.py`:

| Die Route … | Eintrag |
|---|---|
| hat einen Parameter ohne Objekt (Aktion, Format) | `WERTE`, für eine einzelne Route `WERTE_ROUTE` |
| bricht ohne Formulardaten oder Angaben in der Adresse ab, bevor sie das Objekt sucht | `INHALTE` |
| erwartet am Objekt mehr als die Pflichtfelder (Datei, Stand) | `VORGABEN` je Modell |
| braucht eine besondere Lage (geteiltes Dokument, versandte Ladung) | `FESTE_OBJEKTE` in `_besondere_objekte()` |
| kommt ohne Organisation aus (Link mit Token) | `AUSNAHMEN`, mit Begründung |

`AUSNAHMEN` ist die einzige Stelle, an der eine Route ungeprüft bleibt, und jeder Eintrag begründet das. Fällt die
Route weg, meldet der Lauf den überflüssigen Eintrag.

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

- Suche (Wort, Bedeutung, gemischt) und KI-Werkzeuge mit Daten zweier Organisationen
- eine zentrale Abfrage `Modell.objects.fuer_organisation(org)` und eine Prüfregel gegen ungefilterte Zugriffe per
  Kennung in Ansichten
