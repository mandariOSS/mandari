# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Befehl ``session_modified_festschreiben``: ``modified`` der OParl-Schnittstelle von Session festhalten (Issue #1229).

    python manage.py session_modified_festschreiben [--mandant <slug>] [--alle] [--ausfuehren]

Schreibt ein Mandant Ereignisse (``SESSION_EVENTS``), gibt die Schnittstelle ``modified`` aus dem Zeitpunkt der letzten
öffentlich gemeldeten Änderung aus (``public_modified_at``, gesetzt von ``apps.session.hub_events``), sonst aus
``updated_at``. Dieser Befehl setzt ``public_modified_at`` auf ``updated_at``, also genau auf das ``modified``, das
die Schnittstelle bisher ausgab; an der Ausgabe ändert sich nichts.

- Einmal nach dem Update: Objekte, die seitdem keine öffentliche Änderung hatten, haben noch keinen Zeitpunkt, und eine
  Änderung, die nicht öffentlich ist, verschöbe ihr ``modified`` sonst weiter (Standard: nur leere).
- ``--alle``: auch vorhandene überschreiben. Gehört vor das Einschalten von ``SESSION_EVENTS`` für einen Mandanten,
  der zwischendurch ohne Ereignisse lief: Seine Zeitpunkte sind dann älter als ``modified``, das die Schnittstelle in
  der Zeit ausgab, und ``modified`` sprünge zurück.
- Standard ist der Probelauf (zählt je Tabelle); ``--ausfuehren`` schreibt, je Tabelle ein ``UPDATE``.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction
from django.db.models import F, Model, QuerySet

from apps.session.hub_events import STAMPED
from apps.session.models import SessionTenant

#: Weg vom Objekt zum Mandanten je Art (wie ``hub_events.Reader``)
TENANT_PATH: dict[str, str] = {
    "legislativeterm": "tenant",
    "organization": "tenant",
    "person": "tenant",
    "membership": "organization__tenant",
    "meeting": "tenant",
    "agendaitem": "meeting__tenant",
    "paper": "tenant",
    "consultation": "paper__tenant",
    "file": "tenant",
}


def _tabellen(tenant: SessionTenant | None) -> list[tuple[type[Model], QuerySet[Any]]]:
    tabellen: list[tuple[type[Model], QuerySet[Any]]] = []
    mandanten = SessionTenant.objects.all()
    if tenant is not None:
        mandanten = mandanten.filter(pk=tenant.pk)
    tabellen.append((SessionTenant, mandanten))
    for kind, model in STAMPED.items():
        objekte: QuerySet[Any] = model._default_manager.all()
        if tenant is not None:
            objekte = objekte.filter(**{TENANT_PATH[kind]: tenant})
        tabellen.append((model, objekte))
    return tabellen


def festschreiben(tenant: SessionTenant | None = None, *, alle: bool = False) -> dict[str, int]:
    """``public_modified_at`` auf ``updated_at`` setzen (nur leere, mit ``alle`` alle); Rückgabe: Zeilen je Tabelle."""
    ergebnis: dict[str, int] = {}
    with transaction.atomic():
        for model, objekte in _tabellen(tenant):
            if not alle:
                objekte = objekte.filter(public_modified_at__isnull=True)
            ergebnis[model._meta.db_table] = objekte.update(public_modified_at=F("updated_at"))
    return ergebnis


class Command(BaseCommand):
    help = "modified der OParl-Schnittstelle von Session festhalten (public_modified_at = updated_at, Issue #1229)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--mandant", help="nur dieser Mandant (Slug)")
        parser.add_argument("--alle", action="store_true", help="auch vorhandene Zeitpunkte überschreiben")
        parser.add_argument("--ausfuehren", action="store_true", help="schreiben (sonst nur zählen)")

    def handle(self, *args: Any, **options: Any) -> None:
        tenant = None
        if options["mandant"]:
            tenant = SessionTenant.objects.filter(slug=options["mandant"]).first()
            if tenant is None:
                raise CommandError(f"Mandant {options['mandant']!r} nicht gefunden.")
        if options["ausfuehren"]:
            for tabelle, anzahl in festschreiben(tenant, alle=options["alle"]).items():
                self.stdout.write(f"{tabelle}: {anzahl} Zeilen festgeschrieben")
            return
        for model, objekte in _tabellen(tenant):
            if not options["alle"]:
                objekte = objekte.filter(public_modified_at__isnull=True)
            self.stdout.write(f"{model._meta.db_table}: {objekte.count()} Zeilen")
        self.stdout.write("Probelauf – mit --ausfuehren schreiben.")
