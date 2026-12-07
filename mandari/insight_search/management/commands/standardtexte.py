# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Standardtexte je Kommune verwalten (Issue #1824, Regeln: ``mandari_dokumente.standardtexte``).

    manage.py standardtexte lernen --kommune UUID [--hoechstens 5000] [--anteil 0.05] [--mindestens 30] [--trocken]
    manage.py standardtexte zeigen [--kommune UUID]
    manage.py standardtexte vergessen --kommune UUID

``lernen`` liest die Texte der neuesten Dokumente einer Kommune (``--hoechstens``, 0 = alle) und speichert die Zeilen,
die in mindestens ``--anteil`` der Dokumente und in mindestens ``--mindestens`` Dokumenten stehen; ``--trocken`` zeigt
sie nur. Danach wirken sie bei jedem neu geschriebenen Suchdokument; den vorhandenen Index bringt erst ein Neuaufbau
der Kommune auf den neuen Stand (``reindex_elasticsearch --body UUID``, Abschnitte der Vektorsuche:
``vektorindex aufbauen --kommune UUID``). ``vergessen`` löscht die Zeilen; auch danach den Index neu aufbauen.

Ausgegeben werden die gelernten Zeilen in Vergleichsform: Formulartext aus öffentlichen Dokumenten der Kommune.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db.models import Count
from django.db.models.functions import Substr
from mandari_dokumente import standardtexte as regeln

from insight_core.services import search_projection
from insight_search import standardtexte
from insight_search.models import Standardtext

#: So viele Zeichen je Dokument liest ``lernen`` (Formulare stehen am Anfang und am Ende kurzer Dokumente)
ZEICHEN_JE_DOKUMENT = 200_000


def _kommune(wert: str | None) -> uuid.UUID:
    try:
        return uuid.UUID(str(wert))
    except ValueError as fehler:
        raise CommandError(f"--kommune braucht die Kennung (UUID) einer Kommune, nicht {wert!r}.") from fehler


def texte(body_id: uuid.UUID, hoechstens: int) -> Iterator[str | None]:
    """Texte der indexierbaren Dokumente einer Kommune, die neuesten zuerst (je Dokument der Anfang)."""
    abfrage = (
        search_projection.indexable("files")
        .filter(body_id=body_id)
        .order_by("-oparl_modified", "-id")
        .annotate(text_anfang=Substr("text_content", 1, ZEICHEN_JE_DOKUMENT))
        .values_list("text_anfang", flat=True)
    )
    if hoechstens:
        abfrage = abfrage[:hoechstens]
    yield from abfrage.iterator(chunk_size=200)


class Command(BaseCommand):
    help = "Standardtexte je Kommune: lernen, zeigen, vergessen."

    def add_arguments(self, parser: CommandParser) -> None:
        unter = parser.add_subparsers(dest="aktion", required=True)
        lernen = unter.add_parser("lernen", help="Standardzeilen einer Kommune aus ihren Dokumenten lernen.")
        lernen.add_argument("--kommune", required=True, metavar="UUID")
        lernen.add_argument("--hoechstens", type=int, default=5000, help="Neueste Dokumente (Standard 5000, 0 = alle).")
        lernen.add_argument(
            "--anteil",
            type=float,
            default=regeln.MINDESTANTEIL,
            help=f"Mindestanteil (Standard {regeln.MINDESTANTEIL}).",
        )
        lernen.add_argument("--mindestens", type=int, default=regeln.MINDESTENS, help="Mindestzahl (Standard 30).")
        lernen.add_argument("--trocken", action="store_true", help="Nur zeigen, nichts speichern.")
        zeigen = unter.add_parser("zeigen", help="Gelernte Zeilen (einer Kommune) oder je Kommune die Zahl.")
        zeigen.add_argument("--kommune", metavar="UUID")
        vergessen = unter.add_parser("vergessen", help="Gelernte Zeilen einer Kommune löschen.")
        vergessen.add_argument("--kommune", required=True, metavar="UUID")

    def handle(self, *args: Any, **options: Any) -> None:
        aktion = options["aktion"]
        if aktion == "lernen":
            self._lernen(options)
        elif aktion == "zeigen":
            self._zeigen(options.get("kommune"))
        else:
            body_id = _kommune(options["kommune"])
            geloescht = standardtexte.vergessen(body_id)
            self.stdout.write(f"{geloescht} Standardzeilen der Kommune {body_id} gelöscht.")
            self._neuaufbau(body_id)

    def _lernen(self, options: dict[str, Any]) -> None:
        body_id = _kommune(options["kommune"])
        if not 0 < options["anteil"] < 1 or options["mindestens"] < 1:
            raise CommandError("--anteil liegt zwischen 0 und 1, --mindestens ist mindestens 1.")
        gelernt, dokumente = regeln.lernen(
            texte(body_id, max(0, options["hoechstens"])), options["anteil"], options["mindestens"]
        )
        self.stdout.write(f"{dokumente} Dokumente mit Text, {len(gelernt)} Standardzeilen:")
        for eintrag in gelernt:
            self.stdout.write(f"  {eintrag.dokumente:6} {eintrag.anteil:6.1%}  {eintrag.zeile}")
        if options["trocken"]:
            self.stdout.write("Trocken: nichts gespeichert.")
            return
        gespeichert = standardtexte.speichern(body_id, gelernt)
        self.stdout.write(self.style.SUCCESS(f"{gespeichert} Standardzeilen für die Kommune {body_id} gespeichert."))
        self._neuaufbau(body_id)

    def _zeigen(self, kommune: str | None) -> None:
        if kommune is None:
            je_kommune = Standardtext.objects.values("body_id").annotate(zeilen=Count("id")).order_by("body_id")
            for eintrag in je_kommune:
                self.stdout.write(f"{eintrag['body_id']}  {eintrag['zeilen']} Standardzeilen")
            if not je_kommune:
                self.stdout.write("Für keine Kommune sind Standardtexte gelernt.")
            return
        zeilen = Standardtext.objects.filter(body_id=_kommune(kommune)).order_by("-dokumente", "zeile")
        for zeile in zeilen:
            self.stdout.write(f"  {zeile.dokumente:6} {zeile.anteil:6.1%}  {zeile.zeile}")
        self.stdout.write(f"{len(zeilen)} Standardzeilen.")

    def _neuaufbau(self, body_id: uuid.UUID) -> None:
        self.stdout.write(
            "Wirkt für neu geschriebene Suchdokumente. Vorhandenen Index der Kommune neu aufbauen:\n"
            f"  manage.py reindex_elasticsearch --body {body_id}\n"
            f"  manage.py vektorindex aufbauen --kommune {body_id}   (nur mit Vektorsuche)"
        )
