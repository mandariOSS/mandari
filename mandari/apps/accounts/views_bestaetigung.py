# SPDX-License-Identifier: AGPL-3.0-or-later
"""Seite „Bist du es?“ vor heiklen Schritten (Issue #1885); Regeln und Ablauf in ``bestaetigung.py``."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import HttpRequest, HttpResponse, HttpResponseBase, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.cache import add_never_cache_headers
from django.utils.decorators import method_decorator
from django.utils.http import urlencode
from django.views import View
from django.views.decorators.cache import never_cache

from apps.common.next_url import safe_next_url

from . import bestaetigung
from .anmeldeschritt import HINWEIS_BESTAETIGUNG, beenden
from .views import REAUTH_PARAM, LoginView

VORLAGE = "accounts/bestaetigen.html"
#: Felder, die nicht erneut mitgehen: Das CSRF-Token setzt die Seite neu
NICHT_MITNEHMEN = frozenset({"csrfmiddlewaretoken", bestaetigung.PASSWORT_FELD, bestaetigung.CODE_FELD})


def _herkunft(request: HttpRequest) -> str:
    """Die Seite, von der die Anfrage kam (für „Abbrechen“ und „Erneut anmelden“); sonst leer."""
    ziel = safe_next_url(request, request.headers.get("HX-Current-URL") or request.META.get("HTTP_REFERER"))
    teile = urlsplit(ziel)
    if teile.path == reverse("accounts:bestaetigen"):
        # Nach einer falschen Eingabe auf der eigenständigen Seite: ihr Ziel, nicht sie selbst
        return safe_next_url(request, parse_qs(teile.query).get("next", [""])[0])
    return f"{teile.path}?{teile.query}" if teile.query else teile.path


def _anmelden(next_url: str) -> str:
    angaben = {REAUTH_PARAM: "1", **({"next": next_url} if next_url else {})}
    return f"{reverse('accounts:login')}?{urlencode(angaben)}"


def seite(
    request: HttpRequest,
    *,
    ziel: str,
    felder: Sequence[tuple[str, str]] = (),
    zurueck: str = "",
    fehler: str = "",
    status: int = 200,
) -> HttpResponse:
    """Bestätigungsseite; sie sendet ``felder`` zusammen mit Passwort oder Code an ``ziel``."""
    zurueck = zurueck or LoginView().get_success_url(request)  # type: ignore[no-untyped-call]
    context = {
        "ziel": ziel,
        "felder": felder,
        "zurueck": zurueck,
        "anmelden_url": _anmelden(zurueck),
        "fehler": fehler,
        "wege": bestaetigung.wege(request.user),
        "passwort_feld": bestaetigung.PASSWORT_FELD,
        "code_feld": bestaetigung.CODE_FELD,
        "minuten": bestaetigung.MINUTEN,
    }
    response = render(request, VORLAGE, context, status=status)
    # Die Seite trägt die abgeschickten Angaben: nie in einem Zwischenspeicher
    add_never_cache_headers(response)
    return response


def _felder(request: HttpRequest) -> list[tuple[str, str]]:
    return [
        (name, str(wert)) for name in request.POST if name not in NICHT_MITNEHMEN for wert in request.POST.getlist(name)
    ]


def statt_ansicht(request: HttpRequest, *, fehler: str = "", anmelden: bool = False) -> HttpResponseBase:
    """
    Antwort auf eine Anfrage, der die Bestätigung fehlt: die Seite mit den abgeschickten Angaben. Anfragen aus Skripten
    (HTMX, ``fetch``) und mit Dateien führen stattdessen zur eigenständigen Seite und danach zurück; ``anmelden`` führt
    immer zur Anmeldeseite.
    """
    herkunft = _herkunft(request)
    # Eine Seite, die sich schon beim Aufruf schützt, ist selbst das Ziel
    ziel = request.get_full_path() if request.method == "GET" else herkunft
    allein = _anmelden(ziel) if anmelden else f"{reverse('accounts:bestaetigen')}?{urlencode({'next': ziel})}"
    if getattr(request, "htmx", False):
        response = HttpResponse(status=204)
        response["HX-Redirect"] = allein
        return response
    if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.headers.get("Accept", "").startswith(
        "application/json"
    ):
        return JsonResponse(
            {"error": "bestaetigung_noetig", "message": bestaetigung.MELDUNG, "redirect": allein}, status=403
        )
    if anmelden or request.method != "POST" or request.FILES:
        return redirect(allein)
    return seite(
        request, ziel=request.get_full_path(), felder=_felder(request), zurueck=herkunft, fehler=fehler, status=403
    )


def eingabe_pruefen(request: HttpRequest) -> tuple[str, HttpResponse | None]:
    """Passwort oder Code aus der Anfrage prüfen: Meldung (leer = bestätigt) und, nach zu vielen Versuchen, das Ende."""
    fehler = bestaetigung.pruefen(
        request,
        request.POST.get(bestaetigung.PASSWORT_FELD, ""),
        request.POST.get(bestaetigung.CODE_FELD, "").strip(),
    )
    if fehler and bestaetigung.erschoepft(request):
        beenden(request, HINWEIS_BESTAETIGUNG)
        return fehler, redirect("accounts:login")
    return fehler, None


@method_decorator(never_cache, name="dispatch")
class BestaetigenView(LoginRequiredMixin, View):
    """Eigenständige Bestätigungsseite: bestätigt die Person und führt zurück auf ``next``."""

    def _next(self, request: HttpRequest) -> str:
        fallback: str = LoginView().get_success_url(request)  # type: ignore[no-untyped-call]
        return safe_next_url(request, request.GET.get("next"), fallback)

    def _seite(self, request: HttpRequest, **angaben: Any) -> HttpResponse:
        return seite(request, ziel=request.get_full_path(), zurueck=self._next(request), **angaben)

    def get(self, request: HttpRequest) -> HttpResponse:
        if bestaetigung.frisch(request):
            return redirect(self._next(request))
        return self._seite(request)

    def post(self, request: HttpRequest) -> HttpResponse:
        # Die Eingabe hat die Middleware schon geprüft und aus der Anfrage genommen
        if bestaetigung.frisch(request):
            return redirect(self._next(request))
        return self._seite(request)
