# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Suchseite (Konzept Insight-Suche, P0.8/P0.9): Parameter, Reiter, Filter, Ortsband – für Bürgerportal und Work.

Es gibt **einen** Kontextaufbau (``build_context``) und **eine** Parameterklasse (``search_filters.SearchQuery``) für
beide Suchseiten (Issue #853). Was Work zusätzlich hat, steckt in den Parametern (Gremium, Art als Originalwert,
Kommune, eigener Zeitraum) und in den Angaben ``links`` (Adressen der Treffer in Work), ``boost`` (Bezug der Fraktion)
und ``custom_period`` (Option „Eigener Zeitraum“); ohne sie fragt die Seite den Suchdienst wie das Bürgerportal.
Alte Links mit ``type=paper`` gelten weiter. Die Seite fragt Elasticsearch einmal für Liste, Zahl und alle Reiter
(``search_grouped`` mit Gewichten je Reiter) und einmal für die Zähler der Filter.

Suche Stufe 2 (Issue #940): Mit ``INSIGHT_SEARCH_FACETTEN`` und der Abbildung 3 hinter ``papers`` (``facetten_aktiv``
des Suchdienstes) kommen die Facetten „Stand“ (Bürgerportal und Work) und „Gremium“ (Bürgerportal; Work hat seine
Auswahl) mit Zählern dazu, eine weitere Abfrage. Vorher bleibt ein Stand in der Adresse ohne Wirkung.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import date
from typing import TYPE_CHECKING, Any, Final

from django.utils.text import slugify

from hub.ris.vorlagennummer import RANG_GENAU, nummer_in_text, sieht_wie_nummer_aus

from . import search_frage
from .search_absicht import hat_artwort
from .search_arten import klasse_der_art, klassen
from .search_filters import PERIOD_CUSTOM, PERIODS, SORTS, STAENDE, SearchQuery
from .search_presentation import Links, count_sentence, german_date, normalize_paper_type, present_groups

if TYPE_CHECKING:
    from insight_core.models import OParlBody

    from .search_absicht import Anwendung

#: Reiter: Parameterwert, Beschriftung, Gewichte der Rangfusion, Arten der Gruppen (``None`` = alle)
TABS: Final[tuple[tuple[str, str, dict[str, float], set[str] | None], ...]] = (
    ("", "Alle", {"papers": 1.0, "files": 0.9, "meetings": 0.6}, None),
    ("papers", "Vorgänge", {"papers": 1.0, "files": 0.9}, {"paper"}),
    ("meetings", "Sitzungen", {"meetings": 1.0, "files": 0.9}, {"meeting"}),
    ("files", "Dokumente", {"files": 1.0}, None),
    ("persons", "Personen", {"persons": 1.0}, {"person"}),
    ("organizations", "Gremien", {"organizations": 1.0}, {"organization"}),
)
#: Reiter, auf die Gremium und Art als Originalwert nicht wirken (Personen, Gremien)
_WITHOUT_DOCUMENT_FILTERS: Final = ("persons", "organizations")
PAGE_SIZE: Final = 20
#: Gremien in der Facette (die häufigsten unter den Treffern; ein gewähltes steht immer dabei)
GREMIEN_SICHTBAR: Final = 10
_STAND_LABEL: Final = dict(STAENDE)

#: Früherer Name der Parameter des Bürgerportals; seit Issue #853 dieselbe Klasse wie in Work
SearchParams = SearchQuery


def papers_of_types(
    labels: list[str], body_slug: str, raw: tuple[str, ...] | list[str] = ()
) -> Callable[[set[str]], set[str]]:
    """Filter für Dateien: Vorgänge, deren normalisierte Art gewählt ist (eine Datenbankabfrage je Suche).

    ``raw`` schränkt zusätzlich auf Originalwerte ein (Filter ``art`` in Work, Issue #853); leer heißt ohne.
    """
    passt = art_passt(labels, body_slug, raw)

    def erlaubt(paper_ids: set[str]) -> set[str]:
        import uuid

        from insight_core.models import OParlPaper

        kennungen = []
        for pid in paper_ids:
            try:
                kennungen.append(uuid.UUID(pid))
            except ValueError:
                continue
        rows = OParlPaper.objects.filter(pk__in=kennungen).values_list("pk", "paper_type")
        return {str(pk) for pk, art in rows if passt(art)}

    return erlaubt


