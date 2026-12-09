# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ablage des Sitzungsdienstes im Browser (Issue #154), neuer Rahmen mit den Demo-Daten.

Die Verwaltung legt einen Ordner an, legt darin ein Dokument ab und sieht es in der Akte; Ablage, Akte, Vorgangsakte,
Aktenplan und DMS-Anbindung laufen am Handy (390 px) und breit (1920 px) nicht seitlich über, ohne Fehler im Browser
und ohne schwere axe-Befunde. Screenshots landen als CI-Artefakt.
"""

from __future__ import annotations

from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from django.core.management import call_command
from playwright.sync_api import expect

from apps.accounts.models import User
from apps.common.demo_daten import DEMO_USERS
from tests_e2e.conftest import AxeResult, BrowserProblems, axe_einspielen, login_via_form, wait_for_bundle

PASSWORT = "E2e-Session-Ablage-1"
MANDANT = "stadtverwaltung-musterstadt-demo"
BREITEN = (390, 1920)
UEBERLAUF = "() => ({scroll: document.documentElement.scrollWidth, breite: window.innerWidth})"


@pytest.fixture
def ablage(settings: Any, tmp_path: Path) -> dict[str, str]:
    """Demo mit neuem Rahmen, Aktenplan mit zwei Regeln und Abholen als Zielsystem; liefert die Seiten."""
    from apps.session.ablage import einstellungen
    from apps.session.models import SessionAkte, SessionAktenplanEintrag, SessionAktenplanRegel, SessionTenant

    settings.MEDIA_ROOT = str(tmp_path / "media")
    call_command("setup_demo_environment", stdout=StringIO())
    tenant = SessionTenant.objects.get(slug=MANDANT)
    tenant.session_new_design = True
    tenant.save(update_fields=["session_new_design"])
    nutzer = User.objects.mit_email(DEMO_USERS["verwaltung"]["email"]).get()
    nutzer.set_password(PASSWORT)
    nutzer.save(update_fields=["password"])

    rat = SessionAktenplanEintrag.objects.create(
        tenant=tenant,
        kennzeichen="022.30",
        titel="Ratsangelegenheiten",
        aufbewahrung_jahre=30,
        aussonderung="archivieren",
    )
    sitzungen = SessionAktenplanEintrag.objects.create(
        tenant=tenant, kennzeichen="022.31", titel="Sitzungen der Gremien", aufbewahrung_jahre=10
    )
    SessionAktenplanRegel.objects.create(tenant=tenant, eintrag=rat, aktenart="vorgang")
    SessionAktenplanRegel.objects.create(tenant=tenant, eintrag=sitzungen, aktenart="sitzung")
    einstellungen.speichern(tenant, {"ziel": "abholen", "zeitpunkt_vorlage": "beschluss"})

    vorgang = (
        SessionAkte.objects.filter(tenant=tenant, art="vorgang", paper__files__isnull=False).first()
        or SessionAkte.objects.filter(tenant=tenant, art="vorgang").first()
    )
    assert vorgang is not None
    basis = f"/session/{MANDANT}/"
    return {
        "ablage": f"{basis}ablage/",
        "vorgangsakte": f"{basis}ablage/{vorgang.pk}/",
        "aktenplan": f"{basis}settings/aktenplan/",
        "dms": f"{basis}settings/dms/",
    }


def _axe(page: Any) -> AxeResult:
    axe_einspielen(page)
    ergebnis = page.evaluate(
        "async () => await axe.run(document, { resultTypes: ['violations'], "
        "runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa', 'best-practice'] } })"
    )
    return AxeResult(violations=list(ergebnis.get("violations", [])))


def _pruefen(page: Any, name: str, breite: int, screenshot: Any) -> None:
    wait_for_bundle(page)
    expect(page.locator("html")).to_have_attribute("data-rahmen", "neu")
    masse = page.evaluate(UEBERLAUF)
    assert masse["scroll"] <= masse["breite"] + 1, f"{name} bei {breite} px läuft seitlich über: {masse}"
    ergebnis = _axe(page)
    assert not ergebnis.failing, f"{name} bei {breite} px: {ergebnis.describe()}"
    screenshot(f"session-ablage-{name}-{breite}")


def test_ordner_anlegen_und_ablegen_am_handy_und_breit(
    page: Any, live_server: Any, ablage: dict[str, str], problems: BrowserProblems, screenshot: Any, tmp_path: Path
) -> None:
    login_via_form(page, live_server.url, DEMO_USERS["verwaltung"]["email"], PASSWORT)
    page.set_viewport_size({"width": 1920, "height": 1080})

    # Ordner anlegen und ein Dokument ablegen
    page.goto(f"{live_server.url}{ablage['ablage']}")
    wait_for_bundle(page)
    expect(page.get_by_test_id("ablage-fuehrung")).to_contain_text("holt über die Schnittstelle ab")
    formular = page.get_by_test_id("ordner-anlegen")
    formular.get_by_label("Titel").fill("Satzungen")
    formular.get_by_role("button", name="Ordner anlegen", exact=True).click()
    page.wait_for_url("**/ablage/*/")
    ordner = page.url.removeprefix(live_server.url)

    datei = tmp_path / "Hauptsatzung.txt"
    datei.write_text("Hauptsatzung der Stadt Musterstadt", encoding="utf-8")
    ablegen = page.get_by_test_id("dokument-ablegen")
    ablegen.locator("input[type=file]").set_input_files(str(datei))
    ablegen.get_by_label("Dokumentart").select_option("satzung")
    ablegen.get_by_role("button", name="Ablegen", exact=True).click()
    wait_for_bundle(page)
    dokument = page.get_by_test_id("dokument")
    expect(dokument).to_have_count(1)
    expect(dokument).to_contain_text("Hauptsatzung.txt")
    expect(dokument).to_contain_text("Satzung")

    seiten = {**ablage, "ordner": ordner}
    for breite in BREITEN:
        page.set_viewport_size({"width": breite, "height": 1080 if breite > 1000 else 844})
        for name, pfad in seiten.items():
            page.goto(f"{live_server.url}{pfad}")
            _pruefen(page, name, breite, screenshot)

    # Die Ablage steht unter Verwaltung in der Seitenleiste
    page.goto(f"{live_server.url}{ablage['ablage']}")
    wait_for_bundle(page)
    leiste = page.locator("#session-navigation")
    expect(leiste.get_by_role("link", name="Ablage")).to_have_attribute("aria-current", "page")
    problems.assert_clean("Ablage im neuen Rahmen")
