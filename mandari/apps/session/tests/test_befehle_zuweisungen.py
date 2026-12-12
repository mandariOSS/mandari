# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Befehle für Rollenzuweisungen mit Geltungsbereich oder Frist (Issue #775): Zuweisen und Aufheben mit Anlass im
Prüfprotokoll und Ereignis, nur bei eingeschaltetem Schalter, nur im eigenen Umfang, nie Administrator-Rollen.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from apps.common.tests.factories import UserFactory
from apps.events.models import Event
from apps.session import befehle
from apps.session.befehle import zuweisungen as z
from apps.session.models import (
    SessionAuditLog,
    SessionBody,
    SessionOrganization,
    SessionRole,
    SessionRoleAssignment,
    SessionTenant,
    SessionUser,
)
from apps.session.permissions import role_permissions
from apps.session.rechte.aufloesung import zugriffskontext
from apps.session.rechte.bereiche import AMT, bereich
from hub.commands import get_dispatcher

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def tenant() -> SessionTenant:
    tenant = SessionTenant.objects.create(name="Stadt Bereich", slug="stadt-bereich", hub_events="aktiv")
    tenant.scoped_permissions_enabled = True
    tenant.save(update_fields=["scoped_permissions_enabled"])
    return tenant


@pytest.fixture
def rollen(tenant: SessionTenant) -> dict[str, SessionRole]:
    return SessionRole.create_default_roles(tenant)


@pytest.fixture
def bauamt(tenant: SessionTenant) -> SessionOrganization:
    return SessionOrganization.objects.create(tenant=tenant, name="Bauamt", organization_type="department")


def _konto(tenant: SessionTenant, *rollen: SessionRole) -> SessionUser:
    konto = SessionUser.objects.create(user=cast(Any, UserFactory)(), tenant=tenant)
    konto.roles.add(*rollen)
    return konto


def _verwaltung(tenant: SessionTenant, **rechte: bool) -> SessionUser:
    rolle = SessionRole.objects.create(
        tenant=tenant, name=f"Verwaltung {uuid.uuid4().hex[:6]}", can_manage_users=True, can_access_api=True, **rechte
    )
    return _konto(tenant, rolle)


def api(konto: SessionUser, tenant: SessionTenant, befehl: str, inhalt: dict[str, Any]) -> Any:
    client = Client()
    client.force_login(konto.user)
    return client.post(
        f"/api/mandari/v1/session/{tenant.slug}/befehle/{befehl}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )


def _inhalt(ziel: SessionUser, rolle: SessionRole, **mehr: Any) -> dict[str, Any]:
    return {"user": str(ziel.pk), "role": str(rolle.pk), "note": "Sachbearbeitung Bauamt", **mehr}


@pytest.mark.parametrize(("name", "fachfunktion"), [(z.ANLEGEN, z.anlegen), (z.AUFHEBEN, z.aufheben)])
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: Any) -> None:
    assert get_dispatcher().handlers[(name, 1)].__wrapped__ is fachfunktion  # type: ignore[attr-defined]
    assert get_dispatcher().exposure(name, 1) == befehle.FREIGABE


