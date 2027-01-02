# SPDX-License-Identifier: AGPL-3.0-or-later
"""
PDF aus Office-Dateien über LibreOffice (Gotenberg): Dokumente aus einer Word-Hausvorlage (Issue #1902) und
Office-Anlagen im Sitzungsdienst (Issue #1774).

Nur LibreOffice setzt Briefkopf, Fußzeile und Schriften so, wie sie in der Datei stehen. Der Dienst ist derselbe wie für
Chromium (``pdf_chromium.py``), im Image mit LibreOffice. Er startet LibreOffice bei Bedarf, führt keine Makros aus und
ruft keine fremden Adressen ab (docker-compose.yml).

Das PDF ist getaggt und nach PDF/UA-1 gekennzeichnet, damit Vorleseprogramme Überschriften und Tabellen erkennen.
"""

from __future__ import annotations

import json
from pathlib import PurePosixPath
from typing import Final

from .pdf_chromium import ChromiumNichtVerfuegbarError, senden, verfuegbar

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

#: Felder von Gotenberg 9: Ohne ``nativeTaggedPdf`` entsteht kein getaggtes PDF
_FELDER = {"nativeTaggedPdf": "true", "nativePdfua": "PDF/UA-1", "exportFormFields": "false"}

_ZIP: Final = b"PK\x03\x04"
#: Alte Binärformate – und jede mit Kennwort geschützte neue Office-Datei
_OLE: Final = b"\xd0\xcf\x11\xe0"
_RTF: Final = b"{\\rtf"

#: Endungen, die LibreOffice umwandelt, mit den möglichen Dateianfängen. Der Anfang zählt: LibreOffice läse eine
#: beliebige Datei sonst als Text und machte Zeichensalat daraus.
ENDUNGEN: Final[dict[str, tuple[bytes, ...]]] = {
    ".docx": (_ZIP,),
    ".xlsx": (_ZIP,),
    ".pptx": (_ZIP,),
    ".odt": (_ZIP,),
    ".ods": (_ZIP,),
    ".odp": (_ZIP,),
    ".doc": (_OLE, _RTF),
    ".xls": (_OLE,),
    ".ppt": (_OLE,),
    ".rtf": (_RTF,),
}


class WordPdfNichtMoeglichError(RuntimeError):
    """
    Kein Dienst eingerichtet, Image ohne LibreOffice (404) oder die Umwandlung ist gescheitert. ``endgueltig``: Es liegt
    an der Datei (beschädigt, geschützt, kein Office-Format); ein neuer Versuch bringt nichts.
    """

    def __init__(self, grund: str, *, endgueltig: bool = False) -> None:
        super().__init__(grund)
        self.endgueltig = endgueltig


def endung(name: str) -> str:
    """Endung eines Dateinamens in Kleinbuchstaben, mit Punkt."""
    return PurePosixPath(name.replace("\\", "/")).suffix.lower()


def office_zu_pdf(daten: bytes, name: str, *, titel: str = "") -> bytes:
    """
    Office-Datei als PDF; die Art steht in der Endung von ``name``. An den Dienst geht nur sie, nie der Dateiname.
    ``titel`` ist der Titel des PDFs, den Vorleseprogramme nennen (Pflicht in PDF/UA); ohne ihn gilt der der Datei.
    ``WordPdfNichtMoeglichError``, wenn es nicht geht.
    """
    if not verfuegbar():
        raise WordPdfNichtMoeglichError("GOTENBERG_URL ist nicht gesetzt")
    art = endung(name)
    if not daten.startswith(ENDUNGEN.get(art, ())):
        raise WordPdfNichtMoeglichError("kein lesbares Office-Format", endgueltig=True)
    felder = dict(_FELDER)
    if titel:
        felder["stages"] = json.dumps([{"op": "set-metadata", "title": titel}])
    try:
        return senden("libreoffice/convert", felder, [(f"dokument{art}", daten, "application/octet-stream")])
    except ChromiumNichtVerfuegbarError as fehler:
        raise WordPdfNichtMoeglichError(str(fehler), endgueltig=fehler.status == 400) from fehler


def docx_zu_pdf(daten: bytes) -> bytes:
    """Word-Datei als PDF; ``WordPdfNichtMoeglichError``, dann nimmt der Aufrufer das Layout von mandari."""
    return office_zu_pdf(daten, "dokument.docx")
