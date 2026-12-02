# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reihenfolge der Dokumente einer Vorlage: Hauptdokument, dann die Anlagen nacheinander (``dokumentreihenfolge``)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from hub.ris.dokumentreihenfolge import anlagennummer, ist_anlage, ordnen, quellreihenfolge

RIS = "https://ris.example.org/file"


def _datei(kennung: str, name: str, file_name: str = "") -> Any:
    return SimpleNamespace(external_id=f"{RIS}/{kennung}", name=name, file_name=file_name)


def _namen(dateien: list[Any]) -> list[str]:
    return [d.name for d in dateien]


def test_hauptdokument_vorn_anlagen_nach_nummer() -> None:
    """Fall aus Münster (V/0444/2026): Die Beschlussvorlage stand hinter ihren Anlagen."""
    vorlage = SimpleNamespace(raw_json={"mainFile": {"id": f"{RIS}/haupt"}})
    dateien = [
        _datei("a10", "V_0444_2026_Anlage_10_Karte"),
        _datei("a1", "V_0444_2026_Anlage_1_Massnahmen"),
        _datei("a2", "V_0444_2026_Anlage_2_Massnahmen"),
        _datei("haupt", "Beschlussvorlage"),
    ]

    assert _namen(ordnen(dateien, vorlage)) == [
        "Beschlussvorlage",
        "V_0444_2026_Anlage_1_Massnahmen",
        "V_0444_2026_Anlage_2_Massnahmen",
        "V_0444_2026_Anlage_10_Karte",
    ]


def test_ohne_hauptdokument_der_quelle_zaehlt_der_name() -> None:
    dateien = [
        _datei("2", "Anlage 2 Lageplan"),
        _datei("1", "Anlage 1 Kostenaufstellung"),
        _datei("v", "Antrag der Fraktion"),
    ]

    assert _namen(ordnen(dateien)) == ["Antrag der Fraktion", "Anlage 1 Kostenaufstellung", "Anlage 2 Lageplan"]
    # Nennt die Quelle ein Hauptdokument, das hier fehlt (etwa zurückgenommen), gilt ebenfalls der Name
    fehlt = SimpleNamespace(raw_json={"mainFile": f"{RIS}/weg"})
    assert _namen(ordnen(dateien, fehlt))[0] == "Antrag der Fraktion"


def test_anlagen_ohne_nummer_in_der_reihenfolge_der_quelle_dann_nach_namen() -> None:
    vorlage = SimpleNamespace(
        raw_json={
            "mainFile": f"{RIS}/haupt",
            "auxiliaryFile": [{"id": f"{RIS}/b"}, f"{RIS}/a"],
        }
    )
    dateien = [
        _datei("z", "Zusatz 10"),
        _datei("y", "Zusatz 9"),
        _datei("a", "Lageplan"),
        _datei("b", "Stellungnahme"),
        _datei("n", "Anlage 1"),
        _datei("haupt", "Mitteilungsvorlage"),
    ]

    assert _namen(ordnen(dateien, vorlage)) == [
        "Mitteilungsvorlage",
        "Anlage 1",
        "Stellungnahme",
        "Lageplan",
        "Zusatz 9",
        "Zusatz 10",
    ]


def test_zurueckgestellte_rohdaten_fragen_nicht_nach() -> None:
    class Vorlage:
        def get_deferred_fields(self) -> set[str]:
            return {"raw_json"}

        @property
        def raw_json(self) -> dict[str, Any]:
            raise AssertionError("Rohdaten nachgeladen")

    assert quellreihenfolge(Vorlage()) == ("", [])
    assert quellreihenfolge(None) == ("", [])


def test_anlage_und_nummer_am_namen() -> None:
    assert ist_anlage(_datei("1", "V_0444_2026_Anlage_1"))
    assert ist_anlage(_datei("1", "Bericht", "Anhang_3.pdf"))
    assert not ist_anlage(_datei("1", "Sanierung der Kläranlage Nord"))
    assert not ist_anlage(_datei("1", "Beschlussvorlage"))
    assert anlagennummer(_datei("1", "Anlage_12_Plan")) == 12
    assert anlagennummer(_datei("1", "Anhang Nr. 3")) == 3
    assert anlagennummer(_datei("1", "Lageplan", "Anlage-4.pdf")) == 4
    assert anlagennummer(_datei("1", "Lageplan")) == float("inf")


def test_keine_anlage_trotz_wort_im_namen() -> None:
    """„Anlage“ als Sache oder Verweis auf Anlagen macht ein Hauptdokument nicht zur Anlage (Prüfung zu #1682)."""
    for name in (
        "PV-Anlage auf dem Rathausdach",
        "Antrag auf Anlage eines Spielplatzes",
        "Beschlussvorlage mit Anlagen",
        "Gesamtdokument (Vorlage und Anlagen)",
        "Windenergie-Anlagen 2. Änderung",
    ):
        assert not ist_anlage(_datei("1", name)), name
    for name in ("Anlage zur Vorlage", "V/0444/2026 Anlage 3", "2. Anhang", "Lageplan (Anlage 2)", "Beilage_Karte"):
        assert ist_anlage(_datei("1", name)), name
    assert anlagennummer(_datei("1", "Anlage_2023-05-12_Protokoll")) == float("inf")
    assert anlagennummer(_datei("1", "Windenergie-Anlagen 2. Änderung")) == float("inf")
    assert anlagennummer(_datei("1", "Anlagen 4-6")) == 4
