# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rollen und Rechte im Browser (Issue #775): Rolle aus Einzelrechten anlegen, wieder öffnen, ein Recht abwählen; eine früher
zugewiesene Rolle wird beim Löschen deaktiviert und lässt sich reaktivieren.
"""

from __future__ import annotations

from typing import Any

import pytest

from apps.common.tests.factories import DEFAULT_PASSWORD
from apps.session.models import SessionRole, SessionTenant
from tests_e2e.conftest import BrowserProblems

from .test_vertraulich import RECHNER, _bilder, _konto

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect

pytestmark = pytest.mark.django_db(transaction=True)


def test_rolle_aus_einzelrechten(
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
    leitung = _konto(tenant, "Hedy", "Lamarr", "view_meetings", "edit_meetings", "manage_users")
    frueher = SessionRole.objects.create(tenant=tenant, name="Schriftführung", can_view_meetings=True)
    kollegin = _konto(tenant, "Emmy", "Noether", "view_meetings")
    kollegin.roles.add(frueher)
    kollegin.roles.remove(frueher)
    page.set_viewport_size(RECHNER)
    login(leitung.user.email, DEFAULT_PASSWORD)

    adresse = f"/session/{tenant.slug}/settings/roles/"
    goto(adresse)
    formular = page.get_by_test_id("rollen-formular")
    formular.get_by_label("Rollenname").fill("Ladung")
    formular.get_by_label("Sitzungen sehen", exact=True).check()
    formular.get_by_label("Zur Sitzung laden").check()
    # Nur was die Person selbst darf
    expect(formular.get_by_label("Vorlagen freigeben")).to_be_disabled()
    formular.get_by_role("button", name="Rolle speichern").click()
    liste = page.get_by_test_id("rollen-liste")
    expect(liste.get_by_text("Ladung", exact=True)).to_be_visible()

    liste.get_by_role("link", name="Rolle Ladung bearbeiten").click()
    expect(formular.get_by_label("Zur Sitzung laden")).to_be_checked()
    expect(formular.get_by_label("Sitzungen bearbeiten")).not_to_be_checked()
    # Ohne Sprungmarke: Zum Formular gescrollt, liegt je nach Umbruch eine Rolle halb unter der Kopfleiste
    goto(f"{adresse}?edit={next(r.pk for r in SessionRole.objects.filter(tenant=tenant) if r.name == 'Ladung')}")
    _bilder(page, screenshot, dark_mode, axe, "rollenmatrix")
    formular.get_by_label("Zur Sitzung laden").uncheck()
    formular.get_by_role("button", name="Rolle speichern").click()
    expect(page.get_by_text("Rolle „Ladung“ gespeichert.")).to_be_visible()
    (rolle,) = [r for r in SessionRole.objects.filter(tenant=tenant) if r.name == "Ladung"]
    assert "sitzung.sehen" in (rolle.rechte or ()) and "sitzung.laden" not in (rolle.rechte or ())

    # Früher zugewiesen: deaktiviert statt gelöscht, und zurück
    page.once("dialog", lambda rueckfrage: rueckfrage.accept())
    liste.get_by_role("button", name="Rolle Schriftführung löschen").click()
    ruhend = page.get_by_test_id("rollen-deaktiviert")
    expect(ruhend.get_by_text("Schriftführung")).to_be_visible()
    ruhend.get_by_role("button", name="Rolle Schriftführung reaktivieren").click()
    expect(liste.get_by_text("Schriftführung", exact=True)).to_be_visible()
    problems.assert_clean("Rollen und Rechte")