def art_passt(
    labels: list[str] | tuple[str, ...], body_slug: str, raw: tuple[str, ...] | list[str] = ()
) -> Callable[[str | None], bool]:
    """Passt ein Originalwert der Art zu den gewählten Arten (zusammengefasst, ``gleiche_art``) und zum Filter ``art``
    aus Work (``raw``, Originalwerte; leer heißt ohne)?"""
    originale = set(raw)

    def passt(art: str | None) -> bool:
        label = normalize_paper_type(art, body_slug)
        if labels and not any(gleiche_art(gewaehlt, label) for gewaehlt in labels):
            return False
        return not originale or (art or "") in originale

    return passt


def gleiche_art(label: str, andere: str) -> bool:
    """Meinen zwei Bezeichnungen der Art dasselbe? Gleich oder dieselbe Anfrage (``search_arten``): „Große Anfragen“
    der Vorgänge und „Große Anfrage“ der Unterlagen ohne Vorgang sind eine Art."""
    if label == andere:
        return True
    klasse = klasse_der_art(label)
    return bool(klasse) and klasse == klasse_der_art(andere)


def raw_types(params: SearchQuery, raw_by_label: Mapping[str, list[str]]) -> list[str] | None:
    """Arten als Originalwerte für den Suchdienst: zusammengefasste Arten und der Filter ``art`` aus Work zugleich."""
    raws: list[str] | None = None
    if params.paper_types:
        gewaehlt = [
            raw
            for label, originale in raw_by_label.items()
            if any(gleiche_art(art, label) for art in params.paper_types)
            for raw in originale
        ]
        raws = list(dict.fromkeys(gewaehlt)) or ["∅"]
    if params.paper_type:
        raws = [params.paper_type] if raws is None else ([r for r in raws if r == params.paper_type] or ["∅"])
    return raws


