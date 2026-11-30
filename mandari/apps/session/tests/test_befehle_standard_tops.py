# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Standard-Tagesordnungspunkte als Befehle (Issue #1589): ``session.standard_agenda_item.create``, ``.update``,
``.delete``.

Die Seite „Textbausteine und Standard-TOPs“ liest nur das Formular und ruft den Befehl, den auch die Schnittstelle
anbietet. Geprüft werden Meldungen, Prüfprotokoll mit Weg, Mandantentrennung, Rechte und doppelt abgeschickte
Formulare.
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
from apps.common.api.idempotency import FORM_FIELD
from apps.session.befehle import textbausteine
from apps.session.models import (
    SessionAuditLog,
    SessionOrganization,
    SessionStandardAgendaItem,
    SessionTenant,
    SessionUser,
)
from apps.session.tests.test_befehle_textbausteine import konto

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


@pytest.fixture
def verwaltung(tenant: SessionTenant) -> tuple[User, SessionUser]:
    return konto(tenant, can_manage_settings=True)


@pytest.fixture
def rat(tenant: SessionTenant) -> SessionOrganization:
    return SessionOrganization.objects.create(tenant=tenant, name="Rat")


def _formular(user: User, tenant: SessionTenant, **daten: str) -> list[str]:
    client = Client()
    client.force_login(user)
    response = client.post(reverse("session:standard_item_manage", kwargs={"tenant_slug": tenant.slug}), daten)
    assert response.status_code == 302
    return [str(meldung) for meldung in get_messages(response.wsgi_request)]


