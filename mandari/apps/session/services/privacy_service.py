# SPDX-License-Identifier: AGPL-3.0-or-later
"""
DSGVO-Paket für das Session RIS (Issue #43).

- **Aufbewahrungsfristen** je Datenart in den Mandanten-Einstellungen
  (0 = Frist deaktiviert, es wird nichts gelöscht):
  * persons_years: Kontakt-/Bankdaten ausgeschiedener Mandatsträger
  * audit_years: Audit-Log-Einträge
  * archive_years: Archivpakete des Audit-Logs (ab Ablage des Pakets, Issue #366)
  * np_content_years: nicht-öffentliche Inhalte (NÖ-Protokollteil,
    NÖ-Texte der TOPs, NÖ-Angaben der Berichtigungen, interne Sitzungsnotizen)
- **Anonymisierungs-/Löschlauf** (:func:`run_privacy_purge`): entfernt
  nach Fristablauf Kontakt- und Bankdaten ausgeschiedener Personen —
  der NAME bleibt erhalten, damit historische Beschlüsse und Protokolle
  nachvollziehbar bleiben. Jeder Lauf wird nachweisbar auditiert.
- **Betroffenenauskunft** (:func:`subject_access_export`): Export aller
  zu einer Person gespeicherten Daten (Art. 15 DSGVO). Bankdaten werden
  nur mit der Berechtigung manage_allowances entschlüsselt.

Dokumentation: docs/DATENSCHUTZ.md#3-löschkonzept, docs/DATENSCHUTZ.md#1-muster-auftragsverarbeitungsvertrag-avv-für-mandari-session,
docs/DATENSCHUTZ.md#2-technische-und-organisatorische-maßnahmen-tom.
"""

import contextlib
import logging
from typing import Any, cast

from django.utils import timezone

from apps.common.feldverschluesselung import sortiert

from . import mandatsrechte

logger = logging.getLogger(__name__)

# Defaults (Jahre); 0 = deaktiviert. Orientierung: gängige kommunale
# Aufbewahrungsempfehlungen — verbindlich sind die örtlichen Satzungen.
PRIVACY_DEFAULTS = {
    "persons_years": 0,
    "audit_years": 0,
    "archive_years": 0,
    "np_content_years": 0,
    "notice": "",
    # Lesezugriffe auf nichtöffentliche Inhalte protokollieren (Issue #221), Standard: an
    "read_logging": True,
}


#: Fristen in Jahren (0 bis 100) in den Mandanten-Einstellungen
RETENTION_KEYS = ("persons_years", "audit_years", "archive_years", "np_content_years")


def get_privacy_settings(tenant) -> dict:
    """Datenschutz-Einstellungen des Mandanten (mit Defaults)."""
    stored = (tenant.settings or {}).get("privacy", {})
    if not isinstance(stored, dict):
        stored = {}
    result = dict(PRIVACY_DEFAULTS)
    for key in RETENTION_KEYS:
        with contextlib.suppress(TypeError, ValueError):
            result[key] = max(0, min(int(stored.get(key, result[key])), 100))
    result["notice"] = str(stored.get("notice", "") or "")
    result["read_logging"] = bool(stored.get("read_logging", True))
    return result


def years_before(moment: Any, years: int) -> Any:
    """
    Derselbe Kalendertag ``years`` Jahre früher (Datum oder Zeitpunkt); der 29. Februar wird zum 28.

    Fristen in Jahren laufen nach dem Kalender ab, nicht nach 365 Tagen je Jahr – sonst endeten sie
    je übersprungenem Schalttag einen Tag zu früh.
    """
    try:
        return moment.replace(year=moment.year - years)
    except ValueError:  # 29. Februar, im Zieljahr kein Schaltjahr
        return moment.replace(year=moment.year - years, day=28)


# =============================================================================
# Anonymisierungs-/Löschlauf
# =============================================================================


