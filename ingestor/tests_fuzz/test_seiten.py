# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Webseiten fremder Ratsinformationssysteme mit Zufallsdaten (Issue #2076).

Eine Seite kommt ungeprüft aus dem Netz. Ein Leser darf darin nichts finden, er darf aber nie mit einer Ausnahme enden:
Der Abruf einer Quelle bräche sonst an einer einzigen Seite ab. Das Ergebnis muss sich als JSON speichern lassen.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from zufallsdaten import adressen, veraenderter_text

from src.probe.ris_probe import allris3_base_url, fingerprint
from src.scrapers import allris3, allris4, sessionnet

VORLAGEN = Path(__file__).resolve().parents[1] / "tests" / "fixtures"

BAUSTEINE = (
    "<table>",
    "</table>",
    "<tr><td>",
    "</td></tr>",
    "<a href='si0057.php?__ksinr=²'>",
    "<a href='to010.asp?SILFDNR=٣&'>",
    "<a href='vo0050.php?__kvonr=" + "9" * 400 + "'>",
    "<a href='http://[::1'>",
    "<a href>",
    "<a class>",
    "<!--",
    "-->",
    "<![CDATA[",
    "<script>",
    "<style>",
    "<title></title>",
    "&#xD800;",
    "&#99999999;",
    "<div>" * 300,
    "<br>" * 300,
)


def _seiten(*ordner: str) -> list[str]:
    seiten = [
        allris3.decode_page(datei.read_bytes())
        for name in ordner
        for datei in sorted((VORLAGEN / name).rglob("*.html"))
    ]
    assert seiten, f"Keine Vorlagen in {ordner}"
    return seiten


def _speicherbar(wert: Any) -> str:
    """Ergebnis eines Lesers als JSON, so wie es in ``raw_json`` steht."""

    def einfach(objekt: Any) -> Any:
        if dataclasses.is_dataclass(objekt) and not isinstance(objekt, type):
            return dataclasses.asdict(objekt)
        if isinstance(objekt, (date, datetime)):
            return objekt.isoformat()
        if isinstance(objekt, (set, frozenset)):
            return sorted(objekt)
        raise TypeError(type(objekt).__name__)

    return json.dumps(wert, default=einfach)


SESSIONNET: list[Callable[[str], Any]] = [
    sessionnet.is_sessionnet_page,
    sessionnet.sessionnet_error_code,
    sessionnet.is_calendar_page,
    sessionnet.parse_calendar,
    sessionnet.parse_meeting_info,
    sessionnet.parse_meeting_agenda,
    sessionnet.parse_paper,
    sessionnet.parse_organizations,
    sessionnet.parse_members,
    sessionnet.parse_mandanten,
    sessionnet.parse_calendar_mandanten,
    sessionnet.parse_legislative_terms,
]

ALLRIS3: list[Callable[[str], Any]] = [
    allris3.page_kind,
    allris3.is_not_public,
    allris3.calendar_month,
    allris3.is_calendar_page,
    allris3.parse_meeting,
    allris3.parse_agenda_item,
    allris3.parse_paper,
    allris3.parse_paper_list,
    allris3.parse_factions,
    allris3.parse_members,
    allris3.html_to_text,
    allris3.paper_texts,
]


@pytest.mark.parametrize("leser", SESSIONNET, ids=lambda leser: leser.__name__)
@given(html=veraenderter_text(_seiten("scrapers/sessionnet", "ris"), BAUSTEINE))
def test_sessionnet(leser: Callable[[str], Any], html: str) -> None:
    _speicherbar(leser(html))


@given(html=veraenderter_text(_seiten("scrapers/sessionnet"), BAUSTEINE))
def test_sessionnet_kennungen(html: str) -> None:
    zeilen = sessionnet.parse_meeting_agenda(html).rows
    assert len(set(sessionnet.agenda_item_keys(zeilen))) == len(zeilen)
    mitglieder = sessionnet.parse_members(html)
    assert len(set(sessionnet.membership_keys(mitglieder))) == len(mitglieder)


@pytest.mark.parametrize("leser", ALLRIS3, ids=lambda leser: leser.__name__)
@given(html=veraenderter_text(_seiten("scrapers/allris3"), BAUSTEINE))
def test_allris3(leser: Callable[[str], Any], html: str) -> None:
    _speicherbar(leser(html))


@given(
    html=veraenderter_text(_seiten("scrapers/allris3"), BAUSTEINE),
    jahr=st.integers(1990, 2100),
    monat=st.integers(1, 12),
)
def test_allris3_kalender(html: str, jahr: int, monat: int) -> None:
    _speicherbar(allris3.parse_calendar(html, jahr, monat))


@given(roh=st.binary(max_size=400))
def test_allris3_zeichensatz(roh: bytes) -> None:
    allris3.decode_page(roh).encode("utf-8")


@pytest.mark.parametrize("leser", [allris4.parse_agenda_item_page, allris4.parse_paper_page], ids=lambda f: f.__name__)
@given(html=veraenderter_text(_seiten("ris"), BAUSTEINE))
def test_allris4(leser: Callable[[str], Any], html: str) -> None:
    _speicherbar(leser(html))


@given(html=veraenderter_text(_seiten("ris"), BAUSTEINE), adresse=adressen())
def test_erkennung_des_herstellers(html: str, adresse: str) -> None:
    assert isinstance(fingerprint(html, adresse), str)
    assert isinstance(allris3_base_url(adresse, html), str)
