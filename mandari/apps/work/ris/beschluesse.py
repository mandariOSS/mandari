# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Beschlusskontrolle in Work: Auswahl aus der Anfrage und der Weg über den RIS-Bestand (Issue #538).

Woher die Beschlüsse kommen, bestimmt der Schalter ``RIS_DECISION_TRACKING``:

- ``session`` (Standard): aus den Session-Mandanten, die mit den Kommunen verknüpft sind (``selectors``), mit dem
  internen Stand der Verwaltung (Zuständigkeit, Erledigungsvermerk, Umsetzungsstand auch ohne Veröffentlichung).
- ``bestand``: über die Lese-Fassade aus dem RIS-Bestand (``hub.ris.selectors``, kanonisches Modell). Das gilt für jede
  Kommune, deren RIS Abstimmungsergebnisse liefert, auch ohne mandari Session; den Umsetzungsstand gibt es nur, wenn
  der Herausgeber ihn veröffentlicht.

  Ist eine Kommune mit einer aktiven Verwaltung in mandari Session verknüpft, kommen deren interne Angaben dazu, über
  zwei Abfragen der Drehscheibe (Vertrag ``hub/contracts/beschlussstand.py``, ohne Import von Session): Zuständigkeit,
  interner Erledigungsvermerk und der Umsetzungsstand samt Frist auch ohne Veröffentlichung. Für die Beschlüsse aus dem
  Spiegel dieser Verwaltung gelten Liste, Filter, Zahlen und Detailseite dann wie auf dem bisherigen Weg. Ohne
  Verknüpfung oder ohne Session in der Installation (``MODUL_SESSION=aus``) bleibt es bei den öffentlichen Angaben.

Beide Wege geben den Vorlagen dieselben Angaben je Beschluss (``anzeige_session``, ``anzeige_bestand``): ``gremium``,
``sitzung_id`` (Sitzung in der Recherche), ``herausgeber``, ``vermerk``, ``stand`` und ``zustaendig``; ob die Seite
eine Zuständigkeit zeigt, sagt ``zustaendigkeit``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any, Final

from django.conf import settings
from django.db.models import QuerySet

from hub.abfragen import abfragen
from hub.commands import CommandError
from hub.contracts import beschlussstand
from hub.ris import selectors as ris

if TYPE_CHECKING:
    from insight_core.models import OParlAgendaItem, OParlBody


#: Antworten, nach denen es für die Organisation nichts gibt: unbekannt, Session in dieser Installation abgeschaltet
_NICHT_DA: Final = frozenset({403, 404, 501})

#: Angaben je Beschluss für die Vorlagen (``anzeige_session`` bzw. ``anzeige_bestand`` mit den Angaben der Verwaltung)
Anzeige = Callable[[list[Any]], None]


def aus_bestand() -> bool:
    """Liest die Beschlusskontrolle den RIS-Bestand (``RIS_DECISION_TRACKING=bestand``)?"""
    return getattr(settings, "RIS_DECISION_TRACKING", "session") == "bestand"


@dataclass(frozen=True)
class Auswahl:
    """Filter der Liste aus der Adresse (``organization``, ``year``, ``status``, ``overdue``, ``q``, ``page``)."""

    organization_id: str = ""
    year: str = ""
    status: str = ""
    overdue: bool = False
    query: str = ""
    page: str | None = None

    @classmethod
    def aus_anfrage(cls, params: Mapping[str, str]) -> Auswahl:
        return cls(
            organization_id=params.get("organization", ""),
            year=params.get("year", ""),
            status=params.get("status", ""),
            overdue=params.get("overdue") == "1",
            query=(params.get("q") or "").strip(),
            page=params.get("page"),
        )

    def kontext(self) -> dict[str, Any]:
        """Gewählte Filter für die Vorlagen."""
        return {
            "filter_organization": self.organization_id,
            "filter_year": self.year,
            "filter_status": self.status,
            "filter_overdue": self.overdue,
            "search_query": self.query,
            "has_filter": bool(self.organization_id or self.year or self.status or self.overdue or self.query),
        }


@dataclass(frozen=True)
class Anreicherung:
    """
    Was die Verwaltung (mandari Session) zu den Beschlüssen aus dem Bestand beiträgt: die Kommunen mit verknüpfter
    Verwaltung, ihr Stand je Punkt im Bestand (``intern``, für Filter und Zahlen) und die Punkte, deren Zuständigkeit
    den Suchtext enthält (``treffer``).
    """

    bodies: frozenset[uuid.UUID]
    intern: dict[uuid.UUID, ris.InternerStand]
    treffer: frozenset[uuid.UUID]


