# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Personenschlüssel aus der Hauptdatenbank in den eigenen Tresor umziehen (Issue #1696).

Wer zuerst ohne ``TRESOR_DATABASE_URL`` betrieben hat, hat die Schlüssel in der Hauptdatenbank. Nach dem Einrichten des
eigenen Tresors (``TRESOR_DATABASE_URL`` gesetzt, ``migrate --database tresor``) kopiert dieser Befehl sie hinüber,
prüft die Kopie und löscht sie danach in der Hauptdatenbank. Ohne Umzug fänden die Felder ihre Schlüssel nicht.

    python manage.py tresor_umzug            # nur zählen
    python manage.py tresor_umzug --apply    # kopieren, prüfen, in der Hauptdatenbank löschen

Achtung: Die Sicherungen der Hauptdatenbank enthalten die Schlüssel aus der Zeit davor bis zum Ende ihrer Frist.
Ausgegeben werden nur Anzahlen.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.tresor.models import Personenschluessel, Vernichtung
from apps.tresor.router import tresor_datenbank

QUELLE = "default"


class Command(BaseCommand):
    help = "Personenschlüssel aus der Hauptdatenbank in den eigenen Tresor umziehen"

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--apply", action="store_true", help="umziehen statt nur zählen")

    def handle(self, *args: Any, **options: Any) -> None:
        ziel = tresor_datenbank()
        if ziel == QUELLE:
            raise CommandError("Kein eigener Tresor eingestellt (TRESOR_DATABASE_URL leer).")
        zahlen = {
            "schluessel": Personenschluessel.objects.using(QUELLE).count(),
            "vernichtungen": Vernichtung.objects.using(QUELLE).count(),
        }
        self.stdout.write(
            f"In der Hauptdatenbank: {zahlen['schluessel']} Schlüssel, {zahlen['vernichtungen']} Vernichtungen"
        )
        if not options["apply"] or not any(zahlen.values()):
            return
        with transaction.atomic(using=ziel):
            for modell in (Personenschluessel, Vernichtung):
                manager: Any = modell.objects
                vorhanden = set(manager.using(ziel).values_list("pk", flat=True))
                neu = [zeile for zeile in manager.using(QUELLE).all() if zeile.pk not in vorhanden]
                manager.using(ziel).bulk_create(neu)
        for modell in (Personenschluessel, Vernichtung):
            quelle = set(modell.objects.using(QUELLE).values_list("pk", flat=True))
            kopiert = set(modell.objects.using(ziel).filter(pk__in=list(quelle)).values_list("pk", flat=True))
            if quelle - kopiert:
                raise CommandError("Kopie unvollständig; in der Hauptdatenbank wurde nichts gelöscht.")
        with transaction.atomic(using=QUELLE):
            Personenschluessel.objects.using(QUELLE).all().delete()
            Vernichtung.objects.using(QUELLE).all().delete()
        self.stdout.write("Umgezogen und in der Hauptdatenbank gelöscht.")
