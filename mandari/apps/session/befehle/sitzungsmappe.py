# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungsmappe als Befehl (Issue #218, Befehlsschicht #1589): eine Fassung anfordern.

Der Befehl legt nur die Anforderung an; erzeugt wird im Hintergrund (``build_meeting_packages``). Stimmt der Stand mit
der jüngsten Fassung überein, bleibt es bei ihr (``created`` in der Quittung ist dann falsch). Abrufbar ist eine
Fassung nur mit den Rechten, die jeder enthaltene Bestandteil einzeln verlangt (``meeting_package_plan.variants_for``);
nichtöffentliche Sitzungen gibt es ohne das NÖ-Sichtrecht nicht (404).
"""

from __future__ import annotations

from typing import Final

from hub.commands import CommandError, HandlerResult

from ..models import SessionMeeting
from ..services import meeting_package_service
from ..services.meeting_package_plan import variants_for
from ..visibility import meeting_q
from . import Kontext, befehl

ANFORDERN: Final = "session.meetingpackage.request"

UNBEKANNT: Final = "Die Sitzung ist nicht bekannt."
KEINE_MAPPE: Final = "Fehlende Berechtigung für die Sitzungsmappe"
NICHT_ABRUFBAR: Final = "Diese Fassung ist für Sie nicht abrufbar"


@befehl(ANFORDERN, recht="view_meetings", im_bereich=True)
def anfordern(kontext: Kontext) -> HandlerResult:
    """Fassung der Sitzungsmappe anfordern (öffentliche oder nichtöffentliche)."""
    sichtbar = SessionMeeting.objects.filter(meeting_q(kontext.rechte)).select_related(
        "tenant", "organization", "legislative_term"
    )
    meeting: SessionMeeting = kontext.hole(sichtbar, kontext.inhalt["meeting"], meldung=UNBEKANNT)
    fassungen = variants_for(kontext.rechte, meeting)
    if not fassungen:
        raise CommandError.of(403, "keine-berechtigung", KEINE_MAPPE)
    variante = kontext.inhalt["variant"]
    if variante not in fassungen:
        raise CommandError.of(403, "keine-berechtigung", NICHT_ABRUFBAR)
    package, created = meeting_package_service.request_package(meeting, variante, kontext.session_user)
    return kontext.quittung(package, variant=variante, version=package.version, created=created)
