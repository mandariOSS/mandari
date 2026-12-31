# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Echtzeit-Aktualisierung der Oberfläche (Issue #1821, Anleitung ``docs/ECHTZEIT.md``).

Eine WebSocket-Verbindung je Tab (``consumer.EchtzeitConsumer``) trägt nur Hinweise „Thema geändert“; die Seite lädt
die betroffenen Bereiche per HTMX mit den eigenen Rechten nach (``frontend/js/echtzeit.ts``). Fachmodule melden beim
Start ihre Themenarten (``registrieren``, ``ich_bereich``), die Anwesenheit auf Seiten (``anwesenheit`` mit einem Kreis)
und Quellen (``quelle``, ``beobachten``, ``verknuepfung``) und melden Änderungen, die keine Modellsignale auslösen, selbst
(``melden``, ``melden_ich``). Entzogene Rechte melden sie mit ``rechte_geaendert``. Hintergrundaufträge bündeln ihre Hinweise mit ``gebuendelt``.
"""

from __future__ import annotations

from .hinweise import EchtzeitMiddleware, beobachten, gebuendelt, melden, melden_ich, quelle, verknuepfung
from .sitzung import rechte_geaendert
from .themen import anwesenheit, ich_bereich, registrieren, thema

__all__ = [
    "EchtzeitMiddleware",
    "anwesenheit",
    "beobachten",
    "gebuendelt",
    "ich_bereich",
    "melden",
    "melden_ich",
    "quelle",
    "rechte_geaendert",
    "registrieren",
    "thema",
    "verknuepfung",
]
