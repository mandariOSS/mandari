# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Geschäftsgang von Anträgen und Anfragen (Issue #1769): Fristen, Federführung, Stationen, Zwischenstand und Antwort.

Geprüft wird an den Befehlen (``apps/session/befehle/geschaeftsgang.py``, ``antraege.py``), die Oberfläche und
Schnittstelle gemeinsam nutzen, dazu die Seiten, die Erinnerungen und was nach außen geht (Ereignis, Prüfprotokoll).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.common.tests.factories import UserFactory
from apps.session import commands
from apps.session.api.einreichung import SESSION_TO_STATUS
from apps.session.models import (
    SessionApplication,
    SessionApplicationProgress,
    SessionApplicationStation,
    SessionAuditLog,
    SessionDelegation,
    SessionOrganization,
    SessionReminderLog,
    SessionResponsePeriod,
    SessionRole,
    SessionTenant,
    SessionUser,
)
from apps.session.services import geschaeftsgang_service, reminder_service

pytestmark = pytest.mark.django_db


@dataclass
class Welt:
    """Mandant mit drei Ämtern: Tiefbau führt, Kämmerei und Rechtsamt werden beteiligt."""

    tenant: SessionTenant
    tiefbau: SessionOrganization
    kaemmerei: SessionOrganization
    rechtsamt: SessionOrganization
    bearbeitung: SessionUser
    im_tiefbau: SessionUser
    in_kaemmerei: SessionUser
    leserin: SessionUser


def person(tenant: SessionTenant, mail_adresse: str, *aemter: SessionOrganization, **rechte: bool) -> SessionUser:
    user = cast(User, UserFactory(email=mail_adresse))  # type: ignore[no-untyped-call]
    session_user = SessionUser.objects.create(user=user, tenant=tenant, is_active=True)
    rolle = SessionRole.objects.create(tenant=tenant, name=f"Rolle {uuid.uuid4().hex[:8]}", **rechte)
    session_user.roles.add(rolle)
    session_user.departments.set(aemter)
    return session_user


@pytest.fixture
def welt() -> Welt:
    tenant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")
    dezernat = SessionOrganization.objects.create(tenant=tenant, name="Dezernat IV", organization_type="department")
    tiefbau, kaemmerei, rechtsamt = (
        SessionOrganization.objects.create(tenant=tenant, name=name, organization_type="department", parent=ueber)
        for name, ueber in (("Tiefbauamt", dezernat), ("Kämmerei", None), ("Rechtsamt", None))
    )
    return Welt(
        tenant=tenant,
        tiefbau=tiefbau,
        kaemmerei=kaemmerei,
        rechtsamt=rechtsamt,
        bearbeitung=person(tenant, "antraege@example.org", can_view_applications=True, can_process_applications=True),
        im_tiefbau=person(tenant, "tiefbau@example.org", tiefbau, can_view_applications=True),
        in_kaemmerei=person(tenant, "kaemmerei@example.org", kaemmerei, can_view_applications=True),
        leserin=person(tenant, "lesen@example.org", can_view_applications=True),
    )


def antrag(welt: Welt, **felder: Any) -> SessionApplication:
    werte = {
        "title": "Beleuchtung am Radweg",
        "application_type": "inquiry",
        "submitter_name": "Ortsrat Nord",
        "submitter_email": "ortsrat@example.org",
        **felder,
    }
    return SessionApplication.objects.create(tenant=welt.tenant, **werte)


def ruf(wer: SessionUser, name: str, inhalt: dict[str, Any], **anlagen: Any) -> Any:
    """Befehl wie aus der Oberfläche ausführen; liefert das Ergebnis mit Quittung oder Problem."""
    from django.contrib.auth.models import AnonymousUser
    from django.test import RequestFactory

    from apps.session.befehle import ausfuehren

    request = RequestFactory().post("/")
    request.user = wer.user or AnonymousUser()
    request.session = {}  # type: ignore[assignment]
    request.session_tenant = wer.tenant  # type: ignore[attr-defined]
    request.session_user = wer  # type: ignore[attr-defined]
    return ausfuehren(request, name, inhalt, **anlagen)


