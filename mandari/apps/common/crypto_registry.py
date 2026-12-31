# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Verzeichnis aller verschlüsselt gespeicherten Werte.

Jedes Feld mit verschlüsseltem Inhalt steht hier genau einmal, zusammen mit dem
Schlüssel, der es schützt. Der Schlüsselwechsel (``rotate_encryption``) arbeitet
ausschließlich mit diesem Verzeichnis; was hier fehlt, wäre nach einem Wechsel
unlesbar. ``apps/common/tests/test_crypto_registry.py`` prüft deshalb, dass jedes
``BinaryField`` und jedes ``EncryptedTextField`` aller Modelle entweder hier
eingetragen oder ausdrücklich als unverschlüsselt begründet ist.

Neues verschlüsseltes Feld? Hier eintragen – mit Schlüsselart und, bei
Mandantendaten, dem Weg zum Mandanten (derselbe, den
``get_encryption_organization()`` des Modells geht; auch das prüft der Test).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class KeyKind(StrEnum):
    """Womit ein Wert verschlüsselt ist."""

    #: Mandantenschlüssel einer Organisation (Work) oder eines Session-Mandanten, AES-256-GCM
    TENANT = "mandant"
    #: der Mandantenschlüssel selbst, eingepackt mit dem Hauptschlüssel (AES-256-GCM)
    TENANT_KEY = "mandantenschluessel"
    #: plattformweite Geheimnisse, direkt mit dem Hauptschlüssel verschlüsselt (AES-256-GCM)
    MASTER = "hauptschluessel"
    #: zweiter Faktor, Schlüssel aus dem Hauptschlüssel abgeleitet: AES-256-GCM (``TWO_FACTOR_AES256``) oder Fernet
    TWO_FACTOR = "zweiter_faktor"
    #: Personenschlüssel aus dem Tresor (Issue #1696); wechselt nicht mit dem Mandantenschlüssel
    PERSON = "person"
    #: angelegt, aber noch ohne Schreibpfad; der Wechsel bricht ab, sobald hier Werte stehen
    RESERVED = "vorgesehen"


class Speicherform(StrEnum):
    """Wie der Geheimtext in der Spalte steht."""

    #: Binärfeld: Nonce ‖ Geheimtext ‖ Tag (``EncryptedTextField``, Editor-Zustände, Schlüssel)
    BINAER = "binaer"
    #: Textspalte mit Kennzeichen ``enc:v1:…`` (``VerschluesseltesTextfeld``, Issue #1695); Klartext ohne Kennzeichen
    #: ist Altbestand, den ``manage.py inhalte_verschluesseln`` umstellt
    TEXT = "text"
    #: JSON-Spalte mit einem JSON-String ``"enc:v1:…"`` (``VerschluesseltesJSONFeld``)
    JSON = "json"
    #: Datei mit Umschlag (``VerschluesseltesDateifeld``, Issue #1695 Schritt 3): Inhalt im Datei-/Objektspeicher mit
    #: einem Datenschlüssel je Datei; der eingepackte Datenschlüssel steht als eigenes Binärfeld ``<feld>_schluessel``
    #: im Verzeichnis. Der Schlüsselwechsel arbeitet mit diesem, die Datei bleibt unverändert.
    DATEI = "datei"


KIND_LABELS: dict[KeyKind, str] = {
    KeyKind.TENANT: "Mandantenschlüssel",
    KeyKind.TENANT_KEY: "Hauptschlüssel (Mandantenschlüssel)",
    KeyKind.MASTER: "Hauptschlüssel",
    KeyKind.TWO_FACTOR: "2FA-Schlüssel (aus dem Hauptschlüssel)",
    KeyKind.PERSON: "Personenschlüssel (Tresor)",
    KeyKind.RESERVED: "noch nicht festgelegt",
}

#: Modelle, die einen Mandantenschlüssel tragen, mit Kurzname für ``--tenant-type``
TENANT_MODELS: dict[str, str] = {
    "tenants.Organization": "organization",
    "session.SessionTenant": "session",
}

#: Spalten der Mandantenmodelle mit eingepacktem Schlüssel (aktuell und, während eines Wechsels, vorheriger)
TENANT_KEY_FIELDS: tuple[str, ...] = ("encryption_key", "encryption_key_previous")

#: Pfad für Werte, die am Mandanten selbst hängen
SELF = "pk"


@dataclass(frozen=True)
class EncryptedField:
    """Ein verschlüsseltes Feld: Modell (``app_label.Model``), Feldname, Schlüsselart."""

    model: str
    field: str
    kind: KeyKind
    #: nur ``TENANT``: Lookup-Pfade zum Mandanten (Organisation oder Session-Mandant); genau einer ist je Zeile gesetzt
    tenant_paths: tuple[str, ...] = ()
    #: Zeilen je Abruf beim Schlüsselwechsel; kleiner bei Feldern mit großen Werten (Dokumente mit eingebetteten Bildern)
    batch_size: int = 500
    #: Wie der Geheimtext in der Spalte steht
    form: Speicherform = Speicherform.BINAER

    @property
    def label(self) -> str:
        return f"{self.model}.{self.field}"


