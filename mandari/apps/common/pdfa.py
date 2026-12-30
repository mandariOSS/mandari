# SPDX-License-Identifier: AGPL-3.0-or-later
"""
PDF/A-2b für das Archiv (Issue #1795): Niederschriften und Beschlussauszüge im Gesamtexport.

``html_to_pdfa`` setzt dasselbe HTML wie ``apps.common.pdf.html_to_pdf`` und erfüllt dazu, was ISO 19005-2 (Stufe B)
verlangt: alle Schriften eingebettet (Carlito statt der Standardschriften des Betrachters), Farbraum sRGB als
Ausgabeabsicht, Metadaten als XMP und eine Dateikennung. Geprüft mit veraPDF; der Test
(``apps/common/tests/test_pdfa.py``) prüft dieselben Punkte ohne dieses Programm.
"""

from __future__ import annotations

import hashlib
import io
import re
from datetime import UTC, datetime
from functools import cache
from html import escape
from pathlib import Path
from typing import Any, Final

from django.conf import settings

from .pdf import html_to_pdf

#: Name der eingebetteten Schrift im HTML und bei reportlab
SCHRIFT: Final = "mandari-archiv"
_SCHNITTE: Final = {(0, 0): "400", (0, 1): "400-kursiv", (1, 0): "700", (1, 1): "700-kursiv"}
# ``list-style-type: punkt`` kennt die Bibliothek nicht und setzt „•“ aus der Schrift des Textes, statt aus „Symbol“
_STIL: Final = (
    f'<style type="text/css">*, pre, code, kbd, samp, tt {{ font-family: "{SCHRIFT}" !important; }} '
    "ul, ul li { list-style-type: punkt !important; }</style>"
)
#: Zeichen, die der Schrift fehlen; sonst blieben an der Stelle Lücken
_ERSATZ: Final = str.maketrans({"☐": "[ ]", "☑": "[x]", "☒": "[x]", "✓": "[x]", "✔": "[x]", "✗": "[ ]", "→": "->"})
#: Eigene Angaben im Dokument, die den Stil oben übergingen
_EIGENE_SCHRIFT: Final = re.compile(r"(?:font-family|list-style(?:-type)?)\s*:[^;}]*;?", re.IGNORECASE)
_STILANGABE: Final = re.compile(r"""\bstyle\s*=\s*(?:"[^"]*"|'[^']*')""", re.IGNORECASE)
_STILBLOCK: Final = re.compile(r"<style\b.*?</style>", re.IGNORECASE | re.DOTALL)
_FONT_FACE: Final = re.compile(r"""(<font\b[^>]*?)\s+face\s*=\s*(?:"[^"]*"|'[^']*')""", re.IGNORECASE)

_XMP: Final = """<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about="" xmlns:pdfaid="http://www.aiim.org/pdfa/ns/id/"
    xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:xmp="http://ns.adobe.com/xap/1.0/"
    xmlns:pdf="http://ns.adobe.com/pdf/1.3/">
   <pdfaid:part>2</pdfaid:part>
   <pdfaid:conformance>B</pdfaid:conformance>
   <dc:format>application/pdf</dc:format>
   <dc:title><rdf:Alt><rdf:li xml:lang="x-default">{titel}</rdf:li></rdf:Alt></dc:title>
   <xmp:CreateDate>{zeit}</xmp:CreateDate>
   <xmp:ModifyDate>{zeit}</xmp:ModifyDate>
   <xmp:CreatorTool>mandari</xmp:CreatorTool>
   <pdf:Producer>mandari</pdf:Producer>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
<?xpacket end="r"?>"""


@cache
def _schrift_anmelden() -> None:
    """Carlito einmal je Prozess bei reportlab und xhtml2pdf anmelden."""
    from reportlab.lib.fonts import addMapping
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from xhtml2pdf import default

    ordner = Path(settings.BASE_DIR) / "static" / "vendor" / "schriften" / "carlito"
    for (fett, kursiv), schnitt in _SCHNITTE.items():
        name = SCHRIFT if schnitt == "400" else f"{SCHRIFT}-{schnitt}"
        pdfmetrics.registerFont(TTFont(name, str(ordner / f"carlito-{schnitt}.ttf")))
        addMapping(SCHRIFT, fett, kursiv, name)
    default.DEFAULT_FONT[SCHRIFT] = SCHRIFT


@cache
def _srgb() -> bytes:
    """ICC-Profil sRGB."""
    from PIL import ImageCms

    return bytes(ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes())


