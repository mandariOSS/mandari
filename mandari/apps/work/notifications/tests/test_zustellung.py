# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zustellung von Benachrichtigungen per E-Mail (Issue #1987): sofort, gesammelt, Ruhezeit, Zusammenfassung, Abbestellen.
"""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta
from email import policy
from typing import Any, cast
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
from django.core import mail
from django.core.management import call_command
from django.tasks import task_backends
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.common import mail as maildienst
from apps.common.mail import Mail
from apps.common.models import MailOutbox
from apps.common.tests.factories import OrganizationFactory
from apps.events.models import Task as TaskRow
from apps.events.task_runner import run_pending
from apps.events.tasks_backend import JournalBackend
from apps.tenants.models import Membership
from apps.work.background_tasks import benachrichtigungsmail_zustellen
from apps.work.notifications import zustellung
from apps.work.notifications.models import (
    ANNOUNCEMENT_WITHDRAWN_KEY,
    Notification,
    NotificationPreference,
    NotificationType,
)
from apps.work.notifications.services import NotificationHub
from apps.work.organization import services as organisation_services

pytestmark = pytest.mark.django_db

BERLIN = ZoneInfo("Europe/Berlin")


@pytest.fixture
def journal(settings: Any) -> JournalBackend:
    settings.TASKS = {
        "default": {**settings.TASKS["default"], "BACKEND": "apps.events.tasks_backend.JournalBackend"},
    }
    settings.WORK_BENACHRICHTIGUNG_BUENDELN_MINUTEN = 10
    backend = task_backends["default"]
    assert isinstance(backend, JournalBackend)
    return backend


@pytest.fixture
def mitglied(org: Any, make_member: Any) -> Any:
    return make_member(org, ["dashboard.view"], email="empfaengerin@example.org")


def _melden(mitglied: Any, titel: str = "Neue Aufgabe", **mehr: Any) -> Notification:
    notification = NotificationHub.send(
        recipient=mitglied,
        notification_type=mehr.pop("art", NotificationType.TASK_ASSIGNED),
        title=titel,
        message=mehr.pop("text", f"{titel}: bitte ansehen"),
        **mehr,
    )
    assert notification is not None
    notification.refresh_from_db()
    return notification


def _prefs(mitglied: Any, **werte: Any) -> NotificationPreference:
    prefs, _ = NotificationPreference.objects.update_or_create(membership=mitglied, defaults=werte)
    prefs.refresh_from_db()
    return prefs


def _faellig_machen(mitglied: Any) -> None:
    Notification.objects.filter(recipient=mitglied, email_buendel__isnull=True, email_ab__isnull=False).update(
        email_ab=timezone.now() - timedelta(seconds=1)
    )


# -- Zeitpunkte -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("jetzt", "ende"),
    [
        (datetime(2026, 12, 23, 21, 59, tzinfo=BERLIN), None),
        (datetime(2026, 12, 23, 22, 0, tzinfo=BERLIN), datetime(2026, 12, 24, 7, 0, tzinfo=BERLIN)),
        (datetime(2026, 12, 24, 3, 0, tzinfo=BERLIN), datetime(2026, 12, 24, 7, 0, tzinfo=BERLIN)),
        (datetime(2026, 12, 24, 7, 0, tzinfo=BERLIN), None),
        # Umstellung auf Winterzeit in der Nacht: 07:00 Ortszeit bleibt 07:00
        (datetime(2026, 10, 24, 23, 0, tzinfo=BERLIN), datetime(2026, 10, 25, 7, 0, tzinfo=BERLIN)),
    ],
)
def test_ende_der_ruhezeit_ueber_mitternacht(jetzt: datetime, ende: datetime | None) -> None:
    prefs = NotificationPreference(quiet_hours_enabled=True, quiet_hours_start=time(22), quiet_hours_end=time(7))
    assert zustellung.ruhezeit_ende(prefs, jetzt) == ende
    prefs.quiet_hours_enabled = False
    assert zustellung.ruhezeit_ende(prefs, jetzt) is None


def test_grenzen_der_ruhezeit() -> None:
    prefs = NotificationPreference(quiet_hours_enabled=True, quiet_hours_start=time(22), quiet_hours_end=time(7))
    grenzen = datetime(2026, 12, 23, 22, 0, tzinfo=BERLIN), datetime(2026, 12, 24, 7, 0, tzinfo=BERLIN)
    for jetzt in (grenzen[0], datetime(2026, 12, 24, 3, 0, tzinfo=BERLIN)):
        assert zustellung.ruhezeit(prefs, jetzt) == grenzen
    prefs.quiet_hours_start, prefs.quiet_hours_end = time(12), time(13)
    mittags = datetime(2026, 12, 23, 12, 0, tzinfo=BERLIN), datetime(2026, 12, 23, 13, 0, tzinfo=BERLIN)
    assert zustellung.ruhezeit(prefs, mittags[0] + timedelta(minutes=5)) == mittags


def test_ruhezeit_am_tag_und_mit_vorgabe_als_text() -> None:
    prefs = NotificationPreference(quiet_hours_enabled=True, quiet_hours_start=time(12), quiet_hours_end=time(13))
    mittag = datetime(2026, 12, 23, 12, 30, tzinfo=BERLIN)
    assert zustellung.ruhezeit_ende(prefs, mittag) == datetime(2026, 12, 23, 13, 0, tzinfo=BERLIN)
    assert zustellung.ruhezeit_ende(prefs, mittag + timedelta(hours=1)) is None
    # Frisch angelegt trägt das Modell die Vorgabe „22:00“ noch als Text
    frisch = NotificationPreference(quiet_hours_enabled=True)
    assert zustellung.ruhezeit_ende(frisch, datetime(2026, 12, 23, 23, 0, tzinfo=BERLIN)) == datetime(
        2026, 12, 24, 7, 0, tzinfo=BERLIN
    )


@pytest.mark.parametrize(
    ("digest", "jetzt", "termin"),
    [
        ("daily", datetime(2026, 12, 23, 6, 0, tzinfo=BERLIN), datetime(2026, 12, 23, 7, 30, tzinfo=BERLIN)),
        ("daily", datetime(2026, 12, 23, 7, 30, tzinfo=BERLIN), datetime(2026, 12, 24, 7, 30, tzinfo=BERLIN)),
        # 23.12.2026 ist ein Mittwoch, der nächste Montag der 28.12.
        ("weekly", datetime(2026, 12, 23, 6, 0, tzinfo=BERLIN), datetime(2026, 12, 28, 7, 30, tzinfo=BERLIN)),
        ("weekly", datetime(2026, 12, 28, 6, 0, tzinfo=BERLIN), datetime(2026, 12, 28, 7, 30, tzinfo=BERLIN)),
        ("weekly", datetime(2026, 12, 28, 8, 0, tzinfo=BERLIN), datetime(2027, 1, 4, 7, 30, tzinfo=BERLIN)),
    ],
)
def test_termin_der_zusammenfassung(digest: str, jetzt: datetime, termin: datetime) -> None:
    prefs = NotificationPreference(email_digest=digest)
    assert zustellung.naechste_zusammenfassung(prefs, jetzt) == termin
    # Endet die Ruhezeit später, kommt die Zusammenfassung mit ihrem Ende
    prefs.quiet_hours_enabled, prefs.quiet_hours_start, prefs.quiet_hours_end = True, time(22), time(8, 30)
    assert zustellung.naechste_zusammenfassung(prefs, jetzt) == termin.replace(hour=8, minute=30)


# -- Sofort und gesammelt ---------------------------------------------------------------------


def test_erste_mail_sofort_weitere_gesammelt(journal: JournalBackend, mitglied: Any) -> None:
    erste = _melden(mitglied, "Erste")
    zweite, dritte = _melden(mitglied, "Zweite"), _melden(mitglied, "Dritte", art=NotificationType.MEETING_UPDATED)

    assert erste.email_buendel == erste.pk
    assert zweite.email_buendel is None and zweite.email_ab == dritte.email_ab
    assert erste.email_ab is not None and zweite.email_ab == erste.email_ab + timedelta(minutes=10)
    assert run_pending() == 1, "nur die erste geht gleich hinaus"
    assert [m.subject for m in mail.outbox] == [f"Erste ({mitglied.organization.name})"]

    assert zustellung.buendeln() == {"mails": 0, "benachrichtigungen": 0, "gelesen": 0}, "noch nicht fällig"
    _faellig_machen(mitglied)
    assert zustellung.buendeln() == {"mails": 1, "benachrichtigungen": 2, "gelesen": 0}
    assert zustellung.buendeln()["mails"] == 0, "zugeordnet ist zugeordnet"
    assert run_pending() == 1

    sammlung = mail.outbox[1]
    assert sammlung.subject == f"2 neue Benachrichtigungen ({mitglied.organization.name})"
    assert "Zweite" in sammlung.body and "Dritte" in sammlung.body and "Erste" not in sammlung.body
    assert sammlung.body.index("Sitzungen und Termine") < sammlung.body.index("Aufgaben")
    assert not Notification.objects.filter(email_sent=False).exists()


def test_spaetere_wartet_auf_dieselbe_sammelmail_danach_beginnt_ein_neues_fenster(
    journal: JournalBackend, mitglied: Any
) -> None:
    erste = _melden(mitglied, "Erste")
    zweite = _melden(mitglied, "Zweite")
    Notification.objects.filter(pk=erste.pk).update(email_ab=timezone.now() - timedelta(minutes=9))
    Notification.objects.filter(pk=zweite.pk).update(email_ab=timezone.now() + timedelta(minutes=1))
    zweite.refresh_from_db()
    assert _melden(mitglied, "Dritte").email_ab == zweite.email_ab

    # Vor zwölf Minuten ging die letzte Mail: wieder sofort
    Notification.objects.filter(recipient=mitglied).update(email_ab=timezone.now() - timedelta(minutes=12))
    vierte = _melden(mitglied, "Vierte")
    assert vierte.email_buendel == vierte.pk


def test_ohne_worker_oder_mit_null_minuten_geht_jede_mail_einzeln(settings: Any, mitglied: Any) -> None:
    _melden(mitglied, "Erste")
    _melden(mitglied, "Zweite")
    assert len(mail.outbox) == 2, "ohne Zeitplan wartet nichts"

    settings.TASKS = {
        "default": {**settings.TASKS["default"], "BACKEND": "apps.events.tasks_backend.JournalBackend"},
    }
    settings.WORK_BENACHRICHTIGUNG_BUENDELN_MINUTEN = 0
    dritte, vierte = _melden(mitglied, "Dritte"), _melden(mitglied, "Vierte")
    assert dritte.email_buendel == dritte.pk and vierte.email_buendel == vierte.pk


def test_in_mandari_gelesenes_steht_in_keiner_mail(journal: JournalBackend, mitglied: Any) -> None:
    erste = _melden(mitglied, "Erste")
    zweite, _dritte = _melden(mitglied, "Zweite"), _melden(mitglied, "Dritte")
    erste.mark_as_read()  # type: ignore[no-untyped-call]
    zweite.mark_as_read()  # type: ignore[no-untyped-call]
    assert run_pending() == 1
    assert mail.outbox == [], "vor dem Versand gelesen"

    _faellig_machen(mitglied)
    assert zustellung.buendeln() == {"mails": 1, "benachrichtigungen": 1, "gelesen": 1}
    run_pending()
    assert [m.subject for m in mail.outbox] == [f"Dritte ({mitglied.organization.name})"], "allein wie eine einzelne"


def test_zwischen_buendeln_und_versand_gelesen(journal: JournalBackend, mitglied: Any) -> None:
    _prefs(mitglied, email_digest="daily")
    erste, _zweite = _melden(mitglied, "Erste"), _melden(mitglied, "Zweite")
    _faellig_machen(mitglied)
    zustellung.buendeln()
    erste.mark_as_read()  # type: ignore[no-untyped-call]
    run_pending()
    assert len(mail.outbox) == 1 and "Erste" not in mail.outbox[0].body
    erste.refresh_from_db()
    assert not erste.email_sent and erste.email_ab is None


def test_zurueckgezogene_ankuendigung_kommt_nicht_per_mail(mitglied: Any) -> None:
    _prefs(mitglied, email_digest="daily")
    ankuendigung = _melden(mitglied, "Neues", art=NotificationType.ANNOUNCEMENT)
    ankuendigung.metadata = {ANNOUNCEMENT_WITHDRAWN_KEY: "2026-12-23T08:00:00+01:00"}
    ankuendigung.save(update_fields=["metadata"])
    _faellig_machen(mitglied)
    zustellung.buendeln()
    assert mail.outbox == []


# -- Ruhezeit und Zusammenfassung -------------------------------------------------------------


def _ruhezeit_laeuft(mitglied: Any, **werte: Any) -> None:
    jetzt = timezone.localtime()
    _prefs(
        mitglied,
        quiet_hours_enabled=True,
        quiet_hours_start=(jetzt - timedelta(hours=1)).time().replace(second=0, microsecond=0),
        quiet_hours_end=(jetzt + timedelta(hours=1)).time().replace(second=0, microsecond=0),
        **werte,
    )


def test_ruhezeit_verschiebt_statt_zu_verwerfen(journal: JournalBackend, mitglied: Any) -> None:
    _ruhezeit_laeuft(mitglied)
    erste, zweite = _melden(mitglied, "Erste"), _melden(mitglied, "Zweite")
    assert erste.email_ab is not None and erste.email_ab > timezone.now()
    assert erste.email_ab == zweite.email_ab and not TaskRow.objects.exists()

    _prefs(mitglied, quiet_hours_enabled=False)
    _faellig_machen(mitglied)
    zustellung.buendeln()
    run_pending()
    assert len(mail.outbox) == 1 and "Erste" in mail.outbox[0].body and "Zweite" in mail.outbox[0].body


@pytest.mark.parametrize("digest", ["instant", "daily"])
def test_ruhezeit_beginnt_vor_dem_versand(journal: JournalBackend, mitglied: Any, digest: str) -> None:
    """Der Auftrag wartete länger als gedacht: In der Ruhezeit geht auch er nicht mehr hinaus."""
    _prefs(mitglied, email_digest=digest)
    _melden(mitglied, "Erste")
    if digest == "daily":
        _faellig_machen(mitglied)
        assert zustellung.buendeln()["mails"] == 1
    _ruhezeit_laeuft(mitglied, email_digest=digest)
    assert run_pending() == 1
    notification = Notification.objects.get()
    assert mail.outbox == [] and notification.email_buendel is None and not notification.email_sent
    assert notification.email_ab is not None and notification.email_ab > timezone.now()

    _prefs(mitglied, quiet_hours_enabled=False)
    _faellig_machen(mitglied)
    zustellung.buendeln()
    run_pending()
    assert len(mail.outbox) == 1


@pytest.mark.parametrize(
    ("digest", "betreff"), [("daily", "Tageszusammenfassung"), ("weekly", "Wochenzusammenfassung")]
)
def test_zusammenfassung_auch_ohne_worker_per_befehl(mitglied: Any, digest: str, betreff: str) -> None:
    _prefs(mitglied, email_digest=digest)
    for nummer in range(zustellung.HOECHSTENS_IN_MAIL + 2):
        _melden(mitglied, f"Meldung {nummer:02}")
    assert mail.outbox == []
    call_command("benachrichtigungen_versenden")
    assert mail.outbox == [], "noch nicht fällig"

    _faellig_machen(mitglied)
    call_command("benachrichtigungen_versenden")
    assert len(mail.outbox) == 1
    assert mail.outbox[0].subject.startswith(f"{betreff}: 27 Benachrichtigungen")
    assert "2 weitere Benachrichtigungen stehen in der Übersicht" in mail.outbox[0].body
    assert "Meldung 26" in mail.outbox[0].body and "Meldung 01" not in mail.outbox[0].body, "die neuesten"
    call_command("benachrichtigungen_versenden")
    assert len(mail.outbox) == 1


def test_ohne_worker_versucht_der_naechste_lauf_gescheitertes_erneut(org: Any, make_member: Any, mitglied: Any) -> None:
    zweites = make_member(org, ["dashboard.view"], email="zweite@example.org")
    _prefs(zweites, email_digest="daily")
    _melden(zweites, "Zusammenfassung")
    _faellig_machen(zweites)
    senden = zustellung.senden

    def gestoert(offen: Any, *args: Any, **kwargs: Any) -> None:
        if offen[0].recipient_id == mitglied.pk:
            raise ConnectionRefusedError
        senden(offen, *args, **kwargs)

    with mock.patch.object(zustellung, "senden", side_effect=gestoert):
        sofort = _melden(mitglied, "Sofort")
        assert sofort.email_buendel is not None and not sofort.email_sent
        assert zustellung.buendeln()["mails"] == 1, "eben erst gescheitert; die andere Person bekommt ihre Mail"
        spaeter = timezone.now() + zustellung.ERNEUT_NACH + timedelta(seconds=1)
        assert zustellung.buendeln(spaeter)["mails"] == 0, "wieder gescheitert, kein Abbruch"
    assert [m.to for m in mail.outbox] == [["zweite@example.org"]]

    zu_spaet = timezone.now() + zustellung.AUFGEBEN_NACH + timedelta(hours=1)
    assert zustellung.buendeln(zu_spaet)["mails"] == 0, "nach einem Tag gibt der Lauf auf"
    assert zustellung.buendeln(spaeter)["mails"] == 1
    assert mail.outbox[1].subject == f"Sofort ({org.name})"
    assert zustellung.buendeln(spaeter)["mails"] == 0


@pytest.mark.parametrize("anzahl", [1, 2])
def test_gibt_die_warteschlange_auf_kommt_eine_neue_mail(journal: JournalBackend, mitglied: Any, anzahl: int) -> None:
    """Der Mailserver war Stunden nicht erreichbar: Der Auftrag ist tot, die Benachrichtigungen sind es nicht."""
    _prefs(mitglied, email_digest="instant" if anzahl == 1 else "daily")
    for nummer in range(anzahl):
        _melden(mitglied, f"Meldung {nummer}")
    _faellig_machen(mitglied)
    zustellung.buendeln()
    spaeter = timezone.now() + zustellung.ERNEUT_NACH + timedelta(seconds=1)
    with mock.patch.object(zustellung, "senden", side_effect=ConnectionRefusedError):
        run_pending()
        assert TaskRow.objects.get().status == "wartend"
        assert zustellung.buendeln(spaeter)["mails"] == 0, "der Auftrag wiederholt es selbst"
        TaskRow.objects.update(max_attempts=2, run_after=timezone.now() - timedelta(seconds=1))
        run_pending()
    assert TaskRow.objects.get().status == "tot"
    assert zustellung.buendeln(spaeter) == {"mails": 1, "benachrichtigungen": anzahl, "gelesen": 0}
    assert run_pending() == 1
    assert len(mail.outbox) == 1
    assert zustellung.buendeln(spaeter)["mails"] == 0


def test_wartende_auftraege_halten_die_wiederaufnahme_nicht_auf(
    journal: JournalBackend, mitglied: Any, org: Any, make_member: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Die ältesten warten noch auf den Mailserver, der Auftrag einer jüngeren ist tot: Sie kommt trotzdem an die Reihe."""
    monkeypatch.setattr(zustellung, "EMPFAENGER_JE_LAUF", 1)
    _melden(mitglied, "Wartet noch")
    andere = make_member(org, ["dashboard.view"], email="andere@example.org")
    tot = _melden(andere, "Auftrag tot")
    TaskRow.objects.filter(idempotency_key__endswith=str(tot.pk)).update(status="tot")
    spaeter = timezone.now() + zustellung.ERNEUT_NACH + timedelta(seconds=1)
    assert zustellung.buendeln(spaeter) == {"mails": 1, "benachrichtigungen": 1, "gelesen": 0}
    tot.refresh_from_db()
    assert tot.email_buendel not in (None, tot.pk)


