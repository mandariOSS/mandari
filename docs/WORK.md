# Work: Registrierung, Einreichen bei der Verwaltung, Oberfläche prüfen, Suche, Benachrichtigungen, Vorlagen in der Fraktionssitzung

Implementierungsnotizen zu mandari Work (Arbeitsbereich für Fraktionen und Organisationen).

## 1. Registrierung und Zugangs-Mails

Implementierungsnotiz zu Einladungen, Gastzugängen, Selbstregistrierung und Freischaltung in
mandari work. Code: `apps/work/organization/emails.py` (Versand), `services.py` (Abläufe),
`selectors.py` (Anfragen, Freigebende), `apps/accounts/views.py` (`SelfRegisterView`,
`SelfRegisterConfirmView`). Vorlagen: `templates/work/organization/email/`.

### Versandweg der Zugangs-Mails

Alle Mails laufen über den Mail-Dienst `apps.common.mail` mit der Organisation, also über den Weg, den die
Organisation unter *Organisation → E-Mail-Einstellungen* gewählt hat:

- **mandari-Standardversand** (Voreinstellung; auch wenn „eigenes SMTP“ gewählt, aber kein Server
  eingetragen ist) oder
- **eigenes SMTP der Organisation** mit deren Absender.

Rückfall: Schlägt das eigene SMTP fehl und ist „Bei SMTP-Fehler auf mandari-Versand zurückfallen“
aktiv (Voreinstellung), geht die Mail über den mandari-Standardversand – SMTP-Konfiguration und
Absender aus den Site-Einstellungen, ersatzweise aus den Umgebungsvariablen. Ohne Rückfall wird der
Fehler protokolliert; Freischalten und Ablehnen zeigen ihn in der Oberfläche an.

Ausnahmen: Links, mit denen sich ein Passwort setzen oder eine Adresse bestätigen lässt (Einladung,
Bestätigungslink der Selbstregistrierung, Gastzugang für neue Konten, Passwort-Zurücksetzen), gehen
immer über mandari (`via_organization=False`). Wer sie einlöst, gilt als Inhaberin des Postfachs; den
SMTP-Server einer Organisation trägt aber deren Verwaltung selbst ein und könnte die Links mitlesen.
Antworten landen bei der Kontaktadresse der Organisation, sofern hinterlegt; Anfragen an Freigebende
antworten direkt an die anfragende Person.
Jede Mail geht an genau eine Adresse. Versandfehler brechen den Ablauf nie ab; Freischalten und
Ablehnen melden in der Oberfläche, wenn die Mail nicht rausging.

Alle Vorlagen erweitern `emails/base_email.html` (Inliner, Textfassung per html2text) und escapen
Freitext wie Einladungsnachricht oder Ablehnungsgrund.

### Selbstregistrierung

| Schritt | Ergebnis | Mail |
|---------|----------|------|
| Formular `/accounts/register/<org>/` | Konto ohne Anmeldung, keine Mitgliedschaft | Bestätigungslink (48 h gültig) an die Person |
| Link öffnen (GET) | nur Bestätigungsseite – Link-Scanner lösen nichts aus; ohne Anmeldung Hinweis und Knopf zur Anmeldung, die danach zurück zum Link führt | – |
| Bestätigen (POST), angemeldet mit dem registrierten Konto | Adresse bestätigt, Mitgliedschaft entsteht | siehe unten |
| … mit automatischer Freischaltung | Mitgliedschaft aktiv | „Willkommen“ an die Person, In-App-Hinweis „Neues Mitglied“ an Freigebende |
| … ohne automatische Freischaltung | offene Anfrage (`Membership.registration_requested_at`) | Eingangsbestätigung an die Person, Anfrage an alle mit `members.invite` (ersatzweise Eigentümer), In-App-Hinweis „Registrierungsanfrage“ |
| Freischalten | Mitgliedschaft aktiv | „Zugang freigeschaltet“ mit Link und Hinweis auf Zwei-Faktor-Pflicht |
| Ablehnen (optional mit Begründung) | Mitgliedschaft gelöscht, `User.registration_rejected_at` gesetzt; das Konto wird nach 30 Tagen ohne andere Zuordnung automatisch gelöscht (`cleanup_orphaned_accounts`, siehe Löschkonzept) | „Registrierungsanfrage“ mit Begründung und Hinweis auf die Löschfrist |

- Die erlaubten Domains gelten für die bestätigte Adresse; angemeldete Konten registrieren sich
  immer mit ihrer Kontoadresse. Konten mit bestätigter Adresse treten ohne erneuten Link bei.
- Konten aus einer Einladung gelten als bestätigt (der Einladungslink kam per Mail über mandari).
  Besteht zur eingeladenen Adresse schon ein Konto, auch in anderer Groß-/Kleinschreibung, führt der
  Link zur Anmeldung; ein zweites Konto entsteht nicht.
