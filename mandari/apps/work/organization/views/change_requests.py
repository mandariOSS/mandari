# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Profil: Änderungsanträge (Rollen, Gremien, Berechtigungen) einreichen und prüfen.

Jede Handlung ist ein Befehl (``apps/work/befehle/aenderungsantraege.py``, Issue #1590).
"""

from typing import Any

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect
from django.views.generic import TemplateView

from apps.common.mixins import WorkViewMixin
from apps.work.befehle import aenderungsantraege as antraege
from apps.work.befehle import ausfuehren
from apps.work.rahmen import NeueVorlageMixin

from .. import selectors


class ProfileChangeRequestsView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Change requests within profile tabs."""

    template_name = "work/profile/change_requests.html"
    neue_vorlage = "work/profile/neu/antraege.html"
    permission_required = "dashboard.view"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = None
        context["active_tab"] = "requests"

        can_review = selectors.can_review_change_requests(self.membership)
        context["can_review"] = can_review
        context["my_requests"] = selectors.my_change_requests(self.organization, self.membership)
        context["pending_requests"] = (
            selectors.pending_change_requests(self.organization, exclude=self.membership) if can_review else []
        )
        context.update(selectors.change_request_form_context(self.organization, self.membership))
        return context

    def post(self, request, *args, **kwargs):
        """Einreichen, zurückziehen, genehmigen oder ablehnen."""
        aktion = {
            "submit_request": self._submit_request,
            "withdraw_request": self._withdraw_request,
            "approve_request": self._approve_request,
            "reject_request": self._reject_request,
        }.get(request.POST.get("action"))
        if aktion is not None:
            name, inhalt, erfolg = aktion(request)
            ergebnis = ausfuehren(request, name, inhalt)
            if ergebnis.problem is not None and ergebnis.problem.status == 404:
                # Unbekannte, fremde oder schon entschiedene Anträge: wie bisher die Seite „nicht gefunden“
                raise Http404(ergebnis.meldung)
            if ergebnis.ok:
                messages.success(request, erfolg)
            else:
                messages.error(request, ergebnis.meldung)
        return redirect("work:profile_requests", org_slug=self.organization.slug)

    @staticmethod
    def _submit_request(request) -> tuple[str, dict[str, Any], str]:
        inhalt: dict[str, Any] = {"reason": request.POST.get("reason", "").strip()}
        if request.POST.get("request_type"):
            inhalt["request_type"] = request.POST["request_type"]
        for feld, name in (
            ("roles", "requested_roles"),
            ("committees", "requested_committees"),
            ("permissions", "requested_permissions"),
        ):
            if request.POST.getlist(name):
                inhalt[feld] = request.POST.getlist(name)
        return antraege.EINREICHEN, inhalt, "Antrag eingereicht."

    @staticmethod
    def _withdraw_request(request) -> tuple[str, dict[str, Any], str]:
        return antraege.ZURUECKZIEHEN, {"change_request": request.POST.get("request_id", "")}, "Antrag zurückgezogen."

    @staticmethod
    def _approve_request(request) -> tuple[str, dict[str, Any], str]:
        inhalt = {"change_request": request.POST.get("request_id", "")}
        return antraege.GENEHMIGEN, inhalt, "Antrag genehmigt und Änderung angewendet."

    @staticmethod
    def _reject_request(request) -> tuple[str, dict[str, Any], str]:
        inhalt = {
            "change_request": request.POST.get("request_id", ""),
            "comment": request.POST.get("decision_comment", "").strip(),
        }
        return antraege.ABLEHNEN, inhalt, "Antrag abgelehnt."
