# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rollenpflege im Django-Admin über denselben Dienst wie die Oberfläche (Issue #775): Befehle ``session.role.*`` im
Namen des eigenen Zugangs im Mandanten, mit Prüfprotokoll; ohne Zugang wird nichts gespeichert.
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from django.test import Client
from django.urls import reverse

from apps.common.tests.factories import UserFactory
from apps.session.models import SessionAuditLog, SessionRole, SessionTenant, SessionUser
from apps.session.services.role_service import permission_fields

pytestmark = pytest.mark.django_db


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Admin", slug="stadt-admin")


@pytest.fixture
def rollen(tenant: SessionTenant) -> dict[str, SessionRole]:
    return SessionRole.create_default_roles(tenant)


def _betrieb(tenant: SessionTenant | None = None, rolle: SessionRole | None = None) -> Client:
    """Superuser der Plattform; mit ``rolle`` zugleich mit Zugang im Mandanten."""
    user = cast(Any, UserFactory)(is_staff=True, is_superuser=True)
    if tenant is not None and rolle is not None:
        SessionUser.objects.create(user=user, tenant=tenant).roles.add(rolle)
    client = Client()
    client.force_login(user)
    return client


def _formular(rolle: SessionRole, **aenderung: Any) -> dict[str, Any]:
    """POST-Daten der Änderungsseite wie der Admin sie schickt (Häkchen als „on“)."""
    daten: dict[str, Any] = {
        "name": rolle.name,
        "description": rolle.description,
        "priority": rolle.priority,
        "color": rolle.color,
    }
    for _gruppe, eintraege in permission_fields():
        for feld, _label in eintraege:
            if getattr(rolle, feld):
                daten[feld] = "on"
    for feld in ("is_admin", "can_access_oparl_api"):
        if getattr(rolle, feld):
            daten[feld] = "on"
    for feld, wert in aenderung.items():
        if wert is True:
            daten[feld] = "on"
        elif wert is False:
            daten.pop(feld, None)
        else:
            daten[feld] = wert
    return daten


def _aendern(client: Client, rolle: SessionRole, **aenderung: Any) -> Any:
    return client.post(reverse("admin:session_sessionrole_change", args=[rolle.pk]), _formular(rolle, **aenderung))


def test_aendern_ueber_den_befehl_mit_pruefprotokoll(tenant: SessionTenant, rollen: dict[str, SessionRole]) -> None:
    client = _betrieb(tenant, rollen["admin"])
    lesen = rollen["viewer"]
    antwort = _aendern(client, lesen, can_edit_papers=True, priority=33)
    assert antwort.status_code == 302
    lesen.refresh_from_db()
    assert lesen.can_edit_papers and lesen.priority == 33
    assert SessionAuditLog.objects.filter(tenant=tenant, action="permissions_changed", object_id=lesen.pk).exists()


def test_ohne_zugang_im_mandanten_wird_nichts_gespeichert(
    tenant: SessionTenant, rollen: dict[str, SessionRole]
) -> None:
    client = _betrieb()
    lesen = rollen["viewer"]
    antwort = _aendern(client, lesen, can_edit_papers=True, priority=33)
    assert antwort.status_code == 302
    assert antwort["Location"] == reverse("admin:session_sessionrole_change", args=[lesen.pk])
    lesen.refresh_from_db()
    assert not lesen.can_edit_papers and lesen.priority != 33
    assert not SessionAuditLog.objects.filter(tenant=tenant, object_id=lesen.pk).exists()


def test_anlegen_und_loeschen(tenant: SessionTenant, rollen: dict[str, SessionRole]) -> None:
    client = _betrieb(tenant, rollen["admin"])
    daten = {
        "tenant": str(tenant.pk),
        "name": "Ausschussbetreuung",
        "description": "",
        "priority": 5,
        "color": "#123456",
    }
    daten["can_view_meetings"] = "on"
    antwort = client.post(reverse("admin:session_sessionrole_add"), daten)
    assert antwort.status_code == 302
    # Der Name ist verschlüsselt (#1695): in Python vergleichen statt in der Datenbank
    (neu,) = [rolle for rolle in SessionRole.objects.filter(tenant=tenant) if rolle.name == "Ausschussbetreuung"]
    assert neu.can_view_meetings and not neu.can_edit_meetings and neu.color == "#123456"
    assert SessionAuditLog.objects.filter(tenant=tenant, object_id=neu.pk).exists()

    antwort = client.post(reverse("admin:session_sessionrole_delete", args=[neu.pk]), {"post": "yes"})
    assert antwort.status_code == 302
    assert not SessionRole.objects.filter(pk=neu.pk).exists()


def test_regeln_des_dienstes_gelten(tenant: SessionTenant, rollen: dict[str, SessionRole]) -> None:
    client = _betrieb(tenant, rollen["admin"])
    # Eine zugewiesene Rolle lässt sich nicht löschen
    SessionUser.objects.create(user=cast(Any, UserFactory)(), tenant=tenant).roles.add(rollen["clerk"])
    client.post(reverse("admin:session_sessionrole_delete", args=[rollen["clerk"].pk]), {"post": "yes"})
    assert SessionRole.objects.filter(pk=rollen["clerk"].pk).exists()
    # Die letzte Administrator-Rolle bleibt Administrator
    _aendern(client, rollen["admin"], is_admin=False)
    rollen["admin"].refresh_from_db()
    assert rollen["admin"].is_admin


def test_kein_sammelloeschen(tenant: SessionTenant, rollen: dict[str, SessionRole]) -> None:
    client = _betrieb(tenant, rollen["admin"])
    seite = client.get(reverse("admin:session_sessionrole_changelist")).content.decode()
    assert "delete_selected" not in seite


def test_aenderungsseite_mit_unfold_und_ohne_wirkungsloses_haekchen(
    tenant: SessionTenant, rollen: dict[str, SessionRole]
) -> None:
    from django.contrib.admin import ModelAdmin as DjangoModelAdmin
    from unfold.admin import ModelAdmin as UnfoldModelAdmin

    from apps.session.admin import SessionRoleAdmin

    # Unfolds changeform_view läuft weiter, nur Djangos Transaktion darunter entfällt
    reihenfolge = SessionRoleAdmin.__mro__
    assert reihenfolge.index(UnfoldModelAdmin) < reihenfolge.index(DjangoModelAdmin)
    client = _betrieb(tenant, rollen["admin"])
    seite = client.get(reverse("admin:session_sessionrole_change", args=[rollen["viewer"].pk]))
    assert seite.status_code == 200
    assert 'name="can_access_oparl_api"' not in seite.content.decode()
    assert 'name="can_access_api"' in seite.content.decode()
