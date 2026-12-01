# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Eigene Termine anlegen, ansehen, ändern und löschen (Issue #1489, Schritt 1).

Eine Seite mit einem Formular statt eines Dialogs: Sie funktioniert ohne JavaScript, am Handy und mit der Tastatur.
Wer den Termin nur sehen darf, bekommt dieselbe Seite als Angaben ohne Formular. Sichtbarkeit und Rechte:
``apps.work.termine.termine``. Geschrieben wird nur über die Befehle ``work.appointment.*``
(``apps.work.befehle.termine``); die Views lesen das Formular und zeigen das Ergebnis.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.views.generic import TemplateView, View

from apps.common.mixins import WorkViewMixin
from apps.work.befehle import ausfuehren, formulare
from apps.work.befehle import termine as befehle
from apps.work.rahmen import neues_design

from . import termine

SEITE = "work/termine/termin.html"
#: Felder des Formulars, die leer „ohne“ heißen (Uhrzeiten, letzter Tag, Verweise)
OHNE: frozenset[str] = frozenset({"day", "start_time", "end_time", "last_day", "faction_meeting", "meeting_type"})


def _kalender(ansicht: Any) -> HttpResponse:
    return redirect("work:meetings_calendar", org_slug=ansicht.organization.slug)


def termin_inhalt(post: Any) -> dict[str, Any]:
    """Formular eines Termins als Inhalt von ``work.appointment.create`` bzw. ``.update`` (alle Felder)."""
    inhalt: dict[str, Any] = {}
    for vertrag, formular in befehle.TERMIN_ZUM_FORMULAR.items():
        if vertrag == "invitees":
            inhalt[vertrag] = post.getlist(formular)
        elif vertrag == "all_day":
            inhalt[vertrag] = str(post.get(formular, "")).lower() not in ("", "0", "false", "off")
        elif vertrag == "visibility":
            if post.get(formular):
                inhalt[vertrag] = str(post[formular])
        else:
            wert = str(post.get(formular, "")).strip()
            inhalt[vertrag] = (wert or None) if vertrag in OHNE else wert
    return inhalt


class TerminNeuView(WorkViewMixin, TemplateView):
    """Neuen Termin anlegen; ``?tag=2026-11-24`` (Klick im Kalender) füllt den Tag vor."""

    template_name = SEITE
    permission_required = ["meetings.view", termine.ANLEGEN]

    def _formular(self, daten: Any = None) -> termine.TerminForm:
        ansicht: Any = self
        tag = None
        try:
            tag = date.fromisoformat(str(self.request.GET["tag"])[:10]) if "tag" in self.request.GET else None
        except ValueError:
            tag = None
        return termine.TerminForm(daten, membership=ansicht.membership, initial=termine.anfangswerte(None, tag))

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        ansicht: Any = super()
        context: dict[str, Any] = ansicht.get_context_data(**kwargs)
        context["active_nav"] = "meetings"
        context["form"] = kwargs.get("form") or self._formular()
        context["darf_aendern"] = True
        context["einladung"] = termine.einladungsliste(context["form"], [])
        return context

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        if not neues_design(ansicht.organization):
            return _kalender(ansicht)
        return self.render_to_response(self.get_context_data(**kwargs))

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        ergebnis = ausfuehren(request, befehle.TERMIN_ANLEGEN, termin_inhalt(request.POST))
        if not ergebnis.ok:
            form = self._formular(request.POST)
            formulare.ins_formular(form, ergebnis, befehle.TERMIN_ZUM_FORMULAR)
            return self.render_to_response(self.get_context_data(form=form, **kwargs), status=422)
        messages.success(request, "Termin angelegt.")
        return _kalender(ansicht)


class TerminView(WorkViewMixin, TemplateView):
    """Termin ansehen und, wer darf, ändern."""

    template_name = SEITE
    permission_required = "meetings.view"

    def _termin(self) -> Any:
        ansicht: Any = self
        termin = termine.finden(ansicht.membership, self.kwargs["termin_id"])
        if termin is None:
            raise Http404("Termin nicht gefunden.")
        return termin

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        ansicht: Any = super()
        context: dict[str, Any] = ansicht.get_context_data(**kwargs)
        eigene: Any = self
        termin = kwargs.get("termin") or self._termin()
        context["active_nav"] = "meetings"
        context["termin"] = termin
        context["darf_aendern"] = termine.darf_aendern(eigene.membership, termin)
        context["form"] = kwargs.get("form") or termine.TerminForm(
            membership=eigene.membership, termin=termin, initial=termine.anfangswerte(termin)
        )
        context["sitzung"] = termine.sitzung_fuer(termin, eigene.membership)
        context["beschreibung"] = context["form"].initial.get("description", "")
        context["zeit"] = termine.zeitangabe(termin)
        context["teilnahmen"] = termine.teilnahmen(termin)
        context["meine_teilnahme"] = termine.meine_teilnahme(termin, eigene.membership)
        if context["darf_aendern"]:
            context["einladung"] = termine.einladungsliste(context["form"], context["teilnahmen"])
        return context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        termin = self._termin()
        if not termine.darf_aendern(ansicht.membership, termin):
            raise PermissionDenied("Keine Berechtigung, diesen Termin zu ändern.")
        inhalt = {"appointment": str(termin.pk), **termin_inhalt(request.POST)}
        ergebnis = ausfuehren(request, befehle.TERMIN_AENDERN, inhalt)
        if not ergebnis.ok:
            form = termine.TerminForm(
                request.POST, membership=ansicht.membership, termin=termin, initial=termine.anfangswerte(termin)
            )
            formulare.ins_formular(form, ergebnis, befehle.TERMIN_ZUM_FORMULAR)
            return self.render_to_response(self.get_context_data(form=form, termin=termin, **kwargs), status=422)
        messages.success(request, "Termin gespeichert.")
        return _kalender(ansicht)


class TerminLoeschenView(WorkViewMixin, View):
    """Termin löschen (nach Rückfrage auf der Seite)."""

    permission_required = "meetings.view"

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        termin = termine.finden(ansicht.membership, kwargs["termin_id"])
        if termin is None:
            raise Http404("Termin nicht gefunden.")
        if not termine.darf_aendern(ansicht.membership, termin):
            raise PermissionDenied("Keine Berechtigung, diesen Termin zu löschen.")
        ergebnis = ausfuehren(request, befehle.TERMIN_LOESCHEN, {"appointment": str(termin.pk)})
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
            return redirect("work:termin", org_slug=ansicht.organization.slug, termin_id=termin.pk)
        messages.success(request, "Termin gelöscht.")
        return _kalender(ansicht)


class TerminAntwortView(WorkViewMixin, View):
    """Zusage, „vielleicht“ oder Absage der eingeladenen Person (nur die eigene Einladung)."""

    permission_required = "meetings.view"

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        termin = termine.finden(ansicht.membership, kwargs["termin_id"])
        if termin is None:
            raise Http404("Termin nicht gefunden.")
        inhalt = {"appointment": str(termin.pk), "response": str(request.POST.get("antwort", ""))}
        if ausfuehren(request, befehle.TERMIN_ANTWORTEN, inhalt).ok:
            messages.success(request, "Ihre Antwort ist gespeichert.")
        else:
            messages.error(request, "Die Antwort ließ sich nicht speichern.")
        return redirect("work:termin", org_slug=ansicht.organization.slug, termin_id=termin.pk)
