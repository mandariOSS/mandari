# Anbindung an einen Protokolldienst

Aufnahme, Transkript und Entwurf der Niederschrift entstehen in einem eigenen Dienst außerhalb von mandari, dem
Protokolldienst. Session meldet ihm den Ablauf der Sitzung aus dem Cockpit und nimmt seine freigegebenen Entwürfe als
Vorschlag für die Niederschrift zurück. Die Kopplung läuft nur über Schnittstellen:

| Richtung | Weg | Inhalt |
|---|---|---|
| Session → Protokolldienst | OParl je Mandant (lesend, [SESSION_OPARL_API.md](SESSION_OPARL_API.md)) | Sitzungen und öffentliche TOPs; der Dienst übernimmt sie und kennt sie unter ihrer OParl-Kennung |
| Session → Protokolldienst | Ereignis-Schnittstelle des Dienstes (`POST /api/v1/meetings/{id}/events`) | TOP-Aufruf, Unterbrechung, Abstimmungsergebnis aus dem Cockpit |
| Protokolldienst ← Session | [Ereignisfeed](#ereignisfeed-sitzungen-aus-dem-feed-statt-abfrage) (`GET /api/mandari/v1/protokolldienst/{mandant}/ereignisse/`) | Sitzungen, Ablauf im Cockpit, Ergebnisse, Rückmeldung zu den Vorschlägen; nur Öffentliches |
| Protokolldienst → Session | Bereich `protokolldienst` der Schnittstelle (`/api/mandari/v1/protokolldienst/`) | Entwurf je TOP: Protokolltext, Beschlusstext, Abstimmungsergebnis |
| Anmeldung | OpenID Connect ([schnittstelle/anmeldung.md](schnittstelle/anmeldung.md)) | Konten des Dienstes über das mandari-Konto (E-Mail, verifiziert) |

Code: `apps/session/protokolldienst/` (Ereignisfeed `ereignisse.py` auf `hub/api/ereignisfeed.py`), Einstellungen
`apps/session/views/protokolldienst.py`, Modelle
`SessionProtokolldienst`, `SessionProtokolldienstMeldung`, `SessionNiederschriftVorschlag` (Migration
`session.0071`), Tests `apps/session/tests/test_protokolldienst*.py`.

## Einrichten

1. Beim Protokolldienst einen API-Schlüssel für den Mandanten anlegen, mit den Rechten `meetings:read` und
   `events:write`. Der Dienst übernimmt die Sitzungen über die OParl-Schnittstelle des Mandanten; die muss dafür
   freigeschaltet sein.
2. In Session unter Einstellungen › Datenschutz und Zugänge › Protokolldienst (Recht „Einstellungen verwalten“) die
   Adresse des Dienstes und den Schlüssel eintragen, einschalten, „Verbindung prüfen“.
3. Für den Rückweg richtet der Betrieb im Admin unter Anwendungen ein Dienstkonto ein: Client Credentials mit
   dem öffentlichen Schlüssel des Dienstes (private_key_jwt, RFC 7523), Bindung „Session-Mandant“ an diese
   Verwaltung, Scope `niederschrift:vorschlagen`, für den [Ereignisfeed](#ereignisfeed-sitzungen-aus-dem-feed-statt-abfrage)
   dazu `sitzungsereignisse:lesen`. Der Protokolldienst holt sich damit Access-Tokens unter `/oauth/token/`. Die
   Einstellungsseite zeigt die Dienstkonten mit Bindung an die Verwaltung. Voraussetzung ist der eingeschaltete
   OpenID-Connect-Anbieter (`OIDC_PROVIDER_ENABLED`); ohne ihn gilt kein Token.

Der API-Schlüssel des Dienstes liegt mit dem Mandantenschlüssel verschlüsselt in `api_key_encrypted`
([KRYPTOKONZEPT.md](KRYPTOKONZEPT.md)). Für den Rückweg kennt Session kein eigenes Geheimnis: Das Dienstkonto
meldet sich wie jeder gebundene Dienst am OpenID-Connect-Anbieter an ([schnittstelle/anmeldung.md](schnittstelle/anmeldung.md)).
Jede Änderung steht im Prüfprotokoll des Mandanten, nie ein Schlüssel.

**Über die Schnittstelle:** Dieselben Einstellungen sind Befehle der gemeinsamen Schnittstelle
(`POST /api/mandari/v1/session/<mandant>/befehle/<befehl>/v1`, Scope `sitzung:schreiben`, Recht „Einstellungen
verwalten“, mit einem Access-Token dazu „API-Zugang“; [DATENDREHSCHEIBE.md](DATENDREHSCHEIBE.md), Abschnitt 6):

- `session.protocol_service.configure`: `enabled`, `base_url` und optional `api_key`. Ohne `api_key` bleibt der
  gespeicherte. Fehler stehen am Feld (422).

**Adresse:** nur `https` und ein öffentlicher Host. Für einen Dienst im eigenen Netz trägt der Betrieb dessen Host in
`PROTOKOLLDIENST_ERLAUBTE_HOSTS` ein (kommagetrennt); ist die Liste gesetzt, sind nur diese Hosts zulässig. Auch dann
gilt `https`: `http` erlaubt erst `PROTOKOLLDIENST_HTTP_ERLAUBT=true`, und nur für diese Hosts, denn der API-Schlüssel
ginge sonst im Klartext über das Netz; ohne die Freigabe sendet der Client ihn nicht (Fehler `nur_https`). Beim Abruf
verbindet der Client nur mit geprüften öffentlichen Adressen (`safe_fetch`, streng) und folgt keinen Weiterleitungen;
freigegebene Hosts sind davon ausgenommen. Antworten liest er höchstens 2 MiB weit.

**Worker:** Zugestellt wird im Auftrag `apps.session.protokolldienst.auftraege.zustellen` in der Warteschlange
`adapter`, die der Dienst `worker` bedient. Ohne Worker bleiben Meldungen wartend; das Cockpit läuft trotzdem.

## Hinweg: Meldungen aus dem Cockpit

Das Cockpit (`cockpit_service`) legt in der Transaktion seiner Aktion Zeilen im Postausgang an
(`protokolldienst.meldungen`) und reiht nach dem Commit den Auftrag ein, immer im Journal der Aufträge, auch ohne
`TASKS_BACKEND=journal`. Es wartet nie auf den Dienst. Ohne eingeschaltete Anbindung und bei nichtöffentlichen
Sitzungen entsteht nichts.

| Aktion im Cockpit | Meldung | Nutzdaten |
|---|---|---|
| öffentlicher TOP aufgerufen | `agenda_item_changed` | `number`; die Zustellung ergänzt `agenda_item` (Kennung beim Dienst), wenn er die Nummer kennt |
| nichtöffentlicher TOP aufgerufen | `pause_started` | `reason: nichtoeffentlich`, keine Nummer |
| Einwohnerfragestunde aufgerufen | `agenda_item_changed`, dann `pause_started` | `number`, `reason: einwohnerfragestunde` |
| Sitzung unterbrochen | `pause_started` | `reason: unterbrechung` |
| Unterbrechung beendet, nächster öffentlicher TOP | `pause_ended` | Grund der offenen Pause |
| Abstimmung geschlossen, TOP vertagt | `vote_result` | `outcome` (`adopted`, `rejected`, `postponed`, …), bei angenommen oder abgelehnt `yes`, `no`, `abstain`, `unanimous`; nur öffentliche TOPs |

- **Nur öffentliche Angaben:** keine Namen, keine Texte, keine Einzelstimmen, nichts aus dem nichtöffentlichen Teil.
  Eine Rednerliste führt Session nicht; Rednerwechsel meldet es deshalb nicht.
- **Pausen überlappen nie.** Es gibt höchstens eine offene Pause. Sie beginnt mit einer Unterbrechung oder einem
  geschützten TOP und endet erst, wenn die Sitzung nicht unterbrochen ist und ein öffentlicher TOP aufgerufen wird.
  Das Ende eines geschützten TOP allein beendet sie nicht. Der Dienst verarbeitet Pausen nie, auch wenn er den TOP
  nicht kennt.
- **Zuordnung:** Die Zustellung sucht die Sitzung beim Dienst über ihre OParl-Kennung
  (`GET /api/v1/meetings` drei Tage um den Beginn) und die TOPs über ihre Nummer (`GET /api/v1/meetings/{id}`).
  Jede Meldung trägt Quelle `session` und `external_id` `mandari-session:<Kennung der Meldung>`; Wiederholungen
  speichert der Dienst nur einmal.
- **Wiederholung:** Kennt der Dienst die Sitzung noch nicht, ist er nicht erreichbar oder überlastet, wiederholt der
  Runner den Auftrag (zwölf Versuche, zusammen etwa sechs Stunden). Lehnt er den Schlüssel ab (401, 403) oder die
  Meldung (400, 413, 422), ist sie fehlgeschlagen. Ein Ergebnis zu einem TOP, den der Dienst nicht kennt, ebenfalls
  (`top_unbekannt`). Den Stand (letzte Zustellung, letzter Fehler, wartende Meldungen) zeigt die Einstellungsseite.
- **Aufbewahrung:** Zugestellte Meldungen löscht der Auftrag nach 30 Tagen; mit der Sitzung gehen alle.

Das Cockpit hat dafür die Aktionen „Sitzung unterbrechen“ und „Unterbrechung beenden“ (`SessionMeeting.interrupted_at`);
ein TOP-Aufruf und das Schließen der Sitzung beenden die Unterbrechung, während der Unterbrechung wird nicht
abgestimmt ([SESSION.md](SESSION.md#3-sitzungscockpit)).

**Dieselben Meldungen als Ereignisse:** In derselben Transaktion schreibt das Cockpit sie auch ins Journal der
Datendrehscheibe, damit der Dienst den Ablauf aus seinem [Ereignisfeed](#ereignisfeed-sitzungen-aus-dem-feed-statt-abfrage)
erfährt: TOP-Aufruf als `ris.broadcast.agenda_item_started` (Herkunft `sitzungsleitung`, TOP-Nummer in Normalform wie
`5` oder `1.1`; ein TOP ohne Ziffern in der Nummer meldet keinen Aufruf), Pause als `ris.broadcast.paused`, ihr Ende als
`ris.broadcast.resumed`, jeweils mit dem Grund. Die Übertragung (`broadcast`) ist der Ablauf der Sitzung im Cockpit,
der Abschnitt (`section`) der einzelne Aufruf. Abstimmungsergebnisse meldet die Abstimmung selbst
(`ris.voting.recorded`, `ris.resolution.adopted`). Das geschieht nur, wenn Session Ereignisse meldet (`SESSION_EVENTS`)
und die OParl-Schnittstelle des Mandanten freigeschaltet ist; sonst wäre nichts davon öffentlich.

## Rückweg: Entwürfe als Vorschlag

`POST /api/mandari/v1/protokolldienst/{tenant_slug}/niederschrift/vorschlaege/` mit
`Authorization: Bearer <Access-Token des Dienstkontos>` nimmt den Befehl `session.minutes_draft.propose` an
([EREIGNISKATALOG.md](EREIGNISKATALOG.md)); die Beschreibung steht in `docs/schnittstelle/openapi.json` (Bereich
„Protokolldienst“, Sicherheitsschema `mandariProtokolldienst`). `GET /api/mandari/v1/protokolldienst/{tenant_slug}/`
prüft die Verbindung. Ungültiges, abgelaufenes oder widerrufenes Token: 401. Token im Namen einer Person, ohne den
Scope, mit Bindung an einen anderen Mandanten oder bei ausgeschalteter Anbindung: 403 (`insufficient_scope`).

```json
{
  "meeting": "https://…/session/<mandant>/api/oparl/meeting/<kennung>/",
  "source_document": "0b8f4c1e-2d3a-4e5f-9a6b-7c8d9e0f1a2b",
  "revision": 2,
  "released_at": "2026-11-24T10:15:00+01:00",
  "items": [
    {"agenda_item": "https://…/session/<mandant>/api/oparl/agendaitem/<kennung>/",
     "draft_text": "…", "resolution_text": "…",
     "vote": {"yes": 21, "no": 3, "abstain": 1, "unanimous": false, "outcome": "adopted"}},
    {"number": "7", "draft_text": "…"}
  ]
}
```

- Der Schlüssel gilt nur für den Mandanten in der Adresse und nur, solange die Anbindung eingeschaltet ist; sonst 401.
  Höchstens 60 Anfragen je Minute und Mandant.
- Sitzung und TOPs über ihre OParl-Kennung, TOPs ohne Kennung (etwa nichtöffentliche) über die Nummer. Nicht
  zuzuordnende TOPs nennt die Antwort unter `unassigned`; ist keiner zuzuordnen, 422. Eine Sitzung eines anderen
  Mandanten: 404. Genehmigte Niederschrift: 409.
- `Idempotency-Key` ist empfohlen; ohne ihn gilt `protokolldienst.<Dokument>.<Fassung>`. Dieselbe Fassung mit anderem
  Inhalt ergibt 422. Eine neuere Fassung ersetzt offene Vorschläge desselben TOP.
- Die Quittung (201) nennt Eingangsnummer, Eingangszeit, Inhalts-Hash und die Zahl der Vorschläge.

**Vorschläge ändern die Niederschrift nicht.** Sobald eine Niederschrift angelegt ist, erscheinen sie auf ihrer Seite
unter „Vorschläge des Protokolldienstes“ (nichtöffentliche TOPs nur mit dem NÖ-Recht), gekennzeichnet als mit KI
erstellt ([KI.md](KI.md)). Mit dem Recht „Protokolle bearbeiten“ und solange die Niederschrift im Entwurf oder in der
Prüfung ist:

- **Übernehmen** schreibt den Entwurf als Protokolltext und den Beschlusstext in den TOP, beim nichtöffentlichen TOP in
  die nichtöffentlichen Felder. Das Abstimmungsergebnis nur, solange noch keins festgestellt ist, und mit denselben
  Prüfungen wie beim Bearbeiten (Zahl der Stimmberechtigten, Ergebnisregel des Landesprofils, Sperre bei
  Zugeschalteten); bei offener oder namentlicher Abstimmung bleiben die Summen aus den Einzelstimmen. Vorhandene Texte
  ersetzt die Übernahme. Unter der Sperre von Sitzung und Niederschrift, wie Cockpit und Bearbeiten.
- **Verwerfen** lässt die Niederschrift unverändert.

Beides sind Befehle der gemeinsamen Schnittstelle: `session.minutes_draft.accept` und `session.minutes_draft.reject`
mit `meeting` und `proposal` (Kennungen), dieselben Rechte wie auf der Seite. Eine nichtöffentliche Sitzung ohne
NÖ-Recht ist unbekannt (404); ein entschiedener, ersetzter oder nicht sichtbarer Vorschlag und eine genehmigte
Niederschrift ergeben 409 (`vorschlag-nicht-moeglich`). Die Quittung von `accept` nennt unter `hinweise`, was nicht
übernommen wurde (etwa das Ergebnis).

**Ereignisse:** Jede Übergabe meldet je angelegtem Vorschlag `ris.protocol.draft_proposed`, das Übernehmen
`ris.protocol.draft_accepted` und das Verwerfen `ris.protocol.draft_rejected`, im selben Commit. Die Nutzlast nennt nur
Kennungen: Vorschlag (`proposal`, wie in den Befehlen), Sitzung und TOP (kanonisch), Dokument und Fassung beim Dienst
(`source_document`, `revision`). Bei öffentlichen TOPs öffentlicher Sitzungen sind die Ereignisse `intern` und
erscheinen im Ereignisfeed des Dienstes, sonst `nichtoeffentlich` und nicht im Feed.

Beides steht im Prüfprotokoll des TOP, ohne Inhalte, mit dem Weg (Oberfläche oder Schnittstelle). Die Texte der Vorschläge sind mit dem Mandantenschlüssel
verschlüsselt, auch bei öffentlichen TOPs. Nach der Entscheidung, und wenn eine neuere Fassung einen offenen Vorschlag
ersetzt, löscht Session die Texte; es bleiben Fassung, Zeitpunkt und wer entschieden hat.

## Ereignisfeed: Sitzungen aus dem Feed statt Abfrage

Statt die Sitzungen des Mandanten regelmäßig über OParl abzufragen, liest der Dienst seinen Ereignisfeed (Issue #1592).
Der Feed nennt, was Session für diesen Mandanten an die Datendrehscheibe meldet ([DATENDREHSCHEIBE.md](DATENDREHSCHEIBE.md),
Abschnitt 3), mit Typ, Version, Zeitpunkt und der Nutzlast des Vertrags ([EREIGNISKATALOG.md](EREIGNISKATALOG.md)): nur
Kennungen und Codes. Inhalte wie Name und Beginn der Sitzung oder die Tagesordnung liest der Dienst über OParl unter der
Kennung, die der Eintrag nennt. Er braucht so keine eigene Schnittstelle: Er erfährt Änderungen aus dem Feed, liest über
OParl und gibt Ergebnisse als Befehl zurück (`session.minutes_draft.propose`). Die Meldungen an die Ereignis-Schnittstelle
des Dienstes (Hinweg) bleiben; der Feed liefert dasselbe einige Sekunden später, sobald der Sequenzierer die Ereignisse
nummeriert hat.

`GET /api/mandari/v1/protokolldienst/{tenant_slug}/ereignisse/?after=<cursor>&limit=<n>` mit
`Authorization: Bearer <Access-Token>`: Dienstkonto mit Bindung an den Mandanten, Scope `sitzungsereignisse:lesen`,
Anbindung eingeschaltet. Das Token holt der Dienst wie beim Rückweg ([schnittstelle/anmeldung.md](schnittstelle/anmeldung.md),
Client Credentials mit `private_key_jwt`), ein Token kann beide Scopes tragen
(`scope=sitzungsereignisse:lesen niederschrift:vorschlagen`).

| Typ | Wann | Nutzlast (Auszug) |
|---|---|---|
| `ris.meeting.scheduled`, `ris.meeting.changed` | Sitzung angelegt oder geändert, im Cockpit eröffnet oder geschlossen (`changed` mit `meetingState`) | `meeting`, `changed` |
| `ris.agendaitem.changed` | TOP angelegt, geändert, verschoben, abgesetzt | `agenda_item`, `meeting`, `change` |
| `ris.object.depublished` | Sitzung, TOP oder Abstimmung nicht mehr öffentlich oder gelöscht | `object_type`, `object`, `reason` |
| `ris.broadcast.agenda_item_started` | öffentlicher TOP im Cockpit aufgerufen | `broadcast`, `meeting`, `section`, `agenda_item`, `number`, `origin` |
| `ris.broadcast.paused` | Unterbrechung, nichtöffentlicher Teil oder Einwohnerfragestunde beginnt | `broadcast`, `meeting`, `reason` |
| `ris.broadcast.resumed` | die Pause endet | `broadcast`, `meeting`, `reason` |
| `ris.voting.recorded`, `ris.resolution.adopted` | Abstimmung erfasst, Beschluss, Vertagung | `agenda_item`, `meeting`, `result` |
| `ris.protocol.published` | öffentliche Fassung der Niederschrift veröffentlicht | `meeting`, `file` |
| `ris.protocol.draft_proposed`, `ris.protocol.draft_accepted`, `ris.protocol.draft_rejected` | eigener Vorschlag angenommen, übernommen, verworfen (nur öffentliche TOPs) | `proposal`, `meeting`, `agenda_item`, `source_document`, `revision` |

Antwort (gekürzt):

```json
{
  "data": [
    {
      "cursor": "q3Lk2…",
      "id": "5d0c8f1e-7a2b-4c3d-9e4f-0a1b2c3d4e5f",
      "type": "ris.broadcast.agenda_item_started",
      "version": 1,
      "occurred_at": "2026-11-24T17:03:12.481000Z",
      "meeting": "https://…/session/<mandant>/api/oparl/meeting/<kennung>/",
      "agenda_item": "https://…/session/<mandant>/api/oparl/agendaitem/<kennung>/",
      "data": {"broadcast": "…", "meeting": "…", "section": "…", "agenda_item": "…", "number": "7",
               "origin": "sitzungsleitung"}
    },
    {
      "cursor": "Vb81x…",
      "id": "8e1f0a2b-3c4d-4e5f-8a6b-7c8d9e0f1a2b",
      "type": "ris.broadcast.paused",
      "version": 1,
      "occurred_at": "2026-11-24T17:41:05.112000Z",
      "meeting": "https://…/session/<mandant>/api/oparl/meeting/<kennung>/",
      "agenda_item": null,
      "data": {"broadcast": "…", "meeting": "…", "reason": "nichtoeffentlich"}
    }
  ],
  "cursor": "Vb81x…",
  "next": null
}
```

- **Nur Öffentliches:** was die freigeschaltete OParl-Schnittstelle ausliefert. Den nichtöffentlichen Teil und die
  Einwohnerfragestunde nennt der Feed nur als Pause, ohne TOP. Rückmeldungen zu Vorschlägen für nichtöffentliche TOPs
  gibt es im Feed nicht.
- **Kennungen:** `meeting` und `agenda_item` sind die OParl-Kennungen, unter denen der Dienst Sitzung und TOP kennt,
  soweit die Schnittstelle sie ausliefert oder ausgeliefert hat, sonst `null`. Die Kennungen in `data` sind die
  kanonischen der Drehscheibe; `proposal` ist die Kennung des Vorschlags in Session.
- **Cursor:** Die Einträge stehen in der Reihenfolge des Journals. Der Dienst speichert `cursor` und liest mit
  `after=<cursor>` weiter; solange `next` gesetzt ist, liegen weitere Einträge vor. Ohne `after` beginnt der Feed beim
  ältesten aufbewahrten Ereignis. Ein Cursor gilt `OPARL_CHANGES_RETENTION_DAYS` Tage (mindestens 30). Ein abgelaufener
  Cursor ergibt 410: Dann gleicht der Dienst die Sitzungen über OParl neu ab und liest ohne `after` weiter. Ein Cursor des
  OParl-Änderungsfeeds gilt hier nicht.
- **Wiederholungen:** Nach einem Abbruch kann ein Eintrag erneut kommen, mit derselben `id`. Unbekannte Typen und Felder
  überspringt der Dienst.
- **Grenzen:** höchstens 60 Anfragen je Minute und Mandant (getrennt von denen der Vorschläge), höchstens 1000 Einträge je
  Seite. Ein Abruf alle paar Sekunden während einer Sitzung genügt. Antworten tragen `Cache-Control: private, no-store`.
- **Voraussetzung:** Session meldet Ereignisse (`SESSION_EVENTS` oder der Schalter am Mandanten nicht `aus`, Sequenzierer
  im Dienst `worker`); sonst 404. Ungültiges Token 401; Person, Token ohne den Scope, fremder Mandant oder ausgeschaltete
  Anbindung 403; ein Wert für `after`, der kein Cursor ist, 400.

Ein Abnehmer, gekürzt (Python mit httpx):

```python
import time

import httpx

FEED = "https://mandari.example/api/mandari/v1/protokolldienst/musterstadt/ereignisse/"


def folgen(token: str, cursor: str | None) -> None:
    with httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=10) as http:
        while True:
            antwort = http.get(FEED, params={"after": cursor} if cursor else {})
            if antwort.status_code == 410:
                cursor = sitzungen_ueber_oparl_abgleichen()  # Cursor abgelaufen: neu beginnen
                continue
            antwort.raise_for_status()
            seite = antwort.json()
            for eintrag in seite["data"]:
                verarbeiten(eintrag)  # idempotent über eintrag["id"]
                cursor = eintrag["cursor"]
                cursor_speichern(cursor)
            if seite["next"] is None:
                time.sleep(5)


def verarbeiten(eintrag: dict) -> None:
    match eintrag["type"]:
        case "ris.meeting.scheduled" | "ris.meeting.changed":
            sitzung_ueber_oparl_lesen(eintrag["meeting"])
        case "ris.broadcast.agenda_item_started":
            zeitmarke_setzen(eintrag["agenda_item"], eintrag["occurred_at"])
        case "ris.broadcast.paused":
            aufnahme_nicht_verarbeiten(eintrag["meeting"], grund=eintrag["data"]["reason"])
        case "ris.broadcast.resumed":
            aufnahme_wieder_verarbeiten(eintrag["meeting"])
        case "ris.protocol.draft_accepted" | "ris.protocol.draft_rejected":
            dokumentstand_nachfuehren(eintrag["data"]["source_document"], eintrag["data"]["revision"], eintrag["type"])
```
