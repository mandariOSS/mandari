# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gesamtexport der Organisation als Befehle (Issue #1795); Regeln in ``organization/gesamtexport.py``.

- ``work.full_export.create``: alle Daten der Organisation in ein Paket exportieren, wahlweise für einen öffentlichen
  OpenPGP-Schlüssel verschlüsselt. Läuft schon einer: 409 ``export-laeuft``.
- ``work.full_export.delete``: das Paket vor Ablauf der sieben Tage löschen; der Eintrag bleibt als Nachweis.

Beide sendet nur die Person selbst, nie eine Anwendung in ihrem Namen, und nur mit frischer Bestätigung: Das Paket
enthält alles, auch Nichtöffentliches und die Daten aller Mitglieder.
"""

from __future__ import annotations

from typing import Final

from hub.commands import CommandError, HandlerResult
from hub.export import befehle as gemeinsam

from ..organization import gesamtexport
from ..organization.models import Gesamtexport
from . import Kontext, befehl

ANSTOSSEN: Final = "work.full_export.create"
LOESCHEN: Final = "work.full_export.delete"
RECHT: Final = "organization.admin"

NICHT_ERLAUBT: Final = (
    "Der Gesamtexport enthält auch Nichtöffentliches. Anstoßen können ihn nur Administrator:innen, die zur "
    "Verschwiegenheit verpflichtet sind (Mitglieder › Person › Verpflichtungserklärung)."
)


def _pruefen(kontext: Kontext) -> None:
    if not gesamtexport.darf(kontext.membership):
        raise CommandError.of(403, "keine-berechtigung", NICHT_ERLAUBT)


@befehl(ANSTOSSEN, recht=RECHT, nur_person=True, bestaetigung=True)
def anstossen(kontext: Kontext) -> HandlerResult:
    """Gesamtexport anstoßen; er entsteht im Hintergrund."""
    _pruefen(kontext)
    export = gemeinsam.anlegen(
        Gesamtexport,
        kontext.organization,
        kontext.inhalt,
        requested_by=kontext.membership,
        requested_by_name=(kontext.person.get_full_name() or kontext.person.email)[:200],
    )
    return kontext.quittung(export)


@befehl(LOESCHEN, recht=RECHT, nur_person=True)
def loeschen(kontext: Kontext) -> HandlerResult:
    """Paket eines fertigen Gesamtexports löschen."""
    _pruefen(kontext)
    export: Gesamtexport = kontext.hole(
        Gesamtexport, kontext.inhalt["full_export"], meldung=gemeinsam.UNBEKANNT, sperren=True
    )
    gemeinsam.loeschen(export)
    return kontext.quittung(export)
