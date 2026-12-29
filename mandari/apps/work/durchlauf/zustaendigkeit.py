# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ablauf „Zuständigkeit“ (Issue #1839): Aus einem angenommenen Vorschlag wird die Aufgabe „Position vorschlagen“.

Zuständig sind die Mitglieder, die im beratenden Gremium sitzen (zugeordnete Gremien und Mandate laut RIS); eine Person
steht vorn: die mit den wenigsten offenen Aufgaben dieser Art, damit nicht eine alle bekommt. Sitzt niemand im Gremium,
übernehmen Vorstand und Vorsitz. Zu einem nichtöffentlichen TOP sind nur Vereidigte zuständig.

Fällig ist die Aufgabe am Tag vor der Fraktionssitzung. Sie erledigt sich, sobald eine Position eingetragen ist
(:func:`position_eingetragen`) oder die Fraktion beschlossen hat.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from functools import partial
from typing import TYPE_CHECKING, Any, cast

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from . import ZUSTAENDIGKEIT, aufgaben, eingeschaltet

if TYPE_CHECKING:
    from uuid import UUID

    from apps.tenants.models import Membership, Organization
    from apps.work.faction.models import FactionAgendaItem
    from apps.work.meetings.models import AgendaItemPosition
    from apps.work.tasks.models import Task
    from hub.ris.recherche import Beratung


def angenommen(items: Iterable[FactionAgendaItem]) -> None:
    """Angenommene Vorschläge aus dem RIS einer Sitzung: Aufgaben nach dem Festschreiben im Hintergrund anlegen."""
    from apps.work.background_tasks import positionsaufgaben_task
    from apps.work.faction.models import FactionAgendaItem

    aus_dem_ris = [item for item in items if item.proposal_source == FactionAgendaItem.PROPOSAL_SOURCE_RIS]
    if not aus_dem_ris:
        return
    organization = aus_dem_ris[0].meeting.organization
    if eingeschaltet(organization, ZUSTAENDIGKEIT):
        kennungen = [str(item.pk) for item in aus_dem_ris]
        transaction.on_commit(partial(positionsaufgaben_task.enqueue, str(organization.pk), kennungen))


def aufgaben_anlegen(organization: Organization, item_ids: Sequence[Any]) -> list[Task]:
    """
    Je angenommenem TOP eine Aufgabe, höchstens einmal (auch bei Wiederholung). TOPs vergangener Sitzungen, ohne Vorlage
    oder mit schon eingetragener Position bekommen keine.
    """
    from apps.work.faction.models import FactionAgendaItem
    from apps.work.meetings.models import AgendaItemPosition
    from apps.work.meetings.selectors import organization_bodies
    from apps.work.tasks.models import Task
    from hub.ris import recherche

    bodies = organization_bodies(organization)
    if bodies is None or not eingeschaltet(organization, ZUSTAENDIGKEIT):
        return []
    items = list(
        FactionAgendaItem.objects.filter(
            pk__in=list(item_ids),
            meeting__organization=organization,
            proposal_status="active",
            proposal_source=FactionAgendaItem.PROPOSAL_SOURCE_RIS,
            meeting__start__gt=timezone.now(),
        )
        .exclude(tasks__anlass=Task.ANLASS_POSITION)
        .select_related("meeting__organization", "parent")
        .prefetch_related("related_papers")
        .order_by("order")
    )
    vorlagen = {item.pk: list(item.related_papers.all()) for item in items}
    items = [item for item in items if vorlagen[item.pk]]
    if not items:
        return []
    stand = recherche.naechste_beratungen(bodies, [v[0] for v in vorlagen.values() if v], heute=timezone.now())
    vorhanden = set(
        AgendaItemPosition.objects.filter(
            organization=organization, agenda_item__in=[i.related_agenda_item_id for i in items]
        )
        .exclude(position="open")
        .values_list("agenda_item_id", flat=True)
    )
    besetzung = _Besetzung(organization)
    kurz = _kurzfassungen(organization, [v[0] for v in vorlagen.values() if v])
    angelegt: list[Task] = []
    for item in items:
        if item.related_agenda_item_id in vorhanden:
            continue
        vorlage = vorlagen[item.pk][0]
        zustaendig = besetzung.fuer(item, stand[vorlage.pk])
        if not zustaendig:
            continue
        task = _anlegen(organization, item, vorlage, stand[vorlage.pk], zustaendig, kurz.get(str(vorlage.pk), ""))
        if task is not None:
            besetzung.zahl[zustaendig[0].pk] += 1
            angelegt.append(task)
    je_person: dict[Membership, list[Task]] = {}
    for task in angelegt:
        for person in task.zustaendige():
            je_person.setdefault(person, []).append(task)
    if je_person:
        aufgaben.zuteilung_melden(organization, je_person, was="Position vorschlagen")
    return angelegt


