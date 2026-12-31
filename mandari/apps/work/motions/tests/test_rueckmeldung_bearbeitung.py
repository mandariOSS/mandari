# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rückmeldung zur Bearbeitung in der Verwaltung (Issue #1769): was die Einreichenden in Work und über die Session-API v1
sehen, was nie hinausgeht, die Benachrichtigungen und das Dokument der Antwort, in derselben und in einer anderen
Installation.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import timedelta
from typing import Any, cast

import httpx
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.serializers.json import DjangoJSONEncoder
from django.test import Client, RequestFactory
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.common.tests.factories import UserFactory
from apps.session.befehle import ausfuehren
from apps.session.models import (
    SessionAPIToken,
    SessionApplication,
    SessionApplicationStation,
    SessionAuditLog,
    SessionOrganization,
    SessionRole,
    SessionTenant,
    SessionUser,
)
from apps.session.services import application_feedback, reminder_service
from apps.work.motions import administration_feedback, ris_submission
from apps.work.motions.models import Motion, MotionAdministrationEvent
from apps.work.notifications.models import Notification

from . import test_verwaltung_entfernt as entfernt

pytestmark = pytest.mark.django_db

RECHTE = ["dashboard.view", "motions.view", "motions.edit", "motions.submit_to_ris", "motions.approve"]
INTERN = ("Reicht das Budget?", "Haushaltsrest prüfen", "sachbearbeitung@example.org", "Grace", "Hopper")
PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


@pytest.fixture(autouse=True)
def ablage(settings: Any, tmp_path: Any) -> None:
    settings.MEDIA_ROOT = tmp_path


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


@pytest.fixture
def aemter(tenant: SessionTenant) -> dict[str, SessionOrganization]:
    return {
        name: SessionOrganization.objects.create(tenant=tenant, name=name, organization_type="department")
        for name in ("Tiefbauamt", "Kämmerei", "Rechtsamt")
    }


@pytest.fixture
def amt(tenant: SessionTenant) -> SessionUser:
    """Sachbearbeitung, die Anträge steuert; ihr Name darf nirgends hinausgehen."""
    user = cast(
        User,
        UserFactory(email="sachbearbeitung@example.org", first_name="Grace", last_name="Hopper"),  # type: ignore[no-untyped-call]
    )
    person = SessionUser.objects.create(user=user, tenant=tenant)
    person.roles.add(
        SessionRole.objects.create(
            tenant=tenant, name="Anträge", can_view_applications=True, can_process_applications=True
        )
    )
    return person


@pytest.fixture
def autorin(org: Any, make_member: Any) -> Any:
    return make_member(org, RECHTE, email="autorin@example.org", first_name="Anna", last_name="Autorin")


@pytest.fixture
def antrag(org: Any, autorin: Any, tenant: SessionTenant) -> Motion:
    _token, roh = SessionAPIToken.create_token(tenant, "Fraktion Test", can_submit_applications=True)
    ris_submission.connect_with_token(org, roh, autorin)
    return _dokument(org, autorin)


def _dokument(org: Any, autorin: Any) -> Motion:
    motion = Motion.objects.create(
        organization=org, author=autorin, title="Radweg Hauptstraße", visibility="organization", status="approved"
    )
    cast(Any, motion).set_content_encrypted(entfernt.INHALT)
    motion.save()
    return motion


Lauf = Callable[[SessionUser, str, dict[str, Any]], Any]


@pytest.fixture
def lauf(django_capture_on_commit_callbacks: Any) -> Lauf:
    """Befehl der Verwaltung ausführen, mit allem, was nach dem Commit folgt."""

    def ruf(wer: SessionUser, name: str, inhalt: dict[str, Any], **anlagen: Any) -> Any:
        request = RequestFactory().post("/")
        request.user = wer.user
        request.session = {}  # type: ignore[assignment]
        request.session_tenant = wer.tenant  # type: ignore[attr-defined]
        request.session_user = wer  # type: ignore[attr-defined]
        with django_capture_on_commit_callbacks(execute=True):
            ergebnis = ausfuehren(request, name, inhalt, **anlagen)
        assert ergebnis.ok, ergebnis.meldung
        return ergebnis.quittung

    return ruf


@pytest.fixture
def eingereicht(antrag: Motion, autorin: Any, django_capture_on_commit_callbacks: Any) -> SessionApplication:
    with django_capture_on_commit_callbacks(execute=True):
        application = ris_submission.submit_motion(antrag, autorin, ris_submission.build_prefill(antrag))
    return cast(SessionApplication, application)


def meldungen(motion: Motion) -> list[tuple[str, str]]:
    return [(n.title, n.message) for n in Notification.objects.filter(recipient=motion.author).order_by("created_at")]


