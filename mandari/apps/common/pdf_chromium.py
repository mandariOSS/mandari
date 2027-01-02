# SPDX-License-Identifier: AGPL-3.0-or-later
"""
PDF aus HTML über headless Chromium (Gotenberg, Issue #1584).

Für Dokumente, deren Seiten die Satz-Kette setzt (frontend/satz/): Dieselbe Kette läuft im Editor und hier im
Chromium; deshalb brechen Zeilen und Seiten im PDF genau wie in der Seitenansicht des Editors um.

Der Dienst bekommt alle Dateien mit (HTML, Skripte, Schriften, Stile) und lädt nichts nach; er läuft in einem eigenen
Container ohne Zugriff nach außen (docker-compose.yml: ``--chromium-allow-list`` nur für die hochgeladenen Dateien).
Ohne ``GOTENBERG_URL`` oder bei einem Fehler meldet :func:`html_zu_pdf` ``ChromiumNichtVerfuegbarError``; die Aufrufer
nehmen dann den bisherigen Weg (apps/common/pdf.py).
"""

from __future__ import annotations

import logging
import mimetypes
import time

import httpx
from django.conf import settings

from apps.common.metrics import PDF_DOCUMENTS, PDF_DURATION

logger = logging.getLogger(__name__)

#: DIN A4 in Zoll (Gotenberg rechnet in Zoll)
A4_BREITE_ZOLL = 210 / 25.4
A4_HOEHE_ZOLL = 297 / 25.4
#: Größte Antwort (PDF) in Bytes
MAX_PDF_BYTES = 100 * 1024 * 1024


class ChromiumNichtVerfuegbarError(RuntimeError):
    """
    Kein Dienst eingerichtet oder die Umwandlung ist gescheitert; der Aufrufer nimmt den bisherigen Weg. ``status`` ist
    die Antwort des Dienstes, sofern er geantwortet hat: 400 heißt, dass er die Datei nicht lesen kann.
    """

    def __init__(self, grund: str, status: int | None = None) -> None:
        super().__init__(grund)
        self.status = status


def verfuegbar() -> bool:
    return bool(getattr(settings, "GOTENBERG_URL", ""))


def _art(name: str) -> str:
    if name.endswith(".woff2"):
        return "font/woff2"
    if name.endswith(".js"):
        return "text/javascript"
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def html_zu_pdf(dateien: dict[str, bytes], *, warten_auf: str = "window.satzFertig === true") -> bytes:
    """
    ``dateien`` enthält ``index.html`` und alles, was sie lädt, unter flachen Namen (ohne Verzeichnisse). Die Seite
    meldet über ``warten_auf``, dass sie fertig gesetzt ist; eine Ausnahme in ihrer Konsole bricht ab.
    """
    if not verfuegbar():
        raise ChromiumNichtVerfuegbarError("GOTENBERG_URL ist nicht gesetzt")
    if "index.html" not in dateien:
        raise ValueError("index.html fehlt")
    felder = {
        "paperWidth": f"{A4_BREITE_ZOLL:.4f}",
        "paperHeight": f"{A4_HOEHE_ZOLL:.4f}",
        "marginTop": "0",
        "marginBottom": "0",
        "marginLeft": "0",
        "marginRight": "0",
        "preferCssPageSize": "true",
        "printBackground": "true",
        "waitForExpression": warten_auf,
        "failOnConsoleExceptions": "true",
        "skipNetworkIdleEvent": "true",
        # Überschriften, Absätze und Tabellen auszeichnen, damit Vorlesegeräte das PDF gliedern können (#98)
        "nativeTaggedPdf": "true",
    }
    return senden("chromium/convert/html", felder, [(name, inhalt, _art(name)) for name, inhalt in dateien.items()])


def senden(weg: str, felder: dict[str, str], dateien: list[tuple[str, bytes, str]]) -> bytes:
    """
    Dateien (Name, Inhalt, Medientyp) an einen Weg von Gotenberg schicken und das PDF lesen: hier Chromium, in
    ``pdf_word.py`` LibreOffice. ``ChromiumNichtVerfuegbarError`` bei jedem Fehler.
    """
    start = time.perf_counter()
    teile = [("files", datei) for datei in dateien]
    url = f"{settings.GOTENBERG_URL}/forms/{weg}"
    try:
        with (
            httpx.Client(timeout=settings.GOTENBERG_TIMEOUT) as client,
            client.stream("POST", url, data=felder, files=teile) as antwort,
        ):
            status = antwort.status_code
            # Höchstens MAX_PDF_BYTES lesen: Eine größere Antwort wird abgebrochen, nicht erst ganz gepuffert
            teile_pdf: list[bytes] = []
            gelesen = 0
            for stueck in antwort.iter_bytes():
                gelesen += len(stueck)
                if gelesen > MAX_PDF_BYTES:
                    break
                teile_pdf.append(stueck)
    except httpx.HTTPError as fehler:
        PDF_DOCUMENTS.labels(result="failed").inc()
        logger.warning("PDF über %s nicht möglich: %s", weg, type(fehler).__name__)
        raise ChromiumNichtVerfuegbarError(type(fehler).__name__) from fehler
    pdf = b"".join(teile_pdf)
    if status != 200 or not pdf.startswith(b"%PDF") or gelesen > MAX_PDF_BYTES:
        PDF_DOCUMENTS.labels(result="failed").inc()
        # Nur der Status: Der Text der Antwort kann Inhalt des Dokuments wiedergeben
        logger.warning("PDF über %s abgelehnt: HTTP %s", weg, status)
        raise ChromiumNichtVerfuegbarError(f"HTTP {status}", status)
    PDF_DURATION.observe(time.perf_counter() - start)
    PDF_DOCUMENTS.labels(result="ok").inc()
    return pdf
