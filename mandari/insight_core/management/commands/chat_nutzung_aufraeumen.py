# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Nutzung des KI-Assistenten aufräumen (Issue #1767), täglich als Zeitplan im Worker (``apps/common/schedules.py``).

Löscht Einträge älter als acht Tage (Sitzung, Adresse, Konto, Verbrauch) und leert Fragetexte aus der Zeit, bevor
der Assistent sie nicht mehr gespeichert hat (``insight_core.services.chat_nutzung``).
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandParser
from django.utils import timezone

from apps.common.einmalig import EinmaligMixin
from insight_core.models import ChatUsage
from insight_core.services import chat_nutzung


class Command(EinmaligMixin, BaseCommand):
    sperre = "chat_nutzung_aufraeumen"
    sperre_ttl = 1800
    help = "Nutzung des KI-Assistenten: Einträge älter als acht Tage löschen, alte Fragetexte leeren (Issue #1767)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--dry-run", action="store_true", help="Nur zählen, nichts ändern")

    def handle(self, *args: Any, **options: Any) -> None:
        if options.get("dry_run"):
            grenze = timezone.now() - chat_nutzung.AUFBEWAHRUNG
            alt = ChatUsage.objects.filter(created_at__lt=grenze).count()
            mit_text = ChatUsage.objects.filter(created_at__gte=grenze).exclude(message="").count()
            self.stdout.write(f"[DRY-RUN] zu löschen: {alt}, Fragetexte zu leeren: {mit_text}")
            return
        geloescht, geleert = chat_nutzung.aufraeumen()
        self.stdout.write(f"Chat-Nutzung: {geloescht} Einträge gelöscht, {geleert} Fragetexte geleert")