def _anonymize_person(person) -> list[str]:
    """
    Kontakt- und Bankdaten einer ausgeschiedenen Person entfernen.

    Der Name bleibt erhalten (historische Beschlüsse/Protokolle).
    Returns: Liste der geleerten Datenarten.

    Klartextfelder (E-Mail, Einwilligung) werden ohne ``save()`` geleert: Die automatische
    Änderungsprotokollierung hielte sonst die gelöschten Werte im Audit-Log fest. Nachweis ist der
    Eintrag des Löschlaufs mit den geleerten Datenarten; verschlüsselte Felder erscheinen im Diff
    ohnehin nur maskiert.
    """
    cleared = []
    plain: dict[str, Any] = {}
    if person.email:
        plain["email"] = ""
        cleared.append("E-Mail")
    # Einwilligung zur Veröffentlichung der Kontaktdaten (Issue #319): ohne Adresse ohne Zweck
    if person.contact_publish or person.contact_consent_date or person.contact_consent_evidence:
        plain.update(contact_publish=False, contact_consent_date=None, contact_consent_evidence="")
        cleared.append("Einwilligung zur Veröffentlichung")
    # Mandatskonto (Issue #1899): Verknüpfung lösen, Einladungen (mit Adresse) löschen; das Konto selbst bleibt
    einladungen = person.mandate_invitations.all()
    if person.account_id is not None or einladungen.exists():
        plain.update(account=None, account_linked_at=None)
        einladungen.delete()
        cleared.append("Verknüpfung mit dem Konto")
    # Zugewiesene Einsicht (Issue #761): Der Nachweis der Verpflichtung ist freier Text; Gremien und Zeitraum stehen im
    # Prüfprotokoll
    einsichten = person.mandate_accesses.all()
    if einsichten.exists():
        einsichten.delete()
        cleared.append("Zugewiesene Einsicht")
    # Eingereichte Angaben zur Entschädigung (Issue #152) mit ihren Belegen; die daraus entstandenen Posten bleiben
    angaben = person.entschaedigungsangaben.all()
    if angaben.exists():
        angaben.delete()
        cleared.append("Eingereichte Angaben zur Entschädigung")
    encrypted = False
    if person.get_phone_decrypted():
        person.set_phone_encrypted("")
        cleared.append("Telefon")
        encrypted = True
    if person.get_address_decrypted():
        person.set_address_encrypted("")
        cleared.append("Adresse")
        encrypted = True
    if (
        person.get_bank_iban_decrypted()
        or person.get_bank_bic_decrypted()
        or person.get_bank_account_holder_decrypted()
    ):
        person.set_bank_account_holder_encrypted("")
        person.set_bank_iban_encrypted("")
        person.set_bank_bic_encrypted("")
        cleared.append("Bankdaten")
        encrypted = True
    if plain:
        # Änderungszeitpunkt mitsetzen: OParl-Abnehmer (modified_since) holen die Person neu
        type(person).objects.filter(pk=person.pk).update(**plain, updated_at=timezone.now())
        for name, value in plain.items():
            setattr(person, name, value)
        if "account" in plain:
            # ``update()`` löst kein Signal aus: Ende der Rechte aus dem Mandat hier festhalten (Issue #761)
            mandatsrechte.abgleichen(person.pk)
            person.mandate_grants.update(account=None)
    if encrypted:
        person.save()

    # Ladung und Rückmeldung (Issue #225): Absagegründe und die in Ladungsprotokollen
    # mitgeschriebene Adresse; Name, Versand- und Rückmeldezeitpunkte bleiben als Nachweis
    from apps.session.models import SessionAttendance

    if SessionAttendance.objects.filter(person=person, response_reason_encrypted__isnull=False).update(
        response_reason_encrypted=None
    ):
        cleared.append("Absagegründe")
    if person.invitation_receipts.exclude(email="").update(email=""):
        cleared.append("E-Mail in Ladungsprotokollen")
    # Störungsvermerke Zugeschalteter (Issue #139): freier Vermerk; Zeiten und Ursache bleiben als Nachweis
    from apps.session.models import SessionAttendanceDisruption

    if SessionAttendanceDisruption.objects.filter(attendance__person=person).exclude(note="").update(note=""):
        cleared.append("Vermerke zu Störungen")
    # Personenschlüssel vernichten (Issue #1696): Was mit ihm verschlüsselt war, ist dann auch in jeder Sicherung
    # unlesbar. Der Name bleibt (historische Beschlüsse und Protokolle) und hängt nicht an diesem Schlüssel.
    if person.personenschluessel is not None:
        from apps.tresor import dienst as tresor
        from apps.tresor.models import Vernichtung

        tresor.vernichtung_vormerken(person.personenschluessel, Vernichtung.Anlass.LOESCHFRIST)
        type(person).objects.filter(pk=person.pk).update(personenschluessel=None)
        person.personenschluessel = None
    return cleared


