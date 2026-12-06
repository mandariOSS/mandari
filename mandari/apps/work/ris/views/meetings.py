# SPDX-License-Identifier: AGPL-3.0-or-later
"""
RIS views for the Work module.

Provides wrapped versions of insight_core views with organization context,
giving users access to their municipality's council information system.
"""

from typing import Any

from django.contrib import messages
from django.core.paginator import Paginator
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.views.generic import TemplateView, View

from apps.common.mixins import WorkViewMixin
from apps.work.befehle import ausfuehren
from apps.work.befehle.ris import ZURUECKNEHMEN, inhalt_zuruecknehmen
from hub.live import selectors as live_selectors

from .. import neu, selectors, verknuepfungen
from ._mixins import RISBodiesMixin

#: Meldungen der Rücknahme einer Übernahme (Issue #868)
ZURUECKGENOMMEN = "Übernahme zurückgenommen. Die Daten stehen wieder an der früheren Veröffentlichung der Sitzung."
TEILWEISE = (
    "Übernahme zurückgenommen. Einzelne Datensätze bleiben an dieser Sitzung, weil an der früheren Veröffentlichung "
    "schon ein Gegenstück steht."
)
#: Wert von ``zurueck`` im Formular der Sitzungsvorbereitung: nach dem Zurücknehmen dorthin zurück
VORBEREITUNG = "vorbereitung"


class RISMeetingsView(RISBodiesMixin, WorkViewMixin, TemplateView):
    """RIS meetings list."""

    template_name = "work/ris/meetings.html"
    neue_vorlage = "work/ris/neu/sitzungen.html"
    permission_required = "ris.view"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "ris"
        context["active_subnav"] = "ris_meetings"

        bodies = self.setup_body_context(context)
        if bodies is None:
            return context

        params = self.request.GET
        view_mode = params.get("view", "upcoming")
        context["view_mode"] = view_mode

        org_id = params.get("org")
        if org_id:
            context["selected_org"] = org_id

        year = None
        raw_year = params.get("year")
        if raw_year:
            try:
                year = int(raw_year)
                context["selected_year"] = year
            except ValueError:
                pass

        meetings = selectors.meetings_queryset(bodies, view_mode=view_mode, organization_id=org_id or "", year=year)
        context["organizations"] = selectors.organizations_for_filter(bodies)
        context["years"] = selectors.meeting_years(bodies)

        paginator = Paginator(meetings, 25)
        context["meetings"] = paginator.get_page(params.get("page", 1))
        context["paginator"] = paginator
        if self.neu:
            context |= neu.sitzungen(self.organization, self.membership, context["meetings"])
        return context


class RISMeetingDetailView(RISBodiesMixin, WorkViewMixin, TemplateView):
    """RIS meeting detail view."""

    template_name = "work/ris/meeting_detail.html"
    neue_vorlage = "work/ris/neu/sitzung.html"
    permission_required = "ris.view"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "ris"
        context["active_subnav"] = "ris_meetings"

        bodies = self.setup_body_context(context)
        if bodies is None:
            return context

        meeting = selectors.meeting_in_bodies(bodies, kwargs["meeting_id"])
        if meeting is None:
            # Von Session zurückgenommen: Hinweis ohne Inhalt wie im Bürgerportal (410), sonst 404
            return self.zurueckgenommen(
                context, selectors.withdrawn_meeting(bodies, kwargs["meeting_id"]), "work:ris_meetings"
            )
        context["meeting"] = meeting
        context["organizations"] = meeting.organizations.all()
        # Live-Seite in Insight, wenn die Sitzung übertragen wird, wurde oder werden kann (Issue #951)
        context["live"] = live_selectors.live_verweis(meeting)
        # Übernahme der Work-Daten aus einer früheren Veröffentlichung dieser Sitzung (Issue #868)
        context["uebernahme"] = verknuepfungen.uebernahme_der_sitzung(self.organization, meeting.pk)
        context["darf_zuruecknehmen"] = (
            context["uebernahme"] is not None
            and self.membership is not None
            and self.membership.has_permission("organization.edit")
        )
        if self.neu:
            # Tagesordnung mit allen Vorlagen in einer Abfrage und „Für die Fraktion“ (statt einer Abfrage je Punkt)
            context |= neu.sitzung(self.organization, self.membership, meeting)
            return context
        context["agenda_items"] = selectors.agenda_items_with_papers(meeting)
        return context


class RISUebernahmeView(WorkViewMixin, View):
    """Übernahme aus einer früheren Veröffentlichung der Sitzung zurücknehmen (``work.risreassignment.revert``)."""

    permission_required = "organization.edit"

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self  # WorkViewMixin ohne Typangaben
        # Die Seite gehört zu einer Sitzung der eigenen Kommunen; was zurückgenommen wird, prüft der Befehl
        bodies = selectors.bodies_for_organization(ansicht.organization)
        if selectors.meeting_in_bodies(bodies, kwargs["meeting_id"]) is None:
            raise Http404
        ergebnis = ausfuehren(request, ZURUECKNEHMEN, inhalt_zuruecknehmen(request.POST))
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
        elif ergebnis.quittung.data["offen"]:
            messages.warning(request, TEILWEISE)
        else:
            messages.success(request, ZURUECKGENOMMEN)
        # Aus der Sitzungsvorbereitung zurück dorthin, sonst zur Sitzungsseite der Recherche
        zur_vorbereitung = request.POST.getlist("zurueck") == [VORBEREITUNG]
        ziel = "work:meeting_prepare" if zur_vorbereitung else "work:ris_meeting_detail"
        return redirect(ziel, org_slug=ansicht.organization.slug, meeting_id=kwargs["meeting_id"])
