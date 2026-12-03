# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einreichung am Dokument festhalten als Befehl (Issue #1590): ``apps/work/befehle/einreichung.py``.

Eingereicht wird wie bisher außerhalb von Work: mit ``submission.submit`` bei mandari Session oder per E-Mail an die
Verwaltungskontakte. ``work.document.record_submission`` hält die Einreichung danach am Dokument fest, aus der Seite
``/work/<organisation>/documents/<id>/submit-ris/`` und über ``POST /api/mandari/v1/work/<organisation>/befehle/…``.
Dazu die Ablehnungen: Recht fehlt, fremde Organisation, fremde oder unbekannte Einreichung, ungültiger Inhalt.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast
from unittest import mock

import pytest
from django.core.cache import cache

from apps.common.tests.factories import OrganizationFactory
from apps.session.models import SessionAPIToken, SessionApplication, SessionTenant
from apps.tenants.models import AdministrationContact
from apps.work import befehle
from apps.work.befehle import einreichung
from apps.work.motions import email_submission, ris_submission
from apps.work.motions.models import Motion, MotionAdministrationEvent

from .befehlshilfen import angemeldet, api, ist_freigegebene_fachfunktion, meldungen, mit_token, protokoll

pytestmark = pytest.mark.django_db

EDITOR = ["dashboard.view", "motions.view", "motions.edit", "motions.submit_to_ris", "motions.approve"]
INHALT = "<h2>Beschlussvorschlag</h2><p>Die Verwaltung plant einen Radweg.</p><h2>Begründung</h2><p>Sicherheit.</p>"


@pytest.fixture(autouse=True)
def _umgebung(tmp_path: Path, settings: Any) -> Iterator[None]:
    settings.MEDIA_ROOT = tmp_path
    settings.SITE_URL = "https://mandari.example.org"
    cache.clear()
    with mock.patch(
        "apps.work.motions.export_service.motion_export_service.export_to_pdf", return_value=b"%PDF-1.4 Antrag"
    ):
        yield
    cache.clear()


@pytest.fixture
def autorin(org: Any, make_member: Any) -> Any:
    return make_member(org, EDITOR, email="autorin@example.org")


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


@pytest.fixture
def verbunden(org: Any, autorin: Any, tenant: SessionTenant) -> Any:
    _token, raw = SessionAPIToken.create_token(tenant, "Fraktion Test", can_submit_applications=True)
    return ris_submission.connect_with_token(org, raw, autorin)


@pytest.fixture
def antrag(org: Any, autorin: Any) -> Motion:
    motion = Motion.objects.create(
        organization=org, author=autorin, title="Radweg Hauptstraße", visibility="organization", status="approved"
    )
    cast(Any, motion).set_content_encrypted(INHALT)
    motion.save()
    return motion


@pytest.fixture
def kontakte(org: Any) -> list[AdministrationContact]:
    return [AdministrationContact.objects.create(organization=org, label="Ratsbüro", email="ratsbuero@stadt.example")]


def _url(org: Any, motion: Motion) -> str:
    return f"/work/{org.slug}/documents/{motion.id}/submit-ris/"


def _bei_der_verwaltung(antrag: Motion, autorin: Any) -> SessionApplication:
    """Nur der Befehl an Session (submission.submit), noch ohne Festhalten in Work."""
    quittung = ris_submission.send_submission(antrag, autorin, ris_submission.build_prefill(antrag))
    return SessionApplication.objects.get(pk=quittung.aggregate_id)


