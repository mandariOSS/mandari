# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fällt Elasticsearch aus, weicht die Suche sofort auf die Datenbank aus (Issue #2076, TEST.3.1.7)."""

from __future__ import annotations

from typing import Any

import pytest
from elasticsearch.exceptions import ConnectionError as ElasticConnectionError
from elasticsearch.exceptions import ConnectionTimeout

from insight_core.services.search_service import ALL_INDEXES, ElasticsearchService


class _Indizes:
    def __init__(self, fehler: Exception | None) -> None:
        self.fehler = fehler
        self.anfragen = 0

    def exists(self, index: str) -> bool:
        self.anfragen += 1
        if self.fehler is not None:
            raise self.fehler
        return True


class _Client:
    def __init__(self, fehler: Exception | None, suche: Exception | None = None) -> None:
        self.indices = _Indizes(fehler)
        self.suche = suche

    def search(self, **_: Any) -> dict[str, Any]:
        if self.suche is not None:
            raise self.suche
        return {"hits": {"hits": [], "total": {"value": 0}, "max_score": None}}

    def count(self, **_: Any) -> dict[str, int]:
        return {"count": 0}


def _dienst(client: _Client) -> ElasticsearchService:
    dienst = ElasticsearchService.__new__(ElasticsearchService)
    dienst.client = client  # type: ignore[assignment]
    return dienst


@pytest.mark.parametrize("fehler", [ElasticConnectionError("weg"), ConnectionTimeout("hängt")])
def test_ein_verbindungsfehler_beendet_die_suche(fehler: Exception) -> None:
    client = _Client(fehler)
    dienst = _dienst(client)
    with pytest.raises(RuntimeError, match="nicht erreichbar"):
        dienst.rank_hits("Haushalt")
    assert client.indices.anfragen == 1, f"sonst wartete die Suche bei allen {len(ALL_INDEXES)} Indexen"
    with pytest.raises(RuntimeError, match="nicht erreichbar"):
        dienst.rank_hits("Haushalt")
    assert client.indices.anfragen == 1, "in der Pause fragt der Prozess nicht noch einmal"


def test_nach_der_pause_wird_wieder_gefragt() -> None:
    client = _Client(ElasticConnectionError("weg"))
    dienst = _dienst(client)
    with pytest.raises(RuntimeError):
        dienst.rank_hits("Haushalt")
    client.indices.fehler = None
    dienst._pause_bis = 0.0
    assert dienst.rank_hits("Haushalt").errors == 0


def test_eine_langsame_suche_ist_kein_ausfall() -> None:
    """Sonst schickte eine einzelne schwere Anfrage alle anderen auf die Datenbanksuche."""
    client = _Client(None, suche=ConnectionTimeout("diese eine Abfrage dauert"))
    dienst = _dienst(client)
    with pytest.raises(RuntimeError):
        dienst.rank_hits("Haushalt", ranking="v1")
    assert client.indices.anfragen == len(ALL_INDEXES)
    assert dienst._ausgefallen() is False
