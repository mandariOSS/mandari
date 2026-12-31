# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Lastgrenze je Konto und je Adresse (Issue #2076, Grundschutz++ KONF.15.2 und KONF.15.3).

Niemand soll die Installation allein auslasten können, weder ein Skript von außen noch ein einzelnes Konto. Jede
Anfrage kostet deshalb ihre Bearbeitungszeit, mindestens aber ``MINDESTKOSTEN_MS``. Wer sein Guthaben für die laufende
Minute aufgebraucht hat, bekommt bis zu ihrem Ende 429 mit ``Retry-After``. Eine einzige Grenze deckt so beides ab:
viele schnelle Anfragen und wenige teure.

- **Angemeldete** zählen je Konto (``LASTGRENZE_KONTO_SEKUNDEN``), gleich von welcher Adresse. Eine ganze Fraktion
  hinter dem Anschluss des Rathauses teilt sich also kein Guthaben.
- **Alle übrigen** zählen je Adresse (``LASTGRENZE_GAST_SEKUNDEN``), IPv6 je /64-Netz. Ausgenommen sind die Netze aus
  ``LASTGRENZE_AUSNAHMEN``, ab Werk die privaten: Von dort kommen die eigenen Dienste, und reicht ein vorgelagerter
  Proxy die Adresse der Besucher nicht durch, träfe die Grenze sonst alle zusammen.

Die Middleware steht vor der Sitzung. Eine abgewiesene Anfrage kostet damit einen Zugriff auf den Cache und keinen auf
die Datenbank. Zu welchem Konto eine Sitzung gehört, merkt sich der Cache nach der ersten beantworteten Anfrage; ein
erfundenes Sitzungs-Cookie zählt weiter auf die Adresse.

