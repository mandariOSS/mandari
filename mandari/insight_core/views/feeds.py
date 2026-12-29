# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Feeds und Kalenderdateien des Bürgerportals (Issue #1274): abonnieren ohne Konto.

=====================================  ===========================  ==========================================
Adresse                                Name                         Inhalt
=====================================  ===========================  ==========================================
``/insight/vorgaenge/feed.atom``        ``paper_list_feed``          Vorgangsliste mit ihren Filtern
``/insight/suche/feed.atom``            ``search_feed``              Vorgänge unter den Treffern einer Suche
``/insight/vorgaenge/<id>/feed.atom``   ``paper_feed``               „Neues zu diesem Vorgang“
``/insight/gremien/<id>/feed.atom``     ``organization_feed``        Sitzungen, Beschlüsse, Anträge (Fraktion)
``/insight/beschluesse/feed.atom``      ``decision_feed``            Beschlüsse der Kommune (``?gremium=``)
``/insight/termine/<id>/kalender.ics``  ``meeting_ics``              Kalenderdatei einer Sitzung
``/insight/abonnieren/?feed=…``         ``feed_hilfe``               Anleitung mit Feed-Adresse
=====================================  ===========================  ==========================================

Dazu die Feeds eines Stadtteils (``portal_district_feed``, Issue #2030, ``views/districts.py``) und eines Themas
(``portal_topic_feed``, Issue #2032, ``views/topics.py``) unter der Adresse ihrer Seite.

Feed-Reader schicken kein Sitzungs-Cookie. Die Kommune steht deshalb in der Adresse (``?kommune=<uuid>``, wie beim
Kalender-Abo); ohne sie gilt der Portal-Host bzw. die Kommune der Sitzung im Browser. Die Feeds schreiben nichts in
die Sitzung. Eine abgeschaltete oder zurückgenommene Kommune sperrt die Middleware wie ihre Seiten
(``publication.BODY_PAGES``, ``QUERY_BODY_PAGES``, ``DETAIL_PAGES``).

Der Feed der Beschlüsse ist der Anschluss für die Liste der Entscheidungen (Issue #1270): Deren Filter gehören in
``beschluss_punkte`` (``feed_eintraege``) bzw. ``_beschluss_auswahl``, damit Liste und Feed dieselbe Auswahl zeigen.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import replace
from datetime import timedelta
from typing import Any, Final
from urllib.parse import parse_qsl, urlsplit

from django.db.models import QuerySet
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render
from django.urls import Resolver404, resolve, reverse
from django.utils import timezone
from django.utils.http import urlencode
from django.views.decorators.http import require_safe

from hub.ris import selectors as ris_selectors
from hub.ris.original import seite_im_ris

from .. import portaldomains
from ..models import (
    OParlBody,
    OParlMeeting,
    OParlOrganization,
    OParlPaper,
    VorgangUrheber,
)
from ..portal import get_portal
from ..services import feed_eintraege as ereignisse
from ..services import feeds
from ..services.feeds import Feed
from ._withdrawn import withdrawn_response

#: Höchstens so viele Vorgänge je Feed einer Liste oder Suche (jeweils neueste und kürzlich beratene)
VORGAENGE_HOECHSTENS: Final = 50
#: Beratungen in diesem Zeitraum bringen auch ältere Vorgänge einer Auswahl in ihren Feed
BERATEN_SEIT: Final = timedelta(days=90)
#: Beschlüsse so weit zurück (Gremium, Beschlüsse der Kommune)
BESCHLUESSE_SEIT: Final = timedelta(days=365)
#: Kommende Sitzungen so weit voraus (Gremium)
SITZUNGEN_BIS: Final = timedelta(days=400)
#: Längster Wert eines Filters in Schlüssel und Adresse eines Feeds
_FILTER_MAX: Final = 200
#: Filter der Vorgangsliste, die auch für ihren Feed gelten (``papers.vorgaenge_der_auswahl``)
VORGANGSFILTER: Final = ("type", "fraktion", "q")
#: Adressen, die die Anleitung „Abonnieren“ als Feed annimmt
FEED_NAMEN: Final = frozenset(
    {"paper_list_feed", "search_feed", "paper_feed", "organization_feed", "decision_feed"}
    | {"portal_district_feed", "portal_topic_feed"}
)
_NAMESPACE: Final = "insight_core:insight"


def _basis(body_id: Any = None) -> str:
    """Adresse vor den Pfaden eines Feeds: die der Kommune ``body_id``, unter welchem Host er auch abgerufen wird."""
    return portaldomains.basis_der_kommune(body_id) if body_id else portaldomains.basis()


def _rechte(body: OParlBody | None) -> str:
    quelle = f"dem Ratsinformationssystem von {body.get_display_name()}" if body else "den Ratsinformationssystemen"
    return f"Öffentliche Angaben aus {quelle}, aufbereitet von mandari. Maßgeblich sind die Dokumente im Original."


def _kommune_des_feeds(request: HttpRequest) -> OParlBody | None:
    """
    Kommune eines Feeds: Portal (Host bzw. Einstieg im Browser), sonst ``?kommune=<uuid>``, sonst die gewählte Kommune
    der Sitzung, in dieser Reihenfolge wie die Middleware (``publication._active_body_id``). Schreibt nichts.
    """
    portal = get_portal(request)
    if portal is not None:
        return portal.body
    roh = request.GET.get("kommune", "")
    if roh == "alle":
        return None
    if not roh:
        session = getattr(request, "session", None)
        roh = str(session.get("active_body_id") or "") if session is not None else ""
        if roh == "all":
            return None
    try:
        kennung = uuid.UUID(str(roh))
    except ValueError:
        return None
    return ris_selectors.public_body(kennung)


def _liste_der_kommune(body: OParlBody, abfrage: str) -> str:
    """Vorgangsliste der Kommune mit der Auswahl: unter ihrer eigenen Adresse, sonst im gemeinsamen Portal."""
    from ..services.indexierung import liste_der_kommune

    pfad = liste_der_kommune(body, "paper_list") or reverse(f"{_NAMESPACE}:paper_list")
    return portaldomains.absolut(pfad, body.pk) + (f"?{abfrage}" if abfrage else "")


def _abfrage(werte: Mapping[str, str]) -> str:
    """Abfrage ohne leere Werte, sortiert (gleiche Auswahl, gleiche Adresse und gleicher Schlüssel)."""
    return urlencode(sorted((name, wert) for name, wert in werte.items() if wert))


def vorgangsfilter(get: Mapping[str, Any]) -> dict[str, str]:
    """Filter der Vorgangsliste aus einer Anfrage, bereinigt und begrenzt."""
    return {name: " ".join(str(get.get(name, "") or "").split())[:_FILTER_MAX] for name in VORGANGSFILTER}


# ---------------------------------------------------------------------------
# Verweise auf Feeds (Seitenkopf, Knöpfe)
# ---------------------------------------------------------------------------


def abo(name: str, titel: str, *, kwargs: Mapping[str, Any] | None = None, abfrage: str = "") -> dict[str, str]:
    """
    Verweis auf einen Feed für eine Seite (Kontext ``abo_feed``): absolute Adresse für ``<link rel="alternate">``,
    Titel und die Anleitung „Abonnieren“ mit dieser Adresse.
    """
    pfad = reverse(f"{_NAMESPACE}:{name}", kwargs=dict(kwargs) if kwargs else None)
    if abfrage:
        pfad = f"{pfad}?{abfrage}"
    return {
        "titel": titel,
        "url": _basis() + pfad,
        "hilfe": reverse(f"{_NAMESPACE}:feed_hilfe") + "?" + urlencode({"feed": pfad}),
    }


def abo_vorgangsliste(body: OParlBody, get: Mapping[str, Any]) -> dict[str, str]:
    """Feed der Vorgangsliste mit ihren Filtern (für ``PaperListView``)."""
    filter_ = vorgangsfilter(get)
    return abo(
        "paper_list_feed",
        f"Vorgänge in {body.get_display_name()}" + (" (Auswahl)" if any(filter_.values()) else ""),
        abfrage=_abfrage({"kommune": str(body.pk), **filter_}),
    )


def abo_suche(params: Any, body: OParlBody | None) -> dict[str, str]:
    """Feed einer Suche (für ``SearchView``): Suchbegriff, Zeitraum und Art wie auf der Seite."""
    abfrage = params.url(sort="relevance").lstrip("?")
    kommune = str(body.pk) if body is not None else "alle"
    return abo("search_feed", f"Suche „{params.query}“", abfrage=f"{abfrage}&{urlencode({'kommune': kommune})}")


# ---------------------------------------------------------------------------
# Feeds
# ---------------------------------------------------------------------------


def _adresse(basis: str, name: str, abfrage: str = "", **kwargs: Any) -> str:
    """Absolute Adresse eines Feeds mit bereinigter Abfrage (``rel="self"``): unbekannte Parameter fallen weg."""
    pfad = reverse(f"{_NAMESPACE}:{name}", kwargs=kwargs or None)
    return basis + pfad + (f"?{abfrage}" if abfrage else "")


def _feed(
    selbst: str,
    kennung: str,
    titel: str,
    untertitel: str,
    seite: str,
    eintraege: list[feeds.Eintrag],
    body: OParlBody | None,
) -> Feed:
    return Feed(
        kennung=kennung,
        titel=titel,
        untertitel=untertitel,
        selbst=selbst,
        seite=seite,
        eintraege=eintraege,
        basis=_basis(body.pk if body is not None else None),
        rechte=_rechte(body),
    )


def _kuerzlich_beratene(body_ids: list[Any], jetzt: Any) -> QuerySet[Any]:
    """Kennungen der Vorgänge mit einer Beratung in einer Sitzung der letzten ``BERATEN_SEIT``."""
    return ris_selectors.paper_ids_consulted_between(body_ids, jetzt - BERATEN_SEIT, jetzt)


_VORGANG_FELDER: Final = ("id", "body_id", "name", "reference", "paper_type", "date", "oparl_created", "created_at")


def _neueste_und_beratene(auswahl: QuerySet[OParlPaper], body_ids: list[Any]) -> list[OParlPaper]:
    """Neueste Vorgänge der Auswahl und die kürzlich beratenen, je höchstens ``VORGAENGE_HOECHSTENS``."""
    auswahl = auswahl.only(*_VORGANG_FELDER)
    neu = list(auswahl.order_by("-date", "-oparl_created")[:VORGAENGE_HOECHSTENS])
    beraten = list(
        auswahl.filter(pk__in=_kuerzlich_beratene(body_ids, timezone.now()))
        .exclude(pk__in=[paper.pk for paper in neu])
        .order_by("-date", "-oparl_created")[:VORGAENGE_HOECHSTENS]
    )
    return neu + beraten


@require_safe
def paper_list_feed(request: HttpRequest) -> HttpResponse:
    """Feed der Vorgangsliste: neue Vorgänge der Auswahl und Ergebnisse ihrer Beratungen."""
    from .papers import vorgaenge_der_auswahl

    body = _kommune_des_feeds(request)
    if body is None:
        raise Http404("Keine Kommune gewählt")
    filter_ = vorgangsfilter(request.GET)
    abfrage = _abfrage(filter_)
    basis = _basis(body.pk)

    def bauen() -> Feed:
        papers = _neueste_und_beratene(vorgaenge_der_auswahl(body, filter_), [body.pk])
        return _feed(
            _adresse(basis, "paper_list_feed", _abfrage({"kommune": str(body.pk), **filter_})),
            feeds.kennung("feed", "vorgaenge", body.pk) + (f"?{abfrage}" if abfrage else ""),
            f"Vorgänge {body.ortsangabe}" + (" (Auswahl)" if abfrage else ""),
            f"Neue Vorgänge und Ergebnisse ihrer Beratungen {body.ortsangabe}"
            + (f", Auswahl: {', '.join(v for v in filter_.values() if v)}" if abfrage else "")
            + ".",
            _liste_der_kommune(body, abfrage),
            ereignisse.vorgaenge_eintraege(papers, ereignisse.Adressen(basis), body_slug=body.slug or ""),
            body,
        )

    return feeds.antwort(request, f"vorgaenge|{body.pk}|{abfrage}", bauen, basis=basis)


def _suchtreffer(params: Any, body: OParlBody | None, body_ids: list[Any]) -> list[OParlPaper]:
    """
    Vorgänge unter den Treffern, neueste zuerst; ohne Suchdienst die Suche in Titel und Nummer, mit einem aus der Eingabe
    erkannten Zeitraum. Einen gewählten Stand oder ein gewähltes Gremium (Facetten) kennt sie nicht: Dann bleibt der
    Feed leer, statt Vorgänge außerhalb der Auswahl zu zeigen.
    """
    from ..services.search_presentation import normalize_paper_type

    kennungen: list[str] | None
    gewaehlt = von, bis = params.date_range(timezone.localdate())
    facetten_gewaehlt = bool(params.committee or params.stand)
    filter_: dict[str, Any] = {}
    try:
        from django.conf import settings

        from ..services.search_page import erkennung
        from ..services.search_service import get_search_service

        dienst = get_search_service()
        if body is not None and getattr(settings, "INSIGHT_SEARCH_ABSICHT", True):
            # Gremium, Art und Zeitraum aus der Eingabe wie auf der Seite (Issue #940); Jahr, Stadtteil und Person
            # ordnen nur, der Feed sortiert nach Datum
            _anwendung, params, filter_, _zaehler = erkennung(
                dienst,
                params,
                body,
                timezone.localdate(),
                date_from=von,
                date_to=bis,
                scope={"body_id": str(body.pk), "body_ids": None},
                ausser=("jahr", "stadtteil", "person"),
                zaehlen=False,
            )
            von, bis = params.date_range(timezone.localdate())
        if params.committee and "organization_name" not in filter_:
            # Gewähltes Gremium (Facette) auch ohne Erkennung der Absicht, wie auf der Suchseite
            filter_["organization_name"] = params.committee
        if params.stand and not dienst.facetten_aktiv():
            filter_.pop("stand", None)  # vor der Umstellung trägt der Index keinen Stand
        elif params.stand:
            filter_["stand"] = list(params.stand)
        gruppen = dienst.search_grouped(
            params.query,
            body_id=str(body.pk) if body is not None else None,
            body_ids=None if body is not None else body_ids,
            page=1,
            page_size=VORGAENGE_HOECHSTENS,
            date_from=von,
            date_to=bis,
            sort="newest",
            kinds={"paper"},
            **filter_,
        )
        kennungen = [str(g["key"]) for g in gruppen["groups"] if g.get("kind") == "paper"]
    except Exception:  # Suchdienst nicht erreichbar: Datenbanksuche wie auf der Suchseite
        kennungen = None
    bereich = ris_selectors.public_papers([body] if body is not None else body_ids).only(*_VORGANG_FELDER)
    papers: list[OParlPaper] = []  # gewählte Facetten ohne Suchdienst: lieber nichts als ungefiltert
    if kennungen is None and not facetten_gewaehlt:
        treffer = ris_selectors.search_papers_in(bereich, params.query)
        if (von, bis) != gewaehlt:
            # Die Eingabe sucht ohne die Wörter eines erkannten Zeitraums (Suche Stufe 2): seine Grenzen hier auch
            if von:
                treffer = treffer.filter(date__gte=von)
            if bis:
                treffer = treffer.filter(date__lte=bis)
        papers = list(treffer[:VORGAENGE_HOECHSTENS])
    elif kennungen is not None:
        papers = list(bereich.filter(pk__in=kennungen))
    if params.paper_types:
        slug = (body.slug or "") if body is not None else ""
        papers = [p for p in papers if normalize_paper_type(p.paper_type, slug) in params.paper_types]
    return papers


@require_safe
def search_feed(request: HttpRequest) -> HttpResponse:
    """Feed einer Suche: Vorgänge unter den Treffern (neueste) und Ergebnisse ihrer Beratungen."""
    from django.conf import settings

    from ..services.search_filters import SearchQuery
    from .search import _searchable_body_ids

    params = SearchQuery.from_get(
        request.GET, portal=True, facetten=bool(getattr(settings, "INSIGHT_SEARCH_FACETTEN", False))
    )
    if len(params.query) < 2:
        raise Http404("Kein Suchbegriff")
    body = _kommune_des_feeds(request)
    abfrage = params.url(sort="relevance").lstrip("?")
    basis = _basis(body.pk if body is not None else None)

    def bauen() -> Feed:
        papers = _suchtreffer(params, body, _searchable_body_ids() if body is None else [])
        wo = f" in {body.get_display_name()}" if body is not None else ""
        adressen = ereignisse.Adressen(basis)
        kommune = urlencode({"kommune": str(body.pk) if body is not None else "alle"})
        return _feed(
            _adresse(basis, "search_feed", f"{abfrage}&{kommune}"),
            feeds.kennung("feed", "suche", body.pk if body is not None else "alle") + f"?{abfrage}",
            f"Suche „{params.query}“{wo}",
            f"Neue Vorgänge zur Suche „{params.query}“{wo} und Ergebnisse ihrer Beratungen.",
            adressen.seite("search", abfrage),
            ereignisse.vorgaenge_eintraege(papers, adressen, body_slug=(body.slug or "") if body else ""),
            body,
        )

    return feeds.antwort(
        request,
        f"suche|{body.pk if body is not None else 'alle'}|{abfrage}",
        bauen,
        basis=basis,
    )


@require_safe
def paper_feed(request: HttpRequest, pk: uuid.UUID) -> HttpResponse:
    """„Neues zu diesem Vorgang“: Vorlage, Dokumente, angesetzte Beratungen, Ergebnisse und Berichte der Verwaltung."""
    from ..services.vorgang_urheber import urheber_je_vorgang

    paper = ris_selectors.paper_by_id(pk)
    if paper is None:
        raise Http404("Vorgang nicht gefunden")
    if paper.withdrawn_by_publisher:
        return withdrawn_response(request, paper)
    basis = _basis(paper.body_id)

    def bauen() -> Feed:
        adressen = ereignisse.Adressen(basis)
        slug = paper.body.slug or ""
        vorlage = ereignisse.vorlage_eintrag(
            paper, adressen, body_slug=slug, urheber=urheber_je_vorgang([paper.pk]).get(paper.pk, [])
        )
        original = seite_im_ris(paper)
        if original:
            vorlage = replace(vorlage, original=original)
        zeichen = ereignisse.kennzeichen(paper, slug)
        return _feed(
            _adresse(basis, "paper_feed", pk=paper.pk),
            feeds.kennung("feed", "vorgang", paper.pk),
            f"{zeichen}: {ereignisse.betreff(paper)}" if ereignisse.betreff(paper) else zeichen,
            f"Neues zu diesem Vorgang in {paper.body.get_display_name()}: Dokumente, angesetzte Beratungen, "
            "Ergebnisse und Berichte der Verwaltung.",
            adressen.vorgang(paper.pk),
            [vorlage, *ereignisse.neues_zum_vorgang(paper, adressen, body_slug=slug)],
            paper.body,
        )

    return feeds.antwort(request, f"vorgang|{paper.pk}", bauen, basis=basis)


def kommende_sitzungen(gremium: OParlOrganization, jetzt: Any) -> QuerySet[OParlMeeting]:
    """Kommende Sitzungen eines Gremiums mit Zahl und erstem Bekanntwerden der öffentlichen Punkte."""
    return (
        ris_selectors.public_meetings_of_organizations([gremium], starts_from=jetzt, starts_until=jetzt + SITZUNGEN_BIS)
        .annotate(
            anzahl_tops=ris_selectors.public_agenda_item_count(),
            tops_seit=ris_selectors.first_public_agenda_item_created(),
        )
        .prefetch_related("organizations")
    )


@require_safe
def organization_feed(request: HttpRequest, pk: uuid.UUID) -> HttpResponse:
    """Feed eines Gremiums: kommende Sitzungen, Beschlüsse und – bei Fraktionen – ihre Anträge."""
    gremium = ris_selectors.organization_by_id(pk)
    if gremium is None:
        raise Http404("Gremium nicht gefunden")
    if gremium.withdrawn_by_publisher:
        return withdrawn_response(request, gremium)
    basis = _basis(gremium.body_id)

    def bauen() -> Feed:
        jetzt = timezone.now()
        adressen = ereignisse.Adressen(basis)
        body = gremium.body
        sitzungen = list(kommende_sitzungen(gremium, jetzt)[:30])
        punkte = ereignisse.beschluss_punkte(body, jetzt, seit=BESCHLUESSE_SEIT, gremium=gremium)
        antraege = list(
            ris_selectors.public_papers([body])
            .filter(
                pk__in=VorgangUrheber.objects.filter(body_id=body.pk, organisation_id=gremium.pk).values("paper_id")
            )
            .only(*_VORGANG_FELDER)
            .order_by("-date", "-oparl_created")[:VORGAENGE_HOECHSTENS]
        )
        return _feed(
            _adresse(basis, "organization_feed", pk=gremium.pk),
            feeds.kennung("feed", "gremium", gremium.pk),
            f"{gremium.name or 'Gremium'} – {body.get_display_name()}",
            "Kommende Sitzungen, veröffentlichte Tagesordnungen und Beschlüsse"
            + (" sowie Vorgänge der Fraktion." if antraege else "."),
            adressen.gremium(gremium.pk),
            [
                *ereignisse.sitzung_eintraege(sitzungen, adressen, jetzt),
                *ereignisse.beschluss_eintraege(punkte[: feeds.EINTRAEGE_HOECHSTENS], adressen),
                *ereignisse.vorgaenge_eintraege(antraege, adressen, body_slug=body.slug or ""),
            ],
            body,
        )

    return feeds.antwort(request, f"gremium|{gremium.pk}", bauen, basis=basis)


def _beschluss_auswahl(request: HttpRequest, body: OParlBody) -> tuple[OParlOrganization | None, str]:
    """Filter des Beschluss-Feeds: Gremium der Kommune (``?gremium=<uuid>``) und die bereinigte Abfrage."""
    roh = request.GET.get("gremium", "")
    if not roh:
        return None, ""
    try:
        kennung = uuid.UUID(roh)
    except ValueError:
        raise Http404("Gremium nicht gefunden") from None
    gremium = ris_selectors.public_organization([body], kennung)
    if gremium is None:
        raise Http404("Gremium nicht gefunden")
    return gremium, urlencode({"gremium": str(gremium.pk)})


@require_safe
def decision_feed(request: HttpRequest) -> HttpResponse:
    """Beschlüsse der Kommune (Tagesordnungspunkte mit Ergebnis), auf Wunsch eines Gremiums."""
    body = _kommune_des_feeds(request)
    if body is None:
        raise Http404("Keine Kommune gewählt")
    gremium, abfrage = _beschluss_auswahl(request, body)
    basis = _basis(body.pk)

    def bauen() -> Feed:
        adressen = ereignisse.Adressen(basis)
        punkte = ereignisse.beschluss_punkte(body, timezone.now(), seit=BESCHLUESSE_SEIT, gremium=gremium)
        wer = gremium.name if gremium is not None and gremium.name else body.get_display_name()
        return _feed(
            _adresse(
                basis,
                "decision_feed",
                _abfrage({"kommune": str(body.pk), "gremium": str(gremium.pk) if gremium else ""}),
            ),
            feeds.kennung("feed", "beschluesse", body.pk) + (f"?{abfrage}" if abfrage else ""),
            f"Beschlüsse – {wer}",
            f"Ergebnisse der Beratungen in {wer}, neueste zuerst.",
            adressen.gremium(gremium.pk) if gremium is not None else adressen.seite("decision_list"),
            ereignisse.beschluss_eintraege(punkte[: feeds.EINTRAEGE_HOECHSTENS], adressen),
            body,
        )

    return feeds.antwort(request, f"beschluesse|{body.pk}|{abfrage}", bauen, basis=basis)


# ---------------------------------------------------------------------------
# Kalenderdatei einer Sitzung
# ---------------------------------------------------------------------------


@require_safe
def meeting_ics(request: HttpRequest, pk: uuid.UUID) -> HttpResponse:
    """
    Kalenderdatei einer Sitzung („Termin speichern“). Dieselbe UID wie im Kalender-Abo (``calendar_feed``): Wer die
    Datei nach einer Änderung erneut öffnet, aktualisiert den Termin, statt einen zweiten anzulegen.
    """
    from apps.common.ical import build_ics_event

    from ..services.sitzung_kalender import hat_tagesordnung, ics_ereignis

    meeting = ris_selectors.meeting_with_organizations(pk)
    if meeting is None:
        raise Http404("Sitzung nicht gefunden")
    if meeting.withdrawn_by_publisher:
        return withdrawn_response(request, meeting)
    if meeting.start is None:
        raise Http404("Die Sitzung hat keinen Termin")
    ereignis = ics_ereignis(meeting, _basis(meeting.body_id), angekuendigt=not hat_tagesordnung(meeting))
    inhalt = build_ics_event(**ereignis)
    response = HttpResponse(inhalt, content_type="text/calendar; charset=utf-8")
    tag = timezone.localtime(meeting.start).strftime("%Y-%m-%d")
    response["Content-Disposition"] = f'attachment; filename="sitzung-{tag}.ics"'
    response["Cache-Control"] = "public, max-age=900"
    return response


# ---------------------------------------------------------------------------
# Anleitung „Abonnieren“
# ---------------------------------------------------------------------------


def _feed_der_anfrage(roh: str) -> dict[str, Any] | None:
    """
    Feed aus ``?feed=``: nur ein relativer Pfad zu einem Feed des Bürgerportals, sonst ``None``. Titel und Seite
    kommen aus dem Bestand, nie aus der Anfrage.
    """
    teile = urlsplit(roh)
    if teile.scheme or teile.netloc or not teile.path.startswith("/insight/"):
        return None
    try:
        treffer = resolve(teile.path)
    except Resolver404:
        return None
    if treffer.namespace != _NAMESPACE or treffer.url_name not in FEED_NAMEN:
        return None
    # Als Paare: Mehrfach gewählte Werte (``stand``, ``paper_type``) bleiben alle erhalten
    paare = parse_qsl(teile.query)[:20]
    abfrage = urlencode(paare)
    pfad = teile.path + (f"?{abfrage}" if abfrage else "")
    titel, seite = _titel_und_seite(str(treffer.url_name), treffer.kwargs, paare)
    if not titel:
        return None
    return {"url": _basis() + pfad, "pfad": pfad, "titel": titel, "seite": seite}


def _veroeffentlicht(body_id: Any) -> bool:
    """Die Kommune zeigt ihre Seiten (nicht abgeschaltet, nicht zurückgenommen; ein Archiv bleibt lesbar)."""
    from .. import publication

    stand = publication.body_state(body_id)
    return stand is None or not (stand.paused or stand.withdrawn)


def _titel_und_seite(name: str, kwargs: Mapping[str, Any], paare: list[tuple[str, str]]) -> tuple[str, str]:
    """
    Was abonniert wird (Satz für die Anleitung) und die Seite dazu; leer, wenn es das Ziel nicht gibt oder seine
    Kommune es nicht zeigt. Zurückgenommene Einträge (Session, Ö→NÖ) und Einträge abgeschalteter bzw. zurückgenommener
    Kommunen nennt die Anleitung nicht: Ihre Kennung steht in ``?feed=``, die Middleware sieht sie nicht
    (``publication.DETAIL_PAGES``). Titel stammen aus dem Bestand oder sind feste Sätze, nie Text der Anfrage.
    """
    if name == "paper_feed":
        paper = ris_selectors.not_withdrawn_paper(kwargs["pk"])
        if paper is None or not _veroeffentlicht(paper.body_id):
            return "", ""
        ueber = ereignisse.betreff(paper) or paper.reference or "diesem Vorgang"
        return f"Neues zu „{ueber}“", reverse(f"{_NAMESPACE}:paper_detail", kwargs={"pk": paper.pk})
    if name == "organization_feed":
        gremium = ris_selectors.not_withdrawn_organization(kwargs["pk"])
        if gremium is None or not _veroeffentlicht(gremium.body_id):
            return "", ""
        return f"Neues aus „{gremium.name or 'Gremium'}“", reverse(
            f"{_NAMESPACE}:organization_detail", kwargs={"pk": gremium.pk}
        )
    if name in ("portal_district_feed", "portal_topic_feed"):
        return _auswahl_titel_und_seite(name, kwargs)
    if not _veroeffentlicht(dict(paare).get("kommune")):
        return "", ""
    ohne_kommune = [(k, v) for k, v in paare if k != "kommune"]
    if name == "search_feed":
        return "Neue Treffer dieser Suche", reverse(f"{_NAMESPACE}:search") + "?" + urlencode(ohne_kommune)
    if name == "decision_feed":
        return "Neue Beschlüsse", reverse(f"{_NAMESPACE}:decision_list")
    abfrage = _abfrage(vorgangsfilter(dict(ohne_kommune)))
    return "Neue Vorgänge dieser Auswahl", reverse(f"{_NAMESPACE}:paper_list") + (f"?{abfrage}" if abfrage else "")


def _auswahl_titel_und_seite(name: str, kwargs: Mapping[str, Any]) -> tuple[str, str]:
    """Name und Seite des Stadtteils oder Themas zu seinem Feed; leer ohne dieses Ziel oder ohne seine Kommune."""
    from .. import portal
    from ..services import stadtteilseiten, themenseiten

    body = portal.resolve_body(kwargs["slug"])
    if body is None or not _veroeffentlicht(body.pk):
        return "", ""
    if name == "portal_topic_feed":
        ziel, verweise, titel, seite = kwargs["thema"], themenseiten.verweise(body), "Neues zu {}", "portal_topic"
    else:
        ziel, verweise = kwargs["stadtteil"], stadtteilseiten.verweise(body)
        titel, seite = "Neues aus {}", "portal_district"
    verweis = next((v for v in verweise if v.slug == ziel), None)
    if verweis is None:
        return "", ""
    return titel.format(verweis.name), reverse(f"{_NAMESPACE}:{seite}", kwargs=dict(kwargs))


@require_safe
def feed_hilfe(request: HttpRequest) -> HttpResponse:
    """Anleitung „Abonnieren“: Feed-Adresse zum Kopieren, drei Schritte, Weg zurück."""
    from ..seo import get_page_seo
    from ..services.indexierung import NOINDEX_FOLLOW

    feed = _feed_der_anfrage(request.GET.get("feed", ""))
    seo = get_page_seo(
        request,
        title="Abonnieren",
        description="Neues aus dem Ratsinformationssystem im Feed-Reader erhalten, ohne Konto und ohne E-Mail-Adresse.",
        robots=NOINDEX_FOLLOW,
    ).to_dict()
    response = render(request, "pages/feed_hilfe.html", {"feed": feed, "seo": seo})
    response["X-Robots-Tag"] = "noindex"
    return response
