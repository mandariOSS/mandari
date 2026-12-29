# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Reiter „Beratungsverlauf“ der Sitzungsvorbereitung (Issue #1855): der Weg der Vorlage eines TOPs an einer Stelle.

Grundlage ist derselbe Beratungsverlauf wie auf der Vorgangsseite der Recherche und in Insight
(``hub.ris.selectors.consultation_history``, Stand-Satz und Zustände aus ``insight_core.services.paper_status``).
Hinzu kommt je Beratung die Position der eigenen Organisation aus der Vorbereitung (``apps.work.ris.fraktion``) und
der Weg in die Vorbereitung dieser Sitzung. Die Station der gerade vorbereiteten Sitzung ist gekennzeichnet.

Dazwischen stehen nach Datum die Fraktionssitzungen, in denen die Vorlage auf der Tagesordnung steht, mit Beschluss und
Notizen (Issue #1826, ``apps.work.faction.rueckfluss``), soweit die Person den TOP dort sehen darf. Den Beschluss
übernimmt sie mit einem Knopf als Position.

Gelesen wird nur; der Abruf kommt erst, wenn jemand den Reiter öffnet (``AgendaVerlaufAPIView``), nicht für alle TOPs
mit dem Seitenaufbau. Recht ist „Sitzungen vorbereiten“ wie für die übrigen Reiter.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, time
from typing import TYPE_CHECKING, Any

from django.urls import reverse
from django.utils import timezone

from hub.ris import selectors as ris

from . import selectors

if TYPE_CHECKING:
    from apps.tenants.models import Membership, Organization
    from apps.work.faction.rueckfluss import Fraktionsberatung
    from insight_core.models import OParlAgendaItem, OParlPaper

#: Zustände einer Station (aus ``paper_status.timeline``) als Wort für die Oberfläche
ZUSTAENDE: dict[str, str] = {
    "past": "beraten",
    "latest": "zuletzt beraten",
    "upcoming": "geplant",
    "cancelled": "Sitzung abgesagt",
    "undated": "Termin unbekannt",
    "expected": "voraussichtlich",
}


def _datum(wert: date | datetime | None) -> str:
    """„20.02.2026“; ohne Datum leer."""
    if wert is None:
        return ""
    if isinstance(wert, datetime):
        wert = timezone.localtime(wert) if timezone.is_aware(wert) else wert
        return wert.strftime("%d.%m.%Y")
    return wert.strftime("%d.%m.%Y")


def _position(position: Any) -> dict[str, Any] | None:
    """Position der Organisation an einer Station (``apps.work.ris.fraktion.Position``)."""
    if position is None:
        return None
    return {
        "code": position.code,
        "label": position.label,
        "endgueltig": position.endgueltig,
        "ergebnis": position.ergebnis,
        "begruendung": position.begruendung,
    }


def _ergebnis(eintrag: Mapping[str, Any]) -> str:
    return " ".join(str(eintrag.get("result") or "").split())


def _station(
    eintrag: Mapping[str, Any], *, hier: OParlAgendaItem, positionen: Mapping[Any, Any], org_slug: str
) -> dict[str, Any]:
    sitzung = eintrag.get("meeting")
    punkt = eintrag.get("agenda_item")
    ist_hier = (punkt is not None and punkt.pk == hier.pk) or (
        punkt is None and sitzung is not None and sitzung.pk == hier.meeting_id
    )
    vorbereitung_url = ""
    if sitzung is not None and not ist_hier:
        vorbereitung_url = reverse("work:meeting_prepare", kwargs={"org_slug": org_slug, "meeting_id": sitzung.pk})
        if punkt is not None:
            vorbereitung_url += f"#top-{punkt.pk}"
    zustand = str(eintrag.get("state") or "")
    return {
        "gremium": eintrag.get("organization_name") or "Gremium",
        "datum": _datum(eintrag.get("date")),
        "voraussichtlich": _datum(eintrag.get("expected_date")) if not eintrag.get("date") else "",
        "zustand": zustand,
        "zustandText": ZUSTAENDE.get(zustand, ""),
        "detail": eintrag.get("detail") or "",
        "ergebnis": _ergebnis(eintrag),
        "entscheidet": bool(eintrag.get("authoritative")),
        "oeffentlich": eintrag.get("public", True) is not False,
        "hier": ist_hier,
        "vorbereitungUrl": vorbereitung_url,
        "position": _position(positionen.get(punkt.pk)) if punkt is not None else None,
        "fraktion": None,
    }


def _fraktionsstation(beratung: Fraktionsberatung) -> dict[str, Any]:
    """Station einer Fraktionssitzung in derselben Form wie die der Gremien; das Eigene steht unter ``fraktion``."""
    return {
        "gremium": beratung.sitzung,
        "datum": _datum(beratung.beginn),
        "voraussichtlich": "",
        "zustand": "upcoming" if beratung.steht_an else "past",
        "zustandText": ZUSTAENDE["upcoming"] if beratung.steht_an else "",
        "detail": f"TOP {beratung.nummer}" if beratung.nummer else "",
        "ergebnis": "",
        "entscheidet": False,
        "oeffentlich": not beratung.intern,
        "hier": False,
        "vorbereitungUrl": beratung.url,
        "position": None,
        "fraktion": {
            "beschluss": beratung.beschluss,
            "beschlusstext": beratung.beschlusstext,
            "notiz": beratung.notiz,
            "position": beratung.position,
        },
    }


def _zeitpunkt(wert: date | datetime | None) -> datetime | None:
    """Vergleichbarer Zeitpunkt einer Station; ein Tag ohne Uhrzeit zählt ab seinem Ende (die Fraktion berät vorher)."""
    if wert is None:
        return None
    if not isinstance(wert, datetime):
        wert = datetime.combine(wert, time.max)
    return wert if timezone.is_aware(wert) else timezone.make_aware(wert)


def _einsortieren(
    stationen: list[dict[str, Any]], zeiten: list[datetime | None], beratungen: list[Fraktionsberatung]
) -> list[dict[str, Any]]:
    """Fraktionssitzungen nach Datum zwischen die Stationen der Gremien stellen, vor denen ohne Termin."""
    paare = list(zip(zeiten, stationen, strict=True))
    for beratung in beratungen:
        stelle = next((i for i, (wann, _) in enumerate(paare) if wann is None or wann > beratung.beginn), len(paare))
        paare.insert(stelle, (beratung.beginn, _fraktionsstation(beratung)))
    return [station for _, station in paare]


def _eingebracht(paper: OParlPaper) -> dict[str, Any] | None:
    """Erste Station: wann die Vorlage eingebracht wurde (Datum der Vorlage im RIS), sonst keine."""
    if paper.date is None:
        return None
    return {"datum": _datum(paper.date), "art": paper.paper_type or "Vorlage"}


def weg_der_vorlage(
    organization: Organization, agenda_item: OParlAgendaItem, membership: Membership | None = None
) -> dict[str, Any]:
    """
    Weg der Vorlage eines TOPs für den Reiter „Beratungsverlauf“.

    ``vorlage`` ist ``None`` für TOPs ohne Vorlage; dann gibt es auch keine Stationen. Sonst: Stand-Satz,
    Einbringung, Stationen in der Reihenfolge des Beratungsverlaufs (geplante ohne Sitzung am Ende) mit Position der
    Organisation, und die Vorgangsseite der Recherche. Mit ``membership`` auch die Fraktionssitzungen, die es sehen darf.
    """
    from apps.work.faction.rueckfluss import beratungen_der_fraktion
    from apps.work.ris import fraktion
    from insight_core.services.paper_status import paper_status, timeline

    paper = selectors.get_primary_paper_for_item(agenda_item)
    if paper is None:
        return {"vorlage": None, "stand": "", "eingebracht": None, "stationen": []}

    jetzt = timezone.now()
    verlauf = ris.consultation_history(paper)
    status = paper_status(verlauf, jetzt)
    zeitstrahl = timeline(verlauf, status, jetzt)
    punkte = [eintrag["agenda_item"].pk for eintrag in verlauf if eintrag["agenda_item"] is not None]
    positionen = fraktion.positionen(organization, punkte)
    stationen = [
        _station(eintrag, hier=agenda_item, positionen=positionen, org_slug=organization.slug) for eintrag in zeitstrahl
    ]
    zeiten = [_zeitpunkt(eintrag.get("date")) for eintrag in zeitstrahl]
    return {
        "vorlage": {
            "name": paper.name or "Ohne Titel",
            "reference": paper.reference or "",
            "paperType": paper.paper_type or "",
            "url": reverse("work:ris_paper_detail", kwargs={"org_slug": organization.slug, "paper_id": paper.pk}),
        },
        "stand": status.text,
        "eingebracht": _eingebracht(paper),
        "stationen": _einsortieren(stationen, zeiten, beratungen_der_fraktion(membership, paper, punkte)),
    }