def _clear_np_items_and_corrections(meeting, *, dry_run: bool) -> list[str]:
    """
    Nichtöffentliche Texte der TOPs und nichtöffentliche Angaben der Berichtigungen einer Sitzung leeren.

    Gehört zur Frist für nichtöffentliche Inhalte (``np_content_years``) wie der allgemeine NÖ-Teil der
    Niederschrift: NÖ-Protokolltext und NÖ-Beschlusstext je TOP, der verschlüsselte Grund einer Berichtigung und die
    alten und neuen Werte nichtöffentlicher Felder in ihrem verschlüsselten Verlauf. Die Niederschrift selbst
    (öffentliche Felder, Ergebnisse, Stimmen) und die Anzeige der Berichtigungen bleiben.

    Geschrieben wird über ``QuerySet.update``: Die fristgerechte Löschung ist keine Bearbeitung der Niederschrift
    (keine Sperre der genehmigten Niederschrift, kein Bearbeitervermerk, kein neues ``modified`` in OParl). Den
    Nachweis führt der Eintrag des Laufs an der Sitzung.

    Returns:
        Bezeichnungen der geleerten Inhalte (leer: nichts zu tun)
    """
    import json

    from apps.session.models import SessionAgendaItem, SessionProtocolCorrection
    from apps.session.services import protocol_correction_service

    cleared: list[str] = []
    item_ids = [
        pk
        for pk, note, resolution in SessionAgendaItem.objects.filter(meeting=meeting).values_list(
            "pk", "protocol_note_encrypted", "resolution_text_encrypted"
        )
        if note or resolution
    ]
    if item_ids:
        cleared.append("NÖ-Texte der Tagesordnungspunkte")
        if not dry_run:
            SessionAgendaItem.objects.filter(pk__in=item_ids).update(
                protocol_note_encrypted=None, resolution_text_encrypted=None
            )

    np_fields = {
        spec.name
        for spec in (*protocol_correction_service.ITEM_FIELDS, *protocol_correction_service.GENERAL_NP_FIELDS)
        if spec.encrypted
    }
    corrections_cleared = False
    for correction in SessionProtocolCorrection.objects.filter(protocol__meeting=meeting).select_related(
        "protocol__meeting__tenant"
    ):
        payload = json.loads(cast(Any, correction).get_payload_decrypted() or "{}")
        if not isinstance(payload, dict):
            payload = {}
        np_values = any(name in (payload.get(side) or {}) for side in ("alt", "neu") for name in np_fields)
        if not (correction.reason_encrypted or np_values):
            continue
        corrections_cleared = True
        if dry_run:
            continue
        for side in ("alt", "neu"):
            values = payload.get(side)
            if isinstance(values, dict):
                payload[side] = {name: value for name, value in values.items() if name not in np_fields}
        cast(Any, correction).set_payload_encrypted(json.dumps(payload, ensure_ascii=False))
        SessionProtocolCorrection.objects.filter(pk=correction.pk).update(
            reason_encrypted=None, payload_encrypted=correction.payload_encrypted
        )
    if corrections_cleared:
        cleared.append("NÖ-Angaben der Berichtigungen")
    return cleared


def purge_orphaned_archives(*, now: Any = None, dry_run: bool = False) -> list[str]:
    """
    Archivpakete des Audit-Logs gelöschter Mandanten nach der Schonfrist ``AUDIT_ARCHIVE_ORPHAN_DAYS`` löschen.

    Die Frist ``archive_years`` gilt nur, solange der Mandant besteht; ohne diesen Schritt blieben seine Pakete
    unbefristet im Archivspeicher (Löschkonzept: Mit dem Mandanten werden alle abhängigen Daten gelöscht).
    """
    import datetime as dt

    from django.conf import settings as django_settings

    from apps.common import audit_archive, audit_chain
    from apps.session.models import SessionTenant

    tage = max(int(getattr(django_settings, "AUDIT_ARCHIVE_ORPHAN_DAYS", 90)), 0)
    return audit_archive.purge_orphaned_archives(
        audit_chain.SESSION,
        SessionTenant.objects.values_list("pk", flat=True),
        now or timezone.now(),
        dt.timedelta(days=tage),
        dry_run=dry_run,
    )


