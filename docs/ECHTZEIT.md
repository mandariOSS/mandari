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
- **Keine Eingabe geht verloren.** Ein Bereich, in dem jemand tippt, ein Formular ungespeichert ändert oder einen Dialog
  offen hat, wartet mit dem Austausch.
- **Ausfall ist kein Fehler.** Fällt die Kanalschicht oder die Verbindung aus, verhalten sich die Seiten wie ohne
  Echtzeit; beim Wiederverbinden holen sie den Stand einmal nach.

## Bausteine

| Ort | Aufgabe |
|-----|---------|
| `apps/common/echtzeit/themen.py` | Themenarten anmelden (`registrieren`, `ich_bereich`), Themen prüfen (`erlaubte`), Gruppen der Kanalschicht |
| `apps/common/echtzeit/hinweise.py` | `melden`, `melden_ich`, `quelle`, `beobachten`, `verknuepfung`, Stand je Gruppe (`geaendert_seit`), Postausgang je Anfrage (`EchtzeitMiddleware`) |
| `apps/common/echtzeit/consumer.py` | WebSocket `ws/echtzeit/`: Abos prüfen, Lücke beim Abo schließen, Hinweise weitergeben |
| `frontend/js/echtzeit.ts` | Browser: Bereiche finden, abonnieren, nachladen |
| `apps/work/echtzeit.py` | Themen und Quellen in Work (Beispiel für Fachmodule) |
| `apps/session/echtzeit.py` | Themen und Quellen in Session (Sitzung, Vorlage) |

Die Plattform (`apps.common`) kennt keine Fachmodule. Jedes Fachmodul meldet in `AppConfig.ready` seine Arten und
Quellen an, und nur, wenn es eingeschaltet ist (Work: `module.aktiv(module.WORK)`, Session:
`module.aktiv(module.SESSION)`). Abgeschaltet gibt es keine Themen
dieser Art; die Hilfen des Moduls zum Melden tun dann nichts.

## Themen

Ein Thema ist `<art>.<uuid>` (`fraktionssitzung.<uuid>`) oder persönlich `ich.<bereich>` (`ich.benachrichtigungen`).
Bei persönlichen Themen nennt die Seite keine Kennung: Der Server bildet die Gruppe aus dem angemeldeten Konto. Eine
Seite kann sich so nie auf die Hinweise anderer Personen eintragen.

Eine Art meldet beim Anmelden eine Prüfung: Sie bekommt das Konto und alle angefragten Kennungen dieser Art und liefert
die erlaubten, mit wenigen Abfragen für alle. Die Prüfung entspricht dem Recht, die Seite zu sehen, und nutzt dieselbe
Auswahl wie die Seite: Mitgliedschaft und Recht allein reichen nicht, wenn die Seite private Einträge, Entwürfe oder
Einladungen filtert. Der Consumer prüft beim Abonnieren und erneut beim ersten Hinweis nach 60 Sekunden; dabei auch, ob
die Sitzung der Verbindung noch gilt und kein zweiter Faktor offen ist (wie die übrigen Consumer,
`apps/accounts/websocket.py`). Endet die Sitzung, schließt er, und der Hinweis geht nicht mehr hinaus.

**Entzug wirkt sofort:** Wird jemand aus einer Organisation entfernt, verliert eine Rolle oder wird die Organisation
gesperrt, meldet das Modul die betroffenen Konten mit `echtzeit.rechte_geaendert(konto_ids)`. Jede ihrer Verbindungen
prüft dann nach dem Commit Themen und Anwesenheit neu, ohne auf die 60 Sekunden zu warten; Themen anderer
Organisationen laufen weiter. Work meldet über die Signale in `apps/work/motions/freigaben.py` (sie erreichen auch
gemeinsam geöffnete Dokumente, die Sitzungsvorbereitung und die Notizen der laufenden Sitzung), Session über
`apps/session/rechte/entzug.py`. Wer Rechte mit `queryset.update()` nimmt, löst kein Signal aus und ruft
`rechte_geaendert` selbst auf.

```python
# apps/<modul>/echtzeit.py, aufgerufen aus AppConfig.ready (nur mit eingeschaltetem Modul)
from apps.common import echtzeit

def _pruefen(konto, kennungen):
    # Je Organisation die Auswahl der Seite (sichtbare Termine der Mitgliedschaft), nicht nur die Mitgliedschaft
    erlaubt = []
    for mitglied in Membership.objects.filter(user=konto, is_active=True, is_guest=False):
        if mitglied.has_permission("meetings.view"):
            erlaubt += termine.sichtbare(mitglied).filter(pk__in=kennungen).values_list("pk", flat=True)
    return erlaubt

def register():
    echtzeit.registrieren("termin", _pruefen)
    echtzeit.quelle(Termin, lambda termin: [echtzeit.thema("termin", termin.pk)])
```

`apps/work/echtzeit.py` bündelt das in `_sichtbar` (eine Abfrage je Organisation, in der das Konto Mitglied ist).

## Änderungen melden

- **Quellen:** `quelle(Modell, themen)` meldet bei jedem `post_save` und `post_delete`. Die Funktion liest nur Felder
  der Instanz (`meeting_id`, nicht `meeting`), damit kein zusätzlicher Abruf entsteht. `ignorieren=["last_seen"]`
  übergeht Speichervorgänge, die nur diese Felder ändern. `nur=["status"]` meldet nur Speichervorgänge, die eines dieser
  Felder nennen (`save(update_fields=…)`): Der Dokument-Editor speichert beim Tippen ständig, gemeldet wird nur der
  Statuswechsel. Fixtures (`raw`) melden nichts. Scheitert die Funktion, wird das protokolliert, und das Speichern läuft
  weiter.
