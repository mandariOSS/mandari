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

Abgebrochene Einrichtung (Issue #1943): Wo auch immer sie abbricht (Fehler oder Tab geschlossen), nach dem Neuladen
lässt sie sich zu Ende führen. Ein zweiter Versuch des Neueinrichtens behält die Sicherung mit den Sitzungen, und die
frühere Passphrase liest sie wieder ein. Ein Versuch, der scheitert, lässt das eingerichtete Gerät des Browsers, wie
es ist; zwei Tabs richten nie gleichzeitig ein; und bleibt offen, ob der Tresor gespeichert ist, hält die Seite den
Abschluss, bis es geklärt ist.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

import pytest
from playwright.sync_api import expect

from apps.work.e2e import dienste
from apps.work.e2e.models import (
    E2EGeraet,
    E2EGeraeteNachricht,
    E2ESicherung,
    E2ESicherungsSitzung,
    E2ESignierschluessel,
    E2ETresor,
)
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
    return _passphrase_bestaetigen(page)


def _passphrase_bestaetigen(page: Any) -> str:
    """Die einmal gezeigte Passphrase lesen und bestätigen; danach ist das Gerät eingerichtet."""
    passphrase = page.locator("[data-e2e-passphrase]")
    expect(passphrase).to_have_text(re.compile(r"^([A-Z2-9]{4} ){7}[A-Z2-9]{4}$"), timeout=60000)
    text: str = passphrase.inner_text()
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


#: Zählt auf der geladenen Seite die Hinweise „Dieses Gerät sichert neue Schlüssel zurzeit nicht“ (``_hinweise``)
HINWEISE_ZAEHLEN = """() => {
  window.__hinweise = 0
  window.addEventListener('show-toast', (ereignis) => {
    if (ereignis.detail && ereignis.detail.titel === 'Schlüsselsicherung') window.__hinweise += 1
  })
}"""


def _aufgabe_oeffnen(page: Any, live_server: Any, org: Any, aufgabe: Task) -> None:
    page.goto(f"{live_server.url}/work/{org.slug}/tasks/?open={aufgabe.pk}")
    wait_for_bundle(page)
    page.locator("[data-e2e-formular]").wait_for(timeout=15000)
    page.evaluate(HINWEISE_ZAEHLEN)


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
        # Das erste Gerät kennt den Schlüssel der Hülle noch nicht: Es sagt dort, wo die Person schreibt, einmal, dass
        # es nichts sichert (Issue #1943); der Kommentar geht trotzdem
        _aufgabe_oeffnen(page, live_server, org, aufgabe)
        _kommentieren(page, ZWEITER)
        hinweis = page.locator(f'a[href="/work/{org.slug}/e2e/"]', has_text="sichert neue Schlüssel zurzeit nicht")
        expect(hinweis).to_be_visible(timeout=30000)
        expect(page.locator("[data-e2e-kommentar]").last).to_contain_text(ZWEITER, timeout=30000)
        # … einmal je Tab, nicht bei jedem Kommentar; das neue Gerät sichert und bekommt ihn nie. Die Meldung liegt
        # unten rechts über dem Knopf zum Senden, bis sie geschlossen wird oder von selbst geht
        meldung = page.locator("[data-meldung]").filter(has=hinweis)
        meldung.get_by_role("button", name="Meldung schließen").click()
        expect(hinweis).to_be_hidden(timeout=10000)
        _kommentieren(page, "Noch ein Satz, gleich danach.")
        assert _hinweise(page) == 1
        _kommentieren(neues_geraet, "Vom neuen Gerät aus.")
        assert _hinweise(neues_geraet) == 0
        page.goto(f"{live_server.url}/work/{org.slug}/e2e/")
        wait_for_bundle(page)
        expect(absichern).to_be_visible(timeout=30000)
        expect(page.get_by_text("Ein anderes Ihrer Geräte hat die Sicherung schon umgestellt.")).to_be_visible()

    problems.assert_clean("Schlüsselsicherung aus der Zeit vor der Hülle")


def _hinweise(page: Any) -> int:
    """Wie oft diese Seite seit ``_aufgabe_oeffnen`` auf die fehlende Sicherung hingewiesen hat."""
    # Der Hinweis folgt dem Senden in derselben Runde; eine Runde abwarten, dann lesen
    page.evaluate("() => new Promise((weiter) => setTimeout(weiter, 0))")
    return int(page.evaluate("() => window.__hinweise"))


def _befehl(name: str) -> str:
    return f"**/befehle/{name}/v1"


#: Abbruchpunkt der ersten Einrichtung: was scheitert oder hängt, ob der Tab dabei geschlossen wird, und ob der neue
#: Versuch das Passwort braucht (sobald auf dem Server schon eine Identität liegt)
ABBRUECHE: dict[str, tuple[str, bool, bool]] = {
    "nach-geraet": (_befehl("work.e2e_identity.upload"), True, False),
    "nach-identitaet": (_befehl("work.e2e_backup.create"), False, True),
    "nach-sicherung": (_befehl("work.e2e_vault.store"), True, True),
}


@pytest.mark.parametrize("abbruch", list(ABBRUECHE))
def test_abgebrochene_einrichtung_zu_ende_fuehren(
    live_server: Any, admin: Any, page: Any, problems: BrowserProblems, abbruch: str
) -> None:
    """
    Die Einrichtung bricht nach dem Gerät, nach der Identität oder nach der Sicherung ab: mit einem Fehler (der Browser
    verwirft das halbe Gerät selbst) oder weil der Tab geschlossen wird (das halbe Gerät bleibt meist im Browser und auf
    dem Server). Nach dem Neuladen führt die Seite sie zu Ende, mit dem Passwort, sobald schon eine Identität besteht.
    """
    muster, tab_geschlossen, mit_passwort = ABBRUECHE[abbruch]
    org = admin.organization
    dienste.setze_aktiv(org, True)
    aufgabe = Task.objects.create(organization=org, created_by=admin, title="Rede", visibility="organization")
    login_per_cookie(page, live_server.url, admin.user.email, ADMIN_PASSWORD)
    seite = f"{live_server.url}/work/{org.slug}/e2e/"
    page.goto(seite)
    wait_for_bundle(page)
    einrichten = page.get_by_role("button", name="Einrichten")
    unvollstaendig = page.locator("[data-e2e-unvollstaendig]")
    expect(einrichten).to_be_visible(timeout=30000)
    expect(unvollstaendig).to_have_count(0)
    if tab_geschlossen:
        # Der Aufruf bleibt ohne Antwort; währenddessen lädt die Person die Seite neu
        page.route(muster, lambda route: None)
        with page.expect_request(muster, timeout=60000):
            einrichten.click()
        page.goto(seite)
        page.unroute(muster)
    else:
        page.route(muster, lambda route: route.abort())
        einrichten.click()
        expect(page.locator("[data-e2e-seite]").get_by_role("alert")).not_to_be_empty(timeout=60000)
        page.unroute(muster)
        # Schon ohne Neuladen fragt die Seite jetzt nach dem Passwort
        expect(unvollstaendig).to_be_visible(timeout=30000)
        page.goto(seite)
    wait_for_bundle(page)
    expect(einrichten).to_be_visible(timeout=30000)
    assert not E2ETresor.objects.filter(membership=admin).exists()
    # Beim Neuladen bricht der offene Aufruf ab; manchmal verwirft die Seite das halbe Gerät noch, bevor sie weg ist
    assert E2EGeraet.objects.filter(membership=admin).count() <= (1 if tab_geschlossen else 0)

    if mit_passwort:
        expect(unvollstaendig).to_be_visible()
        einrichten.click()
        expect(page.locator("[data-e2e-seite]").get_by_role("alert")).to_contain_text("Passwort Ihres Kontos")
        passwort = page.get_by_label("Passwort Ihres Kontos")
        passwort.fill(ADMIN_PASSWORD)
        # Zweimal Enter startet die Einrichtung einmal; sonst entstünden zwei Geräte und zwei Sicherungen
        passwort.press("Enter")
        passwort.press("Enter")
    else:
        expect(unvollstaendig).to_have_count(0)
        einrichten.click()
    _passphrase_bestaetigen(page)
    # Vom abgebrochenen Versuch bleibt nichts: ein Gerät, eine Sicherung, kein früherer Tresor
    assert E2EGeraet.objects.filter(membership=admin).count() == 1
    assert E2ESicherung.objects.filter(membership=admin).count() == 1
    assert E2ETresor.objects.get(membership=admin).vorher is None
    # … und das Gerät arbeitet: schreiben, lesen, sichern
    _aufgabe_oeffnen(page, live_server, org, aufgabe)
    _kommentieren(page, GEHEIM)
    expect(page.locator("[data-e2e-kommentar]").first).to_contain_text(GEHEIM, timeout=30000)
    assert _pakete(admin) and all(sorted(p) == ["ciphertext", "huelle", "iv", "v"] for p in _pakete(admin))
    problems.assert_clean(f"Abgebrochene Einrichtung ({abbruch})")


def test_halbes_geraet_bleibt_gemerkt_bis_der_server_es_entfernt(
    live_server: Any, admin: Any, page: Any, problems: BrowserProblems
) -> None:
    """
    Die Einrichtung scheitert, und auch das Entfernen des halben Geräts kommt nicht an: Der Browser merkt sich die
    Kennung. Ein neuer Versuch beginnt erst, wenn das Gerät entfernt ist; sonst stünde bald ein zweites auf dem Server,
    dessen Kennung niemand mehr kennt.
    """
    org = admin.organization
    dienste.setze_aktiv(org, True)
    login_per_cookie(page, live_server.url, admin.user.email, ADMIN_PASSWORD)
    page.goto(f"{live_server.url}/work/{org.slug}/e2e/")
    wait_for_bundle(page)
    einrichten = page.get_by_role("button", name="Einrichten")
    meldung = page.locator("[data-e2e-seite]").get_by_role("alert")
    identitaet, entfernen = _befehl("work.e2e_identity.upload"), _befehl("work.e2e_device.delete")
    page.route(identitaet, lambda route: route.abort())
    page.route(entfernen, lambda route: route.abort())
    einrichten.click()
    expect(meldung).not_to_be_empty(timeout=60000)
    expect(einrichten).to_be_enabled(timeout=30000)
    halbes = list(E2EGeraet.objects.filter(membership=admin).values_list("device_id", flat=True))
    assert len(halbes) == 1
    # Die Einrichtung ginge jetzt wieder, das Entfernen noch nicht: Der Versuch beginnt gar nicht erst
    page.unroute(identitaet)
    einrichten.click()
    expect(meldung).to_contain_text("nicht erreichbar", timeout=60000)
    expect(einrichten).to_be_enabled(timeout=30000)
    assert list(E2EGeraet.objects.filter(membership=admin).values_list("device_id", flat=True)) == halbes
    assert not E2ESignierschluessel.objects.filter(membership=admin).exists()
    # Auch eine Ablehnung, bevor der Befehl lief (abgelaufene Sitzung, CSRF-Prüfung), entfernt nichts: Die Kennung
    # bleibt gemerkt, und die Seite zeigt den Satz des Servers
    page.unroute(entfernen)
    page.route(entfernen, lambda route: route.fulfill(status=403, json={"detail": "Bitte laden Sie die Seite neu."}))
    einrichten.click()
    expect(meldung).to_contain_text("Bitte laden Sie die Seite neu.", timeout=60000)
    expect(einrichten).to_be_enabled(timeout=30000)
    assert list(E2EGeraet.objects.filter(membership=admin).values_list("device_id", flat=True)) == halbes
    assert not E2ESignierschluessel.objects.filter(membership=admin).exists()
    # Sobald der Server wieder antwortet, räumt der nächste Versuch das halbe Gerät weg und läuft durch
    page.unroute(entfernen)
    einrichten.click()
    _passphrase_bestaetigen(page)
    geraete = list(E2EGeraet.objects.filter(membership=admin).values_list("device_id", flat=True))
    assert len(geraete) == 1 and geraete != halbes
    problems.assert_clean("Halbes Gerät bleibt gemerkt, bis der Server es entfernt")


def _antwort_verlieren(route: Any) -> None:
    """Die Anfrage erreicht den Server, ihre Antwort kommt nicht mehr an."""
    route.fetch()
    route.abort()


@pytest.mark.parametrize("stoerung", ["abruf-danach", "antwort-verloren"])
def test_einrichtung_steht_mit_dem_tresor(
    new_context: Any, live_server: Any, admin: Any, page: Any, problems: BrowserProblems, stoerung: str
) -> None:
    """
    Ist der Tresor gespeichert, gilt die Einrichtung: Scheitert danach noch ein Abruf, oder geht nur die Antwort auf
    das Speichern verloren, zeigt die Seite die Passphrase trotzdem. Sonst läge ein Tresor auf dem Server, dessen
    Passphrase die Person nie gesehen hat.
    """
    org = admin.organization
    dienste.setze_aktiv(org, True)
    login_per_cookie(page, live_server.url, admin.user.email, ADMIN_PASSWORD)
    page.goto(f"{live_server.url}/work/{org.slug}/e2e/")
    wait_for_bundle(page)
    if stoerung == "abruf-danach":
        muster: Any = re.compile(r"/e2e/mitglieder/")
        page.route(muster, lambda route: route.abort())
    else:
        muster = _befehl("work.e2e_vault.store")
        page.route(muster, _antwort_verlieren)
    page.get_by_role("button", name="Einrichten").click()
    expect(page.locator("[data-e2e-passphrase]")).not_to_be_empty(timeout=60000)
    page.unroute(muster)
    passphrase = _passphrase_bestaetigen(page)
    assert E2ETresor.objects.filter(membership=admin).exists()
    # Die gezeigte Passphrase öffnet den Tresor: Ein zweites Gerät stellt sich damit wieder her
    neues_geraet = _seite(new_context, live_server, admin.user.email, ADMIN_PASSWORD)
    _wiederherstellen(neues_geraet, live_server, org, passphrase)
    assert E2EGeraet.objects.filter(membership=admin).count() == 2
    problems.assert_clean("Einrichtung steht mit dem Tresor")


def test_passwortfrage_auch_wenn_der_stand_nicht_zu_laden_ist(
    live_server: Any, admin: Any, page: Any, problems: BrowserProblems
) -> None:
    """
    Die Einrichtung scheitert nach der Identität, und gleich danach nennt der Schlüsseldienst auch den Stand nicht. Die
    Seite fragt trotzdem nach dem Passwort: Sonst ginge der nächste Versuch ohne es hinaus und würde abgelehnt.
    """
    org = admin.organization
    dienste.setze_aktiv(org, True)
    login_per_cookie(page, live_server.url, admin.user.email, ADMIN_PASSWORD)
    page.goto(f"{live_server.url}/work/{org.slug}/e2e/")
    wait_for_bundle(page)
    einrichten = page.get_by_role("button", name="Einrichten")
    expect(einrichten).to_be_visible(timeout=30000)
    sicherung, stand = _befehl("work.e2e_backup.create"), re.compile(r"/e2e/status/")
    abfragen: list[Any] = []

    def nur_die_erste(route: Any) -> None:
        # Die Abfrage zu Beginn des Versuchs kommt an, die nach dem Scheitern nicht mehr
        abfragen.append(route)
        if len(abfragen) == 1:
            route.continue_()
        else:
            route.abort()

    page.route(sicherung, lambda route: route.abort())
    page.route(stand, nur_die_erste)
    einrichten.click()
    passwort = page.get_by_label("Passwort Ihres Kontos")
    expect(passwort).to_be_visible(timeout=60000)
    assert len(abfragen) >= 2
    page.unroute(sicherung)
    page.unroute(stand)
    passwort.fill(ADMIN_PASSWORD)
    einrichten.click()
    _passphrase_bestaetigen(page)
    assert E2EGeraet.objects.filter(membership=admin).count() == 1
    problems.assert_clean("Passwortfrage ohne Stand")


def test_alter_tab_kostet_das_eingerichtete_geraet_nicht(
    live_server: Any, admin: Any, page: Any, problems: BrowserProblems
) -> None:
    """
    Zwei Tabs desselben Browsers: Der zweite zeigt noch die abgebrochene Einrichtung, die der erste inzwischen zu Ende
    geführt hat. Ein Versuch im zweiten mit falschem Passwort lässt das eingerichtete Gerät, wie es ist. Das neue Gerät
    steht bis zum Abschluss getrennt davon, und der Schlüsseldienst lehnt ab, bevor etwas ersetzt ist.
    """
    org = admin.organization
    dienste.setze_aktiv(org, True)
    login_per_cookie(page, live_server.url, admin.user.email, ADMIN_PASSWORD)
    seite = f"{live_server.url}/work/{org.slug}/e2e/"
    page.goto(seite)
    wait_for_bundle(page)
    muster = _befehl("work.e2e_backup.create")
    page.route(muster, lambda route: route.abort())
    page.get_by_role("button", name="Einrichten").click()
    expect(page.locator("[data-e2e-unvollstaendig]")).to_be_visible(timeout=60000)
    page.unroute(muster)
    alter_tab = page.context.new_page()
    alter_tab.goto(seite)
    wait_for_bundle(alter_tab)
    expect(alter_tab.locator("[data-e2e-unvollstaendig]")).to_be_visible(timeout=30000)

    page.get_by_label("Passwort Ihres Kontos").fill(ADMIN_PASSWORD)
    page.get_by_role("button", name="Einrichten").click()
    _passphrase_bestaetigen(page)
    geraete = list(E2EGeraet.objects.filter(membership=admin).values_list("device_id", flat=True))
    assert len(geraete) == 1

    alter_tab.get_by_label("Passwort Ihres Kontos").fill(f"nicht-{ADMIN_PASSWORD}")
    alter_tab.get_by_role("button", name="Einrichten").click()
    expect(alter_tab.locator("[data-e2e-seite]").get_by_role("alert")).to_contain_text(
        "Passwort stimmt nicht", timeout=60000
    )
    assert list(E2EGeraet.objects.filter(membership=admin).values_list("device_id", flat=True)) == geraete
    # Beide Tabs arbeiten mit dem eingerichteten Gerät weiter
    expect(alter_tab.locator("[data-e2e-nummer]")).not_to_be_empty(timeout=30000)
    page.goto(seite)
    wait_for_bundle(page)
    expect(page.locator("[data-e2e-nummer]")).not_to_be_empty(timeout=30000)
    problems.assert_clean("Alter Tab kostet das eingerichtete Gerät nicht")


def test_einrichtung_laeuft_nur_in_einem_tab(
    live_server: Any, admin: Any, page: Any, problems: BrowserProblems
) -> None:
    """
    Während ein Tab einrichtet, beginnt ein zweiter desselben Browsers nicht: Er räumte sonst das Gerät weg, das der
    erste gerade aufbaut. Der erste läuft danach durch, und der zweite arbeitet mit dessen Gerät.
    """
    org = admin.organization
    dienste.setze_aktiv(org, True)
    login_per_cookie(page, live_server.url, admin.user.email, ADMIN_PASSWORD)
    seite = f"{live_server.url}/work/{org.slug}/e2e/"
    zweiter_tab = page.context.new_page()
    for tab in (page, zweiter_tab):
        tab.goto(seite)
        wait_for_bundle(tab)
        expect(tab.get_by_role("button", name="Einrichten")).to_be_visible(timeout=30000)
    muster = _befehl("work.e2e_identity.upload")
    gehalten: list[Any] = []
    page.route(muster, lambda route: gehalten.append(route))
    with page.expect_request(muster, timeout=60000):
        page.get_by_role("button", name="Einrichten").click()
    zweiter_tab.get_by_role("button", name="Einrichten").click()
    expect(zweiter_tab.locator("[data-e2e-seite]").get_by_role("alert")).to_contain_text(
        "In einem anderen Tab", timeout=60000
    )
    geraete = list(E2EGeraet.objects.filter(membership=admin).values_list("device_id", flat=True))
    assert len(geraete) == 1
    gehalten[0].continue_()
    page.unroute(muster)
    _passphrase_bestaetigen(page)
    assert list(E2EGeraet.objects.filter(membership=admin).values_list("device_id", flat=True)) == geraete
    zweiter_tab.goto(seite)
    wait_for_bundle(zweiter_tab)
    expect(zweiter_tab.locator("[data-e2e-nummer]")).not_to_be_empty(timeout=30000)
    problems.assert_clean("Einrichtung läuft nur in einem Tab")


@pytest.mark.parametrize("speichern", ["antwort-verloren", "nie-angekommen"])
def test_ungeklaerter_tresor_haelt_den_abschluss_offen(
    new_context: Any, live_server: Any, admin: Any, page: Any, problems: BrowserProblems, speichern: str
) -> None:
    """
    Auf das Speichern des Tresors kommt keine Antwort, und auch die Nachfrage geht nicht durch: Ob der Tresor auf dem
    Server liegt, weiß der Browser nicht. Er verwirft dann nichts und hält den Abschluss offen. „Erneut versuchen“
    führt ihn zu Ende, sobald der Server wieder antwortet: Liegt der Tresor schon dort, bleibt es dabei, sonst wird er
    jetzt gespeichert. Die gezeigte Passphrase öffnet ihn.
    """
    org = admin.organization
    dienste.setze_aktiv(org, True)
    login_per_cookie(page, live_server.url, admin.user.email, ADMIN_PASSWORD)
    page.goto(f"{live_server.url}/work/{org.slug}/e2e/")
    wait_for_bundle(page)
    tresor, nachfrage = _befehl("work.e2e_vault.store"), re.compile(r"/e2e/tresor/")
    angekommen = speichern == "antwort-verloren"
    page.route(tresor, _antwort_verlieren if angekommen else lambda route: route.abort())
    page.route(nachfrage, lambda route: route.abort())
    page.get_by_role("button", name="Einrichten").click()
    erneut = page.get_by_role("button", name="Erneut versuchen")
    meldung = page.locator("[data-e2e-seite]").get_by_role("alert")
    expect(erneut).to_be_visible(timeout=90000)
    expect(meldung).to_contain_text("beim letzten Schritt")
    expect(page.get_by_role("button", name="Einrichten")).to_be_hidden()
    assert E2ETresor.objects.filter(membership=admin).exists() is angekommen
    geraete = list(E2EGeraet.objects.filter(membership=admin).values_list("device_id", flat=True))
    assert len(geraete) == 1
    # Noch immer keine Verbindung: Der Abschluss bleibt offen, das Gerät bleibt
    with page.expect_request(nachfrage, timeout=30000):
        erneut.click()
    expect(erneut).to_be_enabled(timeout=30000)
    expect(meldung).to_contain_text("beim letzten Schritt")
    expect(page.locator("[data-e2e-passphrase]")).to_be_hidden()
    page.unroute(tresor)
    page.unroute(nachfrage)
    erneut.click()
    passphrase = _passphrase_bestaetigen(page)
    assert list(E2EGeraet.objects.filter(membership=admin).values_list("device_id", flat=True)) == geraete
    assert E2ESicherung.objects.filter(membership=admin).count() == 1
    assert E2ETresor.objects.get(membership=admin).vorher is None
    neues_geraet = _seite(new_context, live_server, admin.user.email, ADMIN_PASSWORD)
    _wiederherstellen(neues_geraet, live_server, org, passphrase)
    assert E2EGeraet.objects.filter(membership=admin).count() == 2
    problems.assert_clean(f"Ungeklärter Tresor ({speichern})")


def test_umstellen_mit_zwei_tabs_und_zwei_geraeten(
    new_context: Any, live_server: Any, admin: Any, page: Any, problems: BrowserProblems
) -> None:
    """
    Drei Stellen stellen dieselbe Sicherung gleichzeitig auf die Hülle um: zwei Tabs des ersten Geräts und ein zweites
    Gerät. Der Aufruf des ersten Tabs erreicht den Server erst, nachdem das zweite Gerät fertig ist; der zweite Tab
    wartet so lange. Am Ende ist jede Sitzung genau einmal da und eingehüllt, und alle lesen den Kommentar.
    """
    org = admin.organization
    dienste.setze_aktiv(org, True)
    aufgabe = Task.objects.create(organization=org, created_by=admin, title="Rede", visibility="organization")
    login_per_cookie(page, live_server.url, admin.user.email, ADMIN_PASSWORD)
    passphrase = _einrichten(page, live_server, org)
    # Stand vor der Hülle (wie in test_sicherung_aus_der_zeit_vor_der_huelle)
    sicherung = E2ESicherung.objects.get(membership=admin)
    E2ESicherung.objects.filter(pk=sicherung.pk).update(algorithmus=dienste.SICHERUNG_VERFAHREN)
    page.goto(f"{live_server.url}/robots.txt")
    page.evaluate(OHNE_HUELLE)
    _aufgabe_oeffnen(page, live_server, org, aufgabe)
    _kommentieren(page, GEHEIM)
    expect(page.locator("[data-e2e-kommentar]").first).to_contain_text(GEHEIM, timeout=30000)
    assert len(_pakete(admin)) == 1 and "huelle" not in _pakete(admin)[0]

    zweiter_tab = page.context.new_page()
    for tab in (page, zweiter_tab):
        tab.goto(f"{live_server.url}/work/{org.slug}/e2e/")
        wait_for_bundle(tab)
        expect(tab.get_by_role("heading", name="Schlüsselsicherung zusätzlich absichern")).to_be_visible(timeout=30000)
        tab.get_by_role("textbox", name="Wiederherstellungs-Passphrase").fill(passphrase)
    # Erster Tab: Die eingehüllte Sitzung ist unterwegs, kommt aber noch nicht an
    muster = _befehl("work.e2e_backup.store_keys")
    gehalten: list[Any] = []
    page.route(muster, lambda route: gehalten.append(route))
    with page.expect_request(muster, timeout=60000):
        page.get_by_role("button", name="Absichern").click()
    zweiter_tab.get_by_role("button", name="Absichern").click()
    # Zweites Gerät: stellt die Sicherung bei der Wiederherstellung selbst um
    zweites_geraet = _seite(new_context, live_server, admin.user.email, ADMIN_PASSWORD)
    _wiederherstellen(zweites_geraet, live_server, org, passphrase)
    sicherung.refresh_from_db()
    assert sicherung.algorithmus == dienste.SICHERUNG_HUELLE
    # Jetzt erst erreicht der Aufruf des ersten Tabs den Server; danach kommt der zweite Tab an die Reihe. Bis hierhin
    # hat er gewartet (Web Locks): Seine Aktion läuft noch, obwohl das zweite Gerät längst fertig ist
    assert len(gehalten) == 1
    assert zweiter_tab.evaluate("() => window.Alpine.$data(document.querySelector('[data-e2e-seite]')).arbeitet")
    gehalten[0].continue_()
    page.unroute(muster)
    for tab in (page, zweiter_tab):
        expect(tab.locator("[data-e2e-seite]").get_by_role("status")).to_contain_text(
            "Schlüsselsicherung zusätzlich abgesichert", timeout=60000
        )
        expect(tab.get_by_role("heading", name="Schlüsselsicherung zusätzlich absichern")).to_have_count(0)
    pakete = _pakete(admin)
    assert len(pakete) == 1 and sorted(pakete[0]) == ["ciphertext", "huelle", "iv", "v"]
    for geraet in (zweites_geraet, zweiter_tab):
        _aufgabe_oeffnen(geraet, live_server, org, aufgabe)
        expect(geraet.locator("[data-e2e-kommentar]").first).to_contain_text(GEHEIM, timeout=30000)
    problems.assert_clean("Umstellen mit zwei Tabs und zwei Geräten")


def test_fruehere_sicherung_nach_abgebrochenem_neueinrichten(
    new_context: Any, live_server: Any, admin: Any, page: Any, problems: BrowserProblems
) -> None:
    """
    Passphrase verloren: Das Neueinrichten auf einem neuen Gerät bricht nach dem Anlegen der neuen Sicherung ab, der
    zweite Versuch läuft durch. Die Sicherung mit den Sitzungen bleibt als frühere (nicht die leere aus dem ersten
    Versuch), und die frühere Passphrase liest den früheren Kommentar wieder ein.
    """
    org = admin.organization
    dienste.setze_aktiv(org, True)
    aufgabe = Task.objects.create(organization=org, created_by=admin, title="Rede", visibility="organization")
    login_per_cookie(page, live_server.url, admin.user.email, ADMIN_PASSWORD)
    fruehere_passphrase = _einrichten(page, live_server, org)
    _aufgabe_oeffnen(page, live_server, org, aufgabe)
    _kommentieren(page, GEHEIM)
    expect(page.locator("[data-e2e-kommentar]").first).to_contain_text(GEHEIM, timeout=30000)
    assert len(_pakete(admin)) == 1

    neues_geraet = _seite(new_context, live_server, admin.user.email, ADMIN_PASSWORD)
    neues_geraet.on("dialog", lambda dialog: dialog.accept())
    neues_geraet.goto(f"{live_server.url}/work/{org.slug}/e2e/")
    wait_for_bundle(neues_geraet)
    neues_geraet.get_by_text("Passphrase verloren?").click()
    neues_geraet.get_by_label("Passwort Ihres Kontos").fill(ADMIN_PASSWORD)
    neu_einrichten = neues_geraet.get_by_role("button", name="Neu einrichten")
    # Erster Versuch: Identität ersetzt, neue Sicherung angelegt, der Tresor kommt nicht mehr an
    muster = _befehl("work.e2e_vault.store")
    neues_geraet.route(muster, lambda route: route.abort())
    neu_einrichten.click()
    expect(neues_geraet.locator("[data-e2e-seite]").get_by_role("alert")).not_to_be_empty(timeout=60000)
    neues_geraet.unroute(muster)
    assert sorted(E2ESicherung.objects.filter(membership=admin).values_list("version", flat=True)) == [1, 2]
    # Die Seite nennt den halben Stand. Die bisherige Passphrase öffnet zwar noch den Tresor, stellt aber nicht mehr
    # wieder her (die Identität ist ersetzt): Das sagt die Meldung, statt „später erneut versuchen“
    expect(neues_geraet.locator("[data-e2e-neu-begonnen]")).to_be_visible(timeout=30000)
    expect(neu_einrichten).to_be_enabled(timeout=30000)
    neues_geraet.get_by_role("textbox", name="Wiederherstellungs-Passphrase").fill(fruehere_passphrase)
    neues_geraet.get_by_role("button", name="Wiederherstellen").click()
    expect(neues_geraet.locator("[data-e2e-seite]").get_by_role("alert")).to_contain_text(
        "Ein Neueinrichten wurde aber begonnen", timeout=60000
    )
    assert E2EGeraet.objects.filter(membership=admin).count() == 1
    # Zweiter Versuch
    expect(neu_einrichten).to_be_enabled(timeout=30000)
    neu_einrichten.click()
    _passphrase_bestaetigen(neues_geraet)
    assert sorted(E2ESicherung.objects.filter(membership=admin).values_list("version", flat=True)) == [1, 3]
    assert E2ETresor.objects.get(membership=admin).vorher is not None
    # Frühere Sicherung mit der früheren Passphrase einlesen
    expect(neues_geraet.get_by_role("heading", name="Frühere Schlüsselsicherung")).to_be_visible(timeout=30000)
    neues_geraet.get_by_role("textbox", name="Frühere Passphrase").fill(fruehere_passphrase)
    neues_geraet.get_by_role("button", name="Einlesen").click()
    expect(neues_geraet.locator("[data-e2e-seite]").get_by_role("status")).to_contain_text(
        "1 frühere Schlüssel eingelesen", timeout=60000
    )
    _aufgabe_oeffnen(neues_geraet, live_server, org, aufgabe)
    expect(neues_geraet.locator("[data-e2e-kommentar]").first).to_contain_text(GEHEIM, timeout=30000)
    _nirgends_im_klartext(GEHEIM)
    problems.assert_clean("Frühere Sicherung nach abgebrochenem Neueinrichten")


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
