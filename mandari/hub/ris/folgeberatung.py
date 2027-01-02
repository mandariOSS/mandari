# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Dieselbe Vorlage im nächsten Gremium (Issue #1839): kommende Tagesordnungspunkte zu schon beratenen Vorlagen und die
Frage, ob seither eine neue Fassung oder ein Änderungsantrag dazugekommen ist.

Eine neue Fassung liefern Ratsinformationssysteme auf zwei Wegen: als Folgevorlage (OParl ``subordinatedPaper`` oder
``relatedPaper``, etwa „V/0123/2026/1. Ergänzung“) oder als Datei an derselben Vorlage („Neufassung“, „Austauschseite“).
Beschlussauszüge, Niederschriften und Stellungnahmen kommen nach fast jeder Beratung hinzu und zählen nicht.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Final

from django.utils import timezone

from insight_core.models import OParlAgendaItem, OParlPaper, withdrawn_q

from . import selectors as ris

if TYPE_CHECKING:
    from uuid import UUID

    from .selectors import Bodies

#: Wörter, an denen Titel, Art oder Dateiname eine neue Fassung oder einen Änderungsantrag erkennen lassen
_NEUE_FASSUNG: Final = re.compile(
    r"änderungsantr|änderungsvorlage|ergänzung|neufassung|neue fassung|geänderte|aktualisiert|austausch|tischvorlage"
    r"|\b\d+\.\s*(fassung|änderung|version)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Folgeberatung:
    """Eine Vorlage, die unter ``vorher`` beraten wurde und unter ``punkt`` wieder ansteht."""

    vorher: UUID
    paper_id: UUID
    punkt: OParlAgendaItem


def folgeberatungen(bodies: Bodies, vorher: Iterable[UUID], *, jetzt: datetime) -> list[Folgeberatung]:
    """
    Kommende Tagesordnungspunkte derselben Vorlagen wie unter den Punkten ``vorher``, nach Sitzungsbeginn. Abgesagte
    Sitzungen, gelöschte Punkte und zurückgenommene Beratungen zählen nicht. Vier Abfragen für alle Punkte.
    """
    adressen = dict(OParlAgendaItem.objects.filter(pk__in=list(vorher)).values_list("external_id", "pk"))
    if not adressen:
        return []
    bisher: dict[UUID, set[UUID]] = {}
    for paper_id, adresse in (
        ris.consultations_for_agenda_items(adressen)
        .exclude(withdrawn_q())
        .values_list("paper_id", "agenda_item_external_id")
    ):
        if paper_id is not None and adresse in adressen:
            bisher.setdefault(paper_id, set()).add(adressen[adresse])
    if not bisher:
        return []
    weitere: dict[str, set[UUID]] = {}
    for paper_id, adresse in (
        ris.consultations_at_other_agenda_items(bisher, adressen)
        .exclude(withdrawn_q())
        .values_list("paper_id", "agenda_item_external_id")
    ):
        if paper_id is not None and adresse:
            weitere.setdefault(adresse, set()).add(paper_id)
    punkte = (
        OParlAgendaItem.objects.filter(
            external_id__in=list(weitere),
            deleted=False,
            meeting__deleted=False,
            meeting__cancelled=False,
            meeting__start__gt=jetzt,
            meeting__body__in=bodies,
        )
        .exclude(withdrawn_q())
        .select_related("meeting")
        .order_by("meeting__start", "pk")
    )
    return [
        Folgeberatung(vorher=frueher, paper_id=paper_id, punkt=punkt)
        for punkt in punkte
        for paper_id in sorted(weitere[punkt.external_id])
        for frueher in sorted(bisher[paper_id])
    ]


def _tag(wert: date | datetime | None) -> date | None:
    if isinstance(wert, datetime):
        return timezone.localdate(wert) if timezone.is_aware(wert) else wert.date()
    return wert


@dataclass(frozen=True)
class Fassung:
    """Neue Fassung, Ergänzung oder Änderungsantrag: eine Folgevorlage oder (ohne ``vorlage``) eine Datei der Vorlage."""

    tag: date
    name: str
    vorlage: OParlPaper | None = None


def fassungen(
    paper: OParlPaper, seit: date, *, verbunden: Mapping[str, Sequence[OParlPaper]] | None = None
) -> list[Fassung]:
    """
    Fassungen, Ergänzungen und Änderungsanträge zur Vorlage nach dem Tag ``seit``, die früheste zuerst. ``verbunden``
    sind ihre verbundenen Vorlagen, wenn sie schon geladen sind (``selectors.related_public_papers``). Bis zu zwei
    Abfragen.
    """
    verbunden = ris.related_public_papers(paper) if verbunden is None else verbunden
    funde: list[Fassung] = []
    for vorlage in {v.pk: v for v in (*verbunden["subordinatedPaper"], *verbunden["relatedPaper"])}.values():
        tag = _tag(vorlage.date)
        merkmal = f"{vorlage.paper_type or ''} {vorlage.name or ''} {vorlage.reference or ''}"
        if tag is not None and tag > seit and _NEUE_FASSUNG.search(merkmal):
            name = vorlage.reference or " ".join((vorlage.name or "").split())[:80]
            funde.append(Fassung(tag, name, vorlage))
    for datei in paper.files.filter(deleted=False).only("name", "file_name", "file_date", "oparl_created"):
        tag = _tag(datei.file_date) or _tag(datei.oparl_created)
        name = " ".join((datei.name or datei.file_name or "").split())
        if tag is not None and tag > seit and _NEUE_FASSUNG.search(name):
            funde.append(Fassung(tag, name[:80]))
    return sorted(funde, key=lambda fassung: (fassung.tag, fassung.name))


def neue_fassung(paper_id: UUID, seit: date) -> str:
    """
    Bezeichnung der ersten Fassung, Ergänzung oder des Änderungsantrags zur Vorlage nach dem Tag ``seit``, sonst leer:
    „V/0123/2026/1 vom 05.02.2026“ bzw. der Dateiname mit Datum. Höchstens drei Abfragen.
    """
    paper = OParlPaper.objects.filter(pk=paper_id).only("external_id", "body", "raw_json").first()
    erste = next(iter(fassungen(paper, seit)), None) if paper is not None else None
    return f"{erste.name} vom {erste.tag:%d.%m.%Y}" if erste is not None else ""
