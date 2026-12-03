# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Lesende Zugriffe für das Aufgaben-Modul (Issue #160, Service-Layer).

Alle Querysets sind an eine Organisation gebunden; Sichtbarkeitsregeln
(privat/geteilt/organisationsweit) werden hier zentral angewendet, damit
Board, Panel, Export und Import dieselbe Grenze ziehen.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from django.db.models import Exists, OuterRef, Prefetch, Q, QuerySet
from django.utils import timezone

from apps.common.feldverschluesselung import sortiert, treffer_im_speicher
from apps.tenants.models import Membership, Organization

from .models import Task, TaskActivity, TaskLabel, TaskShare

if TYPE_CHECKING:
    from apps.work.faction.models import FactionProtocolEntry
    from apps.work.motions.models import Motion

OPEN_STATUSES = ("todo", "in_progress")
STATUSES = ("todo", "in_progress", "done")


def _base_queryset() -> QuerySet[Task]:
    """Aufgaben mit den Relationen, die Karte und Panel immer brauchen (noch ohne Organisationsfilter)."""
    return Task.objects.select_related(
        "assigned_to__user",
        "created_by__user",
        "related_meeting",
        "related_motion",
        "related_faction_meeting",
        # Sichtschutz für Aufgaben aus nichtöffentlichen TOPs (Task.noe_top, Issue #1201)
        "related_faction_agenda_item__parent",
    )


def _with_card_relations(qs: QuerySet[Task]) -> QuerySet[Task]:
    # Weitere Zuständige samt Konto: Karte und Panel nennen sie, die Rechteprüfung liest sie ohne eigene Abfrage
    return qs.prefetch_related("labels", "checklist_items", "attachments", "weitere_zustaendige__user")


def zustaendig_q(membership: Membership) -> Q:
    """
    Das Mitglied ist für die Aufgabe zuständig: zugewiesen oder eine der weiteren Zuständigen (Issue #1462).

    Die weiteren Zuständigen als Unterabfrage statt als Verbund: Ein Verbund lieferte eine Aufgabe je weiterer
    zuständiger Person einmal, und Zählungen stimmten ohne ``distinct`` nicht.
    """
    mit = Task.weitere_zustaendige.through.objects.filter(membership_id=membership.pk).values("task_id")
    return Q(assigned_to=membership) | Q(pk__in=mit)


def _with_panel_relations(qs: QuerySet[Task]) -> QuerySet[Task]:
    return _with_card_relations(qs).prefetch_related(
        Prefetch(
            "activities",
            queryset=TaskActivity.objects.select_related("actor__user").order_by("created_at"),
        )
    )


def tasks_for_organization(organization: Organization) -> QuerySet[Task]:
    """Alle Aufgaben der Organisation mit Standard-Relationen."""
    return _base_queryset().filter(organization=organization)


def card_queryset(organization: Organization) -> QuerySet[Task]:
    """Aufgaben mit allem, was die Kanban-Karte rendert (Labels, Checkliste, Anhänge)."""
    return _with_card_relations(tasks_for_organization(organization))


def panel_queryset(organization: Organization) -> QuerySet[Task]:
    """Aufgaben mit allen Relationen für das Slide-over-Panel inkl. Aktivitätsverlauf."""
    return _with_panel_relations(tasks_for_organization(organization))


def reload_for_card(task: Task) -> Task:
    """Lädt eine Aufgabe mit Karten-Relationen neu (nach Schreibzugriffen)."""
    return _with_card_relations(_base_queryset().filter(organization_id=task.organization_id)).get(id=task.id)


def reload_for_panel(task: Task) -> Task:
    """Lädt eine Aufgabe mit Panel-Relationen neu (nach Schreibzugriffen)."""
    return _with_panel_relations(_base_queryset().filter(organization_id=task.organization_id)).get(id=task.id)


def find_task(organization: Organization, task_id: Any) -> Task | None:
    """Aufgabe per ID innerhalb der Organisation, sonst ``None``."""
    return Task.objects.filter(id=task_id, organization=organization).first()