def _eine_schrift(html: str) -> str:
    """Alle Angaben zur Schrift durch die eingebettete ersetzen, Zeichen ohne Entsprechung umschreiben."""

    def ohne_schrift(treffer: re.Match[str]) -> str:
        angabe = treffer[0]
        if angabe[:1] == "<":
            return _EIGENE_SCHRIFT.sub("", angabe)
        anfang, zeichen = angabe.split(angabe[-1], 1)[0], angabe[-1]
        inhalt = angabe[len(anfang) + 1 : -1]
        return f"{anfang}{zeichen}{_EIGENE_SCHRIFT.sub('', inhalt)}{zeichen}"

    html = _STILANGABE.sub(ohne_schrift, _STILBLOCK.sub(ohne_schrift, html.translate(_ERSATZ)))
    html = _FONT_FACE.sub(r"\1", html)
    return re.sub(r"</head>", lambda treffer: _STIL + treffer[0], html, count=1, flags=re.IGNORECASE)


def html_to_pdfa(html: str, *, titel: str, zeitpunkt: datetime | None = None) -> bytes:
    """HTML-Dokument als PDF/A-2b; ``titel`` steht in den Metadaten."""
    from reportlab import rl_config

    _schrift_anmelden()
    # reportlab beginnt jede Seite mit dieser Schrift, auch wenn sie dort nie vorkommt; die Vorgabe (Helvetica) wäre
    # nicht eingebettet. Entsteht im selben Augenblick ein anderes PDF, enthält es die Schrift ebenso, sonst ändert
    # sich daran nichts.
    vorher = rl_config.canvas_basefontname
    rl_config.canvas_basefontname = SCHRIFT
    try:
        pdf = html_to_pdf(_eine_schrift(html))
    finally:
        rl_config.canvas_basefontname = vorher
    return als_pdfa(pdf, titel=titel, zeitpunkt=zeitpunkt or datetime.now(UTC))


def als_pdfa(pdf: bytes, *, titel: str, zeitpunkt: datetime) -> bytes:
    """Ausgabeabsicht, XMP und Kennung ergänzen; Schriften und Farben müssen schon stimmen."""
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import (
        ArrayObject,
        ByteStringObject,
        DictionaryObject,
        NameObject,
        NumberObject,
        StreamObject,
        TextStringObject,
    )

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf)))
    writer.pdf_header = "%PDF-1.7"
    zeitpunkt = zeitpunkt.astimezone(UTC).replace(microsecond=0)

    # Verweise brauchen das Kennzeichen „drucken“, sonst wären sie auf dem Ausdruck nicht zu sehen
    for seite in writer.pages:
        for anmerkung in seite.get("/Annots") or ():
            anmerkung.get_object()[NameObject("/F")] = NumberObject(4)

    profil = StreamObject()
    profil.set_data(_srgb())
    profil[NameObject("/N")] = NumberObject(3)
    absicht = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/OutputIntent"),
            NameObject("/S"): NameObject("/GTS_PDFA1"),
            NameObject("/OutputConditionIdentifier"): TextStringObject("sRGB IEC61966-2.1"),
            NameObject("/Info"): TextStringObject("sRGB IEC61966-2.1"),
            NameObject("/DestOutputProfile"): writer._add_object(profil.flate_encode()),
        }
    )
    wurzel: Any = writer._root_object
    wurzel[NameObject("/OutputIntents")] = ArrayObject([writer._add_object(absicht)])

    # XMP bleibt unkomprimiert, damit Archivsysteme es ohne PDF-Bibliothek finden
    xmp = StreamObject()
    xmp.set_data(_XMP.format(titel=escape(titel, quote=False), zeit=zeitpunkt.isoformat()).encode("utf-8"))
    xmp[NameObject("/Type")] = NameObject("/Metadata")
    xmp[NameObject("/Subtype")] = NameObject("/XML")
    wurzel[NameObject("/Metadata")] = writer._add_object(xmp)

    # Die alten Angaben im Dokument müssen zum XMP passen
    datum = f"D:{zeitpunkt:%Y%m%d%H%M%S}+00'00'"
    writer.metadata = {
        "/Title": titel,
        "/Creator": "mandari",
        "/Producer": "mandari",
        "/CreationDate": datum,
        "/ModDate": datum,
    }
    kennung = ByteStringObject(hashlib.sha256(pdf).digest()[:16])
    writer._ID = ArrayObject([kennung, kennung])  # type: ignore[attr-defined]
    ausgabe = io.BytesIO()
    writer.write(ausgabe)
    return ausgabe.getvalue()