def run_privacy_purge(
    tenant, *, now=None, dry_run=False, user=None, request=None, audit_limit=None, allow_backfill=False, angaben=None
) -> dict:
    """
    Anonymisierungs-/Löschlauf gemäß den konfigurierten Fristen (Issue #43).

    Nachweisbarkeit: Jede Anonymisierung und der Lauf selbst werden im
    Audit-Log dokumentiert (ohne Klartext-Werte).

    Audit-Log (Issue #221): Vor dem Löschen entsteht ein Archivpaket; gelöscht wird nur ein
    geprüftes Anfangsstück der Hash-Kette. ``audit_limit`` begrenzt die Menge je Lauf (Oberfläche),
    ``allow_backfill`` verkettet vorher den Altbestand (Befehlszeile). ``angaben`` ergänzen den Eintrag des
    Laufs im Prüfprotokoll (Weg eines Befehls).

    Returns:
        dict: persons_anonymized, audit_deleted, audit_archive, archives_deleted (Namen der gelöschten
              Archivpakete), np_meetings_cleared, skipped (Liste deaktivierter Datenarten), dry_run
    """
    from apps.session import audit, hub_events
    from apps.session.models import SessionMeeting, SessionPerson, SessionProtocol

    now = now or timezone.now()
    today = timezone.localdate(now)  # Kalendertag in Ortszeit, nicht in UTC
    settings = get_privacy_settings(tenant)
    stats = {
        "persons_anonymized": 0,
        "audit_deleted": 0,
        "archives_deleted": [],
        "np_meetings_cleared": 0,
        "skipped": [],
        "audit_not_chained": False,
        "dry_run": dry_run,
    }

    # 1) Ausgeschiedene Mandatsträger: Kontakt-/Bankdaten nach Frist
    if settings["persons_years"] > 0:
        cutoff = years_before(today, settings["persons_years"])
        persons = SessionPerson.objects.filter(
            tenant=tenant, is_active=False, end_date__isnull=False, end_date__lte=cutoff
        )
        for person in persons:
            if dry_run:
                has_data = bool(
                    person.email
                    or person.contact_publish
                    or person.contact_consent_date
                    or person.contact_consent_evidence
                    or person.get_phone_decrypted()
                    or person.get_address_decrypted()
                    or person.get_bank_iban_decrypted()
                    or person.get_bank_account_holder_decrypted()
                    or person.account_id is not None
                    or person.mandate_invitations.exists()
                    or person.mandate_accesses.exists()
                    or person.entschaedigungsangaben.exists()
                )
                if has_data:
                    stats["persons_anonymized"] += 1
                continue
            # Drehscheibe (Issue #860): Eine veröffentlichte E-Mail verschwindet (ris.person.changed, email)
            with hub_events.track(tenant) as tracked:
                tracked.person(person)
                cleared = _anonymize_person(person)
            if cleared:
                stats["persons_anonymized"] += 1
                audit.log_event(
                    "update",
                    person,
                    tenant=tenant,
                    user=user,
                    request=request,
                    changes={"dsgvo_anonymisiert": cleared, "mandatsende": person.end_date.isoformat()},
                )
    else:
        stats["skipped"].append("Personendaten (Frist deaktiviert)")

    # 2) Nicht-öffentliche Inhalte: NÖ-Protokollteil, NÖ-Texte der TOPs und Berichtigungen, interne Notizen
    if settings["np_content_years"] > 0:
        cutoff_dt = years_before(now, settings["np_content_years"])
        meetings = SessionMeeting.objects.filter(tenant=tenant, start__lte=cutoff_dt)
        for meeting in meetings:
            cleared = []
            protocol = SessionProtocol.objects.filter(meeting=meeting).first()
            if protocol is not None and protocol.get_content_decrypted():
                cleared.append("NÖ-Protokollteil")
                if not dry_run:
                    # Fristgerechte Löschung ist keine Änderung der Niederschrift: Sie darf auch den
                    # nichtöffentlichen Teil einer genehmigten Niederschrift leeren (Issue #318)
                    from apps.session.services import protocol_lock

                    protocol.set_content_encrypted("")
                    with protocol_lock.permit(meeting.pk):
                        protocol.save(update_fields=["content_encrypted", "updated_at"])
            cleared += _clear_np_items_and_corrections(meeting, dry_run=dry_run)
            if meeting.get_internal_notes_decrypted():
                cleared.append("Interne Notizen")
                if not dry_run:
                    meeting.set_internal_notes_encrypted("")
                    meeting.save(update_fields=["internal_notes_encrypted", "updated_at"])
            # Zugangsweg für Zugeschaltete (Issue #138): nach der Frist ohne Zweck
            if meeting.remote_access_encrypted:
                cleared.append("Zugangsweg für Zugeschaltete")
                if not dry_run:
                    meeting.set_remote_access_encrypted("")
                    meeting.save(update_fields=["remote_access_encrypted", "updated_at"])
            if cleared:
                stats["np_meetings_cleared"] += 1
                if not dry_run:
                    audit.log_event(
                        "update",
                        meeting,
                        tenant=tenant,
                        user=user,
                        request=request,
                        changes={"dsgvo_geloescht": cleared},
                    )
    else:
        stats["skipped"].append("NÖ-Inhalte (Frist deaktiviert)")

    # 3) Audit-Log nach Frist (Issue #221): erst ein geprüftes Archivpaket, dann Löschung eines
    # Anfangsstücks der Hash-Kette mit Kettenanker – die Kette bleibt danach prüfbar
    if settings["audit_years"] > 0:
        from apps.session.services import audit_log_service

        cutoff_dt = years_before(now, settings["audit_years"])
        if dry_run:
            stats["audit_deleted"] = audit_log_service.count_expired(tenant, cutoff_dt)
        else:
            outcome = audit_log_service.archive_expired(
                tenant, cutoff_dt, user=user, request=request, limit=audit_limit, allow_backfill=allow_backfill
            )
            stats["audit_deleted"] = outcome.deleted
            stats["audit_archive"] = outcome.archive_name
            if outcome.deferred:
                stats["skipped"].append(f"Audit-Log: {outcome.deferred} Einträge folgen beim nächsten Lauf")
            if outcome.not_chained:
                stats["audit_not_chained"] = True
                stats["skipped"].append("Audit-Log (Altbestand noch nicht verkettet: audit_chain_backfill ausführen)")
            if outcome.error:
                logger.error("Audit-Log von %s nicht gelöscht: %s", tenant.slug, outcome.error)
                stats["skipped"].append(f"Audit-Log (Löschung ausgesetzt: {outcome.error})")
    else:
        stats["skipped"].append("Audit-Log (Frist deaktiviert)")

    # 4) Archivpakete des Audit-Logs nach Frist (Issue #366), gezählt ab Ablage des Pakets
    if settings["archive_years"] > 0:
        from apps.common import audit_archive, audit_chain

        try:
            removed = audit_archive.purge_archives(
                audit_chain.SESSION, tenant.pk, years_before(now, settings["archive_years"]), dry_run=dry_run
            )
        except Exception as exc:  # Speicher nicht erreichbar: die übrigen Schritte gelten trotzdem
            logger.exception("Archivpakete von %s nicht gelöscht", tenant.slug)
            stats["skipped"].append(f"Archivpakete (Löschung ausgesetzt: {type(exc).__name__})")
        else:
            stats["archives_deleted"] = [item.name for item in removed]
    else:
        stats["skipped"].append("Archivpakete (Frist deaktiviert)")

    # Lauf selbst nachweisbar dokumentieren (auch im Dry-Run)
    if not dry_run:
        audit.log_event(
            "delete",
            tenant,
            tenant=tenant,
            user=user,
            request=request,
            changes={
                "dsgvo_loeschlauf": {
                    "personen_anonymisiert": stats["persons_anonymized"],
                    "noe_inhalte_geleert": stats["np_meetings_cleared"],
                    "audit_geloescht": stats["audit_deleted"],
                    "audit_archiv": stats.get("audit_archive", ""),
                    "archivpakete_geloescht": stats["archives_deleted"],
                    "fristen": {
                        "personen_jahre": settings["persons_years"],
                        "noe_jahre": settings["np_content_years"],
                        "audit_jahre": settings["audit_years"],
                        "archiv_jahre": settings["archive_years"],
                    },
                },
                **(angaben or {}),
            },
        )
    return stats


