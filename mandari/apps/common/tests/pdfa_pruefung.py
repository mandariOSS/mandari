# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Testhilfe: prüft ein PDF auf das, was PDF/A-2b verlangt und ``apps.common.pdfa`` herstellt (Issue #1795).

Die vollständige Prüfung macht veraPDF (``docker run verapdf/cli --flavour 2b``); sie braucht Java und läuft nicht in den
Tests. Hier steht jeder Punkt, den die Umwandlung selbst setzt oder den eine neue Vorlage verletzen könnte.
"""

from __future__ import annotations

import io
from typing import Any

from pypdf import PdfReader
from pypdf.generic import ContentStream

#: Befehle, die Text setzen
_TEXT = {b"Tj", b"TJ", b"'", b'"'}


def _schriften(seite: Any, leser: PdfReader) -> dict[str, Any]:
    """
    Schriften, in denen auf einer Seite Text steht, samt denen eingebetteter Formulare. reportlab wählt vor jedem
    Aufzählungszeichen kurz Helvetica; ohne Text darin ist das zulässig.
    """
    gefunden: dict[str, Any] = {}

    def sammeln(mittel: Any, inhalt: Any) -> None:
        mittel = mittel.get_object() if mittel is not None else {}
        gesetzt, gewaehlt = set(), None
        for werte, befehl in ContentStream(inhalt, leser).operations if inhalt is not None else ():
            if befehl == b"Tf":
                gewaehlt = werte[0]
            elif befehl in _TEXT:
                gesetzt.add(gewaehlt)
        for name, schrift in (mittel.get("/Font") or {}).items():
            if name in gesetzt:
                schrift = schrift.get_object()
                gefunden[str(schrift["/BaseFont"])] = schrift
        for ding in (mittel.get("/XObject") or {}).values():
            ding = ding.get_object()
            if ding.get("/Subtype") == "/Form":
                sammeln(ding.get("/Resources"), ding)

    sammeln(seite.get("/Resources"), seite.get_contents())
    return gefunden


def _eingebettet(schrift: Any) -> bool:
    if nachfahren := schrift.get("/DescendantFonts"):
        schrift = nachfahren.get_object()[0].get_object()
    beschreibung = schrift.get("/FontDescriptor")
    return beschreibung is not None and any(
        name in beschreibung.get_object() for name in ("/FontFile", "/FontFile2", "/FontFile3")
    )


def abweichungen(pdf: bytes) -> list[str]:
    """Was PDF/A-2b entgegensteht; leer = in Ordnung."""
    leser = PdfReader(io.BytesIO(pdf))
    wurzel: Any = leser.trailer["/Root"]
    probleme = []
    if leser.is_encrypted:
        probleme.append("verschlüsselt")
    if "/ID" not in leser.trailer:
        probleme.append("Dateikennung fehlt")
    xmp = wurzel["/Metadata"].get_object().get_data().decode("utf-8") if "/Metadata" in wurzel else ""
    if "<pdfaid:part>2</pdfaid:part>" not in xmp or "<pdfaid:conformance>B</pdfaid:conformance>" not in xmp:
        probleme.append("Kennzeichen PDF/A-2b fehlt in den Metadaten")
    absichten = [absicht.get_object() for absicht in wurzel.get("/OutputIntents", [])]
    if [absicht.get("/S") for absicht in absichten] != ["/GTS_PDFA1"] or "/DestOutputProfile" not in absichten[0]:
        probleme.append("Ausgabeabsicht mit Farbprofil fehlt")
    if any(name in wurzel for name in ("/OpenAction", "/AA")) or "/JavaScript" in (wurzel.get("/Names") or {}):
        probleme.append("Aktionen oder Skripte")
    for nummer, seite in enumerate(leser.pages, start=1):
        for name, schrift in _schriften(seite, leser).items():
            if not _eingebettet(schrift):
                probleme.append(f"Seite {nummer}: Schrift {name} nicht eingebettet")
        for anmerkung in seite.get("/Annots") or ():
            if anmerkung.get_object().get("/F") != 4:
                probleme.append(f"Seite {nummer}: Anmerkung nicht zum Drucken gekennzeichnet")
    return probleme
