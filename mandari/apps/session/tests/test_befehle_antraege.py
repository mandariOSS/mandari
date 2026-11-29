# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anträge als Befehle (Issue #1589, ``apps/session/befehle/antraege.py``) und Einreichen über die Schnittstelle (#542).

Beide Wege laufen durch dieselbe Fachfunktion:

- **Oberfläche:** Bearbeiten und Umwandeln lesen das Formular und rufen ``ausfuehren``; Meldungen, Weiterleitungen und
  Rechte bleiben wie bisher (``test_vorlagen_korrekturen.py``, ``test_terminieren_freigabe.py``, ``test_numbering.py``).
- **Schnittstelle:** ``POST /api/mandari/v1/session/<mandant>/befehle/session.application.<befehl>/v1`` mit der
  Browser-Sitzung oder einem Access-Token im Namen einer Person (Scope ``sitzung:schreiben``, Recht „API-Zugang“).

Dazu Einreichen und Zurücknehmen (``submission.submit``, ``submission.withdraw``) als Operationen derselben
Schnittstelle mit dem Scope ``einreichung:schreiben``: derselbe Handler und dieselben Rechte wie aus Work.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from typing import Any, cast

import pytest
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from apps.accounts.models import TwoFactorDevice, User
from apps.accounts.oidc import catalog
from apps.accounts.tests import oidc_hilfen as h
from apps.accounts.tests.test_login_2fa import enable_2fa
from apps.common.api.idempotency import FORM_FIELD
from apps.common.tests.factories import MembershipFactory, OrganizationFactory, RoleFactory, UserFactory
from apps.session import befehle, commands
from apps.session.befehle import antraege
from apps.session.models import (
    SessionAPIToken,
    SessionApplication,
    SessionAuditLog,
    SessionOrganization,
    SessionPaper,
    SessionRole,
    SessionTenant,
    SessionUser,
)
from apps.session.services.numbering_service import NumberingError
from hub.api import befehle as schnittstelle
from hub.commands import get_dispatcher

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


@pytest.fixture
def fremd() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Fremdstadt", slug="fremdstadt")


def konto(tenant: SessionTenant, **rechte: bool) -> tuple[User, SessionUser]:
    user = cast(User, UserFactory())  # type: ignore[no-untyped-call]
    session_user = SessionUser.objects.create(user=user, tenant=tenant, is_active=True)
    rolle = SessionRole.objects.create(tenant=tenant, name=f"Rolle {uuid.uuid4().hex[:8]}", **rechte)
    session_user.roles.add(rolle)
    return user, session_user


@pytest.fixture
def bearbeitung(tenant: SessionTenant) -> tuple[User, SessionUser]:
    return konto(tenant, can_view_applications=True, can_process_applications=True)


@pytest.fixture
def umwandlung(tenant: SessionTenant) -> tuple[User, SessionUser]:
    return konto(tenant, can_view_applications=True, can_process_applications=True, can_create_papers=True)


def antrag(tenant: SessionTenant, **felder: Any) -> SessionApplication:
    werte = {
        "title": "Mehr Bänke im Stadtpark",
        "justification": "Aufenthaltsqualität.",
        "resolution_proposal": "Zehn Bänke aufstellen.",
        "submitter_name": "Fraktion",
        "submitter_email": "fraktion@example.org",
        **felder,
    }
    return SessionApplication.objects.create(tenant=tenant, **werte)


def gremium(tenant: SessionTenant, name: str = "Bauausschuss", **felder: Any) -> SessionOrganization:
    return SessionOrganization.objects.create(tenant=tenant, name=name, **felder)


def _oberflaeche(user: User) -> Client:
    client = Client()
    client.force_login(user)
    return client


def _formular(user: User, tenant: SessionTenant, seite: str, application: SessionApplication, **daten: str) -> Any:
    url = reverse(f"session:{seite}", kwargs={"tenant_slug": tenant.slug, "application_id": application.pk})
    return _oberflaeche(user).post(url, daten)


def _meldungen(response: Any) -> list[str]:
    return [str(meldung) for meldung in get_messages(response.wsgi_request)]


