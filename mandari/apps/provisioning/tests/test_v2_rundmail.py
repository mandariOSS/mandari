# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Provisioning-API v2: Rundmail an alle Konten (Issue #1935).

Anzahlen ohne Adressen, Anlegen mit bestätigter Empfängerzahl und festgehaltenen Empfängern, Versand je Konto über
den Postausgang, Wiederholung ohne doppelte Mails (auch nach dem Aufräumen des Postausgangs), Konflikte, Prüfung der
Eingaben, Größengrenze, Prüfung vor dem Versand und Sicherheitsprotokoll.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from typing import Any, cast

import pytest
from django.core import mail as django_mail
from django.core.cache import cache
from django.tasks import task_backends
from django.test import Client

from apps.accounts import rundmail
from apps.accounts.models import Rundmail, RundmailEmpfaenger, SecurityAuditLog
from apps.common.models import MailOutbox, SiteSettings
from apps.common.tests.factories import UserFactory
from apps.events.task_runner import run_pending
from apps.events.tasks_backend import JournalBackend

pytestmark = pytest.mark.django_db

KEY = "test-provisioning-v2-schluessel"
URL = "/api/provisioning/v2/broadcasts/"
REF = "SH-2026-003"


@pytest.fixture(autouse=True)
def journal(settings: Any) -> Iterator[JournalBackend]:
    """Aufträge über das Journal: Rundmails gehen nur über den Postausgang."""
    settings.TASKS = {"default": {**settings.TASKS["default"], "BACKEND": "apps.events.tasks_backend.JournalBackend"}}
    cache.delete(SiteSettings.CACHE_KEY)
    backend = task_backends["default"]
    assert isinstance(backend, JournalBackend)
    yield backend
    cache.delete(SiteSettings.CACHE_KEY)


@pytest.fixture
def api(settings: Any) -> Client:
    settings.PROVISIONING_V2_API_KEY = KEY
    settings.PROVISIONING_V2_ALLOWED_NETWORKS = []
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    return Client(HTTP_AUTHORIZATION=f"Bearer {KEY}")


@pytest.fixture
def konten(db: Any) -> dict[str, Any]:
    """Zwei Konten mit bestätigter Adresse, je eines ohne Bestätigung und deaktiviert."""
    fabrik = cast(Any, UserFactory)
    return {
        "anna": fabrik(email="anna@example.org", email_verified=True),
        "bert": fabrik(email="bert@example.org", email_verified=True),
        "offen": fabrik(email="offen@example.org", email_verified=False),
        "aus": fabrik(email="aus@example.org", email_verified=True, is_active=False),
    }


def koerper(**abweichend: Any) -> dict[str, Any]:
    daten: dict[str, Any] = {
        "category": "sicherheit",
        "subject": "Sicherheitshinweis: Bitte Passwort ändern",
        "text": "Guten Tag,\n\nbitte ändern Sie Ihr Passwort.\n",
        "html": "<!DOCTYPE html><html><body><p>Guten Tag,</p><p>bitte ändern Sie Ihr Passwort.</p></body></html>",
        "reply_to": "security@example.org",
        "expected_recipients": 2,
        "requested_by": "betrieb@example.org",
    }
    daten.update(abweichend)
    return daten


def put(api: Client, daten: Any, ref: str = REF) -> Any:
    return api.put(f"{URL}{ref}", data=json.dumps(daten), content_type="application/json")


def _an(adresse: str) -> list[Any]:
    return [nachricht for nachricht in django_mail.outbox if adresse in nachricht.to]


# --- Zugang --------------------------------------------------------------------------------------------------------


def test_ohne_schluessel_abgeschaltet(client: Client, settings: Any) -> None:
    settings.PROVISIONING_V2_API_KEY = ""
    assert client.get(f"{URL}recipients").status_code == 404
    assert client.put(f"{URL}{REF}", data="{}", content_type="application/json").status_code == 404


def test_falscher_schluessel(api: Client) -> None:
    fremd = Client(HTTP_AUTHORIZATION="Bearer falsch")
    assert fremd.get(f"{URL}recipients").status_code == 401
    assert put(fremd, koerper()).status_code == 401
    assert not Rundmail.objects.exists()


