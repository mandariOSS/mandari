# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ergebnisse aus den Beschlussdateien für den vorhandenen Bestand nachtragen (Issue #2041).

Nennt eine Quelle das Ergebnis nur in der Beschlussdatei des Tagesordnungspunkts (more! rubin, etwa Darmstadt) oder am
Ende von ``resolutionText`` (ALLRIS, Herzogenrath), liest der Abgleich es mit (``mandari_oparl.beschlussdatei``).
Unveränderte Punkte schreibt er aber erst beim nächsten Vollabgleich. Dieser Befehl zieht sie einmal nach, aus den
gespeicherten Rohdaten und ohne einen Abruf bei der Kommune, etwa nach dem Update oder nach einer Änderung der Regeln.

Er liest in Blöcken nach Kennung (ohne serverseitigen Cursor, geht also auch über PgBouncer) und schreibt nur Punkte,
deren Wert sich ändert. Eine Angabe der Quelle bleibt unberührt. Geänderte Punkte meldet er wie der Abgleich als
``ris.agendaitem.changed``, damit Suche und Änderungsfeed folgen. Ein zweiter Lauf ändert nichts.

    manage.py ergebnisse_aus_beschlussdateien [--kommune <Kennung>] [--nur-zaehlen]
"""

from __future__ import annotations

import uuid
from collections import Counter
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction
from django.db.models import F
from django.db.models.fields.json import KeyTransform
from mandari_oparl.beschlussdatei import ergebnistext
from mandari_oparl.ergebnistext import derived_agenda_item_columns

from hub.ris import anreicherung
from insight_core.models import OParlAgendaItem

BLOCK = 500
#: Teile der Rohdaten, aus denen das Ergebnis folgt; die übrigen Rohdaten bleiben in der Datenbank
TEILE = ("result", "public", "number", "name", "consultation", "resolutionFile", "resolutionText")


class Command(BaseCommand):
    help = "Trägt Ergebnisse aus Beschlussdatei und Beschlusstext der Tagesordnungspunkte nach (Issue #2041)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--kommune", default="", help="Nur Punkte dieser Kommune (Kennung der Körperschaft).")
        parser.add_argument("--nur-zaehlen", action="store_true", help="Nur zählen, nichts schreiben.")

    def handle(self, *args: Any, **options: Any) -> None:
        punkte = OParlAgendaItem.objects.filter(deleted=False)
        if options["kommune"]:
            try:
                punkte = punkte.filter(meeting__body_id=uuid.UUID(options["kommune"]))
            except ValueError as fehler:
                raise CommandError("--kommune braucht die Kennung der Körperschaft.") from fehler
        schreiben = not options["nur_zaehlen"]
        punkte = punkte.annotate(
            beginn=F("meeting__start"), **{f"roh_{teil}": KeyTransform(teil, "raw_json") for teil in TEILE}
        ).order_by("pk")

        zahlen: Counter[str] = Counter()
        letzte: uuid.UUID | None = None
        while True:
            block = punkte.filter(pk__gt=letzte) if letzte else punkte
            # Beim Schreiben sperrt der Block seine Zeilen vom Lesen bis zum Schreiben: Ändert der Abgleich derweil
            # den Punkt, wartet er und überschreibt den frischen Stand nicht mit einem alten.
            with transaction.atomic():
                if schreiben:
                    block = block.select_for_update(of=("self",))
                zeilen = list(
                    block.values("pk", "result", "result_from_file", "beginn", *(f"roh_{teil}" for teil in TEILE))[
                        :BLOCK
                    ]
                )
                if not zeilen:
                    break
                letzte = zeilen[-1]["pk"]
                neu = self._geaendert(zeilen, zahlen)
                if neu and schreiben:
                    OParlAgendaItem.objects.bulk_update(neu, ["result", "result_from_file", "vote_result_derived"])
                    anreicherung.agenda_items(punkt.pk for punkt in neu)

        verb = "geändert" if schreiben else "würden sich ändern"
        self.stdout.write(f"Tagesordnungspunkte gelesen: {zahlen['gelesen']}")
        self.stdout.write(f"Mit Beschlusstext ohne Angabe der Quelle: {zahlen['mit_datei']}")
        self.stdout.write(f"Ergebnis aus dem Beschlusstext: {zahlen['erkannt']}, davon {verb}: {zahlen['neu']}")
        self.stdout.write(f"Zurückgenommen: {zahlen['zurueck']}")

    @staticmethod
    def _geaendert(zeilen: list[dict[str, Any]], zahlen: Counter[str]) -> list[OParlAgendaItem]:
        neu = []
        for zeile in zeilen:
            roh = {teil: zeile[f"roh_{teil}"] for teil in TEILE}
            text, aus_datei = ergebnistext(roh, zeile["beginn"])
            zahlen["gelesen"] += 1
            zahlen["mit_datei"] += int(
                not roh["result"] and (isinstance(roh["resolutionFile"], dict) or bool(roh["resolutionText"]))
            )
            zahlen["erkannt"] += int(aus_datei)
            if not aus_datei and not zeile["result_from_file"]:
                continue  # Angabe der Quelle oder nichts: nicht Sache dieses Befehls
            if (text, aus_datei) == (zeile["result"], zeile["result_from_file"]):
                continue
            zahlen["neu" if aus_datei else "zurueck"] += 1
            neu.append(
                OParlAgendaItem(
                    pk=zeile["pk"], result=text, result_from_file=aus_datei, **derived_agenda_item_columns(text)
                )
            )
        return neu