def visible_tasks(
    organization: Organization, membership: Membership, *, base: QuerySet[Task] | None = None
) -> QuerySet[Task]:
    """
    Alle Aufgaben der Organisation, die das Mitglied sehen darf.

    Sichtbar sind organisationsweite Aufgaben sowie eigene, zugewiesene und
    explizit geteilte Aufgaben. Organisationsweite Aufgaben aus einer Fraktionssitzung
    nur, wenn das Mitglied die Sitzung sieht (Sitzungsarten, Issue #1239).
    """
    qs = base if base is not None else Task.objects.filter(organization=organization)
    sitzungen = _sichtbare_sitzungen(organization, membership)
    aus_sichtbarer_sitzung = (Q(related_faction_meeting__isnull=True) | Q(related_faction_meeting__in=sitzungen)) & (
        Q(related_faction_agenda_item__isnull=True) | Q(related_faction_agenda_item__meeting__in=sitzungen)
    )
    return ohne_gesperrte_tops(
        qs.filter(
            (Q(visibility="organization") & aus_sichtbarer_sitzung)
            | Q(created_by=membership)
            | zustaendig_q(membership)
            # Freigaben zählen nur, solange die Aufgabe geteilt ist (übrig gebliebene Zeilen öffnen nichts)
            | Q(visibility="shared", shares__membership=membership)
        ),
        membership,
    ).distinct()


def noe_top_q() -> Q:
    """Aufgabe aus einem nichtöffentlichen TOP einer Fraktionssitzung, als Bedingung (``Task.noe_top`` je Zeile)."""
    return Q(related_faction_agenda_item__visibility="internal") | Q(
        related_faction_agenda_item__parent__visibility="internal"
    )


def ohne_gesperrte_tops(qs: QuerySet[Task], membership: Membership) -> QuerySet[Task]:
    """
    Aufgaben aus nichtöffentlichen TOPs einer Fraktionssitzung nur für Vereidigte: dieselbe Grenze wie
    ``Task.noe_gesperrt``, als Bedingung der Abfrage statt einer Prüfung je Zeile.

    Sie gilt auch für eigene, zugewiesene, geteilte und organisationsweite Aufgaben und am heutigen Stand: Wer nicht
    mehr vereidigt ist, sieht die Aufgabe nicht mehr, ebenso alle Nicht-Vereidigten, sobald der TOP nichtöffentlich
    wird. Unterpunkte erben den Stand vom übergeordneten TOP (eine Ebene, ``visibility.is_item_internal``). Aufgaben
    ohne Fraktions-TOP bleiben unberührt.
    """
    from apps.work.faction.visibility import is_sworn_member

    if is_sworn_member(membership):
        return qs
    return qs.exclude(noe_top_q())


def _sichtbare_sitzungen(organization: Organization, membership: Membership) -> QuerySet[Any]:
    """Kennungen der Fraktionssitzungen der Organisation, die das Mitglied sieht (Unterabfrage)."""
    from apps.work.faction.models import FactionMeeting
    from apps.work.faction.sitzungsarten import sichtbar_fuer

    return sichtbar_fuer(membership, FactionMeeting.objects.filter(organization=organization)).values("pk")


def tasks_for_motion(organization: Organization, membership: Membership, motion: Motion) -> QuerySet[Task]:
    """Mit einem Dokument verknüpfte Aufgaben, die das Mitglied sehen darf; Gastzugänge sehen keine Aufgaben."""
    if membership.is_guest:
        return Task.objects.none()
    base = (
        Task.objects.filter(organization=organization, related_motion=motion)
        .select_related("assigned_to__user")
        .prefetch_related("weitere_zustaendige__user")
    )
    return visible_tasks(organization, membership, base=base).order_by("is_completed", "due_date", "-created_at")