# =============================================================================
# Betroffenenauskunft (Art. 15 DSGVO)
# =============================================================================


#: Platzhalter für Bezeichnungen, die die abrufende Person nicht sehen darf
NOT_PUBLIC = "nichtöffentlich"
MASKED_NOTICE = (
    "Bezeichnungen nichtöffentlicher Sitzungen, Tagesordnungspunkte und Vorlagen sind in dieser Datei "
    "ausgeblendet. Die vollständige Auskunft erstellt, wer die Rechte für Nichtöffentliches hat."
)


class _Titles:
    """
    Bezeichnungen in der Auskunft nach der Ö/NÖ-Regel der abrufenden Person (``apps.session.visibility``).

    Die Auskunft erstellt die Verwaltung mit dem Einstellungsrecht, nicht zwingend mit dem Recht auf
    Nichtöffentliches. Was Listen und Detailseiten dieser Person verweigern, nennt auch die Auskunft nicht: Die
    Zeile bleibt (Datum, Status, eigene Stimme), die Bezeichnung erscheint als „nichtöffentlich“.
    """

    def __init__(self, permissions: Any) -> None:
        self.permissions = frozenset(permissions or ())
        self.masked = False

    def _shown(self, visible: bool, value: str) -> str:
        if visible:
            return value
        self.masked = True
        return NOT_PUBLIC

    def meeting(self, meeting: Any) -> str:
        from apps.session.visibility import meeting_visible

        return self._shown(meeting_visible(self.permissions, meeting), meeting.name)

    def item(self, item: Any) -> str:
        """
        Betreff eines TOP: Den eines nichtöffentlichen TOP nennt die Auskunft nie (wie bisher); den eines öffentlich
        markierten TOP einer nichtöffentlichen Sitzung nur mit dem Recht auf nichtöffentliche Sitzungen.
        """
        from apps.session.visibility import agenda_item_visible

        if not agenda_item_visible(self.permissions, item):
            self.masked = True
            return NOT_PUBLIC
        return item.name if item.is_public else NOT_PUBLIC

    def paper(self, paper: Any, value: str) -> str:
        from apps.session.visibility import paper_visible

        return self._shown(paper_visible(self.permissions, paper), value)


