# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mandatsrechte im Browser (Issue #761): Regeln und Ausnahme in den Einstellungen, Rechte auf der Seite der Person,
Einsicht ohne Mandat zuweisen und aufheben.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from apps.common.tests.factories import DEFAULT_PASSWORD
from apps.session.models import (
    SessionBody,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPerson,
    SessionStateProfile,
    SessionTenant,
)
from tests_e2e.conftest import BrowserProblems

from .test_vertraulich import RECHNER, _bilder, _konto

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect

pytestmark = pytest.mark.django_db(transaction=True)

LEITUNG = (
    "view_meetings",
    "view_papers",
    "view_non_public_meetings",
    "view_non_public_papers",
    "manage_settings",
    "manage_users",
    "manage_organizations",
)


def test_mandatsrechte_festlegen_und_einsicht_zuweisen(
    page: Any,
    goto: Any,
    login: Any,
    session_user: tuple[Any, str],
    problems: BrowserProblems,
    screenshot: Any,
    axe: Any,
    dark_mode: Any,
) -> None:
    tenant: SessionTenant = session_user[0].tenant
    profil, _ = SessionStateProfile.objects.get_or_create(
        code="NI", defaults={"name": "Niedersachsen", "as_of": timezone.localdate()}
    )
    SessionTenant.objects.filter(pk=tenant.pk).update(state_profile=profil)
    rat = SessionOrganization.objects.create(tenant=tenant, name="Rat", organization_type="council")
    bau = SessionOrganization.objects.create(tenant=tenant, name="Bauausschuss", organization_type="committee")
    SessionOrganization.objects.create(tenant=tenant, name="Ortsrat Hafen", organization_type="local_council")
    mitglied = SessionPerson.objects.create(tenant=tenant, given_name="Emmy", family_name="Noether")
    for gremium, rolle in ((rat, "member"), (bau, "chair")):
        SessionOrganizationMembership.objects.create(
            organization=gremium, person=mitglied, role=rolle, start_date=timezone.localdate() - timedelta(days=90)
        )
    leitung = _konto(tenant, "Hedy", "Lamarr", *LEITUNG)
    page.set_viewport_size(RECHNER)
    login(leitung.user.email, DEFAULT_PASSWORD)

    # Regeln: Die leere Auswahl nennt die Vorgabe des Landes
    goto(f"/session/{tenant.slug}/settings/")
    page.get_by_role("link", name="Benutzer und Rechte").first.click()
    page.get_by_role("link", name="Mandatsrechte").first.click()
    ausschuesse = page.get_by_label("Ausschüsse und Hauptausschuss")
    expect(ausschuesse.locator("option:checked")).to_have_text("Vorgabe (Tagesordnung und Unterlagen)")
    _bilder(page, screenshot, dark_mode, axe, "mandatsrechte")
    ausschuesse.select_option(label="Nur Ladung und Tagesordnung")
    page.get_by_label("Nach einer Vertretung (Tage)").fill("7")
    page.get_by_text("Für einzelne Gremien etwas anderes festlegen").click()
    page.get_by_label("Ortsrat Hafen").select_option(label="Tagesordnung und Unterlagen")
    page.get_by_role("button", name="Speichern", exact=True).click()
    expect(page.get_by_text("Mandatsrechte gespeichert.").first).to_be_visible()
    expect(page.get_by_label("Ortsrat Hafen")).to_be_visible()
    screenshot("mandatsrechte-ausnahme")
    body = SessionBody.objects.get(tenant=tenant, is_default=True)
    assert (body.mandate_committees, body.mandate_substitute_days) == ("agenda", 7)

    # Seite der Person: was aus der Besetzung folgt, dann Einsicht dazu
    goto(f"/session/{tenant.slug}/persons/{mitglied.pk}/")
    rechte = page.get_by_test_id("person-mandatsrechte")
    expect(rechte.get_by_text("Niederschrift unterzeichnen")).to_be_visible()
    rechte.get_by_role("link", name="Einsicht zuweisen").click()
    _bilder(page, screenshot, dark_mode, axe, "einsicht-zuweisen")
    page.get_by_role("checkbox", name="Bauausschuss").check()
    heute = timezone.localdate()
    page.get_by_label("Bis").fill((heute + timedelta(days=60)).isoformat())
    page.get_by_label("Zur Verschwiegenheit verpflichtet am").fill(heute.isoformat())
    page.get_by_label("Nachweis").fill("Niederschrift vom 02.12.")
    page.get_by_role("button", name="Einsicht zuweisen").click()
    einsicht = page.get_by_test_id("zugewiesene-einsicht")
    expect(einsicht.get_by_text("Niederschrift vom 02.12.")).to_be_visible()
    _bilder(page, screenshot, dark_mode, axe, "person-mandatsrechte")
    einsicht.get_by_role("button", name="Aufheben").click()
    expect(page.get_by_text("Die Einsicht ist aufgehoben.").first).to_be_visible()
    expect(page.get_by_test_id("zugewiesene-einsicht")).to_have_count(0)
    problems.assert_clean("Mandatsrechte")
