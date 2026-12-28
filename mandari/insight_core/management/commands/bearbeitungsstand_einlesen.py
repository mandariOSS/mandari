# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vorhandene Berichte zum Bearbeitungsstand der Ratsanträge einlesen (Issue #2024, ``services/bearbeitungsstand.py``).

Neue Berichte liest das Abonnement ``insight.bearbeitungsstand``; dieser Befehl ist für den Bestand und nach einer
Änderung der Leseregel. Er ersetzt die Einträge je Bericht und lässt sich beliebig wiederholen.

Beispiele::

    python manage.py bearbeitungsstand_einlesen --probe   # nur lesen und zählen, nichts speichern
    python manage.py bearbeitungsstand_einlesen
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from insight_core.services import bearbeitungsstand


class Command(BaseCommand):
    help = "Berichte zum Bearbeitungsstand der Ratsanträge einlesen und ihren Anträgen zuordnen"

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--probe", action="store_true", help="Nur lesen und zählen, nichts speichern")

    def handle(self, *args: Any, **options: Any) -> None:
        summe = 0
        for datei in bearbeitungsstand.berichte():
            anzahl = bearbeitungsstand.einlesen(datei, speichern=not options["probe"])
            if anzahl:
                summe += anzahl
                self.stdout.write(f"{datei.paper.reference} vom {datei.paper.date:%d.%m.%Y}: {anzahl} Anträge")
        art = "Probe (nichts gespeichert)" if options["probe"] else "Gespeichert"
        self.stdout.write(self.style.SUCCESS(f"{art}: {summe} Einträge"))
