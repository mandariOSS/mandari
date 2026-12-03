# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Session-API v1 und abgekündigte Session-API über die zentrale Prüfung (Issue #773, „gleiche Prüfung für API und
Oberfläche“, #227).

Eine Person mit eigener Anmeldung und „API-Zugang“ liest wie in der Oberfläche: mit eingeschaltetem Schalter das
Nichtöffentliche ihrer Geltungsbereiche, sonst nichts davon. API-Token lesen nie Nichtöffentliches.
"""

from __future__ import annotations

from typing import Any

import pytest
from django.test import Client

from apps.session.models import SessionTenant
from apps.session.rechte import zuweisungen
from apps.session.rechte.bereiche import AMT, GREMIUM
from apps.session.tests.test_rechte_pruefung import _konto, _rolle, aufbau_anlegen

pytestmark = pytest.mark.django_db

BASE = "/api/v1/session"


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Samtgemeinde Schnittstelle", slug="sg-schnittstelle")


@pytest.fixture
def aufbau(tenant: SessionTenant) -> dict[str, Any]:
    return aufbau_anlegen(tenant)


def _client(tenant: SessionTenant, aufbau: dict[str, Any], art: str, kennung: Any) -> Client:
    """Lesezugriff und API-Zugang im ganzen Mandanten, Sachbearbeitung nur im Bereich."""
    rollen = aufbau["rollen"]
    konto = _konto(tenant, rollen["viewer"], _rolle(tenant, "access_api"))
    zuweisungen.zuweisen(konto, rollen["clerk"], bereich_art=art, bereich_kennung=kennung)
    client = Client()
    client.force_login(konto.user)
    return client


def _namen(antwort: Any, feld: str = "name") -> set[str]:
    assert antwort.status_code == 200
    return {eintrag[feld] for eintrag in antwort.json()["data"]}


def test_vorlagen_im_bereich_mit_texten(tenant: SessionTenant, aufbau: dict[str, Any]) -> None:
    client = _client(tenant, aufbau, AMT, aufbau["bauamt"].pk)
    for pfad in (f"{BASE}/{tenant.slug}/papers/", f"/session/{tenant.slug}/api/session/papers/"):
        antwort = client.get(pfad)
        # Vorlagen im Bereich auch als Entwurf; außerhalb nur veröffentlichte (hier keine)
        assert _namen(antwort) == {"SACHGEBIET-NOE", "BAUAMT-OE"}, pfad
        texte = {e["name"]: "main_text" in e for e in antwort.json()["data"]}
        assert texte == {"SACHGEBIET-NOE": True, "BAUAMT-OE": True}, pfad


def test_sitzungen_im_bereich(tenant: SessionTenant, aufbau: dict[str, Any]) -> None:
    client = _client(tenant, aufbau, GREMIUM, aufbau["mg_rat"].pk)
    for pfad in (f"{BASE}/{tenant.slug}/meetings/", f"/session/{tenant.slug}/api/session/meetings/"):
        namen = _namen(client.get(pfad))
        assert {"MG-NOE", "GEMEINSAM-NOE", "MG-OE", "SG-OE"} <= namen, pfad
        assert not {"SG-NOE", "AUSSCHUSS-NOE"} & namen, pfad


def test_ohne_schalter_wie_bisher(tenant: SessionTenant, aufbau: dict[str, Any]) -> None:
    client = _client(tenant, aufbau, AMT, aufbau["bauamt"].pk)
    tenant.scoped_permissions_enabled = False
    tenant.save(update_fields=["scoped_permissions_enabled"])
    # Ohne NÖ-Recht nur Veröffentlichtes (die Vorlagen des Bestands sind Entwürfe) und öffentliche Sitzungen
    assert _namen(client.get(f"{BASE}/{tenant.slug}/papers/")) == set()
    sitzungen = _namen(client.get(f"{BASE}/{tenant.slug}/meetings/"))
    assert sitzungen == {"MG-OE", "SG-OE"}


def test_access_token_der_person_liest_nie_nichtoeffentliches_im_bereich(
    tenant: SessionTenant, aufbau: dict[str, Any]
) -> None:
    """Ein Access-Token (OIDC) im Namen einer Person mit NÖ-Recht im Bereich liest nur Öffentliches."""
    from apps.accounts.oidc import catalog
    from apps.accounts.tests import oidc_hilfen as h
    from apps.session.models import SessionUser

    rollen = aufbau["rollen"]
    konto = _konto(tenant, rollen["viewer"], _rolle(tenant, "access_api"))
    zuweisungen.zuweisen(konto, rollen["clerk"], bereich_art=GREMIUM, bereich_kennung=aufbau["mg_rat"].pk)
    assert isinstance(konto, SessionUser)
    with h.eingeschaltet():
        app = h.anwendung(name="Ratsapp Bereich", scopes=["openid", catalog.SESSION_LESEN])[0]
        token = h.access_token(app, konto.user, scope=f"openid {catalog.SESSION_LESEN}")
        kopf = {"Authorization": f"Bearer {token}"}
        sitzungen = Client().get(f"{BASE}/{tenant.slug}/meetings/", headers=kopf)
        vorlagen = Client().get(f"{BASE}/{tenant.slug}/papers/", headers=kopf)
    assert sitzungen.status_code == 200, sitzungen.content
    assert not {"MG-NOE", "GEMEINSAM-NOE", "SG-NOE", "AUSSCHUSS-NOE"} & _namen(sitzungen)
    assert vorlagen.status_code == 200, vorlagen.content
    assert "SACHGEBIET-NOE" not in _namen(vorlagen)
