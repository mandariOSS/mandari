# SPDX-License-Identifier: AGPL-3.0-or-later
"""Treue PDF-Übernahme (Issue #1600): Hintergrund, Fließtext mit Satzmaßen, Seitenzahl, Briefpapier des Dokuments."""

from __future__ import annotations

import ctypes
import html
import io
import math
import re
from itertools import pairwise
from typing import Any

import pypdfium2 as pdfium
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from apps.common import schriften
from apps.common.pdf import overlay_pdf_letterhead
from apps.work.motions import pdf_treu
from apps.work.motions.import_service import MotionImportService
from apps.work.motions.models import Motion, OrganizationLetterhead
from apps.work.motions.satz import satz_konfig
from apps.work.sanitize import sanitize_editor_html

LINKS = 72.0
ABSATZ = (
    "Die Verwaltung wird beauftragt, auf der städtischen Brachfläche an der Ecke Musterweg einen inklusiven "
    "Spielplatz zu planen und dem Ausschuss für Bauen und Verkehr einen Entwurf mit Kostenschätzung vorzulegen. "
    "Kinder und Eltern aus dem Viertel werden an der Planung beteiligt und frühzeitig informiert."
)


def _zeilenumbruch(text: str, breite: float, schrift: str, groesse: float) -> list[str]:
    from reportlab.pdfbase.pdfmetrics import stringWidth

    zeilen: list[str] = []
    aktuell = ""
    for wort in text.split():
        probe = f"{aktuell} {wort}".strip()
        if stringWidth(probe, schrift, groesse) > breite and aktuell:
            zeilen.append(aktuell)
            aktuell = wort
        else:
            aktuell = probe
    zeilen.append(aktuell)
    return zeilen


def _antrag(seiten: int = 2) -> bytes:
    """Antrag wie aus Word: Logo oben, Überschrift, Absätze, nummerierte Liste mit Tabulator, Unterstreichung, Seitenzahl."""
    puffer = io.BytesIO()
    leinwand = canvas.Canvas(puffer, pagesize=A4)
    breite, hoehe = A4
    for seite in range(seiten):
        if seite == 0:
            leinwand.setFillColorRGB(0.2, 0.3, 0.8)
            leinwand.rect(400, hoehe - 120, 120, 60, fill=1, stroke=0)  # „Logo“
            leinwand.setFillColorRGB(0, 0, 0)
        leinwand.setFont("Helvetica", 10)
        leinwand.drawCentredString(breite / 2, hoehe - 40, f"- {seite + 1} -")
        y = hoehe - 170
        leinwand.setFont("Helvetica-Bold", 14)
        leinwand.drawString(LINKS, y, "Antrag: Inklusiver Spielplatz" if seite == 0 else "Begründung")
        y -= 30
        leinwand.setFont("Helvetica", 11)
        for zeile in _zeilenumbruch(ABSATZ, breite - 2 * LINKS, "Helvetica", 11):
            leinwand.drawString(LINKS, y, zeile)
            y -= 14
        y -= 10
        # Liste: „1.“ bei 90, Text bei 108 (hängender Einzug wie Word)
        for nummer in (1, 2):
            zeilen = _zeilenumbruch(ABSATZ, breite - LINKS - 108, "Helvetica", 11)
            leinwand.drawString(90, y, f"{nummer}.")
            for zeile in zeilen:
                leinwand.drawString(108, y, zeile)
                y -= 14
            y -= 4
        y -= 10
        leinwand.drawString(LINKS, y, "Gez. Musterfraktion")
        unterstrichen = "Begründung"
        y -= 24
        leinwand.drawString(LINKS, y, unterstrichen)
        from reportlab.pdfbase.pdfmetrics import stringWidth

        leinwand.setLineWidth(0.6)
        leinwand.line(LINKS, y - 1.5, LINKS + stringWidth(unterstrichen, "Helvetica", 11), y - 1.5)
        leinwand.showPage()
    leinwand.save()
    return puffer.getvalue()


def _text(pdf: bytes) -> str:
    dokument = pdfium.PdfDocument(pdf)
    return "\n".join(dokument[i].get_textpage().get_text_range() for i in range(len(dokument)))


def test_uebernahme_trennt_hintergrund_und_fliesstext() -> None:
    ergebnis = pdf_treu.uebernehmen(_antrag())
    html = sanitize_editor_html(ergebnis.html)

    # Fließtext mit Satzmaßen, die die Positivliste stehen lässt
    assert "Inklusiver Spielplatz" in html and "Gez. Musterfraktion" in html
    assert re.search(r'style="[^"]*line-height: [\d.]+pt', html)
    assert re.search(r'style="[^"]*margin-top: [\d.]+pt', html)
    assert "<strong>" in html
    assert "<u>" in html and "Begründung</u>" in html
    # Liste: Zeichen, Tabulator und hängender Einzug wie im Original
    assert "1.\t" in html
    assert re.search(r"padding-left: 3[56](?:\.\d+)?pt; text-indent: -1[78](?:\.\d+)?pt; tab-size: 1[78]", html)

    # Seitenzahl wird zur Vorlage an der Stelle des Originals, nicht zu Fließtext
    assert ergebnis.seitenzahl is not None and ergebnis.seitenzahl["text"] == "- {n} -"
    assert ergebnis.seitenzahl["ausrichtung"] == "mitte"
    assert "- 1 -" not in html

    # Ränder: linker Rand des Satzspiegels wie im Original (72 pt = 25,4 mm)
    assert ergebnis.raender["links"] == pytest.approx(25.2, abs=0.4)
    assert ergebnis.seiten == 2 and ergebnis.hintergrund_seiten == [0, 1]

    # Hintergrund: Logo bleibt, Text und Seitenzahl sind entfernt
    hintergrund = pdfium.PdfDocument(ergebnis.hintergrund_pdf)
    assert len(hintergrund) == 2
    assert "Spielplatz" not in _text(ergebnis.hintergrund_pdf)
    assert "- 1 -" not in _text(ergebnis.hintergrund_pdf)
    bilder = [o for o in hintergrund[0].get_objects() if o.type == pdfium.raw.FPDF_PAGEOBJ_PATH]
    assert bilder, "Das Logo (Fläche) gehört zum Hintergrund"


def test_ohne_textebene_nicht_geeignet() -> None:
    puffer = io.BytesIO()
    leinwand = canvas.Canvas(puffer, pagesize=A4)
    leinwand.rect(100, 100, 200, 200, fill=1)
    leinwand.showPage()
    leinwand.save()
    with pytest.raises(pdf_treu.NichtGeeignetError):
        pdf_treu.uebernehmen(puffer.getvalue())


def test_kaputte_datei_nicht_geeignet() -> None:
    with pytest.raises(pdf_treu.NichtGeeignetError):
        pdf_treu.uebernehmen(b"%PDF-1.4 kaputt")


@pytest.mark.parametrize(
    ("schrift", "groesse", "zeilenhoehe", "grundlinie"),
    [
        # Gemessen an Gotenberg (Chromium unter Linux) mit text-rendering: geometricPrecision wie im Satz
        ("arimo", 12, 13.8, 9.75),
        ("arimo", 12, 18.0, 12.0),
        ("arimo", 10, 11.5, 9.0),
        ("carlito", 11, 12.65, 9.75),
        ("carlito", 13, 14.95, 11.25),
        # Abstieg abgerundet: Der Aufstieg gibt ein Pixel ab
        ("tinos", 8, 9.2, 6.0),
        # Schriftgröße auf 1/64 Pixel abgeschnitten (26,667 px → Aufstieg 28,49 statt 28,50 px)
        ("open-sans", 20, 25.0, 19.5),
    ],
)
def test_grundlinie_wie_chromium(schrift: str, groesse: float, zeilenhoehe: float, grundlinie: float) -> None:
    assert pdf_treu._grundlinie_im_kasten(zeilenhoehe, schrift, groesse) == pytest.approx(grundlinie)


@pytest.mark.parametrize(
    ("stil", "bleibt"),
    [
        ("margin-top: -0.4pt", True),
        ("margin-top: 12.5pt", True),
        ("line-height: 16.8pt", True),
        ("padding-left: 36.3pt", True),
        ("text-indent: -18pt", True),
        ("tab-size: 18pt", True),
        ("word-spacing: -0.42pt", True),
        ("word-spacing: 142.5pt", True),
        ("word-spacing: 1420pt", False),
        ("letter-spacing: -0.12pt", True),
        ("letter-spacing: 3pt", False),
        ("line-height: expression(1)", False),
        ("tab-size: 1e9pt", False),
    ],
)
def test_positivliste_absatzformat(stil: str, bleibt: bool) -> None:
    ergebnis = sanitize_editor_html(f'<p style="{stil}">Text</p>')
    assert (stil in ergebnis) is bleibt


def test_briefpapier_je_seite_im_export() -> None:
    """Jede Originalseite liegt unter ihrer Seite; Seiten darüber hinaus nehmen die letzte."""

    def pdf_mit_seiten(texte: list[str]) -> bytes:
        puffer = io.BytesIO()
        leinwand = canvas.Canvas(puffer, pagesize=A4)
        for text in texte:
            leinwand.drawString(100, 700, text)
            leinwand.showPage()
        leinwand.save()
        return puffer.getvalue()

    hintergrund = io.BytesIO(pdf_mit_seiten(["HINTERGRUND-A", "HINTERGRUND-B"]))
    inhalt = pdf_mit_seiten(["Inhalt 1", "Inhalt 2", "Inhalt 3"])
    ergebnis = pdfium.PdfDocument(overlay_pdf_letterhead(inhalt, hintergrund, [0, 1]))
    seiten = [ergebnis[i].get_textpage().get_text_range() for i in range(len(ergebnis))]
    assert "HINTERGRUND-A" in seiten[0] and "Inhalt 1" in seiten[0]
    assert "HINTERGRUND-B" in seiten[1] and "Inhalt 2" in seiten[1]
    assert "HINTERGRUND-B" in seiten[2] and "Inhalt 3" in seiten[2]


