"""
Text aus Office-Dateien (``mandari_dokumente.office``, Issue #1774): Word, Excel, PowerPoint und OpenDocument, Grenzen
und beschädigte Dateien. Die Dateien entstehen hier als ZIP-Archive mit dem nötigen XML, ohne Office-Bibliothek.
"""

from __future__ import annotations

import io
import subprocess
import zipfile
from collections.abc import Sequence
from pathlib import Path

import pytest
from mandari_dokumente import LAYER_OK, ExtractionConfig, extract_text, extract_text_layer_isolated, office

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
MC = 'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:p="urn:p"'
X = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
ODF = 'xmlns:office="urn:o" xmlns:text="urn:t" xmlns:table="urn:tb"'
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def archiv(**teile: str) -> bytes:
    """ZIP mit den Teilen; ``__`` im Namen steht für ``/``, die Endung ist immer ``.xml``."""
    puffer = io.BytesIO()
    with zipfile.ZipFile(puffer, "w", zipfile.ZIP_DEFLATED) as ziel:
        for name, inhalt in teile.items():
            ziel.writestr(f"{name.replace('__', '/')}.xml", inhalt)
    return puffer.getvalue()


def word(rumpf: str, **teile: str) -> bytes:
    return archiv(word__document=f"<w:document {W} {MC}><w:body>{rumpf}</w:body></w:document>", **teile)


def absatz(text: str) -> str:
    return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"


def excel(blatt: str, ketten: str = "", name: str = "Haushalt") -> bytes:
    teile = {
        "xl__workbook": f'<workbook {X}><sheets><sheet name="{name}" sheetId="1"/></sheets></workbook>',
        "xl__worksheets__sheet1": f"<worksheet {X}><sheetData>{blatt}</sheetData></worksheet>",
    }
    if ketten:
        teile["xl__sharedStrings"] = f"<sst {X}>{ketten}</sst>"
    return archiv(**teile)


def test_word_absaetze_tabelle_kopf_und_fussnote() -> None:
    datei = word(
        absatz("Neubau der &amp; Kita")
        + '<w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="720"/></w:tabs></w:pPr>'
        + "<w:r><w:t>Kosten:</w:t><w:tab/><w:t>4,2 Mio. Euro</w:t></w:r></w:p>"
        + f"<w:tbl><w:tr><w:tc>{absatz('Jahr')}</w:tc><w:tc>{absatz('2027')}</w:tc></w:tr></w:tbl>",
        word__header1=f"<w:hdr {W}>{absatz('Stadt Musterstadt')}</w:hdr>",
        word__footnotes=f"<w:footnotes {W}>{absatz('Stand der Kostenschätzung')}</w:footnotes>",
    )

    ergebnis = extract_text(datei, DOCX, "vorlage.docx")

    assert ergebnis.method == "office"
    zeilen = [zeile for zeile in ergebnis.text.splitlines() if zeile]
    assert zeilen == [
        "Neubau der & Kita",
        "Kosten:\t4,2 Mio. Euro",
        "Jahr",
        "2027",
        "Stand der Kostenschätzung",
        "Stadt Musterstadt",
    ]


def test_word_ohne_geloeschten_text_und_ohne_doppelte_textfelder() -> None:
    datei = word(
        "<w:p><w:del><w:r><w:delText>gestrichen</w:delText></w:r></w:del><w:ins><w:r><w:t>eingefügt</w:t></w:r></w:ins>"
        "<w:r><w:instrText>PAGE</w:instrText></w:r></w:p>"
        f"<w:p><mc:AlternateContent><mc:Choice>{absatz('Textfeld')}</mc:Choice>"
        f"<mc:Fallback>{absatz('Textfeld')}</mc:Fallback></mc:AlternateContent></w:p>"
    )

    text = extract_text(datei, DOCX).text

    assert "gestrichen" not in text and "PAGE" not in text
    assert text.count("Textfeld") == 1 and "eingefügt" in text


def test_excel_blattname_zeichenketten_und_zahlen() -> None:
    datei = excel(
        '<row><c t="s"><v>1</v></c><c><v>125000.5</v></c><c t="b"><v>1</v></c><c t="e"><v>#DIV/0!</v></c></row>'
        '<row><c t="inlineStr"><is><t>Summe</t></is></c><c t="str"><f>A1&amp;"x"</f><v>Ergebnis</v></c>'
        '<c t="s"><v>99</v></c></row>',
        "<si><t>Ertrag</t></si><si><r><t>Auf</t></r><r><t>wand</t></r><rPh><t>LAUT</t></rPh></si>",
        name="Teilhaushalt 5",
    )

    assert extract_text(datei, "", "plan.xlsx").text.splitlines() == [
        "Teilhaushalt 5",
        "Aufwand\t125000.5",
        "Summe\tErgebnis",
    ]


