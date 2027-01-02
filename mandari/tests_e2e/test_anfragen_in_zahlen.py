# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anfragen in Zahlen im Browser (Issue #1769): die Seite aus den Ratsdaten und die der Verwaltung, die sie in den
Einstellungen veröffentlicht; hell, dunkel und mobil.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.common.tests.factories import DEFAULT_PASSWORD
from apps.session.models import SessionTenant
from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlFile,
    OParlMeeting,
    OParlOrganization,
    OParlPaper,
    OParlSource,
)
from tests_e2e.conftest import BrowserProblems

from .test_antragsbericht import MONATE, _bestand
from .test_vertraulich import RECHNER, _bilder, _konto

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect

pytestmark = pytest.mark.django_db(transaction=True)

RIS = "https://ris.anfragen.e2e.example/oparl"
GREMIEN = ("Bezirksvertretung Innenstadt-West", "Bezirksvertretung Nord", "Ausschuss für Mobilität", "Rat")


@pytest.fixture(autouse=True)
def _ohne_zwischenspeicher() -> Any:
    cache.clear()
    yield
    cache.clear()


def _kommune() -> OParlBody:
    source = OParlSource.objects.create(url=f"{RIS}/system", name="E2E-Anfragen-RIS")
    return OParlBody.objects.create(
        external_id=f"{RIS}/body/1", source=source, name="Beispielstadt", slug="e2e-anfragen", is_listed=True
    )


def _anfragen(body: OParlBody, jahr: int) -> int:
    """Anfragen über das Jahr, in vier Gremien, davon eines zu klein für eine eigene Zeile; jede fünfte ohne Antwort."""
    sitzungen = []
    for nummer, name in enumerate(GREMIEN):
        gremium = OParlOrganization.objects.create(external_id=f"{RIS}/organization/{nummer}", body=body, name=name)
        sitzung = OParlMeeting.objects.create(
            external_id=f"{RIS}/meeting/{nummer}",
            body=body,
            name=name,
            start=timezone.make_aware(datetime(jahr, 12, 15, 17)),
        )
        sitzung.organizations.add(gremium)
        sitzungen.append(sitzung)
    nummer = 0
    for monat, (anzahl, weitere) in enumerate(MONATE, start=1):
        for _ in range(anzahl + weitere):
            nummer += 1
            eingang = date(jahr, monat, 1 + nummer % 20)
            paper = OParlPaper.objects.create(
                external_id=f"{RIS}/paper/{uuid.uuid4()}",
                body=body,
                name=f"Radweg am Fluss, Abschnitt {nummer}",
                paper_type="Anfrage",
                date=eingang,
            )
            sitzung = sitzungen[3 if nummer % 25 == 0 else nummer % 3]
            punkt = OParlAgendaItem.objects.create(
                external_id=f"{RIS}/agenda/{nummer}", meeting=sitzung, number=str(nummer), order=nummer, public=True
            )
            OParlConsultation.objects.create(
                external_id=f"{RIS}/consultation/{nummer}",
                body=body,
                paper=paper,
                paper_external_id=paper.external_id,
                meeting_external_id=sitzung.external_id,
                agenda_item_external_id=punkt.external_id,
            )
            if nummer % 5:
                antwort = eingang + timedelta(days=9 + (nummer * 7) % 60)
                OParlFile.objects.create(
                    external_id=f"{RIS}/file/{nummer}",
                    body=body,
                    paper=paper,
                    name="Antwort der Verwaltung",
                    file_date=timezone.make_aware(datetime(antwort.year, antwort.month, antwort.day, 9)),
                )
    return nummer


def test_anfragen_aus_den_ratsdaten(
    page: Any, goto: Any, problems: BrowserProblems, screenshot: Any, axe: Any, dark_mode: Any
) -> None:
    body = _kommune()
    jahr = timezone.localdate().year - 1
    anzahl = _anfragen(body, jahr)
    page.set_viewport_size(RECHNER)

    goto(f"/insight/k/{body.slug}/anfragen/?jahr={jahr}")

    expect(page.get_by_role("heading", level=1)).to_contain_text("Anfragen an die Verwaltung")
    expect(page.get_by_test_id("anfragen-eingaenge")).to_contain_text(f"Eingänge {jahr}: {anzahl}")
    tabelle = page.get_by_test_id("anfragen-tabelle")
    expect(tabelle.get_by_role("rowheader", name="Ausschuss für Mobilität")).to_be_visible()
    expect(tabelle.get_by_role("rowheader", name="Gremien mit weniger als 5 Anfragen (1)")).to_be_visible()
    expect(page.get_by_test_id("anfragen-dauer")).to_contain_text("Übliche Dauer")
    _bilder(page, screenshot, dark_mode, axe, "anfragen-in-zahlen")

    # Von der Liste der Vorgänge führt ein Verweis hierher, sobald der Zeitplan gerechnet hat (hier die Seite selbst)
    page.get_by_role("link", name="Vorgänge", exact=True).last.click()
    page.get_by_test_id("anfragen-in-zahlen").click()
    expect(page.get_by_role("heading", level=1)).to_contain_text("Anfragen an die Verwaltung")
    problems.assert_clean("Anfragen in Zahlen")


def test_verwaltung_veroeffentlicht_ihre_zahlen(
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
    body = _kommune()
    jahr = timezone.localdate().year - 1
    _bestand(tenant, jahr)
    tenant.oparl_body, tenant.insight_publish = body, True
    tenant.save()
    konto = _konto(tenant, "Hedy", "Lamarr", "manage_settings")
    page.set_viewport_size(RECHNER)
    login(konto.user.email, DEFAULT_PASSWORD)

    goto(f"/session/{tenant.slug}/settings/antwortfristen/")
    zahlen = page.get_by_test_id("antragszahlen-portal")
    zahlen.get_by_role("button", name="Veröffentlichen").click()
    expect(zahlen.get_by_text("Die Zahlen stehen im Bürgerportal.")).to_be_visible()
    zahlen.scroll_into_view_if_needed()
    _bilder(page, screenshot, dark_mode, axe, "antragszahlen-einstellungen")

    goto(f"/insight/k/{body.slug}/anfragen/?jahr={jahr}")
    expect(page.get_by_role("heading", level=1)).to_contain_text("Anträge und Anfragen")
    expect(page.get_by_role("link", name=str(jahr), exact=True)).to_have_attribute("aria-current", "page")
    expect(page.get_by_test_id("anfragen-eingaenge")).to_contain_text(f"Eingänge {jahr}: {sum(map(sum, MONATE))}")
    expect(page.get_by_test_id("anfragen-tabelle").last).to_contain_text("Tiefbauamt")
    expect(page.get_by_test_id("anfragen-herkunft")).to_contain_text("Aus dem Sitzungsdienst der Verwaltung")
    _bilder(page, screenshot, dark_mode, axe, "anfragen-in-zahlen-verwaltung")
    problems.assert_clean("Zahlen der Verwaltung im Bürgerportal")