def tasks_for_agenda_item(organization: Organization, membership: Membership, agenda_item_id: Any) -> QuerySet[Task]:
    """
    Aufgaben aus einem TOP der Sitzungsvorbereitung (#856), die das Mitglied sehen darf.

    Gastzugänge sehen keine Aufgaben (wie bei Dokumenten). Offene zuerst, dann nach Fälligkeit. ``created_by`` wird
    mitgeladen, weil die Liste je Aufgabe ``can_edit_task`` prüft (sonst eine Abfrage je Aufgabe).
    """
    if membership.is_guest:
        return Task.objects.none()
    base = (
        Task.objects.filter(organization=organization, related_agenda_item_id=agenda_item_id)
        .select_related("assigned_to__user", "created_by")
        .prefetch_related("weitere_zustaendige__user")
    )
    return visible_tasks(organization, membership, base=base).order_by("is_completed", "due_date", "-created_at")


def task_counts_for_agenda_items(
    organization: Organization, membership: Membership, agenda_item_ids: list[Any]
) -> dict[str, int]:
    """Anzahl sichtbarer Aufgaben je TOP (Schlüssel: TOP-ID als Text) für die Reiter der Vorbereitung."""
    if membership.is_guest or not agenda_item_ids:
        return {}
    base = Task.objects.filter(organization=organization, related_agenda_item_id__in=agenda_item_ids)
    counts: dict[str, int] = {}
    # Mit der Aufgaben-ID abfragen: ``visible_tasks`` ist DISTINCT, nur die TOP-ID ergäbe höchstens 1 je TOP
    for _task_id, item_id in visible_tasks(organization, membership, base=base).values_list(
        "id", "related_agenda_item_id"
    ):
        counts[str(item_id)] = counts.get(str(item_id), 0) + 1
    return counts


def personal_tasks(membership: Membership) -> QuerySet[Task]:
    """
    Persönliche Aufgaben eines Mitglieds (Issue #420): Aufgaben, die außer dem Mitglied niemand sieht – nicht
    organisationsweit, von ihm angelegt, ihm oder niemandem zugewiesen, ohne weitere Zuständige außer ihm und mit
    niemand anderem geteilt. Sie entfallen mit der Mitgliedschaft (``services.delete_personal_tasks``).
    """
    shared_with_others = TaskShare.objects.filter(task=OuterRef("pk")).exclude(membership=membership)
    andere_zustaendige = Task.weitere_zustaendige.through.objects.filter(task_id=OuterRef("pk")).exclude(
        membership_id=membership.pk
    )
    return (
        Task.objects.filter(organization_id=membership.organization_id, created_by=membership)
        .exclude(visibility="organization")
        .filter(Q(assigned_to=membership) | Q(assigned_to__isnull=True))
        .exclude(Exists(shared_with_others))
        .exclude(Exists(andere_zustaendige))
    )


def own_tasks(membership: Membership, *, base: QuerySet[Task]) -> QuerySet[Task]:
    """
    Ansicht "Meine Aufgaben": erstellt, zugewiesen (auch als weitere zuständige Person) oder mit dem Mitglied
    geteilt; Aufgaben aus nichtöffentlichen TOPs nur für Vereidigte (:func:`ohne_gesperrte_tops`).
    """
    return ohne_gesperrte_tops(
        base.filter(
            zustaendig_q(membership) | Q(created_by=membership) | Q(visibility="shared", shares__membership=membership)
        ),
        membership,
    ).distinct()


def apply_board_filters(
    tasks: QuerySet[Task],
    *,
    search: str = "",
    priority: str = "",
    label_id: str = "",
    assignee_id: str = "",
    overdue_only: bool = False,
) -> QuerySet[Task]:
    """Such- und Detailfilter des Boards auf ein Queryset anwenden."""
    if search:
        # Titel und Beschreibung sind verschlüsselt (#1695): im Speicher suchen
        tasks = tasks.filter(pk__in=treffer_im_speicher(tasks, search, "title", "description"))
    if priority:
        tasks = tasks.filter(priority=priority)
    if label_id:
        tasks = tasks.filter(labels__id=label_id)
    if assignee_id:
        # Auch als weitere zuständige Person; über die Kennungen, damit keine Zeile doppelt erscheint
        mit = Task.weitere_zustaendige.through.objects.filter(membership_id=assignee_id).values("task_id")
        tasks = tasks.filter(Q(assigned_to__id=assignee_id) | Q(pk__in=mit))
    if overdue_only:
        tasks = tasks.filter(due_date__lt=timezone.localdate(), status__in=OPEN_STATUSES)
    return tasks


