# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Seiten je Stadtteil im Bürgerportal (Issue #2030): „Was steht in Hiltrup an, was wurde beschlossen?“

=================================================  ========================  ====================================
Adresse                                            Name                      Inhalt
=================================================  ========================  ====================================
``/insight/k/<kommune>/stadtteile/``               ``portal_district_list``  Stadtteile, nach Stadtbezirk
``/insight/k/<kommune>/stadtteile/<stadtteil>/``   ``portal_district``       Angesetztes, Beratenes, Karte
``…/stadtteile/<stadtteil>/feed.atom``             ``portal_district_feed``  dieselben Vorgänge als Feed
=================================================  ========================  ====================================

Die Seiten laufen wie die Listen je Kommune ohne Sitzung (``portal.betrachten``) und prüfen den Veröffentlichungsstand
selbst. Kommunen ohne Flächen oder mit zu wenigen zugeordneten Vorgängen haben keine Seiten (404), Stadtteile ohne
Vorgänge ebenso. Welche Vorgänge zu einem Stadtteil gehören, entscheidet ``services.stadtteilseiten``.
"""

from __future__ import annotations

from typing import Any

from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_safe

from hub.ris import selectors as ris_selectors

from ..models import OParlBody
from ..services import feed_eintraege as ereignisse
from ..services import feeds, mitreden, stadtteile, stadtteilseiten, vorgangsauswahl
from ..services.indexierung import NOINDEX_FOLLOW
from ..services.stadtteilseiten import Stadtteil
from ..services.vorgangsauswahl import Verweis
from .feeds import _basis, _feed, _neueste_und_beratene, abo
from .portal import _kommune_ohne_sitzung

_NAMESPACE = "insight_core:insight"


def _stadtteil(body: OParlBody, slug: str) -> tuple[Stadtteil, Verweis]:
    stadtteil = stadtteilseiten.gliederung(body.pk).nach_slug(slug)
    verweis = next((v for v in stadtteilseiten.verweise(body) if v.slug == slug), None)
    if stadtteil is None or verweis is None:
        raise Http404("Kein Stadtteil unter dieser Adresse")
    return stadtteil, verweis


@require_safe
def portal_district_list(request: HttpRequest, slug: str) -> HttpResponse:
    """Übersicht der Stadtteile einer Kommune, nach Stadtbezirk."""
    from ..seo import get_district_list_seo

    body = _kommune_ohne_sitzung(request, slug)
    if isinstance(body, HttpResponse):
        return body
    bezirke = stadtteilseiten.uebersicht(body)
    if not bezirke:
        raise Http404("Keine Stadtteile zu dieser Kommune")
    context = {
        "kommune": body,
        "bezirke": bezirke,
        "seo": get_district_list_seo(request, body).to_dict(),
    }
    return render(request, "pages/districts/list.html", context)


@require_safe
def portal_district(request: HttpRequest, slug: str, stadtteil: str) -> HttpResponse:
    """Seite eines Stadtteils: angesetzte und zuletzt beratene Vorgänge, Karte, Bezirksvertretung."""
    from ..seo import get_district_seo

    body = _kommune_ohne_sitzung(request, slug)
    if isinstance(body, HttpResponse):
        return body
    gebiet, verweis = _stadtteil(body, stadtteil)
    jetzt = timezone.now()
    inhalt = vorgangsauswahl.inhalt(
        body, stadtteilseiten.zuordnung(body), gebiet.slug, jetzt, seite=request.GET.get("page", "1")
    )
    gremium = stadtteilseiten.bezirksgremium(body, gebiet)
    sitzungen: list[Any] = []
    hinweis: mitreden.Hinweis | None = None
    if gremium is not None:
        naechste = ris_selectors.public_meetings_of_organizations([gremium], starts_from=jetzt, include_cancelled=False)
        sitzungen = list(naechste.prefetch_related("organizations")[:3])
        hinweis = mitreden.am_gremium(body, gremium.pk, sitzungen, jetzt)
    seo = get_district_seo(request, body, gebiet.name, inhalt.anzahl)
    if verweis.anzahl < stadtteilseiten.MIN_FUER_INDEX or inhalt.seite.number > 1:
        seo.robots = NOINDEX_FOLLOW
    lat, lon = gebiet.flaechen[0].mitte
    context = {
        "kommune": body,
        "stadtteil": gebiet,
        "inhalt": inhalt,
        "gremium": gremium,
        "sitzungen": sitzungen,
        # Einwohnerfragestunden des Gremiums (Issue #2034)
        "mitreden": hinweis,
        "zeitraum_monate": vorgangsauswahl.ZEITRAUM_MONATE,
        "karte": {
            "center": [lat, lon],
            "radius": 0,
            "name": gebiet.name,
            "points": [],
            "places": stadtteilseiten.orte(gebiet, inhalt.vorgaenge),
            "area": stadtteile.karte(gebiet.flaechen),
        },
        "abo_feed": abo(
            "portal_district_feed",
            f"Neues aus {gebiet.name}",
            kwargs={"slug": body.slug, "stadtteil": gebiet.slug},
        ),
        "seo": seo.to_dict(),
    }
    return render(request, "pages/districts/detail.html", context)


@require_safe
def portal_district_feed(request: HttpRequest, slug: str, stadtteil: str) -> HttpResponse:
    """Feed eines Stadtteils: neue Vorgänge und Ergebnisse ihrer Beratungen."""
    kommune = _kommune_ohne_sitzung(request, slug)
    if isinstance(kommune, HttpResponse):
        return kommune
    body = kommune
    gebiet, _ = _stadtteil(body, stadtteil)
    basis = _basis(body.pk)

    def bauen() -> feeds.Feed:
        name = body.get_display_name()
        adresse = {"slug": body.slug, "stadtteil": gebiet.slug}
        auswahl = ris_selectors.public_papers([body]).filter(
            pk__in=vorgangsauswahl.kennungen(stadtteilseiten.zuordnung(body), gebiet.slug)
        )
        return _feed(
            basis + reverse(f"{_NAMESPACE}:portal_district_feed", kwargs=adresse),
            feeds.kennung("feed", "stadtteil", body.pk, gebiet.slug),
            f"{gebiet.name} – {name}",
            f"Neue Vorgänge aus {gebiet.name} und Ergebnisse ihrer Beratungen {body.ortsangabe}.",
            basis + reverse(f"{_NAMESPACE}:portal_district", kwargs=adresse),
            ereignisse.vorgaenge_eintraege(
                _neueste_und_beratene(auswahl, [body.pk]), ereignisse.Adressen(basis), body_slug=body.slug or ""
            ),
            body,
        )

    return feeds.antwort(request, f"stadtteil|{body.pk}|{gebiet.slug}", bauen, basis=basis)
