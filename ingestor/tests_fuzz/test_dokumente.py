# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Dateien aus Ratsinformationssystemen mit Zufallsdaten (Issue #2076).

Eine beschädigte Datei hat keinen Text; sie darf den Lauf nicht beenden. Geprüft wird der Leser im eigenen Prozess der
Prüfung, im Betrieb läuft er zusätzlich mit Speicher- und Zeitgrenze (``extract_text_layer_isolated``).
"""

from __future__ import annotations

from hypothesis import given
from mandari_dokumente.office import OfficeNichtLesbarError, ist_archiv, office_text
from mandari_dokumente.textebene import read_text_layer
from mandari_dokumente.textpruefung import befund, bereinigen, textebene_unlesbar
from mandari_oparl.beschlussdatei import ergebnis_aus_beschlusstext
from mandari_oparl.entscheidungssatz import entscheid
from zufallsdaten import texte, veraenderte_datei, veraenderter_text

from tests.test_office_text import absatz, excel, word

OFFICE = (
    word(absatz("Beschlussvorschlag") + "<w:tbl><w:tr><w:tc>" + absatz("Zelle") + "</w:tc></w:tr></w:tbl>"),
    excel('<row><c t="s"><v>0</v></c><c><v>125000.5</v></c></row>', "<si><t>Ertrag</t></si>"),
)


def _pdf(text: str, seiten: int = 2) -> bytes:
    """Kleine PDF-Datei mit Textebene, von Hand gebaut (unkomprimiert, damit Eingriffe die Struktur treffen)."""
    objekte = [b"<< /Type /Catalog /Pages 2 0 R >>"]
    kinder = " ".join(f"{4 + 2 * nr} 0 R" for nr in range(seiten))
    objekte.append(f"<< /Type /Pages /Kids [{kinder}] /Count {seiten} /MediaBox [0 0 595 842] >>".encode())
    objekte.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    for nr in range(seiten):
        inhalt = f"BT /F1 12 Tf 72 720 Td ({text} {nr + 1}) Tj 0 -14 Td [(Rat) -250 (der Stadt)] TJ ET".encode(
            "latin-1"
        )
        objekte.append(
            f"<< /Type /Page /Parent 2 0 R /Contents {5 + 2 * nr} 0 R "
            "/Resources << /Font << /F1 3 0 R >> >> >>".encode()
        )
        objekte.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(inhalt), inhalt))
    datei = b"%PDF-1.7\n"
    stellen = []
    for nr, objekt in enumerate(objekte, start=1):
        stellen.append(len(datei))
        datei += b"%d 0 obj\n%s\nendobj\n" % (nr, objekt)
    anfang = len(datei)
    datei += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objekte) + 1)
    datei += b"".join(b"%010d 00000 n \n" % stelle for stelle in stellen)
    datei += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objekte) + 1, anfang)
    return datei


PDF = (_pdf("Niederschrift"), _pdf("Vorlage", seiten=5))
PDF_BAUSTEINE = (
    b"/Count 999999999",
    b"/Count -1",
    b"/Length 0",
    b"/Kids [2 0 R]",
    b"2 0 R",
    b"/Filter /FlateDecode",
    b"/Filter [/ASCII85Decode /LZWDecode]",
    b"/Predictor 15 /Columns 999999999",
    b"<<",
    b">>",
    b"[" * 200,
    b"(" * 200,
    b"stream\n",
    b"endstream",
    b"endobj",
    b"startxref\n0\n",
    b"/Encrypt 1 0 R",
    b"/ObjStm",
)


def test_vorlagen_sind_lesbar() -> None:
    """Sonst liefe das Fuzzing nur gegen die erste Prüfung."""
    for datei in PDF:
        assert "der Stadt" in read_text_layer(datei, 5).pages[0]
    for datei in OFFICE:
        ergebnis = office_text(datei)
        assert ergebnis is not None and ergebnis.text.strip()


@given(datei=veraenderte_datei(PDF, PDF_BAUSTEINE))
def test_pdf(datei: bytes) -> None:
    ebene = read_text_layer(datei, 5)
    assert all(isinstance(seite, str) for seite in ebene.pages)


@given(datei=veraenderte_datei(OFFICE, (b"PK\x03\x04", b"PK\x01\x02", b"PK\x05\x06", b"../../", b"]]>", b"&#0;")))
def test_office(datei: bytes) -> None:
    ist_archiv(datei[:4])
    try:
        ergebnis = office_text(datei)
    except OfficeNichtLesbarError:
        return
    assert ergebnis is None or isinstance(ergebnis.text, str)


WORD_BAUSTEINE = ("<w:p>", "</w:p>", "<w:t>", "<w:tbl>" * 100, "<!DOCTYPE x [<!ENTITY a 'b'>]>", "&a;", "<w:br/>")


@given(rumpf=veraenderter_text((absatz("Text") + absatz("Zweiter"),), WORD_BAUSTEINE))
def test_word_inhalt(rumpf: str) -> None:
    """Der Behälter ist heil, der Inhalt nicht: So kommt die Eingabe bis zum Leser für Word."""
    try:
        office_text(word(rumpf.encode("utf-8", "ignore").decode("utf-8")))
    except OfficeNichtLesbarError:
        return


@given(text=texte(400))
def test_textpruefung(text: str) -> None:
    befund(text)
    textebene_unlesbar(text)
    assert isinstance(bereinigen(text), str)


SAETZE = (
    "Der Rat beschließt einstimmig bei zwei Enthaltungen: Die Verwaltung wird beauftragt, das Konzept vorzulegen.",
    "Abstimmungsergebnis: 23 Ja-Stimmen, 14 Nein-Stimmen, 2 Enthaltungen. Der Antrag ist damit angenommen.",
    "Der Tagesordnungspunkt wird vertagt. Die Vorlage wird zur Kenntnis genommen; sie wird nicht beschlossen.",
)


@given(text=veraenderter_text(SAETZE, (*SAETZE, "Ja: ", "Nein: ", "einstimmig ", ". ", "; ", "(", "0 : 0")))
def test_beschlusstexte(text: str) -> None:
    """Mustersuche in fremden Texten: keine Ausnahme und keine quadratische Laufzeit (``deadline``)."""
    entscheid(text, "Konzept", "Ö 7", ab_anfang=True)
    ergebnis_aus_beschlusstext({"resolutionText": text, "name": "Konzept", "number": "Ö 7"})
