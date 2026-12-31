# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Task/To-Do models for the Work module.

Provides Trello-style task management with:
- Personal and organization tasks
- Priority levels and due dates
- Labels, checklists, attachments
- Activity log (replaces comments)
- Links to meetings, motions, etc.
"""

import uuid
from typing import Any

from django.db import models

from apps.common.dateiverschluesselung import VerschluesseltesDateifeld
from apps.common.feldverschluesselung import Mandantenbezug, VerschluesseltesJSONFeld, VerschluesseltesTextfeld
from apps.common.formatting import member_name
from apps.work.files import AttachmentDisplayMixin, task_attachment_path


class TaskLabel(Mandantenbezug, models.Model):
    """Farbiges Label für Aufgaben, pro Organisation."""

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "organization"

    COLOR_CHOICES = [
        ("red", "Rot"),
        ("orange", "Orange"),
        ("amber", "Gelb"),
        ("green", "Grün"),
        ("teal", "Türkis"),
        ("blue", "Blau"),
        ("indigo", "Indigo"),
        ("purple", "Lila"),
        ("pink", "Rosa"),
        ("gray", "Grau"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="task_labels",
        verbose_name="Organisation",
    )
    name = VerschluesseltesTextfeld(max_length=50, verbose_name="Name", einzeilig=True)
    color = models.CharField(max_length=20, choices=COLOR_CHOICES, default="blue", verbose_name="Farbe")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Aufgaben-Label"
        verbose_name_plural = "Aufgaben-Labels"
        # Eindeutige Namen prüft der Befehl label_anlegen unter einer Sperre: Der Name ist verschlüsselt (#1695)
        ordering = ["created_at"]

    def __str__(self):
        return self.name


class Task(Mandantenbezug, models.Model):
    """
    Task or to-do item.

    Can be personal (assigned_to = creator) or organizational (assigned to another member).
    Supports Kanban-style workflow with status columns.

    Visibility levels:
    - private: Only the creator can see it
    - shared: Specific people (via TaskShare) can see it
    - organization: Everyone in the organization can see it
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "organization"

    VISIBILITY_CHOICES = [
        ("private", "Privat"),
        ("shared", "Geteilt"),
        ("organization", "Organisation"),
    ]

    PRIORITY_CHOICES = [
        ("urgent", "Dringend"),
        ("high", "Hoch"),
        ("medium", "Mittel"),
        ("low", "Niedrig"),
    ]

    STATUS_CHOICES = [
        ("todo", "Zu erledigen"),
        ("in_progress", "In Bearbeitung"),
        ("done", "Erledigt"),
    ]

    #: Von Work angelegt (Issue #1839, ``apps.work.durchlauf``); leer: von einem Mitglied. Je TOP höchstens eine
    ANLASS_POSITION = "position"
    ANLASS_REDE = "rede"
    ANLASS_CHOICES = [
        ("", "Von einem Mitglied"),
        (ANLASS_POSITION, "Position vorschlagen"),
        (ANLASS_REDE, "Rede vorbereiten"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="tasks",
        verbose_name="Organisation",
    )

    # Task info
    title = VerschluesseltesTextfeld(max_length=200, verbose_name="Titel", einzeilig=True)
    description = VerschluesseltesTextfeld(blank=True, max_length=2000, verbose_name="Beschreibung")

    # Visibility
    visibility = models.CharField(
        max_length=20, choices=VISIBILITY_CHOICES, default="private", verbose_name="Sichtbarkeit"
    )

    # Priority and status
    priority = models.CharField(max_length=10, choices=PRIORITY_CHOICES, default="medium", verbose_name="Priorität")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="todo", verbose_name="Status")
    is_completed = models.BooleanField(default=False, verbose_name="Erledigt")
    completed_at = models.DateTimeField(blank=True, null=True, verbose_name="Erledigt am")
    # Position within a status column for drag & drop ordering
    position = models.PositiveIntegerField(default=0, verbose_name="Position")

    # Timing
    due_date = models.DateField(blank=True, null=True, verbose_name="Fällig am")
    reminder_date = models.DateTimeField(blank=True, null=True, verbose_name="Erinnerung")

    # Assignment
    created_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_tasks",
        verbose_name="Erstellt von",
    )
    assigned_to = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_tasks",
        verbose_name="Zugewiesen an",
    )
    # Weitere Zuständige (Issue #1462): gleichberechtigt mit der zugewiesenen Person. Sie sehen und bearbeiten die
    # Aufgabe, finden sie unter „Meine Aufgaben“ und werden benachrichtigt und erinnert. Die Aufgabe hat einen
    # gemeinsamen Stand: Wer sie abhakt, erledigt sie für alle. ``assigned_to`` bleibt die erste zuständige Person
    # und steht hier nicht noch einmal (:meth:`zustaendige` nennt alle).
    weitere_zustaendige = models.ManyToManyField(
        "tenants.Membership",
        blank=True,
        related_name="mitzustaendige_aufgaben",
        verbose_name="Weitere Zuständige",
    )

    # Links to other objects
    related_meeting = models.ForeignKey(
        "insight_core.OParlMeeting",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="work_tasks",
        verbose_name="Sitzung",
    )
    related_motion = models.ForeignKey(
        "work.Motion",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tasks",
        verbose_name="Antrag",
    )
    related_faction_meeting = models.ForeignKey(
        "work.FactionMeeting",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tasks",
        verbose_name="Fraktionssitzung",
    )
    related_agenda_item = models.ForeignKey(
        "insight_core.OParlAgendaItem",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="work_tasks",
        verbose_name="Tagesordnungspunkt",
    )
    related_faction_agenda_item = models.ForeignKey(
        "work.FactionAgendaItem",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tasks",
        verbose_name="Fraktions-TOP",
    )
    # Herkunft: übernommener Aufgaben-Eintrag eines Fraktionsprotokolls. Grundlage dafür, dass
    # der Import übernommene Einträge nicht erneut anbietet (auch aus genehmigten Protokollen,
    # deren Einträge sich nicht mehr als erledigt markieren lassen).
    related_protocol_entry = models.ForeignKey(
        "work.FactionProtocolEntry",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_tasks",
        verbose_name="Protokolleintrag",
    )
    anlass = models.CharField(
        max_length=20,
        blank=True,
        default="",
        db_default="",
        choices=ANLASS_CHOICES,
        verbose_name="Anlass",
        help_text="Leer: von einem Mitglied angelegt, sonst der Ablauf, aus dem Work die Aufgabe angelegt hat",
    )

    # Labels (M2M)
    labels = models.ManyToManyField(TaskLabel, blank=True, related_name="tasks", verbose_name="Labels")

    # Tags (legacy, will be migrated to labels)
    tags = VerschluesseltesJSONFeld(default=list, blank=True, verbose_name="Tags")

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Aufgabe"
        verbose_name_plural = "Aufgaben"
        ordering = ["status", "position", "-priority", "due_date", "-created_at"]
        indexes = [
            models.Index(fields=["organization", "status"]),
            models.Index(fields=["organization", "is_completed"]),
            models.Index(fields=["assigned_to", "status"]),
            models.Index(fields=["assigned_to", "is_completed"]),
            models.Index(fields=["due_date"]),
            models.Index(fields=["status", "position"]),
        ]
        constraints = [
            # Doppelt zugestellte Ereignisse und gleichzeitige Läufe legen keine zweite Aufgabe an (Issue #1839)
            models.UniqueConstraint(
                fields=["related_faction_agenda_item"],
                condition=models.Q(anlass="position"),
                name="task_position_je_fraktionstop",
            ),
            models.UniqueConstraint(
                fields=["organization", "related_agenda_item"],
                condition=models.Q(anlass="rede"),
                name="task_rede_je_ratspunkt",
            ),
        ]

    def __str__(self):
        return self.title

    @property
    def is_overdue(self) -> bool:
        """Check if task is overdue."""
        if self.is_completed or not self.due_date:
            return False
        from django.utils import timezone

        return self.due_date < timezone.localdate()

    @property
    def noe_top(self) -> bool:
        """
        Aufgabe aus einem nichtöffentlichen TOP einer Fraktionssitzung: Titel und Inhalte stehen mit Sichtschutz, bis
        Nichtöffentliches eingeblendet ist (Issue #1201). Ohne Fraktions-TOP keine Abfrage; die Listen laden den TOP
        samt übergeordnetem TOP mit (``selectors._base_queryset``).
        """
        if not self.related_faction_agenda_item_id:
            return False
        from apps.work.faction.visibility import is_item_internal

        return is_item_internal(self.related_faction_agenda_item)

    def noe_gesperrt(self, membership) -> bool:
        """
        Aufgabe aus einem nichtöffentlichen TOP einer Fraktionssitzung, den das Mitglied heute nicht sehen darf.

        Titel, Beschreibung, Kommentare und Anhänge einer solchen Aufgabe gehören zum nichtöffentlichen Teil der
        Sitzung (Issue #64): Ohne Vereidigung bleibt sie verschlossen, auch für die erstellende und die zugewiesene
        Person und auch dann, wenn der TOP erst nachträglich nichtöffentlich wurde. Geprüft wird beim Lesen am
        heutigen Stand von TOP und Mitgliedschaft; die Listen ziehen dieselbe Grenze
        (``selectors.ohne_gesperrte_tops``). Für Vereidigte und für Aufgaben ohne Fraktions-TOP ohne Abfrage.
        """
        if not self.related_faction_agenda_item_id:
            return False
        from apps.work.faction.visibility import is_sworn_member

        return not is_sworn_member(membership) and self.noe_top

    def zustaendige(self) -> list[Any]:
        """
        Alle Zuständigen der Aufgabe, die zugewiesene Person zuerst, dann die weiteren nach Namen (ohne Doppelte).

        Liest die weiteren Zuständigen aus dem vorgeladenen Bestand, wenn es einen gibt (Karten, Panel), sonst mit
        einer Abfrage.
        """
        personen = [self.assigned_to] if self.assigned_to_id else []
        if self._state.adding:
            return personen
        weitere = [m for m in self.weitere_zustaendige.all() if m.pk != self.assigned_to_id]
        weitere.sort(key=lambda m: m.user.get_display_name().lower())
        return personen + weitere

    @property
    def zustaendige_anzeige(self) -> dict[str, Any] | None:
        """
        Für Karten und Listen: Name der ersten zuständigen Person, Zahl der übrigen und alle Namen in einer Zeile;
        ``None`` ohne Zuständige.
        """
        namen = [person.user.get_display_name() for person in self.zustaendige()]
        if not namen:
            return None
        return {"erste": namen[0], "weitere": len(namen) - 1, "alle": ", ".join(namen)}

    def weitere_namen(self) -> list[str]:
        """Namen der weiteren Zuständigen (ohne die zugewiesene Person), nach Namen sortiert."""
        return [person.user.get_display_name() for person in self.zustaendige() if person.pk != self.assigned_to_id]

    def ist_zustaendig(self, membership) -> bool:
        """Zugewiesene Person oder eine der weiteren Zuständigen (eine Abfrage, wenn nichts vorgeladen ist)."""
        if membership is None:
            return False
        if self.assigned_to_id is not None and self.assigned_to_id == membership.pk:
            return True
        if self._state.adding:
            return False
        return any(m.pk == membership.pk for m in self.weitere_zustaendige.all())

    @property
    def is_personal(self) -> bool:
        """Check if this is a personal task (assigned to creator, niemand sonst zuständig)."""
        if not (self.assigned_to == self.created_by or self.assigned_to is None):
            return False
        return self._state.adding or not self.weitere_zustaendige.exists()

    @property
    def checklist_progress(self) -> tuple[int, int]:
        """Return (completed, total) for checklist items. Uses prefetch cache if available."""
        try:
            items = self.checklist_items.all()
            total = len(items)
            completed = sum(1 for i in items if i.is_completed)
            return completed, total
        except Exception:
            return 0, 0

    @property
    def attachment_count(self) -> int:
        """Return number of attachments. Uses prefetch cache if available."""
        try:
            return self.attachments.count()
        except Exception:
            return 0

    def can_access(self, membership) -> bool:
        """
        Check if a membership can access this task.

        Access is granted if:
        - User is the creator
        - User is assigned to the task (zugewiesene Person oder eine der weiteren Zuständigen)
        - Task visibility is 'organization' (aus einer Fraktionssitzung nur, wenn die Sitzung sichtbar ist, Issue #1239)
        - Task visibility is 'shared' and user is in shares

        Aufgaben aus einem nichtöffentlichen TOP nur für Vereidigte, auch für Erstellende und Zugewiesene
        (:meth:`noe_gesperrt`).
        """
        if self.noe_gesperrt(membership):
            return False

        # Creator has access
        if self.created_by == membership:
            return True

        # Assigned user has access
        if self.assigned_to == membership:
            return True

        # Check visibility; die weiteren Zuständigen zuletzt, weil sie eine Abfrage kosten können
        if (
            self.visibility == "organization"
            and membership.organization == self.organization
            and self._sitzung_sichtbar(membership)
        ):
            return True

        if self.visibility == "shared" and self.shares.filter(membership=membership).exists():
            return True

        return self.ist_zustaendig(membership)

    def _sitzung_sichtbar(self, membership) -> bool:
        """Sieht das Mitglied die Fraktionssitzung, aus der die Aufgabe stammt (Sitzungsarten, Issue #1239)?"""
        from apps.work.faction.models import FactionMeeting
        from apps.work.faction.sitzungsarten import darf_sehen

        ids = {self.related_faction_meeting_id}
        if self.related_faction_agenda_item_id is not None:
            ids.add(self.related_faction_agenda_item.meeting_id)
        ids.discard(None)
        if not ids:
            return True
        sitzungen = FactionMeeting.objects.select_related("meeting_type").filter(pk__in=ids)
        return all(darf_sehen(membership, meeting) for meeting in sitzungen)

    def can_edit(self, membership) -> bool:
        """Check if membership can edit this task."""
        if self.noe_gesperrt(membership):
            return False
        # Creator can edit
        if self.created_by == membership:
            return True
        # Assigned users can edit
        return self.ist_zustaendig(membership)