def build_context(
    service: Any,
    params: SearchQuery,
    body: OParlBody | None,
    body_ids: list[str] | None,
    today: date,
    *,
    links: Links | None = None,
    boost: Any = None,
    custom_period: bool = False,
    absicht: bool = False,
    absicht_body: OParlBody | None = None,
    hybrid: bool | None = None,
) -> dict[str, Any]:
    """
    Alles, was Seite und Austausch per HTMX brauchen: Liste, Zahl, Reiter, Filter, Ortsband.

    Args:
        body: gewählte Kommune (Bürgerportal) oder ``None`` für eine Suche über ``body_ids``
        links: Adressen der Treffer (Standard: Seiten des Bürgerportals; Work übergibt seine RIS-Seiten)
        boost: Gewichtung nach Bezug (``search_ranking.RelationBoost``, Work); nur Faktoren, keine Filter
        custom_period: Option „Eigener Zeitraum“ (``von``/``bis``) im Zeitraum-Filter anbieten (Work)
        absicht: Gremium, Art, Jahr und Stadtteil aus der Eingabe erkennen (Bürgerportal, Issue #940,
            ``search_absicht``); sichtbar über der Liste, jede Erkennung einzeln abwählbar
        absicht_body: Kommune nur für die Erkennung, wenn ``body`` fehlt (Work sucht über ``body_ids``, Issue #1823);
            Bereich der Suche und Ortsband bleiben bei ``body``
        hybrid: Vorgabe für die Treffer nach Bedeutung (Vorschau eines Kommunenportals); ``None`` folgt den Schaltern
    """
    from .search_places import area_band, areas_enabled, detect_area, detect_place, place_band

    slug = (body.slug or "") if body is not None else ""
    body_id = str(body.pk) if body is not None else None
    facetten = facetten_aktiv(service)
    if params.stand and not facetten:
        params = replace(params, stand=[])  # vor der Umstellung trägt der Index keinen Stand
    date_from, date_to = params.date_range(today)
    # Bereich der Suche (gilt auch für „ohne Filter“) und Filter, die nur Work kennt; ohne Work-Angaben dieselben
    # Aufrufe wie im Bürgerportal
    scope: dict[str, Any] = {"body_id": body_id, "body_ids": body_ids if body is None else None}
    # Erkennung aus der Eingabe: ``suche`` fragt den Suchdienst (Eingabe ohne die Wörter erkannter Filter, dazu die
    # Filter), Adressen bauen weiter auf ``params`` auf. Zähler ohne Bezug: Er ordnet nur um, die Zahlen bleiben
    # dieselben wie im Bürgerportal
    erkennen = (body or absicht_body) if absicht else None
    anwendung, suche, filters, facets = erkennung(
        service, params, erkennen, today, date_from=date_from, date_to=date_to, scope=scope
    )
    if anwendung is not None and anwendung.zeitraum:
        date_from, date_to = suche.date_range(today)
    boost = _mit_gewichtung(boost, anwendung.gewichtung if anwendung is not None else None)
    if boost is not None and boost.place_names and areas_enabled() and abbildung_neu(service):
        # „Stadtteil zuerst“ auch über Orte in seiner Fläche (Feld ``orte``, Ortsband über Flächen)
        boost = replace(boost, place_orte=True)
    if boost is not None:
        scope["boost"] = boost
    art_counts, raw_by_label = art_zaehler(facets, slug, suche.paper_types)
    arten = sorted(art_counts.items(), key=lambda item: -item[1])[:12]

    tab = next(t for t in TABS if t[0] == params.result_type)
    kinds = tab[3]
    weights = tab[2]
    by_type = bool(suche.paper_types or suche.paper_type)
    file_arten = arten_ohne_vorgang(suche)
    if by_type:
        # „Art“ tragen Vorgänge und Unterlagen ohne Vorgang mit abgeleiteter Art (Anfragen nur als
        # Tagesordnungspunkt, ``search_arten``); diese stehen unter ihrer Sitzung. Sitzungen selbst tragen keine Art:
        # Sie zählen nur noch, ohne eigene Gruppe
        erlaubt = {"paper", "meeting", "file"} if file_arten else {"paper"}
        kinds = erlaubt if kinds is None else kinds & erlaubt
        if file_arten and weights.get("meetings"):
            weights = {**weights, "meetings": 0.0}
    if (suche.committee or suche.paper_type) and params.result_type not in _WITHOUT_DOCUMENT_FILTERS:
        # Gremium und Art als Originalwert wirken nur auf Vorgänge, Sitzungen und Dokumente
        filters["index_names"] = ["papers", "meetings", "files"]
    if suche.stand:
        # Einen Stand tragen Vorgänge und ihre Dokumente (unter dem Vorgang gruppiert)
        kinds = {"paper"} if kinds is None else kinds & {"paper"}
        if params.result_type not in _WITHOUT_DOCUMENT_FILTERS:
            filters["index_names"] = ["papers", "files"]
    grouped = service.search_grouped(
        suche.query,
        page=params.page,
        page_size=PAGE_SIZE,
        date_from=date_from,
        date_to=date_to,
        paper_type=raw_types(suche, raw_by_label),
        sort=params.sort,
        weights=weights,
        kinds=kinds,
        file_paper_filter=papers_of_types(suche.paper_types, slug, raw=[suche.paper_type] if suche.paper_type else [])
        if by_type
        else None,
        file_arten=file_arten if by_type else None,
        hybrid=hybrid,
        **scope,
        **filters,
    )
    # Vorlagennummer: passende Vorgänge aus der Datenbank oben anheften, dieselben aus dem Suchdienst entfallen. Nicht
    # mit erkannten Filtern („Anträge V/0591/2026“): Die angeheftete Vorlage könnte eine andere Art haben
    erkannte_filter = anwendung is not None and anwendung.filtert
    angeheftet = [] if erkannte_filter else nummerntreffer(params, body, body_ids)
    roh: list[dict[str, Any]] = grouped["groups"]
    counts: Mapping[str, Any] = grouped["counts"]
    if angeheftet:
        kennungen = {g["key"] for g in angeheftet}
        roh = (angeheftet if params.page == 1 else []) + [g for g in roh if _paper_id(g) not in kennungen]
        counts = {**counts, "vorgaenge": max(int(counts.get("vorgaenge") or 0), len(angeheftet))}
    totals: Mapping[str, int] = grouped["totals_by_index"]
    # Ohne eigene Adressen ist es das Bürgerportal: dort ohne Hausnummern bei Privatanschriften (Issue #1269)
    groups = present_groups(roh, slug, links=links, oeffentlich=links is None)
    for gruppe, treffer in zip(roh, groups, strict=True):
        if gruppe.get("nummer_rang"):
            treffer["nummer_passt"] = gruppe["nummer_rang"] <= RANG_GENAU

    tab_counts = {
        "": int(counts.get("vorgaenge", 0)) + int(counts.get("unterlagen", 0)) + int(counts.get("meetings", 0)),
        "papers": int(counts.get("vorgaenge", 0)),
        "meetings": int(totals.get("meetings", 0)),
        "files": int(totals.get("files", 0)),
        "persons": int(totals.get("persons", 0)),
        "organizations": int(totals.get("organizations", 0)),
    }
    tabs = [
        {
            "key": key,
            "label": label,
            "count": format_count(tab_counts[key]),
            "url": params.url(result_type=key),
            "active": key == params.result_type,
        }
        for key, label, _weights, _kinds in TABS
        if key == "" or key == params.result_type or tab_counts[key]
    ]

    band = None
    ort_name = ""
    # Von einer Frage nur die Suchwörter (Issue #2022): Mit ihnen sucht der Suchdienst, sie nennen auch den Ort
    frage = search_frage.zerlegen(suche.query)
    ortstext = frage.kern if frage else params.query
    if params.page == 1 and params.ort and body is not None and params.query and not params.has_filters:
        place = detect_place(body, ortstext)
        if place is not None:
            band = place_band(body, place, params.query)
            ort_name = place.name
        elif areas_enabled() and abbildung_neu(service):
            # Ortsband über Flächen (Issue #940): nur mit dem Feld ``orte`` der Abbildung 3
            gebiet = detect_area(body, ortstext)
            if gebiet is not None:
                band = area_band(body, gebiet, service)
                ort_name = gebiet.name if band is not None else ""

    context: dict[str, Any] = {
        "params": params,
        "query": params.query,
        "gesucht_nach": frage.kern if frage else "",
        # Leerzustand: „Die Vorlage … liegt uns noch nicht vor.“ (Issue #1102)
        "nummer_gesucht": nummer_im_leerzustand(params),
        "groups": groups,
        "count_sentence": count_sentence(counts),
        "similar_spelling": grouped["similar_spelling"],
        "has_more": grouped["has_more"],
        "page": params.page,
        "next_url": params.url(page=params.page + 1),
        "tabs": tabs,
        "art_options": art_options(params, arten),
        "period_options": period_options(
            params,
            ohne_leere_zaehler(zeitraum_zaehler(facets, suche, slug, file_arten), tab_counts[""]),
            custom=custom_period,
        ),
        "sort_options": [{"value": v, "label": label, "checked": v == params.sort} for v, label in SORTS],
        "active_filters": active_filters(params, ohne_art=erkennen is not None and hat_artwort(params.query)),
        "place_band": band,
        "place_name": ort_name,
        "word_only_url": params.url(ort=False) if band else "",
        "place_url": params.url(ort=True) if not params.ort else "",
        # Aus der Eingabe erkannt (Issue #940): Bezeichnung, Adresse ohne diese Erkennung, Aktion des Links
        "erkannt": anwendung.hinweise if anwendung is not None else [],
        "stand_options": [],
        "gremium_facette": [],
    }
    if facetten:
        stufe2 = service.facetten(
            suche.query,
            date_from=date_from,
            date_to=date_to,
            paper_type=raw_types(suche, raw_by_label),
            organization_name=suche.committee or None,
            stand=suche.stand or None,
            body_id=scope["body_id"],
            body_ids=scope["body_ids"],
        )
        context["stand_options"] = stand_options(params, stufe2.get("stand") or {})
        # Work wählt das Gremium in seiner eigenen Auswahl (alle Gremien der Kommunen)
        context["gremium_facette"] = gremium_facette(params, stufe2.get("gremien") or {}) if links is None else []
    gewaehlte_filter = replace(params, body_filter="").has_filters
    if not groups and (gewaehlte_filter or erkannte_filter):
        # „Ohne Filter“: ohne Filter des Inhalts, im selben Bereich (gewählte Kommune bleibt); erkannte Filter auch
        # ab, ihre Wörter suchen wieder mit
        ohne = service.search_grouped(
            params.query, page=1, page_size=1, weights=tab[2], kinds=tab[3], hybrid=hybrid, **scope
        )
        context["without_filters_count"] = count_sentence(ohne["counts"])
        zeitraum = ["zeitraum"] if anwendung is not None and anwendung.zeitraum else []
        abgewaehlt = [*params.ohne, "gremium", "art", *zeitraum] if erkannte_filter else params.ohne
        context["without_filters_url"] = replace(params.without_filters(), ohne=abgewaehlt).url()
        context["without_filters_erkannt"] = not gewaehlte_filter
    return context


