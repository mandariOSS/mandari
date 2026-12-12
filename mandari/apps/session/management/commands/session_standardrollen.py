# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fehlende Standardrollen in Bestandsmandanten ergänzen (Issue #775), etwa die mitgelieferten Rollen der Verwaltung
(Sitzungsdienst, Dezernat, Büro der Verwaltungsleitung, Amtsleitung, Kämmerei). Vorhandene Rollen (gleicher Name)
bleiben unverändert, niemand erhält dadurch eine Rolle. Wiederholbar.

    python manage.py session_standardrollen --alle --dry-run
    python manage.py session_standardrollen --mandant musterstadt
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction

from apps.session.models import SessionRole, SessionTenant


class Command(BaseCommand):
    help = "Fehlende Standardrollen in Session-Mandanten ergänzen (vorhandene bleiben unverändert)."

    def add_arguments(self, parser: CommandParser) -> None:
        ziel = parser.add_mutually_exclusive_group(required=True)
        ziel.add_argument("--mandant", help="Slug des Mandanten (wie in der Adresse), nicht der Kurzname")
        ziel.add_argument("--alle", action="store_true", help="alle aktiven Mandanten")
        parser.add_argument("--dry-run", action="store_true", help="nur anzeigen, nichts anlegen")

    def handle(self, *args: Any, **options: Any) -> None:
        mandanten = SessionTenant.objects.filter(is_active=True).order_by("slug")
        if options["mandant"]:
            mandanten = mandanten.filter(slug=options["mandant"])
            if not mandanten.exists():
                raise CommandError(f"Kein aktiver Mandant „{options['mandant']}“.")
        namen = {werte["name"] for werte in SessionRole.default_role_definitions().values()}
        for tenant in mandanten:
            vorhanden = set(SessionRole.objects.filter(tenant=tenant).values_list("name", flat=True))
            fehlend = sorted(namen - vorhanden)
            if not fehlend:
                self.stdout.write(f"{tenant.slug}: vollständig")
                continue
            if options["dry_run"]:
                self.stdout.write(f"{tenant.slug}: fehlt {', '.join(fehlend)}")
                continue
            with transaction.atomic():
                neu = SessionRole.ensure_default_roles(tenant)
            self.stdout.write(f"{tenant.slug}: angelegt {', '.join(sorted(r.name for r in neu.values()))}")