def _api(client: Client, tenant: SessionTenant, befehl: str, inhalt: dict[str, Any], **kopf: str) -> Any:
    url = f"/api/mandari/v1/session/{tenant.slug}/befehle/{befehl}/v1"
    headers = {"Idempotency-Key": str(uuid.uuid4()), **kopf}
    return client.post(url, data=json.dumps(inhalt), content_type="application/json", headers=headers)


def _token(user: User, scope: str) -> str:
    """Access-Token einer Anwendung im Namen der Person; Scopes für Änderungen wirken nur mit zweitem Faktor."""
    app = h.anwendung(name="Ratsapp", scopes=["openid", scope])[0]
    if not TwoFactorDevice.objects.filter(user=user).exists():
        enable_2fa(user)
    return h.access_token(app, user, scope=f"openid {scope}")


# =============================================================================
# Ein Weg
# =============================================================================


@pytest.mark.parametrize(
    ("name", "fachfunktion"),
    [(antraege.BEARBEITEN, antraege.bearbeiten), (antraege.UMWANDELN, antraege.umwandeln)],
)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: Any) -> None:
    assert get_dispatcher().handlers[(name, 1)].__wrapped__ is fachfunktion  # type: ignore[attr-defined]
    assert get_dispatcher().exposure(name, 1) == befehle.FREIGABE


@pytest.mark.parametrize("name", [commands.SUBMIT, commands.WITHDRAW])
def test_einreichen_und_zuruecknehmen_sind_freigegeben(name: str) -> None:
    assert get_dispatcher().exposure(name, 1) == commands.EINREICHUNG
    assert commands.EINREICHUNG.scopes == (catalog.EINREICHUNG_SCHREIBEN,)


# =============================================================================
# Bearbeiten: Oberfläche
# =============================================================================


class TestBearbeitenOberflaeche:
    def test_status_gremium_und_notizen(self, tenant: SessionTenant, bearbeitung: tuple[User, SessionUser]) -> None:
        user, session_user = bearbeitung
        bau = gremium(tenant)
        eingang = antrag(tenant)

        response = _formular(
            user,
            tenant,
            "application_process",
            eingang,
            status="received",
            target_organization=str(bau.pk),
            processing_notes="  Rücksprache mit Amt 61. ",
            **{FORM_FIELD: str(uuid.uuid4())},
        )

        assert response.status_code == 302
        assert response["Location"] == reverse(
            "session:application_detail", kwargs={"tenant_slug": tenant.slug, "application_id": eingang.pk}
        )
        assert _meldungen(response) == ["Antrag wurde aktualisiert."]
        eingang.refresh_from_db()
        assert (eingang.status, eingang.target_organization, eingang.processing_notes) == (
            "received",
            bau,
            "Rücksprache mit Amt 61.",
        )
        assert eingang.received_at is not None and eingang.received_by == session_user
        eintrag = SessionAuditLog.objects.get(tenant=tenant, object_id=eingang.pk, action="update")
        assert eintrag.user_id == session_user.pk
        assert eintrag.changes["status"] == {"alt": "submitted", "neu": "received"}

    def test_eingang_bleibt_beim_ersten_vermerk(
        self, tenant: SessionTenant, bearbeitung: tuple[User, SessionUser]
    ) -> None:
        user = bearbeitung[0]
        _, frueher = konto(tenant, can_process_applications=True)
        eingang = antrag(tenant, status="in_review", received_by=frueher)
        SessionApplication.objects.filter(pk=eingang.pk).update(received_at=eingang.submitted_at)

        _formular(user, tenant, "application_process", eingang, status="received")

        eingang.refresh_from_db()
        assert (eingang.received_at, eingang.received_by) == (eingang.submitted_at, frueher)

    def test_umgewandelt_nur_durch_die_umwandlung(
        self, tenant: SessionTenant, bearbeitung: tuple[User, SessionUser]
    ) -> None:
        eingang = antrag(tenant)

        response = _formular(bearbeitung[0], tenant, "application_process", eingang, status="converted")

        assert response.status_code == 200
        formular = response.context["form"]
        assert antraege.NUR_DURCH_UMWANDLUNG in formular.non_field_errors()
        assert "status" in formular.errors, "Die Auswahl markiert das Feld wie bisher"
        eingang.refresh_from_db()
        assert eingang.status == "submitted"

    def test_antrag_eines_anderen_mandanten(
        self, tenant: SessionTenant, fremd: SessionTenant, bearbeitung: tuple[User, SessionUser]
    ) -> None:
        fremder = antrag(fremd)

        response = _formular(bearbeitung[0], tenant, "application_process", fremder, status="rejected")

        assert response.status_code == 404
        fremder.refresh_from_db()
        assert fremder.status == "submitted"

    def test_seite_zeigt_den_schluessel_im_formular(
        self, tenant: SessionTenant, umwandlung: tuple[User, SessionUser]
    ) -> None:
        eingang = antrag(tenant)
        client = _oberflaeche(umwandlung[0])
        for seite in ("application_process", "application_convert"):
            url = reverse(f"session:{seite}", kwargs={"tenant_slug": tenant.slug, "application_id": eingang.pk})
            response = client.get(url)
            assert response.status_code == 200
            assert f'name="{FORM_FIELD}"' in response.content.decode()


