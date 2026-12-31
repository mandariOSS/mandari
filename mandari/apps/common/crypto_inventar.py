# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Inventar der Daten, die eine Organisation (Work) oder ein Session-Mandant erstellt (Issue #1695).

Ziel ist, dass alle Inhalte einer Organisation verschlüsselt gespeichert sind. Jedes Inhaltsfeld eines
Mandantenmodells steht deshalb an genau einer von drei Stellen:

1. **verschlüsselt** – im Verzeichnis ``apps/common/crypto_registry.py`` (``ENCRYPTED_FIELDS``; Dateifelder, die nur
   den Speichernamen eines verschlüsselten Dateifelds nennen und über dieses lesen, in ``DATEI_VERWEISE``),
2. **bewusst Klartext** – hier in ``KLARTEXT_BEGRUENDET``, mit Grund (Kennung, Prüfwert, Darstellung,
   technischer Zustand, Einstellung, öffentlich bestimmt …),
3. **noch zu verschlüsseln** – in ``apps/common/klartext_offen.json``. Diese Liste darf nur kürzer werden:
   ``scripts/check_klartext_ratchet.py`` lehnt in der CI jeden neuen Eintrag gegenüber dem Basisstand ab.

``apps/common/tests/test_crypto_inventar.py`` schlägt fehl, sobald ein neues Inhaltsfeld an keiner der drei
Stellen steht, ein Eintrag nicht mehr zum Modell passt oder ein Feld der offenen Liste inzwischen
verschlüsselt ist (dann aus der Liste streichen). Wer ein neues Inhaltsfeld anlegt, legt es verschlüsselt an.
Ein umbenanntes Feld oder Modell gilt als neu: Umbenennen heißt verschlüsseln.

Auch ``KLARTEXT_BEGRUENDET`` darf in einem Pull Request nicht wachsen; eine neue Ausnahme braucht die Freigabe der
Projektleitung (Label ``klartext-freigabe`` am Pull Request, ``scripts/check_klartext_ratchet.py``).

**Inhaltsfeld** ist jedes Text-, Zeichen-, JSON-, Datei- und IP-Adressfeld ohne feste Auswahlwerte (``choices``)
eines Modells der Apps ``work``, ``tenants`` und ``session`` oder eines Modells mit einem Fremdschlüssel auf ein
Modell dieser Apps. Felder mit festen Auswahlwerten (Status, Art, Rolle) enthalten
keinen freien Inhalt. Modelle dieser Apps, die keine Daten einer Organisation sind, stehen mit Grund in
``PLATTFORMMODELLE``. Binärfelder prüft bereits ``test_crypto_registry.py``.

Übersicht und Begründungen für Menschen: ``docs/KRYPTOKONZEPT.md``, Abschnitt 1.1.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from django.apps import apps
from django.db import models

#: Apps, deren Modelle grundsätzlich Daten einer Organisation oder eines Session-Mandanten tragen
MANDANTEN_APPS: tuple[str, ...] = ("work", "tenants", "session")

#: Mandantenmodelle; ein Modell mit Fremdschlüssel auf eines davon gehört ins Inventar, gleich in welcher App
MANDANTEN: tuple[str, ...] = ("tenants.Organization", "session.SessionTenant")

#: Liste der Inhaltsfelder, die noch im Klartext stehen (darf nur kürzer werden)
OFFEN_DATEI = Path(__file__).with_name("klartext_offen.json")

#: Modelle der Mandanten-Apps, die keine Daten einer Organisation sind
PLATTFORMMODELLE: dict[str, str] = {
    "session.SessionStateProfile": "Landesprofil zum Sitzungsrecht, plattformweit gepflegt",
    "session.SessionStateProfileVersion": "Fassung eines Landesprofils, plattformweit gepflegt",
    "session.SessionTenantGroup": "Verbund mehrerer Mandanten, vom Betreiber angelegt",
    "session.SessionTenantGroupMembership": "Zuordnung eines Mandanten zu einem Verbund, vom Betreiber angelegt",
    "tenants.PartyGroup": "Verzeichnis der Parteien, plattformweit gepflegt",
    "tenants.Permission": "Katalog der Rechte, vom Programm vorgegeben",
    "work.KnowledgeBaseArticle": "Hilfeartikel der Plattform",
    "work.KnowledgeBaseCategory": "Rubrik der Hilfeartikel der Plattform",
    "work.ArticleFeedback": "Rückmeldung zu einem Hilfeartikel der Plattform, keiner Organisation zugeordnet",
}