def geht(wer: SessionUser, name: str, inhalt: dict[str, Any], **anlagen: Any) -> Any:
    ergebnis = ruf(wer, name, inhalt, **anlagen)
    assert ergebnis.ok, ergebnis.meldung
    return ergebnis.quittung


def geht_nicht(wer: SessionUser, name: str, inhalt: dict[str, Any], status: int, teil: str = "") -> None:
    ergebnis = ruf(wer, name, inhalt)
    assert ergebnis.problem is not None
    assert ergebnis.problem.status == status, ergebnis.meldung
    assert teil in ergebnis.meldung


def gefuehrt(welt: Welt, **felder: Any) -> SessionApplication:
    """Antrag mit dem Tiefbauamt als federführendem Amt."""
    neu = antrag(welt, **felder)
    geht(
        welt.bearbeitung,
        "session.application.process",
        {"application": str(neu.pk), "lead_department": str(welt.tiefbau.pk)},
    )
    neu.refresh_from_db()
    return neu


def frist(welt: Welt, menge: int, einheit: str = "weeks", art: str = "", typ: str = "") -> SessionResponsePeriod:
    return SessionResponsePeriod.objects.create(
        tenant=welt.tenant, application_type=art, organization_type=typ, amount=menge, unit=einheit
    )


HEUTE_PLUS = {tage: (lambda t=tage: (timezone.localdate() + timedelta(days=t)).isoformat()) for tage in (-1, 5, 20, 40)}


# =============================================================================
# Antwortfristen
# =============================================================================


@pytest.mark.parametrize(
    ("eingang", "menge", "einheit", "ende"),
    [
        (date(2027, 1, 13), 6, "weeks", date(2027, 2, 24)),
        (date(2027, 1, 13), 10, "days", date(2027, 1, 23)),
        (date(2027, 1, 31), 1, "months", date(2027, 2, 28)),
        (date(2028, 1, 31), 1, "months", date(2028, 2, 29)),
        (date(2027, 11, 15), 3, "months", date(2028, 2, 15)),
    ],
)
def test_fristende_nach_bgb(eingang: date, menge: int, einheit: str, ende: date) -> None:
    assert geschaeftsgang_service.fristende(eingang, menge, einheit) == ende


def test_genaueste_frist_gilt_und_zaehlt_ab_eingang(welt: Welt) -> None:
    ortsrat = SessionOrganization.objects.create(
        tenant=welt.tenant, name="Ortsrat Nord", organization_type="local_council"
    )
    frist(welt, 3, "months")
    nur_gremium = frist(welt, 8, typ="local_council")
    nur_art = frist(welt, 4, art="inquiry")
    beides = frist(welt, 6, art="inquiry", typ="local_council")

    neu = antrag(welt, origin_organization=ortsrat)
    assert neu.response_period == beides
    assert neu.response_due == timezone.localdate() + timedelta(weeks=6)
    assert antrag(welt).response_period == nur_art
    assert antrag(welt, application_type="motion", origin_organization=ortsrat).response_period == nur_gremium
    fremd = SessionTenant.objects.create(name="Stadt Fremdstadt", slug="fremdstadt")
    assert geschaeftsgang_service.passende_regel(fremd.pk, "inquiry", "") is None


def test_ohne_regel_keine_frist(welt: Welt) -> None:
    assert antrag(welt).response_due is None


