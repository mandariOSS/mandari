# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gremien nachladen, die Sitzungen nennen und die Gremienliste nicht (``src/sync/fehlende_gremien.py``)."""

from __future__ import annotations

from typing import Any

from src.client.oparl_client import FetchResult
from src.sync import fehlende_gremien

BASE = "http://ris.example.org/oparl/organizations?typ=gr&id="


async def _nachladen(antworten: dict[str, Any], kennungen: list[str], offen: bool = True) -> tuple[Any, list[str]]:
    gespeichert: list[str] = []

    async def abrufen(url: str) -> FetchResult:
        daten = antworten.get(url)
        return FetchResult(url=url, data=daten, status_code=200 if daten else 401)

    async def speichern(daten: dict[str, Any]) -> bool:
        gespeichert.append(daten["id"])
        return True

    ergebnis = await fehlende_gremien.nachladen(kennungen, abrufen=abrufen, speichern=speichern, weiter=lambda: offen)
    return ergebnis, gespeichert


async def test_nur_das_angefragte_gremium_zaehlt() -> None:
    bau, alt, fremd, weg = (f"{BASE}{n}" for n in (8, 9, 10, 11))
    antworten = {
        bau: {"id": bau, "name": "Bau- und Verkehrsausschuss"},
        alt: {"id": alt, "deleted": True, "name": "Altenausschuss"},
        fremd: {"id": bau, "name": "Bau- und Verkehrsausschuss"},
    }
    ergebnis, gespeichert = await _nachladen(antworten, [weg, alt, fremd, bau])
    assert gespeichert == [bau]
    assert (ergebnis.abrufe, ergebnis.gespeichert) == (4, 1)


async def test_grenzen() -> None:
    kennungen = [f"{BASE}{n}" for n in range(300)]
    # Nicht veröffentlichte Gremien (Münster, HTTP 401): nicht die ganze Liste durchprobieren
    assert (await _nachladen({}, kennungen))[0].abrufe == fehlende_gremien.MAX_ABGELEHNT
    alle = {kennung: {"id": kennung, "name": "Ausschuss"} for kennung in kennungen}
    assert (await _nachladen(alle, kennungen))[0].gespeichert == fehlende_gremien.MAX_JE_LAUF
    assert (await _nachladen(alle, kennungen, offen=False))[0].abrufe == 0
