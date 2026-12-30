# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Faction meeting models for the Work module.

Internal meetings for political organizations with:
- Recurring schedules
- Agenda management
- Attendance tracking
- Protocol/minutes with approval workflow
"""

import secrets
import uuid
from datetime import timedelta
from typing import Any, ClassVar

from django.core.validators import MinValueValidator, URLValidator, validate_ipv46_address
from django.db import IntegrityError, models, transaction
from django.utils import timezone

from apps.common import formatting
from apps.common.dateiverschluesselung import VerschluesseltesDateifeld
from apps.common.encryption import EncryptedTextField, EncryptionMixin
from apps.common.feldverschluesselung import Mandantenbezug, VerschluesseltesJSONFeld, VerschluesseltesTextfeld
from apps.common.tokens import HashedTokenMixin, unusable_token_hash
from apps.work.files import AttachmentDisplayMixin, faction_attachment_path


def generate_opaque_token() -> str:
    """
    Opakes Zufalls-Token für öffentlich erreichbare URLs (Issues #68/#70/#71).

    Enthält keinerlei Personen- oder Organisationsbezug und ist nicht
    erratbar/enumerierbar (32 Zeichen, URL-safe Base64 aus 24 Zufallsbytes).
    """
    return secrets.token_urlsafe(24)


class FactionMeetingType(Mandantenbezug, models.Model):
    """
    Sitzungsart einer Organisation (Issue #1231, Epic #1226), etwa „Fraktionssitzung“ oder eine Arbeitsgruppe.

    Jede Organisation hat genau eine Standardart (``is_default``, abgesichert über einen Constraint). Die
    Datenmigration hat sie als „Fraktionssitzung“ angelegt und ihr alle Reihen, Sitzungen und Standard-TOPs
    zugeordnet; neue Organisationen bekommen sie beim Anlegen (:func:`apps.work.faction.sitzungsarten.register`).

    Jede Art zählt ihre Sitzungen für sich, ab ``number_start`` (:meth:`next_number`). ``settings`` übersteuert die
    Einstellungen der Organisation (``organization.settings["faction"]``) feldweise; leer oder ohne ein Feld heißt
    „wie die Organisation“ (Issue #1240, :mod:`apps.work.faction.regeln`). Je Art gelten außerdem die
    Standard-Tagesordnung (``agenda_mode``), der nichtöffentliche Teil (``non_public_enabled``) und Abstimmungen samt
    Beschlussfähigkeit (``voting_enabled``). Teilnehmende und Sichtbarkeit setzt Work durch (Issue #1239, nur über
    :mod:`apps.work.faction.sitzungsarten`).
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "organization"

    DEFAULT_NAME = "Fraktionssitzung"

    PARTICIPANTS_MODE_CHOICES = [
        ("all", "Alle Mitglieder"),
        ("role", "Eine Rolle"),
        ("committee", "Ein Gremium"),
        ("persons", "Ausgewählte Personen"),
    ]

    VISIBILITY_CHOICES = [
        ("public", "Öffentlich"),
        ("members", "Alle Mitglieder"),
        ("participants", "Nur Teilnehmende"),
    ]

    AGENDA_MODE_CHOICES = [
        ("standard", "Mit Standard-Tagesordnung"),
        ("free", "Ohne feste Tagesordnung"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="faction_meeting_types",
        verbose_name="Organisation",
    )
    name = VerschluesseltesTextfeld(max_length=200, verbose_name="Name", einzeilig=True)
    position = models.PositiveIntegerField(default=0, verbose_name="Reihenfolge")
    is_default = models.BooleanField(
        default=False,
        verbose_name="Standardart",
        help_text="Genau eine Art je Organisation; von Hand angelegte Sitzungen bekommen sie",
    )
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")

    # Nummerierung: höchste Nummer der Art + 1, mindestens die Startnummer
    number_start = models.PositiveIntegerField(
        default=1,
        validators=[MinValueValidator(1)],
        verbose_name="Startnummer",
        help_text="Erste Sitzungsnummer dieser Art",
    )

    # Teilnehmende
    participants_mode = models.CharField(
        max_length=20, choices=PARTICIPANTS_MODE_CHOICES, default="all", verbose_name="Teilnehmende"
    )
    participants_role = models.ForeignKey(
        "tenants.Role",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="faction_meeting_types",
        verbose_name="Rolle der Teilnehmenden",
    )
    # Mitglieder des Gremiums über die zugewiesenen Gremien der Mitgliedschaft (Membership.oparl_committees)
    participants_committee = models.ForeignKey(
        "insight_core.OParlOrganization",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="faction_meeting_types",
        verbose_name="Gremium der Teilnehmenden",
    )
    participants = models.ManyToManyField(
        "tenants.Membership",
        blank=True,
        related_name="faction_meeting_types",
        verbose_name="Ausgewählte Teilnehmende",
    )

    visibility = models.CharField(
        max_length=20, choices=VISIBILITY_CHOICES, default="members", verbose_name="Sichtbarkeit"
    )

    # Ablauf
    agenda_mode = models.CharField(
        max_length=20, choices=AGENDA_MODE_CHOICES, default="standard", verbose_name="Tagesordnung"
    )
    non_public_enabled = models.BooleanField(default=True, verbose_name="Nichtöffentlicher Teil")
    voting_enabled = models.BooleanField(default=True, verbose_name="Abstimmungen und Beschlussfähigkeit")
    settings = VerschluesseltesJSONFeld(
        default=dict,
        blank=True,
        verbose_name="Regeln",
        help_text="Leer heißt: wie in den Einstellungen der Organisation",
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Sitzungsart"
        verbose_name_plural = "Sitzungsarten"
        ordering = ["position", "created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization"],
                condition=models.Q(is_default=True),
                name="uniq_faction_meeting_type_default",
            ),
        ]

    def __str__(self) -> str:
        return str(self.name)

    @classmethod
    def default_for(cls, organization: Any) -> "FactionMeetingType":
        """
        Standardart der Organisation holen oder anlegen (Organisation oder ihre ID).

        Legt nie doppelt an: Kommt ein gleichzeitiger Aufruf zuvor, greift der Constraint und Work nimmt dessen Art.
        """
        organization_id = getattr(organization, "pk", organization)
        existing = cls.objects.filter(organization_id=organization_id, is_default=True).first()
        if existing is not None:
            return existing
        try:
            with transaction.atomic():
                return cls.objects.create(organization_id=organization_id, name=cls.DEFAULT_NAME, is_default=True)
        except IntegrityError:
            return cls.objects.get(organization_id=organization_id, is_default=True)

    def next_number(self) -> int:
        """Nächste Sitzungsnummer der Art: höchste vergebene Nummer + 1, mindestens die Startnummer."""
        highest = self.meetings.aggregate(highest=models.Max("meeting_number"))["highest"] or 0
        return max(highest + 1, self.number_start or 1)


def assign_default_meeting_type(instance: Any) -> None:
    """Neue Reihe, Sitzung oder Standard-TOP ohne Sitzungsart bekommt die Standardart der Organisation."""
    if instance._state.adding and instance.__dict__.get("meeting_type_id") is None and instance.organization_id:
        instance.meeting_type = FactionMeetingType.default_for(instance.organization_id)


class FactionMeetingSchedule(Mandantenbezug, models.Model):
    """
    Recurring meeting schedule.

    Defines when faction meetings happen regularly
    (e.g., every Monday at 18:00).
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "organization"

    RECURRENCE_CHOICES = [
        ("weekly", "Wöchentlich"),
        ("biweekly", "Alle 2 Wochen"),
        ("monthly", "Monatlich"),
        ("monthly_first", "Jeden 1. im Monat"),
        ("monthly_last", "Jeden letzten im Monat"),
    ]

    WEEKDAY_CHOICES = formatting.WEEKDAY_CHOICES

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="meeting_schedules",
        verbose_name="Organisation",
    )
    # Sitzungsart (Issue #1231): Die Reihe gibt sie an ihre Sitzungen weiter; ohne Angabe die Standardart
    meeting_type = models.ForeignKey(
        FactionMeetingType,
        on_delete=models.RESTRICT,
        blank=True,
        related_name="schedules",
        verbose_name="Sitzungsart",
    )

    name = VerschluesseltesTextfeld(
        max_length=200, verbose_name="Name", help_text="z.B. 'Wöchentliche Fraktionssitzung'", einzeilig=True
    )

    # Timing
    recurrence = models.CharField(
        max_length=20, choices=RECURRENCE_CHOICES, default="weekly", verbose_name="Wiederholung"
    )
    weekday = models.PositiveSmallIntegerField(choices=WEEKDAY_CHOICES, verbose_name="Wochentag")
    time = models.TimeField(verbose_name="Uhrzeit")
    duration_minutes = models.PositiveIntegerField(default=120, verbose_name="Dauer (Minuten)")

    # Location defaults
    default_location = VerschluesseltesTextfeld(max_length=500, blank=True, verbose_name="Standard-Ort", einzeilig=True)
    default_video_link = VerschluesseltesTextfeld(
        max_length=200, blank=True, verbose_name="Standard-Video-Link", einzeilig=True, validators=[URLValidator()]
    )

    # Automatik der Reihe (Issue #871): Zu-/Absagen und automatische Einladung sind je Reihe
    # einschaltbar und standardmäßig aus. Die Datenbank-Vorgabe hält ältere Abbilder lauffähig.
    rsvp_enabled = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name="Zu- und Absagen",
        help_text="Erzeugte Sitzungen sammeln Zu- und Absagen",
    )
    auto_invite = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name="Automatisch einladen",
        help_text="Einladungen gehen zum festen Zeitpunkt ohne Freigabe raus, mit der Tagesordnung von diesem Zeitpunkt",
    )
    auto_invite_weekday = models.PositiveSmallIntegerField(
        choices=WEEKDAY_CHOICES, blank=True, null=True, verbose_name="Einladung am Wochentag"
    )
    auto_invite_time = models.TimeField(blank=True, null=True, verbose_name="Einladung um")

    # Erzeugt bis (Issue #871): Solltermine bis zu diesem Datum hat die Reihe schon angelegt.
    # Gelöschte Termine kommen dadurch nicht wieder; die Reihe setzt mit dem nächsten Termin fort.
    generated_until = models.DateField(blank=True, null=True, verbose_name="Termine erzeugt bis")

    # Status
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Sitzungsplan"
        verbose_name_plural = "Sitzungspläne"
        ordering = ["weekday", "time"]

    def __str__(self):
        return f"{self.name} ({self.get_weekday_display()}, {self.time})"

    def save(self, *args: Any, **kwargs: Any) -> None:
        assign_default_meeting_type(self)
        super().save(*args, **kwargs)

    @property
    def auto_invite_ready(self) -> bool:
        """Automatische Einladung eingeschaltet und mit Wochentag und Uhrzeit vollständig?"""
        return bool(self.auto_invite and self.auto_invite_weekday is not None and self.auto_invite_time is not None)


class FactionMeetingException(Mandantenbezug, models.Model):
    """
    Exception to a meeting schedule.

    Used for cancellations, postponements, or special dates.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "schedule__organization"

    EXCEPTION_TYPE_CHOICES = [
        ("cancelled", "Abgesagt"),
        ("rescheduled", "Verschoben"),
        ("special", "Sondertermin"),
        # Gelöschter Termin der Reihe (Issue #1071): Work legt ihn nicht wieder an, auch nicht nach einer Änderung
        # der Reihe; „Wiederherstellen“ entfernt die Ausnahme und legt den Termin wieder an
        ("deleted", "Gelöscht"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    schedule = models.ForeignKey(
        FactionMeetingSchedule,
        on_delete=models.CASCADE,
        related_name="exceptions",
        verbose_name="Sitzungsplan",
    )

    # The date that is affected
    original_date = models.DateField(verbose_name="Ursprüngliches Datum")

    # Optionales Enddatum (Issue #61): Urlaubs-/Ausfallzeitraum von
    # original_date bis einschließlich end_date — alle Termine der Reihe
    # in diesem Zeitraum entfallen ersatzlos
    end_date = models.DateField(
        blank=True,
        null=True,
        verbose_name="Enddatum",
        help_text="Optional: Zeitraum bis einschließlich dieses Datums (z.B. Urlaub)",
    )

    exception_type = models.CharField(max_length=20, choices=EXCEPTION_TYPE_CHOICES, verbose_name="Art")
    reason = VerschluesseltesTextfeld(max_length=500, blank=True, verbose_name="Grund", einzeilig=True)

    # For rescheduled meetings
    new_date = models.DateField(blank=True, null=True, verbose_name="Neues Datum")
    new_time = models.TimeField(blank=True, null=True, verbose_name="Neue Uhrzeit")

    # Wer einen Termin gelöscht hat (nur bei „Gelöscht“, Issue #1071): Name zum Zeitpunkt des Löschens
    created_by_name = VerschluesseltesTextfeld(
        max_length=200, blank=True, default="", db_default="", verbose_name="Angelegt von", einzeilig=True
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Ausnahme"
        verbose_name_plural = "Ausnahmen"
        unique_together = ["schedule", "original_date"]
        ordering = ["-original_date"]

    def __str__(self):
        return f"{self.schedule.name} - {self.original_date} ({self.exception_type})"

    @property
    def is_deleted_date(self) -> bool:
        """Gelöschter Termin („kommt nicht wieder“) statt Pause oder Sondertermin?"""
        return self.exception_type == "deleted"

    def covers(self, date) -> bool:
        """Fällt das Datum in den Ausnahmezeitraum?"""
        if self.end_date:
            return self.original_date <= date <= self.end_date
        return self.original_date == date


class FactionSuspensionRule(models.Model):
    """
    RIS-Ausfallregel für eine Sitzungsreihe (Issue #61).

    "Nach einer Sitzung von Gremium X fällt die nächste Fraktionssitzung
    aus" — z.B. nach jeder Ratssitzung. Die Gremien-Auswahl stammt aus den
    OParl-Organizations der mit der Organisation verknüpften Kommune(n).
    Ausgefallene Termine werden ersatzlos gestrichen (als "entfällt"
    sichtbar), es wird nicht verschoben.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    schedule = models.ForeignKey(
        FactionMeetingSchedule,
        on_delete=models.CASCADE,
        related_name="suspension_rules",
        verbose_name="Sitzungsplan",
    )

    ris_organization = models.ForeignKey(
        "insight_core.OParlOrganization",
        on_delete=models.PROTECT,
        related_name="faction_suspension_rules",
        verbose_name="RIS-Gremium",
        help_text="Nach einer Sitzung dieses Gremiums entfällt die nächste Fraktionssitzung",
    )

    is_active = models.BooleanField(default=True, verbose_name="Aktiv")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "RIS-Ausfallregel"
        verbose_name_plural = "RIS-Ausfallregeln"
        unique_together = ["schedule", "ris_organization"]
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.schedule.name}: nach {self.ris_organization.name}"


class FactionStandardAgendaItem(Mandantenbezug, models.Model):
    """
    Punkt der Standard-Tagesordnung einer Organisation (Issue #872).

    Jede neu angelegte Fraktionssitzung erhält diese Punkte, auch Sitzungen aus einer Sitzungsreihe
    (:func:`apps.work.faction.agenda.apply_standard_agenda`). Der erste TOP „Tagesordnung festlegen und
    letztes Protokoll genehmigen“ gehört nicht dazu: Ihn legt weiterhin der Genehmigungsablauf an
    (``FactionMeeting.create_approval_agenda_item``). Bestehende Sitzungen bleiben unverändert.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "organization"

    VISIBILITY_CHOICES = [
        ("public", "Öffentlich"),
        ("internal", "Nicht-öffentlich"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="faction_standard_agenda_items",
        verbose_name="Organisation",
    )
    # Sitzungsart (Issue #1231); ohne Angabe die Standardart. Neue Sitzungen bekommen die Punkte ihrer Art (Issue #1240).
    meeting_type = models.ForeignKey(
        FactionMeetingType,
        on_delete=models.RESTRICT,
        blank=True,
        related_name="standard_agenda_items",
        verbose_name="Sitzungsart",
    )
    title = VerschluesseltesTextfeld(max_length=500, verbose_name="Titel", einzeilig=True)
    visibility = models.CharField(
        max_length=20, choices=VISIBILITY_CHOICES, default="public", verbose_name="Sichtbarkeit"
    )
    order = models.PositiveIntegerField(default=0, verbose_name="Reihenfolge")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Standard-TOP"
        verbose_name_plural = "Standard-Tagesordnung"
        ordering = ["order", "created_at"]

    def __str__(self):
        return self.title

    def save(self, *args: Any, **kwargs: Any) -> None:
        assign_default_meeting_type(self)
        super().save(*args, **kwargs)


class MemberNameSnapshotMixin(models.Model):
    """
    Namen beteiligter Mitglieder am Eintrag sichern (Issue #591).

    Anwesenheitslisten, Protokolleinträge und Teilnahmebestätigungen belegen, wer an einer
    Beschlussfassung beteiligt war. Wird die Mitgliedschaft entfernt, leert ``SET_NULL`` den
    Verweis (#420); der Name muss trotzdem erhalten bleiben, unabhängig davon, ob das Protokoll
    schon genehmigt ist. Deshalb hat jeder Verweis aus ``MEMBER_NAME_SNAPSHOTS`` ein Feld mit dem
    gesicherten Namen. Es wird gesetzt

    - beim Speichern, sobald der Verweis gesetzt oder geändert wird (ein ausdrücklich geleerter
      Verweis leert auch den Namen),
    - spätestens beim Entfernen der Mitgliedschaft mit dem dann aktuellen Namen
      (:func:`apps.work.faction.services.preserve_member_names`, ohne ``save()``).

    Angezeigt wird, solange die Mitgliedschaft besteht, der aktuelle Name, danach der gesicherte
    (:func:`apps.common.formatting.member_name`).
    """

    #: Verweis auf die Mitgliedschaft → Feld mit dem gesicherten Namen
    MEMBER_NAME_SNAPSHOTS: ClassVar[dict[str, str]] = {}

    class Meta:
        abstract = True

    @classmethod
    def from_db(cls, db: Any, field_names: Any, values: Any, **kwargs: Any) -> Any:
        # Geladene Verweise merken: So erkennt save() geänderte und ausdrücklich geleerte Verweise.
        instance = super().from_db(db, field_names, values, **kwargs)
        instance._stored_member_ids = instance._loaded_member_ids()
        return instance

    def _loaded_member_ids(self) -> dict[str, Any]:
        """Geladene Verweise; zurückgestellte Felder bleiben außen vor (keine zusätzliche Abfrage)."""
        return {fk: self.__dict__[f"{fk}_id"] for fk in self.MEMBER_NAME_SNAPSHOTS if f"{fk}_id" in self.__dict__}

    def _refresh_member_name_snapshots(self, update_fields: Any) -> list[str]:
        """Gesicherte Namen zu gesetzten oder geänderten Verweisen nachführen; liefert die geänderten Felder."""
        stored: dict[str, Any] = getattr(self, "_stored_member_ids", {})
        changed = []
        for fk, snapshot_field in self.MEMBER_NAME_SNAPSHOTS.items():
            attname = f"{fk}_id"
            if attname not in self.__dict__:
                continue
            if update_fields is not None and fk not in update_fields and attname not in update_fields:
                continue
            member_id = self.__dict__[attname]
            current = getattr(self, snapshot_field)
            if member_id is None:
                # Nur ein ausdrücklich geleerter Verweis leert den Namen. Beim Entfernen des Mitglieds
                # leert SET_NULL den Verweis ohne save(); der gesicherte Name bleibt dann stehen.
                name = "" if stored.get(fk) is not None else current
            elif current and stored.get(fk) == member_id:
                continue
            else:
                name = formatting.member_name_snapshot(getattr(self, fk))
            if name != current:
                setattr(self, snapshot_field, name)
                changed.append(snapshot_field)
        return changed

    def save(self, *args: Any, **kwargs: Any) -> None:
        update_fields = kwargs.get("update_fields")
        changed = self._refresh_member_name_snapshots(update_fields)
        if update_fields is not None and changed:
            kwargs["update_fields"] = [*update_fields, *changed]
        super().save(*args, **kwargs)
        self._stored_member_ids = self._loaded_member_ids()


class FactionMeeting(MemberNameSnapshotMixin, EncryptionMixin, models.Model):
    """
    Internal faction/organization meeting.

    Separate from public OParl meetings - these are internal.
    """

    # Sitzungsleitung und Schriftführung (Issue #874): Namen bleiben nach dem Entfernen der Mitgliedschaft
    MEMBER_NAME_SNAPSHOTS = {
        "chaired_by": "chaired_by_name_snapshot",
        "minute_taker": "minute_taker_name_snapshot",
    }

    STATUS_CHOICES = [
        ("draft", "Entwurf"),
        ("planned", "Geplant"),
        ("invited", "Eingeladen"),
        ("ongoing", "Läuft"),
        ("completed", "Abgeschlossen"),
        ("cancelled", "Abgesagt"),
    ]

    PROTOCOL_STATUS_CHOICES = [
        ("draft", "Entwurf"),
        ("pending", "Zur Genehmigung"),
        ("approved", "Genehmigt"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="faction_meetings",
        verbose_name="Organisation",
    )
    # Sitzungsart (Issue #1231): Nummern und die Kette zur vorherigen Sitzung gelten je Art. Sitzungen aus einer
    # Reihe bekommen die Art der Reihe, sonst die Standardart.
    meeting_type = models.ForeignKey(
        FactionMeetingType,
        on_delete=models.RESTRICT,
        blank=True,
        related_name="meetings",
        verbose_name="Sitzungsart",
    )

    # Basic info
    title = VerschluesseltesTextfeld(max_length=200, verbose_name="Titel", einzeilig=True)
    description = VerschluesseltesTextfeld(blank=True, verbose_name="Beschreibung")
    meeting_number = models.PositiveIntegerField(
        default=0, verbose_name="Sitzungsnummer", help_text="Fortlaufende Nummer der Sitzung"
    )

    # Link to previous meeting (for protocol approval workflow)
    previous_meeting = models.OneToOneField(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="next_meeting",
        verbose_name="Vorherige Sitzung",
        help_text="Die vorherige Fraktionssitzung (für Protokollgenehmigung)",
    )

    # Schedule (optional link)
    schedule = models.ForeignKey(
        FactionMeetingSchedule,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="meetings",
        verbose_name="Sitzungsplan",
    )

    # Erzeugung aus der Sitzungsreihe (Issue #61): Solltermin des Plans —
    # macht die rollierende Erzeugung idempotent (ein Termin je Plan+Datum)
    scheduled_date = models.DateField(
        blank=True,
        null=True,
        verbose_name="Plantermin",
        help_text="Solltermin laut Sitzungsreihe (für automatisch erzeugte Sitzungen)",
    )

    # Ausfallgrund (Issue #61): warum der Termin ersatzlos entfällt
    cancellation_reason = VerschluesseltesTextfeld(
        max_length=300, blank=True, verbose_name="Ausfallgrund", einzeilig=True
    )

    # Timing
    start = models.DateTimeField(verbose_name="Beginn")
    end = models.DateTimeField(blank=True, null=True, verbose_name="Ende")
    # Tatsächlicher Beginn (Issue #874): gesetzt beim Starten; ältere Sitzungen haben ihn nicht
    started_at = models.DateTimeField(blank=True, null=True, verbose_name="Gestartet um")

    # Sitzungsleitung und Schriftführung (Issue #874). Wer die Schriftführung hat, darf in der laufenden
    # Sitzung protokollieren (Notizen, Aufgaben, Beschluss) und die Anwesenheit pflegen.
    chaired_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="chaired_faction_meetings",
        verbose_name="Sitzungsleitung",
    )
    chaired_by_name_snapshot = VerschluesseltesTextfeld(
        max_length=formatting.MEMBER_NAME_MAX_LENGTH,
        blank=True,
        default="",
        db_default="",
        verbose_name="Sitzungsleitung (Name, gesichert)",
        einzeilig=True,
    )
    minute_taker = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="minuted_faction_meetings",
        verbose_name="Schriftführung",
    )
    minute_taker_name_snapshot = VerschluesseltesTextfeld(
        max_length=formatting.MEMBER_NAME_MAX_LENGTH,
        blank=True,
        default="",
        db_default="",
        verbose_name="Schriftführung (Name, gesichert)",
        einzeilig=True,
    )

    # Location
    location = VerschluesseltesTextfeld(max_length=500, blank=True, verbose_name="Ort", einzeilig=True)
    is_virtual = models.BooleanField(default=False, verbose_name="Online-Sitzung")
    video_link = VerschluesseltesTextfeld(
        max_length=200, blank=True, verbose_name="Video-Link", einzeilig=True, validators=[URLValidator()]
    )

    # Status
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="draft", verbose_name="Status")

    # Invitations
    invitation_sent = models.BooleanField(default=False, verbose_name="Einladung versendet")
    invitation_sent_at = models.DateTimeField(blank=True, null=True, verbose_name="Einladung versendet am")
    invitation_sequence = models.PositiveIntegerField(
        default=0,
        verbose_name="Einladungs-Sequenz",
        help_text="ICS-SEQUENCE: wird bei jeder Aktualisierung/Nachladung erhöht",
    )
    invitation_updated_at = models.DateTimeField(
        blank=True, null=True, verbose_name="Aktualisierte Einladung versendet am"
    )
    # Änderungen der Tagesordnung nach dem Versand ohne Aktualisierung übernommen (Issue #1285): Bis hierhin gelten sie
    # als erledigt, der Hinweis „Tagesordnung geändert“ kommt erst mit der nächsten Änderung wieder
    agenda_change_acknowledged_at = models.DateTimeField(
        blank=True, null=True, verbose_name="Änderungen ohne Aktualisierung übernommen am"
    )
    reminder_sent_at = models.DateTimeField(blank=True, null=True, verbose_name="Erinnerung versendet am")

    # Einladungslogik je Organisation (Issue #62): Im Freigabe-Modus wird der
    # Versand erst nach ausdrücklicher Freigabe durch Vorstand/Vorsitz
    # ausgelöst. Stellv. Vorsitz darf ohne formale Delegation direkt
    # freigeben — auditiert wird schlicht, WER es war.
    invitation_released_at = models.DateTimeField(
        blank=True, null=True, verbose_name="Einladungsversand freigegeben am"
    )
    invitation_released_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="released_faction_invitations",
        verbose_name="Freigegeben von",
    )
    # Freigabe-Hinweise an Vorstand/Vorsitz (Standard: 24 h und 3 h vor dem
    # geplanten Versandzeitpunkt) — je Sitzung höchstens einmal
    release_notice_first_sent_at = models.DateTimeField(
        blank=True, null=True, verbose_name="Freigabe-Hinweis (24 h) versandt am"
    )
    release_notice_final_sent_at = models.DateTimeField(
        blank=True, null=True, verbose_name="Freigabe-Hinweis (3 h) versandt am"
    )

    # Zu- und Absagen (Issue #871): standardmäßig aus, je Sitzung einschaltbar
    rsvp_enabled = models.BooleanField(default=False, db_default=False, verbose_name="Zu- und Absagen")
    # Automatik (Issue #871): Erinnerung zum Eintragen von TOPs und Protokollversand je Sitzung höchstens einmal
    agenda_reminder_sent_at = models.DateTimeField(blank=True, null=True, verbose_name="TOP-Erinnerung versandt am")
    protocol_sent_at = models.DateTimeField(blank=True, null=True, verbose_name="Protokoll versandt am")
    # „Offene erinnern“ (Issue #1071): zuletzt von Hand an alle ohne Rückmeldung erinnert; Sperrfrist gegen Mehrfachklicks
    rsvp_reminder_sent_at = models.DateTimeField(
        blank=True, null=True, verbose_name="An offene Rückmeldungen erinnert am"
    )
    # Erstversand beansprucht am (Issue #871): Bleibt ein Anspruch ohne ``invitation_sent_at`` hängen
    # (Prozess beendet), gibt ihn der Einladungslauf nach einer Frist frei und versendet erneut.
    invitation_claimed_at = models.DateTimeField(blank=True, null=True, verbose_name="Einladungsversand beansprucht am")
    # Anmeldung im Opt-out-Modus steht aus (Issue #529): Beim Erstversand als Auftrag des Abonnements
    # ``benachrichtigung`` gesetzt, vom Auftrag nach dem Versand gelöscht. Scheitert der Auftrag, holt ihn das erneute
    # Einladen (eine Aktualisierung) nach.
    invitation_registration_pending = models.BooleanField(
        default=False, db_default=False, verbose_name="Anmeldung nach dem Erstversand steht aus"
    )

    # Teilnahme-Workflow (Issue #67): Nach der Sitzung bestätigt der
    # Vorstand (Vorsitz/stellv. Vorsitz) die Teilnahmen final — mit
    # Zeitstempel und auditiertem Bestätiger. Bestätigte Teilnahmen sind
    # die Grundlage für den Teilnahmenachweis (Issue #68).
    attendance_confirmed_at = models.DateTimeField(blank=True, null=True, verbose_name="Teilnahmen bestätigt am")
    attendance_confirmed_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="attendance_confirmed_meetings",
        verbose_name="Teilnahmen bestätigt von",
    )

    # Protocol (encrypted)
    protocol_encrypted = EncryptedTextField(verbose_name="Protokoll")
    protocol_status = models.CharField(
        max_length=20,
        choices=PROTOCOL_STATUS_CHOICES,
        default="draft",
        verbose_name="Protokollstatus",
    )
    protocol_approved = models.BooleanField(default=False, verbose_name="Protokoll genehmigt")
    protocol_approved_at = models.DateTimeField(blank=True, null=True)
    protocol_approved_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_protocols",
        verbose_name="Genehmigt von",
    )
    protocol_approved_in = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_previous_protocols",
        verbose_name="Genehmigt in Sitzung",
        help_text="Die Sitzung, in der dieses Protokoll genehmigt wurde",
    )

    # Link to public meeting if preparing for one
    related_meeting = models.ForeignKey(
        "insight_core.OParlMeeting",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="faction_preparations",
        verbose_name="Vorbereitete Sitzung",
        help_text="Öffentliche Sitzung die in dieser Fraktionssitzung vorbereitet wird",
    )

    # Metadata — null bei automatisch aus der Sitzungsreihe erzeugten
    # Sitzungen (Issue #61)
    created_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_faction_meetings",
        verbose_name="Erstellt von",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Fraktionssitzung"
        verbose_name_plural = "Fraktionssitzungen"
        ordering = ["-start"]
        indexes = [
            models.Index(fields=["organization", "start"]),
            models.Index(fields=["organization", "status"]),
        ]
        constraints = [
            # Idempotente Erzeugung aus der Sitzungsreihe (Issue #61)
            models.UniqueConstraint(
                fields=["schedule", "scheduled_date"],
                condition=models.Q(scheduled_date__isnull=False),
                name="uniq_faction_meeting_schedule_scheduled_date",
            ),
        ]

    def __str__(self):
        return f"{self.title} ({self.start.date()})"

    def save(self, *args: Any, **kwargs: Any) -> None:
        assign_default_meeting_type(self)
        super().save(*args, **kwargs)

    def get_encryption_organization(self):
        return self.organization

    @property
    def chaired_by_name(self) -> str:
        """Sitzungsleitung; nach dem Entfernen der Mitgliedschaft der gesicherte Name, sonst leer."""
        if not self.chaired_by_id and not self.chaired_by_name_snapshot:
            return ""
        return formatting.member_name(self.chaired_by, self.chaired_by_name_snapshot)

    @property
    def minute_taker_name(self) -> str:
        """Schriftführung; nach dem Entfernen der Mitgliedschaft der gesicherte Name, sonst leer."""
        if not self.minute_taker_id and not self.minute_taker_name_snapshot:
            return ""
        return formatting.member_name(self.minute_taker, self.minute_taker_name_snapshot)

    @property
    def is_upcoming(self) -> bool:
        return self.start > timezone.now()

    @property
    def is_past(self) -> bool:
        return self.end and self.end < timezone.now()

    @property
    def has_pending_protocol_approval(self) -> bool:
        """
        Ist das Protokoll der vorherigen Sitzung noch nicht genehmigt? Nur wenn sie stattgefunden hat: Die Kette
        reicht in die Zukunft (Issue #1295), vor der Sitzung davor gibt es kein Protokoll.
        """
        from .kette import hat_stattgefunden

        vorige = self.previous_meeting
        return vorige is not None and hat_stattgefunden(vorige) and not vorige.protocol_approved

    def get_faction_settings(self) -> dict:
        """
        Gespeicherte Einstellungen dieser Sitzung: die der Organisation, darüber die Übersteuerung ihrer Sitzungsart
        (Issue #1240, :func:`apps.work.faction.regeln.einstellungen`). Fehlende Felder ersetzt der Aufrufer.
        """
        from .regeln import einstellungen

        return einstellungen(self)

    @property
    def nichtoeffentlich_erlaubt(self) -> bool:
        """Bietet die Sitzungsart einen nichtöffentlichen Teil an (Issue #1240)? Bestehende NÖ-TOPs bleiben geschützt."""
        from .regeln import nichtoeffentlich_erlaubt

        return nichtoeffentlich_erlaubt(self)

    @property
    def abstimmungen_erlaubt(self) -> bool:
        """Gibt es in dieser Sitzung Abstimmungen und Beschlussfähigkeit (Sitzungsart, Issue #1240)?"""
        from .regeln import abstimmungen_erlaubt

        return abstimmungen_erlaubt(self)

    def approval_item_texts(self) -> tuple[str, str]:
        """
        Titel und Beschreibung des Genehmigungs-TOPs, wie Work sie aus den Einstellungen anlegt (Platzhalter ersetzt).
        Auch zum Vergleich: Stimmt der TOP noch damit überein, hat ihn niemand bearbeitet (Issue #1071).
        """
        settings = self.get_faction_settings()

        # Default-Texte (Issue #63): verbindliche Standard-Formulierung,
        # je Organisation und je Sitzungsart (Issue #1240) anpassbar
        default_title_with_prev = "Tagesordnung festlegen und letztes Protokoll genehmigen"
        default_title_no_prev = "Tagesordnung festlegen"

        # Leere Vorlagen fallen auf den Default zurück (Issue #63)
        if self.previous_meeting:
            title_template = settings.get("first_agenda_title_with_previous") or default_title_with_prev
        else:
            title_template = settings.get("first_agenda_title_no_previous") or default_title_no_prev
        title = self._replace_placeholders(title_template)
        description = self._replace_placeholders(settings.get("first_agenda_description", ""))
        return title, description

    def create_approval_agenda_item(self) -> "FactionAgendaItem":
        """
        Create the first agenda item for TO/protocol approval.

        Uses organization settings for custom title template with placeholders:
        - {datum_letzte_sitzung} - Date of previous meeting
        - {titel_letzte_sitzung} - Title of previous meeting
        - {nr} - Meeting number
        - {datum} - Date of current meeting
        """
        title, description = self.approval_item_texts()

        # Check if approval item already exists
        existing = self.agenda_items.filter(is_approval_item=True).first()
        if existing:
            # Update existing
            existing.title = title
            existing.set_description_encrypted(description)
            existing.approves_meeting = self.previous_meeting
            existing.save()
            return existing

        # Create new approval item - can't use set_description_encrypted during create
        # because get_encryption_organization() needs the meeting relationship
        item = FactionAgendaItem(
            meeting=self,
            number="1",
            title=title,
            visibility="public",
            is_approval_item=True,
            approves_meeting=self.previous_meeting,
            order=0,  # Always first
        )
        # Now we can encrypt since the meeting relationship is set
        if description:
            item.set_description_encrypted(description)
        item.save()
        return item

    def _replace_placeholders(self, template: str) -> str:
        """Replace placeholders in a template string."""
        if not template:
            return ""

        replacements = {
            "{nr}": str(self.meeting_number) if self.meeting_number else "",
            "{datum}": self.start.strftime("%d.%m.%Y") if self.start else "",
            "{titel}": self.title or "",
        }

        if self.previous_meeting:
            prev = self.previous_meeting
            replacements.update(
                {
                    "{datum_letzte_sitzung}": prev.start.strftime("%d.%m.%Y") if prev.start else "",
                    "{titel_letzte_sitzung}": prev.title or "",
                    "{nr_letzte_sitzung}": str(prev.meeting_number) if prev.meeting_number else "",
                }
            )
        else:
            # Remove placeholders referencing previous meeting
            replacements.update(
                {
                    "{datum_letzte_sitzung}": "",
                    "{titel_letzte_sitzung}": "",
                    "{nr_letzte_sitzung}": "",
                }
            )

        result = template
        for placeholder, value in replacements.items():
            result = result.replace(placeholder, value)

        return result

    def submit_protocol_for_approval(self):
        """Submit the protocol for approval in the next meeting."""
        if self.protocol_status == "approved":
            return False  # Already approved
        self.protocol_status = "pending"
        self.save(update_fields=["protocol_status"])
        return True

    @classmethod
    def get_next_meeting_number(cls, organization: Any, meeting_type: FactionMeetingType | None = None) -> int:
        """Nächste Sitzungsnummer; jede Sitzungsart zählt für sich (Issue #1231), ohne Angabe die Standardart."""
        if meeting_type is None:
            meeting_type = FactionMeetingType.default_for(organization)
        return meeting_type.next_number()

    @classmethod
    def find_previous_meeting(
        cls, organization: Any, before_date: Any = None, meeting_type: FactionMeetingType | None = None
    ) -> "FactionMeeting | None":
        """
        Letzte Sitzung vor einem Zeitpunkt, die stattfindet (nicht abgesagt), nur in derselben Sitzungsart (Issue
        #1231); ohne Angabe in der Standardart. Der Status zählt nicht (Issue #1295): Die Reihe legt ihre Termine im
        Voraus an, die Sitzung davor ist dann noch nicht abgeschlossen. Die Verkettung selbst pflegt
        :mod:`apps.work.faction.kette`.
        """
        same_type = {"meeting_type__is_default": True} if meeting_type is None else {"meeting_type": meeting_type}
        qs = cls.objects.filter(organization=organization, **same_type).exclude(status="cancelled")
        if before_date:
            qs = qs.filter(start__lt=before_date)

        return qs.order_by("-start").first()


#: Teile der Tagesordnung, in denen ein TOP stehen kann (``FactionAgendaItem.visibility``)
AGENDA_PARTS = frozenset({"public", "internal"})


class FactionAgendaItem(EncryptionMixin, models.Model):
    """
    Agenda item for a faction meeting.

    Can be linked to a public agenda item for preparation.
    Supports hierarchy: TOP 1, TOP 1.1, TOP 1.2, etc.
    """

    VISIBILITY_CHOICES = [
        ("public", "Öffentlich"),
        ("internal", "Nicht-öffentlich"),
    ]

    # Proposal status for allowing Sachkundige Bürger*innen to propose agenda items
    PROPOSAL_STATUS_CHOICES = [
        ("active", "Aktiv"),
        ("proposed", "Vorgeschlagen"),
        ("rejected", "Abgelehnt"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    meeting = models.ForeignKey(
        FactionMeeting,
        on_delete=models.CASCADE,
        related_name="agenda_items",
        verbose_name="Sitzung",
    )

    # Hierarchy - parent for sub-items (TOP 1.1, 1.2, etc.)
    parent = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="children",
        verbose_name="Übergeordneter TOP",
        help_text="Für Unterpunkte wie TOP 1.1, 1.2",
    )

    # Item info
    number = models.CharField(max_length=20, verbose_name="TOP-Nr.", blank=True)
    title = VerschluesseltesTextfeld(max_length=500, verbose_name="Titel", einzeilig=True)

    # Visibility - public or internal (non-public)
    visibility = models.CharField(
        max_length=20, choices=VISIBILITY_CHOICES, default="public", verbose_name="Sichtbarkeit"
    )
    description_encrypted = EncryptedTextField(verbose_name="Beschreibung")

    # Special approval item for protocol/agenda approval workflow
    is_approval_item = models.BooleanField(
        default=False,
        verbose_name="Genehmigungs-TOP",
        help_text="Automatisch erstellter TOP für Protokoll-/TO-Genehmigung",
    )
    approves_meeting = models.ForeignKey(
        FactionMeeting,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approval_agenda_items",
        verbose_name="Genehmigt Sitzung",
        help_text="Die vorherige Sitzung deren Protokoll hier genehmigt wird",
    )

    # Herkunft aus der Standard-Tagesordnung der Organisation (Issue #872)
    standard_item = models.ForeignKey(
        FactionStandardAgendaItem,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="meeting_items",
        verbose_name="Aus Standard-TOP",
    )

    # Link to public agenda item
    related_agenda_item = models.ForeignKey(
        "insight_core.OParlAgendaItem",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="faction_items",
        verbose_name="Öffentlicher TOP",
    )

    # Notizen der laufenden Sitzung (Issue #874): formatiert (HTML nach der Positivliste des Editors,
    # apps/work/sanitize.py), ein gemeinsames Dokument je TOP. Bisherige Protokolleinträge bleiben unverändert.
    notes_encrypted = EncryptedTextField(verbose_name="Notizen")
    notes_updated_at = models.DateTimeField(blank=True, null=True, verbose_name="Notizen geändert am")

    # Decision (encrypted)
    decision_encrypted = EncryptedTextField(verbose_name="Beschluss")
    has_decision = models.BooleanField(default=False, verbose_name="Beschluss gefasst")

    # Kopie des Abstimmungsergebnisses. Anzeigen lesen ausschließlich FactionDecision
    # (recorded_decision); die Felder bleiben für ältere Images beim Rückfall bestehen.
    votes_for = models.PositiveIntegerField(default=0, verbose_name="Ja-Stimmen")
    votes_against = models.PositiveIntegerField(default=0, verbose_name="Nein-Stimmen")
    votes_abstain = models.PositiveIntegerField(default=0, verbose_name="Enthaltungen")

    # Linked motions (DMS)
    related_motions = models.ManyToManyField(
        "work.Motion",
        blank=True,
        related_name="linked_agenda_items",
        verbose_name="Verknüpfte Anträge",
    )

    # Linked OParl Papers (RIS-Vorlagen)
    related_papers = models.ManyToManyField(
        "insight_core.OParlPaper",
        blank=True,
        related_name="linked_faction_items",
        verbose_name="Verknüpfte RIS-Vorlagen",
    )

    # Reference links (internal/external documents)
    reference_links = VerschluesseltesJSONFeld(
        default=list,
        blank=True,
        verbose_name="Referenz-Links",
        help_text="Links zu internen oder externen Dokumenten [{label, url}]",
    )

    # Ordering
    order = models.PositiveIntegerField(default=0, verbose_name="Reihenfolge")

    # Proposal system (for Sachkundige Bürger*innen)
    proposal_status = models.CharField(
        max_length=20,
        choices=PROPOSAL_STATUS_CHOICES,
        default="active",
        verbose_name="Vorschlagsstatus",
        help_text="Für TOPs die von Sachkundigen Bürger*innen vorgeschlagen wurden",
    )
    proposed_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="proposed_agenda_items",
        verbose_name="Vorgeschlagen von",
    )
    proposed_at = models.DateTimeField(null=True, blank=True, verbose_name="Vorgeschlagen am")
    #: Herkunft des Vorschlags: leer von einem Mitglied, sonst aus dem Ratsinformationssystem (Issue #1826,
    #: ``ris_vorschlaege.py``)
    PROPOSAL_SOURCE_RIS = "ris"
    proposal_source = models.CharField(
        max_length=10,
        blank=True,
        default="",
        db_default="",
        choices=[("", "Mitglied"), (PROPOSAL_SOURCE_RIS, "Ratsinformationssystem")],
        verbose_name="Herkunft des Vorschlags",
    )
    reviewed_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reviewed_agenda_items",
        verbose_name="Geprüft von",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True, verbose_name="Geprüft am")
    rejection_reason = VerschluesseltesTextfeld(blank=True, verbose_name="Ablehnungsgrund")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Fraktions-TOP"
        verbose_name_plural = "Fraktions-TOPs"
        ordering = ["order", "number"]
        indexes = [
            models.Index(fields=["meeting", "proposal_status"]),
        ]

    def __str__(self):
        return f"{self.number}: {self.title}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        # Letzte Sicherung (Issue #1240): Eine Sitzungsart ohne nichtöffentlichen Teil bekommt keine neuen NÖ-TOPs.
        # Die Wege der Oberfläche prüfen vorher selbst und melden es verständlich; bestehende NÖ-TOPs bleiben, wie sie sind.
        if self._state.adding and self.visibility == "internal" and self.meeting_id is not None:
            from .regeln import pruefe_nichtoeffentlich

            pruefe_nichtoeffentlich(self.meeting, self.visibility)
        # Nur die beiden Teile der Tagesordnung: Der Wert steuert die Sichtbarkeit und steht in Skript-Ausdrücken der
        # Vorlagen; die Wege der Oberfläche weisen andere Werte vorher mit einer Meldung ab
        if self.visibility not in AGENDA_PARTS:
            raise ValueError("Unbekannter Teil der Tagesordnung.")
        super().save(*args, **kwargs)

    def get_encryption_organization(self):
        return self.meeting.organization

    def accept_proposal(self, reviewed_by):
        """Accept a proposed agenda item."""
        if self.proposal_status != "proposed":
            return False
        self.proposal_status = "active"
        self.reviewed_by = reviewed_by
        self.reviewed_at = timezone.now()
        self.save(update_fields=["proposal_status", "reviewed_by", "reviewed_at"])
        return True

    def reject_proposal(self, reviewed_by, reason=""):
        """Reject a proposed agenda item."""
        if self.proposal_status != "proposed":
            return False
        self.proposal_status = "rejected"
        self.reviewed_by = reviewed_by
        self.reviewed_at = timezone.now()
        self.rejection_reason = reason
        self.save(update_fields=["proposal_status", "reviewed_by", "reviewed_at", "rejection_reason"])
        return True

    @property
    def is_proposal(self) -> bool:
        """Check if this is a proposed item (not yet active)."""
        return self.proposal_status == "proposed"

    @property
    def is_rejected(self) -> bool:
        """Check if this proposal was rejected."""
        return self.proposal_status == "rejected"

    @property
    def notes_html(self):
        """
        Notizen der Sitzungsansicht (Issue #874) als bereinigtes HTML nach der Positivliste des Editors, sonst leer.

        Für alle lesenden Stellen (Sitzungsansicht, Protokoll, Niederschrift).
        """
        from apps.work.sanitize import safe_editor_html

        if not self.notes_encrypted:
            return ""
        return safe_editor_html(self.get_notes_decrypted())

    @property
    def recorded_decision(self):
        """
        Erfasstes Abstimmungsergebnis (FactionDecision) oder ``None``.

        Einzige Quelle für Anzeigen (Niederschrift, öffentliches Protokoll): Die Kopie am TOP
        (``has_decision``/``votes_*``) setzte früher auch ein Protokolleintrag „Beschluss“ ohne
        Stimmen – als 0/0/0.
        """
        from django.core.exceptions import ObjectDoesNotExist

        try:
            return self.decision
        except ObjectDoesNotExist:
            return None


class FactionNotesState(models.Model):
    """
    Zustand des gemeinsamen Editors (Yjs) für die Notizen eines TOPs (Live-Mitschreiben, Issue #874).

    Eigene Tabelle, damit TOP-Abfragen den Zustand nicht mitladen. Verschlüsselt mit dem Organisationsschlüssel wie
    der Zustand der Dokumente (work/0057). Maßgeblich für Protokoll, PDF und Versand bleibt das Notizenfeld am TOP;
    ``stand`` ist der Fingerabdruck der Notizen, die zu diesem Zustand gehören. Speichert jemand ohne Verbindung
    (Formular, Protokollseite), entfällt der Zustand und wird aus den Notizen neu aufgebaut.
    """

    item = models.OneToOneField(
        FactionAgendaItem, on_delete=models.CASCADE, related_name="notizen_zustand", verbose_name="TOP"
    )
    yjs_encrypted = models.BinaryField(editable=False, verbose_name="Editor-Zustand (verschlüsselt)")
    stand = models.CharField(max_length=16, verbose_name="Fingerabdruck der zugehörigen Notizen")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Zustand der Live-Notizen"
        verbose_name_plural = "Zustände der Live-Notizen"

    def __str__(self) -> str:
        return f"Live-Notizen {self.item_id}"

    def get_encryption_organization(self) -> Any:
        return self.item.meeting.organization

    def _verschluesselung(self) -> Any:
        from apps.common.encryption import TenantEncryption

        return TenantEncryption(self.get_encryption_organization())

    def get_state(self) -> bytes | None:
        """Zustand im Klartext; ``None``, wenn er fehlt oder nicht lesbar ist (dann neu aus den Notizen)."""
        from apps.common.encryption import DecryptionError

        if not self.yjs_encrypted:
            return None
        try:
            return self._verschluesselung().decrypt_bytes(bytes(self.yjs_encrypted)) or None
        except DecryptionError:
            return None

    def set_state(self, state: bytes) -> None:
        self.yjs_encrypted = self._verschluesselung().encrypt_bytes(state)


class FactionAttendance(Mandantenbezug, MemberNameSnapshotMixin):
    """
    Attendance tracking for faction meetings.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "meeting__organization"

    MEMBER_NAME_SNAPSHOTS = {
        "membership": "member_name_snapshot",
        "confirmed_final_by": "confirmed_final_by_name_snapshot",
    }

    STATUS_CHOICES = [
        ("invited", "Eingeladen"),
        ("confirmed", "Zugesagt"),
        ("declined", "Abgesagt"),
        ("tentative", "Vielleicht"),
        ("present", "Anwesend"),
        ("absent", "Abwesend"),
        ("excused", "Entschuldigt"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    meeting = models.ForeignKey(
        FactionMeeting, on_delete=models.CASCADE, related_name="attendances", verbose_name="Sitzung"
    )
    membership = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="faction_attendances",
        verbose_name="Mitglied",
    )
    # Name des Mitglieds, bleibt nach dem Entfernen der Mitgliedschaft erhalten (Issue #591)
    member_name_snapshot = VerschluesseltesTextfeld(
        max_length=formatting.MEMBER_NAME_MAX_LENGTH,
        blank=True,
        default="",
        db_default="",
        verbose_name="Name des Mitglieds (gesichert)",
        einzeilig=True,
    )

    # Guest support
    is_guest = models.BooleanField(default=False, verbose_name="Ist Gast")
    guest_name = VerschluesseltesTextfeld(max_length=200, blank=True, verbose_name="Name des Gastes", einzeilig=True)

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="invited", verbose_name="Status")

    # Teilnahmeart (Issue #67): "vor Ort" oder "online" — digitale
    # Teilnahme gilt als Vollteilnahme, die Unterscheidung dient
    # ausschließlich Auswertungen
    PARTICIPATION_TYPE_CHOICES = [
        ("onsite", "Vor Ort"),
        ("online", "Online"),
    ]
    participation_type = models.CharField(
        max_length=10,
        choices=PARTICIPATION_TYPE_CHOICES,
        default="onsite",
        verbose_name="Teilnahmeart",
    )

    # Finale Bestätigung durch den Vorstand (Issue #67) — Snapshot je
    # Teilnahme als Grundlage für den Teilnahmenachweis (Issue #68)
    confirmed_final_at = models.DateTimeField(blank=True, null=True, verbose_name="Final bestätigt am")
    confirmed_final_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="finally_confirmed_attendances",
        verbose_name="Final bestätigt von",
    )
    confirmed_final_by_name_snapshot = VerschluesseltesTextfeld(
        max_length=formatting.MEMBER_NAME_MAX_LENGTH,
        blank=True,
        default="",
        db_default="",
        verbose_name="Final bestätigt von (Name, gesichert)",
        einzeilig=True,
    )

    # Response
    response_message = VerschluesseltesTextfeld(blank=True, verbose_name="Nachricht", help_text="Begründung bei Absage")
    responded_at = models.DateTimeField(blank=True, null=True, verbose_name="Antwort am")

    # Versandergebnis der Einladung je Person (Issue #1071): Stand des letzten Versands (Erstversand oder
    # Aktualisierung). „Verschickt“ heißt an den Mailversand der Organisation übergeben; Fehler mit Grund.
    invitation_mailed_at = models.DateTimeField(blank=True, null=True, verbose_name="Einladung verschickt am")
    invitation_error = VerschluesseltesTextfeld(
        max_length=300,
        blank=True,
        default="",
        db_default="",
        verbose_name="Einladung nicht verschickt, Grund",
        einzeilig=True,
    )
    invitation_without_internal = models.BooleanField(
        default=False, db_default=False, verbose_name="Einladung ohne nichtöffentlichen Teil"
    )
    # Neueste Fassung der Einladung (``FactionMeeting.invitation_sequence``), die an den Mailversand ging (Issue #529):
    # Ein Auftrag des Abonnements ``benachrichtigung`` schreibt nur an, wer diese Fassung noch nicht hat. Leer bei
    # Einladungen vor diesem Feld und solange keine rausging.
    invitation_mailed_sequence = models.PositiveIntegerField(
        blank=True, null=True, verbose_name="Einladung verschickt in Fassung"
    )
    # Erinnerung an die offene Rückmeldung („Offene erinnern“, Issue #1071): Ergebnis wie beim Versand der Einladung
    rsvp_reminder_mailed_at = models.DateTimeField(blank=True, null=True, verbose_name="An Rückmeldung erinnert am")
    rsvp_reminder_error = VerschluesseltesTextfeld(
        max_length=300,
        blank=True,
        default="",
        db_default="",
        verbose_name="Erinnerung nicht verschickt, Grund",
        einzeilig=True,
    )
    # Erinnerung an die Sitzung (Issue #1071, Standard 48 Stunden vorher): Ergebnis je Person; wer schon erinnert
    # wurde, bekommt keine zweite
    reminder_mailed_at = models.DateTimeField(blank=True, null=True, verbose_name="An die Sitzung erinnert am")
    reminder_error = VerschluesseltesTextfeld(
        max_length=300,
        blank=True,
        default="",
        db_default="",
        verbose_name="Erinnerung an die Sitzung nicht verschickt, Grund",
        einzeilig=True,
    )

    # Check-in
    checked_in_at = models.DateTimeField(blank=True, null=True, verbose_name="Eingecheckt um")
    checked_out_at = models.DateTimeField(blank=True, null=True, verbose_name="Ausgecheckt um")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Anwesenheit"
        verbose_name_plural = "Anwesenheiten"
        ordering = ["is_guest", "created_at"]

    def __str__(self):
        if self.is_guest:
            return f"{self.guest_name} (Gast) @ {self.meeting.title}"
        who = self.membership.user.email if self.membership else self.get_display_name()
        return f"{who} @ {self.meeting.title}"

    def get_display_name(self) -> str:
        """Name des Mitglieds oder Gasts; nach dem Entfernen der gesicherte Name (Issue #591)."""
        if self.is_guest:
            return self.guest_name
        return formatting.member_name(self.membership, self.member_name_snapshot)

    @property
    def confirmed_final_by_name(self) -> str:
        """Wer die Teilnahme final bestätigt hat; leer, wenn unbekannt."""
        if not self.confirmed_final_by_id and not self.confirmed_final_by_name_snapshot:
            return ""
        return formatting.member_name(self.confirmed_final_by, self.confirmed_final_by_name_snapshot)

    @property
    def duration(self) -> timedelta | None:
        """Calculate attendance duration if checked in and out."""
        if self.checked_in_at and self.checked_out_at:
            return self.checked_out_at - self.checked_in_at
        return None


class FactionProtocolEntry(MemberNameSnapshotMixin, EncryptionMixin, models.Model):
    """
    Protocol entry during a faction meeting.

    Captures live notes during the meeting including:
    - Speech contributions (Wortbeiträge)
    - Decisions (Beschlüsse)
    - Action items (Aufgaben)
    - General notes
    """

    MEMBER_NAME_SNAPSHOTS = {
        "speaker": "speaker_name_snapshot",
        "action_assignee": "action_assignee_name_snapshot",
    }

    ENTRY_TYPE_CHOICES = [
        ("speech", "Wortbeitrag"),
        ("decision", "Beschluss"),
        ("action", "Aufgabe"),
        ("note", "Notiz"),
        ("vote", "Abstimmung"),
        # Nachtrag (Issue #63): einziger nach endgültiger Protokoll-
        # Genehmigung noch zulässiger Eintragstyp — sichtbar gekennzeichnet,
        # das Original wird niemals verändert
        ("addendum", "Nachtrag"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    meeting = models.ForeignKey(
        FactionMeeting,
        on_delete=models.CASCADE,
        related_name="protocol_entries",
        verbose_name="Sitzung",
    )

    agenda_item = models.ForeignKey(
        FactionAgendaItem,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="protocol_entries",
        verbose_name="TOP",
    )

    entry_type = models.CharField(max_length=20, choices=ENTRY_TYPE_CHOICES, default="note", verbose_name="Art")

    content_encrypted = EncryptedTextField(verbose_name="Inhalt")

    # Speaker (for speech entries)
    speaker = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="protocol_speeches",
        verbose_name="Redner",
    )
    # Namen bleiben nach dem Entfernen der Mitgliedschaft erhalten (Issue #591)
    speaker_name_snapshot = VerschluesseltesTextfeld(
        max_length=formatting.MEMBER_NAME_MAX_LENGTH,
        blank=True,
        default="",
        db_default="",
        verbose_name="Redner (Name, gesichert)",
        einzeilig=True,
    )

    # Action item specifics
    action_assignee = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="protocol_actions",
        verbose_name="Verantwortlich",
    )
    action_assignee_name_snapshot = VerschluesseltesTextfeld(
        max_length=formatting.MEMBER_NAME_MAX_LENGTH,
        blank=True,
        default="",
        db_default="",
        verbose_name="Verantwortlich (Name, gesichert)",
        einzeilig=True,
    )
    action_due_date = models.DateField(null=True, blank=True, verbose_name="Fällig bis")
    action_completed = models.BooleanField(default=False, verbose_name="Erledigt")

    # Ordering
    order = models.PositiveIntegerField(default=0, verbose_name="Reihenfolge")

    # Metadata
    created_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_protocol_entries",
        verbose_name="Erstellt von",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Protokolleintrag"
        verbose_name_plural = "Protokolleinträge"
        ordering = ["order", "created_at"]

    def __str__(self):
        content = self.get_content_decrypted()
        preview = content[:50] if content else ""
        return f"{self.get_entry_type_display()}: {preview}..."

    @property
    def audit_repr(self) -> str:
        """
        Beschreibung für die Änderungshistorie (Issue #66) — enthält NIEMALS
        den entschlüsselten Inhalt (im Gegensatz zu __str__).
        """
        label = self.get_entry_type_display()
        try:
            if self.agenda_item_id and self.agenda_item:
                return f"{label} zu TOP {self.agenda_item.number}"
        except Exception:
            pass
        return f"{label} (ohne TOP)"

    @property
    def content(self):
        """Get decrypted content for templates."""
        return self.get_content_decrypted()

    @property
    def speaker_name(self) -> str:
        """Redner:in; nach dem Entfernen der Mitgliedschaft der gesicherte Name (Issue #591), sonst leer."""
        if not self.speaker_id and not self.speaker_name_snapshot:
            return ""
        return formatting.member_name(self.speaker, self.speaker_name_snapshot)

    @property
    def action_assignee_name(self) -> str:
        """Zuständige Person einer Aufgabe; nach dem Entfernen der gesicherte Name, sonst leer."""
        if not self.action_assignee_id and not self.action_assignee_name_snapshot:
            return ""
        return formatting.member_name(self.action_assignee, self.action_assignee_name_snapshot)

    def get_encryption_organization(self):
        return self.meeting.organization

    # -- Endgültige Protokollsperre (Issue #63) ---------------------------

    def _protocol_locked(self) -> bool:
        """Ist das Protokoll der zugehörigen Sitzung endgültig genehmigt?"""
        if not self.meeting_id:
            return False
        return FactionMeeting.objects.filter(pk=self.meeting_id, protocol_approved=True).exists()

    def save(self, *args, **kwargs):
        """
        Endgültige Sperre (Issue #63): Nach der Genehmigung ist das
        Vorprotokoll ENDGÜLTIG gesperrt — auch für Admins. Bestehende
        Einträge sind unveränderbar; neue Einträge sind ausschließlich als
        sichtbarer Nachtrag (entry_type="addendum") zulässig.
        """
        if self._protocol_locked():
            if not self._state.adding:
                raise ValueError(
                    "Das Protokoll ist endgültig genehmigt — Originaleinträge sind unveränderbar. "
                    "Korrekturen sind nur als Nachtrag möglich."
                )
            if self.entry_type != "addendum":
                raise ValueError("Das Protokoll ist endgültig genehmigt — neue Einträge sind nur als Nachtrag möglich.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        """Endgültige Sperre (Issue #63): keine Löschung genehmigter Protokolleinträge."""
        if self._protocol_locked():
            raise ValueError("Das Protokoll ist endgültig genehmigt — Einträge können nicht gelöscht werden.")
        super().delete(*args, **kwargs)


class FactionDecision(Mandantenbezug, models.Model):
    """
    Voting result for a faction agenda item.

    Tracks the outcome of votes taken during the meeting.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "agenda_item__meeting__organization"

    RESULT_CHOICES = [
        ("accepted", "Angenommen"),
        ("rejected", "Abgelehnt"),
        ("postponed", "Vertagt"),
        ("modified", "Geändert angenommen"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    agenda_item = models.OneToOneField(
        FactionAgendaItem, on_delete=models.CASCADE, related_name="decision", verbose_name="TOP"
    )

    # Voting result
    votes_yes = models.PositiveIntegerField(default=0, verbose_name="Ja-Stimmen")
    votes_no = models.PositiveIntegerField(default=0, verbose_name="Nein-Stimmen")
    votes_abstain = models.PositiveIntegerField(default=0, verbose_name="Enthaltungen")

    result = models.CharField(max_length=20, choices=RESULT_CHOICES, verbose_name="Ergebnis")

    # Decision text (if different from agenda item)
    decision_text = VerschluesseltesTextfeld(
        blank=True, verbose_name="Beschlusstext", help_text="Nur ausfüllen wenn abweichend vom TOP"
    )

    # Notes
    notes = VerschluesseltesTextfeld(blank=True, verbose_name="Anmerkungen")

    # Metadata
    recorded_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recorded_decisions",
        verbose_name="Erfasst von",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Abstimmungsergebnis"
        verbose_name_plural = "Abstimmungsergebnisse"

    def __str__(self):
        return f"{self.agenda_item.number}: {self.get_result_display()}"

    @property
    def total_votes(self):
        return self.votes_yes + self.votes_no + self.votes_abstain

    @property
    def passed(self):
        return self.result in ["accepted", "modified"]


class FactionAuditLog(Mandantenbezug, models.Model):
    """
    Änderungshistorie für Fraktionssitzungen (Issue #66).

    Revisionssichere Protokollierung aller Aktionen rund um
    Fraktionssitzungen — wer hat was wann geändert. Einträge entstehen
    automatisch über Model-Signale (apps/work/faction/audit.py) sowie
    explizit für Spezial-Ereignisse (Einladungsversand, Genehmigung,
    Teilnahme-Änderungen, automatische Erzeugung/Ausfälle).
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "organization"

    ACTION_CHOICES = [
        ("create", "Erstellt"),
        ("update", "Geändert"),
        ("delete", "Gelöscht"),
        ("status", "Statuswechsel"),
        ("invitation_sent", "Einladung versandt"),
        ("invitation_updated", "Aktualisierte Einladung versandt"),
        ("reminder_sent", "Erinnerung versandt"),
        ("protocol_submitted", "Protokoll zur Genehmigung"),
        ("protocol_approved", "Protokoll genehmigt"),
        ("participation", "Teilnahme geändert"),
        ("proposal", "TOP vorgeschlagen"),
        ("proposal_accepted", "TOP-Vorschlag angenommen"),
        ("proposal_rejected", "TOP-Vorschlag abgelehnt"),
        ("decision", "Abstimmung erfasst"),
        ("generated", "Automatisch erzeugt"),
        ("auto_cancelled", "Automatisch entfallen"),
        ("invitation_released", "Einladungsversand freigegeben"),
        ("release_notice_sent", "Freigabe-Hinweis versandt"),
        ("addendum", "Nachtrag erfasst"),
        ("attendance_confirmed", "Teilnahmen bestätigt"),
        ("certificate_issued", "Teilnahmenachweis ausgestellt"),
        ("attendance_exported", "Teilnahmen-Sammel-Export erstellt"),
        ("api_settings_changed", "Öffentliche API konfiguriert"),
        # Ordner „Nichtöffentliche Vorgänge“ im Dokumentenspeicher (Issue #873)
        ("internal_document_stored", "Nichtöffentliche Unterlage abgelegt"),
        ("internal_document_access", "Nichtöffentliche Unterlage aufgerufen"),
        ("agenda_reminder_sent", "Erinnerung zum Eintragen von TOPs versandt"),
        ("protocol_sent", "Protokoll versandt"),
        # Sitzungsreihe bearbeitet (Issue #1071): Zahl der angepassten, verschobenen und ersetzten Termine
        ("schedule_changed", "Sitzungsreihe geändert"),
        # Export (PDF/DOCX) oder Anhang eines Dokuments durch einen Gast (Issue #582)
        ("guest_download", "Dokument von Gast heruntergeladen"),
        # Export oder Anhang eines geteilten Dokuments durch eine andere Organisation (Issue #582)
        ("external_download", "Dokument von anderer Organisation heruntergeladen"),
        # Gesamtexport der Organisation (Issue #1795)
        ("full_export", "Gesamtexport angestoßen"),
        ("full_export_download", "Gesamtexport heruntergeladen"),
        ("full_export_delete", "Gesamtexport gelöscht"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="faction_audit_logs",
        verbose_name="Organisation",
    )

    # Akteur (Membership kann später gelöscht werden — Label bleibt erhalten)
    membership = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="faction_audit_entries",
        verbose_name="Mitglied",
    )
    actor_label = VerschluesseltesTextfeld(max_length=200, blank=True, verbose_name="Akteur", einzeilig=True)
    # Unveränderliche Kopie der Membership-ID (Issue #221): ``membership`` wird beim Löschen
    # geleert und ist deshalb nicht Teil des Hashes, diese Referenz schon.
    membership_ref = models.UUIDField(blank=True, null=True, editable=False, verbose_name="Mitglied-Referenz")
    ip_address = VerschluesseltesTextfeld(
        blank=True, null=True, verbose_name="IP-Adresse", einzeilig=True, validators=[validate_ipv46_address]
    )
    user_agent = VerschluesseltesTextfeld(blank=True, verbose_name="User-Agent")

    # Aktion
    action = models.CharField(max_length=50, choices=ACTION_CHOICES, verbose_name="Aktion")

    # Betroffenes Objekt
    model_name = models.CharField(max_length=100, verbose_name="Modell")
    object_id = models.UUIDField(verbose_name="Objekt-ID")
    object_repr = VerschluesseltesTextfeld(
        max_length=500, blank=True, verbose_name="Objekt-Beschreibung", einzeilig=True
    )

    # Zugehörige Sitzung (für Deep-Links/Filter; nullable, überlebt Löschung nicht)
    meeting_id_ref = models.UUIDField(null=True, blank=True, verbose_name="Sitzungs-ID")

    # NÖ-Kennzeichnung (Issue #64): Einträge zu nicht-öffentlichen TOPs
    # werden Nicht-Vereidigten nur maskiert angezeigt
    is_internal = models.BooleanField(default=False, verbose_name="Nicht-öffentlicher Inhalt")

    # Änderungs-Diff (verschlüsselte Felder maskiert)
    changes = VerschluesseltesJSONFeld(default=dict, blank=True, verbose_name="Änderungen")

    # Zeitpunkt: setzt die Hash-Kette beim Schreiben (unter der Sperre des Kettenkopfs)
    created_at = models.DateTimeField(default=timezone.now, editable=False, verbose_name="Zeitpunkt")

    # Hash-Kette je Organisation (Issue #221, apps/common/audit_chain.py); NULL = Altbestand
    seq = models.BigIntegerField(blank=True, null=True, editable=False, verbose_name="Laufende Nummer")
    prev_hash = models.CharField(max_length=64, blank=True, null=True, editable=False, verbose_name="Vorgänger-Hash")
    entry_hash = models.CharField(max_length=64, blank=True, null=True, editable=False, verbose_name="Eintrags-Hash")

    class Meta:
        verbose_name = "Fraktions-Audit-Eintrag"
        verbose_name_plural = "Fraktions-Änderungshistorie"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["organization", "model_name", "object_id"]),
            models.Index(fields=["organization", "created_at"]),
            models.Index(fields=["organization", "meeting_id_ref"]),
        ]
        constraints = [
            # Keine Verzweigung der Kette, auch wenn die Sperre einmal fehlen sollte (Issue #221)
            models.UniqueConstraint(
                fields=["organization", "seq"], condition=models.Q(seq__isnull=False), name="uniq_faction_audit_seq"
            ),
        ]

    def __str__(self):
        return f"{self.actor_label or 'System'}: {self.action} {self.model_name} {self.object_repr}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Revisionssicherheit: Einträge sind unveränderbar; neue Einträge laufen über die Hash-Kette."""
        if not self._state.adding:
            raise ValueError("Audit-Einträge sind unveränderbar und können nicht aktualisiert werden.")
        from apps.common import audit_chain

        if audit_chain.is_chain_insert(self):
            super().save(*args, **kwargs)
            return
        audit_chain.append(audit_chain.FACTION, self)

    def delete(self, *args, **kwargs):
        """Revisionssicherheit: Einträge können nicht gelöscht werden."""
        raise ValueError("Audit-Einträge sind unveränderbar und können nicht gelöscht werden.")


class FactionAttendanceCertificate(models.Model):
    """
    Ausstellung eines Teilnahmenachweises (Issue #68).

    Jeder Download erzeugt eine dokumentierte Ausstellung mit opakem
    Prüf-Token und Prüfsumme. Die öffentliche Verifikations-Seite
    (/nachweis/<token>/) zeigt AUSSCHLIESSLICH: gültig/ungültig,
    Ausstellungsdatum, Organisation, Anzahl bestätigter Teilnahmen und
    Zeitraum — niemals Namen oder andere personenbezogene Daten. Der Name
    steht nur im PDF selbst, das die Inhaberin/der Inhaber vorzeigt.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="attendance_certificates",
        verbose_name="Organisation",
    )

    # Inhaber:in des Nachweises — erscheint NUR im PDF, nie auf der
    # Verifikations-Seite
    membership = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="attendance_certificates",
        verbose_name="Mitglied",
    )

    issued_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="issued_attendance_certificates",
        verbose_name="Ausgestellt von",
    )

    period_start = models.DateField(verbose_name="Zeitraum von")
    period_end = models.DateField(verbose_name="Zeitraum bis")
    attendance_count = models.PositiveIntegerField(default=0, verbose_name="Bestätigte Teilnahmen")

    # Opakes Prüf-Token (kein Personenbezug, nicht erratbar)
    token = models.CharField(
        max_length=64, unique=True, default=generate_opaque_token, editable=False, verbose_name="Prüfcode"
    )
    # SHA-256 über die bestätigten Teilnahmen (Manipulationsschutz)
    checksum = models.CharField(max_length=64, blank=True, verbose_name="Prüfsumme")

    issued_at = models.DateTimeField(auto_now_add=True, verbose_name="Ausgestellt am")

    class Meta:
        verbose_name = "Teilnahmenachweis"
        verbose_name_plural = "Teilnahmenachweise"
        ordering = ["-issued_at"]
        indexes = [
            models.Index(fields=["organization", "membership"]),
        ]

    def __str__(self):
        return f"Teilnahmenachweis {self.period_start} – {self.period_end} ({self.attendance_count} Teilnahmen)"

    @property
    def audit_repr(self) -> str:
        """Beschreibung für die Änderungshistorie — ohne Klarnamen."""
        return (
            f"Teilnahmenachweis {self.period_start.strftime('%d.%m.%Y')}"
            f" – {self.period_end.strftime('%d.%m.%Y')} ({self.attendance_count} Teilnahmen)"
        )


class CalendarFeedToken(HashedTokenMixin, models.Model):
    """
    Persönlicher iCal-Feed-Token (Issue #70).

    Ein opakes Zufalls-Token je Benutzer:in — die Feed-URL enthält weder
    User-ID noch Organisations-Slug und ist damit nicht rückführbar.
    Kalender-Clients rufen den Feed OHNE Login ab; die Sicherheit liegt
    ausschließlich im Token, das jederzeit in den Profileinstellungen
    erneuert werden kann (alte URL wird sofort ungültig).

    Gespeichert wird nur der SHA-256-Hash (apps/common/tokens.py). Die Feed-URL erscheint deshalb nur
    direkt nach dem Erzeugen; wer sie später noch einmal braucht, erzeugt eine neue.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    user = models.OneToOneField(
        "accounts.User",
        on_delete=models.CASCADE,
        related_name="calendar_feed_token",
        verbose_name="Benutzer:in",
    )

    token = models.CharField(
        max_length=64,
        unique=True,
        default=unusable_token_hash,
        editable=False,
        verbose_name="Feed-Token (SHA-256)",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    regenerated_at = models.DateTimeField(blank=True, null=True, verbose_name="Zuletzt erneuert")

    class Meta:
        verbose_name = "Kalender-Feed-Token"
        verbose_name_plural = "Kalender-Feed-Tokens"

    def __str__(self):
        return f"Kalender-Feed für {self.user.email}"

    @classmethod
    def issue_for_user(cls, user, token: str | None = None) -> "CalendarFeedToken":
        """
        Neue Feed-URL für die Person: legt den Eintrag an oder erneuert das Token.

        Die bisherige URL wird sofort ungültig. Das neue Token steht nur in ``plain_token``; ``token`` hat der Aufrufer
        erzeugt (Befehl ``work.calendar_feed.regenerate``), sonst entsteht ein neues.
        """
        feed = cls.objects.filter(user=user).first()
        if feed is None:
            feed = cls(user=user)
            feed.issue_token(token)
            feed.save()
            return feed
        feed.issue_token(token)
        feed.regenerated_at = timezone.now()
        feed.save(update_fields=["token", "regenerated_at"])
        return feed

    @classmethod
    def find_active(cls, raw_token: object) -> "CalendarFeedToken | None":
        """Feed eines aktiven Kontos zum Token aus der URL, sonst ``None``."""
        return cls.find_by_token(raw_token, cls.objects.select_related("user").filter(user__is_active=True))


class FactionPublicApiAccess(models.Model):
    """
    Öffentliche API v1 je Organisation (Issue #71).

    Bewusstes Opt-in (Default: AUS). Der Zugriff läuft über ein opakes
    Zufalls-Token in der URL — kein Organisations-Slug, dadurch nicht
    enumerierbar. Das Token ist jederzeit regenerierbar (alte URLs werden
    sofort ungültig). Die API liefert ausschließlich ÖFFENTLICHE Termine
    und Tagesordnungen: niemals NÖ-TOPs (auch nicht als Platzhalter),
    niemals Protokollinhalte/Beschlüsse/Teilnehmer.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    organization = models.OneToOneField(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="public_api_access",
        verbose_name="Organisation",
    )

    is_enabled = models.BooleanField(default=False, verbose_name="Öffentliche API aktiviert")

    token = models.CharField(
        max_length=64, unique=True, default=generate_opaque_token, editable=False, verbose_name="API-Token"
    )

    # Konfigurierbarer Zeitraum für vergangene Sitzungen (in Tagen)
    past_days = models.PositiveIntegerField(default=90, verbose_name="Vergangene Sitzungen (Tage)")
    # Zeitraum für zukünftige Sitzungen (in Tagen)
    future_days = models.PositiveIntegerField(default=365, verbose_name="Kommende Sitzungen (Tage)")

    # Inhaltsumfang der Antworten
    show_location = models.BooleanField(default=True, verbose_name="Sitzungsort ausliefern")
    show_agenda = models.BooleanField(default=True, verbose_name="Tagesordnung ausliefern")

    # CORS: leer = alle Ursprünge (*); sonst kommagetrennte erlaubte Origins
    allowed_origins = models.TextField(
        blank=True,
        verbose_name="Erlaubte Origins (CORS)",
        help_text="Leer = alle. Sonst z. B. https://fraktion-beispiel.de, https://www.fraktion-beispiel.de",
    )

    # Client-Caching (Cache-Control max-age in Sekunden)
    cache_seconds = models.PositiveIntegerField(default=300, verbose_name="Cache-Dauer (Sekunden)")

    # Nutzungsstatistik (nur Zähler + Zeitpunkt, keine IPs)
    request_count = models.PositiveBigIntegerField(default=0, verbose_name="Abrufe gesamt")
    last_request_at = models.DateTimeField(blank=True, null=True, verbose_name="Letzter Abruf")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Öffentlicher API-Zugang"
        verbose_name_plural = "Öffentliche API-Zugänge"

    def __str__(self):
        status = "aktiv" if self.is_enabled else "inaktiv"
        return f"Öffentliche API für {self.organization.name} ({status})"

    @property
    def audit_repr(self) -> str:
        return f"Öffentliche Fraktions-API ({'aktiviert' if self.is_enabled else 'deaktiviert'})"

    @classmethod
    def for_organization(cls, organization) -> "FactionPublicApiAccess":
        """Zugangs-Konfiguration holen oder (deaktiviert) anlegen."""
        obj, _created = cls.objects.get_or_create(organization=organization)
        return obj

    def regenerate(self):
        """Token erneuern — bisherige API-URLs werden sofort ungültig."""
        self.token = generate_opaque_token()
        self.save(update_fields=["token", "updated_at"])
        return self

    def origin_list(self) -> list[str]:
        """Erlaubte CORS-Origins als bereinigte Liste (leer = alle)."""
        normalized = self.allowed_origins.replace("\n", ",")
        return [origin.strip().rstrip("/") for origin in normalized.split(",") if origin.strip()]


class FactionAgendaItemAttachment(Mandantenbezug, AttachmentDisplayMixin, models.Model):
    """Datei-Anhang eines Fraktions-TOPs."""

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "agenda_item__meeting__organization"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    agenda_item = models.ForeignKey(
        FactionAgendaItem,
        on_delete=models.CASCADE,
        related_name="attachments",
        verbose_name="TOP",
    )
    file = VerschluesseltesDateifeld(upload_to=faction_attachment_path, verbose_name="Datei")
    # Eingepackter Datenschlüssel der Datei (Issue #1695, apps/common/dateiverschluesselung.py)
    file_schluessel = models.BinaryField(null=True, blank=True, editable=False)
    filename = VerschluesseltesTextfeld(max_length=255, verbose_name="Dateiname", einzeilig=True)
    mime_type = models.CharField(max_length=100, blank=True, verbose_name="MIME-Typ")
    file_size = models.PositiveIntegerField(default=0, verbose_name="Dateigröße (Bytes)")
    uploaded_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        related_name="faction_item_attachments",
        verbose_name="Hochgeladen von",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "TOP-Anhang"
        verbose_name_plural = "TOP-Anhänge"
        ordering = ["-created_at"]

    def __str__(self):
        return self.filename