@pytest.mark.django_db
def test_import_legt_dokumenteigenes_briefpapier_an(org: Any, make_member: Any) -> None:
    mitglied = make_member(org, ["motions.view", "motions.create", "motions.edit"])
    datei = SimpleUploadedFile("antrag.pdf", _antrag(), content_type="application/pdf")
    ergebnis = MotionImportService.import_pdf(datei, org, mitglied)
    assert ergebnis.success

    assert ergebnis.motion is not None
    motion = Motion.objects.get(pk=ergebnis.motion.pk)
    briefpapier = motion.letterhead
    assert briefpapier is not None and briefpapier.dokument_id == motion.id
    assert briefpapier.kind == "pdf" and briefpapier.pdf_file
    # Steht in keiner Auswahl der Organisation
    assert not OrganizationLetterhead.objects.filter(pk=briefpapier.pk).exists()
    assert OrganizationLetterhead.alle.filter(pk=briefpapier.pk).exists()
    # Satz mit genauen Maßen, Seitenzahl und ohne Unterschneidung (Word)
    konfig = satz_konfig(briefpapier)
    assert konfig["treu"] is True
    assert konfig["briefpapier"]["art"] == "pdf"
    assert konfig["briefpapier"]["seiten"] == [0, 1]
    assert konfig["briefpapier"]["seitenzahl"]["text"] == "- {n} -"
    assert konfig["raender"]["links"] == pytest.approx(25.2, abs=0.4)
    # Der Text bleibt als Anhang durchsuchbar
    assert "Spielplatz" in motion.documents.get().text_content


@pytest.mark.django_db
def test_briefpapier_datei_nur_mit_zugang_zum_dokument(org: Any, make_member: Any) -> None:
    autor = make_member(org, ["motions.view", "motions.create", "motions.edit"])
    andere = make_member(org, ["motions.view"])
    datei = SimpleUploadedFile("antrag.pdf", _antrag(1), content_type="application/pdf")
    ergebnis = MotionImportService.import_pdf(datei, org, autor)
    assert ergebnis.motion is not None
    motion = Motion.objects.get(pk=ergebnis.motion.pk)
    assert motion.visibility == "private"
    adresse = reverse(
        "work:document_letterhead_file", kwargs={"org_slug": org.slug, "letterhead_id": motion.letterhead_id}
    )
    autor_client, fremd_client = Client(), Client()
    autor_client.force_login(autor.user)
    fremd_client.force_login(andere.user)
    assert autor_client.get(adresse).status_code == 200
    assert fremd_client.get(adresse).status_code == 404


def _tagesordnung() -> bytes:
    """Dreispaltige Tagesordnung ohne Rahmen (Vorlage, Nummer, Text) wie in einer Niederschrift."""
    puffer = io.BytesIO()
    leinwand = canvas.Canvas(puffer, pagesize=A4)
    _, hoehe = A4
    leinwand.setFont("Helvetica", 11)
    y = hoehe - 100
    leinwand.drawString(LINKS, y, "Tagesordnung der Sitzung des Rates")
    y -= 30
    for nummer in range(1, 6):
        leinwand.drawString(LINKS, y, f"V/0{nummer}00/2025")
        leinwand.drawString(200, y, f"{nummer}.")
        leinwand.drawString(240, y, "Satzung zur Änderung der Betriebssatzung der")
        leinwand.drawString(LINKS, y - 14, "OB")
        leinwand.drawString(240, y - 14, f"Stadt für den Eigenbetrieb Nummer {nummer}")
        y -= 42
    leinwand.drawString(LINKS, y, "Die Sitzung endete um 20:03 Uhr.")
    leinwand.showPage()
    leinwand.save()
    return puffer.getvalue()


def test_spalten_ohne_rahmen_werden_tabelle() -> None:
    html = sanitize_editor_html(pdf_treu.uebernehmen(_tagesordnung()).html)
    assert html.count('<table data-rahmen="ohne">') == 1
    tabelle = html[html.index("<table") : html.index("</table>")]
    assert tabelle.count("<tr>") == 5
    assert "V/0100/2025" in tabelle and "OB" in tabelle and "Eigenbetrieb Nummer 5" in tabelle
    assert re.search(r'<td colwidth="\d+">', tabelle)
    # Text vor und nach der Tabelle bleibt Fließtext
    assert html.index("Tagesordnung der Sitzung") < html.index("<table")
    assert html.index("endete um 20:03 Uhr") > html.index("</table>")


def test_positivliste_tabelle_ohne_rahmen() -> None:
    assert 'data-rahmen="ohne"' in sanitize_editor_html('<table data-rahmen="ohne"><tr><td>x</td></tr></table>')
    assert "data-rahmen" not in sanitize_editor_html('<table data-rahmen="rot"><tr><td>x</td></tr></table>')


def test_druckansicht_behaelt_seitenumbruch_und_tabelle_ohne_rahmen() -> None:
    from types import SimpleNamespace

    from apps.work.motions.druck import druck_inhalt

    motion = SimpleNamespace(
        content='<p>a</p><div data-page-break="true"></div><table data-rahmen="ohne"><tr><td><p>b</p></td></tr></table>',
        template=None,
    )
    inhalt = druck_inhalt(motion)  # type: ignore[arg-type]
    assert 'data-page-break="true"' in inhalt
    assert 'data-rahmen="ohne"' in inhalt


def _tabelle_mit_rahmen() -> bytes:
    """Tabelle mit Rahmen wie aus Word: Linien als dünne gefüllte Rechtecke, Kopfzeile grau, Text davor und danach."""
    puffer = io.BytesIO()
    leinwand = canvas.Canvas(puffer, pagesize=A4)
    _, hoehe = A4
    leinwand.setFont("Helvetica", 11)
    y = hoehe - 100
    for zeile in _zeilenumbruch(ABSATZ + " Beratungsfolge vor der Tabelle", 420, "Helvetica", 11):
        leinwand.drawString(LINKS, y, zeile)
        y -= 14
    oben = y - 10
    xs = [LINKS, LINKS + 120, LINKS + 420]
    ys = [oben, oben - 20, oben - 40, oben - 60]
    # Schattierung der Kopfzeile
    leinwand.setFillGray(0.8)
    leinwand.rect(xs[0], ys[1], xs[-1] - xs[0], ys[0] - ys[1], stroke=0, fill=1)
    leinwand.setFillGray(0)
    for y in ys:
        leinwand.rect(xs[0], y - 0.375, xs[-1] - xs[0], 0.75, stroke=0, fill=1)
    for x in xs:
        leinwand.rect(x - 0.375, ys[-1], 0.75, ys[0] - ys[-1], stroke=0, fill=1)
    zellen = [("Datum", "Gremium"), ("12.11.2026", "Bezirksvertretung Ost"), ("24.11.2026", "Ausschuss für Umwelt")]
    for (links_text, rechts_text), y in zip(zellen, ys, strict=False):
        leinwand.drawString(xs[0] + 4, y - 14, links_text)
        leinwand.drawString(xs[1] + 4, y - 14, rechts_text)
    y = ys[-1] - 30
    for zeile in _zeilenumbruch("Text nach der Tabelle. " + ABSATZ, 420, "Helvetica", 11):
        leinwand.drawString(LINKS, y, zeile)
        y -= 14
    leinwand.showPage()
    leinwand.save()
    return puffer.getvalue()


def test_tabelle_mit_rahmen_wird_bearbeitbare_tabelle() -> None:
    html = sanitize_editor_html(pdf_treu.uebernehmen(_tabelle_mit_rahmen()).html)
    assert html.count('<table data-rahmen="treu"') == 1
    tabelle = html[html.index("<table") : html.index("</table>")]
    assert tabelle.count("<tr>") == 3
    assert "Bezirksvertretung Ost" in tabelle and "24.11.2026" in tabelle and "Datum" in tabelle
    # Linien des Originals an den Zellen, Schattierung der Kopfzeile, Spaltenbreiten in Pixeln
    assert "border-top: 0.75pt solid #000000" in tabelle
    assert "border-left: 0.75pt solid #000000" in tabelle
    assert "border-right: 0.75pt solid #000000" in tabelle
    assert "background-color: #cccccc" in tabelle
    assert re.search(r'<td colwidth="160"', tabelle)
    # Kein Bild der Tabelle; der Text davor und danach bleibt Fließtext
    assert "<img" not in html
    assert html.index("vor der Tabelle") < html.index("<table") < html.index("nach der Tabelle")


def _spaltenweise() -> bytes:
    """Tabelle ohne Rahmen, deren Zellen Word einzeln schreibt: erst die linke Spalte, dann die rechte."""
    puffer = io.BytesIO()
    leinwand = canvas.Canvas(puffer, pagesize=A4)
    _, hoehe = A4
    leinwand.setFont("Helvetica", 11)
    y = hoehe - 100
    for zeile in _zeilenumbruch(ABSATZ, 420, "Helvetica", 11):
        leinwand.drawString(LINKS, y, zeile)
        y -= 14
    oben = y - 20
    leinwand.drawString(LINKS, oben, "Tagesordnung")
    for nummer in range(4):
        y = oben - 30 - nummer * 40
        leinwand.drawString(LINKS, y, f"V/0{nummer}00/2025")
        leinwand.drawString(LINKS, y - 14, "OB")
    for nummer in range(4):
        y = oben - 30 - nummer * 40
        leinwand.drawString(260, y, f"{nummer + 1}. Satzung zur Änderung der Betriebssatzung")
    leinwand.showPage()
    leinwand.save()
    return puffer.getvalue()


def test_zellen_einzeln_geschrieben_werden_spalten() -> None:
    html = sanitize_editor_html(pdf_treu.uebernehmen(_spaltenweise()).html)
    assert html.count('<table data-rahmen="ohne">') == 1
    tabelle = html[html.index("<table") : html.index("</table>")]
    assert tabelle.count("<tr>") == 4
    # Die rechte Spalte bleibt Text der Tabelle (nicht Hintergrund)
    assert "4. Satzung zur Änderung" in tabelle and "V/0300/2025" in tabelle


@pytest.mark.parametrize(
    ("html", "bleibt"),
    [
        ('<table data-rahmen="treu" style="margin-top: 6.2pt; margin-left: -3.9pt"><tr><td>x</td></tr></table>', True),
        ('<table><tr><td style="border-top: 0.75pt solid #000000">x</td></tr></table>', True),
        ('<table><tr><td style="border-left: 0.75pt solid rgb(0, 0, 0)">x</td></tr></table>', True),
        ('<table><tr><td style="background-color: #cccccc; padding-right: 9.2pt">x</td></tr></table>', True),
        ('<p style="margin-right: -2.1pt; padding-top: 9.75pt; margin-bottom: -0.7pt">x</p>', True),
        ('<p><span style="font-size: 11pt; line-height: 0">1.</span></p>', True),
        ('<table><tr><td style="border-top: 1px dashed url(x)">x</td></tr></table>', False),
    ],
)
def test_positivliste_rahmentabelle(html: str, bleibt: bool) -> None:
    stil = re.search(r'style="([^"]*)"', html)
    assert stil is not None
    ergebnis = sanitize_editor_html(html)
    assert (stil.group(1) in ergebnis) is bleibt
    if html.startswith('<table data-rahmen="treu"'):
        assert 'data-rahmen="treu"' in ergebnis


