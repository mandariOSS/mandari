# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Übergänge der Oberfläche (Issue #1967, static/css/bewegung.css): Menüs und Dialoge gehen auf und zu, die Leiste gleitet
beim Einklappen, Seiten gehen ineinander über. Wer Bewegung im System abschaltet, bekommt jede Änderung sofort.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from playwright.sync_api import expect

from tests_e2e.conftest import ADMIN_PASSWORD as PASSWORD
from tests_e2e.conftest import login_per_cookie, wait_for_bundle

#: Merkt sich jede Animation und jeden Übergang als „<id oder Klasse des Elements>:<Name>“ (auch schon beendete)
MERKEN = """
  window.__bewegt = [];
  for (const art of ['animationstart', 'transitionrun']) {
    document.addEventListener(art, (e) => {
      const el = e.target;
      window.__bewegt.push(`${el.id || el.classList?.[0] || ''}:${e.animationName || e.propertyName}`);
    }, true);
  }
"""


@pytest.fixture
def seite(browser: Any, live_server: Any, admin: Any) -> Iterator[Callable[[str], Any]]:
    """Öffnet Start in Work in einem Browser mit der gewünschten Einstellung für Bewegung."""
    admin.organization.work_new_design = True
    admin.organization.save(update_fields=["work_new_design"])
    kontexte = []

    def oeffnen(bewegung: str) -> Any:
        kontext = browser.new_context(
            viewport={"width": 1280, "height": 900}, locale="de-DE", reduced_motion=bewegung, service_workers="block"
        )
        kontexte.append(kontext)
        kontext.add_init_script(MERKEN)
        page = kontext.new_page()
        login_per_cookie(page, live_server.url, admin.user.email, PASSWORD)
        page.goto(f"{live_server.url}/work/{admin.organization.slug}/")
        wait_for_bundle(page)
        return page

    yield oeffnen
    for kontext in kontexte:
        kontext.close()


def _bewegt(page: Any, eintrag: str) -> None:
    page.wait_for_function("(gesucht) => window.__bewegt.includes(gesucht)", arg=eintrag, timeout=5000)


def _alles(page: Any) -> list[str]:
    return list(page.evaluate("() => window.__bewegt"))


def test_menue_geht_auf_und_zu(seite: Callable[[str], Any]) -> None:
    page = seite("no-preference")
    menue = page.locator("#person-menue")
    knopf = page.locator("#work-navigation button[aria-controls=person-menue]")
    knopf.click()
    _bewegt(page, "person-menue:menue-auf")
    expect(menue).to_have_css("opacity", "1")
    knopf.click()
    _bewegt(page, "person-menue:display")
    expect(menue).to_be_hidden()


def test_dialog_geht_auf(seite: Callable[[str], Any]) -> None:
    page = seite("no-preference")
    page.locator("#work-navigation button[aria-controls=raum-dialog]").click()
    dialog = page.locator("#raum-dialog")
    _bewegt(page, "raum-dialog:dialog-auf")
    expect(dialog).to_have_css("opacity", "1")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()


def test_leiste_gleitet_nur_beim_klick(seite: Callable[[str], Any]) -> None:
    page = seite("no-preference")
    leiste = page.locator("#work-navigation")
    page.get_by_role("button", name="Seitenleiste einklappen").click()
    _bewegt(page, "work-navigation:width")
    expect(leiste).to_have_css("width", "64px")
    expect(page.locator("html[data-leiste-gleitet]")).to_have_count(0)
    page.reload()
    wait_for_bundle(page)
    expect(leiste).to_have_css("width", "64px")
    assert "work-navigation:width" not in _alles(page)


def test_seiten_gehen_ineinander_ueber(seite: Callable[[str], Any]) -> None:
    page = seite("no-preference")
    page.context.add_init_script(
        "window.addEventListener('pagereveal', (e) => { window.__uebergang = Boolean(e.viewTransition) })"
    )
    page.locator("#work-navigation a[href$='/tasks/']").first.click()
    page.wait_for_url("**/tasks/")
    wait_for_bundle(page)
    assert page.evaluate("() => window.__uebergang") is True


def test_ohne_bewegung_sofort(seite: Callable[[str], Any]) -> None:
    page = seite("reduce")
    menue = page.locator("#person-menue")
    knopf = page.locator("#work-navigation button[aria-controls=person-menue]")
    knopf.click()
    expect(menue).to_be_visible()
    knopf.click()
    expect(menue).to_be_hidden()
    assert not [eintrag for eintrag in _alles(page) if eintrag.startswith("person-menue:")]