def test_frist_von_hand_bleibt_bis_sie_zurueckgesetzt_wird(welt: Welt) -> None:
    ortsrat = SessionOrganization.objects.create(
        tenant=welt.tenant, name="Ortsrat Nord", organization_type="local_council"
    )
    frist(welt, 4)
    fuer_ortsraete = frist(welt, 6, typ="local_council")
    neu = antrag(welt)
    kennung = {"application": str(neu.pk)}

    # Regel folgt dem einreichenden Gremium, auch wenn das Formular die bisherige Frist mitschickt
    geht(
        welt.bearbeitung,
        "session.application.process",
        {**kennung, "origin_organization": str(ortsrat.pk), "response_due": cast(date, neu.response_due).isoformat()},
    )
    neu.refresh_from_db()
    assert neu.response_period == fuer_ortsraete

    von_hand = HEUTE_PLUS[20]()
    geht(welt.bearbeitung, "session.application.process", {**kennung, "response_due": von_hand})
    geht(welt.bearbeitung, "session.application.process", {**kennung, "origin_organization": None})
    neu.refresh_from_db()
    assert str(neu.response_due) == von_hand and neu.response_period_id is None

    geht(welt.bearbeitung, "session.application.process", {**kennung, "response_due": None})
    neu.refresh_from_db()
    assert neu.response_due == timezone.localdate() + timedelta(weeks=4)
    geht_nicht(
        welt.bearbeitung, "session.application.process", {**kennung, "response_due": HEUTE_PLUS[-1]()}, 422, "Eingang"
    )


def test_fristen_in_den_einstellungen(welt: Welt) -> None:
    einstellungen = person(welt.tenant, "einstellungen@example.org", can_manage_settings=True)
    client = Client()
    client.force_login(einstellungen.user)
    seite = reverse("session:settings_response_periods", kwargs={"tenant_slug": welt.tenant.slug})
    daten = {"application_type": "inquiry", "organization_type": "", "amount": "6", "unit": "weeks", "source": "§ 14"}
    client.post(seite, daten)
    client.post(seite, {**daten, "amount": "4"})
    regel = SessionResponsePeriod.objects.get()
    assert (regel.amount, regel.source) == (4, "§ 14")
    assert "Anfrage, alle Gremien: 4 Wochen" in client.get(seite).content.decode()
    client.post(seite, {**daten, "amount": "viele"})
    assert SessionResponsePeriod.objects.get().amount == 4
    laufend = antrag(welt)
    client.post(seite, {"period": str(regel.pk)})
    laufend.refresh_from_db()
    assert not SessionResponsePeriod.objects.exists()
    assert laufend.response_due is not None


def test_zahlen_im_buergerportal_schalten(welt: Welt) -> None:
    """Der Schalter erscheint mit der Veröffentlichung im Bürgerportal, gilt sofort und steht im Prüfprotokoll."""
    client = Client()
    client.force_login(person(welt.tenant, "einstellungen@example.org", can_manage_settings=True).user)
    seite = reverse("session:settings_response_periods", kwargs={"tenant_slug": welt.tenant.slug})
    assert "Möglich, sobald Ihre Sitzungen im Bürgerportal erscheinen" in client.get(seite).content.decode()

    SessionTenant.objects.filter(pk=welt.tenant.pk).update(insight_publish=True)
    assert "Die Zahlen stehen nicht im Bürgerportal." in client.get(seite).content.decode()
    client.post(seite, {"publish": "1"})
    welt.tenant.refresh_from_db()
    assert welt.tenant.processing_statistics_publish
    assert "Die Zahlen stehen im Bürgerportal." in client.get(seite).content.decode()
    assert SessionAuditLog.objects.filter(tenant=welt.tenant, action="publish").count() == 1

    client.post(seite, {"publish": "0"})
    welt.tenant.refresh_from_db()
    assert not welt.tenant.processing_statistics_publish
    geht_nicht(welt.bearbeitung, "session.processing_statistics.publish", {"publish": True}, 403)


# =============================================================================
# Federführung und Stationen
# =============================================================================


def test_federfuehrung_nimmt_an_und_benachrichtigt_das_amt(welt: Welt, django_capture_on_commit_callbacks: Any) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        neu = gefuehrt(welt)
    assert (neu.status, neu.received_by, neu.lead_department) == ("received", welt.bearbeitung, welt.tiefbau)
    assert neu.lead_assigned_at is not None
    assert [m.to for m in mail.outbox] == [["tiefbau@example.org"]]
    assert "Tiefbauamt ist jetzt federführend" in str(mail.outbox[0].body)
    geht_nicht(
        welt.bearbeitung,
        "session.application.process",
        {"application": str(neu.pk), "lead_department": str(uuid.uuid4())},
        422,
    )


