# SPDX-License-Identifier: AGPL-3.0-or-later
"""Suchkern der eigenen Inhalte (Issue #1698): Normalisierung, Gewichtung, Bedeutung, Ausschnitte – ohne Datenbank."""

from __future__ import annotations

import math

import pytest

from apps.work.suche import kern


def test_falten_umlaute_und_umschrift() -> None:
    assert kern.falten("Bürger") == kern.falten("Buerger") == "burger"
    assert kern.falten("Straße") == "strasse"
    assert kern.falten("Bauer") == "bauer"  # „ue“ nach Vokal bleibt
    assert kern.falten("Quelle") == "quelle"  # „ue“ nach q bleibt
    assert kern.falten("Café") == "cafe"


@pytest.mark.parametrize(
    ("a", "b"),
    [("Radwege", "Radweg"), ("Schulen", "Schule"), ("Anträge", "Antraege"), ("Kitas", "Kita")],
)
def test_stamm_vereint_formen(a: str, b: str) -> None:
    assert kern.stamm(a) == kern.stamm(b)


def test_spiegel_ohne_fuellwoerter() -> None:
    assert kern.spiegel("Der Antrag und die Anfrage") == f" {kern.stamm('Antrag')} {kern.stamm('Anfrage')} "


def _e(art: str, objekt: str, titel: str, text: str, **kwargs: object) -> tuple[kern.Eintrag, str]:
    return kern.eintrag(art, objekt, titel, text, **kwargs)  # type: ignore[arg-type]


def _bestand(*eintraege: tuple[kern.Eintrag, str]) -> tuple[kern.Bestand, dict[str, str]]:
    """Bestand und die Texte nach Schlüssel (wie die Ablage sie nachlädt)."""
    bestand = kern.Bestand()
    texte = {}
    for e, text in eintraege:
        texte[e.schluessel] = text
        bestand.setzen(e)
    return bestand, texte


def _quelle(texte: dict[str, str]) -> kern.Textquelle:
    return lambda schluessel: {k: texte[k] for k in schluessel if k in texte}


def test_woerter_titel_vor_text_und_alle_begriffe_vorn() -> None:
    bestand, _texte = _bestand(
        _e("aufgabe", "1", "Haushalt prüfen", "Bitte bis Freitag"),
        _e("dokument", "2", "Antrag Radwege", "Sichere Radwege an Schulen bauen"),
        _e("notiz", "3", "", "Radwege sind wichtig"),
        _e("notiz", "4", "", "Schulen brauchen Geld"),
    )
    treffer = [e.objekt for e, _p in bestand.woerter(kern.anfrage("Radweg Schule"))]
    assert treffer[0] == "2"  # beide Begriffe, einer im Titel
    assert set(treffer) == {"2", "3", "4"}


def test_woerter_teilwort_und_wortanfang() -> None:
    bestand, _texte = _bestand(
        _e("notiz", "1", "", "Das Schulradwegekonzept liegt vor"),
        _e("notiz", "2", "", "Radwegeplanung im Norden"),
        _e("notiz", "3", "", "Nichts davon"),
    )
    assert {e.objekt for e, _p in bestand.woerter(kern.anfrage("Radweg"))} == {"1", "2"}


def test_woerter_phrase_ist_pflicht() -> None:
    bestand, texte = _bestand(
        _e("notiz", "1", "", "Der Haushalt der Stadt"),
        _e("notiz", "2", "", "Die Stadt plant den Haushalt"),
    )
    phrase = kern.anfrage('"Haushalt der Stadt"')
    assert [e.objekt for e, _p in bestand.woerter(phrase, texte=_quelle(texte))] == ["1"]
    # Ohne Texte genügt es, dass alle Wörter vorkommen
    assert {e.objekt for e, _p in bestand.woerter(phrase)} == {"1", "2"}
    teile = kern.markieren("Zum Haushalt der Stadt", kern.anfrage('"Haushalt der Stadt"'))
    assert [t for t, m in teile if m] == ["Haushalt der Stadt"]


def test_woerter_unscharf_bei_tippfehler() -> None:
    bestand, _texte = _bestand(_e("notiz", "1", "", "Straßenbeleuchtung in der Altstadt"))
    assert [e.objekt for e, _p in bestand.woerter(kern.anfrage("Strassenbeleuchtnug"))] == ["1"]
    assert bestand.woerter(kern.anfrage("Strassenbeleuchtnug"), unscharf=False) == []


def test_synonyme() -> None:
    synonyme = kern.synonymtabelle({"Drucksache": ["Vorlage"]})
    bestand, _texte = _bestand(_e("notiz", "1", "", "Die Vorlage kommt im Mai"))
    assert bestand.woerter(kern.anfrage("Drucksache")) == []
    assert [e.objekt for e, _p in bestand.woerter(kern.anfrage("Drucksache", synonyme))] == ["1"]


def test_arten_filtern_und_entfernen() -> None:
    bestand, _texte = _bestand(
        _e("notiz", "1", "", "Spielplatz"),
        _e("aufgabe", "2", "Spielplatz", ""),
    )
    assert [e.objekt for e, _p in bestand.woerter(kern.anfrage("Spielplatz"), frozenset({"aufgabe"}))] == ["2"]
    bestand.entfernen(kern.schluessel("aufgabe", "2"))
    assert [e.objekt for e, _p in bestand.woerter(kern.anfrage("Spielplatz"))] == ["1"]
    # Geänderter Eintrag ersetzt den alten, alte Wörter finden ihn nicht mehr
    bestand.setzen(_e("notiz", "1", "", "Schwimmbad")[0])
    assert bestand.woerter(kern.anfrage("Spielplatz")) == []
    assert len(bestand) == 1


