# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Recherche-Suche in Work im neuen Erscheinungsbild (Issue #853): die Bausteine der Insight-Suche mit dem Bezug der
Fraktion.

* **Treffer nach Vorgang gruppiert** mit Kontextzeile (Art, Aktenzeichen, Gremium, Datum), Stand-Satz aus dem
  Beratungsverlauf und sauberem Ausschnitt (``insight_core.services.search_presentation``); Links führen auf die
  RIS-Seiten in Work.
* **Filterleiste wie im Bürgerportal** (Reiter, Zeitraum, Art, Sortierung) und dazu, was Work schon hatte: Gremium,
  Kommune (bei mehreren) und ein eigener Zeitraum. Alte Links (``von``, ``bis``, ``gremium``, ``art``, ``typ``,
  ``seite``, ``kommune``) gelten weiter (``insight_core.services.search_filters.SearchQuery``).
* **Erkennung aus der Eingabe** wie im Bürgerportal (Issue #940, in Work seit #1823): Gremium, Art, Jahr und
  Stadtteil, sobald die Suche eine Kommune hat (die einzige oder die gewählte); Vorlagennummern auch mitten in der
  Eingabe (``hub.ris.vorlagennummer.nummer_in_text``). Im Gremium-Filter stehen die eigenen Gremien zuerst.
* **Gewichtung** nach Aktualität (Abfrage v2) und nach dem Bezug der Fraktion (``bezug``): eigene Anträge, bearbeitete
  Vorgänge, vorbereitete Sitzungen, eigene Gremien. Nur Faktoren, keine Filter; ohne eigene Daten dieselbe Reihenfolge
  wie im Bürgerportal.
* Ohne Suchdienst sucht die Seite in Titeln und Aktenzeichen der Datenbank (wie bisher) und sagt das. Wie bisher
  führt je Art „Alle anzeigen“ auf die vollständige Liste (Vorgänge, Sitzungen, Gremien, Personen) mit dem Suchbegriff.

Kontext und Ergebnisbereich sind dieselben wie im Bürgerportal: ``insight_core.services.search_page.build_context``
und ``partials/search_page.html``. Hier steht nur, was Work dazu hat (Bezug, Gremien- und Kommunenauswahl,
Datenbanksuche).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from datetime import date
from typing import Any, Final, cast
from urllib.parse import urlencode

from django.conf import settings
from django.core.cache import cache
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.html import escape

from hub.ris import vorlagennummer
from insight_core.services.search_absicht import hat_artwort
from insight_core.services.search_filters import PERIOD_CUSTOM, SearchQuery
from insight_core.services.search_page import (
    active_filters,
    art_options,
    build_context,
    nummer_im_leerzustand,
    period_options,
    raw_types,
)
from insight_core.services.search_presentation import Links, german_date, normalize_paper_type, statuses_for_papers

from . import selectors
from .bezug import Fraktionsbezug, fraktionsbezug
from .selectors import Bodies
from .services import resolve_search_bodies

logger = logging.getLogger(__name__)

#: Art des Treffers → Adressname in Work und Name der Kennung
WORK_ADRESSEN: Final = {
    "vorgang": ("work:ris_paper_detail", "paper_id"),
    "sitzung": ("work:ris_meeting_detail", "meeting_id"),
    "person": ("work:ris_person_detail", "person_id"),
    "gremium": ("work:ris_organization_detail", "org_id"),
}
#: Datenbanksuche ohne Suchdienst: je Art die vollständige Liste in Work (wie „Alle anzeigen“ der bisherigen Seite)
WORK_LISTEN: Final = (
    ("papers", "work:ris_papers", "Vorgänge"),
    ("meetings", "work:ris_meetings", "Sitzungen"),
    ("organizations", "work:ris_organizations", "Gremien"),
    ("persons", "work:ris_persons", "Personen"),
)


def work_links(org_slug: str) -> Links:
    """Adressen der Treffer auf den RIS-Seiten in Work statt im Bürgerportal."""

    def link(kind: str, pk: Any) -> str:
        name, kennung = WORK_ADRESSEN[kind]
        try:
            return reverse(name, kwargs={"org_slug": org_slug, kennung: pk})
        except NoReverseMatch:
            return reverse("work:ris_search", kwargs={"org_slug": org_slug})

    return link


def zu_kurz(params: SearchQuery) -> bool:
    """Nichts zu suchen: ohne Begriff und Filter, oder nur ein Zeichen (findet zu viel und nichts Sinnvolles)."""
    return params.is_empty or (len(params.query) < 2 and not params.has_filters)


def ganze_seite(headers: Mapping[str, str]) -> bool:
    """Ganze Seite statt Ausschnitt: kein HTMX oder Wiederherstellung aus dem Verlauf."""
    return headers.get("HX-Request") != "true" or headers.get("HX-History-Restore-Request") == "true"


def ki_angefragt(params: Mapping[str, Any]) -> bool:
    """Ohne JavaScript schickt „Mit KI recherchieren“ die Suche mit ``ki=1`` (Issue #1823)."""
    return params.get("ki") == "1"


def teilvorlage(headers: Mapping[str, str], context: Mapping[str, Any]) -> str | None:
    """Antwort auf einen Austausch per HTMX: Vorlage des Ausschnitts, ``""`` ohne Kommune, ``None`` für die ganze
    Seite (kein HTMX oder Wiederherstellung aus dem Verlauf). Feld geleert oder zu kurz: der Leerzustand (Filter und
    Übersicht, Issue #1823)."""
    if ganze_seite(headers):
        return None
    if context.get("no_body_linked"):
        return ""
    if context.get("suche_leer"):
        return START_VORLAGE
    if int(context.get("page") or 1) > 1:
        return "partials/search_results_liste.html"
    return "partials/search_page.html"


def ergebnis(
    organization: Any,
    membership: Any,
    params: SearchQuery,
    bodies: Bodies,
    *,
    service: Any = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Alles für Seite und Austausch per HTMX: Treffer, Zahl, Reiter, Filter; ohne Suchdienst die Datenbanksuche."""
    body_ids, body_filter = resolve_search_bodies(bodies, params.body_filter)
    params = replace(params, body_filter=body_filter)
    bezug = fraktionsbezug(organization, membership, bodies)
    links = work_links(organization.slug)
    heute = today or timezone.localdate()
    kontext: dict[str, Any] = {"params": params, "query": params.query, "page": params.page, "suche_work": True}
    kontext.update(_sachfilter(params, bodies, membership))
    erkennen = erkennungskommune(bodies, body_filter)
    datenbank = False
    try:
        if service is None:
            from insight_core.services.search_service import get_search_service

            service = get_search_service()
        kontext.update(
            build_context(
                service,
                params,
                None,
                body_ids,
                heute,
                links=links,
                boost=bezug.boost(),
                custom_period=True,
                absicht=erkennen is not None,
                absicht_body=erkennen,
            )
        )
        for treffer in kontext["groups"]:
            treffer["bezug"] = bezug.text(treffer["kind"], treffer["pk"], treffer["gremien"])
    except Exception as exc:  # Suchdienst nicht erreichbar: Datenbanksuche, die Seite bleibt nutzbar
        logger.warning("Work-Suche ohne Elasticsearch, Datenbanksuche: %s", type(exc).__name__)
        kontext.update(_datenbank(params, bodies, body_ids, bezug, links, heute, organization.slug))
        datenbank = True
    ohne_art = erkennen is not None and hat_artwort(params.query)
    # Gezeigt wird, was wirkt: ``build_context`` verwirft einen Stand vor der Umstellung (Abbildung 2, wirksame
    # Parameter in ``kontext["params"]``), die Datenbanksuche kennt keinen
    wirksam: SearchQuery = replace(params, stand=[]) if datenbank else kontext["params"]
    kontext["active_filters"] = active_filters(wirksam, ohne_art=ohne_art) + [
        {"label": f"Kommune: {option['label']}", "url": params.url(body_filter="")}
        for option in kontext["kommune_options"]
        if option["checked"]
    ]
    return kontext


#: Leerzustand der Recherche: Filter ohne Suchbegriff und darunter die Übersicht (Issue #1823)
START_VORLAGE: Final = "work/ris/partials/suche_start.html"
#: So viele Arten bietet der Filter ohne Suchbegriff an (wie die Suche: die häufigsten), eine Stunde gemerkt
START_ARTEN: Final = 12
START_ARTEN_GUELTIG: Final = 3600
#: So lange gelten die Kennzahlen der Übersicht (Zählungen über alle Vorgänge): Die Live-Suche zeigt den Leerzustand
#: bei jedem geleerten Feld und jedem ersten Zeichen
START_ZAHLEN_GUELTIG: Final = 300


def _gemerkt[T](schluessel: str, gueltig: int, berechnen: Callable[[], T]) -> T:
    """Wert aus dem Cache oder neu berechnet und gemerkt. Fällt der Cache aus, wird gerechnet: Die Startseite der
    Recherche bleibt erreichbar (``/ris/`` leitet dorthin)."""
    try:
        gemerkt = cache.get(schluessel)
    except Exception as exc:  # noqa: BLE001 - jeder Fehler des Cache-Dienstes, die Seite rechnet dann selbst
        logger.warning("Recherche: Cache nicht lesbar (%s)", type(exc).__name__)
        gemerkt = None
    if gemerkt is not None:
        return cast(T, gemerkt)
    wert = berechnen()
    try:
        cache.set(schluessel, wert, gueltig)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Recherche: Cache nicht beschreibbar (%s)", type(exc).__name__)
    return wert


def _kommunen_schluessel(body_ids: Iterable[Any]) -> str:
    return ",".join(sorted(str(k) for k in body_ids))


def start(organization: Any, membership: Any, params: SearchQuery, bodies: Bodies, body: Any) -> dict[str, Any]:
    """
    Leerzustand der Recherche (Issue #1823, KERN: eine Startseite statt Übersicht und Suche nebeneinander).

    Die Filter der Suche stehen schon ohne Suchbegriff bereit (Gremium mit den eigenen zuerst, Art, Zeitraum, Kommune);
    wer einen wählt, bekommt Treffer ohne Suchbegriff. Darunter, was die bisherige Übersicht hatte: Zahlen als Satz,
    nächste Sitzungen, neue Vorgänge, für die Fraktion die eigenen Gremien und eingereichte Dokumente.
    """
    from . import neu

    body_ids, body_filter = resolve_search_bodies(bodies, params.body_filter)
    params = replace(params, body_filter=body_filter)
    zahlen_schluessel = "work:ris:start-zahlen:" + _kommunen_schluessel(bodies.values_list("pk", flat=True))
    uebersicht: dict[str, Any] = {
        "stats": _gemerkt(zahlen_schluessel, START_ZAHLEN_GUELTIG, lambda: selectors.overview_stats(bodies)),
        "recent_papers": selectors.recent_papers(bodies),
        "upcoming_meetings": selectors.upcoming_meetings(bodies),
        "body": body,
    }
    return {
        "params": params,
        "suche_work": True,
        "suche_leer": True,
        **_sachfilter(params, bodies, membership),
        "period_options": period_options(params, {}, custom=True),
        "art_options": art_options(params, start_arten(bodies, body_ids)),
        **uebersicht,
        **neu.uebersicht(organization, membership, bodies, uebersicht),
    }


def start_arten(bodies: Bodies, body_ids: list[str]) -> list[tuple[str, int]]:
    """Häufigste Arten in den Kommunen der Suche (``body_ids``, zusammengefasst wie in der Suche), eine Stunde
    gemerkt."""

    def berechnen() -> list[tuple[str, int]]:
        zahlen: dict[str, int] = {}
        # Alle Originalwerte: Begrenzt wird erst nach dem Zusammenfassen (zwei Schreibweisen von „Antrag“ zählen zusammen)
        for roh, n in selectors.paper_type_counts(bodies.filter(pk__in=body_ids), limit=None):
            label = normalize_paper_type(roh, "") or roh
            zahlen[label] = zahlen.get(label, 0) + n
        return sorted(zahlen.items(), key=lambda item: (-item[1], item[0]))[:START_ARTEN]

    arten = _gemerkt("work:ris:start-arten:" + _kommunen_schluessel(body_ids), START_ARTEN_GUELTIG, berechnen)
    return [(str(label), int(n)) for label, n in arten]


def arten_je_bezeichnung(bodies: Bodies) -> dict[str, list[str]]:
    """Arten der Vorgänge in den Kommunen: Bezeichnung im Filter (zusammengefasst) → Originalwerte in der Datenbank."""
    je_art: dict[str, list[str]] = {}
    for roh in selectors.search_paper_types(bodies):
        je_art.setdefault(normalize_paper_type(str(roh), "") or str(roh), []).append(str(roh))
    return je_art


def bekannte_arten(bodies: Bodies) -> frozenset[str]:
    """Arten der Vorgänge in den Kommunen, wie sie in der Datenbank stehen und wie der Filter sie zusammenfasst."""
    je_art = arten_je_bezeichnung(bodies)
    return frozenset(je_art) | frozenset(roh for rohe in je_art.values() for roh in rohe)


def erkennungskommune(bodies: Bodies, body_filter: str) -> Any:
    """Kommune, in der die Suche Gremium, Art, Jahr und Stadtteil aus der Eingabe erkennt (Issue #1823): die gewählte
    oder die einzige; bei mehreren ohne Auswahl keine (Gremien und Stadtteile gehören je zu einer Kommune)."""
    if not getattr(settings, "INSIGHT_SEARCH_ABSICHT", True):
        return None
    kommunen = list(bodies)
    if body_filter:
        return next((b for b in kommunen if str(b.pk) == body_filter), None)
    return kommunen[0] if len(kommunen) == 1 else None


#: Gruppen der Gremien-Auswahl, wenn die Person eigene Gremien hat
GRUPPE_EIGENE: Final = "Ihre Gremien"
GRUPPE_ALLE: Final = "Weitere Gremien"


def gremium_options(params: SearchQuery, bodies: Bodies, membership: Any = None) -> list[dict[str, Any]]:
    """Gremien für den Filter: die eigenen zuerst (gefolgt oder zugewiesen, ``my_committees``), dann alle übrigen
    alphabetisch; ohne eigene eine Liste ohne Gruppen."""
    from apps.work.organization.selectors import my_committees

    namen = list(dict.fromkeys(name for name in selectors.search_committees(bodies) if name))
    if params.committee and params.committee not in namen:
        namen.insert(0, params.committee)  # alter Link mit einem Gremium, das keine Sitzung mehr hat
    eigene = list(dict.fromkeys(c.name for c in my_committees(membership).within(bodies).committees if c.name))
    gruppe_alle = GRUPPE_ALLE if eigene else ""
    return [
        {"value": name, "label": name, "checked": name == params.committee, "gruppe": GRUPPE_EIGENE} for name in eigene
    ] + [
        {"value": name, "label": name, "checked": name == params.committee, "gruppe": gruppe_alle}
        for name in namen
        if name not in eigene
    ]


def _sachfilter(params: SearchQuery, bodies: Bodies, membership: Any = None) -> dict[str, Any]:
    """Filter, die Work zusätzlich hat: Gremium (Name, eigene zuerst) und Kommune (bei mehreren Kommunen)."""
    kommunen = list(bodies)
    return {
        "zeitraum_frei": {"von": params.date_from, "bis": params.date_to} if params.period == PERIOD_CUSTOM else "",
        "gremium_options": gremium_options(params, bodies, membership),
        "kommune_options": [
            {"value": str(b.pk), "label": b.get_display_name(), "checked": str(b.pk) == params.body_filter}
            for b in kommunen
        ]
        if len(kommunen) > 1
        else [],
    }


def _datenbank(
    params: SearchQuery,
    bodies: Bodies,
    body_ids: list[str],
    bezug: Fraktionsbezug,
    links: Links,
    today: date,
    org_slug: str,
) -> dict[str, Any]:
    """Ohne Suchdienst: Titel und Aktenzeichen aus der Datenbank, im selben Trefferformat (ohne Ausschnitt).

    ``selectors.orm_search`` liefert je Art höchstens zehn Einträge; ``alle_anzeigen`` führt für jede Art mit Treffern
    auf die vollständige Liste in Work mit dem Suchbegriff (``q``), wie die bisherige Seite. Gewählte Arten gelten
    wie im Suchdienst (zusammengefasst, Mehrfachauswahl, ``raw_types``).
    """
    date_from, date_to = params.date_range(today)
    je_art = arten_je_bezeichnung(bodies.filter(pk__in=body_ids)) if params.paper_types else {}
    funde = selectors.orm_search(
        body_ids,
        query=params.query,
        date_from=date_from or "",
        date_to=date_to or "",
        paper_types=raw_types(params, je_art),
        committee=params.committee,
    )
    staende = statuses_for_papers([str(p.pk) for p in funde["papers"]])
    vorgaenge = []
    for paper in funde["papers"]:
        status = staende.get(str(paper.pk))
        treffer = _treffer(
            "vorgang",
            paper.pk,
            links,
            paper.name or paper.reference or "Vorgang",
            [normalize_paper_type(paper.paper_type), paper.reference or "", german_date(paper.date)],
            bezug,
            status=getattr(status, "text", "") or "Noch keine Beratung bekannt.",
            status_kind=getattr(status, "kind", ""),
        )
        # Gesuchte Vorlagennummer: steht schon vorn (selectors.orm_search), hier nur hervorgehoben (Issue #1102)
        treffer["nummer_passt"] = vorlagennummer.genau(getattr(paper, "nummer_rang", None))
        vorgaenge.append(treffer)
    sitzungen = [
        _treffer(
            "sitzung",
            meeting.pk,
            links,
            meeting.get_display_name(),
            ["Sitzung", ", ".join(o.name for o in meeting.organizations.all() if o.name), german_date(meeting.start)],
            bezug,
        )
        for meeting in funde["meetings"]
    ]
    gremien = [
        _treffer(
            "gremium", o.pk, links, o.short_name or o.name or "Gremium", ["Gremium", o.organization_type or ""], bezug
        )
        for o in funde["organizations"]
    ]
    personen = [_treffer("person", p.pk, links, p.name or "Person", ["Person"], bezug) for p in funde["persons"]]
    # Die gesuchte Vorlagennummer bleibt vor dem Bezug der Fraktion (sortiert ist stabil)
    nach_bezug = sorted(vorgaenge, key=lambda t: (not t["nummer_passt"], -t["faktor"])) + sorted(
        sitzungen, key=lambda t: -t["faktor"]
    )
    reiter = {
        "": nach_bezug,
        "papers": vorgaenge,
        "meetings": sitzungen,
        "files": [],
        "persons": personen,
        "organizations": gremien,
    }
    groups = reiter.get(params.result_type, nach_bezug)
    if not params.result_type:
        groups = nach_bezug + gremien + personen
    n = len(groups)
    suchbegriff = urlencode({"q": params.query}) if params.query else ""
    alle_anzeigen = [
        {
            "label": label,
            "url": reverse(name, kwargs={"org_slug": org_slug}) + (f"?{suchbegriff}" if suchbegriff else ""),
        }
        for art, name, label in WORK_LISTEN
        if funde[art]
    ]
    return {
        "groups": groups,
        "nummer_gesucht": nummer_im_leerzustand(params),
        "datenbanksuche": True,
        "alle_anzeigen": alle_anzeigen,
        "count_sentence": f"{n} Treffer in Titeln und Aktenzeichen"
        if n != 1
        else "1 Treffer in Titeln und Aktenzeichen",
        "has_more": False,
        "tabs": [],
        "art_options": [],
        "period_options": [],
        "sort_options": [],
    }


def _treffer(
    kind: str,
    pk: Any,
    links: Links,
    titel: str,
    kontext: list[str],
    bezug: Fraktionsbezug,
    *,
    status: str = "",
    status_kind: str = "",
) -> dict[str, Any]:
    kennung = str(pk)
    return {
        "kind": kind,
        "pk": kennung,
        "gremien": [],
        "url": links(kind, pk),
        "title": escape(titel),
        "context": [teil for teil in kontext if teil],
        "status": status,
        "status_kind": status_kind,
        "snippet": None,
        "fundstelle": None,
        "others": [],
        "bezug": bezug.text(kind, kennung),
        "faktor": bezug.faktor(kind, kennung),
    }