def _api(user: User, tenant: SessionTenant, befehl: str, inhalt: dict[str, Any]) -> Any:
    client = Client()
    client.force_login(user)
    return client.post(
        f"/api/mandari/v1/session/{tenant.slug}/befehle/{befehl}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )


class TestOberflaeche:
    def test_anlegen_aendern_loeschen(
        self, tenant: SessionTenant, verwaltung: tuple[User, SessionUser], rat: SessionOrganization
    ) -> None:
        user, session_user = verwaltung

        assert _formular(
            user, tenant, name="  Mitteilungen ", organization=str(rat.pk), placement="end", order="3", is_public="1"
        ) == ["Standard-TOP „Mitteilungen“ angelegt."]
        top = SessionStandardAgendaItem.objects.get(tenant=tenant)
        assert (top.name, top.organization_id, top.placement, top.order, top.is_public, top.is_active) == (
            "Mitteilungen",
            rat.pk,
            "end",
            3,
            True,
            True,
        )
        eintrag = SessionAuditLog.objects.get(tenant=tenant, object_id=top.pk, action="create")
        assert eintrag.user_id == session_user.pk
        assert eintrag.changes == {"betreff": "Mitteilungen", "position": "end", "weg": "oberflaeche"}

        assert _formular(user, tenant, item_id=str(top.pk), name="Anfragen", placement="start", is_active="0") == [
            "Standard-TOP „Anfragen“ gespeichert."
        ]
        top.refresh_from_db()
        assert (top.name, top.organization_id, top.placement, top.is_public, top.is_active) == (
            "Anfragen",
            None,
            "start",
            False,
            False,
        )

        assert _formular(user, tenant, item_id=str(top.pk), action="delete") == ["Standard-TOP gelöscht."]
        assert not SessionStandardAgendaItem.objects.exists()
        assert SessionAuditLog.objects.filter(tenant=tenant, object_id=top.pk, action="delete").exists()

    def test_ohne_betreff(self, tenant: SessionTenant, verwaltung: tuple[User, SessionUser]) -> None:
        assert _formular(verwaltung[0], tenant, name="   ") == ["Bitte einen Betreff angeben."]
        assert not SessionStandardAgendaItem.objects.exists()

    def test_gremium_eines_anderen_mandanten(
        self, tenant: SessionTenant, fremd: SessionTenant, verwaltung: tuple[User, SessionUser]
    ) -> None:
        fremdes = SessionOrganization.objects.create(tenant=fremd, name="Rat")
        meldungen = _formular(verwaltung[0], tenant, name="Eröffnung", organization=str(fremdes.pk))
        assert meldungen == [textbausteine.GREMIUM_UNBEKANNT]
        assert not SessionStandardAgendaItem.objects.exists()

    def test_top_eines_anderen_mandanten_und_unbekannte_kennung(
        self, tenant: SessionTenant, fremd: SessionTenant, verwaltung: tuple[User, SessionUser]
    ) -> None:
        fremder = SessionStandardAgendaItem.objects.create(tenant=fremd, name="Eröffnung")
        user = verwaltung[0]

        assert _formular(user, tenant, item_id=str(fremder.pk), name="Gekapert") == [textbausteine.TOP_UNBEKANNT]
        assert _formular(user, tenant, item_id=str(fremder.pk), action="delete") == [textbausteine.TOP_UNBEKANNT]
        # Eine unbekannte Kennung legt keinen neuen Punkt an (bisher entstand dabei einer)
        assert _formular(user, tenant, item_id=str(uuid.uuid4()), name="Neu") == [textbausteine.TOP_UNBEKANNT]
        fremder.refresh_from_db()
        assert fremder.name == "Eröffnung"
        assert not SessionStandardAgendaItem.objects.filter(tenant=tenant).exists()

    def test_doppelt_abgeschickt_wirkt_einmal(
        self, tenant: SessionTenant, verwaltung: tuple[User, SessionUser]
    ) -> None:
        daten = {"name": "Eröffnung", FORM_FIELD: str(uuid.uuid4())}
        assert _formular(verwaltung[0], tenant, **daten) == _formular(verwaltung[0], tenant, **daten)
        assert SessionStandardAgendaItem.objects.filter(tenant=tenant).count() == 1

    def test_ohne_recht(self, tenant: SessionTenant) -> None:
        user, _ = konto(tenant, can_view_meetings=True)
        client = Client()
        client.force_login(user)
        response = client.post(
            reverse("session:standard_item_manage", kwargs={"tenant_slug": tenant.slug}), {"name": "Eröffnung"}
        )
        assert response.status_code in {302, 403}
        assert not SessionStandardAgendaItem.objects.exists()


class TestSchnittstelle:
    def test_anlegen_und_aendern(self, tenant: SessionTenant, verwaltung: tuple[User, SessionUser]) -> None:
        user = verwaltung[0]
        response = _api(user, tenant, textbausteine.TOP_ANLEGEN, {"name": "Eröffnung", "order": 1})
        assert response.status_code == 201, response.content
        top = SessionStandardAgendaItem.objects.get(pk=response.json()["aggregate_id"])
        assert (top.tenant_id, top.placement, top.is_public, top.is_active) == (tenant.pk, "start", True, True)

        response = _api(user, tenant, textbausteine.TOP_AENDERN, {"standard_agenda_item": str(top.pk), "order": 5})
        assert response.status_code == 201, response.content
        top.refresh_from_db()
        assert (top.name, top.order) == ("Eröffnung", 5)

    def test_regeln_und_vertrag(self, tenant: SessionTenant, verwaltung: tuple[User, SessionUser]) -> None:
        user = verwaltung[0]
        response = _api(
            user, tenant, textbausteine.TOP_ANLEGEN, {"name": "Eröffnung", "organization": str(uuid.uuid4())}
        )
        assert response.status_code == 422
        assert response.json()["detail"] == textbausteine.GREMIUM_UNBEKANNT
        response = _api(user, tenant, textbausteine.TOP_ANLEGEN, {"name": "Eröffnung", "placement": "mitte"})
        assert response.status_code == 422
        response = _api(user, tenant, textbausteine.TOP_LOESCHEN, {"standard_agenda_item": str(uuid.uuid4())})
        assert response.status_code == 404
        assert not SessionStandardAgendaItem.objects.exists()

    def test_ohne_recht_403(self, tenant: SessionTenant) -> None:
        user, _ = konto(tenant, can_view_meetings=True)
        response = _api(user, tenant, textbausteine.TOP_ANLEGEN, {"name": "Eröffnung"})
        assert response.status_code == 403
        assert not SessionStandardAgendaItem.objects.exists()