def _angabe(datei: SimpleUploadedFile) -> dict[str, Any]:
    return {"name": datei.name, "size": datei.size, "sha256": hashlib.sha256(PDF).hexdigest()}


def _anlage(datei: SimpleUploadedFile) -> dict[str, SimpleUploadedFile]:
    return {hashlib.sha256(PDF).hexdigest(): datei}


def _tag(tage: int) -> str:
    return (timezone.localdate() + timedelta(days=tage)).isoformat()


def _bearbeiten(lauf: Lauf, amt: SessionUser, antrag: SessionApplication, aemter: Any) -> str:
    """Tiefbauamt führt, die Kämmerei hat Stellung genommen, das Rechtsamt ist an der Reihe; Zwischenstand und Termin."""
    kennung = str(antrag.pk)
    lauf(amt, "session.application.process", {"application": kennung, "lead_department": str(aemter["Tiefbauamt"].pk)})
    for name in ("Kämmerei", "Rechtsamt"):
        lauf(
            amt,
            "session.application_station.request",
            {"application": kennung, "departments": [str(aemter[name].pk)], "question": INTERN[0]},
        )
    station = SessionApplicationStation.objects.get(application=antrag, department=aemter["Kämmerei"])
    lauf(
        amt,
        "session.application_station.complete",
        {"station": str(station.pk), "opinion": INTERN[1], "result": "Mittel stehen bereit."},
    )
    lauf(
        amt,
        "session.application_progress.report",
        {
            "application": kennung,
            "message": "Die Trasse wird geprüft.",
            "waiting_reason": "legal",
            "expected_on": _tag(20),
        },
    )
    return kennung


# =============================================================================
# Was hinausgeht
# =============================================================================


def test_stand_nennt_aemter_nie_personen_und_nichts_internes(
    eingereicht: SessionApplication, amt: SessionUser, aemter: Any, lauf: Lauf
) -> None:
    _bearbeiten(lauf, amt, eingereicht, aemter)
    eingereicht.refresh_from_db()
    stand = application_feedback.build(eingereicht).processing

    assert stand is not None
    assert stand.lead_department == "Tiefbauamt" and stand.current == ("Rechtsamt",)
    assert [(s.department, s.status, s.result) for s in stand.stations] == [
        ("Kämmerei", "given", "Mittel stehen bereit."),
        ("Rechtsamt", "active", ""),
    ]
    assert stand.progress is not None and stand.progress.waiting_reason_label == "Rechtsprüfung"
    assert stand.expected_on is not None and stand.answer is None and not stand.overdue
    roh = json.dumps(application_feedback.build(eingereicht).as_dict(), cls=DjangoJSONEncoder, ensure_ascii=False)
    assert not [wort for wort in INTERN if wort in roh]
    # Work liest genau denselben Stand zurück
    assert administration_feedback.feedback_from_dict(json.loads(roh)).processing == stand


@pytest.mark.parametrize(
    ("umfang", "aemter_sichtbar", "zwischenstand"),
    [("full", True, True), ("progress", False, True), ("status", False, False)],
)
def test_verwaltung_bestimmt_den_umfang(
    eingereicht: SessionApplication,
    amt: SessionUser,
    aemter: Any,
    lauf: Lauf,
    umfang: str,
    aemter_sichtbar: bool,
    zwischenstand: bool,
) -> None:
    amt.roles.add(SessionRole.objects.create(tenant=amt.tenant, name="Einstellungen", can_manage_settings=True))
    kennung = _bearbeiten(lauf, amt, eingereicht, aemter)
    lauf(amt, "session.processing_feedback.save", {"scope": umfang})

    eingereicht = SessionApplication.objects.get(pk=kennung)
    roh = json.dumps(application_feedback.build(eingereicht).as_dict(), cls=DjangoJSONEncoder, ensure_ascii=False)
    assert ("Tiefbauamt" in roh, "Kämmerei" in roh) == (aemter_sichtbar, aemter_sichtbar)
    assert ("Die Trasse wird geprüft." in roh) is zwischenstand

    # Die Antwort bekommen die Einreichenden in jedem Umfang
    lauf(amt, "session.application.answer", {"application": kennung, "text": "Der Radweg kommt 2028."})
    stand = application_feedback.build(SessionApplication.objects.get(pk=kennung)).processing
    assert stand is not None and stand.answer is not None and stand.answer.text == "Der Radweg kommt 2028."
    assert stand.progress is None and stand.current == ()


