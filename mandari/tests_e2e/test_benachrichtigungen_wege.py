# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Benachrichtigungen einstellen und in der Glocke öffnen, im Browser (Issue #1987).

- Einstellungen: Das Kästchen eines Bereichs setzt alle seine Arten und zeigt ihren Stand, gesperrte Wege behalten ihre
  Wahl, Speichern übernimmt genau das Angezeigte.
- Glocke: Ein Klick öffnet das Ziel und meldet die Benachrichtigung als gelesen; ohne Ziel bleibt die Seite stehen. Der
  Hinweis auf Push erscheint, bis ihn die Person wegklickt.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest

from apps.work.notifications.models import Notification, NotificationPreference
from apps.work.notifications.services import NotificationHub
from tests_e2e.conftest import ADMIN_PASSWORD, BrowserProblems, wait_for_bundle, wait_for_component

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def vorsitz(admin: Any) -> Any:
    admin.organization.work_new_design = True
    admin.organization.save(update_fields=["work_new_design"])
    return admin


@pytest.fixture
def basis(page: Any, live_server: Any, vorsitz: Any) -> Iterator[str]:
    page.goto(f"{live_server.url}/accounts/login/")
    wait_for_bundle(page)
    page.fill("input[name=email]", vorsitz.user.email)
    page.fill("input[name=password]", ADMIN_PASSWORD)
    page.click("button[type=submit]")
    page.wait_for_load_state("networkidle")
    yield f"{live_server.url}/work/{vorsitz.organization.slug}"


def test_wege_einstellen(page: Any, basis: str, vorsitz: Any, axe: Any, problems: BrowserProblems) -> None:
    page.goto(f"{basis}/profile/notifications/")
    wait_for_bundle(page)
    wait_for_component(page, "benachrichtigungsWege")
    aufgaben = page.locator('[data-bereich="tasks"]')
    alle_email = aufgaben.get_by_role("checkbox", name="Aufgaben: alles per E-Mail")
    expect(alle_email).to_be_checked()
    zugewiesen = aufgaben.get_by_role("checkbox", name="Aufgabe zugewiesen per E-Mail")
    expect(zugewiesen).to_be_hidden()
    aufgaben.get_by_role("button", name="Aufgaben").click()
    expect(zugewiesen).to_be_visible()
    assert not axe().failing, axe().describe()

    # Eine Art abwählen: Der Bereich steht dazwischen; sein Kästchen setzt dann alle
    zugewiesen.uncheck()
    assert alle_email.evaluate("feld => feld.indeterminate") is True
    alle_email.click()
    expect(zugewiesen).to_be_checked()
    zugewiesen.uncheck()

    # Ohne „In mandari“ gibt es für diese Art auch keine E-Mail
    aufgaben.get_by_role("checkbox", name="Aufgabe fällig in mandari").uncheck()
    expect(aufgaben.get_by_role("checkbox", name="Aufgabe fällig per E-Mail")).to_be_disabled()

    # Keine E-Mails sperrt die Spalte; zurückgenommen steht wieder die Wahl von eben
    wahl = page.get_by_label("E-Mails an")
    wahl.select_option("never")
    expect(alle_email).to_be_disabled()
    wahl.select_option("daily")
    expect(alle_email).to_be_enabled()
    expect(zugewiesen).not_to_be_checked()

    expect(page.get_by_label("Von", exact=True)).to_be_hidden()
    page.get_by_role("checkbox", name="Ruhezeit").check()
    page.get_by_label("Von", exact=True).fill("21:30")
    with page.expect_navigation():
        page.get_by_role("button", name="Speichern").click()
    prefs = NotificationPreference.objects.get(membership=vorsitz)
    assert (prefs.email_enabled, prefs.email_digest) == (True, "daily")
    assert prefs.quiet_hours_enabled and f"{prefs.quiet_hours_start:%H:%M}" == "21:30"
    assert prefs.gewaehlt("task_assigned", "email") is False and prefs.gewaehlt("task_comment", "email") is True
    assert prefs.gewaehlt("task_due_soon", "in_app") is False and prefs.gewaehlt("task_due_soon", "email") is True

    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    problems.assert_clean("Benachrichtigungen einstellen")


