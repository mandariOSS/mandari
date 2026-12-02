# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zeitpläne der Suche (``apps.events.schedule``).

- ``vektorindex_nachholen``: alle 15 Minuten (Warteschlange ``ai``, worker-heavy) Abschnitte der Vektorsuche einbetten, die noch
  keinen Vektor haben, höchstens ``JE_LAUF`` Objekte (Issue #1694): etwa nachdem der Einbettungsdienst ausgefallen war
  oder eine Eingabe abgelehnt hat. Ohne ``VEKTORSUCHE=aktiv``, ohne pgvector oder ohne Dienst endet der Lauf sofort.

Idempotent; abschaltbar mit ``EVENTS_SCHEDULES_DISABLED``.
"""

from __future__ import annotations

from typing import Final

from django.conf import settings
from django.tasks import task

from apps.events.schedule import every

#: Höchstens so viele Objekte je Lauf
JE_LAUF: Final = 200


@every(minutes=15)
@task(queue_name="ai")
def vektorindex_nachholen() -> int:
    """Ausstehende Abschnitte einbetten; Rückgabe: Zahl der eingebetteten Abschnitte."""
    if settings.VEKTORSUCHE != "aktiv":
        return 0
    from .vektor import einbettung, projektion, speicher

    if not speicher.verfuegbar():
        return 0
    dienst = einbettung.dienst_fuer_dokumente()
    if dienst is None:
        return 0
    try:
        return projektion.nachholen(dienst, JE_LAUF).eingebettet
    except (einbettung.EinbettungNichtVerfuegbarError, einbettung.EinbettungAbgelehntError):
        return 0
