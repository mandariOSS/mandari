# SPDX-License-Identifier: AGPL-3.0-or-later
"""
``setup_elasticsearch`` schließt einen Index nur, wenn sich seine Analyse-Einstellungen ändern (Folge zu #527).

Der Entrypoint ruft den Befehl bei jedem Start der Anwendung auf. Geschlossen lehnt ein Index jedes Schreiben ab
(``index_closed_exception``); mit ``SEARCH_INDEX_SUBSCRIPTION=aktiv`` schreibt das Abonnement ``suchindex`` ständig.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

from insight_search.management.commands.setup_elasticsearch import Command, _als_text, analyse_unveraendert

ANALYSE: dict[str, Any] = {
    "filter": {
        "deutsch_synonyme": {"type": "synonym_graph", "synonyms": ["kita, kindertagesstätte"], "lenient": True},
        "kuerzen": {"type": "truncate", "length": 30},
    },
    "analyzer": {"deutsch": {"type": "custom", "tokenizer": "standard", "filter": ["lowercase", "deutsch_synonyme"]}},
}
KONFIGURATION: dict[str, Any] = {
    "settings": {"number_of_shards": 1, "number_of_replicas": 0, "analysis": ANALYSE},
    "mappings": {"properties": {"name": {"type": "text", "analyzer": "deutsch"}}},
}


def _client(analyse_im_index: Any) -> MagicMock:
    """Elasticsearch, wie ``get_settings`` antwortet: Zahlen und Wahrheitswerte als Text."""
    client = MagicMock()
    client.indices.exists.return_value = True
    client.indices.get_settings.return_value = {
        "papers": {"settings": {"index": {"number_of_shards": "1", "analysis": analyse_im_index}}}
    }
    return client


def test_unveraenderte_analyse_laesst_den_index_offen() -> None:
    client = _client(_als_text(ANALYSE))

    Command()._configure_index(client, "papers", KONFIGURATION)

    client.indices.close.assert_not_called()
    client.indices.open.assert_not_called()
    client.indices.put_settings.assert_called_once_with(index="papers", body={"number_of_replicas": 0})
    client.indices.put_mapping.assert_called_once()


def test_geaenderte_analyse_schliesst_fuer_das_update() -> None:
    alt = _als_text(ANALYSE)
    alt["filter"]["deutsch_synonyme"]["synonyms"] = ["kita, kindergarten"]
    client = _client(alt)

    Command()._configure_index(client, "papers", KONFIGURATION)

    client.indices.close.assert_called_once_with(index="papers")
    client.indices.open.assert_called_once_with(index="papers")
    gesendet = client.indices.put_settings.call_args.kwargs["body"]
    assert gesendet["analysis"] == ANALYSE


def test_ohne_antwort_gilt_die_analyse_als_geaendert() -> None:
    """Wie bisher: Lässt sich der Stand nicht lesen, wird geschlossen und aktualisiert."""
    client = _client(_als_text(ANALYSE))
    client.indices.get_settings.side_effect = RuntimeError("nicht erreichbar")

    assert analyse_unveraendert(client, "papers", ANALYSE) is False

    Command()._configure_index(client, "papers", KONFIGURATION)
    client.indices.close.assert_called_once_with(index="papers")
    client.indices.open.assert_called_once_with(index="papers")


def test_index_ohne_analyse_gilt_als_geaendert() -> None:
    assert analyse_unveraendert(_client({}), "papers", ANALYSE) is False
    assert analyse_unveraendert(_client(_als_text(ANALYSE)), "papers", ANALYSE) is True