class TestOberflaeche:
    def test_session_weg(self, org: Any, antrag: Motion, autorin: Any, verbunden: Any) -> None:
        seite = angemeldet(autorin.user).get(_url(org, antrag)).content.decode()
        assert 'name="idempotency_key"' in seite

        antwort = angemeldet(autorin.user).post(
            _url(org, antrag), {**ris_submission.build_prefill(antrag), "application_type": "motion", "confirm": "on"}
        )
        assert antwort.status_code == 302
        assert antwort["Location"] == f"/work/{org.slug}/documents/{antrag.pk}/"
        antrag.refresh_from_db()
        antrag_in_session = SessionApplication.objects.get()
        assert antrag.session_application == antrag_in_session and antrag.status == "submitted"
        (erfolg,) = [m for m in meldungen(antwort) if m.startswith("Antrag eingereicht.")]
        assert antrag_in_session.reference in erfolg
        eintrag = protokoll(org, antrag, "status")
        assert eintrag.changes == {"status": "submitted", "eingereicht": "session", "weg": "oberflaeche"}

    def test_email_weg(self, org: Any, antrag: Motion, autorin: Any, kontakte: list[Any]) -> None:
        seite = angemeldet(autorin.user).get(_url(org, antrag)).content.decode()
        assert 'name="channel" value="email"' in seite and 'name="idempotency_key"' in seite

        antwort = angemeldet(autorin.user).post(
            _url(org, antrag),
            {"channel": "email", "contacts": [str(kontakte[0].pk)], "subject": "Antrag", "confirm": "on"},
        )
        assert antwort.status_code == 302
        assert "Antrag per E-Mail eingereicht an Ratsbüro." in meldungen(antwort)
        antrag.refresh_from_db()
        einreichung_per_mail = antrag.email_submissions.get()
        assert antrag.status == "submitted"
        assert MotionAdministrationEvent.objects.filter(
            motion=antrag, key=f"email:{einreichung_per_mail.pk}:submitted"
        ).exists()
        eintrag = protokoll(org, antrag, "status")
        assert eintrag.changes == {"status": "submitted", "eingereicht": "email", "weg": "oberflaeche"}

    def test_festhalten_scheitert_mit_meldung(
        self, org: Any, antrag: Motion, autorin: Any, verbunden: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def kein_uebergang(*_args: Any) -> bool:
            raise ris_submission.SubmissionError("Im Status „Freigegeben“ kann nicht eingereicht werden.")

        monkeypatch.setattr(ris_submission, "record_receipt", kein_uebergang)
        antwort = angemeldet(autorin.user).post(
            _url(org, antrag), {**ris_submission.build_prefill(antrag), "application_type": "motion", "confirm": "on"}
        )
        assert antwort.status_code == 200
        # Die Verwaltung hat den Antrag schon: Die Meldung nennt dazu die Eingangsnummer (#542)
        (meldung,) = meldungen(antwort)
        assert meldung.startswith("Im Status „Freigegeben“ kann nicht eingereicht werden. Der Antrag ist bei der ")
        assert "Eingangsnummer A/" in meldung
        antrag.refresh_from_db()
        assert antrag.session_application is None and antrag.status == "approved"


class TestSchnittstelle:
    def test_session_weg_und_wiederholung(self, org: Any, antrag: Motion, autorin: Any, verbunden: Any) -> None:
        antrag_in_session = _bei_der_verwaltung(antrag, autorin)
        inhalt = einreichung.inhalt(antrag, antrag_in_session.pk)
        antwort = api(autorin.user, org, einreichung.FESTHALTEN, inhalt)
        assert antwort.status_code == 201, antwort.content
        assert antwort.json()["data"] == {"status": "submitted", "recorded": True}
        antrag.refresh_from_db()
        assert antrag.session_application == antrag_in_session and antrag.administration_status == "submitted"
        verbunden.refresh_from_db()
        assert verbunden.last_used_at is not None

        nochmal = api(autorin.user, org, einreichung.FESTHALTEN, inhalt)
        assert nochmal.status_code == 201 and nochmal.json()["data"] == {"status": "submitted", "recorded": False}
        assert protokoll(org, antrag, "status").changes["eingereicht"] == "session"

    def test_email_weg_mit_token(self, org: Any, antrag: Motion, autorin: Any, kontakte: list[Any]) -> None:
        per_mail = email_submission.send_by_email(
            antrag, autorin, contact_ids=[str(kontakte[0].pk)], subject="Antrag", message=""
        )
        antrag.refresh_from_db()
        assert antrag.status == "approved"  # versendet, aber noch nicht festgehalten
        antwort, anwendung = mit_token(
            autorin.user, org, einreichung.FESTHALTEN, einreichung.inhalt(antrag, per_mail.pk, einreichung.EMAIL)
        )
        assert antwort.status_code == 201, antwort.content
        antrag.refresh_from_db()
        assert antrag.status == "submitted"
        eintrag = protokoll(org, antrag, "status")
        assert (eintrag.changes["weg"], eintrag.changes["anwendung"]) == ("schnittstelle", anwendung)


class TestAblehnungen:
    def test_ohne_recht_403(self, org: Any, antrag: Motion, autorin: Any, verbunden: Any, make_member: Any) -> None:
        antrag_in_session = _bei_der_verwaltung(antrag, autorin)
        ohne_recht = make_member(org, ["dashboard.view", "motions.view", "motions.edit"])
        antwort = api(ohne_recht.user, org, einreichung.FESTHALTEN, einreichung.inhalt(antrag, antrag_in_session.pk))
        assert antwort.status_code == 403 and antwort.json()["detail"] == befehle.KEIN_RECHT

    def test_fremde_einreichung_404(
        self, org: Any, antrag: Motion, autorin: Any, verbunden: Any, make_member: Any
    ) -> None:
        antrag_in_session = _bei_der_verwaltung(antrag, autorin)
        # Eine andere Person derselben Organisation hält den Antrag der Autorin nicht an einem Dokument fest
        kollegin = make_member(org, EDITOR)
        anderes = Motion.objects.create(organization=org, author=kollegin, title="Anderes", status="approved")
        fremd = api(kollegin.user, org, einreichung.FESTHALTEN, einreichung.inhalt(anderes, antrag_in_session.pk))
        assert fremd.status_code == 404 and fremd.json()["detail"] == einreichung.EINREICHUNG_UNBEKANNT
        unbekannt = api(autorin.user, org, einreichung.FESTHALTEN, einreichung.inhalt(antrag, anderes.pk))
        assert unbekannt.status_code == 404
        per_mail = api(
            autorin.user, org, einreichung.FESTHALTEN, einreichung.inhalt(antrag, anderes.pk, einreichung.EMAIL)
        )
        assert per_mail.status_code == 404
        antrag.refresh_from_db()
        assert antrag.session_application is None

    def test_anderes_dokument_409(self, org: Any, antrag: Motion, autorin: Any, verbunden: Any) -> None:
        antrag_in_session = _bei_der_verwaltung(antrag, autorin)
        assert api(autorin.user, org, einreichung.FESTHALTEN, einreichung.inhalt(antrag, antrag_in_session.pk))
        zweites = Motion.objects.create(organization=org, author=autorin, title="Zweites", status="approved")
        antwort = api(autorin.user, org, einreichung.FESTHALTEN, einreichung.inhalt(zweites, antrag_in_session.pk))
        assert antwort.status_code == 409
        assert antwort.json()["detail"] == "Dieser Antrag ist schon mit einem anderen Dokument verknüpft."

    def test_andere_organisation_und_ungueltiger_inhalt(
        self, org: Any, antrag: Motion, autorin: Any, verbunden: Any, make_member: Any
    ) -> None:
        antrag_in_session = _bei_der_verwaltung(antrag, autorin)
        fremde_org = OrganizationFactory()  # type: ignore[no-untyped-call]
        fremd = make_member(fremde_org, EDITOR)
        inhalt = einreichung.inhalt(antrag, antrag_in_session.pk)
        assert api(fremd.user, fremde_org, einreichung.FESTHALTEN, inhalt).status_code == 404
        assert api(fremd.user, org, einreichung.FESTHALTEN, inhalt).status_code == 403
        assert api(autorin.user, org, einreichung.FESTHALTEN, {**inhalt, "via": "fax"}).status_code == 422
        assert api(autorin.user, org, einreichung.FESTHALTEN, {"document": str(antrag.pk)}).status_code == 422
        antrag.refresh_from_db()
        assert antrag.session_application is None


def test_ein_weg_je_befehl() -> None:
    assert ist_freigegebene_fachfunktion(einreichung.FESTHALTEN, einreichung.festhalten)
