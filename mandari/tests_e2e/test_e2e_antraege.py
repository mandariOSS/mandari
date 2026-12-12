# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ende-zu-Ende verschlüsselte Kommentare im Dokumenteditor (Issue #1697, Teil 2), echte Kryptografie im Browser.

Zwei Mitglieder richten die Verschlüsselung ein. Anna antwortet am Rand des neuen Editors auf einen Kommentar; in der
Datenbank steht nur Chiffrat. Ben öffnet das Dokument, liest die Antwort entschlüsselt am Rand und antwortet über
„Alle Kommentare“, ebenfalls verschlüsselt.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, cast

import pytest

from apps.work.e2e import dienste
from apps.work.motions.models import Motion, MotionComment
from tests_e2e.conftest import login_per_cookie, wait_for_bundle
from tests_e2e.test_e2e_kommentare import _einrichten
from tests_e2e.test_editor import ALPINE_EDITOR, PASSWORD, PERMISSIONS, PROSEMIRROR

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect

pytestmark = pytest.mark.django_db(transaction=True)

MARK_ID = "6a1f0d2e-3b4c-4d5e-8f60-718293a4b5c6"
INHALT = (
    "<h2>Beschlussvorschlag</h2><p>Die Verwaltung wird beauftragt, am Musterweg Tempo 30 anzuordnen.</p>"
    f'<h2>Begründung</h2><p>Der Musterweg ist der <span data-comment-id="{MARK_ID}">Schulweg</span> vieler Kinder.</p>'
)
ANTWORT = "Vertraulich: Wir stimmen nur mit Änderung zu."
LISTE = "Vertraulich: Ben schließt sich an."
DESKTOP = {"width": 1440, "height": 900}


def _mitglied(make_member: Any, org: Any, email: str) -> Any:
    membership = make_member(org, [*PERMISSIONS, "tasks.view"], email=email)
    membership.user.set_password(PASSWORD)
    membership.user.save(update_fields=["password"])
    return membership


def _oeffnen(page: Any, url: str) -> None:
    page.goto(url)
    wait_for_bundle(page)
    page.wait_for_selector(PROSEMIRROR, timeout=15000)
    page.wait_for_function(f"() => {ALPINE_EDITOR}.collabEnabled === false", timeout=15000)


def test_antwort_am_rand_verschluesselt(new_context: Any, live_server: Any, org: Any, make_member: Any) -> None:
    org.work_new_design = True
    org.save(update_fields=["work_new_design"])
    dienste.setze_aktiv(org, True)
    anna = _mitglied(make_member, org, "anna-editor@example.org")
    ben = _mitglied(make_member, org, "ben-editor@example.org")
    motion = Motion.objects.create(
        organization=org, author=anna, title="Tempo 30 am Musterweg", status="draft", visibility="organization"
    )
    cast(Any, motion).set_content_encrypted(INHALT)
    motion.save()
    # Ein Kommentar von vor dem Einschalten bleibt lesbar, wie er ist
    MotionComment.objects.create(
        motion=motion,
        author=anna,
        content="Ist das nicht zu spät?",
        selected_text="Schulweg",
        mark_id=uuid.UUID(MARK_ID),
    )

    # Ben richtet zuerst ein, dann Anna: Für Anna ist Ben dann schon in der Gruppe (keine Rückfrage beim Senden)
    seite_ben = new_context().new_page()
    seite_ben.set_viewport_size(DESKTOP)
    login_per_cookie(seite_ben, live_server.url, ben.user.email, PASSWORD)
    _einrichten(seite_ben, live_server, org)
    seite_anna = new_context().new_page()
    seite_anna.set_viewport_size(DESKTOP)
    login_per_cookie(seite_anna, live_server.url, anna.user.email, PASSWORD)
    _einrichten(seite_anna, live_server, org)

    # Anna (Autorin) antwortet am Rand: verschlüsselt im Browser
    url = f"{live_server.url}/work/{org.slug}/documents/{motion.id}/"
    _oeffnen(seite_anna, url)
    karte = seite_anna.locator(f'[data-rand-karte="{MARK_ID}"]')
    seite_anna.locator(f'{PROSEMIRROR} [data-comment-id="{MARK_ID}"]').click()
    karte.locator("textarea").fill(ANTWORT)
    karte.get_by_role("button", name="Antworten").click()
    expect(karte).to_contain_text(ANTWORT, timeout=60000)
    antwort = MotionComment.objects.get(motion=motion, parent__isnull=False)
    assert antwort.content == "" and antwort.ist_verschluesselt
    assert ANTWORT not in json.dumps(antwort.e2e_inhalt, ensure_ascii=False)

    # Ben (nur kommentieren, Editor lesend) liest die Antwort am Rand, entschlüsselt in seinem Browser
    seite_ben.goto(url)
    wait_for_bundle(seite_ben)
    seite_ben.wait_for_selector(".content-readonly[data-ke-text]", timeout=15000)
    karte_ben = seite_ben.locator(f'[data-rand-karte="{MARK_ID}"]')
    expect(karte_ben).to_contain_text("Ist das nicht zu spät?")
    expect(karte_ben).to_contain_text(ANTWORT, timeout=60000)

    # Ben antwortet über „Alle Kommentare“: Das Formular der Liste sendet ebenfalls nur Chiffrat
    seite_ben.get_by_text("Alle Kommentare (").click()
    liste = seite_ben.locator("[data-kommentar-liste]")
    liste.get_by_role("button", name="Antworten").first.click()
    formular = liste.locator("form:has(textarea[name=content])").first
    formular.locator("textarea[name=content]").fill(LISTE)
    formular.locator("button[type=submit]").click()
    # Anna hat sich nach Ben eingerichtet: Vor seinem ersten Senden fragt der Browser nach
    seite_ben.get_by_role("button", name="Trotzdem senden").click()
    expect(seite_ben.locator("[data-kommentar-liste]")).to_contain_text(LISTE, timeout=60000)
    antwort_liste = MotionComment.objects.get(motion=motion, parent__isnull=False, author=ben)
    assert antwort_liste.content == "" and antwort_liste.ist_verschluesselt
    assert LISTE not in json.dumps(antwort_liste.e2e_inhalt, ensure_ascii=False)
