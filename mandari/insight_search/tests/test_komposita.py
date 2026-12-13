# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Komposita der Suche (Issue #940): gepflegte Liste und Lesarten zur Suchzeit. Ab der Abbildung 3 zerlegt zusätzlich
der Analyzer beim Indexieren (``test_suchindex_abbildung``); die Suche selbst zerlegt nie.

- ``komposita`` findet ein Kompositum zum Wort (auch gebeugt) und zu seinen Teilen (getrennt, mit Bindestrich, mit
  Fugenlaut), Gleichbedeutungen in beide Richtungen.
- ``search_ranking.parse`` hängt die Lesarten mit geringerem Gewicht an; die Eingabe selbst bleibt die erste Lesart mit
  vollem Gewicht. Wörter ohne Eintrag bleiben unverändert.
"""

from __future__ import annotations

import pytest

from insight_core.services import search_ranking
from insight_core.services.search_ranking import Alternative, parse
from insight_search import komposita


def test_liste_ohne_doppelte_und_ohne_leere_teile() -> None:
    woerter = [komposita.falte(k.wort) for k in komposita.KOMPOSITA]

    assert len(woerter) == len(set(woerter))
    assert all(len(k.teile) >= 2 and all(k.teile) for k in komposita.KOMPOSITA)
    # Die Teile ergeben zusammen (mit Fugenlaut) das Wort: sonst fände „Rad weg“ nicht „radweg“
    for k in komposita.KOMPOSITA:
        assert komposita.zu_teilen(k.teile) is k, k.wort


@pytest.mark.parametrize(
    ("eingabe", "wort"),
    [
        ("Radweg", "radweg"),
        ("Radwege", "radweg"),
        ("Spielplätze", "spielplatz"),
        ("Haushaltssatzungen", "haushaltssatzung"),
        ("Bebauungs-Plan", "bebauungsplan"),
    ],
)
def test_zum_wort_auch_gebeugt(eingabe: str, wort: str) -> None:
    gefunden = komposita.zum_wort(eingabe)

    assert gefunden is not None and gefunden.wort == wort


@pytest.mark.parametrize(
    ("woerter", "wort"),
    [
        (["Rad", "weg"], "radweg"),
        (["rad", "wege"], "radweg"),
        (["Haushalts", "Satzung"], "haushaltssatzung"),
        (["Haushalt", "Satzung"], "haushaltssatzung"),
        (["Lärm", "Schutz"], "lärmschutz"),
    ],
)
def test_zu_teilen_getrennt_und_mit_fugenlaut(woerter: list[str], wort: str) -> None:
    gefunden = komposita.zu_teilen(woerter)

    assert gefunden is not None and gefunden.wort == wort


def test_keine_treffer_fuer_allgemeine_woerter() -> None:
    assert komposita.zum_wort("Schule") is None
    assert komposita.zu_teilen(["Schule", "Mitte"]) is None
    assert komposita.zu_teilen(["Rad"]) is None


def test_gleichbedeutungen_in_beide_richtungen() -> None:
    gleich = komposita.gleichbedeutungen()

    assert "kreisverkehr" in gleich["kreisel"]
    assert "kreisel" in gleich["kreisverkehr"]
    assert "b-plan" in gleich["bebauungsplan"]
    # Wendungen aus mehreren Wörtern nur in eine Richtung (als Phrase)
    assert "rad- und gehweg" in gleich["radweg"]


def _lesarten(eingabe: str) -> list[tuple[str, str, str, str, float]]:
    return [(a.text, a.phrase, a.prefix, a.titel, a.boost) for a in parse(eingabe).alternatives]


def test_radweg_wortanfang_titelteile_und_gleichbedeutungen() -> None:
    lesarten = _lesarten("Radweg")

    assert lesarten[0] == ("radweg", "", "", "", 1.0)
    assert ("", "", "radweg", "", search_ranking.PRAEFIX_BOOST) in lesarten
    assert ("", "", "", "rad weg", search_ranking.TITEL_TEILE_BOOST) in lesarten
    assert ("fahrradweg", "", "", "", search_ranking.GLEICH_BOOST) in lesarten
    assert all(boost < 1.0 for *_rest, boost in lesarten[1:])


@pytest.mark.parametrize("eingabe", ["Rad weg", "Rad-Weg"])
def test_getrennt_eingegeben_zaehlt_auch_zusammengeschrieben(eingabe: str) -> None:
    lesarten = _lesarten(eingabe)

    # Die Straßenregel legt „weg“ als Grundwort beiseite; das Kompositum kommt trotzdem dazu
    assert lesarten[0] == ("rad", "", "", "", 1.0)
    assert ("radweg", "", "", "", search_ranking.KOMPOSITUM_BOOST) in lesarten
    assert ("", "", "radweg", "", search_ranking.PRAEFIX_BOOST) in lesarten


def test_haushalts_satzung_mit_fugenlaut() -> None:
    lesarten = _lesarten("Haushalts Satzung")

    assert lesarten[0] == ("haushalts satzung", "", "", "", 1.0)
    assert ("haushaltssatzung", "", "", "", search_ranking.KOMPOSITUM_BOOST) in lesarten


def test_weitere_woerter_bleiben_pflicht() -> None:
    lesarten = _lesarten("Rad wege Hiltrup")

    assert ("radweg hiltrup", "", "", "", search_ranking.KOMPOSITUM_BOOST) in lesarten
    assert ("hiltrup", "", "radweg", "", search_ranking.PRAEFIX_BOOST) in lesarten


def test_ohne_eintrag_unveraendert() -> None:
    assert parse("Schule").alternatives == [Alternative("schule")]


def test_klauseln_fuer_wortanfang_und_titel() -> None:
    praefix = search_ranking._alternative_clause(Alternative("", prefix="radweg", boost=0.5), "papers")
    titel = search_ranking._alternative_clause(Alternative("", titel="rad weg", boost=0.3), "papers")

    assert praefix is not None and titel is not None
    teil = praefix["bool"]["must"][0]["multi_match"]
    assert (teil["type"], teil["query"], teil["max_expansions"]) == ("phrase_prefix", "radweg", 50)
    # Ohne Gremiennamen: „Jugendhilfe“ träfe sonst jeden Vorgang des Jugendhilfeausschusses
    assert teil["fields"] == ["name^3", "file_contents_preview"]
    titel_teil = titel["bool"]["must"][0]["multi_match"]
    assert titel_teil["fields"] == ["name"] and titel_teil["operator"] == "and"
    # Personen und Gremien haben keine Titelfelder: Die Lesart entfällt dort
    assert search_ranking._alternative_clause(Alternative("", titel="rad weg"), "persons") is None


def test_keine_titelteile_bei_allgemeinen_teilen() -> None:
    bauantrag = komposita.zum_wort("Bauantrag")

    assert bauantrag is not None and not komposita.mit_titelteilen(bauantrag)
    assert all(not titel for _t, _p, _w, titel, _b in _lesarten("Bauantrag"))


def test_zusammengeschriebene_form_auch_bei_vielen_woertern() -> None:
    lesarten = parse("radweg gehweg kreisverkehr parkplatz rad weg").alternatives

    assert len(lesarten) <= search_ranking.MAX_ALTERNATIVES
    assert any(a.boost == search_ranking.KOMPOSITUM_BOOST for a in lesarten)