def test_zuweisen_und_aufheben(
    tenant: SessionTenant, rollen: dict[str, SessionRole], bauamt: SessionOrganization
) -> None:
    admin = _konto(tenant, rollen["admin"])
    ziel = _konto(tenant, rollen["viewer"])
    bis = (timezone.localdate() + timedelta(days=90)).isoformat()
    antwort = api(
        admin,
        tenant,
        z.ANLEGEN,
        _inhalt(ziel, rollen["clerk"], scope_type="amt", scope_id=str(bauamt.pk), valid_until=bis),
    )
    assert antwort.status_code in (200, 201), antwort.content
    zuweisung = SessionRoleAssignment.objects.get(user=ziel, role=rollen["clerk"])
    assert zuweisung.valid_until is not None
    assert (zuweisung.scope_type, str(zuweisung.scope_id), zuweisung.valid_until.isoformat()) == (
        "amt",
        str(bauamt.pk),
        bis,
    )
    assert zuweisung.note == "Sachbearbeitung Bauamt" and zuweisung.created_by_id == admin.pk
    # Wirkt im Zugriffskontext für das Amt, nicht über die bisherigen Rechtenamen
    frisch = SessionUser.objects.prefetch_related("roles").select_related("tenant").get(pk=ziel.pk)
    assert zugriffskontext(frisch).gilt_in("vorlage.bearbeiten", [bereich(AMT, bauamt.pk)])
    assert "edit_papers" not in role_permissions(frisch)
    eintrag = SessionAuditLog.objects.get(tenant=tenant, action="create", object_id=zuweisung.pk)
    assert eintrag.changes["anlass"] == "Sachbearbeitung Bauamt" and eintrag.changes["bereich"] == "amt"
    assert [e.payload["change"] for e in Event.objects.filter(type="session.grant.changed", aggregate_id=zuweisung.pk)]
    assert api(admin, tenant, z.AUFHEBEN, {"assignment": str(zuweisung.pk), "note": "Ende"}).status_code in (200, 201)
    zuweisung.refresh_from_db()
    assert zuweisung.revoked_at is not None and zuweisung.revoked_by_id == admin.pk
    assert SessionAuditLog.objects.filter(tenant=tenant, action="update", object_id=zuweisung.pk).exists()
    # Zweites Aufheben ändert nichts
    zweites = api(admin, tenant, z.AUFHEBEN, {"assignment": str(zuweisung.pk)})
    assert zweites.status_code in (200, 201) and zweites.json()["data"]["status"] == "unveraendert"


def test_nur_mit_eingeschaltetem_schalter(
    tenant: SessionTenant, rollen: dict[str, SessionRole], bauamt: SessionOrganization
) -> None:
    tenant.scoped_permissions_enabled = False
    tenant.save(update_fields=["scoped_permissions_enabled"])
    admin, ziel = _konto(tenant, rollen["admin"]), _konto(tenant)
    antwort = api(admin, tenant, z.ANLEGEN, _inhalt(ziel, rollen["clerk"], scope_type="amt", scope_id=str(bauamt.pk)))
    assert antwort.status_code == 409
    assert not SessionRoleAssignment.objects.filter(user=ziel).exists()


def test_keine_rechteausweitung(
    tenant: SessionTenant, rollen: dict[str, SessionRole], bauamt: SessionOrganization
) -> None:
    # Wer selbst nur Konten verwaltet, vergibt keine Sachbearbeitung – auch nicht mit Geltungsbereich
    verwaltung, ziel = _verwaltung(tenant), _konto(tenant)
    antwort = api(
        verwaltung, tenant, z.ANLEGEN, _inhalt(ziel, rollen["clerk"], scope_type="amt", scope_id=str(bauamt.pk))
    )
    assert antwort.status_code == 403
    # Im eigenen Umfang geht es
    lesend = SessionRole.objects.create(tenant=tenant, name="Lesen", can_view_papers=True)
    verwaltung = _verwaltung(tenant, can_view_papers=True)
    antwort = api(verwaltung, tenant, z.ANLEGEN, _inhalt(ziel, lesend, scope_type="amt", scope_id=str(bauamt.pk)))
    assert antwort.status_code in (200, 201), antwort.content
    # Aufheben einer Zuweisung außerhalb des eigenen Umfangs ebenfalls nicht
    fremd = SessionRoleAssignment.objects.create(
        tenant=tenant, user=ziel, role=rollen["clerk"], scope_type="amt", scope_id=bauamt.pk
    )
    assert api(verwaltung, tenant, z.AUFHEBEN, {"assignment": str(fremd.pk)}).status_code == 403


