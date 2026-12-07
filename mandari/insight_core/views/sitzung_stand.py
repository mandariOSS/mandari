# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Live-Stand der Sitzungsseite im Bürgerportal (Issue #1821, ``insight_core.sitzung_stand``, ``docs/ECHTZEIT.md``).

- ``meeting_stand``: Versionsadresse ``/insight/termine/<uuid>/stand/`` mit ``ETag`` und 304, ohne Inhalte.
- ``meeting_stand_teile``: Kopfzeile, Tagesordnung und Hinweise der Sitzungsseite (``pages/meetings/_stand_teile.html``),
  je Version einmal gerendert und für alle gleich.

Beide lesen weder Sitzung noch Konto: Die ``SitzungsStandMiddleware`` beantwortet sie vor Sitzung und Anmeldung. Die
Antworten sind öffentlich und kurz zwischenspeicherbar (``Cache-Control: public``), tragen keinen ``Vary: Cookie`` und
setzen kein Cookie. Ist die Kommune vorübergehend abgeschaltet, antworten sie mit 503 und ``Retry-After``, nach einer
Rücknahme mit 410 (Issue #618); die Seite hört dann auf nachzufragen bzw. wartet.
"""

from __future__ import annotations

import uuid

from django.core.cache import cache
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseBase, JsonResponse
from django.template.loader import render_to_string
from django.views.decorators.http import require_safe

from .. import publication, sitzung_stand
from ..models import OParlMeeting

#: Zwischenspeichern erlaubt, so lange wie der Cache des Servers die Version hält
CACHE_CONTROL = f"public, max-age={sitzung_stand.STAND_SEKUNDEN}"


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


@require_safe
def meeting_stand_teile(request: HttpRequest, pk: uuid.UUID) -> HttpResponseBase:
    """Kopfzeile, Tagesordnung und Hinweise der Sitzungsseite in ihrem aktuellen Stand (Kopf ``X-Sitzung-Version``)."""
    from .meetings import sitzung_teile_kontext

    stand = _oeffentlicher_stand(pk)
    if (gesperrt := _gesperrt(stand)) is not None:
        return gesperrt
    schluessel = sitzung_stand.teile_schluessel(pk, stand.version)
    html = cache.get(schluessel)
    if not isinstance(html, str):
        meeting = OParlMeeting.objects.filter(pk=pk).prefetch_related("organizations").first()
        if not sitzung_stand.oeffentlich(meeting):
            raise Http404("Keine öffentliche Sitzung")
        # Ohne Anfrage gerendert: Die Teile hängen nicht von Person, Sitzung oder Kommunenwahl ab und gelten für alle
        html = render_to_string(
            "pages/meetings/_stand_teile.html", {"meeting": meeting, **sitzung_teile_kontext(meeting)}
        )
        cache.set(schluessel, html, sitzung_stand.TEILE_SEKUNDEN)
    antwort = _kopf(HttpResponse(html), stand)
    antwort["X-Sitzung-Version"] = stand.version
    return antwort
