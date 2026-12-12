# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Nach einer erfolgreichen Sicherung des Tresors die darin enthaltenen Schlüssel als gesichert markieren (Issue #1696).

    python manage.py tresor_sicherung_bestaetigen --bis 2026-12-03T02:30:00+01:00

``--bis`` ist der Beginn des Dumps; nur Schlüssel, die davor erzeugt wurden, stecken sicher darin. Danach füllt der
Befehl den Vorrat auf. Ausgegeben werden nur Anzahlen.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.utils.dateparse import parse_datetime

from apps.tresor import dienst


class Command(BaseCommand):
    help = "Schlüssel bis zum Beginn der letzten Tresor-Sicherung als gesichert markieren und den Vorrat auffüllen"

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--bis", required=True, help="Beginn des Dumps (ISO 8601 mit Zeitzone)")

    def handle(self, *args: Any, **options: Any) -> None:
        bis = parse_datetime(options["bis"])
        if bis is None or bis.tzinfo is None:
            raise CommandError("--bis braucht einen Zeitpunkt mit Zeitzone, etwa 2026-12-03T02:30:00+01:00.")
        markiert = dienst.sicherung_bestaetigen(bis)
        neu = dienst.vorrat_auffuellen()
        self.stdout.write(f"Gesichert markiert: {markiert}, neu im Vorrat: {neu}")
