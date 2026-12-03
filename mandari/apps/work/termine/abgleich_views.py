# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zugänge für Kalenderprogramme verwalten (CalDAV, Issue #1489, Schritt 3).

Die Seite zeigt Serveradresse und Benutzername, legt je Gerät einen Zugang an (Befehl ``work.calendar_device.create``)
und zeigt dessen Passwort genau einmal danach; ein Zugang lässt sich jederzeit entfernen (``.delete``). Geschrieben wird
nur über die Befehle.
"""

from __future__ import annotations

from typing import Any, Final

from django.conf import settings
from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.views.generic import TemplateView

from apps.common.mixins import WorkViewMixin
from apps.work.befehle import ausfuehren
from apps.work.befehle import termine as befehle

from . import caldav_zugang
from .models import KalenderGeraet

#: Sitzungsschlüssel: Passwort eines eben angelegten Zugangs, einmal angezeigt
NEUES_PASSWORT: Final = "work_caldav_neues_passwort"


class KalenderAbgleichView(WorkViewMixin, TemplateView):
    """Kalenderprogramme verbinden: Serveradresse, Benutzername, Zugänge je Gerät."""

    template_name = "work/termine/abgleich.html"
    permission_required = "meetings.view"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        oben: Any = super()
        context: dict[str, Any] = oben.get_context_data(**kwargs)
        ansicht: Any = self
        membership = ansicht.membership
        neu = self.request.session.pop(NEUES_PASSWORT, None)
        context.update(
            {
                "active_nav": "meetings",
                "server": f"{str(getattr(settings, 'SITE_URL', '')).rstrip('/')}/caldav/",
                "benutzername": membership.user.email,
                "geraete": [
                    {"geraet": geraet, "name": caldav_zugang.name(geraet)}
                    for geraet in caldav_zugang.eigene(membership)
                ],
                "neues_passwort": neu.get("passwort", "") if isinstance(neu, dict) else "",
                "neuer_name": neu.get("name", "") if isinstance(neu, dict) else "",
            }
        )
        return context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        if request.POST.get("aktion") == "entfernen":
            ergebnis = ausfuehren(request, befehle.GERAET_ENTFERNEN, {"device": request.POST.get("geraet", "")})
            if ergebnis.ok:
                messages.success(request, "Zugang entfernt. Das Kalenderprogramm meldet sich damit nicht mehr an.")
            else:
                messages.error(request, ergebnis.meldung)
        else:
            name = str(request.POST.get("name", "")).strip()[:100]
            ergebnis = ausfuehren(request, befehle.GERAET_ANLEGEN, {"name": name})
            if ergebnis.ok and ergebnis.quittung is not None:
                geraet = KalenderGeraet.objects.get(pk=ergebnis.quittung.reference, membership=ansicht.membership)
                request.session[NEUES_PASSWORT] = {"passwort": caldav_zugang.passwort(geraet), "name": name}
            else:
                messages.error(request, ergebnis.meldung)
        return redirect("work:kalender_abgleich", org_slug=ansicht.organization.slug)
