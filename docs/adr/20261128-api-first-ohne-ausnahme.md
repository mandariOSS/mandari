# API-first ohne Ausnahme: Jede Datenänderung ist ein Befehl, die Oberfläche ein Client

- Status: angenommen, umgesetzt (02.12.2026)
- Datum: 2026-11-28, ergänzt am 30.11. und 02.12.2026 (Abgrenzung, Prüfung je Befehl, Stand der Umsetzung)
- Issue: #1588 (Teil von #489), Datendrehscheibe #476
- Paket: Drehscheibe und Plattform
- Erweitert: [Eine Schnittstelle: API-first](20261105-eine-schnittstelle-api-first.md)
- Hängt ab von: [A1 Schichtenmodell](20260929-schichtenmodell.md),
  [A5 Verträge](20260929-ereignisvertraege.md),
  [A6 Befehle synchron](20260929-befehle-synchron.md),
  [Rechte mit Geltungsbereich](20261003-rechte-mit-geltungsbereich.md),
  [Installationsprofile](20261128-installationsprofile.md)

## Kontext

Die Entscheidung vom 05.11.2026 macht mandari API-first: eine Schnittstelle, ein Vertrag, die Oberfläche nutzt
dieselben Dienste. Für das Lesen gilt das weitgehend, für das Schreiben nicht. Heute ändern die Views von Session und
Work ihre Daten an rund 200 Stellen direkt über das ORM (Kennzahl K9 in `docs/DATENDREHSCHEIBE.md`). Nur vier Vorgänge
laufen als Befehl nach A6: Einreichen, Zurücknehmen, Zu- oder Absage und Empfangsbestätigung.

Solange die Oberfläche selbst schreibt, gibt es zwei Wege mit zwei Prüfungen. Eine Funktion der Oberfläche fehlt in der
Schnittstelle, oder sie prüft dort anders. Kommunen, Partner und eigene Produkte können keine eigene Oberfläche auf
derselben Schnittstelle bauen, und ein Modul lässt sich nicht als eigener Dienst betreiben.

## Entscheidung

Die Projektleitung hat am 28.11.2026 entschieden: **mandari wird API-first ohne Ausnahme.**

1. **Jede Datenänderung ist ein Befehl beim Eigentümer.** Der Befehl hat einen Vertrag in `hub/contracts` (JSON Schema,
   A5) und einen Handler im Paket, das der Vertrag als `x-owner` nennt (A6). Der Handler prüft Mandant, Person und
   Rechte mit dem Rechtemodell seines Moduls, schreibt in der Transaktion des Befehls, hält die Änderung im
   Prüfprotokoll fest und veröffentlicht Ereignisse im selben Commit. Er liefert eine Quittung oder einen Fehler nach
   RFC 9457.
2. **Die eigene Oberfläche ruft dieselben Befehle wie jeder andere Client.** Eine View liest nur ihr Formular und ruft
   den Befehl in einer Zeile auf (`ausfuehren(request, name, inhalt)`). Sie schreibt nicht über das ORM. Im selben
   Prozess geht der Aufruf direkt an den Dispatcher (wie A6, kein HTTP im eigenen Prozess). JavaScript der Oberfläche
   nutzt die HTTP-Operation mit der Browser-Sitzung und CSRF-Token. Beide Wege laufen durch denselben Handler.
3. **Jeder freigegebene Befehl ist ohne weiteren Code eine Operation der gemeinsamen Schnittstelle:**
   `POST /api/mandari/v1/<bereich>/<mandant>/befehle/<befehl>/v<version>`, mit `Idempotency-Key`, Access-Token im
   Namen einer Person (Scope je Modul, für Session `sitzung:schreiben`) oder Browser-Sitzung, und mit Eintrag in
   `docs/schnittstelle/openapi.json`. Der Inhalt ist das Schema des Vertrags, die Antwort die Quittung.
4. **Serverseitiges Rendern bleibt erlaubt und ist der Normalfall** (Barrierefreiheit, Auffindbarkeit, wenig
   JavaScript), wie in der Entscheidung vom 05.11.2026. Die Oberfläche ist nur nicht mehr die einzige, die schreiben
   kann.
