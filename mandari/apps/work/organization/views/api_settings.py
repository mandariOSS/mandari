# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Eigener Einstellungs-Reiter „API" für die öffentlichen Sitzungen der Fraktion in der gemeinsamen Schnittstelle
(``/api/mandari/v1/fraktionen/``, Issue #1590; vorher Fraktions-API v1, abgekündigt).

Bündelt alle API-Optionen (bisher ein Abschnitt in den
Fraktionssitzungs-Einstellungen) und erweitert sie:
Zeitfenster (Vergangenheit/Zukunft), Inhaltsumfang (Ort/Tagesordnung),
CORS-Origins, Cache-Dauer, Nutzungsstatistik und ein fertiges
Einbindungs-Snippet für die Fraktions-Webseite.

Speichern und Token erneuern sind Befehle (``apps/work/befehle/schnittstelle.py``, Issue #1590).
"""

import contextlib

from django.conf import settings as django_settings
from django.contrib import messages
from django.shortcuts import redirect
from django.utils import timezone
from django.views.generic import TemplateView

from apps.common.hilfe import docs_url
from apps.common.mixins import WorkViewMixin
from apps.work.befehle import _dienste, ausfuehren, schnittstelle
from apps.work.faction.fraktions_api import ABKUENDIGUNG_V1, ADRESSE
from apps.work.faction.models import FactionPublicApiAccess
from apps.work.rahmen import NeueVorlageMixin

from .. import selectors


class OrganizationApiSettingsView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """API-Reiter in den Organisationseinstellungen."""

    template_name = "work/organization/api_settings.html"
    neue_vorlage = "work/organization/neu/api.html"
    permission_required = "faction.manage"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["active_tab"] = "api"
        context["can_manage_faction"] = selectors.permission_checker(self.membership).has_permission("faction.manage")

        access = FactionPublicApiAccess.for_organization(self.organization)
        site_url = getattr(django_settings, "SITE_URL", "").rstrip("/")
        # Gemeinsame Schnittstelle (Issue #1590); die Fraktions-API v1 gilt bis zu ihrem Wegfall weiter
        api_base_url = f"{site_url}{ADRESSE}/{access.token}/"
        context.update(
            {
                "api_access": access,
                "api_base_url": api_base_url,
                "api_meetings_url": f"{api_base_url}sitzungen/?zeitraum=kommende",
                "api_openapi_url": f"{site_url}/api/openapi.json",
                "api_v1_url": f"{site_url}/api/public/v1/fraktionen/{access.token}/",
                "api_v1_sunset": timezone.localtime(ABKUENDIGUNG_V1.sunset).date(),
                "docs_url": docs_url("fraktions_api"),
            }
        )
        return context

    def post(self, request, *args, **kwargs):
        section = request.POST.get("section", "")
        if section == "api_save":
            self._api_save(request)
        elif section == "api_regenerate":
            self._api_regenerate(request)
        else:
            messages.error(request, "Ungültige Aktion.")
        return redirect("work:organization_api_settings", org_slug=self.organization.slug)

    def _api_save(self, request):
        """Alle API-Optionen speichern; ungültige Zahlen lassen den bisherigen Wert stehen."""
        inhalt: dict[str, object] = {
            "is_enabled": request.POST.get("api_enabled") == "on",
            "show_location": request.POST.get("api_show_location") == "on",
            "show_agenda": request.POST.get("api_show_agenda") == "on",
            "allowed_origins": request.POST.get("api_allowed_origins", ""),
        }
        for feld in ("past_days", "future_days", "cache_seconds"):
            with contextlib.suppress(TypeError, ValueError):
                inhalt[feld] = int(request.POST.get(f"api_{feld}", ""))
        ergebnis = ausfuehren(request, schnittstelle.API_AENDERN, inhalt)
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
            return
        aktiv = _dienste.angabe(ergebnis, "is_enabled", False)
        messages.success(request, "API-Einstellungen gespeichert." if aktiv else "Öffentliche API deaktiviert.")

    def _api_regenerate(self, request):
        """API-Token erneuern — bisherige URLs werden sofort ungültig."""
        ergebnis = ausfuehren(request, schnittstelle.API_TOKEN, {})
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
            return
        messages.success(
            request,
            "API-Token erneuert. Bisherige API-URLs sind ab sofort ungültig — "
            "bitte die Einbindung auf der Webseite aktualisieren.",
        )