@pytest.mark.parametrize("werte", [{"email_digest": "never"}, {"email_enabled": False}])
def test_keine_mail_gewuenscht(mitglied: Any, werte: dict[str, Any]) -> None:
    _prefs(mitglied, **werte)
    assert _melden(mitglied).email_ab is None
    assert mail.outbox == []


def test_geaenderte_einstellung_zieht_vorgemerktes_mit(journal: JournalBackend, mitglied: Any) -> None:
    _prefs(mitglied, email_digest="weekly")
    aufgabe = _melden(mitglied, "Aufgabe")
    sitzung = _melden(mitglied, "Sitzung", art=NotificationType.MEETING_UPDATED)

    organisation_services.update_notification_preferences(
        mitglied, email_digest="instant", types={NotificationType.TASK_ASSIGNED.value: {"email": False}}
    )
    aufgabe.refresh_from_db()
    sitzung.refresh_from_db()
    assert aufgabe.email_ab is None, "Art abgestellt"
    assert sitzung.email_ab is not None and sitzung.email_ab <= timezone.now(), "mit dem nächsten Lauf"

    organisation_services.update_notification_preferences(mitglied, email_enabled=False)
    sitzung.refresh_from_db()
    assert sitzung.email_ab is None


def test_speichern_verschiebt_eine_faellige_zusammenfassung_nicht(journal: JournalBackend, mitglied: Any) -> None:
    _prefs(mitglied, email_digest="daily")
    _melden(mitglied)
    _faellig_machen(mitglied)
    organisation_services.update_notification_preferences(mitglied, email_digest="daily")
    assert zustellung.buendeln()["mails"] == 1

    Notification.objects.update(email_buendel=None)
    _ruhezeit_laeuft(mitglied)
    zustellung.neu_planen(mitglied)
    assert zustellung.buendeln()["mails"] == 0, "in der Ruhezeit wartet auch Fälliges"


