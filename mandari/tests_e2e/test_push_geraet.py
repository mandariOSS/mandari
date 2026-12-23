# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Push-Mitteilungen im Browser (Issue #1987): in den Einstellungen einschalten, und der Service Worker zeigt, was der Server
für dieses Gerät verschlüsselt hat.

Den Pushdienst des Browsers gibt es im Test nicht. Das Abonnement stellt ein Skript nach, dessen Schlüssel der Test kennt:
Er entschlüsselt, was der Server verschickt, und übergibt es dem Service Worker, wie es sonst der Browser tut.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache

from apps.work.notifications.models import Notification, NotificationType, PushGeraet
from apps.work.notifications.services import NotificationHub
from apps.work.notifications.tests.push_hilfen import Browser, Pushdienst, pushdienst_statt_netz
from tests_e2e.conftest import ADMIN_PASSWORD, wait_for_bundle

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect

pytestmark = pytest.mark.django_db(transaction=True)

ABONNEMENT = """
(keys) => {
  const abo = {
    endpoint: keys.endpoint, options: {},
    toJSON: () => ({ endpoint: keys.endpoint, keys: { p256dh: keys.p256dh, auth: keys.auth } }),
    unsubscribe: async () => { window.sessionStorage.removeItem('abo'); return true },
  }
  PushManager.prototype.subscribe = async (wahl) => {
    abo.options = wahl; window.sessionStorage.setItem('abo', '1'); return abo
  }
  PushManager.prototype.getSubscription = async () => (window.sessionStorage.getItem('abo') ? abo : null)
}
"""


@pytest.fixture
def dienst(monkeypatch: pytest.MonkeyPatch) -> Pushdienst:
    return pushdienst_statt_netz(monkeypatch)


@pytest.fixture
def page(browser_type: Any, live_server: Any) -> Iterator[Any]:
    """Eigener Browser: Die Kurzfassung ohne Fenster („headless shell“) lehnt Mitteilungen immer ab."""
    browser = browser_type.launch(channel="chromium")
    context = browser.new_context(viewport={"width": 1280, "height": 900}, locale="de-DE", reduced_motion="reduce")
    context.grant_permissions(["notifications"], origin=live_server.url)
    seite = context.new_page()
    fehler: list[str] = []
    seite.on("pageerror", lambda e: fehler.append(str(e)))
    yield seite
    browser.close()
    assert fehler == []


def _mitteilungen(page: Any) -> list[dict[str, str]]:
    angezeigt: list[dict[str, str]] = page.evaluate(
        "async () => (await (await navigator.serviceWorker.ready).getNotifications())"
        ".map(({ title, body, tag, data }) => ({ title, body, tag, ziel: data.ziel }))"
    )
    return angezeigt


def _zustellen(page: Any, live_server: Any, daten: dict[str, Any]) -> None:
    """Wie der Browser: dem Service Worker eine eingegangene Mitteilung übergeben."""
    cdp = page.context.new_cdp_session(page)
    anmeldungen: list[dict[str, Any]] = []
    cdp.on("ServiceWorker.workerRegistrationUpdated", lambda e: anmeldungen.extend(e["registrations"]))
    cdp.send("ServiceWorker.enable")
    for _ in range(50):
        if anmeldungen:
            break
        page.wait_for_timeout(100)
    cdp.send(
        "ServiceWorker.deliverPushMessage",
        {
            "origin": live_server.url,
            "registrationId": anmeldungen[-1]["registrationId"],
            "data": json.dumps(daten),
        },
    )


def test_einschalten_und_mitteilung(page: Any, live_server: Any, admin: Any, dienst: Pushdienst) -> None:
    org = admin.organization
    org.work_new_design = True
    org.save(update_fields=["work_new_design"])
    geraet = Browser()
    page.add_init_script(f"({ABONNEMENT})({json.dumps(geraet.abo())})")
    page.goto(f"{live_server.url}/accounts/login/")
    wait_for_bundle(page)
    page.fill("input[name=email]", admin.user.email)
    page.fill("input[name=password]", ADMIN_PASSWORD)
    page.click("button[type=submit]")
    page.wait_for_load_state("networkidle")

    # Einschalten: Der Server kennt das Gerät und schickt eine Probe
    page.goto(f"{live_server.url}/work/{org.slug}/profile/notifications/")
    wait_for_bundle(page)
    karte = page.get_by_test_id("push-geraet")
    karte.get_by_role("button", name="Einschalten", exact=True).click()
    expect(karte.get_by_role("button", name="Ausschalten")).to_be_visible(timeout=15000)
    assert PushGeraet.objects.filter(user=admin.user).count() == 1
    assert geraet.lesen(dienst.anfragen[-1].content)["organisation"] == ""

    # Eine Benachrichtigung: Ohne Freigabe nennt der Sperrbildschirm nur Art und Organisation
    ziel = f"/work/{org.slug}/tasks/"
    benachrichtigung = NotificationHub.send(
        recipient=admin,
        notification_type=NotificationType.TASK_ASSIGNED,
        title="Haushaltsrede schreiben",
        message="Bitte bis Freitag",
        link=ziel,
        send_email=False,
    )
    assert benachrichtigung is not None
    daten = geraet.lesen(dienst.anfragen[-1].content)
    page.goto(f"{live_server.url}/accounts/profile/")
    _zustellen(page, live_server, daten)
    page.wait_for_function(
        "async () => (await (await navigator.serviceWorker.ready).getNotifications()).length > 0", timeout=15000
    )
    (mitteilung,) = _mitteilungen(page)
    assert (mitteilung["title"], mitteilung["body"]) == ("Aufgabe zugewiesen", org.name)
    assert mitteilung["ziel"] == f"{ziel}?benachrichtigung={benachrichtigung.pk}"

    # Wer sie öffnet, hat sie gelesen; die Kennung bleibt nicht in der Adresse stehen
    cache.clear()
    with page.expect_response(lambda antwort: antwort.url.endswith("/mark-read/")) as gelesen:
        page.goto(f"{live_server.url}{mitteilung['ziel']}")
    assert gelesen.value.ok
    page.wait_for_url(f"**{ziel}")
    assert Notification.objects.get(pk=benachrichtigung.pk).is_read

    # Ausschalten: Das Gerät ist weg
    page.goto(f"{live_server.url}/work/{org.slug}/profile/notifications/")
    wait_for_bundle(page)
    karte.get_by_role("button", name="Ausschalten").click()
    expect(karte.get_by_role("button", name="Einschalten", exact=True)).to_be_visible(timeout=15000)
    assert not PushGeraet.objects.exists()
