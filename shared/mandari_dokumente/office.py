"""
Text aus Office-Dateien (DOCX, XLSX, PPTX und ODT, ODS, ODP) ohne LibreOffice und ohne weitere Pakete (Issue #1774).

Office-Dateien sind ZIP-Archive mit XML. ``office_text`` erkennt die Art am Inhalt des Archivs, nie an der Endung, und
liest nur die Teile mit sichtbarem Text: bei Word auch Kopf-, Fußzeilen und Fußnoten, bei Excel alle Tabellenblätter mit
ihrem Namen, bei PowerPoint die Folien ohne die Notizen der Vortragenden. Gelöschter Text aus der Änderungsverfolgung
und Kommentare gehören nicht dazu.

Grenzen: Das XML läuft in Abschnitten durch ``expat``, nie ganz als Baum im Speicher. Gelesen werden höchstens
``MAX_XML_BYTES`` entpacktes XML und ``MAX_TEXT_CHARS`` Zeichen je Datei; danach endet der Text (``gekuerzt``). Eine
Dokumenttypdeklaration kommt in Office-Dateien nicht vor und bricht das Lesen ab (keine externen Entitäten).

Alte Binärformate (DOC, XLS, PPT) und RTF liest dieses Modul nicht.
"""

from __future__ import annotations

import io
import re
import zipfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final
from xml.parsers import expat

from .textebene import MAX_TEXT_CHARS

#: Entpacktes XML je Datei; ein Haushaltsplan als Excel-Datei erreicht 20 bis 30 MB
MAX_XML_BYTES: Final = 64 * 1024 * 1024
#: Gemeinsame Zeichenketten einer Excel-Datei: Zellen nennen nur ihre Nummer, sie müssen im Speicher bleiben
MAX_SHARED_CHARS: Final = 20_000_000
_BLOCK: Final = 64 * 1024

ZIP_ANFANG: Final = b"PK\x03\x04"

#: Elemente ohne sichtbaren Text samt Inhalt: zweite Fassung eines Textfelds, Lautschrift, Kommentare, Löschungen
_AUSLASSEN: Final = frozenset({"Fallback", "rPh", "annotation", "tracked-changes", "delText", "instrText"})
#: Ende eines Absatzes
_ABSATZ: Final = frozenset({"p", "h"})
_UMBRUCH: Final = frozenset({"br", "cr", "line-break"})
_ZELLE: Final = frozenset({"tc", "table-cell"})


class OfficeNichtLesbarError(ValueError):
    """Das Archiv oder sein XML ist beschädigt, verschlüsselt oder enthält eine Dokumenttypdeklaration."""


@dataclass(frozen=True)
class OfficeText:
    """Gelesener Text; ``gekuerzt``, wenn er an einer der Grenzen endet."""

    text: str
    gekuerzt: bool = False


class _GrenzeError(Exception):
    """Obergrenze erreicht: Was bis hierhin gelesen ist, bleibt der Text."""


class _Sammler:
    """Textteile mit Obergrenze; zählt auch das gelesene XML über alle Teile der Datei."""

    def __init__(self) -> None:
        self.teile: list[str] = []
        self.zeichen = 0
        self.xml = 0

    def dazu(self, text: str) -> None:
        self.teile.append(text)
        self.zeichen += len(text)
        if self.zeichen > MAX_TEXT_CHARS:
            raise _GrenzeError

    def gelesen(self, anzahl: int) -> None:
        self.xml += anzahl
        if self.xml > MAX_XML_BYTES:
            raise _GrenzeError

    def text(self) -> str:
        """Absätze ohne Leerraum am Rand; mehrere leere Zeilen werden zu einer."""
        zeilen = [zeile.strip() for zeile in "".join(self.teile).split("\n")]
        return re.sub(r"\n{3,}", "\n\n", "\n".join(zeilen)).strip()


def _nichts(*_: Any) -> None:
    return None


