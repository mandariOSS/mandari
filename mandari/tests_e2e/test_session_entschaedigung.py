# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Entschädigung 2.0 im Browser (Issue #152).

Mit den Demo-Daten: Sitzungsgelder (mit einer Regel), Fraktionssitzungen und die
Personenseite mit dem Entschädigungsprofil laufen am Handy, am Tablet und am Desktop nicht seitlich über und zeigen
keine Fehler im Browser. Eine Fraktionssitzung lässt sich mit den Mitgliedern der gewählten Fraktion melden und
anerkennen; im Profil erscheinen die Angaben zum Arbeitgeber nur bei „Erstattung an den Arbeitgeber“. Ein Kontoauszug
bestätigt die Auszahlung einer SEPA-Datei und zeigt den Rückläufer mit Grund (Issue #593). Ein Mandatskonto sieht seine
Posten unter „Meine Entschädigung“ und lädt die Bescheinigung herunter; einen Beleg reicht es dort ein, die Verwaltung
übernimmt ihn als Posten.
"""

from __future__ import annotations

from datetime import date, timedelta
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
            masse = page.evaluate(UEBERLAUF)
            assert masse["scroll"] <= masse["breite"] + 1, f"{name} bei {breite} px läuft seitlich über: {masse}"
            if breite in (390, 1920):
                screenshot(f"session-entschaedigung-{name}-{breite}")
    problems.assert_clean("Entschädigung")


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


def test_kontoauszug_bestaetigt_auszahlung_und_zeigt_ruecklaeufer(
    page: Any,
    live_server: Any,
    demo: dict[str, str],  # noqa: F811
    problems: BrowserProblems,
    screenshot: Any,
) -> None:
    from apps.session.models import (
        SessionMonthlyAllowance,
        SessionMonthlyRate,
        SessionPerson,
        SessionTenant,
        SessionUeberweisung,
    )
    from apps.session.services import allowance_service
    from apps.session.tests.test_ueberweisungen import KONTO, auszug, umsatz

    tenant = SessionTenant.objects.get(slug=MANDANT)
    tenant.settings = {**(tenant.settings or {}), "allowances": {"debtor_name": "Musterstadt", "debtor_iban": KONTO}}
    tenant.save(update_fields=["settings"])
    pauschale = SessionMonthlyRate.objects.create(tenant=tenant, name="Teilpauschale", amount=Decimal("322.50"))
    for person in SessionPerson.objects.filter(tenant=tenant, is_active=True).order_by("created_at")[:3]:
        person.set_bank_iban_encrypted("DE02120300000000202051")
        person.save()
        SessionMonthlyAllowance.objects.create(
            tenant=tenant,
            person=person,
            rate=pauschale,
            period=timezone.localdate().replace(day=1),
            amount=pauschale.amount,
            status="approved",
        )
    posten = SessionMonthlyAllowance.objects.filter(tenant=tenant, rate=pauschale)
    export = allowance_service.export_sepa(
        tenant, posten, kind=allowance_service.KIND_MONTHLY, debtor_name="Musterstadt", debtor_iban=KONTO
    )
    assert SessionUeberweisung.objects.filter(tenant=tenant).count() == 3
    kennung = f"{export.reference}-000"
    kontoauszug = auszug(
        umsatz("322.50", kennung=f"{kennung}1"),
        umsatz("322.50", kennung=f"{kennung}2"),
        umsatz("322.50", kennung=f"{kennung}2", eingang=True, grund="AC04"),
    )

    login_via_form(page, live_server.url, DEMO_USERS["verwaltung"]["email"], PASSWORT)
    page.goto(f"{live_server.url}{_adresse('allowance_transfers')}")
    wait_for_bundle(page)
    expect(page.get_by_test_id("sepa-datei")).to_contain_text("3 übergeben")
    page.set_input_files(
        "input[name=kontoauszug]", files=[{"name": "auszug.xml", "mimeType": "application/xml", "buffer": kontoauszug}]
    )
    page.get_by_role("button", name="Einlesen", exact=True).click()
    expect(page.get_by_test_id("ruecklaeufer-eintrag")).to_contain_text("Konto aufgelöst")
    datei = page.get_by_test_id("sepa-datei")
    expect(datei).to_contain_text("1 übergeben")
    expect(datei).to_contain_text("1 ausgezahlt")
    expect(datei).to_contain_text("1 zurückgekommen")
    for breite in (*BREITEN, 1920):
        page.set_viewport_size({"width": breite, "height": 1080 if breite == 1920 else 900})
        page.goto(f"{live_server.url}{_adresse('allowance_transfers')}")
        wait_for_bundle(page)
        page.get_by_text("Überweisungen zeigen").click()
        page.get_by_text("Rückläufer erfassen").first.click()
        masse = page.evaluate(UEBERLAUF)
        assert masse["scroll"] <= masse["breite"] + 1, f"Überweisungen bei {breite} px laufen seitlich über: {masse}"
        screenshot(f"session-ueberweisungen-{breite}")
    # Ohne elektronischen Kontoauszug: den Rest mit Datum bestätigen
    page.get_by_test_id("datei-bestaetigen").get_by_role("button", name="Bestätigen").click()
    expect(page.get_by_test_id("sepa-datei")).to_contain_text("2 ausgezahlt")
    problems.assert_clean("Überweisungen")


def test_mandatskonto_sieht_seine_entschaedigung(
    page: Any,
    live_server: Any,
    demo: dict[str, str],  # noqa: F811
    problems: BrowserProblems,
    screenshot: Any,
) -> None:
    from datetime import datetime

    from apps.accounts.models import User
    from apps.session.models import (
        SessionAllowance,
        SessionAttendance,
        SessionMeeting,
        SessionMonthlyAllowance,
        SessionMonthlyRate,
        SessionOrganization,
        SessionPerson,
        SessionTenant,
    )

    tenant = SessionTenant.objects.get(slug=MANDANT)
    konto = User.objects.create_user(email="mandat@example.org", password=PASSWORT, email_verified=True)
    person = SessionPerson.objects.create(tenant=tenant, given_name="Marta", family_name="Mandat", account=konto)
    person.set_bank_iban_encrypted("DE02120300000000202051")
    person.save()
    jahr = timezone.localdate().year
    gremium = SessionOrganization.objects.filter(tenant=tenant).order_by("created_at").first()
    beginn = timezone.make_aware(datetime(jahr, 1, 5, 17))
    pauschale = SessionMonthlyRate.objects.create(tenant=tenant, name="Aufwandsentschädigung", amount=Decimal("322.50"))
    for nummer, (stand, oeffentlich) in enumerate(
        [("paid", True), ("paid", False), ("returned", True), ("transferred", True), ("pending", True)]
    ):
        tag = beginn + timedelta(days=nummer * 9)
        sitzung = SessionMeeting.objects.create(
            tenant=tenant, name=f"{nummer + 1}. Sitzung", organization=gremium, start=tag, is_public=oeffentlich
        )
        SessionAllowance.objects.create(
            attendance=SessionAttendance.objects.create(meeting=sitzung, person=person, status="present"),
            amount=Decimal("1030.00") if nummer == 0 else Decimal("30.00"),
            status=stand,
            paid_at=tag + timedelta(days=20) if stand == "paid" else None,
        )
    SessionMonthlyAllowance.objects.create(
        tenant=tenant, person=person, rate=pauschale, period=beginn.date().replace(day=1), amount=Decimal("322.50")
    )

    login_via_form(page, live_server.url, "mandat@example.org", PASSWORT)
    adresse = reverse("session:mandate_compensation", kwargs={"mandant": MANDANT})
    # Ohne Fraktion in Work führt die Anmeldung gleich zum eigenen Mandat
    expect(page).to_have_url(f"{live_server.url}{adresse}")
    expect(page.get_by_test_id("summen")).to_contain_text("1.060,00 €")
    expect(page.get_by_test_id("ruecklaeufer")).to_contain_text("30,00 €")
    expect(page.get_by_test_id("posten-eintrag")).to_have_count(6)
    expect(page.get_by_test_id("posten")).to_contain_text("Auszahlung läuft")
    for breite in (*BREITEN, 1920):
        page.set_viewport_size({"width": breite, "height": 1080 if breite == 1920 else 900})
        page.goto(f"{live_server.url}{adresse}")
        wait_for_bundle(page)
        masse = page.evaluate(UEBERLAUF)
        assert masse["scroll"] <= masse["breite"] + 1, f"Meine Entschädigung bei {breite} px läuft über: {masse}"
        screenshot(f"meine-entschaedigung-{breite}")
    problems.assert_clean("Meine Entschädigung")


def test_angabe_einreichen_und_uebernehmen(
    page: Any,
    live_server: Any,
    entschaedigung: dict[str, str],
    screenshot: Any,
    problems: BrowserProblems,
) -> None:
    from apps.accounts.models import User
    from apps.session.models import SessionEntschaedigungsregel, SessionPerson, SessionTenant

    tenant = SessionTenant.objects.get(slug=MANDANT)
    konto = User.objects.create_user(email="mandat@example.org", password=PASSWORT, email_verified=True)
    SessionPerson.objects.create(tenant=tenant, given_name="Marta", family_name="Mandat", account=konto)
    heute = timezone.localdate()
    for art, betrag in (("fahrtkosten_km", "0.38"), ("auslage", "0")):
        SessionEntschaedigungsregel.objects.create(
            tenant=tenant, art=art, betrag=Decimal(betrag), gueltig_ab=heute - timedelta(days=60)
        )

    login_via_form(page, live_server.url, "mandat@example.org", PASSWORT)
    page.get_by_role("link", name="Angaben einreichen").click()
    wait_for_bundle(page)
    # Die Art bestimmt das Feld: erst Kilometer, bei einer Auslage der Betrag
    expect(page.get_by_test_id("angabe-km")).to_be_visible()
    page.get_by_label("Art").select_option("auslage")
    expect(page.get_by_test_id("angabe-km")).to_be_hidden()
    page.get_by_label("Tag", exact=False).last.fill(heute.isoformat())
    page.get_by_label("Betrag laut Beleg").fill("18,90")
    page.get_by_label("Beschreibung").fill("Kopien für die Bürgersprechstunde")
    page.locator("#angabe-upload").set_input_files(
        {"name": "quittung.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-1.4\n%%EOF\n"}
    )
    for breite in BREITEN:
        page.set_viewport_size({"width": breite, "height": 900})
        masse = page.evaluate(UEBERLAUF)
        assert masse["scroll"] <= masse["breite"] + 1, f"Angaben einreichen bei {breite} px läuft über: {masse}"
        screenshot(f"angaben-einreichen-{breite}")
    page.get_by_role("button", name="Einreichen", exact=True).click()
    expect(page.get_by_test_id("eigene-angabe")).to_contain_text("Kopien für die Bürgersprechstunde")

    page.context.clear_cookies()
    login_via_form(page, live_server.url, DEMO_USERS["verwaltung"]["email"], PASSWORT)
    for breite in BREITEN:
        page.set_viewport_size({"width": breite, "height": 900})
        page.goto(f"{live_server.url}{_adresse('allowance_claims')}")
        wait_for_bundle(page)
        masse = page.evaluate(UEBERLAUF)
        assert masse["scroll"] <= masse["breite"] + 1, f"Eingereichte Angaben bei {breite} px läuft über: {masse}"
        screenshot(f"eingereichte-angaben-{breite}")
    page.get_by_role("button", name="Übernehmen", exact=True).click()
    expect(page.get_by_test_id("angaben-entschieden")).to_contain_text("18,90 €")
    problems.assert_clean("Angaben einreichen")
