# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gremien, die Sitzungen nennen und die nicht in der Gremienliste stehen, einzeln nachladen.

Manche Quellen führen aufgelöste Gremien nicht mehr in der Liste, liefern sie aber einzeln (Herzogenrath, ALLRIS: 762
von 1.290 Sitzungen ohne Gremium, Befund am 26.12.2026). Im Vollabgleich fragt der Ingestor sie nach der Gremienliste
und vor den Sitzungen ab; die Sitzungen, die er danach neu schreibt, finden ihr Gremium dann im Bestand.

Gibt die Quelle ein Gremium nicht heraus (Münster: HTTP 401 bei nicht veröffentlichten Gremien), bleibt es dabei. Gibt
sie nacheinander ``MAX_ABGELEHNT`` nicht heraus, endet der Durchgang; höchstens ``MAX_JE_LAUF`` Abrufe.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any, Final

from src.client.oparl_client import FetchResult
from src.client.oparl_compat import is_oparl_error

MAX_JE_LAUF: Final = 100
MAX_ABGELEHNT: Final = 10


@dataclass
class Ergebnis:
    """Zählung eines Durchgangs."""

    abrufe: int = 0
    gespeichert: int = 0


async def nachladen(
    kennungen: Iterable[str],
    *,
    abrufen: Callable[[str], Awaitable[FetchResult]],
    speichern: Callable[[dict[str, Any]], Awaitable[bool]],
    weiter: Callable[[], bool],
) -> Ergebnis:
    """Die Gremien ``kennungen`` abrufen und speichern; ``weiter``: Zeitfenster noch offen."""
    ergebnis = Ergebnis()
    abgelehnt = 0
    for kennung in kennungen:
        if ergebnis.abrufe >= MAX_JE_LAUF or abgelehnt >= MAX_ABGELEHNT or not weiter():
            break
        ergebnis.abrufe += 1
        data = (await abrufen(kennung)).data
        # Nur das angefragte Objekt, vollständig: Name, nicht gelöscht, dieselbe Kennung
        if (
            not isinstance(data, dict)
            or data.get("id") != kennung
            or not data.get("name")
            or data.get("deleted") is True
            or is_oparl_error(data)
        ):
            abgelehnt += 1
            continue
        abgelehnt = 0
        ergebnis.gespeichert += await speichern(data)
    return ergebnis
