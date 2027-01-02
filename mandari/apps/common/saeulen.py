# SPDX-License-Identifier: AGPL-3.0-or-later
"""Geometrie der Säulen je Monat für ``c-ui.saeulen`` (Berichte in Session, Zahlen im Bürgerportal, Issue #1769)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date
from typing import Any, Final

#: Höhe des Bilds (viewBox)
BILDHOEHE: Final = 100


def saeulen(monate: Iterable[tuple[date, Sequence[int]]]) -> list[dict[str, Any]]:
    """Je Monat (erster Tag, Werte) die gestapelten Teile von unten nach oben, gemessen am höchsten Monat."""
    monate = list(monate)
    hoechster = max((sum(werte) for _, werte in monate), default=0) or 1
    ergebnis = []
    for erster, werte in monate:
        unten, teile = float(BILDHOEHE), []
        for wert in werte:
            hoehe = wert / hoechster * BILDHOEHE
            unten -= hoehe
            teile.append({"y": f"{unten:.2f}", "hoehe": f"{hoehe:.2f}"})
        ergebnis.append({"erster": erster, "summe": sum(werte), "teile": teile})
    return ergebnis
