# Datenschutz: AVV-Muster, TOM und Löschkonzept

Bezug: Art. 28 und Art. 32 DSGVO, Issue #43. Die öffentliche Fassung steht unter
<https://docs.mandari.de/datenschutz/>.

Diese Seite fasst drei zusammengehörige Unterlagen zusammen: das Muster für den
Auftragsverarbeitungsvertrag (Abschnitt 1), die technischen und organisatorischen Maßnahmen
als dessen Anlage 1 (Abschnitt 2) und das Löschkonzept als Anlage 2 (Abschnitt 3). Was
protokolliert wird und wie lange, steht im [Protokollierungskonzept](PROTOKOLLIERUNG.md).

> **Hinweis:** Die Unterlagen sind eine Arbeitsgrundlage für den Vertrag zwischen einer
> Kommune (Verantwortliche) und dem Betreiber der mandari-Plattform (Auftragsverarbeiter).
> Sie ersetzen keine Rechtsberatung und sind vor Verwendung durch die Vergabe- bzw.
> Rechtsstelle der Kommune zu prüfen und anzupassen. Verbindlich sind stets die örtlichen
> Satzungen und Aufbewahrungsvorschriften der jeweiligen Kommune; die genannten Fristen sind
> konfigurierbare Voreinstellungen.

## 1. Muster: Auftragsverarbeitungsvertrag (AVV) für mandari Session

### 1.1 Gegenstand und Dauer der Verarbeitung

Der Auftragsverarbeiter betreibt für die Verantwortliche das Ratsinformationssystem
**mandari Session** (Sitzungsdienst, Gremienverwaltung, Beschlussdokumentation,
Sitzungsgeld-Abrechnung, optionale Veröffentlichung im Bürgerportal). Die Dauer entspricht der
Laufzeit des Hauptvertrags.

### 1.2 Art und Zweck der Verarbeitung

Hosting, Speicherung, Bereitstellung und Pflege der von der Verantwortlichen eingegebenen
Daten; Versand von E-Mails im Auftrag (Einladungen, Benachrichtigungen); Erstellung von
Exporten (PDF, CSV, SEPA-Dateien) auf Veranlassung der Verantwortlichen.

### 1.3 Kategorien betroffener Personen

- Mandatsträgerinnen und Mandatsträger, sachkundige Bürger/innen
- Beschäftigte der Verwaltung (Sitzungsdienst)
- Verfasser/innen von Vorlagen und Anträgen

### 1.4 Kategorien personenbezogener Daten

- Stammdaten (Name, Titel, Funktion, Gremienzugehörigkeit, Wahlperiode)
- Kontaktdaten (E-Mail, Telefon, Adresse; verschlüsselt gespeichert)
- Bankdaten für Entschädigungen (Kontoinhaber, IBAN, BIC; verschlüsselt, zugriffsbeschränkt)
- Anwesenheits- und Abstimmungsdaten, Protokolle (ggf. nicht-öffentlich)
- Nutzungs- und Protokolldaten (Audit-Log, IP-Adressen)

### 1.5 Pflichten des Auftragsverarbeiters

1. Verarbeitung ausschließlich auf dokumentierte Weisung der Verantwortlichen (Konfiguration
   in der Anwendung gilt als Weisung).
2. Vertraulichkeitsverpflichtung aller mit der Verarbeitung befassten Personen.
3. Umsetzung der technischen und organisatorischen Maßnahmen gemäß **Anlage 1**
   (Abschnitt 2).
4. Unterstützung der Verantwortlichen bei Betroffenenrechten (die Anwendung stellt hierfür die
   Betroffenenauskunft und den Anonymisierungs- und Löschlauf bereit, Abschnitt 3).
5. Meldung von Verletzungen des Schutzes personenbezogener Daten ohne unangemessene
   Verzögerung.
6. Löschung oder Rückgabe aller Daten nach Vertragsende (Export über dokumentierte
   Schnittstellen; anschließend Löschung des Mandanten einschließlich Crypto-Shredding des
   Mandantenschlüssels).
7. Bereitstellung aller für den Nachweis der Pflichten erforderlichen Informationen;
   Ermöglichung und Duldung von Überprüfungen.

### 1.6 Unterauftragsverhältnisse

Eingesetzte Unterauftragnehmer (z. B. Rechenzentrum/Hosting) sind in einer Anlage aufzuführen;
Änderungen werden der Verantwortlichen vorab mitgeteilt (Widerspruchsrecht). Eine
Verarbeitung außerhalb der EU bzw. des EWR findet nicht statt.

### 1.7 Weisungsrecht der Verantwortlichen

Weisungen erfolgen in Textform oder unmittelbar durch Konfiguration in der Anwendung (Rollen,
Aufbewahrungsfristen, Veröffentlichungs-Schalter).

### 1.8 Ort der Verarbeitung

