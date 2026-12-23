# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fällige Benachrichtigungsmails versenden (Issue #1987): Zusammenfassungen und Mails nach der Ruhezeit.

Nur für Installationen ohne Worker (``TASKS_BACKEND=immediate``), etwa alle 15 Minuten per Crontab:
    python manage.py benachrichtigungen_versenden

Mit Worker erledigt das der Zeitplan ``apps.work.schedules.benachrichtigungen_buendeln`` jede Minute; der Befehl
schadet dann nicht, denn jede Benachrichtigung gehört zu höchstens einer Mail.
"""

from typing import Any

from django.core.management.base import BaseCommand

from apps.common.einmalig import EinmaligMixin
from apps.work.notifications.zustellung import buendeln


class Command(EinmaligMixin, BaseCommand):
    sperre = "benachrichtigungen_versenden"
    sperre_ttl = 900
    help = "Versendet fällige Zusammenfassungen und nach der Ruhezeit gesammelte Benachrichtigungen (ohne Worker)."

    def handle(self, *args: Any, **options: Any) -> None:
        ergebnis = buendeln()
        self.stdout.write(
            self.style.SUCCESS(
                f"{ergebnis['mails']} Mail(s) mit {ergebnis['benachrichtigungen']} Benachrichtigung(en), "
                f"{ergebnis['gelesen']} schon gelesen."
            )
        )
