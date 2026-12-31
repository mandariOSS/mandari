# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Empfang von CSP-Verstoßmeldungen (#172).

Der Browser schickt Verstöße gegen die Content-Security-Policy an ``report-uri``
(Legacy-Format ``application/csp-report``) bzw. ``report-to`` (Reporting API,
``application/reports+json``). Beide Formate landen hier, werden auf die
aussagekräftigen Felder reduziert, als Warnung protokolliert (journald) und als
Prometheus-Zähler je Direktive gezählt. Damit fällt auf, wenn die erzwungene
Policy eine Seite stört.

Schutz: Nur POST, kein CSRF (der Browser sendet ohne Token), Körper höchstens
``MAX_BODY`` Bytes, je Absenderadresse höchstens ``RATE_LIMIT`` Meldungen pro
Minute – darüber hinaus wird still verworfen (204), damit ein fehlkonfigurierter
Client oder ein Angreifer weder Protokoll noch Metriken fluten kann.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.http import HttpRequest, HttpResponse
from django.utils.csp import CSP
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from prometheus_client import Counter

from apps.accounts.two_factor_policy import client_ip

logger = logging.getLogger("mandari.csp")

MAX_BODY = 16 * 1024
RATE_LIMIT = 60  # Meldungen je Adresse und Minute
FIELDS = ("effective-directive", "blocked-uri", "document-uri", "source-file", "line-number", "disposition")
# Browser-Erweiterungen, Benutzerskripte und fernsteuernde Programme schleusen eigene Skripte und Schriften ein; ihre
# Meldungen sagen nichts über mandari aus. Als Quelle nennen Browser je nach Fassung die ganze Adresse
# („moz-extension://…/content.js“) oder nur das Schema („moz-extension“).
EXTENSION_SCHEMES = frozenset(
    {"moz-extension", "chrome-extension", "safari-extension", "safari-web-extension", "user-script", "pptr"}
)
#: Quelle, die Firefox bei Skripten aus dem abgeschotteten Bereich einer Erweiterung nennt
SANDBOX_SOURCE = "sandbox eval code"

VIOLATIONS = Counter("mandari_csp_violations_total", "Gemeldete CSP-Verstöße je Direktive", ["directive"])


#: Direktiven, die als eigene Reihe der Metrik zählen. Die Meldungen kommen ohne Anmeldung von außen: Jeder andere
#: Wert zählt als „unbekannt“, damit fremde Eingaben weder beliebig viele Reihen anlegen noch als Zeichenfolge in
#: die Ausgabe der Metriken gelangen.
KNOWN_DIRECTIVES = frozenset(
    {
        "base-uri",
        "child-src",
        "connect-src",
        "default-src",
        "font-src",
        "form-action",
        "frame-ancestors",
        "frame-src",
        "img-src",
        "manifest-src",
        "media-src",
        "object-src",
        "report-to",
        "report-uri",
        "require-trusted-types-for",
        "sandbox",
        "script-src",
        "script-src-attr",
        "script-src-elem",
        "style-src",
        "style-src-attr",
        "style-src-elem",
        "trusted-types",
        "upgrade-insecure-requests",
        "worker-src",
    }
)
UNKNOWN_DIRECTIVE = "unbekannt"


def directive_label(raw: str) -> str:
    """Direktive einer Meldung als Label der Metrik: eine bekannte Direktive oder ``unbekannt``."""
    first = raw.split()[0].lower() if raw.split() else ""
    return first if first in KNOWN_DIRECTIVES else UNKNOWN_DIRECTIVE


def _normalize(report: dict[str, Any]) -> dict[str, str]:
    """Legacy- und Reporting-API-Felder auf einheitliche Namen bringen."""
    aliases = {
        "effectiveDirective": "effective-directive",
        "blockedURL": "blocked-uri",
        "documentURL": "document-uri",
        "sourceFile": "source-file",
        "lineNumber": "line-number",
    }
    merged = {aliases.get(k, k): v for k, v in report.items()}
    # Einzelne Surrogate (in JSON als Escape möglich) lassen sich nicht ausgeben: durch „?“ ersetzen
    return {feld: str(merged.get(feld, ""))[:300].encode("utf-8", "replace").decode("utf-8") for feld in FIELDS}