class TaskShare(models.Model):
    """
    Share a task with a specific person.

    Used when visibility='shared' to define who can see the task.
    """

    #: Weg zum Mandanten (apps/common/mandanten.py)
    mandanten_pfad = "task__organization"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="shares", verbose_name="Aufgabe")
    membership = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.CASCADE,
        related_name="shared_tasks",
        verbose_name="Mitglied",
    )
    shared_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="task_shares_given",
        verbose_name="Geteilt von",
    )
    shared_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Aufgaben-Freigabe"
        verbose_name_plural = "Aufgaben-Freigaben"
        unique_together = ["task", "membership"]

    def __str__(self):
        return f"{self.task.title} → {self.membership.user.email}"


class TaskComment(Mandantenbezug, models.Model):
    """
    Comment on a task (legacy, replaced by TaskActivity).
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "task__organization"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="comments", verbose_name="Aufgabe")

    content = VerschluesseltesTextfeld(verbose_name="Kommentar")

    author = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="task_comments",
        verbose_name="Autor",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Aufgabenkommentar"
        verbose_name_plural = "Aufgabenkommentare"
        ordering = ["created_at"]

    def __str__(self):
        preview = self.content[:50] + "..." if len(self.content) > 50 else self.content
        return f"{member_name(self.author)}: {preview}"


class TaskChecklistItem(Mandantenbezug, models.Model):
    """Checklisten-Punkt einer Aufgabe."""

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "task__organization"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="checklist_items", verbose_name="Aufgabe")
    title = VerschluesseltesTextfeld(max_length=300, verbose_name="Titel", einzeilig=True)
    is_completed = models.BooleanField(default=False, verbose_name="Erledigt")
    position = models.PositiveIntegerField(default=0, verbose_name="Position")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Checklisten-Punkt"
        verbose_name_plural = "Checklisten-Punkte"
        ordering = ["position", "created_at"]

    def __str__(self):
        check = "✓" if self.is_completed else "○"
        return f"{check} {self.title}"


class TaskAttachment(Mandantenbezug, AttachmentDisplayMixin, models.Model):
    """Datei-Anhang einer Aufgabe."""

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "task__organization"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="attachments", verbose_name="Aufgabe")
    file = VerschluesseltesDateifeld(upload_to=task_attachment_path, verbose_name="Datei")
    # Eingepackter Datenschlüssel der Datei (Issue #1695, apps/common/dateiverschluesselung.py)
    file_schluessel = models.BinaryField(null=True, blank=True, editable=False)
    filename = VerschluesseltesTextfeld(max_length=255, verbose_name="Dateiname", einzeilig=True)
    mime_type = models.CharField(max_length=100, verbose_name="MIME-Typ")
    file_size = models.PositiveIntegerField(default=0, verbose_name="Dateigröße (Bytes)")
    uploaded_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="task_attachments",
        verbose_name="Hochgeladen von",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Aufgaben-Anhang"
        verbose_name_plural = "Aufgaben-Anhänge"
        ordering = ["-created_at"]

    def __str__(self):
        return self.filename


class TaskActivity(Mandantenbezug, models.Model):
    """Aktivitätseintrag für eine Aufgabe (ersetzt TaskComment)."""

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "task__organization"

    ACTIVITY_TYPES = [
        ("created", "Erstellt"),
        ("status_changed", "Status geändert"),
        ("assigned", "Zugewiesen"),
        ("completed", "Erledigt"),
        ("reopened", "Wieder geöffnet"),
        ("comment", "Kommentar"),
        ("attachment_added", "Anhang hinzugefügt"),
        ("attachment_removed", "Anhang entfernt"),
        ("checklist_item_added", "Checklistenpunkt hinzugefügt"),
        ("checklist_item_completed", "Checklistenpunkt erledigt"),
        ("checklist_item_unchecked", "Checklistenpunkt geöffnet"),
        ("label_added", "Label hinzugefügt"),
        ("label_removed", "Label entfernt"),
        ("priority_changed", "Priorität geändert"),
        ("due_date_changed", "Fälligkeitsdatum geändert"),
        ("visibility_changed", "Sichtbarkeit geändert"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="activities", verbose_name="Aufgabe")
    actor = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="task_activities",
        verbose_name="Akteur",
    )
    activity_type = models.CharField(max_length=30, choices=ACTIVITY_TYPES, verbose_name="Typ")
    content = VerschluesseltesTextfeld(blank=True, verbose_name="Inhalt")
    details = VerschluesseltesJSONFeld(default=dict, blank=True, verbose_name="Details")
    # Ende-zu-Ende verschlüsselter Kommentar (Issue #1697): Megolm-Chiffrat und Absender im Matrix-Format
    # (``{"absender": "@…:e2e.mandari", "inhalt": {…}}``); ``content`` bleibt dann leer. Den Schlüssel hat nur der Browser.
    e2e_inhalt = models.JSONField(null=True, blank=True, default=None, verbose_name="Ende-zu-Ende-Chiffrat")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Aufgaben-Aktivität"
        verbose_name_plural = "Aufgaben-Aktivitäten"
        ordering = ["created_at"]
        indexes = [
            models.Index(fields=["task", "created_at"]),
        ]

    def __str__(self):
        return f"{self.actor}: {self.get_activity_type_display()}"

    @property
    def ist_verschluesselt(self) -> bool:
        """Ende-zu-Ende verschlüsselter Kommentar: lesbar nur im Browser der Mitglieder."""
        return bool(self.e2e_inhalt)

    @property
    def wer(self) -> str:
        """Name der Person; „Work“, wenn sich die Aufgabe von selbst geändert hat (``details["auto"]``, Issue #1839)."""
        return "Work" if self.actor is None and (self.details or {}).get("auto") else member_name(self.actor)

    @property
    def description(self) -> str:
        """Menschenlesbare Beschreibung der Aktivität."""
        actor_name = self.wer
        details = self.details or {}

        filename = details.get("filename", "Datei")
        title = details.get("title", "Punkt")
        label = details.get("label", "")

        descriptions = {
            "created": f"{actor_name} hat die Aufgabe erstellt",
            "comment": "",  # Content wird direkt angezeigt
            "completed": f"{actor_name} hat die Aufgabe als erledigt markiert",
            "reopened": f"{actor_name} hat die Aufgabe wieder geöffnet",
            "attachment_added": f'{actor_name} hat "{filename}" angehängt',
            "attachment_removed": f'{actor_name} hat "{filename}" entfernt',
            "checklist_item_added": f'{actor_name} hat "{title}" zur Checkliste hinzugefügt',
            "checklist_item_completed": f'{actor_name} hat "{title}" abgehakt',
            "checklist_item_unchecked": f'{actor_name} hat "{title}" wieder geöffnet',
            "label_added": f'{actor_name} hat Label "{label}" hinzugefügt',
            "label_removed": f'{actor_name} hat Label "{label}" entfernt',
        }

        if self.activity_type in descriptions:
            return descriptions[self.activity_type]

        # Field change types with old → new
        old_val = details.get("old", "—")
        new_val = details.get("new", "—")
        field_labels = {
            "status_changed": "Status",
            "assigned": "Zuweisung",
            "priority_changed": "Priorität",
            "due_date_changed": "Fälligkeitsdatum",
            "visibility_changed": "Sichtbarkeit",
        }
        label = field_labels.get(self.activity_type, self.get_activity_type_display())
        return f"{actor_name} hat {label} geändert: {old_val} → {new_val}"
