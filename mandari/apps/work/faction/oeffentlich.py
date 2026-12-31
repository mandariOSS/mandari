# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Was von einer Fraktionssitzung öffentlich ist, sobald die Organisation ihre Protokolle veröffentlicht: Sitzungen, TOPs
und Protokolleinträge für die Seiten ohne Anmeldung (``views/oeffentlich.py``, Issue #1732).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from django.db.models import QuerySet

from apps.common.feldverschluesselung import treffer_im_speicher

from .models import FactionAgendaItem, FactionMeeting, FactionProtocolEntry
from .sitzungsarten import oeffentlich


def oeffentliche_protokolle() -> QuerySet[FactionMeeting]:
    """Alle Sitzungen, deren Protokoll jede Person lesen darf."""
    return oeffentlich(
        FactionMeeting.objects.filter(  # mandant: öffentlich für alle; die Organisation hat es eingeschaltet
            organization__is_active=True,
            organization__publish_protocols=True,
            protocol_status="approved",
            status="completed",
        )
    )


def oeffentliche_tops(meeting: FactionMeeting, kandidaten: Iterable[FactionAgendaItem]) -> list[FactionAgendaItem]:
    """
    TOPs aus ``kandidaten``, die zum öffentlichen Teil gehören: Weder der TOP selbst noch ein übergeordneter
    ist nichtöffentlich.

    Dieselbe Regel wie ``visibility.is_item_internal``: Ein Unterpunkt erbt den nichtöffentlichen Teil, auch wenn an
    seiner eigenen Zeile „öffentlich“ steht (etwa nachdem der übergeordnete TOP verschoben wurde). Ein TOP mit Bezug zu
    einem nichtöffentlichen TOP des RIS gehört ebenfalls nicht dazu, auch wenn die Fraktion ihn öffentlich gestellt hat;
    seine Unterpunkte erben das (dieselbe Regel wie die Schnittstelle, ``apps.work.abfragen``). Die Elternkette wird aus
    einer Abfrage über die Sitzung gelesen; ein Verweis, der sich nicht auflösen lässt, zählt als nichtöffentlich.
    """
    zeilen = {
        pk: (parent_id, visibility, ris_oeffentlich)
        for pk, parent_id, visibility, ris_oeffentlich in meeting.agenda_items.values_list(
            "id", "parent_id", "visibility", "related_agenda_item__public"
        )
    }

    def gehoert_dazu(pk: Any) -> bool:
        gesehen: set[Any] = set()
        while pk is not None:
            if pk in gesehen or pk not in zeilen:
                return False
            gesehen.add(pk)
            parent_id, visibility, ris_oeffentlich = zeilen[pk]
            if visibility != "public" or ris_oeffentlich is False:
                return False
            pk = parent_id
        return True

    return [item for item in kandidaten if gehoert_dazu(item.pk)]


def protokolle_der_kommune(body: Any) -> QuerySet[FactionMeeting]:
    """Veröffentlichte Protokolle aller Organisationen einer Kommune, neueste zuerst."""
    return oeffentliche_protokolle().filter(organization__body=body).select_related("organization").order_by("-start")


def jahre(protokolle: QuerySet[FactionMeeting]) -> list[int]:
    """Jahre mit Protokollen, neueste zuerst."""
    return [tag.year for tag in protokolle.dates("start", "year", order="DESC")]


def im_jahr(protokolle: QuerySet[FactionMeeting], jahr: int) -> QuerySet[FactionMeeting]:
    return protokolle.filter(start__year=jahr)


def mit_text(protokolle: QuerySet[FactionMeeting], text: str) -> QuerySet[FactionMeeting]:
    """Protokolle mit ``text`` in Titel oder Beschreibung; beide sind verschlüsselt (#1695), also Suche im Speicher."""
    return protokolle.filter(pk__in=treffer_im_speicher(protokolle, text, "title", "description"))


def tagesordnung(meeting: FactionMeeting) -> list[FactionAgendaItem]:
    """Öffentlicher Teil der Tagesordnung; das Abstimmungsergebnis kommt aus ``FactionDecision``."""
    return oeffentliche_tops(
        meeting,
        meeting.agenda_items.filter(visibility="public", proposal_status="active")
        .select_related("decision")
        .order_by("order", "number"),
    )


def eintraege(meeting: FactionMeeting, tops: list[FactionAgendaItem]) -> QuerySet[FactionProtocolEntry]:
    """Einträge zu diesen TOPs. Einträge ohne TOP können interne Notizen sein und gehören nie dazu."""
    return (
        FactionProtocolEntry.objects.filter(meeting=meeting, agenda_item__in=tops)
        .select_related("agenda_item", "speaker__user")
        .order_by("order", "created_at")
    )


def nachbarn(meeting: FactionMeeting) -> tuple[FactionMeeting | None, FactionMeeting | None]:
    """Vorheriges und nächstes veröffentlichtes Protokoll derselben Organisation."""
    weitere = oeffentliche_protokolle().filter(organization=meeting.organization)
    return (
        weitere.filter(start__lt=meeting.start).order_by("-start").first(),
        weitere.filter(start__gt=meeting.start).order_by("start").first(),
    )