def anreicherung(organization: Any, alle: QuerySet[OParlAgendaItem], query: str = "") -> Anreicherung | None:
    """
    Interner Stand der Beschlüsse ``alle`` aus der Verwaltung (``session.implementation.states``); ``None``, wenn keine
    Kommune der Organisation mit einer aktiven Verwaltung verknüpft ist oder Session hier nicht läuft. Ein Punkt erhält
    den Stand nur, wenn er aus dem Spiegel dieser Verwaltung stammt und in ihrer Kommune liegt.
    """
    parameter: dict[str, Any] = {"organization": str(organization.pk)}
    if query and len(query) <= beschlussstand.MAX_QUERY_LENGTH:
        parameter["query"] = query
    daten = _abfrage(beschlussstand.STATES, parameter)
    staende = beschlussstand.staende_lesen(daten) if daten is not None else None
    if staende is None or not staende.bodies:
        return None
    bodies = frozenset(uuid.UUID(body) for body in staende.bodies)
    je_beschluss = {stand.id: stand for stand in staende.items}
    intern: dict[uuid.UUID, ris.InternerStand] = {}
    treffer: set[uuid.UUID] = set()
    for pk, (kennung, body) in ris.session_agenda_item_ids(alle, bodies).items():
        stand = je_beschluss.get(str(kennung))
        if stand is None or stand.body != str(body):
            continue
        intern[pk] = ris.InternerStand(status=stand.status, deadline=stand.deadline)
        if stand.id in staende.matches:
            treffer.add(pk)
    return Anreicherung(bodies=bodies, intern=intern, treffer=frozenset(treffer))


def angaben_der_verwaltung(
    organization: Any, items: Iterable[Any], bodies: frozenset[uuid.UUID] | None = None
) -> dict[uuid.UUID, beschlussstand.Angaben]:
    """
    Interne Angaben je Punkt im Bestand (``session.implementation.details``) für die Beschlüsse einer Seite, nur für
    Punkte aus dem Spiegel einer Verwaltung in ihrer Kommune; mit ``bodies`` nur in diesen Kommunen (ohne Abfrage für
    die übrigen). Eine Abfrage je 200 Punkte, keine ohne Punkte aus einem Spiegel.
    """
    punkte: dict[str, Any] = {}
    for item in items:
        if bodies is not None and item.meeting.body_id not in bodies:
            continue
        kennung = ris.session_agenda_item_id(item)
        if kennung is not None:
            punkte[str(kennung)] = item
    if not punkte:
        return {}
    kennungen = sorted(punkte)
    gefunden: dict[uuid.UUID, beschlussstand.Angaben] = {}
    for start in range(0, len(kennungen), beschlussstand.MAX_ITEMS):
        teil = kennungen[start : start + beschlussstand.MAX_ITEMS]
        daten = _abfrage(beschlussstand.DETAILS, {"organization": str(organization.pk), "items": teil})
        gelesen = beschlussstand.angaben_lesen(daten) if daten is not None else None
        for eintrag in gelesen or ():
            item = punkte.get(eintrag.id)
            if item is not None and eintrag.body == str(item.meeting.body_id):
                gefunden[item.pk] = eintrag
    return gefunden


