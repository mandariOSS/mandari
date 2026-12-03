# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungen, Tagesordnung, Niederschrift und Beschlüsse über die zentrale Prüfung (Issue #773, Teil B).

Mit eingeschaltetem Schalter und einer Zuweisung „Sachbearbeitung“ für das Gremium der Mitgliedsgemeinde sieht die
Person in der Oberfläche das Nichtöffentliche dieses Gremiums – Sitzung, nichtöffentliche TOPs, Suche, Archiv –, aber
nicht das des Samtgemeinderats. Ohne Schalter bleibt alles beim Alten (Sicherheitsmatrix, ``test_noe_sichtbarkeit``).
"""

from __future__ import annotations

from typing import Any

import pytest
from django.test import Client

from apps.session.models import SessionTenant
from apps.session.rechte import zuweisungen
from apps.session.rechte.bereiche import GREMIUM
from apps.session.tests.test_rechte_pruefung import _konto, _rolle, aufbau_anlegen

pytestmark = pytest.mark.django_db


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Samtgemeinde Sitzungen", slug="sg-sitzungen")


@pytest.fixture
def aufbau(tenant: SessionTenant) -> dict[str, Any]:
    return aufbau_anlegen(tenant)


@pytest.fixture
def client_mg(tenant: SessionTenant, aufbau: dict[str, Any]) -> Client:
    """Lesezugriff im ganzen Mandanten, Sachbearbeitung nur für den Gemeinderat der Mitgliedsgemeinde."""
    rollen = aufbau["rollen"]
    konto = _konto(tenant, rollen["viewer"], _rolle(tenant, "view_dashboard"))
    zuweisungen.zuweisen(konto, rollen["clerk"], bereich_art=GREMIUM, bereich_kennung=aufbau["mg_rat"].pk)
    client = Client()
    client.force_login(konto.user)
    return client


def _url(tenant: SessionTenant, pfad: str) -> str:
    return f"/session/{tenant.slug}{pfad}"


def test_sitzungsliste_und_detail(tenant: SessionTenant, aufbau: dict[str, Any], client_mg: Client) -> None:
    liste = client_mg.get(_url(tenant, "/meetings/"))
    assert liste.status_code == 200
    inhalt = liste.content.decode()
    assert "MG-NOE" in inhalt and "GEMEINSAM-NOE" in inhalt and "SG-OE" in inhalt
    assert "SG-NOE" not in inhalt and "AUSSCHUSS-NOE" not in inhalt

    assert client_mg.get(_url(tenant, f"/meetings/{aufbau['mg_noe'].pk}/")).status_code == 200
    for verborgen in ("sg_noe", "ausschuss_noe"):
        assert client_mg.get(_url(tenant, f"/meetings/{aufbau[verborgen].pk}/")).status_code == 404, verborgen
        assert client_mg.get(_url(tenant, f"/meetings/{aufbau[verborgen].pk}/protocol/")).status_code == 404


def test_nichtoeffentliche_tops_nur_im_bereich(
    tenant: SessionTenant,
    aufbau: dict[str, Any],
    client_mg: Client,
) -> None:
    mg = client_mg.get(_url(tenant, f"/meetings/{aufbau['mg_oe'].pk}/")).content.decode()
    assert "TOP-MG-NOE" in mg
    sg = client_mg.get(_url(tenant, f"/meetings/{aufbau['sg_oe'].pk}/"))
    assert sg.status_code == 200
    assert "TOP-SG-NOE" not in sg.content.decode()


def test_suche(tenant: SessionTenant, aufbau: dict[str, Any], client_mg: Client) -> None:
    antwort = client_mg.get(_url(tenant, "/search/"), {"q": "NOE"})
    assert antwort.status_code == 200
    inhalt = antwort.content.decode()
    assert "MG-NOE" in inhalt
    assert "SG-NOE" not in inhalt and "AUSSCHUSS-NOE" not in inhalt and "TOP-SG-NOE" not in inhalt


def test_ohne_schalter_wie_bisher(tenant: SessionTenant, aufbau: dict[str, Any], client_mg: Client) -> None:
    tenant.scoped_permissions_enabled = False
    tenant.save(update_fields=["scoped_permissions_enabled"])
    inhalt = client_mg.get(_url(tenant, "/meetings/")).content.decode()
    assert "MG-OE" in inhalt and "MG-NOE" not in inhalt
    assert client_mg.get(_url(tenant, f"/meetings/{aufbau['mg_noe'].pk}/")).status_code == 404
    assert "TOP-MG-NOE" not in client_mg.get(_url(tenant, f"/meetings/{aufbau['mg_oe'].pk}/")).content.decode()