- Wer den Bestätigungslink nie nutzt, behält kein Konto: unbestätigte Konten werden nach 9 Tagen
  automatisch gelöscht, sofern sie nirgends zugeordnet sind (Issue #238).
- Bestätigungsmails sind je IP und Adresse pro Stunde gedrosselt
  (`SELF_REGISTER_MAILS_PER_IP_PER_HOUR`, `SELF_REGISTER_MAILS_PER_ADDRESS_PER_HOUR`).
- Der Link meldet nicht an und bestätigt allein nichts: Bestätigen kann nur, wer mit dem Konto des
  Links angemeldet ist (Passwort und gegebenenfalls zweiter Faktor). Der Link beweist die Kontrolle
  über das Postfach, die Anmeldung die über das Konto, dessen Passwort bei der Registrierung gesetzt
  wurde. Ohne Anmeldung leitet die Bestätigung zur Anmeldung und danach zurück zum Link; mit einem
  anderen Konto wird sie abgewiesen (403).
- Hat jemand anderes die Adresse registriert, übernimmt die Inhaberin das Konto über „Passwort
  vergessen“. Das ersetzt das fremde Passwort, beendet dessen Sitzungen und bestätigt die Adresse;
  danach kann sie den Link angemeldet einlösen.

### Offene Anfragen und deaktivierte Mitglieder

Offene Anfragen erkennt `selectors.pending_registrations` ausschließlich am Feld
`registration_requested_at`. Deaktivierte Mitglieder erscheinen nur unter „Deaktivierte Mitglieder“;
Freischalten und Ablehnen liefern für sie 404. Die Migration `tenants/0021_registrierungsanfrage`
übernimmt Bestandsanfragen: inaktiv, keine Gäste, nicht eingeladen und seit dem Anlegen unverändert.

### Weitere Mails

- **Einladung** (`invitation.html`): beim Einladen und erneuten Senden, immer über mandari.
- **Gastzugang** (`guest_access.html`): Passwort-Link über mandari, Dokumentenlink über den
  Versandweg der Organisation.
- **Reaktivierung** (`access_granted.html`, Variante `reactivated`): beim Reaktivieren und wenn eine
  Einladung eine inaktive Mitgliedschaft wieder aktiviert.

### Tests der Registrierung

`apps/work/organization/tests/test_registration_emails.py`, Selbstregistrierung ohne Kontoübernahme
in `apps/accounts/tests/test_login_2fa.py`.

## 2. Anträge digital bei der Verwaltung einreichen (Work → Session)

Fraktionen im Work-Portal reichen Anträge direkt beim Session-RIS ihrer Verwaltung ein und
sehen ohne Rückfrage Eingangsnummer, Bearbeitungsstatus und Beratungstermine (Issue #40).

### Ablauf der Einreichung

1. **Verwaltung** (Session): *Einstellungen → Einreichungs-Zugänge* → Token für die Fraktion
   erstellen. Der Token (64 Zeichen) wird genau einmal angezeigt und sicher übergeben.
   Technisch ist das ein `SessionAPIToken` mit `can_submit_applications`; gespeichert wird nur
   der SHA-256-Hash. Tokens lassen sich mit Ablaufdatum versehen und jederzeit zurückziehen.
   Für einen Tokenwechsel erneuert die Verwaltung den Zugang (*Erneuern*, Befehl `session.api_token.renew`, #1723):
   Derselbe Zugang bekommt ein neues Token, das bisherige gilt sofort nicht mehr. Einreichungen, die mit dem Zugang
   eingingen, bleiben ihm zugeordnet; die Fraktion trägt nur das neue Token ein und sieht ihren Rückmeldestand
   weiter, auch aus einer anderen mandari-Installation (#542). Zurückgezogene oder abgelaufene Zugänge lassen sich
   nicht erneuern (409).
2. **Fraktion** (Work): *Organisationseinstellungen → Verwaltung* → Token einfügen. Er wird
   sofort geprüft; es entsteht eine `AdministrationConnection` (Organisation ↔ Verwaltung,
   Token-Hash, Präfix). Recht: `faction.manage`.
3. **Einreichen**: Im Dokument-Editor erscheint für Mitglieder mit `motions.submit_to_ris`
   die Aktion „Bei Verwaltung einreichen“ (Menü „Ablauf“ und Schritt „Einreichung“). Die Seite
   `documents/<id>/submit-ris/` zeigt die Dokumentvorschau und ein vorbelegtes Formular:
   Titel, Antragsart (aus Dokumenttyp/Titel geraten), Beschlussvorschlag, Begründung,
   finanzielle Auswirkungen (aus Überschriften wie „Beschlussvorschlag“, „Begründung“,
   „Finanzielle Auswirkungen“ herausgelöst), Zielgremium, Mitunterzeichnende, Dringlichkeit,
   Wunschtermin. Nach Bestätigung sendet Work den Befehl `submission.submit` über den Client
   (`hub.commands.InProcessClient`, Issue #540); geprüft wird im Session-Handler
   (`apps/session/commands.py`), derselbe wie für die APIs. Es entsteht der `SessionApplication`-Datensatz mit
   Eingangsnummer `A/<Jahr>/<Nr>`, die Quittung nennt Eingangsnummer, Eingangszeit und Inhalts-Hash. Erst
   danach hält Work seinen Stand fest: Das Dokument wechselt auf „Eingereicht“ und ist über
   `Motion.session_application` verknüpft. Der Idempotenzschlüssel kommt aus Dokument und Zeitpunkt seiner
   letzten Speicherung; scheitert das Festhalten in Work, liefert die Wiederholung dieselbe Quittung statt
   eines zweiten Eingangs.
4. **Einreichen setzt den Status über die Übergänge**: `Motion.advance_to("submitted")` geht die
   definierten Übergänge (`Motion.VALID_TRANSITIONS`); wer mit `motions.approve` einen Entwurf
   einreicht, gibt ihn damit zugleich frei. Die einreichende Person erhält eine
   **Eingangsbestätigung per E-Mail** (Eingangsnummer, Verwaltung, Link zur Statusseite) über den
   Mailweg der Organisation (eigenes SMTP oder mandari-Versand, `work/organization/email/submission_receipt.html`).
   Die Mail geht nach dem Commit raus; ein Versandfehler bricht die Einreichung nicht ab.
5. **Rückmeldung** (Issue #316): Jede Änderung in Session am Antrag, an der daraus entstandenen
   Vorlage, ihren Stationen der Beratungsfolge, den TOPs oder Sitzungen stößt per Signal
   (`apps/work/motions/signals.py`) nach dem Commit `administration_feedback.sync_application` an.
   Grundlage ist der öffentlich zulässige **Rückmeldestand**
   (`apps/session/services/application_feedback.py`) – dieselben Ö/NÖ-Regeln wie die OParl-Schnittstelle:

   - Vorlagen- bzw. Drucksachennummer nur bei veröffentlichter Vorlage (öffentlich, nicht Entwurf/Prüfung).
   - Je Station Gremium, Rolle, Sitzung (Datum, TOP) und Ergebnis nur, wenn Vorlage, Sitzung und TOP
     öffentlich sind; sonst nur „nicht-öffentlich beraten“ – ohne Gremium, Termin, Ergebnis, Beschlussnummer.
   - Beschluss (Ergebnis, Beschlussnummer) nur aus einer öffentlichen, entscheidenden Station
     (`authoritative` oder Rolle „Entscheidung“; ein TOP ohne Station zählt, wenn es keine entscheidende gibt).
   - Bearbeitungsnotizen der Verwaltung sind intern und erscheinen in Work nicht.
   - Bis zur Antwort nennt der Stand, wo der Antrag liegt (Issue #1769): federführendes Amt, beteiligte Ämter mit
     Ergebnis, Zwischenstand mit Wartegrund, Antwortfrist und voraussichtlicher Termin. Wie viel davon hinausgeht,
     stellt die Kommune ein ([Geschäftsgang](session/geschaeftsgang.md)); Personen nennt er nie.

   | Stand in Session | Work-Status |
   |---|---|
   | eingereicht | Eingereicht |
   | eingegangen / in Prüfung / angenommen / in Vorlage umgewandelt | Bei Verwaltung |
   | öffentliche Station einer Sitzung zugeordnet (nicht abgesagt, TOP nicht abgesetzt) | Auf Tagesordnung |
   | Beschluss: angenommen | Beschlossen |
   | Beschluss: abgelehnt, oder Antrag abgelehnt | Abgelehnt |
   | Beschluss: zur Kenntnis genommen, oder Antrag bzw. Anfrage beantwortet | Erledigt |
   | Beschluss: zurückgezogen, oder Antrag zurückgezogen | Zurückgezogen |

   Der Work-Status wechselt nur über die definierten Übergänge und nur, wenn sich der Stand der
   Verwaltung ändert (`Motion.administration_status`) – eine Hand-Korrektur der Fraktion bleibt
   stehen, bis in Session wieder etwas passiert. Ergebnisse vertagter oder nicht-öffentlicher
   Beratungen ändern den Status nicht.

   Benachrichtigt werden Autor:in und Federführung (In-App + E-Mail nach Präferenz), jedes Ereignis
   genau einmal (`MotionAdministrationEvent`, eindeutiger Schlüssel je Dokument): Antragsstatus,
   Vorlagennummer, **„Beratung terminiert“ einmal je Termin** (Sitzung; Speichern, Umsortieren,
   TOP-Anlage oder Ergebnis melden nichts Neues, eine Verschiebung auf eine andere Sitzung schon),
   Beratungsergebnis, Beschluss, dazu die Schritte der Bearbeitung (anderes Amt, Zwischenstand, Termin, Frist
   verstrichen), mehrere zugleich in einer Mitteilung. Gespeichert wird nur der Schlüssel, kein Text. Für Dokumente, die vor
   Issue #316 eingereicht wurden, übernimmt der erste Abgleich den Stand ohne Benachrichtigungen.

   Anzeige: Statusseite `documents/<id>/submit-ris/` (Eingang, Vorlagennummer, Antwort und Bearbeitung,
   Beschluss, Beratungsfolge), Seitenleiste „Verwaltung“ und Kopfzeile im Editor, Dokumentenliste (Nummer am Titel).

   **Sitzungsdienst ausgeschaltet** (Issue #1590): Bei jeder Rückmeldung der Verwaltung und beim Festhalten der
   Einreichung hält Work den Stand aus der Abfrage `session.application.feedback` als `LetzterRueckmeldestand` fest
   (bereinigte Form der Session-API v1, verschlüsselt mit dem Mandantenschlüssel, Zeitpunkt des Erhalts). Die Anzeige
   selbst speichert nichts; gibt Session einen Antrag nicht mehr für die Organisation heraus, verwirft Work den
   festgehaltenen Stand. Ist Session in der Installation ausgeschaltet (`MODUL_SESSION=aus`), beantwortet niemand mehr die
   Abfrage; Statusseite, Seitenleiste und Kopfzeile zeigen dann diesen Stand mit „Der Sitzungsdienst ist ausgeschaltet.
   Stand vom <Datum>.“, die Liste die Nummer mit Hinweis und Datum (für Screenreader und im Titel). Ohne festgehaltenen Stand steht der Hinweis ohne
   Datum, Eingangsnummer und Status bleiben sichtbar. Für vorher eingereichte Anträge trägt
   `manage.py rueckmeldestaende_nachtragen --ausfuehren` den Stand einmal nach, solange Session läuft (ohne
   Benachrichtigungen).

6. **Admin**: Sammelaktionen für Anträge und Sitzungen speichern jedes Objekt einzeln, „Vorlage
   erstellen“ nutzt denselben Dienst wie das Session-Portal (`application_service.convert_to_paper`).
   So lösen auch Admin-Änderungen Audit-Log und Rückmeldung aus.

### Voraussetzungen für das Einreichen

- Verbindung vorhanden, Token gültig und nicht zurückgezogen, Verwaltung aktiv
- Dokumenttyp ist einreichbar (`MotionType.is_submittable`)
- Dokument im Status „Freigegeben“ – oder die einreichende Person besitzt `motions.approve`
- Noch keine Einreichung für dieses Dokument

Work prüft das vor dem Senden. Der Session-Handler prüft unabhängig davon noch einmal Mitgliedschaft und
Recht `motions.submit_to_ris`, Verbindung und Token, Pflichttexte (nicht nur Leerraum), Zielgremium des
Mandanten und die Grenzen des Vertrags (Titel 500, Beschlussvorschlag und Begründung je 50.000, finanzielle
Auswirkungen 10.000 Zeichen, Mitunterzeichnende 5.000 Zeichen als Text). Ablehnungen erscheinen im
Formular mit der Bezeichnung des Felds.

### Antragsfassung als PDF

Beim Einreichen aus Work entsteht aus den übermittelten Angaben automatisch ein schlichtes A4-PDF des Antrags
und hängt am Eingang, z. B. `Antrag A-2026-0003.pdf` (`application_service.attach_application_pdf`, Template
`session/pdf/application.html`, gekennzeichnet über `SessionFile.is_application_pdf`). Es enthält Titel, Antragsart,
Fraktion, einreichende Person, Datum, Eingangsnummer, Zielgremium, Wunschtermin, Dringlichkeit, Beschlussvorschlag,
Begründung, finanzielle Auswirkungen und Mitunterzeichnende – keine E-Mail-Adresse und keine Telefonnummer. Die Texte
sind Klartext aus dem Formular und werden escaped, HTML wird nicht übernommen. Einen Virenscan gibt es dafür nicht:
Das PDF entsteht auf dem Server und enthält keine hochgeladenen Inhalte. Scheitert die Erzeugung, wird das geloggt
und ohne PDF eingereicht; die Erfolgsmeldung zählt die Antragsfassung nicht als Anhang.

Bis zur Umwandlung ist die Antragsfassung intern wie die Anhänge (nur mit `view_applications`). `convert_to_paper`
hängt sie **öffentlich** an die Vorlage, alle anderen Anhänge bleiben nichtöffentlich (#584). Über OParl und damit im
Bürgerportal erscheint sie erst, wenn die Vorlage freigegeben ist (`oparl_publication.visible_files`: nicht Entwurf
oder Prüfung); als älteste öffentliche Anlage ist sie dort die Hauptdatei (`mainFile`). Die Verwaltung kann sie vorher
an der Vorlage auf nichtöffentlich stellen. Einreichungen über die API v1 erhalten kein PDF; im Befehl entscheidet
das Feld `application_pdf`, das Work setzt.

Anhänge gehen nicht als Text im Befehl mit: Der Inhalt nennt je Anhang Name, Größe und SHA-256, die Dateien stehen in
`Command.attachments`; zu einer anderen Installation gehen sie als `multipart/form-data` mit. Der Handler prüft Größe und Hash, Dateityp,
Größe und Virenprüfung; nicht Angenommenes meldet die Quittung als Stelle und Code, Work nennt dann den Namen.

### Dateien der Einreichung

- Befehl: `apps/session/commands.py` (Handler `submission.submit`), Vertrag
  `hub/contracts/schemas/submission.submit/v1.json`
- Service: `apps/work/motions/ris_submission.py` (Einreichen), `apps/work/motions/administration_feedback.py`
  (Rückmeldung), `apps/session/services/application_feedback.py` (öffentlich zulässiger Rückmeldestand)
- Work-Views: `apps/work/motions/views/ris.py`, `apps/work/organization/views/ris_settings.py`
- Session-Views: `apps/session/views/api_tokens.py`
- Templates: `work/motions/neu/einreichen.html`, `work/organization/neu/einreichung.html`,
  `session/neu/einstellungen/zugaenge.html`
- Tests: `scripts/smoke_ris_submission.py` (Fraktion → Verwaltung → Rückmeldung, Rechte, Sperren),
  `apps/work/motions/tests/test_verwaltung_rueckmeldung.py` (Ende-zu-Ende, Ö/NÖ, Idempotenz, Admin,
  Organisationstrennung), `apps/session/tests/test_antrag_rueckmeldung.py` (Aufbereitung, API),
  `apps/work/motions/tests/test_dokument_anhaenge.py` (Anhänge und Antragsfassung als PDF),
  `apps/session/tests/test_befehl_einreichen.py` (Handler, API v1, abgekündigter Pfad),
  `apps/work/motions/tests/test_einreichung_befehl.py` (Weg aus Work, Wiederholung, Prüfung im Handler)

### Getrennte Installationen (#542)

Arbeitet die Verwaltung mit mandari Session in einer anderen Installation (Fraktion in der Cloud, Verwaltung vor Ort),
trägt die Fraktion unter *Einstellungen › Verwaltung* zusätzlich die Adresse dieser Installation ein. Die Verbindung
hat dann die Betriebsart `entfernt` (`AdministrationConnection.mode`); Work prüft Adresse und Token dort
(`GET /api/v1/befehle/`). Token, Adresse, Mandant und Name der Gegenstelle und die Adresse des Rückmeldestands liegen
mit dem Mandantenschlüssel der Organisation verschlüsselt (`*_encrypted`, Verzeichnis `apps/common/crypto_registry.py`,
Issue #1695); den Token braucht Work bei jedem Aufruf.

- **Einreichen:** derselbe Befehl `submission.submit` wie in einer Installation, gesendet mit dem `HttpClient` an
  `POST /api/v1/befehle/submission.submit/v1` der Gegenstelle (`docs/SCHNITTSTELLE.md`, „Befehle zwischen
  Installationen“), mit demselben aus dem Dokument abgeleiteten `Idempotency-Key`. Ohne `submitting_organization`:
  Dort gehört die Einreichung zum Token. Ein Zielgremium wählt die Seite nicht aus, weil Work die Gremien der
  Gegenstelle nicht kennt.
- **Festhalten:** `work.document.record_submission` mit `via: entfernt` hält nur einen Antrag fest, den dieselbe
  Person eben über die Verbindung eingereicht hat (Vormerkung im Cache, 7 Tage; eine Wiederholung der Einreichung merkt
  ihn erneut vor), und nur, wenn der Token ihn bei der Verwaltung sieht. Dazu ruft er vor der Sperre des Dokuments den
  Rückmeldestand ab (Session-API v1) und legt `RemoteSubmission` an: Kennung dort, dazu verschlüsselt Adresse,
  Eingangsnummer, Name der Verwaltung und bereinigter Stand. Status und Ereignisse dieses ersten Stands gelten sofort
  (etwa „eingegangen“), ohne Benachrichtigung. Der Weg (`via`) steht schon vor dem Senden fest. Ist die Gegenstelle
  gerade nicht erreichbar, ergibt das 503; lehnt sie den Token ab, 409; die Wiederholung hält dieselbe Einreichung
  fest.
- **Rückmeldestand:** Der Zeitplan `apps.work.schedules.verwaltung_rueckmeldungen_abrufen` holt alle 15 Minuten den
  Stand offener Einreichungen (`administration_feedback.sync_remote`), mit Sperre gegen parallele Läufe und unter
  Beachtung von `Retry-After`. Ist eine Gegenstelle gestört, lässt der Lauf die übrigen Einreichungen derselben
  Organisation aus. Gespeichert wird nur eine bereinigte Form mit bekannten Feldern und begrenzten Längen
  (`remote_feedback_clean`), und nur, wenn sich der Stand geändert hat; der nächste Abruf richtet sich nach dem Takt
  ab Beginn des Laufs (15 Minuten weniger eine Minute Puffer), auch bei langen Sammelläufen. Ob ein Stand endgültig ist, steht unverschlüsselt in
  `RemoteSubmission.abgeschlossen`, damit der Zeitplan nur offene Einreichungen abfragt. Status, Ereignisse und Benachrichtigungen entstehen wie in derselben Installation; die
  Seiten zeigen Eingangsnummer, Drucksachennummer, Stationen und Beschluss genauso. Abgeschlossene Anträge (Beschluss,
  zurückgenommen, abgelehnt) ruft er nicht mehr ab.
- **Schutz:** nur `https` (`VERWALTUNG_HTTP_ERLAUBT` nur für Entwicklung), keine Adressen im eigenen oder einem
  internen Netz (Auflösen, Prüfen und Binden über `insight_core.services.safe_fetch`, streng), keine Weiterleitungen,
  Verbindungsaufbau 5 s, jeder Aufruf insgesamt höchstens 15 s, Antworten höchstens 1 MB auch entpackt (nur gzip und
  deflate, nie mehrfach kodiert; `insight_core.services.redirects.read_limited`). Von der Adresse des Rückmeldestands
  nimmt Work nur den Pfad; die Adresse der Installation steht in einer Schreibweise (Host klein, ohne Standardport).
  Texte der Gegenstelle zeigt Work nie an. Der Pfad der Installation gilt an einer Segmentgrenze (`/ris/…`, nie
  `/ris-alt/…`); Pfade mit `.`- oder `..`-Segmenten oder Trennern in einem Segment, auch (mehrfach) prozentkodiert,
  lehnt Work ab.
  Status der Verbindung (`remote_error`) schreibt Work nur für die Fassung der Verbindung, mit der der Aufruf lief
  (Token und Zeitpunkt des Verbindens). In der Demo-Instanz sind Verbindungen zu anderen Installationen abgeschaltet.
- **Störungen:** Lehnt die Gegenstelle den Token ab (401, 403), gilt die Verbindung als gestört; die Einstellungen
  zeigen es, und Einreichen geht erst nach einem neuen Token wieder. Kurze Ausfälle zeigt die Seite als Hinweis.
  Nimmt die Gegenstelle den Antrag an, merkt Work ihn sofort am Dokument vor (`RemoteSubmission` ohne Stand:
  Adresse, Kennung, Eingangsnummer, Name der Verwaltung, dazu `eingereicht_von` und die Fassung der Verbindung
  `verbunden_am`, in der Datenbank statt im Cache). Das Festhalten vervollständigt die Vormerkung; festhalten darf nur
  diese Person über dieselbe Fassung. Verbindet jemand die Organisation zwischen Senden und Festhalten neu (auch mit
  demselben Token), hält Work den Antrag nicht über die neue Verbindung fest (409). Die Vormerkung bleibt, und
  `can_submit` sperrt einen erneuten Versand, auch per E-Mail, damit kein zweiter Antrag entsteht. Über dieselbe
  Verbindung sendet eine Wiederholung nicht noch einmal, auch nicht nach einer Änderung am Dokument (neuer Schlüssel)
  oder bei inzwischen gestörter Verbindung, sondern hält nur die Vormerkung fest; wiederholen darf nur die Person, die
  eingereicht hat. Hält niemand fest, schließt der Zeitplan eine Vormerkung nach 30 Minuten über dieselbe Fassung ab
  (`VORMERKUNG_FRIST`), mit Eingangsbestätigung an die einreichende Person, falls sie noch Mitglied ist.
  Bei der Verwaltung gehört eine Einreichung zum Zugang, mit dem sie einging. Mit einem neuen Zugang bleibt der
  Stand früherer Einreichungen beim letzten abgerufenen.
- Dateien: `apps/work/motions/verwaltung_entfernt.py`, `apps/session/api/verbund.py`; Tests
  `apps/work/motions/tests/test_verwaltung_entfernt.py` (getrennte Installationen über HTTP),
  `apps/session/tests/test_einreichung_verbund.py`.

### Fraktionssitzung an den Sitzungsdienst melden

Zahlt die Verwaltung Sitzungsgeld für Fraktionssitzungen, meldet der Vorstand sie in Work (#152): Ist die Sitzung beendet
und die Teilnahme bestätigt, erscheint auf ihrer Seite „Teilnahme an den Sitzungsdienst melden“. Beginn, Ende und
Anwesende sind vorbelegt, wer früher ausgecheckt hat, mit dieser Uhrzeit.

- **Voraussetzung:** dieselbe Verbindung zur Verwaltung wie beim Einreichen, in derselben Installation, und bei der
  Verwaltung eine Entschädigungsregel für Fraktionssitzungen oder ein Sitzungsgeld an der Fraktion. Sonst fehlt der
  Schritt.
- **Wer melden darf:** wer die Teilnahme bestätigt, also Vorsitz und Vorstand. Ist keine Vorstandsrolle besetzt, genügt
  das Recht `faction.manage`.
- **Was die Verwaltung bekommt:** Tag, Uhrzeiten, Art der Sitzung und die ausgewählten Anwesenden, die sie als Person
  führt. Titel, Tagesordnung, Gäste und Abwesende nicht.
- **Danach:** Bis zur Entscheidung lässt sich die Meldung ändern. Ob anerkannt oder abgelehnt, mit Begründung, steht auf
  der Seite der Sitzung.

Code: `apps/work/faction/sitzungsdienst.py` (Seite und Dialog), `apps/work/auskunft.py` (bestätigte Anwesende),
`apps/session/services/fraktionsmeldung.py` (Annahme). Weg und Gründe:
[ADR 20261209](adr/20261209-session-entschaedigung-vorlagen-ablage.md).

## 3. Oberfläche von Work prüfen

Work hat seit 0.16 nur noch ein Erscheinungsbild: Seitenleiste mit sechs Bereichen, Suche in der Kopfzeile, Leiste
unten am Handy (`templates/work/base_work.html`, Aufbau in `apps/work/rahmen.py`; Vorlagen meist unter `work/*/neu/`).
Der frühere Rahmen und seine Seiten sind entfernt (#1773), alle bisherigen Adressen gelten weiter.

**Nach dem Update auf 0.16 ist nichts zu schalten.** Der Schalter `Organization.work_new_design` wirkt nicht mehr, der
Verwaltungsbefehl `work_neues_design` und das Feld im Admin sind entfallen. Organisationen, bei denen er aus war,
sehen Work ab dem Update in der heutigen Gestaltung; Inhalte, Einstellungen und Rechte bleiben unverändert. Die Spalte
bleibt bis 0.17 in der Datenbank, damit ein Rückweg auf 0.15 (`deploy.sh rollback <tag>`) den früheren Stand zeigt.

| Was | Wo |
|---|---|
| Prüfen | `scripts/pruefe_work_design.py` (Playwright): alle Bereiche, fünf Rollen, fünf Breiten |
| Bausteine | `scripts/check_work_bausteine_ratchet.py` (CI): Knöpfe, Flächen, Hinweise, Felder und Überlagerungen von Hand in den Vorlagen von Work dürfen nur weniger werden. Seit 0.16 zählt die Bremse jede Vorlage unter `templates/work`, auch Teilvorlagen und den Editor; vorher nur Seiten, die sich selbst als neu gestaltet auswiesen. Stand 29.12.2026: 36 Knöpfe, 3 Flächen, 5 Hinweise, 55 Felder, 3 Überlagerungen, vor allem im Editor und in der Fraktionssitzung. Bewusst stehen bleiben zwei Flächen (Ordnermenü „In Ordner verschieben“: kein Menü-Baustein, fest am Knopf positioniert; Papiervorschau des Briefkopfs: weiß auch im Dunkelmodus) und Felder ohne passenden `c-form`-Baustein (Felder in Tabellen- und Listenzeilen ohne sichtbare Beschriftung, Farbfelder mit „#“, Nur-Lesen-Felder zum Kopieren, die Code-Eingabe der Zwei-Faktor-Anmeldung, Auswahl und Suche in Dialogen und Leisten mit Alpine-Bindung) |
| Demo-Inhalte | `setup_demo_environment` ruft `setup_demo_work` auf (nächtlicher Neuaufbau der Demo) |

**Knöpfe ohne Recht** (Entscheidung 07.12.2026, #951) fehlen, statt gesperrt dazustehen. Die
Bausteine mit Ziel (`c-ui.button`, `c-ui.symbolknopf`, `c-ui.textlink`, `c-rahmen.menue-eintrag`,
`c-rahmen.reiter-link`, `c-rahmen.blatt-link`) fragen `apps/work/wege.py`, ob die View hinter `href`, `hx-get`,
`hx-post`, `formaction` oder `data-post` die Person abweist (`permission_required`, bei Gästen `guest_allowed`).
Seitenleiste, Leiste unten, „Mehr“ und Reiter zeigen nur Bereiche, deren Seite die Person öffnen darf
(`rahmen.navigation` über `wege.pfad_erlaubt`; „Start“ bleibt immer). Rechte, die erst die Aktion prüft (etwa die
Schnellanlage im Aufgabenbrett), blendet die Vorlage mit derselben Bedingung aus.
Gesperrt bleibt ein Knopf nur, wenn er etwas mitteilt (Frist abgelaufen, Gastplätze belegt, Rechte eines Mitglieds
ohne Bearbeitungsrecht); `immer` am Baustein zeigt ihn trotzdem. Die Views prüfen weiter selbst.

### Prüfskript

`scripts/pruefe_work_design.py` meldet sich je Rolle an (Vorsitz, Mitglied, Sachkundige, nicht vereidigt, Gast),
erkundet alle Work-Seiten über die Links, die diese Rolle sieht (nur Seitenaufrufe, keine Aktionen, Downloads oder
Schnittstellen; je Adressmuster höchstens zwei Seiten), und misst jede Seite in 390, 1280, 1440, 1920 und 2560 px.

**Wo es läuft:** lokal, in der CI, gegen die öffentliche Demo und gegen Staging – **nicht gegen Produktion**.
Produktion wird nach einem Deploy von Hand angesehen. Lokal folgt das Skript jedem Link außer denen der Sperrliste
(`AUSGESCHLOSSEN`: Aktionen, Teilstücke, Dateien, Schnittstellen), damit neue Seiten auffallen. Gegen entfernte
Instanzen ruft es zusätzlich nur Seiten der Erlaubnisliste `ERLAUBT_ENTFERNT` auf, auch mit `--nur`. Eine künftige
Adresse, deren Aufruf etwas ändert, wird dort also nie aufgerufen, selbst wenn sie auf der Sperrliste fehlt. Andere
sichtbare Links nennt der Bericht als „nicht geprüft“. Eine neue Seite kommt auf die Erlaubnisliste, wenn ihr Aufruf
nichts ändert. Der Test `apps/common/tests/test_pruefe_work_design.py` prüft, dass jeder Eintrag eine Seite von Work
mit GET ist und nicht auf der Sperrliste steht.

| Befund | Schwere |
|---|---|
| Anmeldung gescheitert oder Anmeldeseite nicht nutzbar (etwa Host nicht zugelassen); die Rolle wird übersprungen | Fehler |
| Serverfehler (Status ≥ 500, Fehlerseite) | Fehler |
| Toter Link (sichtbarer Link endet mit 403/404) | Fehler |
| Konsole: JavaScript-Ausnahme, Fehler in der Konsole (Alpine, CSP), eigene Ressource mit Status ≥ 400 | Fehler |
| Fremde Ressource lädt nicht (etwa Kartenkacheln bei gestörter Namensauflösung) | Hinweis |
| Überlauf: Seite breiter als das Fenster | Fehler |
| Leerfläche (Regel #841, für Work 1.280 bis 2.560 px): rechts mehr als ein Viertel frei; Text, Bedienelemente und Flächen mit Rahmen, Hintergrund oder Schatten zählen als Inhalt | Fehler, auf Seiten ohne den Rahmen von Work ein Hinweis |
| Ohne Rahmen: Seite trägt kein `data-rahmen` (eigene Vorlage ohne `base_work.html`) | Hinweis, im CI Fehler |
| Sichtbarer Link nicht auf der Erlaubnisliste (nur gegen entfernte Instanzen; nicht aufgerufen), je Adressmuster | Hinweis in der Zusammenfassung |

Verbindungsversuche der Zusammenarbeit im Editor (WebSocket) zählen nicht. Exit-Code 1 bei mindestens einem Fehler.

Zugänge kommen nur aus der Umgebung: `MANDARI_PRUEF_PASSWORT` (alle Demo-Konten), je Rolle überschreibbar mit
`MANDARI_PRUEF_<ROLLE>_EMAIL` und `MANDARI_PRUEF_<ROLLE>_PASSWORT`. Rollen ohne Zugang werden übersprungen.

```bash
pip install playwright && playwright install chromium

# Lokal (Demo mit DEMO_INSTANCE=true und DEMO_PASSWORD aufgebaut, runserver auf 8000):
MANDARI_PRUEF_PASSWORT=… python scripts/pruefe_work_design.py --basis http://localhost:8000

# Öffentliche Demo, Bericht als JSON und Bildschirmfotos:
MANDARI_PRUEF_PASSWORT=… python scripts/pruefe_work_design.py --basis https://demo.mandari.de \
    --bericht demo.json --bilder demo-bilder/

# Staging mit eigenen Konten je Rolle (nur Seiten der Erlaubnisliste):
MANDARI_PRUEF_VORSITZ_EMAIL=… MANDARI_PRUEF_VORSITZ_PASSWORT=… \
    python scripts/pruefe_work_design.py --basis https://<staging> --org <slug> --rollen vorsitz
```

Weitere Optionen: `--rollen`, `--breiten`, `--max-seiten` (Standard 80 je Rolle), `--neu-laden` (je Breite neu
laden statt Fenster verbreitern; genauer, dauert länger), `--sichtbar` (Browser sichtbar), `--nur-erlaubte` (lokal
wie gegen eine entfernte Instanz nur Seiten der Erlaubnisliste).

Im CI läuft derselbe Ablauf verkleinert als E2E-Test (`tests_e2e/test_work_design_pruefung.py`): alle Rollen bei 390
und 1.440 px, danach Vorsitz und Gast über alle erreichbaren Seiten bei 1.280 px.

### Demo-Inhalte in Work

`setup_demo_environment` legt die Musterfraktion an und ruft am Ende `setup_demo_work` auf. Damit zeigt die Demo
nach jedem nächtlichen Neuaufbau:

- **Konten** (alle `@demo.mandari.de`): `demo-vorsitz` (Fraktionsvorsitz, vereidigt), `demo-mitglied`
  (Fraktionsmitglied, vereidigt), `demo-sachkundig` (Sachkundige Bürgerin, vereidigt), `demo-unvereidigt`
  (Fraktionsmitglied, noch nicht vereidigt), `demo-gast` (Gast mit Ordnerfreigabe)
- **Standard-Tagesordnung:** Beschlüsse, Politische Arbeit, Termine, Presse und Social Media, Sonstiges und ein
  nicht-öffentlicher Punkt
- **Vergangene Fraktionssitzung:** Anwesenheit vor Ort und online, Beschluss, Notiz und Aufgabe im Protokoll; das
  Protokoll wartet auf die Genehmigung
- **Kommende Fraktionssitzung** mit Ort und Videolink: Genehmigungs-TOP, Standard-Tagesordnung, Unterpunkte mit
  verknüpftem Antrag und verknüpfter Vorlage, zwei nicht-öffentliche TOPs (nur für Vereidigte) und ein
  TOP-Vorschlag der Sachkundigen
- **Sitzungsreihe** wöchentlich montags 18 Uhr (Zu- und Absagen und automatische Einladung aus) mit Ferienpause
  und Feiertagen als Ausnahme; die Termine erzeugt dieselbe Funktion wie im Betrieb
- **Beratungsverlauf:** Die Vorlage zum Feuerwehrbedarfsplan steht im Hauptausschuss und im Rat; die Position aus
  dem Hauptausschuss („Mit Änderungsantrag“, endgültig) erscheint in der Vorbereitung der Ratssitzung. Dazu
  vergangene Positionen mit Ergebnis
- **Antrag mit Kommentaren** an Textstellen (offen mit Antwort, erledigt) und einem allgemeinen Kommentar, dazu zwei
  **Änderungsanträge** (zum eigenen Antrag und zu einer Vorlage des RIS)
- **Ankündigung** „Was ist neu in Work“ als Meldung auf Start (einmal je Browser) und in der Glocke (#857) für alle Mitglieder außer
  dem Gast

## 4. Suche über die eigenen Inhalte

Die Suche in Work (`/work/<org>/suche/`, Strg K und „/“) findet die Inhalte der Organisation zusammen mit den Ratsdaten: Dokumente (Text im Editor), Dateien
an Dokumenten mit dem Text der Texterkennung, Aufgaben samt Checkliste und Kommentaren, interne Sitzungen mit
Tagesordnung, Protokolleinträgen und Beschlüssen, Notizen, private Notizen, Redebeiträge und Positionen der
Sitzungsvorbereitung, Kommentare zu Dokumenten und Vorlagen, Termine und Terminumfragen (Issue #1698).
Entscheidung, Sicherheit und Messung: [ADR Suche über eigene Inhalte](adr/20261203-work-suche-verschluesselt.md).

### Was die Suche kann

- **Wörter:** deutsche Grundformen („Radwege“ findet „Radweg“), Umlaute und ß gleichwertig („Buerger“ findet
  „Bürger“), Wortanfänge und Teile zusammengesetzter Wörter („Radweg“ findet „Schulradwegekonzept“), ein Tippfehler,
  genaue Wortfolgen in Anführungszeichen. Der Titel zählt mehr als der Text; wer alle Suchwörter enthält, steht vorn.
- **Bedeutung:** kommunale Synonyme (`insight_search.synonyms`) und, wenn eine Einbettung eingerichtet ist
  (Standard: der lokale Dienst der Vektorsuche, `VEKTOR_LOKAL_URL`; nur Modelle im eigenen Betrieb), thematisch
  ähnliche Inhalte. Die Suchanfrage wird dafür nie zwischengespeichert. Beide Ranglisten werden
  verschmolzen (Reciprocal Rank Fusion). Treffer nur über die Bedeutung tragen „ähnliches Thema“.
- **Gruppen:** Reiter je Bereich mit Zahl; auf „Alles“ je Bereich die ersten fünf Treffer, darunter die ersten
  Treffer der Ratsdaten (dieselbe Suche wie die Recherche) mit dem Weg zur Recherche.

### Rechte

Jeder Treffer wird bei jeder Anfrage mit den Abfragen der Ansicht geprüft, zu der er führt (`apps/work/suche/arten.py`),
nie beim Indexieren. Was jemand nicht öffnen darf, erscheint nicht; Gelöschtes und Entzogenes (Freigabe, Rolle,
Vereidigung, Sitzungsart) verschwindet sofort, auch bevor der Index nachgezogen ist. Nichtöffentliches erscheint mit
Sichtschutz. Dokumente im Ordner „Nichtöffentliche Vorgänge“ zeigen keinen Ausschnitt, weil jedes Lesen ihres Inhalts
protokolliert wird. Gäste haben keine Suche.

### Speicherung

Der Index liegt je Organisation in `work_sucheintrag` (je Objekt Suchteil und Text, beide mit dem Mandantenschlüssel
verschlüsselt) und als Schnappschuss in `work_suchschnappschuss`. Lesbar sind nur Art, Kennung und Zeitpunkt einer
Änderung. Entschlüsselt wird er nur im Arbeitsspeicher der Anwendung, die gerade sucht; nichts davon geht in Valkey, in
den Dateicache oder auf die Platte. Schlüsselwechsel (`rotate_encryption`) und Sicherung erfassen ihn wie jedes
verschlüsselte Feld (`apps/common/crypto_registry.py`).

### Aktualisierung

Jede Änderung an einem durchsuchbaren Inhalt meldet Work als Ereignis `work.content.changed` (Signale in
`apps/work/suche/ereignisse.py`); das Abonnement `work.suche` schreibt die Einträge aus dem aktuellen Bestand neu,
Löschungen hinterlassen einen Grabstein. Den Text hochgeladener Dateien erkennt der Auftrag `suchindex_dateien` in
der Warteschlange `ocr` (`worker-heavy`). Ein Prozess lädt den Bestand einer Organisation beim ersten Suchen
(Schnappschuss plus Änderungen danach) und danach bei jeder Suche nur, was sich geändert hat.

### Einschalten und Betrieb

| Einstellung | Bedeutung |
|---|---|
| `WORK_SUCHE` | `aus` (Standard): keine Ereignisse, kein Index, Strg K öffnet die Recherche. `aktiv`: Ereignisse, Abonnement, Seite |
| `WORK_SUCHE_EINBETTUNG` | Standard: der lokale Dienst der Vektorsuche (`VEKTOR_LOKAL_URL`); ohne ihn oder mit `aus` ohne Vektoren. Sonst Pfad einer Funktion, die eine Einbettung nach `apps.work.suche.bedeutung.Einbettung` liefert |
| `WORK_SUCHE_SCHWELLE` | Mindest-Kosinus eines Treffers nach Bedeutung (Standard 0,5) |
| `WORK_SUCHE_SPEICHER_MB` | Speicher je Anwendungsprozess für entschlüsselte Bestände (Standard 512) |
| `WORK_SUCHE_LEERLAUF_MINUTEN` | ungenutzte Bestände verwirft der Prozess nach dieser Zeit (Standard 30) |
| `WORK_SUCHE_OCR_SEITEN` | höchstens so viele Seiten einer Datei erkennen (Standard 50) |

Nach dem Einschalten entsteht der Index einer Organisation bei ihrer ersten Suche (Auftrag `suchindex_aufbauen`,
Hinweis auf der Seite, bis er fertig ist) oder vorab mit dem Verwaltungsbefehl:

```bash
python manage.py work_suchindex aufbauen                    # alle aktiven Organisationen
python manage.py work_suchindex aufbauen --organisation <slug> --dateitext sofort
python manage.py work_suchindex stand                       # Einträge, Grabsteine, letzter Aufbau je Organisation
python manage.py work_suchindex aufraeumen                  # Grabsteine älter als zwei Tage
python manage.py work_suchindex leeren --organisation <slug>
```

Ein Wechsel des Einbettungsmodells macht die gespeicherten Vektoren unbrauchbar; danach `work_suchindex aufbauen`.
**Rückweg:** `WORK_SUCHE=aus` und Neustart (die Daten bleiben, die Recherche ist wieder die Suche); den Index entfernt
`work_suchindex leeren`.

## 5. Benachrichtigungen

Eine Benachrichtigung entsteht an einer Stelle (`NotificationHub.send`, `mandari/apps/work/notifications/services.py`)
und erscheint in mandari in der Glocke. Ob und wann dazu eine E-Mail geht, entscheidet
`mandari/apps/work/notifications/zustellung.py` (Issue #1987).

### Was die Person einstellt

Profil → Benachrichtigungen, je Organisation (Push auf dem Gerät gilt für alle):

- **E-Mail:** eine Auswahl – sofort, täglich, wöchentlich oder keine –, dazu die Ruhezeit für E-Mail und Push.
- **Worüber:** sieben Bereiche (`BEREICHE` in `notifications/models.py`) mal drei Wege: in mandari, E-Mail, Push. Das
  Kästchen eines Bereichs setzt alle seine Arten, aufgeklappt lassen sie sich einzeln wählen.
- „In mandari“ ist die Grundlage: Ohne sie entsteht die Benachrichtigung nicht, E-Mail und Push der Art sind dann gesperrt.
  Gesperrtes behält beim Speichern seinen Stand (`_notification_preferences_from_matrix`). Ausnahme sind Arten, deren
  E-Mail einen eigenen Weg geht (`EIGENER_MAILWEG`): Sie lässt sich auch ohne „In mandari“ ab- und zuwählen.
- **Push in der Organisation ausgeschaltet** (`push_enabled=False`): Dann steht über den Bereichen ein Kästchen zum
  Einschalten. Einzelne Arten lassen sich erst danach wählen.
- Registrierungsanfragen erscheinen immer; der Satz dazu steht nur bei Personen, die sie freischalten dürfen.

### Wann eine E-Mail geht

| Einstellung der Person | E-Mail |
|---|---|
| Sofort | die erste gleich; was in den nächsten zehn Minuten dazukommt, sammelt die nächste Mail |
| Täglich, wöchentlich | eine Zusammenfassung um 07:30 Uhr, wöchentlich am Montag |
| Ruhezeit | nichts in dieser Zeit, danach alles in einer Mail |
| Nie, E-Mail aus oder Art abgewählt | keine |

- **Gelesen heißt erledigt:** Was die Person in mandari vor dem Versand gelesen hat, steht in keiner Mail mehr.
- **Prüfung vor jedem Versuch:** Der Postausgang fragt, ob die Person noch aktiv ist, den Bezug sehen darf und die Mail
  noch will (nicht gelesen, nicht abbestellt). Trifft das auf einen Eintrag einer Sammelmail nicht mehr zu, wird sie
  verworfen und der Rest neu geplant. Hat inzwischen die Ruhezeit begonnen, kommt die Mail danach.
- **Geänderte Einstellungen** gelten auch für schon Vorgemerktes. Was gerade fällig ist, verschiebt das Speichern nicht.
- Förmliche Einladungen und Protokolle (`work.fraktion.*`) sind keine Benachrichtigungen. Sie gehen unabhängig davon.

Den Stand trägt die Benachrichtigung selbst: `email_ab` (ab wann die Mail gehen darf) und `email_buendel` (zu welcher
Mail sie gehört). Der Zeitplan `benachrichtigungen_buendeln` fasst jede Minute Fälliges je Person zusammen.

### Push-Mitteilungen auf Geräten

Work zeigt Benachrichtigungen auch bei geschlossenem mandari an: im Browser am Rechner und am Handy oder in der App auf
dem Home-Bildschirm. Die Person schaltet jedes Gerät selbst ein (Profil → Benachrichtigungen, „Push auf diesem Gerät“).
Es gilt für alle ihre Organisationen; was kommt, regeln deren Einstellungen je Art.

- **Vorgabe:** Push kommt bei dem, was die Person selbst betrifft oder eilt (`PUSH_VORGABE` in `notifications/models.py`):
  Zuweisungen, Erwähnungen, Fristen, Absagen, Einladungen. Alles andere wählt sie dazu.
- **Sperrbildschirm:** Eine Mitteilung nennt Art und Organisation. Titel und Text zeigt sie erst, wenn die Person das für
  dieses Gerät einschaltet.
- **Ruhezeit:** Das Gerät bleibt still. Danach kommt eine Mitteilung über alles noch Ungelesene.
- **Kein Doppel:** Ist Work gerade vorn, zeigt die Seite die Benachrichtigung selbst. Öffnet die Person eine Mitteilung
  oder den Link einer Mail, gilt die Benachrichtigung als gelesen.
- **Ende:** Ein Gerät hängt an der Anmeldung. Nach dem Abmelden oder einer beendeten Sitzung verschickt mandari nichts mehr
  dorthin; was der Pushdienst schon hat, kann er noch zustellen (höchstens zwölf Stunden). Ein neues Passwort beendet alle
  anderen Anmeldungen und damit deren Geräte. Wo die Person es in mandari ändert, bleibt sie angemeldet, und das Gerät läuft
  weiter. Unter „Weitere Geräte“ lassen sich andere entfernen.
- **Wieder angemeldet:** Wer Mitteilungen in diesem Browser eingeschaltet hatte, bekommt sie nach der nächsten Anmeldung
  ohne neuen Klick. Teilen sich mehrere einen Browser, gilt das für die Person, die gerade angemeldet ist; mit dem Wechsel
  bekommt der Browser eine neue Adresse, unter der Mitteilungen für die vorige Person nicht mehr ankommen.
- **iPhone und iPad** zeigen Mitteilungen nur aus der App auf dem Home-Bildschirm (ab iOS 16.4). Die Seite erklärt den Weg.

Zugestellt wird nach den Standards Web Push (RFC 8030, 8291, 8292) über den Pushdienst des Browsers. Der Server
verschlüsselt den Inhalt für genau dieses Gerät, der Pushdienst sieht ihn nicht ([Datenschutz](DATENSCHUTZ.md#38-push-mitteilungen-auf-geräten-work)).
Umsetzung: `notifications/webpush.py` (Protokoll), `notifications/push.py` (was wann wohin), `templates/pwa/sw.js` (Anzeige),
Befehle `work.push_device.*`.

### Abbestellen ohne Anmeldung

Jede dieser Mails trägt einen signierten Link, im Text und in den Kopfzeilen `List-Unsubscribe` und
`List-Unsubscribe-Post` (RFC 8058). Mailprogramme zeigen dazu einen Knopf „Abbestellen“. Der Aufruf des Links ändert
nichts, er zeigt die Auswahl: täglich, wöchentlich oder keine E-Mails. Er gilt für eine Mitgliedschaft und läuft nicht
ab; mehr als deren E-Mail-Einstellung lässt sich damit weder sehen noch ändern.

### Betrieb der Zustellung

| Einstellung | Bedeutung |
|---|---|
| `WORK_BENACHRICHTIGUNG_BUENDELN_MINUTEN` | Minuten, in denen weitere Mails gesammelt werden (Standard 10); `0` = jede einzeln |
| `WEB_PUSH` | Push-Mitteilungen anbieten (Standard `false`, vorher [DATENSCHUTZ.md](DATENSCHUTZ.md), Abschnitt 3.8 lesen); `false` blendet sie aus und verschickt nichts mehr |
| `WEB_PUSH_DIENSTE` | weitere zulässige Pushdienste (Hosts, kommagetrennt) neben denen von Google, Mozilla, Apple und Microsoft |

Gesammelt wird mit `TASKS_BACKEND=journal`; Mails und Push-Mitteilungen verschickt dann der Worker. Steht er, wartet alles,
bis er wieder läuft: Einen Ersatz gibt es in dieser Betriebsart nicht.

Mit `TASKS_BACKEND=immediate` (Betrieb ohne Worker) geht jede Mail sofort und einzeln. Zusammenfassungen und Mails nach der
Ruhezeit verschickt `python manage.py benachrichtigungen_versenden` per Crontab (etwa alle 15 Minuten). Push-Mitteilungen
gehen gleich aus der Anfrage; nach einer Ruhezeit kommt keine Sammelmitteilung.

Lässt sich eine Mail nicht versenden, wiederholt sie die Warteschlange. Gibt die auf (oder gibt es keine), nimmt der nächste
Lauf die Benachrichtigungen in eine neue Mail auf, höchstens bis einen Tag nach dem geplanten Zeitpunkt. Liegt die Mail schon
im Postausgang (`MAIL_QUEUE`), ist er allein zuständig: Er versucht es achtmal in rund zehn Stunden und gibt sie dann auf,
bei einer endgültigen Ablehnung des Empfängers sofort. Eine neue Mail folgt darauf nicht, auch nicht für eine
Zusammenfassung; in mandari stehen die Benachrichtigungen weiter. Aufgegebene Aufträge zählt `mandari_tasks_dead{queue="mail"}`.

## 6. Vorlagen aus dem Ratsinformationssystem in der Fraktionssitzung

Work bringt Vorlagen selbst in die Fraktionssitzung und ihr Ergebnis zurück in die Vorbereitung der Ratssitzung
(#1826). „Vorlagen importieren …“ (#1819) bleibt für alles, was jemand gezielt sucht.

### Vorschlagen

1. **Auslöser:** Im RIS erscheint oder ändert sich eine Sitzung, eine Tagesordnung oder eine Beratung (Abonnement
   `work.vorschlaege` auf `ris.meeting.scheduled`, `ris.meeting.changed`, `ris.agendaitem.changed` und
   `ris.consultation.changed`). Auch eine neu angelegte Fraktionssitzung löst den Abgleich aus, dazu einmal je Stunde
   der Erzeugungslauf der Sitzungsreihen.
2. **Vorschlag:** Beratungen der nächsten 28 Tage in den eigenen Gremien werden offene Vorschläge der nächsten
   geplanten Fraktionssitzung davor. Es zählen die Gremien, die den Mitgliedern zugeordnet sind oder in denen sie laut
   RIS sitzen; ist keines bekannt, alle. Bereitet eine Sitzungsart nur ein Gremium vor, bekommt sie nur dessen
   Vorlagen. Nichtöffentliche Tagesordnungspunkte werden nichtöffentliche Vorschläge.
3. **Freigabe:** Wer Tagesordnungspunkte genehmigt (`agenda.approve`), bekommt je Sitzung einen Hinweis und nimmt auf
   der Seite der Sitzung einzeln oder gesammelt auf oder lehnt ab. Erst dann entsteht der TOP. Der Import nimmt einen
   offenen Vorschlag auf, statt die Vorlage doppelt anzulegen.

Jede Vorlage kommt höchstens einmal, auch wenn sie abgelehnt wurde; ein zweites Mal nur, wenn die Fraktion neu beraten
muss (siehe „Position ins nächste Gremium mitnehmen“). Fällt die Sitzung aus, zieht der offene Vorschlag
in die nächste um, solange die Beratung noch ansteht. Gibt es noch keine passende Fraktionssitzung, wartet die Vorlage.
Steht sie erst später auf einer Tagesordnung, bekommt der vorhandene TOP den Ratspunkt nachgetragen.

Abschalten: Einstellungen › Fraktionssitzungen, „Vorlagen automatisch vorschlagen“ (Standard an). Über die
Schnittstelle entscheiden `work.factionmeeting.accept_proposals` und `work.factionmeeting.reject_proposals`. Code:
`apps/work/faction/ris_vorschlaege.py`.

### Beschluss zurück in die Vorbereitung

Der Reiter „Beratungsverlauf“ der Sitzungsvorbereitung zeigt zwischen den Gremien auch die Fraktionssitzungen zur
Vorlage: Datum, TOP, Beschluss, Beschlusstext und Notizen, mit dem Weg zum TOP. Zu sehen ist nur, was die Person in der
Fraktionssitzung selbst sehen darf; nichtöffentliche TOPs fehlen für alle, die nicht vereidigt sind. „Position
übernehmen“ setzt den Beschluss als Position des Tagesordnungspunkts:

| Beschluss der Fraktion | Position |
|---|---|
| Angenommen | Zustimmung |
| Abgelehnt | Ablehnung |
| Vertagt | Vertagung |
| Geändert angenommen | Mit Änderungsantrag |

Von selbst ändert Work die Position nicht. Code: `apps/work/faction/rueckfluss.py`, `apps/work/meetings/verlauf.py`.

### Weg der Vorlage

Recherche (Seite des Vorgangs), Sitzungsvorbereitung (Reiter „Beratungsverlauf“), Fraktionssitzung (Kopf des TOPs) und
Schnittstelle lesen den Weg einer Vorlage aus einer Quelle, `apps/work/ris/weg.py` (#1855). Der Stand-Satz ist überall
derselbe wie im Bürgerportal (`insight_core.services.paper_status`, Ergänzung aus `vorgang_weg`). Die Stationen, in
zeitlicher Reihenfolge:

| Station | Quelle | Was sie zeigt |
|---|---|---|
| Eingebracht | RIS, eigenes Dokument | Datum, Art, antragstellende Fraktionen; das eigene Dokument mit seinem Stand, wenn die Vorlage daraus entstand |
| Beratung | Beratungsfolge, sonst die Sitzung des TOPs | Gremium, TOP, Rolle, Ergebnis; Position mit Begründung, Rede und Abweichung |
| Fraktionssitzung | Work | TOP, Beschluss, Notizen, soweit die Person sie sehen darf |
| Neue Fassung | Folgevorlage oder Datei („Ergänzung“, „Austauschseite“) | dass sich eine frühere Position auf die alte Fassung bezieht |
| Verbundene Vorlage, Bericht der Verwaltung | RIS | Titel und Verweis, Wortlaut des Berichts |
| Als Nächstes | – | dass kein Termin bekannt ist, solange die Sache offen ist |

Hat das Gremium nicht in der Sache entschieden, steht das als Wort am Datum: vertagt, verwiesen, abgesetzt oder
zurückgezogen (`paper_status.verfahren`). Beraten mehrere Gremien am selben Tag in derselben Rolle, nennt der Stand-Satz
auch die übrigen. Ein Punkt am Reiter meldet einen wartenden Vorschlag, ein abweichendes Ergebnis oder eine Beratung,
die seit dem letzten Öffnen dazugekommen ist; der geöffnete Reiter frischt sich auf, wenn das RIS etwas Neues meldet.

Schnittstelle: `GET /api/mandari/v1/work/<organisation>/vorlagen/<vorlage>/beratungsverlauf/` mit `work:lesen` und dem
Recht „Sitzungen vorbereiten“. Nichtöffentliche Beratungen stehen dort ohne Ergebnis und Position, nichtöffentliche TOPs
der Fraktion fehlen.

### Durchlauf einer Vorlage

Zwischen Vorschlag und Ergebnis führen vier Abläufe die Vorlage weiter (#1839). Jeder lässt sich unter Einstellungen ›
Fraktionssitzungen, „Vorlagen aus dem Ratsinformationssystem“, einzeln abschalten (Standard: alle an). Kein Ablauf
überschreibt, was jemand eingetragen hat, und nichts verlässt die Organisation.

| Ablauf (Einstellung) | Auslöser | Was Work tut | Wer entscheidet |
|---|---|---|---|
| Zuständigkeit (`auto_position_tasks`) | Ein vorgeschlagener TOP wird aufgenommen | Aufgabe „Position vorschlagen“ für ein Mitglied aus dem beratenden Gremium, fällig am Tag vor der Fraktionssitzung | Das Mitglied trägt die Position ein, die Aufgabe ist damit erledigt |
| Rede (`auto_speech_tasks`) | In der Vorbereitung steht unter „Rede“, wer redet | Aufgabe „Rede vorbereiten“, fällig am Tag vor der Sitzung; sie geht mit, wenn jemand anderes redet | Die Person erledigt sie selbst |
| Position (`carry_positions`) | Die Vorlage kommt ins nächste Gremium | Die Vorbereitung schlägt Position, Begründung und Redenotizen der letzten Beratung vor, mit Gremium und Datum | „Übernehmen“ oder „Verwerfen“ |
| Ergebnis (`ris_outcomes`) | Das RIS veröffentlicht das Ergebnis | Das Ergebnis steht an der Position; weicht es ab, gibt es einen Hinweis und je Sitzung eine Nachricht an die Zuständigen | „Hinweis ausblenden“ oder „Kommentieren“ |

**Wer zuständig ist:** die Mitglieder, die dem Gremium zugeordnet sind oder laut RIS darin sitzen. Eine Person steht vorn,
nämlich die mit den wenigsten offenen Aufgaben dieser Art, die übrigen sind weitere Zuständige. Sitzt niemand im Gremium,
übernehmen Vorstand und Vorsitz. Zu nichtöffentlichen TOPs sind nur Vereidigte zuständig, Nachrichten dazu nennen keinen
Titel.

**Neu beraten** muss die Fraktion, wenn die Vorlage seit der letzten Beratung eine neue Fassung oder einen
Änderungsantrag bekommen hat oder das Gremium anders entschieden hat als die Fraktion. Dann schlägt die Vorbereitung keine
Position vor, und die Vorlage kommt mit dem Grund noch einmal als Vorschlag in die Fraktionssitzung. Eine Position wandert
bis zu einem Jahr nach der Beratung mit.

**Ergebnisse** kommen bis zu einem Jahr nach der Sitzung nach, weil Niederschriften oft spät erscheinen. Berichtigt das
RIS ein Ergebnis, zieht es mit; trägt ein Mitglied es ein, gilt dessen Eintrag. Hinweise auf abweichende Ergebnisse gibt
es nur für Sitzungen der letzten 60 Tage. Wie einzelne Fraktionen abgestimmt haben, liefert kein RIS.

Von Hand Geändertes bleibt: Eine weitergegebene oder gelöschte Aufgabe legt Work nicht wieder an. Den Takt geben die
Ereignisse der Datendrehscheibe (Abonnement `work.durchlauf`) und stündlich der Erzeugungslauf der Sitzungsreihen. Über
die Schnittstelle: `work.agenda_item_position.adopt_previous`, `.dismiss_previous` und `.acknowledge_outcome`; wer redet,
setzt `work.agenda_item_position.save` mit `speaker`. Code: `apps/work/durchlauf/`.
