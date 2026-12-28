# SPDX-License-Identifier: AGPL-3.0-or-later
"""
SessionNet-OParl: HTTP 401 oder 404 auf ``modified_since`` heißt „keine Treffer“, Folgeseiten nennen den Filter mit
rohem ``+``, und Listen nennen Objekte je Verwendung.

Köln und Münster beantworten jede leere Trefferliste mit HTTP 401. Der Ingestor hielt das für einen abgelehnten Filter
und las die ganze Liste, in Köln fast jede Nacht 43.650 Vorlagen; das Abruffenster reichte für den Vollabgleich nie.
Die Gegenprobe mit einem alten Zeitpunkt trennt beides. ITK Rheinland (Neuss, Düsseldorf und weitere) antwortet
stattdessen mit HTTP 404 und nennt in ``links.next`` die Zeitzone unkodiert. Die Ortsliste nennt jeden Ort einmal je
Sitzung: Volle Seiten mit demselben Eintrag sind kein Kreis, danach kommen wieder neue Orte.

Antworten aus ``httpx.MockTransport``, keine Abrufe fremder Server.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

import httpx
import pytest

from src.client import list_tally
from src.client.filter_notes import FilterNotes
from src.client.oparl_client import (
    FILTER_CONTROL_SINCE,
    MODIFIED_SINCE_INCONCLUSIVE,
    MODIFIED_SINCE_SUPPORTED,
    MODIFIED_SINCE_UNSUPPORTED,
    REPEATED_PAGES_ERROR,
    ListFetchError,
    ListMissingError,
    encode_filter_offset,
)
from tests.test_aenderungsfenster import (  # noqa: F401 - _ohne_nebenlaeufe: autouse-Fixture
    Quelle,
    Speicher,
    _kommune,
    _ohne_nebenlaeufe,
)
from tests.test_quellenanlage import BASE, _client, _ohne_pause  # noqa: F401 - autouse-Fixture
from tests.test_sdnet_leere_liste import _lauf, _mitgliedschaften

LISTE = f"{BASE}/body/1/locations"
SEIT = datetime(2026, 12, 25, 3, tzinfo=UTC)


def ort(nummer: int, **felder: Any) -> dict[str, Any]:
    return {"id": f"{BASE}/location/{nummer}", "type": "https://schema.oparl.org/1.1/Location", **felder}


class SessionNet:
    """
    Liste ``LISTE``: ``leer`` (401 oder 404) bei leerer Trefferliste, sonst ``bestand`` in Seiten zu ``groesse``.

    ``rohes_plus``: ``links.next`` nennt die Zeitzone unkodiert. Einen unlesbaren Zeitpunkt lässt der Server weg.
    """

    def __init__(
        self,
        bestand: list[dict[str, Any]],
        *,
        groesse: int = 3,
        lehnt_filter_ab: bool = False,
        leer: int = 401,
        rohes_plus: bool = False,
    ) -> None:
        self.bestand = bestand
        self.leer = leer
        self.rohes_plus = rohes_plus
        self.groesse = groesse
        self.lehnt_filter_ab = lehnt_filter_ab
        self.anfragen: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.anfragen.append(str(request.url))
        params = request.url.params
        treffer = self.bestand
        if "modified_since" in params:
            if self.lehnt_filter_ab:
                return self._leer()
            try:
                seit = datetime.fromisoformat(params["modified_since"])
            except ValueError:
                params = params.remove("modified_since")
            else:
                treffer = [o for o in treffer if datetime.fromisoformat(o["modified"]) >= seit]
        seite = int(params.get("page", "1"))
        daten = treffer[(seite - 1) * self.groesse : seite * self.groesse]
        if not daten:
            return self._leer()
        links = {}
        if seite * self.groesse < len(treffer):
            weiter = f"{LISTE}?page={seite + 1}"
            if "modified_since" in params:
                stempel = params["modified_since"]
                weiter += f"&modified_since={stempel if self.rohes_plus else quote(stempel)}"
            links["next"] = weiter
        return httpx.Response(200, json={"data": daten, "links": links, "pagination": {"currentPage": seite}})

    def _leer(self) -> httpx.Response:
        titel = {401: "Unauthorized", 404: "Not Found"}[self.leer]
        return httpx.Response(self.leer, json={"title": titel, "status": self.leer})


ALT = [ort(n, modified="2020-05-01T10:00:00+02:00") for n in range(1, 8)]


async def _alles(client: Any, **kwargs: Any) -> list[str]:
    return [o["id"] async for seite in client.fetch_list(LISTE, **kwargs) for o in seite]


@pytest.mark.parametrize(("leer", "vermerk"), [(401, "HTTP 401"), (404, "HTTP 404 nur mit Filter")])
async def test_ohne_treffer_ist_eine_leere_liste(leer: int, vermerk: str) -> None:
    """Eine Gegenprobe, kein Abruf der ganzen Liste, und ein alter Vermerk „filtert nicht“ endet."""
    quelle = SessionNet(ALT, leer=leer)
    notes = FilterNotes()
    notes.note_list(LISTE, vermerk, now=datetime(2026, 12, 20, tzinfo=UTC))
    client = _client(quelle)
    client.filter_notes = notes
    try:
        assert await _alles(client, modified_since=SEIT) == []
    finally:
        await client._client.aclose()

    assert len(quelle.anfragen) == 2
    assert f"modified_since={FILTER_CONTROL_SINCE:%Y-%m-%d}" in quelle.anfragen[1]
    assert LISTE not in client.filtered_empty_lists  # Die Gegenprobe hat die Liste nachgewiesen
    assert notes.lists == {}
    assert client.list_counts == {}


@pytest.mark.parametrize(
    ("leer", "vermerk", "pruefung"),
    [
        (401, "HTTP 401", MODIFIED_SINCE_UNSUPPORTED),
        (404, "HTTP 404 nur mit Filter", MODIFIED_SINCE_INCONCLUSIVE),
    ],
)
async def test_absage_auch_in_der_gegenprobe_ist_ein_abgelehnter_filter(leer: int, vermerk: str, pruefung: str) -> None:
    """Dann wie bisher: die ganze Liste ohne Filter, mit Vermerk."""
    quelle = SessionNet(ALT, lehnt_filter_ab=True, leer=leer)
    client = _client(quelle)
    try:
        assert len(await _alles(client, modified_since=SEIT)) == len(ALT)
        assert await client.probe_modified_since(LISTE, SEIT) == pruefung
    finally:
        await client._client.aclose()

    assert client.filter_notes.lists[LISTE].reason == vermerk
    assert LISTE not in client.filtered_empty_lists


class SessionNetKommune(Quelle):
    """Kommune mit allen Listen; eine gefilterte Liste ohne Treffer beantwortet sie mit ``leer``."""

    leer = 401

    def __call__(self, request: httpx.Request) -> httpx.Response:
        antwort = super().__call__(request)
        if antwort.status_code == 200 and "modified_since" in request.url.params and antwort.json().get("data") == []:
            return httpx.Response(self.leer, json={"title": "Not Found", "status": self.leer})
        return antwort


@pytest.mark.parametrize("leer", [401, 404])
async def test_vermerk_liste_fehlt_endet_nach_der_gegenprobe(leer: int) -> None:
    """
    Eine als fehlend vermerkte Liste ist wieder da, hat aber keine aktuellen Änderungen: Die Gegenprobe weist sie nach,
    der Vermerk endet. Bei SD.NET RIM bleibt er (``test_vermerkte_liste_bleibt_bei_keinen_treffern_vermerkt``).
    """
    mitgliedschaften = f"{BASE}/body/1/membership"
    alt = datetime.now(UTC) - timedelta(days=30)
    quelle = SessionNetKommune(geaendert=alt)
    quelle.leer = leer
    quelle.listen["/oparl/body/1/membership"] = _mitgliedschaften(alt)
    speicher = Speicher()
    speicher.begonnen[f"{BASE}/body/1"] = datetime.now(UTC) - timedelta(hours=1)
    speicher.fehlend[mitgliedschaften] = datetime.now(UTC) - timedelta(days=1, minutes=5)

    stats, _ = await _lauf(quelle, speicher, kommune=_kommune(membership=mitgliedschaften))

    assert stats["incomplete"] == [] and stats["errors"] == []
    assert speicher.fehlend == {}


async def test_404_ohne_problem_details_kostet_keine_gegenprobe() -> None:
    """Unbekannte Adresse (Text statt JSON): gleich ohne Filter nachfragen, wie bisher."""
    anfragen: list[httpx.URL] = []

    def quelle(request: httpx.Request) -> httpx.Response:
        anfragen.append(request.url)
        return httpx.Response(404, text="Status code page, status code: 404")

    client = _client(quelle)
    try:
        with pytest.raises(ListMissingError):
            await _alles(client, modified_since=SEIT, report_missing=True)
    finally:
        await client._client.aclose()

    assert ["modified_since" in a.params for a in anfragen] == [True, False]


async def test_404_auch_ohne_filter_bleibt_eine_fehlende_liste() -> None:
    """Die Gegenprobe macht aus einer Liste, die es nicht gibt, keine leere."""
    client = _client(SessionNet([], leer=404))
    try:
        with pytest.raises(ListMissingError):
            await _alles(client, modified_since=SEIT, report_missing=True)
    finally:
        await client._client.aclose()

    assert LISTE not in client.filtered_empty_lists


@pytest.mark.parametrize("leer", [401, 404])
async def test_pruefung_des_filters_kennt_die_leere_trefferliste(leer: int) -> None:
    client = _client(SessionNet(ALT, leer=leer))
    try:
        assert await client.probe_modified_since(LISTE, SEIT) == MODIFIED_SINCE_SUPPORTED
    finally:
        await client._client.aclose()


@pytest.mark.parametrize("zeitscheibe", [False, True])
async def test_folgeseiten_mit_rohem_plus_behalten_den_filter(zeitscheibe: bool) -> None:
    """Wie bei ITK Rheinland: Wörtlich angefragt fehlte der Filter ab der nächsten Seite, und die ganze Liste käme."""
    neu = [ort(n, modified="2026-12-26T10:00:00+01:00") for n in range(101, 109)]
    quelle = SessionNet([*neu, *ALT], rohes_plus=True)
    client = _client(quelle)
    try:
        ids = await _alles(client, modified_since=SEIT, strict_filter=zeitscheibe)
    finally:
        await client._client.aclose()

    assert ids == [o["id"] for o in neu]
    assert len(quelle.anfragen) == 3
    assert all("%2B00:00" in a or "%2B00%3A00" in a for a in quelle.anfragen)


async def test_fortsetzung_mit_rohem_plus_behaelt_den_filter() -> None:
    """Auch eine vorgegebene Folgeseite (Stand eines abgebrochenen Laufs) kann die Zeitzone unkodiert nennen."""
    neu = [ort(n, modified="2026-12-26T10:00:00+01:00") for n in range(101, 109)]
    client = _client(SessionNet([*neu, *ALT], rohes_plus=True))
    try:
        ids = await _alles(client, next_page=f"{LISTE}?page=2&modified_since={SEIT.isoformat()}")
    finally:
        await client._client.aclose()

    assert ids == [o["id"] for o in neu[3:]]


@pytest.mark.parametrize(
    ("adresse", "erwartet"),
    [
        ("?page=2&modified_since=2026-10-01T00:00:00+00:00", "?page=2&modified_since=2026-10-01T00:00:00%2B00:00"),
        (
            "?modified_until=2026-10-01T00%3A00%3A00+02%3A00&page=2",
            "?modified_until=2026-10-01T00%3A00%3A00%2B02%3A00&page=2",
        ),
        ("?created_since=2026-10-01T00:00:00+0200", "?created_since=2026-10-01T00:00:00%2B0200"),
        # Schon kodiert, ohne Zeitzone, Leerzeichen zwischen Datum und Uhrzeit, andere Parameter: unverändert
        ("?modified_since=2026-10-01T00%3A00%3A00%2B00%3A00", None),
        ("?modified_since=2026-10-01T00:00:00Z", None),
        ("?modified_since=2026-10-01+00:00:00Z", None),
        ("?q=Rat+und+Haus&zeit=12+00:00", None),
        ("", None),
    ],
)
def test_nur_die_zeitzone_im_filter_wird_kodiert(adresse: str, erwartet: str | None) -> None:
    assert encode_filter_offset(LISTE + adresse) == LISTE + (adresse if erwartet is None else erwartet)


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
