# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Push-Mitteilungen auf Geräten (Issue #1987): einrichten je Anmeldung, was wann kommt, was der Sperrbildschirm zeigt und
wann nichts mehr kommt.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest
from django.contrib.sessions.models import Session
from django.tasks import task_backends
from django.test import Client
from django.utils import timezone

from apps.accounts.models import UserSession
from apps.accounts.services import SessionService
from apps.events.models import Task as TaskRow
from apps.events.task_runner import run_pending
from apps.events.tasks_backend import JournalBackend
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


def test_nur_eigene_geraete(org: Any, mitglied: Any, make_member: Any) -> None:
    geraet = _einrichten(_client(mitglied.user), org, Browser())
    fremd = _client(make_member(org, ["dashboard.view"], email="andere@example.org").user)
    for aktion in ("aendern", "entfernen", "probe"):
        assert _post(fremd, org, aktion=aktion, geraet=str(geraet.pk)).status_code == 404
    assert PushGeraet.objects.filter(pk=geraet.pk, inhalt_zeigen=False).exists()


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


def test_geaendertes_passwort_beendet_die_mitteilungen(org: Any, mitglied: Any, dienst: Pushdienst) -> None:
    _einrichten(_client(mitglied.user), org, Browser())
    mitglied.user.set_password("Ein-anderes-Passwort-2026")
    mitglied.user.save()
    _melden(mitglied)
    assert dienst.anfragen == [] and not PushGeraet.objects.exists()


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


def test_ruhezeit_ohne_worker_bleibt_still(org: Any, mitglied: Any, dienst: Pushdienst) -> None:
    _einrichten(_client(mitglied.user), org, Browser())
    _ruhezeit(mitglied)
    _melden(mitglied)
    assert dienst.anfragen == []


# -- Einstellungsseite --------------------------------------------------------------------------


def test_einstellungen_nennen_weitere_geraete_und_entfernen_sie(org: Any, mitglied: Any) -> None:
    org.work_new_design = True
    org.save(update_fields=["work_new_design"])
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
