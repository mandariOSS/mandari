# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Organization-level models for change requests and absence management.
"""

import uuid
from datetime import timedelta

from django.db import models
from django.utils import timezone

from apps.common.feldverschluesselung import Mandantenbezug, VerschluesseltesJSONFeld, VerschluesseltesTextfeld
from apps.common.formatting import human_size
from hub.export.modell import Exportauftrag


class MemberChangeRequest(Mandantenbezug, models.Model):
    """
    Request from a member to change their roles, committees, or permissions.

    Admins can approve or reject these requests.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "organization"

    REQUEST_TYPE_CHOICES = [
        ("role_change", "Rollenänderung"),
        ("committee_change", "Gremienänderung"),
        ("permission_request", "Berechtigungsanfrage"),
    ]

    STATUS_CHOICES = [
        ("pending", "Ausstehend"),
        ("approved", "Genehmigt"),
        ("rejected", "Abgelehnt"),
        ("withdrawn", "Zurückgezogen"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="change_requests",
        verbose_name="Organisation",
    )
    requester = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.CASCADE,
        related_name="change_requests",
        verbose_name="Antragsteller",
    )

    request_type = models.CharField(
        max_length=30,
        choices=REQUEST_TYPE_CHOICES,
        verbose_name="Antragstyp",
    )
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="pending",
        verbose_name="Status",
    )

    # Flexible JSON for request details
    # role_change: {"requested_roles": [uuid, ...]}
    # committee_change: {"add_committees": [uuid, ...], "remove_committees": [uuid, ...]}
    # permission_request: {"requested_permissions": ["perm.code", ...]}
    # Personenschlüssel der antragstellenden Person (Issue #1696): Änderungen an den eigenen Daten
    request_data = VerschluesseltesJSONFeld(default=dict, verbose_name="Antragsdaten", person="requester__user")
    reason = VerschluesseltesTextfeld(verbose_name="Begründung", person="requester__user")

    # Decision
    decided_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="decided_change_requests",
        verbose_name="Entschieden von",
    )
    decided_at = models.DateTimeField(null=True, blank=True, verbose_name="Entschieden am")
    decision_comment = VerschluesseltesTextfeld(
        blank=True, verbose_name="Entscheidungskommentar", person="requester__user"
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Änderungsantrag"
        verbose_name_plural = "Änderungsanträge"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["organization", "status", "-created_at"]),
            models.Index(fields=["requester", "-created_at"]),
        ]

    def __str__(self):
        return f"{self.get_request_type_display()} von {self.requester} ({self.get_status_display()})"