def _tenant(model: str, *fields: str, paths: tuple[str, ...], batch_size: int = 500) -> tuple[EncryptedField, ...]:
    return tuple(EncryptedField(model, name, KeyKind.TENANT, paths, batch_size) for name in fields)


def _person(model: str, *fields: str, form: Speicherform = Speicherform.TEXT) -> tuple[EncryptedField, ...]:
    """Transparent verschlüsselte Felder mit dem Personenschlüssel (``person=`` am Feld nennt den Inhaber)."""
    return tuple(EncryptedField(model, name, KeyKind.PERSON, (), 500, form) for name in fields)


def _text(
    model: str, *fields: str, paths: tuple[str, ...], batch_size: int = 500, form: Speicherform = Speicherform.TEXT
) -> tuple[EncryptedField, ...]:
    """Transparent verschlüsselte Text- oder JSON-Felder (``apps/common/feldverschluesselung.py``)."""
    return tuple(EncryptedField(model, name, KeyKind.TENANT, paths, batch_size, form) for name in fields)


#: Dokumentinhalte und Editor-Zustände können eingebettete Bilder enthalten und mehrere MB groß sein
_LARGE = 50


_ORG = ("organization",)
_SESSION = ("tenant",)

ENCRYPTED_FIELDS: tuple[EncryptedField, ...] = (
    # --- Mandantenschlüssel (mit dem Hauptschlüssel eingepackt) -------------------------------
    EncryptedField("tenants.Organization", "encryption_key", KeyKind.TENANT_KEY),
    EncryptedField("tenants.Organization", "encryption_key_previous", KeyKind.TENANT_KEY),
    EncryptedField("session.SessionTenant", "encryption_key", KeyKind.TENANT_KEY),
    EncryptedField("session.SessionTenant", "encryption_key_previous", KeyKind.TENANT_KEY),
    # --- Plattformweite Zugangsdaten (Hauptschlüssel) -------------------------------------------
    EncryptedField("common.SiteSettings", "email_host_password_encrypted", KeyKind.MASTER),
    # Früherer Nebius-Schlüssel: ungenutzt, von common/0011 geleert (#950); bleibt, solange die Spalte besteht
    EncryptedField("common.SiteSettings", "nebius_api_key_encrypted", KeyKind.MASTER),
    EncryptedField("common.AISettings", "api_key_encrypted", KeyKind.MASTER),
    # Schlüssel der Blind-Indizes ohne Mandanten (Konto-Adresse, Issue #1696)
    EncryptedField("common.Indexschluessel", "eingepackt", KeyKind.MASTER),
    EncryptedField("common.AISettings", "summary_api_key_encrypted", KeyKind.MASTER),
    # Postausgang des Mail-Dienstes (Issue #528): Mails der Plattform bis zum Versand
    EncryptedField("common.MailOutbox", "payload_platform_encrypted", KeyKind.MASTER, batch_size=_LARGE),
    # Personenschlüssel im Tresor (Issue #1696), eingepackt mit dem Hauptschlüssel
    EncryptedField("tresor.Personenschluessel", "eingepackt", KeyKind.MASTER),
    # Anbindungen der Ausgangsadapter an Fremdsysteme (SAP, DMS): Adresse, Einstellungen, Zugangsdaten
    EncryptedField("hub_adapters.Anbindung", "daten_verschluesselt", KeyKind.MASTER),
    # --- Zweiter Faktor ------------------------------------------------------------------------
    EncryptedField("accounts.TwoFactorDevice", "secret_encrypted", KeyKind.TWO_FACTOR),
    EncryptedField("accounts.TwoFactorDevice", "backup_codes_encrypted", KeyKind.TWO_FACTOR),
    # --- Organisation (Work): Zugangsdaten mit eigenem Getter/Setter ----------------------------
    *_tenant("tenants.Organization", "smtp_password_encrypted", "ai_api_key_encrypted", paths=(SELF,)),
    # Postausgang des Mail-Dienstes (Issue #528): Mails einer Organisation bis zum Versand, mit Anhängen
    *_tenant("common.MailOutbox", "payload_encrypted", paths=_ORG, batch_size=_LARGE),
    # --- Work ----------------------------------------------------------------------------------
    # Einreichungs-Token einer Verwaltung in einer anderen Installation (Issue #542)
    *_tenant(
        "work.AdministrationConnection",
        "token_encrypted",
        "remote_url_encrypted",
        "remote_tenant_encrypted",
        "remote_tenant_name_encrypted",
        "remote_feedback_url_encrypted",
        paths=_ORG,
    ),
    # Schnittstellenschlüssel der Website der Organisation (Issue #1961)
    *_tenant("work.Website", "key_encrypted", paths=_ORG),
    # Einreichung bei einer Verwaltung in einer anderen Installation (Issue #542)
    *_tenant(
        "work.RemoteSubmission",
        "remote_url_encrypted",
        "reference_encrypted",
        "tenant_name_encrypted",
        "feedback_encrypted",
        paths=("motion__organization",),
    ),
    # Letzter bekannter Rückmeldestand bei der Verwaltung in derselben Installation (Issue #1590)
    *_text("work.LetzterRueckmeldestand", "feedback", paths=("motion__organization",), form=Speicherform.JSON),
    *_tenant("work.FactionMeeting", "protocol_encrypted", paths=_ORG),
    *_tenant(
        "work.FactionAgendaItem",
        "description_encrypted",
        "decision_encrypted",
        "notes_encrypted",
        paths=("meeting__organization",),
    ),
    *_tenant("work.FactionProtocolEntry", "content_encrypted", paths=("meeting__organization",)),
    # Zustand des gemeinsamen Editors der Live-Notizen (Issue #874), Format wie work.Motion.yjs_document_encrypted
    *_tenant("work.FactionNotesState", "yjs_encrypted", paths=("item__meeting__organization",), batch_size=_LARGE),
    *_tenant("work.MeetingPreparation", "notes_encrypted", paths=_ORG),
    *_tenant("work.AgendaItemPosition", "reasoning_encrypted", paths=_ORG),
    *_tenant("work.AgendaItemPosition", "position_text_encrypted", paths=_ORG),
    *_tenant("work.AgendaPrivateNote", "content_encrypted", paths=_ORG),
    *_tenant("work.AgendaSpeechNote", "content_encrypted", paths=_ORG),
    *_tenant("work.AgendaItemNote", "content_encrypted", paths=_ORG),
    *_tenant("work.FileAnnotation", "content_encrypted", paths=_ORG),
    *_tenant("work.PaperComment", "content_encrypted", paths=_ORG),
    *_tenant("work.Motion", "content_encrypted", "yjs_document_encrypted", paths=_ORG, batch_size=_LARGE),
    *_tenant("work.MotionRevision", "content_encrypted", paths=("motion__organization",), batch_size=_LARGE),
    *_tenant("work.SupportTicket", "description_encrypted", paths=_ORG),
    *_tenant("work.SupportTicketMessage", "content_encrypted", paths=("ticket__organization",)),
    # Beschreibung eines eigenen Termins im Kalender (Issue #1489)
    *_tenant("work.Termin", "description_encrypted", "ical_uid_encrypted", "ical_name_encrypted", paths=_ORG),
    *_tenant("work.KalenderGeraet", "name_encrypted", paths=("membership__organization",)),
    *_tenant("work.Terminumfrage", "description_encrypted", paths=_ORG),
    *_tenant("work.UmfrageGast", "name_encrypted", paths=("umfrage__organization",)),
    # Schlagworte der Auswertung der Anfragen (Issue #1488, Schritt 6)
    *_tenant("work.AnfrageStatistik", "themen_encrypted", "themen_offen_encrypted", paths=_ORG),
    # Weitergeleitete Anfrage für „Anfrage beantworten“ (Issue #1488, Schritt 5), höchstens 30 Tage
    *_tenant("work.EingegangeneAnfrage", "betreff_encrypted", "text_encrypted", paths=_ORG),
    # Suchindex der eigenen Inhalte (Issue #1698): Suchteil und Text je Objekt
    *_tenant("work.SuchEintrag", "such_encrypted", "text_encrypted", paths=_ORG, batch_size=_LARGE),
    # Schnappschuss des ganzen Index, in Teilen bis 32 MB, jeder Teil für sich verschlüsselt
    *_tenant("work.SuchSchnappschuss", "daten_encrypted", paths=_ORG, batch_size=1),
    # --- Session (Verwaltungs-RIS) ---------------------------------------------------------------
    *_tenant(
        "session.SessionPerson",
        "phone_encrypted",
        "address_encrypted",
        "bank_account_holder_encrypted",
        "bank_iban_encrypted",
        "bank_bic_encrypted",
        paths=_SESSION,
    ),
    # Zugangsweg für zugeschaltete Mitglieder (Sitzungsformat, Issue #138)
    *_tenant("session.SessionMeeting", "internal_notes_encrypted", "remote_access_encrypted", paths=_SESSION),
    *_tenant(
        "session.SessionAgendaItem",
        "resolution_text_encrypted",
        "protocol_note_encrypted",
        paths=("meeting__tenant",),
    ),
    *_tenant("session.SessionPaper", "confidential_text_encrypted", paths=_SESSION),
    *_tenant("session.SessionApplication", "additional_info_encrypted", paths=_SESSION),
    *_tenant("session.SessionProtocol", "content_encrypted", paths=("meeting__tenant",)),
    *_tenant(
        "session.SessionProtocolCorrection",
        "reason_encrypted",
        "payload_encrypted",
        paths=("protocol__meeting__tenant",),
    ),
    *_tenant("session.SessionAttendance", "response_reason_encrypted", paths=("meeting__tenant",)),
    # Anbindung an einen Protokolldienst: dessen API-Schlüssel und Vorschläge für die Niederschrift
    *_tenant("session.SessionProtokolldienst", "api_key_encrypted", paths=_SESSION),
    # Anmeldedienst (Single Sign-on, Issue #95): Client-Secret beim Identitätsdienst des Mandanten
    *_tenant("session.SessionAnmeldedienst", "oidc_client_secret_encrypted", paths=_SESSION),
    *_tenant(
        "session.SessionNiederschriftVorschlag",
        "draft_text_encrypted",
        "resolution_text_encrypted",
        paths=("meeting__tenant",),
    ),
)

