# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zuletzt bekannten Rückmeldestand für eingereichte Anträge nachtragen (Issue #1590).

    python manage.py rueckmeldestaende_nachtragen               # Probelauf: zählt nur, was fehlt
    python manage.py rueckmeldestaende_nachtragen --ausfuehren

Seit Issue #1590 hält Work jeden Rückmeldestand fest, den es von der Verwaltung in derselben Installation erhält, und
zeigt ihn, wenn der Sitzungsdienst später ausgeschaltet wird (``MODUL_SESSION=aus``). Für Anträge, die davor
eingereicht wurden und seither keine Rückmeldung bekamen, fehlt dieser Stand. Der Befehl fragt ihn einmal ab
(:func:`apps.work.motions.administration_feedback.stand_nachtragen`): ohne Statuswechsel, Ereignisse oder
Benachrichtigungen. Er muss laufen, solange der Sitzungsdienst eingeschaltet ist; ein zweiter Lauf findet nichts mehr.
Ausgegeben werden nur Zahlen.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.work.motions import administration_feedback, verwaltung_lokal
from apps.work.motions.models import Motion


class Command(BaseCommand):
    help = (
        "Hält für eingereichte Anträge ohne festgehaltenen Rückmeldestand den aktuellen Stand der Verwaltung fest "
        "(ohne --ausfuehren nur Probelauf)."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--ausfuehren", action="store_true", help="wirklich festhalten (sonst nur Probelauf)")

    def handle(self, *args: Any, **options: Any) -> None:
        if not verwaltung_lokal.sitzungsdienst_an():
            raise CommandError("Der Sitzungsdienst ist in dieser Installation ausgeschaltet; es gibt keinen Stand.")
        offen = (
            Motion.objects.filter(session_application_id__isnull=False, letzter_rueckmeldestand__isnull=True)
            .select_related("organization")
            .order_by("pk")
        )
        if not options["ausfuehren"]:
            anzahl = offen.count()
            self.stdout.write(f"Probelauf: {anzahl} eingereichte(r) Antrag/Anträge ohne festgehaltenen Stand.")
            if anzahl:
                self.stdout.write("Zum Festhalten erneut mit --ausfuehren aufrufen.")
            return
        festgehalten = ohne = 0
        for motion in offen.iterator(chunk_size=200):
            if administration_feedback.stand_nachtragen(motion):
                festgehalten += 1
            else:
                ohne += 1
        self.stdout.write(f"Festgehalten: {festgehalten}; ohne Stand der Verwaltung: {ohne}.")