- **Melder:** `beobachten(Modell, melder)` ruft statt einer Themenliste eine Funktion, die selbst meldet, etwa
  persönliche Bereiche der Beteiligten (`melden_ich`) oder Themen je Sichtbarkeit.
- **Verknüpfungen:** `ManyToManyField.add`, `remove` und `clear` lösen kein `post_save` aus.
  `verknuepfung(Modell, "feld", melder)` meldet sie, von beiden Seiten. `verknuepfte=` bekommt zusätzlich die
  Kennungen der Gegenseite, etwa Personen, die nach dem Lösen nicht mehr beteiligt sind und es sonst nicht erführen.
- **Selbst melden:** `QuerySet.update`, `bulk_create` und Löschen ohne Signale lösen nichts aus. Dort
  `echtzeit.melden(thema)` aufrufen, bei persönlichen Bereichen `echtzeit.melden_ich(konten, "benachrichtigungen")`.
- **Postausgang:** In einer HTTP-Anfrage sammelt die `EchtzeitMiddleware` alle Hinweise und sendet jeden einmal nach
  der Antwort, mit der Kennung des Tabs (Kopf `X-Echtzeit-Tab`, den `echtzeit.ts` an jede HTMX-Anfrage hängt;
  eigene `fetch`-Aufrufe nehmen ihn über `echtzeitKoepfe()` mit). Dieser Tab hat die Antwort schon und bekommt den
  Hinweis nicht.
- **Hintergrund:** Aufträge (`apps/events/task_runner.py`) und Läufe der Datendrehscheibe (`deliver_batch`) bündeln mit
  `echtzeit.gebuendelt()`: Der erste Hinweis geht sofort hinaus, weitere mit dem ersten Commit nach 2 Sekunden
  (`SAMMELN_HOECHSTENS`), was dann noch offen ist, am Ende, auch nach einer Ausnahme. Einen eigenen Zeitgeber gibt es
  nicht: Rechnet ein Auftrag nach einem Commit lange ohne weiteren, kommt das Gehaltene erst am Ende. Jedes Thema geht so einmal je
  Abstand hinaus statt je Commit; was zurückgerollt wurde, kommt nie an. Eigene Schleifen außerhalb dieser beiden
  Wege können `gebuendelt()` selbst setzen; in Consumern geht jeder Commit sofort hinaus.
- **Caches:** Wer neben dem Hinweis einen Cache verwirft (Zähler der Glocke), verwirft ihn nach dem Commit noch einmal
  (`transaction.on_commit`, vor dem Hinweis angemeldet). Sonst kann ein Abruf vor dem Commit den alten Stand wieder
  speichern, und die Seite bekäme ihn nach dem Hinweis erneut.

## Die Lücke zwischen Ausliefern und Abo

Zwischen dem Ausliefern einer Seite und ihrem Abo vergeht Zeit (Skripte laden, Verbindung aufbauen). Damit eine Änderung
in dieser Lücke nicht verloren geht:

- Jeder Versand merkt sich je Gruppe die Zeit im Cache (15 Minuten).
- `verbunden` nennt die Serverzeit. Die Seite rechnet damit ihre Ladezeit (Navigation oder ältester HTMX-Abruf seit dem
  letzten Abo) in Serverzeit um und schickt sie als `seit` mit dem Abo, eine Sekunde früher als Puffer.
- Für neu abonnierte Themen, die sich seitdem geändert haben, schickt der Consumer sofort `geaendert`. Ist `seit` älter
  als 15 Minuten, gelten alle als geändert. Scheitert das Eintragen der Gruppe eines neuen Themas (Kanalschicht), merkt
  sich der Consumer dessen `seit` und gleicht ab, sobald das Eintragen bei einer späteren Prüfung gelingt.
- Der Cache darf Einträge verdrängen (Valkey mit `allkeys-lru`). Eine Startmarke sagt, seit wann der Stand lückenlos ist.
  Fehlt sie (Cache geleert, neu gestartet, verdrängt), beginnt sie neu, und Seiten von davor gelten als geändert. Ein
  einzelner Stand aus den letzten Sekunden wird praktisch nie verdrängt: LRU verdrängt zuerst, was lange niemand
  angefasst hat.
- Nach einem Wiederverbinden schickt die Seite kein `seit`: Sie lädt dann ohnehin alle Bereiche einmal.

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