def test_umstellung_vor_dem_sofortversand(journal: JournalBackend, mitglied: Any) -> None:
    notification = _melden(mitglied)
    _prefs(mitglied, email_digest="daily")
    run_pending()
    notification.refresh_from_db()
    assert mail.outbox == [] and notification.email_buendel is None
    assert notification.email_ab is not None and notification.email_ab > timezone.now()


# -- Bezug verloren ---------------------------------------------------------------------------


def test_sammelmail_im_postausgang_ohne_verlorenen_bezug(journal: JournalBackend, settings: Any, mitglied: Any) -> None:
    """Verliert die Person einen Bezug, während die Mail wartet, geht sie nicht hinaus; der Rest kommt neu."""
    settings.MAIL_QUEUE = ["work.benachrichtigung"]
    _prefs(mitglied, email_digest="daily")
    _melden(mitglied, "Bleibt")
    verloren = _melden(mitglied, "Verloren", metadata={"verloren": True})
    _faellig_machen(mitglied)
    zustellung.buendeln()
    assert run_pending(limit=1) == 1
    kennung = Notification.objects.values_list("email_buendel", flat=True).distinct().get()
    schluessel = f"work.benachrichtigung:buendel:{kennung}:2"
    assert benachrichtigungsmail_zustellen(schluessel)

    def verborgen(membership: Any, notification_type: str, metadata: Any) -> bool:
        return bool((metadata or {}).get("verloren"))

    with mock.patch.object(NotificationHub, "bezug_verborgen", side_effect=verborgen):
        run_pending()
        assert mail.outbox == [], "verworfen"
        assert zustellung.buendeln()["benachrichtigungen"] == 1
        run_pending()
    assert len(mail.outbox) == 1
    assert "Bleibt" in mail.outbox[0].body and "Verloren" not in mail.outbox[0].body
    verloren.refresh_from_db()
    assert not verloren.email_sent
    assert not benachrichtigungsmail_zustellen(schluessel), "das alte Bündel gibt es nicht mehr"
    assert not benachrichtigungsmail_zustellen("work.benachrichtigung:buendel:keine-kennung")


