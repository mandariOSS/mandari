# Befehle laufen synchron: In-Process- und HTTP-Client, Idempotenzschlüssel, RFC 9457

- Status: angenommen
- Datum: 2026-09-29
- Issue: #476
- Paket: Datendrehscheibe, A6
- Hängt ab von: [A1 Schichtenmodell](20260929-schichtenmodell.md),
  [A5 Verträge](20260929-ereignisvertraege.md)

## Kontext

Work reicht Anträge heute auf drei Wegen bei Session ein, jeweils mit eigener Validierung: über
einen direkten Aufruf des Session-Codes, über die alte Session-API und über die API v1. Für Zu- und
Absagen zu Sitzungen gibt es vier Wege. Work importiert dafür Session-Code. Sollen Work als
gehosteter Dienst und Session im Rechenzentrum einer Kommune getrennt laufen, fehlt ein netzfähiger
Weg mit derselben Bedeutung wie der interne.

Ereignisse ([A2](20260929-ereignistechnik-postgres.md)) passen hier nicht: Wer einen Antrag
einreicht, braucht sofort eine Eingangsnummer oder einen verständlichen Fehler.

## Entscheidung

- Wer Daten eines anderen Moduls ändern will, schickt dem Eigentümer einen **Befehl**. Befehle
  sind **synchron**: Der Aufrufer erhält eine Quittung oder einen Fehler. Folgen für weitere Module
  laufen danach asynchron über Ereignisse.
- **In-Process:** `hub.commands.dispatch(SubmitApplication(...)) -> Receipt`. Der Handler liegt
  beim Eigentümer (z. B. `apps/session/commands.py`), läuft in dessen Transaktion, schreibt die
  Fachdaten und veröffentlicht Ereignisse wie `submission.received`. `hub.commands` enthält nur
  Dispatcher, Verträge und Clients, keine Fachregeln. (Vermerk 11.11.2026: Die Handler in
  `apps/session/commands.py` veröffentlichen bisher keine Ereignisse; `submission.received` hat noch keinen
  Erzeuger.)
