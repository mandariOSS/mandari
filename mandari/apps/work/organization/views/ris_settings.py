# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Organisationseinstellungen: Verbindung zur Verwaltung (Einreichungs-Token, Issue #40).

Verbinden und Trennen sind Befehle (``apps/work/befehle/schnittstelle.py``, Issue #1590).
"""

from django.contrib import messages
from django.shortcuts import redirect
from django.views.generic import TemplateView

from apps.common.mixins import WorkViewMixin
from apps.work.befehle import _dienste, ausfuehren, schnittstelle
from apps.work.motions import ris_submission
from apps.work.rahmen import NeueVorlageMixin

from .. import selectors


class OrganizationRisSettingsView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Reiter „Verwaltung“: Token hinterlegen, Status sehen, Verbindung trennen."""

    template_name = "work/organization/ris_settings.html"
    neue_vorlage = "work/organization/neu/einreichung.html"
    permission_required = "faction.manage"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        connection = ris_submission.get_connection(self.organization)
        usable, reason = ris_submission.connection_state(connection)
        context["active_nav"] = "organization"
        context["active_tab"] = "ris"
        context["can_manage_faction"] = True
        context["connection"] = connection
        context["connection_usable"] = usable
        context["connection_reason"] = reason
        context["submitted_applications"] = selectors.submitted_applications(self.organization)
        return context

    def post(self, request, *args, **kwargs):
        if request.POST.get("action") == "disconnect":
            ergebnis = ausfuehren(request, schnittstelle.TRENNEN, {})
            if not ergebnis.ok:
                messages.error(request, ergebnis.meldung)
            elif _dienste.angabe(ergebnis, "disconnected", False):
                messages.success(request, "Die Verbindung zur Verwaltung wurde getrennt.")
        else:
            ergebnis = ausfuehren(request, schnittstelle.VERBINDEN, {"token": request.POST.get("token", "")})
            connection = ris_submission.get_connection(self.organization) if ergebnis.ok else None
            if connection is None:
                messages.error(request, ergebnis.meldung)
            else:
                messages.success(
                    request, f"Verbunden mit {connection.tenant.name}. Anträge können jetzt eingereicht werden."
                )
        return redirect("work:organization_ris_settings", org_slug=self.organization.slug)
