# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Word-Hausvorlagen im Browser (Issue #1902): Muster laden, eigene Vorlage hochladen, Ablehnung mit Grund, entfernen;
auf der Seite der Sitzung die Ausgabe in Word und die Unterschriftenliste.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest
from django.utils import timezone
from docx import Document

from apps.common.tests.factories import DEFAULT_PASSWORD
from apps.session.models import (
    SessionAgendaItem,
    SessionDocumentTemplate,
    SessionMeeting,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPerson,
    SessionTenant,
)
from tests_e2e.conftest import BrowserProblems

from .test_vertraulich import RECHNER, _bilder, _konto

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect

pytestmark = pytest.mark.django_db(transaction=True)

WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
RECHTE = (
    "view_meetings",
    "create_meetings",
    "edit_meetings",
    "view_papers",
    "view_non_public_meetings",
    "view_non_public_papers",
    "manage_attendance",
    "manage_settings",
)


def _word(*zeilen: str) -> bytes:
    datei = Document()
    for zeile in zeilen:
        datei.add_paragraph(zeile)
    puffer = io.BytesIO()
    datei.save(puffer)
    return puffer.getvalue()


def _hochladen(page: Any) -> None:
    page.get_by_test_id("dokumentvorlage-hochladen").get_by_role("button", name="Hochladen", exact=True).click()


def test_eigene_wordvorlage_hochladen_und_entfernen(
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
    leitung = _konto(tenant, "Hedy", "Lamarr", *RECHTE)
    page.set_viewport_size(RECHNER)
    login(leitung.user.email, DEFAULT_PASSWORD)

    goto(f"/session/{tenant.slug}/settings/hausvorlagen/")
    expect(page.get_by_test_id("dokumentvorlagen").get_by_text("Layout von mandari")).to_have_count(3)
    _bilder(page, screenshot, dark_mode, axe, "hausvorlagen-liste")
    page.get_by_role("link", name="Vorlage für Einladung bearbeiten").click()
    _bilder(page, screenshot, dark_mode, axe, "wordvorlage-leer")

    # Das Muster ist selbst eine gültige Vorlage
    with page.expect_download() as laden:
        page.get_by_role("link", name="Muster in Word").click()
    muster = Path(laden.value.path()).read_bytes()

    # Ein Tippfehler im Platzhalter: abgelehnt, mit dem Namen in der Meldung
    datei = page.get_by_label("Word-Datei hochladen")
    datei.set_input_files(
        {"name": "briefkopf.docx", "mimeType": WORD, "buffer": _word("{sitzung_datm}", "{tagesordnung}")}
    )
    _hochladen(page)
    fehler = page.get_by_test_id("dokumentvorlage-fehler")
    expect(fehler).to_contain_text("sitzung_datm")
    screenshot("wordvorlage-fehler")
    assert not SessionDocumentTemplate.objects.filter(tenant=tenant).exists()

    page.get_by_label("Word-Datei hochladen").set_input_files(
        {"name": "Einladung Musterstadt.docx", "mimeType": WORD, "buffer": muster}
    )
    _hochladen(page)
    vorlage = page.get_by_test_id("dokumentvorlage")
    expect(vorlage.get_by_text("Einladung Musterstadt.docx")).to_be_visible()
    expect(vorlage.get_by_text("von Hedy Lamarr")).to_be_visible()
    _bilder(page, screenshot, dark_mode, axe, "wordvorlage-eigene")

    page.once("dialog", lambda dialog: dialog.accept())
    vorlage.get_by_role("button", name="Eigene Vorlage entfernen").click()
    bestaetigen = page.get_by_role("alertdialog").get_by_role("button", name="Entfernen")
    if bestaetigen.count():
        bestaetigen.click()
    expect(page.get_by_text("Noch keine eigene Vorlage")).to_be_visible()
    assert not SessionDocumentTemplate.objects.filter(tenant=tenant).exists()
    problems.assert_clean("Word-Hausvorlagen")


def test_ausgabe_in_word_und_unterschriftenliste(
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
    rat = SessionOrganization.objects.create(tenant=tenant, name="Rat", organization_type="council")
    person = SessionPerson.objects.create(tenant=tenant, given_name="Emmy", family_name="Noether")
    SessionOrganizationMembership.objects.create(organization=rat, person=person, role="member")
    sitzung = SessionMeeting.objects.create(
        tenant=tenant, organization=rat, name="Sitzung des Rates", start=timezone.now(), location="Rathaus"
    )
    SessionAgendaItem.objects.create(meeting=sitzung, number="1", name="Haushalt 2027", order=1)
    leitung = _konto(tenant, "Hedy", "Lamarr", *RECHTE)
    page.set_viewport_size(RECHNER)
    login(leitung.user.email, DEFAULT_PASSWORD)

    goto(f"/session/{tenant.slug}/meetings/{sitzung.pk}/")
    _bilder(page, screenshot, dark_mode, axe, "sitzung-ausgaben")
    with page.expect_download() as laden:
        page.locator("a[href*='format=word']").first.click()
    assert laden.value.suggested_filename.endswith(".docx")
    text = "\n".join(absatz.text for absatz in Document(str(laden.value.path())).paragraphs)
    assert "Rat" in text
    with page.expect_download() as laden:
        page.get_by_role("link", name="Unterschriftenliste").first.click()
    assert Path(laden.value.path()).read_bytes().startswith(b"%PDF")
    problems.assert_clean("Ausgaben der Sitzung")
