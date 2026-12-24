# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Notification models for the Work module.

Provides a centralized notification system with:
- Multiple notification types (meetings, tasks, motions, etc.)
- Read/unread status tracking
- Optional email delivery
- User preferences per notification type
"""

import uuid

from django.db import models
from django.utils import timezone

from apps.common.feldverschluesselung import Mandantenbezug, VerschluesseltesJSONFeld, VerschluesseltesTextfeld


class NotificationType(models.TextChoices):
    """Available notification types."""

    # Meetings
    MEETING_REMINDER = "meeting_reminder", "Sitzungserinnerung"
    MEETING_UPDATED = "meeting_updated", "Sitzung aktualisiert"
    MEETING_CANCELLED = "meeting_cancelled", "Sitzung abgesagt"

    # Tasks
    TASK_ASSIGNED = "task_assigned", "Aufgabe zugewiesen"
    TASK_DUE_SOON = "task_due_soon", "Aufgabe fällig"
    TASK_COMPLETED = "task_completed", "Aufgabe erledigt"
    TASK_COMMENT = "task_comment", "Kommentar zur Aufgabe"

    # Eigene Termine im Kalender (Issue #1489)
    TERMIN_EINLADUNG = "termin_einladung", "Einladung zu einem Termin"
    TERMIN_UMFRAGE = "termin_umfrage", "Terminumfrage"

    # Motions
    MOTION_SHARED = "motion_shared", "Antrag geteilt"
    MOTION_COMMENT = "motion_comment", "Kommentar zum Antrag"
    MOTION_STATUS = "motion_status", "Antragsstatus geändert"
    MOTION_ASSIGNED = "motion_assigned", "Dokument zugewiesen"
    MOTION_DUE_SOON = "motion_due_soon", "Dokument fällig"
    MOTION_APPROVAL_REQUESTED = "motion_approval_req", "Freigabe angefragt"
    MOTION_APPROVAL_DECIDED = "motion_approval_dec", "Freigabe entschieden"

    # Faction
    FACTION_MEETING_REMINDER = "faction_reminder", "Fraktionssitzung"
    FACTION_MEETING_UPDATED = "faction_updated", "Fraktionssitzung aktualisiert"
    FACTION_INVITATION_RELEASE = "faction_inv_release", "Einladungsfreigabe erforderlich"
    # Sitzungs-Workflow (Issue #70)
    FACTION_INVITATION = "faction_invitation", "Einladung zur Fraktionssitzung"
    FACTION_PROPOSAL_DECIDED = "faction_prop_decided", "TOP-Vorschlag entschieden"
    FACTION_PROTOCOL_APPROVED = "faction_prot_approved", "Fraktionsprotokoll genehmigt"
    # @-Erwähnung in den Notizen eines TOPs (Issue #874)
    FACTION_MENTION = "faction_mention", "Erwähnung im Protokoll"

    # Organization
    MEMBER_JOINED = "member_joined", "Neues Mitglied"
    REGISTRATION_REQUEST = "registration_request", "Registrierungsanfrage"
    ROLE_CHANGED = "role_changed", "Rolle geändert"

    # Support
    SUPPORT_TICKET_CREATED = "support_created", "Support-Ticket erstellt"
    SUPPORT_TICKET_REPLY = "support_reply", "Neue Antwort auf Ticket"
    SUPPORT_TICKET_STATUS = "support_status", "Ticketstatus geändert"
    SUPPORT_TICKET_RESOLVED = "support_resolved", "Ticket gelöst"
    SUPPORT_TICKET_ESCALATED = "support_escalated", "Ticket eskaliert"

    # Change Requests
    CHANGE_REQUEST_NEW = "change_request_new", "Neuer Änderungsantrag"
    CHANGE_REQUEST_DECIDED = "change_request_decided", "Änderungsantrag entschieden"

    # Absence
    ABSENCE_DEPUTY = "absence_deputy", "Stellvertretung zugewiesen"

    # System
    SYSTEM_MESSAGE = "system", "Systemnachricht"
    ANNOUNCEMENT = "announcement", "Ankündigung"


#: Arten, die Mitglieder in den Benachrichtigungseinstellungen steuern, nach Bereich in
#: Anzeigereihenfolge. Formular und Speichern nutzen dieselbe Liste: Gespeichert werden nur diese
#: Arten, alle übrigen bleiben unverändert (Issue #423).
PREFERENCE_CATEGORIES: dict[str, tuple[str, ...]] = {
    "meetings": (
        NotificationType.MEETING_REMINDER.value,
        NotificationType.MEETING_UPDATED.value,
        NotificationType.MEETING_CANCELLED.value,
        NotificationType.TERMIN_EINLADUNG.value,
        NotificationType.TERMIN_UMFRAGE.value,
    ),
    "tasks": (
        NotificationType.TASK_ASSIGNED.value,
        NotificationType.TASK_DUE_SOON.value,
        NotificationType.TASK_COMPLETED.value,
        NotificationType.TASK_COMMENT.value,
    ),
    "motions": (
        NotificationType.MOTION_SHARED.value,
        NotificationType.MOTION_COMMENT.value,
        NotificationType.MOTION_STATUS.value,
        NotificationType.MOTION_ASSIGNED.value,
        NotificationType.MOTION_DUE_SOON.value,
        NotificationType.MOTION_APPROVAL_REQUESTED.value,
        NotificationType.MOTION_APPROVAL_DECIDED.value,
    ),
    "faction": (
        NotificationType.FACTION_INVITATION.value,
        NotificationType.FACTION_MEETING_REMINDER.value,
        NotificationType.FACTION_MEETING_UPDATED.value,
        NotificationType.FACTION_INVITATION_RELEASE.value,
        NotificationType.FACTION_PROPOSAL_DECIDED.value,
        NotificationType.FACTION_PROTOCOL_APPROVED.value,
        NotificationType.FACTION_MENTION.value,
    ),
    "organization": (
        NotificationType.MEMBER_JOINED.value,
        NotificationType.ROLE_CHANGED.value,
    ),
    "support": (
        NotificationType.SUPPORT_TICKET_CREATED.value,
        NotificationType.SUPPORT_TICKET_REPLY.value,
        NotificationType.SUPPORT_TICKET_STATUS.value,
        NotificationType.SUPPORT_TICKET_RESOLVED.value,
        NotificationType.SUPPORT_TICKET_ESCALATED.value,
    ),
    "system": (
        NotificationType.CHANGE_REQUEST_NEW.value,
        NotificationType.CHANGE_REQUEST_DECIDED.value,
        NotificationType.ABSENCE_DEPUTY.value,
        NotificationType.SYSTEM_MESSAGE.value,
        NotificationType.ANNOUNCEMENT.value,
    ),
}

#: Überschrift und Inhalt je Bereich, in Anzeigereihenfolge (Einstellungen, Sammelmail)
BEREICHE: dict[str, tuple[str, str]] = {
    "meetings": ("Sitzungen und Termine", "Erinnerungen, Änderungen, Absagen, Einladungen und Umfragen"),
    "tasks": ("Aufgaben", "Zugewiesen, fällig, kommentiert und erledigt"),
    "motions": ("Dokumente", "Geteilt, kommentiert, zugewiesen, Fristen, Status und Freigaben"),
    "faction": ("Interne Sitzungen", "Einladungen, Erinnerungen, Vorschläge, Erwähnungen und Protokolle"),
    "organization": ("Organisation", "Neue Mitglieder und geänderte Rollen"),
    "support": ("Support", "Antworten und Stand Ihrer Anfragen"),
    "system": ("Mitteilungen", "Ankündigungen, Änderungsanträge und Stellvertretungen"),
}

#: Im Formular steuerbare Arten (flach, in Anzeigereihenfolge).
CONFIGURABLE_TYPES: tuple[str, ...] = tuple(ntype for types in PREFERENCE_CATEGORIES.values() for ntype in types)

#: Wege, die sich je Art einstellen lassen
KANAELE: tuple[str, ...] = ("in_app", "email", "push")

#: Hinweise im Formular zu einzelnen Arten
PREFERENCE_HINTS: dict[str, str] = {
    # Abschaltbar ist nur der Hinweis in mandari; die Einladung selbst geht immer per E-Mail raus
    NotificationType.FACTION_INVITATION.value: "Die förmliche Einladungs-Mail kommt unabhängig davon.",
}


def preference_hint(notification_type: str) -> str:
    """Hinweis zu einer Art im Einstellungsformular (leer, wenn es keinen gibt)."""
    return PREFERENCE_HINTS.get(notification_type, "")


#: Metadaten-Schlüssel einer zurückgezogenen Ankündigung (Issue #857): Glocke, Zähler und Meldung blenden sie
#: aus, die Benachrichtigung bleibt gespeichert
ANNOUNCEMENT_WITHDRAWN_KEY = "zurueckgezogen_am"

#: Metadaten-Schlüssel einer Nachricht zu einer Aufgabe, die beim Löschen zu einem nichtöffentlichen TOP gehörte:
#: Nach dem Löschen lässt sich das nicht mehr feststellen, der gespeicherte Text nennt aber Titel und Auszug
TASK_NON_PUBLIC_KEY = "aufgabe_nichtoeffentlich"

#: Immer aktive Arten – nicht im Formular, gespeicherte Einstellungen werden ignoriert:
#: - Registrierungsanfrage: Hinweis an die Verwaltenden; ohne ihn bliebe eine Anfrage unbemerkt liegen.
ALWAYS_ACTIVE_TYPES: frozenset[str] = frozenset({NotificationType.REGISTRATION_REQUEST.value})

#: Zu diesen Arten geht die E-Mail auf eigenem Weg hinaus, auch ohne Eintrag in mandari (``faction/invitations.py``: Hinweis
#: auf die ausstehende Freigabe). Sie lässt sich deshalb unabhängig von „In mandari“ abwählen.
EIGENER_MAILWEG: frozenset[str] = frozenset({NotificationType.FACTION_INVITATION_RELEASE.value})

#: Arten, die ohne eigene Einstellung auch als Push-Mitteilung kommen (Issue #1987): was die Person selbst betrifft oder
#: eilt. Alles Übrige steht in der Glocke und lässt sich in den Einstellungen dazunehmen.
PUSH_VORGABE: frozenset[str] = frozenset(
    ntype.value
    for ntype in (
        NotificationType.MEETING_REMINDER,
        NotificationType.MEETING_UPDATED,
        NotificationType.MEETING_CANCELLED,
        NotificationType.TERMIN_EINLADUNG,
        NotificationType.TASK_ASSIGNED,
        NotificationType.TASK_DUE_SOON,
        NotificationType.TASK_COMMENT,
        NotificationType.MOTION_SHARED,
        NotificationType.MOTION_COMMENT,
        NotificationType.MOTION_ASSIGNED,
        NotificationType.MOTION_DUE_SOON,
        NotificationType.MOTION_APPROVAL_REQUESTED,
        NotificationType.MOTION_APPROVAL_DECIDED,
        NotificationType.FACTION_INVITATION,
        NotificationType.FACTION_MEETING_REMINDER,
        NotificationType.FACTION_MEETING_UPDATED,
        NotificationType.FACTION_INVITATION_RELEASE,
        NotificationType.FACTION_PROPOSAL_DECIDED,
        NotificationType.FACTION_MENTION,
        NotificationType.REGISTRATION_REQUEST,
        NotificationType.SUPPORT_TICKET_REPLY,
        NotificationType.ABSENCE_DEPUTY,
        NotificationType.ANNOUNCEMENT,
    )
)


class Notification(Mandantenbezug, models.Model):
    """
    A notification for a user.

    Notifications are organization-scoped and can be triggered by various
    events throughout the Work module.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "recipient__organization"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    # Target user (via membership)
    recipient = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.CASCADE,
        related_name="notifications",
        verbose_name="Empfänger",
    )

    # Notification content
    notification_type = models.CharField(
        max_length=30,
        choices=NotificationType.choices,
        default=NotificationType.SYSTEM_MESSAGE,
        verbose_name="Typ",
    )
    title = VerschluesseltesTextfeld(max_length=255, verbose_name="Titel", einzeilig=True)
    message = VerschluesseltesTextfeld(verbose_name="Nachricht")

    # Optional link to related object
    link = VerschluesseltesTextfeld(max_length=500, blank=True, verbose_name="Link", einzeilig=True)

    # Actor (who triggered this notification, if any)
    actor = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="triggered_notifications",
        verbose_name="Auslöser",
    )

    # Status
    is_read = models.BooleanField(default=False, verbose_name="Gelesen")
    read_at = models.DateTimeField(null=True, blank=True, verbose_name="Gelesen am")

    # Email delivery
    email_sent = models.BooleanField(default=False, verbose_name="E-Mail gesendet")
    email_sent_at = models.DateTimeField(null=True, blank=True, verbose_name="E-Mail gesendet am")
    # Zustellung per E-Mail (Issue #1987, notifications/zustellung.py): ab wann die Mail gehen darf (leer: keine) und
    # zu welcher Mail die Benachrichtigung gehört (leer: wartet auf die nächste Sammelmail)
    email_ab = models.DateTimeField(null=True, blank=True, editable=False, verbose_name="E-Mail geplant ab")
    email_buendel = models.UUIDField(null=True, blank=True, editable=False, verbose_name="Kennung der E-Mail")

    # Metadata (flexible storage for type-specific data)
    metadata = models.JSONField(default=dict, blank=True, verbose_name="Metadaten")

    # Herkunft aus der Datendrehscheibe (Issue #529): "<event_id>:<mitgliedschaft>", eindeutig – eine
    # Benachrichtigung je Ereignis und Empfänger, auch wenn das Ereignis erneut zugestellt wird
    event_key = models.CharField(
        max_length=120, null=True, blank=True, editable=False, verbose_name="Ereignis und Empfänger"
    )

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Benachrichtigung"
        verbose_name_plural = "Benachrichtigungen"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["recipient", "is_read", "-created_at"]),
            models.Index(fields=["recipient", "notification_type"]),
            models.Index(fields=["created_at"]),
            # Teilindizes der Zustellung (work/0127, CONCURRENTLY angelegt): noch nicht Versendetes; letzte Mail je Person
            models.Index(
                fields=["email_ab"],
                condition=models.Q(email_ab__isnull=False, email_sent=False),
                name="work_notif_mail_offen",
            ),
            models.Index(
                fields=["recipient", "email_ab"],
                condition=models.Q(email_ab__isnull=False),
                name="work_notif_mail_person",
            ),
            models.Index(
                fields=["email_buendel"],
                condition=models.Q(email_buendel__isnull=False),
                name="work_notif_mail_buendel",
            ),
        ]
        constraints = [
            # Teilindex: nur Benachrichtigungen aus Ereignissen (work/0068, CONCURRENTLY angelegt)
            models.UniqueConstraint(
                fields=["event_key"],
                condition=models.Q(event_key__isnull=False),
                name="uniq_notification_event_key",
            ),
        ]

    def __str__(self):
        return f"{self.title} ({self.get_notification_type_display()})"

    def mark_as_read(self):
        """Mark this notification as read."""
        if not self.is_read:
            self.is_read = True
            self.read_at = timezone.now()
            self.save(update_fields=["is_read", "read_at"])

    @property
    def icon(self) -> str:
        """Return the Lucide icon name for this notification type."""
        icons = {
            NotificationType.MEETING_REMINDER: "calendar-clock",
            NotificationType.MEETING_UPDATED: "calendar-check",
            NotificationType.MEETING_CANCELLED: "calendar-x",
            NotificationType.TERMIN_EINLADUNG: "calendar-plus",
            NotificationType.TERMIN_UMFRAGE: "calendar-search",
            NotificationType.TASK_ASSIGNED: "clipboard-list",
            NotificationType.TASK_DUE_SOON: "alarm-clock",
            NotificationType.TASK_COMPLETED: "check-circle",
            NotificationType.TASK_COMMENT: "message-square",
            NotificationType.MOTION_SHARED: "share-2",
            NotificationType.MOTION_COMMENT: "message-circle",
            NotificationType.MOTION_STATUS: "git-branch",
            NotificationType.MOTION_ASSIGNED: "user-check",
            NotificationType.MOTION_DUE_SOON: "alarm-clock",
            NotificationType.MOTION_APPROVAL_REQUESTED: "file-check",
            NotificationType.MOTION_APPROVAL_DECIDED: "file-check-2",
            NotificationType.FACTION_MEETING_REMINDER: "users",
            NotificationType.FACTION_MEETING_UPDATED: "users-cog",
            NotificationType.FACTION_INVITATION_RELEASE: "send",
            NotificationType.FACTION_INVITATION: "mail",
            NotificationType.FACTION_PROPOSAL_DECIDED: "list-checks",
            NotificationType.FACTION_PROTOCOL_APPROVED: "file-check",
            NotificationType.FACTION_MENTION: "at-sign",
            NotificationType.MEMBER_JOINED: "user-plus",
            NotificationType.REGISTRATION_REQUEST: "user-round-search",
            NotificationType.ROLE_CHANGED: "shield",
            NotificationType.SUPPORT_TICKET_CREATED: "ticket",
            NotificationType.SUPPORT_TICKET_REPLY: "message-circle-reply",
            NotificationType.SUPPORT_TICKET_STATUS: "refresh-cw",
            NotificationType.SUPPORT_TICKET_RESOLVED: "check-circle-2",
            NotificationType.SUPPORT_TICKET_ESCALATED: "alert-triangle",
            NotificationType.CHANGE_REQUEST_NEW: "git-pull-request",
            NotificationType.CHANGE_REQUEST_DECIDED: "git-merge",
            NotificationType.ABSENCE_DEPUTY: "user-check",
            NotificationType.SYSTEM_MESSAGE: "info",
            NotificationType.ANNOUNCEMENT: "megaphone",
        }
        return icons.get(self.notification_type, "bell")

    @property
    def color(self) -> str:
        """Return the color class for this notification type."""
        colors = {
            NotificationType.MEETING_REMINDER: "blue",
            NotificationType.MEETING_UPDATED: "green",
            NotificationType.MEETING_CANCELLED: "red",
            NotificationType.TERMIN_EINLADUNG: "blue",
            NotificationType.TERMIN_UMFRAGE: "blue",
            NotificationType.TASK_ASSIGNED: "purple",
            NotificationType.TASK_DUE_SOON: "orange",
            NotificationType.TASK_COMPLETED: "green",
            NotificationType.TASK_COMMENT: "gray",
            NotificationType.MOTION_SHARED: "indigo",
            NotificationType.MOTION_COMMENT: "gray",
            NotificationType.MOTION_STATUS: "blue",
            NotificationType.MOTION_ASSIGNED: "purple",
            NotificationType.MOTION_DUE_SOON: "orange",
            NotificationType.MOTION_APPROVAL_REQUESTED: "indigo",
            NotificationType.MOTION_APPROVAL_DECIDED: "green",
            NotificationType.FACTION_MEETING_REMINDER: "purple",
            NotificationType.FACTION_MEETING_UPDATED: "purple",
            NotificationType.FACTION_INVITATION_RELEASE: "orange",
            NotificationType.FACTION_INVITATION: "purple",
            NotificationType.FACTION_PROPOSAL_DECIDED: "indigo",
            NotificationType.FACTION_PROTOCOL_APPROVED: "green",
            NotificationType.FACTION_MENTION: "indigo",
            NotificationType.MEMBER_JOINED: "green",
            NotificationType.REGISTRATION_REQUEST: "orange",
            NotificationType.ROLE_CHANGED: "yellow",
            NotificationType.SUPPORT_TICKET_CREATED: "blue",
            NotificationType.SUPPORT_TICKET_REPLY: "indigo",
            NotificationType.SUPPORT_TICKET_STATUS: "yellow",
            NotificationType.SUPPORT_TICKET_RESOLVED: "green",
            NotificationType.SUPPORT_TICKET_ESCALATED: "red",
            NotificationType.CHANGE_REQUEST_NEW: "indigo",
            NotificationType.CHANGE_REQUEST_DECIDED: "indigo",
            NotificationType.ABSENCE_DEPUTY: "blue",
            NotificationType.SYSTEM_MESSAGE: "gray",
            NotificationType.ANNOUNCEMENT: "blue",
        }
        return colors.get(self.notification_type, "gray")


