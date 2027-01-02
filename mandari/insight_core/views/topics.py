# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Seiten je Thema im Bürgerportal (Issue #2032): „Was tut sich bei Kitas und Schulen?“

=========================================  =====================  =======================================
Adresse                                    Name                   Inhalt
=========================================  =====================  =======================================
``/insight/k/<kommune>/themen/``           ``portal_topic_list``  Themen mit eigener Seite
``/insight/k/<kommune>/themen/<thema>/``   ``portal_topic``       Angesetztes und Beratenes
``…/themen/<thema>/feed.atom``             ``portal_topic_feed``  dieselben Vorgänge als Feed
=========================================  =====================  =======================================

Aufbau und Regeln wie bei den Seiten je Stadtteil (``views/districts.py``): ohne Sitzung, 404 ohne genug Vorgänge.
Welche Vorgänge zu einem Thema gehören, entscheidet ``services.themen``.
"""

from __future__ import annotations

from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_safe

from hub.ris import selectors as ris_selectors

from ..models import OParlBody
from ..services import feed_eintraege as ereignisse
from ..services import feeds, themen, themenseiten, vorgangsauswahl
from ..services.indexierung import NOINDEX_FOLLOW
from ..services.themen import Thema
from ..services.vorgangsauswahl import Verweis
from .feeds import _basis, _feed, _neueste_und_beratene, abo
from .portal import _kommune_ohne_sitzung

_NAMESPACE = "insight_core:insight"


def _thema(body: OParlBody, slug: str) -> tuple[Thema, list[Verweis]]:
    """Thema der Adresse und die übrigen Themen der Kommune."""
    thema = themen.nach_slug(slug)
    alle = themenseiten.verweise(body)
    if thema is None or slug not in {verweis.slug for verweis in alle}:
        raise Http404("Kein Thema unter dieser Adresse")
    return thema, [verweis for verweis in alle if verweis.slug != slug]


@require_safe
def portal_topic_list(request: HttpRequest, slug: str) -> HttpResponse:
    """Übersicht der Themen einer Kommune."""
    from ..seo import get_topic_list_seo

    body = _kommune_ohne_sitzung(request, slug)
    if isinstance(body, HttpResponse):
        return body
    mit_seite = {verweis.slug for verweis in themenseiten.verweise(body)}
    if not mit_seite:
        raise Http404("Keine Themen zu dieser Kommune")
    context = {
        "kommune": body,
        "themen": [thema for thema in themen.THEMEN if thema.slug in mit_seite],
        "seo": get_topic_list_seo(request, body).to_dict(),
    }
    return render(request, "pages/topics/list.html", context)


@require_safe
def portal_topic(request: HttpRequest, slug: str, thema: str) -> HttpResponse:
    """Seite eines Themas: angesetzte und zuletzt beratene Vorgänge, daneben die übrigen Themen."""
    from ..seo import get_topic_seo

    body = _kommune_ohne_sitzung(request, slug)
    if isinstance(body, HttpResponse):
        return body
    gewaehlt, andere = _thema(body, thema)
    inhalt = vorgangsauswahl.inhalt(
        body, themenseiten.zuordnung(body), gewaehlt.slug, timezone.now(), seite=request.GET.get("page", "1")
    )
    seo = get_topic_seo(request, body, gewaehlt.name, gewaehlt.satz, inhalt.anzahl)
    if inhalt.seite.number > 1:
        seo.robots = NOINDEX_FOLLOW
    context = {
        "kommune": body,
        "thema": gewaehlt,
        "andere": andere,
        "inhalt": inhalt,
        "zeitraum_monate": vorgangsauswahl.ZEITRAUM_MONATE,
        "abo_feed": abo(
            "portal_topic_feed",
            f"Neues zu {gewaehlt.name}",
            kwargs={"slug": body.slug, "thema": gewaehlt.slug},
        ),
        "seo": seo.to_dict(),
    }
    return render(request, "pages/topics/detail.html", context)


@require_safe
def portal_topic_feed(request: HttpRequest, slug: str, thema: str) -> HttpResponse:
    """Feed eines Themas: neue Vorgänge und Ergebnisse ihrer Beratungen."""
    kommune = _kommune_ohne_sitzung(request, slug)
    if isinstance(kommune, HttpResponse):
        return kommune
    body = kommune
    gewaehlt, _ = _thema(body, thema)
    basis = _basis(body.pk)

    def bauen() -> feeds.Feed:
        name = body.get_display_name()
        adresse = {"slug": body.slug, "thema": gewaehlt.slug}
        auswahl = ris_selectors.public_papers([body]).filter(
            pk__in=vorgangsauswahl.kennungen(themenseiten.zuordnung(body), gewaehlt.slug)
        )
        return _feed(
            basis + reverse(f"{_NAMESPACE}:portal_topic_feed", kwargs=adresse),
            feeds.kennung("feed", "thema", body.pk, gewaehlt.slug),
            f"{gewaehlt.name} – {name}",
            f"Neue Vorgänge zu {gewaehlt.name} und Ergebnisse ihrer Beratungen {body.ortsangabe}.",
            basis + reverse(f"{_NAMESPACE}:portal_topic", kwargs=adresse),
            ereignisse.vorgaenge_eintraege(
                _neueste_und_beratene(auswahl, [body.pk]), ereignisse.Adressen(basis), body_slug=body.slug or ""
            ),
            body,
        )

    return feeds.antwort(request, f"thema|{body.pk}|{gewaehlt.slug}", bauen, basis=basis)