# --- Transparent verschlüsselte Text- und JSON-Felder (Issue #1695, Schritt 2) ----------------------------------
# Die Spalte bleibt; gespeichert wird ``enc:v1:…`` (apps/common/feldverschluesselung.py). Klartext ohne Kennzeichen
# ist Altbestand, den ``manage.py inhalte_verschluesseln`` umstellt.
ENCRYPTED_FIELDS += (
    # --- Work --------------------------------------------------------------------------------------------------
    *_text("work.Task", "description", paths=_ORG),
    *_text("work.TaskComment", "content", paths=("task__organization",)),
    *_text("work.TaskActivity", "content", paths=("task__organization",)),
    *_text("work.Motion", "summary", paths=_ORG),
    *_text("work.MotionComment", "selected_text", "vorschlag", "content", paths=("motion__organization",)),
    *_text("work.MotionApproval", "comment", paths=("motion__organization",)),
    *_text("work.MotionShare", "message", paths=("motion__organization",)),
    *_text("work.MotionRevision", "change_summary", paths=("motion__organization",)),
    *_text(
        "work.MotionTemplate",
        "description",
        "content_template",
        "structure_hints",
        "signature_block",
        paths=_ORG,
    ),
    *_text("work.FactionMeeting", "description", "cancellation_reason", paths=_ORG),
    *_text("work.FactionAgendaItem", "rejection_reason", paths=("meeting__organization",)),
    *_text("work.FactionDecision", "decision_text", "notes", paths=("agenda_item__meeting__organization",)),
    *_text("work.FactionAttendance", "response_message", paths=("meeting__organization",)),
    *_text("work.FactionMeetingException", "reason", paths=("schedule__organization",)),
    *_text("work.AgendaSupplementaryDocument", "description", paths=_ORG),
    *_text("work.SupportTicket", "on_hold_reason", paths=_ORG),
    *_text("work.Notification", "message", paths=("recipient__organization",)),
    *_text("tenants.UserInvitation", "message", paths=_ORG),
    # --- Session -----------------------------------------------------------------------------------------------
    *_text(
        "session.SessionApplication",
        "justification",
        "resolution_proposal",
        "financial_impact",
        "co_signers",
        "processing_notes",
        "urgency_reason",
        "answer_text",
        paths=_SESSION,
    ),
    # Geschäftsgang von Anträgen (Issue #1769)
    *_text("session.SessionResponsePeriod", "source", paths=_SESSION),
    *_text("session.SessionApplicationStation", "question", "opinion", "result", paths=("application__tenant",)),
    *_text("session.SessionApplicationProgress", "message", paths=("application__tenant",)),
    *_text("session.SessionAttendance", "notes", "excuse_reason", paths=("meeting__tenant",)),
    *_text("session.SessionAttendanceDisruption", "note", paths=("attendance__meeting__tenant",)),
    *_text("session.SessionAllowance", "notes", "beschreibung", paths=_SESSION),
    *_text("session.SessionZahlungsauftrag", "belegnummer", paths=_SESSION),
    *_text("session.SessionFraktionssitzung", "bezeichnung", "anmerkung", paths=_SESSION),
    *_text("session.SessionCosignature", "comment", paths=("paper__tenant",)),
    *_text("session.SessionPaper", "rejection_note", paths=_SESSION),
    *_text("session.SessionDevice", "note", paths=_SESSION),
    *_text("session.SessionDeviceGrant", "note", paths=_SESSION),
    *_text("session.SessionDeviceLog", "note", paths=("device__tenant",)),
    *_text("session.SessionRoleAssignment", "note", paths=_SESSION),
    *_text("session.SessionResolutionForwarding", "note", paths=("agenda_item__meeting__tenant",)),
    *_text("session.SessionMeeting", "format_reason", "invitation_text", paths=_SESSION),
    *_text("session.SessionAgendaItem", "withdrawn_reason", "implementation_note", paths=("meeting__tenant",)),
    *_text("session.SessionCircularResolution", "resolution_text", "result_note", paths=_SESSION),
    *_text("session.SessionTextBlock", "content", paths=_SESSION),
    *_text("session.SessionInvitationDispatch", "message", paths=("meeting__tenant",)),
)