def test_abgebrochener_auftrag_hinterlaesst_keine_mail_im_postausgang(
    journal: JournalBackend, settings: Any, mitglied: Any
) -> None:
    """Sonst ginge beim nächsten Versuch der alte Inhalt hinaus, geprüft wären aber nur die übrigen Einträge."""
    settings.MAIL_QUEUE = ["work.benachrichtigung"]
    _prefs(mitglied, email_digest="daily")
    _melden(mitglied, "Bleibt")
    verloren = _melden(mitglied, "Verloren")
    _faellig_machen(mitglied)
    zustellung.buendeln()
    senden = maildienst.send

    def unterbrochen(**angaben: Any) -> None:
        senden(**angaben)
        raise RuntimeError("Prozess beendet")

    with mock.patch.object(maildienst, "send", side_effect=unterbrochen):
        run_pending(limit=1)
    assert not MailOutbox.objects.exists() and not Notification.objects.filter(email_sent=True).exists()

    verloren.mark_as_read()  # type: ignore[no-untyped-call]
    TaskRow.objects.filter(status="wartend").update(run_after=timezone.now() - timedelta(seconds=1))
    run_pending()
    assert len(mail.outbox) == 1
    assert "Bleibt" in mail.outbox[0].body and "Verloren" not in mail.outbox[0].body


