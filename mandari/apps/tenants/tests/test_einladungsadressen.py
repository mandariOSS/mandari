# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Adressen der Einladungen in Work und Session sind verschlüsselt (Issue #1695): gespeichert als Geheimtext, gefunden
unter den offenen Einladungen nach dem Entschlüsseln, ohne Beachtung von Rand und Schreibweise.
"""

from __future__ import annotations

import importlib
from datetime import timedelta
from typing import Any

import pytest
from django.apps import apps as django_apps
from django.db import models
from django.db.models.functions import Cast
from django.utils import timezone

from apps.accounts import orphaned_accounts
from apps.common.feldverschluesselung import PRAEFIX, mit_adresse
from apps.common.tests import factories
from apps.session import konten
from apps.session.models import SessionInvitation, SessionTenant
from apps.tenants import schreiben
from apps.tenants.models import Organization, UserInvitation
from apps.work.organization import selectors

#: Fabrik ohne Typangaben (factory_boy): als Any, wie in den übrigen Tests
UserFactory: Any = factories.UserFactory

pytestmark = pytest.mark.django_db


def _roh(modell: type[models.Model], pk: Any) -> str:
    return str(
        modell._base_manager.filter(pk=pk)
        .annotate(_roh=Cast("email", output_field=models.TextField()))
        .values_list("_roh", flat=True)
        .get()
    )


def _einladung(org: Organization, email: str, **felder: Any) -> UserInvitation:
    felder.setdefault("invited_by", UserFactory())
    felder.setdefault("expires_at", timezone.now() + timedelta(days=7))
    return UserInvitation.objects.create(organization=org, email=email, **felder)


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


def test_adresse_steht_verschluesselt(org: Organization, tenant: SessionTenant) -> None:
    work = _einladung(org, "neu@example.org")
    session = SessionInvitation.create_for_tenant(tenant=tenant, email="neu@example.org")
    assert _roh(UserInvitation, work.pk).startswith(PRAEFIX)
    assert _roh(SessionInvitation, session.pk).startswith(PRAEFIX)
    assert UserInvitation.objects.get(pk=work.pk).email == "neu@example.org"
    assert SessionInvitation.objects.get(pk=session.pk).email == "neu@example.org"


def test_mit_adresse_ohne_rand_und_schreibweise(org: Organization) -> None:
    gesucht = _einladung(org, "Neu@Example.org")
    _einladung(org, "andere@example.org")
    assert list(mit_adresse(UserInvitation.objects.all(), " neu@example.ORG ")) == [gesucht]
    assert not mit_adresse(UserInvitation.objects.all(), "").exists()
    assert not mit_adresse(UserInvitation.objects.all(), None).exists()


def test_offene_einladung_der_organisation(org: Organization) -> None:
    offen = _einladung(org, "neu@example.org")
    _einladung(org, "alt@example.org", expires_at=timezone.now() - timedelta(days=1))
    assert selectors.find_pending_invitation(org, "neu@example.org") == offen
    assert selectors.find_pending_invitation(org, "alt@example.org") is None
    assert selectors.find_pending_invitation(org, "fehlt@example.org") is None


def test_offene_einladung_behaelt_das_konto(org: Organization, tenant: SessionTenant) -> None:
    jetzt = timezone.now()
    work = UserFactory(email="work@example.org")
    session = UserFactory(email="session@example.org")
    ohne = UserFactory(email="ohne@example.org")
    _einladung(org, "WORK@example.org")
    SessionInvitation.create_for_tenant(tenant=tenant, email="session@example.org")
    assert orphaned_accounts._hat_gueltige_einladung(work, jetzt)
    assert orphaned_accounts._hat_gueltige_einladung(session, jetzt)
    assert konten.offene_einladung("Session@Example.org", jetzt)
    assert not orphaned_accounts._hat_gueltige_einladung(ohne, jetzt)


def test_einladungen_an_die_person_werden_verworfen(org: Organization) -> None:
    person = UserFactory(email="person@example.org")
    _einladung(org, "Person@example.org")
    _einladung(org, "fremd@example.org", invited_by=person)
    bleibt = _einladung(org, "bleibt@example.org")
    assert schreiben.offene_einladungen_verwerfen(org, person) == 2
    assert list(UserInvitation.objects.filter(organization=org)) == [bleibt]


@pytest.mark.parametrize(
    ("migration", "modell"),
    [
        ("apps.tenants.migrations.0036_verschluesselte_einladungsadressen", UserInvitation),
        ("apps.session.migrations.0079_verschluesselte_einladungsadressen", SessionInvitation),
    ],
)
def test_migration_sperrt_den_rueckweg(
    org: Organization, tenant: SessionTenant, migration: str, modell: type[models.Model]
) -> None:
    rueckweg = importlib.import_module(migration).rueckweg_pruefen
    if modell is UserInvitation:
        _einladung(org, "neu@example.org")
    else:
        SessionInvitation.create_for_tenant(tenant=tenant, email="neu@example.org")
    with pytest.raises(RuntimeError, match="inhalte_verschluesseln --rueckwaerts"):
        rueckweg(django_apps, None)
    modell._base_manager.all().delete()
    rueckweg(django_apps, None)
