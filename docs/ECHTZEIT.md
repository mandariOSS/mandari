# Echtzeit-Aktualisierung der Oberfläche

Issue #1821. Offene Seiten zeigen Änderungen anderer, ohne dass jemand neu lädt: Ein WebSocket je Tab meldet
„Thema geändert“, die Seite lädt die betroffenen Bereiche per HTMX mit den eigenen Rechten nach.

## Grundsätze

- **Kein Inhalt über den Socket.** Der Server schickt nur `{"type": "geaendert", "thema": "…"}`. Was die Person sieht,
  rendert dieselbe View wie beim Laden der Seite, mit ihren Rechten. Nichtöffentliches braucht deshalb keine eigene
  Behandlung, und es gibt keine zweite Darstellung neben der Vorlage.
- **Eine Verbindung je Tab**, nur solange die Seite Live-Bereiche hat. Alle Bereiche teilen sie (Themen werden gebündelt
  abonniert).
- **Hinweise erst nach dem Commit.** Was zurückgerollt wird, meldet nichts.
- **Ausfall ist kein Fehler.** Fällt die Kanalschicht oder die Verbindung aus, verhalten sich die Seiten wie ohne
  Echtzeit; beim Wiederverbinden holen sie den Stand einmal nach.

## Bausteine

| Ort | Aufgabe |
|-----|---------|
| `apps/common/echtzeit/themen.py` | Themenarten anmelden (`registrieren`, `ich_bereich`), Themen prüfen (`erlaubte`), Gruppen der Kanalschicht |
| `apps/common/echtzeit/hinweise.py` | `melden`, `melden_ich`, `quelle`, Postausgang je Anfrage (`EchtzeitMiddleware`) |
| `apps/common/echtzeit/consumer.py` | WebSocket `ws/echtzeit/`: Abos prüfen, Hinweise weitergeben |
| `frontend/js/echtzeit.ts` | Browser: Bereiche finden, abonnieren, nachladen |
| `apps/work/echtzeit.py` | Themen und Quellen in Work (Beispiel für Fachmodule) |

Die Plattform (`apps.common`) kennt keine Fachmodule. Jedes Fachmodul meldet in `AppConfig.ready` seine Arten und
Quellen an.

## Themen

Ein Thema ist `<art>.<uuid>` (`fraktionssitzung.<uuid>`) oder persönlich `ich.<bereich>` (`ich.benachrichtigungen`).
Bei persönlichen Themen nennt die Seite keine Kennung: Der Server bildet die Gruppe aus dem angemeldeten Konto. Eine
Seite kann sich so nie auf die Hinweise anderer Personen eintragen.

Eine Art meldet beim Anmelden eine Prüfung: Sie bekommt das Konto und alle angefragten Kennungen dieser Art und liefert
die erlaubten, mit einer Abfrage für alle. Die Prüfung entspricht dem Recht, die Seite zu sehen. Der Consumer prüft beim
Abonnieren und erneut beim ersten Hinweis nach 60 Sekunden; dabei auch, ob die Sitzung der Verbindung noch gilt und kein
zweiter Faktor offen ist (wie die übrigen Consumer, `apps/accounts/websocket.py`).

```python
# apps/<modul>/echtzeit.py, aufgerufen aus AppConfig.ready
from apps.common import echtzeit

def _pruefen(konto, kennungen):
    return Termin.objects.filter(pk__in=kennungen, organization__memberships__user=konto).values_list("pk", flat=True)

def register():
    echtzeit.registrieren("termin", _pruefen)
    echtzeit.quelle(Termin, lambda termin: [echtzeit.thema("termin", termin.pk)])
```

## Änderungen melden

- **Quellen:** `quelle(Modell, themen)` meldet bei jedem `post_save` und `post_delete`. Die Funktion liest nur Felder
  der Instanz (`meeting_id`, nicht `meeting`), damit kein zusätzlicher Abruf entsteht. `ignorieren=["last_seen"]`
  übergeht Speichervorgänge, die nur diese Felder ändern. Fixtures (`raw`) melden nichts. Scheitert die Funktion, wird
  das protokolliert, und das Speichern läuft weiter.
- **Selbst melden:** `QuerySet.update`, `bulk_create` und Löschen ohne Signale lösen nichts aus. Dort
  `echtzeit.melden(thema)` aufrufen, bei persönlichen Bereichen `echtzeit.melden_ich(konten, "benachrichtigungen")`.
- **Postausgang:** In einer HTTP-Anfrage sammelt die `EchtzeitMiddleware` alle Hinweise und sendet jeden einmal nach
  der Antwort, mit der Kennung des Tabs (Kopf `X-Echtzeit-Tab`, den `echtzeit.ts` an jede HTMX-Anfrage hängt). Dieser
  Tab hat die Antwort schon und bekommt den Hinweis nicht. In Workern und Consumern geht jeder Commit sofort hinaus.

