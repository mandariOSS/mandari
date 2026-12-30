# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ablauf „Ergebnis“ (Issue #1839): Was in der Sitzung herauskam, kommt aus dem Ratsinformationssystem an die Position.

Gesetzt wird nur ein leeres Ergebnis (``outcome_source="ris"``); berichtigt das RIS seine Angabe, zieht es mit. Trägt ein
Mitglied das Ergebnis ein, gilt dessen Eintrag, und das RIS ändert nichts mehr daran.

Weicht das Ergebnis von der eigenen Position ab (Zustimmung ↔ abgelehnt, Ablehnung ↔ angenommen), zeigt die Vorbereitung
einen Hinweis, und wer damit befasst war, bekommt je Sitzung eine Nachricht. Für länger vergangene Sitzungen entsteht
kein Hinweis: Beim ersten Lauf kommen Ergebnisse vieler Monate auf einmal.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final, cast

from django.db import transaction
from django.db.models import Q
from django.urls import reverse

from . import ERGEBNIS, aufgaben, eingeschaltet

if TYPE_CHECKING:
    from apps.tenants.models import Membership, Organization
    from apps.work.meetings.models import AgendaItemPosition
    from insight_core.models import OParlAgendaItem

#: So weit zurück kommen Ergebnisse noch an die Positionen (Niederschriften erscheinen oft erst Monate später)
ZEITRAUM: Final = timedelta(days=365)
#: So lange nach der Sitzung ist eine Abweichung einen Hinweis wert
HINWEIS_ZEITRAUM: Final = timedelta(days=60)

#: Ergebnis der Abstimmung laut Quelle (``mandari:vote``) → ``AgendaItemPosition.outcome``
_AUS_ABSTIMMUNG: Final[dict[str, str]] = {
    "approved": "accepted",
    "rejected": "rejected",
    "deferred": "deferred",
    "withdrawn": "withdrawn",
    "noted": "noted",
}
#: Begriff aus dem Ergebnistext (``insight_core.services.ergebnis``) → ``AgendaItemPosition.outcome``
_AUS_TEXT: Final[dict[str, str]] = {
    "beschlossen": "accepted",
    "abgelehnt": "rejected",
    "vertagt": "deferred",
    "verwiesen": "referred",
    "abgesetzt": "withdrawn",
    "kenntnis": "noted",
}


def ergebnis_aus_ris(punkt: OParlAgendaItem) -> str:
    """
    Ergebnis des Ratspunkts als Wert von ``outcome``, leer ohne eindeutige Angabe. Die Abstimmung der Quelle geht vor,
    dann der Ergebnistext, zuletzt das daraus abgeleitete Ergebnis des Ingestors.
    """
    from insight_core.services.ergebnis import einordnen

    if punkt.vote_result:
        return _AUS_ABSTIMMUNG.get(punkt.vote_result, "")
    return _AUS_TEXT.get(einordnen(punkt.result), "") or _AUS_ABSTIMMUNG.get(punkt.vote_result_derived or "", "")


def weicht_ab(position: str, outcome: str) -> bool:
    """Hat das Gremium anders entschieden, als die Fraktion wollte? Vertagung und Verweisung entscheiden nichts."""
    return (position in ("for", "amended") and outcome == "rejected") or (
        position == "against" and outcome == "accepted"
    )


def abgleichen(organization: Organization, *, jetzt: datetime) -> int:
    """Ergebnisse an die Positionen vergangener Sitzungen setzen; Zahl der geänderten Positionen."""
    from apps.work.meetings.models import AgendaItemPosition
    from apps.work.meetings.services import position_senden

    if not eingeschaltet(organization, ERGEBNIS):
        return 0
    RIS = AgendaItemPosition.OUTCOME_SOURCE_RIS
    geaendert = 0
    abweichungen: list[AgendaItemPosition] = []
    for position in (
        AgendaItemPosition.objects.filter(
            Q(outcome="") | Q(outcome_source=RIS),
            organization=organization,
            agenda_item__meeting__start__lte=jetzt,
            agenda_item__meeting__start__gte=jetzt - ZEITRAUM,
        )
        .filter(~Q(position="open") | Q(reasoning_encrypted__isnull=False) | Q(speaker__isnull=False))
        .select_related("agenda_item__meeting", "organization", "set_by__user")
        .order_by("agenda_item__meeting__start", "agenda_item__order")
    ):
        punkt = position.agenda_item
        outcome = ergebnis_aus_ris(punkt)
        deviation = ""
        if weicht_ab(position.position, outcome):
            frisch = punkt.meeting.start is not None and punkt.meeting.start >= jetzt - HINWEIS_ZEITRAUM
            deviation = position.deviation or ("open" if frisch else "")
        if (outcome, deviation) == (position.outcome, position.deviation):
            continue
        # Nur, wenn seit dem Lesen niemand etwas eingetragen hat
        gesetzt = AgendaItemPosition.objects.filter(
            pk=position.pk, position=position.position, outcome=position.outcome, outcome_source=position.outcome_source
        ).update(outcome=outcome, outcome_source=RIS if outcome else "", deviation=deviation)
        if not gesetzt:
            continue
        geaendert += 1
        neu = deviation == "open" and position.deviation != "open"
        position.outcome, position.outcome_source, position.deviation = outcome, RIS if outcome else "", deviation
        position_senden(position)
        if neu:
            abweichungen.append(position)
    if abweichungen:
        _melden(organization, abweichungen)
    return geaendert