def _folgeseite_mit_eigenem_kopf() -> bytes:
    """Zwei Seiten wie ein Bericht: Seite 1 mit großem Kopf, Seite 2 mit Logo, Linie und „Seite 2 von 2“."""
    puffer = io.BytesIO()
    leinwand = canvas.Canvas(puffer, pagesize=A4)
    breite, hoehe = A4
    for seite in range(2):
        if seite == 0:
            leinwand.setFillColorRGB(0.2, 0.3, 0.8)
            leinwand.rect(400, hoehe - 140, 120, 80, fill=1, stroke=0)
            y = hoehe - 220
        else:
            leinwand.setFillColorRGB(0.1, 0.4, 0.5)
            leinwand.rect(LINKS, hoehe - 72, 70, 30, fill=1, stroke=0)  # „Logo“
            leinwand.rect(LINKS + 80, hoehe - 70, breite - 2 * LINKS - 80, 0.75, fill=1, stroke=0)  # Linie
            leinwand.setFillColorRGB(0, 0, 0)
            leinwand.setFont("Helvetica", 9)
            leinwand.drawRightString(breite - LINKS, hoehe - 80, "Seite 2 von 2")
            y = hoehe - 130
        leinwand.setFillColorRGB(0, 0, 0)
        leinwand.setFont("Helvetica-Bold", 13)
        leinwand.drawString(LINKS, y, "Einleitung" if seite == 0 else "Ausblick")
        y -= 24
        leinwand.setFont("Helvetica", 11)
        for _ in range(3):
            for zeile in _zeilenumbruch(ABSATZ, breite - 2 * LINKS, "Helvetica", 11):
                leinwand.drawString(LINKS, y, zeile)
                y -= 14
            y -= 10
        leinwand.showPage()
    leinwand.save()
    return puffer.getvalue()


def test_kopf_der_einzigen_folgeseite_ist_hintergrund() -> None:
    """Kopf nur auf Seite 2: Logo und Linie bleiben Hintergrund, „Seite 2 von 2“ wird zur Seitenzahl."""
    ergebnis = pdf_treu.uebernehmen(_folgeseite_mit_eigenem_kopf())
    html = sanitize_editor_html(ergebnis.html)
    assert ergebnis.seitenzahl is not None
    assert ergebnis.seitenzahl["text"] == "Seite {n} von {gesamt}"
    assert ergebnis.seitenzahl["ab_seite"] == 2 and ergebnis.seitenzahl["ausrichtung"] == "rechts"
    assert "Seite 2 von" not in html and "<img" not in html
    # Folgeseiten beginnen unter dem Kopf (Überschrift „Ausblick“ bei 130 pt), nicht in ihm
    assert ergebnis.raender["oben_folge"] * pdf_treu.PT_JE_MM > 110


def test_inhalt_oben_am_briefpapier_ausgerichtet() -> None:
    """Chromium rundet die Seitenhöhe (297 mm → 841,92 pt): Der Inhalt liegt trotzdem genau so hoch wie gesetzt."""
    inhalt = io.BytesIO()
    leinwand = canvas.Canvas(inhalt, pagesize=(595.28, 841.92))
    leinwand.setFont("Helvetica", 11)
    leinwand.drawString(LINKS, 841.92 - 100, "Oben ausgerichtet")
    leinwand.showPage()
    leinwand.save()
    papier = io.BytesIO()
    leinwand = canvas.Canvas(papier, pagesize=(595.22, 842.0))
    leinwand.line(10, 10, 20, 10)
    leinwand.showPage()
    leinwand.save()
    papier.seek(0)
    ergebnis = pdfium.PdfDocument(overlay_pdf_letterhead(inhalt.getvalue(), papier, [0]))
    seite = ergebnis[0]
    textseite = seite.get_textpage()
    import pypdfium2.raw as raw

    ox, oy = ctypes.c_double(), ctypes.c_double()
    raw.FPDFText_GetCharOrigin(textseite.raw, 0, ctypes.byref(ox), ctypes.byref(oy))
    y = oy.value
    # Das Blatt ist das Briefpapier (842 pt), nicht das unveränderte Inhalts-PDF
    assert seite.get_size()[1] == pytest.approx(842.0, abs=0.01)
    assert seite.get_size()[1] - y == pytest.approx(100, abs=0.01)


def test_ohne_texte_entfernt_kopfzeile_aus_einem_formular() -> None:
    """Word und LibreOffice legen eine Kopfzeile oft als eigenes Formular (Form XObject) an: Es geht als Ganzes weg."""
    import pypdfium2.raw as raw

    puffer = io.BytesIO()
    leinwand = canvas.Canvas(puffer, pagesize=A4)
    breite, hoehe = A4
    leinwand.beginForm("kopf")
    leinwand.setFont("Helvetica-Bold", 9)
    leinwand.drawRightString(breite - LINKS, hoehe - 30, "Antrag an den Rat Nr. A-R/0067/2026")
    leinwand.endForm()
    for _ in range(2):
        leinwand.doForm("kopf")
        leinwand.setFillColorRGB(0.3, 0.1, 0.5)
        leinwand.rect(LINKS, hoehe - 110, 120, 50, fill=1, stroke=0)  # Logo
        leinwand.showPage()
    leinwand.save()
    daten = puffer.getvalue()

    assert pdf_treu.hintergrund_texte(daten) == ["Antrag an den Rat Nr. A-R/0067/2026"]
    ohne = pdf_treu.ohne_texte(daten, {"Antrag an den Rat Nr. A-R/0067/2026"})
    assert pdf_treu.hintergrund_texte(ohne) == []
    pdf = pdfium.PdfDocument(ohne)
    for nummer in range(len(pdf)):
        flaechen = [obj for obj in pdf[nummer].get_objects() if obj.type == raw.FPDF_PAGEOBJ_PATH]
        assert len(flaechen) == 1, "das Logo bleibt"


# --- Zeilenumbrüche wie im Original (Beschlussvorlage, Niederschrift) ---------------------------------------------

LEER = pdf_treu.LEERZEICHEN["arimo"] * 11.25


def _zeile(
    text: str,
    x0: float = 57.0,
    luecke: float = 0.0,
    breite: float = 5.0,
    ergaenzt: int | None = None,
    dehnung: float = 0.0,
) -> pdf_treu.Zeile:
    """
    Zeile in Arimo 11,25 pt: jedes Zeichen ``breite`` pt, Leerzeichen 3,125 pt (im Blocksatz um ``dehnung`` breiter),
    dazwischen ``luecke``. ``ergaenzt``: Stelle eines Leerzeichens, das PDFium zwischen zwei Textstücken ergänzt hat
    (ohne eigene Breite).
    """
    zeichen: list[tuple[str, float, float]] = []
    x = x0
    for i, z in enumerate(text):
        if i == ergaenzt:
            zeichen.append((" ", x, x))
            x += LEER + luecke
            continue
        weite = LEER + dehnung if z == " " else breite
        zeichen.append((z, x, x + weite))
        x += weite + luecke
    sichtbar = [z for z in zeichen if z[0].strip()]
    zeile = pdf_treu.Zeile(0, 100.0, sichtbar[0][1], sichtbar[-1][2], 91.0, 103.0)
    zeile.laeufe = [pdf_treu.Lauf(text, "arimo", 11.25, False, False, "", zeile.x0, zeile.x1)]
    zeile.zeichen = zeichen
    return zeile


def _enden(*enden: float) -> pdf_treu.Absatz:
    zeilen = [_zeile("Wort " * 20) for _ in enden]
    for zeile, ende in zip(zeilen, enden, strict=True):
        zeile.x1 = ende
    return pdf_treu.Absatz(zeilen)


def test_linksbuendig_wenn_eine_zeile_ueber_die_gemeinsame_kante_reicht() -> None:
    """Drei Zeilen enden zufällig bei 544 pt, die erste reicht bis 550,6 pt: kein Blocksatz mit Einzug rechts."""
    absatz = _enden(550.60, 543.86, 544.19, 544.34, 532.62, 464.75)
    assert pdf_treu._ausrichtung(absatz, 57.0, 553.0) == "left"
    assert absatz.rand_rechts is None
    blocksatz = _enden(544.30, 543.86, 544.19, 544.34, 532.62, 464.75)
    assert pdf_treu._ausrichtung(blocksatz, 57.0, 553.0) == "justify"
    assert blocksatz.rand_rechts == pytest.approx(544.34)


def test_zwei_zeilen_blocksatz_an_gedehnten_wortabstaenden() -> None:
    """Die erste Zeile endet 1,06 pt vor dem Rand der Zelle: Blocksatz nur, wenn ihre Wortabstände gedehnt sind."""
    letzte = _zeile("Verwaltungsgebührensatzung der Stadt")
    gedehnt = _zeile("Satzung zur Änderung der", dehnung=40.0)
    assert pdf_treu._ausrichtung(pdf_treu.Absatz([gedehnt, letzte]), 57.0, gedehnt.x1 + 1.06) == "justify"
    normal = _zeile("Satzung zur Änderung der")
    assert pdf_treu._ausrichtung(pdf_treu.Absatz([normal, letzte]), 57.0, normal.x1 + 1.06) == "left"


def test_ergaenztes_leerzeichen_zaehlt_nicht_als_zeichenabstand() -> None:
    """Hinter einem von PDFium ergänzten Leerzeichen (ohne Breite) liegt das Leerzeichen selbst, kein Zeichenabstand."""
    zeile = _zeile("Neubau eines Ersatzbauwerkes für den Fuß- und Radverkehr", luecke=-0.1, ergaenzt=44)
    assert zeile.zeichen[44] == (" ", zeile.zeichen[44][1], zeile.zeichen[44][1])
    pdf_treu._zeichenabstand(zeile, 0)
    assert zeile.laeufe[0].zeichenabstand == pytest.approx(-0.1, abs=0.002)


def test_blocksatz_sperrt_wenn_die_naechste_silbe_hochrutschte() -> None:
    """
    Word bricht nach den Breiten der Schrift um, der Browser setzt mit dem schmaleren Zeichenabstand: Passte der Rest
    des getrennten Worts („verbrei-/tert“) noch in die Zeile, sperrt ein positiver Wortabstand ihn aus.
    """
    erste, zweite = _zeile("Die Wege sollen verbrei-"), _zeile("tert und aufgeweitet werden.")
    natuerlich, zusatz, breite = 105 + 3 * LEER, 20 - 5, 135.0  # Rest „tert“ ohne Trennstrich
    breiter, abstaende = pdf_treu._anschluss(erste, zweite, LEER, browser=True)
    assert (breiter, abstaende) == (zusatz, 0)
    pdf_treu._wortabstaende(pdf_treu.Absatz([erste, zweite]), erste.x0 + breite, 0)
    wert = erste.laeufe[0].wortabstand
    assert natuerlich + zusatz + 3 * wert > breite, "der Rest des Worts passt nicht mehr in die Zeile"
    assert natuerlich + 3 * wert <= breite - 0.3, "die Zeile selbst passt"
    assert zweite.laeufe[0].wortabstand == 0.0

    # Passt der Rest ohnehin nicht, bleibt der Wortabstand
    knapp, folge = _zeile("Die Wege sollen verbrei-"), _zeile("tert und aufgeweitet werden.")
    pdf_treu._wortabstaende(pdf_treu.Absatz([knapp, folge]), knapp.x0 + natuerlich + zusatz - 1.0, 0)
    assert knapp.laeufe[0].wortabstand == 0.0


