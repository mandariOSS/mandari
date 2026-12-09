# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Wasserzeichen „Entwurf“ in Word und OpenDocument (Issue #1600, Befehl ``work.document.set_draft_mark``).

Im Editor und im PDF über die Satz-Kette steht das Wasserzeichen als SVG auf jedem Seitenbogen (``frontend/satz/boegen.ts``).
Die Office-Formate bekommen es so, wie Word und LibreOffice es selbst anlegen, damit es dort auch bearbeitbar bleibt:

- **Word:** die Textform „PowerPlusWaterMarkObject“ in der Kopfzeile jeder Seite (VML, wie „Entwurf“ unter Entwurf ›
  Wasserzeichen): schräg, hellgrau, halb durchsichtig, hinter dem Text.
- **OpenDocument:** ein blasses Hintergrundbild der Seite (PNG, schräger Schriftzug), das LibreOffice hinter dem Text
  zeigt und druckt.
"""

from __future__ import annotations

import io
import math
from typing import Any, Final

#: Text des Wasserzeichens eines als Entwurf gekennzeichneten Dokuments
ENTWURF: Final = "Entwurf"
#: Farbe des Schriftzugs (hellgrau) und Deckkraft, wie im Editor (``.satz-wasserzeichen``)
FARBE: Final = (107, 114, 128)
DECKKRAFT: Final = 0.16

# Formtyp 136 (Textform „Klartext“) mit den Formeln, die Word selbst schreibt
_VML_FORMTYP = (
    '<v:shapetype id="_x0000_t136" coordsize="21600,21600" o:spt="136" adj="10800" '
    'path="m@7,l@8,m@5,21600l@6,21600e"><v:formulas>'
    '<v:f eqn="sum #0 0 10800"/><v:f eqn="prod #0 2 1"/><v:f eqn="sum 21600 0 @1"/><v:f eqn="sum 0 0 @2"/>'
    '<v:f eqn="sum 21600 0 @3"/><v:f eqn="if @0 @3 0"/><v:f eqn="if @0 21600 @1"/><v:f eqn="if @0 0 @2"/>'
    '<v:f eqn="if @0 @4 21600"/><v:f eqn="mid @5 @6"/><v:f eqn="mid @8 @5"/><v:f eqn="mid @7 @8"/>'
    '<v:f eqn="mid @6 @7"/><v:f eqn="sum @6 0 @5"/></v:formulas>'
    '<v:path textpathok="t" o:connecttype="custom" o:connectlocs="@9,0;@10,10800;@11,21600;@12,10800" '
    'o:connectangles="270,180,90,0"/><v:textpath on="t" fitshape="t"/>'
    '<v:handles><v:h position="#0,bottomRight" xrange="6629,14971"/></v:handles>'
    '<o:lock v:ext="edit" text="t" shapetype="t"/></v:shapetype>'
)
_NAMENSRAEUME = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:v="urn:schemas-microsoft-com:vml" '
    'xmlns:o="urn:schemas-microsoft-com:office:office" '
    'xmlns:w10="urn:schemas-microsoft-com:office:word"'
)


def _vml_lauf(text: str, nummer: int, breite_pt: float, schrift: str) -> str:
    from xml.sax.saxutils import quoteattr

    hoehe_pt = breite_pt / 4
    farbe = "".join(f"{anteil:02x}" for anteil in FARBE)
    stil = (
        f"position:absolute;margin-left:0;margin-top:0;width:{breite_pt:.0f}pt;height:{hoehe_pt:.0f}pt;"
        "rotation:315;z-index:-251657216;mso-position-horizontal:center;mso-position-horizontal-relative:margin;"
        "mso-position-vertical:center;mso-position-vertical-relative:margin"
    )
    return (
        f"<w:r {_NAMENSRAEUME}><w:rPr><w:noProof/></w:rPr><w:pict>{_VML_FORMTYP if nummer == 1 else ''}"
        f'<v:shape id="PowerPlusWaterMarkObject{nummer}" o:spid="_x0000_s{2048 + nummer}" type="#_x0000_t136" '
        f'style="{stil}" o:allowincell="f" fillcolor="#{farbe}" stroked="f">'
        f'<v:fill opacity="{DECKKRAFT * 2:.2f}"/>'
        f"<v:textpath style={quoteattr(f'font-family:{schrift};font-size:1pt')} string={quoteattr(text)}/>"
        '<w10:wrap anchorx="margin" anchory="margin"/></v:shape></w:pict></w:r>'
    )


def docx_wasserzeichen(doc: Any, text: str = ENTWURF, *, schrift: str = "Arial") -> None:
    """Wasserzeichen in die Kopfzeilen aller Abschnitte (auch der eigenen ersten Seite, wenn es eine gibt)."""
    from docx.oxml import parse_xml

    nummer = 0
    for section in doc.sections:
        breite_pt = (section.page_width - section.left_margin - section.right_margin) / 12700
        koepfe = [section.header]
        if section.different_first_page_header_footer:
            koepfe.append(section.first_page_header)
        for kopf in koepfe:
            kopf.is_linked_to_previous = False
            absatz = kopf.paragraphs[0] if kopf.paragraphs else kopf.add_paragraph()
            nummer += 1
            absatz._p.append(parse_xml(_vml_lauf(text, nummer, breite_pt, schrift)))


def png_wasserzeichen(breite_mm: float = 210, hoehe_mm: float = 297, text: str = ENTWURF, *, dpi: int = 150) -> bytes:
    """Seite als durchsichtiges PNG mit dem schrägen Schriftzug (wie im Editor auf 70 % der Diagonale)."""
    from PIL import Image, ImageDraw, ImageFont

    breite, hoehe = round(breite_mm / 25.4 * dpi), round(hoehe_mm / 25.4 * dpi)
    diagonale = math.hypot(breite, hoehe)
    ziel = diagonale * 0.7
    groesse = 100
    schrift = ImageFont.load_default(size=groesse)
    laenge = ImageDraw.Draw(Image.new("L", (1, 1))).textlength(text, font=schrift)
    groesse = max(10, round(groesse * ziel / max(laenge, 1)))
    schrift = ImageFont.load_default(size=groesse)
    links, oben, rechts, unten = ImageDraw.Draw(Image.new("L", (1, 1))).textbbox((0, 0), text, font=schrift)
    band = Image.new("RGBA", (round(rechts - links) + 20, round(unten - oben) + 20), (0, 0, 0, 0))
    ImageDraw.Draw(band).text((10 - links, 10 - oben), text, font=schrift, fill=(*FARBE, round(255 * DECKKRAFT)))
    winkel = math.degrees(math.atan2(hoehe, breite))
    band = band.rotate(winkel, expand=True, resample=Image.Resampling.BICUBIC)
    seite = Image.new("RGBA", (breite, hoehe), (0, 0, 0, 0))
    seite.alpha_composite(band, ((breite - band.width) // 2, (hoehe - band.height) // 2))
    puffer = io.BytesIO()
    seite.save(puffer, format="PNG", optimize=True)
    return puffer.getvalue()