def erkennung(
    service: Any,
    params: SearchQuery,
    body: OParlBody | None,
    today: date,
    *,
    date_from: str | None,
    date_to: str | None,
    scope: Mapping[str, Any],
    ausser: tuple[str, ...] = (),
    zaehlen: bool = True,
) -> tuple[Anwendung | None, SearchQuery, dict[str, Any], dict[str, Any]]:
    """
    Absicht der Eingabe anwenden (Issue #940) und die Zähler der Filter dazu: (Anwendung, wirksame Parameter, Filter
    für den Suchdienst, Zähler). Ohne Kommune (``body=None``) nichts erkennen.

    Erkannte Filter, unter deren Treffern kein Vorgang ist (Gremium ohne Vorgang, Art, die nicht vorkommt), nimmt sie
    zurück; ihre Wörter suchen dann wieder mit. Fehler der Erkennung (Datenbank, Cache) lassen die Suche ohne Erkennung
    weiterlaufen. Für Suchseite und Feed der Suche; ``zaehlen=False`` (Feed) fragt die Zähler nur, wenn ein Filter zu
    prüfen ist.
    """
    weg = list(ausser)
    for _versuch in range(3):
        anwendung = _anwenden(params, body, today, weg) if body is not None else None
        suche = anwendung.params if anwendung is not None else params
        filters: dict[str, Any] = {"organization_name": suche.committee} if suche.committee else {}
        if suche.stand:
            filters["stand"] = list(suche.stand)
        if not zaehlen and (anwendung is None or not anwendung.filtert):
            return anwendung, suche, filters, {"paper_types": {}, "periods": {}}
        # Ein erkannter Zeitraum (Suche Stufe 2) gilt auch für die Zähler
        von, bis = suche.date_range(today) if anwendung is not None and anwendung.zeitraum else (date_from, date_to)
        facets = service.facet_counts(suche.query, date_from=von, date_to=bis, **scope, **filters)
        if anwendung is None:
            break
        if anwendung.gremium and not _vorgaenge_da(facets):
            weg.append("gremium")
        elif anwendung.art and not _art_kommt_vor(anwendung.art, facets, (body.slug or "") if body else ""):
            weg.append("art")
        else:
            break
    return anwendung, suche, filters, facets


