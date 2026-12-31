# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Nutzungsbedingungen im Browser (Issue #1953): Häkchen auf den Seiten zur Kontoanlage, Nachfrage bei einem vorhandenen
Konto mit Rückweg und der Nachweis im Profil.
"""

from __future__ import annotations

from datetime import date
from typing import Any
from urllib.parse import urlsplit

import pytest
from django.urls import reverse

from apps.accounts.models import User
from apps.session.models import SessionInvitation, SessionTenant
from apps.tenants.models import UserInvitation
from tests_e2e.conftest import ADMIN_PASSWORD, BrowserProblems

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect

pytestmark = pytest.mark.django_db(transaction=True)

HANDY = {"width": 390, "height": 844}
RECHNER = {"width": 1440, "height": 900}
PASSWORT = "Sehr-Langes-Passwort-2026!"
FASSUNG = date(2026, 12, 1)
ZUSTIMMEN = "/accounts/nutzungsbedingungen/"


@pytest.fixture(autouse=True)
def _fassung(settings: Any) -> None:
    settings.NUTZUNGSBEDINGUNGEN_FASSUNG = FASSUNG
    settings.NUTZUNGSBEDINGUNGEN_URL = "https://mandari.example/nutzungsbedingungen/"
    settings.DATENSCHUTZ_URL = "https://mandari.example/datenschutz/"


def _bilder(page: Any, screenshot: Any, dark_mode: Any, name: str) -> None:
    screenshot(name)
    dark_mode(True)
    screenshot(f"{name}-dunkel")
    dark_mode(False)
    page.set_viewport_size(HANDY)
    screenshot(f"{name}-mobil")
    page.set_viewport_size(RECHNER)


def _sauber(axe: Any) -> None:
    befunde = axe()
    assert not befunde.failing, befunde.describe()


def test_vorhandenes_konto_stimmt_einmal_zu(
    page: Any,
    goto: Any,
    login: Any,
    org: Any,
    admin: Any,
    problems: BrowserProblems,
    screenshot: Any,
    axe: Any,
    dark_mode: Any,
) -> None:
    ziel = reverse("work:profile_data", kwargs={"org_slug": org.slug})
    page.set_viewport_size(RECHNER)
    login(admin.user.email, ADMIN_PASSWORD)
    goto(ziel)

    expect(page.get_by_role("heading", name="Nutzungsbedingungen", level=1)).to_be_visible()
    assert urlsplit(page.url).path == ZUSTIMMEN
    _bilder(page, screenshot, dark_mode, "nutzungsbedingungen-offen")
    _sauber(axe)
    page.get_by_role("button", name="Zustimmen und weiter").click()

    page.wait_for_url(f"**{ziel}")
    expect(page.get_by_text("Fassung vom 01.12.2026, zugestimmt am")).to_be_visible()
    screenshot("nutzungsbedingungen-profil")
    goto(ZUSTIMMEN)
    expect(page.get_by_text("Dieser Fassung wurde am")).to_be_visible()
    screenshot("nutzungsbedingungen-zugestimmt")
    _sauber(axe)
    problems.assert_clean("Nutzungsbedingungen")


def test_konto_ueber_einladung_nur_mit_haekchen(
    page: Any,
    goto: Any,
    org: Any,
    make_member: Any,
    problems: BrowserProblems,
    screenshot: Any,
    axe: Any,
    dark_mode: Any,
) -> None:
    einladung: Any = UserInvitation.create_for_organization(
        organization=org, email="eva@example.org", invited_by=make_member(org).user
    )
    page.set_viewport_size(RECHNER)
    goto(reverse("work:accept_invitation", kwargs={"token": einladung.plain_token}))
    goto("/accounts/register/")
    _bilder(page, screenshot, dark_mode, "konto-einladung")
    _sauber(axe)
    page.get_by_label("Vorname").fill("Eva")
    page.get_by_label("Nachname").fill("Muster")
    page.locator("input[name=password1]").fill(PASSWORT)
    page.locator("input[name=password2]").fill(PASSWORT)
    page.get_by_role("button", name="Konto erstellen").click()

    expect(page.get_by_text("Ohne Zustimmung zu den Nutzungsbedingungen entsteht kein Konto.")).to_be_visible()
    screenshot("konto-einladung-ohne-haekchen")
    _sauber(axe)
    assert not User.objects.mit_email("eva@example.org").exists()
    problems.assert_clean("Konto über Einladung")


def test_seiten_zur_kontoanlage(
    page: Any, goto: Any, org: Any, problems: BrowserProblems, screenshot: Any, axe: Any, dark_mode: Any
) -> None:
    org.registration_enabled = True
    org.save()
    tenant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")
    einladung: Any = SessionInvitation.create_for_tenant(tenant, "eva@example.org")
    page.set_viewport_size(RECHNER)

    goto(f"/accounts/register/{org.slug}/")
    expect(page.get_by_role("checkbox", name="Ich stimme den Nutzungsbedingungen")).to_be_visible()
    _bilder(page, screenshot, dark_mode, "konto-selbst")
    _sauber(axe)

    goto(f"/session/invite/{einladung.plain_token}/")
    haekchen = page.get_by_role("checkbox", name="Ich stimme den Nutzungsbedingungen")
    expect(haekchen).to_be_visible()
    _bilder(page, screenshot, dark_mode, "konto-sitzungsdienst")
    _sauber(axe)
    # Eine Meldung steht auf der Seite (zu schwaches Passwort)
    haekchen.check()
    page.locator("input[name=password]").fill("kurz")
    page.locator("input[name=password_confirm]").fill("kurz")
    page.get_by_role("button", name="Einladung annehmen").click()
    expect(page.get_by_role("alert").first).to_be_visible()
    screenshot("konto-sitzungsdienst-meldung")
    assert not User.objects.mit_email("eva@example.org").exists()
    problems.assert_clean("Seiten zur Kontoanlage")