# --- Personenschlüssel (Issue #1696): Löschen der Person vernichtet den Schlüssel ------------------------------
ENCRYPTED_FIELDS += (
    *_person("accounts.User", "phone"),
    # Adresse und Namen des Kontos; Anmeldung über den Blind-Index ``email_index`` (Issue #1696, Schritt 2)
    *_person("accounts.User", "email", "first_name", "last_name"),
    *_person("session.SessionPerson", "contact_consent_evidence"),
    # Adresse, Kontakt- und Bankdaten der Session-Person (Issue #1696, zweiter Schritt); Namen mit dem
    # Mandantenschlüssel (bleiben nach dem Löschlauf lesbar), siehe Schritt 2e
    *_person("session.SessionPerson", "email", "telefon", "anschrift", "kontoinhaber", "iban", "bic"),
    *_person(
        "session.SessionEntschaedigungsprofil",
        "personengruppe",
        "kreditornummer",
        "verdienstausfall",
        "stundensatz",
        "nachweis_bis",
        "haushalt",
        "arbeitgeber_name",
        "arbeitgeber_iban",
        "arbeitgeber_bic",
        "entfernung_km",
        "verkehrsmittel",
    ),
    *_person("session.SessionEntschaedigungsangabe", "beschreibung", "beleg_name", "begruendung"),
    *_person("work.MemberAbsence", "reason"),
    *_person("work.MemberChangeRequest", "reason", "decision_comment"),
    *_person("work.MemberChangeRequest", "request_data", form=Speicherform.JSON),
    # Abonnement eines Browsers für Push-Mitteilungen: Adresse beim Pushdienst und Schlüssel (Issue #1987)
    *_person("work.PushGeraet", "abo", form=Speicherform.JSON),
    *_person("work.PushGeraet", "name"),
    # Bürgerdaten in Insight mit einem Schlüssel je Anfrage bzw. Abo: Löschen vernichtet ihn (Issue #1696)
    *_person(
        "insight_core.ContactRequest",
        "name",
        "email",
        "organization_name",
        "message",
        "admin_notes",
        "ip_address",
        "user_agent",
    ),
    *_person("insight_core.DecisionSubscription", "email"),
    *_person("insight_core.VorgangAbo", "email"),
)