Rechenzentrum in der EU (Details in der Unterauftragnehmer-Anlage). Im Betrieb durch mandari:
Hosting bei der Hetzner Online GmbH, Rechenzentrum in Deutschland; verschlüsselte Sicherungen
in Falkenstein (Deutschland) und Helsinki (Finnland, EU). Für eine eigene Instanz der
Verantwortlichen sichern wir auf Wunsch ausschließlich in Deutschland. KI-Funktionen: Anbieter
und Verarbeitungsort siehe Unterauftragnehmer-Anlage.

**Anlagen:** Anlage 1 technische und organisatorische Maßnahmen (Abschnitt 2), Anlage 2
Löschkonzept und Aufbewahrungsfristen (Abschnitt 3), Anlage 3 Unterauftragnehmer (je
Installation zu pflegen).

## 2. Technische und organisatorische Maßnahmen (TOM)

Maßnahmen der Plattform mandari (Session, Work, Insight) als Anlage 1 zum
Auftragsverarbeitungsvertrag.

### 2.1 Vertraulichkeit

**Zutritts- und Zugangskontrolle**

- Hosting in einem europäischen Rechenzentrum (Standorte im Betrieb durch mandari: 1.8);
  Zugriff auf Server nur per SSH mit Schlüssel-Authentifizierung.
- Anmeldung an der Anwendung mit E-Mail und Passwort sowie einem zweiten Faktor
  (Authenticator-App oder Sicherheitsschlüssel/Passkey nach WebAuthn). Der zweite Faktor ist
  Pflicht für Konten mit Verwaltungs-, Benutzer-, Einstellungs- oder Kontrollrechten und lässt
  sich je Organisation bzw. Mandant für alle Mitglieder einschalten
  ([Anmeldesicherheit](ACCOUNT_SECURITY.md)). Ratenbegrenzung gegen Brute-Force (5 Versuche je
  Adresse bzw. IPv6-/64-Netz und 10 je Konto in 15 Minuten), Sitzungsverwaltung je Konto.

**Zugriffskontrolle (Berechtigungskonzept)**

- Mandantenfähigkeit mit strikter Datenisolation je Kommune bzw. Organisation (alle Abfragen
  mandantengebunden).
- Feingranulares Rollen- und Rechtesystem (Session: u. a. `manage_users`, `manage_settings`,
  `manage_allowances`, `view_non_public_meetings`; Work: rund 80 Berechtigungen in 15
  Bereichen).
- Bankdaten sind zusätzlich auf die Berechtigung `manage_allowances` beschränkt;
  nicht-öffentliche Inhalte auf eigens berechtigte Rollen.

**Verschlüsselung**

- Transport: ausschließlich TLS (HTTPS, HSTS).
- Speicherung sensibler Felder: AES-256-GCM mit **mandantenspezifischen Schlüsseln**, die
  ihrerseits mit einem Hauptschlüssel verschlüsselt sind (Schlüsselhierarchie;
  Crypto-Shredding beim Löschen eines Mandanten; [Kryptokonzept](KRYPTOKONZEPT.md)).
- Verschlüsselt gespeichert werden u. a. Kontaktdaten, Bankdaten, nicht-öffentliche
  Protokollteile und interne Notizen.

### 2.2 Integrität

- Revisionssicheres Audit-Log je Mandant: alle relevanten Änderungen (Erstellen, Ändern,
  Löschen, Freigaben, Exporte, Einladungsversand) mit Nutzer, Zeitstempel, IP; Einträge sind
  unveränderbar und nicht einzeln löschbar.
- Verschlüsselte Feldinhalte erscheinen im Audit-Log niemals im Klartext.
- Zusätzlich protokolliert: Lesezugriffe auf nichtöffentliche Inhalte (nur Objekt-Referenz, je
  Mandant abschaltbar), Anmeldungen, Abmeldungen und Fehlversuche (ohne Passwort),
  Stimmabgaben, Mitzeichnungen, Entschädigungen sowie Rollen- und Rechteänderungen.
- Manipulationsschutz durch eine Hash-Kette je Mandant (SHA-256) mit Prüfwerkzeug; Export für
  Prüfinstanzen mit Prüfsumme; Archivpaket vor der fristgerechten Löschung. Einsicht und
  Export nur mit eigenen Kontrollrechten (Revision, Datenschutz) und zweitem Faktor; jeder
  Zugriff auf das Protokoll wird selbst protokolliert ([Protokollierungskonzept](PROTOKOLLIERUNG.md)).
- Vier-Augen-Prinzip bei der Sitzungsgeld-Genehmigung (Standard), je Mandant zusätzlich für
  Vorlagenfreigabe, Niederschrift und Übergabe von Beschlussauszügen; Vertretungen nur im
  Zeitraum, ohne Rechteausweitung und mit Vermerk „in Vertretung für …“ im Audit-Log.

### 2.3 Verfügbarkeit und Belastbarkeit

- Tägliche automatisierte Sicherung aller Datenbanken, Dateien und der Konfiguration, vor der
  Übertragung verschlüsselt (AES-256), in zwei räumlich getrennte Rechenzentren (Standorte im
  Betrieb durch mandari: 1.8); Aufbewahrung höchstens 30 Tage, danach automatische Löschung.
  Wöchentliche Integritätsprüfung, monatlicher automatisierter Wiederherstellungstest,
  Alarmierung bei Fehlern ([Backup-Konzept](BACKUP.md)).
