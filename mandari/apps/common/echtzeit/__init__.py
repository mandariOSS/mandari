# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Echtzeit-Aktualisierung der Oberfläche (Issue #1821, Anleitung ``docs/ECHTZEIT.md``).

Eine WebSocket-Verbindung je Tab (``consumer.EchtzeitConsumer``) trägt nur Hinweise „Thema geändert“; die Seite lädt
die betroffenen Bereiche per HTMX mit den eigenen Rechten nach (``frontend/js/echtzeit.ts``). Fachmodule melden beim
Start ihre Themenarten (``registrieren``, ``ich_bereich``) und Quellen (``quelle``) und melden Änderungen, die keine
Modellsignale auslösen, selbst (``melden``, ``melden_ich``).
"""

from __future__ import annotations

from .hinweise import EchtzeitMiddleware, melden, melden_ich, quelle
from .themen import ich_bereich, registrieren, thema

__all__ = [
    "EchtzeitMiddleware",
    "ich_bereich",
    "melden",
    "melden_ich",
    "quelle",
    "registrieren",
    "thema",
]
