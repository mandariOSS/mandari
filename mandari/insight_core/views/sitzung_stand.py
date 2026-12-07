# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Live-Stand der Sitzungsseite im Bürgerportal (Issue #1821, ``insight_core.sitzung_stand``, ``docs/ECHTZEIT.md``).

- ``meeting_stand``: Versionsadresse ``/insight/termine/<uuid>/stand/`` mit ``ETag`` und 304, ohne Inhalte.
- ``meeting_stand_teile``: Kopfzeile, Tagesordnung und Hinweise der Sitzungsseite (``pages/meetings/_stand_teile.html``),
  je Version einmal gerendert und für alle gleich.

Beide lesen weder Sitzung noch Konto: Die ``SitzungsStandMiddleware`` beantwortet sie vor Sitzung und Anmeldung. Die
Antworten sind öffentlich und kurz zwischenspeicherbar (``Cache-Control: public``), tragen keinen ``Vary: Cookie`` und
setzen kein Cookie. Ist die Kommune vorübergehend abgeschaltet, antworten sie mit 503 und ``Retry-After``, nach einer
Rücknahme mit 410 (Issue #618); die Seite hört dann auf nachzufragen bzw. wartet. Rendert gerade ein anderer
Abruf die Teile derselben Sitzung, antworten die Teile mit 503 und ``Retry-After`` (die Seite fragt gleich erneut).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from django.core.cache import cache
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseBase, JsonResponse
from django.template.loader import render_to_string
from django.views.decorators.http import require_safe

from hub.ris import selectors as ris_selectors

from .. import publication, sitzung_stand
from ..models import OParlMeeting

#: Zwischenspeichern erlaubt, so lange wie der Cache des Servers die Version hält
CACHE_CONTROL = f"public, max-age={sitzung_stand.STAND_SEKUNDEN}"
#: Rendert gerade ein anderer Abruf die Teile: so bald erneut fragen (``frontend/js/sitzung-stand.ts`` wartet 3 s)
GLEICH_WIEDER_SEKUNDEN = 3


def _gesperrt(stand: sitzung_stand.Stand) -> HttpResponse | None:
    """Antwort, wenn die Kommune abgeschaltet (503) oder zurückgenommen (410) ist; sonst ``None``."""
    zustand = publication.body_state(stand.body_id)
    if zustand is None or not (zustand.paused or zustand.withdrawn):
        return None
    antwort = HttpResponse(status=503 if zustand.paused else 410)
    antwort["Cache-Control"] = "no-store"
    if zustand.paused:
        antwort["Retry-After"] = str(publication.RETRY_AFTER_SECONDS)
    return antwort


def _oeffentlicher_stand(pk: uuid.UUID) -> sitzung_stand.Stand:
    stand = sitzung_stand.stand(pk)
    if stand is None:
        raise Http404("Keine öffentliche Sitzung")
    return stand


def _kopf(antwort: HttpResponseBase, stand: sitzung_stand.Stand) -> HttpResponseBase:
    antwort["ETag"] = stand.etag
    antwort["Cache-Control"] = CACHE_CONTROL
    antwort["X-Robots-Tag"] = "noindex, nofollow"
    return antwort


@require_safe
def meeting_stand(request: HttpRequest, pk: uuid.UUID) -> HttpResponseBase:
    """Version der öffentlichen Teile einer Sitzung; 304, wenn ``If-None-Match`` sie schon nennt."""
    stand = _oeffentlicher_stand(pk)
    if (gesperrt := _gesperrt(stand)) is not None:
        return gesperrt
    if sitzung_stand.etag_passt(request, stand.etag):
        return _kopf(HttpResponse(status=304), stand)
    return _kopf(JsonResponse({"version": stand.version, "nachfragen": stand.nachfragen}), stand)


def _teile_rendern(pk: uuid.UUID, kontext: Callable[[OParlMeeting], dict[str, Any]]) -> tuple[sitzung_stand.Stand, str]:
    """
    Teile aus dem aktuellen Bestand rendern und unter der Version merken, die aus demselben Bestand berechnet ist.

    Die Version im Cache kann bis zu ``STAND_SEKUNDEN`` alt sein. Lägen frisch gerenderte Teile unter ihr, bekäme jede
    Seite, für die diese Version später wieder gilt (etwa „gerade beraten“ A, Pause, wieder A), zehn Minuten lang
    einen anderen Stand. Deshalb Version davor und danach berechnen und nur merken, wenn sich dazwischen nichts
    geändert hat; geantwortet wird mit der Version davor (die Seite lädt eine neuere beim nächsten Abruf).
    """
    stand = sitzung_stand.auffrischen(pk)
    if stand is None:
        raise Http404("Keine öffentliche Sitzung")
    schluessel = sitzung_stand.teile_schluessel(pk, stand.version)
    html = cache.get(schluessel)
    if isinstance(html, str):
        return stand, html
    meeting = ris_selectors.meeting_with_organizations(pk)
    if not sitzung_stand.oeffentlich(meeting):
        raise Http404("Keine öffentliche Sitzung")
    # Ohne Anfrage gerendert: Die Teile hängen nicht von Person, Sitzung oder Kommunenwahl ab und gelten für alle
    html = render_to_string("pages/meetings/_stand_teile.html", {"meeting": meeting, **kontext(meeting)})
    danach = sitzung_stand.auffrischen(pk)
    if danach is not None and danach.version == stand.version:
        cache.set(schluessel, html, sitzung_stand.TEILE_SEKUNDEN)
    return stand, html


@require_safe
def meeting_stand_teile(request: HttpRequest, pk: uuid.UUID) -> HttpResponseBase:
    """Kopfzeile, Tagesordnung und Hinweise der Sitzungsseite in ihrem aktuellen Stand (Kopf ``X-Sitzung-Version``)."""
    from .meetings import sitzung_teile_kontext

    stand = _oeffentlicher_stand(pk)
    if (gesperrt := _gesperrt(stand)) is not None:
        return gesperrt
    html = cache.get(sitzung_stand.teile_schluessel(pk, stand.version))
    if not isinstance(html, str):
        # Rendert ein anderer Abruf die Teile gerade, nicht noch einmal parallel: Die Seite fragt gleich erneut
        sperre = sitzung_stand.sperre_schluessel(pk)
        if not cache.add(sperre, 1, sitzung_stand.SPERRE_SEKUNDEN):
            besetzt = HttpResponse(status=503)
            besetzt["Cache-Control"] = "no-store"
            besetzt["Retry-After"] = str(GLEICH_WIEDER_SEKUNDEN)
            return besetzt
        try:
            stand, html = _teile_rendern(pk, sitzung_teile_kontext)
        finally:
            cache.delete(sperre)
    antwort = _kopf(HttpResponse(html), stand)
    antwort["X-Sitzung-Version"] = stand.version
    return antwort
