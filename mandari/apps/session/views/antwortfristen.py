# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einstellungen › Vorlagen › Anträge und Anfragen (Issue #1769): bis wann die Verwaltung antwortet und was Einreichende
bis dahin von der Bearbeitung sehen.

Dazu, ob das Bürgerportal Zahlen zu Anträgen zeigt. Geschrieben wird nur über die Befehle
``session.response_period.save``, ``session.response_period.delete``, ``session.processing_feedback.save`` und
``session.processing_statistics.publish``.
"""

from __future__ import annotations

from typing import Any, cast

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import redirect
from django.views.generic import TemplateView

from ..befehle import ausfuehren
from ..befehle.geschaeftsgang import (
    FRIST_LOESCHEN,
    FRIST_SPEICHERN,
    RUECKMELDUNG_SPEICHERN,
    ZAHLEN_VEROEFFENTLICHEN,
)
from ..models import ANTRAGSARTEN, SessionResponsePeriod, SessionTenant
from ..permissions import SessionViewMixin


class ResponsePeriodSettingsView(SessionViewMixin, TemplateView):
    """Rückmeldung, Antwortfristen und Zahlen im Bürgerportal; dieselbe Kombination noch einmal ersetzt die Frist."""

    template_name = "session/neu/einstellungen/antwortfristen.html"
    #: Die Zahlen im Bürgerportal schaltet, wer die Veröffentlichung verwaltet; der Rest gehört zu den Einstellungen
    permission_required = ["manage_settings", "einstellung.veroeffentlichung_verwalten"]
    permission_require_all = False

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        context.update(
            {
                "fristen": SessionResponsePeriod.objects.filter(tenant=self.session_tenant),
                "arten": ANTRAGSARTEN,
                "gremientypen": SessionResponsePeriod._meta.get_field("organization_type").flatchoices,
                "einheiten": SessionResponsePeriod.UNIT_CHOICES,
                "umfaenge": SessionTenant.PROCESSING_CHOICES,
            }
        )
        return context

    def post(self, request: Any, tenant_slug: str) -> HttpResponse:
        daten = request.POST
        if daten.get("period"):
            ergebnis = ausfuehren(request, FRIST_LOESCHEN, {"period": daten["period"]})
            bestaetigung = "Antwortfrist gelöscht. Fristen laufender Anträge bleiben."
        elif "scope" in daten:
            ergebnis = ausfuehren(request, RUECKMELDUNG_SPEICHERN, {"scope": daten["scope"]})
            bestaetigung = "Rückmeldung an die Einreichenden gespeichert. Sie gilt sofort, auch für laufende Anträge."
        elif "publish" in daten:
            zeigen = daten["publish"] == "1"
            ergebnis = ausfuehren(request, ZAHLEN_VEROEFFENTLICHEN, {"publish": zeigen})
            bestaetigung = (
                "Die Zahlen stehen jetzt im Bürgerportal."
                if zeigen
                else "Die Zahlen stehen nicht mehr im Bürgerportal."
            )
        else:
            menge = daten.get("amount", "")
            ergebnis = ausfuehren(
                request,
                FRIST_SPEICHERN,
                {
                    "application_type": daten.get("application_type", ""),
                    "organization_type": daten.get("organization_type", ""),
                    "amount": int(menge) if menge.isascii() and menge.isdigit() else menge,
                    "unit": daten.get("unit", ""),
                    "source": daten.get("source", "").strip(),
                },
            )
            bestaetigung = "Antwortfrist gespeichert. Sie gilt für neue Einreichungen."
        if ergebnis.ok:
            messages.success(request, bestaetigung)
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("session:settings_response_periods", tenant_slug=tenant_slug)
