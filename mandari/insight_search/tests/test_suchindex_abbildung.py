# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abbildung 3 der Suchindizes (Issue #940): neue Felder, Komposita im Analyzer, Namen mit Version hinter Aliassen.

- ``index_configs(…, 3)`` hat Zeit, Stand, Gremium, Ort und die Felder für Session-Inhalte, dazu
  ``organization_names.keyword`` für die Gremien-Facette; die Abbildung 2 bleibt, wie sie war.
- Der Filter ``komposita_zerlegung`` (nur im Index-Analyzer ``german_index``) schreibt zu jeder Form eines Kompositums
  aus der eigenen Liste die Grundform und die eigenständigen Teile an dieselbe Stelle. Gesucht wird wie bisher.
- ``belegung`` sagt je Name, welcher Index dahinter liegt; ``setup_elasticsearch`` legt neu (``SEARCH_INDEX_ABBILDUNG=3``)
  ``papers_v3`` mit Alias ``papers`` an und lässt bestehende Indizes in ihrer Abbildung.
"""

from __future__ import annotations

from datetime import datetime
from io import StringIO
from typing import Any

import elasticsearch
import pytest
from django.core.management import call_command

from insight_core.services.search_zusatz import stand_aus
from insight_search import komposita
from insight_search.indices import (
    INDEXES,
    NEUE_FELDER,
    belegung,
    fields_of,
    index_configs,
    meta_setzen,
    parse_physical,
    physical_name,
)
from insight_search.tests.fake_es import FakeElasticsearch


def _felder(version: int, index: str) -> dict[str, Any]:
    return dict(index_configs([], version)[index]["mappings"]["properties"])


# --- Felder ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("index", INDEXES)
def test_neue_felder_nur_in_abbildung_3(index: str) -> None:
    alt, neu = _felder(2, index), _felder(3, index)

    assert NEUE_FELDER[index] <= neu.keys()
    assert not NEUE_FELDER[index] & alt.keys()
    # Was die Abbildung 2 hat, bleibt in der 3 (sonst fänden Abfragen nach der Umstellung weniger)
    assert alt.keys() <= neu.keys()
    assert fields_of(index, 3) - fields_of(index, 2) == NEUE_FELDER[index]


def test_facettenfelder_als_keyword() -> None:
    for index in ("papers", "meetings", "files"):
        felder = _felder(3, index)
        assert felder["organization_names"]["fields"]["keyword"]["type"] == "keyword", index
        assert felder["gremium_ids"]["type"] == "keyword" and felder["orte"]["type"] == "keyword"
    assert _felder(3, "papers")["stand"]["type"] == "keyword"
    assert "fields" not in _felder(2, "papers")["organization_names"]


def test_komposita_nur_im_index_analyzer_der_abbildung_3() -> None:
    neu = index_configs([], 3)["papers"]["settings"]["analysis"]
    alt = index_configs([], 2)["papers"]["settings"]["analysis"]

    assert neu["analyzer"]["german_index"]["filter"][:2] == ["lowercase", "komposita_zerlegung"]
    assert neu["filter"]["komposita_zerlegung"]["synonyms"] == list(komposita.zerlegungsregeln())
    # Die Suche gibt german_custom ausdrücklich an: Er zerlegt nie, sonst suchte „Straßenbeleuchtung“ auch „Straße“
    assert neu["analyzer"]["german_custom"] == alt["analyzer"]["german_custom"]
    assert neu["analyzer"]["german_search"] == alt["analyzer"]["german_search"]
    assert "komposita_zerlegung" not in alt["filter"] and "german_index" not in alt["analyzer"]


@pytest.mark.parametrize("index", INDEXES)
def test_textfelder_zerlegen_beim_indexieren_und_suchen_wie_bisher(index: str) -> None:
    alt, neu = _felder(2, index), _felder(3, index)

    for name, feld in alt.items():
        if feld.get("analyzer") == "german_custom":
            assert neu[name]["analyzer"] == "german_index", name
            assert neu[name]["search_analyzer"] == feld.get("search_analyzer", "german_custom"), name
    assert not any(feld.get("analyzer") == "german_index" for feld in alt.values())


def test_namen_mit_version() -> None:
    assert physical_name("papers", 3) == "papers_v3"
    assert parse_physical("papers_v3") == ("papers", 3)
    assert parse_physical("papers") == ("papers", None)
    assert parse_physical("schatten-papers") is None and parse_physical("andere_v3") is None
    with pytest.raises(ValueError):
        physical_name("papers", 7)


# --- Komposita im Analyzer ------------------------------------------------------------------------


def _k(wort: str) -> komposita.Kompositum:
    gefunden = komposita.zum_wort(wort)
    assert gefunden is not None, wort
    return gefunden


def test_flexionsformen_mit_umlaut_und_ss() -> None:
    assert {"spielplatz", "spielplatzes", "spielplätze", "spielplätzen"} <= set(
        komposita.flexionsformen(_k("Spielplatz"))
    )
    assert {"radwege", "radwegen", "radwegs"} <= set(komposita.flexionsformen(_k("Radweg")))
    assert "strassenbahnen" in komposita.flexionsformen(_k("Straßenbahn"))


def test_index_teile_ohne_allgemeine_und_mit_unterteilen() -> None:
    assert komposita.index_teile(_k("Radweg")) == ("rad", "weg")
    assert komposita.index_teile(_k("Lärmschutzwand")) == ("lärmschutz", "wand", "lärm", "schutz")
    # „Platz“ und „Bau“/„Antrag“ stehen in fast jedem Titel: Sie kommen nicht dazu
    assert komposita.index_teile(_k("Spielplatz")) == ("spiel",)
    assert komposita.index_teile(_k("Bauantrag")) == ()


def test_zerlegungsregeln() -> None:
    regeln = komposita.zerlegungsregeln()
    radweg = next(regel for regel in regeln if regel.startswith("radweg,"))

    formen, ziel = radweg.split(" => ")
    assert "radwegen" in formen.split(", ") and ziel == "radweg, rad, weg"
    assert not any(regel.startswith("bauantrag,") for regel in regeln)
    # Jede Form gehört zu genau einem Kompositum
    alle = [form for regel in regeln for form in regel.split(" => ")[0].split(", ")]
    assert len(alle) == len(set(alle))


# --- Stand ----------------------------------------------------------------------------------------


def test_stand_aus_der_letzten_oeffentlichen_beratung_mit_ergebnis() -> None:
    maerz, mai = datetime(2026, 3, 1), datetime(2026, 5, 1)

    assert stand_aus([]) == "offen"
    assert stand_aus([(maerz, False, "", True)]) == "offen"
    assert stand_aus([(maerz, False, "vertagt", True), (mai, False, "einstimmig beschlossen", True)]) == "beschlossen"
    # Abgesagte Sitzungen und nichtöffentliche Punkte zählen nicht
    assert stand_aus([(maerz, False, "abgelehnt", True), (mai, True, "beschlossen", True)]) == "abgelehnt"
    assert stand_aus([(maerz, False, "abgelehnt", True), (mai, False, "beschlossen", False)]) == "abgelehnt"
    # Beratungen ohne Datum nur, wenn keine datierte ein Ergebnis hat
    assert stand_aus([(None, False, "beschlossen", True), (maerz, False, "abgelehnt", True)]) == "abgelehnt"
    assert stand_aus([(maerz, False, "irgendein Freitext", True)]) == "sonstiges"


# --- Belegung und setup_elasticsearch ------------------------------------------------------------


def test_belegung_mit_und_ohne_alias(settings: Any) -> None:
    settings.SEARCH_INDEX_ABBILDUNG = 2
    es = FakeElasticsearch()
    es.indices.create(index="papers", mappings={})
    es.indices.create(index="meetings_v3", mappings={"_meta": {"abbildung": 3}}, aliases={"meetings": {}})

    belegt = belegung(es)

    assert (belegt["papers"].physisch, belegt["papers"].alias, belegt["papers"].abbildung) == ("papers", False, 2)
    assert (belegt["meetings"].physisch, belegt["meetings"].alias, belegt["meetings"].abbildung) == (
        "meetings_v3",
        True,
        3,
    )
    assert belegt["files"].physisch is None and belegt["files"].abbildung == 2


def test_meta_setzen_behaelt_die_uebrigen_und_none_entfernt() -> None:
    es = FakeElasticsearch()
    es.indices.create(index="papers_v3", mappings={"_meta": {"abbildung": 3, "aufbau": "laeuft"}})

    meta_setzen(es, "papers_v3", aufbau="fertig", stand=12)
    meta_setzen(es, "papers_v3", stand=None)

    assert es.indizes["papers_v3"].mappings["_meta"] == {"abbildung": 3, "aufbau": "fertig"}


@pytest.fixture
def es(monkeypatch: pytest.MonkeyPatch) -> FakeElasticsearch:
    fake = FakeElasticsearch()
    monkeypatch.setattr(elasticsearch, "Elasticsearch", lambda *_a, **_k: fake)
    return fake


def _einrichten() -> None:
    call_command("setup_elasticsearch", "--no-synonyms", stdout=StringIO())


def test_neuinstallation_mit_abbildung_3_hinter_alias(settings: Any, es: FakeElasticsearch) -> None:
    settings.SEARCH_INDEX_ABBILDUNG = 3

    _einrichten()
    _einrichten()  # jeder Start der Anwendung

    assert sorted(es.indizes) == sorted(physical_name(index, 3) for index in INDEXES)
    assert es.alias_ziele("papers") == ["papers_v3"] and belegung(es)["papers"].abbildung == 3
    assert "stand" in es.indizes["papers_v3"].mappings["properties"]
    assert es.geschlossen == []  # Analyse unverändert: offen geblieben


def test_reset_legt_den_alias_auch_nach_schreiben_in_der_luecke_an(settings: Any, es: FakeElasticsearch) -> None:
    settings.SEARCH_INDEX_ABBILDUNG = 3
    _einrichten()
    loeschen = es.indices.delete

    def loeschen_dann_schreiben(**kwargs: Any) -> dict[str, Any]:
        ergebnis = loeschen(**kwargs)
        if kwargs["index"] == "papers_v3":
            # Das Abonnement schreibt in der Lücke an den Namen: Elasticsearch legt ``papers`` selbst als Index an
            kopf = {"_index": "papers", "_id": "1", "version": 1, "version_type": "external"}
            es.bulk(operations=[{"index": kopf}, {"id": "1"}])
        return ergebnis

    es.indices.delete = loeschen_dann_schreiben  # type: ignore[method-assign]

    call_command("setup_elasticsearch", "--no-synonyms", "--reset", "--index", "papers", stdout=StringIO())

    assert es.alias_ziele("papers") == ["papers_v3"] and "papers" not in es.indizes
    assert belegung(es)["papers"].abbildung == 3 and "stand" in es.indizes["papers_v3"].mappings["properties"]


def test_bestehender_index_bleibt_in_seiner_abbildung(settings: Any, es: FakeElasticsearch) -> None:
    settings.SEARCH_INDEX_ABBILDUNG = 3
    es.indices.create(index="papers", mappings=index_configs([], 2)["papers"]["mappings"])

    _einrichten()

    assert "papers" in es.indizes and "papers_v3" not in es.indizes
    assert "stand" not in es.indizes["papers"].mappings["properties"]
    assert es.alias_ziele("meetings") == ["meetings_v3"]