def board_columns(tasks: QuerySet[Task], *, show_completed: bool) -> dict[str, QuerySet[Task]]:
    """Aufgaben nach Kanban-Spalten gruppiert; erledigte Aufgaben begrenzt."""
    done = tasks.filter(status="done")
    return {
        "todo": tasks.filter(status="todo").order_by("position", "-priority", "due_date"),
        "in_progress": tasks.filter(status="in_progress").order_by("position", "-priority", "due_date"),
        "done": done.order_by("-completed_at", "position")[:50]
        if show_completed
        else done.order_by("-completed_at")[:10],
    }


def board_stats(tasks: QuerySet[Task]) -> dict[str, int]:
    """Kennzahlen für die Kacheln über dem Board (auf sichtbarkeitsgefilterter Basis, Issue #6)."""
    return {
        "total": tasks.count(),
        "todo": tasks.filter(status="todo").count(),
        "in_progress": tasks.filter(status="in_progress").count(),
        "done": tasks.filter(status="done").count(),
        "overdue": tasks.filter(due_date__lt=timezone.localdate(), status__in=OPEN_STATUSES).count(),
    }


def column_counts(organization: Organization) -> dict[str, int]:
    """Anzahl der Aufgaben je Spalte (für die OOB-Zähler nach Schreibzugriffen)."""
    qs = Task.objects.filter(organization=organization)
    return {
        "todo_count": qs.filter(status="todo").count(),
        "in_progress_count": qs.filter(status="in_progress").count(),
        "done_count": qs.filter(status="done").count(),
    }


def next_position(organization: Organization, status: str) -> int:
    """Nächste freie Position am Ende einer Spalte."""
    return Task.objects.filter(organization=organization, status=status).count()


def position_counters(organization: Organization) -> dict[str, int]:
    """Nächste freie Position je Spalte (für Massen-Import)."""
    return {status: next_position(organization, status) for status in STATUSES}


def column_tasks(organization: Organization, status: str, *, exclude_id: Any = None) -> list[Task]:
    """Aufgaben einer Spalte in Positionsreihenfolge (für das Nachsortieren beim Verschieben)."""
    qs = Task.objects.filter(organization=organization, status=status)
    if exclude_id is not None:
        qs = qs.exclude(id=exclude_id)
    return list(qs.order_by("position"))


def labels_for_organization(organization: Organization) -> QuerySet[TaskLabel]:
    """Alle Labels der Organisation."""
    return TaskLabel.objects.filter(organization=organization)


def labels_nach_name(organization: Organization) -> list[TaskLabel]:
    """Labels der Organisation zum Anzeigen, nach Namen (verschlüsselt, #1695: sortiert nach dem Laden)."""
    return sortiert(labels_for_organization(organization), "name")


def find_label(organization: Organization, label_id: Any) -> TaskLabel:
    """Label der Organisation (etwa nach dem Anlegen über einen Befehl); sonst ``TaskLabel.DoesNotExist``."""
    return labels_for_organization(organization).get(pk=label_id)


def find_card(organization: Organization, task_id: Any) -> Task:
    """Aufgabe mit allem, was die Karte zeichnet (etwa nach dem Anlegen über einen Befehl)."""
    return card_queryset(organization).get(pk=task_id)


def label_rows(organization: Organization) -> list[dict[str, Any]]:
    """Labels als flache Dicts (JSON-Antwort der Label-Verwaltung)."""
    zeilen = [dict(row) for row in labels_for_organization(organization).values("id", "name", "color")]
    return sorted(zeilen, key=lambda zeile: str(zeile["name"] or "").casefold())


def labels_by_name(organization: Organization) -> dict[str, TaskLabel]:
    """Labels der Organisation, indiziert nach kleingeschriebenem Namen."""
    return {label.name.lower(): label for label in labels_for_organization(organization)}


