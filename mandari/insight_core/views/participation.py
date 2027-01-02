# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Seite „Mitreden“ je Kommune (Issue #2034), ``/insight/k/<kommune>/mitreden/``: die nächsten Sitzungen mit
Einwohnerfragestunde und der Weg für Anregungen und Beschwerden. Ohne Sitzung wie die Seiten je Stadtteil und Thema;
404, wenn es zur Kommune nichts zu sagen gibt. Inhalt: ``services.mitreden``.
"""

from __future__ import annotations

from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_safe

from ..services import mitreden
from .portal import _kommune_ohne_sitzung


@require_safe
def portal_participation(request: HttpRequest, slug: str) -> HttpResponse:
    """Wo man in einer Sitzung fragen und wie man eine Anregung einreichen kann."""
    from ..seo import get_participation_seo

    body = _kommune_ohne_sitzung(request, slug)
    if isinstance(body, HttpResponse):
        return body
    inhalt = mitreden.seite(body)
    if inhalt is None:
        raise Http404("Keine Angaben zum Mitreden in dieser Kommune")
    context = {
        "kommune": body,
        "inhalt": inhalt,
        "zeitraum_monate": mitreden.ZEITRAUM_MONATE,
        "seo": get_participation_seo(
            request, body, fragestunden=inhalt.fragestunden, anregung=inhalt.anregung is not None
        ).to_dict(),
    }
    return render(request, "pages/participation.html", context)