def subject_access_export(tenant, person, *, include_bank=False, permissions=None) -> dict:
    """
    Alle zu einer Person gespeicherten Daten als Export-Dict (Issue #43).

    Bankdaten werden nur mit include_bank=True (manage_allowances)
    entschlüsselt — sonst wird lediglich vermerkt, OB Daten vorliegen.

    ``permissions`` sind die Rechte der abrufenden Person: Ohne das Recht auf nichtöffentliche Sitzungen bzw.
    Vorlagen erscheinen deren Bezeichnungen als „nichtöffentlich“ (ohne Angabe gilt das für alle).
    """
    from apps.session.models import SessionAllowance, SessionPaper

    titles = _Titles(permissions)

    data = {
        "auskunft": {
            "mandant": tenant.name,
            "erstellt_am": timezone.localtime().isoformat(),
            "rechtsgrundlage": "Art. 15 DSGVO (Auskunftsrecht der betroffenen Person)",
        },
        "stammdaten": {
            "anrede": person.form_of_address,
            "titel": person.title,
            "vorname": person.given_name,
            "nachname": person.family_name,
            "e_mail": person.email,
            # Veröffentlichung der E-Mail in OParl und Bürgerportal nur mit Einwilligung (Issue #319)
            "kontaktdaten_veroeffentlichen": person.contact_publish,
            "einwilligung_vom": person.contact_consent_date.isoformat() if person.contact_consent_date else None,
            "einwilligung_nachweis": person.contact_consent_evidence,
            "telefon": person.get_phone_decrypted() or "",
            "adresse": person.get_address_decrypted() or "",
            "aktiv": person.is_active,
            "mandatsbeginn": person.start_date.isoformat() if person.start_date else None,
            "mandatsende": person.end_date.isoformat() if person.end_date else None,
            "zustellweg_ladungen": person.get_delivery_channel_display(),
        },
        # Mandatskonto (Issue #1899): verknüpftes Konto und Einladungen dazu
        "mandatskonto": {
            "konto": person.account.email if person.account is not None else None,
            "verknuepft_am": person.account_linked_at.isoformat() if person.account_linked_at else None,
            "einladungen": [
                {
                    "adresse": einladung.email,
                    "gesendet_am": einladung.sent_at.isoformat(),
                    "gueltig_bis": einladung.expires_at.isoformat(),
                    "angenommen_am": einladung.accepted_at.isoformat() if einladung.accepted_at else None,
                }
                for einladung in person.mandate_invitations.order_by("created_at")
            ],
        },
    }

    data["mandatsrechte"] = mandatsrechte.auskunft(person)

    if include_bank:
        data["bankdaten"] = {
            "kontoinhaber": person.get_bank_account_holder_decrypted() or "",
            "iban": person.get_bank_iban_decrypted() or "",
            "bic": person.get_bank_bic_decrypted() or "",
        }
    else:
        has_bank = bool(person.get_bank_iban_decrypted() or person.get_bank_account_holder_decrypted())
        data["bankdaten"] = {
            "hinweis": "Bankdaten sind verschlüsselt gespeichert"
            + (" und vorhanden." if has_bank else "; es sind keine hinterlegt.")
        }

    data["gremienmitgliedschaften"] = [
        {
            "gremium": m.organization.name,
            "funktion": m.get_role_display(),
            "stimmberechtigt": m.has_voting_rights,
            "von": m.start_date.isoformat() if m.start_date else None,
            "bis": m.end_date.isoformat() if m.end_date else None,
            "wahlperiode": m.legislative_term.name if m.legislative_term else None,
            "vertretung_fuer": m.substitute_for.display_name if m.substitute_for else None,
        }
        for m in person.memberships.select_related("organization", "legislative_term", "substitute_for")
    ]

    data["anwesenheiten"] = [
        {
            "sitzung": titles.meeting(a.meeting),
            "gremium": a.meeting.organization.name,
            "datum": timezone.localtime(a.meeting.start).date().isoformat(),
            "status": a.get_status_display(),
            "funktion": a.get_role_display(),
            # Teilnahmeart und Störungen (Issue #139)
            "teilnahmeart": a.get_participation_mode_display(),
            "stoerungen": [
                {
                    "beginn": d.started_at.isoformat(timespec="minutes"),
                    "ende": d.ended_at.isoformat(timespec="minutes") if d.ended_at else None,
                    "ursache": d.get_cause_display(),
                    "vermerk": d.note,
                }
                for d in a.disruptions.all()
            ],
            # Rückmeldung zur Ladung (Issue #225) – der Grund ist Teil der Auskunft an die Person selbst
            "rueckmeldung_am": a.responded_at.isoformat() if a.responded_at else None,
            "rueckmeldung_ueber": a.get_response_source_display() if a.response_source else "",
            "vertretung_erbeten": a.substitute_requested,
            "grund": a.get_response_reason_decrypted() or "",
        }
        for a in person.attendances.select_related("meeting__organization", "meeting__tenant")
        .prefetch_related("disruptions")
        .order_by("meeting__start")
    ]

    data["ladungen"] = [
        {
            "sitzung": titles.meeting(r.dispatch.meeting),
            "versandart": r.dispatch.get_dispatch_type_display(),
            "zustellweg": r.get_channel_display(),
            "zustellstatus": r.get_status_display(),
            "e_mail": r.email,
            "versandt_am": r.delivered_at.isoformat() if r.delivered_at else None,
            "empfang_bestaetigt_am": r.acknowledged_at.isoformat() if r.acknowledged_at else None,
            "empfang_bestaetigt_ueber": r.get_acknowledged_via_display() if r.acknowledged_via else "",
        }
        for r in person.invitation_receipts.select_related("dispatch__meeting").order_by("dispatch__sent_at")
    ]

    data["sitzungsgelder"] = [
        {
            "sitzung": (
                titles.meeting(allowance.attendance.meeting)
                if allowance.attendance_id is not None
                else allowance.anlass_text
            ),
            "datum": allowance.anlass_datum.isoformat() if allowance.anlass_datum else None,
            "art": allowance.get_kind_display(),
            "menge": str(allowance.menge) if allowance.menge is not None else None,
            "satz": str(allowance.einzelsatz) if allowance.einzelsatz is not None else None,
            "beschreibung": allowance.beschreibung,
            "nachweis": allowance.get_nachweis_display() if allowance.nachweis else "",
            "betrag": str(allowance.amount),
            "waehrung": allowance.currency,
            "status": allowance.get_status_display(),
            "export_referenz": allowance.export_reference,
        }
        for allowance in SessionAllowance.objects.filter(person=person).select_related(
            "attendance__meeting", "fraktionsteilnahme__sitzung"
        )
    ]
    data["entschaedigungsprofil"] = _entschaedigungsprofil(person, include_bank=include_bank)
    data["entschaedigungsangaben"] = [
        {
            "eingereicht_am": angabe.created_at.isoformat(),
            "datum": angabe.datum.isoformat(),
            "art": angabe.get_art_display(),
            "menge": str(angabe.menge) if angabe.menge is not None else None,
            "betrag": str(angabe.betrag) if angabe.betrag is not None else None,
            "beschreibung": angabe.beschreibung,
            "beleg": angabe.beleg_name if angabe.beleg else None,
            "status": angabe.get_status_display(),
            "begruendung": angabe.begruendung,
        }
        for angabe in person.entschaedigungsangaben.order_by("created_at")
    ]
    data["fraktionssitzungen"] = [
        {
            "fraktion": teilnahme.sitzung.fraktion.name,
            "datum": teilnahme.sitzung.datum.isoformat(),
            "beginn": teilnahme.sitzung.beginn.isoformat(timespec="minutes"),
            "ende": teilnahme.sitzung.ende.isoformat(timespec="minutes"),
            "ankunft": teilnahme.ankunft.isoformat(timespec="minutes") if teilnahme.ankunft else None,
            "abgang": teilnahme.abgang.isoformat(timespec="minutes") if teilnahme.abgang else None,
            "art": teilnahme.sitzung.get_art_display(),
            "status": teilnahme.sitzung.get_status_display(),
        }
        for teilnahme in person.fraktionssitzung_teilnahmen.select_related("sitzung__fraktion")
    ]

    data["vorlagen_als_verfasser"] = [
        {
            "referenz": titles.paper(paper, paper.reference),
            "name": titles.paper(paper, paper.name),
            "datum": paper.date.isoformat() if paper.date else None,
        }
        for paper in SessionPaper.objects.filter(tenant=tenant, originator_person=person)
    ]

    data.update(_allowance_and_device_sections(person))
    data.update(_vote_sections(person, titles))
    if titles.masked:
        data["auskunft"]["hinweis"] = MASKED_NOTICE
    return data


