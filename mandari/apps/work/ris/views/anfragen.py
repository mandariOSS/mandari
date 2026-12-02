# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anfrage beantworten (Issue #1488): Seite mit dem Formular und dem Antwortentwurf aus den öffentlichen Ratsdaten.

GET zeigt das Formular, POST erstellt den Entwurf; per HTMX kommt nur der Entwurf in den Bereich unter dem Formular,
ohne JavaScript die ganze Seite mit ausgefülltem Formular. Logik und Grenzen: ``apps.work.ris.anfragen``. Die Übernahme
als Dokument ist der Befehl ``work.document.create_from_inquiry`` (``apps/work/befehle/ris.py``, Issue #1590).
"""

from datetime import date
from typing import Any

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.views.generic import TemplateView, View

from apps.common.mixins import WorkViewMixin
from apps.work.befehle import ausfuehren
from apps.work.befehle.ris import AUS_ANFRAGE, inhalt_aus_anfrage
from apps.work.rahmen import neues_design

from .. import anfrage_dokument, anfragen, auswertung, fragen, wissensbasis
from ._mixins import RISBodiesMixin


class RISAnfrageView(RISBodiesMixin, WorkViewMixin, TemplateView):
    """Antwortentwurf zu einer Bürger- oder Presseanfrage; die Seite gibt es nur im neuen Rahmen."""

    template_name = anfragen.SEITE
    permission_required = "ris.view"

    def _kontext(self, **kwargs: Any) -> dict[str, Any]:
        ansicht: Any = self  # Mixins ohne Typangaben (WorkViewMixin, RISBodiesMixin)
        context: dict[str, Any] = ansicht.get_context_data(**kwargs)
        context["active_nav"] = "ris"
        context["bodies_der_anfrage"] = ansicht.setup_body_context(context)
        context["verfuegbar"] = fragen.verfuegbar(ansicht.organization)
        context["eigene_quellen"] = context["verfuegbar"] and wissensbasis.verfuegbar(
            ansicht.organization, ansicht.membership
        )
        context["arten"] = [(schluessel, art.label) for schluessel, art in anfragen.ARTEN.items()]
        context["art"] = anfragen.STANDARD_ART
        context["max_anfrage"] = anfragen.MAX_ANFRAGE
        context["max_anrede"] = anfragen.MAX_ANREDE
        context["standard_anrede"] = anfragen.STANDARD_ANREDE
        context["anfrage_text"] = ""
        context["anrede"] = ""
        context["gewaehlte_kommune"] = ""
        return context

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        if not neues_design(ansicht.organization):
            return redirect("work:ris_search", org_slug=ansicht.organization.slug)
        return self.response_class(
            request=request, template=[anfragen.SEITE], context=self._kontext(**kwargs), using=self.template_engine
        )

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        if not neues_design(ansicht.organization):
            return redirect("work:ris_search", org_slug=ansicht.organization.slug)
        context = self._kontext(**kwargs)
        anfrage, art, anrede, kommune_id = anfragen.eingabe(request.POST)
        bodies = context["bodies_der_anfrage"]
        body = fragen.kommune(bodies, kommune_id) if bodies is not None else None
        context["entwurf"] = anfragen.entwerfen(
            ansicht.organization, ansicht.membership, anfrage, body, art=art, anrede=anrede
        )
        context["anfrage_text"] = context["entwurf"].anfrage
        context["art"] = art
        context["anrede"] = anrede
        context["gewaehlte_kommune"] = str(body.pk) if body is not None else ""
        # „Als Dokument übernehmen“ (Schritt 2): Der Entwurf geht signiert im Formular mit, gespeichert wird er nicht
        if anfrage_dokument.darf(ansicht.membership):
            context["siegel"] = anfrage_dokument.siegel(context["entwurf"], ansicht.organization, ansicht.membership)
        return self.response_class(
            request=request,
            template=[anfragen.entwurf_vorlage(request.headers)],
            context=context,
            using=self.template_engine,
        )


class RISAnfrageDokumentView(WorkViewMixin, View):
    """Aus dem angezeigten Antwortentwurf ein Dokument anlegen (``apps.work.ris.anfrage_dokument``)."""

    # Auch motions.view: Die Übernahme führt in den Editor, und der verlangt dieses Recht
    permission_required = list(anfrage_dokument.RECHTE)

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        organization = ansicht.organization
        ergebnis = ausfuehren(request, AUS_ANFRAGE, inhalt_aus_anfrage(request.POST))
        if ergebnis.quittung is None:
            if ergebnis.problem is not None and ergebnis.problem.kind == "schon-angelegt":
                # Dasselbe Formular läuft gerade ein zweites Mal: Das Dokument steht gleich in der Liste
                messages.info(request, ergebnis.meldung)
                return redirect("work:documents", org_slug=organization.slug)
            messages.error(request, ergebnis.meldung)
            return redirect("work:ris_anfrage", org_slug=organization.slug)
        if ergebnis.quittung.data["created"]:
            messages.success(request, anfrage_dokument.ANGELEGT)
        else:
            messages.info(request, anfrage_dokument.SCHON_ANGELEGT)
        return redirect("work:document_editor", org_slug=organization.slug, motion_id=ergebnis.quittung.reference)


class RISAnfrageAuswertungView(WorkViewMixin, TemplateView):
    """Auswertung der Antwortentwürfe je Monat (Issue #1488, Schritt 6); nur im neuen Rahmen."""

    template_name = "work/ris/anfrage_auswertung.html"
    permission_required = "ris.view"

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        if not neues_design(ansicht.organization):
            return redirect("work:ris_search", org_slug=ansicht.organization.slug)
        context: dict[str, Any] = ansicht.get_context_data(**kwargs)
        context["active_nav"] = "ris"
        gewaehlt = _monat(request.GET.get("monat", ""))
        context["uebersicht"] = auswertung.uebersicht(ansicht.organization, gewaehlt=gewaehlt)
        return self.response_class(
            request=request, template=[self.template_name], context=context, using=self.template_engine
        )


def _monat(wert: str) -> date | None:
    """Monat aus ``?monat=JJJJ-MM``; alles andere gilt als „alle Monate“."""
    try:
        jahr, monat = (int(teil) for teil in str(wert).split("-", 1))
        return date(jahr, monat, 1)
    except (TypeError, ValueError):
        return None