def abbildung_neu(service: Any) -> bool:
    """Liegt hinter ``papers`` die Abbildung 3 (Felder ``orte``, ``stand`` …)? Im Zweifel nein."""
    from insight_search.indices import ABBILDUNG_NEU

    from .search_service import abbildung_der_suche

    client = getattr(service, "client", None)
    if client is None:
        return False
    try:
        return abbildung_der_suche(client) >= ABBILDUNG_NEU
    except Exception:  # das Ortsband über Flächen ist eine Zugabe
        return False


def facetten_aktiv(service: Any) -> bool:
    """Bietet der Suchdienst die Facetten der Suche Stufe 2 an (Schalter und Abbildung 3)? Im Zweifel nein."""
    pruefen = getattr(service, "facetten_aktiv", None)
    try:
        return bool(pruefen()) if callable(pruefen) else False
    except Exception:  # Facetten sind eine Zugabe
        return False


def stand_options(params: SearchQuery, counts: Mapping[str, int]) -> list[dict[str, Any]]:
    """Optionen der Facette „Stand“ (mehrfach): Stände mit Treffern und die gewählten, in fester Reihenfolge."""
    return [
        {
            "value": wert,
            "label": label,
            "kennung": wert,
            "count": format_count(counts.get(wert, 0)),
            "checked": wert in params.stand,
            "url": params.url(
                stand=[s for s in params.stand if s != wert] if wert in params.stand else [*params.stand, wert]
            ),
        }
        for wert, label in STAENDE
        if counts.get(wert) or wert in params.stand
    ]


def gremium_facette(params: SearchQuery, counts: Mapping[str, int]) -> list[dict[str, Any]]:
    """Optionen der Facette „Gremium“ (eine Auswahl): „Alle Gremien“, dann die häufigsten (``GREMIEN_SICHTBAR``) und
    ein gewähltes, auch wenn es nicht darunter ist. Ohne Gremium unter den Treffern keine Facette."""
    if not counts and not params.committee:
        return []
    namen = sorted(counts, key=lambda name: (-counts[name], name))[:GREMIEN_SICHTBAR]
    if params.committee and params.committee not in namen:
        namen.insert(0, params.committee)
    return [
        {
            "value": "",
            "label": "Alle Gremien",
            "count": None,
            "checked": not params.committee,
            "url": params.url(committee=""),
        },
        *(
            {
                "value": name,
                "label": name,
                "kennung": slugify(name) or "gremium",
                "count": format_count(counts.get(name, 0)),
                "checked": name == params.committee,
                "url": params.url(committee=name),
            }
            for name in namen
        ),
    ]


