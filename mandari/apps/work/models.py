# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Work module models - imports all submodule models.

This allows accessing all models via `from apps.work.models import ...`
"""

# Meetings
# Faction meetings
# Ende-zu-Ende-Verschlüsselung (Issue #1697)
from apps.work.e2e.models import (
    E2EAenderung,
    E2EEinmalschluessel,
    E2EGeraet,
    E2EGeraeteNachricht,
    E2ERaum,
    E2ESicherung,
    E2ESicherungsSitzung,
    E2ESignierschluessel,
    E2ETresor,
)
from apps.work.faction.models import (
    FactionAgendaItem,
    FactionAttendance,
    FactionAuditLog,
    FactionMeeting,
    FactionMeetingException,
    FactionMeetingSchedule,
    FactionStandardAgendaItem,
    FactionSuspensionRule,
)
from apps.work.meetings.models import (
    AgendaItemNote,
    AgendaItemPosition,
    MeetingPreparation,
)

# Motions
from apps.work.motions.models import (
    Motion,
    MotionComment,
    MotionDocument,
    MotionRevision,
    MotionShare,
    MotionTemplate,
)

# Notifications
from apps.work.notifications.models import (
    Notification,
    NotificationPreference,
    NotificationType,
    PushGeraet,
)

# Organization
from apps.work.organization.models import DataExport, Gesamtexport, MemberAbsence, MemberChangeRequest

# Verknüpfungen mit dem RIS-Bestand (Issue #547)
from apps.work.ris.models import (
    AnfrageEingang,
    AnfrageStatistik,
    EingegangeneAnfrage,
    RisAnker,
    RisNeuzuordnung,
)

# Suchindex der eigenen Inhalte, verschlüsselt (Issue #1698)
from apps.work.suche.models import SuchEintrag, SuchSchnappschuss, SuchStand

# Support
from apps.work.support.models import (
    SupportTicket,
    SupportTicketAttachment,
    SupportTicketMessage,
)

# Tasks
from apps.work.tasks.models import (
    Task,
    TaskComment,
)

# Eigene Termine im Kalender (Issue #1489)
from apps.work.termine.models import (
    KalenderGeraet,
    Termin,
    TerminTeilnahme,
    Terminumfrage,
    Terminvorschlag,
    UmfrageGast,
    UmfrageGastAntwort,
    UmfrageTeilnahme,
    VorschlagAntwort,
)

# Website der Organisation (Issue #1961)
from apps.work.website.models import Website

__all__ = [
    # Meetings
    "MeetingPreparation",
    "AgendaItemPosition",
    "AgendaItemNote",
    # Motions
    "Motion",
    "MotionShare",
    "MotionDocument",
    "MotionRevision",
    "MotionComment",
    "MotionTemplate",
    # Faction
    "FactionMeeting",
    "FactionMeetingSchedule",
    "FactionMeetingException",
    "FactionSuspensionRule",
    "FactionStandardAgendaItem",
    "FactionAgendaItem",
    "FactionAttendance",
    "FactionAuditLog",
    # Tasks
    "Task",
    "TaskComment",
    # Termine
    "Termin",
    "TerminTeilnahme",
    "Terminumfrage",
    "Terminvorschlag",
    "UmfrageTeilnahme",
    "VorschlagAntwort",
    "KalenderGeraet",
    "UmfrageGast",
    "UmfrageGastAntwort",
    # Website
    "Website",
    # Support
    "SupportTicket",
    "SupportTicketMessage",
    "SupportTicketAttachment",
    # Notifications
    "Notification",
    "NotificationPreference",
    "PushGeraet",
    "NotificationType",
    # Organization
    "MemberChangeRequest",
    "MemberAbsence",
    "DataExport",
    "Gesamtexport",
    # RIS-Verknüpfungen
    "AnfrageEingang",
    "AnfrageStatistik",
    "EingegangeneAnfrage",
    "RisAnker",
    "RisNeuzuordnung",
    # Ende-zu-Ende-Verschlüsselung
    "E2EAenderung",
    "E2EEinmalschluessel",
    "E2EGeraet",
    "E2EGeraeteNachricht",
    "E2ERaum",
    "E2ESicherung",
    "E2ESicherungsSitzung",
    "E2ESignierschluessel",
    "E2ETresor",
    # Suchindex
    "SuchEintrag",
    "SuchSchnappschuss",
    "SuchStand",
]