def test_umbruchzugabe_linksbuendig_bis_vor_das_naechste_wort() -> None:
    """Chromium setzt Zeilen bis 1,5 pt breiter: so viel Platz, nur nicht so viel, dass ein Wort hochrutscht."""
    lang, rest = _zeile("Wort " * 10), _zeile("Verwaltungsgebührensatzung")
    assert pdf_treu._umbruch_zugabe(pdf_treu.Absatz([lang, rest]), lang.x1) == 1.5
    kurz, folge = _zeile("Wort " * 9), _zeile("a b")
    kurz.x1 = lang.x1 - LEER - 5.0 + 1.5  # „a“ bräuchte nur 1,5 pt mehr, als die längste Zeile reicht
    absatz = pdf_treu.Absatz([lang, kurz, folge])
    assert pdf_treu._umbruch_zugabe(absatz, lang.x1) == pytest.approx(0.5)


def test_kursive_zeichen_mit_vorschub_statt_tinte() -> None:
    """Kursive Buchstaben ragen über ihren Vorschub: Gemessen wird der Vorschub, sonst stauchte der Zeichenabstand."""
    from collections import Counter

    import pypdfium2.raw as raw
    from reportlab.pdfbase.pdfmetrics import stringWidth

    puffer = io.BytesIO()
    leinwand = canvas.Canvas(puffer, pagesize=A4)
    leinwand.setFont("Helvetica-Oblique", 11)
    leinwand.drawString(LINKS, 700, "Erfreulich fair")
    leinwand.save()
    pdf = pdfium.PdfDocument(puffer.getvalue())
    (zeile,) = pdf_treu._zeilen_der_seite(raw, pdf[0], 0, A4[1], Counter())
    for zeichen, x0, x1 in zeile.zeichen:
        assert x1 - x0 == pytest.approx(stringWidth(zeichen, "Helvetica-Oblique", 11), abs=0.01), zeichen
    pdf_treu._zeichenabstand(zeile, 0)
    assert zeile.laeufe[0].zeichenabstand == 0.0


def test_tabellenzeile_zufaellig_an_gleicher_stelle_bleibt_inhalt() -> None:
    """
    Ein Kasten mit einer Zeile Text, der auf zwei von zehn Seiten an derselben Stelle steht (gleich gebaute
    Tabellenzeilen einer Niederschrift), bleibt Inhalt; ein Kasten des Briefpapiers kehrt auf vielen Seiten wieder.
    """

    def seite(nr: int, *, kasten: bool) -> tuple[list[pdf_treu.Zeile], list[pdf_treu.Bereich]]:
        oben, zeile = _zeile("Einleitung " * 6), _zeile("3. Stadtbaurat Robin Denstorff")
        oben.seite = zeile.seite = nr
        oben.grund, zeile.grund, zeile.oben, zeile.unten = 600.0, 650.0, 641.0, 653.0
        bereiche = [pdf_treu.Bereich(nr, 55.0, 636.0, 540.0, 656.0, "pfad")] if kasten else []
        return [oben, zeile], bereiche

    def rollen(kaesten: set[int]) -> list[str]:
        zeilen: list[pdf_treu.Zeile] = []
        gruppen: list[pdf_treu.Bereich] = []
        for nr in range(10):
            z, b = seite(nr, kasten=nr in kaesten)
            zeilen += z
            gruppen += b
        pdf_treu._klassifizieren(zeilen, gruppen, 57.0, 540.0, A4[0], A4[1])
        return [z.rolle for z in zeilen if z.text.startswith("3.") and z.seite in kaesten]

    assert rollen({3, 7}) == ["grafik", "grafik"]
    assert set(rollen(set(range(1, 10)))) == {"hintergrund"}


def test_luecken_als_wortabstand_der_leerzeichen() -> None:
    """
    Große Lücken einer Zeile werden zum Wortabstand der Leerzeichen davor; jeder Teil behält den Zeichenabstand der
    Zeile (sonst wird sie breiter). Ein Abstand vor dem folgenden Lauf ging im Editor verloren: ProseMirror fasst zwei
    Läufe mit gleicher Lücke zu einem zusammen. Der Wortabstand gilt dagegen für jedes Leerzeichen eines Laufs.
    """
    text = "6. Änderung der Parkgebührenordnung für"
    zeile = _zeile(text, dehnung=11.0)
    zeile.laeufe[0].zeichenabstand = -0.13
    pdf_treu._luecken_setzen(zeile, 0, 545.0, tab_frei=False)
    assert "".join(lauf.text for lauf in zeile.laeufe) == text
    assert {lauf.zeichenabstand for lauf in zeile.laeufe} == {-0.13}
    assert {lauf.luecke for lauf in zeile.laeufe} == {0.0}
    assert [(lauf.text, lauf.wortabstand) for lauf in zeile.laeufe if lauf.wortabstand] == [(" ", 11.0)] * 4
    html = pdf_treu._lauf_html(zeile.laeufe[1], "arimo", 11.25, " ")
    assert html == '<span style="word-spacing: 11pt; letter-spacing: -0.13pt"> </span>'


def test_lauf_in_anderer_schrift_behaelt_seine_angaben() -> None:
    """
    Der Schriftname steht in Anführungszeichen. Unmaskiert beendete er das ``style``-Attribut, und die Bereinigung
    verwarf alle Angaben des Laufs: Spiegelstriche „o“ in Courier standen in der Grundschrift, ihre Lücke fehlte.
    """
    lauf = pdf_treu.Lauf("o ", "cousine", 11.25, False, False, "", 57.0, 63.0, wortabstand=18.65, zeichenabstand=-0.18)
    ergebnis = sanitize_editor_html(f"<p>{pdf_treu._lauf_html(lauf, 'arimo', 11.25, 'o ')}x</p>")
    stil = re.search(r'<span style="([^"]*)">o </span>', ergebnis)
    assert stil is not None, ergebnis
    angaben = html.unescape(stil.group(1)).split("; ")
    assert angaben == ['font-family: "Cousine"', "line-height: 0", "word-spacing: 18.65pt", "letter-spacing: -0.18pt"]


def test_rahmen_kurzform_des_editors_bleibt() -> None:
    """
    Vier Rahmen einer Zelle schreibt der Editor als ``border-width``, ``border-style`` und ``border-color`` (ProseMirror
    setzt Stile über das CSSOM, Chromium fasst dabei zusammen). Die Bereinigung zerlegt sie wieder in vier Seiten;
    bisher verwarf sie den ganzen Rahmen, und jede Zelle mit vier Rahmen verlor sie beim ersten Sichern.
    """
    stil = "border-width: 0.75pt 1.5pt; border-style: solid; border-color: rgb(0, 0, 0); padding-right: 2pt;"
    ergebnis = sanitize_editor_html(f'<table><tr><td style="{stil}">x</td></tr></table>')
    schwarz = "solid rgb(0, 0, 0)"
    assert (
        f'style="border-top: 0.75pt {schwarz}; border-right: 1.5pt {schwarz}; '
        f'border-bottom: 0.75pt {schwarz}; border-left: 1.5pt {schwarz}; padding-right: 2pt"'
    ) in ergebnis
    fremd = "border-width: 1pt; border-style: solid; border-color: url(x)"
    assert "border" not in sanitize_editor_html(f'<table><tr><td style="{fremd}">x</td></tr></table>')
    gepunktet = "border-width: 1pt; border-style: dotted; border-color: #000"
    assert "border" not in sanitize_editor_html(f'<table><tr><td style="{gepunktet}">x</td></tr></table>')


def test_rahmen_kurzform_reihenfolge_und_vier_farben() -> None:
    """
    Wie die Kaskade im Browser: Breite, Art und Farbe jeder Seite in der Reihenfolge der Angaben, eine spätere gewinnt,
    auch zwischen den Kurzformen. Vier verschiedene Farben sind länger als eine Einzelangabe.
    """

    def oben(stil: str) -> dict[str, str]:
        treffer = re.search(
            r'<td style="([^"]*)"', sanitize_editor_html(f'<table><tr><td style="{stil}">x</td></tr></table>')
        )
        assert treffer is not None
        angaben = dict(a.split(": ", 1) for a in treffer.group(1).split("; "))
        assert {"border-right", "border-bottom", "border-left"} <= set(angaben)
        return angaben

    breite, art, farbe = "border-width: 1pt", "border-style: solid", "border-color: #000"
    seite = "border-top: 2pt solid #000"
    assert oben(f"{breite}; {art}; {farbe}; {seite}")["border-top"] == "2pt solid #000"
    assert oben(f"{seite}; {breite}; {art}; {farbe}")["border-top"] == "1pt solid #000"
    # Die Oberkante kommt nach der Breite und vor Art und Farbe: Sie bleibt 2 pt breit
    assert oben(f"{breite}; {seite}; {art}; {farbe}")["border-top"] == "2pt solid #000"
    assert oben(f"{breite}; {art}; {farbe}; border-top: #f00 3pt solid")["border-top"] == "3pt solid #f00"
    # Ungültige Angaben zählen nicht, wie im Browser
    assert oben(f"{breite}; {art}; {farbe}; {seite}; border-width: bogus")["border-top"] == "2pt solid #000"
    assert oben(f"{breite}; {art}; {farbe}; border-top: 2pt wavy #000")["border-top"] == "1pt solid #000"
    farben = "rgb(255, 255, 255) rgb(254, 254, 254) rgb(253, 253, 253) rgb(252, 252, 252)"
    assert len(farben) > 64
    angaben = oben(f"border-width: 1pt; border-style: solid; border-color: {farben}")
    assert angaben["border-top"] == "1pt solid rgb(255, 255, 255)"
    assert angaben["border-left"] == "1pt solid rgb(252, 252, 252)"


