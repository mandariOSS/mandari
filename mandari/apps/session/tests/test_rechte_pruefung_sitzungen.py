# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungen, Tagesordnung, Niederschrift und Beschlüsse über die zentrale Prüfung (Issue #773, Teil B).

Mit eingeschaltetem Schalter und einer Zuweisung „Sachbearbeitung“ für das Gremium der Mitgliedsgemeinde sieht die
Person in der Oberfläche das Nichtöffentliche dieses Gremiums – Sitzung, nichtöffentliche TOPs, Suche, Archiv –, aber
nicht das des Samtgemeinderats. Ohne Schalter bleibt alles beim Alten (Sicherheitsmatrix, ``test_noe_sichtbarkeit``).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, cast

import pytest
from django.test import Client
from django.utils import timezone

from apps.session.models import SessionAgendaItem, SessionMeeting, SessionProtocol, SessionTenant
from apps.session.rechte import zuweisungen
from apps.session.rechte.bereiche import GREMIUM
from apps.session.rechte.pruefung import zugriff_fuer
from apps.session.services import allowance_service, protocol_service, report_service
from apps.session.tests._befehle import api
from apps.session.tests.test_rechte_pruefung import _frisch, _konto, _rolle, aufbau_anlegen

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


def test_niederschrift_im_bereich_bearbeiten_sonst_nicht(tenant: SessionTenant, aufbau: dict[str, Any]) -> None:
    """Seite und Befehl prüfen gleich: das Nichtöffentliche der Niederschrift nur im Bereich (Befund der Prüfung)."""
    rollen = aufbau["rollen"]
    protokoll = _rolle(tenant, "view_meetings", "view_protocols", "create_protocols", "edit_protocols", "access_api")
    konto = _konto(tenant, protokoll)
    zuweisungen.zuweisen(konto, rollen["clerk"], bereich_art=GREMIUM, bereich_kennung=aufbau["mg_rat"].pk)
    mg, sg = aufbau["mg_oe"], aufbau["sg_oe"]
    for sitzung in (mg, sg):
        assert api(konto, tenant, "session.protocol.create", {"meeting": str(sitzung.pk)}).status_code in (200, 201)
    noe = {"content_np": "NOE-TEIL"}
    assert api(konto, tenant, "session.protocol.update", {"meeting": str(mg.pk), **noe}).status_code in (200, 201)
    # Verschlüsselter Inhalt: Zugriffsmethode aus dem Verschlüsselungsmixin (ohne Typangabe)
    assert cast(Any, SessionProtocol.objects.get(meeting=mg)).get_content_decrypted() == "NOE-TEIL"
    assert api(konto, tenant, "session.protocol.update", {"meeting": str(sg.pk), **noe}).status_code == 403


def test_genehmigung_bietet_nur_sichtbare_tops_an(tenant: SessionTenant, aufbau: dict[str, Any]) -> None:
    """Genehmigungs-TOPs der Folgesitzungen je TOP geprüft, nicht mit dem Recht der aktuellen Sitzung."""
    rollen = aufbau["rollen"]
    konto = _konto(tenant, rollen["viewer"])
    zuweisungen.zuweisen(konto, rollen["clerk"], bereich_art=GREMIUM, bereich_kennung=aufbau["mg_rat"].pk)
    z = zugriff_fuer(_frisch(konto))

    def folgesitzung(gremium: str, start: Any) -> SessionAgendaItem:
        sitzung = SessionMeeting.objects.create(
            tenant=tenant, name=f"FOLGE-{gremium}", organization=aufbau[gremium], start=start, is_public=False
        )
        return SessionAgendaItem.objects.create(
            meeting=sitzung, number="1", order=1, name="Genehmigung der Niederschrift", is_public=False
        )

    mg_top = folgesitzung("mg_rat", aufbau["mg_oe"].start + timedelta(days=30))
    sg_top = folgesitzung("sg_rat", aufbau["sg_oe"].start + timedelta(days=30))
    assert mg_top in protocol_service.approval_candidates(aufbau["mg_oe"], permissions=z)
    assert sg_top not in protocol_service.approval_candidates(aufbau["sg_oe"], permissions=z)


def test_berichte_und_sitzungsname_im_bereich(tenant: SessionTenant, aufbau: dict[str, Any]) -> None:
    """Berichte zählen und die Abrechnung nennt Nichtöffentliches genau so weit, wie die Person es sehen darf."""
    rollen = aufbau["rollen"]
    ohne, mit = _konto(tenant, rollen["viewer"]), _konto(tenant, rollen["viewer"])
    zuweisungen.zuweisen(mit, rollen["clerk"], bereich_art=GREMIUM, bereich_kennung=aufbau["mg_rat"].pk)
    SessionMeeting.objects.filter(tenant=tenant).update(start=aufbau["mg_noe"].start)
    jahr = timezone.localtime(aufbau["mg_noe"].start).year

    def gezaehlt(konto: Any) -> int:
        zeilen = report_service.meeting_stats(tenant, jahr, permissions=zugriff_fuer(_frisch(konto)))  # type: ignore[no-untyped-call]
        return sum(zeile["meetings"] for zeile in zeilen)

    def namen(konto: Any) -> dict[Any, str]:
        ausdruck = allowance_service.meeting_label_expression(zugriff_fuer(_frisch(konto)), prefix="")
        sitzungen = SessionMeeting.objects.filter(tenant=tenant).annotate(anzeige=ausdruck)
        return {sitzung.pk: sitzung.anzeige for sitzung in sitzungen}

    oeffentlich = SessionMeeting.objects.filter(tenant=tenant, is_public=True, cancelled=False).count()
    assert gezaehlt(ohne) == oeffentlich
    assert gezaehlt(mit) == oeffentlich + 2  # MG-NOE und die gemeinsame Sitzung

    verdeckt = allowance_service.NON_PUBLIC_MEETING_LABEL
    assert namen(ohne)[aufbau["mg_noe"].pk] == verdeckt
    assert namen(mit)[aufbau["mg_noe"].pk] == "MG-NOE"
    assert namen(mit)[aufbau["sg_noe"].pk] == verdeckt
    assert namen(mit)[aufbau["sg_oe"].pk] == "SG-OE"