def test_stationen_gleichzeitig_und_nacheinander(welt: Welt, django_capture_on_commit_callbacks: Any) -> None:
    neu = gefuehrt(welt)
    with django_capture_on_commit_callbacks(execute=True):
        geht(
            welt.im_tiefbau,
            "session.application_station.request",
            {"application": str(neu.pk), "departments": [str(welt.kaemmerei.pk)], "question": "Mittel da?"},
        )
        geht(
            welt.im_tiefbau,
            "session.application_station.request",
            {"application": str(neu.pk), "departments": [str(welt.rechtsamt.pk)], "after_open": True},
        )
    neu.refresh_from_db()
    assert neu.status == "in_review"
    kaemmerei, rechtsamt = neu.stations.order_by("order")
    assert (kaemmerei.is_active, rechtsamt.is_waiting) == (True, True)
    # Nur das Amt an der Reihe bekommt eine E-Mail, die Frage steht nicht darin
    assert [m.to for m in mail.outbox] == [["kaemmerei@example.org"]]
    assert "Mittel da?" not in str(mail.outbox[0].body)
    assert geschaeftsgang_service.aktuelle_aemter(neu) == [welt.kaemmerei]
    assert list(geschaeftsgang_service.meine_antraege(welt.in_kaemmerei)) == [neu]

    geht(
        welt.in_kaemmerei,
        "session.application_station.complete",
        {"station": str(kaemmerei.pk), "opinion": "Produkt 541", "result": "Finanzierung möglich"},
    )
    rechtsamt.refresh_from_db()
    assert rechtsamt.is_active
    assert not geschaeftsgang_service.meine_antraege(welt.in_kaemmerei).exists()
    assert list(geschaeftsgang_service.meine_antraege(welt.im_tiefbau)) == [neu]
    geht(welt.im_tiefbau, "session.application_station.cancel", {"station": str(rechtsamt.pk)})
    rechtsamt.refresh_from_db()
    assert rechtsamt.status == SessionApplicationStation.CANCELLED


def test_wer_was_darf(welt: Welt) -> None:
    neu = gefuehrt(welt)
    kennung = str(neu.pk)
    anfordern = {"application": kennung, "departments": [str(welt.kaemmerei.pk)]}
    geht_nicht(welt.leserin, "session.application_station.request", anfordern, 403)
    geht_nicht(welt.in_kaemmerei, "session.application_progress.report", {"application": kennung, "message": "x"}, 403)
    geht(welt.im_tiefbau, "session.application_station.request", anfordern)
    geht_nicht(welt.im_tiefbau, "session.application_station.request", anfordern, 422, "schon")
    geht_nicht(
        welt.im_tiefbau,
        "session.application_station.request",
        {"application": kennung, "departments": [str(welt.tiefbau.pk)]},
        422,
        "federführende",
    )
    station = neu.stations.get()
    geht_nicht(welt.leserin, "session.application_station.complete", {"station": str(station.pk), "result": "x"}, 403)
    geht_nicht(welt.in_kaemmerei, "session.application_station.complete", {"station": str(station.pk)}, 422)
    # Das beteiligte Amt meldet einen Zwischenstand, setzt aber keinen Termin und erteilt keine Antwort
    geht(
        welt.in_kaemmerei,
        "session.application_progress.report",
        {"application": kennung, "message": "Wir prüfen den Haushalt.", "waiting_reason": "budget"},
    )
    assert SessionApplicationProgress.objects.get().department == welt.kaemmerei
    geht_nicht(
        welt.in_kaemmerei,
        "session.application_progress.report",
        {"application": kennung, "expected_on": HEUTE_PLUS[20]()},
        403,
    )
    geht_nicht(welt.in_kaemmerei, "session.application.answer", {"application": kennung, "text": "Ja"}, 403)
    ohne_recht = person(welt.tenant, "ohne@example.org", welt.tiefbau, can_view_applications=False)
    geht_nicht(ohne_recht, "session.application.answer", {"application": kennung, "text": "Ja"}, 403)