def _durchlaufen(
    archiv: zipfile.ZipFile,
    name: str,
    sammler: _Sammler,
    *,
    anfang: Callable[[str, dict[str, str]], None] = _nichts,
    ende: Callable[[str], None] = _nichts,
    zeichen: Callable[[str], None] = _nichts,
) -> None:
    """Einen XML-Teil abschnittsweise lesen; Elementnamen ohne Namensraum, ausgelassene Elemente samt Inhalt nicht."""
    leser = expat.ParserCreate()
    leser.buffer_text = True
    tiefe = 0

    def start(voll: str, attribute: dict[str, str]) -> None:
        nonlocal tiefe
        element = voll.rpartition(":")[2]
        if tiefe or element in _AUSLASSEN:
            tiefe += 1
            return
        anfang(element, attribute)

    def schluss(voll: str) -> None:
        nonlocal tiefe
        if tiefe:
            tiefe -= 1
            return
        ende(voll.rpartition(":")[2])

    def inhalt(daten: str) -> None:
        if not tiefe:
            zeichen(daten)

    def doctype(*_: Any) -> None:
        raise OfficeNichtLesbarError("Dokumenttypdeklaration")

    leser.StartElementHandler = start
    leser.EndElementHandler = schluss
    leser.CharacterDataHandler = inhalt
    leser.StartDoctypeDeclHandler = doctype
    with archiv.open(name) as teil:
        while block := teil.read(_BLOCK):
            sammler.gelesen(len(block))
            leser.Parse(block, False)
    leser.Parse(b"", True)


def _absaetze(archiv: zipfile.ZipFile, name: str, sammler: _Sammler, *, nur_t: bool) -> None:
    """
    Fließtext von Word und PowerPoint (``nur_t``: Text steht nur in ``t``) bzw. von OpenDocument (Text steht im Absatz).
    """
    offen = 0
    traeger = frozenset({"t"}) if nur_t else _ABSATZ

    def anfang(element: str, attribute: dict[str, str]) -> None:
        nonlocal offen
        if element in traeger:
            offen += 1
        elif element == "tab":
            # Word nennt auch die Tabulatoren der Absatzformate ``tab``; dort steht ihre Position
            if not any(schluessel.endswith(":pos") for schluessel in attribute):
                sammler.dazu("\t")
        elif element in _UMBRUCH:
            sammler.dazu("\n")
        elif element == "s" and not nur_t:
            sammler.dazu(" ")

    def ende(element: str) -> None:
        nonlocal offen
        if element in traeger:
            offen -= 1
        if element in _ABSATZ:
            sammler.dazu("\n")
        elif element in _ZELLE:
            sammler.dazu("\n")

    def zeichen(daten: str) -> None:
        if offen:
            sammler.dazu(daten)

    _durchlaufen(archiv, name, sammler, anfang=anfang, ende=ende, zeichen=zeichen)


def _nummeriert(namen: set[str], muster: str) -> list[str]:
    """Teile wie ``ppt/slides/slide10.xml`` in der Reihenfolge ihrer Nummer."""
    treffer = [(int(m.group(1) or 0), name) for name in namen if (m := re.fullmatch(muster, name))]
    return [name for _, name in sorted(treffer)]


def _word(archiv: zipfile.ZipFile, namen: set[str], sammler: _Sammler) -> None:
    _absaetze(archiv, "word/document.xml", sammler, nur_t=True)
    for teil in ("footnotes", "endnotes", "header", "footer"):
        for name in _nummeriert(namen, rf"word/{teil}(\d*)\.xml"):
            sammler.dazu("\n")
            _absaetze(archiv, name, sammler, nur_t=True)


def _powerpoint(archiv: zipfile.ZipFile, namen: set[str], sammler: _Sammler) -> None:
    for name in _nummeriert(namen, r"ppt/slides/slide(\d+)\.xml"):
        _absaetze(archiv, name, sammler, nur_t=True)
        sammler.dazu("\n")


def _opendocument(archiv: zipfile.ZipFile, namen: set[str], sammler: _Sammler) -> None:
    _absaetze(archiv, "content.xml", sammler, nur_t=False)


def _zeichenketten(archiv: zipfile.ZipFile, namen: set[str], sammler: _Sammler) -> list[str]:
    """Gemeinsame Zeichenketten der Zellen (``xl/sharedStrings.xml``)."""
    if "xl/sharedStrings.xml" not in namen:
        return []
    ketten: list[str] = []
    teile: list[str] = []
    summe = 0
    offen = False

    def anfang(element: str, attribute: dict[str, str]) -> None:
        nonlocal offen
        offen = element == "t"

    def ende(element: str) -> None:
        nonlocal offen, summe
        offen = False
        if element == "si":
            kette = "".join(teile)
            teile.clear()
            ketten.append(kette)
            summe += len(kette)
            if summe > MAX_SHARED_CHARS:
                raise _GrenzeError

    def zeichen(daten: str) -> None:
        if offen:
            teile.append(daten)

    _durchlaufen(archiv, "xl/sharedStrings.xml", sammler, anfang=anfang, ende=ende, zeichen=zeichen)
    return ketten


