# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Beginn und Ende der Rechte aus dem Mandat festhalten (Issue #761).

Täglicher Lauf kurz nach Mitternacht (``apps/common/schedules.py``):
    python manage.py session_mandatsrechte

Optionen:
    --tenant <slug>   Nur einen Mandanten bearbeiten

Welche Rechte gelten, folgt bei jedem Abruf aus der Besetzung. Der Lauf schreibt Nachweis, Prüfprotokoll und Ereignis
für Besetzungen, die von selbst begonnen haben oder abgelaufen sind; ein zweiter Lauf am selben Tag ändert nichts.
"""

from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from apps.common.einmalig import EinmaligMixin
from apps.session.services import mandatsrechte


class Command(EinmaligMixin, BaseCommand):
    sperre = "session_mandatsrechte"
    sperre_ttl = 3600
    help = "Hält Beginn und Ende der Rechte aus dem Mandat in Nachweis, Prüfprotokoll und Ereignis fest."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--tenant", help="Nur diesen Mandanten (Slug) bearbeiten")

    def handle(self, *args: Any, **options: Any) -> None:
        zahlen = mandatsrechte.alle_abgleichen(tenant_slug=options.get("tenant"))
        self.stdout.write(f"Rechte aus dem Mandat: {zahlen['geaendert']} Änderungen festgehalten.")
        if zahlen["fehler"]:
            raise CommandError(f"{zahlen['fehler']} Personen nicht abgeglichen (siehe Protokoll).")
