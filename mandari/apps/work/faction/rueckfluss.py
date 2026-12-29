# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Was die Fraktionssitzungen zu einer Vorlage beschlossen und notiert haben (Issue #1826).

Der Reiter „Beratungsverlauf“ der Sitzungsvorbereitung (``apps.work.meetings.verlauf``) zeigt neben den Beratungen der
Gremien auch die der eigenen Fraktion: Datum, TOP, Beschluss, Beschlusstext und Notizen, mit dem Weg in die Sitzung.
Gezeigt wird nur, was die Person auch in der Fraktionssitzung sieht: Recht auf Fraktionssitzungen, sichtbare Sitzung
(``sitzungsarten.sichtbar_fuer``) und bei nichtöffentlichen TOPs die Vereidigung; sonst fehlt die Station ganz.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

if TYPE_CHECKING:
    from apps.tenants.models import Membership
    from insight_core.models import OParlPaper

#: Ergebnis der Abstimmung (``FactionDecision``) → Position der Vorbereitung (``AgendaItemPosition``)
POSITION_AUS_BESCHLUSS: Final[dict[str, str]] = {
    "accepted": "for",
    "rejected": "against",
    "postponed": "defer",
    "modified": "amended",
}
#: Notizen im Verlauf gekürzt; vollständig stehen sie in der Sitzung
NOTIZ_LAENGE: Final = 600


@dataclass(frozen=True)
class Fraktionsberatung:
    """Eine Beratung der Vorlage in einer Fraktionssitzung, wie die Person sie sehen darf."""

    beginn: datetime
    sitzung: str
    nummer: str
    intern: bool
    beschluss: str
    beschlusstext: str
    position: str
    notiz: str
    url: str

    @property
    def steht_an(self) -> bool:
        return self.beginn > timezone.now()


def _notiz(item: Any) -> str:
    from apps.work.motions.import_text import html_to_text

    text = " ".join(html_to_text(item.notes_html).split()) if item.notes_encrypted else ""
    return text if len(text) <= NOTIZ_LAENGE else text[:NOTIZ_LAENGE].rsplit(" ", 1)[0] + " …"


def beratungen_der_fraktion(
    membership: Membership | None, paper: OParlPaper, punkte: Collection[Any] = ()
) -> list[Fraktionsberatung]:
    """
    Beratungen der Vorlage in Fraktionssitzungen der Organisation des Mitglieds, die früheste zuerst. ``punkte`` sind
    die Tagesordnungspunkte ihres Beratungsverlaufs: Ein TOP kann nur mit dem Ratspunkt verknüpft sein. Abgesagte
    Sitzungen, offene und abgelehnte Vorschläge zählen nicht.
    """
    from .models import FactionAgendaItem, FactionMeeting
    from .sitzungsarten import sichtbar_fuer
    from .visibility import can_view_internal, is_item_internal

    if membership is None or not membership.has_permission("faction.view_public"):
        return []
    sichtbar = sichtbar_fuer(membership, FactionMeeting.objects.exclude(status="cancelled")).values("pk")
    items = (
        FactionAgendaItem.objects.filter(
            Q(related_papers=paper) | Q(related_agenda_item__in=list(punkte)),
            meeting__in=sichtbar,
            proposal_status="active",
        )
        .select_related("meeting__organization", "meeting__meeting_type", "parent", "decision")
        .distinct()
    )
    intern_erlaubt = can_view_internal(membership)
    beratungen = []
    for item in items:
        intern = is_item_internal(item)
        if intern and not intern_erlaubt:
            continue
        beschluss = item.recorded_decision
        beratungen.append(
            Fraktionsberatung(
                beginn=item.meeting.start,
                sitzung=item.meeting.meeting_type.name,
                nummer=item.number,
                intern=intern,
                beschluss=beschluss.get_result_display() if beschluss else "",
                beschlusstext=" ".join((beschluss.decision_text or "").split()) if beschluss else "",
                position=POSITION_AUS_BESCHLUSS.get(beschluss.result, "") if beschluss else "",
                notiz=_notiz(item),
                url=reverse(
                    "work:faction_detail",
                    kwargs={"org_slug": item.meeting.organization.slug, "meeting_id": item.meeting_id},
                )
                + f"?top={item.pk}",
            )
        )
    return sorted(beratungen, key=lambda b: (b.beginn, b.nummer))
