# Datendrehscheibe: Zusagen, Erzeuger, Umstellung, Kennzahlen

## 1. Überblick

Implementierungsnotiz zum Epic #476. Die Datendrehscheibe verbindet die Module über Ereignisse und Befehle in
PostgreSQL (`apps/events`, `hub`). Die Entscheidungen stehen in den ADRs:
[Ereignistechnik in PostgreSQL](adr/20260929-ereignistechnik-postgres.md),
[Sequenzierer](adr/20260929-sequenzierer.md),
[Aufträge und Zeitpläne](adr/20260929-auftraege-und-zeitplaene.md),
[Ereignisverträge](adr/20260929-ereignisvertraege.md),
[Befehle synchron](adr/20260929-befehle-synchron.md),
[Kanonisches Modell](adr/20260929-kanonisches-modell.md),
[Schichtenmodell](adr/20260929-schichtenmodell.md),
[Adapter-Rahmen](adr/20260929-adapter-rahmen.md),
[Änderungsfeed](adr/20260929-aenderungsfeed-format.md),
[Fremdschlüssel auf den RIS-Bestand](adr/20260929-fremdschluessel-ris-bestand.md),
[Körperschaften im Mandanten](adr/20261002-koerperschaften-im-mandanten.md),
[API-first ohne Ausnahme](adr/20261128-api-first-ohne-ausnahme.md).
Welche Ereignisse und Befehle es gibt, steht im erzeugten [Ereigniskatalog](EREIGNISKATALOG.md), die Regeln für
Schemas in `mandari/hub/contracts/schemas/README.md`.

| Abschnitt | Inhalt |
|---|---|
| 1 | Überblick |
| 2 | Zusagen der Ereignistechnik und ihre Nachweise |
| 3 | Session als Erzeuger von Ereignissen |
| 4 | Umstellung eines bestehenden Weges auf ein Abonnement |
| 5 | Architektur-Kennzahlen |
| 6 | Einen Befehl anlegen (Befehlsschicht, eine View umstellen) |

## 2. Zusagen der Ereignistechnik und Nachweise

