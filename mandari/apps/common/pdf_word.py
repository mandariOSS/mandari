# SPDX-License-Identifier: AGPL-3.0-or-later
"""
PDF aus Word über LibreOffice (Gotenberg, Issue #1902).

Für Dokumente aus einer Word-Hausvorlage: Nur LibreOffice setzt Briefkopf, Fußzeile und Schriften so, wie sie in der Datei
stehen. Der Dienst ist derselbe wie für Chromium (``pdf_chromium.py``), im Image mit LibreOffice. Er startet LibreOffice
bei Bedarf, führt keine Makros aus und ruft keine fremden Adressen ab (docker-compose.yml).

Das PDF ist getaggt und nach PDF/UA-1 gekennzeichnet, damit Vorleseprogramme Überschriften und Tabellen erkennen.
"""

from __future__ import annotations

from .pdf_chromium import ChromiumNichtVerfuegbarError, senden, verfuegbar

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

#: Felder von Gotenberg 9: Ohne ``nativeTaggedPdf`` entsteht kein getaggtes PDF
_FELDER = {"nativeTaggedPdf": "true", "nativePdfua": "PDF/UA-1", "exportFormFields": "false"}


class WordPdfNichtMoeglichError(RuntimeError):
    """Kein Dienst eingerichtet, Image ohne LibreOffice (404) oder die Umwandlung ist gescheitert."""


def docx_zu_pdf(daten: bytes) -> bytes:
    """Word-Datei als PDF; ``WordPdfNichtMoeglichError``, dann nimmt der Aufrufer das Layout von mandari."""
    if not verfuegbar():
        raise WordPdfNichtMoeglichError("GOTENBERG_URL ist nicht gesetzt")
    try:
        return senden("libreoffice/convert", _FELDER, [("dokument.docx", daten, DOCX)])
    except ChromiumNichtVerfuegbarError as fehler:
        raise WordPdfNichtMoeglichError(str(fehler)) from fehler
