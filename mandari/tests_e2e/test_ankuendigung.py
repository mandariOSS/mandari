# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ankündigung auf Start im Browser (Issues #857, #1967).

Die neueste ungelesene Ankündigung steht als Meldung unten rechts, nicht im Inhalt. Sie ist barrierefrei (axe-core),
erscheint je Browser einmal, und Schließen markiert sie als gelesen. Bilder hell, dunkel und am Handy für die Durchsicht.
"""

from __future__ import annotations

import json
from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command

from tests_e2e.conftest import AxeResult, BrowserProblems, axe_einspielen

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect


def _ankuendigen() -> None:
    call_command(
        "work_ankuendigung",
        "--schluessel",
        "e2e-update",
        "--titel",
        "Was ist neu in Work",
        "--text",
        "In der Hilfe lesen Sie, was sich in Work zuletzt geändert hat.",
        "--link",
        "https://docs.mandari.de/work/was-ist-neu/",
        "--linktext",
        "Was ist neu",
        "--rueckmeldung",
        stdout=StringIO(),
    )


def _assert_axe_clean(page: Any) -> None:
    axe_einspielen(page)
    ergebnis = page.evaluate(
        "async () => await axe.run('[data-testid=ankuendigung]', { resultTypes: ['violations'], runOnly: { type: 'tag',"
        " values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa', 'best-practice'] } })"
    )
    befunde = AxeResult(violations=json.loads(json.dumps(ergebnis.get("violations", []))))
    assert not befunde.failing, f"axe: kritische/schwere Befunde in der Meldung:\n{befunde.describe()}"


def test_meldung_zeigen_und_schliessen(
    page: Any,
    goto: Any,
    login: Any,
    member_user: tuple[Any, str],
    screenshot: Any,
    dark_mode: Any,
    problems: BrowserProblems,
) -> None:
    membership, password = member_user
    _ankuendigen()
    login(membership.user.email, password)
    start = f"/work/{membership.organization.slug}/"

    goto(start)
    meldung = page.get_by_test_id("ankuendigung")
    expect(meldung).to_be_visible()
    expect(meldung).to_contain_text("Was ist neu in Work")
    expect(meldung.get_by_role("link", name="Was ist neu")).to_have_attribute(
        "href", "https://docs.mandari.de/work/was-ist-neu/"
    )
    expect(meldung.get_by_role("link", name="Rückmeldung geben")).to_be_visible()
    # unten rechts über der Seite, nicht im Inhalt
    assert page.locator("main [data-testid=ankuendigung]").count() == 0
    kasten, fenster = meldung.bounding_box(), page.viewport_size
    assert kasten["x"] > fenster["width"] / 2 and kasten["y"] > fenster["height"] / 2, kasten
    _assert_axe_clean(page)
    screenshot("work-start-ankuendigung")
    dark_mode(True)
    _assert_axe_clean(page)
    screenshot("work-start-ankuendigung-dunkel")
    dark_mode(False)

    # Am Handy über der Leiste unten; der Browser vergisst dafür, dass er sie schon gezeigt hat
    page.evaluate("localStorage.removeItem('mandari:ankuendigungen-gezeigt')")
    page.set_viewport_size({"width": 390, "height": 844})
    page.reload()
    expect(page.get_by_test_id("ankuendigung")).to_be_visible()
    screenshot("work-start-ankuendigung-handy")
    page.set_viewport_size({"width": 1280, "height": 900})

    with page.expect_response(lambda antwort: "/mark-read/" in antwort.url):
        page.get_by_test_id("ankuendigung").get_by_role("button", name="Meldung schließen").click()
    expect(page.get_by_test_id("ankuendigung")).to_have_count(0)

    goto(start)
    expect(page.get_by_test_id("ankuendigung")).to_have_count(0)
    problems.assert_clean("Ankündigung auf Start")


def test_meldung_erscheint_je_browser_einmal(
    page: Any, goto: Any, login: Any, member_user: tuple[Any, str], problems: BrowserProblems
) -> None:
    membership, password = member_user
    _ankuendigen()
    login(membership.user.email, password)
    start = f"/work/{membership.organization.slug}/"

    goto(start)
    expect(page.get_by_test_id("ankuendigung")).to_be_visible()
    page.wait_for_function("() => localStorage.getItem('mandari:ankuendigungen-gezeigt')", timeout=15000)

    goto(start)
    page.wait_for_function("() => document.documentElement.dataset.meldungen === 'bereit'")
    expect(page.get_by_test_id("ankuendigung")).to_be_hidden()
    problems.assert_clean("Ankündigung auf Start")
