# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Was in den Gesamtexport gehört, was begründet fehlt und was persönlich bleibt (Issue #1795).

Ausgangspunkt ist das Verzeichnis der Mandantenmodelle (``verzeichnis.modelle``): Alles darin wird exportiert, mit allen
Feldern. Hier stehen nur die Abweichungen, jede mit Grund:

- ``AUSGENOMMEN``: Modelle, die keine Inhalte der Organisation tragen (Zugänge, abgeleitete Daten, Postausgang).
- ``FELDER_AUSGENOMMEN``: Geheimnisse und Prüfwerte in sonst exportierten Modellen. Ein Export mit Zugangsdaten wäre
  ein Generalschlüssel in fremder Hand.
- ``PERSOENLICH``: Datensätze, die laut Oberfläche nur eine Person sieht (private Notiz, privates Dokument). Der Export
  nennt sie mit Kennung und Inhaber, aber ohne Inhalt; jede Person bekommt ihren Teil über „Daten & Datenschutz“.
- ``WEGE``: Weg zum Mandanten, wo er sich nicht eindeutig aus Pflicht-Fremdschlüsseln ergibt.

``tests/test_vollstaendigkeit.py`` schlägt fehl, sobald ein neues Modell keinen Weg zum Mandanten hat, ein Feld wie ein
Geheimnis heißt, ohne hier zu stehen, oder ein Eintrag nicht mehr zum Modell passt.
"""

from __future__ import annotations

from typing import Final

from django.db.models import Q

ORGANISATION: Final = "tenants.Organization"
MANDANT: Final = "session.SessionTenant"

_ZUGANG = (
    "Zugang einer Person oder eines Geräts; gilt nur in dieser Installation und wäre in anderer Hand ein Schlüssel"
)
_ABGELEITET = "aus anderen Daten im Export berechnet; entsteht dort neu"
_ZUSTELLUNG = "Zustand einer laufenden Zustellung; der zugehörige Inhalt steht bei seinem Objekt im Export"
_E2E = (
    "Schlüssel und Geräte der Ende-zu-Ende-Verschlüsselung einer Person; nur sie kann damit lesen. Die verschlüsselten "
    "Inhalte selbst stehen im Export"
)
_EXPORT = "Export der Daten selbst, kein Inhalt der Organisation"

#: Mandantenmodelle, die nicht im Export stehen → Grund
AUSGENOMMEN: Final[dict[str, str]] = {
    "common.MailOutbox": _ZUSTELLUNG,
    # --- Zugänge und Geräte ---
    "work.CalendarFeedToken": _ZUGANG,
    "work.KalenderGeraet": _ZUGANG,
    "work.PushGeraet": _ZUGANG,
    "work.E2EGeraet": _E2E,
    "work.E2EEinmalschluessel": _E2E,
    "work.E2ESignierschluessel": _E2E,
    "work.E2EGeraeteNachricht": _E2E,
    "work.E2EAenderung": _E2E,
    "work.E2ESicherung": _E2E,
    "work.E2ESicherungsSitzung": _E2E,
    "work.E2ETresor": _E2E,
    # --- Abgeleitet oder Zustand ---
    "work.SuchEintrag": _ABGELEITET,
    "work.SuchStand": _ABGELEITET,
    "work.SuchSchnappschuss": _ABGELEITET,
    "work.Freigabezaehler": "Zähler einer Mengenbegrenzung beim Teilen; ohne Inhalt",
    "work.Notification": "Hinweis an eine Person zu einem Objekt, das selbst im Export steht; steht im Export der Person",
    "session.SessionMeetingPackage": "Sitzungsmappe, zusammengestellt aus Unterlagen, die einzeln im Export stehen",
    "session.SessionProtokolldienstMeldung": _ZUSTELLUNG,
    "session.SessionSubmissionUpload": (
        "vorab hochgeladene Datei einer einreichenden Person bis zur Einreichung; danach steht sie als Anlage im Export"
    ),
    # --- Exporte ---
    "work.DataExport": _EXPORT,
    "work.Gesamtexport": _EXPORT,
    "session.SessionGesamtexport": _EXPORT,
}

#: Prüfprotokolle: Sie bekommt nur, wer sie auch exportieren darf (``Exportauftrag.includes_audit_log``)
PRUEFPROTOKOLLE: Final[frozenset[str]] = frozenset({"session.SessionAuditLog"})
OHNE_PRUEFPROTOKOLL: Final = "nur mit dem Recht, das Prüfprotokoll zu exportieren"

_GEHEIMNIS = "Zugangsdaten oder Token; gelten nur in dieser Installation"
_SCHLUESSEL = "Schlüssel dieser Installation; die Inhalte stehen entschlüsselt im Export"
_PRUEFWERT = "technischer Prüfwert ohne Inhalt"

#: Felder exportierter Modelle, die fehlen → Grund. Eingepackte Datenschlüssel (``<datei>_schluessel``) fehlen immer
FELDER_AUSGENOMMEN: Final[dict[str, str]] = {
    "tenants.Organization.encryption_key": _SCHLUESSEL,
    "tenants.Organization.encryption_key_previous": _SCHLUESSEL,
    "tenants.Organization.smtp_password_encrypted": _GEHEIMNIS,
    "tenants.Organization.ai_api_key_encrypted": _GEHEIMNIS,
    "tenants.UserInvitation.token": _GEHEIMNIS,
    "work.FactionAttendanceCertificate.token": _GEHEIMNIS,
    "work.FactionPublicApiAccess.token": _GEHEIMNIS,
    "work.AnfrageEingang.kennung": _GEHEIMNIS,
    "work.AdministrationConnection.token_hash": _GEHEIMNIS,
    "work.AdministrationConnection.token_prefix": _GEHEIMNIS,
    "work.AdministrationConnection.token_encrypted": _GEHEIMNIS,
    "work.MotionEmailRecipient.confirmation_nonce": _GEHEIMNIS,
    "work.Website.key_encrypted": _GEHEIMNIS,
    "work.FactionNotesState.yjs_encrypted": "Bearbeitungsstand des Live-Mitschreibens; der Text steht beim TOP",
    "work.Motion.yjs_document_encrypted": "Bearbeitungsstand des Editors; der Text steht in „content“",
    "work.Motion.yjs_document_legacy": "leer; frühere Ablage des Bearbeitungsstands",
    "session.SessionTenant.encryption_key": _SCHLUESSEL,
    "session.SessionTenant.encryption_key_previous": _SCHLUESSEL,
    "session.SessionInvitation.token": _GEHEIMNIS,
    "session.SessionPerson.personenschluessel": _SCHLUESSEL,
    # Kontakt- und Bankdaten stehen im Export einmal, gleich in welcher der beiden Ablagen (``PERSON_UMZUG``) sie liegen
    "session.SessionPerson.telefon": "steht in „phone“",
    "session.SessionPerson.anschrift": "steht in „address“",
    "session.SessionPerson.kontoinhaber": "steht in „bank_account_holder“",
    "session.SessionPerson.iban": "steht in „bank_iban“",
    "session.SessionPerson.bic": "steht in „bank_bic“",
    "session.SessionInvitationRecipient.response_nonce": _GEHEIMNIS,
    "session.SessionAPIToken.token": _GEHEIMNIS,
    "session.SessionAPIToken.token_prefix": _GEHEIMNIS,
    "session.SessionApplication.content_digest": _PRUEFWERT,
    "session.SessionFileBlob.pdf": "aus der Office-Datei erzeugte Ansicht; das Original steht in „file“",
    "session.SessionReminderLog.dedup_key": _PRUEFWERT,
    "session.SessionProtokolldienst.api_key_encrypted": _GEHEIMNIS,
    "session.SessionAnmeldedienst.oidc_client_secret_encrypted": _GEHEIMNIS,
}

#: Felder, die wie ein Geheimnis heißen, aber keines sind (der Vollständigkeitstest fragt nach jedem)
KEIN_GEHEIMNIS: Final[frozenset[str]] = frozenset(
    {
        "tenants.Organization.ai_token_limit_daily",
        "tenants.Organization.ai_token_limit_weekly",
        "tenants.Organization.ai_token_limit_monthly",
        "work.OrganizationAITokenUsage.tokens_used",
        # Glieder der Hash-Kette: Damit lässt sich das Prüfprotokoll auch außerhalb von mandari nachrechnen
        "work.FactionAuditLog.prev_hash",
        "work.FactionAuditLog.entry_hash",
        "session.SessionAuditLog.prev_hash",
        "session.SessionAuditLog.entry_hash",
        "work.MotionAdministrationEvent.key",
        "work.NotificationPreference.email_digest",
        "work.RisAnker.geprueft_am",
        "session.SessionApplication.submitted_via_token",
    }
)

#: Name im Export für verschlüsselte Felder, neben denen es ein gleichnamiges offenes gibt
FELDNAMEN: Final[dict[str, str]] = {
    "work.AgendaSpeechNote.content_encrypted": "speech",
    "session.SessionAgendaItem.resolution_text_encrypted": "resolution_text_nonpublic",
    "session.SessionAgendaItem.protocol_note_encrypted": "protocol_note_nonpublic",
    "session.SessionProtocol.content_encrypted": "content_nonpublic",
    "session.SessionProtocolCorrection.reason_encrypted": "reason_nonpublic",
}

#: Nur für eine Person bestimmt: Modell → Bedingung. Kinder eines Objekts erben sie über den Fremdschlüssel
PERSOENLICH: Final[dict[str, Q]] = {
    "work.AgendaPrivateNote": Q(),
    "work.AgendaSpeechNote": Q(is_shared=False),
    "work.PaperComment": Q(visibility="private"),
    # Notizen aus der Zeit vor dem Umbau der Vorbereitung tragen noch „private“; lesen kann sie nur, wer sie schrieb
    "work.AgendaItemNote": Q(visibility="private"),
    "work.Motion": Q(visibility="private"),
    "work.Task": Q(visibility="private"),
    "work.Termin": Q(visibility="private"),
}

#: Weg zum Mandanten, wo ihn die Pflicht-Fremdschlüssel nicht eindeutig hergeben
WEGE: Final[dict[str, str]] = {
    # Vor dem Umbau der Vorbereitung gehörte die Position einer Person; die Spalte ist seitdem gefüllt, aber noch nullbar
    "work.AgendaItemPosition": "organization",
}
