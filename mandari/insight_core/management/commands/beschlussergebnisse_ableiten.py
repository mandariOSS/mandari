# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ergebnis der Beschlussfassung aus dem Ergebnistext für den ganzen Bestand ableiten (Issue #538).

Der Abgleich füllt ``vote_result_derived`` für jeden Tagesordnungspunkt, den er schreibt. Dieser Befehl zieht es
einmal für alle vorhandenen Punkte nach, etwa nach dem Update oder nach einer Änderung der Zuordnung in
``mandari_oparl.ergebnistext``. Er liest in Blöcken nach Kennung (ohne serverseitigen Cursor, geht also auch über
PgBouncer) und schreibt nur Punkte, deren Wert sich ändert. Zeitstempel und Ereignisse bleiben unberührt: Das
abgeleitete Ergebnis ist keine Angabe der Quelle.

    manage.py beschlussergebnisse_ableiten [--kommune <Kennung>] [--nur-zaehlen]
"""

from __future__ import annotations

import uuid
from collections import Counter
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction
from mandari_oparl.ergebnistext import abgeleitetes_ergebnis

from insight_core.models import OParlAgendaItem

BLOCK = 5000


class Command(BaseCommand):
    help = "Leitet das Ergebnis der Beschlussfassung aus dem Ergebnistext ab (vote_result_derived, Issue #538)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--kommune", default="", help="Nur Punkte dieser Kommune (Kennung der Körperschaft).")
        parser.add_argument("--nur-zaehlen", action="store_true", help="Nur zählen, nichts schreiben.")

    def handle(self, *args: Any, **options: Any) -> None:
        punkte = OParlAgendaItem.objects.all()
        if options["kommune"]:
            try:
                punkte = punkte.filter(meeting__body_id=uuid.UUID(options["kommune"]))
            except ValueError as fehler:
                raise CommandError("--kommune braucht die Kennung der Körperschaft.") from fehler
        schreiben = not options["nur_zaehlen"]

        ergebnisse: Counter[str] = Counter()
        geaendert = gelesen = 0
        letzte: uuid.UUID | None = None
        mit_text = punkte.filter(result__isnull=False).order_by("pk")
        while True:
            block = mit_text.filter(pk__gt=letzte) if letzte else mit_text
            # Beim Schreiben sperrt der Block seine Zeilen vom Lesen bis zum Schreiben: Ändert der Abgleich derweil
            # den Ergebnistext, wartet er und überschreibt sein frisch abgeleitetes Ergebnis nicht mit einem alten.
            with transaction.atomic():
                if schreiben:
                    block = block.select_for_update(of=("self",))
                zeilen = list(block.values_list("pk", "result", "vote_result_derived")[:BLOCK])
                if not zeilen:
                    break
                letzte = zeilen[-1][0]
                gelesen += len(zeilen)
                neu = []
                for pk, text, bisher in zeilen:
                    ergebnis = abgeleitetes_ergebnis(text)
                    ergebnisse[ergebnis or "leer"] += 1
                    if ergebnis != bisher:
                        neu.append(OParlAgendaItem(pk=pk, vote_result_derived=ergebnis))
                geaendert += len(neu)
                if neu and schreiben:
                    OParlAgendaItem.objects.bulk_update(neu, ["vote_result_derived"], batch_size=1000)

        # Ohne Ergebnistext gibt es kein abgeleitetes Ergebnis (die Quelle hat den Text entfernt)
        verwaist = punkte.filter(result__isnull=True, vote_result_derived__isnull=False)
        ohne_text = verwaist.update(vote_result_derived=None) if schreiben else verwaist.count()

        verb = "geändert" if schreiben else "würden sich ändern"
        self.stdout.write(f"Punkte mit Ergebnistext: {gelesen}, davon {verb}: {geaendert}")
        self.stdout.write(f"Ohne Ergebnistext geleert: {ohne_text}" if schreiben else f"Ohne Ergebnistext: {ohne_text}")
        for code, anzahl in ergebnisse.most_common():
            self.stdout.write(f"  {code}: {anzahl}")
