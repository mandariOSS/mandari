# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Endet eine Sitzung, prüfen die Verbindungen ``ws/echtzeit/`` des Kontos ihre Sitzung sofort nach (Issue #1885).

Ohne Anstoß prüft eine Verbindung ihre Sitzung erst mit dem nächsten Hinweis oder Lebenszeichen nach Ablauf der
Prüffrist (``consumer.NEU_PRUEFEN``). Bis dahin bekäme eine beendete Sitzung noch Hinweise und Anwesenheit. Deshalb
tritt jede Verbindung beim Aufbau der Gruppe ihres Kontos bei. Auf das Signal ``sessions_ended`` (abgemeldet, Sitzung
beendet, Passwort neu, zweiter Faktor abgeschaltet oder zurückgesetzt, Konto gesperrt) geht nach dem Commit eine
Nachricht an diese Gruppe. Jede Verbindung prüft dann ihre eigene Sitzung: Die beendeten schließen mit 4440, die
Sitzung, aus der die Person den Schritt selbst ausgelöst hat, bleibt verbunden.

Scheitert die Kanalschicht, bleibt es bei der Prüffrist; der auslösende Vorgang scheitert daran nie.
"""

from __future__ import annotations

import logging
import uuid
from functools import partial
from typing import Any, Final

from django.db import transaction

logger = logging.getLogger(__name__)

#: Nachricht an die Verbindungen eines Kontos (Handler ``EchtzeitConsumer.echtzeit_sitzung``)
EREIGNIS: Final = {"type": "echtzeit.sitzung"}


def konto_gruppe(konto_id: Any) -> str:
    """Gruppe aller Verbindungen ``ws/echtzeit/`` eines Kontos (getrennt von den Gruppen der Themen)."""
    return f"echtzeit_konto.{uuid.UUID(str(konto_id))}"


def _sessions_ended(sender: Any, user: Any, **kwargs: Any) -> None:
    transaction.on_commit(partial(senden, konto_gruppe(user.pk)), robust=True)


def senden(gruppe: str) -> None:
    """Nachricht an die Gruppe; ohne Kanalschicht oder bei einem Fehler nur eine Zeile im Protokoll."""
    try:
        from asgiref.sync import async_to_sync
        from channels.layers import get_channel_layer

        layer = get_channel_layer()
        if layer is None:
            return
        async_to_sync(layer.group_send)(gruppe, dict(EREIGNIS))
    except Exception as exc:  # noqa: BLE001 — die Prüffrist greift trotzdem
        logger.warning("Echtzeit: Nachprüfung nach Sitzungsende nicht gesendet: %s", str(exc)[:200])


def register() -> None:
    from apps.accounts.signals import sessions_ended

    sessions_ended.connect(_sessions_ended, dispatch_uid="echtzeit_sitzungsende")
