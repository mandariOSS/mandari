# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Bereiche der Insight-Navigation (Issue #783).

Die Seitenleiste zeigt acht feste Bereiche (Übersicht, Sitzungen, Beschlüsse, Vorgänge, Gremien, Personen,
Karte, KI-Assistent) und einen bedingten (Ratsfragen). Beschlüsse sind seit Issue #1270 die Liste der Entscheidungen
und stehen immer da; die Umsetzung ist dort ein Reiter. Jede Seite gehört zu genau einem
Bereich; der aktive Bereich wird hervorgehoben und trägt ``aria-current="page"``. Seiten ohne
eigenen Eintrag (Dokumente, Nachbarschaft) zählen zum Bereich, in dem sie fachlich aufgehen.

``menue`` stellt die Einträge zusammen; Seitenleiste, Kopfleiste, Leiste unten und Blatt „Mehr“ zeigen dieselben. Ein
gebuchtes Kommunenportal (Epic #2040) kann einzelne Bereiche ausblenden.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple

from django.urls import reverse

if TYPE_CHECKING:
    from .portal import PortalContext

#: Listen mit eigener Adresse je Kommune (Issue #939): URL-Name der Liste im gemeinsamen Portal → URL-Name unter
#: ``/insight/k/<slug>/`` (``/insight/k/muenster/vorgaenge/``). Suchmaschinen erreichen sie ohne Sitzung.
KOMMUNEN_LISTEN: dict[str, str] = {
    "meeting_list": "portal_meeting_list",
    "paper_list": "portal_paper_list",
    "decision_list": "portal_decision_list",
    "organization_list": "portal_organization_list",
    "person_list": "portal_person_list",
}
#: Alle Seiten mit eigener Adresse je Kommune: die Listen und die Suche mit ihrer Ersatzsuche ohne Elasticsearch
#: (Issue #2022). Die Suche ist nie im Index und steht deshalb nicht in ``KOMMUNEN_LISTEN`` (Sitemap, kanonische Adressen).
KOMMUNEN_SEITEN: dict[str, str] = {
    **KOMMUNEN_LISTEN,
    "search": "portal_search",
    "search_results": "portal_search_results",
}

#: URL-Name (Namespace ``insight_core:insight``) → Bereich der Navigation
NAV_AREAS: dict[str, str] = {
    "portal_home": "uebersicht",
    "portal_entry": "uebersicht",
    "portal_entry_path": "uebersicht",
    "portal_topic_list": "themen",
    "portal_topic": "themen",
    "portal_district_list": "stadtteile",
    "portal_district": "stadtteile",
    "portal_participation": "mitreden",
    "portal_inquiries": "vorgaenge",
    "meeting_list": "sitzungen",
    "meeting_detail": "sitzungen",
    "meeting_calendar": "sitzungen",
    "meeting_year_plan": "sitzungen",
    "paper_list": "vorgaenge",
    "paper_detail": "vorgaenge",
    "decision_list": "beschluesse",
    "decision_tracking": "beschluesse",
    "decision_detail": "beschluesse",
    "organization_list": "gremien",
    "organization_detail": "gremien",
    "person_list": "personen",
    "person_detail": "personen",
    "question_portal": "ratsfragen",
    "question_detail": "ratsfragen",
    "question_start": "ratsfragen",
    "question_submitted": "ratsfragen",
    "ask_question": "ratsfragen",
    "map": "karte",
    "neighborhood": "karte",
    "chat": "ki",
    "search": "suche",
    "file_list": "suche",
    "saved": "gespeichert",
    "notifications": "benachrichtigungen",
    # Listen je Kommune (Issue #939) gehören zum Bereich ihrer Liste
    "portal_meeting_list": "sitzungen",
    "portal_paper_list": "vorgaenge",
    "portal_decision_list": "beschluesse",
    "portal_organization_list": "gremien",
    "portal_person_list": "personen",
    "portal_search": "suche",
}


def nav_area(url_name: str | None) -> str:
    """Bereich der Navigation für einen URL-Namen; leer, wenn die Seite keinem Bereich angehört."""
    return NAV_AREAS.get(url_name or "", "")


#: Bereich → (Name, URL-Name der Übersichtsseite) für die Brotkrumen der Kopfzeile (Stufe 2)
AREA_PAGES: dict[str, tuple[str, str]] = {
    "sitzungen": ("Sitzungen", "meeting_list"),
    "vorgaenge": ("Vorgänge", "paper_list"),
    "beschluesse": ("Beschlüsse", "decision_list"),
    "gremien": ("Gremien", "organization_list"),
    "personen": ("Personen", "person_list"),
    "ratsfragen": ("Ratsfragen", "question_portal"),
    "karte": ("Karte", "map"),
    "ki": ("KI-Assistent", "chat"),
    "suche": ("Suche", "search"),
    "gespeichert": ("Gespeichert", "saved"),
    "benachrichtigungen": ("Benachrichtigungen", "notifications"),
}


def breadcrumb_area(url_name: str | None) -> dict[str, str | bool]:
    """Bereich als zweite Brotkrume („Beispielstadt › Vorgänge › …“); leer auf der Übersicht und außerhalb der Bereiche.

    ``current`` ist wahr, wenn die Seite selbst die Übersicht des Bereichs ist (dann ohne Link, mit aria-current) –
    auch unter ihrer Adresse je Kommune (``KOMMUNEN_LISTEN``). ``list_name`` ist der URL-Name der Übersicht ohne
    Namensraum; das Ziel des Links rechnet ``context_processors.active_body`` (``insight_bereich_ziel``).
    """
    area = nav_area(url_name)
    if area not in AREA_PAGES:
        return {}
    label, list_name = AREA_PAGES[area]
    current = url_name in (list_name, KOMMUNEN_LISTEN.get(list_name))
    return {"label": label, "url_name": f"insight_core:insight:{list_name}", "list_name": list_name, "current": current}


#: Bereiche der Kommune in fester Folge: Bereich → (Name, Symbol, URL-Name der Übersicht)
BEREICHE: dict[str, tuple[str, str, str]] = {
    "sitzungen": ("Sitzungen", "calendar-days", "meeting_list"),
    "beschluesse": ("Beschlüsse", "gavel", "decision_list"),
    "vorgaenge": ("Vorgänge", "file-text", "paper_list"),
    "gremien": ("Gremien", "landmark", "organization_list"),
    "personen": ("Personen", "users", "person_list"),
    "ratsfragen": ("Ratsfragen", "message-circle-question", "question_portal"),
    "karte": ("Karte", "map", "map"),
    "ki": ("KI-Assistent", "sparkle", "chat"),
}
#: Leiste unten am Handy (Stufe 3): Start, diese drei und „Mehr“. Blendet eine Kommune die Karte aus, rückt der
#: nächste Bereich nach, damit die Leiste ihre fünf Ziele behält
_LEISTE_FOLGE = ("sitzungen", "vorgaenge", "karte", "beschluesse", "gremien", "personen")
_LEISTE_ZIELE = 3


class Eintrag(NamedTuple):
    """Ein Ziel der Navigation, für jede ihrer Formen (Seitenleiste, Kopfleiste, Leiste unten, Blatt „Mehr“)."""

    bereich: str
    name: str
    icon: str
    href: str
    rel: str = ""


@dataclass(frozen=True)
class Menue:
    """
    Navigation einer Seite. ``entdecken`` sind Themen, Stadtteile und Mitreden (nur mit Daten der Kommune),
    ``bereiche`` die festen Bereiche. Alle Formen der Navigation lesen aus diesen Listen, damit ein Bereich überall
    zugleich erscheint oder fehlt.
    """

    start: Eintrag
    entdecken: tuple[Eintrag, ...]
    bereiche: tuple[Eintrag, ...]

    @property
    def leiste(self) -> tuple[Eintrag, ...]:
        """Ziele der Leiste unten am Handy, ohne „Mehr“."""
        vorhanden = {eintrag.bereich: eintrag for eintrag in self.bereiche}
        gewaehlt = [name for name in _LEISTE_FOLGE if name in vorhanden][:_LEISTE_ZIELE]
        return (self.start._replace(name="Start"), *(vorhanden[name] for name in gewaehlt))

    @property
    def blatt(self) -> tuple[Eintrag, ...]:
        """Feste Bereiche, die am Handy im Blatt „Mehr“ stehen."""
        unten = {eintrag.bereich for eintrag in self.leiste}
        return tuple(eintrag for eintrag in self.bereiche if eintrag.bereich not in unten)

    @property
    def kopf(self) -> tuple[Eintrag, ...]:
        """Hauptnavigation der Kopfleiste (Aufbau „Kopfleiste“ eines Kommunenportals); Ratsfragen stehen unter „Mehr“."""
        return (self.start, *(eintrag for eintrag in self.bereiche if eintrag.bereich != "ratsfragen"))

    @property
    def kopf_mehr(self) -> tuple[Eintrag, ...]:
        return (*self.entdecken, *(eintrag for eintrag in self.bereiche if eintrag.bereich == "ratsfragen"))

    def im_blatt(self, bereich: str, *, benachrichtigungen: bool) -> bool:
        """
        Liegt der Bereich im Blatt „Mehr“ und zeigt das Blatt ihn auch? Ruft jemand die Seite eines ausgeschalteten
        Bereichs direkt auf, darf „Mehr“ nicht „enthält den aktuellen Bereich“ ansagen.
        """
        if bereich == "gespeichert":
            return True
        if bereich == "benachrichtigungen":
            return benachrichtigungen
        return any(eintrag.bereich == bereich for eintrag in (*self.entdecken, *self.blatt))


def menue(
    portal: PortalContext | None, entdecken: Iterable[Eintrag] = (), *, ausgeblendet: Collection[str] = ()
) -> Menue:
    """
    Navigation für den Kontext der Seite. ``ausgeblendet``: Bereiche ohne Eintrag, weil die Installation sie nicht
    anbietet (Ratsfragen, KI) oder die Kommune sie in ihrem Portal nicht zeigen will.
    """

    def eintrag(bereich: str) -> Eintrag:
        name, icon, seite = BEREICHE[bereich]
        if portal is None:
            return Eintrag(bereich, name, icon, reverse(f"insight_core:insight:{seite}"))
        return Eintrag(bereich, name, icon, portal.url(seite), portal.rel(seite))

    start = portal.home_url if portal is not None else reverse("insight_core:insight:portal_home")
    return Menue(
        start=Eintrag("uebersicht", "Übersicht", "house", start),
        entdecken=tuple(e for e in entdecken if e.bereich not in ausgeblendet),
        bereiche=tuple(eintrag(bereich) for bereich in BEREICHE if bereich not in ausgeblendet),
    )