# --- Gründe für Klartext ------------------------------------------------------------------------------------
# Vorgabe (02.12.2026): verschlüsselt wird alles, was eine Organisation erstellt. Klartext bleiben nur Metadaten,
# die technisch zwingend lesbar sein müssen – Kennungen, Prüfwerte, Schalter – und was nicht die Organisation,
# sondern das Programm oder der Betreiber erzeugt. Zeitstempel, Zahlen, Wahrheitswerte und Fremdschlüssel sind
# keine Inhaltsfelder und stehen deshalb hier nicht.

KENNUNG = "Kennung für Adressen, Nachschlagen oder Eindeutigkeit (Kurzname, Nummer, amtlicher Schlüssel)"
PRUEFWERT = "Prüfsumme, Fingerabdruck, Hash oder Zufallswert eines Tokens (apps/common/tokens.py); kein Inhalt"
DARSTELLUNG = "Darstellung ohne Inhalt (Farbe, Symbol)"
TECHNIK = "vom Programm erzeugter technischer Zustand (MIME-Typ, Fehlerklasse, Weg, Auftrag, Kennungen)"
SCHALTER = "Schalter und Regeln, die das Programm bei jeder Anfrage auswertet; keine Inhalte"
PROTOKOLL = "Glied der Hash-Kette des Prüfprotokolls oder Art des Eintrags; kein Inhalt"
BETREIBER = "vom Betreiber vergeben (Abrechnung, Bereitstellung); keine Daten der Organisation"
KUNDENNAME = "Name des Kunden: für Betrieb, Abrechnung und Unterstützung durch den Betreiber nötig"
OEFFENTLICH = "öffentlich ausgeliefert, auch ohne Anmeldung (Bürgerportal, Anmeldeseiten); kein vertraulicher Inhalt"

ENDE_ZU_ENDE = (
    "Ende-zu-Ende-Verschlüsselung (Issue #1697): Chiffrat, öffentlicher Schlüssel oder Kennung des Protokolls; "
    "den Klartext kennen nur die Geräte der Mitglieder"
)

