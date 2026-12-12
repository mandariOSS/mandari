# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Dienste über die zentrale Prüfung (Issue #773, Teil C): Kalender und Sitzungsplan, Fassungen einer Vorlage und
Sitzungscockpit.

Mit eingeschaltetem Schalter wirkt das NÖ-Recht mit Geltungsbereich auch hier – nur im Bereich. Mit einer bloßen Menge
bisheriger Rechtenamen bleibt jeder Dienst bei der bisherigen Regel.
"""

from __future__ import annotations

from typing import Any

import pytest
from django.utils import timezone

from apps.session.models import SessionTenant
from apps.session.rechte import zuweisungen
from apps.session.rechte.bereiche import AMT, GREMIUM
from apps.session.rechte.pruefung import Zugriff, zugriff_fuer
from apps.session.services import calendar_service, cockpit_service, paper_version_service
from apps.session.tests.test_rechte_pruefung import _frisch, _konto, aufbau_anlegen

pytestmark = pytest.mark.django_db


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Samtgemeinde Dienste", slug="sg-dienste")


@pytest.fixture
def aufbau(tenant: SessionTenant) -> dict[str, Any]:
    return aufbau_anlegen(tenant)


def _zugriff(tenant: SessionTenant, aufbau: dict[str, Any], art: str, kennung: Any) -> Zugriff:
    """Lesezugriff im ganzen Mandanten, Sachbearbeitung nur im Bereich."""
    rollen = aufbau["rollen"]
    konto = _konto(tenant, rollen["viewer"])
    zuweisungen.zuweisen(konto, rollen["clerk"], bereich_art=art, bereich_kennung=kennung)
    return zugriff_fuer(_frisch(konto))


def _namen(wochen: list[list[dict[str, Any]]]) -> set[str]:
    return {m.name for woche in wochen for tag in woche for m in tag["meetings"]}


def test_kalender_und_sitzungsplan(tenant: SessionTenant, aufbau: dict[str, Any]) -> None:
    z = _zugriff(tenant, aufbau, GREMIUM, aufbau["mg_rat"].pk)
    start = timezone.localtime(aufbau["mg_noe"].start)
    wochen, _ = calendar_service.month_grid(tenant, start.year, start.month, permissions=z)
    assert {"MG-NOE", "MG-OE", "GEMEINSAM-NOE", "SG-OE"} <= _namen(wochen)
    assert not {"SG-NOE", "AUSSCHUSS-NOE"} & _namen(wochen)
    # Die bisherigen Rechtenamen allein zeigen nichts Nichtöffentliches
    wochen, _ = calendar_service.month_grid(tenant, start.year, start.month, permissions=set(z))
    assert not {"MG-NOE", "SG-NOE", "GEMEINSAM-NOE"} & _namen(wochen)
    jahr = calendar_service.year_meetings(tenant, start.year, permissions=z)
    namen = {m.name for monat in jahr for m in monat["meetings"]}
    assert "MG-NOE" in namen and "SG-NOE" not in namen


def test_fassungen_einer_vorlage(tenant: SessionTenant, aufbau: dict[str, Any]) -> None:
    z = _zugriff(tenant, aufbau, AMT, aufbau["bauamt"].pk)
    for name in ("v_sach_noe", "v_haupt_noe"):
        paper_version_service.save_manually(aufbau[name], user=None, note="Stand")
    assert paper_version_service.paper_visible(z, aufbau["v_sach_noe"])
    assert [v.number for v in paper_version_service.visible_versions(z, aufbau["v_sach_noe"])] == [1]
    assert not paper_version_service.paper_visible(z, aufbau["v_haupt_noe"])
    assert paper_version_service.visible_versions(z, aufbau["v_haupt_noe"]) == []
    assert paper_version_service.detail_context(aufbau["v_sach_noe"], z)["version_latest"].number == 1
    assert paper_version_service.detail_context(aufbau["v_haupt_noe"], z)["version_latest"] is None


def test_cockpit_zeigt_nichtoeffentliche_tops_nur_im_bereich(tenant: SessionTenant, aufbau: dict[str, Any]) -> None:
    z = _zugriff(tenant, aufbau, GREMIUM, aufbau["mg_rat"].pk)
    mg = cockpit_service._visible_items(aufbau["mg_oe"], list(aufbau["mg_oe"].agenda_items.all()), z)
    sg = cockpit_service._visible_items(aufbau["sg_oe"], list(aufbau["sg_oe"].agenda_items.all()), z)
    assert aufbau["top_mg_noe"] in mg
    assert aufbau["top_sg_noe"] not in sg
    assert cockpit_service._hidden(aufbau["top_sg_noe"], z)
    assert not cockpit_service._hidden(aufbau["top_mg_noe"], z)
