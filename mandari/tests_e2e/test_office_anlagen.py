# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Office-Anlagen im Browser (Issue #1774): hochladen, Text für die Suche, Ansicht als PDF, Sitzungsmappe.

Ansicht und Mappe brauchen den PDF-Dienst mit LibreOffice (``GOTENBERG_URL``, Compose-Profil ``pdf``); ohne ihn prüft
der Test nur, dass die Oberfläche keine Ansicht anbietet.
"""

from __future__ import annotations

import io
import os
from typing import Any

import pytest
from django.core.management import call_command
from django.utils import timezone
from docx import Document
from pypdf import PdfReader, PdfWriter

from apps.common.tests.factories import DEFAULT_PASSWORD
from apps.session.models import (
    SessionAgendaItem,
    SessionFile,
    SessionMeeting,
    SessionMeetingPackage,
    SessionOrganization,
    SessionPaper,
    SessionTenant,
)
from tests_e2e.conftest import BrowserProblems

from .office_dateien import excel, powerpoint
from .test_vertraulich import RECHNER, _bilder, _konto

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect

pytestmark = pytest.mark.django_db(transaction=True)

RECHTE = (
    "view_meetings",
    "edit_meetings",
    "view_papers",
    "edit_papers",
    "view_non_public_meetings",
    "view_non_public_papers",
)
DIENST = bool(os.environ.get("GOTENBERG_URL"))


def _word() -> bytes:
    datei = Document()
    datei.add_heading("Baubeschreibung Kita Nordpark", level=1)
    datei.add_paragraph("Die Kita bekommt fünf Gruppen und eine Lüftung mit Wärmerückgewinnung.")
    puffer = io.BytesIO()
    datei.save(puffer)
    return puffer.getvalue()


def _leeres_pdf() -> bytes:
    schreiber = PdfWriter()
    schreiber.add_blank_page(width=595, height=842)
    puffer = io.BytesIO()
    schreiber.write(puffer)
    return puffer.getvalue()


def test_office_anlagen(
    page: Any,
    goto: Any,
    login: Any,
    session_user: tuple[Any, str],
    problems: BrowserProblems,
    screenshot: Any,
    axe: Any,
    dark_mode: Any,
) -> None:
    tenant: SessionTenant = session_user[0].tenant
    basis = f"/session/{tenant.slug}"
    rat = SessionOrganization.objects.create(tenant=tenant, name="Rat", organization_type="council")
    sitzung = SessionMeeting.objects.create(tenant=tenant, organization=rat, name="Rat", start=timezone.now())
    vorlage = SessionPaper.objects.create(tenant=tenant, name="Neubau Kita Nordpark", reference="V/2027/12")
    SessionAgendaItem.objects.create(meeting=sitzung, number="1", name=vorlage.name, order=1, paper=vorlage)
    konto = _konto(tenant, "Hedy", "Lamarr", *RECHTE)
    page.set_viewport_size(RECHNER)
    login(konto.user.email, DEFAULT_PASSWORD)

    goto(f"{basis}/papers/{vorlage.pk}/")
    dateien = {
        "Baubeschreibung.docx": _word(),
        "Kostenplan.xlsx": excel("Kosten", [("Gewerk", "Euro"), ("Rohbau", 2400000), ("Lüftung", 310000)]),
        "Vorstellung im Rat.pptx": powerpoint("Kita Nordpark", "Baubeginn im Mai 2027"),
        "Lageplan (Scan).pdf": _leeres_pdf(),
    }
    page.get_by_label("Anlagen hinzufügen").set_input_files(
        [{"name": name, "mimeType": "application/octet-stream", "buffer": daten} for name, daten in dateien.items()]
    )
    page.get_by_test_id("anlagen-hochladen").get_by_role("button", name="Hochladen", exact=True).click()
    anlagen = page.get_by_test_id("anlagen")
    for name in dateien:
        expect(anlagen.get_by_role("link", name=name, exact=True)).to_be_visible()

    # Text für die Suche: aus allen Office-Dateien gelesen, nur der Scan bleibt ohne
    texte = {datei.name: datei.text_content for datei in SessionFile.objects.filter(paper=vorlage)}
    assert "Wärmerückgewinnung" in texte["Baubeschreibung.docx"]
    assert "Rohbau" in texte["Kostenplan.xlsx"]
    assert "Baubeginn im Mai 2027" in texte["Vorstellung im Rat.pptx"]
    page.reload()
    expect(anlagen.get_by_test_id("anlage-ohne-text")).to_have_count(1)
    ansehen = anlagen.get_by_role("link", name="Ansehen")
    expect(ansehen).to_have_count(len(dateien) if DIENST else 1)
    _bilder(page, screenshot, dark_mode, axe, "office-anlagen")
    if not DIENST:
        return

    for name, gesucht in (
        ("Baubeschreibung.docx", "Wärmerückgewinnung"),
        ("Kostenplan.xlsx", "Rohbau"),
        ("Vorstellung im Rat.pptx", "Baubeginn"),
    ):
        ziel = ansehen.filter(has_text=name).get_attribute("href")
        antwort = page.request.get(ziel if ziel.startswith("http") else page.url.split("/session/")[0] + ziel)
        assert antwort.headers["content-type"] == "application/pdf"
        assert antwort.headers["content-disposition"].startswith("inline")
        text = "\n".join(seite.extract_text() for seite in PdfReader(io.BytesIO(antwort.body())).pages)
        assert gesucht in text

    # Die Mappe enthält den Inhalt, kein Verweis auf das ZIP-Paket
    goto(f"{basis}/meetings/{sitzung.pk}/")
    kasten = page.get_by_test_id("sitzungsmappe")
    kasten.get_by_role("button").first.click()
    expect(kasten.get_by_role("status").first).to_be_visible()
    call_command("build_meeting_packages")
    mappe = SessionMeetingPackage.objects.get(meeting=sitzung, status="ready")
    with mappe.pdf_file.open("rb") as pdf:
        daten = pdf.read()
    text = "\n".join(seite.extract_text() for seite in PdfReader(io.BytesIO(daten)).pages)
    for gesucht in ("Wärmerückgewinnung", "Rohbau", "Baubeginn"):
        assert gesucht in text
    problems.assert_clean("Office-Anlagen")
