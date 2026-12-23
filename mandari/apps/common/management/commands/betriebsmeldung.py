# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Schickt einen Text von der Standardeingabe an die Betreiber (Issue #1949).

    echo "Text" | docker exec -i mandari python manage.py betriebsmeldung --betreff "Update eingespielt"

Empfänger wie bei allen Betriebsalarmen: ``INSIGHT_ALERT_EMAILS``, sonst die der Moderation, sonst die aktiven
Superuser mit Adresse (``apps.common.betriebsempfaenger``). ``update.sh --auto`` meldet so sein Ergebnis.
"""

from __future__ import annotations

import sys
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.common import betriebsempfaenger, mail

#: Mehr liest der Befehl nicht: Eine Meldung ist kurz, ein versehentlich umgeleitetes Protokoll nicht
HOECHSTENS = 20_000


class Command(BaseCommand):
    help = "Schickt den Text der Standardeingabe als Mail an die Empfänger der Betriebsalarme."
    requires_system_checks: list[str] = []

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--betreff", required=True)

    def handle(self, *args: Any, **options: Any) -> None:
        text = sys.stdin.read(HOECHSTENS).strip()
        if not text:
            raise CommandError("Kein Text auf der Standardeingabe.")
        empfaenger = betriebsempfaenger.alarme()
        if not empfaenger:
            raise CommandError("Keine Empfänger: INSIGHT_ALERT_EMAILS ist leer und kein Superuser hat eine Adresse.")
        betreff = " ".join(str(options["betreff"]).split())
        gesendet = mail.send(
            kind="betrieb.aktualisierung",
            subject=f"[mandari] {betreff}",
            body=f"{text}\n\nInstanz: {settings.SITE_URL}\n",
            to=empfaenger,
            fail_silently=True,
        )
        if not gesendet:
            raise CommandError("Mail nicht versendet (Mailserver: manage.py doctor --nur smtp).")
        # Mit MAIL_QUEUE liegt sie jetzt im Postausgang; der Worker stellt sie zu
        self.stdout.write(f"Mail an {len(empfaenger)} Empfänger übergeben.")
