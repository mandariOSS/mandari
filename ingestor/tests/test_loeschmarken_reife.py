# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Reifezeit für Löschmarken (``sync_config["loeschmarken_reife_stunden"]``).

ALLRIS 4 in Bonn und Osnabrück meldet alle zwei Stunden einzelne Objekte als gelöscht und nimmt das im nächsten
Durchlauf still zurück, mit altem ``modified``. Sofort übernommen fehlte jedes davon bis zum nächsten Vollabgleich.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from src.client.source_options import TOMBSTONE_WINDOW_RESERVE, SourceFetchOptions
from src.sync.orchestrator import modified_since_for
from tests.test_quellenanlage import BASE, _client, _ohne_pause  # noqa: F401 - autouse-Fixture

LISTE = f"{BASE}/body/1/agendaItem"
REIFE = timedelta(hours=4)


def top(nummer: int, alter: timedelta | None, *, geloescht: bool = True, zone: bool = True) -> dict[str, Any]:
    eintrag: dict[str, Any] = {"id": f"{BASE}/agendaItem/{nummer}", "deleted": geloescht}
    if alter is not None:
        zeitpunkt = datetime.now(UTC) - alter
        eintrag["modified"] = (zeitpunkt if zone else zeitpunkt.replace(tzinfo=None)).isoformat(timespec="seconds")
    return eintrag


async def _lesen(eintraege: list[dict[str, Any]], reife: timedelta | None) -> tuple[list[int], int]:
    client = _client(lambda _request: httpx.Response(200, json={"data": eintraege, "links": {}}))
    client.tombstone_delay = reife
    try:
        ids = [int(o["id"].rsplit("/", 1)[1]) async for seite in client.fetch_list(LISTE) for o in seite]
    finally:
        await client._client.aclose()
    return ids, len(client.held_tombstones)


EINTRAEGE = [
    top(1, timedelta(minutes=20)),  # frisch: zurückgehalten
    top(2, timedelta(hours=5)),  # reif
    top(3, None),  # ohne Zeitpunkt: gilt sofort
    top(4, timedelta(days=-400)),  # Zeitpunkt weit in der Zukunft: gilt sofort, reifte sonst nie
    top(5, timedelta(minutes=20), geloescht=False),  # keine Löschmarke
    top(6, timedelta(minutes=20), zone=False),  # ohne Zeitzone
]


async def test_frische_loeschmarken_bleiben_zurueck() -> None:
    assert await _lesen(EINTRAEGE, REIFE) == ([2, 3, 4, 5], 2)


async def test_ohne_reifezeit_gelten_loeschmarken_sofort() -> None:
    assert await _lesen(EINTRAEGE, None) == ([1, 2, 3, 4, 5, 6], 0)


async def test_seite_nur_aus_frischen_loeschmarken_ist_leer() -> None:
    assert await _lesen([top(1, timedelta(minutes=5))], REIFE) == ([], 1)


@pytest.mark.parametrize("wert", [None, 0, -1, 49, "4", 4.5, True])
def test_ungueltige_reifezeit_zaehlt_nicht(wert: Any) -> None:
    options = SourceFetchOptions.from_sync_config({"loeschmarken_reife_stunden": wert})
    assert options.tombstone_delay is None
    assert "tombstone_delay" not in options.client_kwargs()


def test_aenderungsfenster_reicht_ueber_die_reifezeit() -> None:
    options = SourceFetchOptions.from_sync_config({"loeschmarken_reife_stunden": 4})
    assert options.client_kwargs()["tombstone_delay"] == REIFE
    assert options.modified_since_margin() == REIFE + TOMBSTONE_WINDOW_RESERVE
    # Ein größerer eigener Abstand der Quelle gilt weiter
    weiter = SourceFetchOptions.from_sync_config(
        {"loeschmarken_reife_stunden": 4, "modified_since_margin_minutes": 600}
    )
    assert weiter.modified_since_margin() == timedelta(minutes=600)


@pytest.mark.parametrize("abstand_minuten", [15, 60, 240, 600])
def test_echte_loeschung_kommt_bei_jedem_takt_an(abstand_minuten: int) -> None:
    """Zurückgehalten heißt nicht verloren: Ein späterer Lauf fragt den Zeitpunkt der Löschmarke wieder ab."""
    margin = SourceFetchOptions(tombstone_delay=REIFE).modified_since_margin()
    beginn = datetime(2026, 12, 26, 6, tzinfo=UTC)
    for versatz in range(0, abstand_minuten, 5):
        geloescht = beginn + timedelta(minutes=versatz)
        voriger, lauf = beginn, beginn + timedelta(minutes=abstand_minuten)
        while lauf - geloescht < REIFE:
            voriger, lauf = lauf, lauf + timedelta(minutes=abstand_minuten)
        assert modified_since_for(voriger, margin, now=lauf) <= geloescht


@pytest.mark.parametrize(
    ("liste", "parameter", "gezaehlt"),
    [
        (LISTE, {"limit": "500"}, True),
        (LISTE, {"created_since": "2020-01-01T00:00:00+01:00"}, False),
        (f"{LISTE}?created_since=2020-01-01T00:00:00Z", {}, False),
    ],
)
async def test_nur_ungefilterte_listen_werden_gezaehlt(liste: str, parameter: dict[str, str], gezaehlt: bool) -> None:
    client = _client(lambda _request: httpx.Response(200, json={"data": [*EINTRAEGE, "kaputt", {}], "links": {}}))
    client.list_params = parameter
    client.tombstone_delay = REIFE
    try:
        _ = [seite async for seite in client.fetch_list(liste)]
    finally:
        await client._client.aclose()
    assert (liste in client.list_counts) is gezaehlt