def _blattnamen(archiv: zipfile.ZipFile, namen: set[str], sammler: _Sammler) -> list[str]:
    """Namen der Tabellenblätter in ihrer Reihenfolge; ausgeblendete zählen mit, sie stehen auch in der Datei."""
    blaetter: list[str] = []

    def anfang(element: str, attribute: dict[str, str]) -> None:
        if element == "sheet":
            blaetter.append(attribute.get("name", ""))

    if "xl/workbook.xml" in namen:
        _durchlaufen(archiv, "xl/workbook.xml", sammler, anfang=anfang)
    return blaetter


def _excel(archiv: zipfile.ZipFile, namen: set[str], sammler: _Sammler) -> None:
    blaetter = _blattnamen(archiv, namen, sammler)
    ketten = _zeichenketten(archiv, namen, sammler)
    for nummer, name in enumerate(_nummeriert(namen, r"xl/worksheets/sheet(\d+)\.xml")):
        if nummer < len(blaetter):
            sammler.dazu(f"{blaetter[nummer]}\n")
        _blatt(archiv, name, ketten, sammler)
        sammler.dazu("\n")


def _blatt(archiv: zipfile.ZipFile, name: str, ketten: list[str], sammler: _Sammler) -> None:
    """Ein Tabellenblatt: je Zeile eine Zeile, Zellen mit Tabulator; Formeln stehen mit ihrem Ergebnis da."""
    art = ""
    wert: list[str] = []
    offen = False

    def anfang(element: str, attribute: dict[str, str]) -> None:
        nonlocal art, offen
        if element == "c":
            art = attribute.get("t", "")
            wert.clear()
        offen = element in ("v", "t")

    def ende(element: str) -> None:
        nonlocal offen
        offen = False
        if element == "row":
            sammler.dazu("\n")
        elif element == "c" and wert:
            text = "".join(wert)
            if art == "s":
                nummer = int(text) if text.isdecimal() else -1
                text = ketten[nummer] if 0 <= nummer < len(ketten) else ""
            if text and art not in ("e", "b"):
                sammler.dazu(f"{text}\t")

    def zeichen(daten: str) -> None:
        if offen:
            wert.append(daten)

    _durchlaufen(archiv, name, sammler, anfang=anfang, ende=ende, zeichen=zeichen)


#: Kennzeichnender Teil des Archivs → Leser
_ARTEN: Final[tuple[tuple[str, Callable[[zipfile.ZipFile, set[str], _Sammler], None]], ...]] = (
    ("word/document.xml", _word),
    ("xl/workbook.xml", _excel),
    ("ppt/presentation.xml", _powerpoint),
    ("content.xml", _opendocument),
)


def ist_archiv(anfang: bytes) -> bool:
    """Beginnt die Datei wie ein ZIP-Archiv? Nur dann lohnt ``office_text``."""
    return anfang[:4] == ZIP_ANFANG


def office_text(source: Path | bytes) -> OfficeText | None:
    """
    Text einer Office-Datei; ``None``, wenn das Archiv keine Office-Datei ist. ``OfficeNichtLesbarError``, wenn es
    beschädigt ist. Mit Kennwort geschützte Office-Dateien sind keine ZIP-Archive und kommen hier nicht an.
    """
    sammler = _Sammler()
    try:
        with zipfile.ZipFile(io.BytesIO(source) if isinstance(source, bytes) else source) as archiv:
            namen = set(archiv.namelist())
            leser = next((leser for teil, leser in _ARTEN if teil in namen), None)
            if leser is None:
                return None
            try:
                leser(archiv, namen, sammler)
            except _GrenzeError:
                return OfficeText(sammler.text()[:MAX_TEXT_CHARS], gekuerzt=True)
    except OfficeNichtLesbarError:
        raise
    except (
        zipfile.BadZipFile,
        zlib.error,
        expat.ExpatError,
        EOFError,
        KeyError,
        NotImplementedError,
        OSError,
        RuntimeError,
        # Eine Nummer mit Tausenden Ziffern, als Zelle oder im Namen eines Teils
        ValueError,
    ) as fehler:
        raise OfficeNichtLesbarError(type(fehler).__name__) from fehler
    return OfficeText(sammler.text())
