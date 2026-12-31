# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Die Kernabläufe des Sitzungsdienstes mit dem Finger auf Smartphone und Tablet (Issue #944).

Jeder Ablauf läuft in einem Browser mit Touch und ohne Maus, einmal in der Größe eines Smartphones und einmal in der
eines Tablets: Tagesordnung bearbeiten, Sitzung im Cockpit leiten, Vorlage mitzeichnen und freigeben, Beschlussregister
pflegen. Nach jedem Schritt gelten dieselben Regeln wie in ``test_session_alle_seiten_mobil``, also auch für
aufgeklappte Formulare, die beim Öffnen der Seite noch nicht zu sehen sind.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from apps.common.demo_daten import DEMO_USERS
from tests_e2e.conftest import BrowserProblems, axe_einspielen, login_via_form, wait_for_bundle
from tests_e2e.test_session_alle_seiten_mobil import befunde_der_seite
from tests_e2e.test_session_rahmen import MANDANT, PASSWORT, demo  # noqa: F401
from tests_e2e.test_session_rahmen_2b import bestand  # noqa: F401

GERAETE = {"smartphone": {"width": 390, "height": 844}, "tablet": {"width": 768, "height": 1024}}


@pytest.fixture(params=sorted(GERAETE))
def geraet(request: Any) -> str:
    return str(request.param)


@pytest.fixture
def browser_context_args(browser_context_args: dict[str, Any], geraet: str) -> dict[str, Any]:
    """Touch statt Maus, in der Größe des Geräts."""
    return {**browser_context_args, "viewport": GERAETE[geraet], "has_touch": True, "is_mobile": True}


@pytest.fixture
def oeffnen(page: Any, live_server: Any) -> Callable[..., None]:
    """Meldet die Verwaltung der Demo an und öffnet eine Seite des Sitzungsdienstes."""
    login_via_form(page, live_server.url, DEMO_USERS["verwaltung"]["email"], PASSWORT)

    def _oeffnen(name: str, **angaben: Any) -> None:
        page.goto(live_server.url + reverse(f"session:{name}", kwargs={"tenant_slug": MANDANT, **angaben}))
        wait_for_bundle(page)

    return _oeffnen


@pytest.fixture
def passt(page: Any, geraet: str, screenshot: Any) -> Callable[[str], None]:
    """Prüft den Stand nach einem Schritt und hält ihn als Bild fest."""

    def _passt(schritt: str) -> None:
        axe_einspielen(page)
        # Eine Meldung liegt kurz über dem unteren Rand; gemessen wird die Seite darunter
        page.evaluate("() => document.querySelector('[x-data=toastManager]').style.setProperty('display', 'none')")
        screenshot(f"session-ablauf-{schritt}-{geraet}")
        befunde = befunde_der_seite(page, schritt, GERAETE[geraet]["width"])
        page.evaluate("() => document.querySelector('[x-data=toastManager]').style.removeProperty('display')")
        page.set_viewport_size(GERAETE[geraet])
        assert not befunde, "\n".join(befunde)

    return _passt


def test_tagesordnung_bearbeiten(
    page: Any,
    bestand: dict[str, Any],  # noqa: F811
    oeffnen: Callable[..., None],
    passt: Callable[[str], None],
    problems: BrowserProblems,
) -> None:
    sitzung = bestand["kommend"]
    oeffnen("meeting_detail", meeting_id=sitzung.pk)
    punkte = page.locator("#agenda-list-public [data-testid='top']")
    vorher = punkte.count()

    page.get_by_role("button", name="TOP hinzufügen").tap()
    formular = page.get_by_test_id("top-anlegen")
    expect(formular).to_be_visible()
    passt("top-anlegen")
    formular.get_by_label("Bezeichnung").fill("Beleuchtung am Spielplatz")
    formular.get_by_role("button", name="Hinzufügen").tap()
    expect(punkte).to_have_count(vorher + 1)
    neu = punkte.filter(has_text="Beleuchtung am Spielplatz")
    expect(neu).to_have_count(1)

    # Umsortieren ohne Ziehen: Der neue Punkt rückt einen Platz nach oben
    texte = punkte.locator("p.font-medium").all_inner_texts()
    platz = texte.index("Beleuchtung am Spielplatz")
    assert platz > 0
    neu.get_by_role("button", name="nach oben").tap()
    expect(punkte.nth(platz - 1)).to_contain_text("Beleuchtung am Spielplatz")
    passt("tagesordnung")

    neu.get_by_role("link", name="bearbeiten").tap()
    page.wait_for_url("**/agenda/**")
    wait_for_bundle(page)
    passt("top-bearbeiten")
    page.get_by_label("Betreff").fill("Neue Beleuchtung am Spielplatz")
    page.get_by_role("button", name="Speichern").tap()
    page.wait_for_url(f"**/meetings/{sitzung.pk}/**")
    expect(punkte.filter(has_text="Neue Beleuchtung am Spielplatz")).to_have_count(1)
    problems.assert_clean("Tagesordnung bearbeiten")


