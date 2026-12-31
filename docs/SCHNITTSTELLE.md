# Schnittstelle: Einstieg, Bereiche, gemeinsame Regeln

Grundlage: ADR [Eine Schnittstelle: API-first auf OParl, kommParl und OpenAPI](adr/20261105-eine-schnittstelle-api-first.md)
(Epic #1203), umgesetzt in #1205. Diese Seite beschreibt alles unter `/api/`: Einstieg und Beschreibung, die
kommParl-Profile, die Session-API v1 und die Provisioning-API. Die OParl-Ausgaben beschreiben
[OPARL_API.md](OPARL_API.md) (Aggregator, gemeinsame OParl-Regeln) und [SESSION_OPARL_API.md](SESSION_OPARL_API.md)
(je Session-Mandant), die Anmeldung für Anwendungen [schnittstelle/anmeldung.md](schnittstelle/anmeldung.md).

## Adressen

| Adresse | Inhalt |
|---|---|
| `GET /api/` | Einstieg: Verweis auf das OParl-System der Installation, `kommparl:conformsTo`, Beschreibung, Dokumentation, Bereiche |
| `GET /api/openapi.json` | eine OpenAPI-3.1-Beschreibung der angemeldeten Bereiche (Abschnitt [Bereiche anmelden](#bereiche-anmelden)) |
| `GET /api/docs/` | Swagger UI mit den lokalen Dateien von django-ninja (kein CDN) |

Die übrigen Adressen unter `/api/` bleiben unverändert; `hub/api/tests/test_schnittstelle.py` prüft das. Nicht alle
stehen in der gemeinsamen Beschreibung:

| Adresse | Beschreibung |
|---|---|
| `/api/v1/session/` | [Session-API v1](#session-api-v1), auch in der gemeinsamen Beschreibung |
| `/api/v1/befehle/` | [Befehle zwischen Installationen](#befehle-zwischen-installationen-542): Work einer anderen Installation reicht bei dieser Session ein; Vertrag sind die Schemas im Register, keine eigene Beschreibung |
| `/api/mandari/v1/<bereich>/<mandant>/befehle/` | [Befehle](#befehle-1588): jede Änderung als Befehl, auch in der gemeinsamen Beschreibung |
| `/api/mandari/v1/work/` | Abfragen von Work im Namen einer Person (`work:lesen`): Organisationen, Aufgaben, Anträge und Anfragen, Fraktionssitzungen, Termine ([Eigene Anwendungen](schnittstelle/eigene-anwendungen.md)), auch in der gemeinsamen Beschreibung |
| `/api/mandari/v1/fraktionen/` | öffentliche Sitzungen und Tagesordnungen einer Fraktion ohne Anmeldung (Token je Organisation, Nachfolger der Fraktions-API v1, #1590), auch in der gemeinsamen Beschreibung; öffentliche Doku: docs.mandari.de/work/fraktions-api/ |
| `/api/public/v1/` | Fraktions-API v1, **abgekündigt, Wegfall frühestens am 30.06.2027**: liefert dasselbe wie `/api/mandari/v1/fraktionen/` (dieselben Funktionen in `apps/work/faction/fraktions_api.py`), mit `Deprecation`, `Sunset` und `Link` auf den Nachfolger; eigene Beschreibung |
| `/api/provisioning/`, `/api/provisioning/v2/` | [Provisioning-API](#provisioning-api), nur für den Betreiber |
| `/api/insight/ki-bewertungen/` | Bewertungen der KI-Zusammenfassungen für das System des Betreibers ([Provisioning-API](#weitere-abrufe-mit-dem-schlüssel-der-version-2)) |
| `/api/stats/`, `/api/contact/` | Zahlen und Kontaktformular für die Website |

Außerhalb von `/api/` liegen der Datenkatalog (`/data/dcat/`, dazu dieselben Datensätze über CKAN-kompatible
Lese-Endpunkte unter `/data/ckan/`, [DCAT_KATALOG.md](DCAT_KATALOG.md)), der
OpenID-Connect-Anbieter (`/oauth/`, [Anmeldung](schnittstelle/anmeldung.md)) und der MCP-Server (`/insight/mcp`).
Auch sie stehen nicht in der gemeinsamen Beschreibung.

### Der Einstieg ist kein zweites OParl-System

In OParl ist die Adresse eines Objekts seine Kennung. Ein `System` unter `/api/` hätte entweder eine fremde
Kennung (zwei Adressen für ein Objekt, zwei Fassungen mit verschiedenem `ETag`) oder eine zweite Kennung. Beides
verwirrt Anwendungen, die Objekte an ihrer `id` erkennen. Der Einstieg ist deshalb ein eigenes Dokument und
verweist mit `system` auf das System des Aggregators (`/oparl/v1/system`).

`kommparl:conformsTo` nennt nur Kennungen, deren Anforderungen die Installation vollständig erfüllt (kommParl,
Kapitel 5): die Fassung `https://schema.kommparl.de/0.1/`, mit eingeschaltetem Änderungsfeed auch die Profile
Änderungsfeed und Snapshot. Dieselbe Grundliste steht seit #1216 am `System` beider
OParl-Ausgaben (`hub.api.kommparl.conforms_to`). Session ergänzt sie um die Profile Einreichung (bei eingeschaltetem
OpenID-Connect-Anbieter) und Nichtöffentliches (bei `OPARL_NONPUBLIC_ENABLED`), siehe unten. Die Profile Änderungsfeed
und Snapshot nennen beide Ausgaben, wenn die Installation den Feed anbietet (`OPARL_CHANGES_ENABLED`, alle
Muss-Anforderungen erfüllt, `PROFILES_FULFILLED`); die Session-Schnittstelle nur, wenn der Mandant seine Änderungen selbst
meldet (`SESSION_EVENTS=aktiv`). Seit #1229 nennt der Feed auch das einbettende Objekt, wenn sich ein eingebettetes
ändert (Profil Änderungsfeed, Abschnitt „Vollständigkeit und Reihenfolge“; ADR A10, Nachtrag #1229), und jede
Änderung des Bestands ergibt ein öffentliches Ereignis: auch Angaben, die mandari selbst ergänzt (erkannter Text,
Seitenzahl, Größe und Prüfsumme einer Datei, Zusammenfassung und Antragsteller einer Vorlage; `hub.ris.anreicherung`,
`ris.file.changed` mit `enriched`), und Dateien an nichtöffentlichen Tagesordnungspunkten (öffentliches Ereignis ohne
den Punkt). `modified` des Bestands ändert sich nur mit einem Ereignis; ohne Zeitstempel der Quelle gilt die letzte
Änderung mit Ereignis (`public_modified_at`, `manage.py modified_festschreiben` für Altbestand). In der
Session-Schnittstelle verschiebt eine erfasste Änderung, die nicht öffentlich ist, `modified` nicht
(`mapping.session.public_modified`). Das Profil Snapshot setzt das Profil Änderungsfeed voraus.

Die Fassung verlangt unter anderem jeden Zeitpunkt als `yyyy-mm-ddThh:mm:ss±hh:mm` (Kapitel „JSON-Ausgabe“). Beide
Ausgaben geben Zeitpunkte deshalb auf die Sekunde aus (`hub.ris.canonical.iso`), und die Konformitätsprüfung der Tests
prüft die Formate mit den Mustern der Spezifikation, ohne Ausnahme.

## OParl-Ausgaben nach kommParl (#1216)

Beide OParl-Ausgaben stehen mit den Schemas der kommParl-Spezifikation in der Beschreibung.

- **Übernommene Schemas:** `mandari/hub/api/kommparl/0.1/` enthält `schema/*.json` (Objekttypen im Format der
  OParl-Spezifikation) und `profiles/<Profil>/*.json` (JSON Schema 2020-12) unverändert, dazu `HERKUNFT.json` mit
  Repository, Commit, Datum, Lizenz (CC BY-SA 4.0, `REUSE.toml`) und Prüfsummen. Erneuern:
  `python scripts/kommparl_schemas.py --commit <sha>`, prüfen: `--pruefen` (auch ein Test).
- **Umwandlung im Code:** `hub.api.kommparl` wandelt die Objekttypen beim Erzeugen der Beschreibung in JSON Schema
  2020-12 um (`url` → `format: uri`, eingebettete Objekte → `$ref`, `type` → `const`, Texte nicht leer) und
  übernimmt die Profilschemas als Komponenten `Kommparl…` (ohne `$id`, `$defs` aufgelöst). Die frühere Datei
  `hub/api/oparl_types.py` ist entfallen; Beschreibung und Konformitätsprüfung (`hub/api/tests/konformitaet.py`)
  nutzen dieselben Schemas.
- **Ergänzungen** (`hub/api/openapi/oparl.py`), weil die Spezifikation sie nur im Text nennt: die sieben Werte von
  `organizationType` und `license` als URL (kommParl Kapitel 6), dazu die abgekündigten Eigenschaften
  `mandari:changes` und `mandari:snapshot` am Body. Eigene Felder erlaubt die Beschreibung wie bisher mit jedem
  Namensraum; dass `kommparl:`-Eigenschaften im Schema stehen, prüft die Konformitätsprüfung.
- **Änderungsfeed und Snapshot nach den Profilen** unter `…/kommparl/changes` und `…/kommparl/snapshot` (am Body
  `kommparl:changes`, `kommparl:snapshot`). Die ältere Form konnte nicht additiv angepasst werden: Die Profilschemas
  lassen keine Felder ohne Namensraum zu (`freshness`, `links.snapshot`, Kopfzeile des Snapshots) und legen andere
  Gründe, `links.next` nur bis zur letzten Seite, eine Schlusszeile und ein Fehlerobjekt nach OParl 1.1 fest.
- **Abkündigung:** `mandari:changes` und `mandari:snapshot` bleiben mit ihren Adressen bis frühestens 01.12.2027
  (12 Monate, [RELEASE_POLITIK.md](RELEASE_POLITIK.md#6-schnittstellen-und-abkündigung)). Die Beschreibung
  kennzeichnet Endpunkte und Eigenschaften mit `deprecated` und `x-sunset`, die Antworten tragen `Deprecation`,
  `Sunset` und den Nachfolger im Header `Link`. Die Beschreibung bleibt ohne brechende Änderung (oasdiff).

## Befehle (#1588)

Jede Datenänderung ist ein Befehl beim Eigentümer ([API-first ohne Ausnahme](adr/20261128-api-first-ohne-ausnahme.md));
die eigene Oberfläche ruft dieselben Befehle. Jeder freigegebene Befehl ist ohne weiteren Code eine Operation:

```http
POST /api/mandari/v1/<bereich>/<mandant>/befehle/<befehl>/v<version>
Authorization: Bearer <Access-Token im Namen einer Person>
Idempotency-Key: "<schlüssel>"
Content-Type: application/json

{ …Inhalt nach dem Vertrag in mandari/hub/contracts/schemas/<befehl>/v<version>.json… }
```

| Bereich | Mandant in der Adresse | Scope | Befehle |
|---|---|---|---|
| `session` | Kurzname des Session-Mandanten (wie in `/session/<kurzname>/`) | `sitzung:schreiben` | `session.*` (erstes Beispiel: `session.textblock.create`, `.update`, `.delete`) |

- **Code:** `hub/api/befehle.py` (Operation, Anmeldung), `hub/api/openapi/befehle.py` (Beschreibung, Bereich
  „Befehle“). Die Freigabe setzt der Eigentümer beim Registrieren (`hub.commands.Exposure`), den Mandantenbereich meldet
  er beim Start an (`hub.commands.TenantArea`). Für Session übernimmt beides `@befehl` aus `apps.session.befehle`.
- **Anmeldung:** Access-Token des OpenID-Connect-Anbieters im Namen einer Person mit dem Scope des Bereichs. Ein
  ungültiges Token ergibt 401 und fällt nie auf die Browser-Sitzung zurück; Dienst-Tokens 403, fehlender Scope 403 mit
  `error="insufficient_scope"`. Ohne `Authorization` gilt die Browser-Sitzung der eigenen Oberfläche, dann mit
  CSRF-Token (`X-CSRFToken`). Höchstens 120 Befehle je Person und Minute (429 mit `Retry-After`). Heikle Befehle
  (Rollen, Zugänge, Sicherheit, Datenexport) verlangen mit der Browser-Sitzung eine Anmeldung oder Bestätigung der
  letzten 15 Minuten, sonst 403 `bestaetigung-noetig` (`docs/ACCOUNT_SECURITY.md`); mit Access-Token nicht.
- **Rechte** prüft der Handler mit dem Rechtemodell des Moduls, wie in der Oberfläche. In Session braucht eine Anwendung
  dazu das Recht „API-Zugang“ der Person im Mandanten; mit der Browser-Sitzung nicht.
- **Antworten:** `201` mit der Quittung (`command`, `version`, `reference`, `received_at`, `content_hash`,
  `aggregate_id`, `data`), dieselbe bei Wiederholung mit demselben Schlüssel. Fehler nach RFC 9457: 400
  (Schlüssel fehlt, kein JSON-Objekt), 401, 403, 404 (Befehl, Mandant oder Objekt unbekannt), 405, 409 (fachlicher
  Konflikt), 413, 415, 422 (Vertrag verletzt, `errors` mit JSON-Pointer; Schlüssel für anderen Inhalt), 429, 500.
- **In der Beschreibung** stehen Mandant (je Bereich), `Idempotency-Key`, `X-Correlation-ID`, Quittung und Fehler
  einmal unter `components.parameters` (`befehl.mandant.<bereich>`, `befehl.idempotency-key`,
  `befehl.correlation-id`) bzw. `components.responses` (`befehl.quittung`, `befehl.fehler.<status>`); jede Operation
  verweist nur darauf. Neue gemeinsame Teile kommen ebenso dorthin, nicht in jede Operation.
- **Prüfprotokoll:** Der Eintrag des Mandanten nennt Person und Weg, bei der Schnittstelle die Anwendung (Client-ID).
- **Einen Befehl anlegen:** [DATENDREHSCHEIBE.md, Abschnitt 6](DATENDREHSCHEIBE.md#6-einen-befehl-anlegen).

## Profil Einreichung (#1228)

Anträge, Änderungsanträge und Anfragen einreichen, den Bearbeitungsstand abrufen, zurücknehmen und sich zur Ladung
zurückmelden: nach dem Profil Einreichung von kommParl (`https://schema.kommparl.de/0.1/profile/submission`, Kapitel
„Profil Einreichung“), je Session-Mandant. Code: `apps/session/api/einreichung.py`, Beschreibung
`apps/session/api/einreichung_beschreibung.py` (Bereich „Profil Einreichung“). Die Anleitung für Anwendungen steht in
der [Anmeldung](schnittstelle/anmeldung.md#einreichen-profil-einreichung).

| Adresse unter `/session/<mandant>/api/oparl/` | am Objekt | Befehl |
|---|---|---|
| `GET body/kommparl/submission-rules/` | Body `kommparl:submissionRules` | |
| `POST body/kommparl/uploads/`, `GET …/uploads/<id>/` | Body `kommparl:submissionUpload` | |
| `GET body/kommparl/submissions/` (Liste), `POST` (einreichen) | Body `kommparl:submission` | `submission.submit` |
| `GET body/kommparl/submissions/<id>/` | `id` der Einreichung | |
| `POST body/kommparl/submissions/<id>/withdraw/` | `withdraw` der Einreichung | `submission.withdraw` |
| `GET`/`POST meeting/<id>/kommparl/attendance/` | Sitzung `kommparl:attendanceResponse` | `attendance.respond` |
| `POST meeting/<id>/kommparl/invitation-receipt/` | Sitzung `kommparl:invitationReceipt` | `invitation.acknowledge` |

- **Nur Session:** Body und Sitzungen der OParl-Ausgabe je Mandant nennen die Adressen, und ihr `System` nennt das
  Profil in `kommparl:conformsTo`, sobald der OpenID-Connect-Anbieter eingeschaltet ist (`OIDC_PROVIDER_ENABLED`);
  sonst antworten die Endpunkte mit 404. Der Aggregator und der Einstieg `/api/` nennen das Profil nicht, weil der
  Aggregator keine Einreichungen annimmt. Die Endpunkte gelten wie die übrige Ausgabe erst nach der Freischaltung der
  OParl-Schnittstelle des Mandanten.
- **Anmeldung:** nur Access-Tokens im Namen einer Person mit `einreichung:schreiben`. Dienst-Tokens 403, API-Tokens
  der Session-API 401, Sitzungscookies zählen nicht, deshalb ohne CSRF.
- **Ein Weg:** Geschrieben wird nur über die Befehle mit dem Auslöser `user:<id>`. Ihre Handler in
  `apps/session/commands.py` prüfen die Rechte wie die bisherigen Wege: Einreichen und Zurücknehmen für Organisationen,
  in denen die Person „Anträge ans RIS übermitteln“ darf und die mit der Verwaltung verbunden sind (wie aus Work);
  Rückmelden und Empfang bestätigen nur für die eigene Person, die wie im Portal über die bestätigte E-Mail-Adresse
  zugeordnet wird. Lesen und zurücknehmen darf eine Person nur ihre eigenen Einreichungen
  (`SessionApplication.submitted_by_user`, gesetzt aus dem Auslöser `user:<id>` in Work und im Profil), solange sie
  für deren Organisation einreichen darf. Einreichungen anderer Mitglieder derselben Organisation ergeben 404: Sie
  enthalten Kontaktdaten und Texte, die Work nur nach seiner Sichtbarkeit zeigt.
- **Gemeinsame Bausteine:** Probleme nach RFC 9457 (`apps/common/api/problems.py`), `Idempotency-Key` Pflicht bei
  jedem `POST` außer dem Hochladen (Speicher und Prüfung im Dispatcher, derselbe Schlüssel mit anderem Inhalt 422),
  `ETag` mit `If-None-Match` bei jedem `GET`, Seiten wie in OParl für die Liste.
- **Eingangsbestätigung:** Eingangsnummer und Eingangszeit aus der Quittung des Befehls, `contentDigest` nach RFC 9530
  über den Inhalt der Anfrage, wie er angekommen ist (gespeichert am Antrag, `SessionApplication.content_digest`). Ein
  mitgesendeter Header `Content-Digest` wird nachgerechnet (sha-256, sha-512), Abweichung 400.
- **Anlagen:** hochladen nur mit Einreichungsrecht bei der Verwaltung (sonst 403, bevor der Inhalt gelesen wird), als
  `multipart/form-data`, geprüft wie Antrags-Anhänge (Dateityp, Größe, Virenprüfung) und mit `validate_upload`, bis
  zum Einreichen 24 Stunden in `SessionSubmissionUpload` unter `session/files/` (nie über `/media/`). Je Person über
  alle Mandanten höchstens 50 offene Dateien und 500 MB (429). Eine Datei lässt sich in genau einer Einreichung
  verwenden: Vor dem Befehl wird sie für den `Idempotency-Key` vorgemerkt, eine andere Einreichung bekommt 422. Beim
  Einreichen übernimmt der Befehl die Datei in die Ablage der Anlagen; der Inhalt des Uploads wird danach gelöscht,
  die Angaben bleiben 30 Tage für Wiederholungen. Nicht eingereichte Dateien löscht der Zeitplan
  `befehl:einreichung_aufraeumen` stündlich. Hochgeladene Inhalte liefert das Profil nie aus.
- **Rückmeldung zur Ladung:** Herkunft „portal“ wie im Portal; der Grund einer Absage wird verschlüsselt gespeichert
  und erscheint in keiner Antwort. Die Rückmeldung bestätigt zugleich den Empfang aller Versände der Sitzung.
- **Prüfprotokoll:** Jede schreibende Handlung und jeder Abruf von Einreichungen steht im Protokoll des Mandanten mit
  Person (`user:<id>`) und Client-ID der Anwendung, ohne Inhalte.
- **Konformität:** Die Tests prüfen jede Antwort gegen die Schemas des Profils (`hub/api/kommparl/0.1/profiles/submission/`)
  und Body und Sitzung gegen die Objekttypen aus kommParl.

## Nichtöffentliche Ausgabe nach kommParl (#565)

Umsetzung des Profils Nichtöffentliches (kommParl, Kapitel 7, `https://schema.kommparl.de/0.1/profile/nonpublic`) je
Session-Mandant. Anleitung für Anwendungen: [Anmeldung](schnittstelle/anmeldung.md#nichtöffentliches-die-nichtöffentliche-ausgabe).

- **Eigene Ausgabe, eigene Kennungen:** `/session/<mandant>/api/oparl/nichtoeffentlich/` ist ein eigenes OParl-System.
  Die Abbildung (`hub/ris/mapping/session.py`) bildet mit einer `SessionSicht` ab, was der Aufrufer sieht; alle Verweise
  zeigen in diese Ausgabe, `kommparl:publicId` nennt die öffentliche Adresse. Die öffentliche Ausgabe liest kein Token
  und bleibt Byte für Byte gleich; nur ihr `System` nennt bei eingeschalteter Ausgabe das Profil und
  `kommparl:nonPublicSystem` (A7: Adressen öffentlicher Objekte bleiben ihre Kennungen).
  Die Adressen des Profils Einreichung (#1228) stehen nur in der öffentlichen Ausgabe; die nichtöffentliche nennt
  das Profil nicht.
- **Eine Regel für Sichtbarkeit:** `apps/session/visibility.py` (`Sicht`, `sicht_fuer_person`, `sicht_fuer_dienst`)
  baut auf denselben Bausteinen auf wie die Oberfläche und ergänzt Rechte mit Geltungsbereich, befristete Zuweisungen
  und das Mitwirkungsverbot. Die Oberfläche stellt mit #773 auf dieselbe Prüfung um.
- **Anmeldung in der Plattform:** Scopes `ratsdaten:nichtoeffentlich` (Person, Anmeldung mit zweitem Faktor,
  höchstens sieben Tage danach; Session verlangt dazu „API-Zugang“ im Mandanten) und `sitzung:lesen` (gebundener
  Dienst, liest alles Nichtöffentliche seines Mandanten), `private_key_jwt` mit dem Aussteller als `aud` und die
  Bindung einer Anwendung an einen Bereich (`apps/accounts/oidc/bindings.py`, fachfreie Kennung
  `session-mandant:<Kennung>`, ausgewertet von Session).
- **Endpunkte:** `apps/session/api/nichtoeffentlich.py`, Metadaten nach RFC 9728 unter
  `/.well-known/oauth-protected-resource/session/<mandant>/api/oparl/nichtoeffentlich/`, in der Beschreibung als Bereich
  „OParl je Mandant, nichtöffentlich“ mit `securitySchemes`. Schalter `OPARL_NONPUBLIC_ENABLED` (Standard aus).

## Session-API v1

Die Session-API v1 (django-ninja, Issue #163) war der Pilot für die API-Basis aus `docs/ENGINEERING_STANDARDS.md` §6:
generiertes OpenAPI-Schema, Pydantic-Schemas, Fehler nach RFC 9457, versionierte Pfade. Öffentliche OParl-1.1-Daten
liefert unverändert `/session/<slug>/api/oparl/` ([SESSION_OPARL_API.md](SESSION_OPARL_API.md)).

### Endpunkte der Session-API v1

| Methode | Pfad | Zugriff |
|---------|------|---------|
| GET | `/api/v1/session/{tenant_slug}/` | Einstiegspunkt mit allen Links |
| GET | `/api/v1/session/{tenant_slug}/meetings/` | öffentlich; NÖ-Sitzungen (samt internen Notizen) nur für angemeldete Nutzer mit Recht `view_non_public_meetings` |
| GET | `/api/v1/session/{tenant_slug}/papers/` | veröffentlichte Vorlagen (öffentlich und freigegeben, wie OParl); NÖ-Vorlagen, Entwürfe und Vorlagen in Prüfung samt Texten nur für angemeldete Nutzer mit Recht `view_non_public_papers` |
| GET | `/api/v1/session/{tenant_slug}/applications/` | nur mit Recht `view_applications` |
| POST | `/api/v1/session/{tenant_slug}/applications/submit/` | API-Token mit `can_submit_applications` |
| GET | `/api/v1/session/{tenant_slug}/applications/{id}/feedback/` | nur das einreichende API-Token (bzw. ein Token derselben in Work verbundenen Organisation) |
| GET | `/api/v1/session/{tenant_slug}/applications/{id}/answer/` | Dokument der Antwort: das einreichende API-Token wie beim Rückmeldestand, dazu Personen mit Recht `view_applications` |
| GET | `/api/v1/session/openapi.json` | OpenAPI-3-Dokument des Bereichs |
| GET | `/api/v1/session/docs` | Swagger UI (lokale Assets, kein CDN) |

Listen unterstützen `limit` (1–200, Standard 100) und `offset`; `meta.total` ist die Gesamtzahl.

### Rückmeldestand eines Antrags (Issue #316)

`GET …/applications/{id}/feedback/` liefert Eingangsnummer und Status, die Vorlage (`converted`,
`public`, `reference` nur bei veröffentlichter Vorlage), die Stationen der Beratungsfolge und den
Beschluss, dazu den Namen der Verwaltung (`tenant_name`). Es gelten die Ö/NÖ-Regeln der OParl-Schnittstelle: Eine
nicht-öffentliche Station trägt nur `order`, `public: false` und `label: "nicht-öffentlich beraten"`; der Beschluss
stammt nur aus einer öffentlichen, entscheidenden Station. Öffentliche Stationen tragen eine stabile Kennung (`key`)
und die Kennung ihrer Sitzung (`meeting`), der Beschluss die Kennung seiner Station (`station`): Damit meldet eine
andere Installation jeden Termin und jedes Ergebnis genau einmal (#542). Bearbeitungsnotizen und andere Interna der Verwaltung
werden nie ausgeliefert. Anträge anderer Tokens bzw. Organisationen antworten mit 404. Die Antwort
auf `…/applications/submit/` enthält die URL unter `feedback`.

`processing` nennt den Stand der Bearbeitung in der Verwaltung (Issue #1769): federführendes Amt (`lead_department`),
beteiligte Ämter (`stations`), Zwischenstand mit Wartegrund (`progress`), `response_due`, `overdue`, `expected_on` und die
Antwort (`answer`, mit `document_url`, falls es ein Dokument gibt). Wie viel davon vor der Antwort erscheint, stellt der
Mandant ein; Personen, Fragen an die Ämter und interne Stellungnahmen kommen nie vor
([Geschäftsgang](session/geschaeftsgang.md)).

### Einreichen über die Session-API v1 (Issue #540)

`POST …/applications/submit/` sendet den Befehl `submission.submit`; geprüft wird wie bei Einreichungen aus
mandari Work (Ablauf aus Work: docs.mandari.de/work/antraege-einreichen/). Die Antwort (201) ist die Quittung: `id`,
`reference` (Eingangsnummer), `status`, `feedback`, `submitted_at` (Eingangszeit der Einreichung) und `content_hash`
(SHA-256 über das kanonische JSON des Befehlsinhalts nach RFC 8785). `submitted_at` ist nicht `received_at` im
Rückmeldestand: Dort steht der Eingang bei der Verwaltung, zunächst `null`. Der Header `Idempotency-Key` ist optional
und empfohlen: Eine Wiederholung mit demselben Schlüssel und denselben Angaben liefert dieselbe Quittung, ohne erneut
einzureichen; derselbe Schlüssel mit anderen Angaben ergibt 422 (`idempotenzschluessel-wiederverwendet`). Schlüssel
gelten je Token und 30 Tage. Ohne Schlüssel ist jede Anfrage eine neue Einreichung. Pflichttexte nur aus Leerraum
ergeben 422 mit `errors` (`type` `befehl`). `co_signers` bleibt Text bis 5000 Zeichen und wird unverändert
gespeichert. Ein Zielgremium, das es beim Mandanten nicht gibt, bleibt unbeachtet; ein inaktives Zielgremium wird
ebenfalls übergangen, der Antrag geht dann ohne Zielgremium ein.

Andere Werkzeuge reichen über diesen Endpunkt mit einem API-Token des Mandanten ein. mandari Work einer anderen
Installation nutzt den [Weg zwischen Installationen](#befehle-zwischen-installationen-542), neue Anwendungen das
[Profil Einreichung](#profil-einreichung-1228) mit Anmeldung über den OpenID-Connect-Anbieter.

### Befehle zwischen Installationen (#542)

Läuft mandari Work in einer anderen Installation als die Session der Verwaltung, sendet Work dieselben Befehle wie im
selben Prozess, nur mit dem `HttpClient` (`hub.commands.clients`, [ADR A6](adr/20260929-befehle-synchron.md)). Die
Verwaltung stellt der Fraktion dafür ein Einreichungs-Token aus (Einstellungen › Datenschutz und Zugänge, „Anträge
einreichen“); die Fraktion trägt in Work die Adresse der Installation und das Token ein.

| Adresse | Inhalt |
|---|---|
| `GET /api/v1/befehle/` | Verbindung prüfen: `mandant` (wie `tenant_ref`, `session:<uuid>`), `name`, `kurzname`, `befehle` und `rueckmeldung` (Adresse des Rückmeldestands mit `{id}`) |
| `POST /api/v1/befehle/<befehl>/v<version>` | `submission.submit` und `submission.withdraw`, Inhalt wie im Register (`hub/contracts/schemas`), mit Anlagen als `multipart/form-data` |

- **Anmeldung:** `Authorization: Bearer <Einreichungs-Token>`, Regeln wie in der Session-API v1: gültig, Mandant
  aktiv, „Anträge einreichen“ (sonst 403), erlaubte IP-Adressen (403), Ratenlimit des Tokens (429 mit
  `Retry-After`). Access-Tokens des OpenID-Connect-Anbieters gelten hier nicht.
- **Mandant und Auslöser** stehen im Token (`system:session.api-token.<Kennung>`), nie in der Anfrage. Ein
  abweichender Header `Mandari-Tenant` und andere Befehle ergeben 403. Die Einreichung gehört zum Token; eine
  Organisation der anderen Installation kennt Session nicht.
- **`Idempotency-Key` ist Pflicht** (400 ohne). Eine Wiederholung mit demselben Schlüssel liefert dieselbe Quittung,
  derselbe Schlüssel mit anderem Inhalt 422. Erfolg 201 mit der Quittung, Fehler nach RFC 9457.
- **Rückmeldestand** mit demselben Token über die Session-API v1 (Adresse aus `rueckmeldung`).

### Anmeldung an der Session-API v1

- **API-Token**: `Authorization: Bearer <token>` (64 Zeichen, angelegt im Sitzungsdienst unter Einstellungen →
  Einreichungs-Zugänge). Token gehören zu genau einem Mandanten; Rechte über die Flags `can_read_meetings`,
  `can_read_papers` („Öffentliche Sitzungen/Vorlagen lesen“) und `can_submit_applications`; optional IP-Beschränkung
  und Ratenlimit je Minute (429 mit `Retry-After`). Ein Token liest nur öffentliche Daten: Nichtöffentliche
  Sitzungen, Vorlagen, Texte und interne Notizen liefert die API nie an ein Token, unabhängig von den Flags.
- **Sitzung**: angemeldete Nutzer des Session-RIS mit dem Recht „API-Zugang“ (`access_api`) und ihren
  übrigen Rollenrechten (nur GET). Ohne „API-Zugang“ gilt eine angemeldete Person wie ein anonymer Aufruf;
  das gilt auch für die abgekündigten Pfade.
- **Access-Token des OpenID-Connect-Anbieters** (`Authorization: Bearer mandari_at_…`, Issue #1206), nur bei
  eingeschaltetem Anbieter. Jede Operation nennt ihre Scopes in der Beschreibung (`security`, Issue #1591): Sitzungen
  und Vorlagen mit `ratsdaten:lesen` oder `session:lesen`, Anträge nur mit `session:lesen` (sonst 403 mit
  `WWW-Authenticate`). Im Namen einer Person liest das Token höchstens, was die Person mit eigener Anmeldung über die
  Schnittstelle lesen dürfte (also nur mit „API-Zugang“) und was der Scope erlaubt, aber nie Nichtöffentliches, und
  es reicht nichts ein. Ein Token eines Dienstes (Client Credentials) liest nur, was anonym lesbar ist. Eine Anwendung,
  die eine andere Kommune registriert hat, bekommt 403; über die Grenze der Anwendung je Minute hinaus gibt es 429.
  Code: `apps/session/api/v1/auth.py`. Anleitung für eigene Anwendungen: `docs/schnittstelle/eigene-anwendungen.md`.
- Ohne einen dieser Wege: anonym, nur öffentliche Daten.

**Protokoll:** Erhält eine angemeldete Person nichtöffentliche Sitzungen oder Vorlagen, steht je Abruf
ein Lesezugriff im Prüfprotokoll des Mandanten, etwa „Vorlagen (Session-API v1)“ bzw. auf den abgekündigten
Pfaden „Vorlagen (Session-API, abgekündigter Pfad)“. Einzelheiten in [PROTOKOLLIERUNG.md](PROTOKOLLIERUNG.md)
(Issue #366).

Vor der Freischaltung der OParl-Schnittstelle (Einstellungen) antwortet der Mandant anonymen Aufrufern
mit 404. Sitzungen bzw. Vorlagen lesen dann nur API-Token mit `can_read_meetings` bzw. `can_read_papers`
und Personen mit „API-Zugang“ und dem Recht „Sitzungen anzeigen“ bzw. „Vorlagen anzeigen“; sonst 403.
Nach der Freischaltung sind öffentliche Daten für alle frei.

Das Häkchen „OParl-API-Zugang“ steht nicht mehr in der Rechte-Matrix: Die OParl-Schnittstelle ist
öffentlich und anonym, ein Recht darauf hatte keine Wirkung.

### Fehlerformat der Session-API v1 (RFC 9457)

Alle Fehler sind `application/problem+json`:

```json
{
  "type": "https://docs.mandari.de/api/probleme/keine-berechtigung",
  "title": "Keine Berechtigung",
  "status": 403,
  "detail": "Dieses Token darf keine Anträge einreichen.",
  "instance": "/api/v1/session/musterstadt/applications/submit/",
  "request_id": "3f2b…"
}
```

Validierungsfehler (422) tragen zusätzlich `errors` mit `loc`, `msg`, `type` je Feld. `request_id`
entspricht dem `X-Request-ID`-Header und findet sich in den Server-Logs.

Die Session-API v1 nutzt die gemeinsamen Bausteine, ihre Antworten bleiben aber wie seit #163: Sie behält ihre
Titel je Status (`TITLES` in `apps/session/api/v1/problems.py`), Status außerhalb davon heißen weiter „Fehler“,
auch 501 und 503 aus dem Befehl `submission.submit`. Neue Bereiche nutzen die gemeinsame Tabelle
(`apps/common/api/problems.py`).

### Ablösung der alten Pfade

`/session/<slug>/api/session/meetings/`, `…/papers/`, `…/applications/`, `…/applications/submit/`
sind abgekündigt und entfallen am **31.05.2027** (`Sunset: Mon, 31 May 2027 00:00:00 GMT`, CHANGELOG
unter „Abgekündigt“; bis Version 0.11.x nannte der Header den 31.03.2027). Bis dahin bleiben sie erreichbar und
antworten mit `Deprecation: @1790467200`, `Sunset` und `Link: <neuer Pfad>; rel="successor-version"`. Der Wert von
`Deprecation` ist nach [RFC 9745](https://www.rfc-editor.org/rfc/rfc9745) der Zeitpunkt der Abkündigung als
Structured-Field-Date („@“ und Unix-Sekunden): 27.09.2026 00:00 UTC, das Erscheinen von 0.11.0. Bis Version 0.11.x
stand dort `true`; wer den Header auswertet, prüft am besten nur auf sein Vorhandensein oder liest das Datum. Der
Einstiegspunkt `/session/<slug>/api/` bleibt und verweist unter `v1` auf die neue API. Unterschiede beim Umstieg:

| Alt | Neu |
|-----|-----|
| Fehler als `{"error": "…"}` mit 400/401/403 | `application/problem+json`; fehlende/ungültige Felder → 422 mit `errors` |
| feste 100 Einträge | `limit`/`offset`, `meta.total` |
| Token nur zum Einreichen | Token reicht ein und fragt den Rückmeldestand eigener Anträge ab (`…/feedback/`); lesend nur öffentliche Daten wie anonyme Aufrufer, nichtöffentliche Daten nie, unabhängig von den Flags |
| `application_type`-Aliase `proposal`, `urgent_motion` | weiterhin akzeptiert (auf `motion`/`urgent` abgebildet) |

### Neue Endpunkte der Session-API v1 anlegen

1. Schema in `apps/session/api/v1/schemas.py` (Ein- und Ausgabe, `Field(description=…)`).
2. Endpunkt in `apps/session/api/v1/endpoints.py` auf dem `router`; Mandant über `get_tenant()`,
   Aufrufer über `resolve_principal()` und `principal.require(<recht>, <detail>)`.
3. Fehler ausschließlich über `Problem(status, detail, kind=…)`; nie `JsonResponse` von Hand.
4. Test in `apps/session/tests/test_api_v1.py` (Sichtbarkeit, Auth-Wege, Fehlerformat).
5. Alte `JsonResponse`-Views, die ersetzt werden, bekommen `successor_url_name` (Deprecation-Header)
   und einen Eintrag in der Tabelle oben.

Neue Bereiche außerhalb von Session entstehen nach dem ADR „Eine Schnittstelle“ unter `/api/mandari/v<n>/`, nicht
unter `/api/v1/<bereich>/`.

## Provisioning-API

Über die Provisioning-API legt ein vertrauenswürdiges System des Betreibers Work-Organisationen an und
hält sie aktuell, etwa ein Abrechnungs- oder ERP-System. Sie ist keine öffentliche Schnittstelle und ohne
Schlüssel vollständig abgeschaltet; bei selbst betriebenen Installationen entsteht keine Angriffsfläche.

Es gibt zwei Versionen nebeneinander:

| Version | Pfad | Schlüssel | Arbeitsweise |
|---------|------|-----------|--------------|
| v2 | `/api/provisioning/v2/work/` | `PROVISIONING_V2_API_KEY` | deklarativ: Soll-Zustand setzen, wiederholbar (Issue #1132) |
| v1 | `/api/provisioning/organizations/` | `PROVISIONING_API_KEY` | Befehle: anlegen (`POST`), ändern (`PATCH`) |

v1 bleibt unverändert, bis alle Aufrufer auf v2 umgestellt sind. Nach dem ADR „Eine Schnittstelle“ sollen die
Betreiberschlüssel später durch Dienst-Tokens des OpenID-Connect-Anbieters abgelöst werden; bis dahin gelten sie.

### Provisioning v2: Einschalten und Zugang

| Variable | Vorgabe | Bedeutung |
|----------|---------|-----------|
| `PROVISIONING_V2_API_KEY` | leer | Schlüssel des aufrufenden Systems (lang und zufällig erzeugt). Leer = v2 abgeschaltet, alle Routen antworten mit **404** |
| `PROVISIONING_V2_ALLOWED_NETWORKS` | leer | Kommagetrennte CIDR-Netze, aus denen v2 erreichbar ist (z. B. das interne Netz des aufrufenden Systems). Andere Absender erhalten **404**. Leer = keine Beschränkung |
| `PROVISIONING_V2_EXPORTS` | `false` | Gesamtexport über das Kundenkonto ([Gesamtexport](#provisioning-v2-gesamtexport)). Der Schlüssel gibt damit alle Daten aller Kunden heraus; nur zusammen mit `PROVISIONING_V2_ALLOWED_NETWORKS` einschalten |
| `WORK_SUPPORT_HELPDESK` | `aus` | `aktiv`: Das aufrufende System holt Support-Tickets ab ([Support-Tickets übergeben](#provisioning-v2-support-tickets-übergeben)). Wirkt nur mit einer Zeile im `environment:` der Compose-Datei |

- Jede Anfrage trägt `Authorization: Bearer <PROVISIONING_V2_API_KEY>`. Fehlt der Schlüssel oder ist er
  falsch, antwortet v2 mit **401** `{"error": "unauthorized"}`. Verglichen wird in konstanter Zeit.
- v2 hat einen eigenen Schlüssel, getrennt von v1. Wer nur v2 nutzt, lässt `PROVISIONING_API_KEY` leer.
- Die Netzprüfung nutzt dieselbe Client-Adresse wie `ADMIN_ALLOWED_NETWORKS`: den ersten Eintrag aus
  `X-Forwarded-For`, sonst `REMOTE_ADDR`. Sie wirkt nur, wenn der vorgelagerte Proxy `X-Forwarded-For` durch
  die echte Client-Adresse ersetzt (Caddy tut das, siehe [ACCOUNT_SECURITY.md](ACCOUNT_SECURITY.md)). Bei
  einem anderen Proxy, der den Kopf nur ergänzt, ist die Prüfung umgehbar.
- Die Route gehört nicht ins offene Netz. Das mitgelieferte `Caddyfile` leitet `/api/*` vollständig weiter, also auch
  `/api/provisioning/` und `/api/insight/ki-bewertungen/`. Wer den Pfad am öffentlichen Proxy sperren will, ergänzt dort
  eine eigene Regel; sonst schützen Schlüssel und `PROVISIONING_V2_ALLOWED_NETWORKS`.
- CSRF-Prüfung entfällt (Server-zu-Server, Schlüssel statt Sitzung).

### Provisioning v2: Endpunkte

| Methode | Pfad | Zweck |
|---------|------|-------|
| `PUT` | `/api/provisioning/v2/work/<ref>` | Soll-Zustand setzen: anlegen, übernehmen oder ändern. Antwort 201 (angelegt) oder 200 |
| `GET` | `/api/provisioning/v2/work/<ref>` | Ist-Zustand lesen; unbekannte Referenz: 404 `{"error": "not_found"}` |
| `GET` | `/api/provisioning/v2/work/` | Alle Organisationen, auch solche ohne Referenz (`"ref": null`), für den vollständigen Abgleich |
| `GET` | `/api/provisioning/v2/work/<ref>/ai-credits` | Stand der KI-Credits lesen (siehe [KI-Credits](#provisioning-v2-ki-credits)); nur mit eingeschaltetem Work |
| `POST` | `/api/provisioning/v2/work/<ref>/ai-credits` | Gekaufte KI-Credits gutschreiben, je Referenz der Buchung genau einmal; nur mit eingeschaltetem Work |
| `GET`, `PUT` | `/api/provisioning/v2/broadcasts/…` | Rundmail an alle Konten (siehe [Rundmail an alle Konten](#provisioning-v2-rundmail-an-alle-konten)) |
| `GET`, `PUT` | `/api/provisioning/v2/support-tickets/…` | Support-Tickets an das Ticketsystem des Betreibers übergeben (siehe [Support-Tickets](#provisioning-v2-support-tickets-übergeben)); nur mit eingeschaltetem Work und `WORK_SUPPORT_HELPDESK=aktiv` |
| `GET`, `PUT`, `DELETE` | `/api/provisioning/v2/<work\|session>/<ref>/exports/…` | Gesamtexport anstoßen, abrufen, löschen (siehe [Gesamtexport](#provisioning-v2-gesamtexport)); nur mit `PROVISIONING_V2_EXPORTS=true` |

`<ref>` ist die Kennung der Bereitstellung im aufrufenden System: 1 bis 64 Zeichen aus `A-Z`, `a-z`, `0-9`,
Punkt, Unterstrich und Bindestrich (nicht nur `.` oder `..`). mandari speichert sie an der Organisation
(`provisioning_ref`, eindeutig). Ein Schrägstrich am Ende ist erlaubt.

### Provisioning v2: Soll-Zustand (`PUT`)

Der Körper ist ein JSON-Objekt. **Nicht mitgeschickte Felder bleiben unverändert**; `null` ist ein Wert
(bei `member_limit` „unbegrenzt“). Unbekannte Felder und falsche Typen sind Fehler (400), nichts wird still
übergangen. `true`/`false` gelten nicht als Zahl.

| Feld | Typ | Beim Anlegen | Bedeutung |
|------|-----|--------------|-----------|
| `name` | Text, 1–200 Zeichen | Pflicht | Name der Organisation |
| `slug` | Text | Pflicht | Adresse im Arbeitsbereich. Neu: 3–40 Zeichen `a-z`, `0-9`, Bindestrich. Danach unveränderlich |
| `admin_email` | E-Mail | Pflicht (außer `adopt`) | Wer beim Anlegen als Administrator eingeladen wird. Wirkt nur beim Anlegen, siehe unten |
| `body_ags` | Text oder `null` | bei `aktiv` Pflicht¹ | Heimatkommune über den Amtlichen Gemeindeschlüssel: 8 Ziffern, für Kreise 5, Bezirke 3, Länder 2. `null` entfernt die Kommune |
| `body_id` | UUID oder `null` | – | Heimatkommune über die Kennung, wenn der Schlüssel mehrdeutig ist oder fehlt (etwa bei Verbandsgemeinden). Mit `body_ags` zusammen müssen beide passen |
| `party_group` | Text oder `null` | bei `aktiv` Pflicht¹ | Partei über ihre Kennung (UUID), ihren Namen oder Slug (Groß- und Kleinschreibung egal). Einen unbekannten Namen legt mandari wie in v1 als neue Partei an. Höchstens 100 Zeichen |
| `status` | `aktiv`, `gesperrt`, `beendet` | nur `aktiv` (Vorgabe) | siehe Status; Anlegen mit einem anderen Status gibt 409 `create_requires_active` |
| `member_limit` | ganze Zahl ≥ 1 oder `null` | Vorgabe `null` | Höchstzahl aktiver regulärer Mitglieder, `null` = unbegrenzt. Wird in Work durchgesetzt |
| `guest_limit` | ganze Zahl ≥ 0 | Vorgabe 25 | Höchstzahl aktiver Gast-Zugänge |
| `billing_reference` | Text, höchstens 100 Zeichen | Vorgabe leer | Vertrags- oder Abrechnungsnummer des aufrufenden Systems |
| `plan` | Kennung, 1–50 Zeichen `a-z`, `0-9`, `.`, `_`, `-` | Vorgabe `hosted` | Plan als technische Kennung. Welche Pläne es gibt, entscheidet das aufrufende System |
| `ai_monthly_credits` | ganze Zahl ≥ 0 oder `null` | Vorgabe `null` | Freie KI-Credits je Kalendermonat; `null` = Standard der KI-Einstellungen, 0 = keine freien Credits (gekauftes Guthaben wirkt weiter) |
| `adopt` | `true`/`false` | – | Bestehende Organisation mit diesem Slug übernehmen (siehe unten) |

¹ Aktive Organisationen brauchen Kommune und Partei (`Organization.clean()`, dieselbe Regel wie im Admin).
Fehlt eines, antwortet v2 mit 400 und dem Feld `body_ags` bzw. `party_group`.

**Ablauf je `PUT`:**

1. **Referenz bekannt:** mitgeschickte Felder vergleichen und nur Abweichungen schreiben. Ein anderer `slug`
   gibt 409 `slug_immutable`. Ohne Abweichung: 200 mit `"changed": false`, nichts wird geschrieben.
2. **Referenz unbekannt, Slug frei:** Organisation anlegen wie in v1 (Standard-Rollen, Einladung an
   `admin_email` mit Administrator-Rolle, 14 Tage gültig). Antwort 201 mit `invitation_sent`. Anlegen geht
   nur mit Status `aktiv`: Mit `gesperrt` oder `beendet` antwortet v2 mit 409 `create_requires_active`
   (mit `message`), legt nichts an und lädt niemanden ein. Wer eine gesperrte Organisation braucht, legt
   sie aktiv an und sperrt sie mit dem nächsten `PUT`.
3. **Referenz unbekannt, Slug belegt:** 409 `slug_taken`.
4. **Übernahme (`"adopt": true`):** Gibt es eine Organisation mit diesem Slug **ohne** Referenz, erhält sie
   die Referenz, und die mitgeschickten Felder werden angewendet. Keine Einladung, `admin_email` ist nicht
   nötig. Antwort 200 mit `"adopted": true`. Hat sie schon eine andere Referenz: 409 `ref_conflict`. Gibt es
   keine Organisation mit dem Slug: 409 `adopt_not_found`. Dabei wird nichts angelegt, damit ein Tippfehler
   keine zweite Organisation erzeugt und niemanden einlädt. Nach der Übernahme gilt Schritt 1; `adopt` darf
   in Wiederholungen stehen bleiben.

Eine Wiederholung desselben `PUT` verschickt **nie** eine zweite Einladung. Ging die Einladungs-Mail beim
Anlegen nicht hinaus (`"invitation_sent": false`), bleibt die Einladung bestehen und lässt sich in Work unter
Mitglieder → offene Einladungen erneut senden. Den Einladungslink enthält die Antwort nie.

`admin_email` wirkt nur beim Anlegen. Eine spätere Änderung lädt niemanden ein; den Wechsel der
Administration regelt die Organisation in Work selbst, damit eine Änderung im aufrufenden System keine
Administratorrechte vergibt.

Alles läuft in einer Transaktion: Schlägt die Prüfung fehl, bleibt auch eine dabei angelegte Partei nicht
zurück. Treffen zwei Anfragen mit derselben Referenz gleichzeitig ein, gleicht die zweite die von der ersten
angelegte oder übernommene Organisation normal ab (kein `ref_conflict`, keine zweite Einladung). Stoßen
beide beim Anlegen auf die Eindeutigkeit von Slug oder Referenz, erhält die zweite 409 `conflict`; ihre
Wiederholung trifft dann den Bestand.

Ein Vertrag endet mit `beendet`; die Daten bleiben erhalten. Export und Löschen einer Organisation über die API
gibt es nicht.

### Provisioning v2: Status

| Soll | Wirkung | Ist (`status` in der Antwort) |
|------|---------|-------------------------------|
| `aktiv` | `is_active = true` | `aktiv`, solange die Organisation aktiv ist |
| `gesperrt` | `is_active = false` | `gesperrt` |
| `beendet` | `is_active = false`, Status `beendet` mit Zeitpunkt gespeichert | `beendet` |

Gespeichert werden `provisioning_status` und `provisioning_status_changed_at` (in der Antwort
`status_changed_at`). Der Zeitpunkt ändert sich nur, wenn sich der Status tatsächlich ändert.
**Sperren und Beenden löschen und verändern keine Nutzerdaten**: Mitgliedschaften, Gäste, Dokumente und
Einstellungen bleiben vollständig erhalten; `aktiv` schaltet die Organisation wieder ein.

Der Ist-Status folgt dem tatsächlichen Zustand. Wird eine beendete Organisation von Hand (etwa im
Django-Admin) wieder aktiv geschaltet, meldet v2 `aktiv`, und das nächste `PUT` mit `beendet` stellt den
Soll-Zustand wieder her.

### Provisioning v2: Antwort

```json
{
  "ref": "vertrag-0815",
  "slug": "fraktion-beispiel",
  "name": "Fraktion Beispiel",
  "status": "aktiv",
  "is_active": true,
  "status_changed_at": "2026-10-27T10:00:00+00:00",
  "member_limit": 10,
  "guest_limit": 25,
  "member_count": 4,
  "guest_count": 1,
  "work_url": "https://mandari.example.org/work/fraktion-beispiel/",
  "billing_reference": "V-2026-001",
  "plan": "hosted",
  "ai_monthly_credits": null,
  "body": {"id": "…", "ags": "12345678", "name": "Beispielstadt"},
  "party_group": {"id": "…", "name": "Beispielpartei"},
  "created_at": "2026-10-27T10:00:00+00:00",
  "updated_at": "2026-10-27T10:00:00+00:00",
  "changed": true,
  "invitation_sent": true
}
```

- `work_url` ist absolut und beruht auf `SITE_URL`, nie auf dem Host der Anfrage.
- `member_count` zählt aktive reguläre Mitglieder (gegen `member_limit`), `guest_count` aktive Gäste.
  Beide können über dem Limit liegen, wenn das Limit nachträglich gesenkt wurde.
- `changed` und `invitation_sent` (nur beim Anlegen) bzw. `adopted` (nur bei der Übernahme) gibt es nur in
  der Antwort auf `PUT`.
- Die Liste (`GET …/work/`) antwortet mit `{"organizations": [...], "count": n}`, sortiert nach Name.
- `ai_monthly_credits` sind die freien KI-Credits je Monat der Organisation, `null` heißt Standard der
  KI-Einstellungen. Den Verbrauch nennt `GET …/ai-credits`.

### Provisioning v2: KI-Credits

Die KI-Funktionen in Work rechnen in KI-Credits (Issue #1641). Jede Organisation hat je Kalendermonat freie
Credits (`ai_monthly_credits`, sonst der Standard der KI-Einstellungen); darüber hinaus verbraucht sie gekauftes
Guthaben. Guthaben verfällt nicht. Organisationen mit eigenem KI-Schlüssel verbrauchen keine Credits. Die
Adressen gehören zu Work und antworten nur, wenn Work in der Installation eingeschaltet ist.

`GET /api/provisioning/v2/work/<ref>/ai-credits` nennt den Stand in ganzen Credits: `month` frei im Monat (auch aus
dem Standard), `month_used`, `month_remaining` und `balance` (gekauftes Guthaben):

```json
{
  "ref": "BS-00001",
  "ai_monthly_credits": null,
  "ai_credits": {"month": 10000, "month_used": 1240, "month_remaining": 8760, "balance": 5000}
}
```

`POST /api/provisioning/v2/work/<ref>/ai-credits` schreibt gekaufte Credits gut:

```json
{"credits": 10000, "reference": "RE-2026-00123", "note": "KI-Credits 10.000"}
```

| Feld | Typ | Bedeutung |
|------|-----|-----------|
| `credits` | ganze Zahl von 1 bis 10.000.000 | gutzuschreibende Credits |
| `reference` | Text, 1–100 Zeichen | Kennung der Buchung im aufrufenden System, etwa die Rechnungsnummer |
| `note` | Text, höchstens 200 Zeichen | optional, erscheint nur im Admin |

Je Organisation bucht dieselbe `reference` genau einmal. Eine Wiederholung antwortet 200 mit `"created": false`
und derselben Buchung; dieselbe Referenz mit anderer Menge gibt 409 `reference_conflict`. Eine neue Buchung
antwortet 201:

```json
{
  "ref": "BS-00001",
  "reference": "RE-2026-00123",
  "credits": 10000,
  "balance_after": 15000,
  "booked_at": "2026-12-01T09:00:00+00:00",
  "created": true,
  "ai_credits": {"month": 10000, "month_used": 1240, "month_remaining": 8760, "balance": 15000}
}
```

Unbekannte Referenz der Organisation: 404 `not_found`. Korrekturen (auch Abzüge) bucht der Betreiber im Admin
(Work → KI-Guthaben-Buchungen); das Guthaben wird nie negativ.

### Provisioning v2: Fehler

| Status | Körper | Bedeutung |
|--------|--------|-----------|
| 400 | `{"error": "validation", "fields": {"<feld>": "<Meldung>"}}` | ungültige Eingabe, auch falscher Typ, unbekanntes Feld oder ungültige Referenz (`ref`); Fehler des ganzen Körpers unter `__all__` |
| 400 | `{"error": "invalid_json"}` | Körper ist kein JSON |
| 401 | `{"error": "unauthorized"}` | Schlüssel fehlt oder ist falsch |
| 404 | – | v2 abgeschaltet oder Absender außerhalb von `PROVISIONING_V2_ALLOWED_NETWORKS` |
| 404 | `{"error": "not_found"}` | Referenz unbekannt (`GET`) |
| 405 | – | Methode gibt es nicht |
| 409 | `{"error": "slug_taken"}` | Slug gehört einer anderen Organisation |
| 409 | `{"error": "slug_immutable"}` | Slug einer bestehenden Organisation lässt sich nicht ändern |
| 409 | `{"error": "ref_conflict"}` | Übernahme einer Organisation, die schon eine andere Referenz hat |
| 409 | `{"error": "adopt_not_found"}` | Übernahme ohne Organisation mit diesem Slug |
| 409 | `{"error": "create_requires_active", "message": "…"}` | Anlegen mit `gesperrt` oder `beendet`; nur `aktiv` legt an |
| 409 | `{"error": "conflict"}` | gleichzeitige Anfrage; wiederholen |
| 409 | `{"error": "reference_conflict", "message": "…"}` | KI-Credits: Referenz schon mit anderer Menge gebucht |
| 409 | `{"error": "content_conflict", "message": "…"}` | Rundmail: unter der Kennung gibt es schon eine Rundmail mit anderem Inhalt |
| 409 | `{"error": "recipient_count_changed", "message": "…", "recipient_count": 312}` | Rundmail: Empfängerzahl weicht von `expected_recipients` ab; neu bestätigen |
| 409 | `{"error": "no_recipients", "message": "…", "recipient_count": 0}` | Rundmail: keine aktiven Konten mit bestätigter Adresse |
| 409 | `{"error": "queue_required", "message": "…"}` | Rundmail: Aufträge laufen nicht über das Journal (kein Postausgang) |
| 404 | `{"error": "disabled"}` | Support-Tickets: `WORK_SUPPORT_HELPDESK` ist nicht `aktiv` |
| 409 | `{"error": "ref_conflict", "message": "…"}` | Support-Tickets: schon unter einer anderen Nummer übergeben |
| 409 | `{"error": "messages_changed", "message": "…"}` | Support-Tickets: seit dem Abruf neue Nachrichten, Ticket neu abrufen |
| 409 | `{"error": "export_running", "message": "…"}` | Gesamtexport: Für diesen Kunden läuft schon ein Export |
| 409 | `{"error": "id_conflict", "message": "…"}` | Gesamtexport: Die Kennung ist schon vergeben |
| 500 | `{"error": "no_system_user"}` | kein aktiver Superuser als Absender der Einladung |

### Provisioning v2: Gesamtexport

Wer seinen Vertrag im Kundenportal verwaltet, kann dort den ganzen Datenbestand anfordern, auch wenn die Organisation nach
Vertragsende gesperrt ist (Issue #1795, AVV § 7). Das Paket beschreibt [EXPORTFORMAT.md](EXPORTFORMAT.md). Es läuft nicht
durch das Portal: Das Portal bekommt einen Link auf mandari, der 15 Minuten gilt, und zeigt ihn nur dem angemeldeten
Kundenkonto. Der Weg ist ab Werk aus; ohne `PROVISIONING_V2_EXPORTS=true` antwortet er mit 404.

| Methode | Pfad | Zweck |
|---------|------|-------|
| `GET` | `…/exports/` | Exporte des Kundenkontos, die neuesten zuerst (höchstens 50) |
| `PUT` | `…/exports/<uuid>` | Anstoßen: 201. Die Kennung vergibt das Portal; eine Wiederholung ändert nichts (200) |
| `GET` | `…/exports/<uuid>` | Stand; bei fertigem Paket mit `download_url` |
| `DELETE` | `…/exports/<uuid>` | Paket vor Ablauf der Frist löschen |

Unter `/api/provisioning/v2/work/<ref>` ist `<ref>` die Referenz der Organisation, unter
`/api/provisioning/v2/session/<ref>` das Kürzel des Mandanten.

```json
{"requested_by": "KD-1001", "openpgp_key": "-----BEGIN PGP PUBLIC KEY BLOCK-----…"}
```

`requested_by` (Pflicht, höchstens 200 Zeichen) steht im Prüfprotokoll, `openpgp_key` verschlüsselt das Paket zusätzlich.
Die Antwort nennt `status` (`pending`, `processing`, `completed`, `failed`, `expired`, `deleted`), `progress` in Prozent und
bei fertigem Paket `filename`, `size`, `sha256`, `records`, `files`, `unreadable` (nicht lesbare Werte und Dateien),
`expires_at` sowie `download_url` mit `download_url_expires_at`. Sichtbar sind nur Exporte aus dem Kundenkonto, nicht die
der Administration. Jeder Auftrag und jeder Abruf steht im Prüfprotokoll des Kunden, und dessen Administration bekommt einen
Hinweis.

### Provisioning v2: Rundmail an alle Konten

Über diese Endpunkte verschickt das System des Betreibers Sicherheitshinweise, Betriebsmitteilungen, wichtige
Informationen und Mitteilungen zum Konto an **alle Konten** der Installation (Issue #1935). Der Weg ist nur für
Dienstmitteilungen ohne Werbung gedacht und hat deshalb keinen Abmeldelink. Den Grund für den Empfang nennt das
aufrufende System im Fuß der Mail.

| Methode | Pfad | Zweck |
|---------|------|-------|
| `GET` | `/api/provisioning/v2/broadcasts/recipients` | Anzahlen für die Rückfrage vor dem Versand: `{"count": 312, "unverified_count": 14}` |
| `PUT` | `/api/provisioning/v2/broadcasts/<ref>` | Rundmail anlegen und den Versand anstoßen. Antwort 202 (angenommen) oder 200 (Wiederholung) |
| `GET` | `/api/provisioning/v2/broadcasts/<ref>` | Stand lesen; unbekannte Kennung: 404 `{"error": "not_found"}` |

- **Empfänger** sind aktive Konten mit bestätigter Adresse, dieselbe Regel wie beim Anmeldelink. `count` zählt sie,
  `unverified_count` die aktiven Konten ohne bestätigte Adresse (sie bekommen nichts). Adressen gibt die Schnittstelle
  nie heraus. Beim Anlegen hält mandari genau diese Konten fest (Modell `RundmailEmpfaenger`); wer danach seine
  Adresse bestätigt, bekommt die Rundmail nicht. So bleibt die bestätigte Zahl die Obergrenze.
- **Versand:** mandari legt je Konto eine eigene Mail in den Postausgang (Mailart `konto.rundmail`, Weg der
  Plattform, Absender `DEFAULT_FROM_EMAIL`) und vermerkt das Konto danach als eingereiht. Ein wiederholter oder erneut
  angestoßener Auftrag reiht nur noch offene Konten ein, auch nachdem der Postausgang versendete Zeilen gelöscht hat;
  Zeile im Postausgang und Vermerk entstehen in einer Transaktion. Vor jedem
  Versand prüft der Postausgang, ob das Konto noch aktiv ist und seine Adresse bestätigt; sonst verwirft er die Mail.
  Rundmails nimmt mandari nur an, wenn die Aufträge über das Journal laufen (`TASKS_BACKEND=journal` mit Worker),
  sonst 409 `queue_required`, und nur, wenn Text und HTML zusammen in den Postausgang passen
  (`MAIL_QUEUE_MAX_BYTES`, sonst 400 am Feld `html`). Größere Mails gingen direkt hinaus, ohne Idempotenz.
- **Kennung:** `<ref>` wie bei Work (1 bis 64 Zeichen `A-Z`, `a-z`, `0-9`, `.`, `_`, `-`). Eine Kennung steht für
  genau eine Rundmail: Dasselbe `PUT` noch einmal verschickt nichts und antwortet 200; läuft das Einreihen noch,
  stößt es den Auftrag erneut an. Ein anderer Inhalt unter derselben Kennung gibt 409 `content_conflict`.
  `recipients` ist reserviert (Pfad der Anzahlen; `PUT` darauf gibt 400 am Feld `ref`).
- **Protokoll:** Jede neue Rundmail steht im Sicherheitsprotokoll (Ereignis `betrieb`, Aktion `rundmail`) mit
  Kennung und Empfängerzahl, ohne Inhalt.

Körper des `PUT` (unbekannte Felder und falsche Typen: 400):

| Feld | Typ | Bedeutung |
|------|-----|-----------|
| `category` | `sicherheit`, `betrieb`, `information`, `konto` | Art der Mitteilung |
| `subject` | Text, 1–200 Zeichen, eine Zeile | Betreff, so wie er hinausgeht |
| `text` | Text, höchstens 100.000 Zeichen | Textfassung der Mail |
| `html` | Text, höchstens 500.000 Zeichen | HTML-Fassung der Mail, fertig gestaltet; mandari verschickt sie unverändert |
| `reply_to` | E-Mail, leer, `null` oder weggelassen | Antwortadresse |
| `expected_recipients` | ganze Zahl ≥ 1 | Im aufrufenden System bestätigte Empfängerzahl. Weicht `count` beim Anlegen ab, legt mandari nichts an (409 `recipient_count_changed` mit der aktuellen Zahl) |
| `requested_by` | Text (höchstens 200 Zeichen), `null` oder weggelassen | Wer den Versand im aufrufenden System freigegeben hat (bleibt an der Rundmail) |

Antwort von `PUT` und `GET`:

```json
{
  "ref": "SH-2026-003",
  "category": "sicherheit",
  "subject": "Sicherheitshinweis: Bitte Passwort ändern",
  "status": "eingereiht",
  "recipient_count": 312,
  "queued_count": 312,
  "skipped_count": 0,
  "pending_count": 0,
  "delivery": {"waiting": 3, "sent": 309, "failed": 0},
  "created_at": "2026-12-13T18:00:00+00:00",
  "queued_at": "2026-12-13T18:00:12+00:00",
  "created": true
}
```

- `status`: `laeuft`, solange der Auftrag Mails einreiht, danach `eingereiht`. `created` steht nur in der Antwort des
  `PUT`.
- Die drei Zahlen beziehen sich auf die festgehaltenen Empfänger (`recipient_count`): `queued_count` eingereiht,
  `skipped_count` übersprungen (Konto inzwischen gelöscht, deaktiviert, ohne bestätigte Adresse oder mit gelöschtem
  Personenschlüssel), `pending_count` noch offen.
- `delivery` zählt die Zeilen des Postausgangs je Status. Versendete Zeilen hält der Postausgang 14 Tage,
  fehlgeschlagene 90 Tage; danach sinken diese Zahlen, `queued_count` bleibt.

Code: `mandari/apps/accounts/rundmail.py` (Empfänger, Auftrag, Stand), `mandari/apps/provisioning/v2/rundmail.py`
(Prüfung, Anlegen), Modelle `Rundmail` und `RundmailEmpfaenger` (Migration `accounts.0018`).

### Provisioning v2: Support-Tickets übergeben

Mit `WORK_SUPPORT_HELPDESK=aktiv` bearbeitet das Support-Team des Betreibers Support-Tickets aus Work in seinem eigenen
Ticketsystem (in der mandari-Cloud der Helpdesk im ERP). Das System holt offene Tickets ab, legt sie bei sich an und
meldet die Übergabe mit seiner Ticketnummer zurück. Danach läuft das Ticket dort weiter: Die Antwort kommt per E-Mail an
die Person, die das Ticket angelegt hat, und Work zeigt statt des Antwortfelds diesen Weg. Antworten, Schließen und
Wiederöffnen in Work lehnt mandari für übergebene Tickets ab; in der Verwaltung zählen sie nicht mehr als offen.

| Methode | Pfad | Zweck |
|---------|------|-------|
| `GET` | `/api/provisioning/v2/support-tickets/?limit=<n>` | Noch nicht übergebene Tickets, die weder gelöst noch geschlossen sind, älteste zuerst; höchstens 50 je Abruf. Antwort `{"tickets": […], "count": 2, "pending": 2}` |
| `GET` | `/api/provisioning/v2/support-tickets/<id>` | Ein Ticket in derselben Form; unbekannt: 404 `{"error": "not_found"}` |
| `GET` | `/api/provisioning/v2/support-tickets/<id>/attachments/<anlage>` | Datei einer Anlage |
| `PUT` | `/api/provisioning/v2/support-tickets/<id>` | Übergabe festhalten: `{"helpdesk_ref": 123, "messages_seen": 2}` (Ticketnummer im Helpdesk, ganze Zahl ab 1; Anzahl der Nachrichten beim Abruf, optional). Antwort 200 mit `"changed": true`; dieselbe Nummer noch einmal 200 mit `"changed": false`, eine andere 409 `ref_conflict`. Kam seit dem Abruf eine Nachricht hinzu, 409 `messages_changed` ohne Übergabe |

Ein Ticket in der Liste:

```json
{
  "id": "7f0c…", "number": "7f0c1a2b", "created_at": "2026-12-15T10:02:11+01:00", "updated_at": "…",
  "status": "open", "category": "bug", "category_label": "Fehler melden",
  "priority": "high", "priority_label": "Hoch",
  "subject": "Export bricht ab", "description": "Beim Export erscheint ein Fehler.",
  "organization": {"ref": "BS-00007", "slug": "volt-fraktion", "name": "Volt-Fraktion"},
  "requester": {"name": "Ana Beispiel", "email": "fraktion@example.org"},
  "messages": [{"id": "…", "created_at": "…", "from": "customer", "author": {"name": "…", "email": "…"},
                "internal": false, "text": "Noch ein Hinweis."}],
  "attachments": [{"id": "…", "message": "…", "filename": "fehler.pdf", "mime_type": "application/pdf", "size": 48213}],
  "helpdesk_ref": null, "handed_over_at": null
}
```

- `organization.ref` ist die Referenz der Bereitstellung (`provisioning_ref`, sonst `null`); darüber ordnet das System
  den Kunden zu. `requester` ist `null`, wenn die Person die Organisation verlassen hat.
- `messages` enthält den bisherigen Verlauf in Work, auch interne Notizen (`internal: true`) und Antworten aus der
  Verwaltung (`from: "support"`).
- Texte gehen entschlüsselt hinaus; im Ticketsystem liegen sie nicht mehr mit dem Schlüssel der Organisation
  verschlüsselt ([Datenschutz](DATENSCHUTZ.md), Abschnitt 2.4).
- Jede Übergabe steht im Sicherheitsprotokoll (Ereignis `betrieb`, Aktion `support_uebergabe`) mit Ticket,
  Organisation und Nummer, ohne Inhalt. Übergeben wird in einer Transaktion mit dem Eintrag.
- Erreicht die Rückmeldung mandari nicht, erscheint das Ticket beim nächsten Abruf wieder. Das System erkennt es an `id`
  und meldet nur noch die Übergabe; so entsteht dort kein zweites Ticket. Hat mandari die Übergabe schon gespeichert und
  nur die Antwort ging verloren, erscheint das Ticket nicht mehr: Die Übergabe steht, eine Wiederholung derselben Meldung
  gibt 200 mit `"changed": false`.
- Schreibt die Person zwischen Abruf und Rückmeldung noch in Work, lehnt mandari die Übergabe mit 409
  `messages_changed` ab (nur mit `messages_seen`). Das System liest das Ticket dann neu (`GET …/<id>`), trägt die neuen
  Nachrichten nach und meldet mit der neuen Anzahl. So geht keine Nachricht verloren.

Code: `mandari/apps/work/support/bereitstellung.py`, Felder `helpdesk_ref` und `helpdesk_uebergeben_am` am
`SupportTicket` (Migration `work.0124`).

### Mitglieder-Limit in Work

`member_limit` wird seit v2 durchgesetzt, wie das Gast-Limit:

- Keine neue Einladung, wenn aktive Mitglieder und offene Einladungen zusammen das Limit erreichen. Eine
  zurückgezogene Einladung gibt den Platz frei; eine abgelaufene belegt ihn erst wieder, wenn sie erneut
  gesendet wird.
- Eine Einladung lässt sich nicht annehmen, solange das Limit erreicht ist; sie bleibt gültig.
- Reaktivieren und Freischalten offener Registrierungsanfragen nur unterhalb des Limits.
- Selbstregistrierung mit sofortiger Freischaltung wird bei erreichtem Limit zur offenen Anfrage; offene
  Einladungen zählen dabei mit wie beim Einladen.
- Bestehende Mitglieder bleiben immer, auch über dem Limit. Gäste zählen nicht mit.
- `null` heißt unbegrenzt (Vorgabe, auch für selbst betriebene Installationen).
- Bei gesetztem Limit sperrt jede Prüfung die Zeile der Organisation (`SELECT … FOR UPDATE`) vor dem
  Zählen, damit gleichzeitige Beitritte das Limit nicht gemeinsam überschreiten. Ohne Limit entfallen Sperre
  und Abfrage.

Die Meldungen in Work nennen das Limit und den Weg (Einladung zurückziehen, Mitglied deaktivieren oder
Limit erhöhen).

### Provisioning v2: Beispiel

```bash
curl -X PUT "https://mandari.example.org/api/provisioning/v2/work/vertrag-0815" \
  -H "Authorization: Bearer $PROVISIONING_V2_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"name": "Fraktion Beispiel", "slug": "fraktion-beispiel", "admin_email": "vorsitz@example.org",
       "body_ags": "12345678", "party_group": "Beispielpartei", "status": "aktiv",
       "member_limit": 10, "guest_limit": 25, "billing_reference": "V-2026-001", "plan": "hosted"}'
```

### Weitere Abrufe mit dem Schlüssel der Version 2

`GET /api/insight/ki-bewertungen/?seit=JJJJ-MM-TT&nach=<id>&anzahl=<n>` (Issue #1221) liefert dem System des
Betreibers die Bewertungen der KI-Zusammenfassungen als Einzelwerte ohne Personenbezug, seitenweise nach Kennung.
Zugang wie Provisioning v2: `PROVISIONING_V2_API_KEY` als `Authorization: Bearer`, Netze
`PROVISIONING_V2_ALLOWED_NETWORKS`; ohne Schlüssel 404, falscher Schlüssel 401, ungültige Parameter 400. Code:
`insight_core/views/ki_bewertung_api.py`, `insight_core/services/ki_bewertung.py`. Der Endpunkt nutzt bewusst den
vorhandenen Betreiberschlüssel, obwohl das ADR „Eine Schnittstelle“ diese Schlüssel ablösen will: Das aufrufende
System hat ihn schon.

### Provisioning v1

| Methode | Pfad | Zweck |
|---------|------|-------|
| `GET` | `/api/provisioning/organizations/` | Liste aller Organisationen mit `owner_email` |
| `POST` | `/api/provisioning/organizations/` | Anlegen mit Einladung; belegter Slug: 409 |
| `GET`, `PATCH` | `/api/provisioning/organizations/<slug>/` | Lesen bzw. `plan`, `is_active`, Limits, `billing_reference`, `parties` ändern |

Anlegen und Einladung laufen über denselben Code wie in v2 (`apps/provisioning/services.py`).

### Provisioning: Implementierung

| Teil | Datei |
|------|-------|
| Anlegen mit Einladung, Mailversand (v1 und v2) | `mandari/apps/provisioning/services.py` |
| v2: Zugang und HTTP | `mandari/apps/provisioning/v2/views.py`, `urls.py` |
| v2: Prüfung und Anwenden des Soll-Zustands | `mandari/apps/provisioning/v2/services.py` |
| v2: Ist-Zustand und Liste | `mandari/apps/provisioning/v2/selectors.py` |
| v2: Rundmail an alle Konten | `mandari/apps/provisioning/v2/rundmail.py`, `mandari/apps/accounts/rundmail.py` |
| Felder `provisioning_ref`, `provisioning_status`, `provisioning_status_changed_at` | `mandari/apps/tenants/models.py`, Migration `tenants/0029_provisioning_v2` |
| Mitglieder-Limit | `Organization.has_free_member_slot()`, `mandari/apps/work/organization/services.py` |
| Tests | `mandari/apps/provisioning/tests/test_v2_api.py`, `test_v2_rundmail.py`, `mandari/apps/work/organization/tests/test_mitglieder_limit.py` |

Die Plattform-Schicht (`apps.provisioning`) importiert `insight_core` nicht; die Kommune wird über den
Fremdschlüssel `Organization.body` gesucht.

## Bereiche anmelden

Die Drehscheibe kennt die Fachmodule nicht (A1). Jeder Bereich meldet sich deshalb beim Start an:

```python
from hub.api.openapi import Area, register_area

register_area(Area(key="session-v1", title="Session-API v1", description="…",
                   entry="/api/v1/session/{tenant_slug}/", openapi=beschreibung))
```

`openapi` liefert die Beschreibung des Bereichs (`paths`, `components`) und wird erst beim Abruf gebaut.
Heute angemeldet: der OParl-Aggregator (`hub/api/openapi/aggregator.py`), OParl je Mandant, OParl je Mandant
nichtöffentlich, das Profil Einreichung, die Session-API v1 und der Bereich Protokolldienst (alle in
`apps/session/api/schnittstelle.py`), dazu
der Einstieg selbst. Die OParl-Pfade stammen aus den Routen der Ausgaben, die Schemas der OParl-Typen aus der
kommParl-Spezifikation (`hub/api/kommparl/`), denselben Schemas wie die Typprüfung des OParl-Validators.

## Gemeinsame Regeln als Code

Fachfreie Bausteine liegen in der Plattform, `apps/common/api/`:

| Baustein | Modul | genutzt von |
|---|---|---|
| Fehler nach RFC 9457 (`Problem`, `ProblemError`, `problem_response`, Handler für django-ninja) | `problems.py`, `ninja.py` | Session-API v1, nichtöffentliche Ausgabe, Befehle über HTTP, Änderungsfeed (ältere Form), Datenkatalog |
| `ETag` und `If-None-Match` | `conditional.py` | OParl-Ausgaben, Einstieg |
| `Deprecation` (RFC 9745) und `Sunset` (RFC 8594) | `deprecation.py` | alte Session-API, abgekündigte Form des Änderungsfeeds (`hub/api/changes.py`) |
| `Idempotency-Key` lesen und prüfen | `idempotency.py` | Befehle (`hub.commands`), Session-API v1 |
| Seiten wie in OParl (`data`, `pagination`, `links`, `Link`-Header) | `pages.py` | OParl-Ausgaben, Beschreibung |

Die öffentlichen OParl-Ausgaben antworten bei Fehlern mit dem Fehlerobjekt nach OParl 1.1
(`{"error", "status"}`, `hub/api/http.py`), nicht mit `application/problem+json`. Die nichtöffentliche
Ausgabe (`apps/session/api/nichtoeffentlich.py`) antwortet bei Fehlern mit `application/problem+json`
und liefert kein `ETag`.

## Eingecheckte Beschreibung und CI

Die Beschreibung liegt als [`docs/schnittstelle/openapi.json`](schnittstelle/openapi.json) im Repository. Wer
einen Endpunkt ändert, schreibt sie neu und committet sie mit:

```bash
cd mandari && python manage.py schnittstelle_beschreibung        # neu schreiben
cd mandari && python manage.py schnittstelle_beschreibung --pruefen
```

- **Aktualität:** `hub/api/tests/test_schnittstelle.py` vergleicht die Datei mit der erzeugten Beschreibung.
- **Lizenz:** Die Datei enthält die umgewandelten Schemas aus kommParl und steht deshalb unter `CC0-1.0 AND CC-BY-SA-4.0`
  (`REUSE.toml`, mit den Urhebern der übernommenen Teile).
- **Brechende Änderungen:** Der CI-Job „Schnittstelle“ vergleicht die Datei mit dem Stand der Basis (oasdiff,
  Stufe `ERR`) und prüft sie gegen OpenAPI 3.1. Eine brechende Änderung braucht eine neue Hauptversion im Pfad
  und eine Abkündigung nach [RELEASE_POLITIK.md](RELEASE_POLITIK.md#6-schnittstellen-und-abkündigung).
- **Befehlsparität:** Jeder Befehl im Register (`hub/contracts/schemas`) braucht einen Endpunkt, der ihn in
  `x-mandari-command` nennt; freigegebene Befehle bekommen ihn im Bereich „Befehle“ von selbst. Ausnahmen gibt es
  nicht (#1588, `scripts/check_schnittstelle.py`); Oberfläche und Schnittstelle laufen je Befehl durch denselben
  Handler (`hub/api/tests/test_befehle_ein_weg.py`). Die Session-API v1 setzt die
  Erweiterung erst für die gemeinsame Beschreibung (`SESSION_V1_COMMANDS` in `apps/session/api/schnittstelle.py`),
  ihre eigene unter `/api/v1/session/openapi.json` bleibt unverändert.