class NotificationPreference(models.Model):
    """
    User preferences for notification delivery.

    Each user can configure per-type settings for in-app and email notifications.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    # User (via membership for organization context)
    membership = models.OneToOneField(
        "tenants.Membership",
        on_delete=models.CASCADE,
        related_name="notification_preferences",
        verbose_name="Mitgliedschaft",
    )

    # Global settings
    email_enabled = models.BooleanField(default=True, verbose_name="E-Mail-Benachrichtigungen aktiviert")
    push_enabled = models.BooleanField(default=True, verbose_name="Push-Benachrichtigungen aktiviert")

    # Per-type settings (JSON for flexibility)
    # Format: {"type_name": {"in_app": true, "email": true}}
    type_settings = models.JSONField(default=dict, blank=True, verbose_name="Typ-Einstellungen")

    # Quiet hours
    quiet_hours_enabled = models.BooleanField(default=False, verbose_name="Ruhezeiten aktiviert")
    quiet_hours_start = models.TimeField(null=True, blank=True, default="22:00", verbose_name="Ruhezeit Start")
    quiet_hours_end = models.TimeField(null=True, blank=True, default="07:00", verbose_name="Ruhezeit Ende")

    # Email digest
    email_digest = models.CharField(
        max_length=20,
        choices=[
            ("instant", "Sofort"),
            ("daily", "Täglich"),
            ("weekly", "Wöchentlich"),
            ("never", "Nie"),
        ],
        default="instant",
        verbose_name="E-Mail-Zusammenfassung",
    )

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Benachrichtigungseinstellung"
        verbose_name_plural = "Benachrichtigungseinstellungen"

    def __str__(self):
        return f"Notification preferences for {self.membership}"

    def is_type_enabled(self, notification_type: str, channel: str = "in_app") -> bool:
        """
        Check if a notification type is enabled for a specific channel.

        Args:
            notification_type: The notification type to check
            channel: "in_app", "email" or "push"

        Returns:
            True if the notification type is enabled for the channel
        """
        # Check global channel setting
        if channel == "email" and not self.email_enabled:
            return False
        if channel == "push" and not self.push_enabled:
            return False

        # Nicht abschaltbare Arten (Issue #423)
        if notification_type in ALWAYS_ACTIVE_TYPES:
            return True

        return self.gewaehlt(notification_type, channel)

    def gewaehlt(self, notification_type: str, channel: str) -> bool:
        """
        Was die Person zu dieser Art und diesem Weg gewählt hat, auch wenn der Weg gerade ganz ausgeschaltet ist. Ohne
        eigene Wahl: ja, Push nur bei Persönlichem und Eiligem (Issue #1987).
        """
        einstellung = self.type_settings.get(notification_type, {})
        return bool(einstellung.get(channel, notification_type in PUSH_VORGABE if channel == "push" else True))

    def get_default_settings(self) -> dict:
        """Return default settings for all notification types."""
        return {ntype.value: {"in_app": True, "email": True} for ntype in NotificationType}


class PushGeraet(models.Model):
    """
    Browser oder installierte App, die Push-Mitteilungen bekommt (Issue #1987, ``notifications/push.py``).

    Hängt an der Anmeldung (``accounts.UserSession``): Abmelden oder die Sitzung in den Sicherheitseinstellungen beenden
    beendet auch die Mitteilungen auf diesem Gerät. Das Abonnement (Adresse beim Pushdienst des Browsers und dessen
    Schlüssel) ist ein Geheimnis und liegt mit dem Personenschlüssel verschlüsselt. Die Kennung ist ein Prüfwert der
    Adresse mit geheimem Schlüssel (``push.kennung``): So gehört jede Adresse genau einem Gerät.
    Es gilt für alle Organisationen der Person, was kommt, entscheiden deren Einstellungen.
    """

    id = models.UUIDField(primary_key=True, editable=False)
    # In PostgreSQL löscht die Datenbank mit (work/0129): So gelingt das Abmelden auch einem älteren Image, das die
    # Tabelle nicht kennt
    user = models.ForeignKey(
        "accounts.User", on_delete=models.CASCADE, related_name="push_geraete", verbose_name="Person"
    )
    sitzung = models.OneToOneField(
        "accounts.UserSession", on_delete=models.CASCADE, related_name="push_geraet", verbose_name="Anmeldung"
    )
    abo = VerschluesseltesJSONFeld(person="user", verbose_name="Abonnement")
    name = VerschluesseltesTextfeld(person="user", einzeilig=True, max_length=120, verbose_name="Gerät")
    #: Titel und Text auf dem Sperrbildschirm zeigen; sonst nur Art und Organisation
    inhalt_zeigen = models.BooleanField(default=False, verbose_name="Titel und Text anzeigen")
    eingerichtet_am = models.DateTimeField(auto_now_add=True, verbose_name="Eingerichtet am")
    zuletzt_am = models.DateTimeField(null=True, blank=True, verbose_name="Letzte Mitteilung")

    class Meta:
        verbose_name = "Gerät für Push-Mitteilungen"
        verbose_name_plural = "Geräte für Push-Mitteilungen"
        ordering = ["-eingerichtet_am"]

    def __str__(self):
        return self.name
