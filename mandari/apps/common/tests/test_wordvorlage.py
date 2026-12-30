# SPDX-License-Identifier: AGPL-3.0-or-later
"""Word-Dateien mit Platzhaltern: Prüfen beim Hochladen und Füllen (Issue #1902)."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable
from typing import Any

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from apps.common import wordvorlage
from apps.common.wordvorlage import Platzhalter, Teil

KATALOG = (
    Platzhalter("titel", "Titel", in_kopfzeile=False),
    Platzhalter("sitzung_datum", "Datum der Sitzung", pflicht=True),
    Platzhalter("ort", "Ort"),
    Platzhalter("hinweise", "Hinweise", sonst_fehlt="Dann fehlen die Hinweise."),
    Platzhalter("teil", "Teil der Tagesordnung", je_punkt=True),
    Platzhalter("top_nummer", "Nummer", je_punkt=True),
    Platzhalter("top_betreff", "Betreff", je_punkt=True, pflicht=True),
    Platzhalter("top_vorlage", "Vorlage", je_punkt=True),
)
WERTE = {"titel": "Einladung", "sitzung_datum": "12.01.2027", "ort": "", "hinweise": ""}
PUNKTE = [
    {"teil": "Öffentlicher Teil", "top_nummer": "1", "top_betreff": "Radweg", "top_vorlage": "V/12"},
    {"teil": "", "top_nummer": "2", "top_betreff": "Haushalt & <Plan>", "top_vorlage": ""},
    {"teil": "Nichtöffentlicher Teil", "top_nummer": "3", "top_betreff": "Grundstück", "top_vorlage": ""},
]


def _datei(aufbau: Callable[[Any], None]) -> bytes:
    doc = Document()
    aufbau(doc)
    ausgabe = io.BytesIO()
    doc.save(ausgabe)
    return ausgabe.getvalue()


def _tabelle(doc: Any, *zeilen: tuple[str, ...]) -> Any:
    tabelle = doc.add_table(rows=0, cols=len(zeilen[0]))
    for zeile in zeilen:
        for zelle, text in zip(tabelle.add_row().cells, zeile, strict=True):
            zelle.text = text
    return tabelle


def _einfach(doc: Any) -> None:
    doc.add_paragraph("{titel} am {sitzung_datum}")
    _tabelle(doc, ("Nr.", "Betreff"), ("{teil}", ""), ("{top_nummer}", "{top_betreff}"))


def _fuellen(aufbau: Callable[[Any], None], *teile: Teil) -> Any:
    ergebnis = wordvorlage.fuellen(
        _datei(aufbau), KATALOG, teile or (Teil(WERTE, PUNKTE),), titel="Einladung", verfasser="Stadt Musterstadt"
    )
    return Document(io.BytesIO(ergebnis))


def _zeilen(doc: Any, nummer: int = 0) -> list[list[str]]:
    return [[zelle.text for zelle in zeile.cells] for zeile in doc.tables[nummer].rows]


def _absaetze(doc: Any) -> list[str]:
    return [absatz.text for absatz in doc.paragraphs]


def test_zeilen_je_punkt_und_ueberschrift_je_teil() -> None:
    doc = _fuellen(_einfach)
    assert _absaetze(doc) == ["Einladung am 12.01.2027"]
    assert _zeilen(doc) == [
        ["Nr.", "Betreff"],
        ["Öffentlicher Teil", ""],
        ["1", "Radweg"],
        ["2", "Haushalt & <Plan>"],
        ["Nichtöffentlicher Teil", ""],
        ["3", "Grundstück"],
    ]
    assert doc.core_properties.title == "Einladung" and doc.core_properties.author == "Stadt Musterstadt"


def test_abschnitt_je_punkt_mit_wegfall_leerer_angaben() -> None:
    def aufbau(doc: Any) -> None:
        for text in ("{je_top}", "{teil}", "TOP {top_nummer}: {top_betreff}", "Vorlage: {top_vorlage}", "Ergebnis"):
            doc.add_paragraph(text)
        doc.add_paragraph("{ende_top}")
        doc.add_paragraph("Ort: {ort}")
        doc.add_paragraph("Ende")

    assert _absaetze(_fuellen(aufbau)) == [
        "Öffentlicher Teil",
        "TOP 1: Radweg",
        "Vorlage: V/12",
        "Ergebnis",
        "TOP 2: Haushalt & <Plan>",
        "Ergebnis",
        "Nichtöffentlicher Teil",
        "TOP 3: Grundstück",
        "Ergebnis",
        "Ende",
    ]


def test_tabelle_im_abschnitt_je_punkt() -> None:
    def aufbau(doc: Any) -> None:
        doc.add_paragraph("{je_top}")
        _tabelle(doc, ("{top_nummer}", "{top_betreff}"), ("Vorlage", "{top_vorlage}"))
        doc.add_paragraph("{ende_top}")

    doc = _fuellen(aufbau)
    assert [_zeilen(doc, n) for n in range(3)] == [
        [["1", "Radweg"], ["Vorlage", "V/12"]],
        [["2", "Haushalt & <Plan>"]],
        [["3", "Grundstück"]],
    ]


def test_layouttabelle_wiederholt_nur_die_innere_zeile() -> None:
    def aufbau(doc: Any) -> None:
        aussen = doc.add_table(rows=1, cols=2)
        aussen.rows[0].cells[0].text = "Rand"
        innen = aussen.rows[0].cells[1].add_table(rows=1, cols=1)
        innen.rows[0].cells[0].text = "{top_betreff}"
        aussen.rows[0].cells[1].add_paragraph("Schluss {sitzung_datum}")

    doc = _fuellen(aufbau)
    assert len(doc.tables[0].rows) == 1
    zelle = doc.tables[0].rows[0].cells[1]
    assert [zeile.cells[0].text for zeile in zelle.tables[0].rows] == ["Radweg", "Haushalt & <Plan>", "Grundstück"]
    assert "Schluss 12.01.2027" in zelle.text


def test_ohne_angabe_ist_ein_platzhalter_leer() -> None:
    doc = _fuellen(lambda d: d.add_paragraph("Am {sitzung_datum}{ort}"), Teil({"sitzung_datum": "12.01.2027"}))
    assert _absaetze(doc) == ["Am 12.01.2027"]


def test_ohne_punkte_im_katalog_gibt_es_keine_abschnitte() -> None:
    katalog = (Platzhalter("top_betreff", "Betreff"),)
    daten = _datei(lambda d: _tabelle(d, ("TOP", "{top_betreff}")))
    assert wordvorlage.pruefen(daten, katalog).fehler == []
    doc = Document(
        io.BytesIO(
            wordvorlage.fuellen(daten, katalog, [Teil({"top_betreff": "Radweg"})], titel="Auszug", verfasser="Stadt")
        )
    )
    assert _zeilen(doc) == [["TOP", "Radweg"]]
    marke = wordvorlage.pruefen(_datei(lambda d: d.add_paragraph("{je_top}")), katalog)
    assert marke.fehler == ["Den Platzhalter {je_top} gibt es nicht."]


def test_ohne_punkte_entfaellt_die_tabelle() -> None:
    def aufbau(doc: Any) -> None:
        doc.add_paragraph("Vor")
        _tabelle(doc, ("{top_nummer}", "{top_betreff}"))
        doc.add_paragraph("Nach")

    doc = _fuellen(aufbau, Teil(WERTE))
    assert not doc.tables and _absaetze(doc) == ["Vor", "Nach"]


def test_platzhalter_ueber_mehrere_laeufe_und_zeilenumbruch() -> None:
    def aufbau(doc: Any) -> None:
        absatz = doc.add_paragraph("Am ")
        for text in ("{Sitz", "ung ", "Datum} in ", "{o", "rt}!"):
            absatz.add_run(text)
        absatz.runs[1].bold = True

    doc = _fuellen(aufbau, Teil({**WERTE, "ort": "Rathaus\nSaal\x07 1"}))
    absatz = doc.paragraphs[0]
    assert absatz.text == "Am 12.01.2027 in Rathaus\nSaal 1!"
    assert next(lauf for lauf in absatz.runs if "12.01.2027" in lauf.text).bold


def test_werte_werden_nicht_noch_einmal_ersetzt() -> None:
    doc = _fuellen(lambda d: d.add_paragraph("{titel} {ort}"), Teil({**WERTE, "titel": "{ort}", "ort": "Saal"}))
    assert doc.paragraphs[0].text == "{ort} Saal"


def test_kopf_und_fusszeile_und_leere_absaetze_dort() -> None:
    def aufbau(doc: Any) -> None:
        kopf = doc.sections[0].header
        kopf.paragraphs[0].text = "Sitzung {sitzung_datum}"
        doc.sections[0].footer.paragraphs[0].text = "{ort}"
        doc.add_paragraph("Text")

    abschnitt = _fuellen(aufbau).sections[0]
    assert abschnitt.header.paragraphs[0].text == "Sitzung 12.01.2027"
    assert [p.text for p in abschnitt.footer.paragraphs] == [""]


def test_mehrere_teile_beginnen_auf_neuer_seite() -> None:
    def aufbau(doc: Any) -> None:
        doc.add_paragraph("{ort}")
        doc.add_paragraph("Beschluss {titel}")
        doc.add_paragraph("{sitzung_datum}")

    doc = _fuellen(aufbau, Teil({**WERTE, "titel": "1"}), Teil({**WERTE, "titel": "2"}))
    assert _absaetze(doc) == ["Beschluss 1", "12.01.2027", "Beschluss 2", "12.01.2027"]
    assert [bool(p.paragraph_format.page_break_before) for p in doc.paragraphs] == [False, False, True, False]


def test_textmarken_stehen_nicht_doppelt_im_dokument() -> None:
    def aufbau(doc: Any) -> None:
        doc.add_paragraph("{je_top}")
        absatz = doc.add_paragraph("{top_betreff}")
        marke = OxmlElement("w:bookmarkStart")
        marke.set(qn("w:id"), "1")
        marke.set(qn("w:name"), "Betreff")
        absatz._p.append(marke)
        doc.add_paragraph("{ende_top}")

    assert not list(_fuellen(aufbau).element.body.iter(qn("w:bookmarkStart")))


# --- Prüfen ----------------------------------------------------------------------------------------------------------


def test_gueltige_vorlage_ohne_fehler_mit_hinweis() -> None:
    befund = wordvorlage.pruefen(_datei(_einfach), KATALOG)
    assert befund.fehler == []
    assert befund.hinweise == ["{hinweise} kommt nicht vor: Dann fehlen die Hinweise."]


@pytest.mark.parametrize(
    ("text", "meldung"),
    [
        ("{sitzung_datun}", "Den Platzhalter {sitzung_datun} gibt es nicht. Meinen Sie {sitzung_datum}?"),
        ("{xyz}", "Den Platzhalter {xyz} gibt es nicht."),
        ("{ort", "Eine geschweifte Klammer hat kein Gegenstück: „{ort“."),
        ("{top_nummer}", "{top_nummer} steht weder in einer Tabellenzeile noch zwischen {je_top} und {ende_top}."),
        ("{je_top}", "{je_top} und {ende_top} stehen paarweise"),
        ("{ende_top}", "{je_top} und {ende_top} stehen paarweise"),
        ("Text {je_top} Text", "{je_top} und {ende_top} stehen paarweise"),
    ],
)
def test_fehler_im_text(text: str, meldung: str) -> None:
    def aufbau(doc: Any) -> None:
        _einfach(doc)
        doc.add_paragraph(text)

    fehler = wordvorlage.pruefen(_datei(aufbau), KATALOG).fehler
    assert len(fehler) == 1 and fehler[0].startswith(meldung)


def test_pflichtangaben_fehlen() -> None:
    fehler = wordvorlage.pruefen(_datei(lambda doc: doc.add_paragraph("{titel}")), KATALOG).fehler
    assert fehler == ["Es fehlt {sitzung_datum} (Datum der Sitzung).", "Es fehlt {top_betreff} (Betreff)."]


@pytest.mark.parametrize("name", ["top_nummer", "titel"])
def test_nicht_jeder_platzhalter_darf_in_die_kopfzeile(name: str) -> None:
    def aufbau(doc: Any) -> None:
        _einfach(doc)
        doc.sections[0].header.paragraphs[0].text = f"{{{name}}}"

    assert wordvorlage.pruefen(_datei(aufbau), KATALOG).fehler == [
        f"{{{name}}} kann nicht in der Kopf- oder Fußzeile stehen."
    ]


def test_aenderungen_und_kommentare() -> None:
    def aufbau(doc: Any) -> None:
        _einfach(doc)
        absatz = doc.add_paragraph("x")
        absatz._p.append(OxmlElement("w:ins"))
        absatz.runs[0]._r.append(OxmlElement("w:commentReference"))

    fehler = wordvorlage.pruefen(_datei(aufbau), KATALOG).fehler
    assert [f.split(".")[0] for f in fehler] == [
        "Die Datei enthält nachverfolgte Änderungen",
        "Die Datei enthält Kommentare",
    ]


def _mit_eintrag(name: str, inhalt: bytes = b"x") -> bytes:
    ausgabe = io.BytesIO(_datei(_einfach))
    with zipfile.ZipFile(ausgabe, "a") as paket:
        paket.writestr(name, inhalt)
    return ausgabe.getvalue()


@pytest.mark.parametrize(
    ("daten", "meldung"),
    [
        (b"kein Word", wordvorlage.UNLESBAR),
        (_mit_eintrag("word/vbaProject.bin"), "Die Datei enthält Makros."),
        (_mit_eintrag("word/embeddings/oleObject1.bin"), "Die Datei enthält eingebettete Dateien"),
        (_mit_eintrag("word/afchunk.html"), "Die Datei enthält eingebettete Dateien"),
    ],
)
def test_unzulaessige_dateien(daten: bytes, meldung: str) -> None:
    fehler = wordvorlage.pruefen(daten, KATALOG).fehler
    assert len(fehler) == 1 and fehler[0].startswith(meldung)


def test_zu_grosse_datei(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wordvorlage, "MAX_ENTPACKT", 100)
    assert wordvorlage.pruefen(_datei(_einfach), KATALOG).fehler == ["Die Datei ist entpackt zu groß."]


def test_verknuepftes_bild() -> None:
    def aufbau(doc: Any) -> None:
        _einfach(doc)
        doc.part.relate_to("https://example.org/logo.png", _REL + "/image", is_external=True)

    assert wordvorlage.pruefen(_datei(aufbau), KATALOG).fehler == [
        "Ein Bild ist nur verknüpft. Bitte fügen Sie es in das Dokument ein."
    ]


_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def test_bereinigen_nimmt_die_dokumentvorlage_heraus() -> None:
    def aufbau(doc: Any) -> None:
        _einfach(doc)
        einstellungen = doc.part.part_related_by(_REL + "/settings")
        kennung = einstellungen.relate_to("file:///N:/vorlagen/Kopf.dotm", _REL + "/attachedTemplate", True)
        element = OxmlElement("w:attachedTemplate")
        element.set(qn("r:id"), kennung)
        doc.settings.element.insert(0, element)

    sauber = wordvorlage.bereinigen(_datei(aufbau))
    with zipfile.ZipFile(io.BytesIO(sauber)) as paket:
        alles = b"".join(paket.read(name) for name in paket.namelist())
    assert b"Kopf.dotm" not in alles and b"attachedTemplate" not in alles
    assert wordvorlage.pruefen(sauber, KATALOG).fehler == []