def test_ein_wort_vor_der_letzten_zeile_ist_kein_blocksatz() -> None:
    """„Betrag“ über „€“ im Tabellenkopf endet am Rand, lässt sich aber nicht ausgleichen: linksbündig mit Zugabe."""
    wort, euro = _zeile("Betrag"), _zeile("€")
    absatz = pdf_treu.Absatz([wort, euro])
    assert pdf_treu._ausrichtung(absatz, 57.0, wort.x1 + 0.25) == "left"
    assert pdf_treu._umbruch_zugabe(absatz, wort.x1) == 1.5


def test_fusszeile_der_ersten_seite_in_anderer_hoehe_ist_hintergrund() -> None:
    """
    Auf der ersten Seite steht die Fußzeile („Rat“, „10.12.2025“) 8 pt höher als auf den übrigen. Als Fließtext legte
    sie den unteren Rand fest, und jede Seite lief tiefer als im Original.
    """
    zeilen = []
    for nr in range(5):
        for text, x0, grund in (("Rat", 509.9, 794.95), ("10.12.2025", 482.1, 803.97)):
            zeile = _zeile(text, x0=x0)
            zeile.seite, zeile.grund = nr, grund - (8.25 if nr == 0 else 0.0)
            zeilen.append(zeile)
        inhalt = _zeile("Text der Niederschrift " * 3)
        inhalt.seite, inhalt.grund = nr, 400.0
        zeilen.append(inhalt)
    pdf_treu._kopf_und_fuss(zeilen, 5, 842.0)
    assert {z.rolle for z in zeilen if z.grund > 700} == {"hintergrund"}
    assert {z.rolle for z in zeilen if z.grund < 700} == {"fluss"}


def test_umbruch_erzwungen_wenn_der_absatz_knapp_passen_koennte() -> None:
    """Word schob die Überschrift mit „Absätze nicht trennen“ weiter; die Satz-Kette täte es nicht."""
    vorher, ueberschrift = _zeile("Ende der vorigen Seite"), _zeile("auf Vorschlag der Fraktion Die Linke:")
    ueberschrift.seite = 1
    zeilenhoehen = {("arimo", round(11.25, 1)): 12.75}
    unterkante = pdf_treu._unterkante(pdf_treu.Absatz([vorher]), zeilenhoehen)

    def erzwungen(platz: float) -> bool:
        absaetze = pdf_treu.Absatz([vorher]), pdf_treu.Absatz([ueberschrift])
        return pdf_treu._erzwungener_umbruch(*absaetze, unterkante + platz, zeilenhoehen)

    assert erzwungen(14.2), "die Zeile (12,75 pt) passte noch: Umbruch übernehmen"
    assert not erzwungen(10.0), "Umbruch aus Platzmangel ergibt sich von selbst"


# --- Lage auf ganzen Pixeln wie Chromium (Gotenberg) --------------------------------------------------------------


def test_zeilen_auf_den_pixeln_des_originals() -> None:
    """
    Word setzt Arial 11 pt in Pixeln mit der unrunden Zeilenhöhe 16,87 px: meist 17 px, jede siebte bis achte Zeile
    16 px; das Pixelraster dieser Seiten ist etwas größer als 0,75 pt. Mit dem häufigsten Abstand als Zeilenhöhe stand
    jede Zeile nach einer 16-px-Zeile ein Pixel daneben. Chromium rundet jede Grundlinie auf ein ganzes Pixel: Zeilenhöhe
    und Lage der ersten Zeile (je auf 1/64 px) setzen jede Zeile auf ihr Pixel im Original.
    """
    pixel = [round(130.4 + i * 16.865) for i in range(14)]
    assert {b - a for a, b in pairwise(pixel)} == {16, 17}
    zeilen = []
    for p in pixel:
        zeile = _zeile("Text der Niederschrift")
        zeile.grund = p * 0.750667
        zeilen.append(zeile)
    grund, hoehe = pdf_treu._satzlage(pdf_treu.Absatz(zeilen), {})
    assert hoehe / pdf_treu._LAYOUT_PT == pytest.approx(round(hoehe / pdf_treu._LAYOUT_PT))
    assert grund / pdf_treu._LAYOUT_PT == pytest.approx(round(grund / pdf_treu._LAYOUT_PT))
    im_satz = [math.floor((grund + i * hoehe) / 0.75 + 0.5) for i in range(len(zeilen))]
    assert im_satz == [round(z.grund / 0.75) for z in zeilen]


def test_eine_zeile_mitten_auf_ihrem_pixel() -> None:
    zeile = _zeile("Überschrift")
    zeile.grund = 100.3  # 133,73 px
    grund, hoehe = pdf_treu._satzlage(pdf_treu.Absatz([zeile]), {("arimo", round(11.25, 1)): 12.77})
    assert grund == 134 * 0.75
    # 12,77 pt = 1089,7/64 px: Chromium rundet line-height auf 1090/64 px
    assert hoehe == 1090 * pdf_treu._LAYOUT_PT


@pytest.mark.parametrize("wert", [0.77, 1.03, 12.765, 25.52, 913.4, -0.86, -13.4, 0.004])
def test_abstand_auf_das_naechste_64stel_pixel(wert: float) -> None:
    """Chromium schneidet margin und padding auf 1/64 px ab (zur Null hin): Die Angabe trifft das nächste 1/64 px."""
    angabe = pdf_treu._abstand(wert)
    ziel = round(wert * 4 / 3 * 64)
    if ziel == 0:
        assert angabe is None
        return
    assert angabe is not None
    assert math.trunc(float(angabe.removesuffix("pt")) * 4 / 3 * 64) == ziel


@pytest.mark.parametrize(
    ("breite", "png", "hoehe_px"),
    [(462.1, (1155, 727), 387.796875), (452.35, (1130, 601), 320.765625), (459.1, (1147, 630), 336.203125)],
)
def test_bildhoehe_wie_chromium(breite: float, png: tuple[int, int], hoehe_px: float) -> None:
    """Gemessen an Gotenberg: Breite und Höhe aus dem Seitenverhältnis je auf 1/64 px abgeschnitten."""
    puffer = io.BytesIO()
    Image.new("1", png).save(puffer, format="PNG")
    bereich = pdf_treu.Bereich(0, 57.0, 100.0, 57.0 + breite, 100.0 + breite * png[1] / png[0], "bild", "fluss")
    absatz = pdf_treu.Absatz([], art="grafik", bereich=bereich, bild=puffer.getvalue())
    assert pdf_treu._bildhoehe(absatz) == hoehe_px * 0.75
    assert pdf_treu._unterkante(absatz, {}) == 100.0 + hoehe_px * 0.75


@pytest.mark.parametrize(
    ("ende", "getrennt"),
    [("aufgeführt.)", True), ("aufgeführt.“", True), ("aufgeführt. )", True), ("aufgeführt (", False)],
)
def test_satzende_vor_klammer_beendet_den_absatz(ende: str, getrennt: bool) -> None:
    """
    „(Die Abstimmungsergebnisse … sind unter Tagesordnungspunkt 16 aufgeführt.)“ endete im Original den Absatz. Das
    nächste Wort hätte noch in die Zeile gepasst; ohne Satzende galt das als Zeilenumbruch im selben Absatz.
    """
    vorige = _zeile(f"Die Abstimmungsergebnisse sind unter Tagesordnungspunkt 16 {ende}")
    naechste = _zeile("Herr Fuchs stellte den Antrag zur Abstimmung.")
    naechste.grund = vorige.grund + 12.75
    absaetze = pdf_treu._absaetze([vorige, naechste], 57.0, 553.0, [])
    assert len(absaetze) == (2 if getrennt else 1)


def test_zeile_nur_aus_klammer_ist_kein_satzende() -> None:
    """Eine eingerückte Zeile nur mit „)“: Ohne Text davor ist das kein Satzende, der Absatz geht weiter."""
    klammer = _zeile(")", x0=350.0)
    naechste = _zeile("Herr Fuchs stellte den Antrag zur Abstimmung.")
    naechste.grund = klammer.grund + 12.75
    assert len(pdf_treu._absaetze([klammer, naechste], 57.0, 553.0, [])) == 1


def test_zeilenhoehe_passt_zu_den_zeilen_aller_seiten() -> None:
    """
    Zwei Zeilen im Abstand 12,75 pt auf der ersten Seite, 41 im Abstand 12 pt auf der nächsten: Die Zeilenhöhe gilt auf
    beiden Seiten. Aus der ersten Seite allein (12,75 pt) stünde die letzte Zeile 30 pt zu tief; passt kein Raster zu
    allen Zeilen, bleibt es beim häufigsten Abstand.
    """
    zeilen = []
    for seite, start, schritt, anzahl in ((0, 400.0, 12.75, 2), (1, 95.0, 12.0, 41)):
        for i in range(anzahl):
            zeile = _zeile("Text der Niederschrift")
            zeile.seite, zeile.grund = seite, start + i * schritt
            zeilen.append(zeile)
    _, hoehe = pdf_treu._satzlage(pdf_treu.Absatz(zeilen), {})
    assert hoehe == 12.0

    # Word-Raster über zwei Seiten: dieselbe unrunde Zeilenhöhe trifft auf beiden jede Zeile
    zeilen = []
    for seite, start, anzahl in ((0, 900.3, 3), (1, 108.4, 12)):
        for i in range(anzahl):
            zeile = _zeile("Text der Niederschrift")
            zeile.seite, zeile.grund = seite, round(start + i * 16.865) * 0.75
            zeilen.append(zeile)
    grund, hoehe = pdf_treu._satzlage(pdf_treu.Absatz(zeilen), {})
    assert hoehe != 12.75
    for seite in (0, 1):
        auf_der_seite = [z.grund / 0.75 for z in zeilen if z.seite == seite]
        assert any(
            all(math.floor(t / 64 + i * hoehe / 0.75 + 0.5) == round(g) for i, g in enumerate(auf_der_seite))
            for t in range(round((auf_der_seite[0] - 1) * 64), round((auf_der_seite[0] + 1) * 64))
        )
    assert math.floor(grund / 0.75 + 0.5) == round(zeilen[0].grund / 0.75)


# --- Umbrüche und Ausrichtung wie im Original (Niederschrift) -----------------------------------------------------


def test_blocksatz_sperrt_auch_ein_knapp_passendes_wort() -> None:
    """
    Niederschrift S. 98: Nach der Rechnung passte „veranschlagt.“ mit 0,2 pt Luft noch in die Zeile, in Word nicht.
    Ohne Wortabstand passte es auch im Browser, und der Rest der Seite stand eine Zeile zu hoch.
    """
    erste, zweite = _zeile("Die Wege sollen breiter"), _zeile("werden und aufgeweitet.")
    natuerlich, zusatz = 20 * 5 + 3 * LEER, LEER + 6 * 5  # „werden“ mit Leerzeichen davor
    breite = natuerlich + zusatz + 0.2
    pdf_treu._wortabstaende(pdf_treu.Absatz([erste, zweite]), erste.x0 + breite, 0)
    wert = erste.laeufe[0].wortabstand
    assert natuerlich + zusatz + 4 * wert > breite + 0.3, "„werden“ passt sicher nicht mehr"
    assert natuerlich + 3 * wert <= breite - 0.3, "die Zeile selbst passt"