def _anwenden(params: SearchQuery, body: OParlBody, today: date, ausser: list[str]) -> Anwendung | None:
    from .search_absicht import anwenden

    try:
        return anwenden(params, body, today, ausser=ausser)
    except Exception as fehler:  # Erkennung ist eine Zugabe: ohne sie bleibt die Suche wie bisher
        import logging

        logging.getLogger(__name__).warning(f"Suche ohne Erkennung der Eingabe: {fehler}")
        return None


def _vorgaenge_da(facets: Mapping[str, Any]) -> bool:
    """Zählen die Filterzähler Vorgänge unter den Treffern? (Art oder Zeitraum, je nachdem, was die Vorgänge tragen)"""
    periods = facets.get("periods") or {}
    return any(facets.get("paper_types", {}).values()) or bool(periods.get("5y") or periods.get("older"))


def _art_kommt_vor(art: str, facets: Mapping[str, Any], slug: str) -> bool:
    """Kommt die Art (zusammengefasst) unter den Vorgängen der Treffer oder den Unterlagen ohne Vorgang vor?"""
    if any((normalize_paper_type(raw, slug) or raw) == art for raw, n in facets["paper_types"].items() if n):
        return True
    return any(n and gleiche_art(art, abgeleitet) for abgeleitet, n in (facets.get("arten_ohne_vorgang") or {}).items())


def art_zaehler(
    facets: Mapping[str, Any], slug: str, gewaehlt: list[str] | tuple[str, ...] = ()
) -> tuple[dict[str, int], dict[str, list[str]]]:
    """Zahlen je Art (zusammengefasst) und Originalwerte je Art aus den Filterzählern.

    Arten derselben Anfrageklasse (``search_arten``: „Große Anfragen“ der Vorgänge, „Große Anfrage“ der Unterlagen
    ohne Vorgang) stehen unter einer Bezeichnung: zuerst einer gewählten, dann der häufigsten der Vorgänge (im
    gewählten Zeitraum, sonst in irgendeinem), sonst der eigenen. So bleibt eine gewählte Art angehakt und zählt alles,
    was sie findet, auch wenn im Zeitraum nur Unterlagen ohne Vorgang sie tragen.
    """
    je_label: dict[str, int] = {}
    originale: dict[str, list[str]] = {}
    for raw, n in facets["paper_types"].items():
        label = normalize_paper_type(raw, slug) or raw
        je_label[label] = je_label.get(label, 0) + n
        originale.setdefault(label, []).append(raw)
    bekannt = [
        *gewaehlt,
        *sorted(je_label, key=lambda label: -je_label[label]),
        *(
            normalize_paper_type(raw, slug) or raw
            for je in (facets.get("periods_by_type") or {}).values()
            for raw in je
        ),
    ]

    def bezeichnung(art: str) -> str:
        klasse = klasse_der_art(art)
        return next((b for b in bekannt if klasse_der_art(b) == klasse), art) if klasse else art

    art_counts: dict[str, int] = {}
    raw_by_label: dict[str, list[str]] = {}
    for label, n in je_label.items():
        ziel = bezeichnung(label)
        art_counts[ziel] = art_counts.get(ziel, 0) + n
        raw_by_label.setdefault(ziel, []).extend(originale[label])
    for art, n in (facets.get("arten_ohne_vorgang") or {}).items():
        ziel = bezeichnung(art)
        art_counts[ziel] = art_counts.get(ziel, 0) + n
    return art_counts, raw_by_label


def arten_ohne_vorgang(params: SearchQuery) -> set[str]:
    """Abgeleitete Arten der Unterlagen ohne Vorgang (``search_arten``), die der Filter „Art“ mit erfasst."""
    arten = klassen(params.paper_types)
    if params.paper_type:
        aus_work = klassen([params.paper_type])
        arten = arten & aus_work if params.paper_types else aus_work
    return arten


def zeitraum_zaehler(facets: Mapping[str, Any], params: SearchQuery, slug: str, file_arten: set[str]) -> dict[str, int]:
    """Zahlen des Filters „Zeitraum“: ohne Art die Vorgänge, mit Art die Vorgänge dieser Art und die Unterlagen ohne
    Vorgang mit dieser abgeleiteten Art (je Tagesordnungspunkt)."""
    je_art: Mapping[str, Mapping[str, int]] | None = facets.get("periods_by_type")
    if not (params.paper_types or params.paper_type) or je_art is None:
        return dict(facets.get("periods") or {})
    passt = art_passt(params.paper_types, slug, [params.paper_type] if params.paper_type else [])
    zaehler = {zeitraum: sum(n for raw, n in arten.items() if passt(raw)) for zeitraum, arten in je_art.items()}
    for zeitraum, arten in (facets.get("perioden_ohne_vorgang") or {}).items():
        zaehler[zeitraum] = zaehler.get(zeitraum, 0) + sum(n for art, n in arten.items() if art in file_arten)
    return zaehler