def _datei(model: str, field: str, *, paths: tuple[str, ...]) -> tuple[EncryptedField, ...]:
    """Verschlüsselte Datei und ihr eingepackter Datenschlüssel (``apps/common/dateiverschluesselung.py``)."""
    return (
        EncryptedField(model, field, KeyKind.TENANT, paths, form=Speicherform.DATEI),
        EncryptedField(model, f"{field}_schluessel", KeyKind.TENANT, paths),
    )


# --- Dateien einer Organisation (Issue #1695, Schritt 3) ---------------------------------------------------------
ENCRYPTED_FIELDS += (
    *_datei("work.TaskAttachment", "file", paths=("task__organization",)),
    *_datei("work.FactionAgendaItemAttachment", "file", paths=("agenda_item__meeting__organization",)),
    *_datei("work.AgendaSupplementaryDocument", "file", paths=_ORG),
    *_datei("work.SupportTicketAttachment", "file", paths=("ticket__organization",)),
    *_datei("work.MotionDocument", "file", paths=("motion__organization",)),
    *_datei("work.OrganizationLetterhead", "pdf_file", paths=_ORG),
    # Logo einer Work-Organisation: nur intern gezeigt (Entscheidung der Projektleitung, 03.12.2026)
    *_datei("tenants.Organization", "logo", paths=(SELF,)),
    # Dateien in Session (Entscheidung 4, 05.12.2026): verschlüsselt wird der Inhalt (je Mandant einmal abgelegt),
    # Anlagen und Fassungen lesen über ihn; dazu Sitzungsmappen und vorab hochgeladene Anlagen der Einreichung
    *_datei("session.SessionFileBlob", "file", paths=_SESSION),
    *_datei("session.SessionFileBlob", "pdf", paths=_SESSION),
    *_datei("session.SessionDocumentTemplate", "file", paths=_SESSION),
    *_datei("session.SessionEntschaedigungsangabe", "beleg", paths=_SESSION),
    *_datei("session.SessionMeetingPackage", "pdf_file", paths=_SESSION),
    *_datei("session.SessionMeetingPackage", "zip_file", paths=_SESSION),
    *_datei("session.SessionSubmissionUpload", "file", paths=_SESSION),
    # Pakete des Gesamtexports (Issue #1795), höchstens sieben Tage
    *_datei("work.Gesamtexport", "file", paths=_ORG),
    *_datei("session.SessionGesamtexport", "file", paths=_SESSION),
)
ENCRYPTED_FIELDS += tuple(
    eintrag
    for modell, weg in (("work.Gesamtexport", _ORG), ("session.SessionGesamtexport", _SESSION))
    for eintrag in _text(modell, "requested_by_name", "sha256", "openpgp_key", "openpgp_fingerprint", paths=weg)
)

#: Dateifelder ohne eigenen Inhalt: Sie nennen nur den Speichernamen eines verschlüsselten Dateifelds (Ziel) und lesen
#: und schreiben über dessen Datensatz. Für das Inventar gelten sie als verschlüsselt; ``dateien_verschluesseln`` stellt
#: sie mit um, wenn eine Datei des Ziels einen neuen Namen bekommt, und erfasst vorher Altbestand ohne Ziel
#: (``inhalte_erfassen`` des Felds).
DATEI_VERWEISE: dict[str, str] = {
    # Anlage → ihr aktueller Inhalt (Speicherkonzept #226: Anlage und Inhalt teilen den Speichernamen)
    "session.SessionFile.file": "session.SessionFileBlob.file",
}

