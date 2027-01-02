# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Eingaben, an denen das Fuzzing Serverfehler gefunden hat (Issue #2076, ``tests_fuzz``).

Jede davon muss mit einer Meldung enden, nicht mit einer Ausnahme.
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
from docx import Document

from apps.common import wordvorlage
from apps.common.csp import parse_reports
from apps.common.dokumentformate.docx import docx_schreiben
from apps.common.dokumentformate.modell import lesen
from apps.common.dokumentformate.odt import odt_schreiben
from apps.common.formatting import parse_money
from apps.common.schriften import SCHRIFTEN
from apps.session.services.stammdaten_tabellen import TableError, read_table
from apps.work.tasks.import_service import TaskImportError, parse_upload


@pytest.mark.parametrize("checklisten", [5, "x", [None], [1], [{"checkItems": 3}], [{"checkItems": [None, "x"]}]])
def test_trello_export_mit_unerwarteten_checklisten(checklisten: Any) -> None:
    karten = {"cards": [{"name": "Antrag prüfen", "checklists": checklisten}]}
    _format, zeilen = parse_upload("trello.json", json.dumps(karten).encode())
    assert [zeile["title"] for zeile in zeilen] == ["Antrag prüfen"]
    assert "checklist" not in zeilen[0]


@pytest.mark.parametrize("wert", [5, True, "Bau", {"name": "Bau"}])
def test_eigener_export_mit_unerwarteten_listen(wert: Any) -> None:
    daten = {"tasks": [{"title": "Antrag prüfen", "labels": wert, "checklist": wert}]}
    _format, zeilen = parse_upload("aufgaben.json", json.dumps(daten).encode())
    assert (zeilen[0]["labels"], zeilen[0]["checklist"]) == ([], [])


def test_platz_eines_listenpunkts() -> None:
    punkte = [{"title": "a", "position": "x"}, {"title": "b", "position": 10**30}, {"title": "c", "position": 7}]
    daten = {"tasks": [{"title": "Antrag prüfen", "checklist": punkte}]}
    _format, zeilen = parse_upload("aufgaben.json", json.dumps(daten).encode())
    assert [punkt["position"] for punkt in zeilen[0]["checklist"]] == [0, 1, 7]


@pytest.mark.parametrize(
    ("name", "inhalt"),
    [
        ("a.csv", 'Titel;Text\nA;"' + "x" * 140_000),
        ("a.csv", "x" * 140_000),
        ("a.json", "[" * 200_000),
        ("a.json", '{"tasks": [' + "9" * 5_000 + "]}"),
    ],
)
def test_aufgabendatei_unlesbar(name: str, inhalt: str) -> None:
    with pytest.raises(TaskImportError, match="gültig"):
        parse_upload(name, inhalt.encode())


def _archiv(**teile: bytes) -> bytes:
    ausgabe = io.BytesIO()
    with zipfile.ZipFile(ausgabe, "w", zipfile.ZIP_DEFLATED) as archiv:
        for name, inhalt in teile.items():
            archiv.writestr(name, inhalt)
    return ausgabe.getvalue()


def test_wordvorlage_mit_beschaedigtem_verzeichnis() -> None:
    """Der Verweis auf das Verzeichnis zeigt vor den Anfang der Datei."""
    datei = _archiv(**{"[Content_Types].xml": b"<Types/>" * 50})
    stelle = datei.rindex(b"PK\x01\x02")
    beschaedigt = datei[: stelle - 40] + datei[stelle:]
    for eingabe in (beschaedigt, datei[:60] + b"\x00" * 20 + datei[80:]):
        assert wordvorlage.pruefen(eingabe, ()).fehler


def test_tabelle_mit_dtd_oder_beschaedigtem_teil(tmp_path: Path) -> None:
    dtd = _archiv(**{"xl/workbook.xml": b"<!DOCTYPE a [<!ENTITY b 'c'>]><a>&b;</a>"})
    kaputt = bytearray(_archiv(**{"xl/workbook.xml": b"<workbook/>" * 50}))
    kaputt[50:60] = b"\xff" * 10
    for nummer, inhalt in enumerate((dtd, bytes(kaputt), b"PK\x05\x06" + b"\xff" * 18)):
        datei = tmp_path / f"{nummer}.xlsx"
        datei.write_bytes(inhalt)
        with pytest.raises(TableError):
            read_table(datei)


def test_betrag_mit_zu_vielen_stellen() -> None:
    assert parse_money("9" * 400) is None


def test_csp_meldung_zu_tief_verschachtelt() -> None:
    assert parse_reports(b"[" * 200_000, "application/csp-report") == []


ANGABEN: dict[str, Any] = {
    "schrift": SCHRIFTEN[0],
    "groesse": 11.0,
    "raender": {"top": 25, "right": 20, "bottom": 20, "left": 25},
}
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="


def _word_text(datei: bytes) -> str:
    return "\n".join(absatz.text for absatz in Document(io.BytesIO(datei)).paragraphs)


@pytest.mark.parametrize("zeichen", ["\x00", "\x0b", "&#12;", "\ufffe"])
def test_export_mit_steuerzeichen(zeichen: str) -> None:
    """Aus kopiertem Text: Word und OpenDocument kennen diese Zeichen nicht, der Export brach ab."""
    html = f'<p>Der Rat{zeichen} beschließt <a href="https://example.org/{zeichen}">Quelle</a>.</p>'
    assert _word_text(docx_schreiben(lesen(html), **ANGABEN)).startswith("Der Rat beschließt Quelle.")
    inhalt = zipfile.ZipFile(io.BytesIO(odt_schreiben(lesen(html), **ANGABEN))).read("content.xml")
    assert "Der Rat beschließt" in inhalt.decode()


@pytest.mark.parametrize("kaputt", [PNG.replace("AAAANSU", "AAAApNSU"), PNG.replace("goAAAAN", "gpoAAAAN"), PNG[:40]])
def test_export_mit_beschaedigtem_bild(kaputt: str) -> None:
    """Ein beschädigtes Bild fehlt mit Hinweis, der übrige Text kommt vollständig."""
    kaputt = kaputt[: len(kaputt) // 4 * 4]
    html = f'<p>Davor</p><img src="data:image/png;base64,{kaputt}" alt="Lageplan"><p>Danach</p>'
    text = _word_text(docx_schreiben(lesen(html), **ANGABEN))
    assert "Davor" in text and "Danach" in text


def test_export_mit_lesbarem_bild() -> None:
    html = f'<img src="data:image/png;base64,{PNG}" alt="Lageplan">'
    datei = docx_schreiben(lesen(html), **ANGABEN)
    assert "nicht lesbar" not in _word_text(datei)
    assert any(name.startswith("word/media/") for name in zipfile.ZipFile(io.BytesIO(datei)).namelist())