def test_powerpoint_folien_in_reihenfolge_ohne_notizen() -> None:
    def folie(text: str) -> str:
        return f"<p:sld {A}><a:p><a:r><a:t>{text}</a:t></a:r><a:br/><a:r><a:t>Zeile 2</a:t></a:r></a:p></p:sld>"

    datei = archiv(
        ppt__presentation=f"<p:presentation {A}/>",
        ppt__slides__slide10=folie("Folie zehn"),
        ppt__slides__slide2=folie("Folie zwei"),
        ppt__notesSlides__notesSlide1=folie("Nur für mich"),
    )

    text = extract_text(datei, None, "vortrag.pptx").text

    assert text.index("Folie zwei") < text.index("Folie zehn")
    assert "Folie zwei\nZeile 2" in text and "Nur für mich" not in text


def test_opendocument() -> None:
    datei = archiv(
        content=f"<office:document-content {ODF}><text:tracked-changes><text:p>alt</text:p></text:tracked-changes>"
        "<text:h>Antrag</text:h><text:p>Der Rat<text:s/>beschließt<office:annotation><text:p>Notiz</text:p>"
        "</office:annotation> Folgendes</text:p><table:table-cell><text:p>7</text:p></table:table-cell>"
        "</office:document-content>"
    )

    assert [z for z in extract_text(datei, None, "antrag.odt").text.splitlines() if z] == [
        "Antrag",
        "Der Rat beschließt Folgendes",
        "7",
    ]


@pytest.mark.parametrize(
    "datei",
    [
        pytest.param(b"PK\x03\x04 kein Archiv", id="kein-archiv"),
        pytest.param(archiv(irgendwas="<a/>"), id="fremdes-archiv"),
        pytest.param(archiv(word__document="<w:document"), id="kaputtes-xml"),
        pytest.param(word(absatz("Text"))[:-60], id="abgeschnitten"),
        pytest.param(
            archiv(word__document='<!DOCTYPE x [<!ENTITY a "aaaa">]><document><p><t>&a;</t></p></document>'),
            id="dokumenttypdeklaration",
        ),
        pytest.param(
            archiv(
                xl__workbook="<workbook/>",
                xl__worksheets__sheet1=f'<row><c t="s"><v>{"9" * 5000}</v></c></row>',
            ),
            id="nummer-mit-tausenden-ziffern",
        ),
    ],
)
def test_beschaedigte_und_fremde_archive_ergeben_keinen_text(datei: bytes) -> None:
    ergebnis = extract_text(datei, DOCX, "vorlage.docx")

    assert (ergebnis.text, ergebnis.method) == ("", "none")


def test_grenzen_kuerzen_den_text_statt_zu_scheitern(monkeypatch: pytest.MonkeyPatch) -> None:
    datei = word("".join(absatz(f"Absatz {nummer}") for nummer in range(5000)))

    monkeypatch.setattr(office, "MAX_TEXT_CHARS", 100)
    ergebnis = extract_text(datei, DOCX)
    assert ergebnis.text.startswith("Absatz 0\nAbsatz 1\n") and len(ergebnis.text) <= 100
    assert ergebnis.notes == ("Text der Office-Datei an der Obergrenze gekürzt",)

    monkeypatch.undo()
    monkeypatch.setattr(office, "MAX_XML_BYTES", 100_000)
    ergebnis = extract_text(datei, DOCX)
    assert ergebnis.notes and "Absatz 0" in ergebnis.text and "Absatz 4999" not in ergebnis.text


def test_eigener_prozess_liest_die_datei(tmp_path: Path) -> None:
    pfad = tmp_path / "vorlage.bin"
    pfad.write_bytes(word(absatz("Radweg an der Hafenstraße")))

    stufe = extract_text_layer_isolated(pfad, DOCX, "vorlage.docx", ExtractionConfig())

    assert stufe.reason == LAYER_OK and stufe.result is not None
    assert (stufe.result.text, stufe.result.method) == ("Radweg an der Hafenstraße", "office")


def test_an_einer_grenze_bleibt_die_datei_ohne_text(tmp_path: Path) -> None:
    """Office-Dateien haben keine Erkennung aus dem Bild als zweite Stufe."""
    pfad = tmp_path / "vorlage.bin"
    pfad.write_bytes(word(absatz("Text")))

    def zu_langsam(
        befehl: Sequence[str], zeit: float, speicher: int, umgebung: dict[str, str]
    ) -> subprocess.CompletedProcess[bytes]:
        raise subprocess.TimeoutExpired(list(befehl), zeit)

    stufe = extract_text_layer_isolated(pfad, DOCX, "vorlage.docx", ExtractionConfig(), runner=zu_langsam)

    assert stufe.reason == LAYER_OK and stufe.result is not None
    assert (stufe.result.text, stufe.result.method) == ("", "none")
    assert stufe.result.notes == ("Office-Datei nicht gelesen: Speicher- oder Zeitgrenze",)
