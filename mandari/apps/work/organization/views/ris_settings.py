# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Organisationseinstellungen: Verbindung zur Verwaltung (Einreichungs-Token, Issue #40).

Verbinden und Trennen sind Befehle (``apps/work/befehle/schnittstelle.py``, Issue #1590). Arbeitet die Verwaltung in
einer anderen mandari-Installation, kommt deren Adresse dazu (Issue #542); die Seite zeigt dann auch Störungen der
Verbindung.
"""

from types import SimpleNamespace
from typing import Any

from django.contrib import messages
from django.shortcuts import redirect
from django.views.generic import TemplateView

from apps.common.mixins import WorkViewMixin
from apps.work.befehle import _dienste, ausfuehren, schnittstelle
from apps.work.motions import administration_feedback, ris_submission, verwaltung_entfernt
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
        context["submitted_applications"] = self._eingereicht()
        context["remote_error_text"] = (
            verwaltung_entfernt.MELDUNGEN.get(connection.remote_error, "")
            if connection is not None and connection.is_remote
            else ""
        )
        context["remote_disabled"] = verwaltung_entfernt.abgeschaltet()
        return context

    def _eingereicht(self) -> list[Any]:
        """Eingereichte Anträge aus dieser und einer anderen Installation, neueste zuerst."""
        eintraege: list[Any] = list(selectors.submitted_applications(self.organization))
        for remote in selectors.remote_submissions(self.organization):
            antrag = administration_feedback.remote_application(remote.motion)
            if antrag is None:
                continue
            eintraege.append(
                SimpleNamespace(
                    title=remote.motion.title,
                    work_motion=remote.motion,
                    reference=antrag.reference,
                    tenant=antrag.tenant,
                    submitted_at=remote.submitted_at,
                    get_status_display=antrag.status_label,
                )
            )
        eintraege.sort(
            key=lambda eintrag: eintrag.submitted_at.timestamp() if eintrag.submitted_at else 0, reverse=True
        )
        return eintraege[:20]

    def post(self, request, *args, **kwargs):
        if request.POST.get("action") == "disconnect":
            ergebnis = ausfuehren(request, schnittstelle.TRENNEN, {})
            if not ergebnis.ok:
                messages.error(request, ergebnis.meldung)
            elif _dienste.angabe(ergebnis, "disconnected", False):
                messages.success(request, "Die Verbindung zur Verwaltung wurde getrennt.")
        else:
            inhalt = {"token": request.POST.get("token", "")}
            adresse = request.POST.get("address", "").strip()
            if adresse:
                inhalt["address"] = adresse
            ergebnis = ausfuehren(request, schnittstelle.VERBINDEN, inhalt)
            connection = ris_submission.get_connection(self.organization) if ergebnis.ok else None
            if connection is None:
                messages.error(request, ergebnis.meldung)
            else:
                messages.success(
                    request, f"Verbunden mit {connection.tenant_name}. Anträge können jetzt eingereicht werden."
                )
        return redirect("work:organization_ris_settings", org_slug=self.organization.slug)