# =============================================================================
# Bearbeiten: Schnittstelle
# =============================================================================


class TestBearbeitenSchnittstelle:
    def test_sitzung_der_oberflaeche_nur_genannte_felder(
        self, tenant: SessionTenant, bearbeitung: tuple[User, SessionUser]
    ) -> None:
        bau = gremium(tenant)
        eingang = antrag(tenant, status="in_review", target_organization=bau)

        response = _api(
            _oberflaeche(bearbeitung[0]),
            tenant,
            antraege.BEARBEITEN,
            {"application": str(eingang.pk), "processing_notes": "Vorlage folgt."},
        )

        assert response.status_code == 201, response.content
        quittung = response.json()
        assert quittung["reference"] == quittung["aggregate_id"] == str(eingang.pk)
        assert quittung["data"] == {"status": "in_review"}
        eingang.refresh_from_db()
        assert (eingang.status, eingang.target_organization, eingang.processing_notes) == (
            "in_review",
            bau,
            "Vorlage folgt.",
        )

    def test_zuordnung_aufheben(self, tenant: SessionTenant, bearbeitung: tuple[User, SessionUser]) -> None:
        eingang = antrag(tenant, target_organization=gremium(tenant))

        response = _api(
            _oberflaeche(bearbeitung[0]),
            tenant,
            antraege.BEARBEITEN,
            {"application": str(eingang.pk), "target_organization": None},
        )

        assert response.status_code == 201, response.content
        eingang.refresh_from_db()
        assert eingang.target_organization is None

    def test_access_token_braucht_api_zugang(self, tenant: SessionTenant) -> None:
        mit, _ = konto(tenant, can_process_applications=True, can_access_api=True)
        ohne, _ = konto(tenant, can_process_applications=True)
        eingang = antrag(tenant)
        inhalt = {"application": str(eingang.pk), "status": "received"}

        with h.eingeschaltet():
            scope = catalog.SITZUNG_SCHREIBEN
            erlaubt = _api(Client(), tenant, antraege.BEARBEITEN, inhalt, Authorization=f"Bearer {_token(mit, scope)}")
            verwehrt = _api(
                Client(), tenant, antraege.BEARBEITEN, inhalt, Authorization=f"Bearer {_token(ohne, scope)}"
            )

        assert erlaubt.status_code == 201, erlaubt.content
        assert verwehrt.status_code == 403
        assert verwehrt.json()["detail"] == befehle.KEIN_API_ZUGANG
        eingang.refresh_from_db()
        assert eingang.status == "received"

    @pytest.mark.parametrize(
        ("rechte", "detail"),
        [({"can_view_applications": True}, befehle.KEIN_RECHT), (None, befehle.KEIN_ZUGANG)],
    )
    def test_rechte_im_mandanten(
        self, tenant: SessionTenant, fremd: SessionTenant, rechte: dict[str, bool] | None, detail: str
    ) -> None:
        user, _ = konto(tenant, **rechte) if rechte else konto(fremd, can_process_applications=True)
        eingang = antrag(tenant)

        response = _api(
            _oberflaeche(user), tenant, antraege.BEARBEITEN, {"application": str(eingang.pk), "status": "rejected"}
        )

        assert response.status_code == 403
        assert response.json()["detail"] == detail
        eingang.refresh_from_db()
        assert eingang.status == "submitted"

    def test_antrag_eines_anderen_mandanten_404(
        self, tenant: SessionTenant, fremd: SessionTenant, bearbeitung: tuple[User, SessionUser]
    ) -> None:
        fremder = antrag(fremd)

        response = _api(
            _oberflaeche(bearbeitung[0]),
            tenant,
            antraege.BEARBEITEN,
            {"application": str(fremder.pk), "status": "rejected"},
        )

        assert response.status_code == 404
        assert response.json()["detail"] == antraege.UNBEKANNT
        fremder.refresh_from_db()
        assert fremder.status == "submitted"

    @pytest.mark.parametrize(
        ("inhalt", "zeiger"),
        [
            ({"status": "erledigt"}, "/status"),
            ({"processing_notes": "x" * 20001}, "/processing_notes"),
            ({"target_organization": "kein-gremium"}, "/target_organization"),
        ],
    )
    def test_ungueltiger_inhalt_422_am_feld(
        self, tenant: SessionTenant, bearbeitung: tuple[User, SessionUser], inhalt: dict[str, Any], zeiger: str
    ) -> None:
        eingang = antrag(tenant)

        response = _api(
            _oberflaeche(bearbeitung[0]), tenant, antraege.BEARBEITEN, {"application": str(eingang.pk), **inhalt}
        )

        assert response.status_code == 422
        assert response.json()["type"].endswith("/validierung")
        assert [fehler["pointer"] for fehler in response.json()["errors"]] == [zeiger]

    def test_ruhendes_oder_fremdes_gremium_ist_unzulaessig(
        self, tenant: SessionTenant, fremd: SessionTenant, bearbeitung: tuple[User, SessionUser]
    ) -> None:
        eingang = antrag(tenant)
        client = _oberflaeche(bearbeitung[0])

        for kandidat in (gremium(tenant, "Ruhend", is_active=False), gremium(fremd)):
            response = _api(
                client,
                tenant,
                antraege.BEARBEITEN,
                {"application": str(eingang.pk), "target_organization": str(kandidat.pk)},
            )
            assert response.status_code == 422
            problem = response.json()
            assert problem["type"].endswith("/unzulaessig")
            assert problem["detail"] == antraege.GREMIUM_UNBEKANNT
            assert problem["errors"] == [{"pointer": "/target_organization", "detail": antraege.GREMIUM_UNBEKANNT}]
        eingang.refresh_from_db()
        assert eingang.target_organization is None

    def test_umgewandelter_antrag_behaelt_seinen_status(
        self, tenant: SessionTenant, umwandlung: tuple[User, SessionUser]
    ) -> None:
        eingang = antrag(tenant)
        client = _oberflaeche(umwandlung[0])
        assert _api(client, tenant, antraege.UMWANDELN, {"application": str(eingang.pk)}).status_code == 201

        response = _api(client, tenant, antraege.BEARBEITEN, {"application": str(eingang.pk), "status": "accepted"})

        assert response.status_code == 422
        assert response.json()["detail"] == antraege.BLEIBT_UMGEWANDELT
        eingang.refresh_from_db()
        assert eingang.status == "converted"