def test_sitzung_leiten(
    page: Any,
    bestand: dict[str, Any],  # noqa: F811
    oeffnen: Callable[..., None],
    passt: Callable[[str], None],
    problems: BrowserProblems,
) -> None:
    from apps.session.models import SessionAgendaItem
    from apps.session.services import attendance_service

    sitzung = bestand["kommend"]
    attendance_service.generate_attendance(sitzung)
    oeffnen("meeting_cockpit", meeting_id=sitzung.pk)

    person = page.get_by_test_id("cockpit-person").first
    person.get_by_test_id("anwesend").tap()
    expect(person).to_have_attribute("data-status", "present")

    top = SessionAgendaItem.objects.filter(meeting=sitzung, is_public=True, parent=None).order_by("order").first()
    assert top is not None
    page.get_by_test_id(f"aufrufen-{top.number}").tap()
    expect(page.get_by_test_id("aktueller-top")).to_contain_text(top.name)
    person.get_by_test_id("geht").tap()
    expect(person).to_have_attribute("data-status", "left_early")
    person.get_by_test_id("zurueck").tap()
    expect(person.get_by_test_id("geht")).to_be_visible()
    passt("cockpit")

    page.get_by_test_id("abstimmung_oeffnen").tap()
    expect(page.get_by_test_id("abstimmung_schliessen")).to_be_visible()
    passt("cockpit-abstimmung")
    # Noch ist nichts gewählt: Kein Optionsfeld sieht ausgewählt aus
    for ergebnis in ("angenommen", "abgelehnt"):
        expect(page.get_by_test_id(f"ergebnis-{ergebnis}")).to_have_css("background-color", "rgba(0, 0, 0, 0)")
    page.get_by_test_id("stimmen-ja").fill("1")
    page.get_by_test_id("ergebnis-angenommen").tap()
    page.get_by_test_id("abstimmung_schliessen").tap()
    expect(page.get_by_test_id("abstimmungsergebnis")).to_contain_text("Ja 1, Nein 0")
    top.refresh_from_db()
    assert (top.vote_result, top.votes_yes) == ("approved", 1)
    passt("cockpit-ergebnis")
    problems.assert_clean("Sitzung leiten")


def test_vorlage_mitzeichnen_und_freigeben(
    page: Any,
    bestand: dict[str, Any],  # noqa: F811
    oeffnen: Callable[..., None],
    passt: Callable[[str], None],
    problems: BrowserProblems,
) -> None:
    from apps.session.models import SessionCosignature, SessionOrganization, SessionPaper

    tenant = bestand["tenant"]
    amt = SessionOrganization.objects.create(tenant=tenant, name="Kämmerei", organization_type="department")
    vorlage = SessionPaper.objects.create(
        tenant=tenant,
        name="Beleuchtung am Spielplatz Lindenweg",
        status="review",
        has_financial_impact=True,
        main_text="Der Spielplatz bekommt drei Leuchten.",
    )
    station = SessionCosignature.objects.create(paper=vorlage, department=amt)
    oeffnen("paper_detail", paper_id=vorlage.pk)

    mitzeichnung = page.get_by_test_id("mitzeichnung")
    mitzeichnung.get_by_role("button", name="Zurückweisen").tap()
    expect(mitzeichnung.get_by_label("Grund der Zurückweisung")).to_be_visible()
    passt("mitzeichnung")
    mitzeichnung.get_by_role("button", name="Mitzeichnen").tap()
    expect(mitzeichnung).to_contain_text("Mitgezeichnet")
    station.refresh_from_db()
    assert station.status == "signed"

    page.get_by_test_id("freigabe").get_by_role("button", name="Freigeben").tap()
    expect(page.get_by_test_id("freigabe")).to_have_count(0)
    vorlage.refresh_from_db()
    assert vorlage.status == "approved"
    passt("freigegeben")
    problems.assert_clean("Mitzeichnen und freigeben")


def test_beschlussregister_pflegen(
    page: Any,
    bestand: dict[str, Any],  # noqa: F811
    oeffnen: Callable[..., None],
    passt: Callable[[str], None],
    problems: BrowserProblems,
) -> None:
    from apps.session.models import SessionAgendaItem

    top = SessionAgendaItem.objects.filter(meeting=bestand["vergangen"], vote_result="approved").first()
    assert top is not None
    oeffnen("resolutions")
    beschluss = page.locator(f"[data-testid='beschluss']:has([id='beschluss-{top.pk}'])")
    beschluss.get_by_role("button", name="Bearbeiten").tap()
    umsetzung = beschluss.get_by_test_id("umsetzung-formular")
    expect(umsetzung).to_be_visible()
    passt("beschluss-bearbeiten")
    umsetzung.get_by_label("Stand").select_option("in_progress")
    umsetzung.get_by_label("Zuständige Stelle").fill("Grünflächenamt")
    umsetzung.get_by_role("button", name="Speichern").tap()
    expect(beschluss.get_by_test_id("umsetzung")).to_contain_text("Grünflächenamt")

    beschluss.get_by_role("button", name="Bearbeiten").tap()
    uebergabe = beschluss.get_by_test_id("uebergabe-formular")
    uebergabe.get_by_label("Stelle oder Amt").fill("Bauhof")
    uebergabe.get_by_role("button", name="Übergabe vermerken").tap()
    expect(beschluss.get_by_test_id("uebergaben")).to_contain_text("Bauhof")
    top.refresh_from_db()
    assert (top.implementation_status, top.implementation_recipient) == ("in_progress", "Grünflächenamt")
    passt("beschlussregister")
    problems.assert_clean("Beschlussregister pflegen")
