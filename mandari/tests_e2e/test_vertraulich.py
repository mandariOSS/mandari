# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vertrauliches im Browser (Issue #774): Vorlage vertraulich anlegen, den Kreis festlegen, das Kollegium sieht nichts
davon, und die Administration stellt den Zugang wieder her, ohne den Titel zu erfahren.
"""

from __future__ import annotations

import re
from typing import Any, cast

import pytest

from apps.common.tests.factories import DEFAULT_PASSWORD, UserFactory
from apps.session.models import (
    SessionConfidentialAccess,
    SessionOrganization,
    SessionPaper,
    SessionRole,
    SessionTenant,
    SessionUser,
)
from tests_e2e.conftest import BrowserProblems

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect

pytestmark = pytest.mark.django_db(transaction=True)

HANDY = {"width": 390, "height": 844}
RECHNER = {"width": 1440, "height": 900}
TITEL = "Verkauf der Alten Molkerei"
SACHBEARBEITUNG = (
    "view_meetings",
    "view_papers",
    "create_papers",
    "edit_papers",
    "view_non_public_meetings",
    "view_non_public_papers",
)


def _konto(tenant: SessionTenant, vorname: str, nachname: str, *rechte: str) -> SessionUser:
    rolle = SessionRole.objects.create(
        tenant=tenant, name=f"Rolle {nachname}", **cast(Any, {f"can_{recht}": True for recht in rechte})
    )
    person = cast(Any, UserFactory)(
        email=f"{nachname.lower()}@stadt.example.org", first_name=vorname, last_name=nachname
    )
    konto = SessionUser.objects.create(user=person, tenant=tenant, is_active=True)
    konto.roles.add(rolle)
    return konto


def _bilder(page: Any, screenshot: Any, dark_mode: Any, axe: Any, name: str) -> None:
    screenshot(name)
    befunde = axe()
    assert not befunde.failing, befunde.describe()
    dark_mode(True)
    screenshot(f"{name}-dunkel")
    befunde = axe()
    assert not befunde.failing, befunde.describe()
    dark_mode(False)
    page.set_viewport_size(HANDY)
    screenshot(f"{name}-mobil")
    page.set_viewport_size(RECHNER)


def test_vertrauliche_vorlage(
    page: Any,
    goto: Any,
    login: Any,
    session_user: tuple[Any, str],
    problems: BrowserProblems,
    screenshot: Any,
    axe: Any,
    dark_mode: Any,
) -> None:
    tenant = session_user[0].tenant
    basis = f"/session/{tenant.slug}"
    amt = SessionOrganization.objects.create(tenant=tenant, name="Liegenschaftsamt", organization_type="department")
    ada = _konto(tenant, "Ada", "Lovelace", *SACHBEARBEITUNG)
    grace = _konto(tenant, "Grace", "Hopper", *SACHBEARBEITUNG)
    hedy = _konto(tenant, "Hedy", "Lamarr", *SACHBEARBEITUNG, "manage_settings", "manage_users")
    page.set_viewport_size(RECHNER)

    # Anlegen: Die Stufe „Vertraulich“ führt gleich zum Kreis, dort steht die anlegende Person schon
    login(ada.user.email, DEFAULT_PASSWORD)
    goto(f"{basis}/papers/create/")
    page.get_by_label("Titel").fill(TITEL)
    page.get_by_label("Sichtbarkeit").select_option("vertraulich")
    screenshot("vertraulich-vorlage-formular")
    page.get_by_role("button", name="Vorlage erstellen").click()
    expect(page.get_by_role("heading", name="Wer darf das sehen?", level=1)).to_be_visible()
    kreis = page.get_by_test_id("kreis")
    expect(kreis.get_by_text("Ada Lovelace", exact=True)).to_be_visible()

    # Vorschlag aus dem Ablauf und eine Person dazu, danach wieder heraus
    vorlage = SessionPaper.objects.get(tenant=tenant, is_confidential=True)
    SessionPaper.objects.filter(pk=vorlage.pk).update(lead_department=amt)
    page.reload()
    _bilder(page, screenshot, dark_mode, axe, "vertraulich-kreis")
    page.get_by_role("button", name="Liegenschaftsamt aufnehmen").click()
    expect(kreis.get_by_text("Liegenschaftsamt", exact=True)).to_be_visible()
    page.get_by_label("Person, Rolle, Amt oder Gremium").select_option(label="Grace Hopper")
    page.get_by_role("button", name="Aufnehmen", exact=True).click()
    expect(kreis.get_by_text("Grace Hopper", exact=True)).to_be_visible()
    page.get_by_role("button", name="Grace Hopper aus dem Kreis entfernen").click()
    expect(kreis.get_by_text("Grace Hopper", exact=True)).to_have_count(0)

    goto(f"{basis}/papers/{vorlage.pk}/")
    expect(page.get_by_text("Vertraulich", exact=True).first).to_be_visible()
    _bilder(page, screenshot, dark_mode, axe, "vertraulich-vorlage")
    goto(f"{basis}/papers/")
    expect(page.get_by_text(TITEL).first).to_be_visible()
    screenshot("vertraulich-liste")

    # Kollegium mit denselben Rechten: die Vorlage gibt es nicht
    login(grace.user.email, DEFAULT_PASSWORD)
    goto(f"{basis}/papers/")
    expect(page.get_by_text("Haushaltsvorlage").first).to_be_visible()
    expect(page.get_by_text(TITEL)).to_have_count(0)

    # Niemand kommt mehr heran: Die Administration nimmt eine Person auf und sieht den Titel dabei nicht
    SessionConfidentialAccess.objects.filter(paper=vorlage).delete()
    login(hedy.user.email, DEFAULT_PASSWORD)
    goto(f"{basis}/settings/")
    page.get_by_role("link", name="Datenschutz und Zugänge").first.click()
    page.get_by_role("link", name="Vertrauliches").first.click()
    expect(page.get_by_test_id("vertrauliches-verwaist")).to_be_visible()
    expect(page.get_by_text(TITEL)).to_have_count(0)
    _bilder(page, screenshot, dark_mode, axe, "vertraulich-uebersicht")
    # Erst danach öffnen: Der Wechsel zwischen hell und dunkel lädt die Seite neu
    page.get_by_role("button", name=re.compile("^Person aufnehmen")).click()
    screenshot("vertraulich-uebersicht-offen")
    page.get_by_role("combobox", name=re.compile("^Person")).select_option(label="Grace Hopper")
    page.get_by_label("Grund").fill("Vertretung im Liegenschaftsamt")
    page.get_by_role("button", name="Aufnehmen", exact=True).click()
    expect(page.get_by_test_id("vertrauliches").get_by_text("Grace Hopper").first).to_be_visible()
    assert SessionConfidentialAccess.objects.filter(paper=vorlage, session_user=grace).exists()

    login(grace.user.email, DEFAULT_PASSWORD)
    goto(f"{basis}/papers/{vorlage.pk}/")
    expect(page.get_by_role("heading", name=re.compile(TITEL)).first).to_be_visible()
    problems.assert_clean("Vertrauliches")
