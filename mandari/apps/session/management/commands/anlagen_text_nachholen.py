# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Text vorhandener Office-Anlagen einmalig nachholen (Issue #1774):

    python manage.py anlagen_text_nachholen            # nur zählen
    python manage.py anlagen_text_nachholen --anwenden

Office-Anlagen aus der Zeit davor haben keinen Text, die Suche findet sie nur über ihren Namen. Der Befehl liest
den Text wie beim Hochladen und ändert sonst nichts an der Anlage (Fassung, Zeitpunkt der Änderung). Er lässt sich
beliebig oft wiederholen und zählt am Ende, was weiter ohne Text ist (beschädigt, geschützt, leer).
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandParser

from apps.session.models import SessionFile
from apps.session.services import file_version_service, office_pdf


class Command(BaseCommand):
    help = "Text vorhandener Office-Anlagen für die Suche nachholen"

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--anwenden", action="store_true", help="Text lesen und speichern, statt nur zu zählen")

    def handle(self, *args: Any, **options: Any) -> None:
        # Der Name ist verschlüsselt (Issue #1695): Die Endung steht erst nach dem Laden fest
        ohne_text = SessionFile.objects.filter(text_content="").defer("text_content").order_by("created_at")
        anlagen = [datei.pk for datei in ohne_text.iterator(chunk_size=500) if office_pdf.ist_office(datei.name)]
        if not options["anwenden"]:
            self.stdout.write(f"{len(anlagen)} Anlagen ohne Text, Aufruf mit --anwenden")
            return
        gelesen = 0
        for pk in anlagen:
            datei = SessionFile.objects.filter(pk=pk, text_content="").first()
            fassung = file_version_service.ensure_current_version(datei) if datei is not None else None
            if datei is None or fassung is None:
                continue
            text = file_version_service.read_text(fassung.blob, datei.mime_type, datei.name)
            if text:
                datei.text_content = text
                datei.save(update_fields=["text_content"])
                gelesen += 1
        self.stdout.write(f"{gelesen} mit Text, {len(anlagen) - gelesen} weiter ohne")
