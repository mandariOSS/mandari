# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ladungs-/Einladungsversand für das Session RIS (Issue #29).

Zentrale Logik für:
- Empfängerkreis aus der aktuellen Gremienbesetzung (inkl. Vertreter und
  beratender Mitglieder; Gäste erhalten nur den öffentlichen Teil)
- Einladungs-PDF mit Tagesordnung (Ö-/NÖ-Teil je Empfängerberechtigung,
  amtlicher Briefkopf über die gemeinsamen PDF-Bausteine in apps/common)
- ICS-Kalenderanhang
- Nachladung/Nachtrags-Tagesordnung als eigener Versandtyp
- lückenlose Versand-Protokollierung (Dispatch + Empfänger + Audit-Log)
- Zustellweg je Person (Issue #225): E-Mail mit Unterlagen, Portal-Hinweis ohne Anhänge,
  Brief (keine Mail, Serienbrief-Export); jede Mail trägt den persönlichen Rückmeldelink
"""

import logging
from typing import Any, cast

from django.db import transaction
from django.template.loader import render_to_string
from django.utils import timezone

from apps.common.ical import build_ics_event
from apps.common.pdf import html_to_pdf
from apps.session import audit
from apps.session.models import (
    SessionInvitationDispatch,
    SessionInvitationRecipient,
    SessionMeeting,
)
from apps.session.rechte.kreis import Kreis, kreis_von
from apps.session.services import agenda_service, dokumentvorlagen, joint_meeting_service, meeting_format_service

logger = logging.getLogger(__name__)


class InvitationError(ValueError):
    """Versand nicht möglich; die Meldung ist für die Oberfläche formuliert."""

    def __init__(self, user_message: str) -> None:
        super().__init__(user_message)
        #: fester, für Nutzer formulierter Text – nur diesen in Antworten ausgeben
        self.user_message = user_message


def dispatch_blocker(meeting: SessionMeeting, dispatch_type: str) -> str:
    """
    Grund, warum dieser Versand nicht möglich ist (leer: möglich).

    Keine Ladung zu einer abgesagten Sitzung (Häkchen oder Status) und keine Nachladung ohne Erstladung
    oder ohne Nachtrags-TOPs – sonst gingen Einladungen bzw. eine leere Nachtrags-Tagesordnung hinaus.
    """
    if meeting.is_cancelled:
        return "Die Sitzung ist abgesagt. Ladungen lassen sich nicht mehr versenden."
    if dispatch_type == "supplementary":
        if meeting.invitation_sent_at is None:
            return "Eine Nachladung ist erst nach Versand der Erstladung möglich."
        if not meeting.agenda_items.filter(is_supplementary=True).exists():
            return (
                "Es gibt keine Nachtrags-TOPs. Eine Nachladung ist erst möglich, wenn nach der Ladung "
                "Tagesordnungspunkte ergänzt wurden."
            )
    return ""


def get_recipients(meeting: SessionMeeting) -> list[dict]:
    """
    Empfängerkreis aus der aktuellen Gremienbesetzung ermitteln.

    Regeln:
    - aktive Mitgliedschaften zum Sitzungsdatum (start_date/end_date)
    - nur aktive Personen
    - Gäste erhalten nur den öffentlichen Teil der Tagesordnung,
      alle übrigen Funktionen (Mitglied, Vorsitz, Vertreter, beratende
      Mitglieder, sachkundige Bürger) die vollständige Tagesordnung
    - Zustellweg der Person (Issue #225); „Portal“ ohne Portalzugang wird per E-Mail zugestellt
    - gemeinsame Sitzung mehrerer Gremien (Issue #317): Mitglieder aller beteiligten Gremien,
      jede Person genau einmal; die vollständige Tagesordnung erhält, wer in einem der Gremien
      mehr als Gast ist

    Returns:
        Liste von dicts: person, membership, name, email, role,
        include_non_public, channel (tatsächlicher Zustellweg), configured_channel,
        portal_fallback, missing_email (Zustellung per Mail ohne Adresse – wird mit
        aufgeführt, damit die Verwaltung sie sieht) und missing_address (Brief ohne Anschrift)
    """
    from apps.session.services import invitation_response_service, portal_link_service

    # Je Person ein Sitz – auch wer mehreren beteiligten Gremien angehört, erhält eine Ladung
    seats = joint_meeting_service.seats(meeting)
    needs_portal = any(seat.person.delivery_channel == "portal" for seat in seats)
    portal_ids = portal_link_service.portal_person_ids(meeting.tenant) if needs_portal else set()

    recipients = []
    for seat in seats:
        person, membership = seat.person, seat.membership
        channel = invitation_response_service.effective_channel(person, portal_ids)
        recipients.append(
            {
                "person": person,
                "membership": membership,
                "organizations": seat.organizations,
                "name": person.display_name,
                "email": person.email,
                "role": membership.get_role_display(),
                "include_non_public": seat.full_agenda,
                "channel": channel,
                "configured_channel": person.delivery_channel,
                "portal_fallback": person.delivery_channel == "portal" and channel != "portal",
                "missing_email": channel != "letter" and not person.email,
                "missing_address": channel == "letter" and not cast(Any, person).get_address_decrypted(),
            }
        )
    return recipients


def build_agenda_pdf(meeting: SessionMeeting, **angaben: Any) -> bytes:
    """
    Einladungs-PDF mit Tagesordnung: aus der Hausvorlage der Körperschaft (Issue #1902), sonst mit dem amtlichen
    Briefkopf des Mandanten. Angaben wie bei :func:`agenda_kontext`.
    """
    context = agenda_kontext(meeting, **angaben)
    pdf = dokumentvorlagen.als_pdf(dokumentvorlagen.EINLADUNG, context)
    return pdf if pdf is not None else html_to_pdf(render_to_string("session/pdf/invitation.html", context))


def build_agenda_docx(meeting: SessionMeeting, **angaben: Any) -> bytes:
    """Einladung als Word-Datei (Issue #1902); Angaben wie bei :func:`agenda_kontext`."""
    return dokumentvorlagen.als_word(dokumentvorlagen.EINLADUNG, agenda_kontext(meeting, **angaben))


def agenda_kontext(
    meeting: SessionMeeting,
    *,
    include_non_public: bool,
    supplementary_only: bool = False,
    permissions: Any = None,
    include_remote_access: bool | None = None,
    format_info: meeting_format_service.MeetingFormatInfo | None = None,
    kreis: Kreis | None = None,
) -> dict[str, Any]:
    """
    Inhalt der Einladung für PDF und Word: Was hier fehlt, steht in keiner Fassung.

    Args:
        meeting: die Sitzung
        include_non_public: NÖ-Teil aufnehmen (nur für berechtigte Empfänger)
        supplementary_only: nur Nachtrags-TOPs (Nachtrags-Tagesordnung)
        permissions: Rechte einer abrufenden Person im Sitzungsdienst: Vorlagennummern
            nichtöffentlicher Vorlagen nur mit dem NÖ-Recht für Vorlagen. Ohne Angabe (Ladung an
            Gremienmitglieder) nennt die Tagesordnung alle Vorlagen ihres Teils.
        include_remote_access: Zugangsweg für Zugeschaltete aufnehmen (Issue #138). Ohne Angabe wie
            ``include_non_public`` – so erhalten ihn die Empfänger der vollständigen Ladung. Abrufe im
            Sitzungsdienst entscheiden selbst (nur mit Bearbeitungsrecht), die Sitzungsmappe nie.
        format_info: bereits ermittelte Formatangaben (Versand: einmal je Fassung statt je PDF)
        kreis: wessen vertrauliche TOPs mit Titel dastehen (Issue #774); ohne Angabe die der abrufenden Person
            (``permissions``). In der Ladung steht für vertrauliche TOPs immer nur ein Platzhalter.

    Returns:
        dict: Kontext der Vorlage ``session/pdf/invitation.html``
    """
    from apps.session.visibility import paper_visible

    agenda = agenda_service.grouped_agenda(
        meeting, include_non_public=include_non_public, kreis=kreis or kreis_von(permissions)
    )
    for item in [*agenda["public"], *agenda["non_public"]]:
        for entry in [item, *item.children_list]:
            entry.paper_visible = entry.paper is not None and (
                permissions is None or paper_visible(permissions, entry.paper)
            )

    def _filter(items):
        if not supplementary_only:
            return items
        result = []
        for item in items:
            children = [c for c in item.children_list if c.is_supplementary]
            if item.is_supplementary or children:
                item.children_list = children if not item.is_supplementary else item.children_list
                result.append(item)
        return result

    tenant = meeting.tenant
    return {
        "tenant": tenant,
        "meeting": meeting,
        "agenda_public": _filter(agenda["public"]),
        "agenda_non_public": _filter(agenda["non_public"]),
        "include_non_public": include_non_public,
        "supplementary_only": supplementary_only,
        "title": "Nachtrags-Tagesordnung" if supplementary_only else "Einladung",
        # Sitzungsformat (Issue #138): Zugangsweg nur in der vollständigen Fassung für Mitglieder
        "format_info": format_info
        if format_info is not None
        else meeting_format_service.describe(
            meeting, for_members=include_non_public if include_remote_access is None else include_remote_access
        ),
        "generated_at": timezone.localtime(),
        "address_lines": [line for line in (tenant.address or "").splitlines() if line.strip()],
    }


def build_meeting_ics(meeting: SessionMeeting) -> bytes:
    """ICS-Kalenderanhang für eine Sitzung erzeugen."""
    location_parts = [meeting.location, meeting.room, meeting.street_address]
    location_parts.append(f"{meeting.postal_code} {meeting.locality}".strip())
    location = ", ".join(part for part in location_parts if part)

    return build_ics_event(
        uid=f"session-meeting-{meeting.pk}@mandari",
        summary=meeting.name,
        start=meeting.start,
        end=meeting.end,
        description=_meeting_description(meeting),
        location=location,
        organizer_name=meeting.tenant.name,
        organizer_email=meeting.tenant.contact_email,
    )


def _meeting_description(meeting: SessionMeeting) -> str:
    """
    Beschreibung für den Kalendereintrag; gemeinsame Sitzungen nennen alle Gremien (Issue #317).

    Hybride und digitale Sitzungen nennen das Format (Issue #138), nie den Zugangsweg.
    """
    if meeting.is_joint:
        text = f"Gemeinsame Sitzung der Gremien {meeting.organizations_label}"
    else:
        text = f"Sitzung des Gremiums {meeting.organization.name}"
    if meeting.format != SessionMeeting.FORMAT_PRESENCE:
        text = f"{text}. {meeting_format_service.describe(meeting, checks=False).description}"
    return text


def send_invitations(
    meeting: SessionMeeting,
    *,
    sent_by,
    dispatch_type: str = "invitation",
    subject: str = "",
    message: str = "",
    request=None,
) -> SessionInvitationDispatch:
    """
    Ladung/Nachladung an die Gremienbesetzung versenden und protokollieren.

    - E-Mail mit PDF-Tagesordnung (Ö/NÖ je Empfängerberechtigung) + ICS und persönlichem
      Rückmeldelink; Zustellweg „Portal“ ohne Anhänge, „Brief“ ohne Mail (Serienbrief)
    - Dispatch + Empfänger inkl. Zustellweg und Zustellstatus werden gespeichert
    - Audit-Eintrag "invitation_sent" mit Versandzusammenfassung
    - Erstladung setzt meeting_state="invitation_sent" und invitation_sent_at

    Returns:
        der angelegte SessionInvitationDispatch

    Raises:
        InvitationError: Versand nicht möglich (:func:`dispatch_blocker`)
    """
    from apps.session.services import invitation_response_service

    if dispatch_type not in ("invitation", "supplementary"):
        raise ValueError(f"Unbekannte Versandart: {dispatch_type}")
    blocker = dispatch_blocker(meeting, dispatch_type)
    if blocker:
        raise InvitationError(blocker)

    supplementary = dispatch_type == "supplementary"
    subject = subject.strip() or _default_subject(meeting, supplementary)
    message = message.strip() or (meeting.invitation_text or "").strip()

    # Formatangaben und PDF-Varianten nur einmal erzeugen (Ö-only und vollständig). Den Zugangsweg für
    # Zugeschaltete erhalten die Empfänger der vollständigen Ladung (Mitglieder mit NÖ-Teil); Gäste
    # erhalten die öffentliche Fassung ohne Zugangsweg – eine Zuschaltung von Gästen regelt die
    # Sitzungsleitung im Einzelfall (docs/SESSION_SITZUNGSFORMAT_LANDESRECHT.md).
    format_infos = {
        include_np: meeting_format_service.describe(meeting, for_members=include_np) for include_np in (True, False)
    }
    pdf_full = build_agenda_pdf(
        meeting, include_non_public=True, supplementary_only=supplementary, format_info=format_infos[True]
    )
    pdf_public = build_agenda_pdf(
        meeting, include_non_public=False, supplementary_only=supplementary, format_info=format_infos[False]
    )
    ics_bytes = build_meeting_ics(meeting)

    pdf_name = "nachtrags-tagesordnung.pdf" if supplementary else "einladung-tagesordnung.pdf"

    from apps.session import hub_events

    # Drehscheibe (Issue #533): Der Versandvorgang und seine Meldung entstehen zusammen, vor dem Versand der Mails
    with hub_events.track(meeting.tenant) as tracked:
        dispatch = SessionInvitationDispatch.objects.create(
            meeting=meeting,
            dispatch_type=dispatch_type,
            subject=subject,
            message=message,
            sent_by=sent_by,
        )
        tracked.invited(meeting, dispatch)

    sent_count = 0
    failed_count = 0
    letter_count = 0
    for recipient in get_recipients(meeting):
        if recipient["missing_email"]:
            continue
        include_np = recipient["include_non_public"]
        channel = recipient["channel"]
        row = SessionInvitationRecipient.objects.create(
            dispatch=dispatch,
            person=recipient["person"],
            name=recipient["name"],
            email=recipient["email"] or "",
            membership_role=recipient["role"],
            includes_non_public=include_np,
            channel=channel,
            # Erst nach erfolgreichem Versand „versandt“ – bricht der Lauf ab, bleibt der Nachweis ehrlich
            status="letter_pending" if channel == "letter" else "failed",
            error="" if channel == "letter" else "Versand nicht abgeschlossen",
        )
        if channel == "letter":
            # Keine Mail: Die Person erhält die Ladung per Serienbrief (Übersicht der Rückmeldungen)
            letter_count += 1
            continue
        try:
            invitation_response_service.send_invitation_mail(
                row,
                subject=subject,
                message=message,
                supplementary=supplementary,
                attachments=[
                    (pdf_name, pdf_full if include_np else pdf_public, "application/pdf"),
                    ("sitzung.ics", ics_bytes, "text/calendar"),
                ],
                format_info=format_infos[include_np],
            )
            row.status, row.error, row.sent_at = "sent", "", timezone.now()
            sent_count += 1
        except Exception as exc:  # noqa: BLE001 — Zustellstatus je Empfänger dokumentieren
            logger.exception("Ladung an einen Empfänger konnte nicht versendet werden.")
            row.error = str(exc)[:1000]
            failed_count += 1
        row.save(update_fields=["status", "error", "sent_at"])

    # Erstladung: Sitzungsstatus fortschreiben – außer wenn jede Zustellung gescheitert ist. Dann hat die Ladung
    # niemanden erreicht: Die Sitzung gilt nicht als geladen, und die Fristwarnung bleibt bestehen.
    reached_nobody = failed_count and not (sent_count or letter_count)
    if not supplementary and not reached_nobody:
        _mark_invitation_sent(meeting)

    # Audit: Versand mit Zusammenfassung protokollieren (wer, wann, an wen)
    audit.log_event(
        "invitation_sent",
        meeting,
        user=sent_by,
        request=request,
        changes={
            "versandart": dispatch.get_dispatch_type_display(),
            "empfaenger_versandt": sent_count,
            "empfaenger_fehlgeschlagen": failed_count,
            "empfaenger_brief": letter_count,
            "betreff": subject[:300],
        },
    )

    return dispatch


def _mark_invitation_sent(meeting: SessionMeeting) -> None:
    """
    Abschluss der Erstladung: Versanddatum und Status am gesperrten, frisch gelesenen Stand der Sitzung setzen.

    Der Versand dauert (zwei PDFs, je Empfänger eine Mail), und das Sitzungsobjekt stammt vom Beginn der Anfrage.
    Geschrieben werden deshalb nur die Felder der Ladung: Was andere in dieser Zeit festgeschrieben haben (Absage,
    Nichtöffentlichkeit, Ort), bleibt erhalten. Das übergebene Objekt wird danach neu geladen.
    """
    from apps.session import hub_events

    # Drehscheibe (Issue #533): Mit der Ladung ist die Tagesordnung veröffentlicht (Status „Einladung versandt“)
    with transaction.atomic(), hub_events.track(meeting.tenant) as tracked:
        locked = SessionMeeting.objects.select_for_update(of=("self",)).get(pk=meeting.pk)
        if locked.invitation_sent_at is None:
            tracked.meeting(locked)
            locked.invitation_sent_at = timezone.now()
            if locked.meeting_state in ("draft", "scheduled"):
                locked.meeting_state = "invitation_sent"
            # Audit: invitation_sent-Aktion über Signal
            locked.save(update_fields=["invitation_sent_at", "meeting_state", "updated_at"])
    meeting.refresh_from_db()


def _default_subject(meeting: SessionMeeting, supplementary: bool) -> str:
    date_str = timezone.localtime(meeting.start).strftime("%d.%m.%Y")
    if supplementary:
        return f"Nachtrag zur Einladung: {meeting.name} am {date_str}"
    return f"Einladung: {meeting.name} am {date_str}"
