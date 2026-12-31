# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zuständigkeit für ein Amt aus der Rechteverwaltung (Issue #775): Eine Zuweisung mit „zuständig“ wirkt in Mitzeichnung,
Geschäftsgang und benanntem Kreis wie die einfache Zuordnung, aber nur für dieses Amt, nur solange sie gilt und nur bei
eingeschaltetem Schalter. Ohne „zuständig“ gibt sie bloß Rechte.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, cast

import pytest
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from apps.common.tests.factories import UserFactory
from apps.session.befehle import mitzeichnung
from apps.session.befehle import zuweisungen as befehle
from apps.session.models import (
    SessionApplication,
    SessionAuditLog,
    SessionConfidentialAccess,
    SessionCosignature,
    SessionOrganization,
    SessionPaper,
    SessionRole,
    SessionRoleAssignment,
    SessionTenant,
    SessionUser,
)
from apps.session.rechte import aemter, zuweisungen
from apps.session.rechte.kreis import Kreis
from apps.session.services import cosign_service, geschaeftsgang_service
from apps.session.tests.test_befehle_zuweisungen import api
from apps.session.tests.test_rechte_rollenmatrix import _client, _rolle

pytestmark = pytest.mark.django_db


@pytest.fixture
def tenant() -> SessionTenant:
    tenant = SessionTenant.objects.create(name="Stadt Amt", slug="stadt-amt")
    tenant.scoped_permissions_enabled = True
    tenant.save(update_fields=["scoped_permissions_enabled"])
    return tenant


@pytest.fixture
def bauamt(tenant: SessionTenant) -> SessionOrganization:
    return SessionOrganization.objects.create(tenant=tenant, name="Bauamt", organization_type="department")


@pytest.fixture
def lesen(tenant: SessionTenant) -> SessionRole:
    return _rolle(tenant, "vorlage.sehen", "vorlage.mitzeichnen", "antrag.sehen")


def _konto(tenant: SessionTenant, *rollen: SessionRole) -> SessionUser:
    konto = SessionUser.objects.create(user=cast(Any, UserFactory)(), tenant=tenant)
    konto.roles.add(*rollen)
    return konto


def _antrag(tenant: SessionTenant) -> SessionApplication:
    return cast(SessionApplication, SessionApplication.objects.create(tenant=tenant, title="Radweg am Hafen"))


def _zuweisen(konto: SessionUser, rolle: SessionRole, amt: SessionOrganization, **mehr: Any) -> SessionRoleAssignment:
    mehr.setdefault("zustaendig", True)
    return cast(
        SessionRoleAssignment, zuweisungen.zuweisen(konto, rolle, bereich_art="amt", bereich_kennung=amt.pk, **mehr)
    )


def test_zustaendig_wirkt_wie_die_zuordnung(
    tenant: SessionTenant, bauamt: SessionOrganization, lesen: SessionRole
) -> None:
    person, unbeteiligt = _konto(tenant, lesen), _konto(tenant, lesen)
    _zuweisen(person, lesen, bauamt)
    _zuweisen(unbeteiligt, lesen, bauamt, zustaendig=False)
    vorlage = SessionPaper.objects.create(tenant=tenant, name="Radweg", status="review")
    station = SessionCosignature.objects.create(paper=vorlage, department=bauamt, order=1)
    geheim = SessionPaper.objects.create(tenant=tenant, name="Grundstück", is_public=False, is_confidential=True)
    SessionConfidentialAccess.objects.create(tenant=tenant, paper=geheim, organization=bauamt)

    assert cosign_service.can_decide(person, station) and not cosign_service.can_decide(unbeteiligt, station)
    assert list(cosign_service.my_pending_cosignatures(person)) == [station]
    assert not cosign_service.my_pending_cosignatures(unbeteiligt)
    assert geschaeftsgang_service.aemter(person) == {bauamt.pk: None}
    assert geschaeftsgang_service.aemter(unbeteiligt) == {}
    assert geschaeftsgang_service.empfaenger(_antrag(tenant), [bauamt.pk]) == [person.user.email]
    assert Kreis(session_user=person).vorlage(geheim) and not Kreis(session_user=unbeteiligt).vorlage(geheim)