class MemberAbsence(Mandantenbezug, models.Model):
    """
    Absence period for a member with optional deputy assignment.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "organization"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="member_absences",
        verbose_name="Organisation",
    )
    membership = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.CASCADE,
        related_name="absences",
        verbose_name="Mitglied",
    )

    start_date = models.DateField(verbose_name="Von")
    end_date = models.DateField(verbose_name="Bis")
    # Personenschlüssel des Mitglieds (Issue #1696): Abwesenheitsgründe betreffen nur die Person
    reason = VerschluesseltesTextfeld(
        max_length=500, blank=True, verbose_name="Grund", einzeilig=True, person="membership__user"
    )

    # Deputy
    deputy = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="deputy_for",
        verbose_name="Stellvertreter",
    )

    auto_decline_meetings = models.BooleanField(default=True, verbose_name="Sitzungen automatisch absagen")
    notify_deputy = models.BooleanField(default=True, verbose_name="Stellvertreter benachrichtigen")
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Abwesenheit"
        verbose_name_plural = "Abwesenheiten"
        ordering = ["-start_date"]
        indexes = [
            models.Index(fields=["organization", "membership", "-start_date"]),
        ]

    def __str__(self):
        return f"{self.membership} abwesend {self.start_date} – {self.end_date}"

    @property
    def is_current(self):
        today = timezone.now().date()
        return self.is_active and self.start_date <= today <= self.end_date

    @property
    def is_future(self):
        today = timezone.now().date()
        return self.is_active and self.start_date > today

    @property
    def is_past(self):
        today = timezone.now().date()
        return self.end_date < today


#: Ab diesem Alter gilt ein Export „in Arbeit“ als abgebrochen (Absturz, Speichergrenze, letzter Versuch
#: gescheitert): Er sperrt keinen neuen Export mehr, und ein erneuter Auftrag darf ihn übernehmen. Doppelte
#: Zeitgrenze des Auftrags (``TASKS`` in settings.py, 15 min), weil ein Versuch nach der Zeitgrenze noch bis
#: zum Neustart des Runners weiterlaufen kann.
DATA_EXPORT_STALE_AFTER = timedelta(minutes=30)
#: Feste Meldung für die Anzeige; Details stehen nur im Protokoll
DATA_EXPORT_FAILED_MESSAGE = "Der Export konnte nicht erstellt werden. Bitte später erneut anfordern."


class DataExport(models.Model):
    """
    Tracks async DSGVO data export requests with background processing.

    Exports are generated in the background and stored on disk for download.
    """

    STATUS_CHOICES = [
        ("pending", "Ausstehend"),
        ("processing", "Wird erstellt"),
        ("completed", "Fertig"),
        ("failed", "Fehlgeschlagen"),
    ]
    FORMAT_CHOICES = [("json", "JSON"), ("pdf", "PDF")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="data_exports",
        verbose_name="Organisation",
    )
    membership = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.CASCADE,
        related_name="data_exports",
        verbose_name="Mitglied",
    )
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="pending",
        verbose_name="Status",
    )
    export_format = models.CharField(
        max_length=10,
        choices=FORMAT_CHOICES,
        default="json",
        verbose_name="Format",
    )
    file_path = models.CharField(
        max_length=500,
        blank=True,
        verbose_name="Dateipfad",
    )
    file_size = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="Dateigröße",
    )
    error_message = models.TextField(blank=True, verbose_name="Fehlermeldung")

    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True, verbose_name="Gestartet")
    completed_at = models.DateTimeField(null=True, blank=True, verbose_name="Abgeschlossen")

    class Meta:
        verbose_name = "Datenexport"
        verbose_name_plural = "Datenexporte"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["membership", "-created_at"]),
            models.Index(fields=["organization", "status"]),
        ]

    def __str__(self):
        return f"Export {self.get_export_format_display()} ({self.get_status_display()})"

    @property
    def is_ready(self):
        return self.status == "completed"

    @property
    def is_in_progress(self):
        return self.status in ("pending", "processing")

    @property
    def file_size_human(self):
        return human_size(self.file_size, whole_bytes=True) if self.file_size else ""

    def get_absolute_path(self):
        if not self.file_path:
            return None
        from pathlib import Path

        from django.conf import settings

        return Path(settings.MEDIA_ROOT) / self.file_path

    def delete_file(self):
        path = self.get_absolute_path()
        if path and path.exists():
            path.unlink()


class Gesamtexport(Mandantenbezug, Exportauftrag):
    """Gesamtexport der Organisation im Format „mandari-Export 1“ (Issue #1795, ``hub/export``)."""

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "organization"
    mandant_feld = "organization"

    organization = models.ForeignKey(
        "tenants.Organization", on_delete=models.CASCADE, related_name="full_exports", verbose_name="Organisation"
    )
    requested_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Angestoßen von",
    )

    class Meta:
        verbose_name = "Gesamtexport"
        verbose_name_plural = "Gesamtexporte"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization"],
                condition=models.Q(status__in=("pending", "processing")),
                name="work_gesamtexport_ein_laufender",
            )
        ]

    def __str__(self) -> str:
        return f"Gesamtexport ({self.get_status_display()})"

    def melden(self) -> None:
        from apps.work.echtzeit import gesamtexport_melden

        gesamtexport_melden(self.organization_id)

    def vermerken(self, aktion: str) -> None:
        from .gesamtexport import vermerken

        vermerken(self, aktion)

    def benachrichtigen(self) -> None:
        from .gesamtexport import benachrichtigen

        benachrichtigen(self)