def test_geloeschter_eintrag_einer_wartenden_sammelmail(journal: JournalBackend, settings: Any, mitglied: Any) -> None:
    settings.MAIL_QUEUE = ["work.benachrichtigung"]
    _prefs(mitglied, email_digest="daily")
    _melden(mitglied, "Bleibt")
    geloescht = _melden(mitglied, "Gelöscht")
    _faellig_machen(mitglied)
    zustellung.buendeln()
    run_pending(limit=1)
    geloescht.delete()
    run_pending()
    assert mail.outbox == []
    assert zustellung.buendeln()["benachrichtigungen"] == 1
    run_pending()
    assert len(mail.outbox) == 1 and "Gelöscht" not in mail.outbox[0].body


@pytest.mark.parametrize("anlass", ["gelesen", "abbestellt"])
def test_wartende_mail_im_postausgang_gelesen_oder_abbestellt(
    journal: JournalBackend, settings: Any, mitglied: Any, anlass: str
) -> None:
    settings.MAIL_QUEUE = ["work.benachrichtigung"]
    einzeln = _melden(mitglied, "Einzeln")
    aufgabe = _melden(mitglied, "Aufgabe")
    _melden(mitglied, "Sitzung", art=NotificationType.MEETING_UPDATED)
    assert run_pending(limit=1) == 1
    # Beide Mails liegen im Postausgang und warten, etwa auf den Mailserver
    TaskRow.objects.filter(status="wartend").update(run_after=timezone.now() + timedelta(hours=1))
    _faellig_machen(mitglied)
    zustellung.buendeln()
    assert run_pending(limit=1) == 1
    aufgabe.refresh_from_db()
    assert aufgabe.email_sent, "zum Versand angenommen"
    schluessel = [f"work.benachrichtigung:{einzeln.pk}", f"work.benachrichtigung:buendel:{aufgabe.email_buendel}:2"]
    assert all(benachrichtigungsmail_zustellen(eintrag) for eintrag in schluessel)

    if anlass == "gelesen":
        Notification.objects.filter(pk__in=[einzeln.pk, aufgabe.pk]).update(is_read=True)
    else:
        _prefs(mitglied, type_settings={NotificationType.TASK_ASSIGNED.value: {"email": False}})
    TaskRow.objects.filter(status="wartend").update(run_after=timezone.now() - timedelta(seconds=1))
    run_pending()
    assert mail.outbox == [], "beide verworfen"
    assert zustellung.buendeln() == {"mails": 1, "benachrichtigungen": 1, "gelesen": 0}, "der Rest kommt neu"
    run_pending()
    assert [m.subject for m in mail.outbox] == [f"Sitzung ({mitglied.organization.name})"]