def _iso(value: Any) -> str | None:
    return value.isoformat() if value else None


def _entschaedigungsprofil(person: Any, *, include_bank: bool) -> dict[str, Any] | None:
    """
    Entschädigungsprofil der Person (Issue #152); das Konto des Arbeitgebers wie die eigenen Bankdaten nur mit
    ``include_bank``, sonst nur, ob es hinterlegt ist.
    """
    from apps.session.models import SessionEntschaedigungsprofil

    profil = SessionEntschaedigungsprofil.objects.filter(person=person).first()
    if profil is None:
        return None
    daten: dict[str, Any] = {
        "personengruppe": profil.get_personengruppe_display() if profil.personengruppe else "",
        "kreditornummer": profil.kreditornummer,
        "verdienstausfall": profil.get_verdienstausfall_display() if profil.verdienstausfall else "",
        "stundensatz": profil.stundensatz,
        "nachweis_gueltig_bis": _iso(profil.nachweis_gueltig_bis),
        "haushaltsfuehrung": profil.haushaltsfuehrung,
        "arbeitgeber": profil.arbeitgeber_name,
        "entfernung_km": profil.entfernung_km,
        "verkehrsmittel": profil.get_verkehrsmittel_display() if profil.verkehrsmittel else "",
    }
    if include_bank:
        daten["arbeitgeber_iban"] = profil.arbeitgeber_iban
        daten["arbeitgeber_bic"] = profil.arbeitgeber_bic
    else:
        daten["arbeitgeber_konto_hinterlegt"] = bool(profil.arbeitgeber_iban)
    return daten


