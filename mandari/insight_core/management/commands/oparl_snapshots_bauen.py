# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Management Command: angeforderte Snapshots großer Kommunen bauen (Issue #2007, ``hub.api.snapshot_ablage``).

Läuft als Auftrag im Worker, sobald jemand einen Snapshot abruft, der nicht bereitliegt oder älter als einen Tag ist.
Von Hand nur zur Prüfung nötig; ohne Anforderungen tut der Befehl nichts.

Verwendung:
    python manage.py oparl_snapshots_bauen
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand

from apps.common.einmalig import EinmaligMixin
from hub.api import aggregator, snapshot_ablage


class Command(EinmaligMixin, BaseCommand):
    help = "Baut die angeforderten Snapshots der offenen Schnittstelle und legt sie gepackt ab."
    sperre = snapshot_ablage.BEFEHL
    sperre_ttl = snapshot_ablage.ZEITGRENZE + 60

    def handle(self, *args: Any, **options: Any) -> None:
        ergebnis = snapshot_ablage.offene_bauen(aggregator.snapshot_source)
        self.stdout.write(
            f"Snapshots: {ergebnis['gebaut']} gebaut, {ergebnis['entfallen']} entfallen, "
            f"{ergebnis['gescheitert']} gescheitert."
        )
