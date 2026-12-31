# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mandate des angemeldeten Kontos beim Sitzungsdienst (Issue #152).

Work kennt nur Namen und Adresse der Verwaltung; die Entschädigung selbst zeigt Session. Gefragt wird über die Abfrage
``session.mandate.own`` (``hub.abfragen``). Ohne Session in der Installation gibt es keine Mandate.
"""

from __future__ import annotations

from typing import Any, Final

from hub.abfragen import abfragen
from hub.commands import CommandError

EIGENE: Final = "session.mandate.own"
KEINE: Final[dict[str, Any]] = {"start_url": "", "mandates": []}


def eigene_mandate(user: Any) -> dict[str, Any]:
    """``mandates`` (je ``name`` und ``compensation_url``) und ``start_url``, die Seite für alle zusammen."""
    try:
        return dict(abfragen(EIGENE, akteur=f"user:{user.pk}"))
    except CommandError:
        return dict(KEINE)
