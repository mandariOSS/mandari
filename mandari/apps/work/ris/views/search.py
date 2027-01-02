# SPDX-License-Identifier: AGPL-3.0-or-later
"""
RIS views for the Work module.

Provides wrapped versions of insight_core views with organization context,
giving users access to their municipality's council information system.
"""

from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.cache import patch_vary_headers
from django.views.generic import TemplateView

from apps.common.mixins import WorkViewMixin
from insight_core.services.search_filters import SearchQuery

from .. import fragen, suche, wissensbasis
from ._mixins import RISBodiesMixin


class RISSearchView(RISBodiesMixin, WorkViewMixin, TemplateView):
    """
    RIS search across all entities.

    Treffer nach Vorgang gruppiert, mit Filterleiste wie im Bürgerportal und gewichtet nach dem Bezug der Fraktion
    (Issue #853, ``apps.work.ris.suche``). Live-Suche, Filter und Reiter fragen dieselbe Adresse per HTMX ab und
    bekommen nur den Ergebnisbereich (Seite 1) bzw. die nächsten Treffer (ab Seite 2).
    """

    template_name = "work/ris/suche.html"
    permission_required = "ris.view"

    def render_to_response(self, context, **response_kwargs):
        vorlage = suche.teilvorlage(self.request.headers, context)
        if vorlage is None:
            response = super().render_to_response(context, **response_kwargs)
        elif not vorlage:
            response = HttpResponse("")
        else:
            response = render(self.request, vorlage, context)
        # Dieselbe Adresse liefert Seite oder Ausschnitt: Caches müssen beides auseinanderhalten
        patch_vary_headers(response, ("HX-Request", "HX-History-Restore-Request"))
        return response

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["suche_adresse"] = reverse("work:ris_search", kwargs={"org_slug": self.organization.slug})

        bodies = self.setup_body_context(context)
        if bodies is None:
            return context
        from django.conf import settings

        # Stand nur mit den Facetten der Suche Stufe 2 (Issue #940)
        params = SearchQuery.from_get(
            self.request.GET, facetten=bool(getattr(settings, "INSIGHT_SEARCH_FACETTEN", False))
        )
        context |= {"params": params, "query": params.query, "page": params.page, "suche_fokus": not params.query}
        if suche.ganze_seite(self.request.headers):
            # Der Knopf „Mit KI recherchieren“ steht nur auf der ganzen Seite; Ausschnitte (Live-Suche je Tastendruck)
            # brauchen weder Schlüssel noch Kontingent. Ohne JavaScript schickt der Knopf ki=1 mit der Suche: Die
            # Seite bietet dann an, die Recherche zu starten (POST mit CSRF-Schutz, Issue #1823)
            context["fragen_verfuegbar"] = fragen.verfuegbar(self.organization)
            context["eigene_quellen"] = context["fragen_verfuegbar"] and wissensbasis.verfuegbar(
                self.organization, self.membership
            )
            context["ki_bestaetigen"] = context["fragen_verfuegbar"] and suche.ki_angefragt(self.request.GET)
        if suche.zu_kurz(params):
            # Leerzustand (Issue #1823): Filter ohne Suchbegriff und die bisherige Übersicht
            context |= suche.start(self.organization, self.membership, params, bodies, context["body"])
            return context
        context |= suche.ergebnis(self.organization, self.membership, params, bodies)
        return context
