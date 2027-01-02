# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gesamtexport des Mandanten als Befehle (Issue #1795); Regeln in ``services/gesamtexport_service.py``.

- ``session.full_export.create``: alle Daten des Mandanten in ein Paket exportieren, wahlweise für einen öffentlichen
  OpenPGP-Schlüssel verschlüsselt. Läuft schon einer: 409 ``export-laeuft``.
- ``session.full_export.delete``: das Paket vor Ablauf der sieben Tage löschen; der Eintrag bleibt als Nachweis.

Beide sendet nur die Person selbst, nie eine Anwendung in ihrem Namen, und nur mit frischer Bestätigung. Das
Prüfprotokoll ist nur enthalten, wenn die Person es auch einzeln exportieren darf.
"""

from __future__ import annotations

from typing import Final

from hub.commands import CommandError, HandlerResult
from hub.export import befehle as gemeinsam

from ..models import SessionGesamtexport
from ..services import gesamtexport_service
from . import Kontext, befehl

ANSTOSSEN: Final = "session.full_export.create"
LOESCHEN: Final = "session.full_export.delete"
RECHT: Final = gesamtexport_service.RECHT

NICHT_ERLAUBT: Final = (
    "Der Gesamtexport enthält auch Nichtöffentliches. Anstoßen kann ihn nur die Administration mit Zugang zu allen "
    "nichtöffentlichen Sitzungen und Vorlagen."
)


def _pruefen(kontext: Kontext) -> None:
    if not gesamtexport_service.darf(kontext.session_user, kontext.rechte):
        raise CommandError.of(403, "keine-berechtigung", NICHT_ERLAUBT)


@befehl(ANSTOSSEN, recht=RECHT, nur_person=True, bestaetigung=True)
def anstossen(kontext: Kontext) -> HandlerResult:
    """Gesamtexport anstoßen; er entsteht im Hintergrund."""
    _pruefen(kontext)
    konto = kontext.session_user.user
    export = gemeinsam.anlegen(
        SessionGesamtexport,
        kontext.tenant,
        kontext.inhalt,
        requested_by=kontext.session_user,
        requested_by_name=(konto.get_full_name() or konto.email)[:200],
        includes_audit_log=gesamtexport_service.mit_pruefprotokoll(kontext.rechte),
    )
    return kontext.quittung(export, includes_audit_log=export.includes_audit_log)


@befehl(LOESCHEN, recht=RECHT, nur_person=True)
def loeschen(kontext: Kontext) -> HandlerResult:
    """Paket eines fertigen Gesamtexports löschen."""
    _pruefen(kontext)
    export: SessionGesamtexport = kontext.hole(
        SessionGesamtexport, kontext.inhalt["full_export"], meldung=gemeinsam.UNBEKANNT, sperren=True
    )
    gemeinsam.loeschen(export)
    return kontext.quittung(export)
