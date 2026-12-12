# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anfrage beantworten (Issue #1488): Seite mit dem Formular und dem Antwortentwurf aus den öffentlichen Ratsdaten.

GET zeigt das Formular, POST erstellt den Entwurf; per HTMX kommt nur der Entwurf in den Bereich unter dem Formular,
ohne JavaScript die ganze Seite mit ausgefülltem Formular. Logik und Grenzen: ``apps.work.ris.anfragen``. Die Übernahme
als Dokument ist der Befehl ``work.document.create_from_inquiry`` (``apps/work/befehle/ris.py``, Issue #1590).
"""

from typing import Any

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.views.generic import TemplateView, View

from apps.common.mixins import WorkViewMixin
from apps.work.befehle import ausfuehren
from apps.work.befehle.ris import (
    AUS_ANFRAGE,
    EINGANG_EINSTELLEN,
    EINGANG_VERWERFEN,
    eingang_kennung,
    inhalt_aus_anfrage,
    inhalt_eingang_einstellen,
)
from apps.work.rahmen import neues_design

from .. import anfrage_dokument, anfragen, auswertung, eingang, fragen, wissensbasis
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
        # Eingang per Weiterleitung (Schritt 5): Adresse der Organisation und die eigenen weitergeleiteten Anfragen
        context["eingang_konfiguriert"] = eingang.konfiguriert()
        context["eingang"] = eingang.eingang_der(ansicht.organization) if context["eingang_konfiguriert"] else None
        context["eingang_adresse"] = eingang.adresse(context["eingang"]) if context["eingang"] else ""
        context["eingang_verwalten"] = ansicht.membership.has_permission("organization.edit")
        context["eingegangen"] = eingang.offene(ansicht.membership)
        context["eingang_id"] = ""
        return context

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        if not neues_design(ansicht.organization):
            return redirect("work:ris_search", org_slug=ansicht.organization.slug)
        context = self._kontext(**kwargs)
        # Weitergeleitete Anfrage übernehmen: Text ohne Kopfzeilen der Weiterleitung und ohne erkannte Kontaktdaten
        uebernommen = eingang.zum_uebernehmen(ansicht.membership, eingang_kennung(request.GET))
        if uebernommen is not None:
            context["eingang_id"], context["anfrage_text"] = uebernommen
            context["eingang_zu_lang"] = len(context["anfrage_text"]) > anfragen.MAX_ANFRAGE
        return self.response_class(
            request=request, template=[anfragen.SEITE], context=context, using=self.template_engine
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
        # Aus einer weitergeleiteten Anfrage entworfen: Sie hat ihren Zweck erfüllt und wird gelöscht (Schritt 5)
        eingang_id = eingang_kennung(request.POST)
        if eingang_id and not context["entwurf"].hinweis:
            erledigt = ausfuehren(request, EINGANG_VERWERFEN, {"inquiry": eingang_id})
            if erledigt.ok:
                context["eingegangen"] = eingang.offene(ansicht.membership)
                # Per HTMX tauscht die Antwort nur den Entwurf aus: Liste und Formular außer der Reihe nachziehen
                context["eingang_erledigt"] = bool(getattr(request, "htmx", False))
            else:
                context["eingang_id"] = eingang_id
        elif eingang_id:
            context["eingang_id"] = eingang_id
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
        gewaehlt = auswertung.monat_aus(request.GET)
        context["uebersicht"] = auswertung.uebersicht(ansicht.organization, gewaehlt=gewaehlt)
        return self.response_class(
            request=request, template=[self.template_name], context=context, using=self.template_engine
        )


class RISAnfrageEingangView(WorkViewMixin, View):
    """Eingang per Weiterleitung einschalten, ausschalten oder die Adresse erneuern (Befehl work.inquiryinbox.update)."""

    permission_required = "organization.edit"

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        inhalt = inhalt_eingang_einstellen(request.POST)
        ergebnis = ausfuehren(request, EINGANG_EINSTELLEN, inhalt)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
        elif inhalt["renew"]:
            messages.success(request, "Neue Adresse vergeben. Die bisherige nimmt nichts mehr an.")
        else:
            messages.success(request, "Eingang eingeschaltet." if inhalt["active"] else "Eingang ausgeschaltet.")
        return redirect("work:ris_anfrage", org_slug=ansicht.organization.slug)


class RISAnfrageEingangVerwerfenView(WorkViewMixin, View):
    """Eine eigene weitergeleitete Anfrage verwerfen (Befehl work.inquiry.dismiss)."""

    permission_required = "ris.view"

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        ergebnis = ausfuehren(request, EINGANG_VERWERFEN, {"inquiry": eingang_kennung(request.POST)})
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
        else:
            messages.success(request, "Weitergeleitete Anfrage gelöscht.")
        return redirect("work:ris_anfrage", org_slug=ansicht.organization.slug)