Nicht gezählt werden Gesundheit und Metriken sowie alles, was schon vorher beantwortet ist (statische Dateien,
öffentliche Medien, Live-Stand). Gestreamte Antworten zählen bis zu ihrem Beginn. Fehlt der Cache, wird nicht
gezählt: Der Schutz darf die Anwendung nicht selbst sperren. Engere Grenzen einzelner Wege (Anmeldung, Mailformulare,
Schnittstellen) gelten daneben weiter.
"""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import time
from collections.abc import Callable
from typing import Final

from django.conf import settings
from django.core.cache import cache
from django.http import HttpRequest, HttpResponse, HttpResponseBase, JsonResponse
from django.template.loader import render_to_string
from prometheus_client import Counter

from apps.accounts.two_factor_policy import _parse_networks, client_ip, ip_in_networks

logger = logging.getLogger(__name__)

FENSTER_SEKUNDEN: Final = 60
#: So viel kostet eine Anfrage mindestens; bei 120 Sekunden Guthaben also höchstens 1.200 Anfragen je Minute
MINDESTKOSTEN_MS: Final = 100
#: So lange gilt die Zuordnung einer Sitzung zu ihrem Konto
ZUORDNUNG_SEKUNDEN: Final = 600

GAST: Final = "gast"
KONTO: Final = "konto"

#: Betriebsadressen, die nie an der Grenze scheitern dürfen
AUSGENOMMENE_PFADE: Final = ("/health/", "/metrics/", "/_intern/")
#: Adressen, die Programme abrufen: Antwort als JSON
SCHNITTSTELLEN: Final = ("/api/", "/oparl/", "/oauth/", "/data/")

ABGEWIESEN = Counter(
    "mandari_lastgrenze_abgewiesen_total", "Wegen der Lastgrenze abgewiesene Anfragen (konto | gast)", ["wer"]
)

GetResponse = Callable[[HttpRequest], HttpResponseBase]


def _grenze_ms(wer: str) -> int:
    name = "LASTGRENZE_KONTO_SEKUNDEN" if wer == KONTO else "LASTGRENZE_GAST_SEKUNDEN"
    return max(int(getattr(settings, name, 0) or 0), 0) * 1000


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def _zaehler(kennung: str) -> str:
    return f"lastgrenze:{_hash(kennung)}:{int(time.time() // FENSTER_SEKUNDEN)}"


def _zuordnung(sitzung: str) -> str:
    return f"lastgrenze:sitzung:{_hash(sitzung)}"


def _bereich(adresse: str) -> str:
    """Zählbereich einer Adresse: IPv4 einzeln, IPv6 je /64-Netz (so viel hat meist ein einzelner Anschluss)."""
    try:
        ip = ipaddress.ip_address(adresse)
    except ValueError:
        return adresse or "unbekannt"
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


def _belasten(kennung: str, millisekunden: int) -> int:
    """Kosten auf das Guthaben der laufenden Minute buchen; Ergebnis ist die Summe dieser Minute."""
    schluessel = _zaehler(kennung)
    try:
        return int(cache.incr(schluessel, millisekunden))
    except ValueError:  # erste Anfrage dieser Minute
        if cache.add(schluessel, millisekunden, timeout=FENSTER_SEKUNDEN * 2):
            return millisekunden
        return int(cache.incr(schluessel, millisekunden))  # eine parallele Anfrage war schneller


def _wer(request: HttpRequest) -> tuple[str, str]:
    """Wer die Anfrage bezahlt: ``(KONTO | GAST, Kennung)``; leere Kennung: ausgenommen."""
    sitzung = request.COOKIES.get(settings.SESSION_COOKIE_NAME, "")
    if sitzung:
        konto = cache.get(_zuordnung(sitzung))
        if konto:
            return KONTO, f"konto:{konto}"
    adresse = client_ip(request)
    if ip_in_networks(adresse, _parse_networks(tuple(settings.LASTGRENZE_AUSNAHMEN))):
        return GAST, ""
    return GAST, f"adresse:{_bereich(adresse)}"


def _zuordnen(request: HttpRequest) -> None:
    """Sitzung und Konto für die nächsten Anfragen verknüpfen, sobald die Anwendung das Konto geprüft hat."""
    sitzung = request.COOKIES.get(settings.SESSION_COOKIE_NAME, "")
    # Nur ein bereits geladenes Konto (django.contrib.auth.middleware.get_user): request.user läse sonst die Datenbank
    konto = getattr(request, "_cached_user", None)
    if sitzung and konto is not None and konto.is_authenticated:
        cache.set(_zuordnung(sitzung), str(konto.pk), timeout=ZUORDNUNG_SEKUNDEN)


def _abweisung(request: HttpRequest) -> HttpResponse:
    warten = FENSTER_SEKUNDEN - int(time.time()) % FENSTER_SEKUNDEN
    kopf = {"Retry-After": str(warten), "Cache-Control": "no-store"}
    if request.path_info.startswith(SCHNITTSTELLEN):
        text = f"Zu viele Anfragen. Bitte in {warten} Sekunden erneut versuchen."
        return JsonResponse({"error": "too_many_requests", "detail": text}, status=429, headers=kopf)
    # Ohne Request-Kontext: Die Kontextprozessoren läsen Anmeldung und Navigation aus der Datenbank
    return HttpResponse(render_to_string("errors/lastgrenze.html", {"warten": warten}), status=429, headers=kopf)


class LastgrenzeMiddleware:
    """Weist Anfragen ab, deren Konto oder Adresse das Guthaben dieser Minute aufgebraucht hat (siehe Modul)."""

    def __init__(self, get_response: GetResponse) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        if request.path_info.startswith(AUSGENOMMENE_PFADE) or not (_grenze_ms(GAST) or _grenze_ms(KONTO)):
            return self.get_response(request)
        beginn = time.perf_counter()
        wer, kennung, summe = GAST, "", 0
        try:
            wer, kennung = _wer(request)
            if not _grenze_ms(wer):
                kennung = ""
            # Die Mindestkosten vorab, damit auch gleichzeitig eintreffende Anfragen zählen
            summe = _belasten(kennung, MINDESTKOSTEN_MS) if kennung else 0
        except Exception:  # noqa: BLE001 - ohne Cache lieber ohne Grenze als ohne Anwendung
            logger.debug("Lastgrenze ohne Cache nicht geprüft", exc_info=True)
            return self.get_response(request)
        if kennung and summe > _grenze_ms(wer):
            ABGEWIESEN.labels(wer=wer).inc()
            return _abweisung(request)

        response = self.get_response(request)

        try:
            rest = int((time.perf_counter() - beginn) * 1000) - MINDESTKOSTEN_MS
            if kennung and rest > 0:
                _belasten(kennung, rest)
            if wer == GAST:
                _zuordnen(request)
        except Exception:  # noqa: BLE001 - siehe oben
            logger.debug("Lastgrenze ohne Cache nicht gebucht", exc_info=True)
        return response
