# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gemeinsame Hilfen der Fraktionssitzungs-Views: Sitzungskontext, Teil-Rendering, HTMX-Antworten, TOP-Nummerierung."""

import logging
from datetime import timedelta

from django.http import HttpResponse
from django.template.loader import render_to_string
from django.utils import timezone

from apps.common.feldverschluesselung import sortiert

from ..models import (
    FactionMeeting,
)

logger = logging.getLogger(__name__)

#: Videolink (Issue #872): ``FactionMeeting.video_link`` ist ein URLField mit Höchstlänge – längere Links werden
#: mit fester Meldung abgewiesen statt mit einem Datenbankfehler
VIDEO_LINK_MAX_LENGTH = FactionMeeting._meta.get_field("video_link").max_length or 200
VIDEO_LINK_TOO_LONG = f"Der Videolink darf höchstens {VIDEO_LINK_MAX_LENGTH} Zeichen lang sein."


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _get_meeting_context(view, meeting):
    """
    Gemeinsamer Kontext der Seiten vor und nach der Sitzung (Vorbereiten, Protokoll): was das Mitglied darf, Teilnahmen,
    eigene Vorschläge. Tagesordnung und Protokoll baut die jeweilige Seite selbst.
    """
    from apps.common.permissions import PermissionChecker
    from apps.tenants.models import Membership

    from ..agenda import editable_by, open_for_members, open_for_proposals
    from ..deletion import can_delete
    from ..visibility import can_view_internal as _can_view_internal

    checker = PermissionChecker(view.membership)
    can_view_internal = _can_view_internal(view.membership)
    attendances = meeting.attendances.select_related("membership__user")

    can_edit = editable_by(meeting, view.membership)
    can_start = (
        view.membership.has_permission("faction.start")
        and meeting.status in ["planned", "invited"]
        and meeting.start - timedelta(minutes=30) <= timezone.now()
    )
    # Teilnahme-Workflow (Issue #67): keine Anwesenheitspflege mehr nach der Bestätigung durch den Vorstand
    can_manage_attendance = view.membership.has_permission("faction.manage") and meeting.attendance_confirmed_at is None

    # TOPs direkt eintragen (Issue #872): Verwaltung der Sitzung oder agenda.create (Ratsmitglieder)
    can_create_directly = checker.can_create_agenda_items_directly()
    can_add_items = can_edit or (can_create_directly and open_for_members(meeting))

    # Mitglieder, die sich als Teilnehmende ergänzen lassen
    existing_ids = list(attendances.filter(membership__isnull=False).values_list("membership_id", flat=True))
    available_members = (
        Membership.objects.filter(organization=view.organization, is_active=True)
        .exclude(id__in=existing_ids)
        .select_related("user")
    )

    # Eigene Vorschläge mit Stand (offen/abgelehnt) für die Vorschlagenden
    my_proposals = meeting.agenda_items.filter(
        proposed_by=view.membership, proposal_status__in=["proposed", "rejected"]
    ).order_by("proposed_at")
    if not can_view_internal:
        # Auch eigene NÖ-Vorschläge nur, solange die Vereidigung besteht
        my_proposals = my_proposals.exclude(visibility="internal")

    return {
        "meeting": meeting,
        "can_view_internal": can_view_internal,
        # Nichtöffentliche Unterlage (PDF) einlesen und TOPs vorschlagen (Issue #873)
        "can_import_internal_documents": _can_import_internal(view.membership, meeting),
        "attendances": attendances,
        "my_attendance": meeting.attendances.filter(membership=view.membership).first(),
        "can_edit": can_edit,
        "can_delete": can_delete(view.membership),  # endgültiges Löschen nur mit dem Recht dafür (Issue #897)
        "can_start": can_start,
        "can_manage_attendance": can_manage_attendance,
        "can_add_items": can_add_items,
        "can_propose_agenda": (
            checker.can_propose_agenda_items() and not can_create_directly and open_for_proposals(meeting)
        ),
        "can_approve_proposals": checker.can_approve_agenda_items(),
        "pending_proposals": offene_vorschlaege(meeting, intern=can_view_internal),
        "my_proposals": my_proposals,
        "available_members": sortiert(available_members, "user__last_name", "user__first_name"),
        "organization": view.organization,
        "org_slug": view.organization.slug,
        "membership": view.membership,
    }


def _can_import_internal(membership, meeting) -> bool:
    from ..internal_documents import can_import, is_editable

    return is_editable(meeting) and can_import(membership, meeting)


def _render_partial(template_name, context, request=None):
    """Render a template partial to string."""
    return render_to_string(template_name, context, request=request)


def _htmx_response(html, trigger=None, refresh=False):
    """Build an HTMX response with optional triggers."""
    response = HttpResponse(html)
    if trigger:
        response["HX-Trigger"] = trigger
    if refresh:
        response["HX-Refresh"] = "true"
    return response


def _apply_approval_item_decision(agenda_item, decision, meeting, membership):
    """
    Genehmigungs-TOP auswerten: eine angenommene Abstimmung auf dem
    automatischen ersten TOP genehmigt das Protokoll der vorherigen Sitzung
    (ProtocolApprovalService setzt Status, Flag und Genehmigungs-Metadaten).
    """
    from ..services import apply_approval_item_decision

    return apply_approval_item_decision(agenda_item, decision, meeting, membership)


def offene_vorschlaege(meeting, *, intern: bool):
    """
    TOP-Vorschläge, die auf Genehmigung warten (vor der Sitzung, in der laufenden Sitzung und beim Protokoll, Issue
    #1287). NÖ-Vorschläge nur für Vereidigte (``intern``). Organisation mitgeladen: Die Beschreibung wird je Vorschlag
    mit ihrem Schlüssel entschlüsselt.
    """
    vorschlaege = (
        meeting.agenda_items.filter(proposal_status="proposed")
        .select_related("proposed_by__user", "meeting__organization")
        .prefetch_related("proposed_by__roles")
        .order_by("proposed_at", "created_at")
    )
    return vorschlaege if intern else vorschlaege.exclude(visibility="internal")


def _renumber_items(meeting, visibility):
    """Renumber items after reordering — offene und abgelehnte Vorschläge bleiben ohne Nummer (Issue #872)."""
    from ..agenda import renumber

    renumber(meeting, visibility)


# ---------------------------------------------------------------------------
# 1. List + Create
# ---------------------------------------------------------------------------
