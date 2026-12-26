# SPDX-License-Identifier: AGPL-3.0-or-later
"""
SessionNet-OParl: HTTP 401 auf ``modified_since`` heißt „keine Treffer“, und Listen nennen Objekte je Verwendung.

Köln und Münster beantworten jede leere Trefferliste mit HTTP 401. Der Ingestor hielt das für einen abgelehnten Filter
und las die ganze Liste, in Köln fast jede Nacht 43.650 Vorlagen; das Abruffenster reichte für den Vollabgleich nie.
Die Gegenprobe mit einem alten Zeitpunkt trennt beides. Die Ortsliste nennt jeden Ort einmal je Sitzung: Volle Seiten
mit demselben Eintrag sind kein Kreis, danach kommen wieder neue Orte.

Antworten aus ``httpx.MockTransport``, keine Abrufe fremder Server.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from src.client import list_tally
from src.client.filter_notes import FilterNotes
from src.client.oparl_client import (
    FILTER_CONTROL_SINCE,
    MODIFIED_SINCE_SUPPORTED,
    MODIFIED_SINCE_UNSUPPORTED,
    REPEATED_PAGES_ERROR,
    ListFetchError,
)
from tests.test_quellenanlage import BASE, _client, _ohne_pause  # noqa: F401 - autouse-Fixture

LISTE = f"{BASE}/body/1/locations"
SEIT = datetime(2026, 12, 25, 3, tzinfo=UTC)


def ort(nummer: int, **felder: Any) -> dict[str, Any]:
    return {"id": f"{BASE}/location/{nummer}", "type": "https://schema.oparl.org/1.1/Location", **felder}


class SessionNet:
    """Liste ``LISTE``: 401 bei leerer Trefferliste, sonst ``bestand`` in Seiten zu ``groesse``."""

    def __init__(self, bestand: list[dict[str, Any]], *, groesse: int = 3, lehnt_filter_ab: bool = False) -> None:
        self.bestand = bestand
        self.groesse = groesse
        self.lehnt_filter_ab = lehnt_filter_ab
        self.anfragen: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.anfragen.append(str(request.url))
        params = request.url.params
        treffer = self.bestand
        if "modified_since" in params:
            if self.lehnt_filter_ab:
                return httpx.Response(401, json={"title": "Unauthorized", "status": 401})
            seit = datetime.fromisoformat(params["modified_since"])
            treffer = [o for o in treffer if datetime.fromisoformat(o["modified"]) >= seit]
        seite = int(params.get("page", "1"))
        daten = treffer[(seite - 1) * self.groesse : seite * self.groesse]
        if not daten:
            return httpx.Response(401, json={"title": "Unauthorized", "status": 401})
        links = {}
        if seite * self.groesse < len(treffer):
            links["next"] = str(request.url.copy_set_param("page", seite + 1))
        return httpx.Response(200, json={"data": daten, "links": links, "pagination": {"currentPage": seite}})


ALT = [ort(n, modified="2020-05-01T10:00:00+02:00") for n in range(1, 8)]


async def _alles(client: Any, **kwargs: Any) -> list[str]:
    return [o["id"] async for seite in client.fetch_list(LISTE, **kwargs) for o in seite]


async def test_401_ohne_treffer_ist_eine_leere_liste() -> None:
    """Eine Gegenprobe, kein Abruf der ganzen Liste, und ein alter Vermerk „filtert nicht“ endet."""
    quelle = SessionNet(ALT)
    notes = FilterNotes()
    notes.note_list(LISTE, "HTTP 401", now=datetime(2026, 12, 20, tzinfo=UTC))
    client = _client(quelle)
    client.filter_notes = notes
    try:
        assert await _alles(client, modified_since=SEIT) == []
    finally:
        await client._client.aclose()

    assert len(quelle.anfragen) == 2
    assert f"modified_since={FILTER_CONTROL_SINCE:%Y-%m-%d}" in quelle.anfragen[1]
    assert LISTE in client.filtered_empty_lists
    assert notes.lists == {}
    assert client.list_counts == {}


async def test_401_auch_in_der_gegenprobe_ist_ein_abgelehnter_filter() -> None:
    """Dann wie bisher: die ganze Liste ohne Filter, mit Vermerk."""
    quelle = SessionNet(ALT, lehnt_filter_ab=True)
    client = _client(quelle)
    try:
        assert len(await _alles(client, modified_since=SEIT)) == len(ALT)
        assert await client.probe_modified_since(LISTE, SEIT) == MODIFIED_SINCE_UNSUPPORTED
    finally:
        await client._client.aclose()

    assert client.filter_notes.lists[LISTE].reason == "HTTP 401"
    assert LISTE not in client.filtered_empty_lists


async def test_pruefung_des_filters_kennt_die_leere_trefferliste() -> None:
    client = _client(SessionNet(ALT))
    try:
        assert await client.probe_modified_since(LISTE, SEIT) == MODIFIED_SINCE_SUPPORTED
    finally:
        await client._client.aclose()


async def test_orte_je_verwendung_sind_kein_kreis() -> None:
    """Wie in Neuss: mehrere volle Seiten mit demselben Ort, danach neue Orte. Gelesen wird bis zum Ende."""
    bestand = [ort(1), ort(2), ort(2), *[ort(2)] * 12, ort(3), ort(4), ort(5), ort(6)]
    client = _client(SessionNet(bestand))
    try:
        ids = await _alles(client)
    finally:
        await client._client.aclose()

    assert set(ids) == {ort(n)["id"] for n in range(1, 7)}
    zaehlung = client.list_counts[LISTE]
    assert (zaehlung.entries, zaehlung.distinct, zaehlung.total) == (len(bestand), 6, None)


async def test_nur_ein_ort_ist_kein_kreis() -> None:
    client = _client(SessionNet([ort(1)] * 14))
    try:
        assert len(await _alles(client)) == 14
    finally:
        await client._client.aclose()
    assert client.list_counts[LISTE].distinct == 1


class Endlos:
    """Beachtet den Seitenparameter nicht: jede Seite trägt ``daten`` und nennt eine weitere."""

    def __init__(self, daten: list[dict[str, Any]]) -> None:
        self.daten = daten
        self.anfragen = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.anfragen += 1
        naechste = str(request.url.copy_set_param("page", self.anfragen + 1))
        return httpx.Response(200, json={"data": self.daten, "links": {"next": naechste}})


@pytest.mark.parametrize(
    ("daten", "anfragen"),
    [
        ([ort(1), ort(1), ort(2)], 3),  # erste Seite mit Wiederholungen, immer wieder dieselbe
        ([ort(1), ort(1), ort(1)], 6),  # ein einziger Ort: Grenze MAX_REPEATED_USE_PAGES
    ],
)
async def test_immer_dieselbe_seite_bleibt_ein_kreis(
    monkeypatch: pytest.MonkeyPatch, daten: list[dict[str, Any]], anfragen: int
) -> None:
    monkeypatch.setattr(list_tally, "MAX_REPEATED_USE_PAGES", 5)
    quelle = Endlos(daten)
    client = _client(quelle)
    try:
        with pytest.raises(ListFetchError) as excinfo:
            await _alles(client)
    finally:
        await client._client.aclose()

    assert excinfo.value.result.error == REPEATED_PAGES_ERROR
    assert quelle.anfragen == anfragen
    assert client.list_counts == {}