def _befasste(positionen: Iterable[AgendaItemPosition]) -> dict[Any, set[Membership]]:
    """Je Ratspunkt: Zuständige der Aufgabe „Position vorschlagen“, wer redet und wer die Position eingetragen hat."""
    from apps.work.tasks.models import Task

    je_punkt: dict[Any, set[Membership]] = {}
    for position in positionen:
        je_punkt[position.agenda_item_id] = {m for m in (position.set_by, position.speaker) if m is not None}
    for task in (
        Task.objects.filter(
            organization__in={p.organization_id for p in positionen},
            anlass__in=(Task.ANLASS_POSITION, Task.ANLASS_REDE),
            related_agenda_item__in=je_punkt,
        )
        .select_related("assigned_to__user")
        .prefetch_related("weitere_zustaendige__user")
    ):
        je_punkt[task.related_agenda_item_id].update(task.zustaendige())
    return je_punkt


def _melden(organization: Organization, positionen: list[AgendaItemPosition]) -> None:
    """Je Person und Sitzung eine Nachricht; nichtöffentliche Punkte nur an Vereidigte und ohne Titel."""
    from apps.work.faction.visibility import can_view_internal
    from apps.work.notifications.models import NotificationType
    from apps.work.notifications.services import NotificationHub

    befasst = _befasste(positionen)
    je_sitzung: dict[tuple[Any, Membership], list[AgendaItemPosition]] = {}
    for position in positionen:
        punkt = position.agenda_item
        for person in befasst[punkt.pk]:
            if not person.is_active or person.is_guest or not person.has_permission("meetings.prepare"):
                continue
            if punkt.public or cast(Any, can_view_internal)(person):
                je_sitzung.setdefault((punkt.meeting_id, person), []).append(position)
    for (meeting_id, person), eintraege in je_sitzung.items():
        erster = eintraege[0].agenda_item
        wo = f"{erster.meeting.bezeichnung()} am {aufgaben.tag(erster.meeting.start)}"
        if len(eintraege) > 1:
            text = (
                f"{wo}: Bei {len(eintraege)} Tagesordnungspunkten hat das Gremium anders entschieden als die Fraktion."
            )
        elif erster.public:
            name = " ".join((erster.name or f"TOP {erster.number or ''}").split())
            text = (
                f"{wo}: „{name[:150]}“ – {eintraege[0].get_outcome_display()}. "
                f"Position der Fraktion: {eintraege[0].position_anzeige}."
            )
        else:
            text = f"{wo}: Bei einem nichtöffentlichen TOP hat das Gremium anders entschieden als die Fraktion."
        link = reverse("work:meeting_prepare", kwargs={"org_slug": organization.slug, "meeting_id": meeting_id})
        cast(Any, NotificationHub).send(
            recipient=person,
            notification_type=NotificationType.MEETING_UPDATED,
            title="Ergebnis weicht von der Position ab",
            message=text,
            link=f"{link}#top-{erster.pk}",
            metadata={"meeting_id": str(meeting_id), "abweichung": True},
        )


@transaction.atomic
def zur_kenntnis(organization: Organization, agenda_item: OParlAgendaItem) -> dict[str, Any]:
    """Hinweis auf ein abweichendes Ergebnis bestätigen; die Position bleibt, wie sie ist."""
    from apps.work.meetings.models import AgendaItemPosition
    from apps.work.meetings.services import PreparationError, position_senden

    position = (
        AgendaItemPosition.objects.select_for_update()
        .filter(organization=organization, agenda_item=agenda_item, deviation="open")
        .first()
    )
    if position is None:
        raise PreparationError("Der Hinweis ist schon bestätigt.")
    position.deviation = "acknowledged"
    position.save(update_fields=["deviation"])
    return position_senden(position)