def test_einzeilig_am_einzug_anderer_absaetze_ist_linksbuendig() -> None:
    """
    „von der Verwaltung (Oberbürgermeister …):“ endet je nach Seite 0,5 bis 2,5 pt vor dem Rand, beginnt aber am Einzug
    von „auf Vorschlag der SPD-Fraktion:“. Rechtsbündig gesetzt stand die Zeile bis zu 2,5 pt daneben.
    """
    vorschlag = pdf_treu.Absatz([_zeile("auf Vorschlag der SPD-Fraktion:", x0=92.38)])
    zeile = _zeile(
        "von der Verwaltung (Oberbürgermeister oder ein/e von ihm vorgeschlagene/r Bedienstete/r):", x0=92.38
    )
    verwaltung = pdf_treu.Absatz([zeile])
    rechts = zeile.x1 + 0.48
    assert pdf_treu._ausrichtung(verwaltung, 70.5, rechts) == "right"
    datum = pdf_treu.Absatz([_zeile("Münster, 25.11.2026", x0=430.8)])
    pdf_treu._kanten_markieren([vorschlag, verwaltung, datum])
    assert pdf_treu._ausrichtung(verwaltung, 70.5, rechts) == "left"
    # Das Datum rechts beginnt an keiner anderen Kante: rechtsbündig
    assert not datum.an_kante
    assert pdf_treu._ausrichtung(datum, 70.5, datum.zeilen[0].x1 + 0.47) == "right"


def test_mittig_ohne_einzug_der_ersten_zeile() -> None:
    """„des Rates“ über „am Mittwoch, …“: Ein Einzug der ersten Zeile schob sie im Export 105 pt nach rechts."""
    links, rechts = 70.5, 541.92
    mitte = (links + rechts) / 2
    zeilen = []
    for nr, text in enumerate(("des Rates", "am Mittwoch, 10.12.2025, 17:00 Uhr - 20:03 Uhr,")):
        breite = sum(LEER if z == " " else 5.0 for z in text)
        zeile = _zeile(text, x0=mitte - breite / 2)
        zeile.grund = 100.0 + nr * 12.75
        zeilen.append(zeile)
    html = pdf_treu._absatz_html(pdf_treu.Absatz(zeilen), None, links, rechts, "arimo", 11.25, {})
    assert "text-align: center" in html
    assert "text-indent" not in html
    assert "padding-left" not in html


def test_nach_schraegstrich_bricht_chromium_um() -> None:
    """Chromium bricht nach „PARTEI/“ um, Word nicht: Schon „PARTEI/“ darf nicht mehr in die Zeile passen."""
    zeile, naechste = _zeile("Volt, FDP, Die"), _zeile("PARTEI/ÖDP, Herr Scholte)")
    assert pdf_treu._anschluss(zeile, naechste, LEER, browser=True) == (LEER + 7 * 5, 1)
    assert pdf_treu._anschluss(zeile, naechste, LEER) == (LEER + 7 * 5, 1)
    # Zwischen Ziffern bricht auch Chromium nicht um
    assert pdf_treu._anschluss(zeile, _zeile("1/2 Stunde"), LEER) == (LEER + 3 * 5, 1)


def test_zwei_zeilen_blocksatz_bis_drei_pt_vor_dem_rand() -> None:
    """
    Word im Kompatibilitätsmodus: Gedehnte Zeilen enden je nach Rundung bis 2,7 pt vor dem Ende der längsten Zeile
    (Niederschrift S. 94). Linksbündig gesetzt stimmte kein Wortabstand. Die gedehnte Zeile zeigt die Kante.
    """
    letzte = _zeile("PARTEI/ÖDP, Herr Scholte)")
    gedehnt = _zeile("Der Rat beschloss mit Mehrheit", dehnung=4.0)
    absatz = pdf_treu.Absatz([gedehnt, letzte])
    assert pdf_treu._ausrichtung(absatz, 57.0, gedehnt.x1 + 2.69) == "justify"
    assert absatz.rand_rechts == gedehnt.x1
    assert pdf_treu._ausrichtung(pdf_treu.Absatz([gedehnt, letzte]), 57.0, gedehnt.x1 + 3.2) == "left"
    normal = _zeile("Der Rat beschloss mit Mehrheit")
    assert pdf_treu._ausrichtung(pdf_treu.Absatz([normal, letzte]), 57.0, normal.x1 + 2.69) == "left"


def test_blocksatz_dehnt_den_tabulator_hinter_dem_listenzeichen_nicht() -> None:
    """
    Chromium dehnt im Blocksatz auch den Tabulator hinter „1.“, Word nicht: Der Text der ersten Zeile rückte um bis zu
    8 pt nach rechts. Der Wortabstand füllt die Zeile deshalb bis auf 0,6 pt.
    """
    erste, zweite = _zeile("1. Die Satzung zur Änderung der"), _zeile("Betriebssatzung der Stadtwerke")
    natuerlich, breite = 24 * 5 + 4 * LEER, 160.0
    pdf_treu._wortabstaende(pdf_treu.Absatz([erste, zweite]), erste.zeichen[3][1] + breite, 3)
    assert natuerlich + 4 * erste.laeufe[0].wortabstand == pytest.approx(breite - 0.6, abs=0.01)
    # Lässt sich der Rest nach der Trennung nicht aussperren (ein Buchstabe, so breit wie der Strich), passt die Zeile
    getrennt, rest = _zeile("1. Die Wege sollen verbrei-"), _zeile("t und weitere Wörter")
    natuerlich = 21 * 5 + 3 * LEER
    pdf_treu._wortabstaende(pdf_treu.Absatz([getrennt, rest]), getrennt.zeichen[3][1] + natuerlich + 1.0, 3)
    assert natuerlich + 3 * getrennt.laeufe[0].wortabstand <= natuerlich + 1.0 - 0.3 + 0.01
    # Ohne Listenzeichen dehnt der Blocksatz die Zeile: kein Wortabstand nötig
    ohne, folge = _zeile("Die Satzung zur Änderung der"), _zeile("Betriebssatzung der Stadtwerke")
    pdf_treu._wortabstaende(pdf_treu.Absatz([ohne, folge]), ohne.x0 + breite, 0)
    assert ohne.laeufe[0].wortabstand == 0.0


def test_letzte_zeile_im_blocksatz_gleicht_auch_die_leerzeichen_aus() -> None:
    """
    Word (Kompatibilitätsmodus) zeichnet Leerzeichen schmaler als ihr Vorschub. In gedehnten Zeilen gleicht der
    Blocksatz das aus, in der letzten Zeile nicht: Ihre Wörter rückten im Export bis 5 pt nach rechts.
    """

    def schmal(text: str) -> pdf_treu.Zeile:
        zeile = _zeile(text, dehnung=-0.75)
        zeile.zeichen = [(z, a, a + LEER) if z == " " else (z, a, b) for z, a, b in zeile.zeichen]
        zeile.grund = 112.75
        return zeile

    gedehnt = _zeile("Der Rat beschloss mit Mehrheit", dehnung=4.0)
    letzte = schmal("und weitere Wörter am Ende")
    pdf_treu._absatz_html(pdf_treu.Absatz([gedehnt, letzte]), None, 57.0, gedehnt.x1 + 0.25, "arimo", 11.25, {}, True)
    assert letzte.laeufe[0].zeichenabstand == pytest.approx(-0.75 * 4 / 25)
    # Ragt die letzte Zeile über die Kante (Rundung), bleibt es bei den Wörtern: In voller Breite bräche sie um
    lang = schmal("und weitere Wörter am Ende der langen Zeile")
    pdf_treu._absatz_html(pdf_treu.Absatz([gedehnt, lang]), None, 57.0, gedehnt.x1 + 0.25, "arimo", 11.25, {}, True)
    assert lang.laeufe[0].zeichenabstand == 0.0


@pytest.mark.parametrize(
    ("text", "marke"),
    [
        ("o   Für digitalisierte Prozesse", "o"),
        ("o Für digitalisierte", None),
        # Wingdings-Zeichen nach der Symbolersetzung
        ("❖   Für digitalisierte Prozesse", "❖"),
        ("➢   Für digitalisierte Prozesse", "➢"),
    ],
)
def test_o_als_listenzeichen_der_zweiten_ebene(text: str, marke: str | None) -> None:
    """Word setzt in der zweiten Ebene „o“ (Courier New); dahinter eine deutliche Lücke, sonst ist es Text."""
    erkannt = pdf_treu._listenzeichen(_zeile(text))
    assert (erkannt[0] if erkannt else None) == marke


# --- Tabellen, Ausrichtung und Listen wie im Original (Niederschrift) ----------------------------------------------


def _bei(zeile: pdf_treu.Zeile, grund: float, seite: int = 0) -> pdf_treu.Zeile:
    zeile.grund, zeile.seite = grund, seite
    zeile.oben, zeile.unten = grund - 9.0, grund + 3.0
    return zeile


def test_zellen_auf_versetzten_grundlinien_bleiben_in_der_tabelle() -> None:
    """
    Word setzt „wöchentlic“ 0,75 pt über „14-täglich“ (Niederschrift S. 93). Die Regel für zweispaltige Köpfe schob die
    rechte Zelle in den Hintergrund, und sie fehlte im Export. In derselben Grafik entscheidet die Grafik.
    """
    darueber = _bei(_zeile("Abfallgebühren im Überblick", x0=71.0), 560.0)
    links_ = _bei(_zeile("14-täglich", x0=249.3), 614.8)
    rechts_ = _bei(_zeile("wöchentlic", x0=427.3), 614.05)
    darunter = _bei(_zeile("35 Liter 59,40 €", x0=77.0), 660.6)
    tabelle = pdf_treu.Bereich(0, 71.35, 577.28, 540.67, 725.15, "pfad")
    zeilen = [darueber, links_, rechts_, darunter]
    pdf_treu._klassifizieren(zeilen, [tabelle], 70.85, 541.0, 595.0, 842.0)
    assert tabelle.rolle == "fluss"
    assert links_.rolle == rechts_.rolle == "grafik"
    # Ohne Grafik bleibt es bei der Regel: die rechte Zeile ist Hintergrund (Kopf mit Datum rechts)
    a, b = _bei(_zeile("14-täglich", x0=249.3), 614.8), _bei(_zeile("wöchentlic", x0=427.3), 614.05)
    pdf_treu._klassifizieren([a, b], [], 70.85, 541.0, 595.0, 842.0)
    assert (a.rolle, b.rolle) == ("fluss", "hintergrund")


