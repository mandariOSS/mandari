# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Bearbeiten in der laufenden Fraktionssitzung, im Browser (Issue #1773).

Vorsitz ändert im Panel den Titel des offenen TOPs, legt von dort einen Unterpunkt an, löscht einen TOP, entfernt eine
Abstimmung und ändert die Sitzung, ohne die laufenden Notizen zu verlieren. Dazu axe-core mit offenem Panel, das Handy
und Bildschirmfotos für die Sichtprüfung.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from apps.work.faction.models import FactionAgendaItem, FactionDecision, FactionMeeting
from tests_e2e.test_fraktionssitzung_top_neu import (  # noqa: F401 – Fixture der laufenden Sitzung
    NOTIZ,
    PASSWORD,
    oeffnen,
    sitzung,
)

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect

pytestmark = pytest.mark.django_db(transaction=True)

PANEL = "#fs-top-panel"


def test_top_im_panel_bearbeiten(
    page: Any,
    live_server: Any,
    login: Any,
    org: Any,
    sitzung: Any,  # noqa: F811
    axe: Any,
    screenshot: Any,
) -> None:
    vorsitz, meeting, tops = sitzung
    page.set_viewport_size({"width": 1440, "height": 900})
    login(vorsitz.user.email, PASSWORD)
    oeffnen(page, live_server, org, meeting, tops[1])
    screenshot("fs-bearbeiten-1440")

    # Notizen bleiben, obwohl der TOP nach der Änderung neu lädt
    page.locator(NOTIZ).click()
    page.keyboard.type("Feuerwehr berichtet")
    page.get_by_test_id("fs-top-bearbeiten").click()
    panel = page.locator(PANEL)
    titel = panel.get_by_label("Titel des TOPs")
    expect(titel).to_have_value("Feuerwehrbedarfsplan 2026–2031")
    expect(panel).to_be_focused()
    page.wait_for_timeout(400)
    screenshot("fs-bearbeiten-panel-1440")
    befund = axe()
    assert not befund.failing, befund.describe()
    titel.fill("Brandschutzbedarfsplan")
    panel.locator("textarea[name=description]").first.click()
    expect(page.locator("#fs-top-titel")).to_contain_text("Brandschutzbedarfsplan")
    expect(page.locator("#fs-tagesordnung")).to_contain_text("Brandschutzbedarfsplan")
    expect(page.locator(NOTIZ)).to_contain_text("Feuerwehr berichtet")
    # J wechselt den TOP nicht, solange das Panel offen ist; Escape schließt es, der Fokus geht zum Knopf zurück
    panel.focus()
    page.keyboard.press("j")
    expect(page.locator("#fs-fokus")).to_have_attribute("data-top", str(tops[1].pk))
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    expect(page.get_by_test_id("fs-top-bearbeiten")).to_be_focused()

    # Unterpunkt: Dialog „TOP hinzufügen“ mit diesem TOP als Auswahl
    page.get_by_test_id("fs-top-bearbeiten").click()
    panel.get_by_role("button", name="Unterpunkt").click()
    expect(page.locator("#fs-top-neu")).to_be_visible()
    expect(page.locator("#fs-top-neu-unter")).to_have_value(str(tops[1].pk))
    page.locator("#fs-top-neu-titel").fill("Gerätehaus Nord")
    page.get_by_test_id("fs-top-neu-form").get_by_role("button", name="Hinzufügen").click()
    expect(page.locator("#fs-top-titel")).to_contain_text("Gerätehaus Nord")
    assert FactionAgendaItem.objects.filter(parent=tops[1]).count() == 1

    # TOP löschen: Rückfrage im Dialog, danach steht die Sitzungsansicht ohne ihn da
    page.get_by_test_id("fs-top-bearbeiten").click()
    panel.get_by_role("button", name="TOP löschen").click()
    dialog = page.locator("#delete-item-modal")
    dialog.get_by_role("button", name="TOP löschen").click()
    page.wait_for_url(re.compile(rf"/faction/{meeting.pk}/$"))
    expect(page.locator("#fs-tagesordnung")).not_to_contain_text("Gerätehaus Nord")


def test_abstimmung_entfernen_und_sitzung_bearbeiten(
    page: Any,
    live_server: Any,
    login: Any,
    org: Any,
    sitzung: Any,  # noqa: F811
    screenshot: Any,
) -> None:
    vorsitz, meeting, tops = sitzung
    page.set_viewport_size({"width": 1440, "height": 900})
    login(vorsitz.user.email, PASSWORD)
    oeffnen(page, live_server, org, meeting, tops[1])

    unten = page.locator("#fs-unten")
    unten.get_by_role("button", name="Erfassen").click()
    unten.get_by_role("button", name="Ändern").click()
    expect(page.get_by_test_id("fs-beschluss-entfernen")).to_be_visible()
    screenshot("fs-abstimmung-aendern-1440")
    page.get_by_test_id("fs-beschluss-entfernen").click()
    page.get_by_role("button", name="Bestätigen").click()
    expect(page.get_by_test_id("fs-beschluss-entfernen")).to_have_count(0)
    expect(unten.get_by_role("button", name="Erfassen")).to_be_visible()
    assert not FactionDecision.objects.filter(agenda_item=tops[1]).exists()

    page.get_by_role("button", name="Weitere Aktionen").click()
    screenshot("fs-menue-1440")
    page.get_by_role("menuitem", name="Sitzung bearbeiten …").click()
    dialog = page.get_by_role("dialog").filter(has_text="Sitzung bearbeiten")
    dialog.get_by_label("Ort").fill("Ratssaal")
    page.wait_for_timeout(300)
    screenshot("fs-sitzung-bearbeiten-1440")
    with page.expect_navigation():
        dialog.get_by_role("button", name="Speichern").click()
    expect(page.locator("#fs-kopf")).to_contain_text("Ratssaal")
    assert FactionMeeting.objects.get(pk=meeting.pk).location == "Ratssaal"


@pytest.mark.parametrize(("breite", "hoehe"), [(390, 844), (768, 1024), (1920, 1080)])
def test_breiten(
    page: Any,
    live_server: Any,
    login: Any,
    org: Any,
    sitzung: Any,  # noqa: F811
    screenshot: Any,
    breite: int,
    hoehe: int,
) -> None:
    vorsitz, meeting, tops = sitzung
    page.set_viewport_size({"width": breite, "height": hoehe})
    login(vorsitz.user.email, PASSWORD)
    oeffnen(page, live_server, org, meeting, tops[1])
    screenshot(f"fs-bearbeiten-{breite}")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.get_by_test_id("fs-top-bearbeiten").click()
    expect(page.locator(PANEL).get_by_label("Titel des TOPs")).to_be_visible()
    page.wait_for_timeout(400)
    screenshot(f"fs-bearbeiten-panel-{breite}")
    # Der Fuß des Panels liegt über der Leiste am unteren Rand
    page.locator(PANEL).get_by_role("button", name="TOP löschen").click()
    expect(page.locator("#delete-item-modal")).to_be_visible()
