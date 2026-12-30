# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Schutz offener Sitzungen im Browser (Issue #1885): die Bestätigung vor heiklen Schritten ohne Verlust der Angaben, die
Nachfrage „Noch da?“ mit Abmelden und Weiterarbeiten nach neuer Anmeldung sowie die Seite „Das war ich nicht“.
"""

from __future__ import annotations

import time
from datetime import timedelta
from importlib import import_module
from typing import Any
from urllib.parse import urlsplit

import pytest
from django.conf import settings
from django.utils import timezone

from apps.accounts import leerlauf, neues_geraet
from apps.accounts.models import SecurityNotification
from apps.accounts.oidc import reauth
from apps.tenants.models import Organization, Role
from tests_e2e.conftest import ADMIN_PASSWORD, BrowserProblems

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect

pytestmark = pytest.mark.django_db(transaction=True)

HANDY = {"width": 390, "height": 844}
RECHNER = {"width": 1440, "height": 900}
MINUTE = 60 * 1000


def _sitzung(page: Any, **werte: Any) -> None:
    """Angaben in der Sitzung des Browsers setzen."""
    cookie = next(c for c in page.context.cookies() if c["name"] == settings.SESSION_COOKIE_NAME)
    sitzung = import_module(settings.SESSION_ENGINE).SessionStore(session_key=cookie["value"])
    sitzung.update(werte)
    sitzung.save()


def _letzte_eingabe(page: Any, vor_sekunden: float) -> None:
    _sitzung(page, **{leerlauf.AKTIV_KEY: int(time.time() - vor_sekunden)})


def _bilder(page: Any, screenshot: Any, dark_mode: Any, name: str) -> None:
    screenshot(name)
    dark_mode(True)
    screenshot(f"{name}-dunkel")
    dark_mode(False)
    page.set_viewport_size(HANDY)
    screenshot(f"{name}-mobil")
    page.set_viewport_size(RECHNER)


def _dialogbilder(page: Any, screenshot: Any, name: str) -> None:
    """Wie ``_bilder``, ohne die Seite neu zu laden (das schlösse den Dialog)."""
    screenshot(name)
    page.evaluate("document.documentElement.classList.add('dark')")
    screenshot(f"{name}-dunkel")
    page.evaluate("document.documentElement.classList.remove('dark')")
    page.set_viewport_size(HANDY)
    screenshot(f"{name}-mobil")
    page.set_viewport_size(RECHNER)


def _sauber(axe: Any) -> None:
    befunde = axe()
    assert not befunde.failing, befunde.describe()


def test_rolle_anlegen_nach_bestaetigung(
    page: Any, goto: Any, login: Any, admin: Any, problems: BrowserProblems, screenshot: Any, axe: Any, dark_mode: Any
) -> None:
    page.set_viewport_size(RECHNER)
    login(admin.user.email, ADMIN_PASSWORD)
    _sitzung(page, **{reauth.LOGIN_TIME_KEY: int(time.time()) - 3600})
    goto(f"/work/{admin.organization.slug}/organization/roles/create/")
    page.locator("input[name=name]").first.fill("Sprecherin Verkehr")
    page.locator("form:has(input[name=name]) button[type=submit]").first.click()

    expect(page.get_by_role("heading", name="Bist du es?")).to_be_visible()
    _bilder(page, screenshot, dark_mode, "bestaetigung")
    _sauber(axe)
    page.get_by_label("Passwort").fill("falsch")
    page.get_by_role("button", name="Bestätigen").click()
    expect(page.get_by_role("alert")).to_be_visible()
    screenshot("bestaetigung-falsch")
    page.get_by_label("Passwort").fill(ADMIN_PASSWORD)
    page.get_by_role("button", name="Bestätigen").click()

    expect(page.get_by_text("Sprecherin Verkehr").first).to_be_visible()
    assert "Sprecherin Verkehr" in {rolle.name for rolle in Role.objects.filter(organization=admin.organization)}
    problems.assert_clean("Bestätigung")


def test_noch_da_abmelden_und_weiterarbeiten(
    page: Any, goto: Any, login: Any, admin: Any, screenshot: Any, axe: Any
) -> None:
    Organization.objects.filter(pk=admin.organization.pk).update(admin_idle_minutes=30)
    page.clock.install()
    page.set_viewport_size(RECHNER)
    login(admin.user.email, ADMIN_PASSWORD)
    goto(f"/work/{admin.organization.slug}/profile/visibility/")
    dialog = page.locator("dialog[data-leerlauf]")
    expect(dialog).to_be_hidden()

    _letzte_eingabe(page, 29 * 60)
    page.clock.fast_forward(28 * MINUTE + 1000)
    expect(dialog.get_by_role("heading", name="Noch da?")).to_be_visible()
    _dialogbilder(page, screenshot, "leerlauf-nachfrage")
    _sauber(axe)
    dialog.get_by_role("button", name="Angemeldet bleiben").click()
    expect(dialog).to_be_hidden()

    # Angefangene Eingabe, dann geht niemand mehr an den Rechner
    page.locator("textarea[name=bio]").fill("Zuständig für Verkehr")
    _letzte_eingabe(page, 31 * 60)
    page.clock.fast_forward(28 * MINUTE + 1000)
    expect(dialog.get_by_role("heading", name="Abgemeldet")).to_be_visible()
    page.keyboard.press("Escape")
    expect(dialog).to_be_visible()
    _dialogbilder(page, screenshot, "leerlauf-abgemeldet")
    _sauber(axe)

    with page.expect_popup() as neu:
        dialog.get_by_role("link", name="In neuem Tab anmelden").click()
    tab = neu.value
    expect(tab.get_by_text("längere Zeit nicht aktiv")).to_be_visible()
    tab.locator("input[name=email]").fill(admin.user.email)
    tab.locator("input[name=password]").fill(ADMIN_PASSWORD)
    tab.locator("form:has(input[name=password]) button[type=submit]").first.click()
    tab.wait_for_url(lambda adresse: "/accounts/login" not in adresse)
    tab.close()

    page.evaluate("window.dispatchEvent(new Event('focus'))")
    expect(dialog).to_be_hidden()
    # Die Eingabe steht noch da und lässt sich mit dem neuen Token speichern
    expect(page.locator("textarea[name=bio]")).to_have_value("Zuständig für Verkehr")
    page.locator("[data-testid=sichtbarkeit-formular] button[type=submit]").click()
    page.wait_for_load_state()
    admin.refresh_from_db()
    goto(f"/work/{admin.organization.slug}/profile/visibility/")
    expect(page.locator("textarea[name=bio]")).to_have_value("Zuständig für Verkehr")


def test_einstellungen_und_neue_geraete(
    page: Any, goto: Any, login: Any, admin: Any, problems: BrowserProblems, screenshot: Any, axe: Any, dark_mode: Any
) -> None:
    page.set_viewport_size(RECHNER)
    login(admin.user.email, ADMIN_PASSWORD)
    goto(f"/work/{admin.organization.slug}/organization/?bereich=sicherheit")
    grenze = page.get_by_label("Verwaltung ohne Eingabe abmelden nach")
    expect(grenze).to_have_value("10080")
    _bilder(page, screenshot, dark_mode, "leerlauf-einstellung")
    _sauber(axe)
    grenze.select_option("240")
    page.locator("form:has(#admin_idle_minutes) button[type=submit]").click()
    expect(page.get_by_label("Verwaltung ohne Eingabe abmelden nach")).to_have_value("240")

    goto(f"/work/{admin.organization.slug}/profile/security/")
    schalter = page.get_by_test_id("mail-neues-geraet")
    schalter.scroll_into_view_if_needed()
    _bilder(page, screenshot, dark_mode, "neues-geraet-schalter")
    _sauber(axe)
    schalter.get_by_role("checkbox").uncheck()
    schalter.get_by_role("button", name="Speichern").click()
    expect(page.get_by_test_id("mail-neues-geraet").get_by_role("checkbox")).not_to_be_checked()
    goto("/accounts/sicherheitsschluessel/")
    screenshot("neues-geraet-konto")
    _sauber(axe)
    problems.assert_clean("Einstellungen")


def test_das_war_ich_nicht(
    page: Any, goto: Any, admin: Any, problems: BrowserProblems, screenshot: Any, axe: Any, dark_mode: Any
) -> None:
    hinweis = SecurityNotification.objects.create(
        user=admin.user,
        notification_type="new_login",
        title="Anmeldung an einem neuen Gerät",
        message="…",
        ip_address="198.51.100.7",
        device_info="Firefox auf Windows",
    )
    SecurityNotification.objects.filter(pk=hinweis.pk).update(created_at=timezone.now() - timedelta(hours=2))
    page.set_viewport_size(RECHNER)
    goto(urlsplit(neues_geraet.link(hinweis)).path)
    expect(page.get_by_text("Firefox auf Windows")).to_be_visible()
    _bilder(page, screenshot, dark_mode, "nicht-ich")
    _sauber(axe)
    page.get_by_role("button", name="Das war ich nicht, sperren").click()
    expect(page.get_by_role("heading", name="Neues Passwort")).to_be_visible()
    admin.user.refresh_from_db()
    assert not admin.user.check_password(ADMIN_PASSWORD)
    problems.assert_clean("Das war ich nicht")
