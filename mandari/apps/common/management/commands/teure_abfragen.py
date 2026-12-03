# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Management Command: die teuersten SQL-Abfragen aus ``pg_stat_statements`` (Issue #1113, Teil 3). Nur lesend.

    python manage.py teure_abfragen [--nach gesamt|mittel|aufrufe|gelesen] [--anzahl 20]
    python manage.py teure_abfragen --ablegen stand-vorher.json
    python manage.py teure_abfragen --vergleich stand-vorher.json [--ablegen stand-nachher.json]

Zeigt die Abfragen der eigenen Datenbank als Markdown-Tabelle: Gesamtzeit, Anteil an der Gesamtzeit aller Abfragen,
Aufrufe, mittlere Zeit, von der Platte gelesene Blöcke und den Anteil aus dem Puffer. ``--ablegen`` schreibt alle
Abfragen als JSON (normalisierter Text ohne Werte), ``--vergleich`` zeigt, was seit einem abgelegten Stand
dazugekommen ist, mit der mittleren Zeit vorher und im Zeitraum (vor und nach einem Deploy). Die Statistik selbst
setzt der Befehl nie zurück. Voraussetzung: DEPLOYMENT.md, „Teuerste Abfragen (pg_stat_statements)“.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import DatabaseError, connection
from django.utils import timezone

from apps.common import teure_abfragen


class Command(BaseCommand):
    help = "Zeigt die teuersten SQL-Abfragen aus pg_stat_statements (nur lesend), legt Stände ab und vergleicht sie"

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--nach", choices=sorted(teure_abfragen.SORTIERUNG), default="gesamt", help="Sortierung (Standard: gesamt)"
        )
        parser.add_argument("--anzahl", type=int, default=20, help="Zeilen der Tabelle (Standard: 20)")
        parser.add_argument("--ablegen", type=Path, help="alle Abfragen als JSON in diese Datei schreiben")
        parser.add_argument("--vergleich", type=Path, help="mit einem abgelegten Stand vergleichen")

    def handle(self, *args: Any, **options: Any) -> None:
        if options["anzahl"] < 1:
            raise CommandError("--anzahl muss mindestens 1 sein")
        if connection.vendor != "postgresql":
            raise CommandError("pg_stat_statements gibt es nur mit PostgreSQL")
        alt = None
        if options["vergleich"]:
            try:
                alt = teure_abfragen.Stand.aus_json(options["vergleich"])
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise CommandError(f"Stand {options['vergleich']} nicht lesbar: {exc}") from exc
        try:
            stand = teure_abfragen.lesen(connection, options["nach"], timezone.now())
        except DatabaseError as exc:
            raise CommandError(
                "pg_stat_statements nicht lesbar. Ist die Bibliothek geladen (shared_preload_libraries) und die "
                f"Erweiterung angelegt? Siehe DEPLOYMENT.md, „Teuerste Abfragen“. Meldung: {exc}"
            ) from exc
        if options["ablegen"]:
            ziel: Path = options["ablegen"]
            try:
                ziel.parent.mkdir(parents=True, exist_ok=True)
                ziel.write_text(stand.als_json(), encoding="utf-8")
            except OSError as exc:
                raise CommandError(f"Stand nicht ablegbar unter {ziel}: {exc}") from exc
            self.stderr.write(f"{len(stand.abfragen)} Abfragen in {ziel} abgelegt")
        if alt is not None:
            self.stdout.write(teure_abfragen.vergleichstabelle(alt, stand, options["anzahl"]))
        else:
            self.stdout.write(teure_abfragen.tabelle(stand, options["anzahl"]))