def ohne_leere_zaehler(zaehler: dict[str, int], treffer: int) -> dict[str, int]:
    """Keine Zahlen, wenn alle 0 wären, obwohl die Liste Vorgänge, Unterlagen oder Sitzungen zeigt (Issue #2022).

    Gezählt werden Treffer im Vorgang selbst. Steht der Begriff nur in den Dokumenten, wären alle Zeiträume 0; der
    Filter fände aber etwas.
    """
    return {} if treffer and not any(zaehler.values()) else zaehler


def _mit_gewichtung(boost: Any, gewichtung: Any) -> Any:
    """Bezug aus Work und Gewichtung aus der Eingabe zusammen (``search_ranking.RelationBoost``)."""
    if gewichtung is None:
        return boost
    if boost is None:
        return gewichtung
    return replace(
        boost,
        year=gewichtung.year,
        year_factor=gewichtung.year_factor,
        place_names=gewichtung.place_names,
        place_committees=gewichtung.place_committees,
        place_factor=gewichtung.place_factor,
        person_names=gewichtung.person_names,
        person_factor=gewichtung.person_factor,
    )


#: Höchstens so viele Vorgänge mit passender Vorlagennummer stehen über den Treffern des Suchdienstes
NUMMERNTREFFER: Final = 10


def nummer_im_leerzustand(params: SearchQuery) -> str:
    """
    Nummer für den Leerzustand „Die Vorlage … liegt uns noch nicht vor.“ (Issue #1102), sonst leer.

    Nur auf den Reitern „Alle“ und „Vorgänge“ und ohne Filter des Inhalts, wie ``nummerntreffer``: Auf anderen Reitern
    oder mit Filtern fehlt die Vorlage dort nur, ob es sie gibt, sagt der leere Reiter nicht.
    """
    if not sieht_wie_nummer_aus(params.query) or params.result_type not in ("", "papers"):
        return ""
    if replace(params, body_filter="").has_filters:
        return ""
    return params.query


def nummerntreffer(params: SearchQuery, body: OParlBody | None, body_ids: list[str] | None) -> list[dict[str, Any]]:
    """
    Vorgänge, deren Nummer zur Eingabe passt, aus der Datenbank (Issue #1102), im Format der Gruppen des Suchdienstes.

    Der Suchdienst findet Vorlagennummern nur in der gespeicherten Schreibweise; die Datenbank vergleicht den
    Schlüssel (``hub.ris.vorlagennummer``) in der gewählten Kommune bzw. denselben Kommunen wie die Suche. Nur auf den
    Reitern „Alle“ und „Vorgänge“ und ohne Filter des Inhalts (sonst stünde oben, was die Filter ausschließen). Eine
    Abfrage, nur wenn die Eingabe eine Nummer ist oder enthält („V/0591/2026 Kosten“, ``nummer_in_text``, #1823).
    """
    nummer = nummer_in_text(params.query)
    if not nummer or params.result_type not in ("", "papers"):
        return []
    if replace(params, body_filter="").has_filters:
        return []
    from hub.ris import selectors as ris

    bereich: list[Any] = [body.pk] if body is not None else list(body_ids or [])
    if not bereich:
        return []
    return [
        {
            "kind": "paper",
            "key": str(paper.pk),
            "nummer_rang": getattr(paper, "nummer_rang", None),
            "paper": {
                "id": str(paper.pk),
                "name": paper.name,
                "reference": paper.reference,
                "paper_type": paper.paper_type,
                "date": paper.date.isoformat() if paper.date else None,
            },
            "others": [],
        }
        for paper in ris.public_papers_by_number(bereich, nummer, limit=NUMMERNTREFFER)
    ]


def _paper_id(gruppe: Mapping[str, Any]) -> str:
    return str((gruppe.get("paper") or {}).get("id") or "")


