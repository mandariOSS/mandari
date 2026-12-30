# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mandatskonten im Browser (Issue #1899): Sammeleinladung in den Einstellungen und der ganze Weg der eingeladenen Person,
vom Link in der Mail über Konto und zweiten Faktor bis zur Verknüpfung.
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

import pytest
from django.core import mail
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.test_login_2fa import current_code
from apps.session.models import (
    SessionMandateInvitation,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPerson,
    SessionRole,
)
from tests_e2e.conftest import BrowserProblems

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect

pytestmark = pytest.mark.django_db(transaction=True)

HANDY = {"width": 390, "height": 844}
RECHNER = {"width": 1440, "height": 900}
PASSWORT = "Sehr-Langes-Passwort-2026!"


def _mandat(tenant: Any, vorname: str, nachname: str, email: str = "", **felder: Any) -> SessionPerson:
    person = SessionPerson.objects.create(
        tenant=tenant, given_name=vorname, family_name=nachname, email=email, **felder
    )
    rat, _neu = SessionOrganization.objects.get_or_create(tenant=tenant, name="Rat")
    SessionOrganizationMembership.objects.create(
        organization=rat, person=person, role="member", start_date=timezone.localdate() - timedelta(days=30)
    )
    return person


@pytest.fixture
def verwaltung(session_user: Any) -> tuple[Any, str]:
    zugang, passwort = session_user
    zugang.roles.add(
        SessionRole.objects.create(
            tenant=zugang.tenant,
            name="Sitzungsdienst",
            can_manage_users=True,
            can_manage_organizations=True,
            can_view_non_public_meetings=True,
            can_view_non_public_papers=True,
        )
    )
    return zugang, passwort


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


def test_sammeleinladung(
    page: Any,
    goto: Any,
    login: Any,
    verwaltung: tuple[Any, str],
    problems: BrowserProblems,
    screenshot: Any,
    axe: Any,
    dark_mode: Any,
) -> None:
    zugang, passwort = verwaltung
    tenant = zugang.tenant
    ada = _mandat(tenant, "Ada", "Lovelace", "ada@rat.example.org", title="Dr.")
    grace = _mandat(tenant, "Grace", "Hopper", "grace@rat.example.org")
    _mandat(tenant, "Konrad", "Zuse", "konrad@rat.example.org")
    _mandat(tenant, "Ohne", "Adresse")
    fertig = _mandat(tenant, "Hedy", "Lamarr", "hedy@rat.example.org")
    konto = User.objects.create_user(email="hedy@rat.example.org", password=PASSWORT)
    SessionPerson.objects.filter(pk=fertig.pk).update(account=konto, account_linked_at=timezone.now())

    page.set_viewport_size(RECHNER)
    login(zugang.user.email, passwort)
    goto(f"/session/{tenant.slug}/persons/")
    page.get_by_role("link", name="Mandatskonten").click()
    expect(page.get_by_role("heading", name="Mandatskonten", level=1)).to_be_visible()
    _bilder(page, screenshot, dark_mode, "mandatskonten")
    _sauber(axe)

    # Alle sind angekreuzt; eine Person bleibt außen vor
    page.get_by_role("checkbox", name=re.compile("Zuse")).uncheck()
    page.get_by_role("button", name="Ausgewählte einladen").click()
    expect(page.get_by_text("2 Einladungen sind versendet.").first).to_be_visible()
    assert {e.person_id for e in SessionMandateInvitation.objects.all()} == {ada.pk, grace.pk}
    _bilder(page, screenshot, dark_mode, "mandatskonten-eingeladen")
    _sauber(axe)

    # Zurückziehen für eine Person, dann auf ihrer Seite wieder einladen
    page.get_by_role("button", name=re.compile("Zurückziehen.*Grace Hopper")).click()
    expect(page.get_by_text("Die Einladung ist zurückgezogen.").first).to_be_visible()
    goto(f"/session/{tenant.slug}/persons/{grace.pk}/")
    _bilder(page, screenshot, dark_mode, "mandatskonto-person")
    _sauber(axe)
    page.get_by_role("button", name=re.compile("Einladen.*Grace Hopper")).click()
    expect(page.get_by_text("Die Einladung ist versendet.").first).to_be_visible()
    assert page.url.endswith(f"/persons/{grace.pk}/")
    problems.assert_clean("Mandatskonten")


