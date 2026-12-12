# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ladung mit Empfangsbestätigung und Rückmeldung (Issue #225).

- Zustellung der Ladungs-Mails im gemeinsamen Mail-Layout mit persönlichem Rückmeldelink
  (E-Mail mit Unterlagen; Zustellweg „Portal“ als Hinweis-Mail ohne Anhänge)
- Empfangsbestätigung je Ladungsempfänger – nur durch aktive Handlung (Link, Portal oder
  Eintrag des Sitzungsdienstes), nie durch bloßes Öffnen der Mail, kein Tracking-Pixel
- Rückmeldung Zusage / Absage mit Grund / Vertretungswunsch → SessionAttendance mit
  Zeitstempel und Herkunft
- automatische Vertretungsanfrage an die hinterlegte Stellvertretung (eigener Versand vom Typ
  „Vertretungsanfrage“ mit eigenem Rückmeldelink); ohne erreichbare Stellvertretung erfährt es
  der Sitzungsdienst per Mail
- Übersicht je Sitzung; Erinnerungen nach der Regel des Mandanten (``rsvp_reminders``, Issue #619)
- Rückmeldung im Portal (mandari Work) für eindeutig zugeordnete Personen
  (siehe :mod:`apps.session.services.portal_link_service`)
- alle Wege (Link, Portal, Sitzungsdienst, Schnittstelle) senden die Befehle ``attendance.respond`` und
  ``invitation.acknowledge`` (``apps.session.commands``, Issue #541); hier liegen die Regeln, die sie aufrufen
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, cast

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from apps.common import mail
from apps.common.email import render_email
from apps.common.feldverschluesselung import sortiert
from apps.session import audit
from apps.session import echtzeit as session_echtzeit
from apps.session.models import (
    SessionAttendance,
    SessionInvitationDispatch,
    SessionInvitationRecipient,
    SessionMeeting,
    SessionPerson,
    SessionTenant,
)
from apps.session.services import attendance_service, invitation_token, meeting_format_service, portal_link_service
from apps.session.services.staff_recipients import StaffRecipients
from apps.session.services.user_invitations import sender_for

logger = logging.getLogger(__name__)
_log_event = cast(Any, audit).log_event

Decision = Literal["confirm", "decline"]
Source = Literal["link", "portal", "staff"]

MAX_REASON_LENGTH = 2000
# Höchstzahl automatischer Vertretungsanfragen je Person und Sitzung (Schutz vor Mail-Fluten)
MAX_SUBSTITUTION_ROUNDS = 3
# Versandarten, deren Empfang bestätigt werden soll (die Vertretungsanfrage zählt mit)
MAIL_CHANNELS = ("email", "portal")


# =============================================================================
# Hilfen
# =============================================================================


def meeting_location(meeting: SessionMeeting) -> str:
    """Ort der Sitzung als eine Zeile (Ort, Raum, Anschrift)."""
    parts = [meeting.location, meeting.room, meeting.street_address]
    parts.append(f"{meeting.postal_code} {meeting.locality}".strip())
    return ", ".join(part for part in parts if part)


def is_open_for_responses(meeting: SessionMeeting) -> bool:
    """Rückmeldungen sind bis Sitzungsbeginn möglich, nicht bei abgesagten Sitzungen."""
    return not meeting.cancelled and meeting.meeting_state != "cancelled" and meeting.start > timezone.now()


@dataclass(frozen=True)
class ResponseForm:
    """Eingaben eines Rückmeldeformulars (öffentlicher Link, Portal, Sitzungsdienst)."""

    action: str
    reason: str = ""
    substitute_requested: bool = False

    @property
    def decision(self) -> Decision | None:
        if self.action == "confirm":
            return "confirm"
        if self.action == "decline":
            return "decline"
        return None


def parse_response_form(data: Mapping[str, Any]) -> ResponseForm:
    """Formulardaten lesen: action (acknowledge/confirm/decline), reason, substitute."""
    return ResponseForm(
        action=str(data.get("action", "") or ""),
        reason=str(data.get("reason", "") or "")[:MAX_REASON_LENGTH],
        substitute_requested=bool(data.get("substitute")),
    )


def command_body(meeting: SessionMeeting, person: SessionPerson, form: ResponseForm, source: Source) -> dict[str, Any]:
    """
    Rückmeldeformular in der Form des Befehls ``attendance.respond`` (Issue #541). Grund und Vertretungswunsch gehören
    nur zu einer Absage; bei einer Zusage bleiben sie weg, wie die Rückmeldung sie ohnehin verwirft.
    """
    body: dict[str, Any] = {
        "meeting": str(meeting.pk),
        "person": str(person.pk),
        "response": "confirmed" if form.decision == "confirm" else "declined",
        "source": source,
    }
    if form.decision == "decline":
        body["substitute_requested"] = form.substitute_requested
        if form.reason.strip():
            body["reason"] = form.reason.strip()
    return body


#: Hinweis, wenn die Vertretungsanfrage abbrach (Quittung ``vertretungsanfrage_abgebrochen``)
SUBSTITUTION_FAILED = "Die Stellvertretung konnte nicht angefragt werden. Bitte die Absage erneut speichern."


def substitution_receipt(result: ResponseResult) -> dict[str, Any]:
    """
    Vertretungsanfrage einer Rückmeldung für die Quittung eines Befehls: benachrichtigte Personen (Kennungen in der
    Reihenfolge der Zustellung), Zahl der Anfragen per Brief und ein Abbruch; nie Namen.
    """
    outcome = result.substitutes
    data: dict[str, Any] = {
        "benachrichtigt": list(outcome.notified_ids) if outcome else [],
        "per_brief": len(outcome.by_letter) if outcome else 0,
    }
    if result.substitution_failed:
        data["vertretungsanfrage_abgebrochen"] = True
    return data


def person_names(tenant: Any, ids: list[str]) -> list[str]:
    """Namen der Personen des Mandanten in der Reihenfolge der Kennungen (aus der Quittung)."""
    persons = {str(p.pk): p.display_name for p in SessionPerson.objects.filter(tenant=tenant, pk__in=ids)}
    return [persons[pk] for pk in ids if pk in persons]


def effective_channel(person: SessionPerson, portal_ids: set[Any]) -> str:
    """Zustellweg der Person; „Portal“ ohne Portalzugang fällt auf E-Mail zurück."""
    channel = person.delivery_channel or "email"
    if channel == "portal" and person.pk not in portal_ids:
        return "email"
    return channel


def _site_url() -> str:
    return str(getattr(settings, "SITE_URL", "https://mandari.de")).rstrip("/")


def _send(
    template: str,
    context: dict[str, Any],
    *,
    subject: str,
    to: str,
    tenant: SessionTenant,
    attachments: list[tuple[str, Any, str]] | None = None,
    kind: str = "session.rueckmeldung",
    sofort: bool = False,
) -> None:
    """Mail im gemeinsamen Layout versenden; Fehler werden an den Aufrufer weitergereicht."""
    html, text = render_email(template, context)
    mail.send(
        kind=kind,
        sofort=sofort,
        subject=subject,
        body=text,
        html_body=html,
        to=[to],
        from_email=sender_for(tenant.name),
        attachments=attachments,
        fail_silently=False,
    )


def _mail_context(
    recipient: SessionInvitationRecipient,
    format_info: meeting_format_service.MeetingFormatInfo | None = None,
) -> dict[str, Any]:
    """
    Gemeinsamer Kontext der Mails zu einer Ladung. ``format_info`` übergibt der Versand einmal je Fassung
    (mit bzw. ohne Zugangsweg), damit Prüfung und Entschlüsselung nicht je Empfänger laufen.
    """
    meeting = recipient.dispatch.meeting
    return {
        "tenant": meeting.tenant,
        "meeting": meeting,
        "recipient": recipient,
        "start_local": timezone.localtime(meeting.start),
        "location": meeting_location(meeting),
        "response_url": invitation_token.response_url(recipient),
        "portal_url": f"{_site_url()}/work/",
        "is_portal": recipient.channel == "portal",
        # Sitzungsformat (Issue #138): Zugangsweg nur für Empfänger der vollständigen Ladung
        "format_info": format_info
        if format_info is not None
        else meeting_format_service.describe(meeting, for_members=recipient.includes_non_public),
    }


# =============================================================================
# Zustellung
# =============================================================================


def send_invitation_mail(
    recipient: SessionInvitationRecipient,
    *,
    subject: str,
    message: str,
    supplementary: bool,
    attachments: list[tuple[str, Any, str]] | None,
    format_info: meeting_format_service.MeetingFormatInfo | None = None,
) -> None:
    """Ladung bzw. Nachladung an einen Empfänger (E-Mail oder Portal-Hinweis) versenden.

    Sofort und nicht als Auftrag: Der Versand je Empfänger wird als Zustellung der Ladung vermerkt
    (Ladungsfrist); scheitert er, sieht der Sitzungsdienst das sofort.
    """
    context = _mail_context(recipient, format_info)
    context.update({"message": message, "supplementary": supplementary, "has_attachments": bool(attachments)})
    _send(
        "emails/session/invitation.html",
        context,
        subject=subject,
        to=recipient.email,
        tenant=recipient.dispatch.meeting.tenant,
        attachments=attachments if recipient.channel == "email" else None,
        kind="session.ladung",
        sofort=True,
    )


# =============================================================================
# Empfangsbestätigung und Rückmeldung
# =============================================================================


@dataclass
class SubstituteOutcome:
    """Ergebnis der Vertretungsanfrage nach einer Absage mit Vertretungswunsch."""

    notified: list[str] = field(default_factory=list)
    #: Kennungen der per Mail benachrichtigten Personen, in derselben Reihenfolge (Quittung eines Befehls)
    notified_ids: list[str] = field(default_factory=list)
    by_letter: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    staff_informed: bool = False
    already_done: bool = False
    limit_reached: bool = False


@dataclass
class ResponseResult:
    attendance: SessionAttendance
    substitutes: SubstituteOutcome | None = None
    #: Die Vertretungsanfrage brach unerwartet ab (``isolate_substitution``); die Rückmeldung steht trotzdem
    substitution_failed: bool = False


def acknowledge(recipient: SessionInvitationRecipient, *, via: Source) -> bool:
    """Empfang bestätigen (einmalig; weitere Bestätigungen ändern den Zeitstempel nicht)."""
    if recipient.acknowledged_at is not None:
        return False
    recipient.acknowledged_at = timezone.now()
    recipient.acknowledged_via = via
    recipient.save(update_fields=["acknowledged_at", "acknowledged_via"])
    return True


def record_response(
    meeting: SessionMeeting,
    person: SessionPerson,
    *,
    decision: Decision,
    source: Source,
    reason: str = "",
    substitute_requested: bool = False,
    recipient: SessionInvitationRecipient | None = None,
    isolate_substitution: bool = False,
) -> ResponseResult:
    """
    Zu- oder Absage einer Person speichern und Folgeschritte auslösen.

    ``isolate_substitution`` (Befehl ``attendance.respond``, der in einer Transaktion läuft): Bricht die
    Vertretungsanfrage unerwartet ab, etwa beim Erzeugen der Tagesordnung, geht nur sie zurück (Sicherungspunkt), die
    Rückmeldung bleibt gespeichert. Eine erneute Absage löst die Anfrage dann wieder aus.

    - schreibt Status, Zeitstempel, Herkunft, Vertretungswunsch und (verschlüsselt) den Grund
      in die Anwesenheitszeile; fehlt sie, wird sie aus der Besetzung angelegt
    - bestätigt dabei den Empfang des Ladungsempfängers, über den die Rückmeldung kam
    - Absage mit Vertretungswunsch: Stellvertretung benachrichtigen (einmal je Absage)
    - Zusage nach bereits benachrichtigter Stellvertretung: Stellvertretung entlasten
    """
    if decision not in ("confirm", "decline"):
        raise ValueError(f"Unbekannte Rückmeldung: {decision}")
    wants_substitute = decision == "decline" and substitute_requested
    with transaction.atomic():
        attendance = attendance_service.ensure_attendance(meeting, person)
        # Unter der Zeilensperre frisch lesen: Überlappende Rückmeldungen derselben Person schrieben sonst einen
        # überholten Stand zurück, etwa den Merker einer gerade ausgelösten Vertretungsanfrage
        attendance = SessionAttendance.objects.select_for_update(of=("self",)).get(pk=attendance.pk)
        attendance.person = person
        withdraw = bool(attendance.substitutes_notified_at) and not wants_substitute
        attendance.meeting = meeting  # Mandant für die Verschlüsselung ohne Nachladen
        attendance.status = "confirmed" if decision == "confirm" else "declined"
        attendance.responded_at = timezone.now()
        attendance.response_source = source
        attendance.substitute_requested = wants_substitute
        cast(Any, attendance).set_response_reason_encrypted(
            reason.strip()[:MAX_REASON_LENGTH] if decision == "decline" else ""
        )
        attendance.save()
        if recipient is not None:
            acknowledge(recipient, via=source)

    result = ResponseResult(attendance)
    if withdraw:
        withdraw_substitution(attendance)
    if wants_substitute and isolate_substitution:
        try:
            with transaction.atomic():
                result.substitutes = notify_substitutes(attendance)
        except Exception as exc:  # noqa: BLE001 — die Rückmeldung bleibt gültig, der Abbruch steht im Log
            logger.warning("Vertretungsanfrage abgebrochen (%s); die Rückmeldung bleibt.", type(exc).__qualname__)
            result.substitution_failed = True
    elif wants_substitute:
        result.substitutes = notify_substitutes(attendance)
    return result


def substitute_memberships(meeting: SessionMeeting, person: SessionPerson) -> list[Any]:
    """
    Aktive Stellvertretungen einer Person im Gremium der Sitzung.

    Bei gemeinsamen Sitzungen (Issue #317) zählen alle beteiligten Gremien; wer dort mehrfach als
    Stellvertretung eingetragen ist, wird nur einmal benachrichtigt.
    """
    result: list[Any] = []
    seen: set[Any] = set()
    for membership in attendance_service.active_memberships(meeting).filter(substitute_for=person):
        if membership.person_id == person.pk or membership.person_id in seen:
            continue
        seen.add(membership.person_id)
        result.append(membership)
    return result


def notify_substitutes(attendance: SessionAttendance) -> SubstituteOutcome:
    """
    Hinterlegte Stellvertretung nach einer Absage mit Vertretungswunsch benachrichtigen.

    Legt einen eigenen Versand „Vertretungsanfrage“ an: je Stellvertretung ein Empfänger mit
    eigenem Rückmeldelink (Zustellweg der Person; Brief → Serienbrief). Stellvertretungen, die
    selbst schon abgesagt haben, werden übersprungen. Ohne per Mail erreichbare Stellvertretung
    informiert eine Mail den Sitzungsdienst. Idempotent über ``substitutes_notified_at``.

    Missbrauchsschutz: Wer ständig zwischen Zu- und Absage wechselt, löst höchstens
    ``MAX_SUBSTITUTION_ROUNDS`` Vertretungsanfragen je Sitzung aus und den Hinweis an den
    Sitzungsdienst höchstens einmal je Stunde.
    """
    meeting = attendance.meeting
    absent = attendance.person
    # Erst reservieren, dann versenden: Merker und Rundenzahl werden unter der Zeilensperre geprüft, der Merker
    # gesetzt und der Versand samt Empfängerzeilen noch in dieser Transaktion angelegt. Überlappende Absagen
    # derselben Person lösen so je Absage eine Anfrage aus und zusammen höchstens ``MAX_SUBSTITUTION_ROUNDS``;
    # eine laufende Runde zählt schon mit. Mails und PDF folgen danach, außerhalb der Sperre.
    with transaction.atomic():
        stored = (
            SessionAttendance.objects.select_for_update()
            .filter(pk=attendance.pk)
            .values("substitutes_notified_at")
            .first()
        )
        if stored is None or stored["substitutes_notified_at"] is not None:
            if stored is not None:
                attendance.substitutes_notified_at = stored["substitutes_notified_at"]
            return SubstituteOutcome(already_done=True)
        rounds = (
            SessionInvitationDispatch.objects.filter(
                meeting=meeting, dispatch_type="substitution", recipients__substitute_for=absent
            )
            .distinct()
            .count()
        )
        if rounds >= MAX_SUBSTITUTION_ROUNDS:
            return SubstituteOutcome(limit_reached=True)
        memberships = substitute_memberships(meeting, absent)
        declined = set(
            SessionAttendance.objects.filter(
                meeting=meeting, person_id__in=[m.person_id for m in memberships], status="declined"
            ).values_list("person_id", flat=True)
        )
        candidates = [m for m in memberships if m.person_id not in declined]
        reserved_at = timezone.now()
        attendance.substitutes_notified_at = reserved_at
        attendance.save(update_fields=["substitutes_notified_at", "updated_at"])
        prepared = _prepare_substitution(meeting, absent, candidates) if candidates else None

    outcome = SubstituteOutcome()
    try:
        if prepared is not None:
            outcome = _deliver_substitution(meeting, absent, prepared)
        if not outcome.notified:
            outcome.staff_informed = _notify_staff_without_substitute(attendance, outcome)
    except Exception:
        # Unerwarteter Abbruch außerhalb der Fehlerbehandlung je Empfänger (etwa bei der PDF-Erzeugung): die
        # Reservierung zurücknehmen, damit die Absage die Anfrage erneut auslösen kann
        SessionAttendance.objects.filter(pk=attendance.pk, substitutes_notified_at=reserved_at).update(
            substitutes_notified_at=None
        )
        attendance.substitutes_notified_at = None
        raise
    return outcome


@dataclass
class _PreparedSubstitution:
    """Angelegter Versand „Vertretungsanfrage“: Empfängerzeilen stehen, Mails sind noch nicht verschickt."""

    dispatch: SessionInvitationDispatch
    #: je Stellvertretung mit Mail- oder Portalzustellung: Mitgliedschaft und Empfängerzeile
    pending: list[tuple[Any, SessionInvitationRecipient]]
    outcome: SubstituteOutcome


def _prepare_substitution(
    meeting: SessionMeeting, absent: SessionPerson, memberships: list[Any]
) -> _PreparedSubstitution:
    """Versandvorgang und Empfängerzeilen anlegen (in der Transaktion der Reservierung, ohne Mails)."""
    outcome = SubstituteOutcome()
    date_str = timezone.localtime(meeting.start).strftime("%d.%m.%Y")
    from apps.session import hub_events

    # Drehscheibe (Issue #533): Versandvorgang und Meldung zusammen, vor dem Versand (ohne Personen im Ereignis)
    with hub_events.track(meeting.tenant) as tracked:
        dispatch = SessionInvitationDispatch.objects.create(
            meeting=meeting,
            dispatch_type="substitution",
            subject=f"Vertretungsanfrage: {meeting.name} am {date_str}",
            message=f"Vertretung für {absent.display_name}",
            sent_by=None,
        )
        tracked.invited(meeting, dispatch)
    needs_portal = any(m.person.delivery_channel == "portal" for m in memberships)
    portal_ids = portal_link_service.portal_person_ids(meeting.tenant) if needs_portal else set()
    pending: list[tuple[Any, SessionInvitationRecipient]] = []

    for membership in memberships:
        person = membership.person
        channel = effective_channel(person, portal_ids)
        if channel != "letter" and not person.email:
            outcome.failed.append(person.display_name)
            continue
        recipient = SessionInvitationRecipient.objects.create(
            dispatch=dispatch,
            person=person,
            name=person.display_name,
            email=person.email,
            membership_role=membership.get_role_display(),
            includes_non_public=membership.role != "guest",
            channel=channel,
            status="letter_pending" if channel == "letter" else "failed",
            error="" if channel == "letter" else "Versand nicht abgeschlossen",
            substitute_for=absent,
        )
        if channel == "letter":
            outcome.by_letter.append(person.display_name)
            continue
        pending.append((membership, recipient))
    return _PreparedSubstitution(dispatch=dispatch, pending=pending, outcome=outcome)


def _deliver_substitution(
    meeting: SessionMeeting, absent: SessionPerson, prepared: _PreparedSubstitution
) -> SubstituteOutcome:
    """Vorbereitete Vertretungsanfragen zustellen und den Zustellstatus je Empfänger festhalten."""
    from apps.session.services import invitation_service

    dispatch, outcome = prepared.dispatch, prepared.outcome
    pdfs: dict[bool, bytes] = {}
    format_infos: dict[bool, meeting_format_service.MeetingFormatInfo] = {}

    for membership, recipient in prepared.pending:
        person = membership.person
        channel = recipient.channel
        include_np = recipient.includes_non_public
        attachments: list[tuple[str, Any, str]] | None = None
        # Formatangaben einmal je Fassung (mit bzw. ohne Zugangsweg), nicht je Empfänger
        if include_np not in format_infos:
            format_infos[include_np] = meeting_format_service.describe(meeting, for_members=include_np)
        if channel == "email":
            if include_np not in pdfs:
                pdfs[include_np] = invitation_service.build_agenda_pdf(
                    meeting, include_non_public=include_np, format_info=format_infos[include_np]
                )
            attachments = [("einladung-tagesordnung.pdf", pdfs[include_np], "application/pdf")]
        try:
            context = _mail_context(recipient, format_infos[include_np])
            context.update({"absent": absent, "has_attachments": bool(attachments)})
            _send(
                "emails/session/substitute_request.html",
                context,
                subject=dispatch.subject,
                to=recipient.email,
                tenant=meeting.tenant,
                attachments=attachments,
            )
            recipient.status, recipient.error, recipient.sent_at = "sent", "", timezone.now()
            outcome.notified.append(person.display_name)
            outcome.notified_ids.append(str(person.pk))
        except Exception as exc:  # noqa: BLE001 — Zustellstatus je Empfänger dokumentieren, Rückmeldung bleibt gültig
            logger.exception("Vertretungsanfrage konnte nicht versendet werden.")
            recipient.error = str(exc)[:1000]
            outcome.failed.append(person.display_name)
        recipient.save(update_fields=["status", "error", "sent_at"])

    _log_event(
        "invitation_sent",
        meeting,
        user=None,
        changes={
            "versandart": dispatch.get_dispatch_type_display(),
            "vertretung_fuer": absent.display_name,
            "empfaenger_versandt": len(outcome.notified),
            "empfaenger_brief": len(outcome.by_letter),
            "empfaenger_fehlgeschlagen": len(outcome.failed),
        },
    )
    return outcome


def _notify_staff_without_substitute(attendance: SessionAttendance, outcome: SubstituteOutcome) -> bool:
    """
    Sitzungsdienst informieren, wenn keine Stellvertretung per Mail erreicht wurde.

    Empfänger wie bei den Fristen-Erinnerungen: Sitzungsdienst (``edit_meetings``), bei einer
    nichtöffentlichen Sitzung nur, wer sie selbst sehen darf.
    """
    meeting = attendance.meeting
    recipients = StaffRecipients(meeting.tenant, "edit_meetings").for_meeting(meeting)
    if not recipients or not cache.add(f"session-ladung:vertretung-gesucht:{attendance.pk}", 1, timeout=60 * 60):
        return False
    context = {
        "tenant": meeting.tenant,
        "meeting": meeting,
        "absent": attendance.person,
        "start_local": timezone.localtime(meeting.start),
        "outcome": outcome,
        "overview_url": _site_url()
        + reverse(
            "session:meeting_invitation_status",
            kwargs={"tenant_slug": meeting.tenant.slug, "meeting_id": meeting.id},
        ),
    }
    subject = f"Vertretung gesucht: {meeting.name} am {timezone.localtime(meeting.start).strftime('%d.%m.%Y')}"
    sent = False
    for address in recipients:
        try:
            _send("emails/session/substitute_missing.html", context, subject=subject, to=address, tenant=meeting.tenant)
            sent = True
        except Exception:  # noqa: BLE001 — Hinweis an den Sitzungsdienst darf die Rückmeldung nicht verhindern
            logger.exception("Hinweis an den Sitzungsdienst (Vertretung gesucht) konnte nicht versendet werden.")
    return sent


def withdraw_substitution(attendance: SessionAttendance) -> int:
    """Benachrichtigte Stellvertretungen entlasten, wenn die Person doch teilnimmt (bzw. keine Vertretung mehr braucht)."""
    meeting = attendance.meeting
    rows = list(
        SessionInvitationRecipient.objects.filter(
            dispatch__meeting=meeting,
            dispatch__dispatch_type="substitution",
            substitute_for=attendance.person,
            status="sent",
        ).select_related("dispatch__meeting__tenant", "dispatch__meeting__organization", "person")
    )
    informed = 0
    subject = f"Vertretung nicht mehr erforderlich: {meeting.name}"
    for recipient in rows:
        if not recipient.email:
            continue
        try:
            context = _mail_context(recipient)
            context["absent"] = attendance.person
            _send(
                "emails/session/substitute_withdrawn.html",
                context,
                subject=subject,
                to=recipient.email,
                tenant=meeting.tenant,
            )
            informed += 1
        except Exception:  # noqa: BLE001 — Entwarnung ist ein Zusatzhinweis, die Rückmeldung bleibt gespeichert
            logger.exception("Entwarnung an die Stellvertretung konnte nicht versendet werden.")
    SessionAttendance.objects.filter(pk=attendance.pk).update(substitutes_notified_at=None)
    attendance.substitutes_notified_at = None
    return informed


def substitution_requests(attendance: SessionAttendance | None) -> list[SessionInvitationRecipient]:
    """Vertretungsanfragen, die nach der Absage dieser Person verschickt wurden (für die Rückmeldeseite)."""
    if attendance is None or not attendance.substitute_requested or attendance.substitutes_notified_at is None:
        return []
    # Der Name ist verschlüsselt (#1695): sortiert wird nach dem Laden
    return sortiert(
        SessionInvitationRecipient.objects.filter(
            dispatch__meeting_id=attendance.meeting_id,
            dispatch__dispatch_type="substitution",
            substitute_for_id=attendance.person_id,
        ),
        "name",
    )


def response_reason(attendance: SessionAttendance | None) -> str:
    """Entschlüsselter Grund der Absage (nur für den Sitzungsdienst bzw. die Person selbst)."""
    if attendance is None or not attendance.response_reason_encrypted:
        return ""
    return str(cast(Any, attendance).get_response_reason_decrypted() or "")


# =============================================================================
# Übersicht und Erinnerung für den Sitzungsdienst
# =============================================================================


@dataclass
class PersonStatus:
    """Ladungsstatus einer Person in einer Sitzung (alle Versände, Rückmeldung)."""

    person: SessionPerson | None
    name: str
    rows: list[SessionInvitationRecipient]
    attendance: SessionAttendance | None = None
    reason: str = ""

    @property
    def latest(self) -> SessionInvitationRecipient:
        return self.rows[-1]

    @property
    def role(self) -> str:
        return str(self.latest.membership_role)

    @property
    def mail_rows(self) -> list[SessionInvitationRecipient]:
        return [r for r in self.rows if r.channel in MAIL_CHANNELS and r.status == "sent"]

    @property
    def acknowledgement(self) -> str:
        """„confirmed“ (alle Versände bestätigt), „partial“, „open“ oder „none“ (nichts zu bestätigen)."""
        relevant = [r for r in self.rows if r.status in ("sent", "letter_sent")]
        if not relevant:
            return "none"
        done = [r for r in relevant if r.acknowledged_at]
        if len(done) == len(relevant):
            return "confirmed"
        return "partial" if done else "open"

    @property
    def responded(self) -> bool:
        return self.attendance is not None and self.attendance.status in ("confirmed", "declined")

    @property
    def response_label(self) -> str:
        attendance = self.attendance
        if attendance is None or attendance.status == "invited":
            return "offen"
        if attendance.status == "declined" and attendance.substitute_requested:
            return "Abgesagt, Vertretung erbeten"
        return str(attendance.get_status_display())

    @property
    def substitution_for(self) -> SessionPerson | None:
        for row in reversed(self.rows):
            if row.substitute_for is not None:
                return row.substitute_for
        return None


@dataclass
class MeetingOverview:
    rows: list[PersonStatus]

    @property
    def total(self) -> int:
        return len(self.rows)

    @property
    def acknowledged(self) -> int:
        return sum(1 for r in self.rows if r.acknowledgement == "confirmed")

    @property
    def confirmed(self) -> int:
        return sum(1 for r in self.rows if r.attendance is not None and r.attendance.status == "confirmed")

    @property
    def declined(self) -> int:
        return sum(1 for r in self.rows if r.attendance is not None and r.attendance.status == "declined")

    @property
    def open_responses(self) -> int:
        return sum(1 for r in self.rows if not r.responded)


def meeting_overview(meeting: SessionMeeting, *, include_reasons: bool) -> MeetingOverview:
    """Status je Empfänger: Versände, Empfangsbestätigung und Rückmeldung (zwei Abfragen)."""
    recipients = list(
        SessionInvitationRecipient.objects.filter(dispatch__meeting=meeting)
        .select_related("dispatch", "person", "substitute_for")
        .order_by("dispatch__sent_at", "created_at")  # Name verschlüsselt (#1695)
    )
    attendances = {
        a.person_id: a
        for a in SessionAttendance.objects.filter(meeting=meeting).select_related("meeting__tenant", "person")
    }
    grouped: dict[Any, PersonStatus] = {}
    for row in recipients:
        key = row.person_id or f"ohne-person:{row.pk}"
        status = grouped.get(key)
        if status is None:
            status = PersonStatus(person=row.person, name=row.name, rows=[])
            grouped[key] = status
            if row.person_id:
                status.attendance = attendances.get(row.person_id)
        status.rows.append(row)
    rows = sorted(
        grouped.values(), key=lambda s: (s.person.family_name, s.person.given_name) if s.person else ("", s.name)
    )
    if include_reasons:
        for status in rows:
            status.reason = response_reason(status.attendance)
    return MeetingOverview(rows)


def send_reminder_mail(
    recipient: SessionInvitationRecipient, *, subject: str, missing_acknowledgement: bool, missing_response: bool
) -> None:
    """
    Erinnerung zur Ladung an einen Empfänger mit persönlichem Rückmeldelink (Issue #619).

    Wer erinnert wird, entscheidet :mod:`apps.session.services.rsvp_reminders` (Knopf und täglicher
    Lauf); Fehler beim Versand gehen an den Aufrufer.
    """
    context = _mail_context(recipient)
    context.update({"missing_acknowledgement": missing_acknowledgement, "missing_response": missing_response})
    _send(
        "emails/session/invitation_reminder.html",
        context,
        subject=subject,
        to=recipient.email,
        tenant=recipient.dispatch.meeting.tenant,
        kind="session.erinnerung",
    )
    recipient.reminder_count += 1
    recipient.last_reminded_at = timezone.now()
    recipient.save(update_fields=["reminder_count", "last_reminded_at"])


def mark_letters_sent(dispatch: SessionInvitationDispatch) -> int:
    """Briefe eines Versands als zur Post gegeben vermerken (Zeitpunkt = jetzt)."""
    count = dispatch.recipients.filter(status="letter_pending").update(status="letter_sent", sent_at=timezone.now())
    if count:
        # ``update`` sendet keine Signale: Ladung und Rückmeldungen selbst benachrichtigen (Issue #1821)
        session_echtzeit.sitzung_melden(dispatch.meeting_id)
        _log_event(
            "update",
            dispatch.meeting,
            changes={"briefversand": {"versandart": dispatch.get_dispatch_type_display(), "briefe": count}},
        )
    return int(count)


def latest_recipient(meeting: SessionMeeting, person: SessionPerson) -> SessionInvitationRecipient | None:
    """Jüngster zustellbarer Versand an eine Person (für Links in Erinnerungen)."""
    return (
        SessionInvitationRecipient.objects.filter(dispatch__meeting=meeting, person=person, status="sent")
        .select_related("dispatch__meeting")
        .order_by("-dispatch__sent_at")
        .first()
    )


# =============================================================================
# Rückmeldung im Portal (mandari Work)
# =============================================================================


@dataclass
class PortalInvitation:
    """Eine Sitzung mit allen Versänden an die Person und ihrer Rückmeldung."""

    meeting: SessionMeeting
    rows: list[SessionInvitationRecipient]
    attendance: SessionAttendance | None = None

    @property
    def latest(self) -> SessionInvitationRecipient:
        return self.rows[-1]

    @property
    def open_rows(self) -> list[SessionInvitationRecipient]:
        return [r for r in self.rows if r.acknowledged_at is None and r.status in ("sent", "letter_sent")]

    @property
    def can_respond(self) -> bool:
        meeting = self.meeting
        return not meeting.cancelled and meeting.meeting_state != "cancelled" and meeting.start > timezone.now()

    @property
    def substitute_for(self) -> SessionPerson | None:
        for row in reversed(self.rows):
            if row.substitute_for is not None:
                return row.substitute_for
        return None


def portal_invitations(person: SessionPerson) -> list[PortalInvitation]:
    """Anstehende Ladungen einer Person (Sitzungen ab heute), älteste zuerst."""
    today_start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    rows = list(
        SessionInvitationRecipient.objects.filter(
            person=person, dispatch__meeting__tenant_id=person.tenant_id, dispatch__meeting__start__gte=today_start
        )
        .select_related("dispatch__meeting__organization", "dispatch__meeting__tenant", "substitute_for")
        .order_by("dispatch__meeting__start", "dispatch__sent_at")
    )
    grouped: dict[Any, PortalInvitation] = {}
    for row in rows:
        meeting = row.dispatch.meeting
        entry = grouped.get(meeting.pk)
        if entry is None:
            entry = PortalInvitation(meeting=meeting, rows=[])
            grouped[meeting.pk] = entry
        entry.rows.append(row)
    attendances = SessionAttendance.objects.filter(person=person, meeting_id__in=list(grouped))
    for attendance in attendances:
        grouped[attendance.meeting_id].attendance = attendance
    return list(grouped.values())


def portal_recipient(person: SessionPerson, recipient_id: Any) -> SessionInvitationRecipient | None:
    """Ladungsempfänger der Person (fremde Empfänger bleiben unsichtbar)."""
    return (
        SessionInvitationRecipient.objects.filter(
            pk=recipient_id, person=person, dispatch__meeting__tenant_id=person.tenant_id
        )
        .select_related("dispatch__meeting__organization", "dispatch__meeting__tenant", "person")
        .first()
    )


def acknowledge_meeting(person: SessionPerson, meeting: SessionMeeting, *, via: Source) -> int:
    """Alle offenen Versände einer Sitzung an die Person bestätigen (Portal: „Erhalt bestätigen“)."""
    count = int(
        SessionInvitationRecipient.objects.filter(
            dispatch__meeting=meeting, person=person, acknowledged_at__isnull=True
        )
        .exclude(status__in=("failed", "letter_pending"))
        .update(acknowledged_at=timezone.now(), acknowledged_via=via)
    )
    if count:
        # ``update`` sendet keine Signale: offene Rückmeldungsseiten selbst benachrichtigen (Issue #1821)
        session_echtzeit.sitzung_melden(meeting.pk)
    return count
