# SPDX-License-Identifier: AGPL-3.0-or-later
"""
RIS views for the Work module.

Provides wrapped versions of insight_core views with organization context,
giving users access to their municipality's council information system.
"""

from typing import Any

from django.http import HttpResponse
from django.shortcuts import redirect
from django.views.generic import TemplateView

from apps.common.mixins import WorkViewMixin
from apps.work.stats_text import ris_overview_sentence

from .. import selectors
from ._mixins import RISBodiesMixin


class RISOverviewView(RISBodiesMixin, WorkViewMixin, TemplateView):
    """
    RIS overview page with statistics.

    Im neuen Erscheinungsbild ist die Suche die Startseite der Recherche und die Übersicht ihr Leerzustand
    (Issue #1823, ``apps.work.ris.suche.start``): Die Adresse führt dorthin. ``?ansicht=bisher`` zeigt weiter die
    bisherige Übersicht.
    """

    template_name = "work/ris/overview.html"
    #: Nur, damit ``neu`` (Schalter je Organisation, ``?ansicht=bisher``) wie bei den übrigen Seiten gilt
    neue_vorlage = "work/ris/suche.html"
    permission_required = "ris.view"

    def render_to_response(self, context: dict[str, Any], **response_kwargs: Any) -> HttpResponse:
        ansicht: Any = self  # Mixins ohne Typangaben
        if ansicht.neu:
            return redirect("work:ris_search", org_slug=ansicht.organization.slug)
        return super().render_to_response(context, **response_kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if self.neu:
            return context  # leitet zur Suche weiter (render_to_response)
        context["active_nav"] = "ris"
        context["active_subnav"] = "ris_overview"

        # Get the linked OParl bodies (multi-Kommune-fähig)
        bodies = self.setup_body_context(context)
        if bodies is None:
            return context

        context["stats"] = selectors.overview_stats(bodies)
        # Zahlen im Satz statt als Zählerkacheln (Issue #851)
        context["stats_sentence"] = ris_overview_sentence(context["stats"])
        context["recent_papers"] = selectors.recent_papers(bodies)
        context["upcoming_meetings"] = selectors.upcoming_meetings(bodies)
        return context
