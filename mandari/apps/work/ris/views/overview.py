# SPDX-License-Identifier: AGPL-3.0-or-later
"""Startadresse der Recherche in Work: führt auf die Suche."""

from typing import Any

from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.views.generic import View

from apps.common.mixins import WorkViewMixin


class RISOverviewView(WorkViewMixin, View):
    """Die Suche ist die Startseite der Recherche, die Übersicht ihr Leerzustand (#1823, ``apps.work.ris.suche.start``)."""

    permission_required = "ris.view"

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self  # WorkViewMixin ohne Typangaben
        return redirect("work:ris_search", org_slug=ansicht.organization.slug)