def test_strich_unter_einem_verweis_enthaelt_die_zeile_nicht() -> None:
    """Eine 2 pt hohe Linie unter „Aus Stoffströmen …“ machte die Zeile zum Bild (Wahlprogramm S. 15)."""
    darueber = _bei(_zeile("europäische Mittel nach Münster (siehe auch"), 114.0)
    verweis = _bei(_zeile("Aus Stoffströmen wird Fortschritt). Das schafft Vertrauen"), 129.0)
    darunter = _bei(_zeile("Stärke. Auch kommunale Projekte wie Batteriespeicher"), 144.0)
    strich = pdf_treu.Bereich(0, 57.0, 129.5, 230.0, 131.5, "pfad")
    pdf_treu._klassifizieren([darueber, verweis, darunter], [strich], 56.5, 541.0, 595.0, 842.0)
    assert verweis.rolle == "fluss"
    assert strich.rolle == "hintergrund"


def test_unterstreichung_aus_zwei_pt_strich_und_durchstreichung() -> None:
    """Striche bis 2,5 pt unter dem Text unterstreichen; durch die Mitte der Kleinbuchstaben streichen sie durch."""
    unter = _bei(_zeile("Aus Stoffströmen"), 129.0)
    durch = _bei(_zeile("Thomas Wermers"), 248.5)
    durch.laeufe[0].quelle = "CronosPro-Regular"
    striche = [
        pdf_treu.Bereich(0, unter.x0, 129.5, unter.x1, 131.5, "pfad"),
        pdf_treu.Bereich(0, durch.x0, 245.5, durch.x1, 246.2, "pfad"),
    ]
    pdf_treu._unterstreichungen([unter, durch], striche)
    assert all(b.rolle == "unterstreichung" for b in striche)
    assert unter.laeufe[0].unterstrichen and not unter.laeufe[0].durchgestrichen
    assert durch.laeufe[0].durchgestrichen and not durch.laeufe[0].unterstrichen
    # Die Schrift des Originals bleibt (sonst fehlte der Ausgleich einer ersetzten Schrift)
    assert durch.laeufe[0].quelle == "CronosPro-Regular"
    assert "<s>" in pdf_treu._lauf_html(durch.laeufe[0], "arimo", 11.25, "Thomas Wermers")


def test_umbruch_nach_bindestrich() -> None:
    """„Ja-“ hätte nach „Abgegebene Stimmen:“ noch gepasst: Die Zeile endete von Hand (Niederschrift S. 85)."""
    erste = _zeile("Abgegebene Stimmen:", x0=71.35)
    zweite = _bei(_zeile("Ja-Stimmen:", x0=71.35), 112.75)
    rechts = erste.x1 + LEER + 3 * 5 + 2.0  # „Ja-“ passt, „Ja-Stimmen:“ nicht
    absaetze = pdf_treu._absaetze([erste, zweite], 70.85, rechts, [])
    assert len(absaetze) == 2
    # Chromium bricht ebenso nach dem Bindestrich um: Schon „Ja-“ muss im Anschluss zählen
    assert pdf_treu._anschluss(erste, zweite, LEER) == (LEER + 3 * 5, 1)


def test_wort_zu_breit_fuer_die_zelle_bleibt_ganz() -> None:
    """„wöchentlic“ | „h“: Word bricht ein Wort, das allein nicht in die Zelle passt; der Text bleibt „wöchentlich“."""
    zeile, rest = _zeile("wöchentlic"), _bei(_zeile("h"), 112.75)
    zeile.wortumbruch = True
    absatz = pdf_treu.Absatz([zeile, rest])
    text = "".join(t for _, t in pdf_treu._zeilen_text(absatz))
    assert text == "wöchentlic\u200bh"
    assert pdf_treu._anschluss(zeile, rest, LEER) == (5.0, 0)


def test_mittig_an_der_mitte_des_originals() -> None:
    """„Nr.“ steht in Word 2,8 pt links der Zellmitte: Der Kasten endet so, dass seine Mitte die des Originals ist."""
    zeile = _zeile("Nr.", x0=181.73)
    mitte = (zeile.x0 + zeile.x1) / 2
    absatz = pdf_treu.Absatz([zeile])
    rand = pdf_treu._ausgerichtet_bis(absatz, "center", 170.8, 212.9)
    assert rand is not None and rand > 0
    assert (170.8 + 212.9 - rand) / 2 == pytest.approx(mitte)
    # Rechtsbündig: an das Ende der Zeile
    datum = pdf_treu.Absatz([_zeile("Münster, 25.11.2026", x0=430.8)])
    assert pdf_treu._ausgerichtet_bis(datum, "right", 70.0, 524.45) == pytest.approx(524.45 - datum.zeilen[0].x1)


def test_haengender_einzug_mit_gerundetem_tabstopp() -> None:
    """
    Word rundet den Tabstopp nach „1.“ auf ein Pixel: Text der ersten Zeile bei 106,62, Folgezeilen bei 107,37 pt
    (Niederschrift S. 105). Einzug für die Folgezeilen, die erste Zeile rückt mit einem Abstand zurück.
    """
    erste = _zeile("1. Der Rat der Stadt Münster erkennt die Notwendigkeit", x0=89.35)
    erste.zeichen = [(z, a, b) for z, a, b in erste.zeichen]
    # Lücke nach „1.“ bis 106,62
    verschub = 106.62 - erste.zeichen[3][1]
    erste.zeichen = erste.zeichen[:3] + [(z, a + verschub, b + verschub) for z, a, b in erste.zeichen[3:]]
    erste.x1 += verschub
    folge = _bei(_zeile("Bahnübergänge in Sudmühle und Mariendorf", x0=107.37), 112.75)
    html = pdf_treu._absatz_html(pdf_treu.Absatz([erste, folge]), None, 70.5, 540.0, "arimo", 11.25, {})
    assert "padding-left: 36.87pt" in html
    assert "text-indent: -18.02pt; tab-size: 18.02pt" in html
    assert "margin-left: -0.75pt" in html


def test_inhaltsverzeichnis_je_eintrag_ein_absatz() -> None:
    """Einträge mit Füllzeichen bis zur Seitenzahl wurden zu einem Block im Blocksatz verbunden (Wahlprogramm S. 3)."""
    zeilen = [
        _bei(_zeile("MÜNSTER UND DIE EU …………………………..5"), 100.0),
        _bei(_zeile("Unser europäisches Münster……………………6", x0=72.0), 112.75),
        _bei(_zeile("Ankommen, Erleben und Identität stärken………6", x0=72.0), 125.5),
    ]
    assert len(pdf_treu._absaetze(zeilen, 56.5, 541.0, [])) == 3


# --- Seiten, Hintergrund und ersetzte Schriften (Wahlprogramm, Koalitionsvertrag) ----------------------------------


def _absatz_auf(*seiten: int) -> pdf_treu.Absatz:
    return pdf_treu.Absatz([_bei(_zeile("Text"), 100.0 + 12.75 * i, seite) for i, seite in enumerate(seiten)])


def test_seiten_ohne_fliesstext_bleiben_eigene_seiten() -> None:
    """
    Titel- und Kapitelblätter tragen keinen Fließtext. Ohne Umbrüche rückte der Text späterer Seiten auf sie, über
    ihren Hintergrund (Wahlprogramm: das Inhaltsverzeichnis von Seite 3 auf dem Titelblatt).
    """
    assert pdf_treu._seitenumbrueche(None, _absatz_auf(2), 780.0, {}) == 2
    assert pdf_treu._seitenumbrueche(_absatz_auf(3), _absatz_auf(6), 780.0, {}) == 3
    assert pdf_treu._seitenumbrueche(None, _absatz_auf(0), 780.0, {}) == 0


def test_einzelne_zeile_am_seitenrand_wie_im_original() -> None:
    """Word ohne Absatzkontrolle: eine Zeile allein am Seitenende. Eine Überschrift in anderer Schrift zählt nicht."""
    assert pdf_treu._einzelzeilen([_absatz_auf(3, 4, 4, 4)])
    assert not pdf_treu._einzelzeilen([_absatz_auf(3, 3, 4, 4)])
    ueberschrift = _absatz_auf(3, 3, 3, 4)
    ueberschrift.zeilen[-1].laeufe[0].quelle = "CronosPro-BoldCapt"
    for zeile in ueberschrift.zeilen[:-1]:
        zeile.laeufe[0].quelle = "CronosPro-Regular"
    assert not pdf_treu._einzelzeilen([ueberschrift])


def test_oberkante_fortgesetzter_absaetze() -> None:
    """Fortsetzungen beginnen 1,1 pt unter dem höchsten Seitenanfang: eigene Oberkante (Wahlprogramm)."""
    neu = _absatz_auf(1, 1)
    neu.zeilen[0].grund = neu.zeilen[0].grund - 1.14
    fortgesetzt = _absatz_auf(1, 2)
    fortgesetzt.zeilen[1].grund = 100.0
    _, oben_folge, _ = pdf_treu._satzspiegel([fortgesetzt, neu], {}, 3, 842.0)
    oben = pdf_treu._fortsetzung_oben([fortgesetzt, neu], {}, oben_folge)
    # Die Oberkante der Fortsetzung auf Seite 2, tiefer als der höchste Seitenanfang (der neue Absatz auf Seite 1)
    assert oben == pdf_treu._kaesten(fortgesetzt, {})[1][1]
    assert oben > oben_folge + 0.5
    # Weiter als 3 pt darunter: kein eigener Wert
    assert pdf_treu._fortsetzung_oben([fortgesetzt, neu], {}, oben_folge - 5) is None


@pytest.mark.parametrize(
    ("quelle", "ersetzt"),
    [
        ("AAAAAA+ArialMT", False),
        ("Carlito-Regular", False),
        ("HAAAAA+Calibri", False),
        ("TimesNewRomanPSMT", False),
        ("AAAAAA+Ubuntu-Regular", False),
        ("CronosPro-Regular", True),
        ("GAAAAA+SourceSansPro-Regular", True),
        ("EAAAAA+UbuntuSans-Bold", True),
        ("Georgia", True),
        ("", False),
    ],
)
def test_ersetzte_schrift(quelle: str, ersetzt: bool) -> None:
    assert pdf_treu._ersetzt(quelle) is ersetzt


