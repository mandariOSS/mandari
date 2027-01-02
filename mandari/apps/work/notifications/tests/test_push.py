# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Push-Mitteilungen auf Geräten (Issue #1987): einrichten je Anmeldung, was wann kommt, was der Sperrbildschirm zeigt und
wann nichts mehr kommt.
"""

from __future__ import annotations

import json
import os
import re
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.tasks import task_backends
from django.test import Client
from django.utils import timezone

from apps.accounts.models import UserSession
from apps.accounts.services import SessionService
from apps.common.tests.factories import UserFactory
from apps.events.models import Task as TaskRow
from apps.events.task_runner import run_pending
from apps.events.tasks_backend import JournalBackend
from apps.tenants.models import Membership
from apps.work.befehle import push as push_befehle
from apps.work.notifications import push
from apps.work.notifications.models import (
    CONFIGURABLE_TYPES,
    PUSH_VORGABE,
    Notification,
    NotificationPreference,
    NotificationType,
    PushGeraet,
)
from apps.work.notifications.services import NotificationHub
from apps.work.schedules import push_geraete_aufraeumen
from mandari import settings as einstellungen

from .push_hilfen import FIREFOX, ZIEL, Browser, Pushdienst, pushdienst_statt_netz

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def dienst(monkeypatch: pytest.MonkeyPatch) -> Pushdienst:
    return pushdienst_statt_netz(monkeypatch)


@pytest.fixture
def journal(settings: Any) -> JournalBackend:
    settings.TASKS = {
        "default": {**settings.TASKS["default"], "BACKEND": "apps.events.tasks_backend.JournalBackend"},
    }
    backend = task_backends["default"]
    assert isinstance(backend, JournalBackend)
    return backend


@pytest.fixture
def mitglied(org: Any, make_member: Any) -> Any:
    return make_member(org, ["dashboard.view"], email="empfaengerin@example.org")


def _adresse(org: Any) -> str:
    return f"/work/{org.slug}/notifications/geraet/"


def _client(user: Any) -> Client:
    client = Client(HTTP_USER_AGENT=FIREFOX)
    client.force_login(user)
    return client


def _post(client: Client, org: Any, **daten: Any) -> Any:
    return client.post(_adresse(org), data=json.dumps(daten), content_type="application/json")


def _einrichten(client: Client, org: Any, browser: Browser, **mehr: Any) -> PushGeraet:
    antwort = _post(client, org, aktion="einrichten", **browser.abo(), **mehr)
    assert antwort.status_code == 200, antwort.content
    return PushGeraet.objects.get(pk=antwort.json()["geraet"])


def _melden(mitglied: Any, **mehr: Any) -> Notification:
    werte = {
        "notification_type": NotificationType.TASK_ASSIGNED,
        "title": "Haushaltsrede schreiben",
        "message": "Ihnen wurde „Haushaltsrede schreiben“ zugewiesen.",
        "link": "/work/org/tasks/1/?ansicht=liste#kommentare",
        "send_email": False,
        **mehr,
    }
    notification = NotificationHub.send(recipient=mitglied, **werte)
    assert notification is not None
    return notification


# -- Geräte ----------------------------------------------------------------------------------


def test_auskunft_und_einrichten(org: Any, mitglied: Any, dienst: Pushdienst) -> None:
    client, browser = _client(mitglied.user), Browser()
    stand = client.get(_adresse(org)).json()
    assert stand["angeboten"] and stand["geraet"] is None and len(stand["schluessel"]) == 87

    geraet = _einrichten(client, org, browser)
    assert geraet.name == "Firefox auf Windows PC"
    assert geraet.inhalt_zeigen is False
    assert geraet.sitzung.session_key == client.session.session_key
    assert str(geraet.sitzung_id) == stand["anmeldung"]
    assert client.get(_adresse(org)).json()["geraet"] == str(geraet.pk)
    # Adresse und Schlüssel stehen nicht lesbar in der Datenbank
    roh = _rohwerte()
    assert browser.ziel not in roh and browser.p256dh not in roh and "Firefox" not in roh

    # Dasselbe noch einmal erneuert nur
    assert _einrichten(client, org, browser).pk == geraet.pk
    assert PushGeraet.objects.count() == 1


def _rohwerte() -> str:
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("SELECT id, abo, name FROM work_pushgeraet")
        return " ".join(str(wert) for zeile in cursor.fetchall() for wert in zeile)


def test_unzulaessige_adresse_mit_verstaendlicher_meldung(org: Any, mitglied: Any) -> None:
    antwort = _post(_client(mitglied.user), org, aktion="einrichten", **Browser("https://example.org/push").abo())
    assert antwort.status_code == 422
    assert "Pushdienst dieses Browsers" in antwort.json()["meldung"]
    assert not PushGeraet.objects.exists()


@pytest.mark.parametrize("koerper", [b"", b"[]", b"{", b'{"aktion": "?"}', b'{"x": "' + b"a" * 5000 + b'"}'])
def test_unbrauchbare_anfragen(org: Any, mitglied: Any, koerper: bytes) -> None:
    antwort = _client(mitglied.user).post(_adresse(org), data=koerper, content_type="application/json")
    assert antwort.status_code == 400


def test_neue_anmeldung_im_selben_browser_uebernimmt_das_geraet(org: Any, mitglied: Any) -> None:
    browser = Browser()
    geraet = _einrichten(_client(mitglied.user), org, browser, inhalt_zeigen=True)
    neue_anmeldung = _client(mitglied.user)
    erneut = _einrichten(neue_anmeldung, org, browser)
    assert erneut.pk == geraet.pk
    assert erneut.sitzung.session_key == neue_anmeldung.session.session_key
    assert erneut.inhalt_zeigen is True, "die Wahl bleibt"


def test_neue_adresse_loest_die_alte_ab(org: Any, mitglied: Any) -> None:
    client = _client(mitglied.user)
    alt = _einrichten(client, org, Browser(f"{ZIEL}alt"), inhalt_zeigen=True)
    neu = _einrichten(client, org, Browser(f"{ZIEL}neu"))
    assert neu.pk != alt.pk
    assert [(g.pk, g.name, g.inhalt_zeigen) for g in PushGeraet.objects.all()] == [(neu.pk, alt.name, True)]


def test_andere_person_im_selben_browser_loest_das_geraet_ab(org: Any, mitglied: Any, make_member: Any) -> None:
    browser = Browser()
    _einrichten(_client(mitglied.user), org, browser)
    andere = make_member(org, ["dashboard.view"], email="andere@example.org")
    _einrichten(_client(andere.user), org, browser)
    assert [g.user for g in PushGeraet.objects.all()] == [andere.user]


def test_laufender_auftrag_loescht_nicht_das_geraet_der_naechsten_person(
    org: Any, mitglied: Any, make_member: Any
) -> None:
    """Der Auftrag hat das Gerät geladen, dann meldet sich im selben Browser jemand anderes an und schaltet Push ein."""
    browser, client = Browser(), _client(mitglied.user)
    geladen = _einrichten(client, org, browser)
    client.logout()
    andere = make_member(org, ["dashboard.view"], email="andere@example.org")
    neu = _einrichten(_client(andere.user), org, browser)
    assert neu.pk == geladen.pk
    assert push._abgeben(geladen, {"thema": "x"}, eilig=False, ttl=60) is False
    assert PushGeraet.objects.get().user == andere.user


@pytest.mark.parametrize("aktion", ["aendern", "entfernen"])
def test_befehl_wirkt_nicht_auf_das_geraet_der_naechsten_person(
    org: Any, mitglied: Any, make_member: Any, monkeypatch: pytest.MonkeyPatch, aktion: str
) -> None:
    """Die Kennung steht für den Browser: Wechselt die Person zwischen Laden und Schreiben, bleibt ihre Wahl unberührt."""
    client, browser = _client(mitglied.user), Browser()
    geladen = _einrichten(client, org, browser)
    andere = make_member(org, ["dashboard.view"], email="andere@example.org")
    _einrichten(_client(andere.user), org, browser)
    monkeypatch.setattr(push_befehle, "_geraet", lambda kontext: geladen)
    assert _post(client, org, aktion=aktion, geraet=str(geladen.pk), inhalt_zeigen=True).status_code == 404
    neu = PushGeraet.objects.get()
    assert (neu.pk, neu.user, neu.inhalt_zeigen) == (geladen.pk, andere.user, False)


def test_mitteilung_geht_nicht_an_die_naechste_person_im_selben_browser(
    org: Any, mitglied: Any, make_member: Any, monkeypatch: pytest.MonkeyPatch, dienst: Pushdienst
) -> None:
    """Die Anmeldung ist geprüft, die Mitteilung fertig, dann wechselt die Person: Sie geht nicht mehr hinaus."""
    browser = Browser()
    geraet = _einrichten(_client(mitglied.user), org, browser)
    andere = make_member(org, ["dashboard.view"], email="andere@example.org")
    naechste, echt = _client(andere.user), push.anmeldung_gilt

    def geprueft_dann_wechsel(sitzung: Any, user: Any) -> bool:
        gilt = echt(sitzung, user)
        monkeypatch.setattr(push, "anmeldung_gilt", echt)
        _einrichten(naechste, org, browser)
        return gilt

    notification = _melden(mitglied)
    dienst.anfragen.clear()
    monkeypatch.setattr(push, "anmeldung_gilt", geprueft_dann_wechsel)
    assert push._abgeben(geraet, push.nutzlast([notification], geraet), eilig=False, ttl=60) is False
    assert push.probe(str(geraet.pk), str(mitglied.user.pk)) is False, "auch die Probe gilt der Person"
    assert dienst.anfragen == [] and PushGeraet.objects.get().user == andere.user


def test_nur_eigene_geraete(org: Any, mitglied: Any, make_member: Any) -> None:
    geraet = _einrichten(_client(mitglied.user), org, Browser())
    fremd = _client(make_member(org, ["dashboard.view"], email="andere@example.org").user)
    for aktion in ("aendern", "entfernen", "probe"):
        assert _post(fremd, org, aktion=aktion, geraet=str(geraet.pk)).status_code == 404
    assert PushGeraet.objects.filter(pk=geraet.pk, inhalt_zeigen=False).exists()


def test_gast_erreicht_nur_das_eigene_geraet(org: Any, mitglied: Any) -> None:
    """Als Gast lässt sich nur das eigene Gerät einrichten; fremde sind weder zu sehen noch zu ändern."""
    fremdes = _einrichten(_client(mitglied.user), org, Browser(f"{ZIEL}mitglied"))
    gast = Membership.objects.create(
        user=cast(Any, UserFactory)(email="gast@example.org"), organization=org, is_guest=True
    )
    client = _client(gast.user)
    auskunft = client.get(_adresse(org))
    assert auskunft.status_code == 200 and auskunft.json()["geraet"] is None
    assert str(fremdes.pk) not in auskunft.content.decode()
    for aktion in ("aendern", "entfernen", "probe"):
        assert _post(client, org, aktion=aktion, geraet=str(fremdes.pk)).status_code == 404
    eigenes = _einrichten(client, org, Browser(f"{ZIEL}gast"))
    assert client.get(_adresse(org)).json()["geraet"] == str(eigenes.pk)
    assert PushGeraet.objects.get(pk=fremdes.pk).user == mitglied.user


def test_abmelden_und_sitzung_beenden_beenden_die_mitteilungen(org: Any, mitglied: Any) -> None:
    client = _client(mitglied.user)
    _einrichten(client, org, Browser())
    SessionService.forget(client.session.session_key)
    assert not PushGeraet.objects.exists()

    client = _client(mitglied.user)
    _einrichten(client, org, Browser())
    SessionService.revoke_session(mitglied.user, str(client.session.session_key))
    assert not PushGeraet.objects.exists()


def test_hoechstzahl_der_geraete(org: Any, mitglied: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(push, "HOECHSTENS_GERAETE", 2)
    kennungen = [_einrichten(_client(mitglied.user), org, Browser(f"{ZIEL}{i}")).pk for i in range(3)]
    assert {g.pk for g in PushGeraet.objects.all()} == set(kennungen[1:])


def test_abgeschaltet(org: Any, mitglied: Any, dienst: Pushdienst, settings: Any) -> None:
    client = _client(mitglied.user)
    _einrichten(client, org, Browser())
    settings.WEB_PUSH = False
    assert client.get(_adresse(org)).json() == {"angeboten": False}
    assert _post(client, org, aktion="einrichten", **Browser().abo()).status_code == 422
    _melden(mitglied)
    assert dienst.anfragen == []


def test_ab_werk_aus(settings: Any) -> None:
    """Die Dienste sitzen in den USA: Ohne Entscheidung des Betreibers gibt es kein Angebot."""
    if "WEB_PUSH" not in os.environ:
        assert einstellungen.WEB_PUSH is False
    compose = Path(einstellungen.BASE_DIR).parent / "docker-compose.yml"
    if compose.exists():
        assert "WEB_PUSH: ${WEB_PUSH:-false}" in compose.read_text(encoding="utf-8")
    del settings.WEB_PUSH
    assert push.aktiv() is False


def test_oeffentliche_demo_bietet_nichts_an(settings: Any) -> None:
    settings.DEMO_INSTANCE = True
    assert push.aktiv() is False


# -- Mitteilungen -----------------------------------------------------------------------------


def test_ohne_zustimmung_nur_art_und_organisation(org: Any, mitglied: Any, dienst: Pushdienst) -> None:
    browser = Browser()
    geraet = _einrichten(_client(mitglied.user), org, browser)
    notification = _melden(mitglied)

    (anfrage,) = dienst.anfragen
    daten = browser.lesen(anfrage.content)
    assert (daten["titel"], daten["text"]) == ("Aufgabe zugewiesen", org.name)
    assert "Haushaltsrede" not in json.dumps(daten, ensure_ascii=False)
    assert daten["ziel"] == f"/work/org/tasks/1/?ansicht=liste&benachrichtigung={notification.pk}#kommentare"
    assert daten["organisation"] == org.slug and daten["ungelesen"] == 1
    assert anfrage.headers["Topic"] == daten["thema"] and len(daten["thema"]) == 32
    geraet.refresh_from_db()
    assert geraet.zuletzt_am is not None


def test_mit_zustimmung_titel_und_text(org: Any, mitglied: Any, dienst: Pushdienst) -> None:
    client, browser = _client(mitglied.user), Browser()
    geraet = _einrichten(client, org, browser)
    assert _post(client, org, aktion="aendern", geraet=str(geraet.pk), inhalt_zeigen=True).json()["inhalt_zeigen"]
    _melden(mitglied, message="Zeile eins\n\nZeile zwei " + "x" * 400)
    daten = browser.lesen(dienst.anfragen[0].content)
    assert daten["titel"] == "Haushaltsrede schreiben"
    assert daten["text"].startswith("Zeile eins Zeile zwei xxx") and len(daten["text"]) == push.TEXT_HOECHSTENS


@pytest.mark.parametrize("link", ["", "https://example.org/x", "//example.org/x", "/\\example.org"])
def test_ziel_bleibt_in_mandari(org: Any, mitglied: Any, dienst: Pushdienst, link: str) -> None:
    browser = Browser()
    _einrichten(_client(mitglied.user), org, browser)
    notification = _melden(mitglied, link=link)
    ziel = browser.lesen(dienst.anfragen[0].content)["ziel"]
    assert ziel == f"/work/{org.slug}/notifications/?benachrichtigung={notification.pk}"


def test_mitteilungen_zum_selben_gegenstand_ersetzen_sich(org: Any, mitglied: Any, dienst: Pushdienst) -> None:
    _einrichten(_client(mitglied.user), org, Browser())
    kennung = "3f0a1c52-0000-4000-8000-000000000001"
    for art, metadata in (
        (NotificationType.TERMIN_EINLADUNG, {"termin_id": kennung}),
        (NotificationType.TERMIN_EINLADUNG, {"termin_id": kennung}),
        (NotificationType.TERMIN_EINLADUNG, {}),
    ):
        _melden(mitglied, notification_type=art, metadata=metadata)
    themen = [anfrage.headers["Topic"] for anfrage in dienst.anfragen]
    assert themen[0] == themen[1] != themen[2]


def test_jedes_geraet_bekommt_die_mitteilung(org: Any, mitglied: Any, dienst: Pushdienst) -> None:
    for i in range(2):
        _einrichten(_client(mitglied.user), org, Browser(f"{ZIEL}{i}"))
    _melden(mitglied)
    assert {str(anfrage.url) for anfrage in dienst.anfragen} == {f"{ZIEL}0", f"{ZIEL}1"}


def test_vorgabe_nur_persoenliches_und_eiliges(org: Any, mitglied: Any, dienst: Pushdienst) -> None:
    assert set(CONFIGURABLE_TYPES) | {"registration_request"} >= PUSH_VORGABE
    _einrichten(_client(mitglied.user), org, Browser())
    _melden(mitglied, notification_type=NotificationType.MEMBER_JOINED)
    assert dienst.anfragen == []
    prefs, _ = NotificationPreference.objects.get_or_create(membership=mitglied)
    prefs.type_settings = {"member_joined": {"push": True}, "task_assigned": {"push": False}}
    prefs.save()
    _melden(mitglied)
    assert dienst.anfragen == []
    _melden(mitglied, notification_type=NotificationType.MEMBER_JOINED)
    assert len(dienst.anfragen) == 1
    prefs.push_enabled = False
    prefs.save()
    _melden(mitglied, notification_type=NotificationType.MEMBER_JOINED)
    assert len(dienst.anfragen) == 1


def test_erinnerungen_wecken_das_geraet(org: Any, mitglied: Any, dienst: Pushdienst) -> None:
    _einrichten(_client(mitglied.user), org, Browser())
    _melden(mitglied)
    _melden(mitglied, notification_type=NotificationType.MEETING_REMINDER)
    assert [anfrage.headers["Urgency"] for anfrage in dienst.anfragen] == ["normal", "high"]


def test_beendete_sitzung_bekommt_nichts_mehr(org: Any, mitglied: Any, dienst: Pushdienst) -> None:
    client = _client(mitglied.user)
    _einrichten(client, org, Browser())
    # Sitzung läuft ab, ohne dass jemand sie beendet: Der Eintrag der Geräteliste steht noch
    Session.objects.filter(session_key=client.session.session_key).delete()
    assert UserSession.objects.filter(user=mitglied.user).exists()
    _melden(mitglied)
    assert dienst.anfragen == []
    assert not PushGeraet.objects.exists()


def test_aufraeumen_loescht_geraete_ohne_gueltige_anmeldung(org: Any, mitglied: Any) -> None:
    """Auch ohne neue Benachrichtigung bleibt das Abonnement einer abgelaufenen Anmeldung nicht liegen."""
    gueltig, abgelaufen, beendet = (_client(mitglied.user) for _ in range(3))
    bleibt = _einrichten(gueltig, org, Browser(f"{ZIEL}1"))
    _einrichten(abgelaufen, org, Browser(f"{ZIEL}2"))
    _einrichten(beendet, org, Browser(f"{ZIEL}3"))
    sitzungen = Session.objects.filter
    sitzungen(session_key=abgelaufen.session.session_key).update(expire_date=timezone.now() - timedelta(minutes=1))
    sitzungen(session_key=beendet.session.session_key).delete()
    assert push_geraete_aufraeumen.func() == {"geloescht": 2}
    assert list(PushGeraet.objects.values_list("pk", flat=True)) == [bleibt.pk]
    call_command("benachrichtigungen_versenden")
    assert PushGeraet.objects.count() == 1


def test_seite_nennt_ein_merkmal_der_anmeldung(org: Any, mitglied: Any) -> None:
    """Daran erkennt der Browser eine neue Anmeldung im selben Tab; der Sitzungsschlüssel steht nicht in der Seite."""

    def merkmal(client: Client) -> str:
        html = client.get(f"/work/{org.slug}/").content.decode()
        assert str(client.session.session_key) not in html
        treffer = re.search(r'data-anmeldung="([0-9a-f]{16})"', html)
        assert treffer
        return treffer[1]

    client = _client(mitglied.user)
    erstes = merkmal(client)
    assert merkmal(client) == erstes
    client.logout()
    client.force_login(mitglied.user)
    assert merkmal(client) != erstes


def test_geaendertes_passwort_beendet_die_mitteilungen(org: Any, mitglied: Any, dienst: Pushdienst) -> None:
    _einrichten(_client(mitglied.user), org, Browser())
    mitglied.user.set_password("Ein-anderes-Passwort-2026")
    mitglied.user.save()
    _melden(mitglied)
    assert dienst.anfragen == [] and not PushGeraet.objects.exists()


def test_eigener_passwortwechsel_beendet_nur_die_anderen_geraete(
    org: Any, mitglied: Any, dienst: Pushdienst, rf: Any
) -> None:
    """Wer das Passwort in mandari ändert, bleibt hier angemeldet, also auch dieses Gerät; alle anderen enden."""
    hier, anderswo = _client(mitglied.user), _client(mitglied.user)
    geraet = _einrichten(hier, org, Browser(f"{ZIEL}hier"))
    _einrichten(anderswo, org, Browser(f"{ZIEL}anderswo"))
    mitglied.user.set_password("Ein-anderes-Passwort-2026")
    mitglied.user.save()
    anfrage = rf.post("/")
    anfrage.session, anfrage.user = hier.session, mitglied.user
    SessionService.keep_session_after_password_change(anfrage, mitglied.user)
    anfrage.session.save()
    _melden(mitglied)
    assert [str(a.url) for a in dienst.anfragen] == [f"{ZIEL}hier"]
    assert PushGeraet.objects.get() == geraet


def test_erloschenes_abonnement_entfernt_das_geraet(org: Any, mitglied: Any, dienst: Pushdienst) -> None:
    _einrichten(_client(mitglied.user), org, Browser())
    dienst.status = 410
    _melden(mitglied)
    assert not PushGeraet.objects.exists()


def test_probe(org: Any, mitglied: Any, dienst: Pushdienst) -> None:
    client, browser = _client(mitglied.user), Browser()
    geraet = _einrichten(client, org, browser)
    assert _post(client, org, aktion="probe", geraet=str(geraet.pk)).status_code == 200
    assert browser.lesen(dienst.anfragen[0].content)["probe"] is True


# -- Mit Worker -------------------------------------------------------------------------------


def test_fehler_eines_pushdiensts_wiederholt_nur_dieses_geraet(
    org: Any, mitglied: Any, dienst: Pushdienst, journal: JournalBackend
) -> None:
    for i in range(2):
        _einrichten(_client(mitglied.user), org, Browser(f"{ZIEL}{i}"))
    _melden(mitglied)
    assert dienst.anfragen == [], "nie in der Anfrage"
    auftraege = TaskRow.objects.filter(task_path__endswith="push_an_geraet")
    assert auftraege.count() == 2
    dienst.status = 503
    run_pending(["mail"], limit=1)
    dienst.status = 201
    run_pending(["mail"])
    assert [str(anfrage.url)[-1] for anfrage in dienst.anfragen] in (["0", "1"], ["1", "0"])
    assert sorted(auftraege.values_list("status", flat=True)) == ["erledigt", "wartend"]


def test_gelesen_vor_dem_versand(org: Any, mitglied: Any, dienst: Pushdienst, journal: JournalBackend) -> None:
    _einrichten(_client(mitglied.user), org, Browser())
    _melden(mitglied).mark_as_read()  # type: ignore[no-untyped-call]
    run_pending(["mail"])
    assert dienst.anfragen == []


def test_ausgetreten_vor_dem_versand(org: Any, mitglied: Any, dienst: Pushdienst, journal: JournalBackend) -> None:
    _einrichten(_client(mitglied.user), org, Browser())
    _melden(mitglied)
    mitglied.is_active = False
    mitglied.save()
    run_pending(["mail"])
    assert dienst.anfragen == []


def test_veraltete_mitteilung_geht_nicht_mehr_hinaus(org: Any, mitglied: Any, dienst: Pushdienst) -> None:
    geraet = _einrichten(_client(mitglied.user), org, Browser())
    dienst.anfragen.clear()
    notification = _melden(mitglied, notification_type=NotificationType.MEMBER_JOINED)
    prefs, _ = NotificationPreference.objects.get_or_create(membership=mitglied)
    prefs.type_settings = {"member_joined": {"push": True}}
    prefs.save()
    jetzt = timezone.now()
    assert push.an_geraet(str(geraet.pk), [str(notification.pk)], jetzt - timedelta(seconds=1)) is False
    assert push.an_geraet(str(geraet.pk), [str(notification.pk)], jetzt + timedelta(minutes=5)) is True
    assert 0 < int(dienst.anfragen[0].headers["TTL"]) <= 300


def _ruhezeit(mitglied: Any) -> NotificationPreference:
    """Ruhezeit, die gerade läuft und in etwa einer Stunde endet."""
    lokal = timezone.localtime()
    prefs, _ = NotificationPreference.objects.update_or_create(
        membership=mitglied,
        defaults={
            "quiet_hours_enabled": True,
            "quiet_hours_start": (lokal - timedelta(hours=1)).time(),
            "quiet_hours_end": (lokal + timedelta(hours=1)).time(),
        },
    )
    return prefs


def test_ruhezeit_eine_mitteilung_danach(org: Any, mitglied: Any, dienst: Pushdienst, journal: JournalBackend) -> None:
    browser = Browser()
    _einrichten(_client(mitglied.user), org, browser)
    prefs = _ruhezeit(mitglied)
    gelesen = _melden(mitglied)
    _melden(mitglied, title="Zweite")
    _melden(mitglied, title="Dritte")
    gelesen.mark_as_read()  # type: ignore[no-untyped-call]
    (auftrag,) = TaskRow.objects.filter(task_path__contains="push_")
    assert auftrag.task_path.endswith("push_nach_ruhezeit") and auftrag.run_after > timezone.now()
    run_pending(["mail"])
    assert dienst.anfragen == []

    prefs.quiet_hours_enabled = False
    prefs.save()
    TaskRow.objects.filter(pk=auftrag.pk).update(run_after=timezone.now() - timedelta(seconds=1))
    run_pending(["mail"])
    run_pending(["mail"])
    (anfrage,) = dienst.anfragen
    daten = browser.lesen(anfrage.content)
    assert (daten["titel"], daten["text"]) == ("2 neue Benachrichtigungen", org.name)
    assert daten["ziel"] == f"/work/{org.slug}/notifications/"


def test_ruhezeit_sammelt_auch_gleichzeitiges_aber_nichts_von_vorher(
    org: Any, mitglied: Any, dienst: Pushdienst, journal: JournalBackend
) -> None:
    """Zwei entstehen gleichzeitig, und die spätere merkt den Auftrag vor: Die frühere fehlt trotzdem nicht."""
    browser = Browser()
    _einrichten(_client(mitglied.user), org, browser)
    prefs = _ruhezeit(mitglied)
    _melden(mitglied, title="Spätere")
    frueher, vorher = _melden(mitglied, title="Frühere"), _melden(mitglied, title="Vor der Ruhezeit")
    jetzt = timezone.now()
    Notification.objects.filter(pk=frueher.pk).update(created_at=jetzt - timedelta(seconds=30))
    Notification.objects.filter(pk=vorher.pk).update(created_at=jetzt - timedelta(minutes=70))
    prefs.quiet_hours_enabled = False
    prefs.save()
    TaskRow.objects.update(run_after=jetzt - timedelta(seconds=1))
    run_pending(["mail"])
    run_pending(["mail"])
    (anfrage,) = dienst.anfragen
    assert browser.lesen(anfrage.content)["titel"] == "2 neue Benachrichtigungen"


def test_ruhezeit_beginnt_vor_dem_versand(
    org: Any, mitglied: Any, dienst: Pushdienst, journal: JournalBackend, settings: Any
) -> None:
    _einrichten(_client(mitglied.user), org, Browser())
    notification = _melden(mitglied)
    prefs = _ruhezeit(mitglied)
    run_pending(["mail"])
    assert dienst.anfragen == []
    (auftrag,) = TaskRow.objects.filter(task_path__endswith="push_an_geraet", status="wartend")
    assert auftrag.run_after > timezone.now()

    prefs.quiet_hours_enabled = False
    prefs.save()
    TaskRow.objects.filter(pk=auftrag.pk).update(run_after=timezone.now() - timedelta(seconds=1))
    run_pending(["mail"])
    assert len(dienst.anfragen) == 1, "nach der Ruhezeit"

    # Ohne Worker gibt es kein Danach
    settings.TASKS = {"default": {"BACKEND": "django.tasks.backends.immediate.ImmediateBackend"}}
    _ruhezeit(mitglied)
    geraet = PushGeraet.objects.get()
    assert not push.an_geraet(str(geraet.pk), [str(notification.pk)], timezone.now() + push.GILT)
    assert len(dienst.anfragen) == 1


def test_ruhezeit_ohne_worker_bleibt_still(org: Any, mitglied: Any, dienst: Pushdienst) -> None:
    _einrichten(_client(mitglied.user), org, Browser())
    _ruhezeit(mitglied)
    _melden(mitglied)
    assert dienst.anfragen == []


# -- Einstellungsseite --------------------------------------------------------------------------


def test_einstellungen_nennen_weitere_geraete_und_entfernen_sie(org: Any, mitglied: Any) -> None:
    hier, dort = _client(mitglied.user), _client(mitglied.user)
    _einrichten(hier, org, Browser(f"{ZIEL}hier"))
    geraet = _einrichten(dort, org, Browser(f"{ZIEL}dort"))
    adresse = f"/work/{org.slug}/profile/notifications/"
    seite = hier.get(adresse).content.decode()
    assert 'data-testid="push-geraet"' in seite
    assert seite.count("Firefox auf Windows PC</span>") == 1 and str(geraet.pk) in seite
    antwort = hier.post(adresse, {"geraet_entfernen": str(geraet.pk)})
    assert antwort.status_code == 302
    assert not PushGeraet.objects.filter(pk=geraet.pk).exists()
    assert PushGeraet.objects.count() == 1