#: Inhaltsfelder, die bewusst im Klartext bleiben – jeweils mit Grund
KLARTEXT_BEGRUENDET: dict[str, str] = {
    # --- common -----------------------------------------------------------------------------------------------
    "common.MailOutbox.kind": TECHNIK,
    "common.MailOutbox.idempotency_key": TECHNIK,
    "common.MailOutbox.task_id": TECHNIK,
    "common.MailOutbox.route": TECHNIK,
    "common.MailOutbox.error_code": TECHNIK,
    # --- tenants ----------------------------------------------------------------------------------------------
    "tenants.CouncilParty.color": DARSTELLUNG,
    "tenants.Organization.name": KUNDENNAME,
    "tenants.Organization.slug": KENNUNG,
    "tenants.Organization.primary_color": DARSTELLUNG,
    "tenants.Organization.secondary_color": DARSTELLUNG,
    "tenants.Organization.registration_email_domains": SCHALTER,
    "tenants.Organization.plan": BETREIBER,
    "tenants.Organization.billing_reference": BETREIBER,
    "tenants.Organization.provisioning_ref": BETREIBER,
    "tenants.Role.color": DARSTELLUNG,
    "tenants.UserInvitation.token": PRUEFWERT,
    # Blind-Index (HMAC) der verschlüsselten Adresse eines Beschluss-Abos: Wiederfinden und Eindeutigkeit (#1696)
    "insight_core.DecisionSubscription.email_index": PRUEFWERT,
    # --- work -------------------------------------------------------------------------------------------------
    # Ende-zu-Ende-Verschlüsselung (Issue #1697, docs/ENDE_ZU_ENDE.md): Der Server speichert und verteilt nur
    # Chiffrat und öffentliche Schlüssel; serverseitig zu verschlüsseln brächte keinen Schutz.
    "work.E2EAenderung.kennung": ENDE_ZU_ENDE,
    "work.E2EEinmalschluessel.key_id": ENDE_ZU_ENDE,
    "work.E2EEinmalschluessel.schluessel": ENDE_ZU_ENDE,
    "work.E2EGeraet.bezeichnung": TECHNIK,
    "work.E2EGeraet.device_id": ENDE_ZU_ENDE,
    "work.E2EGeraet.schluessel": ENDE_ZU_ENDE,
    "work.E2EGeraeteNachricht.absender": ENDE_ZU_ENDE,
    "work.E2EGeraeteNachricht.inhalt": ENDE_ZU_ENDE,
    "work.E2EGeraeteNachricht.typ": TECHNIK,
    "work.E2ESicherung.algorithmus": TECHNIK,
    "work.E2ESicherung.auth_data": ENDE_ZU_ENDE,
    "work.E2ESicherungsSitzung.daten": ENDE_ZU_ENDE,
    "work.E2ESicherungsSitzung.raum": ENDE_ZU_ENDE,
    "work.E2ESicherungsSitzung.sitzung": ENDE_ZU_ENDE,
    "work.E2ESignierschluessel.schluessel": ENDE_ZU_ENDE,
    "work.E2ETresor.inhalt": ENDE_ZU_ENDE,
    "work.TaskActivity.e2e_inhalt": ENDE_ZU_ENDE,
    "work.AgendaItemNote.e2e_inhalt": ENDE_ZU_ENDE,
    "work.E2ETresor.vorher": ENDE_ZU_ENDE,
    "work.MotionComment.e2e_inhalt": ENDE_ZU_ENDE,
    "work.PaperComment.e2e_inhalt": ENDE_ZU_ENDE,
    "work.AdministrationConnection.token_hash": PRUEFWERT,
    "work.AdministrationConnection.token_prefix": PRUEFWERT,
    "work.AgendaSupplementaryDocument.mime_type": TECHNIK,
    "work.CalendarFeedToken.token": PRUEFWERT,
    "work.DataExport.file_path": TECHNIK,
    "work.DataExport.error_message": TECHNIK,
    "work.FactionAgendaItemAttachment.mime_type": TECHNIK,
    "work.FactionAgendaItem.number": KENNUNG,
    "work.FactionAttendanceCertificate.token": PRUEFWERT,
    "work.FactionAttendanceCertificate.checksum": PRUEFWERT,
    "work.FactionAuditLog.model_name": PROTOKOLL,
    "work.FactionAuditLog.prev_hash": PROTOKOLL,
    "work.FactionAuditLog.entry_hash": PROTOKOLL,
    "work.FactionNotesState.stand": PRUEFWERT,
    "work.FactionPublicApiAccess.token": PRUEFWERT,
    "work.FactionPublicApiAccess.allowed_origins": SCHALTER,
    "work.KiGuthabenBuchung.referenz": BETREIBER,
    "work.KiGuthabenBuchung.notiz": BETREIBER,
    "work.MotionAdministrationEvent.key": TECHNIK,
    "work.MotionDocument.mime_type": TECHNIK,
    "work.MotionEmailRecipient.confirmation_nonce": PRUEFWERT,
    "work.MotionType.slug": KENNUNG,
    "work.MotionType.icon": DARSTELLUNG,
    "work.MotionType.color": DARSTELLUNG,
    "work.Notification.event_key": TECHNIK,
    # Kennungen, Status, Zähler und Schalter, Abfragen filtern per JSON darauf; bei Ankündigungen (#857) dazu der
    # Linktext des Betreibers (``manage.py work_ankuendigung``): ein Plattformtext, für alle Empfänger gleich, kein
    # Inhalt von Organisationen oder Personen (Entscheidung 03.12.2026, Linktext 05.12.2026). Deren Texte stehen in
    # ``title`` und ``message`` (verschlüsselt), nie hier.
    "work.Notification.metadata": TECHNIK,
    "work.NotificationPreference.type_settings": SCHALTER,
    "work.RisAnker.kennung": KENNUNG,
    "work.RisNeuzuordnung.ergebnis": TECHNIK,
    "work.RisNeuzuordnung.verschoben": TECHNIK,
    "work.RisNeuzuordnung.konflikte": TECHNIK,
    "work.RisNeuzuordnung.juenger": TECHNIK,
    "work.SupportTicketAttachment.mime_type": TECHNIK,
    "work.TaskAttachment.mime_type": TECHNIK,
    # --- session ----------------------------------------------------------------------------------------------
    "session.SessionAPIToken.token": PRUEFWERT,
    "session.SessionAPIToken.token_prefix": PRUEFWERT,
    "session.SessionAPIToken.allowed_ips": SCHALTER,
    "session.SessionAgendaItem.number": KENNUNG,
    "session.SessionAgendaItem.resolution_number": KENNUNG,
    "session.SessionAllowance.currency": SCHALTER,
    "session.SessionAllowance.export_reference": KENNUNG,
    "session.SessionAllowanceRate.currency": SCHALTER,
    # Anmeldedienst (Single Sign-on, Issue #95): Einrichtung, die das Programm bei jeder Anmeldung auswertet, und
    # Kennungen des Identitätsdienstes; das Client-Secret ist verschlüsselt
    "session.SessionAnmeldedienst.display_name": DARSTELLUNG,
    "session.SessionAnmeldedienst.oidc_issuer": KENNUNG,
    "session.SessionAnmeldedienst.oidc_client_id": KENNUNG,
    "session.SessionAnmeldedienst.oidc_scopes": SCHALTER,
    "session.SessionAnmeldedienst.saml_metadata_url": KENNUNG,
    "session.SessionAnmeldedienst.saml_metadata": TECHNIK,
    "session.SessionAnmeldedienst.saml_idp_entity_id": KENNUNG,
    "session.SessionAnmeldedienst.email_attribute": SCHALTER,
    "session.SessionAnmeldedienst.groups_attribute": SCHALTER,
    "session.SessionAnmeldedienst.allowed_domains": SCHALTER,
    "session.SessionAnmeldedienst.confirmed_domains": BETREIBER,
    "session.SessionAnmeldedienst.group_roles": SCHALTER,
    "session.SessionAnmeldedienst.mfa_values": SCHALTER,
    "session.SessionApplication.reference": KENNUNG,
    "session.SessionApplication.content_digest": PRUEFWERT,
    "session.SessionAuditLog.model_name": PROTOKOLL,
    "session.SessionAuditLog.prev_hash": PROTOKOLL,
    "session.SessionAuditLog.entry_hash": PROTOKOLL,
    "session.SessionBody.slug": KENNUNG,
    "session.SessionBody.ags": KENNUNG,
    "session.SessionBody.rgs": KENNUNG,
    "session.SessionCircularResolution.reference": KENNUNG,
    "session.SessionFile.mime_type": TECHNIK,
    "session.SessionFileBlob.sha256": PRUEFWERT,
    "session.SessionFileVersion.mime_type": TECHNIK,
    "session.SessionInvitation.token": PRUEFWERT,
    "session.SessionInvitationRecipient.response_nonce": PRUEFWERT,
    "session.SessionMeetingPackage.fingerprint": PRUEFWERT,
    "session.SessionMeetingPackage.contents": TECHNIK,
    "session.SessionMeetingPackage.error": TECHNIK,
    "session.SessionMonthlyAllowance.export_reference": KENNUNG,
    "session.SessionNumberCounter.scope": KENNUNG,
    "session.SessionNumberRange.prefix": KENNUNG,
    "session.SessionNumberRange.pattern": SCHALTER,
    "session.SessionNumberRange.paper_types": SCHALTER,
    "session.SessionNumberRange.sub_pattern": SCHALTER,
    "session.SessionOParlTombstone.oparl_type": TECHNIK,
    "session.SessionOrganization.allowance_currency": SCHALTER,
    "session.SessionPaper.reference": KENNUNG,
    "session.SessionPaperVersion.status": TECHNIK,
    "session.SessionPaperVersion.previous_status": TECHNIK,
    "session.SessionPaperVersion.fingerprint": PRUEFWERT,
    "session.SessionPaperVersion.reference": KENNUNG,
    "session.SessionPaperVersionFile.mime_type": TECHNIK,
    "session.SessionPaperVersionFile.sha256": PRUEFWERT,
    "session.SessionProtokolldienst.last_error": TECHNIK,
    "session.SessionProtokolldienstMeldung.error_code": TECHNIK,
    "session.SessionReminderLog.dedup_key": TECHNIK,
    "session.SessionRole.color": DARSTELLUNG,
    "session.SessionRole.rechte": SCHALTER,  # nur Kennungen des Rechtekatalogs (Issue #775)
    # Konto beim Anmeldedienst: Aussteller und Kennung zum Nachschlagen bei der Anmeldung, zuletzt vergebene Rollen
    "session.SessionSsoKonto.issuer": KENNUNG,
    "session.SessionSsoKonto.subject": KENNUNG,
    "session.SessionSsoKonto.roles": TECHNIK,
    "session.SessionSubmissionUpload.client_id": TECHNIK,
    "session.SessionSubmissionUpload.mime_type": TECHNIK,
    "session.SessionSubmissionUpload.sha256": PRUEFWERT,
    "session.SessionSubmissionUpload.used_for_key": TECHNIK,
    "session.SessionTenant.name": KUNDENNAME,
    "session.SessionTenant.slug": KENNUNG,
    "session.SessionTenant.ags": KENNUNG,
    "session.SessionTenant.primary_color": DARSTELLUNG,
    "session.SessionTenant.secondary_color": DARSTELLUNG,
    # Wappen bzw. Logo im Bürgerportal und auf den Anmeldeseiten (Entscheidung 03.12.2026)
    "session.SessionTenant.logo": OEFFENTLICH,
    "session.SessionTenant.dcat_contributor_id": KENNUNG,
    "session.SessionTenant.reminder_settings": SCHALTER,
    "session.SessionUser.settings": SCHALTER,
}

