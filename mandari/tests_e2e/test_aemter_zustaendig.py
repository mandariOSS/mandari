# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zuständigkeit für ein Amt im Browser (Issue #775): Einstellungen › Benutzer ordnet ein Konto einem Amt zu und löst es wieder,
die Rechte mit Geltungsbereich vergeben „Zuständig für das Amt“ befristet, und beides steht in der Benutzerliste.
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from apps.common.tests.factories import DEFAULT_PASSWORD
from apps.session.models import SessionOrganization, SessionTenant
from apps.session.rechte import aemter
from tests_e2e.conftest import BrowserProblems

from .test_vertraulich import HANDY, RECHNER, _bilder, _konto

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect

pytestmark = pytest.mark.django_db(transaction=True)


def test_zustaendig_fuer_ein_amt(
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
    tenant.scoped_permissions_enabled = True
    tenant.save(update_fields=["scoped_permissions_enabled"])
    bauamt, umwelt = (
        SessionOrganization.objects.create(tenant=tenant, name=name, organization_type="department")
        for name in ("Amt für Bauen und Verkehr", "Umweltamt")
    )
    leitung = _konto(tenant, "Hedy", "Lamarr", "view_papers", "manage_users", "manage_settings")
    kollegin = _konto(tenant, "Emmy", "Noether", "view_papers")
    page.set_viewport_size(RECHNER)
    login(leitung.user.email, DEFAULT_PASSWORD)

    # Einfach zuordnen, gleich in der Benutzerliste
    benutzer = f"/session/{tenant.slug}/settings/users/"
    goto(benutzer)
    aufklappen = page.get_by_role("button", name=re.compile(f"Rollen und Ämter.*{kollegin.user.email}"))
    aufklappen.click()
    zuordnung = page.get_by_role("group", name=f"Ämter von {kollegin.user.email}")
    expect(zuordnung.get_by_text("Keinem Amt zugeordnet")).to_be_visible()
    zuordnung.get_by_label(f"Amt für {kollegin.user.email}").select_option(label=bauamt.name)
    zuordnung.get_by_role("button", name="Zuordnen").click()
    expect(
        page.get_by_role("listitem").filter(has_text=kollegin.user.email).get_by_text(bauamt.name).first
    ).to_be_visible()

    # Befristet zuständig über die Rechte mit Geltungsbereich
    ende = timezone.localdate() + timedelta(days=30)
    goto(f"{benutzer}{kollegin.pk}/zuweisungen/")
    _bilder(page, screenshot, dark_mode, axe, "amt-zuweisen")
    page.locator("#zuweisen-rolle").select_option(label="Rolle Noether")
    page.locator("#zuweisen-bereich").select_option(label=umwelt.name)
    page.get_by_label("Gültig bis").fill(ende.isoformat())
    page.get_by_label("Zuständig für das Amt").check()
    page.get_by_label("Anlass").fill("Vertretung")
    page.get_by_role("button", name="Zuweisen").click()
    expect(page.get_by_text(f"{umwelt.name}, zuständig")).to_be_visible()
    assert set(aemter.eigene_aemter(kollegin)) == {bauamt.pk, umwelt.pk}

    # Beides in der Liste; die einfache Zuordnung lässt sich dort lösen
    goto(benutzer)
    aufklappen.click()
    expect(zuordnung.get_by_text(f"bis {ende:%d.%m.%Y}")).to_be_visible()
    screenshot("benutzer-aemter")
    page.set_viewport_size(HANDY)
    screenshot("benutzer-aemter-mobil")
    page.set_viewport_size(RECHNER)
    befunde = axe()
    assert not befunde.failing, befunde.describe()
    zuordnung.get_by_role("button", name=f"Zuordnung von {kollegin.user.email} zu {bauamt.name} entfernen").click()
    expect(
        page.get_by_role("listitem").filter(has_text=kollegin.user.email).get_by_text(umwelt.name).first
    ).to_be_visible()
    assert aemter.eigene_aemter(kollegin) == [umwelt.pk]
    problems.assert_clean("Benutzer und Ämter")