class _Besetzung:
    """Wer in welchem Gremium sitzt und wie viele offene Aufgaben dieser Art hat; einmal je Lauf gelesen."""

    def __init__(self, organization: Organization) -> None:
        from apps.common.permissions import PermissionChecker
        from apps.tenants.models import Membership
        from apps.work.faction.invitations import get_board_members
        from apps.work.tasks.models import Task
        from hub.ris import selectors as ris

        mitglieder = Membership.objects.filter(organization=organization, is_active=True, is_guest=False)
        self._mitglieder: list[Membership] = [
            m
            for m in mitglieder.select_related("user", "oparl_person").prefetch_related(
                "oparl_committees", "roles__permissions", "individual_permissions", "denied_permissions"
            )
            if cast(Any, PermissionChecker)(m).has_permission("meetings.prepare")
        ]
        personen = {m.pk: m.oparl_person_id for m in self._mitglieder if m.oparl_person_id}
        mandate = ris.current_organization_ids_by_person(personen.values())
        self._sitze: dict[Any, set[UUID]] = {
            m.pk: {g.pk for g in m.oparl_committees.all()} | mandate.get(cast(Any, personen.get(m.pk)), set())
            for m in self._mitglieder
        }
        vorstand = {m.pk for m in cast(Any, get_board_members)(organization)}
        self._vorstand = [m for m in self._mitglieder if m.pk in vorstand]
        self.zahl: Counter[Any] = Counter(
            Task.objects.filter(organization=organization, anlass=Task.ANLASS_POSITION, is_completed=False).values_list(
                "assigned_to_id", flat=True
            )
        )

    def fuer(self, item: FactionAgendaItem, beratung: Beratung) -> list[Membership]:
        from apps.work.faction.visibility import can_view_item

        gremien = beratung.gremium_ids
        im_gremium = [m for m in self._mitglieder if gremien & self._sitze[m.pk] and can_view_item(item, m)]
        auswahl = im_gremium or [m for m in self._vorstand if can_view_item(item, m)]
        return sorted(auswahl, key=lambda m: (self.zahl[m.pk], m.user.get_display_name().lower(), str(m.pk)))


def _kurzfassungen(organization: Organization, vorlagen: Iterable[Any]) -> dict[str, str]:
    """Vorhandene Zusammenfassungen der Vorlagen, wenn die Organisation KI nutzt; es entsteht keine neue."""
    from insight_core.services.kurzfassung import vorschauen

    return vorschauen(vorlagen) if organization.ai_enabled else {}


def _anlegen(
    organization: Organization,
    item: FactionAgendaItem,
    vorlage: Any,
    beratung: Beratung,
    zustaendig: list[Membership],
    kurz: str,
) -> Task | None:
    from apps.work.tasks.models import Task

    punkt = item.related_agenda_item
    sitzung = punkt.meeting if punkt is not None else beratung.meeting
    wo = beratung.gremium
    if sitzung is not None and sitzung.start is not None:
        wo = f"{wo} am {aufgaben.tag(sitzung.start)}" if wo else aufgaben.tag(sitzung.start)
    saetze = [f"Vorlage {vorlage.reference}." if vorlage.reference else "", f"Beratung: {wo}." if wo else ""]
    saetze.append(f"Die Fraktion berät am {aufgaben.tag(item.meeting.start)}.")
    if punkt is not None:
        saetze.append("Tragen Sie die Position in der Sitzungsvorbereitung ein, dann ist die Aufgabe erledigt.")
    text = " ".join(s for s in saetze if s)
    if kurz:
        text += f"\n\nKurzfassung (von KI erstellt): {kurz}"
    task = Task(
        organization=organization,
        title=aufgaben.titel("Position vorschlagen", item.title),
        description=text[:2000],
        assigned_to=zustaendig[0],
        due_date=aufgaben.vortag(item.meeting.start),
        anlass=Task.ANLASS_POSITION,
        related_faction_meeting=item.meeting,
        related_faction_agenda_item=item,
        related_agenda_item=punkt,
        related_meeting=sitzung,
    )
    try:
        with transaction.atomic():
            return aufgaben.anlegen(task, zustaendig[1:])
    except IntegrityError:
        # Ein zweiter Lauf war schneller
        return None


# =============================================================================
# Erledigen
# =============================================================================


def position_eingetragen(position: AgendaItemPosition, membership: Membership | None) -> None:
    """Die Position steht: offene Aufgaben „Position vorschlagen“ zu diesem Ratspunkt sind erledigt."""
    from apps.work.tasks.models import Task

    if position.position == "open":
        return
    for task in Task.objects.filter(
        Q(related_agenda_item=position.agenda_item_id)
        | Q(related_faction_agenda_item__related_agenda_item=position.agenda_item_id),
        organization=position.organization_id,
        anlass=Task.ANLASS_POSITION,
        is_completed=False,
    ):
        aufgaben.schliessen(task, membership, "Die Position ist eingetragen.")


def _offene(item: FactionAgendaItem) -> Any:
    from apps.work.tasks.models import Task

    return Task.objects.filter(related_faction_agenda_item=item, anlass=Task.ANLASS_POSITION, is_completed=False)


def _beschlossen(sender: Any, instance: Any, raw: bool = False, **kwargs: Any) -> None:
    if raw:
        return
    for task in _offene(instance.agenda_item):
        aufgaben.schliessen(task, instance.recorded_by, "Die Fraktion hat beschlossen.")


def _entfallen(sender: Any, instance: FactionAgendaItem, **kwargs: Any) -> None:
    if instance.proposal_source:
        for task in _offene(instance):
            aufgaben.schliessen(task, None, "Der TOP der Fraktionssitzung ist entfallen.")


def register() -> None:
    from django.db.models.signals import post_save, pre_delete

    from apps.work.faction.models import FactionAgendaItem, FactionDecision

    post_save.connect(_beschlossen, sender=FactionDecision, dispatch_uid="durchlauf_beschlossen")
    pre_delete.connect(_entfallen, sender=FactionAgendaItem, dispatch_uid="durchlauf_top_entfallen")