def test_regeln_des_geltungsbereichs(
    tenant: SessionTenant, rollen: dict[str, SessionRole], bauamt: SessionOrganization
) -> None:
    admin, ziel = _konto(tenant, rollen["admin"]), _konto(tenant)
    # Administrator-Rollen nur mandantenweit und unbefristet
    admin_bereich = _inhalt(ziel, rollen["admin"], scope_type="amt", scope_id=str(bauamt.pk))
    assert api(admin, tenant, z.ANLEGEN, admin_bereich).status_code == 422
    # Ohne Geltungsbereich und Frist: das ist „Rollen zuweisen“
    assert api(admin, tenant, z.ANLEGEN, _inhalt(ziel, rollen["clerk"], scope_type="mandant")).status_code == 422
    # Geltungsbereich eines anderen Mandanten
    fremd = SessionTenant.objects.create(name="Andere Stadt", slug="andere-stadt")
    fremdes_amt = SessionOrganization.objects.create(tenant=fremd, name="Amt", organization_type="department")
    fremder_bereich = _inhalt(ziel, rollen["clerk"], scope_type="amt", scope_id=str(fremdes_amt.pk))
    assert api(admin, tenant, z.ANLEGEN, fremder_bereich).status_code == 422
    # Ende vor dem Beginn
    heute = timezone.localdate()
    rueckwaerts = _inhalt(
        ziel,
        rollen["clerk"],
        scope_type="koerperschaft",
        scope_id=str(SessionBody.objects.get(tenant=tenant, is_default=True).pk),
        valid_from=heute.isoformat(),
        valid_until=(heute - timedelta(days=1)).isoformat(),
    )
    assert api(admin, tenant, z.ANLEGEN, rueckwaerts).status_code == 422
    # Im ganzen Mandanten nur mit Ende, nicht nur mit Beginn
    nur_beginn = _inhalt(ziel, rollen["clerk"], scope_type="mandant", valid_from=heute.isoformat())
    assert api(admin, tenant, z.ANLEGEN, nur_beginn).status_code == 422
    befristet = _inhalt(ziel, rollen["clerk"], scope_type="mandant", valid_until=heute.isoformat())
    assert api(admin, tenant, z.ANLEGEN, befristet).status_code in (200, 201)
    # Dieselbe aktive Zuweisung nur einmal
    assert api(admin, tenant, z.ANLEGEN, befristet).status_code == 409
    assert not SessionRoleAssignment.objects.filter(user=ziel, scope_type="amt").exists()


def test_spiegel_nicht_ueber_diesen_befehl_aufheben(tenant: SessionTenant, rollen: dict[str, SessionRole]) -> None:
    admin, ziel = _konto(tenant, rollen["admin"]), _konto(tenant, rollen["viewer"])
    spiegel = SessionRoleAssignment.objects.get(user=ziel, role=rollen["viewer"])
    assert api(admin, tenant, z.AUFHEBEN, {"assignment": str(spiegel.pk)}).status_code == 409
    assert ziel.roles.filter(pk=rollen["viewer"].pk).exists()


def test_deaktivierter_zugang(
    tenant: SessionTenant, rollen: dict[str, SessionRole], bauamt: SessionOrganization
) -> None:
    admin, ziel = _konto(tenant, rollen["admin"]), _konto(tenant)
    ziel.is_active = False
    ziel.save(update_fields=["is_active"])
    antwort = api(admin, tenant, z.ANLEGEN, _inhalt(ziel, rollen["clerk"], scope_type="amt", scope_id=str(bauamt.pk)))
    assert antwort.status_code == 409


# =============================================================================
# Oberfläche: Einstellungen › Benutzer › Rechte mit Geltungsbereich
# =============================================================================