def test_vom_link_bis_zur_verknuepfung(
    page: Any,
    goto: Any,
    verwaltung: tuple[Any, str],
    settings: Any,
    problems: BrowserProblems,
    screenshot: Any,
    axe: Any,
    dark_mode: Any,
) -> None:
    from apps.session.services import mandatskonten

    settings.TWO_FACTOR_ENFORCEMENT = True
    zugang, _passwort = verwaltung
    ada = _mandat(zugang.tenant, "Ada", "Lovelace", "ada@rat.example.org", title="Dr.")
    assert mandatskonten.versenden(mandatskonten.ausstellen(ada, zugang, None))
    treffer = re.search(r"https?://\S+?(/session/invite/mandat/(?!hilfe)[^/\s]+/)", str(mail.outbox[-1].body))
    assert treffer is not None

    page.set_viewport_size(RECHNER)
    goto(treffer[1])
    expect(page.get_by_role("heading", name="Konto für Ihr Mandat")).to_be_visible()
    _bilder(page, screenshot, dark_mode, "mandat-konto")
    _sauber(axe)
    page.locator("input[name=password]").fill(PASSWORT)
    page.locator("input[name=password_confirm]").fill(PASSWORT)
    page.get_by_role("button", name="Konto anlegen").click()

    expect(page.get_by_role("link", name="Zweiten Faktor einrichten")).to_be_visible()
    _bilder(page, screenshot, dark_mode, "mandat-faktor")
    _sauber(axe)
    page.get_by_role("link", name="Zweiten Faktor einrichten").click()
    page.get_by_text("Schlüssel lieber manuell eingeben").click()
    screenshot("mandat-faktor-einrichten")
    page.locator("input[name=code]").fill(current_code(page.locator("details code").inner_text().strip()))
    page.get_by_role("button", name="Einrichten").click()
    expect(page.get_by_text("Bewahre diese Backup-Codes sicher auf")).to_be_visible()
    page.get_by_role("button", name=re.compile("Codes gesichert")).click()

    # Zurück auf der Seite der Einladung, erst der Knopf verknüpft
    expect(page.get_by_role("button", name="Konto verknüpfen")).to_be_visible()
    assert urlsplit(page.url).path == treffer[1]
    expect(page.get_by_text("Zweiter Faktor eingerichtet.")).to_be_visible()
    screenshot("mandat-verknuepfen-nach-faktor")
    expect(page.get_by_role("alert")).to_have_count(0)
    ada.refresh_from_db()
    assert ada.account is None
    _bilder(page, screenshot, dark_mode, "mandat-verknuepfen")
    _sauber(axe)
    page.get_by_role("button", name="Konto verknüpfen").click()
    expect(page.get_by_test_id("mandat-fertig")).to_be_visible()
    _bilder(page, screenshot, dark_mode, "mandat-fertig")
    _sauber(axe)
    ada.refresh_from_db()
    assert ada.account is not None and ada.account.email == "ada@rat.example.org"
    problems.assert_clean("Annahme des Mandatskontos")


def test_einrichtungshilfe(page: Any, goto: Any, screenshot: Any, axe: Any, dark_mode: Any) -> None:
    page.set_viewport_size(RECHNER)
    goto("/session/invite/mandat/hilfe/")
    _bilder(page, screenshot, dark_mode, "mandat-hilfe")
    _sauber(axe)
    page.emulate_media(media="print")
    screenshot("mandat-hilfe-druck")