{# nur das Ereignis: Alpine-Komponente oder hx-trigger="echtzeit" lädt selbst (Glocke, Support-Verlauf) #}
<div x-data="workGlocke" data-echtzeit="ich.benachrichtigungen">
```

- Jeder Bereich mit `data-echtzeit-url` oder `data-echtzeit-seite` braucht eine `id`.
- Am Bereich keine `hx-*`-Attribute für das Nachladen setzen: Formulare darin würden sie erben. `echtzeit.ts` ruft
  `htmx.ajax` selbst auf.
- Teile antworten wie die Seite selbst. Passt der Teil nicht mehr zur offenen Seite (die Sitzung ist etwa beendet),
  antwortet er mit 204 und `HX-Trigger: echtzeit-veraltet`. Die Seite bietet dann „Neu laden“ an und lädt nie von
  selbst neu, damit keine Eingabe verloren geht.
- Ein Bereich wartet mit dem Austausch, solange
  - der Fokus in einem Eingabefeld darin liegt oder sichtbar per Tastatur (`:focus-visible`) auf einem Element darin;
    nach einem Mausklick ist der Fokus nicht sichtbar, dann tauscht der Bereich aus,
  - ein Dialog oder Popup darin offen ist (`<dialog open>`, `aria-haspopup` mit `aria-expanded="true"`; Aufklapper
    ohne Popup halten nicht an, ihr Zustand kommt vom Server oder liegt außerhalb),
  - ein `<details data-echtzeit-halt-offen>` darin aufgeklappt ist (etwa „Rückmeldung eintragen“),
  - ein Formular darin ungespeicherte Eingaben hat (POST-Formulare, solche mit `hx-post` und Such- oder
    Filterzeilen mit ausdrücklichem `method="get"`; nach dem Absenden,
    Zurücksetzen oder wenn die Eingaben wieder dem Stand der Seite entsprechen, gilt es als gespeichert),
  - er selbst, ein Vorfahr oder ein Element darin `data-echtzeit-halt` trägt (etwa beim Ziehen einer Karte).
- Aufklapper mit Zustand in Alpine halten über eine Bindung an, die das Attribut nur setzt, solange sie offen sind:
  `:data-echtzeit-halt="bearbeiten"` (an Cotton-Komponenten `::data-echtzeit-halt`, sonst wertet Cotton den Ausdruck
  aus). Größere Komponenten liefern einen Getter (`documentManager.echtzeitHalt`: Auswahl, offene Dialoge, Ziehen).
- Geprüft wird beim Planen und noch einmal unmittelbar vor dem Austausch (`htmx:beforeSwap`, auch für Teile mit
  `hx-swap-oob` und für jeden Bereich im Seitenmodus): Wer während des Abrufs zu tippen beginnt, verliert nichts. Bleibt
  ein mitgebrachter Teil stehen (offenes Menü im Kopf), ruft die Seite den Bereich erst wieder ab, wenn der Teil frei ist.
- Nach dem Austausch im Seitenmodus feuert `echtzeit:getauscht` am neuen Bereich. Komponenten, die außerhalb von HTMX
  Zustand halten (Aufgaben-Board, Sortieren der Tagesordnung in Session), richten sich daran neu ein.
- Scheitert ein Abruf (5xx, 429, Netz), versucht die Seite es bis zu fünfmal erneut, nach 2, 4, 8, 16 und 30 Sekunden,
  jeweils ±50 % gestreut.
- Gibt es die Ergebnisseite einer Liste im Seitenmodus nicht mehr (404, etwa `?state=draft&page=2`, nachdem ein
  Entwurf terminiert wurde), holt die Seite mit denselben Filtern die letzte Seite (`page=last`), sonst die erste,
  tauscht alle Bereiche der Seite gegen die der neuen Ergebnisseite und zieht danach die Adresse mit
  (`history.replaceState`). Ist dabei ein Bereich belegt (Eingabe, offenes Menü), bleiben Adresse und alle Bereiche, bis
  er frei ist; dann bestimmt der nächste Versuch die Ersatzseite neu.
- Nachladen setzt keinen Fokus und sagt nichts an (`htmx-setup.ts` erkennt den Kopf `X-Echtzeit`); Fehler beim
  Nachladen zeigen keine Meldung.
- Bereiche mit eigenem Live-Zustand (Notizen mit Yjs, Text im Dokument-Editor, Editor der Tagesordnung in der Planung)
  nicht markieren. Der Dokument-Editor hört nur auf das Ereignis und lädt Kommentare nach (`dokumentGeaendert`).

## Ressourcen

- Je Tab eine Verbindung. Daphne hält sie mit einem Ping alle 20 Sekunden; der Consumer belegt keine
  Datenbankverbindung (Prüfungen über `database_sync_to_async`, danach frei).
- Hinweise sammelt die Seite 150 ms und streut den Abruf über bis zu 500 ms; je Bereich höchstens ein Abruf alle 1,5 s.
  Eine Aktion vor 30 offenen Seiten erzeugt 30 kleine Abrufe über eine halbe Sekunde verteilt.
- Im Hintergrund ruft die Seite nichts ab und schließt die Verbindung nach 2 Minuten. Zurück im Vordergrund verbindet
  sie neu und lädt alle Bereiche einmal, gestreut über bis zu 3 Sekunden.
- Wiederverbinden nach 1, 2, 5, 10, 30 und 60 Sekunden, jeweils ±50 % gestreut. Ohne Anmeldung (4401) und bei zu
  vielen Nachrichten (4429, mehr als 30 je Minute) kein neuer Versuch; nach dem Ende der Sitzung (4440) einer.
- Die Glocke fragt ihren Zähler nur noch alle 30 Sekunden ab, solange keine Echtzeit-Verbindung besteht, der Stand des
  Datenexports ebenso alle 3 Sekunden und der Support-Verlauf alle 5 Sekunden.
- Der Zugriff auf nichtöffentliche Dokumente wird beim Nachladen höchstens alle 10 Minuten je Person und Dokument
  protokolliert (wie die Live-Kollaboration), sonst bei jedem Abruf.
- Die Rolle `web-public` (Bürgerportal) hat keine WebSocket-Routen. Dort fragt die Sitzungsseite eine
  Versionsadresse ab (Abschnitt „Bürgerportal“).

## Anwesenheit („Gerade hier“, Stufe 4)

Unter dem Titel einer Seite steht „Gerade hier: Anna Muster und Bert Beispiel“, solange andere aus derselben
Organisation bzw. demselben Mandanten die Seite offen haben. Hat jemand dort ungespeicherte Eingaben in einem Formular,
das man selbst auch gerade offen hat, steht über dem Formular „Anna Muster bearbeitet das gerade auch.“ Die Zeile
gibt es auf der Fraktionssitzung (vor, während und nach der Sitzung), dem Termin und in
Session auf Sitzung und Vorlage. Listen haben keine Anwesenheit; der Dokument-Editor zeigt
seine eigene aus der Live-Kollaboration.

- **Seite:** `{% include "partials/echtzeit_da.html" with art="gremiensitzung" schluessel=meeting.id %}` setzt eine
  verborgene Zeile mit `data-echtzeit-da` (und `data-echtzeit`, damit die Seite das Thema abonniert). `echtzeit.ts`
  meldet sich mit `{"type": "da", "raum": <thema>, "bearbeitet": [...]}` an, sobald das Thema abonniert ist, wenn
  sich die geänderten Formulare ändern (nach 1,5 s) und alle 25 Sekunden als Lebenszeichen; im Hintergrund mit
  `raum: null`. Höchstens eine Meldung je 3 Sekunden (`DA_ABSTAND_MS`): Schnelles Wechseln zwischen Fenstern bleibt so
  unter der Grenze von 30 Nachrichten je Minute. Formulare gehen nur als Prüfsumme hinaus: SHA-256 aus Thema und Schlüssel des Formulars
  (`data-echtzeit-formular`, sonst `id`, sonst `hx-post`/`hx-put`/`hx-patch` oder `action` zusammen mit `hx-vals` und
  den verborgenen Feldern ohne CSRF, Idempotenzschlüssel und `geladen_*`), 16 Zeichen. Formulare mit demselben Ziel
  (die Fraktionssitzung schickt fast alles an `faction_action`) unterscheiden sich so über ihre verborgenen Felder;
  wo das nicht reicht, bekommen sie einen festen `data-echtzeit-formular` (TOP hinzufügen öffentlich/nichtöffentlich,
  erneut terminieren in der
  Beratungsfolge, Termin bearbeiten). Die Zeile zeigt eine Liste nur für den Raum, in dem die Seite gerade ist (`raum`
  der Nachricht): Nach einem Wechsel erscheinen die Namen des alten Raums nicht mehr.
- **Server:** Der Consumer prüft, ob das Thema abonniert ist (dieselben Rechte wie für Hinweise, nach 60 Sekunden neu,
  auch wenn sich nur andere melden oder abmelden: Wer nichts mehr sehen darf, verlässt den Raum und antwortet niemandem),
  und bestimmt mit `themen.anwesenheitsgruppe` den Kreis. Den Kreis prüft er nach 60 Sekunden eigens neu; ein neues Abo
  der Seite ersetzt diese Prüfung nicht. Die Verbindungen eines Kreises tauschen Anzeigename und
  Prüfsummen über eine Gruppe der Kanalschicht aus: Wer kommt, ruft „hallo“, die anderen antworten ihm direkt (nur,
  wer in den letzten 70 Sekunden ein eigenes Lebenszeichen geschickt hat, und nur für den Rest dieser Frist); wer
  geht oder die Verbindung schließt, meldet sich ab; ohne Lebenszeichen gilt eine Verbindung nach 70 Sekunden als weg.
  Die Seite bekommt `{"type": "anwesend", "raum": ..., "personen": [{"name": ..., "bearbeitet": [...]}]}`, nur wenn
  sich etwas ändert, ohne das eigene Konto (auch nicht aus einem zweiten Tab), höchstens 20 Personen. Verliert die
  Verbindung den Raum (Recht, Kreis, Abo, Wechsel), bekommt die Seite vorher eine leere Liste.
- **Kreis:** In Work die Organisation des Objekts, wenn das Konto dort aktives Mitglied ohne Gaststatus ist; in
  Session der Mandant, wenn das Konto dort aktiv ist und seine Person dort nicht nur als Gast geführt wird (laufende
  Besetzungen in Gremien nur mit der Funktion „Gast“). Session verknüpft Konten und Personen noch nicht fest (#761):
  Person des Kontos ist wie beim Mitwirkungsverbot jede mit derselben E-Mail-Adresse oder der verknüpften OParl-Person
  (`visibility.personen_des_kontos`); mehr Treffer schränken mehr ein. Die Gruppe ist ein Hash aus Thema und Kreis.
  Gäste und Mitglieder anderer Organisationen (Einladung zu einem Termin, geteilte Inhalte) haben keinen Kreis: Sie
  erscheinen nicht und sehen niemanden, weil ihre Rechte die Mitglieder der Organisation sonst nirgends zeigen.
- **Daten:** nur der Anzeigename (Vor- und Nachname, sonst „Eine weitere Person“, nie die Adresse) und Prüfsummen;
  kein Inhalt, kein Formularname. Nichts wird gespeichert, weder in der Datenbank noch im Cache: Der Stand liegt in den
  offenen Verbindungen und verschwindet mit ihnen.
- **Ausfall:** Scheitert die Kanalschicht für die Anwesenheit, bleibt die Zeile leer; Hinweise und Seite arbeiten wie
  zuvor. Scheitert sie nach dem Betreten des Raums (Rundruf oder erneutes Eintragen beim Lebenszeichen), verlässt die
  Verbindung den Raum: Die Seite bekommt eine leere Liste, das nächste Lebenszeichen betritt den Raum neu. Scheitert
  sie beim (erneuten) Eintragen der Abos, bleibt die Verbindung offen: Die Abos folgen den Rechten, `abonniert` nennt
  nur eingetragene Themen, die Prüfung gilt als unvollständig und wiederholt sich mit der nächsten Nachricht der Seite;
  bis dahin keine Anwesenheit. Ohne Verbindung bleibt die Zeile verborgen.
- **Neue Art:** in `register()` `echtzeit.anwesenheit(ART, kreis)` mit einer Funktion `kreis(konto, kennung)`, die
  den Kreis oder `None` liefert, und die Zeile per `include` in den Kopf der Seite. Am Handy blendet die
  Fraktionssitzung die Zeile mit den übrigen Angaben unter dem Titel aus.
- **Tests:** `apps/common/tests/test_echtzeit_anwesenheit.py` (Kreis, Consumer: sehen sich, eigenes Konto, Gast und
  andere Organisation, nur abonniert, Abmelden, Frist, Ausfall der Kanalschicht, auch beim Rundruf nach dem Betreten,
  nachgeholter Abgleich nach gescheitertem Eintragen, Kreisprüfung trotz neuer Abos, Rechte beim Gehen anderer, leere
  Liste beim Raumverlust, keine erneuerte Frist über „hallo“), `apps/session/tests/test_echtzeit_anwesenheit.py`
  (Mandant, Gäste), die Kreise und Seiten in
  `apps/work/faction/tests/test_echtzeit_sitzung.py` und `apps/work/tests/test_echtzeit_alltag.py`, die Seite in
  `frontend/js/test/echtzeit.test.mjs`.

## Wo Echtzeit läuft

| Seite | Bereiche | Thema |
|-------|----------|-------|
| Laufende Fraktionssitzung | Anwesenheit mit Beschlussfähigkeit und Kopf, Tagesordnung | `fraktionssitzung.<uuid>` |
| Fraktionssitzung vor und nach der Sitzung (Einladung, Lesen, Protokoll) | Kopf, Hauptbereich (beim Protokoll nur, solange die Notizen nicht bearbeitbar sind), Nebenspalte | `fraktionssitzung.<uuid>` |
| Sitzungsliste der Fraktion | Kopfband, Liste (ohne Filter) | `fraktionssitzungen.<organisation>` |
| Aufgaben-Board | Board (Ziehen hält den Austausch an) | `aufgaben.<organisation>`, `ich.aufgaben` |
| Aufgaben-Panel | Panel mit Verlauf, Kommentaren, Checkliste | `aufgabe.<uuid>` |
| Termin | Hauptbereich, Nebenspalte (Teilnahmen); im Editor nur die Nebenspalte | `termin.<uuid>` |
| Terminumfrage | Hauptbereich mit Antworten, Nebenspalte | `terminumfrage.<uuid>` |
| Dokument-Editor | Kommentare; Freigaben, Status und Zugriff zeigen „Neu laden“ | `dokument.<uuid>` |
| Support-Ticket | Verlauf und Status | `support.<uuid>` |
| Datenschutz und Auslauf | Stand des Datenexports | `ich.datenexport` |
| Gesamtexport (Work, Session) | Stand des laufenden Exports | `gesamtexport.<organisation>`, `gesamtexport_session.<mandant>` |
| Dokumentenliste und Papierkorb | Kopfband, Ablage (Auswahl, offene Dialoge und Ziehen halten an) | `dokumente.<organisation>`, `ich.dokumente` |
| Mitglieder, Seite eines Mitglieds, Rollen | Kopfband, Inhalt | `mitglieder.<organisation>` |
| „Mit uns geteilt“ | ganze Seite (keine Themen für Gäste) | `geteilt.<organisation>`, `geteilt_partei.<partei>` (nur bestätigte Partei), `ich.geteilt` |
| Start | Kopf und „Nächste Sitzungen“ (mit Sitzungen aus dem RIS und Vorbereitungsstand); „Neu in Ihren Gremien“; „Für Sie“ | `fraktionssitzungen.<organisation>`, `vorbereitung.<organisation>`, `ris_sitzungen.<kommune>`; `ich.start`, `ich.aufgaben`, `ich.dokumente` |
| Sitzungsvorbereitung | geöffneter Reiter „Beratungsverlauf“ (Alpine hört auf das Ereignis und holt den Weg der Vorlage) | `ris_sitzungen.<kommune>` |
| Alle Work-Seiten | Glocke und Zähler | `ich.benachrichtigungen` |
| Session: Sitzungscockpit | ganzes Cockpit (Alpine hört auf das Ereignis und holt seinen Stand) | `gremiensitzung.<uuid>` |
| Session: Sitzung | Kopfband, Tagesordnung, Anwesenheit, Angaben, Niederschrift | `gremiensitzung.<uuid>` |
| Session: Sitzungsmappe (in der Sitzung) | die Mappe mit ihren Fassungen (eigene URL) | `sitzungsmappe.<uuid>` |
| Session: Sitzungen | Kopfband und Liste (neu), Liste mit Seitenzahlen (bisher); die Filter bleiben | `gremiensitzungen.<mandant>`, mit mandantenweitem NÖ-Recht auch `gremiensitzungen_noe.<mandant>` |
| Session: Vorlagen | wie Sitzungen | `vorlagen.<mandant>`, mit mandantenweitem NÖ-Recht auch `vorlagen_noe.<mandant>` |
| Session: Ladung und Rückmeldungen | Kopfband, Versand, Versandprotokoll; Kopfband und Rückmeldungen | `gremiensitzung.<uuid>` |
| Session: Vorlage | Kopfband, Inhalt (Beratungsfolge, Historie, Mitzeichnung, Anlagen, Fassungen) | `vorlage.<uuid>` |
| Bürgerportal: öffentliche Sitzung am Tag der Sitzung und während der Übertragung | Kopfzeile, Tagesordnung, Niederschrift und Übertragung | ohne Socket, Abschnitt „Bürgerportal“ |

Das Sitzungscockpit in Session fragt alle paar Sekunden selbst ab, solange keine Verbindung besteht oder der Server sein
Thema nicht angenommen hat (`echtzeitAbonniert`), aber nur, solange der Tab sichtbar ist.

Quellen:

- Fraktionssitzung: Sitzung, Teilnahme, TOP, Beschluss, Protokolleintrag und Anträge am TOP. Die Notizen eines TOPs
  laufen über das Mitschreiben (`apps/work/faction/live.py`) und lösen keinen Abruf aus.
- Aufgaben: Aufgabe, weitere Zuständige, Kommentar, Checkliste, Anhang, Freigabe und Aktivität.
- Termine: Termin, Teilnahme (auch Antworten per `QuerySet.update`), Umfrage, Vorschlag, Antworten und Gäste.
- Dokumente: Statuswechsel, Kommentare und Freigabeanfragen.
- Dokumentenliste: jedes Speichern eines Dokuments außer dem Tippen (`TIPPFELDER`), Themen, Mitarbeit, Checkliste,
  Freigabeanfragen, persönliche Freigaben, Ordner und deren Freigaben an Gäste. Organisationsweit nur, was alle
  Mitglieder sehen können; sonst die Beteiligten persönlich.
- Mitgliederverwaltung: Mitgliedschaft mit Rollen, einzelnen Rechten, Gremien und Fachgebieten, Einladung, Rolle mit
  ihren Rechten, Name und Adresse eines Kontos (nicht Anmeldung, Passwort, Einstellungen), Freigaben an Gäste.
- „Für Sie“: Freigabeanfragen (die gefragte Person), Einladungen zu Terminen und deren Antwort, Gefragte, Antworten
  und Abschluss einer Terminumfrage.
- Session, Sitzung: Sitzung, TOP, Anwesenheit, Störung, Niederschrift, Ladungsversand und Empfänger, gebündelt je
  Sitzung und Transaktion (`cockpit_service.notify_on_commit`); Briefe zur Post und Empfangsbestätigung im Portal
  (`QuerySet.update`) melden selbst.
- Session, Vorlage: Vorlage (auch die Bezugsvorlage einer Unternummer), Beratungsstationen, TOPs (auch die bisherige
  Vorlage, wenn ein TOP sie wechselt), Anlagen, Mitzeichnungen, Fassungen. Zeitstempel, OParl-Verknüpfung, erkannter
  Text, Zeiten und Stimmen aus dem Cockpit melden allein nichts.
- Session, Listen: jedes Speichern und Löschen einer Sitzung bzw. Vorlage außer Zeitstempeln (bei Sitzungen auch
  Unterbrechung, Fernzugang und interne Notizen), öffentliche in die öffentliche Liste, nichtöffentliche in die
  NÖ-Liste, beim Wechsel in beide.
- Session, Sitzungsmappe: Anfordern einer Fassung; Übernehmen, Fertigstellen und Scheitern im Hintergrund
  (`QuerySet.update`) melden selbst (`echtzeit.mappe_melden`).
- Start: Positionen zu TOPs (`vorbereitung`); Sitzungen, TOPs und Beratungen aus dem RIS über das Abonnement
  `work.echtzeit` der Datendrehscheibe (`ris.meeting.*`, `ris.agendaitem.changed`, `ris.consultation.changed`,
  zurückgezogene Sitzungen, TOPs und Beratungen). Nur öffentliche Ereignisse mit Kommune; die Kommune steht am
  Ereignis, der Lauf fragt nichts ab. Abonnieren dürfen Mitglieder mit `dashboard.view`, nur für Kommunen ihrer
  Organisation. Das RIS schreibt ohne Django-Signale, deshalb der Weg über das Journal.
- „Mit uns geteilt“: Freigaben an Organisationen, Personen, Koalitionen und Parteien (auch „Von uns geteilt“ der
  Eigentümerin), Koalitionen und ihre Mitglieder, Dokumente in geteilten Ordnern, Ordner selbst, Wechsel der
  Sichtbarkeit (auch zu privat, damit das Dokument dort verschwindet). Private und nichtöffentliche Dokumente melden
  nie an andere Organisationen; eine persönliche Freigabe nur der Person (`ich.geteilt`).
- Verschieben (Einzeln und Mehrfachauswahl): auch der bisherige Ordner (`ordner_verlassen`): Gäste mit Freigabe des
  Ordners, „Mit uns geteilt“ der Empfängerinnen (beides nicht für private Dokumente, die sie nie sehen), aus
  „Nichtöffentliche Vorgänge“ die Liste der Organisation. Die Mehrfachauswahl sammelt die Hinweise
  (`dokumente_gesammelt`): wenige Abfragen für alle Dokumente. Hinweise an die Dokumentenlisten laufen mit
  Sicherungspunkt (`_ohne_risiko`), auch beim einzelnen Speichern: Ein Datenbankfehler kostet nur den Hinweis.
- Umhängen eines Ordners: die Freigaben an Ordner der bisherigen und der neuen Kette von Vorfahren („Mit uns geteilt“
  und Gäste mit Freigabe eines dieser Ordner); den bisherigen übergeordneten Ordner merkt sich ein `pre_save`.
- Mitgliederverwaltung: zusätzlich der zweite Faktor eines Kontos (Einrichten, Abschalten, Löschen; nicht die
  Benutzung).

## Bürgerportal

Das Bürgerportal läuft in der eigenen Prozessrolle `web-public` (Issue #1593) ohne WebSockets. Den Live-Stand
öffentlicher Sitzungen holt die Sitzungsseite deshalb mit einem **Abruf mit Versionsprüfung**
(`insight_core/sitzung_stand.py`, `insight_core/views/sitzung_stand.py`, `frontend/js/sitzung-stand.ts`):

- `GET /insight/termine/<uuid>/stand/` antwortet mit `{"version": "…", "nachfragen": true}` und einem `ETag`. Nennt
  `If-None-Match` ihn schon, kommt 304 ohne Inhalt. Die Adresse trägt keine Inhalte und keine Zähler.
- `GET /insight/termine/<uuid>/stand/teile/` liefert die Bereiche `sitzung-kopfzeile` (Beginn, Ort, Status, gerade
  beratener Punkt), `sitzung-tagesordnung` (Punkte, Ergebnisse, Abstimmungen, Beschlüsse) und `sitzung-hinweise`
  (Niederschrift, Teilnahme der Öffentlichkeit mit Live-Übertragung) aus `pages/meetings/_stand_teile.html`. Die Seite
  tauscht sie über ihre Kennung aus. Es sind dieselben Bausteine wie beim Laden der Seite (`sitzung_teile_kontext`).
  Gerendert wird unter einer kurzen Sperre je Sitzung; wer sie nicht bekommt, erhält 503 und fragt nach 3 Sekunden
  erneut. Die Teile liegen unter der Version, die aus demselben Bestand berechnet ist, nicht unter der bis zu
  5 Sekunden alten aus dem Cache.
- Die Seite fragt nur, solange die Sitzung heute stattfindet oder übertragen wird (`nachfragen`: Tag der Sitzung in
  Ortszeit, sonst bis zwei Stunden nach dem Ende bzw. acht Stunden nach Beginn ohne Ende, also auch über
  Mitternacht; abgesagte nie). Sonst setzt der Server `data-sitzung-stand` gar nicht. Ohne JavaScript bleibt die Seite,
  wie sie war.
- Abruf alle 20 Sekunden ±25 %, nur bei sichtbarem Tab; zurück im Vordergrund einmal, gestreut über bis zu
  3 Sekunden. Fehler (Netz, 5xx, 429): 30 s, 1, 2, 5 Minuten, jeweils ±50 %, mindestens `Retry-After`. 404 (nicht
  mehr öffentlich) und 410 (Veröffentlichung zurückgenommen, Issue #618) beenden das Nachfragen, ebenso
  `nachfragen: false` nach dem letzten Austausch; 503 (Kommune vorübergehend abgeschaltet) wartet.
- Austausch wie bei der Echtzeit in Work: Ein Bereich mit Tastaturfokus, offenem Dialog oder ungespeicherter Eingabe
  wartet (`istBeschaeftigt`) und wird alle 3 Sekunden aus den schon geholten Teilen erneut versucht, ohne neuen
  Abruf. Aufgeklappte namentliche Stimmen bleiben aufgeklappt, kein Fokuswechsel, keine Ansage; den Fokus auf dem
  Titel der Stimmen und dem Verweis „Gerade beraten“ setzt HTMX über deren Kennung zurück. Den neuen Prüfwert
  übernimmt die Seite erst, wenn alle Bereiche getauscht sind.

**Nur Öffentliches.** Die Version ist ein Prüfwert über genau die öffentlichen Angaben, die die Bereiche zeigen: Name,
Zeit, Status, Absage und Ort der Sitzung, die öffentliche Niederschrift, den Stand der Übertragung und den gerade
beratenen Punkt, je öffentlichem Tagesordnungspunkt Nummer, Titel, Ergebnis, Abstimmung, Beschlusstext, Vorlagen und
Dateien. Sie liest nur den öffentlichen Bestand (Spiegel der Schnittstelle von Session, fremde RIS über den Ingestor);
was Session nicht veröffentlicht, steht dort gar nicht. Punkte, die die Quelle als nichtöffentlich angibt (Spalte
`public` oder Rohdaten), gelöschte und zurückgenommene Punkte zählen nicht mit, auch nicht als Anzahl. Ebenso wenig
zählen Zeitstempel und die laufende Nummer der Quelle (`order`): Beide ändern sich auch mit Nichtöffentlichem, Session
zählt `order` über alle Punkte durch. Gelöschte, zurückgenommene und nur als Termin veröffentlichte
nichtöffentliche Sitzungen (`mandari:nonPublic`) haben keine Version (404). Den gerade beratenen Punkt liefert die
Übertragung (`hub.live.selectors.live_verweis`, `top_id`); angezeigt wird er nur, wenn er öffentlich und sichtbar ist.

**Warum kein SSE.** Ein Ereignisstrom hielte je Zuschauer eine Verbindung in `web-public` offen (ein Prozess mit
begrenztem Pool) und bräuchte dort dieselbe Kanalschicht wie die WebSockets. Der Abruf ist zustandslos, geht durch jeden
Proxy, lässt sich zwischenspeichern und verteilt sich auf beliebig viele Prozesse. Dafür kommt eine Änderung erst nach
höchstens etwa 30 Sekunden an (Abstand plus Cache), für die Öffentlichkeit genug.

**Last.** Die `SitzungsStandMiddleware` beantwortet beide Adressen vor Sitzung und Anmeldung (wie die öffentlichen
Medien): kein Cookie, kein `Vary: Cookie`, keine Sitzung, die wegen `SESSION_SAVE_EVERY_REQUEST` bei jedem Abruf
zurückgeschrieben würde. Die Version hält der Cache (Valkey) 5 Sekunden, die Teile je Version 10 Minuten
(`Cache-Control: public, max-age=5`). Rechnung für 1.000 gleichzeitige Zuschauer einer Sitzung:

| | Menge |
|---|---|
| Abrufe der Versionsadresse | 1.000 / 20 s = 50 je Sekunde, fast alle 304 ohne Inhalt; je Abruf zwei Lesezugriffe auf den Cache, keine Datenbank |
| Datenbank | höchstens eine Neuberechnung je 5 s und Sitzung (sechs bis sieben kleine Abfragen), gleich wie viele zuschauen |
| Rechenzeit in `web-public` | geschätzt 2 bis 3 ms je Abruf, zusammen etwa 0,1 bis 0,15 Kerne |
| Je Änderung | 1.000 Abrufe der Teile, verteilt über 15 bis 25 Sekunden (etwa 50 je Sekunde), unter der Sperre einmal gerendert, sonst aus dem Cache; bei 40 Punkten etwa 8 KB komprimiert, zusammen rund 8 MB je Änderung |

Auf eigenen Hosts eines Portals (`PORTAL_HOSTS`) und im Wartungsmodus nehmen die Adressen den regulären Weg durch alle
Middlewares (gleiche Antworten, nur teurer).

### Bekannte Lücken

- Dokumentenliste: Die Reihenfolge nach „zuletzt geändert“ folgt beim Tippen erst mit der nächsten anderen Änderung.
  Verschiebt Code außerhalb der Befehle ein Dokument direkt (`save(update_fields=["folder"])`), erfährt es nur der
  neue Ordner. Der Eintrag „Mit uns geteilt“ in der Seitenleiste erscheint bei der ersten Freigabe erst nach dem
  Neuladen (die Dokumentenliste abonniert die Freigaben nicht, sonst lüde sie bei jeder Freigabe anderer mit).
- Session: Den Hinweis „Unterlagen geändert“ der Sitzungsmappe bildet sie nur neu, wenn sich eine Fassung ändert oder
  die Seite neu lädt (der Fingerabdruck ist teuer). Wer Nichtöffentliches nur in einzelnen Gremien sieht, bekommt keine
  Hinweise der NÖ-Listen (die Themen gelten mandantenweit); die öffentliche Liste lädt trotzdem nach. Die Sitzungsmappe
  meldet auch Bau und Wechsel der nichtöffentlichen Fassung über `sitzungsmappe.<uuid>`: Wer nur Öffentliches sieht,
  bekommt dann einen Hinweis ohne Inhalt und lädt seine eigene, unveränderte Mappe nach.
- „Mit uns geteilt“ bei Gästen: Gäste sehen die Seite nicht und bekommen keine Themen. Läuft eine Freigabe ab
  (`expires_at`), meldet das niemand; die Seite zeigt es beim nächsten Laden.
- Hintergrund: Massenanlagen (`bulk_create`) und `QuerySet.update` ohne eigenen Aufruf melden nichts.
- Bürgerportal (`web-public`): keine Echtzeit; ob dort Server-Sent Events oder Abfragen in Abständen kommen, ist noch
  offen.
- Wird eine organisationsweite Aufgabe privat, bleibt ihre Karte auf offenen Boards Unbeteiligter stehen, bis sie neu
  laden: Das Board der Organisation bekommt nur Hinweise zu organisationsweiten Aufgaben.
- `clear()` an einer Verknüpfung von der Gegenseite nennt die Betroffenen nicht und meldet nichts.
- Die Zahl der TOPs in der Sitzungsliste folgt erst mit der nächsten Änderung an der Sitzung selbst.
- Bürgerportal: Die übrigen Seiten des Portals (Listen, Kalender, Vorgänge) laden nicht nach. Auf eigenen Hosts eines
  Portals kostet jeder Abruf ein bis zwei Abfragen (regulärer Weg, siehe oben).

## Tests

- Plattform: `apps/common/tests/test_echtzeit.py` (Themen, Postausgang, Quellen, Stand, Consumer mit
  `WebsocketCommunicator`).
- Fraktionssitzung, Sitzungsliste und Glocke: `apps/work/faction/tests/test_echtzeit_sitzung.py`.
- Support, Datenexport, Aufgaben, Termine, Dokumente und Dokumentenliste: `apps/work/tests/test_echtzeit_alltag.py`.
- Mitgliederverwaltung und Start: `apps/work/tests/test_echtzeit_verwaltung.py`.
- Start mit RIS und Vorbereitung, „Mit uns geteilt“, Verschieben, zweiter Faktor und das Abonnement `work.echtzeit`:
  `apps/work/tests/test_echtzeit_luecken.py`.
- Session: `apps/session/tests/test_sitzungscockpit.py` (Cockpit, Sitzung, Ladung, Rückmeldungen),
  `apps/session/tests/test_echtzeit_vorlage.py` und `apps/session/tests/test_echtzeit_listen.py` (Listen,
  Sitzungsmappe).
- Bürgerportal: `insight_core/tests/test_sitzung_stand.py` (Version bei öffentlichen und nichtöffentlichen
  Änderungen, 304, nur öffentliche Sitzungen, aus dem Cache ohne Datenbank und Cookie, Teile unter frischer Version
  und Sperre, Prozessrolle `web-public`).
- Browser: `frontend/js/test/echtzeit.test.mjs` und `frontend/js/test/sitzung-stand.test.mjs`
  (`npm run test:echtzeit`).
- Für eigene Quellen: `django_capture_on_commit_callbacks(execute=True)` und `hinweise.senden` per `monkeypatch`
  ersetzen; in Tests mit `transaction=True` läuft der Postausgang wie im Betrieb.