@pytest.mark.parametrize("neu", [False, True])
def test_seite_zuweisen_und_aufheben(
    tenant: SessionTenant, rollen: dict[str, SessionRole], bauamt: SessionOrganization, neu: bool
) -> None:
    SessionTenant.objects.filter(pk=tenant.pk).update(session_new_design=neu)
    admin, ziel = _konto(tenant, rollen["admin"]), _konto(tenant, rollen["viewer"])
    client = Client()
    client.force_login(admin.user)
    seite = f"/session/{tenant.slug}/settings/users/{ziel.pk}/zuweisungen/"
    inhalt = client.get(seite).content.decode()
    assert "Rolle zuweisen" in inhalt and "Bauamt" in inhalt
    # Administrator-Rollen stehen nicht zur Wahl
    assert f'value="{rollen["admin"].pk}"' not in inhalt
    assert (
        f"/settings/users/{ziel.pk}/zuweisungen/"
        in client.get(f"/session/{tenant.slug}/settings/users/").content.decode()
    )

    antwort = client.post(
        seite,
        {"role": str(rollen["clerk"].pk), "bereich": f"amt:{bauamt.pk}", "gueltig_bis": "", "note": "Zuständigkeit"},
    )
    assert antwort.status_code == 302
    zuweisung = SessionRoleAssignment.objects.get(user=ziel, role=rollen["clerk"], revoked_at__isnull=True)
    assert "Zuständigkeit" in client.get(seite).content.decode()

    aufheben = f"/session/{tenant.slug}/settings/users/{ziel.pk}/zuweisungen/{zuweisung.pk}/aufheben/"
    assert client.post(aufheben).status_code == 302
    zuweisung.refresh_from_db()
    assert zuweisung.revoked_at is not None


@pytest.mark.parametrize("neu", [False, True])
def test_seite_ohne_schalter_nur_hinweis(tenant: SessionTenant, rollen: dict[str, SessionRole], neu: bool) -> None:
    SessionTenant.objects.filter(pk=tenant.pk).update(session_new_design=neu, scoped_permissions_enabled=False)
    admin, ziel = _konto(tenant, rollen["admin"]), _konto(tenant)
    client = Client()
    client.force_login(admin.user)
    inhalt = client.get(f"/session/{tenant.slug}/settings/users/{ziel.pk}/zuweisungen/").content.decode()
    assert "nicht eingeschaltet" in inhalt and "Rolle zuweisen" not in inhalt
    assert "/zuweisungen/" not in client.get(f"/session/{tenant.slug}/settings/users/").content.decode()


def test_seite_nur_mit_dem_recht_konten_zu_verwalten(tenant: SessionTenant, rollen: dict[str, SessionRole]) -> None:
    lesend, ziel = _konto(tenant, rollen["viewer"]), _konto(tenant)
    client = Client()
    client.force_login(lesend.user)
    assert client.get(f"/session/{tenant.slug}/settings/users/{ziel.pk}/zuweisungen/").status_code == 403


def test_fremder_mandant(tenant: SessionTenant, rollen: dict[str, SessionRole], bauamt: SessionOrganization) -> None:
    """Person, Rolle und Zuweisung eines anderen Mandanten: nicht gefunden, nichts geändert."""
    anderer = SessionTenant.objects.create(name="Stadt Anders", slug="stadt-anders")
    anderer.scoped_permissions_enabled = True
    anderer.save(update_fields=["scoped_permissions_enabled"])
    fremde_rollen = SessionRole.create_default_roles(anderer)
    fremde_person = _konto(anderer)
    admin, ziel = _konto(tenant, rollen["admin"]), _konto(tenant)
    bereich_amt = {"scope_type": "amt", "scope_id": str(bauamt.pk)}
    assert api(admin, tenant, z.ANLEGEN, _inhalt(fremde_person, rollen["clerk"], **bereich_amt)).status_code == 404
    assert api(admin, tenant, z.ANLEGEN, _inhalt(ziel, fremde_rollen["clerk"], **bereich_amt)).status_code in (
        404,
        422,
    )
    fremde_zuweisung = SessionRoleAssignment.objects.create(
        tenant=anderer,
        user=fremde_person,
        role=fremde_rollen["clerk"],
        scope_type="mandant",
        valid_until=timezone.localdate() + timedelta(days=5),
    )
    assert api(admin, tenant, z.AUFHEBEN, {"assignment": str(fremde_zuweisung.pk)}).status_code == 404
    fremde_zuweisung.refresh_from_db()
    assert fremde_zuweisung.revoked_at is None
    assert not SessionRoleAssignment.objects.filter(user=fremde_person, tenant=tenant).exists()

    # Seite: fremde Person bzw. Zuweisung einer anderen Person unter der eigenen Adresse → 404
    client = Client()
    client.force_login(admin.user)
    assert client.get(f"/session/{tenant.slug}/settings/users/{fremde_person.pk}/zuweisungen/").status_code == 404
    eigene = SessionRoleAssignment.objects.create(
        tenant=tenant, user=ziel, role=rollen["clerk"], scope_type="amt", scope_id=bauamt.pk
    )
    andere_person = _konto(tenant)
    pfad = f"/session/{tenant.slug}/settings/users/{andere_person.pk}/zuweisungen/{eigene.pk}/aufheben/"
    assert client.post(pfad).status_code == 404
    assert client.get(pfad).status_code == 405
    eigene.refresh_from_db()
    assert eigene.revoked_at is None


