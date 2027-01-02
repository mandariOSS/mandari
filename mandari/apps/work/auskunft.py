# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abfragen anderer Fachmodule an Work (``hub.abfragen``, Issue #1590): Work prüft Rechte und Zustand, der Aufrufer bekommt
nur JSON-Werte. Die Abfragen der gemeinsamen Schnittstelle stehen in ``apps/work/abfragen.py``.

- ``work.factionmeeting.confirmed_attendance`` (Issue #152): die vom Vorstand bestätigte Anwesenheit einer beendeten
  Fraktionssitzung, damit der Sitzungsdienst eine Meldung daran prüfen kann. Mandant ``org:<uuid>``, Auslöser ist die
  meldende Person (``user:<id>``), die Teilnahmen bestätigen darf (``invitations.can_confirm_attendance``). Liefert
  Datum, Beginn, Ende, Name der Sitzungsart und die Konten der anwesenden Mitglieder, keine Namen, keine Gäste, nichts
  aus Tagesordnung oder Protokoll. Unbekannt oder für die Person nicht sichtbar: 404, ohne Recht 403, noch nicht
  bestätigt 409.
"""

from __future__ import annotations

import uuid
from typing import Any, Final

from django.utils import timezone

from hub.abfragen import Abfrage, abfrage_handler
from hub.commands import CommandError
from hub.commands.fachfunktion import person_aus

CONFIRMED_ATTENDANCE: Final = "work.factionmeeting.confirmed_attendance"

UNBEKANNT: Final = "Die Fraktionssitzung ist nicht bekannt."
KEIN_RECHT: Final = "Nur Vorstand und Vorsitz können die Teilnahme an den Sitzungsdienst melden."
NICHT_BESTAETIGT: Final = "Bitte zuerst die Anwesenheit bestätigen."


def _uuid(roh: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(roh))
    except ValueError:
        return None


@abfrage_handler(CONFIRMED_ATTENDANCE)
def confirmed_attendance(abfrage: Abfrage) -> dict[str, Any]:
    """Bestätigte Anwesenheit einer Fraktionssitzung (siehe Moduldokumentation)."""
    from apps.tenants.models import Membership
    from apps.work.faction.invitations import can_confirm_attendance
    from apps.work.faction.models import FactionMeeting
    from apps.work.faction.sitzungsarten import darf_sehen

    art, _, roh = (abfrage.mandant or "").partition(":")
    organisation, kennung = _uuid(roh) if art == "org" else None, _uuid(abfrage.parameter.get("meeting"))
    person = person_aus(abfrage.akteur)
    membership = (
        Membership.objects.select_related("organization", "user")
        .filter(
            user_id=person,
            organization_id=organisation,
            organization__is_active=True,
            user__is_active=True,
            is_active=True,
        )
        .first()
        if organisation is not None and person is not None
        else None
    )
    meeting = (
        FactionMeeting.objects.select_related("meeting_type")
        .filter(pk=kennung, organization_id=membership.organization_id)
        .first()
        if membership is not None and kennung is not None
        else None
    )
    if meeting is None or not darf_sehen(membership, meeting):
        raise CommandError.of(404, "nicht-gefunden", UNBEKANNT)
    if not can_confirm_attendance(membership):
        raise CommandError.of(403, "keine-berechtigung", KEIN_RECHT)
    if meeting.status != "completed" or meeting.attendance_confirmed_at is None:
        raise CommandError.of(409, "nicht-bestaetigt", NICHT_BESTAETIGT)
    konten = (
        meeting.attendances.filter(status="present", is_guest=False, membership__isnull=False)
        .order_by("created_at")
        .values_list("membership__user_id", flat=True)
    )
    beginn = timezone.localtime(meeting.started_at or meeting.start)
    ende = timezone.localtime(meeting.end) if meeting.end else None
    return {
        "date": beginn.date().isoformat(),
        "start": f"{beginn:%H:%M}",
        "end": f"{ende:%H:%M}" if ende else None,
        "meeting_type": str(meeting.meeting_type.name),
        "accounts": [str(konto) for konto in konten],
    }