## Bereiche markieren

Ein Bereich trägt seine Themen und sagt, wie er sich auffrischt:

```django
{# Teil per HTMX nachladen (eigene URL, Austausch outerHTML) #}
<aside id="fs-anwesenheit" data-echtzeit="fraktionssitzung.{{ meeting.pk }}"
       data-echtzeit-url="{{ sitzung_urls.anwesenheit }}">

{# nur den Inhalt austauschen #}
<nav id="fs-tagesordnung" data-echtzeit="…" data-echtzeit-url="…" data-echtzeit-swap="innerHTML">

{# ohne eigene URL: die Seite einmal holen und jeden Bereich über seine id austauschen #}
<section id="fs-vb-haupt" data-echtzeit="…" data-echtzeit-seite="1">

{# nur das Ereignis: Alpine-Komponente lädt selbst (Glocke) #}
<div x-data="workGlocke" data-echtzeit="ich.benachrichtigungen">
```

- Jeder Bereich mit `data-echtzeit-url` oder `data-echtzeit-seite` braucht eine `id`.
- Am Bereich keine `hx-*`-Attribute für das Nachladen setzen: Formulare darin würden sie erben. `echtzeit.ts` ruft
  `htmx.ajax` selbst auf.
- Teile antworten wie die Seite selbst. Passt der Teil nicht mehr zur offenen Seite (die Sitzung ist etwa beendet),
  antwortet er mit 204 und `HX-Trigger: echtzeit-veraltet`. Die Seite bietet dann „Neu laden“ an und lädt nie von
  selbst neu, damit keine Eingabe verloren geht.
- Während jemand im Bereich tippt oder ein Dialog oder Menü darin offen ist, wartet der Austausch, bis der Fokus den
  Bereich verlässt.
- Nachladen setzt keinen Fokus und sagt nichts an (`htmx-setup.ts` erkennt den Kopf `X-Echtzeit`); Fehler beim
  Nachladen zeigen keine Meldung.
- Bereiche mit eigenem Live-Zustand (Notizen mit Yjs, Editor der Tagesordnung in der Planung) nicht markieren.

## Ressourcen

- Je Tab eine Verbindung. Daphne hält sie mit einem Ping alle 20 Sekunden; der Consumer belegt keine
  Datenbankverbindung (Prüfungen über `database_sync_to_async`, danach frei).
- Hinweise sammelt die Seite 150 ms und streut den Abruf über bis zu 500 ms; je Bereich höchstens ein Abruf alle 1,5 s.
  Eine Aktion vor 30 offenen Seiten erzeugt 30 kleine Abrufe über eine halbe Sekunde verteilt.
- Im Hintergrund ruft die Seite nichts ab und schließt die Verbindung nach 2 Minuten. Zurück im Vordergrund verbindet
  sie neu und lädt alle Bereiche einmal, gestreut über bis zu 3 Sekunden.
- Wiederverbinden nach 1, 2, 5, 10, 30 und 60 Sekunden, jeweils ±50 % gestreut. Ohne Anmeldung (4401) und bei zu
  vielen Nachrichten (4429, mehr als 30 je Minute) kein neuer Versuch; nach dem Ende der Sitzung (4440) einer.
- Die Glocke fragt ihren Zähler nur noch alle 30 Sekunden ab, solange keine Echtzeit-Verbindung besteht.
- Die Rolle `web-public` (Bürgerportal) hat keine WebSocket-Routen und damit auch keine Echtzeit.

## Wo Echtzeit läuft

| Seite | Bereiche | Thema |
|-------|----------|-------|
| Laufende Fraktionssitzung | Anwesenheit mit Beschlussfähigkeit und Kopf, Tagesordnung | `fraktionssitzung.<uuid>` |
| Fraktionssitzung vor und nach der Sitzung (Einladung, Lesen) | Kopf, Hauptbereich, Nebenspalte | `fraktionssitzung.<uuid>` |
| Alle Work-Seiten | Glocke und Zähler | `ich.benachrichtigungen` |

Quellen der Fraktionssitzung: Sitzung, Teilnahme, TOP, Beschluss und Protokolleintrag. Die Notizen eines TOPs laufen
über das Mitschreiben (`apps/work/faction/live.py`) und lösen keinen Abruf aus.

## Tests

- Plattform: `apps/common/tests/test_echtzeit.py` (Themen, Postausgang, Quellen, Consumer mit `WebsocketCommunicator`).
- Fraktionssitzung und Glocke: `apps/work/faction/tests/test_echtzeit_sitzung.py`.
- Für eigene Quellen: `django_capture_on_commit_callbacks(execute=True)` und `hinweise.senden` per `monkeypatch`
  ersetzen; in Tests mit `transaction=True` läuft der Postausgang wie im Betrieb.
