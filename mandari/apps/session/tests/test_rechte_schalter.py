# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Schalter „Rechte mit Geltungsbereich“ in den Einstellungen (Issue #775): nur die Administration des Mandanten, als
Befehl ``session.scoped_permissions.save`` mit Prüfprotokoll, in beiden Erscheinungsbildern.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, cast

import pytest
from django.test import Client

from apps.common.tests.factories import UserFactory
from apps.session.befehle import einstellungen
from apps.session.models import SessionAuditLog, SessionRole, SessionTenant, SessionUser

pytestmark = pytest.mark.django_db


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Schalter", slug="stadt-schalter")


def _client(tenant: SessionTenant, **rechte: bool) -> tuple[Client, SessionUser]:
    konto = SessionUser.objects.create(user=cast(Any, UserFactory)(), tenant=tenant)
    konto.roles.add(SessionRole.objects.create(tenant=tenant, name=f"Rolle {uuid.uuid4().hex[:6]}", **rechte))
    client = Client()
    client.force_login(konto.user)
    return client, konto


def _seite(tenant: SessionTenant) -> str:
    return f"/session/{tenant.slug}/settings/users/"


@pytest.mark.parametrize("neu", [False, True])
def test_administration_schaltet_ein_und_aus(tenant: SessionTenant, neu: bool) -> None:
    SessionTenant.objects.filter(pk=tenant.pk).update(session_new_design=neu)
    client, _ = _client(tenant, is_admin=True)
    assert "Rechte mit Geltungsbereich" in client.get(_seite(tenant)).content.decode()

    ziel = f"/session/{tenant.slug}/settings/users/geltungsbereich/"
    assert client.post(ziel, {"enabled": "1"}).status_code == 302
    tenant.refresh_from_db()
    assert tenant.scoped_permissions_enabled
    eintrag = SessionAuditLog.objects.filter(tenant=tenant, action="update").latest("seq")
    assert eintrag.changes["rechte_mit_geltungsbereich"] == {"alt": False, "neu": True}

    assert client.post(ziel, {"enabled": "0"}).status_code == 302
    tenant.refresh_from_db()
    assert not tenant.scoped_permissions_enabled


@pytest.mark.parametrize("neu", [False, True])
def test_ohne_administrator_rolle_weder_schalter_noch_wirkung(tenant: SessionTenant, neu: bool) -> None:
    SessionTenant.objects.filter(pk=tenant.pk).update(session_new_design=neu)
    client, _ = _client(tenant, can_manage_users=True, can_manage_settings=True)
    seite = client.get(_seite(tenant)).content.decode()
    assert "settings/users/geltungsbereich/" not in seite
    client.post(f"/session/{tenant.slug}/settings/users/geltungsbereich/", {"enabled": "1"})
    tenant.refresh_from_db()
    assert not tenant.scoped_permissions_enabled


def test_befehl_ueber_die_schnittstelle_nur_fuer_die_administration(tenant: SessionTenant) -> None:
    def senden(client: Client) -> Any:
        return client.post(
            f"/api/mandari/v1/session/{tenant.slug}/befehle/{einstellungen.GELTUNGSBEREICH}/v1",
            data=json.dumps({"enabled": True}),
            content_type="application/json",
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )

    verwaltung, _ = _client(tenant, can_manage_users=True, can_access_api=True)
    assert senden(verwaltung).status_code == 403
    admin, _ = _client(tenant, is_admin=True)
    antwort = senden(admin)
    assert antwort.status_code in (200, 201), antwort.content
    assert antwort.json()["data"]["status"] == "eingeschaltet"
    tenant.refresh_from_db()
    assert tenant.scoped_permissions_enabled


def test_nie_ueber_ein_access_token(tenant: SessionTenant) -> None:
    """Nur die Person selbst: Auch ein Access-Token im Namen einer Administratorin wird abgewiesen."""
    from apps.session.tests._befehle import mit_token

    _, admin = _client(tenant, is_admin=True)
    antwort, _app = mit_token(admin, tenant, einstellungen.GELTUNGSBEREICH, {"enabled": True})
    assert antwort.status_code == 403
    tenant.refresh_from_db()
    assert not tenant.scoped_permissions_enabled
