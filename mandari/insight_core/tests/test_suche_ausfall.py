# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fällt Elasticsearch aus, wartet eine Suche nur einmal darauf und weicht auf die Datenbank aus (#2076, TEST.3.1.7)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from elastic_transport import ConnectionError as ElasticConnectionError
from elastic_transport import ConnectionTimeout, NodeConfig, Transport

from insight_core.services.search_service import ALL_INDEXES, ElasticsearchService
from insight_core.services.search_transport import PAUSE_SEKUNDEN, PROBE_SEKUNDEN, AusfallTransport


class _Dienst:
    """Elasticsearch, wie es der Transport erlebt: ``verhalten`` entscheidet je Anfrage."""

    def __init__(self) -> None:
        self.verhalten: Callable[[str, str], None] = lambda methode, ziel: None
        self.anfragen: list[tuple[str, str]] = []
        self.uhr = 1000.0

    def antworten(self, methode: str, ziel: str, **werte: Any) -> str:
        self.anfragen.append((methode, ziel))
        if (methode, ziel) == ("HEAD", "/"):
            assert werte == {"request_timeout": PROBE_SEKUNDEN, "max_retries": 0}, "die Probe wartet nur kurz"
        self.verhalten(methode, ziel)
        return "Antwort"


@pytest.fixture
def dienst(monkeypatch: pytest.MonkeyPatch) -> _Dienst:
    dienst = _Dienst()
    monkeypatch.setattr(
        Transport, "perform_request", lambda _, methode, ziel, **werte: dienst.antworten(methode, ziel, **werte)
    )
    monkeypatch.setattr("insight_core.services.search_transport.monotonic", lambda: dienst.uhr)
    return dienst


@pytest.fixture
def transport(dienst: _Dienst) -> AusfallTransport:
    return AusfallTransport([NodeConfig("http", "suche.invalid", 9200)])


def _haengt(methode: str, ziel: str) -> None:
    raise ConnectionTimeout("Connection timed out")


def _weg(methode: str, ziel: str) -> None:
    raise ElasticConnectionError("Connection refused")


@pytest.mark.parametrize("ausfall", [_haengt, _weg])
def test_nach_dem_ersten_fehler_wartet_niemand_mehr(
    transport: AusfallTransport, dienst: _Dienst, ausfall: Callable[[str, str], None]
) -> None:
    dienst.verhalten = ausfall
    with pytest.raises((ConnectionTimeout, ElasticConnectionError)):
        transport.perform_request("POST", "/papers/_count")
    bis_dahin = len(dienst.anfragen)
    for index in ALL_INDEXES:
        with pytest.raises(ElasticConnectionError):
            transport.perform_request("HEAD", f"/{index}")
    assert len(dienst.anfragen) == bis_dahin, "in der Pause geht keine Anfrage hinaus"


def test_nach_der_pause_entscheidet_eine_kurze_probe(transport: AusfallTransport, dienst: _Dienst) -> None:
    dienst.verhalten = _haengt
    with pytest.raises(ConnectionTimeout):
        transport.perform_request("GET", "/a")

    dienst.uhr += PAUSE_SEKUNDEN + 0.1
    dienst.anfragen.clear()
    with pytest.raises(ConnectionTimeout):
        transport.perform_request("GET", "/b")
    assert dienst.anfragen == [("HEAD", "/")], "hängt der Dienst noch, kostet das eine Sekunde statt zehn"

    dienst.uhr += PAUSE_SEKUNDEN + 0.1
    dienst.verhalten = lambda methode, ziel: None
    dienst.anfragen.clear()
    transport.perform_request("GET", "/c")
    transport.perform_request("GET", "/d")
    assert dienst.anfragen == [("HEAD", "/"), ("GET", "/c"), ("GET", "/d")], "danach ohne Probe"


def test_eine_langsame_suche_ist_kein_ausfall(transport: AusfallTransport, dienst: _Dienst) -> None:
    """Sonst schickte eine einzelne schwere Anfrage alle anderen auf die Suche in der Datenbank."""

    def nur_die_suche_dauert(methode: str, ziel: str) -> None:
        if ziel.endswith("/_search"):
            _haengt(methode, ziel)

    dienst.verhalten = nur_die_suche_dauert
    with pytest.raises(ConnectionTimeout):
        transport.perform_request("POST", "/papers/_search")
    transport.perform_request("HEAD", "/papers")
    assert dienst.anfragen[-1] == ("HEAD", "/papers")


def test_die_suche_benutzt_diese_verbindung(dienst: _Dienst) -> None:
    suche = ElasticsearchService()
    assert isinstance(suche.client.transport, AusfallTransport)
    dienst.verhalten = _haengt
    with pytest.raises(RuntimeError, match="nicht erreichbar"):
        suche.rank_hits("Haushalt")
    assert len(dienst.anfragen) == 2, "eine Anfrage und eine Probe statt je Index ein Zeitlimit"
