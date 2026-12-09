# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Akten der Ablage nachträglich anlegen (Issue #154).

Vorgangs-, Sitzungs- und Gremienakten entstehen mit ihrem Objekt (Signal) und für den Bestand mit der Migration
``session.0089``. Dieser Befehl legt sie für Vorlagen, Sitzungen und Gremien an, die an den Signalen vorbei entstanden
sind (``bulk_create``, Lastdaten, Wiederherstellung einzelner Tabellen). Er ändert nichts Bestehendes und lässt sich
gefahrlos wiederholen.

    python manage.py session_akten_anlegen [--mandant <kurzname>]
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.session.ablage import akten
from apps.session.models import SessionTenant


class Command(BaseCommand):
    help = "Fehlende Akten der Ablage (Vorgang, Sitzung, Gremium) anlegen; ohne --mandant für alle Mandanten."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--mandant", default="", help="Nur diesen Mandanten (Kurzname)")

    def handle(self, *args: Any, **options: Any) -> None:
        tenant = None
        if options["mandant"]:
            tenant = SessionTenant.objects.filter(slug=options["mandant"]).first()
            if tenant is None:
                raise CommandError(f"Mandant „{options['mandant']}“ nicht gefunden.")
        neu = akten.fehlende_anlegen(tenant)
        self.stdout.write(self.style.SUCCESS(f"{neu} Akten angelegt."))
