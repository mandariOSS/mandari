# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Verlängerte Zeitgrenze nach einer Zeitüberschreitung (``OParlClient._extend_timeout``): SD.NET RIM rechnet an manchen
Seiten der Sitzungsliste länger als eine Minute.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from src.client.oparl_client import READ_TIMEOUT_MAX, OParlClient

LISTE = "https://ris.example.org/oparl/body/1/meeting?page={}"


@pytest.fixture(autouse=True)
def _ohne_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    async def sofort(_seconds: float) -> None:
        return None

    monkeypatch.setattr("src.client.oparl_client.asyncio.sleep", sofort)


async def _abrufen(server: _Server, *seiten: int, fenster: datetime | None = None) -> list[bool]:
    async with OParlClient(max_concurrent=2, wait_time=0, timeout=60, fetch_deadline=fenster) as client:
        assert client._client is not None
        await client._client.aclose()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(server))
        return [(await client.fetch(LISTE.format(seite))).error is None for seite in seiten]


class _Server:
    """Braucht je Seite ``dauer`` Sekunden und hält die Zeitgrenzen der Anfragen fest."""

    def __init__(self, dauer: dict[str, float]) -> None:
        self.dauer = dauer
        self.grenzen: list[float] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404, request=request)
        grenze = request.extensions["timeout"]["read"]
        self.grenzen.append(grenze)
        if self.dauer[request.url.params["page"]] > grenze:
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(200, json={"data": []}, request=request)


async def test_langsame_seite_kommt_im_zweiten_versuch() -> None:
    server = _Server({"1": 5, "2": 82, "3": 82})
    assert await _abrufen(server, 1, 2, 3) == [True, True, True]
    # Die längere Grenze bleibt, solange der Host antwortet: Seite 3 kostet nur einen Abruf
    assert server.grenzen == [60, 60, 120, 120]


async def test_haengender_server_faellt_auf_die_einfache_grenze_zurueck() -> None:
    server = _Server({"1": 999, "2": 5})
    assert await _abrufen(server, 1, 2) == [False, True]
    assert server.grenzen == [60, 120, READ_TIMEOUT_MAX, 60]


async def test_verlaengerung_endet_mit_dem_zeitfenster() -> None:
    server = _Server({"1": 82})
    assert await _abrufen(server, 1, fenster=datetime.now(UTC) + timedelta(seconds=70)) == [False]
    assert all(grenze <= 70 for grenze in server.grenzen)
