# SPDX-License-Identifier: AGPL-3.0-or-later
"""Organisationseinstellungen: KI-Credits (Issue #1641): Verbrauch im Monat, Guthaben, Aufladungen, Nachkaufen."""

from __future__ import annotations

from typing import Any

from django.views.generic import TemplateView

from apps.common.mixins import WorkViewMixin
from apps.work.motions import ki_credits
from apps.work.rahmen import NeueVorlageMixin


class OrganizationKiCreditsView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Reiter „KI-Credits“: Stand für alle Mitglieder, Nachkaufen über das Kundenportal."""

    template_name = "work/organization/ki_credits.html"
    neue_vorlage = "work/organization/neu/ki_credits.html"
    permission_required = "organization.view"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        parent: Any = super()
        context: dict[str, Any] = parent.get_context_data(**kwargs)
        context["active_nav"] = "organization"
        context["active_tab"] = "ki"
        context |= ki_credits.seite(self.organization)
        return context