Die Ereignistechnik (`apps/events`) verspricht sechs Dinge. Diese Seite nennt je Zusage den Test, der
sie in jeder CI prüft, die gemessenen Werte und die Grenzen, ab denen eine Zusage nicht mehr gilt. Sie
ist Voraussetzung, bevor ein bestehender Weg auf die Datendrehscheibe umgeschaltet wird (Abschnitt 4.1,
Epic #483). Gemessen ist der Stand vom 4. Oktober 2026 (Issue #514).

### 2.1 Übersicht

| Zusage | Nachweis (Tests unter `mandari/apps/events/tests/`) | Ergebnis |
|---|---|---|
| **Verlustfreiheit** | `test_sequencer.py::test_zwanzig_parallele_transaktionen_ohne_luecke` (20 parallele Transaktionen, zufällige Commit-Reihenfolge, Langläufer), `test_sequencer.py::test_uebernahme_nach_ausfall_ohne_doppelte_nummern`, `test_absturz.py` (Worker-Prozess mitten im Batch abgeschossen) | kein Ereignis verloren, keine Nummer doppelt |
| **Doppelzustellung** | `test_absturz.py` (nach dem Absturz), `test_dispatch_nebenlaeufig.py::test_zwei_zusteller_ohne_lease_wirken_genau_einmal`, `test_zusagen.py::test_jedes_abonnement_hat_einen_doppelzustellungstest` | Sichten genau einmal; externe Effekte höchstens der Batch im Flug doppelt; jedes Abonnement hat einen Test, der jedes Ereignis zweimal zustellt |
| **Reihenfolge je Objekt** | `test_zusagen.py::test_verschachtelte_transaktionen_halten_die_reihenfolge_je_objekt`, `test_dispatch_nebenlaeufig.py::test_parallele_schreiber_mit_sequenzierer_und_fehlern_halten_die_reihenfolge_je_objekt`, `test_absturz.py` | Schreibreihenfolge auch mit Sicherungspunkten und über einen Absturz hinweg |
| **Latenz** p95 ≤ 5 s normal, ≤ 60 s bei Rückstau | `test_weckruf.py::test_latenz_vom_commit_bis_zur_sicht` (auch hinter PgBouncer), `test_last.py` | siehe Abschnitt 2.3 |
| **Durchsatz** ≥ 100 Ereignisse/s je Abonnement (Batch 200) | `test_last.py` (Rückstau abbauen) | siehe Abschnitt 2.3 |
| **Wiederanlauf** ≤ 60 s ohne Handarbeit | `test_absturz.py` | Zustellung nach 29 s wieder vollständig; neue Aufträge nach 3 s; ein unterbrochener Auftrag nach 45 bis 90 s (Abschnitt 2.2.2) |

Die Absturz- und Lasttests starten den Worker als **eigenen Prozess** (`tests/prozess.py`) und beenden
ihn hart (SIGKILL, wie ein OOM-Kill): Im selben Prozess ließe sich ein Absturz nicht nachstellen, ein
Faden lässt sich nicht hart beenden und seine Verbindung bliebe offen. Sie messen mit den Fristen des
Betriebs (Lease 30 s, Sperre eines Auftrags 60 s) und dauern deshalb je rund eine Minute.

### 2.2 Absturz

#### 2.2.1 Mitten im Batch (`test_absturz_mitten_im_batch_ohne_verlust_und_ohne_doppelte_sichteffekte`)

Ablauf: 600 Ereignisse über 40 Objekte, Worker mit Sequenzierer und Zustellung an zwei Abonnements
(Datenbank-Sicht und externer Effekt, Batch 50). Nach drei Batches halten beide Handler an, nachdem sie
ihre Effekte geschrieben haben und bevor der Cursor festgeschrieben ist; dann wird der Prozess
abgeschossen. Während er tot ist, kommen 100 weitere Ereignisse hinzu, und ein neuer Prozess startet
sofort (wie die Neustartregel des Containers).

Geprüft und gemessen (4. Oktober 2026, PostgreSQL 16):

- Unmittelbar nach dem Absturz enthält die Sicht genau die Ereignisse bis zu ihrem Cursor: Der offene
  Batch ist mit der Verbindung zurückgerollt.
- Der externe Effekt des offenen Batches besteht (50 Ereignisse jenseits des Cursors); genau diese
  werden nach dem Neustart noch einmal zugestellt.
- Nach dem Neustart: jedes der 700 Ereignisse genau einmal in der Sicht, mindestens einmal extern,
  doppelt nur der Batch im Flug, nichts geparkt, Reihenfolge je Objekt eingehalten.
- **Wiederanlauf 29,4 s** vom Absturz bis alles zugestellt ist. Er wird von der Lease bestimmt: Der
  abgeschossene Prozess gibt seine Leases (Sequenzierer und je Abonnement) nicht frei, sie laufen nach
  höchstens 30 s ab (`leases.LEASE_TTL`). Obergrenze damit rund 30 s plus ein Abfrageabstand.

#### 2.2.2 Mitten im Auftrag (`test_absturz_mitten_im_auftrag_wird_ohne_handarbeit_wiederholt`)

Ein Auftrag läuft, der Worker wird abgeschossen, ein neuer startet sofort; danach wird ein zweiter
Auftrag eingereiht.

- Der neue Auftrag läuft nach **3,3 s**: Die Warteschlange arbeitet sofort weiter.
- Der unterbrochene Auftrag läuft nach **75,8 s** erneut (zweiter Versuch, danach `erledigt`). Seine
  Sperre (`task_runner.LOCK_TTL`, 60 s, alle 15 s verlängert) muss erst ablaufen, freigegeben wird alle
  30 s (`MAINTENANCE_INTERVAL`). **Grenze: 45 bis 90 s** nach dem Absturz. Das ist gewollt: Eine
  kürzere Sperre würde einen Auftrag, dessen Prozess nur kurz hängt (Speicherbereinigung, langsame
  Datenbank), doppelt ausführen. Aufträge mit `max_attempts = 1` (etwa ein Sync) werden nach einem
  Absturz nicht wiederholt, sondern `tot`; der nächste Lauf holt sie nach.

### 2.3 Last (`test_last.py`)

Der Worker läuft als eigener Prozess mit Sequenzierer und Zustellung an zwei Abonnements, Batch 200:
eine Datenbank-Sicht (eine Zeile je Ereignis in der Transaktion der Zustellung) und ein externer Effekt
(eigene Verbindung). Geschrieben wird wie vom Ingestor: eine Transaktion je Objekt, mehrere Schreiber
gleichzeitig. Gemessen wird auf der Uhr der Datenbank vom Erfassen im Journal bis zum Effekt.

**Realistisches Volumen.** Seit dem 4. Oktober 2026 schreibt der Ingestor in Produktion ins Journal.
Ein Vollabgleich ohne Änderung schreibt nichts (nur echte Änderungen erzeugen Ereignisse); ein
nächtlicher Abgleich bringt einige hundert bis wenige tausend Ereignisse. Der schwerste Fall ist der
Erstabgleich einer großen Kommune, bei dem jedes Objekt neu ist: Die größte angebundene Kommune hat
rund 300 000 Objekte (Sitzungen, Vorlagen, Dateien, Tagesordnungspunkte, Beratungen). Diesen Fall
misst der Lauf mit 300 000 Ereignissen.

Gemessen am 4. Oktober 2026 auf einem Arbeitsplatzrechner (16 logische Kerne, PostgreSQL 16 im
Container ohne `fsync`, Testdatenbank), 300 000 Ereignisse, vier Schreiber:

| Phase | Kennzahl | `probe.sicht` (Datenbank-Sicht) | `probe.extern` (externer Effekt) | Zusage |
|---|---|---|---|---|
| Normalbetrieb (100 Ereignisse, alle 50 ms) | Latenz p50 / p95 / max | 0,05 / 0,14 / 0,30 s | 0,04 / 0,13 / 0,28 s | p95 ≤ 5 s |
| Vollabgleich (300 000, Schreiber mit 705/s) | Latenz p50 / p95 / max | 0,07 / 0,14 / 0,76 s | 0,06 / 0,12 / 0,58 s | p95 ≤ 60 s |
| Rückstau (300 000 auf einmal) | Abbau, Durchsatz | 79 s, **3 811/s** | 70 s, **4 296/s** | ≥ 100/s |
| | Rückstau, der in 60 s abgebaut ist | rund 229 000 | rund 258 000 | |

Das Journal wuchs um rund 460 bis 570 Bytes je Ereignis samt Indizes (je nach Lauf).

**Einordnung.**

- Der Worker hält mit den Schreibern Schritt: Auch der Erstabgleich der größten Kommune mit vier
  Schreibern ohne jede Wartezeit auf die Quelle erzeugt keinen nennenswerten Rückstau (p95 0,14 s). Im
  Betrieb bestimmt der Abruf bei der Quelle das Tempo, nicht die Datenbank.
- Die Zusage „≤ 60 s bei Rückstau“ hängt an der Größe des Rückstaus: Er wird mit rund 3 800 Ereignissen
  je Sekunde und Abonnement abgebaut. Ein Rückstau entsteht nur, wenn die Zustellung ruht (Worker
  gestoppt, Abonnement pausiert, Ziel nicht erreichbar); bis rund 200 000 Ereignisse ist er nach dem
  Fortsetzen innerhalb einer Minute abgebaut, darüber wächst die Latenz linear.
- Gemessen ist die Plattform: Lesen, Batch, Cursor, Parken, eine Zeile je Ereignis. Was ein Handler
  selbst kostet (der Suchindex baut je Objekt ein Dokument aus dem Bestand und schreibt es per
  Bulk-Anfrage), kommt hinzu und wird bei jeder Umstellung im Schattenbetrieb gemessen
  (Abschnitt 4).
- Die CI (4 vCPU, PostgreSQL mit `fsync`, Anwendung über PgBouncer) misst dasselbe mit 10 000
  Ereignissen bei jeder Änderung an der Ereignistechnik und schreibt die Werte in die Zusammenfassung
  des Jobs; die Prüfung scheitert, wenn eine Zusage verletzt ist.

### 2.4 Grenzwerte im Betrieb

| Kennzahl | Grenze | Alarm |
|---|---|---|
| Rückstand je Abonnement (`mandari_events_lag_seconds`, Alter des ältesten offenen Ereignisses) | unter 1 s im Betrieb; ein Rückstau von mehr als Durchsatz × 60 s (rund 200 000 Ereignisse) braucht länger als eine Minute | über 5 min (`docs/MONITORING.md`) |
| Sequenzierer-Stau (`mandari_events_sequencer_blocked_seconds`) | lange Schreibtransaktionen halten alle Abonnements auf | über 5 min |
| Wiederanlauf der Zustellung | ≤ Lease (30 s) plus Abfrageabstand | Push-Prüfung „Worker lebt“, `/health/worker/` |
| Wiederholung eines unterbrochenen Auftrags | 45 bis 90 s | `mandari_tasks_*` |
| Journal | rund 460 bis 570 Bytes je Ereignis samt Indizes | Aufbewahrung 90 Tage (ADR, Punkt 10) |

### 2.5 Wiederholen

```bash
cd mandari
# PostgreSQL nötig; mit SQLite werden die Tests übersprungen
DATABASE_URL=postgresql://…/mandari pytest apps/events/tests/test_absturz.py apps/events/tests/test_zusagen.py -s
# Lasttest mit 300 000 Ereignissen, Bericht als JSON
EVENTS_LAST_EREIGNISSE=300000 EVENTS_LAST_BERICHT=/tmp/last.json DATABASE_URL=… pytest apps/events/tests/test_last.py -s
```

In der CI läuft `test_zusagen.py` in jedem Testlauf. Absturz- und Lasttest messen Zeiten und laufen
deshalb nicht neben parallelen Testprozessen (deren offene Transaktionen halten den Sequenzierer
clusterweit auf), sondern im Job „Ereignistechnik hinter PgBouncer“ bei jeder Änderung an
`apps/events`, also über den Verbindungspooler (Standard: 10 000 Ereignisse). Der Lasttest schreibt
seine Zahlen in die Zusammenfassung des Jobs.

## 3. Session als Erzeuger

Etappe E4 der Datendrehscheibe (Epic #488): mandari Session meldet ihre
fachlichen Änderungen als Ereignisse `ris.*` im Journal der Ereignistechnik. Bürgerportal, Suche, Work
und der Änderungsfeed sollen daraus lesen statt aus Session-Tabellen und Signalketten.

Grundlagen: [Ereignistechnik](adr/20260929-ereignistechnik-postgres.md),
[Ereignisverträge](adr/20260929-ereignisvertraege.md),
[Kanonisches Modell](adr/20260929-kanonisches-modell.md),
[Körperschaften im Mandanten](adr/20261002-koerperschaften-im-mandanten.md).

### Umfang

| Stand | Bereich | Issue |
|---|---|---|
| umgesetzt | Sitzungen, Tagesordnung, Ladung | #533 |
| umgesetzt | Vorlagen, Beratungsfolge, Anlagen | #534 |
| umgesetzt | Abstimmung, Beschluss, Niederschrift, Rücknahme | #535 |
| umgesetzt | Körperschaft, Wahlperioden, Gremien, Personen, Mitgliedschaften | #860 |

### Aufbau

- **`apps/session/hub_events.py`** (Session): Schalter und Erfassung. Eine Fachfunktion legt
  `hub_events.track(tenant)` um ihre Änderung und nennt die betroffenen Objekte, **bevor** sie sie ändert
  (`tracked.meeting(...)`, `tracked.agenda(...)`, `tracked.paper(...)`, `tracked.file(...)`,
  `tracked.protocol(...)`, `tracked.invited(...)`; Stammdaten mit `tracked.body()`, `tracked.legislative_term(...)`,
  `tracked.organization(...)`, `tracked.person(...)`, `tracked.membership(...)`, `tracked.memberships(gremium)` und
  `tracked.master_data()` für alle Stammdaten des Mandanten). Mit einer Sitzung beobachtet `track` auch ihre Anlagen und die Beratungen in ihr, mit
  einer Tagesordnung die Anlagen und Beratungen ihrer Punkte, mit einer Vorlage ihre Beratungsfolge, Anlagen und
  die TOPs, auf denen sie steht; deren Sichtbarkeit hängt daran. Am Ende des Blocks liest
  `track` den Zustand erneut und schreibt die Ereignisse in derselben Transaktion.
- **`hub/ris/session_events.py`** (Drehscheibe): bildet aus Zustand vorher und nachher die Ereignisse und
  schreibt sie mit `publish()`. Die Verträge `ris.*` gehören der Drehscheibe (`x-owner: hub.ris`, die Übertragungen `ris.broadcast.*` `hub.live`); dieselben
  Typen erzeugt der Ingestor für fremde RIS. Die Drehscheibe importiert Session nicht.
- **Keine Signale.** Ereignisse entstehen nur in Fachfunktionen. Änderungen im Django-Admin oder per
  Shell melden nichts. Ausnahmen sind die Stammdaten der Körperschaft, die der Betrieb nur im Admin des Mandanten
  pflegt, und der Stammdaten-Import (`session_stammdaten_import`, Auslöser `system:stammdatenimport`).
- **Verschachtelung.** Ein `track` in einem anderen für denselben Mandanten schließt sich dem äußeren an;
  jedes Objekt wird einmal gemeldet (Sitzung anlegen mit Standard-TOPs: erst die Sitzung, dann die TOPs).
  Die Erfassung endet noch in ihrer Transaktion. Ein Rückruf nach dem Commit (`transaction.on_commit`), der
  selbst `track` aufruft, öffnet deshalb eine eigene Erfassung mit eigener Transaktion.
- **Gleichzeitige Änderungen.** `track` liest den Zustand davor ohne Sperre (außer wo die Fachfunktion selbst
  sperrt, etwa Sitzungscockpit und Erfassung). Ändern zwei Anfragen dasselbe Objekt gleichzeitig, können beide
  dieselbe Änderung melden. Verloren geht dabei keine. „Genau ein Ereignis je Änderung“ gilt also nur ohne
  Gleichzeitigkeit; Abnehmer verarbeiten Ereignisse ohnehin idempotent (Ereignistechnik, ADR).

### Schalter

| Wert | Wirkung |
|---|---|
| `aus` (Standard) | nichts; keine zusätzliche Abfrage, keine zusätzliche Transaktion |
| `schatten` | Ereignisse werden geschrieben und erreichen wie im aktiven Betrieb den Änderungsfeed und alle Abonnenten; „Schatten“ heißt beim Erzeuger nicht „unsichtbar“ (anders als bei einem Abonnement im Schatten, Abschnitt 4.2.1). Anders ist nur der Fehlerfall: Scheitert das Bilden oder Schreiben, bleibt die Änderung bestehen (eigener Sicherungspunkt); das Protokoll nennt Schritt, Fehlerklasse und Aufrufstellen, keine Inhalte. Für den Parallelbetrieb neben den bisherigen Wegen |
| `aktiv` | Änderung und Ereignisse sind atomar: Scheitert ein Ereignis, bleibt auch die Änderung aus |

- Installation: `SESSION_EVENTS` (`.env`, Compose reicht es an Anwendung und Worker durch).
- Mandant: Admin → Session-Mandant → „Ereignisse an die Datendrehscheibe“ (leer = wie die Installation).
  So lässt sich ein einzelner Mandant im Schatten betreiben, bevor die Installation umschaltet.
- Die Ereignisse brauchen den Sequenzierer (Dienst `worker`). Ist `SESSION_EVENTS` nicht `aus`, meldet
  `/health/` ohne Worker `degraded`. Wer nur einzelne Mandanten einschaltet, setzt
  `EVENTS_WORKER_REQUIRED=true`; der Admin weist beim Speichern eines solchen Mandanten darauf hin.

### Ereignisse je Fachfunktion (#533)

| Fachfunktion | Ereignisse |
|---|---|
| Sitzung anlegen (Formular, Jahresplanung) | `ris.meeting.scheduled`, danach je Standard-TOP `ris.agendaitem.changed` (`added`) |
| Sitzung bearbeiten, absagen | `ris.meeting.changed` mit den geänderten Feldern (`name`, `start`, `end`, `meetingState`, `cancelled`, `organization`, `location`, `mandari_meetingFormat`), bei Absage `cancelled: true` |
| Öffentlichkeit der Sitzung ändern | siehe Sichtbarkeit; die Tagesordnung folgt mit |
| TOP anlegen, bearbeiten, Ö/NÖ wechseln, absetzen, löschen, verschieben, Reihenfolge | `ris.agendaitem.changed` (`added`, `changed`, `withdrawn`, `deleted`), Rücknahmen als `ris.object.depublished`; neu nummerierte Punkte mit `changed: [number, order]` |
| TOP aus der Beratungsfolge terminieren, Tagesordnungsvorlage anwenden | wie TOP anlegen; ggf. `ris.meeting.changed` (`mandari_meetingFormat`) |
| Sitzungscockpit: eröffnen, schließen | `ris.meeting.changed` (`meetingState`) |
| Ladung, Nachtrag, Vertretungsanfrage versenden | `ris.meeting.invited` (nur `nichtoeffentlich`, Versandart, Kennung des Versandvorgangs; keine Empfänger) mit dem Versandvorgang, vor dem Versand der Mails |
| Erstladung | zusätzlich `ris.meeting.changed` (`meetingState`): Mit der Ladung ist die Tagesordnung veröffentlicht |

### Ereignisse je Fachfunktion (#534)

| Fachfunktion | Ereignisse |
|---|---|
| Vorlage anlegen (Formular, Unternummer, aus einem Antrag) | `ris.paper.created` (nur `nichtoeffentlich`; aus einem Antrag mit `submission`, der Kennung der Einreichung) |
| Freigabelauf: vorlegen, zurückweisen, Mitzeichnung zurückgewiesen | `ris.paper.changed` (`status`, nur `nichtoeffentlich`) |
| Freigeben (öffentliche Vorlage) | `ris.paper.released` (öffentlich, ohne Einreichung), dazu ihre öffentlichen Anlagen und Stationen als `added` |
| Vorlage bearbeiten, Fassung wiederherstellen | `ris.paper.changed`: öffentlich die Felder der Schnittstelle (`name`, `reference`, `date`, `paperType`, `originatorPerson`, `originatorOrganization`, `underDirectionOf`), intern `status`, `public`, `mainText`, `resolutionText` |
| Zurückziehen | `ris.paper.changed` (`status`, intern; die Vorlage bleibt veröffentlicht) |
| Zurück in den Entwurf, nichtöffentlich stellen | `ris.object.depublished` für Vorlage, Stationen und Anlagen (`zurueckgenommen` bzw. `nichtoeffentlich`), die Änderung intern |
| Station anlegen, ändern, verschieben, entfernen | `ris.consultation.changed` (`added`, `changed` mit `organization`, `meeting`, `agendaItem`, `role`, `authoritative`, `order`; `result` nur intern), entfernte öffentliche Station als `ris.object.depublished` |
| Station terminieren, weiterleiten | `ris.paper.changed` (`status`, intern), `ris.agendaitem.changed` (`added`), `ris.consultation.changed` (`scheduled` mit dem TOP) |
| Anlage hochladen, umbenennen, ersetzen | `ris.file.changed` (`added`, `renamed`, `replaced`) mit Vorlage, Sitzung bzw. TOP; öffentlich nur an veröffentlichten Objekten |
| Anlage nichtöffentlich stellen, löschen | `ris.object.depublished` (öffentliche Anlage) bzw. `ris.file.changed` (`removed`, `nichtoeffentlich`, Operation `delete`) |

Die öffentliche Fassung der Niederschrift ist keine Anlage in diesem Sinn; sie meldet #535.

Rücknahmen eingebetteter Objekte (`ris.object.depublished` für Tagesordnungspunkte, Stationen und Anlagen) nennen
das Objekt, in das sie eingebettet waren: `meeting` beim Tagesordnungspunkt, `paper` bei der Station, `paper`,
`meeting` und `agenda_item` bei der Anlage, jeweils nur, wenn es öffentlich war. Session löscht die Zeilen; so nennt
der Änderungsfeed auch das einbettende Objekt (#1229). Hängt eine öffentliche Anlage nicht mehr an einem öffentlichen
Objekt, an dem sie hing (neue Zugehörigkeit), nennt `ris.file.changed` es als `previous_paper`, `previous_meeting`
bzw. `previous_agenda_item`.

### Ereignisse je Fachfunktion (#535)

| Fachfunktion | Ereignisse |
|---|---|
| Abstimmung erfassen (Erfassung, Sitzungscockpit, Niederschrift bearbeiten) | `ris.voting.recorded` (Art und Ergebnis, nie Einzelstimmen) bei angenommen/abgelehnt, dazu `ris.resolution.adopted` (`changed: [result]`) |
| Nur Summen korrigiert | `ris.voting.recorded` |
| Vertagen, zurückziehen, zur Kenntnis nehmen | `ris.resolution.adopted` ohne Abstimmung |
| Ergebnis zurücknehmen (wieder offen bzw. ohne Abstimmung) | `ris.object.depublished` der Abstimmung (`zurueckgenommen`, nur wenn sie öffentlich war) und `ris.agendaitem.changed` (`result`) bzw. `ris.resolution.adopted` |
| TOP bzw. Sitzung nach der Abstimmung nichtöffentlich, TOP gelöscht | mit dem TOP auch seine Abstimmung als `ris.object.depublished` (`nichtoeffentlich` bzw. `quelle_geloescht`) |
| TOP mit Abstimmung wird veröffentlicht | mit dem TOP (`added`) `ris.voting.recorded` (öffentlich) |
| Beschlussnummern vergeben | `ris.resolution.adopted` (`changed: [resolutionNumber]`) |
| Beschlusskontrolle | `ris.resolution.implementation_changed` (öffentlich), wenn der Umsetzungsstand nach der Regel der Beschlussseiten im Bürgerportal öffentlich ist: Opt-in der Verwaltung (`SessionTenant.implementation_publish`) und am Beschluss, angenommen, nicht abgesetzt, öffentlicher TOP, Mandant veröffentlicht im Bürgerportal (`decision_tracking.is_publicly_visible`). Sonst `ris.agendaitem.changed` (`implementationStatus`, intern). Wird der Stand öffentlich (Freigabe, Annahme), ist er für die Öffentlichkeit neu; endet das bei weiter veröffentlichtem TOP, meldet `ris.agendaitem.changed` (`implementationStatus`, öffentlich), dass sie den TOP neu lesen soll |
| Niederschrift anlegen, zur Prüfung geben, zurückweisen | `ris.meeting.changed` (`protocol`, intern) |
| Niederschrift genehmigen | `ris.protocol.approved` (intern, `mode: follow_up`, mit `approved_in`, wenn die Genehmigungssitzung gewählt ist) |
| Niederschrift ohne Genehmigungsschritt veröffentlichen (aus der Prüfung) | `ris.protocol.approved` (intern, `mode: direct`), dazu `ris.protocol.published` |
| Öffentliche Fassung veröffentlichen, erneuern, nach einer Berichtigung neu erzeugen | `ris.protocol.published` (`published`, `renewed`, `corrected`) mit der Datei; eine ersetzte Fassung als `ris.object.depublished` |
| Öffentlichen Inhalt nach der Veröffentlichung ändern (TOP nichtöffentlich, Sitzung umbenannt …) | nach dem Commit erneuert `refresh_meeting` die Fassung in eigener Erfassung: `ris.protocol.published` (`renewed`) und `ris.object.depublished` der alten Datei |
| Veröffentlichung zurücknehmen (auch wenn die Sitzung nichtöffentlich wird) | `ris.object.depublished` der Datei (`zurueckgenommen`) und `ris.meeting.changed` (`resultsProtocol`) |
| Berichtigung übernehmen | wie Abstimmung und Beschluss für die berichtigten TOPs |
| Vorschlag eines Protokolldienstes übergeben, übernehmen, verwerfen (#1592) | je Vorschlag `ris.protocol.draft_proposed`, `ris.protocol.draft_accepted` bzw. `ris.protocol.draft_rejected` (Aggregat `Protocol`, nur Kennungen); `intern` bei öffentlichen TOPs öffentlicher Sitzungen, sonst `nichtoeffentlich` |
| Sitzungscockpit mit eingeschalteter Anbindung an einen Protokolldienst (#1592): öffentlichen TOP aufrufen, Pause, Ende der Pause | `ris.broadcast.agenda_item_started` (`origin: sitzungsleitung`), `ris.broadcast.paused`, `ris.broadcast.resumed` (Eigentümer `hub.live`, Aggregat `Broadcast`), nur bei freigeschalteter Schnittstelle und nur `oeffentlich`; der nichtöffentliche Teil ohne TOP |

### Ereignisse je Fachfunktion (#860)

Stammdaten unterteilt die Schnittstelle nicht in öffentlich und nichtöffentlich: Sie liefert sie alle aus, sobald
sie freigeschaltet ist. Die Ereignisse sind dann `oeffentlich`, vorher `nichtoeffentlich`. Die Nutzlast nennt nur
Kennungen und die Namen geänderter Felder, nie Namen, Kontakt- oder Bankdaten einer Person.

| Fachfunktion | Ereignisse |
|---|---|
| Gremium anlegen (Formular, Gremienvorlage einer Körperschaft) | `ris.organization.changed` (`added`) |
| Gremium bearbeiten | `ris.organization.changed` (`changed` mit `name`, `shortName`, `organizationType`, `classification`, `startDate`, `endDate`, `subOrganizationOf`) |
| Person anlegen | `ris.person.changed` (`added`) |
| Person bearbeiten, Datenschutz-Löschlauf | `ris.person.changed` (`changed` mit `name`, `familyName`, `givenName`, `formOfAddress`, `title`, `email`); `email` nur, wenn die Adresse veröffentlicht ist oder war |
| Besetzung anlegen, bearbeiten, beenden, Nachrücken | `ris.membership.changed` (`added`, `changed` mit `role`, `votingRight`, `startDate`, `endDate`), immer mit `person` und `organization` |
| Wahlperiode anlegen, bearbeiten | `ris.legislativeterm.changed` (`added`, `changed` mit `name`, `startDate`, `endDate`) |
| Wahlperiode löschen | `ris.object.depublished` (`quelle_geloescht`) |
| Periodenwechsel | `ris.legislativeterm.changed` für die alte und die neue Periode, `ris.membership.changed` für beendete und übernommene Besetzungen |
| Stammdaten-Import | je angelegtem oder geändertem Stammdatum wie oben |
| Lizenz der offenen Daten festlegen | `ris.body.changed` (`license`, `licenseValidSince`) |
| Körperschaft im Admin des Mandanten bearbeiten | `ris.body.changed` (`name`, `shortName`, `website`, `contactEmail`, `classification`, `ags`) |

Nicht gemeldet, weil das kanonische Modell es nicht kennt: Aktiv-Kennzeichen, Ausschussart, Sitzungsturnus,
Ladungsfrist, Sitzungsgeld, Vertretung, Abberufungsvermerk, Wahlperiode einer Besetzung, Nummer einer Wahlperiode,
Zustellweg, Widerspruch gegen Aufnahmen und alle geschützten Daten einer Person. Die eingebetteten Wahlperioden der
Körperschaft und die Mitgliedschaften einer Person melden eigene Ereignisse; der Änderungsfeed nennt das einbettende
Objekt mit. Freischaltung, Aktivieren und Deaktivieren des Mandanten melden wie bisher nichts. Gremien, Personen und
Mitgliedschaften löscht Session nicht; das geht nur im Admin und meldet nichts.

Die Abstimmung hat in Session keine eigene Adresse: Ihre Kennung bildet sich aus der Adresse des TOP mit dem
Zusatz `voting`; im Änderungsfeed erscheint sie am TOP. Ebenso die Niederschrift (`protocol`): Adresse der
Sitzung mit dem Zusatz `protocol`, nie die interne Kennung. Eine Niederschrift ohne öffentliche Fassung
(nichtöffentliche Sitzung, Schnittstelle nicht freigeschaltet) meldet nichts Öffentliches.

Umlaufbeschlüsse (`SessionCircularResolution`) melden noch nichts: `ris.resolution.adopted` verlangt einen
Tagesordnungspunkt und kann sie nicht ausdrücken. Dafür braucht es eine Erweiterung des Vertrags.

Nicht gemeldet, weil das kanonische Modell es nicht kennt: interne Notizen, Zugangsweg der
Zugeschalteten, Einladungstext, tatsächliche Zeiten im Sitzungsverlauf, Unterpunkt-Zuordnung,
Geheimhaltungsmerkmal, Frist, federführendes Amt, finanzielle Auswirkungen, Mitzeichnungen, Umlaufbeschlüsse (siehe
oben). Speichern ohne Änderung meldet nichts, ebenso eine ersetzte Anlage mit gleichem Inhalt. Umschalten am
Mandanten (Freischaltung, Veröffentlichung des Umsetzungsstands) meldet ebenfalls nichts.

### Kennungen und Hülle

- `aggregate_id` und alle Kennungen der Nutzlast sind kanonisch: `uuid5` über die Adresse des Objekts in
  der Session-Schnittstelle auf der festgeschriebenen Basis (`SessionUris.canonical_id`). Es sind dieselben
  Kennungen, die der RIS-Bestand für das gespiegelte Objekt führt.
- Mandant `session:<uuid>`, `body_id` die kanonische Kennung des Body der Schnittstelle (bis #758 einer je
  Mandant). Damit nennt der Änderungsfeed der Session-Schnittstelle und des Aggregators die Ereignisse.
- Ausnahme: `submission` in `ris.paper.created` ist die Kennung der Einreichung in Session (wie in `submission.*`).
- Auslöser ist das angemeldete Konto (`user:<uuid>`), nie ein Name; im Befehl
  `session_publish_protocols` `system:niederschriften` mit einer Korrelation für den ganzen Lauf.
- Ausnahme: `dispatch` in `ris.meeting.invited` ist die Kennung des Versandvorgangs in Session (kein
  Objekt des kanonischen Modells).
- Ausnahme: `proposal` in `ris.protocol.draft_*` ist die Kennung des Vorschlags in Session (wie in den Befehlen
  `session.minutes_draft.accept` und `.reject`), `source_document` die des Dokuments beim Protokolldienst. Die
  Übertragung (`broadcast`) des Cockpits bildet sich wie Abstimmung und Niederschrift aus der Adresse der Sitzung mit
  dem Zusatz `broadcast`.
- Für gebundene Dienste gibt es einen Ereignisfeed je Mandant (`hub/api/ereignisfeed.py`, erster Abnehmer der
  Protokolldienst: [PROTOKOLLDIENST.md](PROTOKOLLDIENST.md#ereignisfeed-sitzungen-aus-dem-feed-statt-abfrage)). Er gibt
  die Ereignisse selbst aus, nicht Objekte zum Nachlesen, mit denselben Cursorn, derselben Aufbewahrung und `410` wie
  der Änderungsfeed, aber in eigenem Abschnitt: öffentliche Ereignisse ausgewählter Typen und interne nur der eigens
  genannten Typen, nie Nichtöffentliches.

### Sichtbarkeit

- `oeffentlich` nur, was die Session-Schnittstelle nach der Änderung ausliefert, und nur mit deren
  Feldern. Von einer nichtöffentlichen Sitzung mit veröffentlichtem Termin sind das Name, Zeit, Status,
  Absage und Gremien. Ändert sich nur, was die Öffentlichkeit nicht sieht (etwa der Ort einer solchen
  Sitzung), geht das Ereignis nur an `nichtoeffentlich`; der Feed bleibt unverändert.
- Vor der Freischaltung der Schnittstelle (`SessionTenant.oparl_public_since`, #319) und bei deaktiviertem
  Mandanten liefert sie nichts aus: Alle Ereignisse sind dann `nichtoeffentlich`, auch die zu öffentlichen
  Sitzungen (Einführung, Testdaten, Schulung, Umstieg).
- Wird ein Objekt öffentlich, erscheint es öffentlichen Empfängern als neu (`ris.meeting.scheduled`,
  `added`).
- Endet die Veröffentlichung, meldet `ris.object.depublished` (Operation `delete`) die Rücknahme mit
  Grund `nichtoeffentlich`; mit der Sitzung auch ihr Ort und ihre öffentlichen TOPs. Die Änderung selbst
  geht als `nichtoeffentlich` an die übrigen Empfänger.
- Gelöscht: Öffentliches als `ris.object.depublished` (`quelle_geloescht`), Nichtöffentliches als
  `ris.agendaitem.changed` (`deleted`, nur `nichtoeffentlich`), wie beim Ingestor (`hub.ris.retraction`).
- Ein öffentliches Ereignis nennt keine Kennung eines nichtöffentlichen Objekts, etwa die Vorlage eines
  TOP nur, solange sie veröffentlicht ist, und von einer Station in einer nichtöffentlichen Sitzung weder
  Gremium noch Sitzung (wie die Schnittstelle: öffentlich bleibt nur, dass die Vorlage dort beraten wird).
- Eine Vorlage ist veröffentlicht, wenn sie öffentlich und freigegeben ist; ihre Stationen sind es mit ihr,
  ihre Anlagen, wenn sie selbst öffentlich sind.
- `order` einer Station ist öffentlich, obwohl das Objekt der Beratung das Feld nicht nennt: Die Vorlage
  bettet ihre Beratungsfolge in dieser Reihenfolge ein (`SessionMapping.paper`). Eine verschobene Station
  ändert also, was die Schnittstelle ausliefert.

### Freischaltung der Schnittstelle

Die Freischaltung selbst meldet nichts. Öffentliche Abnehmer steigen danach über den Snapshot der
Session-Schnittstelle ein (`…/api/oparl/body/kommparl/snapshot/`, mit Cursor für den Feed; die ältere Adresse
`…/api/oparl/body/snapshot/` ist abgekündigt). Ereignisse von vorher sind
`nichtoeffentlich` und erscheinen im öffentlichen Feed nicht. Auch die Rücknahme der Freischaltung meldet
nichts; die Schnittstelle samt Feed antwortet dann wieder mit 404 (möglich nur, solange der Mandant nicht im
Bürgerportal veröffentlicht).

### Übergang

Bis der RIS-Projektor den Spiegel ablöst (#488), gleicht der Ingestor die Session-Schnittstelle weiter ab
und meldet mit `INGESTOR_EVENTS_ENABLED` dieselben Objekte unter dem Mandanten `source:<uuid>`. Der
Änderungsfeed nennt ein Objekt dann zweimal (sofort aus Session, später aus dem Abgleich). Das ist für
Abnehmer unschädlich: Einträge sind Hinweise zum Nachlesen, `upsert` und `delete` sind idempotent.
Wer das vermeiden will, nimmt die Quelle des Mandanten mit `sync_config["events_enabled"] = false` von
den Ereignissen des Ingestors aus, sobald Session `aktiv` meldet.

### Reihenfolge

Innerhalb einer Änderung: Stammdaten (Körperschaft, Wahlperioden, Gremien, Personen, Mitgliedschaften),
Sitzungen, Vorlagen, Tagesordnungspunkte in der Reihenfolge der Tagesordnung,
Beratungen je Vorlage in der Reihenfolge der Stationen, Anlagen, dann ausdrücklich gemeldete Vorgänge
(Ladung). Der Sequenzierer übernimmt die Reihenfolge des Schreibens.

### Tests der Session-Ereignisse

- `apps/session/tests/test_drehscheibe_sitzungen.py`: je Fachfunktion, Schalter, Sichtbarkeit, Reihenfolge,
  Schattenbetrieb und Atomarität, Ankunft im Änderungsfeed der Session-Schnittstelle.
- `apps/session/tests/test_drehscheibe_vorlagen.py`: Vorlagen, Freigabelauf, Rücknahme samt Stationen und
  Anlagen, Antrag, Beratungsfolge, Terminieren, Anlagen.
- `apps/session/tests/test_drehscheibe_beschluesse.py`: Abstimmung, Vertagung, Rücknahme eines Ergebnisses,
  nichtöffentliche TOPs, Beschlussnummer, Beschlusskontrolle, Niederschrift vom Entwurf bis zur Rücknahme.
- `apps/session/tests/test_drehscheibe_stammdaten.py`: Gremien, Personen ohne geschützte Daten, Besetzungen,
  Wahlperioden, Periodenwechsel, Lizenz und Körperschaft im Admin.
- `hub/ris/tests/test_session_events.py`: Übergänge der Sichtbarkeit ohne Datenbank.
- Jedes Ereignis prüft `publish()` in Tests gegen seinen Vertrag (`EVENTS_VALIDATE_CONTRACTS`).

## 4. Umstellung eines Weges

Jeder bestehende Weg, der auf ein Abonnement der Drehscheibe umzieht (Suchindex, Benachrichtigungen,
Änderungsfeed, Adapter …), folgt demselben Ablauf in vier Phasen: **Schatten → Vergleich → Umschalten →
Aufräumen**. Jede Phase ist umkehrbar, bis der alte Weg im Folge-Release entfernt wird.

**So wird die Liste benutzt:** Das Issue der Umstellung bekommt eine Kopie von Abschnitt 4.2 als
Kommentar; abgehakt wird dort, mit Datum und Beleg (Ausgabe des Vergleichs, Kennzahl, PR). Eine Phase
beginnt erst, wenn die vorige vollständig abgehakt ist. Trifft ein Abbruchkriterium (Abschnitt 4.3) zu,
gilt der Rückfall der jeweiligen Phase, und die Umstellung beginnt wieder mit der Phase, in der der
Fehler lag.

**Kennzahlen:** Mit dem Aufräumen jeder Umstellung (Abschnitt 4.2.5) und nach Abschluss jeder Etappe des
Epics #476 werden die Architektur-Kennzahlen neu erhoben und in Abschnitt 5 fortgeschrieben (#569). So zeigt der Verlauf, ob
eine Umstellung die Kopplung tatsächlich gesenkt hat.

### 4.1 Einmalige Voraussetzungen (E1-Gate, Epic #483)

Gelten für alle Umstellungen; erst danach wird zum ersten Mal ein Weg umgeschaltet. Erfüllt seit dem 4. Oktober 2026:

- Zusagen der Ereignistechnik nachgewiesen: Absturz, Doppelzustellung, Reihenfolge, Latenz, Durchsatz,
  Wiederanlauf (Abschnitt 2, #514)
- Sicherung umfasst Journal und Aufträge, Wiederherstellung mit Anheben der Folgenummer und Nachspielen erprobt
  (`docs/BACKUP.md`, Abschnitt „Journal und Aufträge“, #573)
- Überwachung: Rückstand je Abonnement, tote Ereignisse, Sequenzierer-Stau mit Alarm; Worker-Prüfung auf der
  Statusseite; Admin-Seite für Abonnements (mit Nachspielen), geparkte Ereignisse und Worker
  (`docs/MONITORING.md`, #510)

Je Umstellung bleibt zu prüfen, ob die Erzeuger der benötigten Ereignisse in Produktion laufen und ihre Verträge
abdecken, was der neue Weg braucht: Der Ingestor meldet seit dem 4. Oktober 2026, Session je Mandant nach dem
Schalter `SESSION_EVENTS` (Abschnitt 3).

### 4.2 Checkliste je Umstellung

#### 4.2.1 Vorbereitung

- [ ] Issue der Umstellung: alter Weg (Code, Auslöser), neues Abonnement (Name, Typmuster, Batch,
      Warteschlange, `transactional`), Schalter, Verantwortliche
- [ ] Alter Weg per Einstellung abschaltbar, ohne Deploy umkehrbar
- [ ] Abonnement schreibt im Schattenbetrieb nur in ein Schattenziel (`delivery.shadow`) oder zählt nur, was es
      täte (wenn es keinen alten Weg zum Vergleichen gibt, etwa `benachrichtigung` oder die Nachfolger der
      Texterkennung), ist idempotent und hat einen Doppelzustellungstest (Eintrag in `DOPPELZUSTELLUNG`,
      `apps/events/tests/test_zusagen.py`)
- [ ] Vergleichswerkzeug alter gegen neuen Weg: Zahl der Objekte, fehlende, überzählige, Stichprobe mit
      abweichenden Feldern
- [ ] Bekannte Lücken (Ereignisse, die der neue Weg noch nicht sieht) aufgelistet, je Lücke behoben oder
      mit Entscheidung im Issue
- [ ] Last abgeschätzt: Ereignisse je Tag und Vollabgleich × Kosten je Ereignis, Speicher des
      Schattenziels, Wirkung auf den Worker (Speichergrenze 1 GB)
- [ ] Rückfall je Phase beschrieben (Schalter, Befehle)

#### 4.2.2 Schatten

- [ ] Schalter auf Schatten, Deploy; Abonnement steht in `events_subscription` im Zustand `schatten`
- [ ] Schattenziel einmal aus dem Bestand gebaut (Vollbau), Zeitpunkt notiert
- [ ] Nach 24 h: Rückstand unter 5 min (außer im nächtlichen Vollabgleich), keine toten Ereignisse,
      Worker ohne Neustart durch die Speichergrenze

#### 4.2.3 Vergleich (mindestens 7, besser 14 Tage)

- [ ] Zeitraum enthält mindestens einen nächtlichen Vollabgleich und einen Werktag mit Sitzungen
- [ ] Vergleich täglich (oder nach jedem Vollabgleich) ausgeführt, Ausgabe im Issue
- [ ] Jede Abweichung erklärt (zeitlicher Versatz, bekannte Lücke mit Entscheidung) oder behoben;
      am Ende **keine unerklärte Abweichung**
- [ ] Rückfall geprobt: Schattenziel verworfen und neu gebaut, ohne dass der alte Weg es merkt

#### 4.2.4 Umschalten mit Rückfallprobe

- [ ] Zeitfenster ohne Sitzungen und ohne Vollabgleich, angekündigt im Issue
- [ ] Ziel einmal aus dem Bestand gebaut, Schalter auf aktiv, alter Weg per Einstellung aus
- [ ] Prüfung nach 1 h und nach 24 h: Funktion von außen (Stichprobe), Rückstand, tote Ereignisse
- [ ] **Rückfallprobe** innerhalb der ersten Woche: Schalter zurück, alter Weg an, Funktion geprüft,
      wieder umgeschaltet; Dauer und Ergebnis im Issue
- [ ] 7 Tage aktiv ohne Abbruchkriterium

#### 4.2.5 Aufräumen (Folge-Release)

- [ ] Alter Weg entfernt (Code, Signale, Befehle, Schalter des alten Weges), Schattenziel gelöscht
- [ ] Doku und Nachtrag im ADR, CHANGELOG (Rubrik „Entfernt“)
- [ ] Architektur-Kennzahlen neu erhoben (`python scripts/architektur_kennzahlen.py`) und in Abschnitt 5
      fortgeschrieben (Tabelle, Verlaufszeile, K8 aus dem Monitoring; Abschnitt 5.4, #569); die Verlaufszeile
      steht als Beleg im Issue der Umstellung
- [ ] Issue geschlossen, Erkenntnisse für die nächste Umstellung hier ergänzt

### 4.3 Abbruchkriterien

Ein Kriterium genügt. Die Grenzwerte im Betrieb stehen in Abschnitt 2.4. Abbruch heißt: Rückfall der Phase ausführen, Ursache als Issue, Umstellung ab der
betroffenen Phase neu beginnen.

| Kriterium | Schatten / Vergleich | nach dem Umschalten |
|---|---|---|
| Rückstand des Abonnements (`mandari_events_lag_seconds`) über 5 min länger als 1 h außerhalb des Vollabgleichs | Schattenbetrieb anhalten (Abonnement pausieren) | sofort zurückschalten |
| Tote Ereignisse (`mandari_events_parked{state="tot"}`) ohne behobene Ursache nach einem Werktag | Vergleich beginnt nach der Behebung neu | sofort zurückschalten |
| Unerklärte Abweichung im Vergleich | Vergleich verlängern, Ursache beheben | – |
| Fehler in der Funktion, die Nutzer sehen (falsche, fehlende oder veraltete Ergebnisse) | – | sofort zurückschalten |
| Worker: Neustarts durch die Speichergrenze oder Speicher dauerhaft über 80 % der Grenze | Schattenbetrieb anhalten | zurückschalten, wenn die Zustellung leidet |
| Sequenzierer-Stau über 5 min (`mandari_events_sequencer_blocked_seconds`) wiederholt | Ursache (lange Transaktion) beheben | Ursache beheben; Rückfall nur bei Funktionsfehler |

### 4.4 Umstellungen und ihre Schalter

Den Stand der Phasen führt das jeweilige Issue (Kommentar mit der Checkliste aus Abschnitt 4.2), die Schalter und
Befehle beschreibt `DEPLOYMENT.md`.

| Weg | Abonnement | Schalter | Betrieb (`DEPLOYMENT.md`) | Issue |
|---|---|---|---|---|
| Suchindex | `suchindex` | `SEARCH_INDEX_SUBSCRIPTION` (`aus`, `schatten`, `aktiv`) | „Suchindex als Abonnement (Schattenbetrieb und Umschalten)“ | #526, #527 |
| RIS-Bestand der Session-Mandanten | `ris.session_projektor` | `RIS_SESSION_PROJECTOR` (`aus`, `schatten`; aktiv erst mit #537) | „RIS-Projektor für Session-Mandanten (Schattenbetrieb)“ | #536, #537 |
| Benachrichtigungen in Work | `benachrichtigung` | `WORK_NOTIFICATION_SUBSCRIPTION` (`aus`, `schatten` zählt nur, `aktiv`) | „Benachrichtigungen als Abonnement“ | #529 |
| Mails des Vorlagen-Freigabelaufs (Session) | `session.benachrichtigung` | `SESSION_NOTIFICATION_SUBSCRIPTION` (`aus`, `schatten` vergleicht nur, `aktiv`) | „Mails von Session und Bürgerportal als Abonnement“ | #529 |
| Mails des Bürgerportals (Ratsfragen, Abos, Umsetzungsstand, Kontakt) | `insight.benachrichtigung` | `INSIGHT_NOTIFICATION_SUBSCRIPTION` (`aus`, `schatten` vergleicht nur, `aktiv`) | „Mails von Session und Bürgerportal als Abonnement“ | #529 |
| Verortung und KI-Zusammenfassung nach neuem Text | `insight.verortung`, `insight.zusammenfassung` | `GEOREF_SUBSCRIPTION`, `SUMMARY_SUBSCRIPTION` (Schatten zählt nur) | „Nachfolger der Texterkennung“ | #919 |
| Dokumentkette (Abruf und Erkennung) | – (Etappe 2 über Aufträge) | `TASKS_BACKEND=journal`, `TEXT_EXTRACTION_RUNNER=worker` | „Dokumentkette einschalten (Issue #919)“ | #919 |
| Beschluss-Tracking in Work und Bürgerportal | – (Lese-Fassade `hub.ris.selectors`, Angaben der Verwaltung über die Abfragen `session.implementation.*`) | `RIS_DECISION_TRACKING` (`session`, `bestand`) | „Beschluss-Tracking aus dem RIS-Bestand“ | #538 |

Ohne Umstellung eines alten Weges laufen außerdem die Abonnements `insight.urheber` (`URHEBER_SUBSCRIPTION`,
Standard `aktiv`), `insight.indexnow` (mit `INDEXNOW_KEY`), `insight.fraktionen_live` (Live-Übertragungen),
`insight.bearbeitungsstand` (Berichte der Verwaltung zu Ratsanträgen, ohne Schalter; `docs/INSIGHT.md`) und
`work.echtzeit` (Hinweise der Startseite zu Sitzungen aus dem RIS, ohne Schalter; `docs/ECHTZEIT.md`).
Die Etappe 3 der Dokumentkette (Abonnement für den Abruf über Ereignisse) ist im Code noch nicht angelegt; Stand in
#919 und ADR `docs/adr/20261007-dokumentkette.md`.

## 5. Architektur-Kennzahlen

Stand: 28. November 2026 · Issues #569, #1588 · Entscheidung:
[Vier Schichten mit durchgesetzten Abhängigkeitsregeln](adr/20260929-schichtenmodell.md), Abschnitt „Prüfung“

Ob die Entkopplung der Module vorankommt, soll messbar sein. Nach jeder Etappe der Datendrehscheibe
(Epic #476) erheben wir dieselben Kennzahlen aus dem Quellstand und halten sie hier fest:

```bash
python scripts/architektur_kennzahlen.py            # Tabelle wie in Abschnitt 5.1
python scripts/architektur_kennzahlen.py --json     # dazu Einzelheiten: Funktionen, Dateien, Richtungen
```

Das Skript prüft nichts und bricht keinen Lauf ab. Dass Werte nicht steigen, sichern die Ratchets und
Fitnessfunktionen, aus denen ein Teil der Zahlen stammt (Spalte „Quelle“).

### 5.1 Letzte Erhebung

Erhoben am 6. Dezember 2026 am Stand `29ef0f8d` (`dev`) mit #1818 (#529, Session und Bürgerportal), Anlass:
Mails des Vorlagen-Freigabelaufs und des Bürgerportals in den Abonnements `session.benachrichtigung` und
`insight.benachrichtigung`. Gegenüber der Erhebung davor (`c4ba5204` mit #1814 und #1816, dort K7 von 28 auf 19)
ändert sich nur K3d (17 → 28); K3c bleibt ohne Schalter bei 25, mit allen drei Schaltern auf `aktiv` sinkt `bei_aktiv`
von 23 auf 13.

| Nr. | Kennzahl | Wert | Ziel | Quelle |
|---|---|---:|---:|---|
| K1 | Funktionen, die Daten eines fremden Moduls schreiben | 3 | 0 | `scripts/architektur_kennzahlen.py` |
| K2a | Schreibwege des Suchindex (Dateien mit Schreibzugriff) | 4 | 1 | `scripts/architektur_kennzahlen.py` |
| K2b | Schreibstellen des Suchindex (Aufrufe in diesen Dateien) | 7 | – | `scripts/architektur_kennzahlen.py` |
| K3a | Funktionen, die Mails über den Mail-Dienst senden | 33 | – | `scripts/architektur_kennzahlen.py` |
| K3b | Mails, die immer im Aufruf rausgehen (Stellen mit `sofort=True`) | 5 | – | `SOFORT` in `mandari/apps/common/tests/test_mail_dienst.py` |
| K3c | Funktionen aus K3a, die eine Anfrage erreichen kann | 25 | ≤ 20 | `scripts/architektur_kennzahlen.py` |
| K3d | Ereignistypen mit Regel in den Benachrichtigungs-Abonnements | 28 | – | `REGELN` in `mandari/apps/work/notifications/abonnement.py`, `mandari/apps/session/services/benachrichtigung_abonnement.py`, `mandari/insight_core/services/benachrichtigung_abonnement.py` |
| K4 | Hintergrund-Threads im Webprozess (Thread-Starts außerhalb des Workers) | 0 | 0 | `scripts/architektur_kennzahlen.py` mit `ERLAUBT` aus `mandari/apps/events/tests/test_zeitplaene_statt_faden.py` |
| K5 | `OParl*.objects` außerhalb von `hub` und `insight_core` | 44 | 0 | `scripts/check_ris_access_ratchet.py` |
| K5b | `OParl*.objects` im Code des Bürgerportals in `insight_core` | 0 | 0 | `scripts/check_ris_access_ratchet.py` |
| K6a | `CASCADE` von Fachmodulen auf den RIS-Bestand (alle Apps außer `insight_core`) | 0 | 0 | `AUSNAHMEN_CASCADE` in `mandari/hub/ris/tests/test_loeschsemantik.py` |
| K6b | `CASCADE` auf den RIS-Bestand aus `insight_core` selbst (Bürgerportal, Geodaten) | 0 | 0 | `AUSNAHMEN_CASCADE` in `mandari/hub/ris/tests/test_loeschsemantik.py` |
| K7 | import-linter-Ausnahmen (verschiedene Importe über alle Verträge) | 19 | 0 | `scripts/check_import_linter_ratchet.py` |
| K8 | Ereignis-Rückstand p95 | – | ≤ 5 s | Produktionsmetrik `mandari_events_lag_seconds` (`docs/MONITORING.md`), nicht aus dem Quellstand |
| K9 | ORM-Schreibzugriffe in Views (Aufrufe in View-Modulen) | 0 | 0 | `scripts/check_view_writes_ratchet.py` |

Zur Einordnung (die ersten drei Punkte beschreiben die erste Erhebung am 10. November 2026, Stand `3a63808d`):

- **K1:** 32 der 55 Funktionen stehen in den drei Befehlen, die Demo- und Lastdaten anlegen
  (`setup_demo_environment`, `setup_demo_praesentation`, `generate_load_data`). Die übrigen 23 verteilen
  sich auf Work → Mandantenverwaltung (15: Mitglieder, Einladungen, Rollen, Themen), Session → Plattform
  und RIS-Bestand (4) und die Drehscheibe → Ereignistechnik (4: Aufträge und Abonnements direkt in deren
  Tabellen).
- **K2a:** Die vier Wege sind die Signale (`insight_core/signals.py`), der Ingestor, der Neuaufbau
  (`reindex_elasticsearch`) und das Abonnement `suchindex`, das die anderen ablöst
  (Issue #527, `DEPLOYMENT.md`, „Suchindex als Abonnement“). Seit #527 schaltet
  `SEARCH_INDEX_SUBSCRIPTION=aktiv` die drei alten Wege ab: Im Betrieb schreibt dann nur das Abonnement
  (K2a nach dem Umschalten 1, Einzelheit `bei_aktiv`). Der Wert selbst zählt den Quellstand und sinkt auf 1,
  wenn die alten Wege im Folge-Release entfallen.
- **K7:** je Vertrag 34 (`schichten`), 31 (`module-unabhaengig`) und 29 (`plattform-fachfrei`) Einträge;
  derselbe Import steht oft in mehreren Verträgen.
- **Gestiegen bis 28. November:** K1 um eine Funktion, die Demodaten von Work anlegt
  (`setup_demo_work_bestand`, `Command._mitglieder`); zwei weitere sind nur umbenannt. K3a um zwei Mails: der Hinweis
  an ein schon bestehendes Konto bei der Registrierung und die Erinnerung der Demo-Organisationen.
- **K9 (neu):** 204 Schreibzugriffe in 45 View-Modulen: 88 in Session, 89 in Work, 17 im Bürgerportal, der Rest in
  Konten, Bereitstellung und Plattform. Am Stand der ersten Erhebung wären es 216 gewesen; 3 davon baut das Beispiel
  der Befehlsschicht ab (Textbausteine). Ziel ist null: Jede Änderung ist ein Befehl beim Eigentümer (Abschnitt 6).
- **K1, K5 und K7 am 30. November (#1648):** Die Befehle für Demo- und Lastdaten (`setup_demo_environment`,
  `setup_demo_praesentation`, `generate_load_data`, `setup_demo_work_bestand`) schreiben nur noch über Funktionen der
  Eigentümer (`insight_core.demodaten`, `apps.session.demodaten`, `apps.work.demodaten`, `apps/tenants/schreiben.py`,
  `apps/accounts/demokonten.py`). Darin standen 33 der 36 Funktionen von K1 und 33 der 77 Zugriffe von K5; beide sind
  dort jetzt 0. Die Befehle der Plattform importieren statt Modellen und Diensten nur noch die Demodaten-Module (K7
  von 44 auf 33). Die übrigen 3 Funktionen in K1 schreiben aus Session in den RIS-Bestand (Veröffentlichung im
  Bürgerportal).
- **K7 am 6. Dezember (#1590, erster Teil):** Das Portal der Ladungen in Work liest Ladungen, Versände,
  Tagesordnung und Verbindungsstand nur noch über Abfragen, die Session als Eigentümer beantwortet (`hub/abfragen.py`,
  Abschnitt 7), und meldet über die Befehle von Session zurück. Fünf Ausnahmen Work → Session in
  `module-unabhaengig` entfallen (Liste der Sitzungen und Ladungsseite auf `portal_link_service`, Modelle,
  `invitation_service` und `invitation_response_service`); je Vertrag jetzt 13 (`schichten`), 19
  (`module-unabhaengig`) und 8 (`plattform-fachfrei`) Einträge.
- **K7 am 6. Dezember (#1590, zweiter Teil, #1816):** Einreichung, Verbindungsstand, Drucksachennummern und
  Rückmeldestand liest Work nur noch über Abfragen von Session (Abschnitt 7). Die Rückmelde-Signale auf Antrag,
  Vorlage, Station, TOP und Sitzung liegen jetzt in Session und melden einen Hinweis (Abschnitt 7.1), den Work empfängt.
  Neun Ausnahmen Work → Session in `module-unabhaengig` entfallen; es bleiben die drei der Beschlussverfolgung (#538).
  Je Vertrag jetzt 13 (`schichten`), 10 (`module-unabhaengig`) und 8 (`plattform-fachfrei`) Einträge.
- **K7 am 31. Dezember (#1732):** Die öffentlichen Protokolle der Fraktionen sind Seiten von Work
  (`apps/work/faction/views/oeffentlich.py`) in der Hülle des Bürgerportals, unter derselben Adresse. Die Ausnahme
  `insight_core.views.protocols` → Work in `schichten` entfällt; aus dem Bürgerportal führt damit kein Import mehr nach
  Work. Je Vertrag jetzt 12 (`schichten`), 10 (`module-unabhaengig`) und 8 (`plattform-fachfrei`) Einträge.
- **K5b** kam mit #1593 dazu (Etappe 7, Bürgerportal herauslösen) und ist nicht Teil dieser Erhebung: 119
  Direktzugriffe vor, 39 nach dem ersten Schritt (Stand 28. November 2026). Seiten, Einstieg je Körperschaft und
  Kontext des Portals lesen seitdem nur über die Fassade.
- **K5b null (3. Dezember, #1593):** Auch die Dienste und Befehle des Bürgerportals lesen nur über die Fassade
  (Zahlen der Startseite und von `/api/stats/`, Liste der Entscheidungen, Beschluss-Feeds, Sitemaps, Indexierung,
  IndexNow, Abos, Ratsfragen, Sitzungsort); die Abfragen stehen im Abschnitt „Bürgerportal: Dienste und Befehle“ von
  `hub/ris/selectors.py`. Die Zählung erfasst seitdem auch die Wege, auf denen Django selbst über den Manager liest
  (`get_object_or_404`/`get_list_or_404` mit einem RIS-Modell, Klassen mit `model = OParl…`); damit kamen 12 Stellen
  in den Seiten dazu, die Detailseiten von Vorgang, Gremium und Person lesen jetzt über `get_object` aus der Fassade.
  K5 ändert sich dadurch nicht: Außerhalb von `insight_core` gab es diese Wege nicht. Die Vorschaubilder der
  Kommunen-Logos (`logo_vorschau.py`, Befehl `build_logo_thumbnails`) schreibt das Modell der Kommune selbst; sie
  zählen wie `fetch_person_photos` zur Pflege des Bestands, nicht zum Portal.
- **K3c und K3d (neu, 6. Dezember 2026, #529):** Von den 33 Funktionen aus K3a kann eine Anfrage 25 erreichen: 6 in
  der Plattform (Passwort, Registrierung, Sicherheitshinweise, Testmail und Problemmeldung im Admin, Bereitstellung),
  4 in Session (Ladung und Rückmeldung, Vorlagen, Erinnerung an die Rückmeldung, Benutzereinladung), 9 im
  Bürgerportal (Kontakt, Beschluss-Tracking, Ratsfragen, Abos) und 6 in Work. Mit
  `WORK_NOTIFICATION_SUBSCRIPTION=aktiv` (Einzelheit `bei_aktiv`) entfallen Einladung und Erinnerung der
  Fraktionssitzung (23). In Work bleiben die Mails mit `sofort=True` (Testmails, Einreichung per E-Mail) und
  `send_organization_mail` (Eingangsbestätigungen, Zugang freigeschaltet); das Ziel ≤ 20 erreichen erst Umstellungen
  in Session und im Bürgerportal. K3d: 17 Ereignistypen (Aufgaben 3, Dokumente 5, Fraktionssitzungen 6, Beitritt 1,
  Support 2).
- **K3c und K3d mit Session und Bürgerportal (6. Dezember 2026, #529):** Mit `SESSION_NOTIFICATION_SUBSCRIPTION=aktiv`
  geht die Vorlage des Freigabelaufs (vorgelegt, zurückgewiesen) aus dem Abonnement `session.benachrichtigung`, mit
  `INSIGHT_NOTIFICATION_SUBSCRIPTION=aktiv` gehen Ratsfragen, Bestätigung der Abos, neuer Umsetzungsstand und
  Kontaktformular aus `insight.benachrichtigung` bzw. als Auftrag. `bei_aktiv` mit allen drei Schaltern: 13 statt 23
  (Ziel ≤ 20 erreicht). Es bleiben 6 in der Plattform, 3 in Session (Ladung und Rückmeldung, Erinnerung an die
  Rückmeldung, Benutzereinladung: bewusst in der Anfrage, die Ladung ist fristrelevant) und 4 in Work (`sofort=True`
  und `send_organization_mail`). K3c selbst bleibt 25, bis die alten Wege nach dem Umschalten in Produktion entfallen.
  K3d: 28 (Work 17, Session 2, Bürgerportal 9).
- **K5 in Work:** Mit #1590 lesen Recherche, Sitzungsvorbereitung, Mitgliederverwaltung und Start nur noch über die
  Fassade; die 43 Direktzugriffe in `apps/work` entfallen (K5 insgesamt 81, nicht Teil dieser Erhebung). Die neuen
  Abfragen stehen in `hub/ris/selectors.py` im Abschnitt „Work“.
- **Work ohne Tabellenschema des RIS (2. Dezember, #1590):** Die verbleibenden 44 Zugriffe von K5 liegen alle in den
  Session-Spiegeln (`insight_service`, `portal_publication`, `oparl_publication`, `insight_sync`); sie fallen mit dem
  Umschalten des RIS-Projektors (#536, #537). Work darüber hinaus: kein Import aus `insight_core.models` zur Laufzeit,
  kein `withdrawn_q`, keine eigenen Filter auf Ergebnissen der Fassade (vorher 73 Stellen, 41-mal `withdrawn_q`,
  7 Importe). Die Abfragen der Recherche stehen in `hub/ris/recherche.py`, die übrigen im Abschnitt „Work“ von
  `hub/ris/selectors.py`; die Fitnessfunktion `apps/work/tests/test_ris_nur_ueber_fassade.py` hält das fest. Keine
  Kennzahl ändert sich dadurch.

### 5.2 Verlauf

Eine Zeile je Erhebung, die neueste unten. „Stand“ nennt den Commit auf `dev`, auf dem die Erhebung
aufsetzt, und den Pull Request, dessen Änderungen mitgezählt sind. K8 trägt ein, wer die Zeile schreibt
(Abschnitt 5.4).

| Datum | Stand | Anlass | K1 | K2a | K2b | K3a | K3b | K3c | K3d | K4 | K5 | K5b | K6a | K6b | K7 | K8 | K9 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 2026-11-10 | `3a63808d` + #1304 | erste Erhebung | 55 | 4 | 7 | 32 | 6 | – | – | 0 | 126 | – | 0 | 13 | 54 | – | – |
| 2026-11-28 | `c33c6126` + #1607 | Befehlsschicht, K9 neu | 56 | 4 | 7 | 34 | 6 | – | – | 0 | 124 | – | 0 | 13 | 54 | – | 204 |
| 2026-11-30 | `31ac351e` + #1648 | Demo- und Lastdaten über die Module | 3 | 4 | 7 | 33 | 5 | – | – | 0 | 44 | 39 | 0 | 0 | 33 | – | 0 |
| 2026-12-02 | `99ecc6de` + #1712 | Bewertung der Dienst-Kandidaten, Arbeitsliste Stufe 2 | 3 | 4 | 7 | 33 | 5 | – | – | 0 | 44 | 39 | 0 | 0 | 33 | – | 0 |
| 2026-12-03 | `3a299a44` + #1730 | Bürgerportal über die Fassade, K5b null | 3 | 4 | 7 | 33 | 5 | – | – | 0 | 44 | 0 | 0 | 0 | 33 | – | 0 |
| 2026-12-06 | `a6cfdb80` + #1804 | Fraktionssitzungen im Abonnement, K3c und K3d neu | 3 | 4 | 7 | 33 | 5 | 25 | 17 | 0 | 44 | 0 | 0 | 0 | 33 | – | 0 |
| 2026-12-06 | `c4ba5204` + #1814 | Ladungen in Work über Abfragen von Session | 3 | 4 | 7 | 33 | 5 | 25 | 17 | 0 | 44 | 0 | 0 | 0 | 28 | – | 0 |
| 2026-12-06 | `c4ba5204` + #1814 + #1816 | Einreichung und Rückmeldung über Abfragen von Session | 3 | 4 | 7 | 33 | 5 | 25 | 17 | 0 | 44 | 0 | 0 | 0 | 19 | – | 0 |
| 2026-12-06 | `29ef0f8d` + #1818 | Session und Bürgerportal im Abonnement | 3 | 4 | 7 | 33 | 5 | 25 | 28 | 0 | 44 | 0 | 0 | 0 | 19 | – | 0 |

### 5.3 Zählregeln

Gezählt wird der Betriebscode unter `mandari/` (für K2 auch `ingestor/src/`). Tests, Migrationen und
E2E-Tests zählen nie mit. Die eigenen Zählungen lesen den Syntaxbaum, ohne Django zu laden; sie sind
Näherungen mit festen Regeln, vergleichbar von Erhebung zu Erhebung, nicht mit früheren Auszählungen von
Hand. Die Ziele stammen aus den genannten Entscheidungen; „–“ heißt, dass es kein Zahlenziel gibt.

**K1: Funktionen, die Daten eines fremden Moduls schreiben.** Regel 2 des Schichtenmodells: Jeder
Datenbestand hat genau einen Eigentümer, nur er schreibt.

- Eigentümer sind die Einheiten der import-linter-Verträge in `mandari/pyproject.toml`: jedes Fachmodul
  des Vertrags `module-unabhaengig` für sich (`apps.session`, `apps.work`), die Drehscheibe
  als eine Einheit (`hub`, `insight_*`) und die Plattform als eine Einheit (`apps.events`, `apps.common`,
  `apps.accounts`, `apps.tenants`, `apps.provisioning`). Ein Modell gehört der Einheit, aus deren
  `models`-Modul es importiert wird.
- Eine Funktion zählt einmal, wenn sie ein Modell einer anderen Einheit über das ORM schreibt: `create`,
  `bulk_create`, `bulk_update`, `get_or_create`, `update_or_create`, `update`, `delete` an
  `Modell.objects…` (auch `_default_manager`, `_base_manager`, asynchrone Varianten) oder `save`/`delete`
  an einem Objekt, das die Funktion selbst aus dem Modell holt oder erzeugt (`Modell(…)`,
  `Modell.objects.get(…)`, `get_object_or_404(Modell, …)`, Schleife über ein Queryset).
- Nicht erfasst: Objekte, die als Parameter oder über eine Relation hereinkommen, Modelle über
  `apps.get_model()` und `get_user_model()`, eigene Manager, Änderungen an Mehrfachbeziehungen und rohes
  SQL. Der Aufruf eines fremden Dienstes ist kein Schreibzugriff in diesem Sinn; er erscheint als
  Importausnahme in K7.
- `--json` nennt jede Funktion und die Zahl je Richtung (`apps.work -> apps.tenants`).

**K2: Schreibwege des Suchindex.** Ziel ist ein Weg: Nur das Abonnement `suchindex` schreibt den Index
(Issue #527, `DEPLOYMENT.md`, „Suchindex als Abonnement“).

- K2a zählt die Dateien, K2b die Aufrufe darin, die Dokumente in Elasticsearch schreiben oder löschen:
  am Client `index`, `delete_by_query`, `update_by_query` mit `index=`, `create`, `update`, `delete` mit
  `index=` und `id=`, `bulk` mit `operations=`, die Helfer aus `elasticsearch.helpers` (`bulk`,
  `streaming_bulk` …) sowie HTTP-Aufrufe (`post`, `put`, `delete`) auf `/_bulk`, `/_doc`, `/_update` und
  verwandte Pfade, wie sie der Ingestor nutzt.
- Lesen (`search`, `count`, `mget`) und Index-Verwaltung (`.indices.…`) zählen nicht. Das Schattenziel
  des Abonnements schreibt dieselbe Stelle wie das aktive Ziel und zählt nicht eigens.
- `--json` nennt in `bei_aktiv` die Dateien, die mit `SEARCH_INDEX_SUBSCRIPTION=aktiv` weiter schreiben: alle
  aus K2a ohne die Liste `ABGESCHALTET_BEI_AKTIV` in `mandari/insight_search/tests/test_suchindex_umschalten.py`.
  Jeder Eintrag dort nennt den Test, der belegt, dass der Weg mit `aktiv` nichts schreibt; ein neuer
  Schreibweg ohne Schalter erscheint in `bei_aktiv`, und `test_nach_dem_umschalten_schreibt_nur_das_abonnement`
  schlägt fehl.

**K3: Mailversand.** Mails gehen nur über den Mail-Dienst `apps.common.mail` (#528); ob eine Mail im Aufruf
oder als Auftrag im Worker rausgeht, entscheidet der Betrieb je Mailart mit `MAIL_QUEUE`
([Aufträge und Zeitpläne](adr/20260929-auftraege-und-zeitplaene.md)). Aus dem Quellstand lässt sich deshalb
nicht ablesen, wie viele Mails eine Anfrage tatsächlich aufhalten, wohl aber die Obergrenze und die festen
Ausnahmen.

- K3a zählt die Funktionen, die `mail.send` oder `mail.send_template` aufrufen, ohne Management-Befehle
  (eigene Prozesse). Mit `MAIL_QUEUE=*` und `TASKS_BACKEND=journal` versendet davon nur noch im Aufruf,
  was unter K3b fällt, was über das eigene SMTP einer Organisation ohne Ersatzweg geht und was größer ist
  als `MAIL_QUEUE_MAX_BYTES`.
- K3b ist die Summe der Liste `SOFORT`: Stellen mit `sofort=True`, deren Ergebnis die Oberfläche oder der
  Vorgang sofort braucht (Testmails, Einreichung per E-Mail, Ladung). Der Test daneben hält die Liste und
  den Code gleich.
- Versand am Mail-Dienst vorbei ist keine Kennzahl: `test_mails_gehen_nur_ueber_den_mail_dienst` in
  derselben Datei lässt ihn nicht zu.
- K3c (seit 6. Dezember 2026, #529) zählt die Funktionen aus K3a, die eine Anfrage erreichen kann. Ziel ≤ 20 ist
  das Kriterium „höchstens 20 Funktionen mit Mail im Request“ aus #529: Eine solche Funktion legt die Mail in der
  Anfrage an, auch wenn sie dann als Auftrag rausgeht. Grundlage ist ein statischer Aufrufgraph aus Aufrufen und
  Verweisen (`on_commit(partial(f))`, `enqueue_once(auftrag)`), aufgelöst über die Importe, die eigene Datei,
  `self`/`cls`/`super()`, Klassen und Objekte, die dieselbe Funktion daraus erzeugt; ein Methodenaufruf an einem
  Parameter zeigt auf alle gleichnamigen Methoden. Nur im Worker läuft, was ausschließlich aus Aufträgen (`@task`,
  mit `TASKS_BACKEND=journal`), Handlern von Abonnements (samt den Tabellen auf Modulebene ihrer Datei wie `REGELN`)
  und Management-Befehlen erreichbar ist. Alles mit unbekanntem Aufrufer (Views, Signale, Admin, URL-Tabellen)
  zählt als Anfrage; die Zählung liegt also eher zu hoch.
- `--json` nennt in `bei_aktiv`, was mit `WORK_`, `SESSION_` und `INSIGHT_NOTIFICATION_SUBSCRIPTION=aktiv` in der
  Anfrage bleibt: Die Anfragewege der Listen `ABGESCHALTET_BEI_AKTIV` in `test_benachrichtigung_umschalten.py`
  (`mandari/apps/work/notifications/tests/`, `mandari/apps/session/tests/`, `mandari/insight_core/tests/`) schreiben
  dann nur ein Ereignis oder reihen einen Auftrag ein, ihre Aufrufe zählen nicht. Jeder Eintrag nennt den Test, der
  das belegt. `bei_aktiv` beschreibt den störungsfreien Betrieb: Lässt sich das Ereignis nicht schreiben oder ist das
  Abonnement noch nicht angelegt bzw. pausiert, versenden die Wege von Session und Bürgerportal ausnahmsweise selbst
  (Rückfall, damit keine Mail verloren geht, `apps/common/mail/ereignisse.py`); diese Ausnahme zählt dort nicht mit,
  wohl aber im Wert von K3c.
- K3d zählt die Ereignistypen mit einer Regel in den Benachrichtigungs-Abonnements (Schlüssel von `REGELN` in
  `mandari/apps/work/notifications/abonnement.py`, `mandari/apps/session/services/benachrichtigung_abonnement.py` und
  `mandari/insight_core/services/benachrichtigung_abonnement.py`) und belegt das zweite Kriterium aus #529, „der
  Benachrichtigungs-Hub reagiert auf Ereignisse“. Der Wert wächst mit jedem umgestellten Weg.

**K4: Hintergrund-Threads im Webprozess.** Ziel null: Wiederkehrende Arbeit läuft als Auftrag oder
Zeitplan im Worker ([Aufträge und Zeitpläne](adr/20260929-auftraege-und-zeitplaene.md), #515).

- Gezählt werden Aufrufe von `threading.Thread` und `threading.Timer` und davon abgeleitete Klassen
  außerhalb des Codes, den die Fitnessfunktion als Worker führt (Liste `ERLAUBT`: `apps/events/` und der
  Metrik-Server). Die Fitnessfunktion hält den Wert bei null; `--json` nennt auch die Stellen im Worker.
- Pools, die innerhalb einer Anfrage laufen (`ThreadPoolExecutor` der Bereitschaftsprüfung), zählen nicht.

**K5: `OParl*.objects` außerhalb von `hub` und `insight_core`.** Summe des Ratchets für die Lese-Fassade
`hub.ris.selectors` ([Kanonisches Modell](adr/20260929-kanonisches-modell.md), #522); je Datei steht der
Stand in `scripts/ris_access_baseline.json`, Abschnitt `files`. Gezählt werden Zugriffe auf die Manager der
RIS-Modelle (`objects`, `_default_manager`, `_base_manager`, auch über umbenannte Importe) und seit dem
3. Dezember 2026 (#1593) die Wege, auf denen Django darüber liest: `get_object_or_404`/`get_list_or_404` mit einem
RIS-Modell und Klassen mit `model = OParl…`. Nicht erfasst sind Zugriffe über ein als Wert weitergereichtes Modell
(`model.objects` mit einem Parameter) und über Beziehungen geladener Einträge (`person.memberships`); Ersteres gibt
es im Code des Bürgerportals nicht mehr (Merkliste seit #1730 über die Fassade).

**K5b: `OParl*.objects` im Code des Bürgerportals in `insight_core`.** K5 nimmt `insight_core` als Eigentümer
des Bestands ganz aus. Das Bürgerportal liegt aber noch dort und soll wie ein Fachmodul nur über die Fassade
lesen ([Portal-Modul](adr/20260929-portal-modul.md), #1593). Welche Dateien dazugehören, steht in `PORTAL` in
`scripts/check_ris_access_ratchet.py` (Inventar in #1593), der Stand je Datei im Abschnitt `buergerportal`
der Baseline. Zieht Portal-Code nach `apps/portal` um, wechseln seine Einträge von K5b nach K5.

**K6: `CASCADE` auf den RIS-Bestand.** Fremdschlüssel auf den RIS-Bestand sind `PROTECT` oder `SET_NULL`
([Fremdschlüssel auf den RIS-Bestand](adr/20260929-fremdschluessel-ris-bestand.md), #524). Die
Fitnessfunktion prüft alle Modelle zur Laufzeit; ihre Ausnahmeliste ist der Bestand. K6a zählt die
Einträge aus anderen Apps als `insight_core` (seit #524 null), K6b die Daten des Bürgerportals und
abgeleitete Geodaten in `insight_core` (seit dem zweiten Schritt von #524 ebenfalls null: Abos und Ratsfragen
`PROTECT`, Rückmeldungen `SET_NULL`, Geodaten `PROTECT` mit ausdrücklichem Entfernen beim harten Löschen).

**K7: import-linter-Ausnahmen.** Verschiedene Einträge in `ignore_imports` der Verträge
(`schichten`, `module-unabhaengig`, `plattform-fachfrei`, `abruf-ein-weg`) ohne die Freistellung der Tests, gelesen vom
Ratchet der Schichtregeln (#567). `--json` nennt die Zahl je Vertrag.

**K9: ORM-Schreibzugriffe in Views** (seit 28. November 2026, Issue #1588). Ziel null: Views lesen nur ihr Formular
und rufen Befehle auf, geschrieben wird beim Eigentümer ([API-first ohne Ausnahme](adr/20261128-api-first-ohne-ausnahme.md),
Abschnitt 6). Summe des Ratchets `scripts/check_view_writes_ratchet.py`; je Datei steht der Stand in
`scripts/view_writes_baseline.json` und darf nur sinken.

- View-Module sind `apps/<app>/views*.py`, `apps/<app>/<paket>/views*.py`, `insight_core/views*.py` und alles in Paketen
  `views/` an diesen Stellen.
- Gezählt wird jeder Aufruf von `create`, `get_or_create`, `update_or_create`, `save` und `delete` (auch asynchron)
  ohne Positionsargumente, von `bulk_create` und `bulk_update` und von `update` an einer Kette mit Manager oder Queryset
  (bzw. einer Variable daraus). Anders als bei K1 zählt jeder Schreibzugriff, gleich wessen Modell, auch `form.save()`
  eines Model-Formulars.
- Nicht erfasst: `form.save(commit=False)`, `request.session.save()`, Aufrufe an importierten Modulen (Dienste),
  Mehrfachbeziehungen, rohes SQL und Schreibzugriffe in den Diensten, die eine View aufruft. Die verschwinden mit der
  Umstellung der View auf einen Befehl, dessen Handler den Dienst nutzt.

**K8: Ereignis-Rückstand p95.** Nicht aus dem Quellstand erhebbar. Der Wert kommt aus dem Monitoring der
Produktion: `mandari_events_lag_seconds` je Abonnement ([MONITORING.md](MONITORING.md), Abschnitt
„Metriken“), als 95. Perzentil über die sieben Tage vor der Erhebung, davon der höchste Wert über alle
Abonnements, die nicht pausiert sind. Der Rückstand eines pausierten Abonnements wächst bewusst und zählt
nicht, wie bei der Alarmregel für den Rückstand:

```promql
max(
  quantile_over_time(0.95, mandari_events_lag_seconds[7d])
  unless on (subscription) mandari_events_subscription_paused == 1
)
```

War ein Abonnement in den sieben Tagen zeitweise pausiert, steckt diese Zeit im Wert; das steht dann als
Anmerkung an der Verlaufszeile. Ziel ≤ 5 s: Die Nachweise (Abschnitt 2) sagen eine Latenz vom Commit bis zur
Sicht von p95 ≤ 5 s im Normalbetrieb zu. Der Rückstand misst etwas anderes, das Alter des ältesten offenen
Ereignisses je Abonnement, und liegt im Betrieb unter 1 s (Abschnitt 2.4). Ein Rückstand über der zugesagten
Latenz hieße, dass Ereignisse länger als zugesagt bis zur Sicht brauchen; deshalb gilt dieselbe Grenze. Der Alarm
greift erst bei 5 Minuten.

### 5.4 Fortschreibung

**Wann:** nach Abschluss jeder Etappe des Epics #476 und mit dem Aufräumen jeder Umstellung eines Weges
(Punkt in der Checkliste, Abschnitt 4.2.5), weil dort der alte Weg aus dem Code
verschwindet.

**Wie:** im Pull Request, der die Etappe oder Umstellung abschließt, oder in einem eigenen direkt danach.
Der Zweig steht dabei auf dem aktuellen `dev` (`git fetch origin`, dann rebasen oder `origin/dev`
einmischen). Belegt wird der Stand, auf dem der Zweig aufsetzt, zusammen mit der Nummer des Pull Requests:
Den Commit des Zweigs fasst die Merge-Queue zu einem neuen zusammen, den es vorher nicht gibt. So stimmt die
Zeile ohne Nacharbeit nach dem Merge.

1. `python scripts/architektur_kennzahlen.py` ausführen und die Tabelle in Abschnitt 5.1 ersetzen, mit
   Datum, Stand und Anlass in der Zeile darüber.
2. `python scripts/architektur_kennzahlen.py --verlauf --anlass "Etappe 2" --pr <Nummer>` ausführen und die
   letzte Zeile der Ausgabe an die Tabelle in Abschnitt 5.2 anhängen. Die Spalte „Stand“ nennt den Commit auf
   `dev`, auf dem der Zweig aufsetzt (`git merge-base HEAD origin/dev`), und den Pull Request. Ohne `--pr`,
   auf `dev` selbst ausgeführt, nennt sie nur den Commit.
3. K8 aus dem Monitoring ablesen (Abschnitt 5.3) und in der Verlaufszeile statt „–“ eintragen, mit Einheit
   (`0,4 s`).
4. Gestiegene Werte in zwei Sätzen unter Abschnitt 5.1 erklären; `--json` zeigt, welche Funktionen oder
   Dateien dazugekommen sind.
5. Die Zeile aus Abschnitt 5.2 als Kommentar in das Issue der Etappe bzw. Umstellung kopieren.

Kommt eine Kennzahl hinzu oder ändert sich eine Zählregel, bekommt die Verlaufstabelle eine neue Spalte
bzw. die Regel einen Vermerk mit Datum in Abschnitt 5.3; ältere Zeilen bleiben, wie sie erhoben wurden.
`mandari/apps/common/tests/test_architektur_kennzahlen.py` hält Tabellen und Skript beieinander.

## 6. Einen Befehl anlegen

Stand: 28. November 2026 · Issue #1588 · Entscheidung:
[API-first ohne Ausnahme](adr/20261128-api-first-ohne-ausnahme.md)

Jede Datenänderung ist ein Befehl beim Eigentümer. Eine View liest nur ihr Formular und ruft den Befehl auf; prüfen,
schreiben und protokollieren tut die Fachfunktion. Derselbe Befehl ist ohne weiteren Code eine Operation der
Schnittstelle. Das Beispiel sind die Textbausteine von Session (anlegen, ändern, löschen). Diese Anleitung reicht, um
eine Session-View in einer halben Stunde umzustellen.

### 6.1 Was man schreibt, was man bekommt

| Teil | Datei | Beispiel |
|---|---|---|
| Vertrag | `mandari/hub/contracts/schemas/session.<objekt>.<befehl>/v1.json` | `session.textblock.create/v1.json` |
| Fachfunktion | `mandari/apps/session/befehle/<bereich>.py` | `apps/session/befehle/textbausteine.py` |
| Registrierung | Import in `register()` von `mandari/apps/session/befehle/__init__.py` | `from . import textbausteine` |
| View | die bisherige View, nur noch Formular lesen und `ausfuehren(…)` | `apps/session/views/textblocks.py` |
| Formular | `{% load befehle %}` und `{% idempotenzschluessel %}` | `templates/session/neu/einstellungen/textbausteine.html` |
| Tests | `mandari/apps/session/tests/test_befehle_<bereich>.py` | `test_befehle_textbausteine.py` |

Ohne weiteren Code kommen dazu: Prüfung von Idempotenzschlüssel und Vertrag (422 mit `errors` als JSON-Pointer),
Mandant (404), Person und Recht im Mandanten (403), „API-Zugang“ für Anwendungen, eine Transaktion je Befehl, die
Quittung, die Operation `POST /api/mandari/v1/session/<mandant>/befehle/<befehl>/v1` samt OpenAPI, Ratenbegrenzung,
die Befehlsparität im Job „Schnittstelle“ und der Weg (Oberfläche oder Schnittstelle mit Anwendung) im Prüfprotokoll.

Die Bausteine:

| Baustein | Ort | Wofür |
|---|---|---|
| `@befehl(name, recht=…)` | `apps.session.befehle` | registriert die Fachfunktion, prüft Mandant, Person und Rechte, gibt sie frei |
| `Kontext` | `apps.session.befehle` | `tenant`, `session_user`, `rechte`, `inhalt`, `hole()`, `texte()`, `protokoll()`, `quittung()` |
| `ausfuehren(request, name, inhalt)` | `apps.session.befehle` | Aufruf aus einer Session-View, Mandant aus `request.session_tenant` |
| `Ergebnis` | `hub.commands` | `ok`, `quittung`, `problem`, `meldung`, `feldfehler`, `in_formular(form)` |
| `CommandError.of(…)`, `CommandError.invalid(…)`, `CommandError.rule(…)`, `CommandError.rules(…)` | `hub.commands` | fachliche Ablehnung (409, 404 …), Fehler an Feldern (422 `validierung`) bzw. Regelverstoß mit ganzem Satz (422 `unzulaessig`; `in_formular(form, regeln_am_feld=True)` setzt ihn an das Feld) |
| `Exposure`, `TenantArea` | `hub.commands` | Freigabe und Mandantenbereich; der Helfer von Session setzt beide |

### 6.2 Schritt für Schritt

1. **Schreibstellen finden.** `python scripts/check_view_writes_ratchet.py --json` nennt die Zahl je View-Modul. In der
   View jede Handlung suchen, die schreibt (`create`, `save`, `delete`, `update`, `form.save()`). Ein Befehl je
   fachlicher Handlung (anlegen, ändern, löschen, freigeben, absagen …), nicht je Formular. Was gemeinsam gelingen
   muss, ist ein Befehl: Jeder Befehl hat seine eigene Transaktion.
2. **Namen wählen.** `session.<objekt>.<verb>`: Objekt einzahlig und englisch wie das Modell (`textblock`, `meeting`,
   `agendaitem`, `paper`), Verb im Imperativ (`create`, `update`, `delete`, `approve`, `publish`, `cancel`,
   `reorder`). Die Regeln prüft `hub/contracts/naming.py`.
3. **Vertrag schreiben.** `session.textblock.create/v1.json` kopieren und anpassen:
   - `$id` `urn:mandari:command:<name>:v1`, `title` (Handlung), `description` mit dem Recht im Mandanten,
     `x-kind: command`, `x-owner: apps.session`.
   - `x-visibility`: `intern` für Verwaltungsdaten; `nichtoeffentlich`, wenn das Objekt nichtöffentlich sein kann. Dann
     sind freie Texte nur als Inhaltsfeld erlaubt (`"x-content": true` mit `maxLength`).
   - `additionalProperties: false`; je Feld `title` (Name im Formular, erscheint in Meldungen) und `description`.
     Kennungen als `"format": "uuid"`, Codes als `enum`, Zahlen mit `minimum` und `maximum`, Texte mit `maxLength`
     wie im Modell und `"x-content": true`.
   - Ändern: die Kennung ist Pflicht, alle übrigen Felder sind optional; es ändern sich nur die genannten.
   - Mindestens ein gültiges Beispiel in `examples`.
   - In `mandari/hub/contracts/tests/test_schemas.py` den Befehl in `STARTUMFANG` eintragen, seine Inhaltsfelder in
     `INHALTSFELDER` und `INHALTSBLAETTER`, die Zahl der Befehle anpassen; in `test_naming.py` die Liste `BEFEHLE`.
4. **Fachfunktion schreiben** in `apps/session/befehle/<bereich>.py`. Skizze einer Absage (Dienst und Felder sind
   Beispiele; das echte Muster steht in `apps/session/befehle/textbausteine.py`):

   ```python
   from hub.commands import CommandError, HandlerResult

   from ..models import SessionMeeting
   from . import Kontext, befehl

   ABSAGEN = "session.meeting.cancel"
   UNBEKANNT = "Die Sitzung ist nicht bekannt."


   @befehl(ABSAGEN, recht="edit_meetings")
   def absagen(kontext: Kontext) -> HandlerResult:
       sitzung = kontext.hole(SessionMeeting, kontext.inhalt["meeting"], meldung=UNBEKANNT, sperren=True)
       if sitzung.meeting_state == "cancelled":
           raise CommandError.of(409, "schon-abgesagt", "Die Sitzung ist schon abgesagt.")
       dienst.absagen(sitzung, **kontext.texte("reason"))  # den bestehenden Dienst aufrufen
       return kontext.quittung(sitzung, status="cancelled")
   ```

   - `kontext.hole(Modell, kennung, meldung=…)` holt nur Objekte des Mandanten, sonst 404. Modelle ohne Feld `tenant`
     nennen den Weg zum Mandanten (`meeting__tenant=kontext.tenant`). Bei Änderungen `sperren=True`.
   - `recht` ist Pflicht (Rechte aus `apps/session/permissions.py`, mehrere als Tupel, alle nötig). Hängt das genaue
     Recht vom Objekt ab (eine Anlage an einer Vorlage braucht „Vorlagen bearbeiten“, an einer Sitzung „Sitzungen
     bearbeiten“), nennt `eines_von=(…)` die möglichen; die Fachfunktion prüft dann das genaue. Objektbezogenes
     prüft die Fachfunktion: Nichtöffentliches nur über die Sichtregeln mit `kontext.rechte`
     (`apps/session/visibility.py`); was die Person nicht sehen darf, ist 404, nicht 403.
   - `kontext.texte("title", …)` liefert Texte ohne Leerraum am Rand; nur Leerraum ergibt 422 am Feld.
   - Fachliche Ablehnungen mit `CommandError.of(409, "<art>", "<Satz>")`, Fehler an Feldern mit
     `CommandError.invalid("<Satz>", {"feld": "<Regel>"})`. Meldungen sind feste Sätze ohne Werte aus dem Inhalt.
   - Bestehende Dienste (`apps/session/services/…`) aufrufen statt Logik zu kopieren. Was bisher die View um den Dienst
     herum tat (Rechte, Mandant, Meldung), entfällt dort.
   - **Prüfprotokoll:** `kontext.protokoll(aktion, objekt, **angaben)` für Modelle ohne Protokoll über Signale. Modelle
     in `AUDITED_MODELS` (`apps/session/signals.py`, etwa Sitzung, Vorlage, Tagesordnungspunkt) protokollieren beim
     `save()` selbst; `@befehl` sorgt dafür, dass auch diese Einträge die Person des Befehls nennen
     (`audit.im_befehl`). Angaben ohne Inhalte von Vorlagen, Niederschriften und Anträgen.
   - **Ereignisse:** Für Objekte des RIS-Bestands (Sitzung, Tagesordnungspunkt, Vorlage, Datei …) nutzen die Dienste
     `hub_events.track(tenant)` (Abschnitt 3); im Handler aufgerufen landen die Ereignisse im selben Commit wie die
     Änderung. Ein eigenes Ereignis eines Moduls mit `publish()` im Handler, mit Vertrag in `hub/contracts`. Nie aus der
     View.
   - **E-Mails und andere Folgen außerhalb der Datenbank** mit `transaction.on_commit(…, robust=True)` im Handler:
     Sie laufen erst nach dem Festschreiben, auf beiden Wegen. Tests führen sie mit
     `django_capture_on_commit_callbacks(execute=True)` aus.
   - **Dateien** gehen als Anlage des Befehls mit (`ausfuehren(…, anlagen={sha256: datei})`); der Inhalt nennt Name,
     Größe und SHA-256, der Handler prüft, dass die Datei dazu passt (Muster: `apps/session/befehle/anlagen.py`).
   - **Quittung:** `kontext.quittung(objekt, **daten)` mit der Kennung des Objekts; `daten` nur Kennungen und Codes.
5. **Registrieren.** In `register()` von `apps/session/befehle/__init__.py` das Modul importieren
   (`from . import <bereich>  # noqa: F401`). Fehlt der Vertrag, passt der Eigentümer nicht oder ist ein Recht unbekannt,
   bricht der Start ab (`ImproperlyConfigured`).
6. **View umstellen.**

   ```python
   from ..befehle import ausfuehren
   from ..befehle.textbausteine import ANLEGEN


   class TextblockManageView(SessionViewMixin, View):
       permission_required = "manage_settings"   # Zugang zur Seite; der Befehl prüft selbst noch einmal

       def post(self, request, tenant_slug):
           inhalt = {"title": request.POST.get("title", "").strip(), "content": request.POST.get("content", "").strip()}
           ergebnis = ausfuehren(request, ANLEGEN, inhalt)
           if ergebnis.ok:
               messages.success(request, "Textbaustein angelegt.")
           else:
               messages.error(request, ergebnis.meldung)   # oder ergebnis.in_formular(form)
           return redirect(...)
   ```

   - Die View liest nur das Formular in die Form des Vertrags (Leerraum am Rand weg, Zahlen als `int`, Haken als
     `bool`). Prüfen tut der Vertrag bzw. die Fachfunktion; die View prüft nichts doppelt.
   - Kein `transaction.atomic()` um `ausfuehren` (sonst `NestedTransactionError`).
   - Nach dem Anlegen führt `ergebnis.quittung.aggregate_id` zum neuen Objekt.
   - Mit einem Django-Formular: `ergebnis.in_formular(form)` setzt die Fehler an die Felder gleichen Namens.
   - Lesen (Kontext der Seite, Listen) bleibt in der View bzw. in den Selektoren.
7. **Formular schützen.** In das Template `{% load befehle %}` und im Formular nach `{% csrf_token %}`
   `{% idempotenzschluessel %}`. Ein doppelt abgeschicktes Formular wirkt dann nur einmal. Nur für Formulare, nach denen
   die Seite neu lädt; Formulare, die ohne Neuladen mehrfach senden (HTMX), lassen das Feld weg.
8. **Erzeugte Dateien und Ratchet.**

   ```bash
   cd mandari && python manage.py schnittstelle_beschreibung && cd ..   # docs/schnittstelle/openapi.json
   python scripts/check_event_contracts.py --write-catalog              # docs/EREIGNISKATALOG.md
   python scripts/check_view_writes_ratchet.py --update                 # Baseline sinkt
   python scripts/check_schnittstelle.py                                # Befehlsparität (ohne Ausnahmen)
   ```

9. **Tests** nach dem Muster von `apps/session/tests/test_befehle_textbausteine.py`: Oberfläche (Meldung, Objekt,
   Prüfprotokoll), Schnittstelle mit Browser-Sitzung und mit Access-Token samt „API-Zugang“, fehlendes Recht (403),
   Objekt eines anderen Mandanten (404), Fehler am Feld (422). Dass jeder freigegebene Befehl eine Operation hat und ohne
   Anmeldung 401 antwortet, prüft `hub/api/tests/test_befehle.py` von selbst. `hub/api/tests/test_befehle_ein_weg.py`
   prüft je Befehl mit dem ersten Beispiel des Vertrags, dass Oberfläche, Browser-Sitzung und Access-Token denselben
   Handler des Eigentümers erreichen, und dass kein Code die Fachfunktion an Dispatcher und Rechten vorbei aufruft.
10. **CHANGELOG** unter `[Unreleased]` ergänzen.

### 6.3 Regeln

- Views schreiben nicht über das ORM (Ratchet K9). Neue Funktionen entstehen nur als Befehl.
- Ein Weg: Oberfläche und Schnittstelle rufen denselben Befehl, keine zweite Prüfung in der View. Fachfunktionen ruft
  nur der Dispatcher; wer im Code eine braucht, sendet den Befehl (`ausfuehren`, sonst `InProcessClient`).
- Jede Fachfunktion hat ein Recht; Objekte nur über `kontext.hole` bzw. Abfragen mit dem Mandanten.
- Quittung, Meldungen und Protokoll ohne Inhalte.
- Geheimnisse nie in die Quittung: Quittungen bleiben gespeichert und kommen bei Wiederholung zurück. Ein Token,
  das die Gegenseite einmal sehen muss, erzeugt der Aufrufer und schickt es im Inhalt mit; gespeichert wird nur
  sein Hash (`session.api_token.create`).
- Ausnahme vom Recht: Wer erst durch den Befehl in den Mandanten kommt (Annahme einer Einladung,
  `session.invitation.accept`), hat dort noch kein Recht. Solche Befehle registrieren sich mit `command_handler` und
  der Freigabe von Session und prüfen Mandant, Person und Nachweis (Token aus dem Link) selbst.
- Befehle sind synchron; Folgen in anderen Modulen laufen über Ereignisse.
- Ein Befehl gehört dem Modul, dessen Daten er ändert. Braucht Work etwas in Session, sendet es einen Befehl an Session.

### 6.4 Häufige Fehler

| Meldung | Ursache |
|---|---|
| `ImproperlyConfigured: Handler für … kein Vertrag im Register` | Vertrag fehlt oder Name bzw. Version weichen ab |
| `ImproperlyConfigured: … liegt in …, Eigentümer ist …` | Fachfunktion nicht unter dem Paket aus `x-owner` |
| `ImproperlyConfigured: Befehl …: Recht fehlt oder ist unbekannt` | `recht` nicht in `apps/session/permissions.py` |
| `ImproperlyConfigured: … hat kein Feld tenant` | `kontext.hole` ohne Bezug zum Mandanten |
| `NestedTransactionError` | `ausfuehren` in `transaction.atomic()` (View oder Test) |
| Meldung nennt `title` statt „Titel“ | Feld im Vertrag ohne `title` |
| 422 `idempotenzschluessel-wiederverwendet` | `{% idempotenzschluessel %}` in einem Formular, das ohne Neuladen mehrfach sendet |
| `docs/schnittstelle/openapi.json ist veraltet` | Schritt 8 vergessen |

### 6.5 Work

Work hat denselben Helfer unter `apps/work/befehle` (Issue #1590): Mandantenbereich `work` mit dem Kurznamen der
Organisation (`/api/mandari/v1/work/<organisation>/befehle/…`), Mandant `org:<uuid>`, Person als aktive Mitgliedschaft
in der Organisation, Rechte aus `apps.common.permissions.PERMISSIONS` über `Membership.has_permission` (alle Rechte aus
`recht` nötig), Scope `work:schreiben`. `Kontext` hat `organization`, `membership`, `darf(recht)`, `inhalt`, `hole()`
(über das Feld `organization` oder einen Bezug wie `motion__organization=…`), `texte()`, `protokoll()` und
`quittung()`. Das Prüfprotokoll ist das Änderungsprotokoll der Organisation (`apps.work.faction.audit.log_event`, mit
Hash-Kette) mit der handelnden Mitgliedschaft und dem Weg. Zugriff auf ein Dokument prüft die Fachfunktion mit
`Motion.can_access` bzw. `can_edit`; was die Person nicht sehen darf, ist 404. Aus einer Work-View
`from apps.work.befehle import ausfuehren` (Organisation aus `request.organization`); JavaScript des Editors sendet an
die Operation mit Browser-Sitzung und `X-CSRFToken` (`befehlSenden` in `frontend/alpine/document-editor.ts`). Erste
Befehle: `work.document.set_draft_mark` und `work.template.create_from_document` (`apps/work/befehle/dokumente.py`, Tests in
`apps/work/tests/test_befehle_dokumente.py`).

Die Organisation (Mitglieder, Einladungen, Gäste, Selbstregistrierung, Rollen, Themen) läuft über 31 Befehle in
`apps/work/befehle/mitglieder.py`, `einladungen.py`, `rollen.py` und `themen.py` (Tests in
`apps/work/tests/test_befehle_organisation.py`). Die Fachregeln bleiben in den Diensten
(`apps/work/organization/services.py`, `auslauf.py`); ihre Hindernisse (`ServiceError`) kommen mit demselben Satz als
422 `unzulaessig`, „schon vorhanden“ als 409 `schon-vorhanden` (`apps/work/befehle/_dienste.py`). Dazu:

- **Ohne Mitgliedschaft:** `@befehl(name, ohne_mitgliedschaft=True)` für Personen, die noch nicht Mitglied sind
  (`work.invitation.accept`); `Kontext.membership` ist dann `None`, `Kontext.person` das Konto. Seiten außerhalb einer
  Organisation rufen `ausfuehren(request, name, inhalt, organisation=…)`.
- **Prüfprotokoll:** Während eines Befehls nennen auch Einträge, die Dienste ohne ausdrückliche Mitgliedschaft
  schreiben, die Mitgliedschaft des Befehls (`apps.work.faction.audit.im_befehl`), auch über die Schnittstelle.
- **Daten der Mandantenverwaltung:** Mitgliedschaften, Einladungen, Rollen, Themen, Verwaltungskontakte, Ratsfraktionen
  und Spalten der Organisation schreibt nur `apps.tenants` (`apps/tenants/schreiben.py`, K1). Work ruft diese
  Funktionen in der Transaktion seines Befehls auf; ein eigener Befehl der Mandantenverwaltung ginge nicht, weil Befehle
  nicht geschachtelt laufen. K1 Work → Mandantenverwaltung sinkt damit von 16 auf 1; seit die Demodaten ebenfalls über
  diese Funktionen und `apps/accounts/demokonten.py` laufen (`setup_demo_work_bestand`, Abschnitt 5.1), auf 0.

Weitere Bausteine für Work (Issue #1590, Aufgaben, Termine, Support, Benachrichtigungen, Start):

- **Formulare:** Prüft eine Seite mit einem Django-Formular des Fachmoduls (`TaskForm`, `TerminForm` …), prüft die
  Fachfunktion mit demselben Formular (`formulare.pruefen(form, felder)`, 422 mit dem Satz des Formulars je Feld des
  Vertrags). Die View zeigt die Fehler am gebundenen Formular der Seite, ohne es noch einmal zu prüfen
  (`formulare.ins_formular(form, ergebnis, felder)`). Heißen Felder im Vertrag anders als im Formular, steht die
  Zuordnung beim Befehl (`TERMIN_ZUM_FORMULAR`). Pflichtangaben, die das Formular prüft, haben im Vertrag kein
  `minLength`, damit die Seite den Satz des Formulars zeigt.
- **Dateien:** `formulare.anlagen(dateien)` (View) liefert Angaben (Name, Größe, SHA-256) und Anlagen des Befehls,
  `formulare.dateien(kontext, feld)` (Fachfunktion) gleicht beides ab; über die Schnittstelle kommt die Datei als Teil
  `attachment` einer Anfrage mit `multipart/form-data` (#1638), fehlt sie, 422 am Feld. Textdateien wie der
  Aufgabenimport gehen als Text im Inhalt mit (`work.task.import`) und laufen so auf beiden Wegen. Mehrere Dateien
  gehen in einem Befehl (`work.document.import`, `work.document_attachment.create`); was je Datei scheitert, nennt die
  Quittung mit Stelle und Code, die Seite macht daraus ihre bisherigen Meldungen.
- **Schritte außerhalb der Transaktion:** Befehle laufen nicht geschachtelt und immer in ihrer Transaktion. Was ohne
  offene Transaktion laufen muss (ein Befehl an ein anderes Modul, ein Versand per E-Mail), geschieht vorher; danach
  hält ein eigener Befehl das Ergebnis fest. Beispiel Einreichung: `submission.submit` bei Session bzw. der Versand per
  E-Mail, danach `work.document.record_submission` (`apps/work/befehle/einreichung.py`). Über die Schnittstelle sendet
  eine Anwendung beide Befehle nacheinander; den Versand per E-Mail startet bisher nur die Seite.
- **Eigenes der Person:** `@befehl(name, recht=EIGENES)` für Befehle, die nur Angaben der Person selbst ändern
  (eigene Benachrichtigungen, zurückgestellte Hinweise); es genügt die aktive Mitgliedschaft, auch als Gast. Kein
  Eintrag im Änderungsprotokoll der Organisation.
- **Namen:** Das letzte Wort eines Befehls darf nicht wie eine Vergangenheit aussehen (`set`, `read`, `-ed`), sonst
  hält die Vertragsprüfung den Namen für ein Ereignis: `work.notification.mark_seen` statt `mark_read`.

Für Views mit `permission_require_all = False` nimmt `@befehl` `alle=False` (eines der Rechte genügt). Befehle, die
Gäste mit Freigabe senden dürfen (Speichern, Kommentieren), tragen `gaeste=True`: Gäste haben keine Rechte in der
Organisation, die Fachfunktion prüft ihren Zugriff über die Freigabe des Objekts. Interne Daten von Work sind eigene
`mandari:`-Typen, nie OParl-Typen: Ein Antrag der Fraktion heißt `work.document.*`, nicht `paper`. Anträge und Anfragen
(`apps/work/befehle/antraege.py`, `antrag_details.py`, `antrag_freigaben.py`, `dokument_einstellungen.py`) zeigen das
Muster für JSON-Endpunkte: Die View übersetzt das Problem in ihre bisherige Antwort (`views/_helpers.befehl_fehler`,
422 wie bisher als 400), Konflikte mit Angaben des Servers (Stand, Fingerabdruck, Namen der Gäste) stehen als
Erweiterung im Problem. Offene Editoren laden nach dem Festschreiben neu (`apps/work/motions/neuladen.py`).

Die Sitzungsvorbereitung (`apps/work/befehle/vorbereitung.py`, 17 Befehle) zeigt zwei weitere Muster. Legte eine
Seite beim Ansehen etwas an (die Vorbereitung einer Sitzung), holt oder legt es der erste schreibende Befehl an;
die Seite liest ohne Anlegen. Liefert ein JSON-Endpunkt das neue Objekt zurück, liest die View es nach dem Befehl
über die Kennung der Quittung neu (`selectors`), denn die Quittung trägt nur Kennungen und Codes. Echtzeit-Ereignisse
der Dienste gehen mit `transaction.on_commit` erst nach dem Festschreiben hinaus.

## 7. Abfragen zwischen Modulen

Stand: 6. Dezember 2026 · Issue #1590 · Entscheidung: [API-first ohne Ausnahme](adr/20261128-api-first-ohne-ausnahme.md),
Nachtrag vom 06.12.2026

Geschrieben wird über Befehle (Abschnitt 6). Liest ein Fachmodul Daten, die einem anderen gehören, stellt es dem
Eigentümer eine Abfrage (`hub/abfragen.py`) statt dessen Modelle oder Dienste zu importieren:

```python
# Eigentümer (apps/session/abfragen.py, geladen aus AppConfig.ready, nur bei eingeschaltetem Modul)
@abfrage_handler("session.invitation.portal_list")
def portal_list(abfrage: Abfrage) -> dict[str, Any]:
    tenant = _mandant(abfrage)                  # Mandant aus abfrage.mandant, sonst 404
    person = _person(abfrage, tenant)           # Rechte aus abfrage.akteur nach dem Rechtemodell von Session
    return {"person": ..., "invitations": [...]}

# Aufrufer (apps/work/meetings/ladungen.py)
daten = abfragen("session.invitation.portal_list", mandant=f"session:{kennung}", akteur=f"user:{user.pk}")
```

Regeln:

- Name `<modul>.<objekt>.<sicht>`; der Bereich nennt den Eigentümer (`session`, `work`, `portal`), der Handler liegt in
  dessen Paket (geprüft beim Anmelden).
- Ergebnis nur aus JSON-Werten (Zeitpunkte ISO 8601, Kennungen als Zeichenkette), Dateien als `Datei`; geprüft bei
  jedem Aufruf. Der Aufrufer baut daraus seine eigenen Objekte für Seiten und Vorlagen.
- Rechte prüft der Eigentümer wie bei seinen Befehlen. Fehler als `CommandError`: 404 unbekannt oder unsichtbar, 403
  ohne Recht, 422 ungültige Parameter, 501 Abfrage nicht angemeldet (Modul abgeschaltet). Der Aufrufer behandelt 501
  wie „nicht verbunden“. Den Rückmeldestand eingereichter Anträge hält Work zusätzlich selbst fest und zeigt ihn bei
  abgeschaltetem Session als zuletzt bekannten Stand mit Datum (#1590); die Abfrage liefert dann weiter nichts.
- Keine Transaktion, kein Idempotenzschlüssel, keine Quittung: Eine Abfrage schreibt nichts.

| Abfrage | Eigentümer | Zweck |
|---|---|---|
| `session.api_token.status` | Session | Stand des Einreichungs-Tokens einer Verbindung (Hash), Name und Zustand des Mandanten |
| `session.invitation.portal_list` | Session | anstehende Ladungen der Person im Portal von Work |
| `session.invitation.portal_recipient` | Session | ein Versand an die Person mit Sitzung, Person und Rückmeldefrist |
| `session.invitation.portal_agenda` | Session | Tagesordnung eines Versands als PDF in der Fassung, die der Person zusteht |
| `session.person.names` | Session | Namen von Personen des Mandanten (benachrichtigte Stellvertretungen) |
| `session.mandate.own` | Session | Verwaltungen, bei denen das Konto des Auslösers mit einer Person verknüpft ist, mit der Adresse von „Meine Entschädigung“ (Issue #152) |
| `session.faction_meeting.report_state` | Session | nimmt die Verwaltung Fraktionssitzungen an, welche Fraktion und welche Konten kennt sie, wie steht die Meldung zu dieser Sitzung (Issue #152) |
| `work.factionmeeting.confirmed_attendance` | Work | Tag, Zeiten und bestätigte Anwesende einer Fraktionssitzung als Konten, ohne Titel, Tagesordnung und Gäste (Issue #152) |
| `session.api_token.lookup` | Session | Verwaltung und Stand eines Tokens zu einem Hash, zum Verbinden einer Organisation |
| `session.application.feedback` | Session | Rückmeldestand eines Antrags für die einreichende Organisation (Form der Session-API v1) |
| `session.application.paper_references` | Session | veröffentlichte Drucksachennummern zu Anträgen einer Organisation (Listen) |
| `session.application.submission` | Session | ein Antrag, den der Auslöser für die Organisation eingereicht hat (Quittung festhalten, Meldung) |
| `session.application.submitted_list` | Session | die letzten Einreichungen einer Organisation (Einstellungen › Einreichung) |
| `session.application.target_organizations` | Session | Gremien, an die sich ein Antrag richten kann |
| `session.application.attachment_check` | Session | Gründe, aus denen Dateien nicht als Anhang angenommen würden |
| `session.implementation.states` | Session | interner Umsetzungsstand und Frist der Beschlüsse einer Organisation, Treffer der Suche in der Zuständigkeit (Beschlusskontrolle aus dem Bestand, #538) |
| `session.implementation.details` | Session | Zuständigkeit, interner Vermerk, Stand und Frist ausgewählter Beschlüsse (höchstens 200, eine Seite der Liste oder die Detailseite) |

Typen, die Eigentümer und Leser teilen, liegen als Vertrag in der Drehscheibe, nicht in einem der Module: der
Rückmeldestand (`Feedback`, `Station`, `Decision`) in `hub/contracts/rueckmeldestand.py`. Session baut ihn, Work liest
ihn aus beiden Wegen (dieselbe Installation über die Abfrage, eine andere über die Session-API v1) mit derselben
Funktion zurück.
Ebenso der Beschlussstand der Verwaltung in `hub/contracts/beschlussstand.py` (#538): JSON-Schema je Abfrage und
Version (`VERSION`), dazu die Typen `Staende` und `Angaben`. Session liefert nur öffentliche, entschiedene
Tagesordnungspunkte öffentlicher Sitzungen der aktiven Mandanten, die mit den Kommunen der Organisation verknüpft
sind. Work liest das Ergebnis nur über `staende_lesen` und `angaben_lesen`; ein Ergebnis, das nicht zum Schema passt,
behandelt Work wie „nicht verbunden“ und zeigt nur den öffentlichen Stand. Eine neue, unverträgliche Fassung bekommt
eine neue Version, Felder kommen nur mit neuer Version dazu.

### 7.1 Hinweise zwischen Modulen

Muss ein Modul seinen Stand **im selben Request** nachführen, wenn sich bei einem anderen etwas ändert, meldet der
Eigentümer einen Hinweis (`hub/hinweise.py`) statt dass der Leser Signale auf fremden Modellen anmeldet:

```python
# Eigentümer (apps/session/rueckmeldung_hinweise.py): Signale auf den eigenen Modellen
hinweise.melden("session.application.feedback_update", application=str(application_id))

# Empfänger (apps/work/motions/signals.py, aus AppConfig.ready)
hinweise.empfangen("session.application.feedback_update", feedback_changed)  # → on_commit: Stand abfragen
```

- Synchron, im selben Prozess und in derselben Transaktion wie die Änderung; der Empfänger entscheidet, was er nach dem
  Commit tut. Ein Fehler des Empfängers wird protokolliert und erreicht den Absender nie.
- Daten sind Kennungen als Text; was der Empfänger braucht, liest er über die Abfragen des Absenders nach.
- Alles, was warten darf oder andere Installationen erreichen soll, ist ein Ereignis (Abschnitte 2 und 3), kein Hinweis.

| Hinweis | Absender | Empfänger |
|---|---|---|
| `session.application.feedback_update` | Session: Antrag, Vorlage, Station, TOP oder Sitzung geändert | Work: Rückmeldung ans Dokument nach dem Commit (#316) |