def test_push_ausgeschaltet_und_eigener_mailweg(
    page: Any, basis: str, vorsitz: Any, axe: Any, problems: BrowserProblems
) -> None:
    NotificationPreference.objects.update_or_create(membership=vorsitz, defaults={"push_enabled": False})
    page.goto(f"{basis}/profile/notifications/")
    wait_for_bundle(page)
    wait_for_component(page, "benachrichtigungsWege")
    alle_push = page.get_by_role("checkbox", name="Aufgaben: alles als Push")
    expect(alle_push).to_be_disabled()
    assert not axe().failing, axe().describe()
    page.get_by_role("checkbox", name="Push für").check()
    expect(alle_push).to_be_enabled()

    # Der Hinweis auf eine ausstehende Freigabe kommt auch ohne „In mandari“ per E-Mail und bleibt abwählbar
    page.get_by_role("button", name="Interne Sitzungen").click()
    page.get_by_role("checkbox", name="Einladungsfreigabe erforderlich in mandari").uncheck()
    freigabe = page.get_by_role("checkbox", name="Einladungsfreigabe erforderlich per E-Mail")
    expect(freigabe).to_be_enabled()
    freigabe.uncheck()
    with page.expect_navigation():
        page.get_by_role("button", name="Speichern").click()
    prefs = NotificationPreference.objects.get(membership=vorsitz)
    assert prefs.push_enabled is True and prefs.gewaehlt("faction_inv_release", "email") is False
    expect(page.get_by_role("checkbox", name="Push für")).to_have_count(0)
    problems.assert_clean("Push einschalten")


def test_glocke_meldet_als_gelesen(page: Any, basis: str, vorsitz: Any, axe: Any, problems: BrowserProblems) -> None:
    ziel = f"/work/{vorsitz.organization.slug}/team/"
    mit_ziel = Notification.objects.create(
        recipient=vorsitz, notification_type="member_joined", title="Neues Mitglied", message="Mira", link=ziel
    )
    ohne_ziel = Notification.objects.create(
        recipient=vorsitz, notification_type="system_message", title="Wartung am Sonntag", message="Ab 6 Uhr."
    )
    # Die Seite nach der Anmeldung hat die Zahl schon abgerufen (30 Sekunden im Cache); NotificationHub.send verwürfe sie
    NotificationHub.invalidate_count_cache(vorsitz)  # type: ignore[no-untyped-call]
    page.goto(f"{basis}/tasks/")
    wait_for_bundle(page)
    glocke = page.get_by_role("button", name="Benachrichtigungen, 2 ungelesen")
    glocke.click()
    liste = page.get_by_role("region", name="Benachrichtigungen", exact=True)
    expect(liste.get_by_role("link", name="Neues Mitglied")).to_be_visible()
    assert not axe().failing, axe().describe()

    # Ohne Ziel: Die Seite bleibt, der Eintrag gilt als gelesen
    liste.get_by_role("button", name="Wartung am Sonntag").click()
    expect(page.get_by_role("button", name="Benachrichtigungen, 1 ungelesen")).to_be_visible()
    ohne_ziel.refresh_from_db()
    assert ohne_ziel.is_read

    # Die Meldung überlebt den Seitenwechsel (keepalive), ihre Antwort meldet der Browser danach nicht mehr: Es zählt,
    # was gespeichert ist
    with page.expect_request(lambda r: r.url.endswith(f"/{mit_ziel.pk}/mark-read/")):
        liste.get_by_role("link", name="Neues Mitglied").click()
    page.wait_for_url(f"**{ziel}")
    frist = time.monotonic() + 10
    while not mit_ziel.is_read and time.monotonic() < frist:
        page.wait_for_timeout(100)
        mit_ziel.refresh_from_db()
    assert mit_ziel.is_read
    problems.assert_clean("Glocke")


def test_hinweis_auf_push_wegklicken(page: Any, basis: str, problems: BrowserProblems) -> None:
    # Den Browser hat noch niemand gefragt; ohne Fenster meldet er sonst „abgelehnt“
    page.add_init_script("Object.defineProperty(Notification, 'permission', { get: () => 'default' })")
    page.goto(f"{basis}/tasks/")
    wait_for_bundle(page)
    page.get_by_role("button", name="Benachrichtigungen", exact=True).click()
    hinweis = page.get_by_test_id("push-hinweis")
    expect(hinweis.get_by_role("link", name="Push einrichten")).to_be_visible()
    hinweis.get_by_role("button", name="Hinweis auf Push ausblenden").click()
    expect(hinweis).to_be_hidden()
    page.reload()
    wait_for_bundle(page)
    page.get_by_role("button", name="Benachrichtigungen", exact=True).click()
    expect(page.get_by_role("link", name="Alle anzeigen")).to_be_visible()
    expect(hinweis).to_be_hidden()
    problems.assert_clean("Hinweis auf Push")
