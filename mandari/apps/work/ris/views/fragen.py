# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fragen an die Ratsdaten (Issue #853) als KI-Recherche (Issue #1823): Antwort aus den öffentlichen Ratsdaten mit
Quellen und Links in Work, Rückfragen im selben Verlauf, Fragen zu einer Vorlage und die Schritte während des Wartens.

Gestartet wird auf der Recherche-Suche über den Knopf „Mit KI recherchieren“ (Suchbegriff und Filter gehen mit) oder
auf einer Vorgangsseite („Fragen zu dieser Vorlage“). Die Antwort kommt per HTMX über die Treffer bzw. in den Bereich
der Vorgangsseite, eine Rückfrage hängt ihren Wechsel an den Verlauf an. Ohne JavaScript erscheint die Antwort als
eigene Seite. Logik und Grenzen: ``apps.work.ris.fragen``.
"""

from typing import Any

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from apps.common.mixins import WorkViewMixin
from apps.work.rahmen import neues_design
from insight_core.services.search_filters import SearchQuery

from .. import fragen, suche, wissensbasis
from ._mixins import RISBodiesMixin


def _vorlage(headers: Any, rueckfrage: bool) -> str:
    """
    Rückfrage (aus dem Rückfrageformular, auch mit abgelaufenem Verlauf): nur der neue Wechsel; neue Recherche: der
    ganze Bereich; ohne HTMX: eigene Seite.
    """
    if suche.ganze_seite(headers):
        return "work/ris/frage.html"
    return "work/ris/partials/ki_rueckfrage_antwort.html" if rueckfrage else "work/ris/partials/ki_recherche.html"


class RISFrageView(RISBodiesMixin, WorkViewMixin, TemplateView):
    """POST: eine Frage beantworten. GET führt zur Suche zurück (etwa nach Neuladen der Antwortseite)."""

    template_name = "work/ris/frage.html"
    permission_required = "ris.view"

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self  # Mixins ohne Typangaben (WorkViewMixin, RISBodiesMixin)
        return redirect("work:ris_search", org_slug=ansicht.organization.slug)

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        if not neues_design(ansicht.organization):
            # Das Fragefeld gibt es nur im neuen Rahmen; im bisherigen führt die Adresse zur Suche zurück
            return redirect("work:ris_search", org_slug=ansicht.organization.slug)
        context = ansicht.get_context_data(**kwargs)
        context["active_nav"] = "ris"
        eingabe = fragen.eingabe(request.POST)
        bodies = ansicht.setup_body_context(context)
        body = fragen.kommune(bodies, eingabe.kommune) if bodies is not None else None
        # Filter der Suche als Rahmen; Gremium und Art nur, wenn es sie in den Kommunen gibt
        rahmen_text = fragen.rahmen_der_suche(SearchQuery.from_get(request.POST), bodies, timezone.localdate())
        verlauf = fragen.verlauf_lesen(eingabe.verlauf, ansicht.membership.pk)
        fortschritt = fragen.Fortschritt(ansicht.membership.pk, eingabe.lauf)
        try:
            context["antwort"] = fragen.abgelaufen(eingabe, verlauf) or fragen.beantworten(
                ansicht.organization,
                ansicht.membership,
                eingabe.frage,
                body,
                verlauf=verlauf,
                vorgang_id=eingabe.vorgang,
                rahmen_text=rahmen_text,
                fortschritt=fortschritt,
                recherche=eingabe.recherche,
            )
        finally:
            fortschritt.beenden()
        context["ki_kommune"] = eingabe.kommune
        context["eigene_quellen"] = wissensbasis.verfuegbar(ansicht.organization, ansicht.membership)
        return self.response_class(
            request=request,
            template=[_vorlage(request.headers, eingabe.rueckfrage or bool(verlauf.nachrichten))],
            context=context,
            using=self.template_engine,
        )


class RISFrageSchritteView(WorkViewMixin, View):
    """GET: Schritte einer laufenden KI-Recherche der Person (JSON, nur aus dem Cache, Issue #1823)."""

    permission_required = "ris.view"

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> JsonResponse:
        ansicht: Any = self
        antwort = JsonResponse({"schritte": fragen.schritte_lesen(ansicht.membership.pk, fragen.lauf_aus(request.GET))})
        antwort["Cache-Control"] = "no-store"
        return antwort
