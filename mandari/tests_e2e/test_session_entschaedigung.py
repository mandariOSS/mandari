# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Entschädigung 2.0 im Browser (Issue #152).

Mit den Demo-Daten und eingeschaltetem neuen Rahmen: Sitzungsgelder (mit einer Regel), Fraktionssitzungen und die
Personenseite mit dem Entschädigungsprofil laufen am Handy, am Tablet und am Desktop nicht seitlich über und zeigen
keine Fehler im Browser. Eine Fraktionssitzung lässt sich mit den Mitgliedern der gewählten Fraktion melden und
anerkennen; im Profil erscheinen die Angaben zum Arbeitgeber nur bei „Erstattung an den Arbeitgeber“.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import expect

from apps.common.demo_daten import DEMO_USERS
from tests_e2e.conftest import BrowserProblems, login_via_form, wait_for_bundle
from tests_e2e.test_session_rahmen import BREITEN, MANDANT, PASSWORT, UEBERLAUF, demo  # noqa: F401


def _adresse(name: str, **kw: Any) -> str:
    return reverse(f"session:{name}", kwargs={"tenant_slug": MANDANT, **kw})


@pytest.fixture
def entschaedigung(demo: dict[str, str]) -> dict[str, str]:  # noqa: F811
    """Eine Fraktion mit einem Mitglied und eine Regel für die Wegepauschale im Demo-Mandanten."""
    from apps.session.models import (
        SessionEntschaedigungsregel,
        SessionOrganization,
        SessionOrganizationMembership,
        SessionPerson,
        SessionTenant,
    )

    tenant = SessionTenant.objects.get(slug=MANDANT)
    fraktion = SessionOrganization.objects.create(tenant=tenant, name="Fraktion Beispiel", organization_type="faction")
    person = SessionPerson.objects.filter(tenant=tenant, is_active=True).order_by("created_at").first()
    assert person is not None
    SessionOrganizationMembership.objects.create(organization=fraktion, person=person, role="member")
    SessionEntschaedigungsregel.objects.create(
        tenant=tenant,
        art="wegepauschale",
        personengruppe="sachkundig_buerger",
        betrag=Decimal("4.50"),
        gueltig_ab=date(timezone.localdate().year, 1, 1),
    )
    return {
        "sitzungsgelder": _adresse("allowances"),
        "fraktionssitzungen": _adresse("allowance_faction_meetings"),
        "person": _adresse("person_detail", person_id=person.pk),
        "fraktion": str(fraktion.pk),
        "person_id": str(person.pk),
    }


def test_seiten_am_handy_tablet_und_desktop(
    page: Any, live_server: Any, entschaedigung: dict[str, str], problems: BrowserProblems, screenshot: Any
) -> None:
    login_via_form(page, live_server.url, DEMO_USERS["verwaltung"]["email"], PASSWORT)
    for breite in (*BREITEN, 1920):
        page.set_viewport_size({"width": breite, "height": 1080 if breite == 1920 else 900})
        for name in ("sitzungsgelder", "fraktionssitzungen", "person"):
            antwort = page.goto(f"{live_server.url}{entschaedigung[name]}")
            assert antwort is not None and antwort.ok, f"{name}: {antwort.status if antwort else 'keine Antwort'}"
            wait_for_bundle(page)
            expect(page.locator("main#inhalt")).to_have_attribute("data-gestaltung", "neu")
            masse = page.evaluate(UEBERLAUF)
            assert masse["scroll"] <= masse["breite"] + 1, f"{name} bei {breite} px läuft seitlich über: {masse}"
            if breite in (390, 1920):
                screenshot(f"session-entschaedigung-{name}-{breite}")
    problems.assert_clean("Entschädigung im neuen Rahmen")


def test_fraktionssitzung_melden_und_profil(
    page: Any, live_server: Any, entschaedigung: dict[str, str], problems: BrowserProblems
) -> None:
    login_via_form(page, live_server.url, DEMO_USERS["verwaltung"]["email"], PASSWORT)
    page.goto(f"{live_server.url}{entschaedigung['fraktionssitzungen']}")
    wait_for_bundle(page)
    page.select_option("#melden-fraktion", entschaedigung["fraktion"])
    teilnahme = page.locator(f"#teilnahme-{entschaedigung['fraktion']}-{entschaedigung['person_id']}")
    expect(teilnahme).to_be_visible()
    teilnahme.check()
    page.fill("#melden-datum", timezone.localdate().isoformat())
    page.fill("#melden-beginn", "18:00")
    page.fill("#melden-ende", "20:00")
    page.get_by_role("button", name="Melden", exact=True).click()
    meldung = page.get_by_test_id("fraktionssitzung").first
    expect(meldung).to_contain_text("1 Teilnehmende")
    meldung.get_by_role("button", name="Anerkennen").click()
    expect(page.get_by_test_id("fraktionssitzung").first).to_contain_text("Anerkannt")

    page.goto(f"{live_server.url}{entschaedigung['person']}")
    wait_for_bundle(page)
    page.get_by_text("Angaben ändern").click()
    arbeitgeber = page.locator("#profil-arbeitgeber-iban")
    expect(arbeitgeber).to_be_hidden()
    page.select_option("#profil-verdienstausfall", "arbeitgeber")
    expect(arbeitgeber).to_be_visible()
    expect(page.locator("#profil-stundensatz")).to_be_visible()
    page.select_option("#profil-verdienstausfall", "regel")
    expect(arbeitgeber).to_be_hidden()
    expect(page.locator("#profil-nachweis")).to_be_visible()
    problems.assert_clean("Fraktionssitzung melden und Entschädigungsprofil")
