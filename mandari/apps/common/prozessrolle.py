# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Prozessrollen der Webanwendung (Issue #1593, ``docs/adr/20260929-portal-modul.md``).

Ein Image, mehrere Rollen (``docs/adr/20260929-schichtenmodell.md``): Neben den Workern laufen Webprozesse in einer
von zwei Rollen, eingestellt mit ``PROZESSROLLE``:

- ``web-app`` (Standard): beantwortet alle Adressen, wie bisher.
- ``web-public``: eigener Dienst nur für das Bürgerportal, mit eigenem Datenbank-Pool, eigener Zahl an Prozessen und
  eigener Speichergrenze. Der Webserver schickt die Adressen des Bürgerportals dorthin (``Caddyfile``,
  ``PORTAL_UPSTREAMS``), die übrigen weiter an ``web-app``. So halten viele Besucher oder Crawler im Portal die
  Arbeitsbereiche von Work und Session nicht auf, und umgekehrt.

Die Rolle ``web-public`` beantwortet nur die Adressen des Bürgerportals (``MODULE["portal"].pfade``) und die
Betriebsadressen (Gesundheit, Metriken, statische Dateien, Medien); alles andere ergibt 404, auch wenn der Dienst
direkt erreichbar wäre. Session, Work, Admin, Anmeldung und Schnittstellen laufen dort nicht.

Die Rolle ist Sache des Betriebs, nicht der Daten: Beide Rollen nutzen dieselbe Datenbank, denselben Cache und
dieselben Sitzungen. Wo der Webserver die Adressen hinschickt, steht in ``DEPLOYMENT.md``, „Eigene Prozessrolle für
das Bürgerportal“.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Final

from django.conf import settings
from django.core import checks
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, HttpResponse, HttpResponseNotFound

from . import module

#: Alle Adressen (Standard)
WEB_APP: Final = "web-app"
#: Nur das Bürgerportal
WEB_PUBLIC: Final = "web-public"
ROLLEN: Final = (WEB_APP, WEB_PUBLIC)

#: Betriebsadressen, die jede Rolle beantwortet (ohne führenden Schrägstrich): Gesundheit für Container und
#: Webserver, Metriken (nur intern freigegeben), statische Dateien und Medien der Seiten
BETRIEB: Final = ("health/", "metrics/", "static/", "media/")


def aus_umgebung(umgebung: Mapping[str, str], module_an: frozenset[str] | None = None) -> str:
    """
    Rolle nach ``PROZESSROLLE`` in ``umgebung`` (für ``settings.PROZESSROLLE``); ohne Angabe ``web-app``. Mit
    ``module_an`` (``settings.MANDARI_MODULE``) startet ``web-public`` nicht ohne Bürgerportal: Der Dienst hätte
    keine Adressen, und Daphne führt die Systemprüfung beim Start nicht aus.
    """
    rolle = (umgebung.get("PROZESSROLLE") or WEB_APP).strip().lower()
    if rolle not in ROLLEN:
        raise ImproperlyConfigured(f"PROZESSROLLE muss {' oder '.join(ROLLEN)} sein, nicht {rolle!r}.")
    if rolle == WEB_PUBLIC and module_an is not None and module.PORTAL not in module_an:
        raise ImproperlyConfigured("PROZESSROLLE=web-public braucht das Bürgerportal (MODUL_PORTAL=an).")
    return rolle


def aktuelle() -> str:
    """Rolle dieses Prozesses (``settings.PROZESSROLLE``, ohne Angabe ``web-app``)."""
    return str(getattr(settings, "PROZESSROLLE", WEB_APP))


def erlaubte_pfade() -> tuple[str, ...]:
    """Anfänge der Adressen, die ``web-public`` beantwortet (ohne führenden Schrägstrich)."""
    return (*module.MODULE[module.PORTAL].pfade, *BETRIEB)


def erlaubt(pfad: str) -> bool:
    """
    Beantwortet ``web-public`` diese Adresse (``request.path_info``)? Die Wurzel ``/`` leitet ins Portal weiter, und
    ``/insight`` ohne Schrägstrich gehört dazu (ein Ingress mit ``pathType: Prefix`` schickt es her; Django leitet auf
    ``/insight/`` weiter).
    """
    rest = pfad.lstrip("/")
    return rest == "" or f"{rest}/".startswith(erlaubte_pfade())


class NurBuergerportalMiddleware:
    """
    In der Rolle ``web-public``: 404 für alle Adressen außerhalb des Bürgerportals und des Betriebs.

    Steht in ``MIDDLEWARE`` direkt nach der Messung der Anfragen, vor Sitzung und Anmeldung: Eine abgewiesene Anfrage
    belegt keine Datenbankverbindung. In der Rolle ``web-app`` steht sie nicht in ``MIDDLEWARE``.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if not erlaubt(request.path_info):
            return HttpResponseNotFound(
                "Dieser Dienst beantwortet nur Seiten des Bürgerportals.", content_type="text/plain; charset=utf-8"
            )
        return self.get_response(request)


#: Eintrag in ``MIDDLEWARE``
MIDDLEWARE: Final = "apps.common.prozessrolle.NurBuergerportalMiddleware"


def middleware(eintraege: list[str], rolle: str) -> list[str]:
    """
    ``MIDDLEWARE`` für die Rolle: Mit ``web-public`` steht die Grenze direkt nach der Messung der Anfragen
    (``RequestMetricsMiddleware``), sonst bleibt die Liste, wie sie ist.
    """
    if rolle != WEB_PUBLIC:
        return eintraege
    nach = "apps.common.metrics.RequestMetricsMiddleware"
    stelle = eintraege.index(nach) + 1 if nach in eintraege else 0
    return [*eintraege[:stelle], MIDDLEWARE, *eintraege[stelle:]]


@checks.register("module")
def prozessrolle_pruefen(app_configs: Any = None, **kwargs: Any) -> list[checks.CheckMessage]:
    """Systemprüfung: ``web-public`` braucht das Bürgerportal und die Grenze in ``MIDDLEWARE``."""
    if aktuelle() != WEB_PUBLIC:
        return []
    befunde: list[checks.CheckMessage] = []
    if not module.aktiv(module.PORTAL):
        befunde.append(
            checks.Error(
                "PROZESSROLLE=web-public ohne Bürgerportal (MODUL_PORTAL=aus): Der Dienst hätte keine Adressen.",
                id="prozessrolle.E001",
            )
        )
    if MIDDLEWARE not in settings.MIDDLEWARE:
        befunde.append(
            checks.Error(
                f"PROZESSROLLE=web-public, aber {MIDDLEWARE} fehlt in MIDDLEWARE: Der Dienst beantwortete alle Adressen.",
                id="prozessrolle.E002",
            )
        )
    return befunde