- **HTTP (Profil Einreichung):** django-ninja mit OpenAPI, z. B.
  `POST /api/v1/einreichung/antraege` (Vermerk 11.11.2026: Diese Adresse entsteht nicht; das Profil liegt an der
  OParl-Ausgabe je Mandant, Nachtrag #1228 unten). Pflicht-Header `Idempotency-Key`. Fehler als
  `application/problem+json` nach RFC 9457. Erfolg mit `201` und Quittung: Eingangsnummer,
  Eingangszeit, Inhalts-Hash. Zugriff über Tokens mit Berechtigungsumfang.
- **Idempotenz:** Beide Wege tragen einen Idempotenzschlüssel. Der Eigentümer speichert Schlüssel,
  Hash der Anfrage und Quittung. Wiederholung mit gleichem Schlüssel und gleicher Anfrage liefert
  dieselbe Quittung; gleicher Schlüssel mit anderer Anfrage wird abgelehnt (`422`); fehlt der
  Schlüssel, antwortet die API mit `400`. Das folgt dem IETF-Entwurf zum Header
  `Idempotency-Key`.
- **Clients:** eine Schnittstelle mit zwei Implementierungen, `InProcessClient` (gleiche
  Installation) und `HttpClient` (getrennte Installationen). Beide bestehen dieselbe
  Vertragstestsuite.
- **Startumfang:** `submission.submit`, `submission.withdraw`, `attendance.respond`,
  `invitation.acknowledge`. Befehlsschemas liegen wie Ereignisschemas in `hub/contracts`
  ([A5](20260929-ereignisvertraege.md)).
- **Alte Wege** werden nach `docs/RELEASE_POLITIK.md` abgekündigt und entfernt. Die alte
  Session-API ist bereits abgekündigt (siehe CHANGELOG, Abschnitt „Abgekündigt“).
- **Keine asynchrone Ausnahme für Offline-Clients:** Eine App, die offline eine Zu- oder Absage
  erfasst, speichert sie lokal und wiederholt den Befehl mit demselben Idempotenzschlüssel, bis
  eine Quittung vorliegt.

## Alternativen

- **Befehle als asynchrone Nachrichten.** Keine sofortige Eingangsnummer, Validierungsfehler
  erst später, die Oberfläche müsste Zwischenzustände verwalten. Verworfen.
- **Direkter Aufruf von Session-Services aus Work (heutiger Weg).** Koppelt die Fachmodule,
  verhindert getrennte Installationen und hält drei Validierungen am Leben. Verworfen.
- **Immer HTTP, auch innerhalb einer Installation.** Netz- und Anmeldeaufwand ohne Nutzen, wenn
  beide Module im selben Prozess laufen. Verworfen als Standard; der HTTP-Client bleibt für
  getrennte Installationen.
- **Doppelklickschutz nur im Client.** Schützt nicht vor dem Fall, dass die Antwort nach
  erfolgreicher Verarbeitung verloren geht. Verworfen.
- **Eigenes Fehlerformat.** Widerspricht den Engineering-Standards, die RFC 9457 vorgeben.
  Verworfen.

## Folgen

**Positiv**

- Ein Validierungsweg je Vorgang beim Eigentümer statt drei oder vier.
- Sofortige Quittung für Nutzer; Wiederholungen sind gefahrlos.
- Work und Session lassen sich getrennt installieren, ohne dass sich die Bedeutung ändert.
- Die HTTP-Befehle sind zugleich die Grundlage des offenen Profils „Einreichung“.

**Negativ**

- Über HTTP hängt der Aufrufer an der Erreichbarkeit des Eigentümers; Work muss Ausfälle anzeigen
  und später wiederholen.
- Der Idempotenzspeicher braucht eine Aufbewahrungsfrist und Aufräumen.
- Zwei Client-Implementierungen sind zu pflegen.
- Bestehende Integrationen müssen innerhalb der Abkündigungsfrist umstellen.

## Prüfung (Fitnessfunktion)

- Die Vertragstestsuite läuft in der CI gegen `InProcessClient` und `HttpClient`.
- Tests: gleiche Anfrage mit gleichem Schlüssel ergibt dieselbe Quittung; abweichende Anfrage
  ergibt `422`; fehlender Schlüssel ergibt `400`; alle Fehler im Format RFC 9457.
- import-linter: Work importiert nichts aus Session (Vertrag `independence` aus
  [A1](20260929-schichtenmodell.md)).
- Kennzahl: je Vorgang genau ein Einreichungs- bzw. Rückmeldeweg nach Ablauf der Abkündigung.
- Änderungen am OpenAPI-Schema der Einreichungs-API folgen der Release-Politik.

## Nachtrag zur Umsetzung (#539)

Die Entscheidung bleibt unverändert; die Umsetzung in `hub/commands/` legt Folgendes fest.

- **Idempotenzspeicher in der Plattform.** Schlüssel, Hash der Anfrage und Quittung liegen fachfrei
  in `events_idempotency` (`apps.events.idempotency.run_once`). Der Dispatcher belegt den Schlüssel
  in derselben Transaktion, in der der Handler des Eigentümers die Fachdaten schreibt; scheitert der
  Handler, rollt beides zurück. Gleichzeitige Anfragen mit demselben Schlüssel warten am eindeutigen
  Index, der Handler läuft nur einmal. Bereich eines Schlüssels sind Mandant und Auslöser; die
  Aufbewahrung beträgt 30 Tage (`EVENTS_IDEMPOTENCY_RETENTION_DAYS`). Aufgeräumt wird täglich per
  Zeitplan (`apps/events/schedules.py`), von Hand mit `events_idempotency_purge`.
- **Eine Quittung ist immer festgeschrieben.** Der Dispatcher öffnet die Transaktion des
  Eigentümers selbst als äußerste Transaktion. `dispatch()` in einer offenen Transaktion des
  Aufrufers ist ein Programmierfehler (`NestedTransactionError`): Dort lägen Fachdaten und Schlüssel
  nur in einem Sicherungspunkt, und ein späteres Rückrollen außen nähme eine schon zurückgegebene
  Quittung wieder weg. Über HTTP kann das nicht vorkommen; so bedeuten beide Wege dasselbe. Der
  Aufrufer hält seinen eigenen Stand deshalb getrennt fest: Schlüssel merken, Befehl senden,
  Quittung speichern. Scheitert der letzte Schritt, liefert die Wiederholung mit demselben
  Schlüssel dieselbe Quittung.
- **Reihenfolge der Prüfungen und Probleme** (RFC 9457, Typen unter
  `https://docs.mandari.de/api/probleme/`): fehlender oder ungültiger Schlüssel 400
  (`idempotenzschluessel-fehlt`), Inhalt ohne kanonische Darstellung 422 (`validierung`, siehe
  Quittung), unbekannter Befehl 404 (`befehl-unbekannt`), kein Handler in dieser Installation 501
  (`befehl-nicht-verfuegbar`), Inhalt passt nicht zum Schema 422 (`validierung`, mit `errors` als
  JSON-Pointer ohne Werte), Schlüssel für eine andere Anfrage 422
  (`idempotenzschluessel-wiederverwendet`). Fachliche Ablehnungen meldet der Handler selbst (z. B.
  409), jede andere Ausnahme wird zu 500 mit festem Text. Über HTTP kommen 401, 403, 405, 413 und
  415 dazu, im `HttpClient` 503 (Eigentümer nicht erreichbar) und 502 (unerwartete Antwort). Für den
  Status eines Problems gilt im `HttpClient` der HTTP-Status der Antwort, nicht die Angabe im Inhalt.
- **Protokoll ohne Inhalte.** Das Log nennt Name, Version, Mandant, Korrelation und Ergebnis.
  Scheitert ein Befehl unerwartet, kommen der Typ der Ausnahme (samt Ursachen und SQLSTATE) und die
  Aufrufstellen dazu, nie die Meldung der Ausnahme und kein Quelltext: Meldungen zitieren Werte,
  etwa die Datenbank mit „Key (email)=(…) already exists“. Auf diese Zusage stützt sich die
  Ausnahme für Inhaltsfelder in den Verträgen ([A5](20260929-ereignisvertraege.md), Nachtrag).
- **Handler beim Eigentümer:** Registriert wird nur für einen Befehl im Register, und nur aus dem
  Paket, das der Vertrag als `x-owner` nennt; sonst bricht der Start ab.
- **Zwei HTTP-Ebenen, eine Entscheidung.** Die Entscheidung oben nennt für das Profil Einreichung
  django-ninja mit OpenAPI und sprechenden Adressen (`POST /api/v1/einreichung/antraege`). Das
  bleibt so (Vermerk 11.11.2026: überholt, siehe Nachtrag #1228): Es ist die öffentliche, dokumentierte Schnittstelle für Fremdsysteme und entsteht mit
  dem Profil (#540). Der allgemeine Weg `POST …/<befehl>/v<version>` aus `hub.commands.http` ist
  etwas anderes: die Verbindung zwischen zwei mandari-Installationen, über die der `HttpClient`
  jeden Befehl des Registers senden kann (JSON-Objekt, `Idempotency-Key` mit oder ohne
  Anführungszeichen, Anmeldung über eine Funktion der Installation, die Mandant, Auslöser und
  erlaubte Befehle liefert; Erfolg 201 mit Quittung). Er hat kein eigenes OpenAPI-Dokument; sein
  Vertrag sind die Schemas im Register. Beide Ebenen rufen denselben Dispatcher auf, prüfen also
  gleich und liefern dieselbe Quittung und dieselben Probleme. Die Adressen des allgemeinen Wegs
  werden erst eingebunden, wenn ein Eigentümer Befehle anbietet.
- **Quittung:** Eingangsnummer bzw. Kennung des Eigentümers, Eingangszeit und Inhalts-Hash (SHA-256
  über das kanonische JSON des Inhalts nach RFC 8785), dazu optional Kennung des Aggregats und weitere
  Kennungen. Eine Wiederholung erhält sie unverändert. Damit fremde JCS-Bibliotheken denselben Hash
  rechnen, lehnt der Befehlsweg Inhalte ohne eindeutige kanonische Darstellung mit 422 ab:
  Ganzzahlen außerhalb von ±(2^53 − 1) (RFC 8785 rechnet mit Doubles; große Zahlen gehören als
  Zeichenkette in den Inhalt) und Zeichenketten mit einem einzelnen Surrogat.
- **Verschachtelung:** Der Inhalt eines Befehls ist höchstens 64 Ebenen tief (Objekte und Listen).
  Tiefere Inhalte lehnt der HTTP-Weg mit 400 ab, `Command` mit `ValueError`. Kopieren, Prüfen und
  kanonisches JSON arbeiten rekursiv; ohne feste Grenze hinge es von Plattform und Python-Version
  ab, an welcher Stelle ein tiefer Inhalt scheitert.
- **Hashes sind keine Anonymisierung (offen, vor #540 ff. zu entscheiden).** Inhalts-Hash und Hash
  der Anfrage sind ungesalzene SHA-256-Werte und liegen bis zum Ablauf der Frist im
  Idempotenzspeicher. Bei `submission.submit` ist das gewollt: Der Hash ist der Nachweis für
  Einreichende. Bei Befehlen mit wenig Entropie wie `attendance.respond` (bekannte Kennungen, der
  Grund oft ein Wort) lässt sich der Inhalt aus dem Hash erraten, obwohl der Eigentümer den Grund
  verschlüsselt speichert. „Der Speicher hält keine Inhalte“ gilt dort nur eingeschränkt. Vor dem
  ersten Handler für einen personenbezogenen Befehl ist zu entscheiden: Hash der Anfrage als HMAC
  mit einem Schlüssel der Installation, und der Inhalts-Hash der Quittung je Befehl abschaltbar.
  Bis dahin führt kein Handler einen solchen Befehl aus.

## Nachtrag: erster Handler `submission.submit` (#540)

- **Ein Einreichungsweg.** Der Handler liegt in `apps/session/commands.py` und prüft allein: Mandant,
  Auslöser, Pflichttexte, Zielgremium, Anlagen. Work sendet über den `InProcessClient`, die Session-API v1
  und der abgekündigte Pfad rufen `dispatch()` auf (`application_service.submit_with_token`). Die drei Wege
  lesen nur noch ihr Format ein (Aliase der Antragsart, Kürzen optionaler Felder im alten Pfad); Work behält
  die Hinweise seines Formulars, etwa zur Begründung der Dringlichkeit. Mitunterzeichnende gehen als Text
  (`co_signers_text`, bis 5000 Zeichen) mit, wie Formular und APIs sie bisher annahmen; die Grenzen von
  `co_signers` (Liste) zu lockern wäre keine additive Änderung.
- **Auslöser bestimmen die Berechtigung.** `system:session.api-token.<Kennung>` steht für ein API-Token des
  Mandanten (gültig, „Anträge einreichen“; die einreichende Organisation ist die, die das Token in Work
  verbunden hat). `user:<Kennung>` steht für ein Mitglied der einreichenden Organisation mit
  `motions.submit_to_ris`, deren Verbindung zum Mandanten besteht und deren Token gültig ist. Andere Auslöser
  lehnt der Handler ab (403). Damit ist auch der Bereich des Idempotenzschlüssels je Token bzw. Person getrennt.
- **Anlagen gehen nicht in den JSON-Inhalt.** Der Inhalt nennt je Anlage Name, Größe und SHA-256; so deckt
  der Inhalts-Hash der Quittung auch die Anlagen ab. Die Dateien stehen in `Command.attachments` (SHA-256 →
  Datei). Über HTTP kommt ein Befehl mit Anlagen als `multipart/form-data`: der Inhalt im Teil `body`, jede Datei
  in einem Teil `attachment` (seit 0.14, `hub.commands.http`); der `HttpClient` sendet sie ebenso. Der Handler prüft Größe und Hash, Dateityp, Größe und Virenprüfung; nicht
  Angenommenes steht in der Quittung als Stelle und Code, nie mit Namen. Scheitert die Ablage, rollt der Befehl
  zurück (503).
- **Schlüssel in Work ohne eigenes Feld.** Work leitet den Schlüssel aus Dokument und Zeitpunkt seiner letzten
  Speicherung ab. Scheitert nach der Quittung das Speichern in Work, ist das Dokument unverändert und die
  Wiederholung erhält dieselbe Quittung. Eine festgehaltene Einreichung speichert das Dokument, jede spätere
  Einreichung trägt daher einen neuen Schlüssel. Nicht abgedeckt: Bearbeitet jemand das Dokument zwischen dem
  Fehler und der Wiederholung, entsteht ein zweiter Eingang.
- **API v1:** `Idempotency-Key` ist dort optional, weil die bestehende Schnittstelle sonst brechen würde. Ohne
  Schlüssel gilt jede Anfrage als neue Einreichung wie bisher. Die Pflicht gilt für das Profil Einreichung
  unter eigener Adresse (`POST /api/v1/einreichung/antraege`), das noch aussteht. (Vermerk 11.11.2026: Das
  Profil ist mit #1228 umgesetzt, unter `…/api/oparl/body/kommparl/submissions/`.) Die Antwort trägt zusätzlich
  `submitted_at` (Eingangszeit der Quittung; `received_at` heißt im Rückmeldestand schon der Eingang bei der
  Verwaltung) und `content_hash`.
- **Inhalts-Hash gewollt.** Die offene Frage zu HMAC und abschaltbarem Inhalts-Hash (#541) betrifft erst
  personenbezogene Befehle mit wenig Entropie; für Anträge bleibt der Hash der Nachweis für Einreichende.

## Nachtrag: Profil Einreichung und personenbezogene Befehle (#1228)

- **HMAC für personenbezogene Befehle (entschieden).** Für Befehle der Sichtbarkeit `personenbezogen`
  (`attendance.respond`, `invitation.acknowledge`) bildet der Dispatcher den Hash der Anfrage und den Inhalts-Hash
  der Quittung als HMAC-SHA-256 mit einem Schlüssel der Installation (`hub.commands.canonical.keyed_content_hash`,
  abgeleitet aus `SECRET_KEY`). Gleiche Inhalte ergeben weiter denselben Wert, Wiederholungen und Konflikte erkennt
  der Speicher wie bisher; aus Kennungen und einem kurzen Grund lässt sich der Inhalt aber nicht mehr erraten. Der
  Inhalts-Hash solcher Quittungen ist damit für Aufrufende nicht nachrechenbar, was bei Rückmeldungen nicht gebraucht
  wird. Ein Wechsel von `SECRET_KEY` lässt Wiederholungen offener Schlüssel als neuen Inhalt erscheinen (422); das
  betrifft höchstens Rückmeldungen innerhalb der Aufbewahrungsfrist. Alle anderen Befehle behalten den ungesalzenen
  Hash; bei `submission.submit` bleibt er der Nachweis für Einreichende.
- **Handler** für `submission.withdraw`, `attendance.respond` und `invitation.acknowledge` liegen in
  `apps/session/commands.py`. Auslöser sind Personen (`user:<id>`); die Rechte entsprechen dem Einreichen aus Work
  und der Rückmeldung im Portal. `submission.submit` hält die einreichende Person fest (`submitted_by_user`); zurück
  nimmt nur sie, solange sie für die Organisation einreichen darf. Rücknahme nur in den Ständen eingereicht,
  eingegangen, in Prüfung und angenommen, sonst 409.
- **HTTP-Ebene des Profils:** Die Endpunkte nach dem Profil Einreichung von kommParl liegen an der OParl-Ausgabe je
  Mandant (`…/api/oparl/body/kommparl/submissions/` und weitere), nicht unter `/api/v1/einreichung/antraege`
  ([Nachtrag #1228 zum ADR „Eine Schnittstelle“](20261105-eine-schnittstelle-api-first.md)). Dort ist
  `Idempotency-Key` Pflicht.

## Nachtrag: Befehlsschicht (#1588)

- **Umfang:** Seit der Entscheidung [API-first ohne Ausnahme](20261128-api-first-ohne-ausnahme.md) ist jede
  Datenänderung ein Befehl, auch innerhalb eines Moduls aus seiner eigenen Oberfläche. Die Technik bleibt die dieser
  Entscheidung.
- **Freigabe:** Ein Handler mit `Exposure` (`hub.commands.exposure`) ist zugleich eine Operation der gemeinsamen
  Schnittstelle (`hub.api.befehle`): `POST /api/mandari/v1/<bereich>/<mandant>/befehle/<befehl>/v<version>`. Den
  Mandanten nennt dort die Adresse (Mandantenbereich, vom Eigentümer angemeldet), die Anmeldung gilt einer Person
  (`Principal.tenant_ref` ist dann `None`). Der allgemeine Weg zwischen Installationen (`command_urlpatterns`) bleibt
  unverändert.
- **Weg:** Der Dispatcher hält den Weg eines Befehls fest (`hub.commands.channel`: Oberfläche, Schnittstelle mit
  Client-ID, intern). Fachliche Prüfungen hängen nie davon ab; das Prüfprotokoll nennt ihn.
- **Feldfehler des Handlers:** `CommandError.invalid(meldung, {"feld": "regel"})` ergibt 422 (`validierung`) mit
  `errors` als JSON-Pointer, wie die Vertragsprüfung.

## Nachtrag: Weg zwischen Installationen eingebunden (#542)

- **Erster Eigentümer mit HTTP-Weg:** Session bindet `command_urlpatterns` unter `/api/v1/befehle/` ein
  (`apps/session/api/verbund.py`). Angemeldet wird mit dem Einreichungs-Token der Verwaltung (`SessionAPIToken` mit
  „Anträge einreichen“); es ergibt den `Principal` mit Mandant, Auslöser `system:session.api-token.<Kennung>` und den
  Befehlen `submission.submit` und `submission.withdraw`. Dieselben Regeln wie in der Session-API v1: erlaubte
  IP-Adressen, Ratenlimit des Tokens. `GET /api/v1/befehle/` prüft die Verbindung und nennt Mandant, Befehle und die
  Adresse des Rückmeldestands.
- **Ohne Organisation der anderen Installation:** Session kennt die Organisation einer anderen Installation nicht. Die
  Einreichung gehört zum Token (`submitted_via_token`), den Rückmeldestand liest dieselbe Installation mit demselben
  Token über die Session-API v1. Damit Meldungen genau einmal entstehen, nennt der Rückmeldestand stabile Kennungen
  der öffentlichen Stationen, ihrer Sitzungen und der Station des Beschlusses.
- **Header aus Problemen:** `problem_for` setzt neben `Allow` auch `Retry-After` aus der Erweiterung `retry_after`.
- Der `HttpClient` der Installation von Work nutzt diesen Weg (Betriebsart „andere Installation“ der Verbindung zur
  Verwaltung).

## Bezug

- [A5 Verträge](20260929-ereignisvertraege.md), [A2 Ereignistechnik](20260929-ereignistechnik-postgres.md)
- `docs/ENGINEERING_STANDARDS.md`, Abschnitt 6; `docs/SCHNITTSTELLE.md` (Session-API v1, Profil Einreichung);
  `docs/WORK.md` (Anträge einreichen); `docs/RELEASE_POLITIK.md`
- RFC 9457, Problem Details for HTTP APIs: https://www.rfc-editor.org/rfc/rfc9457
- IETF-Entwurf „The Idempotency-Key HTTP Header Field“:
  https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/
- K. Grzybek, Integration Styles:
  https://www.kamilgrzybek.com/blog/posts/modular-monolith-integration-styles
