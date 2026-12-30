# SPDX-License-Identifier: AGPL-3.0-or-later
"""Meldung der offenen Seite an die Leerlauf-Grenze (Issue #1885); Regeln in ``leerlauf.py``."""

from __future__ import annotations

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache

from . import leerlauf


@method_decorator(never_cache, name="dispatch")
class AktivView(View):
    """
    ``GET``: Sekunden bis zum Abmelden, ohne die Zeit zu verlängern; ``POST``: Auf der Seite arbeitet jemand. Ohne
    Anmeldung 401. ``konto`` sagt der Seite nach einer neuen Anmeldung, ob es noch dieselbe Person ist.
    """

    http_method_names = ["get", "post"]

    def _antwort(self, request: HttpRequest) -> HttpResponse:
        grenze = leerlauf.grenze(request)
        rest = leerlauf.rest(request.session, grenze) if grenze else None
        return JsonResponse({"konto": str(request.user.pk), "rest": rest})

    def get(self, request: HttpRequest) -> HttpResponse:
        return self._antwort(request) if request.user.is_authenticated else self._abgemeldet()

    def post(self, request: HttpRequest) -> HttpResponse:
        if not request.user.is_authenticated:
            return self._abgemeldet()
        leerlauf.merken(request)
        return self._antwort(request)

    @staticmethod
    def _abgemeldet() -> HttpResponse:
        return JsonResponse({"error": "abgemeldet"}, status=401)