def test_benannter_kreis_zum_stichtag(tenant: SessionTenant, bauamt: SessionOrganization, lesen: SessionRole) -> None:
    """Der Kreis fragt nach einem Stichtag; die Zuständigkeit für das Amt richtet sich nach demselben Tag."""
    heute = timezone.localdate()
    person = _konto(tenant, lesen)
    _zuweisen(person, lesen, bauamt, gueltig_bis=heute)
    geheim = SessionPaper.objects.create(tenant=tenant, name="Grundstück", is_public=False, is_confidential=True)
    SessionConfidentialAccess.objects.create(tenant=tenant, paper=geheim, organization=bauamt)
    assert Kreis(session_user=person, tag=heute).vorlage(geheim)
    assert not Kreis(session_user=person, tag=heute + timedelta(days=1)).vorlage(geheim)


@pytest.mark.parametrize(
    ("von", "bis", "wirkt"), [(None, 0, True), (0, None, True), (1, None, False), (-9, -1, False), (-1, 1, True)]
)
def test_nur_im_zeitraum(
    tenant: SessionTenant,
    bauamt: SessionOrganization,
    lesen: SessionRole,
    von: int | None,
    bis: int | None,
    wirkt: bool,
) -> None:
    heute = timezone.localdate()
    person = _konto(tenant, lesen)
    _zuweisen(
        person,
        lesen,
        bauamt,
        gueltig_von=None if von is None else heute + timedelta(days=von),
        gueltig_bis=None if bis is None else heute + timedelta(days=bis),
    )
    assert aemter.ist_zustaendig(person, bauamt.pk) is wirkt
    assert bool(geschaeftsgang_service.empfaenger(_antrag(tenant), [bauamt.pk])) is wirkt


def test_nicht_fuer_sachgebiete_nicht_ohne_schalter_nicht_nach_aufhebung(
    tenant: SessionTenant, bauamt: SessionOrganization, lesen: SessionRole
) -> None:
    tiefbau = SessionOrganization.objects.create(
        tenant=tenant, name="Tiefbau", organization_type="department", parent=bauamt
    )
    person = _konto(tenant, lesen)
    zuweisung = _zuweisen(person, lesen, bauamt)
    assert aemter.eigene_aemter(person) == [bauamt.pk] and not aemter.ist_zustaendig(person, tiefbau.pk)
    tenant.scoped_permissions_enabled = False
    tenant.save(update_fields=["scoped_permissions_enabled"])
    assert aemter.eigene_aemter(SessionUser.objects.get(pk=person.pk)) == []
    assert geschaeftsgang_service.empfaenger(_antrag(tenant), [bauamt.pk]) == []
    tenant.scoped_permissions_enabled = True
    tenant.save(update_fields=["scoped_permissions_enabled"])
    zuweisungen.aufheben(zuweisung)
    assert aemter.eigene_aemter(SessionUser.objects.get(pk=person.pk)) == []


def test_ohne_schalter_dieselbe_abfrage_wie_bisher(
    tenant: SessionTenant, bauamt: SessionOrganization, django_assert_num_queries: Any
) -> None:
    tenant.scoped_permissions_enabled = False
    tenant.save(update_fields=["scoped_permissions_enabled"])
    person = _konto(tenant)
    person.departments.add(bauamt)
    person = SessionUser.objects.select_related("tenant").get(pk=person.pk)
    with django_assert_num_queries(1):
        assert aemter.eigene_aemter(person) == [bauamt.pk]
    with django_assert_num_queries(0):
        assert aemter.zustaendig_je_konto(tenant, [person]) == {}


def test_nur_fuer_ein_amt(tenant: SessionTenant, bauamt: SessionOrganization, lesen: SessionRole) -> None:
    ausschuss = SessionOrganization.objects.create(tenant=tenant, name="Rat")
    person = _konto(tenant, lesen)
    with pytest.raises(ValueError, match="nur für ein Amt"):
        zuweisungen.zuweisen(person, lesen, bereich_art="gremium", bereich_kennung=ausschuss.pk, zustaendig=True)
    with pytest.raises(IntegrityError), transaction.atomic():
        SessionRoleAssignment.objects.create(
            tenant=tenant, user=person, role=lesen, scope_type="gremium", scope_id=ausschuss.pk, responsible=True
        )