5. **Ein Scope öffnet nur den Weg.** Rechte prüft immer der Handler, so wie für die Oberfläche. Ein Token im Namen einer
   Person darf nie mehr als die Person. Dienste ohne Person schreiben nicht über diesen Weg. Ein Modul darf den Zugang
   über Anwendungen an ein eigenes Recht knüpfen (Session: „API-Zugang“), damit der Mandant entscheidet, ob seine Leute
   über Anwendungen arbeiten. Der Rückweg eines angebundenen Dienstes ohne Person ist trotzdem ein Befehl mit Vertrag,
   Dispatcher und Quittung, nur mit eigenem Endpunkt und einem Dienstkonto, das an einen Mandanten gebunden ist
   (Protokolldienst: `session.minutes_draft.propose`, #1592). Er ist der einzige Handler ohne Freigabe.
6. **Die CI setzt das durch.** Ein Ratchet zählt die ORM-Schreibzugriffe in Views je Datei; der Bestand darf nur
   sinken (`scripts/check_view_writes_ratchet.py`, Kennzahl K9, seit 02.12.2026 null). Die Befehlsparität im Job
   „Schnittstelle“ verlangt für jeden Befehl eine Operation, ohne Ausnahmeliste. Ein Test prüft je freigegebenem
   Befehl, dass Oberfläche und Schnittstelle denselben Handler erreichen und keine Fachfunktion an ihm vorbei
   aufgerufen wird (Abschnitt „Prüfung“).

### Kriterien für eigene Dienste

Es gelten die Kriterien D1 bis D6 aus [Installationsprofile](20261128-installationsprofile.md), Abschnitt 4: Ein Teil
wird ein eigener Dienst, wenn alle erfüllt sind, insbesondere ein belegter Nutzen (D5). Diese Entscheidung schafft die
Voraussetzung für D3 und D4: Ändert jede Funktion ihre Daten nur über Befehle beim Eigentümer, nimmt ein abgetrennter
Dienst dieselben Befehle über den `HttpClient` aus A6 an. An Verträgen, Handlern und Oberfläche ändert sich dabei
nichts. Messbar ist das an den Kennzahlen K1, K5, K7 und K9 für den Teil, die alle bei null stehen müssen. Ein eigener
Dienst nur der Ordnung halber kostet Betrieb, Latenz und Fehlerfälle und wird nicht gebaut.

### Abgrenzung: was kein Befehl ist

Befehle gelten für Fachdaten, die eine angemeldete Person in einem Mandanten (Session, Work, später ein eigenes
Bürgerportal) ändert. Vier Arten von Schreibzugriffen sind keine Befehle, weil sie ohne Person oder vor der Anmeldung
laufen, die Anmeldung selbst schützen oder nur das Lesen festhalten. Auch sie schreiben nie in Views, sondern über den
Dienst ihres Eigentümers (K9 zählt sie mit und steht bei null):

- **Identitätsanbieter (`apps.accounts`):** Anmeldung und Anmeldeversuche, Abmelden, Registrierung, Bestätigung der
  E-Mail-Adresse, Passwort zurücksetzen, Sitzungen und Sicherheitsschlüssel des eigenen Kontos. Sie folgen den
  Abläufen des Anbieters (Formulare, Links per E-Mail, OpenID Connect) und sind für Anwendungen bewusst nicht über
  Access-Tokens erreichbar: Ein Token im Namen einer Person darf deren Anmeldung nicht ändern.
- **Öffentliche Beteiligung ohne Anmeldung (`insight_core`):** Abos mit Double-Opt-in, Bürgerfragen und Antworten über
  Links per E-Mail, Fehlermeldungen von der Fehlerseite. Sie gehören keinem Mandanten; mit Etappe 7 (#1593) bekommt das
  Bürgerportal eigene Befehle für angemeldete Personen (Merkliste).
- **Betriebsdaten und Bereitstellung:** Messwerte wie die Nutzung des KI-Assistenten und Anmeldeversuche sowie die
  Bereitstellung aus dem Kundenportal (Dienstkonto, kein Auftrag einer Person; Punkt 5). Sie schreibt über die
  Mandantenverwaltung (`apps/tenants/schreiben.py`).
- **Lesen mit Nachweis:** Downloads und Einsichten, die nur festhalten, wer was gelesen hat (Prüfprotokoll von Session,
  Leitstelle, Betroffenenauskunft, Abruf einer Exportdatei). Der Eintrag entsteht über das Protokoll des Eigentümers
  (`apps.session.audit`). Ein Export, der Daten ändert (etwa Positionen als ausgezahlt kennzeichnet), ist dagegen ein
  Befehl (`session.allowance.export_sepa`); die Datei liest die Oberfläche danach.

Ebenso kein eigener Befehl sind Zwischenablagen ohne fachliche Wirkung: Dateien, die eine Anwendung für das Profil
Einreichung vorab hochlädt (`SessionSubmissionUpload`), wirken erst mit dem Befehl `submission.submit`, der sie einer
Einreichung zuordnet. Der letzte Zugriff einer Person (`SessionUser.last_access`) ist ein Messwert wie oben.

Diese Abgrenzung stand zuerst als Nachtrag vom 30.11.2026 unter dem ADR und ist seit dem 02.12.2026 Teil der
Entscheidung.

### Verhältnis zu bestehenden Entscheidungen

- **A6 (Befehle synchron)** bleibt die Technik: Dispatcher, Quittung, Idempotenz, RFC 9457, In-Process- und
  HTTP-Client. Neu ist der Umfang. A6 galt für Befehle zwischen Modulen, jetzt gilt es für jede Änderung, auch innerhalb
  eines Moduls aus seiner eigenen Oberfläche. Den Weg `POST …/<befehl>/v<version>` zwischen Installationen ergänzt die
  gemeinsame Schnittstelle um Adressen je Mandantenbereich. Beide rufen denselben Dispatcher.
- **„Eine Schnittstelle“ (05.11.2026)** bleibt in Kraft. Ihr Abschnitt „Die Oberfläche nutzt dieselben Dienste“ wird
  verschärft: Geschrieben wird nur über Befehle, nicht über beliebige Dienste. Die API-Parität („jede Aktion der
  Oberfläche gibt es als Befehl“) wird mit dieser Entscheidung durchgesetzt statt angestrebt. Die Alternative
  „Oberfläche ruft die eigene HTTP-Schnittstelle auf“ bleibt verworfen; die Oberfläche ruft den Dispatcher im Prozess.
- **A5 (Verträge)** gilt unverändert. Befehle der internen Bereiche (`session.*`, `work.*`) haben den Eigentümer ihres
  Moduls und sind nie `oeffentlich`. Ihr Vertrag nennt je Feld einen `title`; die Oberfläche zeigt ihn in Meldungen.
- **Lesen** bleibt bei den Abfragen des Eigentümers (Selektoren, OParl-Ausgaben je Mandant, Profil Einreichung). Für
  Listen nutzen alle Bereiche dieselben Seiten wie OParl (`apps/common/api/pages.py`). Lesende Operationen für
  Anwendungen mit Scopes je Bereich, auch für Dateien wie Exporte und Anlagen, gehören zur Schnittstelle für eigene
  Oberflächen (#1591); sie ändern nichts und brauchen deshalb keinen Befehl.

## Alternativen

- **Views schreiben weiter, die Schnittstelle bekommt eigene Endpunkte je Funktion.** Zwei Wege mit zwei Prüfungen,
  das heutige Problem. Verworfen.
- **Eine Single-Page-Anwendung als einzige Oberfläche.** Barrierefreiheit, Auffindbarkeit und Aufwand sprechen dagegen,
  wie am 05.11.2026. Verworfen.
- **Pydantic-Modelle als Eingabe-Schema statt JSON Schema in `hub/contracts`.** Zwei Quellen für denselben Vertrag
  liefen auseinander; die Verträge prüft die CI schon heute auf additive Änderungen und erzeugt daraus Katalog und
  Beschreibung. Das Schema des Vertrags ist deshalb auch der Inhalt der HTTP-Operation. Verworfen.
- **Die Oberfläche ruft die HTTP-Operation im eigenen Prozess.** Netz- und Serialisierungsaufwand ohne Gewinn
  (A6, „Immer HTTP“). Verworfen.

## Folgen

**Positiv**

- Eine Prüfung je Vorgang. Oberfläche und Schnittstelle können nicht auseinanderlaufen.
- Jede Funktion der Oberfläche steht ohne Zusatzaufwand in der Schnittstelle, mit Idempotenz, Quittung, Prüfprotokoll
  und OpenAPI.
- Doppelt abgeschickte Formulare wirken nur einmal (Idempotenzschlüssel im Formular).
- Module lassen sich später als eigene Dienste betreiben, wenn die Kriterien oben zutreffen.

**Negativ**

- Jede schreibende Funktion braucht einen Vertrag und eine Fachfunktion; die erste Umstellung einer View kostet Zeit.
- Rund 200 Schreibstellen in Views ziehen bereichsweise um. Bis dahin gelten zwei Wege, der Ratchet verhindert neue.
- Befehle laufen in einer eigenen Transaktion. Mehrere Änderungen, die gemeinsam gelingen müssen, sind ein Befehl,
  nicht mehrere.

## Umsetzung

- **Fundament (#1588, 28.11.2026):** `hub.commands` (Freigabe `Exposure`, Mandantenbereiche, `ausfuehren` und
  `Ergebnis`), `hub.api.befehle` (Operation, Anmeldung, Beschreibung), `apps.session.befehle` (Helfer `@befehl` mit
  Rechten nach dem Rechtemodell von Session, `Kontext`), Scope `sitzung:schreiben`, Ratchet K9, Beispiel
  Textbausteine. Anleitung: [DATENDREHSCHEIBE.md, Abschnitt 6](../DATENDREHSCHEIBE.md#6-einen-befehl-anlegen).
- **Session (#1589):** alle Bereiche umgestellt, 174 freigegebene Befehle und der Rückweg des Protokolldienstes. Keine
  Session-View schreibt mehr über das ORM.
- **Work (#1590):** derselbe Helfer in `apps/work/befehle` (Rechte über die Mitgliedschaft, Scope `work:schreiben`),
  237 freigegebene Befehle. Keine Work-View schreibt mehr über das ORM.
- **Stand 02.12.2026:** K9 von 204 auf 0, 411 freigegebene Befehle, Befehlsparität ohne Ausnahmeliste, Prüfung je
  Befehl (`hub/api/tests/test_befehle_ein_weg.py`). Damit ist die Befehlsschicht fertig: Neue Änderungen entstehen nur
  noch als Befehl, sonst bricht die CI ab.
- **Was bleibt, ist Trennung der Module, nicht Befehlsschicht:** K1 (Session schreibt beim Veröffentlichen in den
  RIS-Bestand), K5 (Session-Spiegel liest `OParl*.objects`) und K7 (Importe zwischen Session, Work und Bürgerportal).
  Sie stehen im Epic der Datendrehscheibe (#476) mit #537 (Session-Spiegel), #1590 und #538 (Work und Session) und
  sind für einen Teil Voraussetzung, bevor er ein eigener Dienst wird (Kriterien oben).

## Prüfung (Fitnessfunktion)

- `scripts/check_view_writes_ratchet.py` im Job „Qualität“: ORM-Schreibzugriffe in Views dürfen je Datei nur sinken
  (Stand 0).
- `scripts/check_schnittstelle.py` im Job „Schnittstelle“: Jeder Befehl im Register hat eine Operation, jede Operation
  nennt einen Befehl des Registers. Eine Ausnahmeliste gibt es nicht mehr.
- `hub/api/tests/test_schnittstelle.py`: Jede Version eines Befehls mit Handler hat ihre Operation, jeder Vertrag eines
  Befehls einen Handler.
- `hub/api/tests/test_befehle.py`: Für jeden freigegebenen Befehl gibt es die Operation mit `x-mandari-command`, sie
  verlangt Anmeldung; Anmeldung, Idempotenz und Fehler der Operation.
- `hub/api/tests/test_befehle_ein_weg.py`, je freigegebenem Befehl mit dem ersten Beispiel des Vertrags: Aufruf aus der
  Oberfläche, über HTTP mit der Browser-Sitzung und über HTTP mit einem Access-Token gelangen bis zu demselben Handler
  mit demselben Befehl und derselben Quittung (was der Handler dann entscheidet, prüfen die Tests der Module). Dazu
  statisch: Kein Code außerhalb des eigenen Moduls verweist auf eine Fachfunktion; Fachfunktionen ruft nur der
  Dispatcher. Dass der Handler im Paket des Eigentümers liegt, erzwingt die Registrierung (`Dispatcher.register`).

## Nachtrag 06.12.2026: Lesen zwischen Modulen über Abfragen (#1590)

„Lesen bleibt bei den Abfragen des Eigentümers“ ließ offen, wie ein Fachmodul die Abfragen eines anderen erreicht,
ohne dessen Selektoren zu importieren (Vertrag „Fachmodule kennen sich nicht“). Work las deshalb Ladungen,
Einreichungen und Rückmeldestände über Modelle und Dienste von Session.

- **Abfragen der Drehscheibe** (`hub/abfragen.py`): Der Eigentümer meldet eine Abfrage mit
  `@abfrage_handler("<modul>.<objekt>.<sicht>")` beim Start an, der Aufrufer stellt sie mit `abfragen(name, parameter,
  mandant=…, akteur=…)`. Name, Mandant, Auslöser und Fehler (RFC 9457) wie bei Befehlen; der Bereich des Namens nennt
  den Eigentümer, der Handler liegt in dessen Paket. Rechte prüft der Eigentümer im Handler.
- **Ergebnis nur aus JSON-Werten** (Dateien als `Datei`): dieselbe Form wie über die Schnittstelle, nie Modellobjekte.
  So kann eine Abfrage später ohne Umbau über HTTP laufen, wie heute schon der Rückmeldestand zwischen Installationen.
- **Kein Befehl:** Abfragen ändern nichts, haben keinen Idempotenzschlüssel und keine Quittung und laufen in der
  Transaktion des Aufrufers. Was festhalten muss, wer etwas gelesen hat, bleibt ein Befehl (Abschnitt „Abgrenzung“).
- **Erste Abfragen:** Session beantwortet den Stand des Einreichungs-Tokens einer Verbindung und die Ladungen im Portal
  von Work (`apps/session/abfragen.py`); Work fragt nur darüber (`apps/work/motions/verwaltung_lokal.py`,
  `apps/work/meetings/ladungen.py`).

Verworfen: die Selektoren des Eigentümers in die Drehscheibe verschieben (die Drehscheibe kennte dann die Tabellen der
Fachmodule, A1) und eine HTTP-Schnittstelle im eigenen Prozess (A6, „Immer HTTP“).

### Zweiter Teil: Einreichung und Rückmeldung (#1590)

Auch Einreichung und Rückmeldung lesen über Abfragen (`session.application.*`, `session.api_token.lookup`). Zwei Dinge
kamen dazu:

- **Hinweise** (`hub/hinweise.py`): Bisher meldete Work Signale auf den Modellen von Session an, um die Rückmeldung im
  selben Request anzustoßen. Jetzt melden die Signale in Session einen Hinweis, Work empfängt ihn und fragt nach dem
  Commit den Stand ab. Ein Ereignis über den Ausgang hätte die Rückmeldung und ihre Benachrichtigungen in den Worker
  verschoben (später und asynchron); das war ausdrücklich nicht gewollt.
- **Geteilte Typen als Vertrag** (`hub/contracts/rueckmeldestand.py`): Den Rückmeldestand bauen Session und liest
  Work; die Klassen liegen deshalb in der Drehscheibe. Verworfen: eine Kopie in Work (doppelter Code, zwei Stände
  derselben Form) und das Zurückfallen auf Wörterbücher in den Vorlagen.

Bewusst geblieben sind Lesezugriffe über Fremdschlüssel, die kein Import sind (`Motion.session_application` in der
Eingangsbestätigung, `AdministrationConnection.tenant` für den Namen der Verwaltung). Sie fallen mit Stufe 2 der
Installationsprofile (#1594), wenn die Fremdschlüssel zu Kennungen werden.