#: Feldtypen mit möglichem Inhalt
INHALTSTYPEN: tuple[type[models.Field[Any, Any]], ...] = (
    models.CharField,
    models.TextField,
    models.JSONField,
    models.FileField,
    models.GenericIPAddressField,
)


def _hat_mandantenbezug(model: type[models.Model]) -> bool:
    """Modell der Mandanten-Apps oder mit Fremdschlüssel auf ein Modell dieser Apps (etwa den Mandanten selbst)."""
    if model._meta.app_label in MANDANTEN_APPS:
        return True
    return any(
        isinstance(feld, models.ForeignKey)
        and feld.related_model is not None
        and not isinstance(feld.related_model, str)
        and feld.related_model._meta.app_label in MANDANTEN_APPS
        for feld in model._meta.concrete_fields
    )


def inhaltsfelder() -> Iterator[tuple[str, models.Field[Any, Any]]]:
    """Alle Inhaltsfelder der Mandantenmodelle als (``app.Modell.feld``, Feld), ohne Plattformmodelle."""
    for model in apps.get_models():
        if model._meta.label in PLATTFORMMODELLE or not _hat_mandantenbezug(model):
            continue
        for feld in model._meta.concrete_fields:
            if isinstance(feld, models.BinaryField) or not isinstance(feld, INHALTSTYPEN) or feld.choices:
                continue
            yield f"{model._meta.label}.{feld.name}", feld