def test_verdichten_nach_vielen_aenderungen() -> None:
    bestand = kern.Bestand()
    for i in range(1500):
        bestand.setzen(_e("notiz", "1", "", f"Fassung {i}")[0])
    bestand.setzen(_e("notiz", "2", "", "Andere Fassung")[0])
    assert len(bestand) == 2
    assert {e.objekt for e, _p in bestand.woerter(kern.anfrage("Fassung"))} == {"1", "2"}
    assert [e.objekt for e, _p in bestand.woerter(kern.anfrage("1499"))] == ["1"]
    assert bestand.woerter(kern.anfrage("1498")) == []


def test_verpacken_und_entpacken() -> None:
    v = kern.quantisieren([0.5, -0.25, 0.0, 1.0], 0, 10)
    e, text = _e("datei", "x", "Plan", "Text " * 10, meta={"datum": "2026-12-02"}, vektoren=[v], modell="m1")
    zurueck = kern.entpacken(kern.verpacken(e))
    assert zurueck == e
    assert kern.text_entpacken(kern.text_verpacken(text)) == text


def test_entpacken_unbekanntes_format() -> None:
    import json
    import zlib

    with pytest.raises(kern.UnbekanntesFormatError):
        kern.entpacken(b"	" + zlib.compress(json.dumps({"f": 999}).encode()))


def test_quantisieren_erhaelt_kosinus() -> None:
    a = [math.sin(i) for i in range(64)]
    b = [math.sin(i) + 0.1 * math.cos(3 * i) for i in range(64)]
    genau = sum(x * y for x, y in zip(a, b, strict=True)) / (
        math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    )
    q = kern.quantisieren(b)
    assert kern.kosinus(a, math.sqrt(sum(x * x for x in a)), q) == pytest.approx(genau, abs=0.01)


def test_bedeutung_und_verschmelzung() -> None:
    nah = kern.quantisieren([1.0, 0.9, 0.0, 0.1], 0, 20)
    fern = kern.quantisieren([-1.0, 0.0, 1.0, 0.0], 0, 20)
    bestand, _texte = _bestand(
        _e("dokument", "1", "Sichere Schulwege", "Fahrradverkehr vor Grundschulen", vektoren=[nah], modell="m"),
        _e("notiz", "2", "Radwege", "Radwege an Schulen", vektoren=[fern], modell="m"),
        _e("notiz", "3", "Alt", "Radwege", vektoren=[nah], modell="anderes"),
    )
    nach_bedeutung = bestand.bedeutung([1.0, 1.0, 0.0, 0.0], "m", schwelle=0.5)
    assert [e.objekt for e, _w, _v in nach_bedeutung] == ["1"]  # anderes Modell und ferne Vektoren zählen nicht
    funde = bestand.suchen(kern.anfrage("Radwege"), abfragevektor=[1.0, 1.0, 0.0, 0.0], modell="m", schwelle=0.5)
    quellen = {f.eintrag.objekt: f.quelle for f in funde}
    assert quellen["1"] == "bedeutung"
    assert quellen["2"] == "wort"


def test_ausschnitt_markiert_und_kuerzt() -> None:
    text = "Vorwort. " * 40 + "Wir beantragen sichere Radwege an allen Grundschulen der Stadt. " + "Schluss. " * 40
    a = kern.anfrage("Radwege")
    teile = kern.ausschnitt(text, a)
    assert ("Radwege", True) in teile
    assert teile[0] == ("… ", False) and teile[-1] == (" …", False)
    assert sum(len(t) for t, _m in teile) <= kern.AUSSCHNITT + 10
    # Treffer nur nach Bedeutung: Ausschnitt am Abschnitt, ohne Markierung
    abschnitt = kern.quantisieren([1.0], text.index("Wir"), text.index("Wir") + 60)
    teile = kern.ausschnitt(text, kern.anfrage("Schwimmbad"), abschnitt)
    assert "Radwege" in "".join(t for t, _m in teile)


def test_markieren_umlaute() -> None:
    teile = kern.markieren("Anträge zur Bürgerbeteiligung", kern.anfrage("Antraege Buerger"))
    assert [t for t, m in teile if m] == ["Anträge", "Bürgerbeteiligung"]


def test_schnappschuss_ergibt_denselben_bestand() -> None:
    v = kern.quantisieren([0.5, -0.25, 0.0, 1.0], 0, 10)
    bestand, _texte = _bestand(
        _e("dokument", "1", "Radwege an Schulen", "Sichere Wege für Kinder", vektoren=[v], modell="m"),
        _e("aufgabe", "2", "Haushalt", "Haushaltsrede schreiben"),
        _e("notiz", "3", "", "Radwegeplanung im Norden"),
    )
    bestand.entfernen(kern.schluessel("notiz", "3"))
    bestand.setzen(_e("notiz", "3", "", "Radwege im Süden")[0])
    kopie = kern.Bestand.aus_schnappschuss(bestand.schnappschuss())

    assert set(kopie.eintraege) == set(bestand.eintraege)
    for anfrage in ("Radweg", "Haushalt", "Norden", "Süden", "Kinder"):
        a = kern.anfrage(anfrage)
        assert [(e.schluessel, round(p, 6)) for e, p in kopie.woerter(a)] == [
            (e.schluessel, round(p, 6)) for e, p in bestand.woerter(a)
        ]
    assert kopie.eintraege["dokument:1"].vektoren == bestand.eintraege["dokument:1"].vektoren
    # Der geladene Bestand lässt sich weiter ändern
    kopie.setzen(_e("aufgabe", "4", "Radwege prüfen", "")[0])
    assert len(kopie.woerter(kern.anfrage("Radweg"))) == 3
    with pytest.raises(kern.UnbekanntesFormatError):
        kern.Bestand.aus_schnappschuss(b"\x01\x00\x00\x00\x00")
