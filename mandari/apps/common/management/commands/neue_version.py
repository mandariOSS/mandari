# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zeigt, ob es eine neuere Version gibt (Issue #1949). ``update.sh --auto`` liest die Ausgabe.

    python manage.py neue_version                 # Patch-Versionen kommen ohne Freigabe
    python manage.py neue_version --modus alle    # auch neue Linien

Eine Zeile je Angabe: ``LAUFEND v0.16.1``, ``ZIEL v0.16.3`` (einspielen), ``NEU v0.17.0`` (melden; mit
Sicherheitskorrekturen ``NEU v0.17.0 sicherheit``). Ist die Liste der Releases nicht abrufbar, endet der Befehl mit 1.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.common import aktualisierung


class Command(BaseCommand):
    help = "Zeigt neuere Versionen von mandari (Ausgabe für update.sh --auto)."
    requires_system_checks: list[str] = []

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--modus", choices=(aktualisierung.PATCH, aktualisierung.ALLE), default=aktualisierung.PATCH
        )

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            stand = aktualisierung.stand()
        except aktualisierung.NichtAbrufbar as exc:
            raise CommandError(f"Liste der Releases nicht abrufbar ({exc}): {aktualisierung.RELEASES}") from exc
        self.stdout.write(f"LAUFEND {stand.laufend}")
        ziel = stand.ziel(options["modus"])
        if ziel:
            self.stdout.write(f"ZIEL {ziel}")
        if stand.neue_linie and stand.neue_linie != ziel:
            self.stdout.write(f"NEU {stand.neue_linie}{' sicherheit' if stand.sicherheit else ''}")
