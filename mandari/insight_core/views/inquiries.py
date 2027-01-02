# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Seite „Anfragen in Zahlen“ je Kommune (Issue #1769), ``/insight/k/<kommune>/anfragen/``: Eingänge je Monat, wie viele
beantwortet sind und wie lange das dauert. Ohne Sitzung wie die Seite „Mitreden“; 404, wenn die Kommune keine Zahlen hat
oder ihre Verwaltung sie nicht zeigt. Inhalt: ``services.anfragenzahlen``.
"""

from __future__ import annotations

from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_safe

from ..services import anfragenzahlen
from .portal import _kommune_ohne_sitzung


@require_safe
def portal_inquiries(request: HttpRequest, slug: str) -> HttpResponse:
    """Zahlen zu Anfragen (und Anträgen) eines Jahres, ``?jahr=2026``."""
    from ..seo import get_inquiries_seo

    body = _kommune_ohne_sitzung(request, slug)
    if isinstance(body, HttpResponse):
        return body
    inhalt = anfragenzahlen.seite(body, request.GET.get("jahr", ""))
    if inhalt is None:
        raise Http404("Keine Zahlen zu Anfragen in dieser Kommune")
    context = {
        "kommune": body,
        "inhalt": inhalt,
        "mindestfallzahl": anfragenzahlen.MINDESTFALLZAHL,
        # Andere Jahre sind dieselbe Seite: Suchmaschinen nehmen nur die ohne Angabe
        "seo": get_inquiries_seo(request, body, inhalt.titel, index="jahr" not in request.GET).to_dict(),
    }
    return render(request, "pages/inquiries.html", context)
