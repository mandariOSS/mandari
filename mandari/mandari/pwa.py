# SPDX-License-Identifier: AGPL-3.0-or-later
"""PWA-Endpunkte: Web App Manifest, Service Worker und Offline-Fallback.

Alle drei Views sind bewusst unauthentifiziert und frei von Nutzerdaten:
Das Manifest beschreibt nur die App-Hülle, der Service Worker cached
ausschließlich statische Assets und die Offline-Seite (niemals HTML mit
authentifizierten Inhalten — Cache Storage ist unverschlüsselt).
"""

import hashlib
import json
import re

from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.templatetags.static import static
from django.urls import reverse
from django.views.decorators.http import require_GET

from apps.common import module


def _cache_version() -> str:
    """Build-abhängige Cache-Version für den Service Worker.

    Abgeleitet aus den (bei ``CompressedManifestStaticFilesStorage``
    inhaltsgehashten) URLs der Kern-Assets: Ein neues Image mit geänderten
    Assets ergibt automatisch eine neue Version — alte Caches werden beim
    ``activate`` aufgeräumt. Im DEBUG-Betrieb (ungehashte URLs) bleibt die
    Version konstant ("dev"-Verhalten, unkritisch).
    """
    seed = "|".join(static(path) for path in ("css/styles.css",))
    return hashlib.md5(seed.encode()).hexdigest()[:12]


@require_GET
def manifest(request):
    """Web App Manifest — macht mandari work am Startbildschirm installierbar."""
    data = {
        "name": "mandari",
        "short_name": "mandari",
        "description": "mandari work — Arbeitsbereich für Fraktionen und kommunalpolitische Organisationen.",
        "lang": "de",
        # Ohne Work der Einstieg der Installation (Issue #1594)
        "start_url": module.startseite(),
        "scope": "/",
        "display": "standalone",
        "orientation": "any",
        "theme_color": "#4F46E5",
        "background_color": "#faf9f7",
        "icons": [
            {"src": static("brand/icon-192.png"), "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": static("brand/icon-512.png"), "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {
                "src": static("brand/icon-maskable-192.png"),
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "maskable",
            },
            {
                "src": static("brand/icon-maskable-512.png"),
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "maskable",
            },
        ],
    }
    response = JsonResponse(data, content_type="application/manifest+json")
    response["Cache-Control"] = "public, max-age=3600"
    return response


#: Kern-Assets, die der Service Worker bei der Installation vorlädt (gehashte Namen, sicher cachebar)
SW_PRECACHE = ("css/styles.css", "brand/icon-192.png", "brand/favicon.svg")
#: Die Konfigurationszeile in pwa/sw.js; der Rest der Datei bleibt unverändert
_SW_CONFIG_LINE = re.compile(r"^const SW_CONFIG = .*// __SW_CONFIG__$", re.MULTILINE)


def service_worker_source() -> str:
    """Service Worker mit eingesetzter Konfiguration (reines JavaScript, keine Template-Syntax)."""
    konfiguration = {
        "cacheVersion": _cache_version(),
        "offlineUrl": reverse("pwa_offline"),
        "precache": [static(pfad) for pfad in SW_PRECACHE],
        # Push-Mitteilungen (Issue #1987): farbiges Symbol und einfarbiges Zeichen für die Statusleiste (Android)
        "symbol": static("brand/icon-192.png"),
        "zeichen": static("brand/mitteilung-96.png"),
    }
    zeile = f"const SW_CONFIG = {json.dumps(konfiguration)};"
    quelle, anzahl = _SW_CONFIG_LINE.subn(lambda _m: zeile, render_to_string("pwa/sw.js"))
    if anzahl != 1:
        raise RuntimeError("pwa/sw.js: Konfigurationszeile __SW_CONFIG__ nicht gefunden")
    return quelle


@require_GET
def service_worker(request):
    """Service Worker unter /sw.js — Root-Scope für /work/ und /accounts/."""
    response = HttpResponse(service_worker_source(), content_type="text/javascript; charset=utf-8")
    # Immer frisch prüfen, damit neue Versionen zügig aktiv werden.
    response["Cache-Control"] = "no-cache"
    return response


@require_GET
def offline(request):
    """Offline-Fallback-Seite (wird vom Service Worker vorgecacht)."""
    response = render(request, "pwa/offline.html")
    response["Cache-Control"] = "no-cache"
    return response