def parse_reports(raw: bytes, content_type: str) -> list[dict[str, str]]:
    """Meldungen aus dem Anfragekörper lesen; ungültige Körper ergeben eine leere Liste."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):  # auch zu tief verschachteltes JSON
        return []
    reports: list[dict[str, Any]] = []
    if "reports+json" in content_type and isinstance(data, list):
        for eintrag in data:
            body = eintrag.get("body") if isinstance(eintrag, dict) else None
            if isinstance(body, dict) and eintrag.get("type", "csp-violation") == "csp-violation":
                reports.append(body)
    elif isinstance(data, dict):
        body = data.get("csp-report", data)
        if isinstance(body, dict):
            reports.append(body)
    return [_normalize(r) for r in reports[:20]]


def from_extension(report: dict[str, str]) -> bool:
    """Stammt der Verstoß aus einer Browser-Erweiterung oder einem eingeschleusten Skript statt aus mandari?"""
    if report["source-file"].startswith(SANDBOX_SOURCE):
        return True
    return any(report[feld].partition(":")[0].lower() in EXTENSION_SCHEMES for feld in ("source-file", "blocked-uri"))


def _rate_limited(request: HttpRequest, anzahl: int = 1) -> bool:
    """Drossel je Meldung: Jede Meldung einer Anfrage zählt einzeln, eine Anfrage ohne Meldung als eine."""
    key = f"csp-report:{client_ip(request)}"
    cache.add(key, 0, 60)
    try:
        return int(cache.incr(key, max(anzahl, 1))) > RATE_LIMIT
    except ValueError:
        return False


@csrf_exempt
@require_POST
def csp_report(request: HttpRequest) -> HttpResponse:
    """Verstoßmeldung entgegennehmen: immer 204, Auswertung über Protokoll und Metriken."""
    if int(request.META.get("CONTENT_LENGTH") or 0) > MAX_BODY or len(request.body) > MAX_BODY:
        return HttpResponse(status=204)
    reports = parse_reports(request.body, request.content_type or "")
    if _rate_limited(request, len(reports)):
        return HttpResponse(status=204)
    for report in reports:
        if from_extension(report):
            continue
        directive = directive_label(report["effective-directive"])
        VIOLATIONS.labels(directive=directive).inc()
        logger.warning(
            "CSP-Verstoß %s: blockiert=%s seite=%s quelle=%s:%s (%s)",
            directive,
            report["blocked-uri"],
            report["document-uri"],
            report["source-file"],
            report["line-number"],
            report["disposition"] or "report",
        )
    return HttpResponse(status=204)


ADMIN_PRAEFIX = "/admin/"


def mit_eval(richtlinie: dict[str, list[str]]) -> dict[str, list[str]]:
    """Dieselbe Richtlinie, ``script-src`` zusätzlich mit ``'unsafe-eval'``."""
    ergebnis = {name: list(werte) for name, werte in richtlinie.items()}
    skripte = ergebnis.setdefault("script-src", [CSP.SELF])
    if CSP.UNSAFE_EVAL not in skripte:
        skripte.append(CSP.UNSAFE_EVAL)
    return ergebnis


class AdminCspMiddleware:
    """
    Eigene Policy für den Django-Admin (Unfold, #172).

    Die Oberfläche von mandari wertet Alpine-Ausdrücke mit dem CSP-Build ohne ``eval`` aus; Unfold bringt sein
    eigenes Alpine mit, das ``eval`` braucht. Unter ``/admin/`` gilt deshalb dieselbe Policy (erzwungen und/oder
    Report-Only wie in den Einstellungen) mit ``'unsafe-eval'``, sonst blockierte bzw. meldete der Browser jeden
    Ausdruck des Admins. Steht in ``MIDDLEWARE`` nach ``ContentSecurityPolicyMiddleware``: Die Antwort erreicht sie
    zuerst, und eine Policy, die eine View selbst setzt (``csp_override``), bleibt unberührt.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        if not request.path.startswith(ADMIN_PRAEFIX):
            return response
        for attribut, einstellung in (("_csp_config", "SECURE_CSP"), ("_csp_ro_config", "SECURE_CSP_REPORT_ONLY")):
            richtlinie = getattr(settings, einstellung, None) or {}
            if richtlinie and not hasattr(response, attribut):
                setattr(response, attribut, mit_eval(richtlinie))
        return response