def active_members(organization: Organization) -> QuerySet[Membership]:
    """Aktive Mitglieder der Organisation (Zuweisungsliste)."""
    return organization.memberships.filter(is_active=True).select_related("user")


def assignable_members(organization: Organization) -> QuerySet[Membership]:
    """Aktive Mitglieder ohne Gastzugänge: zuständig für Aufgaben aus der Sitzungsvorbereitung (Gäste sehen keine)."""
    return active_members(organization).filter(is_guest=False)


def zustaendige_fuer_noe_aufgabe(organization: Organization, task: Task) -> list[Any]:
    """
    Kennungen der Mitglieder, die für eine Aufgabe aus einem nichtöffentlichen TOP zuständig sein können: Vereidigte,
    wie beim Anlegen in der Sitzung (``faction.sitzung.personen_und_gruppen``). Die bisher zuständige Person bleibt
    wählbar, damit sich die übrigen Felder weiter speichern lassen, auch wenn sie nicht mehr vereidigt ist.
    """
    from apps.work.faction.sitzung import personen_und_gruppen

    personen, _gruppen = personen_und_gruppen(organization, nur_vereidigte=True)
    kennungen = [m.pk for m in personen]
    if task.assigned_to_id is not None:
        kennungen.append(task.assigned_to_id)
    # Ebenso die bisherigen weiteren Zuständigen
    kennungen.extend(
        Task.weitere_zustaendige.through.objects.filter(task_id=task.pk).values_list("membership_id", flat=True)
    )
    return kennungen


def memberships_by_email(organization: Organization) -> dict[str, Membership]:
    """Aktive Mitglieder, indiziert nach kleingeschriebener E-Mail (Import-Zuordnung)."""
    return {ms.user.email.lower(): ms for ms in active_members(organization)}


def visible_task_titles(organization: Organization, membership: Membership) -> set[str]:
    """Normalisierte Titel aller sichtbaren Aufgaben (Duplikat-Regel beim Import)."""
    return {
        str(title).strip().lower() for title in visible_tasks(organization, membership).values_list("title", flat=True)
    }


def task_shares(task: Task) -> QuerySet[TaskShare]:
    """Freigaben einer Aufgabe inkl. Mitglied."""
    return TaskShare.objects.filter(task=task).select_related("membership__user")


def task_label_ids(task: Task) -> list[Any]:
    """IDs der Labels einer Aufgabe."""
    return list(task.labels.values_list("id", flat=True))


def task_activities(task: Task) -> QuerySet[TaskActivity]:
    """Aktivitätsverlauf einer Aufgabe, chronologisch."""
    return task.activities.select_related("actor__user").order_by("created_at")


def has_label(task: Task, label_id: Any) -> bool:
    """Ob ein Label bereits an der Aufgabe hängt."""
    return task.labels.filter(id=label_id).exists()


def export_queryset(organization: Organization, membership: Membership) -> QuerySet[Task]:
    """Sichtbare Aufgaben mit allen Relationen für den Export, in Board-Reihenfolge."""
    return (
        visible_tasks(organization, membership)
        .select_related("assigned_to__user", "created_by__user")
        .prefetch_related("labels", "checklist_items", "weitere_zustaendige__user")
        .order_by("status", "position", "created_at")
    )


def find_motion(organization: Organization, membership: Membership, motion_id: Any) -> Motion | None:
    """
    Dokument per ID, das das Mitglied sehen darf (Prefill "Aufgabe aus Dokument"), sonst ``None``.

    Nie aus „Nichtöffentliche Vorgänge“: Der Titel stünde sonst an der Aufgabe bei allen, die sie sehen (#873).
    """
    from django.core.exceptions import ValidationError

    from apps.work.motions.models import Motion, exclude_sworn_in_only

    try:
        visible = exclude_sworn_in_only(cast(Any, Motion).visible_to(membership))
        return cast("Motion", visible.get(id=motion_id, organization=organization))
    except (Motion.DoesNotExist, ValueError, ValidationError):
        return None