def _allowance_and_device_sections(person: Any) -> dict[str, Any]:
    """Monatspauschalen, Endgeräte-Zuschüsse und Endgeräte der Person (Art. 15 DSGVO)."""
    return {
        "monatspauschalen_zuordnungen": [
            {
                "pauschale": assignment.rate.name,
                "betrag_monat": str(assignment.rate.amount),
                "rechtsgrundlage": assignment.rate.legal_basis,
                "von": _iso(assignment.start_date),
                "bis": _iso(assignment.end_date),
            }
            for assignment in person.monthly_rates.select_related("rate").order_by("start_date")
        ],
        "monatspauschalen": [
            {
                "pauschale": allowance.rate.name,
                "monat": allowance.period.strftime("%Y-%m"),
                "betrag": str(allowance.amount),
                "status": allowance.get_status_display(),
                "export_referenz": allowance.export_reference,
            }
            for allowance in person.monthly_allowances.select_related("rate").order_by("period")
        ],
        "endgeraete_zuschuesse": [
            {
                "betrag": str(grant.amount),
                "status": grant.get_status_display(),
                "vermerk": grant.note,
                "erfasst_am": _iso(grant.created_at),
                "genehmigt_am": _iso(grant.approved_at),
                "ausgezahlt_am": _iso(grant.paid_at),
            }
            for grant in person.device_grants.order_by("created_at")
        ],
        "endgeraete_ausgegeben": [
            {
                "geraet": device.label,
                "inventarnummer": device.inventory_number,
                "seriennummer": device.serial_number,
                "ausgegeben_am": _iso(device.issued_at),
            }
            for device in sortiert(person.devices.all(), "label")
        ],
        "endgeraete_historie": [
            {
                "geraet": log.device.label,
                "aktion": log.get_action_display(),
                "vermerk": log.note,
                "zeitpunkt": _iso(log.created_at),
            }
            for log in person.device_logs.select_related("device").order_by("created_at")
        ],
    }


def _vote_sections(person: Any, titles: _Titles) -> dict[str, Any]:
    """
    Namentliche Stimmen, Umlauf-Rückläufe und Vertretungen der Person (Art. 15 DSGVO).

    Die Auskunft erstellt die Verwaltung mit dem Einstellungsrecht, nicht zwingend mit dem Recht auf
    Nichtöffentliches: Namen nichtöffentlicher Sitzungen und Betreffe ihrer Tagesordnungspunkte (ein TOP ist nur
    öffentlich, wenn auch seine Sitzung es ist) erscheinen ohne dieses Recht nur als „nichtöffentlich“, Betreffe
    nichtöffentlicher Tagesordnungspunkte und Umlaufbeschlüsse immer; die eigene Stimme und das Datum vollständig.
    """
    return {
        "stimmabgaben": [
            {
                "sitzung": titles.meeting(vote.agenda_item.meeting),
                "datum": timezone.localtime(vote.agenda_item.meeting.start).date().isoformat(),
                "top": vote.agenda_item.number,
                "betreff": titles.item(vote.agenda_item),
                "stimme": vote.get_vote_display(),
            }
            for vote in person.votes.select_related("agenda_item__meeting").order_by("agenda_item__meeting__start")
        ],
        "umlaufbeschluesse": [
            {
                "umlauf": vote.circular.reference,
                "betreff": vote.circular.title if vote.circular.is_public else NOT_PUBLIC,
                "stimme": vote.get_vote_display(),
                "eingegangen_am": _iso(vote.received_at),
            }
            for vote in person.circular_votes.select_related("circular").order_by("received_at")
        ],
        "vertretungen_in_ladungen": [
            {
                "sitzung": titles.meeting(receipt.dispatch.meeting),
                "vertretung_fuer": receipt.substitute_for.display_name,
            }
            for receipt in person.invitation_receipts.filter(substitute_for__isnull=False).select_related(
                "dispatch__meeting", "substitute_for"
            )
        ],
        "vertreten_durch_in_ladungen": [
            {"sitzung": titles.meeting(receipt.dispatch.meeting), "vertretung": receipt.name}
            for receipt in person.substitution_requests.select_related("dispatch__meeting")
        ],
    }
