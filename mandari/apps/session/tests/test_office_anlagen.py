# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Office-Anlagen im Sitzungsdienst (Issue #1774): als PDF-Seiten in der Sitzungsmappe, als Ansicht im Browser, mit Text
für die Suche.

Den PDF-Dienst ersetzt ``dienst``: Er merkt sich die Aufrufe und liefert ein kleines PDF mit dem Text der Datei. Wie
LibreOffice wirklich umwandelt, zeigt der Browser-Test (``tests_e2e/test_office_anlagen.py``) mit laufendem Dienst.
"""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone
from docx import Document
from mandari_dokumente.office import OfficeNichtLesbarError, office_text
from pypdf import PdfReader

from apps.common import pdf_chromium, pdf_word
from apps.common.dateiverschluesselung import ist_verschluesselt
from apps.session.models import (
    SessionFile,
    SessionFileBlob,
    SessionMeeting,
    SessionMeetingPackage,
    SessionOrganization,
    SessionTenant,
)
from apps.session.services import file_service, file_version_service, office_pdf
from apps.session.services import meeting_package_service as mappen
from apps.session.services.meeting_package_pdf import MAX_DIENST_FEHLER
from apps.session.services.meeting_package_plan import INTERNAL, PUBLIC, build_plan

from .befehle_hilfen import angemeldet, konto
from .test_sitzungsmappe import Welt, _attach, _build, _gelesen, _outline, _pdf, _pdf_of, _texts, _zip_of, media, welt

pytestmark = pytest.mark.django_db

__all__ = ["media", "welt"]

X = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:p="urn:p"'


def word(text: str) -> bytes:
    datei = Document()
    datei.add_paragraph(text)
    puffer = io.BytesIO()
    datei.save(puffer)
    return puffer.getvalue()


def _archiv(teile: dict[str, str]) -> bytes:
    puffer = io.BytesIO()
    with zipfile.ZipFile(puffer, "w") as ziel:
        for name, inhalt in teile.items():
            ziel.writestr(name, inhalt)
    return puffer.getvalue()


def excel(text: str) -> bytes:
    zelle = f'<row><c t="inlineStr"><is><t>{text}</t></is></c></row>'
    return _archiv(
        {
            "xl/workbook.xml": f'<workbook {X}><sheets><sheet name="Blatt"/></sheets></workbook>',
            "xl/worksheets/sheet1.xml": f"<worksheet {X}><sheetData>{zelle}</sheetData></worksheet>",
        }
    )


def powerpoint(text: str) -> bytes:
    return _archiv(
        {
            "ppt/presentation.xml": f"<p:presentation {A}/>",
            "ppt/slides/slide1.xml": f"<p:sld {A}><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:sld>",
        }
    )


class Dienst:
    """Ersatz für Gotenberg: PDF mit dem Text der Datei; ``status`` lässt ihn scheitern."""

    def __init__(self) -> None:
        self.aufrufe: list[str] = []
        self.stufen: list[dict[str, str]] = []
        self.status: int | None = None
        self.vorher: Callable[[], None] | None = None

    def senden(self, weg: str, felder: dict[str, str], dateien: list[tuple[str, bytes, str]]) -> bytes:
        ((name, daten, _),) = dateien
        self.aufrufe.append(name)
        self.stufen = json.loads(felder["stages"]) if "stages" in felder else []
        assert weg == "libreoffice/convert" and felder["nativeTaggedPdf"] == "true"
        if self.vorher is not None:
            self.vorher()
        if self.status is not None:
            raise pdf_chromium.ChromiumNichtVerfuegbarError(f"HTTP {self.status}", self.status)
        try:
            gelesen = office_text(daten) if daten.startswith(b"PK") else None
        except OfficeNichtLesbarError:
            raise pdf_chromium.ChromiumNichtVerfuegbarError("HTTP 400", 400) from None
        text = gelesen.text.splitlines()[-1] if gelesen and gelesen.text else "ALTFORMAT"
        return _pdf(f"PDF {text}", 2)


@pytest.fixture(autouse=True)
def dienst(settings: Any, monkeypatch: pytest.MonkeyPatch) -> Dienst:
    cache.clear()
    settings.GOTENBERG_URL = "http://gotenberg.invalid:3000"
    ersatz = Dienst()
    monkeypatch.setattr(pdf_word, "senden", ersatz.senden)
    return ersatz


def _blob(datei: SessionFile) -> SessionFileBlob:
    return SessionFileBlob.objects.get(tenant=datei.tenant, file=datei.file.name)


# =============================================================================
# Sitzungsmappe
# =============================================================================


def test_mappe_enthaelt_word_excel_und_powerpoint_mit_lesezeichen(welt: Welt) -> None:
    welt.tenant.files.filter(name__isnull=False).exclude(pk=welt.plan_pdf.pk).delete()
    _attach(welt.tenant, "Bericht.docx", word("WORDTEXT"), paper=welt.paper)
    _attach(welt.tenant, "Kosten.XLSX", excel("EXCELTEXT"), paper=welt.paper)
    _attach(welt.tenant, "Vortrag.pptx", powerpoint("FOLIENTEXT"), agenda_item=welt.top1)

    mappe = _build(welt.meeting, PUBLIC)

    assert (mappe.embedded_count, mappe.referenced_count) == (4, 0)
    pdf = _pdf_of(mappe)
    texte = _texts(pdf)
    seiten = dict(_outline(pdf))
    for name, text in (("Bericht.docx", "WORDTEXT"), ("Kosten.XLSX", "EXCELTEXT"), ("Vortrag.pptx", "FOLIENTEXT")):
        seite = seiten[f"Anlage: {name}"]
        assert f"PDF {text} Seite 1" in texte[seite] and f"PDF {text} Seite 2" in texte[seite + 1]
    # Im ZIP-Paket liegt das Original
    with _zip_of(mappe) as paket:
        name = next(n for n in paket.namelist() if n.endswith("Bericht.docx"))
        assert paket.read(name).startswith(b"PK")
        assert not [n for n in paket.namelist() if n.endswith("Bericht.pdf")]


def test_mappe_wandelt_jeden_inhalt_nur_einmal_um(welt: Welt, dienst: Dienst) -> None:
    datei = _attach(welt.tenant, "Bericht.docx", word("EINMAL"), paper=welt.paper)

    _build(welt.meeting, PUBLIC)
    _build(welt.meeting, INTERNAL)

    # „Stellungnahme der Ämter.docx“ aus der Testwelt ist beschädigt: ein Versuch, dann nicht mehr
    assert dienst.aufrufe == ["dokument.docx", "dokument.docx"]
    assert _blob(datei).pdf_size > 0


def test_unlesbare_office_datei_bleibt_verweisseite(welt: Welt, dienst: Dienst) -> None:
    _attach(welt.tenant, "Geschützt.docx", b"\xd0\xcf\x11\xe0" + b"\x00" * 600, paper=welt.paper)

    mappe = _build(welt.meeting, PUBLIC)

    verweis = next(t for t in _texts(_pdf_of(mappe)) if "Anlage: Geschützt.docx" in t and "umwandeln" in t)
    assert "mit einem Kennwort" in verweis.replace("\n", " ")
    # Sie geht gar nicht erst an den Dienst (der eine Aufruf gilt der beschädigten Datei der Testwelt)
    assert len(dienst.aufrufe) == 1
    # An der Datei ändert ein neuer Versuch nichts: Die Fassung ist aktuell
    assert mappe.fingerprint == build_plan(welt.meeting, PUBLIC).fingerprint()


def test_dienst_nicht_erreichbar_mappe_laesst_sich_neu_anfordern(welt: Welt, dienst: Dienst) -> None:
    for nummer in range(MAX_DIENST_FEHLER + 3):
        _attach(welt.tenant, f"Bericht {nummer}.docx", word(f"TEXT{nummer}"), paper=welt.paper)
    dienst.status = 503

    mappe = _build(welt.meeting, PUBLIC)

    # Ein ausgefallener Dienst hält die Mappe nicht je Anlage bis zur Zeitgrenze auf
    assert len(dienst.aufrufe) == MAX_DIENST_FEHLER
    assert "Eine neue Fassung der Mappe" in " ".join(_texts(_pdf_of(mappe))).replace("\n", " ")
    assert not SessionFileBlob.objects.filter(pdf_failed_at__isnull=False).exists()

    dienst.status = None
    neu, angefordert = mappen.request_package(welt.meeting, PUBLIC, None)
    assert angefordert and neu.version == mappe.version + 1
    mappen.process_requested()
    neu.refresh_from_db()
    assert neu.status == SessionMeetingPackage.STATUS_READY
    assert "PDF TEXT5 Seite 1" in "\n".join(_texts(_pdf_of(neu)))
    assert mappen.request_package(welt.meeting, PUBLIC, None) == (neu, False)


def test_ohne_pdf_dienst_bleibt_es_bei_verweisseiten(welt: Welt, dienst: Dienst, settings: Any) -> None:
    settings.GOTENBERG_URL = ""
    vorher = build_plan(welt.meeting, PUBLIC).fingerprint()

    mappe = _build(welt.meeting, PUBLIC)

    assert mappe.referenced_count == 1 and not dienst.aufrufe
    assert "Format DOCX" in "\n".join(_texts(_pdf_of(mappe)))
    # Mit dem Dienst gelten Mappen mit Office-Anlagen als veraltet, andere nicht
    settings.GOTENBERG_URL = "http://gotenberg.invalid:3000"
    assert build_plan(welt.meeting, PUBLIC).fingerprint() != vorher


# =============================================================================
# PDF-Fassung beim Inhalt
# =============================================================================


@pytest.fixture
def tenant(media: Path) -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


@pytest.fixture
def sitzung(tenant: SessionTenant) -> SessionMeeting:
    rat = SessionOrganization.objects.create(tenant=tenant, name="Rat")
    return SessionMeeting.objects.create(
        tenant=tenant, organization=rat, name="Ratssitzung", start=timezone.now(), is_public=True
    )


def test_pdf_liegt_verschluesselt_und_geht_mit_dem_inhalt(
    tenant: SessionTenant, sitzung: SessionMeeting, media: Path, django_capture_on_commit_callbacks: Any
) -> None:
    datei = _attach(tenant, "Bericht.docx", word("VERTRAULICHES"), public=False, meeting=sitzung)

    with office_pdf.oeffnen(datei) as handle:
        assert handle.read().startswith(b"%PDF")
    inhalt = _blob(datei)
    ablage = media / str(inhalt.pdf.name)
    assert ablage.suffix == ".pdf" and ist_verschluesselt(ablage.read_bytes()[:16])
    assert _gelesen(inhalt.pdf).startswith(b"%PDF")

    with django_capture_on_commit_callbacks(execute=True):
        datei.delete()
    assert not SessionFileBlob.objects.filter(pk=inhalt.pk).exists() and not ablage.exists()


def test_titel_kommt_aus_dem_inhalt_nie_aus_dem_namen(
    tenant: SessionTenant, sitzung: SessionMeeting, dienst: Dienst
) -> None:
    """Dieselbe Datei kann an zwei Anlagen hängen; das PDF der einen nennt nie den Namen der anderen."""
    datei = _attach(tenant, "Streng geheim.docx", word("Bericht zur Kita"), public=False, meeting=sitzung)
    datei.text_content = "Bericht  zur Kita\nZweite Zeile"
    datei.save()

    office_pdf.oeffnen(datei).close()

    assert dienst.stufen == [{"op": "set-metadata", "title": "Bericht zur Kita"}]


def test_datenschutz_loeschung_nimmt_das_pdf_mit(
    tenant: SessionTenant, sitzung: SessionMeeting, media: Path, django_capture_on_commit_callbacks: Any
) -> None:
    datei = _attach(tenant, "Bericht.docx", word("ALT"), meeting=sitzung)
    office_pdf.oeffnen(datei).close()
    alt = _blob(datei)
    pfad = media / str(alt.pdf.name)
    neu = SimpleUploadedFile("Bericht.docx", word("NEU"))
    file_version_service.replace_content(datei, neu, user=None, mime_type=pdf_word.DOCX, text_content="")

    with django_capture_on_commit_callbacks(execute=True):
        file_version_service.purge_content(alt, user=None, reason="Personenbezug")

    alt.refresh_from_db()
    assert not alt.pdf and alt.pdf_schluessel is None and not pfad.exists()
    # Die neue Fassung hat ihr eigenes PDF
    with office_pdf.oeffnen(datei) as handle:
        assert "PDF NEU" in "".join(_texts(PdfReader(io.BytesIO(handle.read()))))


def test_zwei_abrufe_gleichzeitig_hinterlassen_ein_pdf(
    tenant: SessionTenant,
    sitzung: SessionMeeting,
    dienst: Dienst,
    media: Path,
    django_capture_on_commit_callbacks: Any,
) -> None:
    datei = _attach(tenant, "Bericht.docx", word("DOPPELT"), meeting=sitzung)

    def zweiter_abruf() -> None:
        dienst.vorher = None
        office_pdf.oeffnen(datei).close()

    dienst.vorher = zweiter_abruf
    with django_capture_on_commit_callbacks(execute=True):
        office_pdf.oeffnen(datei).close()

    assert [str(p.relative_to(media)).replace("\\", "/") for p in media.rglob("*.pdf")] == [str(_blob(datei).pdf.name)]


def test_fehlendes_pdf_entsteht_neu(
    tenant: SessionTenant, sitzung: SessionMeeting, dienst: Dienst, media: Path
) -> None:
    datei = _attach(tenant, "Bericht.docx", word("WIEDER"), meeting=sitzung)
    office_pdf.oeffnen(datei).close()
    (media / str(_blob(datei).pdf.name)).unlink()

    with office_pdf.oeffnen(datei) as handle:
        assert handle.read().startswith(b"%PDF")
    assert len(dienst.aufrufe) == 2 and (media / str(_blob(datei).pdf.name)).exists()


# =============================================================================
# Ansicht im Browser
# =============================================================================


def _adresse(datei: SessionFile) -> str:
    return f"/session/{datei.tenant.slug}/files/{datei.pk}/download/"


def _inhalt(antwort: Any) -> bytes:
    return b"".join(antwort.streaming_content)


def test_ansicht_zeigt_das_pdf_und_laedt_das_original(tenant: SessionTenant, sitzung: SessionMeeting) -> None:
    user, _ = konto(tenant, can_view_meetings=True)
    datei = _attach(tenant, "Bericht zur Kita.docx", word("KITA"), meeting=sitzung)
    client = angemeldet(user)

    ansicht = client.get(f"{_adresse(datei)}?format=pdf")
    assert ansicht["Content-Type"] == "application/pdf"
    assert ansicht["Content-Disposition"] == 'inline; filename="Bericht zur Kita.pdf"'
    assert ansicht["Cache-Control"] == "private, no-store" and ansicht["X-Content-Type-Options"] == "nosniff"
    assert _inhalt(ansicht).startswith(b"%PDF")

    original = client.get(_adresse(datei))
    assert original["Content-Disposition"].startswith("attachment") and _inhalt(original).startswith(b"PK")

    seite = client.get(f"/session/{tenant.slug}/meetings/{sitzung.pk}/").content.decode()
    assert f"{_adresse(datei)}?format=pdf" in seite


def test_ansicht_braucht_dieselben_rechte_wie_der_download(tenant: SessionTenant, sitzung: SessionMeeting) -> None:
    user, _ = konto(tenant, can_view_meetings=True, can_view_non_public_meetings=False)
    datei = _attach(tenant, "Intern.docx", word("INTERN"), public=False, meeting=sitzung)

    antwort = angemeldet(user).get(f"{_adresse(datei)}?format=pdf")

    assert antwort.status_code in (403, 404)
    assert not _blob(datei).pdf


@pytest.mark.parametrize(("status", "satz"), [(400, "nicht als PDF anzeigen. Vielleicht"), (503, "gerade nicht")])
def test_ansicht_ohne_pdf_meldet_den_grund(
    tenant: SessionTenant, sitzung: SessionMeeting, dienst: Dienst, status: int, satz: str
) -> None:
    user, _ = konto(tenant, can_view_meetings=True)
    datei = _attach(tenant, "Bericht.docx", word("X"), meeting=sitzung)
    dienst.status = status
    client = angemeldet(user)

    antwort = client.get(f"{_adresse(datei)}?format=pdf", follow=True)

    assert antwort.redirect_chain[-1][0] == f"/session/{tenant.slug}/meetings/{sitzung.pk}/"
    assert satz in antwort.content.decode()
    client.get(f"{_adresse(datei)}?format=pdf")
    assert len(dienst.aufrufe) == (1 if status == 400 else 2)


def test_pdf_anlage_laesst_sich_ansehen(tenant: SessionTenant, sitzung: SessionMeeting, dienst: Dienst) -> None:
    user, _ = konto(tenant, can_view_meetings=True)
    datei = _attach(tenant, "Plan.pdf", _pdf("PLAN"), meeting=sitzung)

    antwort = angemeldet(user).get(f"{_adresse(datei)}?format=pdf")

    assert antwort["Content-Disposition"].startswith("inline") and _inhalt(antwort).startswith(b"%PDF")
    assert not dienst.aufrufe


# =============================================================================
# Text für die Suche
# =============================================================================


@pytest.mark.parametrize(
    ("name", "daten"),
    [("Bericht.docx", word("Fledermausquartier")), ("Plan.xlsx", excel("Fledermausquartier"))]
    + [("Folien.pptx", powerpoint("Fledermausquartier"))],
)
def test_text_ist_nach_dem_hochladen_durchsuchbar(
    tenant: SessionTenant, sitzung: SessionMeeting, name: str, daten: bytes
) -> None:
    user, _ = konto(tenant, can_view_meetings=True, can_edit_meetings=True)
    client = angemeldet(user)

    client.post(
        f"/session/{tenant.slug}/files/upload/",
        {
            "target_type": "meeting",
            "target_id": str(sitzung.pk),
            "is_public": "on",
            "files": SimpleUploadedFile(name, daten),
        },
    )

    datei = SessionFile.objects.get(meeting=sitzung)
    assert "Fledermausquartier" in datei.text_content
    treffer = client.get(reverse("session:search", kwargs={"tenant_slug": tenant.slug}), {"q": "fledermaus"})
    assert name in treffer.content.decode()
    seite = client.get(f"/session/{tenant.slug}/meetings/{sitzung.pk}/").content.decode()
    assert "Ohne Text für die Suche" not in seite


def test_altes_format_liest_der_pdf_dienst(dienst: Dienst, settings: Any) -> None:
    alt = b"\xd0\xcf\x11\xe0" + b"\x00" * 600
    assert "ALTFORMAT" in file_service.extract_text(alt, "application/msword", "Alt.DOC")
    assert dienst.aufrufe == ["dokument.doc"]
    dienst.status = 400
    assert file_service.extract_text(alt, "application/msword", "Alt.doc") == ""
    settings.GOTENBERG_URL = ""
    assert file_service.extract_text(alt, "application/msword", "Alt.doc") == ""


def test_anlage_ohne_text_ist_gekennzeichnet(tenant: SessionTenant, sitzung: SessionMeeting) -> None:
    bearbeitung, _ = konto(tenant, can_view_meetings=True, can_edit_meetings=True)
    lesend, _ = konto(tenant, can_view_meetings=True)
    _attach(tenant, "Geschützt.docx", b"\xd0\xcf\x11\xe0", meeting=sitzung)
    # Ein Bild hat nie Text: kein Hinweis
    _attach(tenant, "Foto.png", b"\x89PNG", meeting=sitzung)

    seite = f"/session/{tenant.slug}/meetings/{sitzung.pk}/"
    assert angemeldet(bearbeitung).get(seite).content.decode().count("Ohne Text für die Suche") == 1
    assert "Ohne Text für die Suche" not in angemeldet(lesend).get(seite).content.decode()


def test_text_vorhandener_office_anlagen_nachholen(
    tenant: SessionTenant, sitzung: SessionMeeting, capsys: pytest.CaptureFixture[str]
) -> None:
    office = _attach(tenant, "Alt.docx", word("Nachgeholt"), meeting=sitzung)
    mit_text = _attach(tenant, "Mit Text.docx", word("Neu"), meeting=sitzung)
    mit_text.text_content = "Bestand"
    mit_text.save(update_fields=["text_content"])
    kaputt = _attach(tenant, "Kaputt.docx", b"PK\x03\x04", meeting=sitzung)
    geaendert = office.updated_at

    call_command("anlagen_text_nachholen")
    assert "2 Anlagen ohne Text" in capsys.readouterr().out
    office.refresh_from_db()
    assert office.text_content == ""

    call_command("anlagen_text_nachholen", "--anwenden")
    assert "1 mit Text, 1 weiter ohne" in capsys.readouterr().out
    for datei in (office, mit_text, kaputt):
        datei.refresh_from_db()
    assert office.text_content == "Nachgeholt" and office.updated_at == geaendert
    assert (mit_text.text_content, kaputt.text_content) == ("Bestand", "")