# --- Titel, Orte und Links in Work (Issue #1695, Schritt 2b) -------------------------------------------------------
ENCRYPTED_FIELDS += (
    *_text("work.Task", "title", paths=_ORG),
    *_text("work.TaskChecklistItem", "title", paths=("task__organization",)),
    *_text("work.Motion", "title", paths=_ORG),
    *_text("work.MotionChecklistItem", "title", paths=("motion__organization",)),
    *_text("work.FactionMeeting", "title", "location", "video_link", paths=_ORG),
    *_text("work.Termin", "title", "location", "video_url", paths=_ORG),
    *_text("work.Terminumfrage", "title", "location", paths=_ORG),
    *_text("work.AgendaSupplementaryDocument", "title", "url", paths=_ORG),
    *_text("work.SupportTicket", "subject", paths=_ORG),
    *_text("work.Notification", "title", paths=("recipient__organization",)),
    *_text("work.AgendaSpeechNote", "title", paths=_ORG),
    # Website der Organisation (Issue #1961): Adressen, Name und Angaben der Website
    *_text("work.Website", "domain", "api_url", "mcp_url", "name", paths=_ORG),
    *_text("work.Website", "angaben", paths=_ORG, form=Speicherform.JSON),
)

# --- Work: Namen, Prüfprotokolle, Namenskopien, Dateinamen, Schlagwörter (Issue #1695, Schritt 2c) -------------------
ENCRYPTED_FIELDS += (
    *_text(
        "work.FactionAttendance",
        "confirmed_final_by_name_snapshot",
        "guest_name",
        "invitation_error",
        "member_name_snapshot",
        "reminder_error",
        "rsvp_reminder_error",
        paths=("meeting__organization",),
    ),
    *_text("work.FactionAuditLog", "actor_label", "object_repr", "user_agent", "ip_address", paths=_ORG),
    *_text("work.FactionAuditLog", "changes", paths=_ORG, form=Speicherform.JSON),
    *_text(
        "work.MotionEmailSubmission",
        "subject",
        "submitted_by_name",
        "submitted_by_email",
        paths=("motion__organization",),
    ),
    *_text("work.MotionEmailSubmission", "attachment_names", paths=("motion__organization",), form=Speicherform.JSON),
    *_text("work.FactionMeetingSchedule", "default_location", "default_video_link", "name", paths=_ORG),
    *_text("work.MotionType", "description", "name", paths=_ORG),
    *_text("work.MotionType", "default_checklist", paths=_ORG, form=Speicherform.JSON),
    *_text(
        "work.OrganizationLetterhead",
        "address_block",
        "description",
        "font_family",
        "footer_text",
        "name",
        "sender_line",
        paths=_ORG,
    ),
    *_text("work.OrganizationLetterhead", "satz", paths=_ORG, form=Speicherform.JSON),
    *_text("work.FactionAgendaItem", "title", paths=("meeting__organization",)),
    *_text("work.FactionAgendaItem", "reference_links", paths=("meeting__organization",), form=Speicherform.JSON),
    *_text("work.FactionMeeting", "chaired_by_name_snapshot", "minute_taker_name_snapshot", paths=_ORG),
    *_text("work.FactionMeetingType", "name", paths=_ORG),
    *_text("work.FactionMeetingType", "settings", paths=_ORG, form=Speicherform.JSON),
    *_text(
        "work.FactionProtocolEntry",
        "action_assignee_name_snapshot",
        "speaker_name_snapshot",
        paths=("meeting__organization",),
    ),
    *_text("work.MotionDocument", "filename", "text_content", paths=("motion__organization",)),
    *_text("work.MotionEmailRecipient", "label", "email", paths=("submission__motion__organization",)),
    *_text("work.Notification", "link", paths=("recipient__organization",)),
    *_text("work.RisAnker", "frueherer_titel", paths=_ORG),
    *_text("work.RisAnker", "zurueckgelassen", paths=_ORG, form=Speicherform.JSON),
    *_text("work.AgendaSpeechNote", "content", paths=_ORG),
    *_text("work.AgendaSupplementaryDocument", "filename", paths=_ORG),
    *_text("work.FactionAgendaItemAttachment", "filename", paths=("agenda_item__meeting__organization",)),
    *_text("work.SupportTicketAttachment", "filename", paths=("ticket__organization",)),
    *_text("work.TaskAttachment", "filename", paths=("task__organization",)),
    *_text("work.DocumentFolder", "name", paths=_ORG),
    *_text("work.Koalition", "name", paths=_ORG),
    *_text("work.FactionMeetingException", "created_by_name", paths=("schedule__organization",)),
    *_text("work.FactionStandardAgendaItem", "title", paths=_ORG),
    *_text("work.Motion", "tags", paths=_ORG, form=Speicherform.JSON),
    *_text("work.Task", "tags", paths=_ORG, form=Speicherform.JSON),
    *_text("work.MotionTemplate", "name", paths=_ORG),
    *_text("work.TaskActivity", "details", paths=("task__organization",), form=Speicherform.JSON),
    *_text("work.TaskLabel", "name", paths=_ORG),
)