- Infrastruktur als Container (reproduzierbare Deployments) mit Prüfung nach jedem Deploy und
  automatischem Rückfall auf den vorherigen Stand.
- Betriebsmonitor und Gesundheitsprüfungen für Anwendung, Worker und Abrufdienst
  ([Betriebsmonitor](MONITORING.md)).

### 2.4 Löschung und Datenminimierung

- Konfigurierbare Aufbewahrungsfristen je Datenart und Mandant; nachweisbar auditierter
  Anonymisierungs- und Löschlauf (Oberfläche und `manage.py session_privacy_purge`), Einzelheiten
  in Abschnitt 3.
- Betroffenenauskunft als strukturierter Export (Art. 15 DSGVO).
- Work, Mitglied entfernen: Persönliche Daten (private Notizen, Benachrichtigungen,
  Einstellungen, Abwesenheiten) werden gelöscht, Inhalte der Organisation bleiben ohne
  Personenbezug („Ehemaliges Mitglied“). In Anwesenheitslisten, Protokolleinträgen
  (Redner:innen, Zuständige) und Teilnahmebestätigungen der Fraktionssitzungen bleibt der Name
  erhalten. Zweck: Nachweis der Beschlussfassung und der Teilnahme; die Organisation vermerkt
  dies in ihrem Verzeichnis von Verarbeitungstätigkeiten.
