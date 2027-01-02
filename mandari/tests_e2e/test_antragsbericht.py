# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Berichte › Anträge und Anfragen im Browser (Issue #1769): Säulen, Aufschlüsselung und Filter in hell, dunkel und mobil.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from django.utils import timezone

from apps.common.tests.factories import DEFAULT_PASSWORD
from apps.session.models import (
    SessionApplication,
    SessionApplicationProgress,
    SessionOrganization,
    SessionTenant,
)
from tests_e2e.conftest import BrowserProblems

from .test_vertraulich import RECHNER, _bilder, _konto

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect

pytestmark = pytest.mark.django_db(transaction=True)

#: Eingänge je Monat (Anfragen, Anträge) und Tage bis zur Antwort
MONATE = [(3, 2), (5, 1), (4, 4), (6, 2), (8, 3), (4, 1), (1, 1), (2, 0), (7, 4), (6, 5), (9, 3), (5, 2)]


def _bestand(tenant: SessionTenant, jahr: int) -> None:
    dezernat = SessionOrganization.objects.create(tenant=tenant, name="Dezernat IV", organization_type="department")
    aemter = [
        SessionOrganization.objects.create(tenant=tenant, name=name, organization_type="department", parent=ueber)
        for name, ueber in (("Tiefbauamt", dezernat), ("Stadtplanungsamt", dezernat), ("Ordnungsamt", None))
    ]
    kasse = SessionOrganization.objects.create(tenant=tenant, name="Kämmerei", organization_type="department")
    ortsrat = SessionOrganization.objects.create(tenant=tenant, name="Ortsrat Nord", organization_type="local_council")
    nummer = 0
    for monat, (anfragen, antraege) in enumerate(MONATE, start=1):
        for art in ["inquiry"] * anfragen + ["motion"] * antraege:
            nummer += 1
            eingang = timezone.make_aware(datetime(jahr, monat, 3 + nummer % 20, 10))
            tage = 9 + (nummer * 7) % 60
            offen = monat > 10 and nummer % 3 == 0
            amt = kasse if nummer % 40 == 0 else aemter[nummer % 3]
            neu = SessionApplication.objects.create(
                tenant=tenant,
                title=f"Anfrage {nummer}",
                application_type=art,
                submitter_name="Ortsrat Nord",
                submitter_email="ortsrat@example.org",
                origin_organization=ortsrat,
                lead_department=amt,
            )
            SessionApplication.objects.filter(pk=neu.pk).update(
                submitted_at=eingang,
                status="in_review" if offen else "answered",
                completed_on=None if offen else (eingang + timedelta(days=tage)).date(),
                response_due=(eingang + timedelta(days=42)).date(),
            )
            if nummer % 8 == 0:
                meldung = SessionApplicationProgress.objects.create(
                    application=neu, waiting_reason=("legal", "budget", "external")[nummer // 8 % 3]
                )
                SessionApplicationProgress.objects.filter(pk=meldung.pk).update(
                    created_at=eingang, ended_at=eingang + timedelta(days=tage)
                )


def test_bericht_zu_antraegen(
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
    jahr = timezone.localdate().year - 1
    _bestand(tenant, jahr)
    konto = _konto(tenant, "Hedy", "Lamarr", "view_meetings", "view_applications")
    page.set_viewport_size(RECHNER)
    login(konto.user.email, DEFAULT_PASSWORD)

    goto(f"/session/{tenant.slug}/reports/")
    page.get_by_role("link", name="Anträge und Anfragen").click()
    page.get_by_label("Jahr", exact=True).select_option(str(jahr))
    page.get_by_role("button", name="Anzeigen").click()
    expect(page.get_by_test_id("bericht-eingaenge")).to_contain_text(f"{sum(map(sum, MONATE))} in {jahr}")
    gliederung = page.get_by_test_id("bericht-gliederung")
    expect(gliederung.get_by_role("rowheader", name="Tiefbauamt")).to_be_visible()
    expect(gliederung.get_by_role("rowheader", name="Ämter mit weniger als 5 Vorgängen (1)")).to_be_visible()
    _bilder(page, screenshot, dark_mode, axe, "bericht-antraege")

    # Aufschlüsselung und Filter behalten einander
    expect(gliederung.get_by_role("link", name="Amt", exact=True)).to_have_attribute("aria-current", "true")
    gliederung.get_by_role("link", name="Dezernat", exact=True).click()
    expect(page.get_by_test_id("bericht-gliederung").get_by_role("rowheader", name="Dezernat IV")).to_be_visible()
    page.get_by_label("Art", exact=True).select_option("motion")
    page.get_by_role("button", name="Anzeigen").click()
    expect(page.get_by_test_id("bericht-eingaenge")).to_contain_text(f"{sum(m for _, m in MONATE)} in {jahr}")
    expect(page.get_by_test_id("bericht-gliederung").get_by_role("rowheader", name="Dezernat IV")).to_be_visible()
    problems.assert_clean("Bericht zu Anträgen")