def test_vertretung_handelt_fuer_das_amt_und_steht_im_protokoll(welt: Welt) -> None:
    neu = gefuehrt(welt)
    SessionDelegation.objects.create(
        tenant=welt.tenant,
        principal=welt.im_tiefbau,
        deputy=welt.leserin,
        start_date=timezone.localdate() - timedelta(days=1),
        end_date=timezone.localdate() + timedelta(days=7),
        scope_worklist=True,
    )
    assert list(geschaeftsgang_service.meine_antraege(welt.leserin)) == [neu]
    geht(welt.leserin, "session.application_progress.report", {"application": str(neu.pk), "message": "In Vertretung."})
    eintrag = SessionAuditLog.objects.filter(tenant=welt.tenant).latest("created_at")
    assert (eintrag.user, eintrag.on_behalf_of) == (welt.leserin, welt.im_tiefbau)


# =============================================================================
# Zwischenstand und Antwort
# =============================================================================


def test_juengster_zwischenstand_gilt_und_laesst_sich_zuruecknehmen(welt: Welt) -> None:
    neu = gefuehrt(welt)
    kennung = str(neu.pk)
    for text in ("Erstens", "Zweitens"):
        quittung = geht(
            welt.im_tiefbau, "session.application_progress.report", {"application": kennung, "message": text}
        )
    assert geschaeftsgang_service.zwischenstand(neu).message == "Zweitens"
    assert neu.progress.filter(ended_at__isnull=True).count() == 1
    geht(welt.im_tiefbau, "session.application_progress.delete", {"progress": quittung.data["progress"]})
    assert geschaeftsgang_service.zwischenstand(neu).message == "Erstens"
    geht_nicht(welt.im_tiefbau, "session.application_progress.report", {"application": kennung}, 422)
    termin = {"application": kennung, "expected_on": HEUTE_PLUS[20]()}
    geht(welt.im_tiefbau, "session.application_progress.report", termin)
    neu.refresh_from_db()
    assert str(neu.expected_on) == HEUTE_PLUS[20]()
    vorbei = {"application": kennung, "expected_on": HEUTE_PLUS[-1]()}
    geht_nicht(welt.im_tiefbau, "session.application_progress.report", vorbei, 422, "Vergangenheit")


def test_antwort_beendet_die_bearbeitung(welt: Welt) -> None:
    neu = gefuehrt(welt)
    kennung = str(neu.pk)
    geht(
        welt.im_tiefbau,
        "session.application_station.request",
        {"application": kennung, "departments": [str(welt.kaemmerei.pk)]},
    )
    geht(welt.im_tiefbau, "session.application_progress.report", {"application": kennung, "message": "Läuft."})
    geht_nicht(welt.im_tiefbau, "session.application.answer", {"application": kennung}, 422)
    geht_nicht(
        welt.im_tiefbau,
        "session.application.answer",
        {"application": kennung, "text": "Ja", "answered_on": HEUTE_PLUS[5]()},
        422,
        "Datum",
    )
    geht(welt.im_tiefbau, "session.application.answer", {"application": kennung, "text": "Die Lampen kommen."})
    neu.refresh_from_db()
    assert (neu.status, neu.completed_on, neu.is_open) == ("answered", timezone.localdate(), False)
    assert neu.stations.get().status == SessionApplicationStation.CANCELLED
    assert geschaeftsgang_service.zwischenstand(neu) is None
    # Berichtigen geht, weiterarbeiten nicht mehr; „Beantwortet“ setzt niemand von Hand
    geht(welt.im_tiefbau, "session.application.answer", {"application": kennung, "text": "Die Lampen kommen im Mai."})
    geht_nicht(welt.im_tiefbau, "session.application_progress.report", {"application": kennung, "message": "x"}, 409)
    geht(welt.bearbeitung, "session.application.process", {"application": kennung, "status": "in_review"})
    neu.refresh_from_db()
    assert neu.completed_on is None
    geht_nicht(
        welt.bearbeitung, "session.application.process", {"application": kennung, "status": "answered"}, 422, "Antwort"
    )