# --- Anzahlen ------------------------------------------------------------------------------------------------------


def test_empfaenger_nur_anzahlen(api: Client, konten: dict[str, Any]) -> None:
    antwort = api.get(f"{URL}recipients")
    assert antwort.status_code == 200
    assert antwort.json() == {"count": 2, "unverified_count": 1}
    assert "example.org" not in antwort.content.decode()


# --- Anlegen und Versand -------------------------------------------------------------------------------------------


def test_anlegen_und_versand_je_konto(
    api: Client, konten: dict[str, Any], django_capture_on_commit_callbacks: Callable[..., Any]
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        antwort = put(api, koerper())
    assert antwort.status_code == 202
    daten = antwort.json()
    assert daten["created"] is True
    assert daten["status"] == "laeuft"
    assert daten["recipient_count"] == 2
    assert not django_mail.outbox, "Versand erst im Worker"

    run_pending()

    for name in ("anna", "bert"):
        [nachricht] = _an(f"{name}@example.org")
        assert nachricht.to == [f"{name}@example.org"], "je Konto eine eigene Mail"
        assert nachricht.subject == "Sicherheitshinweis: Bitte Passwort ändern"
        assert nachricht.reply_to == ["security@example.org"]
        assert "Passwort" in nachricht.body
        assert nachricht.alternatives and "<p>Guten Tag,</p>" in str(nachricht.alternatives[0][0])
    assert not _an("offen@example.org"), "unbestätigte Adresse bekommt nichts"
    assert not _an("aus@example.org"), "deaktiviertes Konto bekommt nichts"

    stand = api.get(f"{URL}{REF}").json()
    assert stand["status"] == "eingereiht"
    assert stand["queued_count"] == 2
    assert stand["skipped_count"] == 0
    assert stand["delivery"] == {"waiting": 0, "sent": 2, "failed": 0}
    assert stand["queued_at"]
    assert "example.org" not in json.dumps(stand)
    assert MailOutbox.objects.filter(kind=rundmail.MAILART, status=MailOutbox.Status.VERSENDET).count() == 2


def test_wiederholung_verschickt_nichts_doppelt(
    api: Client, konten: dict[str, Any], django_capture_on_commit_callbacks: Callable[..., Any]
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        put(api, koerper())
    run_pending()
    assert len(django_mail.outbox) == 2

    # auch wenn inzwischen ein Konto dazugekommen ist: die Kennung ist verschickt
    cast(Any, UserFactory)(email="neu@example.org", email_verified=True)
    with django_capture_on_commit_callbacks(execute=True):
        antwort = put(api, koerper())
    assert antwort.status_code == 200
    assert antwort.json()["created"] is False
    run_pending()
    assert len(django_mail.outbox) == 2
    assert Rundmail.objects.count() == 1


def test_einreihen_doppelt_gestartet_ohne_doppelte_mails(api: Client, konten: dict[str, Any]) -> None:
    """Zwei Aufträge für dieselbe Rundmail (Wiederholung, erneutes Anstoßen): je Konto eine Mail."""
    eintrag = Rundmail.objects.create(
        ref=REF, kategorie="betrieb", betreff="Wartung", text="Text", html="<p>Text</p>", empfaenger_anzahl=2
    )
    rundmail.festhalten(eintrag, [konten["anna"].pk, konten["bert"].pk])
    rundmail.starten(eintrag)
    rundmail.starten(eintrag)
    run_pending()
    assert sorted(adresse for nachricht in django_mail.outbox for adresse in nachricht.to) == [
        "anna@example.org",
        "bert@example.org",
    ]


def test_empfaenger_beim_anlegen_festgehalten(
    api: Client, konten: dict[str, Any], django_capture_on_commit_callbacks: Callable[..., Any]
) -> None:
    """Wer nach der Freigabe seine Adresse bestätigt, bekommt die Rundmail nicht (bestätigte Zahl bleibt Obergrenze)."""
    with django_capture_on_commit_callbacks(execute=True):
        put(api, koerper())
    konten["offen"].email_verified = True
    konten["offen"].save()
    run_pending()
    assert not _an("offen@example.org")
    assert len(django_mail.outbox) == 2
    stand = api.get(f"{URL}{REF}").json()
    assert (stand["recipient_count"], stand["queued_count"], stand["pending_count"]) == (2, 2, 0)


def test_wiederaufnahme_nach_aufraeumen_des_postausgangs(
    api: Client, konten: dict[str, Any], django_capture_on_commit_callbacks: Callable[..., Any]
) -> None:
    """Abbruch mitten im Lauf, Postausgang später aufgeräumt: eingereihte Konten bekommen keine zweite Mail."""
    daten = koerper()
    eintrag = Rundmail.objects.create(
        ref=REF,
        kategorie=daten["category"],
        betreff=daten["subject"],
        text=daten["text"],
        html=daten["html"],
        antwort_an=daten["reply_to"],
        empfaenger_anzahl=2,
    )
    rundmail.festhalten(eintrag, [konten["anna"].pk, konten["bert"].pk])
    erster, zweiter = RundmailEmpfaenger.objects.filter(rundmail=eintrag).order_by("pk")
    # Lauf bis zum ersten Konto, dann Abbruch (zweites Konto noch offen)
    RundmailEmpfaenger.objects.filter(pk=zweiter.pk).update(zustand=RundmailEmpfaenger.Zustand.EINGEREIHT)
    rundmail.einreihen.call(str(eintrag.pk))
    RundmailEmpfaenger.objects.filter(pk=zweiter.pk).update(zustand=RundmailEmpfaenger.Zustand.OFFEN)
    Rundmail.objects.filter(pk=eintrag.pk).update(status=Rundmail.Status.LAEUFT)
    run_pending()
    assert len(django_mail.outbox) == 1
    MailOutbox.objects.all().delete()  # wie purge() nach 14 Tagen

    with django_capture_on_commit_callbacks(execute=True):
        assert put(api, daten).status_code == 200
    run_pending()
    assert len(django_mail.outbox) == 2, "nur das offene Konto kommt dazu"
    assert sorted(a for nachricht in django_mail.outbox for a in nachricht.to) == [
        "anna@example.org",
        "bert@example.org",
    ]
    stand = api.get(f"{URL}{REF}").json()
    assert (stand["status"], stand["queued_count"], stand["skipped_count"]) == ("eingereiht", 2, 0)
    assert erster.pk != zweiter.pk


def test_zaehlung_bleibt_ueber_laeufe(api: Client, konten: dict[str, Any]) -> None:
    """Eingereiht zählt dauerhaft: ein später deaktiviertes Konto bleibt eingereiht, ein gelöschtes übersprungen."""
    eintrag = Rundmail.objects.create(
        ref=REF, kategorie="konto", betreff="Konto", text="Text", html="<p>Text</p>", empfaenger_anzahl=2
    )
    rundmail.festhalten(eintrag, [konten["anna"].pk, konten["bert"].pk])
    RundmailEmpfaenger.objects.filter(rundmail=eintrag, konto=konten["anna"]).update(
        zustand=RundmailEmpfaenger.Zustand.EINGEREIHT
    )
    konten["anna"].is_active = False
    konten["anna"].save()
    konten["bert"].delete()
    assert rundmail.einreihen.call(str(eintrag.pk)) == 0
    assert rundmail.zustaende(eintrag) == {"offen": 0, "eingereiht": 1, "uebersprungen": 1}


def test_zu_gross_fuer_den_postausgang(api: Client, konten: dict[str, Any], settings: Any) -> None:
    """Größere Mails schickte mail.send direkt, ohne Idempotenz: Schnittstelle lehnt ab, der Auftrag schickt nie."""
    settings.MAIL_QUEUE_MAX_BYTES = 100
    antwort = put(api, koerper())
    assert antwort.status_code == 400
    assert "html" in antwort.json()["fields"]
    assert not Rundmail.objects.exists()

    # Grenze erst nach dem Anlegen gesenkt: der Auftrag reiht nichts ein und schickt nichts direkt
    eintrag = Rundmail.objects.create(
        ref=REF, kategorie="betrieb", betreff="Wartung", text="T" * 120, html="<p>Text</p>", empfaenger_anzahl=2
    )
    rundmail.festhalten(eintrag, [konten["anna"].pk, konten["bert"].pk])
    assert rundmail.einreihen.call(str(eintrag.pk)) == 0
    assert not django_mail.outbox
    assert rundmail.zustaende(eintrag)["offen"] == 2


def test_einreihen_und_vermerk_nur_zusammen(api: Client, konten: dict[str, Any], monkeypatch: Any) -> None:
    """Abbruch nach dem Einreihen, vor dem Vermerk: auch die Zeile im Postausgang fehlt (eine Transaktion)."""
    eintrag = Rundmail.objects.create(
        ref=REF, kategorie="betrieb", betreff="Wartung", text="Text", html="<p>Text</p>", empfaenger_anzahl=2
    )
    rundmail.festhalten(eintrag, [konten["anna"].pk, konten["bert"].pk])
    vermerken = rundmail._vermerken

    def abbruch(eintrag: Any, zustand: str) -> None:
        if zustand == RundmailEmpfaenger.Zustand.EINGEREIHT:
            raise RuntimeError("Abbruch")
        vermerken(eintrag, zustand)

    monkeypatch.setattr(rundmail, "_vermerken", abbruch)
    with pytest.raises(RuntimeError):
        rundmail.einreihen.call(str(eintrag.pk))
    assert not MailOutbox.objects.exists()
    assert rundmail.zustaende(eintrag)["offen"] == 2

    monkeypatch.setattr(rundmail, "_vermerken", vermerken)
    assert rundmail.einreihen.call(str(eintrag.pk)) == 2
    assert MailOutbox.objects.count() == 2


def test_ohne_postausgang_schickt_der_auftrag_nie_direkt(api: Client, konten: dict[str, Any], settings: Any) -> None:
    eintrag = Rundmail.objects.create(
        ref=REF, kategorie="betrieb", betreff="Wartung", text="Text", html="<p>Text</p>", empfaenger_anzahl=2
    )
    rundmail.festhalten(eintrag, [konten["anna"].pk, konten["bert"].pk])
    settings.TASKS = {
        "default": {**settings.TASKS["default"], "BACKEND": "django.tasks.backends.immediate.ImmediateBackend"}
    }
    assert rundmail.einreihen.call(str(eintrag.pk)) == 0
    assert not django_mail.outbox
    assert rundmail.zustaende(eintrag)["offen"] == 2


def test_kennung_recipients_reserviert(api: Client, konten: dict[str, Any]) -> None:
    antwort = put(api, koerper(), ref="recipients")
    assert antwort.status_code == 400
    assert antwort.json()["fields"] == {"ref": "„recipients“ ist reserviert"}
    assert not Rundmail.objects.exists()


def test_anderer_inhalt_unter_derselben_kennung(
    api: Client, konten: dict[str, Any], django_capture_on_commit_callbacks: Callable[..., Any]
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        put(api, koerper())
    antwort = put(api, koerper(subject="Etwas anderes"))
    assert antwort.status_code == 409
    assert antwort.json()["error"] == "content_conflict"


def test_empfaengerzahl_geaendert(api: Client, konten: dict[str, Any]) -> None:
    antwort = put(api, koerper(expected_recipients=3))
    assert antwort.status_code == 409
    assert antwort.json()["error"] == "recipient_count_changed"
    assert antwort.json()["recipient_count"] == 2
    assert not Rundmail.objects.exists()


def test_ohne_empfaenger(api: Client) -> None:
    antwort = put(api, koerper(expected_recipients=1))
    assert antwort.status_code == 409
    assert antwort.json()["error"] == "no_recipients"


def test_ohne_postausgang_keine_rundmail(api: Client, konten: dict[str, Any], settings: Any) -> None:
    settings.TASKS = {
        "default": {**settings.TASKS["default"], "BACKEND": "django.tasks.backends.immediate.ImmediateBackend"}
    }
    antwort = put(api, koerper())
    assert antwort.status_code == 409
    assert antwort.json()["error"] == "queue_required"
    assert not Rundmail.objects.exists()
    assert not django_mail.outbox


@pytest.mark.parametrize(
    ("abweichend", "feld"),
    [
        ({"category": "werbung"}, "category"),
        ({"subject": "Zwei\nZeilen"}, "subject"),
        ({"subject": ""}, "subject"),
        ({"text": "   "}, "text"),
        ({"html": None}, "html"),
        ({"reply_to": "keine-adresse"}, "reply_to"),
        ({"reply_to": False}, "reply_to"),
        ({"requested_by": 0}, "requested_by"),
        ({"requested_by": ["x"]}, "requested_by"),
        ({"expected_recipients": True}, "expected_recipients"),
        ({"expected_recipients": 0}, "expected_recipients"),
        ({"unbekannt": 1}, "unbekannt"),
    ],
)
def test_pruefung_der_eingaben(api: Client, konten: dict[str, Any], abweichend: dict[str, Any], feld: str) -> None:
    antwort = put(api, koerper(**abweichend))
    assert antwort.status_code == 400
    assert antwort.json()["error"] == "validation"
    assert feld in antwort.json()["fields"]
    assert not Rundmail.objects.exists()


def test_wahlfreie_felder_fehlend_oder_leer(
    api: Client, konten: dict[str, Any], django_capture_on_commit_callbacks: Callable[..., Any]
) -> None:
    daten = koerper(reply_to=None, requested_by="")
    with django_capture_on_commit_callbacks(execute=True):
        assert put(api, daten).status_code == 202
    eintrag = Rundmail.objects.get(ref=REF)
    assert (eintrag.antwort_an, eintrag.angefordert_von) == ("", "")
    daten = koerper()
    del daten["reply_to"], daten["requested_by"]
    assert put(api, daten, ref="SH-2026-004").status_code == 202


def test_ungueltige_kennung_und_json(api: Client) -> None:
    assert put(api, koerper(), ref="..").status_code in (400, 404)
    assert put(api, koerper(), ref="a" * 65).json()["error"] == "validation"
    antwort = api.put(f"{URL}{REF}", data="{kein json", content_type="application/json")
    assert antwort.json()["error"] == "invalid_json"


def test_unbekannte_kennung(api: Client) -> None:
    antwort = api.get(f"{URL}UNBEKANNT")
    assert antwort.status_code == 404
    assert antwort.json() == {"error": "not_found"}


# --- Prüfung vor dem Versand und Protokoll -------------------------------------------------------------------------


def test_pruefung_vor_dem_versand(konten: dict[str, Any]) -> None:
    anna = konten["anna"]
    schluessel = rundmail.schluessel("00000000-0000-0000-0000-000000000001", anna.pk)
    assert rundmail.noch_zustellen(schluessel) is True
    anna.is_active = False
    anna.save()
    assert rundmail.noch_zustellen(schluessel) is False
    assert rundmail.noch_zustellen(rundmail.schluessel("x", konten["offen"].pk)) is False
    assert rundmail.noch_zustellen("konto.rundmail:x:keine-uuid") is False
    assert rundmail.noch_zustellen("work.benachrichtigung:1") is False


def test_deaktiviert_nach_dem_einreihen_bekommt_nichts(
    api: Client, konten: dict[str, Any], django_capture_on_commit_callbacks: Callable[..., Any]
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        put(api, koerper())
    # nur einreihen, noch nicht versenden: erst der Auftrag der Rundmail, dann Konto deaktivieren
    eintrag = Rundmail.objects.get(ref=REF)
    rundmail.einreihen.call(str(eintrag.pk))
    konten["bert"].is_active = False
    konten["bert"].save()
    run_pending()
    assert _an("anna@example.org")
    assert not _an("bert@example.org")


def test_sicherheitsprotokoll_ohne_inhalt(
    api: Client, konten: dict[str, Any], django_capture_on_commit_callbacks: Callable[..., Any]
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        put(api, koerper())
    [eintrag] = SecurityAuditLog.objects.filter(event="betrieb")
    assert eintrag.details["aktion"] == "rundmail"
    assert eintrag.details["ref"] == REF
    assert eintrag.details["empfaenger"] == 2
    assert "Passwort" not in json.dumps(eintrag.details)
