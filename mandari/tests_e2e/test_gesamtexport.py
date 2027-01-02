# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gesamtexport im Browser (Issue #1795): anstoßen, Stand, herunterladen und löschen, in Work und in Session. Aufgaben
laufen in den Tests sofort; den Stand „läuft“ zeigt ein Auftrag, den die Tests selbst anlegen.
"""

from __future__ import annotations

import re
import zipfile
from typing import Any

import pytest
from django.utils import timezone

from apps.session.models import SessionGesamtexport, SessionRole
from apps.tenants.models import Membership
from apps.work.organization.models import Gesamtexport
from hub.export import openpgp
from tests_e2e.conftest import BrowserProblems

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect

pytestmark = pytest.mark.django_db(transaction=True)

HANDY = {"width": 390, "height": 844}
RECHNER = {"width": 1440, "height": 900}


@pytest.fixture(autouse=True)
def _ablage(settings: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    settings.MEDIA_ROOT = str(tmp_path)
    # Die Seite bietet OpenPGP nur an, wenn GnuPG da ist; auf den Bildern soll es überall stehen
    monkeypatch.setattr(openpgp, "verfuegbar", lambda: True)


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
    breite = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    assert breite <= 0, f"{name}: Seite läuft auf dem Handy über den Rand"
    page.set_viewport_size(RECHNER)


def _ablauf(page: Any, goto: Any, pfad: str, bilder: Any) -> None:
    """Anstoßen, herunterladen, löschen."""
    goto(pfad)
    expect(page.get_by_role("heading", name="Gesamtexport", level=1)).to_be_visible()
    expect(page.get_by_role("navigation", name="Einstellungen").first).to_be_visible()
    bilder("leer")
    page.get_by_text("Zusätzlich mit OpenPGP verschlüsseln").click()
    expect(page.get_by_label("Öffentlicher Schlüssel")).to_be_visible()
    page.get_by_role("button", name="Export erstellen").click()

    laden = page.get_by_role("link", name="Herunterladen")
    expect(laden).to_be_visible()
    page.get_by_text("Inhalt und Prüfsumme").click()
    bilder("fertig")
    with page.expect_download() as abruf:
        laden.click()
    datei = abruf.value
    assert re.fullmatch(r"mandari-export-[a-z0-9-]+-\d{4}-\d\d-\d\d\.zip", datei.suggested_filename)
    with zipfile.ZipFile(datei.path()) as archiv:
        assert archiv.testzip() is None
        assert any(name.endswith("/LIESMICH.html") for name in archiv.namelist())

    page.get_by_role("button", name=re.compile("Paket vom .* löschen")).click()
    expect(page.get_by_text("Paket gelöscht")).to_be_visible()
    expect(laden).to_have_count(0)


def test_work(
    page: Any,
    goto: Any,
    login: Any,
    org: Any,
    member_user: tuple[Any, str],
    problems: BrowserProblems,
    screenshot: Any,
    axe: Any,
    dark_mode: Any,
) -> None:
    mitglied, passwort = member_user
    Membership.objects.filter(pk=mitglied.pk).update(is_sworn_in=True)
    mitglied.roles.filter(organization=org).update(is_admin=True)
    page.set_viewport_size(RECHNER)
    login(mitglied.user.email, passwort)
    pfad = f"/work/{org.slug}/organization/gesamtexport/"

    def bilder(name: str) -> None:
        _bilder(page, screenshot, dark_mode, axe, f"gesamtexport-work-{name}")

    _ablauf(page, goto, pfad, bilder)

    lauf = Gesamtexport.objects.create(
        organization=org, status="processing", started_at=timezone.now(), progress=40, requested_by_name="Ada Lovelace"
    )
    goto(pfad)
    expect(page.get_by_text("40 Prozent sind fertig")).to_be_visible()
    expect(page.get_by_role("button", name="Export erstellen")).to_have_count(0)
    bilder("laeuft")
    lauf.delete()
    problems.assert_clean("Gesamtexport in Work")


def test_session(
    page: Any,
    goto: Any,
    login: Any,
    session_user: tuple[Any, str],
    problems: BrowserProblems,
    screenshot: Any,
    axe: Any,
    dark_mode: Any,
) -> None:
    zugang, passwort = session_user
    zugang.roles.add(SessionRole.objects.create(tenant=zugang.tenant, name="Leitung", is_admin=True))
    page.set_viewport_size(RECHNER)
    login(zugang.user.email, passwort)

    def bilder(name: str) -> None:
        _bilder(page, screenshot, dark_mode, axe, f"gesamtexport-session-{name}")

    _ablauf(page, goto, f"/session/{zugang.tenant.slug}/settings/gesamtexport/", bilder)
    assert SessionGesamtexport.objects.get().downloads == 1
    problems.assert_clean("Gesamtexport in Session")
