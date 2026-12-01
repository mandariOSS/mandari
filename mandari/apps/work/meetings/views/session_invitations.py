# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ladungen der Verwaltung im Work-Portal (Issue #225).

Mandatstragende, deren Work-Konto eindeutig einer Person im Sitzungsdienst zugeordnet ist
(bestätigte, identische E-Mail-Adresse bei aktiver Verbindung Fraktion ↔ Verwaltung, siehe
``apps/session/services/portal_link_service.py``), sehen hier ihre Ladungen, laden die
Tagesordnung und melden sich zurück – ohne Rückmeldelink. Die Logik liegt in den Session-Services; Rückmeldung und
Empfangsbestätigung sind die Befehle ``attendance.respond`` und ``invitation.acknowledge`` von Session (Issue #541),
dieselben wie über den Rückmeldelink, im Sitzungsdienst und über die Schnittstelle.
"""

from __future__ import annotations

from typing import Any, Final, cast

from django.contrib import messages
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.views import View
from django.views.generic import TemplateView

from apps.common.mixins import WorkViewMixin
from apps.session.models import SessionInvitationRecipient, SessionPerson
from apps.session.services import invitation_response_service, invitation_service, portal_link_service
from apps.work.rahmen import NeueVorlageMixin
from hub.commands import ausfuehren

#: Meldung des Portals, wenn die Sitzung keine Rückmeldung mehr annimmt
CLOSED: Final = "Die Sitzung hat bereits begonnen oder ist abgesagt."
#: Befehle von Session, angesprochen über ihren Namen (Work kennt die Fachmodule nicht, nur ihre Verträge)
RESPOND: Final = "attendance.respond"
ACKNOWLEDGE: Final = "invitation.acknowledge"
PORTAL: Final = "portal"
RESPONSES_CLOSED: Final = "rueckmeldung-geschlossen"


def _portal_person(view: Any) -> SessionPerson | None:
    return portal_link_service.person_for_user(view.request.user, view.organization)


def _recipient_or_404(view: Any, recipient_id: Any) -> tuple[SessionPerson, SessionInvitationRecipient]:
    person = _portal_person(view)
    if person is None:
        raise Http404("Keine Zuordnung zum Sitzungsdienst")
    recipient = invitation_response_service.portal_recipient(person, recipient_id)
    if recipient is None:
        raise Http404("Ladung nicht gefunden")
    return person, recipient


class SessionInvitationListView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Anstehende Ladungen der Verwaltung mit Empfangsbestätigung und Rückmeldung (neues Erscheinungsbild: #951)."""

    template_name = "work/meetings/session_invitations.html"
    neue_vorlage = "work/meetings/neu/ladungen.html"
    permission_required = "meetings.view"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        person = _portal_person(self)
        context["active_nav"] = "meetings"
        context["person"] = person
        context["connected_tenant"] = portal_link_service.tenant_for_organization(cast(Any, self).organization)
        context["invitations"] = invitation_response_service.portal_invitations(person) if person else []
        return context


class SessionInvitationRespondView(WorkViewMixin, View):
    """Erhalt bestätigen, zu- oder absagen (POST)."""

    http_method_names = ["post"]
    permission_required = "meetings.view"

    def post(self, request: HttpRequest, org_slug: str, recipient_id: Any) -> HttpResponse:
        person, recipient = _recipient_or_404(self, recipient_id)
        meeting = recipient.dispatch.meeting
        form = invitation_response_service.parse_response_form(request.POST)
        back = redirect("work:session_invitations", org_slug=org_slug)
        if form.action == "acknowledge":
            if not invitation_response_service.is_open_for_responses(meeting):
                # Im Portal endet mit dem Sitzungsbeginn auch die Empfangsbestätigung (wie bisher)
                messages.error(request, CLOSED)
                return back
            name = ACKNOWLEDGE
            body: dict[str, Any] = {
                "recipient": str(recipient.pk),
                "meeting": str(meeting.pk),
                "source": PORTAL,
            }
        elif form.decision is not None:
            name = RESPOND
            body = invitation_response_service.command_body(meeting, person, form, PORTAL)
        else:
            messages.error(request, "Unbekannte Aktion.")
            return back
        # Work sendet den Befehl an Session als Eigentümer, im Namen der angemeldeten Person
        ergebnis = ausfuehren(request, name, body, mandant=f"session:{meeting.tenant_id}")
        if ergebnis.quittung is None:
            closed = ergebnis.problem is not None and ergebnis.problem.kind == RESPONSES_CLOSED
            messages.error(request, CLOSED if closed else ergebnis.meldung)
            return back
        notified = invitation_response_service.person_names(
            meeting.tenant, ergebnis.quittung.data.get("benachrichtigt", [])
        )
        if name == ACKNOWLEDGE:
            messages.success(request, "Empfang bestätigt.")
        elif notified:
            messages.success(
                request, f"Absage gespeichert. Ihre Stellvertretung wurde benachrichtigt: {', '.join(notified)}."
            )
        else:
            messages.success(request, "Ihre Rückmeldung ist gespeichert.")
        if ergebnis.quittung.data.get("vertretungsanfrage_abgebrochen"):
            messages.warning(request, invitation_response_service.SUBSTITUTION_FAILED)
        return back


class SessionInvitationAgendaView(WorkViewMixin, View):
    """
    Tagesordnung als PDF in der Variante, die die Person erhalten hat (Ö/NÖ, Nachtrag).

    Das PDF entsteht bei jedem Abruf aus dem heutigen Stand der Tagesordnung. Den nichtöffentlichen Teil und den
    Zugangsweg für Zugeschaltete gibt es deshalb nur, solange die Person zum Empfängerkreis der vollständigen
    Ladung gehört (Sitz in einem beteiligten Gremium zum Sitzungsdatum, mehr als Gast). Wer vor der Sitzung
    ausgeschieden oder Gast geworden ist, erhält die öffentliche Fassung.
    """

    http_method_names = ["get"]
    permission_required = "meetings.view"

    def get(self, request: HttpRequest, org_slug: str, recipient_id: Any) -> HttpResponse:
        person, recipient = _recipient_or_404(self, recipient_id)
        meeting = recipient.dispatch.meeting
        supplementary = recipient.dispatch.dispatch_type == "supplementary"
        # Dieselbe Regel wie beim Versand: Empfängerkreis nach heutigem Stand, nicht nach dem der Ladung
        full_agenda = recipient.includes_non_public and any(
            entry["person"].pk == person.pk and entry["include_non_public"]
            for entry in invitation_service.get_recipients(meeting)
        )
        pdf = invitation_service.build_agenda_pdf(
            meeting, include_non_public=full_agenda, supplementary_only=supplementary
        )
        filename = "nachtrags-tagesordnung.pdf" if supplementary else "einladung-tagesordnung.pdf"
        response = HttpResponse(pdf, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response
