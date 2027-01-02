# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ablauf „Rede“ (Issue #1839): Steht an der Position eines Ratspunkts, wer redet, gibt es dazu genau eine Aufgabe „Rede
vorbereiten“, fällig am Tag vor der Sitzung des Gremiums.

Wechselt die Person, wandert die Aufgabe mit. Sie schließt sich mit einem Hinweis, wenn niemand mehr redet, der TOP
entfällt oder die Sitzung abgesagt ist; rückt die Sitzung vor, rückt die Frist mit. Wer die Rede vorbereitet hat,
erledigt die Aufgabe selbst.

Angelegt und umgehängt wird nur, wenn gerade festgelegt wurde, wer redet (``neu``). Der stündliche Lauf zieht nur
Absagen und Termine nach: Eine von Hand weitergegebene oder gelöschte Aufgabe bleibt, wie sie ist.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django.db import IntegrityError, transaction
from django.utils import timezone

from . import REDE, aufgaben, eingeschaltet

if TYPE_CHECKING:
    from apps.work.meetings.models import AgendaItemPosition
    from apps.work.tasks.models import Task


def _entfallen(punkt: Any) -> str:
    """Warum zu dem Ratspunkt nicht mehr geredet wird, sonst leer."""
    if punkt.deleted or punkt.withdrawn_by_publisher or punkt.meeting.deleted:
        return "Der Tagesordnungspunkt ist entfallen."
    if punkt.meeting.cancelled:
        return "Die Sitzung ist abgesagt."
    return ""


def _aufgabe(position: AgendaItemPosition) -> Task | None:
    from apps.work.tasks.models import Task

    return (
        Task.objects.filter(
            organization=position.organization_id,
            related_agenda_item=position.agenda_item_id,
            anlass=Task.ANLASS_REDE,
        )
        .select_related("assigned_to__user", "organization", "related_agenda_item", "related_faction_agenda_item")
        .first()
    )


def abgleichen(position: AgendaItemPosition, *, neu: bool = False) -> None:
    """Aufgabe zur Rede an diesem Ratspunkt auf den Stand bringen (siehe Modulbeschreibung)."""
    organization = position.organization
    if organization is None:
        return
    punkt = position.agenda_item
    task = _aufgabe(position)
    person = position.speaker if position.speaker is not None and position.speaker.is_active else None
    grund = "Es ist keine Rede mehr vorgesehen." if person is None else _entfallen(punkt)
    if grund:
        if task is not None:
            aufgaben.schliessen(task, None, grund)
        return
    beginn = punkt.meeting.start
    if person is None or beginn is None or beginn <= timezone.now():
        return
    if neu and eingeschaltet(organization, REDE):
        if task is None:
            task = _anlegen(position, aufgaben.vortag(beginn))
        elif not aufgaben.umhaengen(task, person):
            task = None
        if task is not None:
            aufgaben.zuteilung_melden(organization, {person: [task]}, was="Rede vorbereiten")
    elif task is not None and not task.is_completed and task.due_date and task.due_date > timezone.localdate(beginn):
        task.due_date = aufgaben.vortag(beginn)
        task.save(update_fields=["due_date", "updated_at"])


def _anlegen(position: AgendaItemPosition, faellig: Any) -> Task | None:
    from apps.work.tasks.models import Task

    punkt = position.agenda_item
    sitzung = punkt.meeting
    text = f"{sitzung.bezeichnung()} am {aufgaben.tag(sitzung.start)}"
    if punkt.number:
        text += f", TOP {punkt.number}"
    task = Task(
        organization=position.organization,
        title=aufgaben.titel("Rede vorbereiten", punkt.name or f"TOP {punkt.number or ''}"),
        description=f"{text}. Position und Redebeitrag stehen in der Sitzungsvorbereitung.",
        assigned_to=position.speaker,
        due_date=faellig,
        anlass=Task.ANLASS_REDE,
        related_agenda_item=punkt,
        related_meeting=sitzung,
    )
    try:
        with transaction.atomic():
            return aufgaben.anlegen(task)
    except IntegrityError:
        return None


def alle_abgleichen(organization: Any) -> None:
    """Aufgaben zu kommenden Sitzungen nachziehen: Sitzung abgesagt oder vorgezogen, TOP entfallen."""
    from apps.work.meetings.models import AgendaItemPosition

    for position in AgendaItemPosition.objects.filter(
        organization=organization, speaker__isnull=False, agenda_item__meeting__start__gt=timezone.now()
    ).select_related("organization", "agenda_item__meeting", "speaker__user"):
        abgleichen(position)
