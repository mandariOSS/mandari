# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sofortige Nachprüfung offener Verbindungen ``ws/echtzeit/``: Ende der Sitzung (Issue #1885) und entzogene Rechte
(Issue #1883).

Ohne Anstoß prüft eine Verbindung ihre Sitzung erst mit dem nächsten Hinweis oder Lebenszeichen nach Ablauf der
Prüffrist (``consumer.NEU_PRUEFEN``). Bis dahin bekäme eine beendete Sitzung noch Hinweise und Anwesenheit. Deshalb
tritt jede Verbindung beim Aufbau der Gruppe ihres Kontos bei. Auf das Signal ``sessions_ended`` (abgemeldet, Sitzung
beendet, Passwort neu, zweiter Faktor abgeschaltet oder zurückgesetzt, Konto gesperrt) geht nach dem Commit eine
Nachricht an diese Gruppe. Jede Verbindung prüft dann ihre eigene Sitzung: Die beendeten schließen mit 4440, die
Sitzung, aus der die Person den Schritt selbst ausgelöst hat, bleibt verbunden.

Verliert das Konto Rechte (aus einer Organisation entfernt, Rolle entzogen oder geändert, Organisation gesperrt),
melden die Fachmodule das mit :func:`rechte_geaendert`. Jede Verbindung prüft dann ihre Themen und ihre Anwesenheit neu:
Was das Konto nicht mehr sehen darf, fällt sofort weg. Die Verbindung selbst bleibt offen; sie gehört dem Konto, nicht
einer Organisation, und trägt auch dessen übrige Themen.

Scheitert die Kanalschicht, bleibt es bei der Prüffrist; der auslösende Vorgang scheitert daran nie.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable, Mapping
from functools import partial
from typing import Any, Final

from django.db import transaction

logger = logging.getLogger(__name__)

#: Nachricht an die Verbindungen eines Kontos (Handler ``EchtzeitConsumer.echtzeit_sitzung``)
EREIGNIS: Final = {"type": "echtzeit.sitzung"}
#: Nachricht nach einer Änderung der Rechte (Handler ``EchtzeitConsumer.echtzeit_rechte``)
RECHTE: Final = {"type": "echtzeit.rechte"}


def konto_gruppe(konto_id: Any) -> str:
    """Gruppe aller Verbindungen ``ws/echtzeit/`` eines Kontos (getrennt von den Gruppen der Themen)."""
    return f"echtzeit_konto.{uuid.UUID(str(konto_id))}"


def _sessions_ended(sender: Any, user: Any, **kwargs: Any) -> None:
    transaction.on_commit(partial(senden, konto_gruppe(user.pk)), robust=True)


def rechte_geaendert(konto_ids: Iterable[Any]) -> None:
    """
    Rechte dieser Konten haben sich geändert: Ihre Verbindungen prüfen Themen und Anwesenheit nach dem Commit neu.

    Für jede Änderung, die Zugriff nehmen kann; wer Zugriff gewinnt, bekommt ihn mit dem nächsten Abo der Seite. Ein
    Aufruf zu viel kostet eine Prüfung je offener Verbindung und ändert nichts.
    """
    gruppen = sorted({konto_gruppe(konto_id) for konto_id in konto_ids if konto_id})
    if gruppen:
        transaction.on_commit(partial(_rechte_senden, gruppen), robust=True)


def _rechte_senden(gruppen: list[str]) -> None:
    for gruppe in gruppen:
        if not senden(gruppe, RECHTE):
            # Kanalschicht gestört: Die übrigen Gruppen scheiterten ebenso, eine Zeile im Protokoll genügt
            return


def senden(gruppe: str, ereignis: Mapping[str, Any] = EREIGNIS) -> bool:
    """Nachricht an die Gruppe; ohne Kanalschicht oder bei einem Fehler ``False`` und eine Zeile im Protokoll."""
    try:
        from asgiref.sync import async_to_sync
        from channels.layers import get_channel_layer

        layer = get_channel_layer()
        if layer is None:
            return False
        async_to_sync(layer.group_send)(gruppe, dict(ereignis))
    except Exception as exc:  # noqa: BLE001 — die Prüffrist greift trotzdem
        logger.warning("Echtzeit: Nachprüfung offener Verbindungen nicht gesendet: %s", str(exc)[:200])
        return False
    return True


def register() -> None:
    from apps.accounts.signals import sessions_ended

    sessions_ended.connect(_sessions_ended, dispatch_uid="echtzeit_sitzungsende")
