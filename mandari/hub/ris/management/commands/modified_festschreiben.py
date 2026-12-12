# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Befehl ``modified_festschreiben``: ``modified`` des RIS-Bestands für Zeilen ohne Zeitstempel der Quelle festhalten.

    python manage.py modified_festschreiben [--ausfuehren] [--stapel 2000] [--pause 0.2]

Die Schnittstelle des Aggregators gibt ``modified`` aus ``oparl_modified`` aus (Zeitstempel der Quelle), ohne ihn aus
``public_modified_at``, der letzten Änderung, die der Abgleich mit einem Ereignis geschrieben hat, und erst danach aus
``updated_at`` (``hub.ris.mapping.bestand``). ``updated_at`` stempeln auch Arbeiten an der Zeile, die nichts an der
Ausgabe ändern und kein Ereignis schreiben (Status der Texterkennung, Verortung, Löschabgleich); das Profil
Änderungsfeed von kommParl verlangt aber für jede Änderung von ``modified`` einen Eintrag (Issue #1229). Seit 0.15
schreibt der Abgleich ``public_modified_at`` und hält es bei Abgleichen ohne Änderung fest. Zeilen ohne Zeitstempel
der Quelle, die er seitdem nicht geschrieben hat, trägt dieser Befehl einmal nach: ``public_modified_at`` wird
``updated_at``, also genau das ``modified``, das die Schnittstelle bisher ausgab. An der Ausgabe ändert sich nichts.

- Standard ist der Probelauf: Er nennt je Tabelle die Zahl dieser Zeilen.
- ``--ausfuehren`` schreibt sie stapelweise in der Reihenfolge der Kennung (``--stapel`` Zeilen je Transaktion,
  ``--pause`` Sekunden dazwischen). Die Bedingung steht im ``UPDATE`` selbst; idempotent.
"""

from __future__ import annotations

import time
from typing import Any

from django.core.management.base import BaseCommand, CommandParser
from django.db import transaction
from django.db.models import F, Model

from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlFile,
    OParlLegislativeTerm,
    OParlLocation,
    OParlMeeting,
    OParlMembership,
    OParlOrganization,
    OParlPaper,
    OParlPerson,
)

#: Tabellen des RIS-Bestands, deren Objekte die Schnittstelle mit ``modified`` ausgibt
MODELS: tuple[type[Model], ...] = (
    OParlBody,
    OParlLegislativeTerm,
    OParlOrganization,
    OParlPerson,
    OParlMembership,
    OParlMeeting,
    OParlAgendaItem,
    OParlPaper,
    OParlConsultation,
    OParlFile,
    OParlLocation,
)


def _offen(model: type[Model]) -> Any:
    """Zeilen ohne Zeitstempel der Quelle und ohne ``public_modified_at``."""
    manager: Any = model._default_manager
    return manager.filter(oparl_modified__isnull=True, public_modified_at__isnull=True)


def festschreiben(model: type[Model], stapel: int, nach: Any = None) -> tuple[int, Any]:
    """
    Den nächsten Stapel offener Zeilen hinter der Kennung ``nach`` festschreiben (``public_modified_at`` =
    ``updated_at``). Rückgabe: Zahl der geschriebenen Zeilen und die letzte Kennung des Stapels (``None``: keine mehr).
    """
    offen = _offen(model).order_by("pk")
    if nach is not None:
        offen = offen.filter(pk__gt=nach)
    with transaction.atomic():
        kennungen = list(offen.values_list("pk", flat=True)[:stapel])
        if not kennungen:
            return 0, None
        geschrieben = _offen(model).filter(pk__in=kennungen).update(public_modified_at=F("updated_at"))
    return int(geschrieben), kennungen[-1]


class Command(BaseCommand):
    help = "modified des RIS-Bestands für Zeilen ohne Zeitstempel der Quelle festhalten (Issue #1229)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--ausfuehren", action="store_true", help="schreiben (sonst nur zählen)")
        parser.add_argument("--stapel", type=int, default=2000, help="Zeilen je Transaktion (Standard 2000)")
        parser.add_argument("--pause", type=float, default=0.2, help="Sekunden zwischen den Stapeln (Standard 0,2)")

    def handle(self, *args: Any, **options: Any) -> None:
        stapel = max(1, int(options["stapel"]))
        pause = max(0.0, float(options["pause"]))
        for model in MODELS:
            tabelle = model._meta.db_table
            if not options["ausfuehren"]:
                self.stdout.write(f"{tabelle}: {_offen(model).count()} Zeilen ohne Zeitstempel")
                continue
            geschrieben, nach = 0, None
            while True:
                anzahl, nach = festschreiben(model, stapel, nach)
                geschrieben += anzahl
                if nach is None:
                    break
                time.sleep(pause)
            self.stdout.write(f"{tabelle}: {geschrieben} Zeilen festgeschrieben")
        if not options["ausfuehren"]:
            self.stdout.write("Probelauf – mit --ausfuehren schreiben.")
