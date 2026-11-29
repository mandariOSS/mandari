# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungscockpit (Issue #140): Live-Ansicht der laufenden Sitzung.

- ``MeetingCockpitView``: Seite – mit dem Recht ``conduct_meetings`` zum Steuern, sonst Mitlese-Ansicht
- ``MeetingCockpitStateView``: Stand als HTMX-Fragment; unverändert (``?v=`` gleich ``state_version``) ohne
  Inhalt (204), damit Polling und Hinweise über den WebSocket nichts rendern, solange nichts passiert
- ``MeetingCockpitActionView``: alle Aktionen (POST ``aktion``); antwortet mit dem neuen Stand und einer
  Meldung (Toast), eine abgewiesene Aktion nur mit der Meldung (Eingaben bleiben stehen), ohne JavaScript
  mit Weiterleitung

Jede Aktion ist ein Befehl aus ``apps.session.befehle.cockpit`` (Issue #1589), derselbe wie über die gemeinsame
Schnittstelle; die View liest nur das Formular. Regeln, Audit und Benachrichtigung: ``services.cockpit_service``.
"""

from __future__ import annotations

import json
from typing import Any, cast

from django.contrib import messages
from django.http import HttpRequest, HttpResponse, HttpResponseBase
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.views import View
from django.views.generic import TemplateView

from apps.common.params import uuid_param

from .. import audit
from ..befehle import ausfuehren
from ..befehle import cockpit as befehle
from ..models import SessionMeeting, SessionTenant
from ..permissions import SessionViewMixin
from ..rahmen import neues_design
from ..services import cockpit_service

STATE_TEMPLATE = "session/cockpit/_stand.html"
_MESSAGE_LEVELS = {"success": messages.SUCCESS, "info": messages.INFO, "warning": messages.WARNING}
#: Anwesenheitswechsel: Code des Formulars -> Code im Vertrag
_WECHSEL = {code: name for name, code in befehle.WECHSEL.items()}
#: Felder des Formulars je Befehl, die er unverändert übernimmt
_TEXTE = {
    befehle.ABSTIMMUNG_OEFFNEN: ("voting_method",),
    befehle.ABSTIMMUNG_SCHLIESSEN: ("vote_result",),
    befehle.STOERUNG_BEGINN: ("cause", "responsibility", "note"),
}
_STIMMEN = ("votes_yes", "votes_no", "votes_abstain")


def _kennung(raw: Any) -> str:
    """Kennung aus dem Formular; eine ungültige bleibt stehen und scheitert am Vertrag."""
    kennung = uuid_param(raw)
    return str(kennung) if kennung is not None else str(raw or "")


def _inhalt(name: str, meeting: SessionMeeting, daten: Any) -> dict[str, Any]:
    """Formular des Cockpits in der Form des Vertrags."""
    inhalt: dict[str, Any] = {"meeting": str(meeting.pk)}
    for feld, vertrag in (("item", "agendaitem"), ("attendance", "attendance"), ("disruption", "disruption")):
        if feld in daten:
            inhalt[vertrag] = _kennung(daten.get(feld))
    for feld in _TEXTE.get(name, ()):
        wert = str(daten.get(feld) or "").strip()
        if wert or feld == "note":
            inhalt[feld] = wert
    if name == befehle.ANWESENHEIT:
        inhalt["change"] = _WECHSEL.get(str(daten.get("wechsel", "")), str(daten.get("wechsel", "")))
    if name == befehle.ABSTIMMUNG_OEFFNEN:
        inhalt["is_election"] = bool(daten.get("is_election"))
    if name == befehle.ABSTIMMUNG_SCHLIESSEN:
        for feld in _STIMMEN:
            wert = str(daten.get(feld, "") or "0").strip()
            inhalt[feld] = int(wert) if wert.isdigit() else wert
    return inhalt


class _CockpitMixin(SessionViewMixin):
    """Sitzung des Mandanten; nichtöffentliche nur mit dem NÖ-Recht (sonst 404)."""

    kwargs: dict[str, Any]
    request: HttpRequest

    @property
    def tenant(self) -> SessionTenant:
        return cast(SessionTenant, self.session_tenant)

    def get_meeting(self) -> SessionMeeting:
        queryset = SessionMeeting.objects.filter(tenant=self.tenant).visible_to(self.session_permissions)
        return get_object_or_404(
            queryset.select_related("organization", "tenant__state_profile"), pk=self.kwargs["meeting_id"]
        )

    def state_context(self, meeting: SessionMeeting, *, version: str | None = None) -> dict[str, Any]:
        return {
            "meeting": meeting,
            "state": cockpit_service.build_state(meeting, self.session_permissions, version=version),
            "tenant_slug": self.tenant.slug,
        }

    def render_state(
        self, meeting: SessionMeeting, *, toast: dict[str, str] | None = None, version: str | None = None
    ) -> HttpResponse:
        response = TemplateResponse(self.request, STATE_TEMPLATE, self.state_context(meeting, version=version))
        if toast:
            response["HX-Trigger"] = json.dumps({"showToast": toast})
        return response


class MeetingCockpitView(_CockpitMixin, TemplateView):
    """Cockpit bzw. Mitlese-Ansicht einer Sitzung."""

    template_name = "session/cockpit/page.html"
    permission_required = "view_meetings"

    def get_template_names(self) -> list[str]:
        # Neuer Rahmen je Mandant (Issue #944): Kopfband statt Seitenkopf, der Stand bleibt der bisherige
        return ["session/neu/cockpit.html"] if neues_design(self.tenant) else [self.template_name]

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        meeting = self.get_meeting()
        context.update(self.state_context(meeting))
        if not meeting.is_public:
            # Lesezugriff auf eine nichtöffentliche Sitzung (Issue #221): nur Objekt, nie Inhalt
            audit.log_read(
                self.request,
                meeting,
                tenant=self.tenant,
                user=self.session_user,
                changes={"umfang": "Sitzungscockpit"},
            )
        return context


class MeetingCockpitStateView(_CockpitMixin, View):
    """Stand als Fragment für Polling und WebSocket-Hinweise."""

    permission_required = "view_meetings"
    http_method_names = ["get"]

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        meeting = self.get_meeting()
        # Merkmal einmal bestimmen: für den Vergleich mit ?v= und als Merkmal des neuen Stands
        version = cockpit_service.state_version(meeting)
        if request.GET.get("v") == version:
            return HttpResponse(status=204)
        return self.render_state(meeting, version=version)


class MeetingCockpitActionView(_CockpitMixin, View):
    """Aktionen der Sitzungsleitung und Protokollführung."""

    permission_required = ["view_meetings", cockpit_service.CONTROL_PERMISSION]
    http_method_names = ["post"]

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        meeting = self.get_meeting()
        name = befehle.AKTIONEN.get(str(request.POST.get("aktion", "")))
        ergebnis = ausfuehren(request, name, _inhalt(name, meeting, request.POST)) if name else None
        if ergebnis is not None and ergebnis.quittung is not None:
            text, level = ergebnis.quittung.data["meldung"], ergebnis.quittung.data["stufe"]
        else:
            text, level = (ergebnis.meldung if ergebnis is not None else "Unbekannte Aktion."), "error"
            if self.is_htmx:
                # Abgewiesen: Stand nicht austauschen, damit Eingaben (Stimmen, Vermerk) stehen bleiben;
                # die Ansicht holt den aktuellen Stand selbst nach (meetingCockpit, „cockpit:nachladen“)
                response = HttpResponse(status=200)
                response["HX-Reswap"] = "none"
                response["HX-Trigger"] = json.dumps(
                    {"showToast": {"message": text, "type": level}, "cockpit:nachladen": True}
                )
                return response
        if self.is_htmx:
            meeting.refresh_from_db()
            return self.render_state(meeting, toast={"message": text, "type": level})
        messages.add_message(request, _MESSAGE_LEVELS.get(level, messages.ERROR), text)
        return redirect("session:meeting_cockpit", tenant_slug=self.tenant.slug, meeting_id=meeting.pk)