@cache
def noch_offen() -> frozenset[str]:
    """Inhaltsfelder, die noch im Klartext stehen (``klartext_offen.json``)."""
    return frozenset(json.loads(OFFEN_DATEI.read_text(encoding="utf-8")))


#: Kurzbezeichnung der Gründe für die Übersicht
GRUND_KURZ: dict[str, str] = {
    KENNUNG: "Kennung",
    PRUEFWERT: "Prüfwert",
    DARSTELLUNG: "Darstellung",
    TECHNIK: "Technik",
    SCHALTER: "Schalter",
    PROTOKOLL: "Protokollkette",
    BETREIBER: "Betreiber",
    KUNDENNAME: "Kundenname",
    OEFFENTLICH: "Öffentlich",
}

BEREICHE: dict[str, str] = {"work": "Work", "tenants": "Organisation", "session": "Session"}


@dataclass
class Modellstand:
    """Stand eines Modells: verschlüsselte, begründete und noch offene Inhaltsfelder."""

    verschluesselt: list[str] = field(default_factory=list)
    begruendet: list[tuple[str, str]] = field(default_factory=list)
    offen: list[str] = field(default_factory=list)


def uebersicht() -> dict[str, Modellstand]:
    """Stand je Modell (``app.Modell``): Grundlage für ``manage.py krypto_inventar`` und das Kryptokonzept."""
    from apps.common.crypto_registry import DATEI_VERWEISE, ENCRYPTED_FIELDS, KeyKind

    stand: dict[str, Modellstand] = defaultdict(Modellstand)
    verschluesselt = set()
    for entry in ENCRYPTED_FIELDS:
        if entry.kind is KeyKind.TENANT:
            stand[entry.model].verschluesselt.append(entry.field)
            verschluesselt.add(entry.label)
    for label in DATEI_VERWEISE:
        model, name = label.rsplit(".", 1)
        stand[model].verschluesselt.append(name)
        verschluesselt.add(label)
    for label, _feld in inhaltsfelder():
        model, name = label.rsplit(".", 1)
        if label in verschluesselt:
            continue
        if label in KLARTEXT_BEGRUENDET:
            stand[model].begruendet.append((name, GRUND_KURZ.get(KLARTEXT_BEGRUENDET[label], "Grund")))
        elif label in noch_offen():
            stand[model].offen.append(name)
    return dict(sorted(stand.items()))


def bereich(model: str) -> str:
    return BEREICHE.get(model.split(".", 1)[0], "Gemeinsam")
