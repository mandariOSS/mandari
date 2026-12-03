# SPDX-License-Identifier: AGPL-3.0-or-later
"""Prozessrolle ``web-public``: eigener Dienst nur für das Bürgerportal (Issue #1593, ``apps/common/prozessrolle.py``)."""

from __future__ import annotations

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory

from apps.common import module, prozessrolle
from mandari import routing


def test_rolle_aus_der_umgebung() -> None:
    assert prozessrolle.aus_umgebung({}) == "web-app"
    assert prozessrolle.aus_umgebung({"PROZESSROLLE": ""}) == "web-app"
    assert prozessrolle.aus_umgebung({"PROZESSROLLE": " Web-Public "}) == "web-public"
    with pytest.raises(ImproperlyConfigured, match="web-app oder web-public"):
        prozessrolle.aus_umgebung({"PROZESSROLLE": "worker"})
    # Ohne Bürgerportal startet die Rolle nicht
    alle = frozenset(module.MODULE)
    assert prozessrolle.aus_umgebung({"PROZESSROLLE": "web-public"}, alle) == "web-public"
    assert prozessrolle.aus_umgebung({}, frozenset({module.WORK})) == "web-app"
    with pytest.raises(ImproperlyConfigured, match="MODUL_PORTAL"):
        prozessrolle.aus_umgebung({"PROZESSROLLE": "web-public"}, alle - {module.PORTAL})


@pytest.mark.parametrize(
    ("pfad", "erlaubt"),
    [
        ("/", True),
        ("/insight/", True),
        # Ingress mit pathType Prefix: /insight ohne Schrägstrich, Django leitet weiter
        ("/insight", True),
        ("/public", True),
        ("/insight/vorgaenge/123/", True),
        ("/insight/k/musterstadt/", True),
        ("/public/protokolle/", True),
        ("/sitemap-insight-index.xml", True),
        ("/health/live/", True),
        ("/metrics/", True),
        ("/static/css/app.css", True),
        ("/media/logos/a.webp", True),
        # Alles außerhalb des Bürgerportals
        ("/work/", False),
        ("/session/", False),
        ("/admin/", False),
        ("/accounts/login/", False),
        ("/api/stats/", False),
        ("/oparl/", False),
        ("/insights/", False),
        ("/healthz", False),
    ],
)
def test_grenze_der_adressen(pfad: str, erlaubt: bool) -> None:
    assert prozessrolle.erlaubt(pfad) is erlaubt


def test_grenze_folgt_den_adressen_des_buergerportals() -> None:
    """Neue Adressen des Portals (``MODULE["portal"].pfade``) gelten in der Rolle ohne eigene Liste."""
    assert set(module.MODULE[module.PORTAL].pfade) <= set(prozessrolle.erlaubte_pfade())


def _antwort(request: HttpRequest) -> HttpResponse:
    return HttpResponse("Portal")


def test_middleware_weist_fremde_adressen_ab() -> None:
    fabrik = RequestFactory()
    grenze = prozessrolle.NurBuergerportalMiddleware(_antwort)
    assert grenze(fabrik.get("/insight/")).content == b"Portal"
    abgewiesen = grenze(fabrik.get("/work/"))
    assert abgewiesen.status_code == 404
    assert "Bürgerportal" in abgewiesen.content.decode()


def test_middleware_nur_in_der_rolle_web_public_direkt_nach_der_messung() -> None:
    liste = [
        "apps.common.db_connections.ReleaseDatabaseConnectionsMiddleware",
        "apps.common.metrics.RequestMetricsMiddleware",
        "django.contrib.sessions.middleware.SessionMiddleware",
    ]
    assert prozessrolle.middleware(liste, "web-app") == liste
    assert prozessrolle.middleware(liste, "web-public") == [*liste[:2], prozessrolle.MIDDLEWARE, liste[2]]
    # Ohne Messung ganz vorn
    assert prozessrolle.middleware(liste[2:], "web-public") == [prozessrolle.MIDDLEWARE, liste[2]]


def test_standardrolle_ohne_grenze(settings) -> None:  # type: ignore[no-untyped-def]
    assert settings.PROZESSROLLE == "web-app"
    assert prozessrolle.MIDDLEWARE not in settings.MIDDLEWARE
    assert prozessrolle.prozessrolle_pruefen() == []


def test_systempruefung_web_public(settings) -> None:  # type: ignore[no-untyped-def]
    settings.PROZESSROLLE = "web-public"
    befunde = {befund.id for befund in prozessrolle.prozessrolle_pruefen()}
    assert befunde == {"prozessrolle.E002"}

    settings.MIDDLEWARE = prozessrolle.middleware(list(settings.MIDDLEWARE), "web-public")
    assert prozessrolle.prozessrolle_pruefen() == []

    settings.MANDARI_MODULE = frozenset({module.WORK, module.SESSION})
    assert {befund.id for befund in prozessrolle.prozessrolle_pruefen()} == {"prozessrolle.E001"}


def test_keine_websockets_in_der_rolle_web_public(settings) -> None:  # type: ignore[no-untyped-def]
    assert routing.websocket_urlpatterns()
    settings.PROZESSROLLE = "web-public"
    assert routing.websocket_urlpatterns() == []


@pytest.mark.django_db
def test_anfragen_in_der_rolle_web_public(client, settings) -> None:  # type: ignore[no-untyped-def]
    """Ende zu Ende über den Stapel: Work und Admin antworten 404, Betriebsadressen weiter."""
    settings.PROZESSROLLE = "web-public"
    settings.MIDDLEWARE = prozessrolle.middleware(list(settings.MIDDLEWARE), "web-public")
    assert client.get("/work/").status_code == 404
    assert client.get("/admin/").status_code == 404
    assert client.get("/accounts/login/").status_code == 404
    assert client.get("/health/live/").status_code == 200
    # Seiten des Portals kommen durch: die Kommunenauswahl und die Weiterleitung ohne Schrägstrich
    assert client.get("/insight/").status_code == 200
    antwort = client.get("/insight")
    assert antwort.status_code == 301
    assert antwort["Location"].endswith("/insight/")