def test_unbekannte_und_kaputte_angaben_einer_anderen_installation() -> None:
    sauber = administration_feedback.remote_feedback_clean(
        {
            "id": "x",
            "processing": {
                "lead_department": "A" * 900,
                "stations": [
                    "quatsch",
                    {"department": "Amt", "status": "erfunden"},
                    {"department": "B", "status": "given"},
                ],
                "progress": {"message": ["Liste"], "waiting_reason": "neu", "waiting_reason_label": "Neuer Grund"},
                "response_due": "morgen",
                "overdue": "ja",
                "answer": "nein",
            },
        }
    )["processing"]
    assert len(sauber["lead_department"]) == 500
    assert [station["department"] for station in sauber["stations"]] == ["B"]
    assert sauber["progress"]["message"] == "" and sauber["progress"]["waiting_reason_label"] == "Neuer Grund"
    assert (sauber["response_due"], sauber["overdue"], sauber["answer"]) == (None, False, None)
    assert administration_feedback.remote_feedback_clean({"processing": []})["processing"] is None


# =============================================================================
# Benachrichtigungen und Status in Work
# =============================================================================


def test_jeder_schritt_wird_einmal_gemeldet(
    antrag: Motion, eingereicht: SessionApplication, amt: SessionUser, aemter: Any, lauf: Lauf
) -> None:
    vorher = len(meldungen(antrag))
    kennung = _bearbeiten(lauf, amt, eingereicht, aemter)
    neue = meldungen(antrag)[vorher:]
    texte = " | ".join(text for _titel, text in neue)
    assert "Federführend ist Tiefbauamt" in texte
    assert "Kämmerei hat Stellung genommen. Mittel stehen bereit." in texte
    assert "Rechtsamt ist um eine Stellungnahme gebeten" in texte
    # Zwischenstand und Termin kamen zusammen: eine Benachrichtigung, der Antrag steht einmal darin
    letzte = neue[-1]
    assert letzte[0] == "Neues zur Bearbeitung" and letzte[1].count("Radweg Hauptstraße") == 1
    assert (
        "Die Trasse wird geprüft. Wartet auf: Rechtsprüfung." in letzte[1] and "rechnet mit der Antwort am" in letzte[1]
    )
    assert not [wort for wort in INTERN if wort in texte]

    # Derselbe Stand noch einmal: nichts Neues
    administration_feedback.sync_application(eingereicht.pk)
    assert len(meldungen(antrag)) == vorher + len(neue)

    lauf(amt, "session.application_progress.report", {"application": kennung, "expected_on": _tag(40)})
    assert meldungen(antrag)[-1][0].startswith("Antwort voraussichtlich am")


def test_abgelaufene_antwortfrist_meldet_der_taegliche_lauf_einmal(
    antrag: Motion,
    eingereicht: SessionApplication,
    django_capture_on_commit_callbacks: Any,
) -> None:
    SessionApplication.objects.filter(pk=eingereicht.pk).update(response_due=timezone.localdate() - timedelta(days=1))
    for _lauf in range(2):
        with django_capture_on_commit_callbacks(execute=True):
            reminder_service.run_all()
    assert [titel for titel, _text in meldungen(antrag)].count("Antwortfrist abgelaufen") == 1


def test_antwort_erledigt_den_antrag_und_laesst_sich_herunterladen(
    antrag: Motion,
    eingereicht: SessionApplication,
    amt: SessionUser,
    aemter: Any,
    lauf: Any,
    client: Client,
    org: Any,
    make_member: Any,
) -> None:
    kennung = _bearbeiten(lauf, amt, eingereicht, aemter)
    datei = SimpleUploadedFile("Antwort Radweg.pdf", PDF, content_type="application/pdf")
    lauf(
        amt,
        "session.application.answer",
        {"application": kennung, "text": "Der Radweg kommt 2028.", "upload": _angabe(datei)},
        anlagen=_anlage(datei),
    )
    antrag.refresh_from_db()
    assert antrag.administration_status == "completed" and antrag.status == "completed"
    assert meldungen(antrag)[-1][1].startswith("Stadt Musterstadt hat auf „Radweg Hauptstraße“")

    adresse = reverse("work:document_administration_answer", kwargs={"org_slug": org.slug, "motion_id": antrag.pk})
    client.force_login(cast(Any, antrag.author).user)
    seite = client.get(reverse("work:document_submit_ris", kwargs={"org_slug": org.slug, "motion_id": antrag.pk}))
    inhalt = seite.content.decode()
    assert "Der Radweg kommt 2028." in inhalt and adresse in inhalt and "Mittel stehen bereit." in inhalt
    assert not [wort for wort in INTERN if wort in inhalt]

    antwort = client.get(adresse)
    assert antwort.status_code == 200 and b"".join(antwort) == PDF
    assert "attachment" in antwort["Content-Disposition"] and antwort["Cache-Control"] == "private, no-store"
    eintrag = SessionAuditLog.objects.filter(tenant=eingereicht.tenant, action="download").latest("created_at")
    assert eintrag.user is None and eintrag.changes["ueber"] == "mandari Work"

    # Wer das Dokument in Work nicht sieht, bekommt auch die Antwort nicht
    Motion.objects.filter(pk=antrag.pk).update(visibility="private")
    client.force_login(make_member(org, RECHTE, email="andere@example.org").user)
    assert client.get(adresse).status_code == 403