def test_ersetzte_schrift_wird_so_breit_wie_im_original() -> None:
    """
    Cronos Pro in Arimo: Zeilen brachen anders um, Text lief über die Seite (Koalitionsvertrag 85 statt 69 Seiten).
    Ein Zeichenabstand macht jedes Stück so breit wie im Original; ein Stück aus n Zeichen hat n − 1 Abstände.
    """
    text = "Seit über fünf Jahren"
    zeile = _zeile(text, breite=4.2)
    zeile.laeufe[0].quelle = "CronosPro-Regular"
    pdf_treu._ersatz_ausgleichen(zeile)
    original = zeile.zeichen[-1][2] - zeile.zeichen[0][1]
    vorschuebe = [schriften.vorschub("arimo", False, False, z) for z in text]
    assert all(v is not None for v in vorschuebe)
    im_satz = sum((v or 0.0) * 11.25 for v in vorschuebe)
    assert zeile.laeufe[0].ersatz == pytest.approx((original - im_satz) / (len(text) - 1), abs=0.001)
    assert pdf_treu._im_browser(zeile, 0, len(text)) - zeile.laeufe[0].ersatz == pytest.approx(original, abs=0.02)
    # Ein Zeichenabstand aus der Pixelrundung zählt schon: Der Ausgleich ergänzt nur den Rest
    gerundet = _zeile(text, breite=4.2)
    gerundet.laeufe[0].quelle = "CronosPro-Regular"
    gerundet.laeufe[0].zeichenabstand = 0.1
    pdf_treu._ersatz_ausgleichen(gerundet)
    assert gerundet.laeufe[0].ersatz == pytest.approx(zeile.laeufe[0].ersatz - 0.1, abs=0.001)
    # Eigene Schrift (Arimo für Arial): nichts auszugleichen
    eigen = _zeile(text, breite=4.2)
    eigen.laeufe[0].quelle = "ArialMT"
    pdf_treu._ersatz_ausgleichen(eigen)
    assert eigen.laeufe[0].ersatz == 0.0


def test_unterschneidung_erst_ab_echten_paaren() -> None:
    """Word schreibt Lagen gerundet (bis 0,17 pt daneben): keine Unterschneidung (Antrag aus Word, „r,“ 1,1 pt)."""
    gerundet = _zeile("Münster gestalten und Europa bewegen " * 3)
    gerundet.zeichen = [(z, a + (0.1 if i % 3 else 0.0), b) for i, (z, a, b) in enumerate(gerundet.zeichen)]
    assert not pdf_treu._mit_unterschneidung([gerundet])
    unterschnitten = _zeile("Verantwortung für Münster " * 4)
    unterschnitten.zeichen = [(z, a - (0.6 if z == "e" else 0.0), b) for z, a, b in unterschnitten.zeichen]
    assert pdf_treu._mit_unterschneidung([unterschnitten])


def _icc_pdf() -> bytes:
    """Eine Seite mit hellgrauer Fläche in einem ICC-Farbraum (wie InDesign) und einer Zeile Fließtext."""
    from PIL import ImageCms
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject

    puffer = io.BytesIO()
    leinwand = canvas.Canvas(puffer, pagesize=A4)
    leinwand.setFont("Helvetica", 11)
    leinwand.drawString(72, 700, "Seit über fünf Jahren tragen GRÜNE, SPD und Volt gemeinsam Verantwortung.")
    leinwand.drawString(72, 686, "Gleichzeitig ist uns gemeinsam klar: Es gibt noch viele Aufgaben zu erledigen.")
    leinwand.save()
    schreiber = PdfWriter(clone_from=PdfReader(io.BytesIO(puffer.getvalue())))
    seite = schreiber.pages[0]
    profil = DecodedStreamObject()
    profil.set_data(ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes())
    profil[NameObject("/N")] = NumberObject(3)
    farbraum = ArrayObject([NameObject("/ICCBased"), schreiber._add_object(profil)])
    ressourcen = seite["/Resources"].get_object()
    assert isinstance(ressourcen, DictionaryObject)
    ressourcen[NameObject("/ColorSpace")] = DictionaryObject({NameObject("/CS0"): farbraum})
    flaeche = b"q /CS0 cs 0.939 0.939 0.939 scn 0 0 595 300 re f Q\n"
    inhalt = seite.get_contents()
    assert inhalt is not None
    neu = DecodedStreamObject()
    neu.set_data(flaeche + inhalt.get_data())
    seite[NameObject("/Contents")] = schreiber._add_object(neu)
    ausgabe = io.BytesIO()
    schreiber.write(ausgabe)
    return ausgabe.getvalue()


def test_hintergrund_behaelt_icc_farben() -> None:
    """
    PDFium baut den Inhalt einer Seite neu auf und verlor dabei ICC-Farben: Das hellgraue Titelblatt des
    Koalitionsvertrags wurde schwarz. Gestrichen werden nur die Befehle des Fließtexts, alles andere bleibt.
    """
    ergebnis = pdf_treu.uebernehmen(_icc_pdf())
    assert "Verantwortung" not in _text(ergebnis.hintergrund_pdf)
    bild = pdfium.PdfDocument(ergebnis.hintergrund_pdf)[0].render(scale=0.5).to_pil().convert("RGB")
    r, g, b = bild.getpixel((bild.width // 2, bild.height - 20))
    assert min(r, g, b) > 200, (r, g, b)


@pytest.mark.django_db
def test_satz_reicht_fortsetzung_einzelzeilen_und_zahlfarbe_weiter(org: Any) -> None:
    """Oberkante fortgesetzter Absätze, einzelne Zeilen am Seitenrand und Farbe der Seitenzahl kommen im Satz an."""
    briefpapier = OrganizationLetterhead(
        organization=org,
        kind="pdf",
        satz={
            "raender": {"oben": 20.0, "oben_folge": 17.7, "oben_fortsetzung": 18.1},
            "einzelzeilen": True,
            "seitenzahl": {"text": "{n}", "grund_mm": 290.0, "x_mm": 70.0, "farbe": "#ffffff"},
        },
    )
    briefpapier.pdf_file.name = "hintergrund.pdf"
    konfig = satz_konfig(briefpapier)
    assert konfig["raender"]["oben_fortsetzung"] == pytest.approx(18.1)
    assert konfig["treu_einzelzeilen"] is True
    assert konfig["briefpapier"]["seitenzahl"]["farbe"] == "#ffffff"
    # Nur Hexfarben: Alles andere landete als Attribut im SVG der Seite
    briefpapier.satz = {"raender": {}, "seitenzahl": {"text": "{n}", "farbe": 'red" onload="x'}}
    assert satz_konfig(briefpapier)["briefpapier"]["seitenzahl"]["farbe"] == ""
    # Ohne Angaben wie bisher
    briefpapier.satz = {"raender": {}}
    konfig = satz_konfig(briefpapier)
    assert "oben_fortsetzung" not in konfig["raender"]
    assert konfig["treu_einzelzeilen"] is False


def test_kein_absatz_ueber_eine_seite_ohne_fliesstext() -> None:
    """Seite 2 ist ein Bild: Der Text von Seite 1 und 3 sind zwei Absätze, damit die Seite dazwischen bleibt."""
    zeilen = [
        _bei(_zeile("Wir setzen auf Investitionen, die sich doppelt auszahlen und"), 780.0, 0),
        _bei(_zeile("für die Umwelt und für den Haushalt gut sind."), 60.0, 2),
    ]
    assert len(pdf_treu._absaetze(zeilen, 56.5, 541.0, [])) == 2


def _befehle(*paare: tuple[list[Any], bytes]) -> list[Any]:
    return list(paare)


def test_gestrichener_text_behaelt_seinen_vorschub() -> None:
    """
    Folgt im selben Textblock ein bleibender Text ohne neue Position, setzt er am Ende des gestrichenen an: Dieser
    bleibt unsichtbar stehen. Mit neuer Position (Td) entfällt er.
    """
    from pypdf.generic import FloatObject, NumberObject, TextStringObject

    raw = pdfium.raw
    text = raw.FPDF_PAGEOBJ_TEXT
    weg, bleibt = (text, True, None), (text, False, None)
    tj = ([TextStringObject("Fließtext")], b"Tj")
    rest = ([TextStringObject("Kopf")], b"Tj")
    td = ([FloatObject(0), FloatObject(-14)], b"Td")
    ohne_position = pdf_treu._befehle_filtern(
        raw, _befehle(([], b"BT"), tj, rest, ([], b"ET")), [weg, bleibt], None, None, [0]
    )
    assert [b for _, b in ohne_position] == [b"BT", b"Tr", b"Tj", b"Tr", b"Tj", b"ET"]
    assert ohne_position[1][0] == [NumberObject(3)] and ohne_position[3][0] == [NumberObject(0)]
    mit_position = pdf_treu._befehle_filtern(
        raw, _befehle(([], b"BT"), tj, td, rest, ([], b"ET")), [weg, bleibt], None, None, [0]
    )
    assert [b for _, b in mit_position] == [b"BT", b"Td", b"Tj", b"ET"]
    # Zwei gestrichene Befehle vor dem bleibenden: Beide Vorschübe bleiben (unsichtbar)
    zwei = pdf_treu._befehle_filtern(
        raw, _befehle(([], b"BT"), tj, tj, rest, ([], b"ET")), [weg, weg, bleibt], None, None, [0]
    )
    assert [b for _, b in zwei] == [b"BT", b"Tr", b"Tj", b"Tr", b"Tr", b"Tj", b"Tr", b"Tj", b"ET"]


def test_gefiltertes_formular_ist_eine_kopie() -> None:
    """Ein Formular, aus dem Text wegfällt, wird kopiert: Andere Seiten mit demselben Formular behalten ihren Text."""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, StreamObject

    raw = pdfium.raw
    schreiber = PdfWriter()
    formular = DecodedStreamObject()
    formular.set_data(b"BT /F1 11 Tf 72 700 Td (Kopfzeile) Tj ET")
    formular[NameObject("/Type")] = NameObject("/XObject")
    formular[NameObject("/Subtype")] = NameObject("/Form")
    verweis = schreiber._add_object(formular)
    xobjekte = DictionaryObject({NameObject("/Fm0"): verweis})
    ressourcen = DictionaryObject({NameObject("/XObject"): xobjekte})
    objekte: list[pdf_treu._Objekt] = [(raw.FPDF_PAGEOBJ_FORM, False, [(raw.FPDF_PAGEOBJ_TEXT, True, None)])]
    neu = pdf_treu._befehle_filtern(raw, [([NameObject("/Fm0")], b"Do")], objekte, ressourcen, schreiber, [0])
    assert neu == [([NameObject("/MdHg1")], b"Do")]
    original = verweis.get_object()
    kopie = xobjekte["/MdHg1"].get_object()
    assert isinstance(original, StreamObject) and isinstance(kopie, StreamObject)
    assert b"Kopfzeile" in original.get_data()
    assert b"Kopfzeile" not in kopie.get_data()