@pytest.mark.parametrize("anzahl", [1, 2])
def test_ruhezeit_beginnt_waehrend_die_mail_im_postausgang_wartet(
    journal: JournalBackend, settings: Any, mitglied: Any, anzahl: int
) -> None:
    settings.MAIL_QUEUE = ["work.benachrichtigung"]
    digest = "instant" if anzahl == 1 else "daily"
    _prefs(mitglied, email_digest=digest)
    for nummer in range(anzahl):
        _melden(mitglied, f"Meldung {nummer}")
    if anzahl > 1:
        _faellig_machen(mitglied)
        zustellung.buendeln()
    assert run_pending(limit=1) == 1
    assert Notification.objects.filter(email_sent=True).count() == anzahl, "liegt im Postausgang"

    _ruhezeit_laeuft(mitglied, email_digest=digest)
    run_pending()
    assert mail.outbox == [] and not Notification.objects.filter(email_sent=True).exists()
    assert Notification.objects.filter(email_ab__gt=timezone.now()).count() == anzahl

    _prefs(mitglied, quiet_hours_enabled=False)
    _faellig_machen(mitglied)
    assert zustellung.buendeln()["benachrichtigungen"] == anzahl
    run_pending()
    assert len(mail.outbox) == 1 and all(f"Meldung {n}" in mail.outbox[0].body for n in range(anzahl))