def test_kontrollrechte_und_administrator_nur_wie_bei_rollen(
    tenant: SessionTenant, rollen: dict[str, SessionRole]
) -> None:
    revision = SessionRole.objects.create(tenant=tenant, name="Prüfung befristet", can_view_audit_log=True)
    ziel = _konto(tenant)
    bis = (timezone.localdate() + timedelta(days=10)).isoformat()
    mandant = {"scope_type": "mandant", "valid_until": bis}
    # Kontrollrechte vergeben nur Administratoren – auch befristet nicht durch die Verwaltung
    verwaltung = _verwaltung(tenant, can_view_audit_log=True)
    assert api(verwaltung, tenant, z.ANLEGEN, _inhalt(ziel, revision, **mandant)).status_code == 403
    # Administrator-Rollen auch befristet im ganzen Mandanten nicht über diesen Befehl
    admin = _konto(tenant, rollen["admin"])
    assert api(admin, tenant, z.ANLEGEN, _inhalt(ziel, rollen["admin"], **mandant)).status_code == 422
    assert not SessionRoleAssignment.objects.filter(user=ziel).exists()


def test_ende_in_der_vergangenheit(
    tenant: SessionTenant, rollen: dict[str, SessionRole], bauamt: SessionOrganization
) -> None:
    admin, ziel = _konto(tenant, rollen["admin"]), _konto(tenant)
    gestern = (timezone.localdate() - timedelta(days=1)).isoformat()
    inhalt = _inhalt(ziel, rollen["clerk"], scope_type="amt", scope_id=str(bauamt.pk), valid_until=gestern)
    antwort = api(admin, tenant, z.ANLEGEN, inhalt)
    assert antwort.status_code == 422
    assert not SessionRoleAssignment.objects.filter(user=ziel).exists()


def test_seite_schreibt_nur_mit_dem_recht(
    tenant: SessionTenant, rollen: dict[str, SessionRole], bauamt: SessionOrganization
) -> None:
    lesend, ziel = _konto(tenant, rollen["viewer"]), _konto(tenant)
    zuweisung = SessionRoleAssignment.objects.create(
        tenant=tenant, user=ziel, role=rollen["clerk"], scope_type="amt", scope_id=bauamt.pk
    )
    client = Client()
    client.force_login(lesend.user)
    seite = f"/session/{tenant.slug}/settings/users/{ziel.pk}/zuweisungen/"
    daten = {"role": str(rollen["clerk"].pk), "bereich": f"amt:{bauamt.pk}", "note": "Versuch"}
    assert client.post(seite, daten).status_code == 403
    assert client.post(f"{seite}{zuweisung.pk}/aufheben/").status_code == 403
    zuweisung.refresh_from_db()
    assert zuweisung.revoked_at is None
    assert SessionRoleAssignment.objects.filter(user=ziel).count() == 1