def period_options(params: SearchQuery, counts: Mapping[str, int], *, custom: bool = False) -> list[dict[str, Any]]:
    """Optionen des Zeitraums: „Beliebig“, die Voreinstellungen und auf Wunsch „Eigener Zeitraum“ (Work)."""
    options: list[dict[str, Any]] = [
        {
            "value": "",
            "label": "Beliebig",
            "count": None,
            "checked": not params.period,
            "url": params.url(period=""),
        },
        *(
            {
                "value": value,
                "label": label,
                "count": format_count(counts.get(value)),
                "checked": value == params.period,
                "url": params.url(period=value),
            }
            for value, label, _von, _bis in PERIODS
        ),
    ]
    if custom:
        options.append(
            {
                "value": PERIOD_CUSTOM,
                "label": "Eigener Zeitraum",
                "count": None,
                "checked": params.period == PERIOD_CUSTOM,
                "url": params.url(period=PERIOD_CUSTOM),
            }
        )
    return options


def art_options(params: SearchQuery, arten: list[tuple[str, int]]) -> list[dict[str, Any]]:
    """Optionen des Filters „Art“ aus (Bezeichnung, Zahl), in dieser Reihenfolge (Suchseite; Work auch ohne
    Suchbegriff aus der Datenbank, Issue #1823)."""
    return [
        {
            "value": label,
            "kennung": kennung,
            "count": format_count(n),
            # Nur selbst gewählte Arten: Ein angehaktes Kästchen ginge mit dem Formular mit und machte aus der
            # Erkennung einen festen Filter (die erkannte Art steht über der Liste)
            "checked": label in params.paper_types,
            "url": _art_url(params, label),
        }
        for (label, n), kennung in zip(arten, option_ids([label for label, _n in arten]), strict=True)
    ]


def _art_url(params: SearchQuery, label: str) -> str:
    """Adresse, die eine Art in der Filterspalte wählt bzw. wieder abwählt (offene Liste ab 2xl, Issue #841)."""
    if label in params.paper_types:
        return params.url(paper_types=[a for a in params.paper_types if a != label])
    return params.url(paper_types=[*params.paper_types, label])


def option_ids(werte: list[str]) -> list[str]:
    """Feste, eindeutige Kurzform je Art für die id der Option in der Filterspalte (Issue #841).

    HTMX setzt den Tastaturfokus nach dem Austausch über die id zurück; die Kurzform hängt daher nur am Wert. Werte,
    die gleich gekürzt würden („Ergänzung“, „Erganzung“), bekommen eine laufende Nummer, damit keine id doppelt ist.
    """
    vergeben: set[str] = set()
    kennungen: list[str] = []
    for wert in werte:
        basis = slugify(wert) or "art"
        kennung, nummer = basis, 2
        while kennung in vergeben:
            kennung, nummer = f"{basis}-{nummer}", nummer + 1
        vergeben.add(kennung)
        kennungen.append(kennung)
    return kennungen


def format_count(value: int | None) -> str | None:
    """Zahl mit Tausenderpunkt („17.639“); ``None`` bleibt ohne Zähler."""
    return None if value is None else f"{int(value):,}".replace(",", ".")


def active_filters(params: SearchQuery, *, ohne_art: bool = False) -> list[dict[str, str]]:
    """Gewählte Filter mit der Adresse, die sie wieder entfernt (Zeitraum, Art; in Work dazu Gremium).

    ``ohne_art``: Die Eingabe enthält ein Wort einer Art (Issue #940). Wer die letzte gewählte Art entfernt, will sie
    los sein; ohne ``ohne=art`` käme sie sofort als Erkennung zurück.
    """
    aktiv: list[dict[str, str]] = []
    if params.period == PERIOD_CUSTOM and (params.date_from or params.date_to):
        von = german_date(params.date_from) or "Beginn"
        bis = german_date(params.date_to) or "heute"
        aktiv.append({"label": f"Zeitraum: {von} bis {bis}", "url": params.url(period="")})
    for value, label, _von, _bis in PERIODS:
        if value == params.period:
            aktiv.append({"label": f"Zeitraum: {label}", "url": params.url(period="")})
    for art in params.paper_types:
        rest = [a for a in params.paper_types if a != art]
        ohne = [*params.ohne, "art"] if ohne_art and not rest else params.ohne
        aktiv.append({"label": f"Art: {art}", "url": params.url(paper_types=rest, ohne=ohne)})
    if params.paper_type:
        aktiv.append({"label": f"Art: {params.paper_type}", "url": params.url(paper_type="")})
    if params.committee:
        aktiv.append({"label": f"Gremium: {params.committee}", "url": params.url(committee="")})
    for wert in params.stand:
        rest = [s for s in params.stand if s != wert]
        aktiv.append({"label": f"Stand: {_STAND_LABEL.get(wert, wert)}", "url": params.url(stand=rest)})
    return aktiv
