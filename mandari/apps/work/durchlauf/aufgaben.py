# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Aufgaben, die Work selbst anlegt (Issue #1839): anlegen, umhängen und schließen, ohne dass ein Mitglied handelt.

Anders als ``apps.work.tasks.services`` benachrichtigt hier nichts je Aufgabe: Eine Fraktion nimmt oft Dutzende Vorlagen
auf einmal an, die Zuständigen bekommen dann eine Nachricht mit der Zahl (:func:`zuteilung_melden`).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

from django.urls import reverse
from django.utils import timezone

if TYPE_CHECKING:
    from apps.tenants.models import Membership, Organization
    from apps.work.tasks.models import Task

#: Titel einer Aufgabe (``Task.title``)
TITEL_LAENGE = 200


def titel(anfang: str, name: str) -> str:
    return f"{anfang}: {' '.join(name.split())}"[:TITEL_LAENGE]


def vortag(beginn: datetime) -> date:
    """Fällig am Tag vor der Sitzung, nie in der Vergangenheit."""
    return max(timezone.localdate(beginn) - timedelta(days=1), timezone.localdate())


def tag(wert: datetime | None) -> str:
    return timezone.localtime(wert).strftime("%d.%m.%Y") if wert else "ohne Termin"


def _protokoll(task: Task, actor: Membership | None, art: str, content: str = "", **details: Any) -> None:
    from apps.work.tasks.activity import log_activity

    if actor is None:
        details["auto"] = True
    cast(Any, log_activity)(task, actor, art, content=content, details=details)


def anlegen(task: Task, weitere: Iterable[Membership] = ()) -> Task:
    """Vorbereitete Aufgabe ans Ende der Spalte stellen; für die Organisation sichtbar wie die aus der Vorbereitung."""
    from apps.work.tasks import selectors

    task.visibility = "organization"
    task.position = selectors.next_position(task.organization, task.status)
    task.save()
    auswahl = [m for m in weitere if m.pk != task.assigned_to_id]
    if auswahl:
        task.weitere_zustaendige.set(auswahl)
    _protokoll(task, None, "created")
    return task


def schliessen(task: Task, actor: Membership | None = None, grund: str = "") -> bool:
    """Offene Aufgabe erledigen; ``grund`` steht im Verlauf der Aufgabe. Ohne Nachricht."""
    if task.is_completed:
        return False
    task.is_completed = True
    task.completed_at = timezone.now()
    task.status = "done"
    task.save(update_fields=["status", "is_completed", "completed_at", "updated_at"])
    if grund:
        _protokoll(task, None, "comment", content=grund)
    _protokoll(task, actor, "completed")
    return True


def umhaengen(task: Task, person: Membership) -> bool:
    """Aufgabe einer anderen Person geben; eine schon erledigte wird für sie wieder geöffnet."""
    if task.assigned_to_id == person.pk and not task.is_completed:
        return False
    vorher = task.assigned_to
    if task.is_completed:
        task.is_completed = False
        task.completed_at = None
        task.status = "todo"
    task.assigned_to = person
    task.save(update_fields=["assigned_to", "status", "is_completed", "completed_at", "updated_at"])
    if vorher is None or vorher.pk != person.pk:
        _protokoll(
            task,
            None,
            "assigned",
            old=vorher.user.get_display_name() if vorher is not None else "—",
            new=person.user.get_display_name(),
            field="assigned_to",
        )
    return True


def zuteilung_melden(organization: Organization, je_person: dict[Membership, list[Task]], *, was: str) -> None:
    """
    Je Person eine Nachricht: bei einer Aufgabe wie „Neue Aufgabe zugewiesen“, bei mehreren mit der Zahl. Aufgaben aus
    nichtöffentlichen TOPs nennt sie nie beim Titel, denn sie geht bei Abwesenheit auch an die Vertretung.
    """
    from apps.work.notifications.models import NotificationType
    from apps.work.notifications.services import NotificationHub

    board = reverse("work:tasks", kwargs={"org_slug": organization.slug})
    for person, tasks in je_person.items():
        if len(tasks) == 1:
            task = tasks[0]
            text = (
                f"Ihnen wurde eine Aufgabe aus einem nichtöffentlichen TOP zugewiesen: {was}."
                if task.noe_top or not _oeffentlicher_punkt(task)
                else f"Ihnen wurde die Aufgabe „{task.title}“ zugewiesen."
            )
            link = f"{board}?open={task.pk}"
            merkmal: dict[str, Any] = {"task_id": str(task.pk)}
        else:
            text = f"Ihnen wurden {len(tasks)} Aufgaben zugewiesen: {was}."
            link, merkmal = board, {"task_ids": [str(task.pk) for task in tasks]}
        cast(Any, NotificationHub).send(
            recipient=person,
            notification_type=NotificationType.TASK_ASSIGNED,
            title="Neue Aufgabe zugewiesen" if len(tasks) == 1 else "Neue Aufgaben zugewiesen",
            message=text,
            link=link,
            metadata=merkmal,
        )


def _oeffentlicher_punkt(task: Task) -> bool:
    punkt = task.related_agenda_item
    return punkt is None or bool(punkt.public)
