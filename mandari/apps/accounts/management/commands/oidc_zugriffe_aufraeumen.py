# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Prüfprotokoll je Token (``OAuthTokenUse``) nach Frist löschen (Issue #1591, ``apps/accounts/oidc/usage.py``).

Frist ``OIDC_TOKEN_USE_RETENTION_DAYS``: 90 Tage (0 = keine Löschung). Ausgabe nur mit Zahlen.

    python manage.py oidc_zugriffe_aufraeumen             # löschen
    python manage.py oidc_zugriffe_aufraeumen --dry-run   # nur zählen
    python manage.py oidc_zugriffe_aufraeumen --days 30   # abweichende Frist

Läuft täglich als Zeitplan im Worker (``befehl:oidc_zugriffe_aufraeumen``, apps/common/schedules.py), auch bei
ausgeschaltetem Anbieter, damit nach dem Abschalten nichts liegen bleibt.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from apps.accounts.models import OAuthTokenUse
from apps.accounts.oidc import usage
from apps.common.einmalig import EinmaligMixin


class Command(EinmaligMixin, BaseCommand):
    sperre = "oidc_zugriffe_aufraeumen"
    sperre_ttl = 3600
    help = "Prüfprotokoll je Token (Zugriffe mit Access-Tokens) nach Fristablauf löschen."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--days", type=int, help="Aufbewahrung in Tagen (Standard: OIDC_TOKEN_USE_RETENTION_DAYS)")
        parser.add_argument("--dry-run", action="store_true", help="Nur zählen, nichts löschen")

    def handle(self, *args: Any, **options: Any) -> None:
        days = options.get("days")
        if days is None:
            days = usage.retention_days()
        if days <= 0:
            self.stdout.write("Frist deaktiviert – nichts gelöscht.")
            return
        cutoff = usage.cutoff_for(days)
        if options.get("dry_run"):
            count = OAuthTokenUse.objects.filter(created__lt=cutoff).count()
            self.stdout.write(f"[DRY-RUN] Zugriffe mit Access-Tokens: {count} älter als {days} Tage.")
            return
        deleted = usage.purge(cutoff)
        self.stdout.write(f"Zugriffe mit Access-Tokens: {deleted} älter als {days} Tage gelöscht.")
