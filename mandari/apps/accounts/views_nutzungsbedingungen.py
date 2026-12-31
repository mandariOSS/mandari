# SPDX-License-Identifier: AGPL-3.0-or-later
"""Seite zur Zustimmung zu den Nutzungsbedingungen (Issue #1953); Regeln in ``nutzungsbedingungen.py``."""

from __future__ import annotations

from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache

from apps.common.next_url import safe_next_url

from . import nutzungsbedingungen


@method_decorator(never_cache, name="dispatch")
class NutzungsbedingungenView(LoginRequiredMixin, View):
    """Offene Zustimmung abfragen und danach zurück zum Ziel; später zeigt die Seite Fassung und Zeitpunkt."""

    template_name = "accounts/nutzungsbedingungen.html"
    http_method_names = ["get", "post"]

    def get(self, request: HttpRequest) -> HttpResponse:
        if nutzungsbedingungen.fassung() is None:
            raise Http404
        user = request.user
        offen = nutzungsbedingungen.offen(user)
        return render(
            request,
            self.template_name,
            {
                "offen": offen,
                # Schon einmal zugestimmt: Die Seite sagt, dass sich etwas geändert hat
                "geaendert": offen and getattr(user, "terms_version", None) is not None,
                "next": safe_next_url(request, request.GET.get("next")) or "",
            },
        )

    def post(self, request: HttpRequest) -> HttpResponse:
        nutzungsbedingungen.zustimmen(request.user, request)
        return redirect(safe_next_url(request, request.POST.get("next")) or "/")
