# SPDX-License-Identifier: AGPL-3.0-or-later
"""Kleinste Excel- und PowerPoint-Dateien, die LibreOffice öffnet (Issue #1774)."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterable, Sequence

KOPF = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
PAKET = "http://schemas.openxmlformats.org/package/2006"
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
TABELLE = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
FOLIE = (
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
    f'xmlns:r="{OFFICE}"'
)
LEERER_BAUM = '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>'
FARBEN = " ".join(
    f'{rolle}="{farbe}"'
    for rolle, farbe in (
        ("bg1", "lt1"),
        ("tx1", "dk1"),
        ("bg2", "lt2"),
        ("tx2", "dk2"),
        *((name, name) for name in (*(f"accent{nummer}" for nummer in range(1, 7)), "hlink", "folHlink")),
    )
)


def _verweise(*ziele: tuple[str, str]) -> str:
    zeilen = "".join(
        f'<Relationship Id="rId{nummer}" Type="{OFFICE}/{art}" Target="{ziel}"/>'
        for nummer, (art, ziel) in enumerate(ziele, start=1)
    )
    return f'{KOPF}<Relationships xmlns="{PAKET}/relationships">{zeilen}</Relationships>'


def _packen(arten: dict[str, str], teile: dict[str, str]) -> bytes:
    """``arten``: Teil → Inhaltstyp hinter ``application/vnd.openxmlformats-officedocument.``"""
    typen = "".join(
        f'<Override PartName="/{teil}" ContentType="application/vnd.openxmlformats-officedocument.{art}+xml"/>'
        for teil, art in arten.items()
    )
    inhalt = (
        f'{KOPF}<Types xmlns="{PAKET}/content-types">'
        f'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        f'<Default Extension="xml" ContentType="application/xml"/>{typen}</Types>'
    )
    puffer = io.BytesIO()
    with zipfile.ZipFile(puffer, "w", zipfile.ZIP_DEFLATED) as archiv:
        for name, text in {"[Content_Types].xml": inhalt, **teile}.items():
            archiv.writestr(name, text)
    return puffer.getvalue()


def excel(blatt: str, zeilen: Iterable[Sequence[str | int]]) -> bytes:
    """Arbeitsmappe mit einem Tabellenblatt."""

    def zelle(wert: str | int) -> str:
        return f"<c><v>{wert}</v></c>" if isinstance(wert, int) else f'<c t="inlineStr"><is><t>{wert}</t></is></c>'

    daten = "".join(f"<row>{''.join(map(zelle, zeile))}</row>" for zeile in zeilen)
    return _packen(
        {"xl/workbook.xml": "spreadsheetml.sheet.main", "xl/worksheets/sheet1.xml": "spreadsheetml.worksheet"},
        {
            "_rels/.rels": _verweise(("officeDocument", "xl/workbook.xml")),
            "xl/workbook.xml": (
                f'<workbook {TABELLE} xmlns:r="{OFFICE}"><sheets>'
                f'<sheet name="{blatt}" sheetId="1" r:id="rId1"/></sheets></workbook>'
            ),
            "xl/_rels/workbook.xml.rels": _verweise(("worksheet", "worksheets/sheet1.xml")),
            "xl/worksheets/sheet1.xml": f"<worksheet {TABELLE}><sheetData>{daten}</sheetData></worksheet>",
        },
    )


def powerpoint(titel: str, text: str) -> bytes:
    """Präsentation mit einer Folie aus Titel und Text."""

    def feld(nummer: int, oben: int, hoehe: int, inhalt: str, grad: int) -> str:
        return (
            f'<p:sp><p:nvSpPr><p:cNvPr id="{nummer}" name="Feld {nummer}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="600000" y="{oben}"/><a:ext cx="7900000" cy="{hoehe}"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr><p:txBody><a:bodyPr/><a:p><a:r>'
            f'<a:rPr lang="de-DE" sz="{grad}"/><a:t>{inhalt}</a:t></a:r></a:p></p:txBody></p:sp>'
        )

    def teil(element: str, felder: str = "", rest: str = "") -> str:
        baum = f"<p:cSld><p:spTree>{LEERER_BAUM}{felder}</p:spTree></p:cSld>"
        return f"<p:{element} {FOLIE}>{baum}{rest}</p:{element}>"

    master, layout, folie = (
        "ppt/slideMasters/slideMaster1.xml",
        "ppt/slideLayouts/slideLayout1.xml",
        "ppt/slides/slide1.xml",
    )
    return _packen(
        {
            "ppt/presentation.xml": "presentationml.presentation.main",
            master: "presentationml.slideMaster",
            layout: "presentationml.slideLayout",
            folie: "presentationml.slide",
        },
        {
            "_rels/.rels": _verweise(("officeDocument", "ppt/presentation.xml")),
            "ppt/presentation.xml": (
                f'<p:presentation {FOLIE}><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/>'
                '</p:sldMasterIdLst><p:sldIdLst><p:sldId id="256" r:id="rId2"/></p:sldIdLst>'
                '<p:sldSz cx="9144000" cy="5143500"/><p:notesSz cx="6858000" cy="9144000"/></p:presentation>'
            ),
            "ppt/_rels/presentation.xml.rels": _verweise(
                ("slideMaster", "slideMasters/slideMaster1.xml"), ("slide", "slides/slide1.xml")
            ),
            master: teil(
                "sldMaster",
                rest=f"<p:clrMap {FARBEN}/><p:sldLayoutIdLst>"
                '<p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst>',
            ),
            "ppt/slideMasters/_rels/slideMaster1.xml.rels": _verweise(
                ("slideLayout", "../slideLayouts/slideLayout1.xml")
            ),
            layout: teil("sldLayout"),
            "ppt/slideLayouts/_rels/slideLayout1.xml.rels": _verweise(
                ("slideMaster", "../slideMasters/slideMaster1.xml")
            ),
            folie: teil("sld", feld(2, 500000, 900000, titel, 3200) + feld(3, 1700000, 3000000, text, 2000)),
            "ppt/slides/_rels/slide1.xml.rels": _verweise(("slideLayout", "../slideLayouts/slideLayout1.xml")),
        },
    )
