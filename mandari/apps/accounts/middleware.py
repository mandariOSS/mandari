# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zugangsschutz: Netzbeschränkung für den Django-Admin, Zustimmung zu den Nutzungsbedingungen, Durchsetzung des zweiten
Faktors für bereits angemeldete Sitzungen, Leerlauf-Grenze für Verwaltungsrollen und erneute Bestätigung vor heiklen
Schritten.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.http import HttpRequest, HttpResponse, HttpResponseBase, HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse

if TYPE_CHECKING:
    from apps.common.mixins import HtmxHttpRequest

from . import leerlauf, nutzungsbedingungen
from .anmeldeschritt import HINWEIS_LEERLAUF, beenden
from .bestaetigung import CODE_FELD, PASSWORT_FELD, AnmeldungFehltError, BestaetigungFehltError
from .services import TwoFactorService
from .two_factor_policy import (
    POLICY_CACHE_SESSION_KEY,
    admin_networks,
    client_ip,
    ip_in_networks,
    security_key_required,
    two_factor_required,
)
from .webauthn_service import has_credentials

logger = logging.getLogger(__name__)

ADMIN_PREFIXES = ("/admin/",)

# Pfade, die ohne erfüllte Pflicht erreichbar bleiben (Einrichtung, Abmelden, Assets)
TWO_FACTOR_EXEMPT_PREFIXES = (
    "/accounts/",
    "/static/",
    "/media/",
    "/health",
    "/favicon.ico",
    "/manifest",
    "/sw.js",
    # Allgemeine Offline-Seite der PWA: ohne Inhalte eines Kontos, der Service Worker legt sie in den Cache
    "/offline/",
)
# Zustimmung zu den Nutzungsbedingungen: Die Anmeldung einer Anwendung fragt selbst (``oidc.views.AuthorizeView``), auch
# ohne Seite (``prompt=none``)
TERMS_EXEMPT_PREFIXES = (*TWO_FACTOR_EXEMPT_PREFIXES, "/oauth/")
# Ohne Konto oder ohne Seite: Die Leerlauf-Grenze liest hier keine Sitzung
LEERLAUF_EXEMPT_PREFIXES = tuple(prefix for prefix in TWO_FACTOR_EXEMPT_PREFIXES if prefix != "/accounts/")
POLICY_CACHE_SECONDS = 300

# Offene Pflicht → Ziel der Umleitung
REQUIREMENT_TARGETS = {
    "terms": "accounts:terms",
    "totp": "accounts:two_factor_enroll",
    "security_key": "accounts:security_keys",
}

ADMIN_DENIED_HTML = (
    "<!doctype html><html lang='de'><head><meta charset='utf-8'><title>Kein Zugriff</title></head>"
    "<body style='font-family:system-ui,sans-serif;max-width:40rem;margin:4rem auto;padding:0 1rem'>"
    "<h1>Kein Zugriff</h1><p>Der Administrationsbereich ist nur aus freigegebenen Netzen erreichbar "
    "(z. B. über das VPN).</p></body></html>"
)

GetResponse = Callable[[HttpRequest], HttpResponseBase]


def open_requirement(user: object, sitzung: object = None) -> str:
    """Offene Pflicht des Kontos: ``"totp"``, ``"security_key"`` oder ``""``, ohne Zwischenspeicher.

    Auch der OpenID-Connect-Anbieter fragt das vor jeder Freigabe ab (``apps.accounts.oidc.views``): Eine
    Sitzung mit offener Pflicht gilt dort nicht als angemeldet. ``sitzung`` ist die Sitzung der Anfrage: Eine
    Anmeldung über den Anmeldedienst eines Mandanten kann dessen Gründe erfüllen (``two_factor_reasons``, #95).
    """
    if two_factor_required(user, sitzung) and not TwoFactorService().is_2fa_enabled(user):
        return "totp"
    if security_key_required(user) and not has_credentials(user):
        return "security_key"
    return ""


def offene_pflicht(user: object, sitzung: object = None) -> str:
    """Wie :func:`open_requirement`, davor die Zustimmung zu den Nutzungsbedingungen (``"terms"``, Issue #1953).

    Für Stellen, an denen jemand vor dem Bildschirm sitzt. Laufende Zugänge ohne Seite (Refresh-Token, WebSocket)
    prüfen nur :func:`open_requirement`: Eine neue Fassung soll keine App abmelden.
    """
    return "terms" if nutzungsbedingungen.offen(user) else open_requirement(user, sitzung)


class AdminNetworkMiddleware:
    """Django-Admin nur aus ``ADMIN_ALLOWED_NETWORKS`` (leer = keine Beschränkung)."""

    def __init__(self, get_response: GetResponse) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        if request.path.startswith(ADMIN_PREFIXES):
            networks = admin_networks()
            if networks:
                ip = client_ip(request)
                if not ip_in_networks(ip, networks):
                    logger.warning(
                        "Admin-Zugriff aus nicht freigegebenem Netz abgewiesen",
                        extra={"client_ip": ip, "path": request.path},
                    )
                    return HttpResponseForbidden(ADMIN_DENIED_HTML)
        return self.get_response(request)


