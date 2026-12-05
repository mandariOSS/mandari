# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Seite „Suche“ in Work (Issue #1698): eigene Inhalte der Organisation und Ratsdaten zusammen.

Strg K und „/“ öffnen sie im neuen Rahmen (``rahmen.navigation``, ``suche_url``), im bisherigen steht sie in der
Seitenleiste. Ohne ``WORK_SUCHE=aktiv`` leitet sie auf die Recherche weiter (bisheriges Verhalten). Rechte: Die Seite
selbst verlangt kein Recht; jede Art von Treffern prüft das Recht ihrer Ansicht (``arten``), die Ratsdaten
``ris.view``. Gäste haben keine Suche (wie bisher).

Wie die Recherche fragt die Live-Suche (``c-suche.feld``) dieselbe Adresse per HTMX ab und bekommt nur den
Ergebnisbereich.
"""

from __future__ import annotations

import logging
from typing import Any, cast
from urllib.parse import urlencode

from django.conf import settings
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils.cache import patch_vary_headers
from django.views.generic import TemplateView

from apps.common.mixins import WorkViewMixin
from apps.work.ris import selectors as ris_selectors
from apps.work.ris import suche as ris_suche

from . import ablage, auftraege, dienst
from .arten import GRUPPEN, NACH_GRUPPE

logger = logging.getLogger(__name__)

#: Treffer aus den Ratsdaten auf der Seite (alle weiteren in der Recherche)
RATSDATEN: int = 5


def aktiv() -> bool:
    return str(getattr(settings, "WORK_SUCHE", "aus")) == "aktiv"


class SucheView(WorkViewMixin, TemplateView):
    """Suche über eigene Inhalte und Ratsdaten."""

    template_name = "work/suche/seite.html"
    teilvorlage = "work/suche/_ergebnis.html"

    organization: Any
    membership: Any

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if not aktiv():
            ziel = reverse("work:ris_search", kwargs={"org_slug": self.organization.slug})
            q = request.GET.get("q", "").strip()
            return HttpResponseRedirect(f"{ziel}?{urlencode({'q': q})}" if q else ziel)
        return super().get(request, *args, **kwargs)

    def render_to_response(self, context: dict[str, Any], **response_kwargs: Any) -> HttpResponse:
        if ris_suche.ganze_seite(self.request.headers):
            response = super().render_to_response(context, **response_kwargs)
        else:
            response = render(self.request, self.teilvorlage, context)
        patch_vary_headers(response, ("HX-Request", "HX-History-Restore-Request"))
        return response

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        params = self.request.GET
        query = params.get("q", "").strip()[:200]
        gruppe = params.get("gruppe", "").strip()
        gruppe = gruppe if gruppe in NACH_GRUPPE else ""
        try:
            seite = max(1, int(params.get("seite", "1")))
        except ValueError:
            seite = 1
        adresse = reverse("work:suche", kwargs={"org_slug": self.organization.slug})
        context.update(
            {
                "active_nav": "suche",
                "query": query,
                "gruppe": gruppe,
                "seite": seite,
                "suche_adresse": adresse,
            }
        )
        if not ablage.aufgebaut(self.organization):
            context["im_aufbau"] = True
            auftraege.einplanen(self.organization)
        if len(query) < 2:
            context["suche_leer"] = True
            return context
        ergebnis = dienst.suchen(self.organization, self.membership, query, gruppe=gruppe, seite=seite)
        context["ergebnis"] = ergebnis
        context["reiter"] = self._reiter(adresse, query, gruppe, ergebnis)
        if gruppe:
            gezeigt = next((g for g in ergebnis.gruppen if g.key == gruppe), None)
            context["gezeigt"] = gezeigt
            if gezeigt is not None and seite * dienst.SEITE < gezeigt.anzahl:
                context["weiter_url"] = f"{adresse}?{urlencode({'q': query, 'gruppe': gruppe, 'seite': seite + 1})}"
            if seite > 1:
                context["zurueck_url"] = f"{adresse}?{urlencode({'q': query, 'gruppe': gruppe, 'seite': seite - 1})}"
        else:
            context["ratsdaten"] = self._ratsdaten(query)
            for g in ergebnis.gruppen:
                g.mehr_url = (
                    f"{adresse}?{urlencode({'q': query, 'gruppe': g.key})}" if g.anzahl > len(g.treffer) else ""
                )
        return context

    @staticmethod
    def _reiter(adresse: str, query: str, gruppe: str, ergebnis: dienst.Ergebnis) -> list[dict[str, Any]]:
        """Reiter „Alles“ und je Gruppe mit Treffern (``c-suche.reiter``)."""
        anzahl = {g.key: g.anzahl for g in ergebnis.gruppen}
        reiter = [
            {
                "key": "",
                "label": "Alles",
                "count": ergebnis.anzahl,
                "url": f"{adresse}?{urlencode({'q': query})}",
                "active": not gruppe,
            }
        ]
        reiter += [
            {
                "key": g.key,
                "label": g.label,
                "count": anzahl[g.key],
                "url": f"{adresse}?{urlencode({'q': query, 'gruppe': g.key})}",
                "active": gruppe == g.key,
            }
            for g in GRUPPEN
            if g.key in anzahl
        ]
        return reiter if len(reiter) > 2 or gruppe else []

    def _ratsdaten(self, query: str) -> dict[str, Any] | None:
        """Die ersten Treffer der Recherche (gleiche Suche, gleiche Gewichtung), mit Weg zu allen."""
        if not self.membership.has_permission("ris.view"):
            return None
        bodies = ris_selectors.bodies_for_organization(self.organization)
        if not bodies.exists():
            return None
        from insight_core.services.search_filters import SearchQuery

        try:
            kontext = ris_suche.ergebnis(self.organization, self.membership, SearchQuery(query=query), bodies)
        except Exception:  # noqa: BLE001 – die eigenen Treffer bleiben, auch wenn die Recherche scheitert
            logger.warning("Suche: Ratsdaten nicht abrufbar", exc_info=True)
            return None
        url = reverse("work:ris_search", kwargs={"org_slug": self.organization.slug})
        return {
            "treffer": list(kontext.get("groups") or [])[:RATSDATEN],
            "satz": kontext.get("count_sentence", ""),
            "url": f"{url}?{urlencode({'q': query})}",
        }