- Work, Support-Tickets mit `WORK_SUPPORT_HELPDESK=aktiv` (Issue #1952): Das Ticketsystem des
  Betreibers holt offene Tickets mit Betreff, Beschreibung, Verlauf, Anlagen, Name und
  E-Mail-Adresse der Person über die Provisioning-API v2 ab. Dort liegen sie nicht mehr mit dem
  Schlüssel der Organisation verschlüsselt, sondern wie jede Mail an den Support; die Antwort geht
  per E-Mail an die Person. Jede Übergabe steht im Sicherheitsprotokoll. Betreiber nennen das
  Ticketsystem in den Datenschutzhinweisen zu Work. Ohne den Schalter bleiben Tickets in Work.
- Öffentliche Schnittstellen (OParl-API, öffentliche Fraktions-API, iCal-Feeds) liefern
  ausschließlich als öffentlich gekennzeichnete Inhalte; opake Zufalls-Tokens statt
  personenbezogener URLs.
- OParl-Ausgabe eines Session-Mandanten: erst nach Freischaltung durch die Verwaltung
  erreichbar (neue Mandanten starten gesperrt); E-Mail-Adressen von Personen nur mit
  Kennzeichen, Datum und Nachweis der Einwilligung ([Session-OParl-API](SESSION_OPARL_API.md),
  mit Baustein für das Verzeichnis der Verarbeitungstätigkeiten).

### 2.5 Organisatorische Maßnahmen

- Prinzip der geringsten Rechte bei Rollenzuweisung (Standardrollen mit abgestuften Rechten).
- Einladungsbasierte Konten; Selbstregistrierung nur, wenn eine Organisation sie aktiviert,
  mit bestätigter E-Mail-Adresse, Domain-Allowlist und optionaler Freischaltung durch
  Berechtigte (keine Selbstregistrierung in Session-Mandanten).
- Quelloffener Code (AGPL-3.0-or-later): überprüfbare Sicherheitsmaßnahmen.
- Regelmäßige automatisierte Testläufe (Smoke-Suiten) inkl. Rechte- und
  Mandanten-Isolationstests vor jedem Release.

### 2.6 Weisungs- und Kontrollrechte des Auftraggebers

- Der Auftraggeber (Kommune) steuert Rollen, Fristen und Veröffentlichungen selbst in der
  Anwendung.
- Gesamtexport aller Daten in einem dokumentierten Paket ([EXPORTFORMAT.md](EXPORTFORMAT.md)), jederzeit und
  kostenlos selbst angestoßen, dazu Schnittstellen (OParl, Session-API); keine Anbieterbindung.

## 3. Löschkonzept

Welche personenbezogenen Daten Session speichert, welche Aufbewahrungsfristen gelten und wie
die Löschung bzw. Anonymisierung technisch und nachweisbar erfolgt.

### 3.1 Datenarten und Speicherorte

| Datenart | Speicherort | Schutz |
|---|---|---|
| Stammdaten Mandatsträger (Name, Funktion) | `SessionPerson` | Zugriff nur mit Rollenberechtigung |
| Kontaktdaten (Telefon, Adresse) | `SessionPerson.*_encrypted` | AES-256-GCM, Mandantenschlüssel |
| Einwilligung zur Veröffentlichung der E-Mail-Adresse (Kennzeichen, Datum, Nachweis) | `SessionPerson.contact_publish`, `contact_consent_date`, `contact_consent_evidence` | Zugriff nur mit Rollenberechtigung; Datum und Nachweis nie in OParl oder im Bürgerportal, die E-Mail-Adresse dort nur mit Kennzeichen ([SESSION_OPARL_API.md](SESSION_OPARL_API.md)) |
| Mandatskonto: verknüpftes Konto und Einladungen dazu (Adresse, Versand, Frist, Annahme) | `SessionPerson.account`, `SessionMandateInvitation` | Zugriff nur mit `manage_users`; Adresse verschlüsselt, vom Link nur ein Prüfwert; Anonymisieren löst die Verknüpfung und löscht die Einladungen |
| Benannter Kreis einer vertraulichen Vorlage, eines TOP oder einer Anlage (Person, Rolle, Amt oder Gremium, benannt von, Datum) | `SessionConfidentialAccess` | sichtbar für den Kreis selbst und, ohne Titel der Unterlage, mit `manage_settings`; Änderungen im Prüfprotokoll; endet mit Konto oder Unterlage ([vertraulich.md](session/vertraulich.md)) |
| Geschäftsgang eines Antrags: beteiligte Ämter, Fragen, Stellungnahmen, Zwischenstände, Antwort; wer angefordert, abgegeben oder gemeldet hat | `SessionApplicationStation`, `SessionApplicationProgress`, `SessionApplication.answer_text` | Texte verschlüsselt mit dem Mandantenschlüssel; Einreichende sehen Ämter, Ergebnis, Zwischenstand und Antwort, nie Personen und nie Internes; Umfang je Mandant einstellbar ([geschaeftsgang.md](session/geschaeftsgang.md)) |
| Zeiträume der Rechte aus dem Mandat (Person, Konto, Gremium, Funktion, Beginn, Ende) | `SessionMandateGrant` | Zugriff nur mit `manage_users`; Beginn und Ende im Prüfprotokoll; Anonymisieren löst das Konto ([mandatsrechte.md](session/mandatsrechte.md)) |
| Zugewiesene Einsicht ohne Mandat (Gremien, Zeitraum, Verpflichtung zur Verschwiegenheit mit Nachweis) | `SessionMandateAccess` | Zugriff nur mit `manage_users`; Nachweis verschlüsselt; höchstens fünf Jahre, Anonymisieren löscht sie |
| Bankdaten (Kontoinhaber, IBAN, BIC) | `SessionPerson.bank_*_encrypted` | AES-256-GCM, Zugriff nur mit `manage_allowances`; die Person selbst sieht mit ihrem Mandatskonto die letzten vier Zeichen der IBAN |
| Sitzungsgeld-Positionen | `SessionAllowance` | Beträge/Status, keine Bankdaten; die Person selbst sieht die eigenen und lädt sie herunter ([mandatskonten.md](session/mandatskonten.md)) |
| Eingereichte Angaben zur Entschädigung (Kilometer, Stunden, Betrag, Beschreibung, Beleg, Entscheidung mit Begründung) | `SessionEntschaedigungsangabe` | Zugriff nur für die Person selbst und mit `manage_allowances`; Texte und Beleg verschlüsselt, Abruf eines Belegs durch die Verwaltung im Prüfprotokoll; Anonymisieren löscht Angaben und Belege |
| Überweisungen einer SEPA-Datei (Person, Summe, Stand, Tag der Auszahlung oder des Rücklaufs, Grund als fester Code) | `SessionUeberweisung` | Zugriff nur mit `manage_allowances`; keine Bankdaten. Ein eingelesener Kontoauszug wird nur im Arbeitsspeicher gelesen und nicht gespeichert; Buchungen ohne Kennung einer eigenen SEPA-Datei bleiben unbeachtet |
| Ladungsprotokoll (Empfänger, Zustellweg, Versand, Empfangsbestätigung) | `SessionInvitationRecipient` | Zugriff nur mit `edit_meetings` |
| Rückmeldung zur Sitzung (Zu-/Absage, Zeitpunkt, Herkunft, Vertretungswunsch) | `SessionAttendance` | Zugriff nur mit Rollenberechtigung |
| Teilnahmeart und Störungen Zugeschalteter (Zeiten, Ursache, interner Vermerk) | `SessionAttendance.participation_mode`, `SessionAttendanceDisruption` | Zugriff nur mit Rollenberechtigung; Niederschrift nennt Zeiten und Ursache, nie den Vermerk; Anonymisierung leert den Vermerk |
| Grund einer Absage | `SessionAttendance.response_reason_encrypted` | AES-256-GCM, nur in der Rückmeldeübersicht des Sitzungsdienstes sichtbar, nicht in OParl, Nachweis oder Mails an Dritte |
| Nicht-öffentliche Protokollteile | `SessionProtocol.content_encrypted` | AES-256-GCM |
| Interne Sitzungsnotizen | `SessionMeeting.internal_notes_encrypted` | AES-256-GCM |
| Zugangsweg für zugeschaltete Mitglieder (hybride und digitale Sitzungen) | `SessionMeeting.remote_access_encrypted` | AES-256-GCM, nur in der Ladung an Gremienmitglieder, nie in öffentlichen Dokumenten oder der OParl-API |
| Audit-Log (Änderungen, Lesezugriffe auf Nichtöffentliches, Anmeldungen) | `SessionAuditLog` | unveränderbar, Hash-Kette je Mandant, keine Inhalte und keine Klartext-Werte verschlüsselter Felder; Einsicht nur mit Kontrollrechten ([Protokollierungskonzept](PROTOKOLLIERUNG.md)) |
| Zustimmung zu den Nutzungsbedingungen (Fassung, Zeitpunkt) | `User.terms_version`, `User.terms_accepted_at` | Nachweis des Vertrags über das Konto, keine Einwilligung in die Verarbeitung; endet mit dem Konto, im Datenexport der Person enthalten ([ACCOUNT_SECURITY.md](ACCOUNT_SECURITY.md)) |
| Sicherheitsprotokoll (Anmeldungen von Konten ohne Session-Mandant, Fehlversuche mit unbekannter Kennung, Zustimmungen zu den Nutzungsbedingungen) | `SecurityAuditLog` | unveränderbar, eigene Hash-Kette, Kennungen nur als HMAC, kein Passwort; nur für den Plattformbetrieb |
| Anmeldeversuche für die Drosselung (E-Mail-Adresse, IP-Adresse, Browserkennung, Ergebnis) | `LoginAttempt` | nur im Admin lesbar; gelöscht nach `LOGIN_ATTEMPT_RETENTION_DAYS` (Vorgabe 30 Tage); der Datenexport der Person enthält damit die Versuche der letzten 30 Tage |
| Anlagen und ihre früheren Fassungen | `SessionFile`, `SessionFileVersion`, Inhalte in `SessionFileBlob` | nur über zugriffsgeprüfte Downloads, Sichtbarkeit wie die Anlage (Ö/NÖ) |
| Fassungen von Vorlagen (Texte, Angaben, Anlagen-Stand) | `SessionPaperVersion`, `SessionPaperVersionFile` | unveränderbar; Sichtbarkeit wie die Vorlage heute und zum Zeitpunkt der Fassung |

### 3.2 Aufbewahrungsfristen

Die Fristen werden **je Mandant** in den Einstellungen gepflegt (*Einstellungen →
Datenschutz*), Angabe in Jahren, `0` = Frist deaktiviert:

| Datenart | Einstellung | Wirkung nach Fristablauf |
|---|---|---|
| Kontakt-/Bankdaten ausgeschiedener Mandatsträger | `persons_years` (ab Mandatsende) | E-Mail, Telefon, Adresse und Bankdaten werden entfernt, ebenso die Einwilligung zur Veröffentlichung der E-Mail-Adresse (Kennzeichen, Datum, Nachweis), Absagegründe und die in Ladungsprotokollen mitgeschriebene E-Mail-Adresse. **Der Name bleibt erhalten**, damit historische Beschlüsse, Protokolle und Ladungsnachweise nachvollziehbar bleiben. |
| Nicht-öffentliche Inhalte | `np_content_years` (ab Sitzungsdatum) | NÖ-Protokollteil und interne Notizen werden geleert. Der öffentliche Protokollteil bleibt unberührt. |
| Audit-Log | `audit_years` (ab Eintragsdatum) | Einträge werden gelöscht; vorher entsteht ein geprüftes Archivpaket (JSON, CSV, Kettenanker, `SHA256SUMS`) im Archivspeicher; gelöscht wird nur ein intaktes Anfangsstück der Hash-Kette, die danach ab dem Anker prüfbar bleibt. |

Empfehlungswerte (unverbindlich): Kontakt-/Bankdaten 2 Jahre nach Mandatsende; Audit-Log 5–10
Jahre; NÖ-Inhalte gemäß örtlicher Archivsatzung (häufig dauerhafte Aufbewahrung; dann Frist
deaktiviert lassen und dem Kommunalarchiv anbieten).

Archivpakete des Audit-Logs (`archive_years`), das plattformweite Sicherheitsprotokoll und die
Anmeldeversuche der Drosselung haben eigene Fristen; sie stehen in der Übersicht des
[Protokollierungskonzepts](PROTOKOLLIERUNG.md#übersicht-protokollarten-und-aufbewahrung) und in
dessen Abschnitt 10.

Einreichungen von Anträgen laufen über den Befehl `submission.submit` (Issue #540). Der
Idempotenzspeicher (`events_idempotency`) hält je Einreichung Idempotenzschlüssel, Hash der
Anfrage und Quittung (Eingangsnummer, Eingangszeit, Inhalts-Hash, Kennung des Antrags, Status,
Stelle und Code nicht angenommener Anlagen), keine Texte, Namen oder Adressen. Die Hashes sind
ungesalzene SHA-256-Werte über den Antrag; bei einem Antrag mit Titel, Beschlussvorschlag und
Begründung lässt sich der Inhalt daraus nicht erraten, sie bleiben aber wie der Inhalt
geschützt (nur in der Datenbank der Installation, kein Export). Der Zeitplan
`idempotenzschluessel_aufraeumen` löscht die Einträge täglich nach
`EVENTS_IDEMPOTENCY_RETENTION_DAYS` (Standard 30 Tage); von Hand
`manage.py events_idempotency_purge`. Danach gilt eine Wiederholung mit demselben Schlüssel als
neue Einreichung. Der Antrag selbst folgt den Fristen des Mandanten.

**Konten ohne Zuordnung (plattformweit)**

Unabhängig von den Mandantenfristen räumt die Plattform Konten auf, die nirgends mehr gebraucht
werden (Art. 5 Abs. 1 lit. e DSGVO, Speicherbegrenzung). Ein Konto wird nur gelöscht, wenn es
**keine** Mitgliedschaft (Organisation oder Session-Mandant), keine gültige Einladung, keine
Gruppe und kein weiteres verknüpftes Objekt hat und zusätzlich eine dieser Fristen gerissen ist:

| Fall | Frist | Grundlage |
|---|---|---|
| E-Mail-Adresse nie bestätigt | 9 Tage nach Registrierung | Bestätigungslink 48 h + 7 Tage Kulanz |
| Registrierungsanfrage abgelehnt | 30 Tage nach Ablehnung | `User.registration_rejected_at`; die Ablehnungsmail nennt die Frist |
| Bestätigt, aber nie zugeordnet (Altbestand ohne Ablehnungsstempel) | 30 Tage ohne Anmeldung | Konto älter als 30 Tage und seit 30 Tagen kein Login |

Mitarbeiter- und Superuser-Konten sind ausgenommen. Der Lauf löscht mit dem Konto nur dessen
eigene Artefakte (2FA-Gerät, Sitzungen, Tokens, Sicherheitsbenachrichtigungen); jede andere
Beziehung schützt das Konto. Die Ausgabe nennt nur Zahlen, keine Adressen.

### 3.3 Durchführung des Löschlaufs

Zwei gleichwertige Wege:

1. **Oberfläche**: *Einstellungen → Datenschutz → Löschlauf ausführen* (mit Probelauf-Option,
   Berechtigung `manage_settings`).
2. **Zeitplan im Worker** (monatlich, `befehl:session_privacy_purge`) oder von Hand:

   ```bash
   python manage.py session_privacy_purge              # alle aktiven Mandanten
   python manage.py session_privacy_purge --tenant stadt-musterstadt
   python manage.py session_privacy_purge --dry-run    # nur zählen
   ```

   Konten ohne Zuordnung (plattformweit, täglich als Zeitplan im Worker, siehe DEPLOYMENT.md,
   „Geplante Aufgaben“):

   ```bash
   python manage.py cleanup_orphaned_accounts           # löschen
   python manage.py cleanup_orphaned_accounts --dry-run # nur zählen
   ```

**Nachweisbarkeit.** Jeder Lauf schreibt Audit-Einträge:

- je anonymisierter Person ein Eintrag mit den geleerten Datenarten (niemals die Werte selbst),
- je bereinigter Sitzung ein Eintrag,
- ein Abschluss-Eintrag mit Zählern und den angewandten Fristen,
- bei gelöschten Audit-Einträgen ein Eintrag „Protokoll archiviert“ mit Paketname, Prüfsumme,
  Nummernbereich und Kettenanker.

Damit kann die Verwaltung die Durchführung gegenüber der Aufsichtsbehörde belegen
(Rechenschaftspflicht, Art. 5 Abs. 2 DSGVO).

### 3.4 Betroffenenauskunft (Art. 15 DSGVO)

*Einstellungen → Datenschutz → Betroffenenauskunft* exportiert alle zu einer Person
gespeicherten Daten als JSON-Datei (Stammdaten einschließlich der Einwilligung zur
Veröffentlichung der E-Mail-Adresse mit Datum und Nachweis, Gremienmitgliedschaften,
Anwesenheiten mit Rückmeldungen und Absagegründen, Ladungen mit Zustellweg und
Empfangsbestätigung, Sitzungsgelder, eingereichte Angaben zur Entschädigung, Vorlagen als Verfasser/in). Bankdaten werden nur
entschlüsselt, wenn die abrufende Person zusätzlich `manage_allowances` besitzt. Jeder Export
wird auditiert.

Der Gesamtexport (*Einstellungen → Gesamtexport*, Issue #1795) ist keine Auskunft, sondern die Mitnahme des ganzen
Bestands durch die Verantwortliche: Er enthält die Daten aller Personen, auch Nichtöffentliches und Bankdaten, im Klartext.
Deshalb darf ihn in Session nur die Administration anstoßen, in Work die Administration mit Verpflichtungserklärung, jeweils
nach frischer Bestätigung; die übrige Administration bekommt einen Hinweis. Das Paket liegt verschlüsselt auf dem Server und
wird nach sieben Tagen gelöscht, mit der Organisation oder dem Mandanten sofort. Wer es herunterlädt, ist für die Datei
verantwortlich. Private Notizen und Dokumente einzelner Personen in Work stehen nur mit Kennung und Inhaber darin.

### 3.5 Anlagen und Fassungen (Issue #226)

Vorlagen und Anlagen haben Fassungen: Bei jedem Workflow-Schritt und jedem Beratungsergebnis
sichert mandari den Stand einer Vorlage, beim Ersetzen einer Anlage bleibt die bisherige Datei
abrufbar. Jeder Dateiinhalt liegt je Mandant nur einmal im Speicher (SHA-256); Anlagen und
Fassungen verweisen darauf.

| Vorgang | Wirkung |
|---|---|
| Anlage ersetzen | Neue Fassung der Anlage; die bisherige bleibt im Verlauf, sichtbar wie die Anlage. |
| Anlage löschen | Die Anlage und ihr Verlauf verschwinden. Inhalte, die in einer gesicherten Fassung der Vorlage stecken, bleiben dort erhalten, sichtbar nur noch mit dem Recht für nichtöffentliche Vorlagen. Alles andere wird nach dem Löschen aus dem Speicher entfernt. |
| Inhalt endgültig löschen (Datenschutz) | Mit dem Einstellungsrecht und einem Grund entfernt die Verwaltung einen Inhalt aus dem Speicher, auch aus allen Fassungen. Prüfsumme und Größe bleiben als Nachweis, die Fassung zeigt „Inhalt gelöscht“; der Grund steht im Audit-Log. |
| Beschlossene Fassung | Ihr Inhalt lässt sich nicht löschen: Sie ist der amtliche Stand, den das Gremium beschlossen hat (Aufbewahrung nach Archivrecht, Art. 17 Abs. 3 lit. b DSGVO). |
| Vorlage oder Mandant löschen | Alle Fassungen und nicht mehr benötigten Inhalte werden mitgelöscht. |

Der aktuelle Inhalt einer Anlage lässt sich nicht über die Datenschutz-Löschung entfernen;
dafür die Anlage ersetzen oder löschen.

### 3.6 Löschung ganzer Mandanten

Beim Löschen eines `SessionTenant` (Vertragsende) werden alle abhängigen Daten kaskadiert
gelöscht, einschließlich Audit-Log und mandantenspezifischem Verschlüsselungsschlüssel
(Crypto-Shredding für den laufenden Bestand). Sicherungen von vor der Löschung enthalten den
Mandantenschlüssel und die verschlüsselte Konfiguration noch und bleiben damit lesbar, bis sie
nach der eingestellten Aufbewahrung ablaufen (`BACKUP_KEEP_WITHIN_DAILY`, Standard 30 Tage, gezählt
ab der jüngsten Sicherung; fällt die Sicherung aus, bleiben ältere Stände entsprechend länger,
[BACKUP.md](BACKUP.md), Aufbewahrung). Sicherungen von Hand außerhalb der verwalteten Ablagen
laufen nicht ab; sie sind nach 30 Tagen von Hand zu löschen ([BACKUP.md](BACKUP.md), Grenzen).
Dasselbe gilt für Work-Organisationen (`tenants.Organization`): Ihr Mandantenschlüssel steht wie der
des Session-Mandanten in der Hauptdatenbank und damit in deren Sicherungen. Mit dem Löschen auch in den
Sicherungen der Hauptdatenbank unlesbar werden nur Angaben mit Personenschlüssel: Diese Schlüssel liegen allein im
Schlüsseltresor, dessen eigene Sicherung nach 7 Tagen abläuft ([Kryptokonzept](KRYPTOKONZEPT.md), Personenschlüssel).

### 3.7 Dokumente aus fremden Ratsinformationssystemen (Insight)

Kopien und extrahierte Texte von Dokumenten, die wir aus den Ratsinformationssystemen der
Kommunen abrufen, folgen dem Löschabgleich ([FILE_CACHE.md, „Löschabgleich“](FILE_CACHE.md#löschabgleich)):

| Ereignis | Folge |
|---|---|
| Quelle meldet das Dokument als gelöscht (OParl `deleted`) oder seine Download-Adresse liefert `404`/`410` | sofort gesperrt: keine Auslieferung, kein Text auf der Vorgangsseite und in der OParl-Ausgabe, nicht im Suchindex, KI-Zusammenfassungen des Vorgangs verworfen und ohne seinen Text neu erstellt |
| Download-Adresse liefert das Dokument wieder (Prüfung nach 1, 7 und 25 Tagen und vor dem Löschen) | Sperre aufgehoben, nichts gelöscht |
| Quelle ändert das Dokument (anderer SHA-256, z. B. eine Schwärzung) | Kopie und Text werden durch die neue Fassung ersetzt, die alte Fassung gelöscht |
| 30 Tage gesperrt (`FILE_PURGE_AFTER_DAYS`) | lokale Kopie und extrahierter Text gelöscht; der Datensatz bleibt als Tombstone (Name, Adresse, Fingerabdruck). Lässt sich die Quelle vor dem Löschen nicht befragen, spätestens sieben Tage später (`FILE_PURGE_CONFIRM_GRACE_DAYS`) |
| Inhalt wird von keiner Datei mehr gebraucht (Ablage nach SHA-256: ersetzte Fassung, Löschen nach Frist) | Inhalt verwaist; der nächste Lauf von `loeschabgleich` bzw. `dokumentablage --aufraeumen` löscht ihn nach zehn Minuten lokal und im Objektspeicher. Ist der Objektspeicher ausgeschaltet (`OBJ_ENABLED=false`), bleibt eine dort schon liegende Kopie bis zum ersten Aufräumen nach dem Wiedereinschalten |
| Sicherungen | restic hält Stände nach `BACKUP_KEEP_WITHIN_DAILY` (Standard 30 Tage ab der jüngsten Sicherung); danach ist auch dort nichts mehr. Mit der Wiederherstellung auf einen Zeitpunkt (`BACKUP_PITR=1`) halten WAL-Archiv und Basissicherungen die Datenbank zusätzlich `BACKUP_PITR_KEEP_DAYS` (Standard 7) plus höchstens zwei Tage, in den restic-Repositorys oder verschlüsselt in einem eigenen S3-Bucket ([BACKUP.md](BACKUP.md#zurück-auf-einen-zeitpunkt-point-in-time-recovery)). Sicherungen von Hand außerhalb dieser Ablagen nach 30 Tagen von Hand löschen |

### 3.8 Push-Mitteilungen auf Geräten (Work)

Ab Werk bietet mandari keine Push-Mitteilungen an (`WEB_PUSH=false`). Schaltet der Betreiber das Angebot ein, bleiben sie
aus, bis eine Person sie auf einem Gerät einschaltet (Issue #1987). Zustellen kann sie nur der
Dienst, den der Hersteller des Browsers vorgibt: Google (Chrome, Edge auf Android), Mozilla (Firefox), Apple (Safari) oder
Microsoft (Edge). Diese Unternehmen haben ihren Sitz in den USA.

| Was der Dienst erfährt | Was er nicht erfährt |
|---|---|
| Adresse des Geräts bei ihm, Zeitpunkt und Größe der Mitteilung, Dringlichkeit, Adresse der Installation | Inhalt, Art, Organisation und Empfängerin: Ende-zu-Ende für das Gerät verschlüsselt (RFC 8291) |

- **Gespeichert** werden je Gerät dessen Adresse beim Dienst, zwei Schlüssel, der Gerätename, die Wahl zum
  Sperrbildschirm und zwei Zeitpunkte, Adresse, Schlüssel und Name verschlüsselt mit dem Personenschlüssel.
- **Gelöscht** wird der Eintrag beim Ausschalten, beim Abmelden, mit dem Konto und wenn der Dienst das Gerät als
  abgemeldet meldet. Läuft die Anmeldung ab, geht nichts mehr hinaus; den Eintrag löscht spätestens am nächsten Tag
  `push_geraete_aufraeumen` (ohne Worker `python manage.py benachrichtigungen_versenden`).
- **Schon Übergebenes** lässt sich nicht zurückholen: War das Gerät beim Abmelden offline, kann eine vorher verschickte
  Mitteilung noch bis zu zwölf Stunden nach ihrem Versand erscheinen. Ohne ausdrückliche Wahl nennt sie nur Art und
  Organisation.
- **Auskunft:** Der Datenexport nennt Gerätename, Dienst, Wahl und Zeitpunkte.
- **Vor dem Einschalten** prüft der Betreiber die Grundlage der Übermittlung in die USA und seine Verträge zur
  Auftragsverarbeitung, und die Datenschutzerklärung der Installation nennt die Dienste. Ohne Push bleiben die
  Benachrichtigungen in Work und per E-Mail; sie brauchen keinen Dienst eines Browserherstellers.

### 3.9 E-Mail bei Neuem zu einem Vorgang (Insight)

Aus, bis der Betreiber `INSIGHT_VORGANG_MAILS_ENABLED` setzt (Issue #2025, [INSIGHT.md](INSIGHT.md), Abschnitt 7). Vor dem
Einschalten nennt die Datenschutzerklärung Zweck, Speicherdauer und Abmeldung.

- **Gespeichert** werden E-Mail-Adresse, Vorgang, Zeitpunkt der Anmeldung und der Bestätigung, der Tag der letzten Mail
  und Kennungen der schon gemeldeten Ereignisse. Kein Name, keine IP-Adresse, kein Konto.
- **Grundlage** ist die Einwilligung im Formular, bestätigt über einen Link aus dem Postfach.
- **Verschlüsselung:** die Adresse mit einem eigenen Schlüssel je Anmeldung im Schlüsseltresor; gefunden wird sie über
  einen Prüfwert (HMAC).
- **Löschung:** mit dem Abmelden sofort, samt Schlüssel; ohne Bestätigung nach 14 Tagen.