def _visible_protocol_entries(organization: Organization, membership: Membership) -> QuerySet[FactionProtocolEntry]:
    """
    Protokolleinträge der Organisation; Einträge nicht-öffentlicher TOPs und Einträge ohne TOP nur für Vereidigte.

    Einträge ohne TOP gelten wie auf der Protokollseite, in der Niederschrift und im Nachtragsdialog als intern
    (``faction.sitzung.lesbare_eintraege``). Die Bedingung steht ausdrücklich in der Abfrage: Der Ausschluss über die
    Sichtbarkeit des TOPs allein trifft Einträge ohne TOP nicht.
    """
    from apps.work.faction.models import FactionProtocolEntry
    from apps.work.faction.visibility import can_view_internal

    # Nur aus Sitzungen, die das Mitglied sieht (Sitzungsarten, Issue #1239)
    qs = FactionProtocolEntry.objects.filter(
        meeting__organization=organization, meeting__in=_sichtbare_sitzungen(organization, membership)
    )
    if not can_view_internal(membership):
        qs = qs.filter(agenda_item__isnull=False).exclude(
            Q(agenda_item__visibility="internal") | Q(agenda_item__parent__visibility="internal")
        )
    return qs


def find_protocol_entry(
    organization: Organization, membership: Membership, entry_id: Any, *, action_only: bool = False
) -> FactionProtocolEntry | None:
    """Protokolleintrag einer Fraktionssitzung der Organisation, den das Mitglied sehen darf, sonst ``None``."""
    from django.core.exceptions import ValidationError

    from apps.work.faction.models import FactionProtocolEntry

    filters: dict[str, Any] = {"id": entry_id}
    if action_only:
        filters["entry_type"] = "action"
    try:
        return _visible_protocol_entries(organization, membership).get(**filters)
    except (FactionProtocolEntry.DoesNotExist, ValueError, ValidationError):
        return None


def protocol_import_state(organization: Organization) -> tuple[set[Any], set[tuple[Any, str]]]:
    """
    Stand der Übernahme aus Fraktionsprotokollen: IDs der Einträge mit gespeicherter Herkunft und
    (Sitzung, Titel) von Aufgaben aus Fraktionssitzungen ohne Herkunft (Altbestand vor der Kennung).
    """
    imported_ids = set(
        Task.objects.filter(organization=organization, related_protocol_entry__isnull=False).values_list(
            "related_protocol_entry_id", flat=True
        )
    )
    legacy_keys = set(
        Task.objects.filter(
            organization=organization, related_protocol_entry__isnull=True, related_faction_meeting__isnull=False
        ).values_list("related_faction_meeting_id", "title")
    )
    return imported_ids, legacy_keys


def is_protocol_entry_imported(
    entry: FactionProtocolEntry, legacy_keys: set[tuple[Any, str]], imported_ids: set[Any]
) -> bool:
    """
    Wurde aus dem Eintrag schon eine Aufgabe? Über die Herkunft (``Task.related_protocol_entry``);
    Aufgaben von vor dieser Kennung erkennt der Vergleich von Sitzung und Titel (Import: Inhalt
    bis 500 Zeichen, Übernahme in der Sitzung: bis 200 Zeichen).
    """
    if entry.id in imported_ids:
        return True
    content = entry.content or ""
    return bool(content) and any((entry.meeting_id, content[:cut]) in legacy_keys for cut in (500, 200))


def open_protocol_action_items(
    organization: Organization, membership: Membership, *, limit: int = 50
) -> list[FactionProtocolEntry]:
    """Offene Aufgaben-Einträge aus Fraktionsprotokollen (sichtbar für das Mitglied), noch nicht übernommen."""
    imported_ids, legacy_keys = protocol_import_state(organization)
    entries = (
        _visible_protocol_entries(organization, membership)
        .filter(entry_type="action", action_completed=False)
        .exclude(id__in=imported_ids)
        .select_related("meeting", "agenda_item", "action_assignee__user")
        .order_by("-created_at")
    )
    result = []
    for entry in entries.iterator():
        if not is_protocol_entry_imported(entry, legacy_keys, imported_ids):
            result.append(entry)
            if len(result) >= limit:
                break
    return result
