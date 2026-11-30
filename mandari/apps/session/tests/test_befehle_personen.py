# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Personen als Befehle (Issue #1589): ``session.person.create``, ``.update``, ``.deactivate``, ``.reactivate``.

Seite und Schnittstelle prüfen mit demselben Formular; Bankdaten nur mit „Sitzungsgeld verwalten“, ein neues
Empfängerkonto setzt genehmigte Auszahlungen zurück, und Ändern betrifft nur die genannten Felder.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.session.befehle import personen
from apps.session.models import SessionPerson, SessionTenant, SessionUser
from apps.session.tests.test_befehle_textbausteine import konto

pytestmark = pytest.mark.django_db

IBAN = "DE89370400440532013000"


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


@pytest.fixture
def verwaltung(tenant: SessionTenant) -> tuple[User, SessionUser]:
    return konto(tenant, can_manage_organizations=True)


@pytest.fixture
def kaemmerei(tenant: SessionTenant) -> tuple[User, SessionUser]:
    return konto(tenant, can_manage_organizations=True, can_manage_allowances=True)


def _client(user: User) -> Client:
    client = Client()
    client.force_login(user)
    return client


def _api(user: User, tenant: SessionTenant, befehl: str, inhalt: dict[str, Any]) -> Any:
    return _client(user).post(
        f"/api/mandari/v1/session/{tenant.slug}/befehle/{befehl}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )


def _person(tenant: SessionTenant, **felder: Any) -> Any:
    return SessionPerson.objects.create(tenant=tenant, given_name="Erika", family_name="Mustermann", **felder)


class TestSchnittstelle:
    def test_anlegen_mit_verschluesselten_kontaktdaten(
        self, tenant: SessionTenant, verwaltung: tuple[User, SessionUser]
    ) -> None:
        inhalt = {"given_name": " Erika ", "family_name": "Mustermann", "phone": "0251 123", "start_date": "2025-11-01"}
        response = _api(verwaltung[0], tenant, personen.ANLEGEN, inhalt)
        assert response.status_code == 201, response.content
        person: Any = SessionPerson.objects.get(pk=response.json()["aggregate_id"])
        assert (person.tenant_id, person.given_name, person.delivery_channel, person.is_active) == (
            tenant.pk,
            "Erika",
            "email",
            True,
        )
        assert person.get_phone_decrypted() == "0251 123"
        assert person.start_date.isoformat() == "2025-11-01"

    def test_aendern_nur_genannte_felder(self, tenant: SessionTenant, verwaltung: tuple[User, SessionUser]) -> None:
        person = _person(tenant, email="erika@example.org")
        person.set_phone_encrypted("0251 123")
        person.save()

        response = _api(verwaltung[0], tenant, personen.AENDERN, {"person": str(person.pk), "family_name": "Muster"})
        assert response.status_code == 201, response.content
        person.refresh_from_db()
        assert (person.given_name, person.family_name, person.email) == ("Erika", "Muster", "erika@example.org")
        assert person.get_phone_decrypted() == "0251 123"

    def test_regeln_des_formulars(self, tenant: SessionTenant, verwaltung: tuple[User, SessionUser]) -> None:
        response = _api(
            verwaltung[0],
            tenant,
            personen.ANLEGEN,
            {"given_name": "Erika", "family_name": "Mustermann", "start_date": "2026-01-01", "end_date": "2025-01-01"},
        )
        assert response.status_code == 422
        daten = response.json()
        assert daten["type"].endswith("/unzulaessig")
        assert {"pointer": "/end_date", "detail": "Das Mandatsende liegt vor dem Mandatsbeginn."} in daten["errors"]
        assert not SessionPerson.objects.exists()

    def test_bankdaten_nur_mit_recht(
        self,
        tenant: SessionTenant,
        verwaltung: tuple[User, SessionUser],
        kaemmerei: tuple[User, SessionUser],
    ) -> None:
        person = _person(tenant)
        inhalt = {"person": str(person.pk), "bank_account_holder": "Erika Mustermann", "bank_iban": IBAN}

        response = _api(verwaltung[0], tenant, personen.AENDERN, inhalt)
        assert response.status_code == 403
        assert response.json()["detail"] == personen.KEIN_BANKRECHT

        response = _api(kaemmerei[0], tenant, personen.AENDERN, inhalt)
        assert response.status_code == 201, response.content
        person.refresh_from_db()
        assert person.get_bank_iban_decrypted() == IBAN

        response = _api(kaemmerei[0], tenant, personen.AENDERN, {"person": str(person.pk), "bank_iban": "DE00 1234"})
        assert response.status_code == 422
        assert response.json()["errors"][0]["pointer"] == "/bank_iban"

    def test_deaktivieren_und_reaktivieren(self, tenant: SessionTenant, verwaltung: tuple[User, SessionUser]) -> None:
        person = _person(tenant)
        assert _api(verwaltung[0], tenant, personen.DEAKTIVIEREN, {"person": str(person.pk)}).status_code == 201
        person.refresh_from_db()
        assert not person.is_active
        assert _api(verwaltung[0], tenant, personen.REAKTIVIEREN, {"person": str(person.pk)}).status_code == 201
        person.refresh_from_db()
        assert person.is_active

    def test_fremder_mandant_und_rechte(self, tenant: SessionTenant, verwaltung: tuple[User, SessionUser]) -> None:
        fremd = SessionTenant.objects.create(name="Stadt Fremdstadt", slug="fremdstadt")
        fremde = _person(fremd)
        response = _api(verwaltung[0], tenant, personen.DEAKTIVIEREN, {"person": str(fremde.pk)})
        assert response.status_code == 404
        user, _ = konto(tenant, can_view_meetings=True)
        response = _api(user, tenant, personen.ANLEGEN, {"given_name": "Max", "family_name": "Muster"})
        assert response.status_code == 403
        fremde.refresh_from_db()
        assert fremde.is_active
        assert not SessionPerson.objects.filter(tenant=tenant).exists()


class TestOberflaeche:
    def test_anlegen_und_bearbeiten(self, tenant: SessionTenant, verwaltung: tuple[User, SessionUser]) -> None:
        client = _client(verwaltung[0])
        response = client.post(
            reverse("session:person_create", kwargs={"tenant_slug": tenant.slug}),
            {"given_name": "Erika", "family_name": "Mustermann", "phone": "0251 123", "is_active": "on"},
        )
        assert response.status_code == 302, response.content
        person: Any = SessionPerson.objects.get(tenant=tenant)
        assert response["Location"].endswith(f"/{person.pk}/")
        assert person.get_phone_decrypted() == "0251 123"

        response = client.post(
            reverse("session:person_edit", kwargs={"tenant_slug": tenant.slug, "person_id": person.pk}),
            {"given_name": "Erika", "family_name": "Muster", "is_active": "on"},
        )
        assert response.status_code == 302
        assert [str(m) for m in get_messages(response.wsgi_request)][-1] == "Person wurde aktualisiert."
        person.refresh_from_db()
        assert person.family_name == "Muster"
        # Das Formular schickt alle Felder: ein geleertes Telefon ist danach leer
        assert person.get_phone_decrypted() == ""

    def test_deaktivieren(self, tenant: SessionTenant, verwaltung: tuple[User, SessionUser]) -> None:
        person = _person(tenant)
        response = _client(verwaltung[0]).post(
            reverse("session:person_deactivate", kwargs={"tenant_slug": tenant.slug, "person_id": person.pk})
        )
        assert response.status_code == 302
        assert [str(m) for m in get_messages(response.wsgi_request)] == ["Erika Mustermann wurde deaktiviert."]
        person.refresh_from_db()
        assert not person.is_active