def test_deaktivierte_person_bekommt_keine_zusammenfassung(mitglied: Any) -> None:
    _prefs(mitglied, email_digest="daily")
    _melden(mitglied)
    _faellig_machen(mitglied)
    mitglied.is_active = False
    mitglied.save(update_fields=["is_active"])
    zustellung.buendeln()
    assert mail.outbox == []


# -- Kopfzeilen und Abbestellen ---------------------------------------------------------------


def _link(nachricht: Any) -> str:
    treffer = re.fullmatch(r"<(https?://[^>]+)>", str(nachricht.extra_headers["List-Unsubscribe"]))
    assert treffer
    return treffer[1]


def _als_mail(nachricht: Any) -> Mail:
    return Mail(
        subject=nachricht.subject, body="", to=tuple(nachricht.to), headers=tuple(nachricht.extra_headers.items())
    )


def test_kopfzeilen_zum_abbestellen_und_ohne_abwesenheitsantwort(settings: Any, mitglied: Any) -> None:
    settings.SITE_URL = "https://mandari.example"
    _melden(mitglied, metadata={"task_id": "7"})
    nachricht = mail.outbox[0]
    kopf = nachricht.extra_headers
    assert kopf["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert kopf["Auto-Submitted"] == "auto-generated"
    assert kopf["References"] == "<task-7.work@mandari.example>"
    assert _link(nachricht) in nachricht.body

    # Der lange Link bleibt in einer Zeile und unkodiert, auch auf dem Weg über den Postausgang
    for roh in (nachricht.message(), Mail.from_bytes(_als_mail(nachricht).to_bytes()).to_email_message("a@b.de")):
        text = (roh if hasattr(roh, "as_bytes") else roh.message()).as_bytes(policy=policy.SMTP).decode()
        assert f"\r\nList-Unsubscribe: <{_link(nachricht)}>\r\n" in text


def test_abbestellen_mit_einem_klick_und_auf_der_seite(settings: Any, journal: JournalBackend, mitglied: Any) -> None:
    settings.SITE_URL = "http://testserver"
    _melden(mitglied, "Erste")
    run_pending()
    wartend = _melden(mitglied, "Zweite")
    adresse = _link(mail.outbox[0])
    # Wie ein Mailprogramm: ohne Anmeldung, ohne Cookies, mit CSRF-Prüfung
    client = Client(enforce_csrf_checks=True)

    seite = client.get(adresse)
    assert seite.status_code == 200 and mitglied.organization.name in seite.content.decode()
    assert seite["Cache-Control"] == "no-store" and "noindex" in seite["X-Robots-Tag"]
    prefs = NotificationPreference.objects.get(membership=mitglied)
    assert prefs.email_enabled and prefs.email_digest == "instant", "der Aufruf ändert nichts"

    assert client.post(adresse, {"wahl": "stündlich"}).status_code == 422
    antwort = client.post(adresse, {"wahl": "weekly"})
    assert "wöchentlich" in antwort.content.decode()
    prefs.refresh_from_db()
    assert prefs.email_enabled and prefs.email_digest == "weekly"
    wartend.refresh_from_db()
    assert wartend.email_ab is not None and timezone.localtime(wartend.email_ab).weekday() == 0

    assert client.post(adresse, {"List-Unsubscribe": "One-Click"}).status_code == 200
    prefs.refresh_from_db()
    wartend.refresh_from_db()
    assert not prefs.email_enabled and wartend.email_ab is None


@pytest.mark.parametrize("token", ["falsch", "ImZhbHNjaCI:abc"])
def test_ungueltiger_link(client: Client, token: str) -> None:
    antwort = client.get(reverse("work:benachrichtigung_abbestellen", kwargs={"token": token}))
    assert antwort.status_code == 404 and "Link ungültig" in antwort.content.decode()


def test_link_einer_geloeschten_mitgliedschaft(client: Client, mitglied: Any) -> None:
    pfad = zustellung.abbestell_link(mitglied).split("/work/", 1)[1]
    mitglied.delete()
    assert client.post(f"/work/{pfad}", {"wahl": "aus"}).status_code == 404


def test_link_wirkt_nur_auf_seine_mitgliedschaft(client: Client, org: Any, mitglied: Any, make_member: Any) -> None:
    """Weder dieselbe Person in einer anderen Organisation noch ein anderes Mitglied; Kennung austauschen geht nicht."""
    andere_org = cast(Any, OrganizationFactory)()
    gleiche_person = Membership.objects.create(user=mitglied.user, organization=andere_org)
    kollegin = make_member(org, ["dashboard.view"], email="kollegin@example.org")
    for person in (mitglied, gleiche_person, kollegin):
        _prefs(person, email_enabled=True, email_digest="instant")

    pfad = "/work/" + zustellung.abbestell_link(mitglied).split("/work/", 1)[1]
    antwort = client.post(pfad, {"wahl": "aus"})
    assert antwort.status_code == 200 and andere_org.name not in antwort.content.decode()
    stand = {p.pk: _prefs(p).email_enabled for p in (mitglied, gleiche_person, kollegin)}
    assert stand == {mitglied.pk: False, gleiche_person.pk: True, kollegin.pk: True}

    # Unterschrift des eigenen Links an die Kennung einer fremden Mitgliedschaft gehängt
    unterschrift = pfad.rstrip("/").rsplit(":", 1)[1]
    fremd = zustellung.abbestell_link(gleiche_person).rstrip("/").rsplit("/", 1)[1].rsplit(":", 1)[0]
    adresse = reverse("work:benachrichtigung_abbestellen", kwargs={"token": f"{fremd}:{unterschrift}"})
    assert client.post(adresse, {"wahl": "aus"}).status_code == 404
    assert _prefs(gleiche_person).email_enabled
