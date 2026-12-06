# SPDX-License-Identifier: AGPL-3.0-or-later
"""
``manage.py rueckfall_pruefen``: Gibt es Daten, die ein älteres Image falsch läse (``apps.common.rueckfall``)?

Exit 0: Ein Rückfall auf jedes ältere Image ist in dieser Hinsicht unbedenklich. Exit 3 (``GESPERRT``): je Sperre mit
Daten eine Zeile ``BRAUCHT <app> <migration>``; zurück nur auf ein Image, das diese Migrationen kennt. Die
Deploy-Skripte rufen das mit dem laufenden Image direkt vor jedem Rückfall auf (DEPLOYMENT.md, Abschnitt Rollback).
Ohne Systemprüfungen: Es braucht nur Modelle und Datenbank, keine Adressen oder Views.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError

from apps.common.rueckfall import GESPERRT, mit_daten


class Command(BaseCommand):
    help = (
        "Prüft vor einem Rückfall, ob ältere Images vorhandene Daten falsch läsen (Exit 3 mit den nötigen Migrationen)"
    )
    requires_system_checks: list[str] = []

    def handle(self, *args: Any, **options: Any) -> None:
        treffer = mit_daten()
        if not treffer:
            self.stdout.write("Rückfall unbedenklich: keine Daten, die ältere Images falsch lesen.")
            return
        for sperre, anzahl in treffer:
            self.stdout.write(f"BRAUCHT {sperre.app} {sperre.migration}")
            self.stdout.write(f"  {anzahl}× {sperre.beschreibung}")
        raise CommandError(
            "Rückfall nur auf ein Image, das die genannten Migrationen kennt (DEPLOYMENT.md, Abschnitt Rollback).",
            returncode=GESPERRT,
        )
