# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anwesenheits- und Unterschriftenliste einer Sitzung als PDF zum Ausdrucken (Issue #1902).

Grundlage ist die Besetzung zum Sitzungsdatum (bei gemeinsamen Sitzungen aller beteiligten Gremien, je Person eine
Zeile), ergänzt um die erfasste Anwesenheit: Absagen und Zugeschaltete sind vermerkt, erfasste Zeiten stehen schon da.
Wer ohne Sitz erfasst ist (Gäste, Protokollführung), steht am Ende; dort sind auch Zeilen zum Eintragen frei. Gründe
einer Absage nennt die Liste nicht, sie liegt offen aus.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import time
from typing import Any, Final

from django.template.loader import render_to_string
from django.utils import timezone

from apps.common.pdf import html_to_pdf
from apps.session.models import SessionAttendance, SessionMeeting, SessionOrganizationMembership

from . import joint_meeting_service

#: Leere Zeilen für Personen, die niemand vorher eingetragen hat
FREIE_ZEILEN: Final = 5
_VORSITZ: Final = {"chair": 0, "hvb": 1, "deputy_chair": 2}
_VERMERKE: Final = {"declined": "hat abgesagt", "excused": "entschuldigt", "absent": "abwesend"}


@dataclass(frozen=True)
class Zeile:
    """Eine Person der Liste."""

    name: str
    funktion: str = ""
    vermerk: str = ""
    kommen: time | None = None
    gehen: time | None = None
    #: Zugeschaltete unterschreiben nicht im Saal
    zugeschaltet: bool = False


@dataclass
class Gruppe:
    titel: str
    zeilen: list[Zeile] = field(default_factory=list)
    frei: range = range(0)


def gruppen(meeting: SessionMeeting) -> list[Gruppe]:
    """Mitglieder, beratende Mitglieder, Stellvertretungen und weitere Personen, jeweils nach Namen."""
    erfasst: dict[Any, SessionAttendance] = {
        zeile.person_id: zeile for zeile in meeting.attendances.select_related("person")
    }
    mitglieder, beratend, vertretung = Gruppe("Mitglieder"), Gruppe("Beratend"), Gruppe("Stellvertretungen")
    weitere = Gruppe("Weitere Teilnehmende", frei=range(FREIE_ZEILEN))
    sitze = sorted(
        joint_meeting_service.seats(meeting),
        key=lambda sitz: (_VORSITZ.get(sitz.membership.role, 9), *_name(sitz.person)),
    )
    for sitz in sitze:
        mitglied = sitz.membership
        gruppe = (
            vertretung
            if mitglied.substitute_for_id
            else weitere
            if mitglied.role == "guest"
            else mitglieder
            if sitz.has_voting_rights
            else beratend
        )
        gruppe.zeilen.append(_zeile(sitz.person, _funktion(mitglied), erfasst.pop(sitz.person.pk, None)))
    for zeile in sorted(erfasst.values(), key=lambda zeile: _name(zeile.person)):
        weitere.zeilen.append(_zeile(zeile.person, zeile.get_role_display(), zeile))
    return [gruppe for gruppe in (mitglieder, beratend, vertretung, weitere) if gruppe.zeilen or gruppe.frei]


def _name(person: Any) -> tuple[str, str]:
    return str(person.family_name or "").casefold(), str(person.given_name or "").casefold()


def _funktion(mitglied: SessionOrganizationMembership) -> str:
    if mitglied.substitute_for is not None:
        return f"für {mitglied.substitute_for.display_name}"
    return "" if mitglied.role == "member" else str(mitglied.get_role_display())


def _zeile(person: Any, funktion: str, erfasst: SessionAttendance | None) -> Zeile:
    if erfasst is None:
        return Zeile(str(person.display_name), funktion)
    return Zeile(
        str(person.display_name),
        funktion,
        vermerk=_VERMERKE.get(erfasst.status, ""),
        kommen=erfasst.arrival_time,
        gehen=erfasst.departure_time,
        zugeschaltet=erfasst.is_remote,
    )


def als_pdf(meeting: SessionMeeting) -> bytes:
    """Liste zum Ausdrucken; vor der Sitzung leer zum Unterschreiben, danach mit den erfassten Zeiten."""
    tenant = meeting.tenant
    kontext = {
        "tenant": tenant,
        "meeting": meeting,
        "gruppen": gruppen(meeting),
        "address_lines": [zeile for zeile in (tenant.address or "").splitlines() if zeile.strip()],
        "generated_at": timezone.localtime(),
    }
    return html_to_pdf(render_to_string("session/pdf/attendance_list.html", kontext))