def liste_aus_bestand(
    bodies: QuerySet[OParlBody], auswahl: Auswahl, today: date, organization: Any
) -> tuple[QuerySet[OParlAgendaItem], dict[str, Any], Anzeige]:
    """
    Gefilterte Beschlüsse der Kommunen aus dem RIS-Bestand, die übrigen Angaben der Liste (Zahlen, Filter) und die
    Anzeige je Beschluss einer Seite, mit den Angaben der Verwaltung, wo eine verknüpft ist.
    """
    alle = ris.decided_agenda_items(bodies)
    extra = anreicherung(organization, alle, auswahl.query)
    intern = extra.intern if extra is not None else None
    items = ris.filter_decisions(
        alle,
        organization_id=auswahl.organization_id,
        year=auswahl.year,
        query=auswahl.query,
        extra_matches=extra.treffer if extra is not None else (),
        without_public_note=intern or (),
    )
    zahlen = ris.implementation_stats(items, today, intern=intern)
    items = ris.filter_implementation(
        items, status=auswahl.status, overdue_only=auswahl.overdue, today=today, intern=intern
    )

    def anzeige(seite: list[Any]) -> None:
        angaben = angaben_der_verwaltung(organization, seite, extra.bodies) if extra is not None else {}
        anzeige_bestand(seite, angaben)

    return (
        items,
        {
            "aus_bestand": True,
            "zustaendigkeit": extra is not None,
            "tracking_stats": zahlen,
            "ohne_beschluesse": not alle.exists(),
            "mehrere_herausgeber": bodies.count() > 1,
            "organizations": ris.decision_organizations(bodies),
            "years": ris.decision_years(bodies),
            "implementation_choices": ris.IMPLEMENTATION_CHOICES,
        },
        anzeige,
    )


def beschluss_aus_bestand(bodies: QuerySet[OParlBody], item_id: object, organization: Any) -> dict[str, Any] | None:
    """
    Ein Beschluss der Kommunen aus dem RIS-Bestand für die Detailseite, mit den Angaben der Verwaltung, wenn er aus
    ihrem Spiegel stammt; ``None``, wenn es ihn dort nicht gibt.
    """
    item = ris.decided_agenda_item(bodies, item_id)
    if item is None:
        return None
    angaben = angaben_der_verwaltung(organization, [item])
    anzeige_bestand([item], angaben)
    return {
        "aus_bestand": True,
        "zustaendigkeit": item.pk in angaben,
        "item": item,
        "mehrere_herausgeber": bodies.count() > 1,
    }


def anzeige_session(items: Iterable[Any]) -> None:
    """Angaben je Beschluss aus einem Session-Beschluss (interner Stand der Verwaltung)."""
    for item in items:
        item.ergebnis = item.vote_result
        item.ergebnis_label = item.get_vote_result_display()
        item.ergebnis_abgeleitet = False
        item.gremium = item.meeting.organization.name if item.meeting.organization_id else ""
        item.sitzung_id = item.meeting.oparl_meeting_id
        item.herausgeber = item.meeting.tenant.name
        item.vermerk = item.implementation_note
        item.stand = item.implementation_updated_at
        item.zustaendig = item.implementation_recipient


def anzeige_bestand(items: Iterable[Any], angaben: Mapping[Any, beschlussstand.Angaben] | None = None) -> None:
    """
    Angaben je Beschluss aus dem RIS-Bestand: veröffentlichte Statusmeldung statt Vermerk, keine Zuständigkeit. Mit
    Angaben der Verwaltung (``angaben``, je Punkt im Bestand) wie auf dem bisherigen Weg: Stand und Frist der
    Verwaltung, interner Vermerk, Zeitpunkt und Zuständigkeit. Stand und Frist gelten dann nur für die Anzeige; Work
    speichert Punkte des Bestands nie.

    Das Ergebnis ist das der Quelle, sonst das aus dem Ergebnistext abgeleitete (Issue #538, ``ergebnis_abgeleitet``
    kennzeichnet es in der Anzeige).
    """
    for item in items:
        item.ergebnis = item.beschluss_ergebnis
        item.ergebnis_label = item.beschluss_ergebnis_label
        item.ergebnis_abgeleitet = item.beschluss_ergebnis_abgeleitet
        item.gremium = ", ".join(o.name for o in item.meeting.organizations.all() if o.name)
        item.sitzung_id = item.meeting_id
        item.herausgeber = item.meeting.body.get_display_name()
        eintrag = angaben.get(item.pk) if angaben else None
        if eintrag is None:
            item.vermerk = item.implementation_public_note or ""
            item.stand = item.implementation_modified
            item.zustaendig = None
            continue
        item.implementation_status = eintrag.status
        item.implementation_deadline = eintrag.deadline
        item.vermerk = eintrag.note
        item.stand = eintrag.updated_at
        item.zustaendig = eintrag.recipient


def _abfrage(name: str, parameter: dict[str, Any]) -> Any:
    """Ergebnis einer Abfrage an Session; unbekannt oder Session abgeschaltet (``_NICHT_DA``): ``None``."""
    try:
        return abfragen(name, parameter)
    except CommandError as fehler:
        if fehler.problem.status in _NICHT_DA:
            return None
        raise
