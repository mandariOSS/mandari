# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Änderungsfeed der Ablage aufräumen (Issue #154): Einträge löschen, die älter als die Aufbewahrung von zwölf Monaten
sind (``apps.session.ablage.aenderungen.aufraeumen``). Ein Cursor aus dieser Zeit gilt schon nicht mehr (410).

Läuft täglich im Worker (``apps.common.schedules``) und lässt sich gefahrlos wiederholen.

    python manage.py ablage_feed_aufraeumen
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand

from apps.common.einmalig import EinmaligMixin
from apps.session.ablage import aenderungen


class Command(EinmaligMixin, BaseCommand):
    help = "Einträge des Änderungsfeeds der Ablage löschen, die älter als zwölf Monate sind."
    sperre = "ablage_feed_aufraeumen"
    sperre_ttl = 1800

    def handle(self, *args: Any, **options: Any) -> None:
        geloescht = aenderungen.aufraeumen()
        self.stdout.write(self.style.SUCCESS(f"{geloescht} Einträge gelöscht."))
