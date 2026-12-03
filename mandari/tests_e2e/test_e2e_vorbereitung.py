# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ende-zu-Ende verschlüsselte Diskussion der Sitzungsvorbereitung im Browser (Issue #1697, Teil 3).

Zwei Mitglieder richten die Verschlüsselung ein. Die Verwaltung schreibt im Reiter „Diskussion“ eines TOPs mit Vorlage
einen Beitrag; gespeichert wird nur Chiffrat (Kommentar an der Vorlage). Das zweite Mitglied öffnet denselben TOP und
liest den Beitrag entschlüsselt.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from playwright.sync_api import expect

from apps.work.e2e import dienste
from apps.work.meetings.models import PaperComment
from insight_core.models import OParlAgendaItem
from tests_e2e.conftest import ADMIN_PASSWORD, login_per_cookie, wait_for_bundle, wait_for_component
from tests_e2e.test_e2e_kommentare import PASSWORT, _einrichten
from tests_e2e.test_vorbereitung_neu import _sitzung

BEITRAG = "Vertraulich: Wir enthalten uns, falls die Kosten steigen."


def _diskussion_oeffnen(page: Any, live_server: Any, org: Any, meeting: Any, top: Any) -> None:
    page.goto(f"{live_server.url}/work/{org.slug}/meetings/{meeting.id}/prepare/#top-{top.id}")
    wait_for_bundle(page)
    wait_for_component(page, "vorbereitung")
    page.locator("#reiter-diskussion").click()
    expect(page.locator("#feld-diskussion")).to_be_visible()


def test_beitrag_verschluesselt(
    new_context: Any, live_server: Any, admin: Any, make_member: Any, tmp_path: Path
) -> None:
    org = admin.organization
    org.work_new_design = True
    org.save(update_fields=["work_new_design"])
    dienste.setze_aktiv(org, True)
    meeting = _sitzung(admin, tmp_path)
    top = OParlAgendaItem.objects.filter(meeting=meeting).order_by("order")[1]  # TOP 2 berät eine Vorlage
    kollegin = make_member(
        org, ["meetings.view", "meetings.prepare", "dashboard.view"], email="kollegin-e2e@example.org"
    )
    kollegin.user.set_password(PASSWORT)
    kollegin.user.save(update_fields=["password"])

    # Erst die Kollegin, dann die Verwaltung: Beim Senden liest die Kollegin schon mit (keine Rückfrage)
    seite_kollegin = new_context().new_page()
    login_per_cookie(seite_kollegin, live_server.url, kollegin.user.email, PASSWORT)
    _einrichten(seite_kollegin, live_server, org)
    seite = new_context().new_page()
    login_per_cookie(seite, live_server.url, admin.user.email, ADMIN_PASSWORD)
    _einrichten(seite, live_server, org)

    _diskussion_oeffnen(seite, live_server, org, meeting, top)
    feld = seite.locator("#feld-diskussion")
    expect(feld.locator("[data-e2e-thread]")).to_be_visible()
    feld.locator("#beitrag-neu").fill(BEITRAG)
    feld.get_by_role("button", name="Senden").click()
    expect(feld).to_contain_text(BEITRAG, timeout=60000)
    kommentar = PaperComment.objects.get()
    assert kommentar.ist_verschluesselt and kommentar.get_content_decrypted() == ""
    assert BEITRAG not in str(kommentar.e2e_inhalt)

    _diskussion_oeffnen(seite_kollegin, live_server, org, meeting, top)
    expect(seite_kollegin.locator("#feld-diskussion")).to_contain_text(BEITRAG, timeout=60000)
