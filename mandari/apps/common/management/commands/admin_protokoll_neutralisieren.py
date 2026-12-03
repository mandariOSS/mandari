# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Bestehende Einträge des Admin-Protokolls auf Art und Kennung setzen (Teil von #1695).

Bis zu diesem Stand schrieb Django ``str(obj)`` nach ``django_admin_log.object_repr`` und die Bezeichnungen von
Inline-Objekten nach ``change_message``, bei verschlüsselten Modellen also Klartext. Der Befehl ersetzt beides wie
``apps.common.admin_protokoll`` für neue Einträge (``neutrale_bezeichnung``, ``neutrale_nachricht``). Die alten
Bezeichnungen werden nicht aufgehoben, das ist der Zweck. Wiederholbar; ``--dry-run`` zählt nur.

    python manage.py admin_protokoll_neutralisieren --dry-run
    python manage.py admin_protokoll_neutralisieren
"""

from __future__ import annotations

from typing import Any

from django.contrib.admin.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandParser
from django.db import transaction

from apps.common.admin_protokoll import neutrale_bezeichnung, neutrale_nachricht

STAPEL = 1000


class Command(BaseCommand):
    help = "Bezeichnungen im Admin-Protokoll auf Art und Kennung setzen (kein Klartext verschlüsselter Inhalte)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--dry-run", action="store_true", help="nur zählen, nichts schreiben")

    def handle(self, *args: Any, dry_run: bool = False, **options: Any) -> None:
        arten = {art.pk: art for art in ContentType.objects.all()}
        gesamt = geaendert = 0
        stapel: list[LogEntry] = []
        zeilen = LogEntry.objects.only("pk", "content_type_id", "object_id", "object_repr", "change_message").order_by(
            "pk"
        )
        for eintrag in zeilen.iterator(chunk_size=STAPEL):
            gesamt += 1
            art = arten.get(eintrag.content_type_id) if eintrag.content_type_id else None
            modell = art.model_class() if art is not None else None
            ersatz = f"{art.app_label}.{art.model}" if art is not None else "Eintrag"
            bezeichnung = neutrale_bezeichnung(modell, eintrag.object_id, ersatz=ersatz)
            nachricht = neutrale_nachricht(eintrag.change_message)
            if eintrag.object_repr == bezeichnung and nachricht == eintrag.change_message:
                continue
            geaendert += 1
            eintrag.object_repr = bezeichnung
            eintrag.change_message = str(nachricht)
            stapel.append(eintrag)
            if len(stapel) >= STAPEL:
                self._schreiben(stapel, dry_run)
                stapel = []
        self._schreiben(stapel, dry_run)
        tat = "würden geändert" if dry_run else "geändert"
        self.stdout.write(f"Admin-Protokoll: {gesamt} Einträge, {geaendert} {tat}.")

    @staticmethod
    def _schreiben(stapel: list[LogEntry], dry_run: bool) -> None:
        if stapel and not dry_run:
            with transaction.atomic():
                LogEntry.objects.bulk_update(stapel, ["object_repr", "change_message"])