def test_antwort_als_dokument_ist_kein_anhang(welt: Welt) -> None:
    neu = gefuehrt(welt)
    client = Client()
    client.force_login(welt.im_tiefbau.user)
    adresse = reverse(
        "session:application_workflow",
        kwargs={"tenant_slug": welt.tenant.slug, "application_id": neu.pk, "action": "answer"},
    )
    for inhalt in (b"%PDF-1.4 eins", b"%PDF-1.4 zwei"):
        datei = SimpleUploadedFile("Antwort.pdf", inhalt, content_type="application/pdf")
        antwort = client.post(adresse, {"text": "", "datei": datei})
        assert antwort.status_code == 302, antwort.content.decode()[:500]
    neu.refresh_from_db()
    dokument = neu.answer_file
    assert dokument is not None
    assert (neu.status, dokument.version) == ("answered", 2)
    seite = client.get(reverse("session:application_detail", args=[welt.tenant.slug, neu.pk])).content.decode()
    assert "Antwort.pdf" in seite
    assert "anhaenge-titel" not in seite
    assert not neu.files.filter(answered_applications__isnull=True).exists()


@pytest.mark.parametrize("status", ["rejected", "withdrawn", "converted"])
def test_jeder_abschluss_haelt_den_tag_fest(welt: Welt, status: str) -> None:
    neu = gefuehrt(welt)
    geht(
        welt.im_tiefbau,
        "session.application_station.request",
        {"application": str(neu.pk), "departments": [str(welt.kaemmerei.pk)]},
    )
    neu.refresh_from_db()
    neu.status = status
    neu.save(update_fields=["status", "updated_at"])
    neu.refresh_from_db()
    assert neu.completed_on == timezone.localdate()
    assert not neu.stations.filter(status="requested").exists()


def test_bestand_bekommt_kein_falsches_datum(welt: Welt) -> None:
    alt = antrag(welt, status="rejected")
    SessionApplication.objects.filter(pk=alt.pk).update(completed_on=None)
    alt.refresh_from_db()
    alt.processing_notes = "Nachtrag"
    alt.save()
    alt.refresh_from_db()
    assert alt.completed_on is None


# =============================================================================
# Nach außen: Ereignis, Prüfprotokoll, Einreichung
# =============================================================================