# =============================================================================
# Umwandeln: Oberfläche
# =============================================================================


class TestUmwandelnOberflaeche:
    def test_umwandeln_und_ein_zweites_mal(self, tenant: SessionTenant, umwandlung: tuple[User, SessionUser]) -> None:
        user, session_user = umwandlung
        bau = gremium(tenant)
        eingang = antrag(tenant, application_type="inquiry")

        response = _formular(
            user,
            tenant,
            "application_convert",
            eingang,
            name="  Radwege an der Hauptstraße ",
            paper_type="inquiry",
            main_organization=str(bau.pk),
        )

        vorlage = SessionPaper.objects.get(source_application=eingang)
        assert response.status_code == 302
        assert response["Location"] == reverse(
            "session:paper_detail", kwargs={"tenant_slug": tenant.slug, "paper_id": vorlage.pk}
        )
        meldung = _meldungen(response)
        assert len(meldung) == 1 and meldung[0].startswith("Antrag wurde in eine Vorlage umgewandelt – ")
        assert meldung[0].endswith("Die Vorlage ist im Entwurf und durchläuft den Freigabelauf.")
        assert (vorlage.name, vorlage.paper_type, vorlage.main_organization, vorlage.status) == (
            "Radwege an der Hauptstraße",
            "inquiry",
            bau,
            "draft",
        )
        assert vorlage.created_by == session_user
        eingang.refresh_from_db()
        assert eingang.status == "converted"

        nochmal = _formular(user, tenant, "application_convert", eingang)
        assert nochmal.status_code == 302
        assert _meldungen(nochmal) == [
            f'Der Antrag wurde bereits in die Vorlage "{vorlage.display_reference}" umgewandelt.'
        ]
        assert SessionPaper.objects.filter(source_application=eingang).count() == 1

    def test_ohne_angaben_wie_bisher(self, tenant: SessionTenant, umwandlung: tuple[User, SessionUser]) -> None:
        eingang = antrag(tenant, application_type="amendment")

        response = _formular(umwandlung[0], tenant, "application_convert", eingang, name="   ")

        assert response.status_code == 302
        vorlage = SessionPaper.objects.get(source_application=eingang)
        assert (vorlage.name, vorlage.paper_type, vorlage.main_organization) == (eingang.title, "amendment", None)

    def test_doppelt_abgeschickt_wirkt_einmal(
        self, tenant: SessionTenant, umwandlung: tuple[User, SessionUser]
    ) -> None:
        eingang = antrag(tenant)
        daten = {"name": "Bänke", FORM_FIELD: str(uuid.uuid4())}

        erste = _formular(umwandlung[0], tenant, "application_convert", eingang, **daten)
        zweite = _formular(umwandlung[0], tenant, "application_convert", eingang, **daten)

        assert _meldungen(erste) == _meldungen(zweite)
        assert SessionPaper.objects.filter(source_application=eingang).count() == 1

    @pytest.mark.parametrize("status", ["rejected", "withdrawn"])
    def test_abgelehnt_oder_zurueckgezogen(
        self, tenant: SessionTenant, umwandlung: tuple[User, SessionUser], status: str
    ) -> None:
        eingang = antrag(tenant, status=status)

        response = _formular(umwandlung[0], tenant, "application_convert", eingang, name="Vorlage")

        assert response.status_code == 302
        assert response["Location"] == reverse(
            "session:application_detail", kwargs={"tenant_slug": tenant.slug, "application_id": eingang.pk}
        )
        anzeige = dict(SessionApplication._meta.get_field("status").flatchoices)[status]
        assert _meldungen(response) == [
            f"Umwandlung nicht möglich: Ein Antrag im Status „{anzeige}“ wird nicht in eine Vorlage umgewandelt."
        ]
        assert not SessionPaper.objects.filter(source_application=eingang).exists()

    def test_nummernkreis_ohne_nummer(
        self, tenant: SessionTenant, umwandlung: tuple[User, SessionUser], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        satz = "Keine freie Nummer gefunden – bitte den Zählerstand prüfen."

        def scheitern(*args: Any, **kwargs: Any) -> Any:
            raise NumberingError(satz)

        monkeypatch.setattr(antraege, "convert_to_paper", scheitern)
        eingang = antrag(tenant)

        response = _formular(umwandlung[0], tenant, "application_convert", eingang)
        assert _meldungen(response) == [f"Umwandlung nicht möglich: {satz}"]

        api = _api(_oberflaeche(umwandlung[0]), tenant, antraege.UMWANDELN, {"application": str(eingang.pk)})
        assert api.status_code == 409
        assert api.json()["type"].endswith("/keine-nummer")


# =============================================================================
# Umwandeln: Schnittstelle
# =============================================================================


class TestUmwandelnSchnittstelle:
    def test_quittung_nennt_die_vorlage(self, tenant: SessionTenant, umwandlung: tuple[User, SessionUser]) -> None:
        eingang = antrag(tenant)
        client = _oberflaeche(umwandlung[0])

        erste = _api(client, tenant, antraege.UMWANDELN, {"application": str(eingang.pk), "paper_type": "proposal"})
        zweite = _api(client, tenant, antraege.UMWANDELN, {"application": str(eingang.pk)})

        assert erste.status_code == zweite.status_code == 201, erste.content
        vorlage = SessionPaper.objects.get(source_application=eingang)
        assert vorlage.paper_type == "proposal"
        assert erste.json()["aggregate_id"] == zweite.json()["aggregate_id"] == str(vorlage.pk)
        assert erste.json()["data"] == {"antrag": str(eingang.pk), "angelegt": True}
        assert zweite.json()["data"] == {"antrag": str(eingang.pk), "angelegt": False}

    def test_braucht_beide_rechte(self, tenant: SessionTenant, bearbeitung: tuple[User, SessionUser]) -> None:
        eingang = antrag(tenant)

        response = _api(_oberflaeche(bearbeitung[0]), tenant, antraege.UMWANDELN, {"application": str(eingang.pk)})

        assert response.status_code == 403
        assert response.json()["detail"] == befehle.KEIN_RECHT
        assert not SessionPaper.objects.exists()

    def test_access_token(self, tenant: SessionTenant) -> None:
        user, _ = konto(tenant, can_process_applications=True, can_create_papers=True, can_access_api=True)
        eingang = antrag(tenant)

        with h.eingeschaltet():
            response = _api(
                Client(),
                tenant,
                antraege.UMWANDELN,
                {"application": str(eingang.pk)},
                Authorization=f"Bearer {_token(user, catalog.SITZUNG_SCHREIBEN)}",
            )

        assert response.status_code == 201, response.content
        assert SessionPaper.objects.filter(source_application=eingang, status="draft").exists()

    def test_fremdes_federfuehrendes_gremium(
        self, tenant: SessionTenant, fremd: SessionTenant, umwandlung: tuple[User, SessionUser]
    ) -> None:
        eingang = antrag(tenant)

        response = _api(
            _oberflaeche(umwandlung[0]),
            tenant,
            antraege.UMWANDELN,
            {"application": str(eingang.pk), "main_organization": str(gremium(fremd).pk)},
        )

        assert response.status_code == 422
        assert response.json()["type"].endswith("/unzulaessig")
        assert response.json()["errors"][0]["pointer"] == "/main_organization"
        eingang.refresh_from_db()
        assert eingang.status == "submitted"

    def test_antrag_eines_anderen_mandanten_404(
        self, tenant: SessionTenant, fremd: SessionTenant, umwandlung: tuple[User, SessionUser]
    ) -> None:
        fremder = antrag(fremd)

        response = _api(_oberflaeche(umwandlung[0]), tenant, antraege.UMWANDELN, {"application": str(fremder.pk)})

        assert response.status_code == 404
        assert not SessionPaper.objects.exists()

    @pytest.mark.parametrize(
        ("inhalt", "zeiger"),
        [({"paper_type": "beschluss"}, "/paper_type"), ({"name": "x" * 501}, "/name"), ({"name": "  "}, "/name")],
    )
    def test_ungueltiger_inhalt_422(
        self, tenant: SessionTenant, umwandlung: tuple[User, SessionUser], inhalt: dict[str, Any], zeiger: str
    ) -> None:
        eingang = antrag(tenant)

        response = _api(
            _oberflaeche(umwandlung[0]), tenant, antraege.UMWANDELN, {"application": str(eingang.pk), **inhalt}
        )

        assert response.status_code == 422
        assert [fehler["pointer"] for fehler in response.json()["errors"]] == [zeiger]
        assert not SessionPaper.objects.exists()


# =============================================================================
# Einreichen und Zurücknehmen über die Schnittstelle (Issue #542)
# =============================================================================

EINREICHUNG: dict[str, Any] = {
    "application_type": "motion",
    "title": "Mehr Bänke im Stadtpark",
    "resolution_proposal": "Zehn Bänke aufstellen.",
    "justification": "Aufenthaltsqualität.",
    "submitter": {"name": "Erika Mustermann", "email": "erika@example.org"},
}


@pytest.fixture
def fraktion(tenant: SessionTenant) -> Any:
    """Fraktion, die ein Einreichungs-Token in Work verbunden hat, mit einem Mitglied, das einreichen darf."""
    from apps.work.motions.ris_submission import connect_with_token

    _, roh = SessionAPIToken.create_token(tenant, "Fraktion A", can_submit_applications=True)
    organization = cast(Any, OrganizationFactory)()
    role = cast(Any, RoleFactory)(organization=organization, permissions=["motions.submit_to_ris"])
    member = cast(Any, MembershipFactory)(organization=organization, roles=[role])
    connect_with_token(organization, roh, member)
    organization.member = member
    return organization


def _einreichung(fraktion: Any, **felder: Any) -> dict[str, Any]:
    return {**EINREICHUNG, "submitting_organization": str(fraktion.pk), **felder}


class TestEinreichenUeberDieSchnittstelle:
    def test_browser_sitzung_und_zuruecknehmen(self, tenant: SessionTenant, fraktion: Any) -> None:
        client = _oberflaeche(fraktion.member.user)

        response = _api(client, tenant, commands.SUBMIT, _einreichung(fraktion))

        assert response.status_code == 201, response.content
        eingang = SessionApplication.objects.get(tenant=tenant)
        assert response.json()["aggregate_id"] == str(eingang.pk)
        assert response.json()["reference"] == eingang.reference
        assert (eingang.submitting_organization_id, eingang.submitted_by_user_id) == (
            fraktion.pk,
            fraktion.member.user_id,
        )

        zurueck = _api(client, tenant, commands.WITHDRAW, {"submission": str(eingang.pk)})
        assert zurueck.status_code == 201, zurueck.content
        assert zurueck.json()["data"] == {"status": "withdrawn", "previous_status": "submitted"}

    def test_access_token_mit_scope_einreichung(self, tenant: SessionTenant, fraktion: Any) -> None:
        user = fraktion.member.user
        with h.eingeschaltet():
            erlaubt = _api(
                Client(),
                tenant,
                commands.SUBMIT,
                _einreichung(fraktion),
                Authorization=f"Bearer {_token(user, catalog.EINREICHUNG_SCHREIBEN)}",
            )
            ohne_scope = _api(
                Client(),
                tenant,
                commands.SUBMIT,
                _einreichung(fraktion, title="Zweiter Antrag"),
                Authorization=f"Bearer {_token(user, catalog.SITZUNG_SCHREIBEN)}",
            )

        assert erlaubt.status_code == 201, erlaubt.content
        assert ohne_scope.status_code == 403
        assert ohne_scope.json()["detail"] == schnittstelle.SCOPE_MISSING
        assert SessionApplication.objects.filter(tenant=tenant).count() == 1

    def test_idempotency_key_ist_pflicht(self, tenant: SessionTenant, fraktion: Any) -> None:
        response = _oberflaeche(fraktion.member.user).post(
            f"/api/mandari/v1/session/{tenant.slug}/befehle/{commands.SUBMIT}/v1",
            data=json.dumps(_einreichung(fraktion)),
            content_type="application/json",
        )

        assert response.status_code == 400
        assert not SessionApplication.objects.exists()

    def test_ohne_recht_der_organisation(self, tenant: SessionTenant, fraktion: Any) -> None:
        mitglied = cast(Any, MembershipFactory)(organization=fraktion)

        response = _api(_oberflaeche(mitglied.user), tenant, commands.SUBMIT, _einreichung(fraktion))

        assert response.status_code == 403
        assert response.json()["detail"] == commands.NOT_ALLOWED
        assert not SessionApplication.objects.exists()

    def test_anlagen_nur_im_selben_prozess(self, tenant: SessionTenant, fraktion: Any) -> None:
        anlage = {"name": "plan.pdf", "size": 3, "sha256": "0" * 64}

        response = _api(
            _oberflaeche(fraktion.member.user), tenant, commands.SUBMIT, _einreichung(fraktion, attachments=[anlage])
        )

        assert response.status_code == 422
        assert response.json()["errors"] == [{"pointer": "/attachments/0", "detail": "Datei fehlt"}]
        assert not SessionApplication.objects.exists()