def test_befehl_und_seite(tenant: SessionTenant, bauamt: SessionOrganization, lesen: SessionRole) -> None:
    admin = _konto(tenant, _rolle(tenant, admin=True))
    person = _konto(tenant, lesen)
    bis = timezone.localdate() + timedelta(days=30)
    adresse = reverse("session:user_assignments", kwargs={"tenant_slug": tenant.slug, "session_user_id": person.pk})
    client = _client(admin)
    assert 'name="zustaendig"' in client.get(adresse).content.decode()
    client.post(
        adresse,
        {
            "role": str(lesen.pk),
            "bereich": f"amt:{bauamt.pk}",
            "gueltig_bis": bis.isoformat(),
            "zustaendig": "1",
            "note": "Vertretung der Amtsleitung",
        },
    )
    zuweisung = SessionRoleAssignment.objects.get(user=person, scope_type="amt")
    assert zuweisung.responsible and zuweisung.valid_until == bis
    eintrag = SessionAuditLog.objects.filter(tenant=tenant, object_id=zuweisung.pk).latest("created_at")
    assert eintrag.changes["zustaendig"] is True
    assert "Amt: Bauamt, zuständig" in client.get(adresse).content.decode()
    for seite in ("users", "cosign"):
        html = client.get(f"/session/{tenant.slug}/settings/{seite}/").content.decode()
        assert "Bauamt" in html and f"bis {bis:%d.%m.%Y}" in html

    # Zuständig ist man nur für ein Amt
    inhalt = {"user": str(person.pk), "role": str(lesen.pk), "note": "Befristet", "responsible": True}
    antwort = api(admin, tenant, befehle.ANLEGEN, {**inhalt, "scope_type": "mandant", "valid_until": bis.isoformat()})
    assert antwort.status_code == 422 and antwort.json()["detail"] == befehle.NUR_AMT


def test_niemand_macht_sich_selbst_zustaendig(tenant: SessionTenant, bauamt: SessionOrganization) -> None:
    rolle = _rolle(tenant, "konto.rollen_verwalten", "vorlage.sehen", "einstellung.api_nutzen")
    konto = _konto(tenant, rolle)
    inhalt = {
        "user": str(konto.pk),
        "role": str(_rolle(tenant, "vorlage.sehen").pk),
        "scope_type": "amt",
        "scope_id": str(bauamt.pk),
        "note": "Selbst",
    }
    antwort = api(konto, tenant, befehle.ANLEGEN, {**inhalt, "responsible": True})
    assert antwort.status_code == 403 and antwort.json()["detail"] == mitzeichnung.SELBST_ZUORDNEN
    assert not SessionRoleAssignment.objects.filter(user=konto, responsible=True).exists()


def test_aemter_auf_der_benutzerseite(tenant: SessionTenant, bauamt: SessionOrganization, lesen: SessionRole) -> None:
    """Wer nur Rollen vergibt, pflegt die Ämter unter „Benutzer“ und kommt dorthin zurück."""
    person = _konto(tenant, lesen)
    client = _client(_konto(tenant, _rolle(tenant, "konto.rollen_verwalten")))
    basis = f"/session/{tenant.slug}/settings"
    assert client.get(f"{basis}/cosign/").status_code == 403
    assert f'name="session_user" value="{person.pk}"' in client.get(f"{basis}/users/").content.decode()
    daten = {"session_user": str(person.pk), "department": str(bauamt.pk), "seite": "benutzer"}
    antwort = client.post(f"{basis}/cosign/assignment/", daten)
    assert antwort["Location"] == f"{basis}/users/" and list(person.departments.all()) == [bauamt]
    client.post(f"{basis}/cosign/assignment/", {**daten, "action": "remove"})
    assert not person.departments.exists()


def test_zuordnung_zu_einem_ruhenden_amt_laesst_sich_entfernen(
    tenant: SessionTenant, bauamt: SessionOrganization, lesen: SessionRole
) -> None:
    """Auch wenn kein Amt mehr aktiv ist: Bestehende Zuordnungen bleiben sichtbar, nur zuordnen geht nicht mehr."""
    person = _konto(tenant, lesen)
    person.departments.add(bauamt)
    SessionOrganization.objects.filter(pk=bauamt.pk).update(is_active=False)
    client = _client(_konto(tenant, _rolle(tenant, "konto.rollen_verwalten")))
    basis = f"/session/{tenant.slug}/settings"
    seite = client.get(f"{basis}/users/").content.decode()
    assert f'name="department" value="{bauamt.pk}"' in seite and f'id="zuordnung-{person.pk}"' not in seite
    daten = {"session_user": str(person.pk), "department": str(bauamt.pk), "seite": "benutzer", "action": "remove"}
    client.post(f"{basis}/cosign/assignment/", daten)
    assert not person.departments.exists()
