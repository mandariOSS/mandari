# Kryptokonzept

Welche kryptografischen Verfahren mandari einsetzt, mit welchen Parametern, wer
Zugriff auf Schlüssel hat und was bei Verlust passiert.

Bezug: BSI IT-Grundschutz **CON.1 Kryptokonzept**, Parameterwahl abgeglichen mit
**BSI TR-02102-1** (kryptografische Verfahren) und **TR-02102-2** (TLS).

Stand: erstellt am 16.09.2026, Schlüsselwechsel (Abschnitt 5) überarbeitet am 26.09.2026,
Zahl der verschlüsselten Felder (Abschnitt 1) abgeglichen im November 2026, Inventar aller Inhalte einer
Organisation und Fahrplan zur Vollverschlüsselung (Abschnitte 1.1 bis 1.3) am 02.12.2026 (Issue #1695),
Post-Quanten-Kryptografie (Abschnitt 9), Schlüsselaustausch (2.2) und Passwörter (2.3) am 13.12.2026 (Issue #1924).

---

## 1. Schutzbedarf je Datenart

mandari verarbeitet Daten mit deutlich unterschiedlichem Schutzbedarf. Bis November 2026 folgte die
Verschlüsselung dieser Unterscheidung und schützte ausgewählte Felder. **Seit dem 02.12.2026 gilt: Alles, was
eine Organisation oder ein Session-Mandant erstellt, wird verschlüsselt gespeichert** (Issue #1695). Klartext
bleiben nur Metadaten, die technisch zwingend lesbar sein müssen (Kennungen, Zeitstempel, Fremdschlüssel,
Rechte und Schalter), jeweils mit Grund. Inventar, Fahrplan und Prüfung stehen in den Abschnitten 1.1 bis 1.3.

| Datenart | Schutz | Begründung |
|---|---|---|
| Nicht-öffentliche Sitzungsinhalte, Vermerke, Positionen, private Notizen | **Feldverschlüsselung** | Kern des Geschäftsgeheimnisses der Fraktionsarbeit und der nicht-öffentlichen Verwaltungsvorgänge |
| Personenbezogene Stammdaten im Verwaltungs-RIS (u. a. Bankverbindungen für Sitzungsgelder) | **Feldverschlüsselung** | Besondere Sensibilität, Zweckbindung |
| Support-Nachrichten | **Feldverschlüsselung** | Können Betriebsinterna der Kommune enthalten |
| Passwörter | **Hash, nicht umkehrbar** | Dürfen nie wiederherstellbar sein |
| Zugangstoken (Einladungs-, Bestätigungs- und Feed-Links, API-Tokens) | **SHA-256-Hash, nicht umkehrbar** | Zufallswerte mit mindestens 122 Bit; zum Prüfen genügt der Hash, eine abgeflossene Datenbank enthält keine nutzbaren Links |
| Zweiter Faktor (TOTP-Geheimnis, Backup-Codes) | **Feldverschlüsselung** | Ein Klartext-Geheimnis entwertet den zweiten Faktor |
| Öffentliche Ratsinformationen (OParl-Bestand) | **keine** | Sind per Gesetz öffentlich; Verschlüsselung brächte keinen Schutz, aber Kosten bei Suche und Auslieferung |
| Protokolle der Anwendung | **keine Inhaltsverschlüsselung** | Enthalten bewusst keine personenbezogenen Inhalte; Schutz über Zugriffsrechte |
| Prüfprotokolle einer Organisation bzw. eines Mandanten | **Feldverschlüsselung (geplant)** | Enthalten Akteur, Objektbeschreibung und Änderungen; stehen in der offenen Liste (Abschnitt 1.1) |

Insgesamt sind **52 Felder** verschlüsselt (Stand 03.12.2026):

- **45 mit dem Mandantenschlüssel**: Work (24, u. a. Sitzungsvorbereitung, Fraktionsarbeit, Termine,
  Anträge mit dem Zustand des gemeinsamen Editors, der Suchindex), Verwaltungs-RIS (18, davon 3 für die Anbindung an einen
  Protokolldienst: dessen API-Schlüssel und Entwürfe der Niederschrift), SMTP-Passwort und
  KI-Schlüssel der Organisation (2) und die Mail-Warteschlange (1)
- **5 mit dem Hauptschlüssel**: plattformweite Zugangsdaten, nämlich SMTP-Passwort und früherer
  KI-Schlüssel der Systemeinstellungen (seit Issue #950 geleert und ungenutzt), die beiden
  Schlüssel der KI-Einstellungen (Anbieter und Zusammenfassungen) und Mails der Plattform in der
  Warteschlange (1)
- **2 für den zweiten Faktor**: TOTP-Geheimnis und Backup-Codes

Dazu kommen die Mandantenschlüssel selbst, eingepackt mit dem Hauptschlüssel. Maßgeblich
ist das Verzeichnis `mandari/apps/common/crypto_registry.py`: Dort steht jedes
verschlüsselte Feld mit seiner Schlüsselart, und ein Test schlägt fehl, sobald ein Feld
fehlt. Ein weiterer Test schlägt an, sobald ein Feld, dessen Name nach Passwort oder
Schlüssel klingt, weder verschlüsselt eingetragen noch begründet ausgenommen ist
(etwa der Passwort-Hash).

**Suchindex der eigenen Inhalte** (Issue #1698, [ADR](adr/20261203-work-suche-verschluesselt.md)): Er enthält
Texte, Stämme und Vektoren aus Inhalten der Organisation und liegt deshalb nie im Klartext in der Datenbank. Je
Objekt sind Suchteil und Text mit dem Mandantenschlüssel verschlüsselt, der Schnappschuss des ganzen Index in Teilen
ebenso; lesbar bleiben nur Art, Kennung und Zeitpunkt einer Änderung. Entschlüsselt wird nur im Arbeitsspeicher der
Anwendung, die sucht. Vektoren gelten wie Text als Inhalt, weil sich aus ihnen Text teilweise zurückgewinnen lässt.

Die Geheimnisse der Systemeinstellungen und der Editor-Zustand der Dokumente sind seit dem
26.09.2026 verschlüsselt. Die Migrationen `common/0006` und `work/0057` verschlüsseln den
Bestand und leeren die früheren Spalten; die Spalten selbst entfallen mit einer Folgeversion.

Zugangstoken speichert mandari nur als SHA-256-Hash (`mandari/apps/common/tokens.py`); das
Token selbst steht einmal in der Mail oder erscheint einmal direkt nach dem Erzeugen, geprüft
wird in konstanter Zeit. Salz und langsame Schlüsselableitung entfallen bewusst: Sie schützen
Geheimnisse mit wenig Entropie, bei Zufallswerten ab 122 Bit ist schon das Durchprobieren
aussichtslos, und ohne Salz findet das Token seinen Datensatz über einen Index. Dasselbe
Modul führt die Token, die bewusst im Klartext bleiben, mit Begründung – etwa Abmeldelinks,
die jede Mail erneut enthält, oder das absichtlich öffentliche Token der Fraktions-API. Ein
Test schlägt an, sobald ein Token-Feld in keiner der beiden Listen steht.


### 1.1 Inventar der Daten einer Organisation

Maßgeblich ist der Code; diese Übersicht ist der Stand vom 02.12.2026 und lässt sich jederzeit neu erzeugen:
`python manage.py krypto_inventar` (Zähler) bzw. `python manage.py krypto_inventar --markdown` (Tabelle).

**Was zählt.** Inhaltsfeld ist jedes Text-, Zeichen-, JSON-, Datei- und IP-Adressfeld ohne feste Auswahlwerte eines
Modells der Apps `work`, `tenants` und `session` oder eines Modells mit Fremdschlüssel auf ein Modell dieser Apps.
Jedes steht an genau einer von drei Stellen:

| Stelle | Datei | Bedeutung |
|---|---|---|
| verschlüsselt | `mandari/apps/common/crypto_registry.py` | Feld mit Schlüsselart; der Schlüsselwechsel arbeitet nur damit. Dazu `DATEI_VERWEISE`: Dateifelder ohne eigenen Inhalt, die nur den Speichernamen einer verschlüsselten Datei nennen und über sie lesen (Anlagen in Session) |
| Klartext mit Grund | `mandari/apps/common/crypto_inventar.py` (`KLARTEXT_BEGRUENDET`) | technisch zwingende Metadaten (siehe Gründe unten); **wächst nur mit Freigabe der Projektleitung** (Label `klartext-freigabe`) |
| noch offen | `mandari/apps/common/klartext_offen.json` | Inhalte, die noch verschlüsselt werden; **die Liste darf nur kürzer werden** |

Nicht als Inhaltsfeld zählen Zeitstempel, Zahlen, Wahrheitswerte, Fremdschlüssel und Felder mit festen
Auswahlwerten (Status, Art, Rolle); sie tragen keinen freien Inhalt. Modelle dieser Apps, die keine Daten
einer Organisation sind (Landesprofile, Parteienverzeichnis, Rechtekatalog, Hilfeartikel der Plattform),
stehen mit Grund in `PLATTFORMMODELLE`. Ein umbenanntes Feld oder Modell gilt als neu: Umbenennen heißt
verschlüsseln.

**Gründe für Klartext.** Kennung (Kurzname in Adressen, Nummer, amtlicher Schlüssel: zum Nachschlagen und für
Eindeutigkeit), Prüfwert (Prüfsumme, Fingerabdruck, Hash oder Zufallswert eines Tokens), Darstellung (Farbe,
Symbol), Technik (vom Programm erzeugt: MIME-Typ, Fehlerklasse, Auftrag), Schalter (Regeln, die das Programm bei
jeder Anfrage auswertet), Protokollkette (Hash-Kette des Prüfprotokolls), Betreiber (Abrechnung, Bereitstellung),
der Kundenname (für Betrieb, Abrechnung und Unterstützung nötig) und Öffentlich (wird auch ohne Anmeldung
ausgeliefert: das Logo des Session-Mandanten im Bürgerportal und auf den Anmeldeseiten). Die Metadaten der
Benachrichtigungen in Work (`work.Notification.metadata`) bleiben Klartext: Sie enthalten Kennungen, Status, Zähler
und Schalter, und Abfragen filtern per JSON darauf (Entscheidung 03.12.2026). Bei Ankündigungen (#857) steht dort
zudem der Linktext des Betreibers (`manage.py work_ankuendigung`), ein Plattformtext für alle Empfänger und kein
Inhalt von Organisationen oder Personen (Entscheidung 05.12.2026); deren Texte stehen verschlüsselt in Titel und
Nachricht der Benachrichtigung. Das Logo einer Organisation in Work (`tenants.Organization.logo`) ist dagegen
verschlüsselt, weil es nur intern erscheint.

**Stand 02.12.2026** (vor Schritt 2; mit der ersten Feldgruppe aus Schritt 2 sind 95 Felder verschlüsselt und 221
offen):

| Bereich | verschlüsselt | Klartext mit Grund | noch offen |
|---|---|---|---|
| Work | 21 | 33 | 108 |
| Organisation | 2 | 11 | 29 |
| Session | 18 | 56 | 129 |
| Gemeinsam (Postausgang, Kontaktanfragen, Beschluss-Abos) | 1 | 5 | 8 |
| **Summe** | **42** | **105** | **274** |

Dazu kommen die Inhalte der Dateien (jedes Dateifeld steht in der offenen Liste) und abgeleitete Daten:

| Abgeleitete Daten | Stand |
|---|---|
| Dateien im Datei- und Objektspeicher (Anhänge, Dokumente, Briefköpfe, Sitzungspakete, Exporte) | Work-Anhänge, Unterlagen, Briefköpfe und Logos sowie in Session die Inhalte der Anlagen samt Fassungen, Sitzungsmappen und Einreichungs-Uploads, dazu die Pakete des Gesamtexports mit Umschlag je Datei (Schritt 3); Exporte der eigenen Daten und Profilbilder folgen |
| Extrahierter Text von Dateien (`text_content`) | verschlüsselt (`MotionDocument`, `SessionFile`) |
| Dokumente samt Fassungen und gemeinsamer Bearbeitung (Editor-Zustand) | verschlüsselt (`Motion`, `MotionRevision`, `FactionNotesState`), auch Titel, Zusammenfassung, Kommentare und Schlagwörter |
| Postausgang (Mails mit Anhängen bis zum Versand) | verschlüsselt |
| Ereignisjournal, Idempotenzschlüssel, Aufträge | enthalten keine Inhalte, nur Kennungen und Namen geänderter Felder (Vertrag A5) |
| Zwischenspeicher (Redis/Valkey) | nur flüchtig, ohne Persistenz und ohne Sicherung: Zähler und Kennungen, Sitzungen (`cached_db`), der Channels-Layer überträgt Änderungen des gemeinsamen Editors |
| Suchindex | Work hat keinen; die Suche über eigene Inhalte (#1698) legt nur einen mit dem Mandantenschlüssel verschlüsselten Index ab (Abschnitt 1.3) |
| KI-Funktionen | bekommen Inhalte entschlüsselt nur im Speicher für die Anfrage; Verläufe werden nicht gespeichert, protokolliert werden nur Zähler |
| Protokolle der Anwendung | ohne Inhalte (`docs/PROTOKOLLIERUNG.md`) |
| Prüfprotokolle der Organisation (`FactionAuditLog`, `SessionAuditLog`) | verschlüsselt (Akteur bzw. Objektbeschreibung, Änderungen, IP-Adresse, User-Agent); die Hash-Kette rechnet über die entschlüsselten Werte und bleibt prüfbar |

<details>
<summary>Tabelle je Modell (Stand 02.12.2026)</summary>

**Work**
| Modell | verschlüsselt | Klartext mit Grund | noch offen |
|---|---|---|---|
| `AdministrationConnection` | – | `token_hash` (Prüfwert), `token_prefix` (Prüfwert) | – |
| `AgendaItemNote` | `content_encrypted` | – | – |
| `AgendaItemPosition` | `reasoning_encrypted`, `position_text_encrypted` | – | – |
| `AgendaPrivateNote` | `content_encrypted` | – | – |
| `AgendaSpeechNote` | `content_encrypted` | – | `title`, `content` |
| `AgendaSupplementaryDocument` | – | `mime_type` (Technik) | `title`, `description`, `url`, `file`, `filename` |
| `CalendarFeedToken` | – | `token` (Prüfwert) | – |
| `DataExport` | – | `file_path` (Technik), `error_message` (Technik) | – |
| `DocumentFolder` | – | – | `name` |
| `FactionAgendaItem` | `description_encrypted`, `decision_encrypted`, `notes_encrypted` | `number` (Kennung) | `title`, `reference_links`, `rejection_reason` |
| `FactionAgendaItemAttachment` | – | `mime_type` (Technik) | `file`, `filename` |
| `FactionAttendance` | – | – | `member_name_snapshot`, `guest_name`, `confirmed_final_by_name_snapshot`, `response_message`, `invitation_error`, `rsvp_reminder_error`, `reminder_error` |
| `FactionAttendanceCertificate` | – | `token` (Prüfwert), `checksum` (Prüfwert) | – |
| `FactionAuditLog` | – | `model_name` (Protokollkette), `prev_hash` (Protokollkette), `entry_hash` (Protokollkette) | `actor_label`, `ip_address`, `user_agent`, `object_repr`, `changes` |
| `FactionDecision` | – | – | `decision_text`, `notes` |
| `FactionMeeting` | `protocol_encrypted` | – | `title`, `description`, `cancellation_reason`, `chaired_by_name_snapshot`, `minute_taker_name_snapshot`, `location`, `video_link` |
| `FactionMeetingException` | – | – | `reason`, `created_by_name` |
| `FactionMeetingSchedule` | – | – | `name`, `default_location`, `default_video_link` |
| `FactionMeetingType` | – | – | `name`, `settings` |
| `FactionNotesState` | `yjs_encrypted` | `stand` (Prüfwert) | – |
| `FactionProtocolEntry` | `content_encrypted` | – | `speaker_name_snapshot`, `action_assignee_name_snapshot` |
| `FactionPublicApiAccess` | – | `token` (Prüfwert), `allowed_origins` (Schalter) | – |
| `FactionStandardAgendaItem` | – | – | `title` |
| `FileAnnotation` | `content_encrypted` | – | – |
| `KiGuthabenBuchung` | – | `referenz` (Betreiber), `notiz` (Betreiber) | – |
| `MeetingPreparation` | `notes_encrypted` | – | – |
| `MemberAbsence` | – | – | `reason` |
| `MemberChangeRequest` | – | – | `request_data`, `reason`, `decision_comment` |
| `Motion` | `content_encrypted`, `yjs_document_encrypted` | – | `title`, `summary`, `tags` |
| `MotionAdministrationEvent` | – | `key` (Technik) | – |
| `MotionApproval` | – | – | `comment` |
| `MotionChecklistItem` | – | – | `title` |
| `MotionComment` | – | – | `selected_text`, `vorschlag`, `content` |
| `MotionDocument` | – | `mime_type` (Technik) | `file`, `filename`, `text_content` |
| `MotionEmailRecipient` | – | `confirmation_nonce` (Prüfwert) | `label`, `email` |
| `MotionEmailSubmission` | – | – | `submitted_by_name`, `submitted_by_email`, `subject`, `attachment_names` |
| `MotionRevision` | `content_encrypted` | – | `change_summary` |
| `MotionShare` | – | – | `message` |
| `MotionTemplate` | – | – | `name`, `description`, `content_template`, `structure_hints`, `signature_block` |
| `MotionType` | – | `slug` (Kennung), `icon` (Darstellung), `color` (Darstellung) | `name`, `description`, `default_checklist` |
| `Notification` | – | `event_key` (Technik) | `title`, `message`, `link`, `metadata` |
| `NotificationPreference` | – | `type_settings` (Schalter) | – |
| `OrganizationLetterhead` | – | – | `name`, `description`, `pdf_file`, `sender_line`, `address_block`, `footer_text`, `font_family`, `satz` |
| `PaperComment` | `content_encrypted` | – | – |
| `RisAnker` | – | `kennung` (Kennung) | `zurueckgelassen`, `frueherer_titel` |
| `RisNeuzuordnung` | – | `ergebnis` (Technik), `verschoben` (Technik), `konflikte` (Technik), `juenger` (Technik) | – |
| `SupportTicket` | `description_encrypted` | – | `subject`, `on_hold_reason` |
| `SupportTicketAttachment` | – | `mime_type` (Technik) | `file`, `filename` |
| `SupportTicketMessage` | `content_encrypted` | – | – |
| `Task` | – | – | `title`, `description`, `tags` |
| `TaskActivity` | – | – | `content`, `details` |
| `TaskAttachment` | – | `mime_type` (Technik) | `file`, `filename` |
| `TaskChecklistItem` | – | – | `title` |
| `TaskComment` | – | – | `content` |
| `TaskLabel` | – | – | `name` |
| `Termin` | `description_encrypted` | – | `title`, `location`, `video_url` |
| `Terminumfrage` | `description_encrypted` | – | `title`, `location` |

**Organisation**
| Modell | verschlüsselt | Klartext mit Grund | noch offen |
|---|---|---|---|
| `AdministrationContact` | – | – | `label`, `email` |
| `CouncilParty` | – | `color` (Darstellung) | `name`, `short_name`, `email`, `contact_name`, `contact_phone` |
| `Organization` | `smtp_password_encrypted`, `ai_api_key_encrypted` | `name` (Kundenname), `slug` (Kennung), `primary_color` (Darstellung), `secondary_color` (Darstellung), `registration_email_domains` (Schalter), `plan` (Betreiber), `billing_reference` (Betreiber), `provisioning_ref` (Betreiber) | `description`, `logo`, `contact_email`, `contact_phone`, `website`, `address`, `administration_email`, `coalition_name`, `smtp_host`, `smtp_username`, `smtp_from_email`, `smtp_from_name`, `ai_base_url`, `ai_anzeigename`, `ai_verarbeitungsort`, `ai_model`, `settings` |
| `Role` | – | `color` (Darstellung) | `name`, `description` |
| `Topic` | – | – | `name` |
| `UserInvitation` | – | `token` (Prüfwert) | `email`, `message` |

**Session**
| Modell | verschlüsselt | Klartext mit Grund | noch offen |
|---|---|---|---|
| `SessionAPIToken` | – | `token` (Prüfwert), `token_prefix` (Prüfwert), `allowed_ips` (Schalter) | `name`, `description`, `last_used_ip` |
| `SessionAgendaItem` | `resolution_text_encrypted`, `protocol_note_encrypted` | `number` (Kennung), `resolution_number` (Kennung) | `name`, `withdrawn_reason`, `resolution_text`, `protocol_note`, `implementation_recipient`, `implementation_note`, `implementation_public_note` |
| `SessionAllowance` | – | `currency` (Schalter), `export_reference` (Kennung) | `notes` |
| `SessionAllowanceRate` | – | `currency` (Schalter) | – |
| `SessionAnmeldedienst` | `oidc_client_secret_encrypted` | `display_name` (Darstellung), `oidc_issuer` (Kennung), `oidc_client_id` (Kennung), `oidc_scopes` (Schalter), `saml_metadata_url` (Kennung), `saml_metadata` (Technik), `saml_idp_entity_id` (Kennung), `email_attribute` (Schalter), `groups_attribute` (Schalter), `allowed_domains` (Schalter), `confirmed_domains` (Betreiber), `group_roles` (Schalter), `mfa_values` (Schalter) | – |
| `SessionApplication` | `additional_info_encrypted` | `reference` (Kennung), `content_digest` (Prüfwert) | `title`, `justification`, `resolution_proposal`, `financial_impact`, `submitter_name`, `submitter_email`, `submitter_phone`, `co_signers`, `processing_notes`, `urgency_reason` |
| `SessionAttendance` | `response_reason_encrypted` | – | `interruptions`, `notes`, `excuse_reason` |
| `SessionAttendanceDisruption` | – | – | `note` |
| `SessionAuditLog` | – | `model_name` (Protokollkette), `prev_hash` (Protokollkette), `entry_hash` (Protokollkette) | `ip_address`, `user_agent`, `object_repr`, `changes` |
| `SessionBody` | – | `slug` (Kennung), `ags` (Kennung), `rgs` (Kennung) | `name`, `short_name`, `local_rules` |
| `SessionCircularResolution` | – | `reference` (Kennung) | `title`, `resolution_text`, `result_note` |
| `SessionCosignature` | – | – | `comment` |
| `SessionCosignatureRule` | – | – | `paper_type` |
| `SessionDevice` | – | – | `label`, `serial_number`, `inventory_number`, `accessories`, `note` |
| `SessionDeviceGrant` | – | – | `note` |
| `SessionDeviceLog` | – | – | `note` |
| `SessionFile` | – | `mime_type` (Technik) | `name`, `file`, `text_content` |
| `SessionFileBlob` | – | `sha256` (Prüfwert) | `file`, `purge_reason` |
| `SessionFileVersion` | – | `mime_type` (Technik) | `name`, `note` |
| `SessionInvitation` | – | `token` (Prüfwert) | `email` |
| `SessionInvitationDispatch` | – | – | `subject`, `message` |
| `SessionInvitationRecipient` | – | `response_nonce` (Prüfwert) | `name`, `email`, `membership_role`, `error` |
| `SessionLegislativeTerm` | – | – | `name` |
| `SessionMandateInvitation` | – | – | `email` |
| `SessionMeeting` | `internal_notes_encrypted`, `remote_access_encrypted` | – | `name`, `location`, `room`, `street_address`, `postal_code`, `locality`, `format_reason`, `public_access_url`, `public_access_note`, `cancellation_reason`, `invitation_text` |
| `SessionMeetingPackage` | – | `fingerprint` (Prüfwert), `contents` (Technik), `error` (Technik) | `pdf_file`, `zip_file` |
| `SessionMonthlyAllowance` | – | `export_reference` (Kennung) | – |
| `SessionMonthlyRate` | – | – | `name`, `legal_basis` |
| `SessionNiederschriftVorschlag` | `draft_text_encrypted`, `resolution_text_encrypted` | – | `vote_result` |
| `SessionNumberCounter` | – | `scope` (Kennung) | – |
| `SessionNumberRange` | – | `prefix` (Kennung), `pattern` (Schalter), `paper_types` (Schalter), `sub_pattern` (Schalter) | `name` |
| `SessionOParlTombstone` | – | `oparl_type` (Technik) | – |
| `SessionOrganization` | – | `allowance_currency` (Schalter) | `name`, `short_name`, `default_meeting_location`, `meeting_frequency` |
| `SessionPaper` | `confidential_text_encrypted` | `reference` (Kennung) | `name`, `main_text`, `resolution_text`, `financial_impact_note` |
| `SessionPaperVersion` | – | `status` (Technik), `previous_status` (Technik), `fingerprint` (Prüfwert), `reference` (Kennung) | `note`, `name`, `paper_type`, `main_text`, `resolution_text`, `financial_impact_note`, `details` |
| `SessionPaperVersionFile` | – | `mime_type` (Technik), `sha256` (Prüfwert) | `name` |
| `SessionPerson` | `phone_encrypted`, `address_encrypted`, `bank_account_holder_encrypted`, `bank_iban_encrypted`, `bank_bic_encrypted` | – | `title`, `given_name`, `family_name`, `form_of_address`, `email`, `contact_consent_evidence` |
| `SessionProtocol` | `content_encrypted` | – | `content`, `approval_note`, `chair_name`, `recorder_name` |
| `SessionProtocolCorrection` | `reason_encrypted`, `payload_encrypted` | – | `reason`, `changes`, `decision_note` |
| `SessionProtokolldienst` | `api_key_encrypted` | `last_error` (Technik) | `base_url` |
| `SessionProtokolldienstMeldung` | – | `error_code` (Technik) | `payload` |
| `SessionReminderLog` | – | `dedup_key` (Technik) | `recipients` |
| `SessionResolutionForwarding` | – | – | `recipient`, `note` |
| `SessionRole` | – | `color` (Darstellung) | `name`, `description` |
| `SessionRoleAssignment` | – | – | `note` |
| `SessionSsoKonto` | – | `issuer` (Kennung), `subject` (Kennung), `roles` (Technik) | – |
| `SessionStandardAgendaItem` | – | – | `name` |
| `SessionSubmissionUpload` | – | `client_id` (Technik), `mime_type` (Technik), `sha256` (Prüfwert), `used_for_key` (Technik) | `name`, `file` |
| `SessionTenant` | – | `name` (Kundenname), `slug` (Kennung), `ags` (Kennung), `primary_color` (Darstellung), `secondary_color` (Darstellung), `dcat_contributor_id` (Kennung), `reminder_settings` (Schalter) | `short_name`, `description`, `logo`, `contact_email`, `contact_phone`, `website`, `address`, `settings`, `oparl_license`, `reference_label`, `hybrid_basis_reference` |
| `SessionTextBlock` | – | – | `title`, `content` |
| `SessionUser` | – | `settings` (Schalter) | – |

**Gemeinsam**
| Modell | verschlüsselt | Klartext mit Grund | noch offen |
|---|---|---|---|
| `MailOutbox` | `payload_encrypted` | `kind` (Technik), `idempotency_key` (Technik), `task_id` (Technik), `route` (Technik), `error_code` (Technik) | – |
| `ContactRequest` | – | – | `name`, `email`, `organization_name`, `message`, `admin_notes`, `ip_address`, `user_agent` |
| `DecisionSubscription` | – | – | `email` |

</details>

### 1.2 Fahrplan zur Vollverschlüsselung

Jeder Schritt ist abwärtskompatibel und hat einen Rückweg; die Datenmigration ist ein eigener Befehl mit
Trockenlauf und Zähler, nie Teil einer Schema-Migration. Ausgeführt wird sie im Betrieb nach dem Deploy.

| Schritt | Inhalt | Rückweg |
|---|---|---|
| 1 | Inventar, CI-Prüfung gegen neue Klartextfelder (`test_crypto_inventar.py`, `scripts/check_klartext_ratchet.py`) | – |
| 2 | Felder: Text- und JSON-Felder bleiben in ihrer Spalte, der Wert wird als Geheimtext mit Kennzeichen gespeichert. Zeichenfelder werden dafür Textspalten (der Geheimtext ist länger als `max_length`, das weiter für Formulare gilt); Eindeutigkeitsregeln, Indizes und `Meta.ordering` auf verschlüsselten Spalten entfallen bzw. werden durch Blind-Indizes ersetzt. Lesen versteht Klartext und Geheimtext, Schreiben verschlüsselt. Suchen und Sortieren im Speicher je Organisation, Gleichheit über Blind-Index. Bestand per Befehl mit `--dry-run` und Zähler | derselbe Befehl mit `--rueckwaerts` schreibt Klartext zurück, bevor ein älterer Stand eingespielt wird |
| 3 | Dateien: Umschlag je Datei (eigener Datenschlüssel, eingepackt mit dem Mandanten- oder, etwa beim Profilbild, dem Personenschlüssel), Auslieferung und Verarbeitung entschlüsseln im Speicher; Bestand per Befehl | Befehl entschlüsselt zurück |
| 4 | Personenbezogene Angaben zusätzlich mit einem Schlüssel je Person, Löschen vernichtet den Schlüssel (Issue #1696, [ADR](adr/20261202-personenschluessel-tresor.md)) | Personenschlüssel bleiben bis zur Löschung erhalten |

Der Schlüsselwechsel (`rotate_encryption`, Abschnitt 5) deckt jedes neu verschlüsselte Feld ab, weil jedes im
Verzeichnis steht.

**Stand Schritt 2 (Dezember 2026):** Die Technik ist da (`mandari/apps/common/feldverschluesselung.py`), die erste
Gruppe von 53 Feldern ist umgestellt: Freitexte in Work (Aufgabenbeschreibung und -kommentare, Kommentare und
Zusammenfassung von Dokumenten, Freigaben, Vorlagen für Dokumente, Beschlüsse und Absagegründe der Fraktionssitzung,
Abwesenheiten, Änderungsanträge, Nachrichten von Benachrichtigungen und Einladungen) und in Session (Begründung und
Beschlussvorschlag eingereichter Anträge, Notizen zu Anwesenheit, Sitzungsgeld, Geräten und Rollen, Einladungstexte,
Umlaufbeschlüsse, Textbausteine, Absetzungsgründe, Erledigungsvermerke). Zweite Gruppe (17 Felder): Titel von Aufgaben,
Dokumenten, Checklistenpunkten, Fraktionssitzungen, Terminen und Terminumfragen, Orte und Videolinks, Titel und Links
der Sitzungsunterlagen, Betreffs von Support-Tickets, Titel von Benachrichtigungen und Redenotizen. Suchen und Sortieren
nach diesen Titeln laufen im Speicher. Namen und Bezeichnungen, nach denen Formulare und Listen in der Datenbank
sortieren (Ordner, Rollen, Dokumentarten, Vorlagen), folgen in einer weiteren Gruppe.

#### Format

```
enc:v1:<art>:<mandant>:<Base64url(Nonce ‖ Geheimtext ‖ Tag)>
```

`art` ist `o` (Organisation) oder `s` (Session-Mandant), `mandant` dessen Kennung. AES-256-GCM mit dem
Mandantenschlüssel; Feld (`app.Modell.feld`) und Mandant gehen als zusätzliche authentifizierte Daten ein, ein
Geheimtext lässt sich also weder in ein anderes Feld noch zu einem anderen Mandanten kopieren. JSON-Felder speichern
denselben Text als JSON-String. Werte ohne Kennzeichen sind Altbestand im Klartext und werden unverändert gelesen.

Grenzen: Das Prüfprotokoll hat bis zur Umstellung alte und neue Werte dieser Felder im Klartext festgehalten; die
Einträge bleiben (die Hash-Kette lässt sich nicht umschreiben) und laufen mit der Frist des Protokolls aus. Neue Einträge
nennen nur, dass sich ein verschlüsseltes Feld geändert hat. Datenmigrationen (`RunPython`) mit historischen Modellen
können diese Felder nicht schreiben (dort fehlt der Weg zum Mandanten); sie gehören in einen Befehl wie
`inhalte_verschluesseln`. Fixtures (`loaddata`) mit Klartext in diesen Feldern werden abgewiesen.

Für Entwickler: `VerschluesseltesTextfeld` (ersetzt `TextField` und, mit `einzeilig=True`, `CharField`) und
`VerschluesseltesJSONFeld`; den Mandanten liefert `get_encryption_organization()` oder die Klasse `Mandantenbezug`
mit `mandanten_pfad`. Eintrag im Verzeichnis mit `_text(…)`. `QuerySet.update()` und `bulk_update()` nehmen keinen
Klartext an (`KlartextSchreibError`); `bulk_update` nach `fuer_massenschreiben()`. Suche im Speicher mit
`treffer_im_speicher()`.

- **Länge:** Ein früheres `CharField` (`einzeilig=True`) nimmt beim Speichern wie zuvor `varchar(n)` höchstens
  `max_length` Zeichen auf (`DataError`, ohne den Wert zu nennen), auch bei `FELDVERSCHLUESSELUNG=aus`. Sonst stünde
  ein längerer Wert in der Textspalte, den der Rückweg auf `varchar(n)` still kürzte.
- **Eindeutigkeit:** `unique_together` auf einem verschlüsselten Feld greift nicht (der Geheimtext ist jedes Mal
  anders). Die Klasse `EindeutigVerschluesselt` mit `eindeutig_verschluesselt = (("organization", "name"),)` ersetzt
  sie: `save()` sperrt die Zeile der Organisation bis zum Ende der Transaktion und weist einen gleichen
  entschlüsselten Wert ab (`IntegrityError` wie zuvor die Datenbank), `validate_unique()` meldet ihn im Formular.
  `bulk_create()` und `update()` prüfen nicht. So bei Rolle, Thema und Ratsfraktion (`tenants.0037`).
- **Admin:** Listen sortieren nicht nach verschlüsselten Spalten (`GeheimtextNichtSortierbarMixin`); der Test
  `test_admin_geheimtext.py` prüft alle Admin-Klassen.

#### Bestand umstellen (Betrieb)

Nach dem Deploy, im Anwendungscontainer:

1. `python manage.py inhalte_verschluesseln --dry-run` – zählt je Feld leer, Klartext, verschlüsselt, ohne Mandant
   und unlesbar. „unlesbar“ muss 0 sein.
2. `python manage.py inhalte_verschluesseln` – verschlüsselt den Klartext seitenweise (eine Transaktion je Seite,
   jederzeit abbrechbar und wiederholbar; eine zwischenzeitliche Änderung der Anwendung gewinnt).
3. Erneut `--dry-run`: „Klartext“ ist überall 0.

Ausgegeben werden nur Anzahlen und Datensatzkennungen. Vor dem Lauf gehört wie immer eine frische Sicherung dazu.

#### Rückweg

Lesen versteht beides, deshalb ist ein Rückweg nur nötig, wenn ein Programmstand **vor** Schritt 2 wieder
eingespielt werden soll:

1. `FELDVERSCHLUESSELUNG=aus` in der Umgebung **aller** Dienste (Anwendung, alle Worker, Migrationsjob, Cron), neu
   starten. Ab jetzt wird Klartext geschrieben.
2. `python manage.py inhalte_verschluesseln --rueckwaerts` (verweigert ohne Schritt 1).
3. `python manage.py inhalte_verschluesseln --dry-run`: „verschl.“ muss überall 0 sein. Sonst schreibt noch ein Dienst
   mit eingeschaltetem Schalter; ihn umstellen und Schritt 2 wiederholen.
4. Älteren Stand einspielen. Die Schema-Migrationen (`work.0110`, `session.0074`, `tenants.0035`) ändern nur den
   Spaltentyp von Zeichen- zu Textspalten; der ältere Stand arbeitet mit Textspalten.
   Ausnahmen mit eigener Sperre: `accounts.0016` (Konto), `session.0078` (Session-Person), `tenants.0036` und
   `session.0079` (Adressen von Einladungen), `tenants.0037` (Organisation, Rollen, Themen, Ratsfraktionen,
   Verwaltungskontakte), `session.0080` (Session-Mandant, Protokolldienst), `session.0081` (Inhalte in Session),
   `session.0082` (Titel in Session) und `session.0083` (Namen der Stammdaten in Session) lassen sich erst
   zurücknehmen, wenn
   Schritt 2 gelaufen ist. `tenants.0037` legt beim Zurücknehmen die Eindeutigkeit von Rollen- und Themennamen und
   Kurznamen der Ratsfraktionen je Organisation wieder als `unique_together` an; die Sperre bricht vorher ab, wenn ein
   Wert doppelt vorkommt (dann zusammenführen oder umbenennen). `session.0081` bis `session.0083` brechen außerdem ab,
   solange ein einzeiliger Wert länger ist als seine frühere Spalte: Der Typwechsel zurück auf `varchar(n)` kürzte ihn still.
   `session.0078` legt neue Spalten für Kontakt- und Bankdaten an, die das
   Zurücknehmen löscht, und der Typwechsel zurück auf `varchar` würde Geheimtext kürzen; beide brechen deshalb ab,
   solange noch verschlüsselte Werte stehen. Bei `FELDVERSCHLUESSELUNG=aus` schreibt die Session-Person Kontakt- und
   Bankdaten wieder mit dem Mandantenschlüssel in die bisherige Ablage, nie im Klartext.

Wer die Migrationen selbst zurücknimmt (`migrate <app> <ältere Nummer>`), macht aus den Textspalten wieder
`varchar(n)`. PostgreSQL kürzt dabei Geheimtext und zu lange Klartexte ohne Fehler. Deshalb endet jede
Verschlüsselungsmigration mit einer Rückweg-Sperre (`apps/common/migration_rueckweg.py`, `rueckweg_sperre`). Sie
bricht ab, solange in einem ihrer Felder noch Geheimtext steht oder ein einzeiliger Wert länger als `max_length` ist.
Genannt werden nur Modell und Feld. Der Test `test_migration_rueckweg.py` prüft, dass keine Migration ohne Sperre
ein Feld umstellt. `tresor.0001` bricht zurück ab, solange der Tresor vergebene Personenschlüssel hält (die Tabelle
zu löschen wäre das Löschen jeder Person). `work.0111` hängt deshalb an `accounts.0015`: Wer den Personenschlüssel
des Kontos zurücknimmt, nimmt vorher die Felder zurück, die mit ihm verschlüsselt sind.

**Stand Schritt 3 (Dezember 2026):** Dateien bekommen einen Umschlag (`mandari/apps/common/dateiverschluesselung.py`).
Erste Gruppe: Anhänge von Aufgaben, Fraktions-TOPs, Support-Tickets und Dokumenten, Unterlagen der
Sitzungsvorbereitung und Briefköpfe.

- Je Datei ein zufälliger Datenschlüssel (256 Bit). Im Datei- bzw. Objektspeicher liegt
  `MANDARI-ENC2\n ‖ Abschnittsgröße ‖ Abschnitte`: der Inhalt in Abschnitten zu 1 MiB, jeder für sich mit
  AES-256-GCM versiegelt (eigene Nonce und Tag); Feld (`app.Modell.feld`), Abschnittsgröße, Nummer und „letzter
  Abschnitt“ sind zusätzliche authentifizierte Daten. Vertauschte, fehlende, angehängte oder veränderte Abschnitte
  fallen beim Lesen auf, ein abgeschnittenes Ende schon beim Öffnen (der letzte Abschnitt ist immer kürzer als ein
  voller, notfalls leer, und wird beim Öffnen gleich geprüft). Der Datenschlüssel steht, eingepackt mit dem Mandantenschlüssel, in der Spalte
  `<feld>_schluessel` neben dem Dateifeld (Migration `work.0112`). Dateien im ersten Format
  (`MANDARI-ENC1\n ‖ AES-256-GCM(Datenschlüssel, Inhalt)`, bis Dezember 2026) bleiben lesbar.
- Ein Wechsel des Mandantenschlüssels packt nur diese Spalte neu ein (sie steht im Verzeichnis wie jedes Binärfeld);
  die Dateien bleiben unverändert.
- Lesen über das Feld (`open("rb")`, `read()`, `chunks()`, `lesen()` für einen eigenen Handle, Auslieferung über
  `attachment_response`) liefert Klartext, auch für Dateien aus der Zeit davor (ohne Kennzeichen). Gelesen wird
  abschnittsweise und mit Sprüngen (`seek`, etwa für den PDF-Leser): Im Speicher liegt höchstens ein Abschnitt, auch
  bei einer großen Sitzungsmappe. Geschrieben wird über eine temporäre Datei (bis 8 MiB im Speicher, darüber auf der
  Platte); `size` ist die Größe des Klartexts.
- Wer am Feld vorbei direkt in den Speicher schreibt (`storage.save`), schreibt Klartext.

Bestand umstellen, nach dem Deploy im Anwendungscontainer: `python manage.py dateien_verschluesseln --dry-run`, dann
ohne `--dry-run`, dann erneut `--dry-run` („Klartext“ 0). Jede Datei wird unter einem neuen Namen geschrieben; der
Datensatz wird nur umgestellt, wenn er noch auf die alte Datei zeigt. Die alte Datei wird erst gelöscht, wenn kein
Datensatz sie mehr nennt. Rückweg wie bei den Feldern: `FELDVERSCHLUESSELUNG=aus` für alle Dienste, dann
`dateien_verschluesseln --rueckwaerts`, Trockenlauf prüfen – **erst danach** die Migration `work.0112` zurücknehmen
(sie löscht die Spalten mit den Datenschlüsseln; ihre Rückweg-Sperre bricht ab, solange dort noch ein Schlüssel
steht). Eine Sicherung des Dateispeichers vor dem Lauf gehört dazu.

Ob eine Datei verschlüsselt ist, entscheidet die Schlüsselspalte, nicht der Dateianfang: Ist ein Datenschlüssel
gesetzt, muss die Datei dazu passen, sonst wird sie nicht ausgeliefert (404) und der Befehl meldet sie als Fehler. Wer
im Speicher eine Datei durch eigenen Klartext ersetzt, kann sie so nicht als echt ausliefern lassen. Dateien im ersten
Format werden zum Lesen noch ganz in den Speicher geladen; `dateien_verschluesseln` schreibt nur das neue Format.

**Dateien in Session** (`session.0084`, Entscheidung 4 vom 05.12.2026): Verschlüsselt wird der Inhalt
(`SessionFileBlob.file`), den das Speicherkonzept (#226) je Mandant nur einmal ablegt, unter einem Zufallsnamen
(der Dateiname einer Anlage ist selbst Inhalt und steht verschlüsselt in der Datenbank). Die Anlage
(`SessionFile.file`) nennt nur den Speichernamen ihres aktuellen Inhalts und liest und schreibt über ihn
(`InhaltsverweisFeld`, `mandari/apps/session/dateiverweis.py`): Download, OParl, Fassungen, Suche und Sitzungsmappe
bekommen Klartext, ohne den Inhalt zu kennen; `SessionFile(file=…)` legt den Inhalt dedupliziert und verschlüsselt ab.
Die Prüfsumme (`sha256`) gilt dem Klartext; dedupliziert wird wie bisher je Mandant. Eigene verschlüsselte Dateien
haben die Sitzungsmappen (`pdf_file`, `zip_file`; sie enthalten ggf. nichtöffentliche Inhalte) und die vorab
hochgeladenen Anlagen der Einreichung. Die Datenschutz-Löschung eines Inhalts löscht Datei und Datenschlüssel.
`dateien_verschluesseln` erfasst vorher Anlagen aus der Zeit vor der Versionierung (Datei ohne Inhalt) als Fassung
und zieht die Anlagen mit, wenn ihr Inhalt einen neuen Namen bekommt; ebenso auf dem Rückweg, damit ein älterer
Programmstand die Datei der Anlage direkt lesen kann. Die Migration `session.0084` geht erst zurück, wenn kein
Datenschlüssel mehr gesetzt ist (Rückweg-Sperre). Damit steht kein Inhaltsfeld mehr in der offenen Liste.

**Logos der Work-Organisationen** (`tenants.0038`): Sie erscheinen nur in Work, also nur für Mitglieder, und liegen
deshalb verschlüsselt wie die Anhänge (`VerschluesseltesBildfeld`, Spalte `logo_schluessel`). Ausgeliefert werden
sie über `/work/<organisation>/logo/` (`work:organization_logo`): nur an Mitglieder, auch an Gäste und
Mitgliedschaften im Auslauf, nur wenn der Inhalt an der Signatur ein Rasterbild ist, mit `Cache-Control: private`.
Die Adresse (`Organization.logo_url`) wechselt mit jedem Hochladen. Die Einladungsseite (noch kein Mitglied) bettet
das Logo als `data:`-Adresse ein; Briefkopf-Export (PDF, DOCX) liest es über das Feld. Unter `/media/` sind
`organizations/logos/` geschützt, auch für Altbestand im Klartext vor `dateien_verschluesseln`. Ein ersetztes Logo
wird erst gelöscht, wenn das neue samt Schlüssel gespeichert ist. Logos der Parteien
(`tenants.PartyGroup`) gehören zur Plattform und bleiben unverschlüsselt, ebenso das öffentlich gezeigte Logo des
Session-Mandanten (Grund „Öffentlich“).

`save(update_fields=[…])` mit einer neuen Datei in einem verschlüsselten Dateifeld, aber ohne dessen Spalte
`<feld>_schluessel`, bricht mit einem Fehler ab, bevor etwas geschrieben wird (ein unverändertes Feld in der Liste,
etwa aus `update_or_create`, ist harmlos): Sonst stünde die neue Datei ohne ihren Datenschlüssel in der
Datenbank und wäre verloren. Wer eine Datei über das Feld löscht oder ihren Namen leert („Löschen“-Haken im
Formular), leert beim Speichern auch die Schlüsselspalte; die Rückweg-Sperre zählt nur Zeilen mit Datei.
`dateien_verschluesseln` hält neue Dateinamen in der Länge der Spalte und lässt eine Zeile, die die Datenbank abweist,
unverändert (als Fehler gemeldet, die übrigen laufen weiter).

### 1.3 Schnittstelle für Suche und KI

Funktionen, die Inhalte auswerten (Suche über eigene Inhalte #1698, KI), arbeiten auf dem Server mit
entschlüsselten Werten, **nur im Speicher**. Sie speichern nichts im Klartext und protokollieren keine Inhalte.

- **Lesen:** Verschlüsselte Felder liefern am Modell, in `values()` und `values_list()` den Klartext (die
  transparent verschlüsselten Felder aus Schritt 2 ohne Änderung am lesenden Code). Abfragen mit `filter(…__icontains=…)` oder `order_by()` auf
  verschlüsselten Feldern sind nicht möglich; gefiltert und sortiert wird nach dem Laden je Organisation.
- **Abgeleitete Daten ablegen** (etwa ein Suchindex): als Binärwert, verschlüsselt mit dem Mandantenschlüssel über
  `TenantEncryption(organisation).encrypt_bytes()` und `decrypt_bytes()` (`apps/common/encryption.py`), Feld im
  Verzeichnis `crypto_registry.py` eintragen.
- **Gleichheit ohne Klartext** (Blind-Index): HMAC-SHA-256 über den normalisierten Wert mit einem Schlüssel, der
  zweckgebunden aus dem Mandantenschlüssel abgeleitet wird
  (`apps.common.feldverschluesselung.blind_index(mandant, wert, zweck=…)`). Ein Blind-Index verrät, welche Werte
  gleich sind, sonst nichts; er taugt nicht für Teilworte oder Sortierung.
- **Blind-Index ohne Mandanten** (Issue #1696): Die Adresse eines Kontos ist mit dem Personenschlüssel verschlüsselt;
  Anmeldung, Einladungen und Suche nach Adresse laufen über `accounts.User.email_index`
  (`User.objects.email_index(adresse)`, `mit_email()`, `find_by_email()`), HMAC-SHA-256 der klein geschriebenen
  Adresse mit einem zufälligen Schlüssel je Zweck (`common.Indexschluessel`, mit dem Hauptschlüssel eingepackt,
  `blind_index_plattform()`). Ein Wechsel des Hauptschlüssels packt ihn nur neu ein; die Indizes bleiben gültig.
  Namen und Adressen werden im Speicher sortiert (`sortiert(objekte, "user__last_name", …)`).
  Grenze: Nach dem Löschen eines Kontos bleiben `email_index` (in den Sicherungen bis zu deren Frist) und der
  Indexschlüssel bestehen. Die Adresse ist dann nicht mehr lesbar; wer Hauptschlüssel und Sicherung hat, könnte
  aber eine vermutete Adresse daran prüfen.
- **Geräte für Push-Mitteilungen** (Issue #1987, `work.PushGeraet`): Adresse beim Pushdienst, Schlüssel des Browsers und
  Gerätename mit dem Personenschlüssel. Die Kennung des Geräts ist der gekürzte Blind-Index der Adresse
  (`blind_index_plattform`, Zweck `push.ziel`). Der Inhalt einer Mitteilung ist nach RFC 8291 für das Gerät verschlüsselt
  (ECDH auf P-256, HKDF, AES-128-GCM; Bibliothek `http-ece`). Das Schlüsselpaar, mit dem sich die Installation beim
  Pushdienst ausweist (VAPID, RFC 8292), entsteht zufällig beim ersten Gebrauch und liegt mit dem
  Hauptschlüssel eingepackt in der Datenbank (`common.Indexschluessel`, Zweck `push.vapid`).
- **Session-Person** (Issue #1696): Adresse, Telefon, Anschrift und Bankverbindung mit dem Personenschlüssel
  (`telefon`, `anschrift`, `kontoinhaber`, `iban`, `bic`; die binäre Altablage `*_encrypted` zieht
  `inhalte_verschluesseln` um). Namen, Titel und Anrede mit dem Mandantenschlüssel: Sie bleiben nach dem
  Löschlauf für ausgeschiedene Personen lesbar, weil Niederschriften und Abrechnungen sie aufbewahren.
- **Bürgerdaten in Insight** (Issue #1696): Kontaktanfragen (Name, Adresse, Organisation, Nachricht, interne
  Notizen, IP-Adresse, Browser) und Beschluss-Abos (Adresse) haben je Datensatz einen eigenen Personenschlüssel im
  Tresor (`person=SELBST`, Migration `insight_core.0080`). Wird eine Anfrage oder ein Abo gelöscht, auch als
  Kaskade mit dem Tagesordnungspunkt, wird sein Schlüssel vernichtet (Anlass „Bürgerdaten gelöscht“). Ein Abo wird
  über den Blind-Index `email_index` der klein geschriebenen Adresse wiedergefunden, eindeutig je
  Tagesordnungspunkt. Für den Bestand trägt `inhalte_verschluesseln` ihn nach; bis dahin vergleicht das Eintragen
  die wenigen Abos ohne Index nach dem Entschlüsseln. Die Admin-Suche der Kontaktanfragen vergleicht im Speicher.
  Alle Inhaber eines Personenschlüssels stehen in einer Liste (`apps/tresor/dienst.py`, `INHABER`); sonst würde
  ihr Schlüssel beim Löschen nicht vernichtet und nach einer Wiederherstellung des Tresors nicht als vergeben erkannt.
  Ein Test prüft jedes Modell mit `PersonenschluesselFeld`. Eine Adresse, deren Schlüssel gerade nicht zu haben ist,
  bekommt keine Statusmail (Warnung im Log) und behält beim Speichern ihren Index.
- **Einladungen** (Work und Session): Die Adresse ist mit dem Mandantenschlüssel verschlüsselt. Gesucht wird nur
  unter den offenen Einladungen, und das nach dem Entschlüsseln (`mit_adresse(queryset, adresse)`, ohne Rand und
  Schreibweise). Es sind wenige Zeilen, deshalb gibt es keinen zusätzlichen Index; ein nicht lesbarer
  Mandantenschlüssel bricht die Suche ab, statt eine Einladung zu übergehen (verwaiste Konten bleiben dann stehen).
- **Die Organisation selbst** (`tenants.Organization`) verschlüsselt ihre Inhalte mit dem eigenen Schlüssel
  (`paths=(SELF,)`): Beschreibung, Kontakt, Anschrift, Website, Absender und Zugang des eigenen Mailservers, eigene
  KI-Anbindung, Einstellungen. Der Name bleibt Klartext (Kundenname für Betrieb und Abrechnung). Eine neue
  Organisation bekommt ihren Schlüssel schon beim Anlegen (`Organization.save()`), damit diese Felder beim ersten
  Speichern verschlüsselt werden können. Folge für das Löschen per Schlüssel (#1697): Wer den Schlüssel einer
  Organisation vernichtet, muss auch ihre Zeile löschen oder leeren. Sonst scheitert jedes Laden der Organisation
  an ihren eigenen Feldern. Dasselbe gilt für den **Session-Mandanten** (`session.SessionTenant`): Kurzname,
  Beschreibung, Kontakt, Anschrift, Website, Lizenz der offenen Daten, Bezeichnung der Vorlagennummer, Fundstelle
  der Hybridregel und Einstellungen; Name und Slug bleiben Klartext (Kennung in Adressen und OParl). Mit dem
  Mandantenschlüssel verschlüsselt sind auch die Adresse des Protokolldienstes und die Nutzdaten seiner Meldungen,
  solange sie auf die Zustellung warten.
- **Inhalte in Session** (`session.0081`): Sachverhalt, Beschlussvorschlag und finanzielle Auswirkungen der
  Vorlagen und ihrer Fassungen, Beschlusstexte, Protokollvermerke und Umsetzungsangaben der Tagesordnungspunkte,
  Ort, Anschrift und Zugang der Sitzungen, Standardort und Turnus der Gremien, Ortsrecht der Körperschaft. Das gilt
  auch für öffentliche Vorlagen und Sitzungen: Öffentlich oder nicht entscheidet in Session ein Schalter je Zeile,
  nicht die Spalte, und die öffentliche Kopie liegt ohnehin im RIS-Bestand (bewusst Klartext, Abschnitt 1). Gesucht
  wird mit `treffer_im_speicher` unter den schon eingegrenzten Zeilen (Mandant, Rechte, Filter); Aktenzeichen und
  Beschlussnummer bleiben Kennungen im Klartext.
- **Titel in Session** (`session.0082`): Name der Sitzung, Betreff von Tagesordnungspunkt, Vorlage und Fassung. Ein
  nichtöffentlicher Betreff verrät oft schon den Inhalt (Personal-, Grundstücks- und Vergabesachen). Listen
  sortieren nach Datum, Nummer und Position, nie nach dem Titel; gesucht wird im Speicher. Wo eine Suche über
  viele Mandanten läuft (Leitstelle), entschlüsselt `treffer_im_speicher(…, grenze=…)` in der Reihenfolge der
  Liste und hört nach so vielen Treffern auf, wie die Liste zeigt. Ohne serverseitige Cursor (hinter PgBouncer)
  überträgt die Datenbank die eingegrenzten Kandidaten trotzdem vollständig. Die Vorlagenart von Fassung und Mitzeichnungsregel ist
  kein Inhalt, sondern ein Schlüssel aus denselben festen Auswahlwerten wie bei der Vorlage (`VORLAGENARTEN`).
- **Namen der Stammdaten in Session** (`session.0083`): Name und Kurzname von Körperschaft und Gremium, Name von
  Wahlperiode, Nummernkreis und Standard-TOP. Auch ein Gremienname kann den Inhalt verraten (Arbeitskreise,
  Findungs- und Personalkommissionen). `Meta.ordering` sortiert nach Anlage statt nach Namen; Auswahlfelder und
  Übersichten sortieren nach dem Laden (`sortiert()`, `auswahl_sortieren()`, für Körperschaften
  `body_service.rangfolge()`: Standard zuerst, dann nach Namen). Der Slug der Körperschaft bleibt Kennung im
  Klartext (Adresse der Seite).
- **Suche im Speicher:** `treffer_im_speicher(queryset, suchtext, *felder)` liefert die Kennungen der Zeilen eines
  schon eingegrenzten Querysets, deren entschlüsselte Felder den Suchtext enthalten. Gemessen (lokal, Beschlüsse mit
  rund 2.000 Zeichen Text): rund 0,1 ms je Zeile, also 0,2 s bei 2.000 und 1 s bei 10.000 Beschlüssen. Ohne Anmeldung
  (öffentliche Beschlüsse und Fraktionsprotokolle in Insight) ist sie deshalb je IP-Adresse gedrosselt
  (`INSIGHT_SEARCH_PER_IP_MINUTE`, Vorgabe 20 je Minute); darüber sucht Insight nur noch nach der Beschlussnummer
  bzw. findet keine Protokolle und sagt das.
- **Mandanten anlegen:** Organisation und Session-Mandant verschlüsseln eigene Felder mit dem eigenen Schlüssel. Ihn
  legt `save()` an und ebenso `bulk_create()` (`MandantenManager`); `bulk_create()` mit `update_conflicts` oder
  `ignore_conflicts` wird abgewiesen, weil die bestehende Zeile ihren Schlüssel behielte; `post_save` (etwa die
  Standardrollen) läuft bei `bulk_create()` wie immer nicht. Frühere URL- und E-Mail-Felder behalten im
  Formular `forms.URLField` (ergänzt `https://`) bzw. `forms.EmailField`.
- **Nach einem Wechsel des Mandantenschlüssels** sind Blind-Indizes und abgeleitete Indizes mit dem alten
  Schlüssel nicht mehr passend. Sie müssen sich aus den Inhalten neu aufbauen lassen; `rotate_encryption` sendet
  je Mandant das Signal `apps.common.feldverschluesselung.mandantenschluessel_gewechselt` (`sender` ist das
  Mandantenmodell, `mandant_pk` die Kennung), nach dem neuen Schlüssel und nach dem Abschluss.

## 2. Eingesetzte Verfahren

### 2.1 Feldverschlüsselung

| Eigenschaft | Umsetzung |
|---|---|
| Verfahren | **AES-256-GCM** (`cryptography`, `AESGCM`) |
| Schlüssellänge | 256 Bit |
| Nonce | 96 Bit aus `os.urandom`, je Vorgang neu, dem Geheimtext vorangestellt |
| Authentizität | GCM-Authentifizierungs-Tag, 128 Bit |

**Abgleich TR-02102-1:** AES mit 256 Bit im GCM-Betrieb ist empfohlen. Die
Nonce-Länge von 96 Bit entspricht der Vorgabe, die Erzeugung aus einer
kryptografisch sicheren Quelle ebenfalls. Die Kombination aus Verschlüsselung
und Authentizität in einem Schritt (AEAD) ist die empfohlene Bauweise.
**Konform, kein Anpassungsbedarf.**

### 2.2 Transportverschlüsselung

Gemessen am Produktivsystem am 16.09.2026:

| TLS-Version | Verhalten |
|---|---|
| TLS 1.3 | akzeptiert |
| TLS 1.2 | akzeptiert |
| TLS 1.1 | abgewiesen |
| TLS 1.0 | abgewiesen |

Ausgehandelt wird `TLS_AES_128_GCM_SHA256` über TLS 1.3, Zertifikatsprüfung
fehlerfrei. HSTS ist mit einem Jahr und `includeSubDomains` gesetzt; die
Aufnahme in die Preload-Liste ist bewusst nicht erfolgt, weil sie schwer
rückgängig zu machen ist.

**Abgleich TR-02102-2:** TLS 1.2 als Mindestversion, TLS 1.3 bevorzugt, alte
Versionen abgewiesen — entspricht der Empfehlung. **Konform.**

**Schlüsselaustausch**, gemessen am 13.12.2026: Das Produktivsystem bietet unter TLS 1.3 den hybriden
Schlüsselaustausch **X25519MLKEM768** an (X25519 zusammen mit ML-KEM-768, FIPS 203). Mitgeschnittener Verkehr bleibt
damit auch dann vertraulich, wenn ein Quantenrechner X25519 bricht. Bewertung, Messung der ausgehenden Verbindungen
und die tägliche Prüfung stehen in Abschnitt 9.

### 2.3 Passwörter

| Eigenschaft | Umsetzung |
|---|---|
| Verfahren | **Argon2id** (`apps/accounts/hashers.py`, seit 0.15.2) |
| Parameter | 19 MiB Arbeitsspeicher, zwei Durchläufe, ein Faden (Empfehlung von OWASP) |
| Salt | je Passwort, von Django erzeugt |
| Mindestlänge | 12 Zeichen |

Argon2id bindet je Versuch neben Rechenzeit auch Arbeitsspeicher. Grafikkarten und Spezialhardware raten gestohlene
Hashes deshalb um Größenordnungen langsamer als bei PBKDF2. BSI TR-02102-1 empfiehlt Argon2id für das Speichern von
Passwörtern. **Konform.**

Ältere Hashes (PBKDF2-HMAC-SHA256 mit 1.200.000 Iterationen, bis 0.15.1 das Verfahren) bleiben prüfbar und werden
bei der nächsten erfolgreichen Anmeldung ersetzt, ohne Migration und ohne Zurücksetzen. Wer sich seither nicht
angemeldet hat, hat noch einen PBKDF2-Hash; auch der ist ein zugelassenes Verfahren. Einzelheiten:
`docs/ACCOUNT_SECURITY.md`.

### 2.4 Zufallszahlen

Geheimnisse, Einladungs- und Prüf-Token stammen aus `secrets` (`token_urlsafe`,
`token_hex`, `token_bytes`), Schlüssel und Nonces aus `os.urandom`, Kennungen aus
`uuid4`. Ausnahme sind die Kennungen des öffentlichen RIS-Bestands: Sie sind bewusst reproduzierbar
(`uuid5` aus der öffentlichen URI des Objekts) und schützen nichts. Eine Prüfung des gesamten Anwendungscodes ergab **keine einzige
Verwendung des `random`-Moduls** für sicherheitsrelevante Zwecke. **Konform.**

## 3. Schlüsselhierarchie

```
ENCRYPTION_MASTER_KEY          (32 Byte, aus der Umgebung, nie in der Datenbank)
        │
        ├── verschlüsselt ──► Mandantenschlüssel je Organisation und Session-Mandant
        │                     (in der Datenbank, mit vorangestellter Nonce)
        │                           └──► Feldinhalte, Zugangsdaten der Organisation
        │
        ├── verschlüsselt ──► plattformweite Zugangsdaten (Systemeinstellungen, KI-Anbieter)
        │
        ├── verschlüsselt ──► Personenschlüssel je Person (nur im Schlüsseltresor, eigener Server)
        │                           └──► personenbezogene Angaben (Telefon, Abwesenheitsgründe, …)
        │
        └── abgeleitet ────► 2FA-Schlüssel ──► TOTP-Geheimnisse, Backup-Codes
```

**Personenschlüssel (Issue #1696, [ADR](adr/20261202-personenschluessel-tresor.md)):** zufällig je Person (Konto
oder in Session erfasste Person), eingepackt mit dem Hauptschlüssel, gespeichert **nur** im Schlüsseltresor
(`apps/tresor`, eigene Datenbank `TRESOR_DATABASE_URL`). Die Hauptdatenbank kennt nur die Kennung (am Konto bzw. an
der Person, `personenschluessel`, und im Geheimtext `enc:v1:p:<kennung>:…`). Löschen der Person vernichtet den
Schlüssel (nach dem erfolgreichen Ende der Transaktion, protokolliert im Tresor und im Sicherheitsprotokoll); ab dann
sind ihre Angaben auch in jeder Sicherung der Hauptdatenbank unlesbar. Bei Session-Personen vernichtet der Löschlauf
nach Fristende den Schlüssel, der Name bleibt (Niederschriften, Beschlüsse). Erstes umgestelltes Bündel: Telefon des
Kontos, Abwesenheitsgründe, Änderungsanträge zu den eigenen Daten, Einwilligungsnachweis der Session-Person
(`KeyKind.PERSON` im Verzeichnis). Ein Wechsel des Hauptschlüssels packt die Personenschlüssel neu ein; die
Personenschlüssel selbst wechseln nicht. Betrieb, Sicherung und Wiederherstellung: `docs/BACKUP.md`, Abschnitt
„Schlüsseltresor“.

Der 2FA-Schlüssel wird nicht gespeichert, sondern zweckgebunden aus dem Hauptschlüssel
abgeleitet. Er wechselt deshalb mit dem Hauptschlüssel. Es gibt zwei Formate, gelesen
werden immer beide:

- **AES-256-GCM** (ab 0.16, Issue #1924): Schlüssel per HKDF-SHA256 aus den Bytes des
  Hauptschlüssels, Wert mit dem Kennzeichen `2fa:v2:`, gebunden an seinen Zweck
  (zusätzliche authentifizierte Daten).
- **Fernet** (bis 0.15): AES-128-CBC mit HMAC-SHA256, Schlüssel per SHA-256 mit festem
  Kontext aus dem Text des Hauptschlüssels.

Welches Format geschrieben wird, sagt `TWO_FACTOR_AES256`. In 0.16 ist der Schalter
standardmäßig aus, weil 0.15 das neue Format nicht liest: Wer ihn einschaltet, kann
nicht mehr auf 0.15 zurück. Die Vorversion sperrt Konten mit zweitem Faktor im neuen
Format aus und überschreibt Werte, die sie nicht lesen kann. Ablauf:
0.16 ausrollen → stabil → `TWO_FACTOR_AES256=true` setzen und die Container neu
erzeugen → `python manage.py rotate_encryption --master-only` schreibt alle Werte um
(ohne den Lauf geschieht das je Konto beim nächsten Einsatz des zweiten Faktors) →
`rotate_encryption --dry-run` nennt in der Zeile „Zweiter Faktor“ das Format
AES-256-GCM und zeigt keinen Wert mehr unter „alter Schlüssel“. Steht dort Fernet,
ist der Schalter im Container nicht angekommen. Ein Wert, der einmal mit
AES-256-GCM steht, bleibt dabei, auch bei einem späteren Wechsel des
Hauptschlüssels ohne Schalter. Ab 0.17 ist AES-256-GCM der Standard.

Der Hauptschlüssel liegt ausschließlich in der Umgebung der Container, die ihn brauchen
(Anwendung, die Worker `worker`, `worker-heavy` und `worker-live` und der Migrationsjob; Quelle ist die `.env` beziehungsweise das
Kubernetes-Secret) und wird **nie** persistiert. Mit `deploy/geheimnisse` liegt auch die Quelle verschlüsselt, und die
Anwendung liest den Schlüssel aus einer Datei im Arbeitsspeicher (DEPLOYMENT.md, „Geheimnisse verschlüsselt ablegen“). Die
Mandantenschlüssel liegen verschlüsselt in der Datenbank. Daraus folgt: Eine
Kopie der Datenbank allein — etwa ein entwendetes Backup — gibt keine
verschlüsselten Inhalte preis.

Die Trennung je Mandant bedeutet außerdem, dass ein kompromittierter
Mandantenschlüssel nicht die Daten anderer Organisationen betrifft.

## 4. Lebenszyklus der Schlüssel

| Phase | Umsetzung |
|---|---|
| Erzeugung Hauptschlüssel | Einmalig beim Aufsetzen, `secrets.token_bytes(32)`, Base64 |
| Erzeugung Mandantenschlüssel | Automatisch beim Anlegen einer Organisation |
| Aufbewahrung | Hauptschlüssel in der Umgebung, getrennt vom Server gesichert |
| Wechsel | `manage.py rotate_encryption` — Hauptschlüssel-Ebene und Mandantenschlüssel getrennt oder gemeinsam, ohne Ausfallzeit; Ablauf in Abschnitt 5 |
| Vernichtung | Mit dem Löschen der Organisation entfällt der Mandantenschlüssel im laufenden Bestand; ein vorheriger Mandantenschlüssel wird mit dem Abschluss eines Wechsels gelöscht. Sicherungen der Hauptdatenbank enthalten ihn bis zum Ablauf ihrer Frist ([DATENSCHUTZ.md](DATENSCHUTZ.md), Abschnitt 3.6); nur Personenschlüssel liegen allein im Tresor |

## 5. Schlüsselwechsel (Routine und Notfall)

### 5.1 Welche Schlüssel es gibt

| Schlüssel | Liegt in | Schützt | Wechsel |
|---|---|---|---|
| Hauptschlüssel `ENCRYPTION_MASTER_KEY` | Umgebung des Anwendungscontainers | Mandantenschlüssel, plattformweite Zugangsdaten, mittelbar den zweiten Faktor | neuer Wert in der Umgebung, danach `rotate_encryption --master-only` (5.3) |
| 2FA-Schlüssel | nirgends, wird aus dem Hauptschlüssel abgeleitet | TOTP-Geheimnisse, Backup-Codes | wechselt mit dem Hauptschlüssel |
| Mandantenschlüssel | Datenbank, mit dem Hauptschlüssel eingepackt | alle verschlüsselten Inhalte einer Organisation bzw. eines Session-Mandanten, SMTP-Passwort und KI-Schlüssel der Organisation | `rotate_encryption`, nach einem Neustart `rotate_encryption --finalize` (5.4) |

Welches Feld mit welchem Schlüssel verschlüsselt ist, steht an genau einer Stelle: im
Verzeichnis `mandari/apps/common/crypto_registry.py`. Der Befehl arbeitet ausschließlich
damit. Ein Test schlägt fehl, sobald ein Binärfeld oder ein verschlüsseltes Textfeld dort
weder eingetragen noch begründet als unverschlüsselt aufgeführt ist. Wer ein neues
verschlüsseltes Feld anlegt, trägt es mit seiner Schlüsselart ein.

`SECRET_KEY` ist kein Schlüssel für gespeicherte Inhalte. Er signiert Sitzungen und
Links; ein Wechsel meldet alle Konten ab und macht versandte Einladungs- und
Rückmeldelinks ungültig, gespeicherte Daten bleiben unberührt.

### 5.2 So funktioniert der Wechsel

- **Zwei Schlüssel im Übergang.** Während eines Wechsels gelten alter und neuer
  Schlüssel nebeneinander: gelesen wird mit beiden, geschrieben nur mit dem neuen. Für den
  Hauptschlüssel steht der alte in `ENCRYPTION_MASTER_KEY_PREVIOUS`, für einen
  Mandantenschlüssel in der Datenbank neben dem neuen. Die Anwendung läuft währenddessen
  ohne Unterbrechung weiter. Möglich ist das, weil AES-GCM und Fernet authentifiziert
  sind: Ein falscher Schlüssel schlägt sauber fehl, der passende wird ausprobiert.
- **Erst prüfen, dann ändern.** Jeder Lauf beginnt mit einer Bestandsaufnahme. Findet sie
  Werte, die sich mit keinem der Schlüssel lesen lassen, bricht er ab, bevor irgendetwas
  geändert ist, und nennt Feld und Datensatzkennung.
- **Transaktional.** Die Hauptschlüssel-Ebene (eingepackte Mandantenschlüssel,
  Zugangsdaten, zweiter Faktor) wird in einer einzigen Transaktion umgeschrieben. Ein
  neuer Mandantenschlüssel entsteht in einer Transaktion zusammen mit dem Umschlüsseln
  aller Inhalte dieses Mandanten. Scheitert etwas, bleibt die betroffene Einheit
  vollständig im alten Zustand.
- **Fortsetzbar.** Was schon mit dem aktuellen Schlüssel lesbar ist, wird übersprungen;
  Mandanten mit begonnenem Wechsel erhalten keinen weiteren neuen Schlüssel. Nach einem
  Abbruch wird derselbe Befehl einfach wiederholt.
- **Speicherschonend.** Die Datensätze werden seitenweise gelesen, nicht vollständig
  geladen; Dokumentinhalte und Editor-Zustände, die mit eingebetteten Bildern mehrere MB
  groß sein können, in kleineren Seiten.
- **Keine Werte in der Ausgabe.** Ausgegeben und protokolliert werden nur Anzahlen und
  Datensatzkennungen.
- **`--dry-run`** zeigt vorab je Feld, wie viele Werte mit welchem Schlüssel verschlüsselt
  sind und was ein Lauf tun würde. Er ändert nichts.

Die Befehle laufen im Anwendungscontainer (`python manage.py …`). Vor jedem Wechsel
gehört eine frische Datenbanksicherung dazu.

### 5.3 Routine: Hauptschlüssel wechseln

1. Bestandsaufnahme: `python manage.py rotate_encryption --dry-run`. Die Spalte
   „unlesbar“ muss überall 0 zeigen.
2. Neuen Schlüssel erzeugen und getrennt vom Server sicher hinterlegen:
   `python -c "import base64, secrets; print(base64.b64encode(secrets.token_bytes(32)).decode())"`
3. In der Umgebung aller Dienste, die `ENCRYPTION_MASTER_KEY` erhalten (Anwendung, Worker,
   Migrationsjob), den neuen Schlüssel eintragen und den
   bisherigen in `ENCRYPTION_MASTER_KEY_PREVIOUS`. Dienste neu starten. Ab jetzt wird mit
   dem neuen Schlüssel geschrieben, alles Bisherige bleibt lesbar.
   - Docker Compose: beide Variablen in der `.env`; liegen die Geheimnisse verschlüsselt
     (`deploy/geheimnisse`), danach `sudo deploy/geheimnisse/geheimnisse.sh einrichten`. Wer eine eigene Compose-Datei
     betreibt, muss `ENCRYPTION_MASTER_KEY_PREVIOUS` dort ebenfalls an die Dienste
     weiterreichen.
   - Helm: `secrets.encryptionKey` (neu) und `secrets.encryptionKeyPrevious` (bisher);
     bei einem eigenen Secret den Eintrag `encryption-key-previous` ergänzen.
4. `python manage.py rotate_encryption --master-only`. Das dauert Sekunden. Die Prüfung
   am Ende muss „Werte mit vorherigem Hauptschlüssel: 0“ melden.
5. `ENCRYPTION_MASTER_KEY_PREVIOUS` leeren und die Dienste erneut neu starten.
6. Den alten Schlüssel so lange getrennt aufbewahren, wie Datenbanksicherungen aus der
   Zeit davor existieren – nur mit ihm lassen sie sich wiederherstellen.

### 5.4 Routine: Mandantenschlüssel wechseln

1. `python manage.py rotate_encryption --dry-run`
2. `python manage.py rotate_encryption` – erzeugt je Mandant einen neuen Schlüssel und
   verschlüsselt alle Inhalte neu. Der bisherige Schlüssel bleibt vorerst zum Lesen
   erhalten.
3. Anwendung neu starten. Danach schreibt keine Instanz mehr mit einem Schlüssel, den sie
   vor dem Wechsel geladen hat. (Entpackte Mandantenschlüssel hält ein Prozess höchstens 60 Sekunden; der
   Neustart bleibt trotzdem Pflicht.)
4. `python manage.py rotate_encryption --finalize` – verschlüsselt Nachzügler neu und
   löscht die bisherigen Mandantenschlüssel. Die Prüfung am Ende muss für beide
   Schlüsselarten 0 melden.

Mit `--tenant-type organization` oder `--tenant-type session` lässt sich der Wechsel auf
Organisationen (Work) oder Session-Mandanten beschränken.

Beide Wechsel lassen sich verbinden: Umgebung wie in 5.3 umstellen und neu starten, dann
`rotate_encryption` (statt `--master-only`), neu starten, `rotate_encryption --finalize`,
`ENCRYPTION_MASTER_KEY_PREVIOUS` leeren, neu starten.

### 5.5 Notfall: Hauptschlüssel bekannt geworden

Ein bekannt gewordener Hauptschlüssel wird in zwei Stufen ersetzt.

1. **Sofort (Minuten):** Schritte 2 bis 5 aus 5.3. Danach öffnet der alte Hauptschlüssel
   die aktuelle Datenbank nicht mehr.
2. **Noch am selben Tag:** zusätzlich die Mandantenschlüssel wechseln (5.4). Jede
   Sicherung aus der Zeit vor dem Wechsel enthält die Mandantenschlüssel, eingepackt mit
   dem alten Hauptschlüssel. Erst neue Mandantenschlüssel schützen auch künftige Inhalte
   vollständig.

Außerdem:

- **Geheimnisse selbst erneuern.** Ein Schlüsselwechsel verschlüsselt dieselben Werte neu,
  er ändert sie nicht. Ist auch die Datenbank oder eine Sicherung in falsche Hände geraten,
  gelten SMTP-Passwörter und KI-Schlüssel als bekannt
  und werden beim jeweiligen Anbieter erneuert. Konten richten ihren zweiten Faktor neu
  ein (`python manage.py reset_two_factor <E-Mail> --reason "…"`).
- **`SECRET_KEY` wechseln**, wenn er am selben Ort lag wie der Hauptschlüssel, etwa in
  derselben `.env`.
- **Sicherungen einordnen.** Sicherungen aus der Zeit vor dem Wechsel bleiben mit dem
  alten Schlüssel lesbar. Ob sie bis zum Ende der Aufbewahrungsfrist bleiben oder
  vorzeitig gelöscht werden, ist eine Abwägung zwischen Wiederherstellbarkeit und Schutz.

### 5.6 Wenn etwas schiefgeht

- **Abbruch auf der Hauptschlüssel-Ebene:** Es wurde nichts gespeichert. Befehl
  wiederholen oder, falls nötig, die Umgebung auf den alten Schlüssel zurückstellen.
- **Abbruch bei den Mandantenschlüsseln:** Bereits umgestellte Mandanten bleiben
  umgestellt, der betroffene vollständig beim alten Schlüssel. Alles bleibt lesbar,
  solange beide Hauptschlüssel gesetzt sind. **Die Umgebung dann nicht zurückstellen**,
  sondern den Befehl wiederholen – er setzt fort.
- **Unlesbare Werte:** Der Lauf bricht vor jeder Änderung ab und nennt Feld und
  Datensatzkennung. Meist fehlt ein alter Schlüssel. Nur wenn Werte nachweislich verloren
  sind, lässt `--ignore-unreadable` sie unverändert und stellt den Rest um.
- **Feld ohne festgelegte Schlüsselart:** Ein vorgesehenes Feld enthält Werte, ist im
  Verzeichnis aber noch keiner Schlüsselart zugeordnet. Der Lauf bricht ab; zuerst den
  Eintrag ergänzen.

### 5.7 Datenbank von einem anderen Server übernehmen

Soll eine Kopie unter eigenem Hauptschlüssel weiterlaufen (etwa als Testsystem), wird der
eigene `ENCRYPTION_MASTER_KEY` gesetzt und der Hauptschlüssel des Quellsystems dem Befehl
über die Umgebungsvariable `OLD_MASTER_KEY` mitgegeben: erst `rotate_encryption`, dann
`rotate_encryption --finalize`, beide mit `OLD_MASTER_KEY`. Danach enthält die Kopie
weder Hauptschlüssel- noch Mandantenschlüssel-Material des Quellsystems. Die
Zugangsdaten und TOTP-Geheimnisse selbst sind dieselben wie im Quellsystem.

## 6. Rollen und Zugriff

| Rolle | Zugriff auf Schlüssel |
|---|---|
| Betreiber der Installation | Hauptschlüssel (Umgebung, Sicherung) |
| Administration der Anwendung | **kein** direkter Zugriff; Entschlüsselung nur über die Anwendung im Rahmen der Berechtigungen |
| Datenbankadministration | nur verschlüsselte Mandantenschlüssel, nicht nutzbar ohne Hauptschlüssel |
| Nutzer:innen | keiner |

Der zweite Faktor ist bewusst **nicht** im Django-Admin sichtbar. Ein Zurücksetzen
erfolgt über `manage.py reset_two_factor --reason`, wobei der Anlass protokolliert
wird; ins Protokoll gelangt dabei nur die Anzahl entfernter Einträge, nie ein
Datensatz.

**Admin-Protokoll** (`django_admin_log`, Teil von #1695): Django trüge bei jeder Änderung im Admin die Bezeichnung
des Objekts (`str(obj)`) ein, bei verschlüsselten Inhalten also Klartext. `apps/common/admin_protokoll.py` ersetzt
das für alle Modelle durch Art und Kennung und nimmt die Bezeichnungen von Inline-Objekten aus der Änderungsnachricht;
`manage.py admin_protokoll_neutralisieren` setzt den Bestand ebenso. Ältere Sicherungen enthalten die Bezeichnungen,
bis ihre Aufbewahrungsfrist abläuft.

**Freigaben an andere Organisationen** (Work, Issue #582, ADR
[Freigabe an andere Organisationen](adr/20261203-freigabe-an-organisationen.md)): Eine Freigabe ist eine
Berechtigung, kein Schlüssel. Geteilte Dokumente bleiben unter dem Mandantenschlüssel der Eigentümerin; die
Anwendung entschlüsselt sie für Mitglieder der empfangenden Organisation erst nach der Rechteprüfung, wie für die
eigenen Mitglieder. Kein Mandantenschlüssel wird weitergegeben, nichts wird umgeschlüsselt oder kopiert; ein
Entzug braucht deshalb kein Umschlüsseln. Mit den Stufen „Kommentieren“ und „Bearbeiten“ (Nachtrag 05.12.2026)
speichert die Anwendung, was Mitglieder der empfangenden Organisation schreiben (Text, Kommentare), ebenfalls unter
dem Schlüssel der Eigentümerin. Ende-zu-Ende verschlüsselte Kommentare der Eigentümerin erreichen sie nicht; ihre
eigenen Kommentare sind dann nicht Ende-zu-Ende verschlüsselt und so gekennzeichnet. Freigaben an einzelne Personen
und an Koalitionen (Nachtrag 06.12.2026) ändern daran nichts: Sie sind ebenfalls nur Berechtigungen. Der Name einer
Koalition liegt unter dem Mandantenschlüssel der pflegenden Organisation (`work.Koalition.name`); tritt sie aus, wird
er mit dem Schlüssel der Nachfolgerin neu verschlüsselt.

## 7. Notfallvorsorge

**Der Verlust des Hauptschlüssels bedeutet den unwiederbringlichen Verlust aller
verschlüsselten Inhalte.** Kein Backup der Datenbank kann das ausgleichen — das
ist die Kehrseite davon, dass der Schlüssel nicht in der Datenbank liegt.

Daraus folgt für den Betrieb:

- Der Hauptschlüssel wird **getrennt vom Server** aufbewahrt, idealerweise in
  einem Passwortverwalter mit eigener Sicherung
- Vor jeder Migration oder jedem Umzug wird geprüft, dass der Schlüssel verfügbar
  ist — **nicht erst danach**
- Eine Wiederherstellung wird regelmäßig geübt, einschließlich der Frage, ob der
  Schlüssel zur gesicherten Datenbank passt
- Nach einem Schlüsselwechsel gehört zu jeder älteren Sicherung der damalige
  Hauptschlüssel. Er wird aufbewahrt, bis die letzte dieser Sicherungen abgelaufen ist

Die Verzahnung mit dem Notfall- und Wiederanlaufkonzept ist Gegenstand von
Issue #229.

## 8. Für Selbst-Hoster

Wer mandari selbst betreibt, übernimmt die Verantwortung für den Hauptschlüssel.
Das Wichtigste in drei Sätzen:

1. `ENCRYPTION_MASTER_KEY` einmal erzeugen, sicher hinterlegen und **nie einfach
   austauschen** – ein Wechsel läuft ausschließlich über das Verfahren in Abschnitt 5.
2. Getrennt von der Datenbanksicherung aufbewahren — sonst liegen Schloss und
   Schlüssel im selben Karton, und die Trennung war umsonst.
3. Vor dem ersten Produktivbetrieb eine Wiederherstellung üben.

Für TLS genügt die mitgelieferte Caddy-Konfiguration; sie handelt TLS 1.3 aus und
weist alte Versionen ab. Zum hybriden Schlüsselaustausch siehe Abschnitt 9.5.

## 9. Post-Quanten-Kryptografie

Ein ausreichend großer Quantenrechner bricht die heute üblichen Verfahren mit öffentlichen Schlüsseln (RSA,
Diffie-Hellman, elliptische Kurven). Symmetrische Verfahren und Hashfunktionen bleiben sicher, wenn die Schlüssel
lang genug sind. Daraus folgen zwei Angriffe mit unterschiedlicher Dringlichkeit:

- **Heute mitschneiden, später entschlüsseln.** Wer heute verschlüsselte Daten aufzeichnet oder kopiert, kann sie
  lesen, sobald der Schlüsselaustausch gebrochen ist. Das betrifft alles, was lange vertraulich bleiben muss, und
  zwar ab dem Tag der Aufzeichnung. Dagegen hilft nur, den Schlüsselaustausch **jetzt** umzustellen.
- **Heute vertrauen, später fälschen.** Signaturen lassen sich erst fälschen, wenn es den Quantenrechner gibt, und
  nicht rückwirkend. Das betrifft Zertifikate, Tokens und Anmeldungen. Hier genügt es, die Verfahren rechtzeitig
  tauschen zu können.

**Grundsatz für mandari: hybrid und austauschbar.** Ein neues Verfahren (ML-KEM, FIPS 203) kommt immer zusammen
mit einem bewährten klassischen zum Einsatz; die Verbindung bleibt sicher, solange eines von beiden hält. So
empfiehlt es auch BSI TR-02102-1. ML-KEM allein setzen wir nicht ein: Das Verfahren ist jung, und seine empfohlenen
Parameter können sich noch ändern. Kein Verfahren ist fest verdrahtet: Jeder gespeicherte Geheimtext nennt sein
Verfahren (`enc:v1:…`, `algorithm` in der Ende-zu-Ende-Schicht), und für jeden Schlüssel gibt es einen Wechsel
(Abschnitt 5).

Vorgehen nach der Empfehlung der NSA vom 02.12.2026: Bestand aufnehmen, Risiko bewerten, nach Dringlichkeit
umsetzen. Als Zeitrahmen dient der Fahrplan der EU-Mitgliedstaaten vom Juni 2025: Beginn der Umstellung bis Ende
2026, Anwendungen mit hohem Risiko bis Ende 2030.

### 9.1 Bestand und Bewertung

Stand 14.12.2026. „Mitschnitt“ steht für den ersten Angriff, „Fälschung“ für den zweiten.

| Stelle | Verfahren | Risiko | Stand und nächster Schritt |
|---|---|---|---|
| Browser und Apps zu mandari (TLS 1.3, Schlüsselaustausch) | **X25519MLKEM768** (X25519 mit ML-KEM-768) | Mitschnitt | **umgestellt.** Der Betriebsmonitor prüft täglich, dass es so bleibt (9.3) |
| mandari nach außen: Mailversand, Abruf der Ratsinformationssysteme, KI-Anbieter, Objektspeicher, Webhooks, Anmeldedienste | TLS der Gegenstelle; mandari bietet X25519MLKEM768 an erster Stelle an | Mitschnitt | **von unserer Seite umgestellt** (9.2). Ob es ausgehandelt wird, entscheidet die Gegenstelle; prüfbar mit `tls_hybrid_pruefen` |
| Feldverschlüsselung, Schlüsselhierarchie, Schlüsseltresor (Abschnitte 2.1 und 3) | AES-256-GCM | keines | symmetrisch mit 256 Bit, kein Handlungsbedarf |
| Passwörter, Einmal-Links, signierte Sitzungsdaten | Argon2id, HMAC-SHA-256 | keines | Hash- und symmetrische Verfahren, kein Handlungsbedarf |
| Sicherungen | restic, AES-256 | keines | symmetrisch, kein Handlungsbedarf (`docs/BACKUP.md`) |
| Geheimnisse des zweiten Faktors | AES-256-GCM mit `TWO_FACTOR_AES256`, sonst AES-128 (Fernet) | gering | **umstellbar seit 0.16** (Abschnitt 3): Schalter setzen, `rotate_encryption --master-only`. Ab 0.17 Standard. 128 Bit gelten auch gegen Quantenrechner als ausreichend (NIST, Sicherheitsstufe 1); 256 Bit sind die Linie für alles Symmetrische |
| Chiffre der TLS-Verbindung | AES-128 (`TLS_AES_128_GCM_SHA256`) | gering | wie oben ausreichend. Die Reihenfolge der Chiffren bestimmt der Proxy; bei der nächsten Änderung dort AES-256 voranstellen |
| Ende-zu-Ende-Verschlüsselung (`docs/ENDE_ZU_ENDE.md`): Schlüsselsicherung | Paket der Bibliothek (Curve25519) in einer zweiten Hülle aus AES-256-GCM, Schlüssel aus der Wiederherstellungs-Passphrase; die Inhalte selbst mit AES-256 (Megolm) | Mitschnitt | **umgestellt seit 0.16** (#1940): Der Browser legt neue Sicherungen nur mit Hülle an. Bestehende stellt er um, sobald die Person ihre Passphrase eingibt; bis dahin bleiben sie klassisch |
| Ende-zu-Ende-Verschlüsselung: Schlüssel zwischen Geräten | Olm mit Curve25519 | **Mitschnitt** | **offen** (9.4, Stufe 2). Die Nachrichten liegen nur bis zum Abholen auf dem Server; was nach 30 Tagen noch wartet, löscht der nächste Lauf des Zeitplans (Standard alle sechs Stunden). Betroffen ist eine Kopie der Datenbank aus dieser Zeit. Die Bibliothek kennt noch kein Post-Quanten-Verfahren. Entschieden am 14.12.2026: kein Eigenbau, mandari übernimmt das Verfahren mit der Bibliothek ([ADR](adr/20261202-ende-zu-ende-verschluesselung.md), Nachtrag vom 14.12.2026) |
| TLS-Zertifikate | ECDSA oder RSA | Fälschung | folgt den Zertifizierungsstellen; die automatisch bezogenen Zertifikate laufen höchstens 90 Tage und sind damit schnell getauscht |
| OpenID-Connect-Anbieter: ID-Tokens, Anmeldung von Diensten mit eigenem Schlüssel | RS256 (RSA ab 2048 Bit), ES256 | Fälschung | Tokens gelten kurz, der Schlüsselwechsel ist eingeübt (`docs/schnittstelle/anmeldung.md`). Umstellung auf ML-DSA (FIPS 204), sobald JOSE und die Bibliotheken es tragen |
| Passkeys und Sicherheitsschlüssel (WebAuthn) | Signatur des Geräts (ES256, EdDSA, RS256) | Fälschung | folgt Browsern und Geräten; mandari nimmt neue Verfahren an, sobald die Bibliothek sie prüft |
| Anmeldedienste der Organisation (SAML, OpenID Connect) | Signatur des Identitätsanbieters | Fälschung | folgt dem Anbieter der Organisation |
| E-Mail-Signaturen (DKIM) | RSA, Ed25519 | Fälschung | folgt dem Standard; betrifft die Echtheit neuer Mails, nicht die Vertraulichkeit alter |

### 9.2 Messung

Gemessen am 13.12.2026 mit `manage.py tls_hybrid_pruefen` (`apps/common/tls_hybrid.py`):

| Richtung | Ergebnis |
|---|---|
| Eingehend, Produktivsystem | bietet X25519MLKEM768 an (HelloRetryRequest für die Gruppe `0x11EC`) |
| Ausgehend, Image der Anwendung (`python:3.14-slim`, OpenSSL 3.5) | nennt die Gruppen X25519MLKEM768, X25519, secp256r1, X448, secp384r1, secp521r1, ffdhe2048, ffdhe3072 in dieser Reihenfolge und schickt Schlüsselanteile für X25519MLKEM768 und X25519 mit |

Ausgehend heißt das: Kann die Gegenstelle das hybride Verfahren, wird es ohne Rückfrage ausgehandelt; kann sie es
nicht, fällt die Verbindung auf X25519 zurück. Einstellen muss man dafür nichts. Verbindungen, die nicht über
Pythons `ssl` laufen (etwa die Datenbank über ein fremdes Netz), hängen an der dort eingesetzten Bibliothek und sind
gesondert zu prüfen.

### 9.3 Dauerhafte Prüfung

Der hybride Schlüsselaustausch ist eine Eigenschaft des Proxys und kann mit einem Update oder einer geänderten
Konfiguration unbemerkt wegfallen: Die Verbindung kommt weiter zustande, nur eben klassisch. Deshalb prüft der
Betriebsmonitor ihn täglich mit.

Ablauf: Zeitplan `check_service_levels` (täglich 06:30) → fragt jeden Host aus `SITE_URL` und `MONITOR_TLS_HOSTS`
mit einem einzelnen ClientHello, das nur X25519MLKEM768 nennt → bietet ein Host das Verfahren nicht mehr an, geht
eine Mail an `INSIGHT_ALERT_EMAILS` → ein Mensch stellt es am Proxy wieder her. Ohne diese Mail gibt es nichts zu
tun. Die Prüfung baut keine Verbindung auf und überträgt nichts; sie lässt sich mit `SERVICE_LEVEL_TLS_HYBRID=false`
abschalten (`docs/MONITORING.md`, Abschnitt „Service-Level-Alarme“).

Von Hand, auch für andere Server:

```bash
python manage.py tls_hybrid_pruefen                       # Hosts aus SITE_URL und MONITOR_TLS_HOSTS
python manage.py tls_hybrid_pruefen mail.example.org:465  # ein anderer Server, hier SMTP über TLS
python manage.py tls_hybrid_pruefen mail.example.org:25+smtp   # mit STARTTLS
python manage.py tls_hybrid_pruefen --ausgehend           # was dieses System selbst anbietet
```

### 9.4 Fahrplan

| Stufe | Inhalt | Stand |
|---|---|---|
| 1 | Bestand, Bewertung, Messung und dauerhafte Prüfung des Schlüsselaustauschs | erledigt mit Issue #1924 |
| 2 | Ende-zu-Ende-Schicht: Schlüsselsicherung zusätzlich symmetrisch einpacken; Schlüssel zwischen Geräten hybrid verteilen (Curve25519 mit ML-KEM-768). [ADR](adr/20261202-ende-zu-ende-verschluesselung.md), Nachtrag vom 14.12.2026 | Schlüsselsicherung erledigt mit Issue #1940. Verteilung zwischen Geräten offen: Die eingesetzte Bibliothek kennt noch kein Post-Quanten-Verfahren; ein eigenes Protokoll baut mandari nicht (Entscheidung vom 14.12.2026) |
| 3 | Signaturen: ML-DSA für Tokens, Zertifikate, Passkeys und Mail | offen, sobald Standards, Bibliotheken und Browser es tragen |

Überprüft wird dieser Abschnitt bei jeder Änderung der Empfehlungen von BSI oder NIST und mit jeder neuen Fassung
des Kryptokonzepts.

### 9.5 Für Selbst-Hoster

- **Proxy:** Den hybriden Schlüsselaustausch liefert der Proxy vor der Anwendung. Die mitgelieferte
  Caddy-Konfiguration bietet ihn ab Caddy 2.10 von sich aus an; nginx und HAProxy brauchen dafür OpenSSL ab 3.5.
  Prüfen mit `python manage.py tls_hybrid_pruefen`.
- **Image:** Das Image der Anwendung bringt OpenSSL 3.5 mit. Ausgehende Verbindungen bieten das Verfahren damit
  ohne Einstellung an.
- **Zugänge zum Server:** OpenSSH handelt seit Version 9.0 von sich aus einen hybriden Schlüsselaustausch aus, seit
  10.0 mit ML-KEM. Ältere Versionen ablösen.
- **Tunnel zwischen Servern:** WireGuard sieht für diesen Zweck einen zusätzlichen, vorab geteilten Schlüssel vor
  (`PresharedKey`). Er macht mitgeschnittenen Verkehr auch für einen Quantenrechner unlesbar.

---

## Zusammenfassung des Abgleichs

| Bereich | Bewertung |
|---|---|
| Feldverschlüsselung AES-256-GCM | konform zu TR-02102-1 |
| Transportverschlüsselung TLS 1.2/1.3 | konform zu TR-02102-2 |
| Schlüsselaustausch gegen späteres Entschlüsseln | hybrid (X25519MLKEM768), ein- und ausgehend angeboten, täglich geprüft (Abschnitt 9) |
| Zufallszahlen | konform |
| Passwort-Hashing Argon2id | konform zu TR-02102-1 |
| Schlüsselhierarchie und -trennung | konform |
| Schlüsselwechsel | vollständig über ein geprüftes Verzeichnis aller verschlüsselten Felder; transaktional, fortsetzbar, ohne Ausfallzeit; Hauptschlüssel im Notfall in Minuten gewechselt (Abschnitt 5) |
| Notfallvorsorge | beschrieben, Übung über #229 zu verzahnen |
| Post-Quanten-Kryptografie | Bestand bewertet; offen sind in der Ende-zu-Ende-Schicht die Verteilung der Schlüssel zwischen Geräten (Stufe 2) und die Signaturen (Stufe 3, Abschnitt 9.4) |
