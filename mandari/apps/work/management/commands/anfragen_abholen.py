# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Weitergeleitete Anfragen aus dem Postfach holen (Issue #1488, Schritt 5, ``apps.work.ris.eingang``).

Läuft als Zeitplan ``befehl:anfragen_abholen`` alle fünf Minuten, wenn ``WORK_ANFRAGEN_*`` eingerichtet ist. Holt jede
Nachricht, legt angenommene als eingegangene Anfrage ab, löscht alle im Postfach und räumt alte Anfragen auf. Die
Ausgabe nennt nur Zahlen und Gründe, nie Absender oder Inhalte.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand

from apps.common.einmalig import EinmaligMixin
from apps.work.ris import auswertung, eingang


class Command(EinmaligMixin, BaseCommand):
    sperre = "anfragen_abholen"
    sperre_ttl = 300
    help = "Weitergeleitete Anfragen aus dem Postfach holen und alte löschen (Anfrage beantworten, Schritt 5)."

    def handle(self, *args: Any, **options: Any) -> None:
        geloescht = eingang.aufraeumen()
        auswertung.aufraeumen()
        if not eingang.konfiguriert():
            self.stdout.write(f"Kein Eingang für Anfragen eingerichtet (WORK_ANFRAGEN_*); gelöscht (alt): {geloescht}")
            return
        bericht = eingang.abholen()
        gruende = ", ".join(f"{grund}: {zahl}" for grund, zahl in sorted(bericht.abgelehnt.items())) or "keine"
        self.stdout.write(f"Angenommen: {bericht.angenommen}; verworfen: {gruende}; gelöscht (alt): {geloescht}")