class NutzungsbedingungenMiddleware:
    """
    Offene Zustimmung zu den Nutzungsbedingungen abfragen (``nutzungsbedingungen.py``, Issue #1953).

    Umgeleitet werden nur ganze Seitenaufrufe. Ein Formular, das jemand gerade ausgefüllt hat, ein automatisches Sichern
    oder ein nachgeladener Teil der Seite läuft durch: Eine neue Fassung kostet niemanden seine Eingaben.
    """

    def __init__(self, get_response: GetResponse) -> None:
        self.get_response = get_response

    def __call__(self, request: HtmxHttpRequest) -> HttpResponseBase:
        if (
            nutzungsbedingungen.fassung() is not None
            and request.method == "GET"
            and not request.htmx
            and "text/html" in request.headers.get("Accept", "")
            and not request.path.startswith(TERMS_EXEMPT_PREFIXES)
            and request.path not in self._rechtstexte()
            and nutzungsbedingungen.offen(request.user)
        ):
            ziel = reverse(REQUIREMENT_TARGETS["terms"])
            return redirect(f"{ziel}?{urlencode({'next': request.get_full_path()})}")
        return self.get_response(request)

    @staticmethod
    def _rechtstexte() -> set[str]:
        """Pfade der Rechtstexte: Liegen sie auf derselben Adresse, bleiben sie vor der Zustimmung lesbar."""
        return {urlsplit(url).path for url in (settings.NUTZUNGSBEDINGUNGEN_URL, settings.DATENSCHUTZ_URL)}


class TwoFactorEnforcementMiddleware:
    """Angemeldete Konten mit offener Pflicht (Authenticator-App bzw. Sicherheitsschlüssel) umleiten."""

    def __init__(self, get_response: GetResponse) -> None:
        self.get_response = get_response

    def __call__(self, request: HtmxHttpRequest) -> HttpResponseBase:
        # request.htmx setzt die django-htmx-Middleware, die in MIDDLEWARE davor steht
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and not request.path.startswith(TWO_FACTOR_EXEMPT_PREFIXES):
            requirement = self._open_requirement(request, user)
            if requirement:
                return self._redirect_response(request, reverse(REQUIREMENT_TARGETS[requirement]))
        return self.get_response(request)

    @staticmethod
    def _open_requirement(request: HttpRequest, user: object) -> str:
        """``"totp"``, ``"security_key"`` oder ``""``; je Session fünf Minuten zwischengespeichert."""
        user_id = str(getattr(user, "pk", ""))
        now = int(time.time())
        cached = request.session.get(POLICY_CACHE_SESSION_KEY)
        if (
            isinstance(cached, dict)
            and cached.get("user") == user_id
            and now - int(cached.get("at", 0)) < POLICY_CACHE_SECONDS
        ):
            return str(cached.get("need", ""))
        need = open_requirement(user, request.session)
        request.session[POLICY_CACHE_SESSION_KEY] = {"user": user_id, "at": now, "need": need}
        return need

    @staticmethod
    def _redirect_response(request: HtmxHttpRequest, target: str) -> HttpResponseBase:
        if request.htmx:
            response = HttpResponse(status=204)
            response["HX-Redirect"] = target
            return response
        accept = request.headers.get("Accept", "")
        if request.headers.get("X-Requested-With") == "XMLHttpRequest" or accept.startswith("application/json"):
            return JsonResponse({"error": "two_factor_setup_required", "redirect": target}, status=403)
        return redirect(f"{target}?{urlencode({'next': request.get_full_path()})}")


class LeerlaufMiddleware:
    """
    Verwaltungsrollen nach längerer Zeit ohne Eingabe abmelden (``leerlauf.py``, Issue #1885). Die Anfrage läuft danach
    ohne Anmeldung weiter: Geschützte Ansichten führen wie immer zur Anmeldeseite, die den Grund nennt.
    """

    def __init__(self, get_response: GetResponse) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        if not request.path.startswith(LEERLAUF_EXEMPT_PREFIXES) and request.user.is_authenticated:
            grenze = leerlauf.grenze(request)
            if grenze and leerlauf.rest(request.session, grenze) == 0:
                beenden(request, HINWEIS_LEERLAUF)
            else:
                # Für das Layout: Die Seite warnt vor dem Ablauf (frontend/js/aktiv.ts)
                request.leerlauf_minuten = grenze  # type: ignore[attr-defined]
                if leerlauf.AKTIV_KEY not in request.session or leerlauf.arbeitet(request):
                    leerlauf.merken(request)
        return self.get_response(request)


class BestaetigungMiddleware:
    """
    Erneute Bestätigung vor heiklen Schritten (``bestaetigung.py``, Issue #1885).

    Bricht eine Ansicht mit ``BestaetigungFehltError`` ab, kommt die Bestätigungsseite. Ihre Eingabe geht an dieselbe
    Adresse wie die ursprüngliche Anfrage: Die Middleware prüft sie, nimmt sie aus der Anfrage und lässt die Ansicht
    laufen, als wäre nichts gewesen. Gelesen werden die Felder erst in ``process_view``, also nach der CSRF-Prüfung.
    """

    def __init__(self, get_response: GetResponse) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        return self.get_response(request)

    def process_view(self, request: HttpRequest, view: object, args: object, kwargs: object) -> HttpResponseBase | None:
        # Die Seite sendet ein einfaches Formular; andere Anfragen (JSON, Dateien) bleiben ungelesen
        if request.method != "POST" or request.content_type != "application/x-www-form-urlencoded":
            return None
        if not request.user.is_authenticated or not ({PASSWORT_FELD, CODE_FELD} & set(request.POST)):
            return None
        from .views_bestaetigung import eingabe_pruefen, statt_ansicht

        fehler, ende = eingabe_pruefen(request)
        if ende is not None:
            return ende
        rest = request.POST.copy()
        rest.pop(PASSWORT_FELD, None)
        rest.pop(CODE_FELD, None)
        rest._mutable = False
        request.POST = rest  # type: ignore[assignment]
        return statt_ansicht(request, fehler=fehler) if fehler else None

    def process_exception(self, request: HttpRequest, exception: Exception) -> HttpResponseBase | None:
        if not isinstance(exception, BestaetigungFehltError):
            return None
        from .views_bestaetigung import statt_ansicht

        return statt_ansicht(request, anmelden=isinstance(exception, AnmeldungFehltError))
