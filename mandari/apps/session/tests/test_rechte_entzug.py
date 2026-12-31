"""
Entzogene Rechte wirken in offenen Seiten der Verwaltung sofort (Issue #1883).

- Jede Änderung, die einem Konto Rechte nehmen kann, lässt genau die Verbindungen der betroffenen Konten nachprüfen;
  eine Änderung ohne Bezug zu Rechten keine.
- Eine offene Seite verliert ihre Themen, sobald das Konto aus dem Mandanten entfernt ist.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from channels.db import database_sync_to_async
from channels.layers import get_channel_layer
from channels.testing import WebsocketCommunicator
from django.utils import timezone

from apps.common.echtzeit import sitzung as echtzeit_sitzung
from apps.common.echtzeit import themen
from apps.common.echtzeit.consumer import EchtzeitConsumer
from apps.session import echtzeit as session_echtzeit
from apps.session.models import (
    SessionConfidentialAccess,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPaper,
    SessionPerson,
    SessionRoleAssignment,
    SessionTenant,
    SessionUser,
)
from apps.session.rechte import zuweisungen
from apps.session.tests._niederschrift import nutzer


@pytest.fixture
def tenant(db: Any) -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Nord", slug="nord", scoped_permissions_enabled=True)


@pytest.fixture
def anna(tenant: SessionTenant) -> SessionUser:
    return nutzer(tenant, "anna", "view_meetings", "view_papers")


@pytest.fixture
def bert(tenant: SessionTenant) -> SessionUser:
    return nutzer(tenant, "bert", "view_meetings")


def _amt(tenant: SessionTenant) -> SessionOrganization:
    return SessionOrganization.objects.create(tenant=tenant, name="Kämmerei", organization_type="department")


def _befristet(konto: SessionUser) -> SessionRoleAssignment:
    return SessionRoleAssignment.objects.create(
        tenant=konto.tenant,
        user=konto,
        role=konto.roles.get(),
        valid_until=timezone.localdate() + timedelta(days=30),
        source=SessionRoleAssignment.SOURCE_MANUAL,
    )


def _deaktivieren(konto: SessionUser) -> Callable[[], Any]:
    konto.is_active = False
    return lambda: konto.save(update_fields=["is_active"])


def _rolle_aendern(konto: SessionUser) -> Callable[[], Any]:
    rolle = konto.roles.get()
    rolle.can_view_papers = False
    return rolle.save


def _amt_entziehen(konto: SessionUser) -> Callable[[], Any]:
    konto.departments.add(_amt(konto.tenant))
    return konto.departments.clear


def _amt_leeren(konto: SessionUser) -> Callable[[], Any]:
    amt: Any = _amt(konto.tenant)
    konto.departments.add(amt)
    return lambda: amt.assigned_users.clear()


def _zuweisung_aufheben(konto: SessionUser) -> Callable[[], Any]:
    zuweisung = _befristet(konto)
    return lambda: zuweisungen.aufheben(zuweisung)


def _besetzung_beenden(konto: SessionUser) -> Callable[[], Any]:
    person = SessionPerson.objects.create(
        tenant=konto.tenant, given_name="Anna", family_name="Muster", account=konto.user
    )
    rat = SessionOrganization.objects.create(tenant=konto.tenant, name="Rat")
    besetzung = SessionOrganizationMembership.objects.create(person=person, organization=rat)
    besetzung.end_date = timezone.localdate()
    return besetzung.save


#: Vorbereitung je Weg; liefert die Änderung selbst
WEGE: dict[str, Callable[[SessionUser], Callable[[], Any]]] = {
    "deaktiviert": _deaktivieren,
    "entfernt": lambda konto: konto.delete,
    "Rollen entzogen": lambda konto: konto.roles.clear,
    "aus der Rolle entfernt": lambda konto: lambda: konto.roles.get().users.remove(konto),
    "Rolle geleert": lambda konto: konto.roles.get().users.clear,
    "Rolle geändert": _rolle_aendern,
    "Rolle gelöscht": lambda konto: konto.roles.get().delete,
    "Amt entzogen": _amt_entziehen,
    "Amt geleert": _amt_leeren,
    "Zuweisung aufgehoben": _zuweisung_aufheben,
    "Besetzung beendet": _besetzung_beenden,
}


@pytest.fixture
def gemeldet(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    gruppen: list[str] = []

    def merken(gruppe: str, ereignis: Any = echtzeit_sitzung.EREIGNIS) -> bool:
        if ereignis == echtzeit_sitzung.RECHTE:
            gruppen.append(gruppe)
        return True

    monkeypatch.setattr(echtzeit_sitzung, "senden", merken)
    return gruppen


@pytest.mark.parametrize("weg", WEGE)
def test_entzug_meldet_genau_das_betroffene_konto(
    weg: str,
    anna: SessionUser,
    bert: SessionUser,
    gemeldet: list[str],
    django_capture_on_commit_callbacks: Any,
) -> None:
    aendern = WEGE[weg](anna)
    konto_id = anna.user_id

    with django_capture_on_commit_callbacks(execute=True):
        aendern()

    assert set(gemeldet) == {echtzeit_sitzung.konto_gruppe(konto_id)}, weg


def test_benannter_kreis_und_mandant_melden_alle_konten_des_mandanten(
    tenant: SessionTenant,
    anna: SessionUser,
    bert: SessionUser,
    gemeldet: list[str],
    django_capture_on_commit_callbacks: Any,
) -> None:
    alle = {echtzeit_sitzung.konto_gruppe(konto.user_id) for konto in (anna, bert)}
    vorlage = SessionPaper.objects.create(tenant=tenant, name="Grundstück", reference="V/1")
    zeile = SessionConfidentialAccess.objects.create(tenant=tenant, paper=vorlage, session_user=anna)
    nutzer(SessionTenant.objects.create(name="Stadt Süd", slug="sued"), "fremd", "view_meetings")

    with django_capture_on_commit_callbacks(execute=True):
        zeile.delete()
    assert set(gemeldet) == alle

    gemeldet.clear()
    tenant.is_active = False
    with django_capture_on_commit_callbacks(execute=True):
        tenant.save(update_fields=["is_active"])
    assert set(gemeldet) == alle


def test_aenderungen_ohne_bezug_zu_rechten_melden_nichts(
    tenant: SessionTenant, anna: SessionUser, gemeldet: list[str], django_capture_on_commit_callbacks: Any
) -> None:
    anna.settings = {"dichte": "kompakt"}
    tenant.name = "Stadt Nordstadt"
    with django_capture_on_commit_callbacks(execute=True):
        anna.save(update_fields=["settings"])
        tenant.save(update_fields=["name"])

    assert gemeldet == []


@pytest.mark.django_db(transaction=True)
def test_offene_seite_verliert_ihre_themen_mit_dem_konto(tenant: SessionTenant, anna: SessionUser) -> None:
    thema = session_echtzeit.sitzungsliste(tenant.pk, oeffentlich=True)

    async def lauf() -> tuple[Any, Any]:
        kommunikator = WebsocketCommunicator(EchtzeitConsumer.as_asgi(), "/ws/echtzeit/")
        kommunikator.scope["user"] = anna.user
        assert (await kommunikator.connect())[0]
        await kommunikator.receive_json_from()
        await kommunikator.send_json_to({"type": "abonnieren", "themen": [thema]})
        beginn = await kommunikator.receive_json_from()
        await database_sync_to_async(_deaktivieren(anna))()
        danach = await kommunikator.receive_json_from()
        await get_channel_layer().group_send(
            themen.gruppe(thema), {"type": "echtzeit.hinweis", "thema": thema, "tab": ""}
        )
        assert await kommunikator.receive_nothing(timeout=0.3)
        await kommunikator.disconnect()
        return beginn, danach

    beginn, danach = asyncio.run(lauf())

    assert beginn == {"type": "abonniert", "themen": [thema], "abgelehnt": []}
    assert danach == {"type": "abonniert", "themen": [], "abgelehnt": [thema]}