def test_ohne_dokument_nichts_zum_herunterladen(
    antrag: Motion, eingereicht: SessionApplication, amt: SessionUser, lauf: Lauf, client: Client, org: Any
) -> None:
    adresse = reverse("work:document_administration_answer", kwargs={"org_slug": org.slug, "motion_id": antrag.pk})
    client.force_login(cast(Any, antrag.author).user)
    assert client.get(adresse).status_code == 404
    lauf(amt, "session.application.answer", {"application": str(eingereicht.pk), "text": "Nur Text."})
    assert client.get(adresse).status_code == 404


# =============================================================================
# Session-API v1 und eine andere Installation
# =============================================================================


def test_schnittstelle_liefert_stand_und_dokument_nur_mit_dem_eigenen_token(
    tenant: SessionTenant, amt: SessionUser, aemter: Any, lauf: Any, client: Client
) -> None:
    token, roh = SessionAPIToken.create_token(tenant, "Fachverfahren", can_submit_applications=True)
    _fremd, fremd_roh = SessionAPIToken.create_token(tenant, "Andere", can_submit_applications=True)
    antrag = SessionApplication.objects.create(
        tenant=tenant, title="Anfrage", application_type="inquiry", submitted_via_token=token
    )
    datei = SimpleUploadedFile("antwort.pdf", PDF, content_type="application/pdf")
    kennung = _bearbeiten(lauf, amt, antrag, aemter)
    lauf(
        amt,
        "session.application.answer",
        {"application": kennung, "upload": _angabe(datei)},
        anlagen=_anlage(datei),
    )

    kopf: Any = {"HTTP_AUTHORIZATION": f"Bearer {roh}"}
    stand = client.get(f"/api/v1/session/{tenant.slug}/applications/{kennung}/feedback/", **kopf).json()
    bearbeitung = stand["processing"]
    assert bearbeitung["lead_department"] == "Tiefbauamt" and bearbeitung["answer"]["document"] == "antwort.pdf"
    dokument = client.get(bearbeitung["answer"]["document_url"], **kopf)
    assert dokument.status_code == 200 and b"".join(dokument) == PDF
    fremd = client.get(bearbeitung["answer"]["document_url"], HTTP_AUTHORIZATION=f"Bearer {fremd_roh}")
    assert fremd.status_code == 404
    assert client.get(bearbeitung["answer"]["document_url"]).status_code == 401


gegenstelle = entfernt.gegenstelle


def test_andere_installation_liefert_stand_und_dokument(
    org: Any,
    autorin: Any,
    tenant: SessionTenant,
    amt: SessionUser,
    aemter: Any,
    lauf: Any,
    client: Client,
    gegenstelle: list[httpx.Request],
) -> None:
    _token, roh = SessionAPIToken.create_token(tenant, "Fraktion Test", can_submit_applications=True)
    ris_submission.connect_remote(org, roh, autorin, entfernt.ADRESSE)
    motion = _dokument(org, autorin)
    einreichung = ris_submission.submit_motion(motion, autorin, ris_submission.build_prefill(motion))
    antrag = SessionApplication.objects.get(pk=einreichung.application_id)
    datei = SimpleUploadedFile("antwort.pdf", PDF, content_type="application/pdf")
    kennung = _bearbeiten(lauf, amt, antrag, aemter)
    assert administration_feedback.sync_remote_due() == 1
    assert MotionAdministrationEvent.objects.filter(motion=motion, kind="processing").count() == 5
    lauf(
        amt,
        "session.application.answer",
        {"application": kennung, "upload": _angabe(datei)},
        anlagen=_anlage(datei),
    )
    einreichung.refresh_from_db()
    administration_feedback.sync_remote(einreichung)
    einreichung.refresh_from_db()
    motion.refresh_from_db()
    assert einreichung.abgeschlossen and motion.status == "completed"

    client.force_login(autorin.user)
    adresse = reverse("work:document_administration_answer", kwargs={"org_slug": org.slug, "motion_id": motion.pk})
    antwort = client.get(adresse)
    assert antwort.status_code == 200 and b"".join(antwort) == PDF
    assert gegenstelle[-1].url.path.endswith(f"/applications/{kennung}/answer/")
