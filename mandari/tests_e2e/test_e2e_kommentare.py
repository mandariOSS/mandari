# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ende-zu-Ende verschlüsselte Kommentare an Aufgaben im Browser (Issue #1697), Schlüsselsicherung mit zusätzlicher
Hülle (Issue #1940).

Echte Kryptografie der Bibliothek (``@matrix-org/matrix-sdk-crypto-wasm``) in zwei bzw. drei Browserkontexten:

1. Die Verwaltung schaltet die Verschlüsselung ein; zwei Mitglieder richten sich ein und erhalten je eine
   Wiederherstellungs-Passphrase.
2. Anna kommentiert, Ben liest. In der Datenbank steht der Text nirgends (Kommentar, Nachrichten an Geräte,
   Sicherung, Prüfprotokoll, Benachrichtigungen).
3. Ein Chiffrat, das der Server an eine andere Aufgabe setzt, zeigt der Browser nicht an.
4. Ein neues Gerät von Anna liest nach der Wiederherstellung mit der Passphrase den früheren Kommentar (aus der
   Schlüsselsicherung, gekennzeichnet als „Echtheit nicht gesichert“).
5. Nach dem Austritt von Ben beginnt eine neue Megolm-Sitzung, und Bens Geräte sind entfernt.

Die Schlüsselsicherung liegt dabei in der zusätzlichen Hülle. Eine Sicherung aus der Zeit davor stellt der Browser um:
auf dem eingerichteten Gerät nach Eingabe der Passphrase, auf einem neuen Gerät bei der Wiederherstellung.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

import pytest
from playwright.sync_api import expect

from apps.work.e2e import dienste
from apps.work.e2e.models import E2EGeraet, E2EGeraeteNachricht, E2ESicherung, E2ESicherungsSitzung, E2ETresor
from apps.work.faction.models import FactionAuditLog
from apps.work.notifications.models import Notification
from apps.work.tasks.models import Task, TaskActivity
from tests_e2e.conftest import ADMIN_PASSWORD, BrowserProblems, login_per_cookie, wait_for_bundle

GEHEIM = "Vertraulicher Entwurf 42: Haushaltsrede"
ZWEITER = "Zweiter Kommentar nach dem Austritt"
PASSWORT = "E2e-Mitglied-Passwort-123456"


def _mitglied(org: Any, make_member: Any, vorname: str) -> Any:
    mitglied = make_member(
        org, ["dashboard.view", "tasks.view", "tasks.create"], email=f"{vorname.lower()}@example.org"
    )
    mitglied.user.first_name, mitglied.user.last_name = vorname, "Beispiel"
    mitglied.user.set_password(PASSWORT)
    mitglied.user.save(update_fields=["first_name", "last_name", "password"])
    return mitglied


def _seite(new_context: Any, live_server: Any, email: str, passwort: str) -> Any:
    page = new_context().new_page()
    login_per_cookie(page, live_server.url, email, passwort)
    return page


def _einrichten(page: Any, live_server: Any, org: Any) -> str:
    """Seite „Ende-zu-Ende-Verschlüsselung“: einrichten, Passphrase lesen, bestätigen."""
    page.goto(f"{live_server.url}/work/{org.slug}/e2e/")
    wait_for_bundle(page)
    page.get_by_role("button", name="Einrichten").click()
    passphrase = page.locator("[data-e2e-passphrase]")
    expect(passphrase).to_have_text(re.compile(r"^([A-Z2-9]{4} ){7}[A-Z2-9]{4}$"), timeout=60000)
    text = passphrase.inner_text()
    page.get_by_label("Ich habe die Passphrase sicher aufbewahrt.").check()
    page.get_by_role("button", name="Fertig").click()
    expect(page.locator("[data-e2e-nummer]")).not_to_be_empty(timeout=30000)
    return text


def _wiederherstellen(page: Any, live_server: Any, org: Any, passphrase: str) -> None:
    """Neues Gerät: Seite „Ende-zu-Ende-Verschlüsselung“, Passphrase eingeben, warten bis eingerichtet."""
    page.goto(f"{live_server.url}/work/{org.slug}/e2e/")
    wait_for_bundle(page)
    page.get_by_role("textbox", name="Wiederherstellungs-Passphrase").fill(passphrase.lower())
    page.get_by_role("button", name="Wiederherstellen").click()
    page.wait_for_function(
        "() => { const d = window.Alpine.$data(document.querySelector('[data-e2e-seite]'));"
        " return (d.eingerichtet && !d.laden) || !!d.fehler; }",
        timeout=60000,
    )
    fehler = page.evaluate("() => window.Alpine.$data(document.querySelector('[data-e2e-seite]')).fehler")
    assert not fehler, fehler
    expect(page.locator("[data-e2e-nummer]")).not_to_be_empty(timeout=30000)


def _pakete(mitglied: Any) -> list[dict[str, Any]]:
    """Die gesicherten Sitzungen der aktuellen Sicherung, je das Paket (``session_data``)."""
    sicherung = E2ESicherung.objects.filter(membership=mitglied).latest("version")
    return [eintrag.daten["session_data"] for eintrag in sicherung.sitzungen.all()]


def _aufgabe_oeffnen(page: Any, live_server: Any, org: Any, aufgabe: Task) -> None:
    page.goto(f"{live_server.url}/work/{org.slug}/tasks/?open={aufgabe.pk}")
    wait_for_bundle(page)
    page.locator("[data-e2e-formular]").wait_for(timeout=15000)


def _kommentieren(page: Any, text: str, *, neue_bestaetigen: str = "") -> None:
    """Kommentar senden; ``neue_bestaetigen``: erwartete Rückfrage zu neuen Mitlesern (Name), dann bestätigen."""
    formular = page.locator("[data-e2e-formular]")
    formular.get_by_role("textbox").fill(text)
    formular.get_by_role("button", name="Kommentar verschlüsselt senden").click()
    if neue_bestaetigen:
        expect(formular.get_by_role("alert")).to_contain_text(
            f"Neu in der Gruppe und künftig mitlesend: {neue_bestaetigen}", timeout=60000
        )
        formular.get_by_role("button", name="Trotzdem senden").click()
    # Gesendet ist der Kommentar, wenn das Feld wieder leer ist; eine Meldung der Oberfläche beendet den Test sofort
    page.wait_for_function(
        "(f) => { const el = document.querySelector(f); const d = window.Alpine.$data(el);"
        " return (d.text === '' && !d.sendet) || !!d.fehler; }",
        arg="[data-e2e-formular]",
        timeout=60000,
    )
    fehler = page.evaluate("() => window.Alpine.$data(document.querySelector('[data-e2e-formular]')).fehler")
    assert not fehler, fehler


def _nirgends_im_klartext(text: str) -> None:
    """Der Text steht in keiner Tabelle, die der Kommentar berührt."""
    for aktivitaet in TaskActivity.objects.all():
        assert text not in aktivitaet.content
        assert text not in json.dumps(aktivitaet.e2e_inhalt or {})
    assert not any(text in json.dumps(n.inhalt) for n in E2EGeraeteNachricht.objects.all())
    assert not any(text in json.dumps(s.daten) for s in E2ESicherungsSitzung.objects.all())
    assert not any(text in json.dumps(t.inhalt) for t in E2ETresor.objects.all())
    assert not any(text in json.dumps(e.changes) for e in FactionAuditLog.objects.all())
    assert not Notification.objects.filter(message__contains=text).exists()


def test_verschluesselte_kommentare_ende_zu_ende(
    new_context: Any, live_server: Any, admin: Any, make_member: Any, page: Any, problems: BrowserProblems
) -> None:
    org = admin.organization
    anna, ben = admin, _mitglied(org, make_member, "Ben")
    aufgabe = Task.objects.create(
        organization=org, created_by=anna, assigned_to=ben, title="Haushaltsrede", visibility="organization"
    )

    # 1. Einschalten (Verwaltung) und einrichten
    login_per_cookie(page, live_server.url, anna.user.email, ADMIN_PASSWORD)
    page.goto(f"{live_server.url}/work/{org.slug}/e2e/")
    wait_for_bundle(page)
    page.get_by_role("button", name="Einschalten").click()
    page.wait_for_load_state("networkidle")
    passphrase_anna = _einrichten(page, live_server, org)
    seite_ben = _seite(new_context, live_server, ben.user.email, PASSWORT)
    _einrichten(seite_ben, live_server, org)
    assert E2EGeraet.objects.filter(membership__in=[anna, ben]).count() == 2

    # 2. Anna kommentiert, Ben liest
    _aufgabe_oeffnen(page, live_server, org, aufgabe)
    # Ben kam nach Annas Einrichtung dazu: Anna bestätigt ausdrücklich, dass er künftig mitliest
    _kommentieren(page, GEHEIM, neue_bestaetigen="Ben Beispiel")
    expect(page.locator("[data-e2e-kommentar]").first).to_contain_text(GEHEIM, timeout=30000)
    kommentar = TaskActivity.objects.get(task=aufgabe, activity_type="comment")
    assert kommentar.content == "" and kommentar.e2e_inhalt
    _nirgends_im_klartext(GEHEIM)
    # Die Sicherung entsteht mit Hülle: Das Paket der Bibliothek (ephemeral, mac) liegt nie offen auf dem Server
    assert E2ESicherung.objects.get(membership=anna).algorithmus == dienste.SICHERUNG_HUELLE
    assert _pakete(anna) and all(sorted(p) == ["ciphertext", "huelle", "iv", "v"] for p in _pakete(anna))

    _aufgabe_oeffnen(seite_ben, live_server, org, aufgabe)
    expect(seite_ben.locator("[data-e2e-kommentar]").first).to_contain_text(GEHEIM, timeout=30000)

    # 3. Vom Server an eine andere Aufgabe gesetztes Chiffrat wird nicht angezeigt
    andere = Task.objects.create(organization=org, created_by=anna, title="Andere", visibility="organization")
    TaskActivity.objects.create(
        id=uuid.uuid4(), task=andere, actor=anna, activity_type="comment", content="", e2e_inhalt=kommentar.e2e_inhalt
    )
    _aufgabe_oeffnen(seite_ben, live_server, org, andere)
    verschoben = seite_ben.locator("[data-e2e-kommentar]").first
    expect(verschoben).to_contain_text("gehört nicht an diese Stelle", timeout=30000)
    expect(verschoben).not_to_contain_text(GEHEIM)

    # 4. Neues Gerät: Wiederherstellung mit der Passphrase, früherer Kommentar lesbar
    neues_geraet = _seite(new_context, live_server, anna.user.email, ADMIN_PASSWORD)
    _wiederherstellen(neues_geraet, live_server, org, passphrase_anna)
    assert E2EGeraet.objects.filter(membership=anna).count() == 2
    _aufgabe_oeffnen(neues_geraet, live_server, org, aufgabe)
    wiederhergestellt = neues_geraet.locator("[data-e2e-kommentar]").first
    expect(wiederhergestellt).to_contain_text(GEHEIM, timeout=30000)
    expect(wiederhergestellt).to_contain_text("Echtheit nicht gesichert")

    # 5. Austritt: Bens Geräte entfallen, die nächste Nachricht nutzt eine neue Sitzung
    sitzung_vorher = kommentar.e2e_inhalt["inhalt"]["session_id"]
    ben.is_active = False
    ben.save()
    assert not E2EGeraet.objects.filter(membership=ben).exists()
    _aufgabe_oeffnen(page, live_server, org, aufgabe)
    _kommentieren(page, ZWEITER)
    expect(page.locator("[data-e2e-kommentar]").last).to_contain_text(ZWEITER, timeout=30000)
    zweiter = TaskActivity.objects.filter(task=aufgabe, activity_type="comment").latest("created_at")
    assert zweiter.e2e_inhalt["inhalt"]["session_id"] != sitzung_vorher
    _nirgends_im_klartext(ZWEITER)

    problems.assert_clean("Ende-zu-Ende-Kommentare")


#: Vergisst auf dem Gerät den Schlüssel der Hülle (Stand eines Geräts, das vor #1940 eingerichtet wurde)
OHNE_HUELLE = """() => {
  for (const name of Object.keys(localStorage)) {
    if (!name.startsWith('mandari-e2e:v1:')) continue
    const daten = JSON.parse(localStorage.getItem(name))
    delete daten.huelle
    localStorage.setItem(name, JSON.stringify(daten))
  }
}"""


@pytest.mark.parametrize("weg", ["absichern", "wiederherstellen"])
def test_sicherung_aus_der_zeit_vor_der_huelle(
    new_context: Any, live_server: Any, admin: Any, page: Any, problems: BrowserProblems, weg: str
) -> None:
    org = admin.organization
    dienste.setze_aktiv(org, True)
    aufgabe = Task.objects.create(organization=org, created_by=admin, title="Rede", visibility="organization")
    login_per_cookie(page, live_server.url, admin.user.email, ADMIN_PASSWORD)
    passphrase = _einrichten(page, live_server, org)

    # Stand vor der Hülle herstellen: Die Sicherung nimmt Pakete ohne Hülle an, das Gerät kennt deren Schlüssel nicht
    sicherung = E2ESicherung.objects.get(membership=admin)
    assert sicherung.algorithmus == dienste.SICHERUNG_HUELLE and not sicherung.sitzungen.exists()
    E2ESicherung.objects.filter(pk=sicherung.pk).update(algorithmus=dienste.SICHERUNG_VERFAHREN)
    # Auf einer Seite ohne laufende Maschine: Die Seite der Einrichtung schriebe ihren Stand im Takt wieder zurück
    page.goto(f"{live_server.url}/robots.txt")
    page.evaluate(OHNE_HUELLE)
    _aufgabe_oeffnen(page, live_server, org, aufgabe)
    _kommentieren(page, GEHEIM)
    expect(page.locator("[data-e2e-kommentar]").first).to_contain_text(GEHEIM, timeout=30000)
    assert _pakete(admin) and all("huelle" not in p and "ephemeral" in p for p in _pakete(admin))

    absichern = page.get_by_role("heading", name="Schlüsselsicherung zusätzlich absichern")
    if weg == "absichern":
        # Das eingerichtete Gerät bittet einmal um die Passphrase und stellt die Sicherung um
        page.goto(f"{live_server.url}/work/{org.slug}/e2e/")
        wait_for_bundle(page)
        expect(absichern).to_be_visible(timeout=30000)
        page.get_by_role("textbox", name="Wiederherstellungs-Passphrase").fill("AAAA " * 8)
        page.get_by_role("button", name="Absichern").click()
        expect(page.locator("[data-e2e-seite]").get_by_role("alert")).to_contain_text("passt nicht", timeout=30000)
        assert all("huelle" not in p for p in _pakete(admin))
        page.get_by_role("textbox", name="Wiederherstellungs-Passphrase").fill(passphrase)
        page.get_by_role("button", name="Absichern").click()
        expect(page.locator("[data-e2e-seite]").get_by_role("status")).to_contain_text(
            "Schlüsselsicherung zusätzlich abgesichert", timeout=60000
        )
        expect(absichern).to_have_count(0)

    # Ein neues Gerät liest den früheren Kommentar; ohne den Schritt davor stellt es die Sicherung selbst um
    neues_geraet = _seite(new_context, live_server, admin.user.email, ADMIN_PASSWORD)
    _wiederherstellen(neues_geraet, live_server, org, passphrase)
    sicherung.refresh_from_db()
    assert sicherung.algorithmus == dienste.SICHERUNG_HUELLE
    assert _pakete(admin) and all(sorted(p) == ["ciphertext", "huelle", "iv", "v"] for p in _pakete(admin))
    _aufgabe_oeffnen(neues_geraet, live_server, org, aufgabe)
    expect(neues_geraet.locator("[data-e2e-kommentar]").first).to_contain_text(GEHEIM, timeout=30000)
    _nirgends_im_klartext(GEHEIM)

    if weg == "wiederherstellen":
        # Das erste Gerät kennt den Schlüssel der Hülle noch nicht: Es sagt, dass es bis zur Eingabe nichts sichert
        page.goto(f"{live_server.url}/work/{org.slug}/e2e/")
        wait_for_bundle(page)
        expect(absichern).to_be_visible(timeout=30000)
        expect(page.get_by_text("Ein anderes Ihrer Geräte hat die Sicherung schon umgestellt.")).to_be_visible()

    problems.assert_clean("Schlüsselsicherung aus der Zeit vor der Hülle")


@pytest.mark.parametrize("neu", [True], ids=["neu"])
def test_kommentar_im_neuen_erscheinungsbild(
    live_server: Any, admin: Any, page: Any, problems: BrowserProblems, neu: bool
) -> None:
    org = admin.organization
    org.work_new_design = neu
    org.save(update_fields=["work_new_design"])
    dienste.setze_aktiv(org, True)
    aufgabe = Task.objects.create(organization=org, created_by=admin, title="Rede", visibility="organization")
    login_per_cookie(page, live_server.url, admin.user.email, ADMIN_PASSWORD)
    _einrichten(page, live_server, org)
    _aufgabe_oeffnen(page, live_server, org, aufgabe)
    _kommentieren(page, GEHEIM)
    expect(page.locator("[data-e2e-kommentar]").first).to_contain_text(GEHEIM, timeout=30000)
    _nirgends_im_klartext(GEHEIM)
    problems.assert_clean("Ende-zu-Ende-Kommentar, neues Erscheinungsbild")