def test_ereignis_nennt_nur_kennungen_und_daten(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    from hub.contracts import get_registry

    gemeldet: list[dict[str, Any]] = []
    monkeypatch.setattr(geschaeftsgang_service, "_ereignis", lambda _antrag, nutzlast: gemeldet.append(nutzlast))
    frist(welt, 4)
    neu = gefuehrt(welt)
    kennung = str(neu.pk)
    geht(
        welt.im_tiefbau,
        "session.application_station.request",
        {"application": kennung, "departments": [str(welt.kaemmerei.pk)], "question": "Geheim?"},
    )
    geht(
        welt.im_tiefbau,
        "session.application_progress.report",
        {"application": kennung, "message": "Meldung", "waiting_reason": "budget"},
    )
    geht(welt.im_tiefbau, "session.application.answer", {"application": kennung, "text": "Antworttext"})
    assert [n["change"] for n in gemeldet] == ["assigned", "station_requested", "progress_reported", "answered"]
    assert gemeldet[1]["current_departments"] == [str(welt.kaemmerei.pk)]
    assert gemeldet[2]["waiting_reason"] == "budget"
    assert not {"Geheim?", "Meldung", "Antworttext"} & {str(w) for n in gemeldet for w in n.values()}
    for nutzlast in gemeldet:
        get_registry().validate_payload("submission.progress_changed", 1, nutzlast)


def test_pruefprotokoll_ohne_inhalte(welt: Welt) -> None:
    neu = gefuehrt(welt)
    kennung = str(neu.pk)
    geht(
        welt.im_tiefbau,
        "session.application_station.request",
        {"application": kennung, "departments": [str(welt.kaemmerei.pk)], "question": "Interne Frage"},
    )
    station = neu.stations.get()
    geht(
        welt.in_kaemmerei,
        "session.application_station.complete",
        {"station": str(station.pk), "opinion": "Interne Meinung", "result": "Ergebnissatz"},
    )
    geht(welt.im_tiefbau, "session.application.answer", {"application": kennung, "text": "Antwortsatz"})
    alles = " ".join(str(e.changes) for e in SessionAuditLog.objects.filter(tenant=welt.tenant))
    for schritt in ("Stellungnahme angefordert", "Stellungnahme abgegeben", "Antwort erteilt", "Kämmerei"):
        assert schritt in alles
    for inhalt in ("Interne Frage", "Interne Meinung", "Ergebnissatz", "Antwortsatz"):
        assert inhalt not in alles


def test_profil_einreichung_kennt_beantwortet() -> None:
    codes = {wert for wert, _ in SessionApplication._meta.get_field("status").flatchoices}
    assert set(SESSION_TO_STATUS) == codes
    assert "answered" not in commands.WITHDRAWABLE_STATUSES


# =============================================================================
# Erinnerungen
# =============================================================================


def test_erinnerung_vor_und_nach_der_frist_je_einmal(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    gemeldet: list[str] = []
    monkeypatch.setattr(
        geschaeftsgang_service, "_ereignis", lambda _antrag, nutzlast: gemeldet.append(nutzlast["change"])
    )
    neu = gefuehrt(welt)
    geht(
        welt.im_tiefbau,
        "session.application_station.request",
        {
            "application": str(neu.pk),
            "departments": [str(welt.kaemmerei.pk)],
            "due_on": (timezone.localdate() + timedelta(days=3)).isoformat(),
        },
    )
    SessionApplication.objects.filter(pk=neu.pk).update(response_due=timezone.localdate() + timedelta(days=5))
    gemeldet.clear()
    mail.outbox.clear()

    for _ in range(2):
        reminder_service.run_for_tenant(welt.tenant)
    assert sorted(m.to[0] for m in mail.outbox) == ["kaemmerei@example.org", "tiefbau@example.org"]
    assert gemeldet == []

    mail.outbox.clear()
    gestern = timezone.localdate() - timedelta(days=1)
    SessionApplication.objects.filter(pk=neu.pk).update(response_due=gestern, expected_on=gestern)
    SessionApplicationStation.objects.update(due_on=gestern)
    for _ in range(2):
        reminder_service.run_for_tenant(welt.tenant)
    betreffe = sorted(m.subject for m in mail.outbox)
    assert len(betreffe) == 3
    assert any("Antwortfrist verstrichen" in b for b in betreffe)
    assert any("Angekündigter Termin verstrichen" in b for b in betreffe)
    assert any("Stellungnahme überfällig" in b for b in betreffe)
    assert gemeldet == ["overdue"]


def test_ohne_federfuehrung_erinnert_die_antragsbearbeitung(welt: Welt) -> None:
    neu = antrag(welt, response_due=timezone.localdate() + timedelta(days=2))
    reminder_service.run_for_tenant(welt.tenant)
    assert [m.to for m in mail.outbox] == [["antraege@example.org"]]
    mail.outbox.clear()
    SessionReminderLog.objects.all().delete()
    welt.tenant.reminder_settings = {"application_enabled": False}
    welt.tenant.save()
    reminder_service.run_for_tenant(welt.tenant)
    assert mail.outbox == []
    neu.status = "withdrawn"
    neu.save()
    welt.tenant.reminder_settings = {}
    welt.tenant.save()
    reminder_service.run_for_tenant(welt.tenant)
    assert mail.outbox == []


# =============================================================================
# Oberfläche
# =============================================================================


def _seite(wer: SessionUser, name: str, **kwargs: Any) -> Any:
    client = Client()
    client.force_login(wer.user)
    return client.get(reverse(f"session:{name}", kwargs={"tenant_slug": wer.tenant.slug, **kwargs}))


def test_antrag_zeigt_schritte_nur_wer_sie_gehen_darf(welt: Welt) -> None:
    neu = gefuehrt(welt)
    geht(
        welt.im_tiefbau,
        "session.application_station.request",
        {"application": str(neu.pk), "departments": [str(welt.kaemmerei.pk)]},
    )
    erwartet = {
        welt.bearbeitung: {"stellungnahme-anfordern", "zwischenstand-melden", "antwort-erteilen", "stellung-nehmen"},
        welt.im_tiefbau: {"stellungnahme-anfordern", "zwischenstand-melden", "antwort-erteilen", "stellung-nehmen"},
        welt.in_kaemmerei: {"zwischenstand-melden", "stellung-nehmen"},
        welt.leserin: set(),
    }
    alle = set().union(*erwartet.values())
    for wer, schritte in erwartet.items():
        text = _seite(wer, "application_detail", application_id=neu.pk).content.decode()
        assert "Tiefbauamt (Dezernat IV)" in text
        assert {s for s in alle if f'data-testid="{s}"' in text} == schritte


def test_abgelehnter_schritt_behaelt_die_eingaben(welt: Welt) -> None:
    neu = gefuehrt(welt)
    client = Client()
    client.force_login(welt.im_tiefbau.user)
    adresse = reverse(
        "session:application_workflow",
        kwargs={"tenant_slug": welt.tenant.slug, "application_id": neu.pk, "action": "answer"},
    )
    antwort = client.post(adresse, {"text": "Ein langer Text", "answered_on": HEUTE_PLUS[5]()})
    assert antwort.status_code == 422
    text = antwort.content.decode()
    assert "Ein langer Text" in text
    assert "schritt-meldung" in text
    assert client.post(adresse.replace("/answer/", "/unbekannt/")).status_code == 404
    assert client.get(adresse).status_code == 405


def test_meine_aemter_und_filter(welt: Welt) -> None:
    eigener = gefuehrt(welt, title="Beim Tiefbau")
    antrag(welt, title="Noch ohne Amt", response_due=timezone.localdate() - timedelta(days=2))
    assert "Beim Tiefbau" in _seite(welt.im_tiefbau, "applications_mine").content.decode()
    assert "Noch ohne Amt" not in _seite(welt.im_tiefbau, "applications_mine").content.decode()
    assert "keinem Amt zugeordnet" in _seite(welt.leserin, "applications_mine").content.decode()
    client = Client()
    client.force_login(welt.bearbeitung.user)
    liste = reverse("session:applications", kwargs={"tenant_slug": welt.tenant.slug})

    def titel(**filter_: str) -> list[str]:
        return [a.title for a in client.get(liste, filter_).context["applications"]]

    assert titel(department=str(welt.tiefbau.pk)) == [eigener.title]
    assert titel(department="kaputt") == []
    assert titel(deadline="overdue") == ["Noch ohne Amt"]
    assert titel(deadline="soon") == []


def test_eingang_zaehlt_in_ortszeit(welt: Welt) -> None:
    """Eine Einreichung kurz nach Mitternacht zählt zum Tag in der Zeitzone der Kommune."""
    regel = frist(welt, 10, "days")
    eingang = timezone.make_aware(datetime(2027, 3, 2, 0, 30))
    probe = SimpleNamespace(
        tenant_id=welt.tenant.pk,
        application_type="inquiry",
        origin_organization=None,
        submitting_organization_id=None,
        submitted_at=eingang,
    )
    geschaeftsgang_service.frist_setzen(cast(SessionApplication, probe))
    assert (probe.response_period, probe.response_due) == (regel, date(2027, 3, 12))