# --- Session: Verwaltung intern (Issue #1695, Schritt 2d) ------------------------------------------------------------
ENCRYPTED_FIELDS += (
    *_text("session.SessionAPIToken", "description", "name", "last_used_ip", paths=_SESSION),
    *_text(
        "session.SessionApplication", "submitter_name", "submitter_phone", "title", "submitter_email", paths=_SESSION
    ),
    *_text("session.SessionAttendance", "interruptions", paths=("meeting__tenant",), form=Speicherform.JSON),
    *_text("session.SessionAuditLog", "object_repr", "user_agent", "ip_address", paths=_SESSION),
    *_text("session.SessionAuditLog", "changes", paths=_SESSION, form=Speicherform.JSON),
    *_text("session.SessionCircularResolution", "title", paths=_SESSION),
    *_text("session.SessionDevice", "accessories", "inventory_number", "label", "serial_number", paths=_SESSION),
    *_text("session.SessionFile", "name", "text_content", "dms_adresse", "dms_kennung", paths=_SESSION),
    *_text("session.SessionFileBlob", "purge_reason", paths=_SESSION),
    *_text("session.SessionFileVersion", "name", "note", paths=_SESSION),
    *_text("session.SessionInvitationDispatch", "subject", paths=("meeting__tenant",)),
    *_text(
        "session.SessionInvitationRecipient",
        "error",
        "membership_role",
        "name",
        "email",
        paths=("dispatch__meeting__tenant",),
    ),
    *_text("session.SessionMonthlyRate", "legal_basis", "name", paths=_SESSION),
    *_text("session.SessionNiederschriftVorschlag", "vote_result", paths=("meeting__tenant",)),
    *_text("session.SessionPaperVersionFile", "name", paths=("version__tenant",)),
    *_text(
        "session.SessionProtocol", "approval_note", "chair_name", "content", "recorder_name", paths=("meeting__tenant",)
    ),
    *_text("session.SessionProtocolCorrection", "decision_note", "reason", paths=("protocol__meeting__tenant",)),
    *_text(
        "session.SessionProtocolCorrection", "changes", paths=("protocol__meeting__tenant",), form=Speicherform.JSON
    ),
    *_text("session.SessionReminderLog", "recipients", paths=_SESSION, form=Speicherform.JSON),
    *_text("session.SessionResolutionForwarding", "recipient", paths=("agenda_item__meeting__tenant",)),
    *_text("session.SessionRole", "description", "name", paths=_SESSION),
    *_text("session.SessionSubmissionUpload", "name", paths=_SESSION),
    *_text("session.SessionTextBlock", "title", paths=_SESSION),
)

# --- Session-Person: Namen (Issue #1695, Schritt 2e) ------------------------------------------------------------
ENCRYPTED_FIELDS += (
    *_text("session.SessionPerson", "title", "given_name", "family_name", "form_of_address", paths=_SESSION),
)

# --- Verwaltung: Einladungen (Issue #1695, Schritt 2f); gesucht wird unter den offenen nach dem Laden ---------------
ENCRYPTED_FIELDS += (
    *_text("tenants.UserInvitation", "email", paths=_ORG),
    *_text("session.SessionInvitation", "email", paths=_SESSION),
    *_text("session.SessionMandateInvitation", "email", paths=_SESSION),
    # Nachweis der Verpflichtung zur Verschwiegenheit bei zugewiesener Einsicht (Issue #761)
    *_text("session.SessionMandateAccess", "obligation_evidence", paths=_SESSION),
)

# --- Verwaltung: Organisationsdaten (Issue #1695, Schritt 2f); die Organisation mit ihrem eigenen Schlüssel ----------
ENCRYPTED_FIELDS += (
    *_text(
        "tenants.Organization",
        "address",
        "administration_email",
        "ai_anzeigename",
        "ai_base_url",
        "ai_model",
        "ai_verarbeitungsort",
        "coalition_name",
        "contact_email",
        "contact_phone",
        "description",
        "smtp_from_email",
        "smtp_from_name",
        "smtp_host",
        "smtp_username",
        "website",
        paths=(SELF,),
    ),
    *_text("tenants.Organization", "settings", paths=(SELF,), form=Speicherform.JSON),
    *_text("tenants.Role", "name", "description", paths=_ORG),
    *_text("tenants.Topic", "name", paths=_ORG),
    *_text("tenants.AdministrationContact", "label", "email", paths=_ORG),
    *_text("tenants.CouncilParty", "name", "short_name", "email", "contact_name", "contact_phone", paths=_ORG),
    # Der Session-Mandant mit seinem eigenen Schlüssel; Name und Slug bleiben Klartext (Kennung)
    *_text(
        "session.SessionTenant",
        "address",
        "contact_email",
        "contact_phone",
        "description",
        "hybrid_basis_reference",
        "oparl_license",
        "reference_label",
        "short_name",
        "website",
        paths=(SELF,),
    ),
    *_text("session.SessionTenant", "settings", paths=(SELF,), form=Speicherform.JSON),
    # Protokolldienst: Adresse des Dienstes und Nutzdaten der Meldungen bis zur Zustellung
    *_text("session.SessionProtokolldienst", "base_url", paths=_SESSION),
    *_text("session.SessionProtokolldienstMeldung", "payload", paths=("meeting__tenant",), form=Speicherform.JSON),
    # Ablage (Issue #154): Titel freier Ordner und Adresse der Akte im DMS
    *_text("session.SessionAkte", "titel", "dms_adresse", "dms_kennung", paths=_SESSION),
    *_text("session.SessionAktenplanEintrag", "kennzeichen", "titel", paths=_SESSION),
    # Übergabe an das DMS (Issue #154, Paket 5b): Kennung im DMS und Liste der übergebenen Dokumente
    *_text("session.SessionAblageUebergabe", "dms_kennung", paths=_SESSION),
    *_text("session.SessionAblageUebergabe", "dokumente", paths=_SESSION, form=Speicherform.JSON),
)

