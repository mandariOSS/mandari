# SPDX-License-Identifier: AGPL-3.0-or-later
"""Zerlegung in Abschnitte für die Vektorsuche (Issue #1694): Größe, Grenzen, Lage im Quelltext, Prüfsumme."""

from __future__ import annotations

import pytest

from insight_search.vektor import abschnitte


def _text(absaetze: int, saetze: int = 6) -> str:
    satz = "Die Verwaltung prüft den Ausbau des Radwegs entlang der Hauptstraße bis zur Grundschule."
    return "\n\n".join(" ".join(f"{satz} ({a}.{s})" for s in range(saetze)) for a in range(absaetze))


def test_kurzer_text_ist_ein_abschnitt() -> None:
    text = "Sichere Schulwege für den Fahrradverkehr.\nDie Verwaltung wird beauftragt, ein Konzept vorzulegen."

    teile = abschnitte.zerlege(text)

    assert len(teile) == 1
    assert teile[0].nummer == 0
    assert teile[0].text == (
        "Sichere Schulwege für den Fahrradverkehr. Die Verwaltung wird beauftragt, ein Konzept vorzulegen."
    )


def test_langer_text_ganz_in_abschnitten_mit_grenzen_und_ueberlappung() -> None:
    text = _text(30)

    teile = abschnitte.zerlege(text)

    assert len(teile) > 10
    assert [t.nummer for t in teile] == list(range(len(teile)))
    assert all(len(t.text) <= abschnitte.HOECHSTENS for t in teile)
    assert all(len(t.text) >= abschnitte.ZIEL // 2 for t in teile[:-1])
    # Lückenlos: Jeder Abschnitt beginnt vor dem Ende des vorigen (Überlappung), der letzte endet am Textende
    for vorher, nachher in zip(teile, teile[1:], strict=False):
        assert nachher.anfang < vorher.ende
        assert nachher.anfang > vorher.anfang
    assert teile[-1].ende == len(text.rstrip())
    assert teile[0].anfang == 0


def test_ohne_obergrenze_wird_der_ganze_text_zerlegt() -> None:
    """Der Text der Texterkennung gehört vollständig in die Vektorsuche (Sven, 02.12.2026)."""
    assert abschnitte.MAX_ABSCHNITTE == 0
    text = _text(400)

    teile = abschnitte.zerlege(text)

    assert teile[-1].ende == len(text)
    assert len(abschnitte.zerlege(text, max_abschnitte=3)) == 3


def test_lage_im_quelltext_ergibt_den_abschnitt() -> None:
    text = "Kopf\x0c\n\nDer Ausbau der Ver-\nkehrsflächen beginnt 2027. " * 80

    for teil in abschnitte.zerlege(text):
        assert abschnitte.bereinige(text[teil.anfang : teil.ende]) == teil.text
        assert "\x0c" not in teil.text
        assert "Verkehrsflächen" in teil.text


@pytest.mark.parametrize(
    ("roh", "sauber"),
    [
        ("Rad-\nweg", "Radweg"),
        ("Rad- und Fußweg", "Rad- und Fußweg"),
        ("Bus-\nLinie", "Bus- Linie"),
        ("eins\x00zwei� drei", "eins zwei drei"),
        ("  viel   \n\n Raum ", "viel Raum"),
    ],
)
def test_bereinigen(roh: str, sauber: str) -> None:
    assert abschnitte.bereinige(roh) == sauber


def test_sehr_langer_satz_wird_an_leerraum_geteilt() -> None:
    text = " ".join(["Wort"] * 2000)

    teile = abschnitte.zerlege(text)

    assert all(len(t.text) <= abschnitte.HOECHSTENS for t in teile)
    assert all(not t.text.startswith(" ") and not t.text.endswith(" ") for t in teile)


def test_leere_und_kurze_texte_ohne_abschnitte() -> None:
    assert abschnitte.zerlege(None) == []
    assert abschnitte.zerlege("") == []
    assert abschnitte.zerlege("Seite 3") == []


def test_einbettungstext_und_pruefsumme() -> None:
    text = abschnitte.einbettungstext("Beschlussvorlage V/0001/2026:\n Titel", "Abschnitt")

    assert text == "Beschlussvorlage V/0001/2026: Titel\n\nAbschnitt"
    assert abschnitte.einbettungstext("", "Abschnitt") == "Abschnitt"
    assert abschnitte.pruefsumme("bge-m3", text) == abschnitte.pruefsumme("bge-m3", text)
    assert abschnitte.pruefsumme("bge-m3", text) != abschnitte.pruefsumme("anderes-modell", text)
    assert len(abschnitte.pruefsumme("bge-m3", text)) == 16
