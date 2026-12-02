# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Befehl ``modified_festschreiben``: ``modified`` des RIS-Bestands für Zeilen ohne Zeitstempel der Quelle festhalten.

    python manage.py modified_festschreiben [--ausfuehren] [--stapel 2000] [--pause 0.2]

Die Schnittstelle des Aggregators gibt ``modified`` aus ``oparl_modified`` aus, ersatzweise aus ``updated_at``
(``hub.ris.mapping.bestand``). ``updated_at`` stempeln aber auch Arbeiten an der Zeile, die nichts an der Ausgabe
ändern und kein Ereignis schreiben (Status der Texterkennung, Verortung, Löschabgleich). Das Profil Änderungsfeed von
kommParl verlangt für jede Änderung von ``modified`` einen Eintrag (Issue #1229). Seit 0.15 schreibt der Abgleich
deshalb einen eigenen Zeitpunkt in ``oparl_modified``, wenn die Quelle keinen nennt, und hält ihn bei Abgleichen ohne
Änderung fest. Zeilen, die er seitdem nicht geschrieben hat, trägt dieser Befehl einmal nach: ``oparl_modified``
wird ``updated_at``, also genau das ``modified``, das die Schnittstelle bisher ausgab. An der Ausgabe ändert sich
nichts.

- Standard ist der Probelauf: Er nennt je Tabelle die Zahl der Zeilen ohne ``oparl_modified``.
- ``--ausfuehren`` schreibt sie stapelweise (``--stapel`` Zeilen je Transaktion, ``--pause`` Sekunden dazwischen).
  Die Bedingung „ohne ``oparl_modified``“ steht im ``UPDATE`` selbst; idempotent.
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


def festschreiben(model: type[Model], stapel: int) -> int:
    """Einen Stapel Zeilen ohne ``oparl_modified`` auf ``updated_at`` setzen; Rückgabe: Zahl der geschriebenen."""
    manager: Any = model._default_manager
    with transaction.atomic():
        kennungen = list(manager.filter(oparl_modified__isnull=True).values_list("pk", flat=True)[:stapel])
        if not kennungen:
            return 0
        return int(manager.filter(pk__in=kennungen, oparl_modified__isnull=True).update(oparl_modified=F("updated_at")))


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
            offen = model._default_manager.filter(oparl_modified__isnull=True).count()
            if not options["ausfuehren"]:
                self.stdout.write(f"{tabelle}: {offen} Zeilen ohne oparl_modified")
                continue
            geschrieben = 0
            while True:
                anzahl = festschreiben(model, stapel)
                geschrieben += anzahl
                if anzahl < stapel:
                    break
                time.sleep(pause)
            self.stdout.write(f"{tabelle}: {geschrieben} Zeilen festgeschrieben")
        if not options["ausfuehren"]:
            self.stdout.write("Probelauf – mit --ausfuehren schreiben.")