# --- Session: Inhaltstexte von Vorlagen, Fassungen, TOPs und Sitzungen (Issue #1695, Schritt 2g) --------------------
# Auch öffentliche: Bis zur Veröffentlichung sind sie es nicht, und die Veröffentlichung selbst liegt im Bürgerportal
ENCRYPTED_FIELDS += (
    *_text("session.SessionBody", "local_rules", paths=_SESSION, form=Speicherform.JSON),
    *_text("session.SessionOrganization", "default_meeting_location", "meeting_frequency", paths=_SESSION),
    *_text(
        "session.SessionMeeting",
        "cancellation_reason",
        "locality",
        "location",
        "postal_code",
        "public_access_note",
        "public_access_url",
        "room",
        "street_address",
        paths=_SESSION,
    ),
    *_text(
        "session.SessionAgendaItem",
        "implementation_public_note",
        "implementation_recipient",
        "protocol_note",
        "resolution_text",
        paths=("meeting__tenant",),
    ),
    *_text("session.SessionPaper", "financial_impact_note", "main_text", "resolution_text", paths=_SESSION),
    *_text(
        "session.SessionPaperVersion", "financial_impact_note", "main_text", "note", "resolution_text", paths=_SESSION
    ),
    *_text("session.SessionPaperVersion", "details", paths=_SESSION, form=Speicherform.JSON),
)

# --- Session: Titel von Sitzungen, TOPs, Vorlagen und Fassungen (Issue #1695, Schritt 2h) ----------------------------
# Ein nichtöffentlicher Betreff verrät oft schon den Inhalt (Personal-, Grundstücks- und Vergabesachen)
ENCRYPTED_FIELDS += (
    *_text("session.SessionMeeting", "name", paths=_SESSION),
    *_text("session.SessionAgendaItem", "name", paths=("meeting__tenant",)),
    *_text("session.SessionPaper", "name", paths=_SESSION),
    *_text("session.SessionPaperVersion", "name", paths=_SESSION),
)

# --- Session: Namen der Stammdaten (Issue #1695, Schritt 2i) ---------------------------------------------------------
# Körperschaft, Gremien, Wahlperioden, Nummernkreise und Standard-TOPs; sortiert wird nach dem Laden
ENCRYPTED_FIELDS += (
    *_text("session.SessionBody", "name", "short_name", paths=_SESSION),
    *_text("session.SessionOrganization", "name", "short_name", paths=_SESSION),
    *_text("session.SessionLegislativeTerm", "name", paths=_SESSION),
    *_text("session.SessionNumberRange", "name", paths=_SESSION),
    *_text("session.SessionStandardAgendaItem", "name", paths=_SESSION),
)

# --- Session: Vorlageneditor mit Vorlagenarten und Hausvorlagen (Issues #150, #1774) ---------------------------------
# Das Dokument einer Vorlage kann eingebettete Bilder enthalten; Briefkopf, Gliederung und Regeln sind Inhalte der
# Verwaltung und deshalb ebenso verschlüsselt
ENCRYPTED_FIELDS += (
    *_text("session.SessionPaper", "content_html", paths=_SESSION, batch_size=_LARGE),
    *_text("session.SessionPaperVersion", "content_html", paths=_SESSION, batch_size=_LARGE),
    *_text("session.SessionDocumentTemplate", "name", paths=_SESSION),
    *_text("session.SessionHouseTemplate", "name", "sender_line", "header_text", "footer_text", "font", paths=_SESSION),
    *_text("session.SessionHouseTemplate", "info_fields", "sections", paths=_SESSION, form=Speicherform.JSON),
    *_text("session.SessionPaperKind", "name", "short_name", paths=_SESSION),
    *_text("session.SessionPaperKind", "rules", paths=_SESSION, form=Speicherform.JSON),
)

#: Binärfelder ohne verschlüsselten Inhalt – jeweils mit Begründung
UNENCRYPTED_BINARY_FIELDS: dict[str, str] = {
    "insight_core.TileCache.tile_data": "Kartenkacheln aus öffentlichen Geodaten",
    "accounts.WebAuthnCredential.public_key": "öffentlicher Schlüssel eines Sicherheitsschlüssels, kein Geheimnis",
    "insight_search.Abschnitt.pruefsumme": (
        "Prüfsumme (16 Byte SHA-256) eines eingebetteten Abschnitts öffentlicher RIS-Daten, kein Inhalt (Issue #1694)"
    ),
    "insight_core.SitemapDatei.eintraege": (
        "gepackte Adressen und Änderungsdaten der öffentlichen Sitemaps, dieselben wie unter /sitemap-….xml (Issue #1934)"
    ),
    "work.Motion.yjs_document_legacy": (
        "frühere Klartextspalte des Editor-Zustands; die Migration work/0057 verschlüsselt sie in "
        "yjs_document_encrypted, danach enthält sie nur eine Markierung (leer). Entfällt mit einer Folgeversion"
    ),
}


def fields_of_kind(*kinds: KeyKind) -> tuple[EncryptedField, ...]:
    return tuple(entry for entry in ENCRYPTED_FIELDS if entry.kind in kinds)
