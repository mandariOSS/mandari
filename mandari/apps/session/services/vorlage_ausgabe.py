# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vorlage als Dokument im Hauslayout (Issue #150): Editor, Druckansicht, PDF, Word, OpenDocument und Word-Import.

- PDF über die Satz-Kette wie in Work (``apps/common/satz_druck.py``, headless Chromium über ``GOTENBERG_URL``):
  Seiten, Briefkopf, Infoblock und Abschnitte genau wie in der Seitenansicht des Editors. Ohne Chromium oder wenn der
  Satz scheitert, setzt xhtml2pdf eine schlichte Fassung (``session/pdf/vorlage.html``).
- Word und OpenDocument über die gemeinsamen Schreiber (``apps/common/dokumentformate``): Briefkopf als Kopfzeile,
  Infoblock und Beratungsfolge als Tabelle, Abschnitte mit ihrer Überschrift.
- Word-Import (``apps/common/dokumentimport.py``): Absätze, Listen, Tabellen und Formatierung; Überschriften, die
  wie ein Abschnitt heißen, verteilen den Text auf die Abschnitte.
"""

from __future__ import annotations

import io
import logging
import re
from collections.abc import Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from django.template.loader import render_to_string
from django.utils.html import escape
from django.utils.safestring import SafeString

from apps.common import satz_druck, schriften
from apps.common.dokumentformate import modell
from apps.common.editor_html import safe_editor_html, sanitize_editor_html
from apps.common.uploads import MB, validate_upload

from . import hausvorlage_service, vorlagen_inhalt, vorlagenart_service
from .hausvorlage_service import Abschnitt, Hausvorlage

if TYPE_CHECKING:
    from apps.session.models import SessionPaper, SessionPaperKind, SessionTenant

logger = logging.getLogger(__name__)

#: Zusätzliche Stile der Vorlage im Druckpaket und im Editor (Infoblock, Abschnitte, Platzhalter)
STIL = "vorlage-dokument.css"
#: Word-Import: nur .docx, höchstens so groß wie der Import in Work
IMPORT_ENDUNGEN = frozenset({".docx"})
IMPORT_MAX_BYTES = 25 * MB

#: Meldung, wenn eine Word-Datei sich nicht lesen lässt (fest, ohne Text der Ausnahme)
WORD_UNLESBAR: Final = "Die Word-Datei ließ sich nicht lesen."

FORMATE: dict[str, tuple[str, str]] = {
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx"),
    "odt": ("application/vnd.oasis.opendocument.text", "odt"),
}

_UEBERSCHRIFT_RE = re.compile(r"<h([1-3])\b[^>]*>(.*?)</h\1\s*>", re.IGNORECASE | re.DOTALL)


@dataclass(frozen=True)
class VorlagenDokument:
    """Alles, was Editor und Ausgabe zu einer Vorlage brauchen."""

    paper: SessionPaper
    art: SessionPaperKind | None
    hausvorlage: Hausvorlage
    gliederung: tuple[Abschnitt, ...]
    werte: dict[str, str]
    stationen: list[dict[str, str]]

    @property
    def html(self) -> str:
        """Dokument mit den aktuellen Werten der Platzhalter (Editor und Ausgabe)."""
        return vorlagen_inhalt.mit_werten(
            vorlagen_inhalt.grundgeruest(self.paper, self.gliederung, self.werte), self.werte
        )

    @property
    def dateiname(self) -> str:
        basis = re.sub(r"[^\w.-]+", "_", self.paper.reference or str(self.paper.name))[:80].strip("_")
        return basis or "Vorlage"

    def konfig(self) -> dict[str, Any]:
        kopf = hausvorlage_service.kopf_html(self.hausvorlage, self.paper.tenant, self.werte, self.stationen)
        return hausvorlage_service.satz_konfig(self.hausvorlage, kopf=kopf, werte=self.werte)


def gliederung_fuer(art: SessionPaperKind | None, grundart: str, hausvorlage: Hausvorlage) -> tuple[Abschnitt, ...]:
    return hausvorlage_service.gliederung(hausvorlage, vorlagenart_service.regeln(art, grundart))


def felder_ableiten(paper: SessionPaper) -> dict[str, str]:
    """
    Textfelder der Vorlage aus ihrem Dokument mit den aktuellen Werten der Platzhalter: beim Speichern im Editor, bei
    geänderten Angaben und bei der Vergabe der Nummer.
    """
    art = vorlagenart_service.art_fuer(paper)
    hausvorlage = hausvorlage_service.fuer_art(art, paper.tenant)
    gliederung = gliederung_fuer(art, paper.paper_type, hausvorlage)
    werte = hausvorlage_service.platzhalter_werte(paper, art.label if art is not None else "")
    return vorlagen_inhalt.ableiten(paper.content_html, gliederung, werte)


def dokument(paper: SessionPaper, rechte: Collection[str] = ()) -> VorlagenDokument:
    """
    Dokument der Vorlage für Editor und Ausgabe. ``rechte``: Rechte der lesenden Person; Stationen der Beratungsfolge,
    die sie nicht sehen darf, stehen nur als „Nichtöffentliche Beratung“ im Kopf (ohne Rechte: alle nichtöffentlichen).
    """
    art = vorlagenart_service.art_fuer(paper)
    hausvorlage = hausvorlage_service.fuer_art(art, paper.tenant)
    return VorlagenDokument(
        paper=paper,
        art=art,
        hausvorlage=hausvorlage,
        gliederung=gliederung_fuer(art, paper.paper_type, hausvorlage),
        werte=hausvorlage_service.platzhalter_werte(paper, art.label if art is not None else ""),
        stationen=hausvorlage_service.beratungsfolge(paper, rechte),
    )


# --- Druck und PDF ---------------------------------------------------------------------------------------------------


def druck_kontext(dok: VorlagenDokument, *, paket: bool) -> dict[str, Any]:
    """Kontext der Druckansicht (``satz/druck.html``); ``paket``: flache Dateinamen für Chromium."""
    return {
        "title": str(dok.paper.name),
        "konfig": dok.konfig(),
        "inhalt": dok.html,
        "paket": paket,
        "zusatz_css": [STIL],
    }


def pdf(dok: VorlagenDokument) -> bytes:
    """PDF der Vorlage: Satz-Kette über Chromium, sonst xhtml2pdf."""
    from apps.common import pdf_chromium

    if pdf_chromium.verfuegbar():
        try:
            return pdf_chromium.html_zu_pdf(satz_druck.paket(druck_kontext(dok, paket=True)))
        except (pdf_chromium.ChromiumNichtVerfuegbarError, satz_druck.DruckNichtMoeglichError) as fehler:
            logger.warning(
                "PDF der Vorlage über die Satz-Kette nicht möglich, bisheriger Weg: %s", type(fehler).__name__
            )
    from apps.common.pdf import html_to_pdf

    return html_to_pdf(render_to_string("session/pdf/vorlage.html", einfacher_kontext(dok)))


def einfacher_kontext(dok: VorlagenDokument) -> dict[str, Any]:
    """Kontext der schlichten PDF-Fassung (xhtml2pdf) und der Sitzungsmappe."""
    return {
        "tenant": dok.paper.tenant,
        "paper": dok.paper,
        "hausvorlage": dok.hausvorlage,
        "info": [
            (hausvorlage_service.INFOFELDER[key], dok.werte.get(key, ""))
            for key in dok.hausvorlage.info_fields
            if key != "beratungsfolge" and dok.werte.get(key)
        ],
        "stationen": dok.stationen if "beratungsfolge" in dok.hausvorlage.info_fields else [],
        "abschnitte": mappe_abschnitte(dok),
    }


def mappe_abschnitte(dok: VorlagenDokument) -> list[tuple[str, SafeString]]:
    """
    (Überschrift, bereinigtes HTML zum Ausgeben) je gefülltem Abschnitt; leer ohne gespeichertes Dokument. Das HTML
    geht noch einmal durch die Positivliste und ist damit im Template ohne Maskieren ausgebbar.
    """
    if not dok.paper.content_html:
        return []
    html = vorlagen_inhalt.mit_werten(vorlagen_inhalt.normalisieren(dok.paper.content_html, dok.gliederung), dok.werte)
    return [(titel, safe_editor_html(inhalt)) for titel, inhalt in vorlagen_inhalt.inhalt_ohne_titel(html)]


# --- Word und OpenDocument -------------------------------------------------------------------------------------------


def _flach(dok: VorlagenDokument, kopfzeilen: list[str]) -> str:
    """
    Dokument ohne Abschnittshüllen für die Schreiber: Kopfzeilen (nur OpenDocument, Word setzt sie in die Kopfzeile),
    Infoblock, Betreff, Beratungsfolge und Abschnitte.
    """
    teile: list[str] = [f"<p><strong>{escape(zeile)}</strong></p>" for zeile in kopfzeilen]
    info = einfacher_kontext(dok)
    if info["info"]:
        zeilen = "".join(f"<tr><td>{escape(k)}</td><td>{escape(v)}</td></tr>" for k, v in info["info"])
        teile.append(f'<table data-rahmen="ohne"><tbody>{zeilen}</tbody></table>')
    teile.append(f"<h1>{escape(dok.paper.name)}</h1>")
    if info["stationen"]:
        zeilen = "".join(
            f"<tr><td>{escape(s['gremium'])}</td><td>{escape(s['termin'])}</td><td>{escape(s['rolle'])}</td></tr>"
            for s in info["stationen"]
        )
        teile.append(
            "<table><tbody><tr><th>Beratungsfolge</th><th>Termin</th><th>Zuständigkeit</th></tr>"
            f"{zeilen}</tbody></table>"
        )
    for teil in vorlagen_inhalt.lesen(dok.html):
        teile.append(f"<h2>{escape(teil.title or teil.key)}</h2>{teil.html}")
    return sanitize_editor_html("".join(teile))


def datei(dok: VorlagenDokument, format_schluessel: str) -> bytes:
    """Word- oder OpenDocument-Datei; ``KeyError`` bei unbekanntem Format."""
    if format_schluessel not in FORMATE:
        raise KeyError(format_schluessel)
    hv = dok.hausvorlage
    schrift = hv.schrift
    groesse = float(max(hausvorlage_service.GROESSE_MIN_PT, min(hv.font_size, hausvorlage_service.GROESSE_MAX_PT)))
    oben, rechts, unten, links = hv.raender
    raender: dict[str, float] = {"top": oben, "right": rechts, "bottom": unten, "left": links}
    kopf = [
        z.strip() for z in (hausvorlage_service.text_mit_werten(hv.header_text, dok.werte)).splitlines() if z.strip()
    ]
    absender = hausvorlage_service.text_mit_werten(hv.sender_line, dok.werte)
    fuss = [z.strip() for z in hausvorlage_service.text_mit_werten(hv.footer_text, dok.werte).splitlines() if z.strip()]
    if format_schluessel == "docx":
        from apps.common.dokumentformate.docx import docx_schreiben

        bloecke = modell.lesen(_flach(dok, []), groesse)
        logo = hausvorlage_service.logo_data_uri(dok.paper.tenant) if hv.show_logo else ""

        def kopf_und_fuss(doc: Any, section: Any) -> None:
            _docx_kopf_und_fuss(section, logo=logo, kopf=kopf, absender=absender, fuss=fuss)

        return docx_schreiben(
            bloecke,
            schrift=schrift,
            groesse=groesse,
            raender=raender,
            kopf_und_fuss=kopf_und_fuss,
            schriftname=schrift.fuer_office,
        )
    from apps.common.dokumentformate.odt import odt_schreiben

    return odt_schreiben(
        modell.lesen(_flach(dok, [*kopf, *([absender] if absender else [])]), groesse),
        schrift=schrift,
        groesse=groesse,
        raender=raender,
        titel="",
        fuss_zeilen=fuss,
        seitenzahlen=True,
        schriftname=schrift.fuer_office,
    )


def _logo_fuer_word(logo: str) -> bytes | None:
    """Logo (``data:``-Adresse) für Word: python-docx kennt kein WebP, das wird zu PNG; unlesbar ohne Logo."""
    import base64
    import binascii

    kopf, _, inhalt = logo.partition(",")
    try:
        daten = base64.b64decode(inhalt, validate=True)
    except (binascii.Error, ValueError):
        return None
    return modell.webp_als_png(daten) if kopf.startswith("data:image/webp") else daten


def _docx_kopf_und_fuss(section: Any, *, logo: str, kopf: list[str], absender: str, fuss: list[str]) -> None:
    """Kopfzeile mit Logo, Kopftext und Absender; Fußzeile mit den Zeilen der Hausvorlage."""
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Mm, Pt

    absatz = section.header.paragraphs[0]
    daten = _logo_fuer_word(logo) if logo else None
    if daten:
        try:
            absatz.add_run().add_picture(io.BytesIO(daten), height=Mm(12))
        except Exception as fehler:  # python-docx: UnrecognizedImageError u. a. – dann ohne Logo
            logger.info("Logo im Word-Kopf nicht lesbar: %s", type(fehler).__name__)
    for zeile in kopf:
        rechts = section.header.add_paragraph(zeile)
        rechts.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        for lauf in rechts.runs:
            lauf.font.size = Pt(8)
    if absender:
        zeile = section.header.add_paragraph(absender)
        for lauf in zeile.runs:
            lauf.font.size = Pt(7)
            lauf.font.underline = True
    for nummer, text in enumerate(fuss):
        unten = section.footer.paragraphs[0] if nummer == 0 else section.footer.add_paragraph()
        unten.text = text
        unten.alignment = WD_ALIGN_PARAGRAPH.CENTER
        for lauf in unten.runs:
            lauf.font.size = Pt(7.5)


# --- Word-Import -----------------------------------------------------------------------------------------------------


def word_import(upload: Any, gliederung: tuple[Abschnitt, ...]) -> dict[str, Any]:
    """
    Word-Datei als bereinigtes HTML. Überschriften, die wie ein Abschnitt der Gliederung heißen, teilen den Text:
    ``abschnitte`` (Kennung → HTML) ersetzt dort den Inhalt, ``rest`` (Text vor der ersten passenden Überschrift)
    fügt der Editor an der Schreibmarke ein. ``ValidationError`` bei einer unzulässigen Datei, ``ValueError`` bei
    einer unlesbaren.
    """
    from apps.common import dokumentimport

    validate_upload(upload, allowed=IMPORT_ENDUNGEN, max_bytes=IMPORT_MAX_BYTES, bezeichnung="Word-Datei")
    try:
        roh = dokumentimport.docx_to_html(upload.read())
    except Exception as fehler:  # python-docx wirft je nach Fehler unterschiedliche Ausnahmen
        raise ValueError(WORD_UNLESBAR) from fehler
    html = sanitize_editor_html(roh)
    titel = {a.title.casefold(): a.key for a in gliederung}
    abschnitte: dict[str, str] = {}
    rest = html
    aktuell: str | None = None
    letzte = 0
    for treffer in _UEBERSCHRIFT_RE.finditer(html):
        key = titel.get(vorlagen_inhalt.klartext(treffer.group(2)).strip().rstrip(":").casefold())
        if key is None:
            continue
        if aktuell is None:
            rest = html[: treffer.start()]
        else:
            abschnitte[aktuell] = abschnitte.get(aktuell, "") + html[letzte : treffer.start()]
        aktuell, letzte = key, treffer.end()
    if aktuell is not None:
        abschnitte[aktuell] = abschnitte.get(aktuell, "") + html[letzte:]
    return {
        "rest": rest.strip(),
        "abschnitte": {k: v.strip() for k, v in abschnitte.items() if not vorlagen_inhalt.ist_leer(v)},
    }


# --- Vorschau einer Hausvorlage --------------------------------------------------------------------------------------


def vorschau(hausvorlage: Hausvorlage, tenant: SessionTenant) -> dict[str, Any]:
    """Konfiguration und Beispieldokument für die Vorschau in den Einstellungen (Beschlussvorlage mit Beispielwerten)."""
    werte = hausvorlage_service.beispielwerte(tenant)
    stationen = [
        {"gremium": "Schulausschuss", "termin": "22.01.2027", "rolle": "Vorberatung"},
        {"gremium": "Rat", "termin": "05.02.2027", "rolle": "Entscheidung"},
    ]
    gliederung = gliederung_fuer(None, "proposal", hausvorlage)
    teile = [
        vorlagen_inhalt.Teil(a.key, a.title, hausvorlage_service.mustertext_html(a.template_text, werte))
        for a in gliederung
    ]
    kopf = hausvorlage_service.kopf_html(hausvorlage, tenant, werte, stationen)
    return {
        "konfig": hausvorlage_service.satz_konfig(hausvorlage, kopf=kopf, werte=werte),
        "inhalt": vorlagen_inhalt.zusammensetzen(gliederung, teile),
        "schriften": schriften.fuer_editor(),
    }
