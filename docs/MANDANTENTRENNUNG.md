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
| Objekte über die Organisation laden | `hole_oder_404(Motion, self.organization, pk)` oder über das Elternobjekt (`meeting.items.get(pk=…)`) | `Motion.objects.get(pk=pk)` und danach prüfen |
| Fremde und unbekannte Objekte gleich behandeln | 404 | 403 (verrät, dass es das Objekt gibt) |
| Listen, Suche, Export | Abfrage beginnt bei der Organisation (`fuer_organisation(Task, self.organization)`) | alle Objekte laden und im Template filtern |
| Schreiben | erst das Objekt über die Organisation laden, dann den Befehl senden | Kennung aus dem Formular ungeprüft an den Befehl geben |
| Gemeinsame Daten (Ratsinformationen) | öffentlich und für alle gleich; was eine Organisation daran hängt (Notizen, Positionen), filtert nach ihr | Notizen über die Kennung des Ratsobjekts allein laden |

## Abfragen im Mandanten

`apps/common/mandanten.py` kennt zu jedem Modell den Weg zur Organisation oder Verwaltung und nimmt ihn aus den
Fremdschlüsseln (`SessionProtocolCorrection` → `protocol__meeting__tenant`):

```python
from apps.common.mandanten import fuer_organisation, hole_oder_404

fuer_organisation(Task, self.organization).filter(status="open")
hole_oder_404(SessionProtocolCorrection, self.tenant, correction_id, protocol__meeting=meeting)
```

`hole_oder_404` antwortet auf ein fremdes, ein unbekanntes und ein ungültiges Kennzeichen gleich. Beide nehmen auch eine
Abfrage (`Motion.objects.select_related("author")`). In Befehlen lädt `kontext.hole(…)` Objekte im Mandanten. Führen bei
einem neuen Modell zwei Wege hin (Teilnahme: Person und Termin), nennt es den richtigen als `mandanten_pfad`.

**Prüfregel:** `apps/common/tests/test_mandantenfilter.py` liest Ansichten, Schnittstellen, Befehle, Abfragen und
Echtzeit-Consumer und lässt keinen Zugriff zu, der ein Modell mit Organisation nur über die Kennung sucht. In Ordnung sind
Abfragen, die die Organisation oder ein Objekt aus ihr nennen, und Kennungen von einem schon geladenen Objekt oder aus der
Quittung eines Befehls. Geht es im Einzelfall nur ohne, steht der Grund an der Stelle:

```python
# mandant: Dokument einer anderen Organisation, über eine Freigabe; ``access_level`` prüft sie gleich darunter
motion = abfrage.filter(id=motion_id).first()
```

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
5. **Suche in eigenen Inhalten:** Für jede Art (Dokument, Aufgabe, Notiz) geht der Bestand von B durch die Rechteprüfung
   der Treffer: A sieht nichts davon. Wort-, Bedeutungs- und gemischte Suche mit zwei Organisationen prüft
   `apps/work/tests/test_suche_eigene_inhalte.py`. Die Vektorsuche über Ratsdaten und die KI-Werkzeuge kennen nur
   öffentliche Inhalte (`insight_search/tests/test_vektor_projektion.py`, `insight_ai/tests/test_chat_werkzeuge.py`).

### Befehle

Der Lauf nimmt die Beispiele aus dem Vertrag jedes Befehls, setzt Objekte aus B ein und sendet ihn als B (Gegenprobe),
als A in der eigenen Organisation und als A in der von B. Dazu tauscht er in einem gelungenen Befehl jedes Objekt einzeln
gegen eines der anderen Organisation, auch in Feldern, die das Beispiel leer lässt: So fällt auf, wenn der Befehl das
eigene Dokument prüft, aber nicht die Person, der er es zuweist. Ein Fund ist auch hier eine Absage, die verrät, dass es
das Objekt gibt, und jeder Serverfehler. Neue Befehle nimmt der Lauf von selbst auf.

### Schnittstellen

Die Tabelle `FAELLE` im Test nennt je Route den Zugang (Token, Anmeldung, Abo-Adresse) und das Objekt. Der Zugang von A
erreicht weder das Objekt von B noch dessen Organisation. Bei Listen nennt `zeigt` ein Objekt, das B dort findet: Eine
leere Liste bewiese nichts. Eine Route ohne Fall lässt `test_jede_route_hat_einen_fall`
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

## Was noch folgt

Die zweite Wand in der Datenbank: Row-Level Security und getrennte Datenbankrollen (#1884).
