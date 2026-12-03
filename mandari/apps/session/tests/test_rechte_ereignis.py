# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ereignis ``session.grant.changed`` (Issue #775, ADR „Rechte mit Geltungsbereich“): eines je vergebener oder
aufgehobener Zuweisung – auch für die Spiegel der Rollen eines Kontos –, nach dem Schalter der Session-Ereignisse.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, cast

import pytest
from django.utils import timezone

from apps.common.tests.factories import UserFactory
from apps.events.models import Event
from apps.session.models import SessionOrganization, SessionRole, SessionRoleAssignment, SessionTenant, SessionUser
from apps.session.rechte import zuweisungen
from apps.session.rechte.bereiche import AMT

pytestmark = pytest.mark.django_db

TYP = zuweisungen.GRANT_CHANGED


@pytest.fixture
def tenant() -> SessionTenant:
    tenant = SessionTenant.objects.create(name="Stadt Ereignis", slug="stadt-ereignis", hub_events="aktiv")
    tenant.scoped_permissions_enabled = True
    tenant.save(update_fields=["scoped_permissions_enabled"])
    return tenant


@pytest.fixture
def rollen(tenant: SessionTenant) -> dict[str, SessionRole]:
    return SessionRole.create_default_roles(tenant)


def _konto(tenant: SessionTenant) -> SessionUser:
    return SessionUser.objects.create(user=cast(Any, UserFactory)(), tenant=tenant)


def _ereignisse() -> list[dict[str, Any]]:
    return [e.payload for e in Event.objects.filter(type=TYP).order_by("id")]


def test_rollen_eines_kontos_vergeben_und_entziehen(tenant: SessionTenant, rollen: dict[str, SessionRole]) -> None:
    konto = _konto(tenant)
    konto.roles.add(rollen["clerk"])
    spiegel = SessionRoleAssignment.objects.get(user=konto, role=rollen["clerk"])
    assert _ereignisse() == [
        {
            "assignment": str(spiegel.pk),
            "user": str(konto.pk),
            "role": str(rollen["clerk"].pk),
            "scope_type": "mandant",
            "source": "manuell",
            "change": "granted",
        }
    ]
    konto.roles.remove(rollen["clerk"])
    assert [(e["assignment"], e["change"]) for e in _ereignisse()] == [
        (str(spiegel.pk), "granted"),
        (str(spiegel.pk), "revoked"),
    ]
    event = Event.objects.filter(type=TYP).first()
    assert event is not None
    assert event.aggregate_type == "RoleAssignment" and event.visibility == "personenbezogen"
    assert event.tenant_ref == f"session:{tenant.pk}"


def test_rollen_leeren_meldet_jede_zuweisung(tenant: SessionTenant, rollen: dict[str, SessionRole]) -> None:
    konto = _konto(tenant)
    konto.roles.add(rollen["clerk"], rollen["viewer"])
    konto.roles.clear()
    aenderungen = [e["change"] for e in _ereignisse()]
    assert aenderungen.count("granted") == 2 and aenderungen.count("revoked") == 2


def test_zuweisung_mit_bereich_und_frist(tenant: SessionTenant, rollen: dict[str, SessionRole]) -> None:
    amt = SessionOrganization.objects.create(tenant=tenant, name="Bauamt", organization_type="department")
    konto = _konto(tenant)
    bis = timezone.localdate() + timedelta(days=30)
    zuweisung = zuweisungen.zuweisen(
        konto, rollen["clerk"], bereich_art=AMT, bereich_kennung=amt.pk, gueltig_bis=bis, vermerk="Vertretung"
    )
    assert _ereignisse() == [
        {
            "assignment": str(zuweisung.pk),
            "user": str(konto.pk),
            "role": str(rollen["clerk"].pk),
            "scope_type": "amt",
            "scope_id": str(amt.pk),
            "source": "manuell",
            "change": "granted",
            "valid_until": bis.isoformat(),
        }
    ]
    assert zuweisungen.aufheben(zuweisung)
    # Eine zweite Aufhebung meldet nichts mehr
    assert not zuweisungen.aufheben(zuweisung)
    assert [e["change"] for e in _ereignisse()] == ["granted", "revoked"]


def test_spiegel_ueber_den_dienst_nur_einmal_gemeldet(tenant: SessionTenant, rollen: dict[str, SessionRole]) -> None:
    konto = _konto(tenant)
    zuweisung = zuweisungen.zuweisen(konto, rollen["viewer"])
    assert [e["assignment"] for e in _ereignisse()] == [str(zuweisung.pk)]
    zuweisungen.aufheben(zuweisung)
    assert [e["change"] for e in _ereignisse()] == ["granted", "revoked"]
    assert not konto.roles.filter(pk=rollen["viewer"].pk).exists()


def test_ohne_ereignisse_im_mandanten_nichts(tenant: SessionTenant, rollen: dict[str, SessionRole]) -> None:
    tenant.hub_events = "aus"
    tenant.save(update_fields=["hub_events"])
    konto = _konto(tenant)
    konto.roles.add(rollen["clerk"])
    konto.roles.remove(rollen["clerk"])
    assert _ereignisse() == []
    # Die Zuweisungen selbst gibt es trotzdem
    assert SessionRoleAssignment.objects.filter(user=konto).count() == 1


def test_abgleich_nach_migrate_meldet_nichts(tenant: SessionTenant, rollen: dict[str, SessionRole]) -> None:
    konto = _konto(tenant)
    konto.roles.add(rollen["clerk"])
    SessionRoleAssignment.objects.filter(user=konto).delete()
    vorher = len(_ereignisse())
    assert zuweisungen.abgleichen() == {"angelegt": 1, "aufgehoben": 0}
    assert len(_ereignisse()) == vorher
