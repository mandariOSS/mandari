# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gesamtexport über das Kundenkonto (Issue #1795): Schalter, Schlüssel, Ablauf, befristeter Link, fremde Exporte."""

from __future__ import annotations

import io
import json
import time
import uuid
import zipfile
from typing import Any

import pytest
from django.test import Client
from django.utils import timezone

from apps.common.tests.factories import OrganizationFactory
from apps.session.models import SessionAuditLog, SessionGesamtexport, SessionTenant
from apps.work.faction.models import FactionAuditLog
from apps.work.organization.models import Gesamtexport
from hub.export import auftrag as auftraege
from hub.export import bereitstellung

#: Fabriken ohne Typangaben
neue_organisation: Any = OrganizationFactory
pytestmark = pytest.mark.django_db
KOPF = {"Authorization": "Bearer portal-schluessel"}
KENNUNG = "0f0c9d6e-5a52-4b0f-9d57-6a1f3f6b7c11"


@pytest.fixture(autouse=True)
def _eingeschaltet(settings: Any, tmp_path: Any) -> None:
    settings.MEDIA_ROOT = str(tmp_path)
    settings.PROVISIONING_V2_API_KEY = "portal-schluessel"
    settings.PROVISIONING_V2_EXPORTS = True
    settings.SITE_URL = "https://mandari.example"


@pytest.fixture
def organisation() -> Any:
    return neue_organisation(name="Fraktion Süd", provisioning_ref="KD-1001")


def _senden(methode: str, pfad: str, daten: Any = None, **kopf: str) -> Any:
    angaben: dict[str, Any] = {"headers": KOPF | kopf}
    if daten is not None:
        angaben |= {"data": json.dumps(daten), "content_type": "application/json"}
    return getattr(Client(), methode)(f"/api/provisioning/v2/{pfad}", **angaben)


def _abruf(link: str) -> Any:
    assert link.startswith("https://mandari.example/exporte/")
    return Client().get(link.removeprefix("https://mandari.example"))


@pytest.mark.parametrize("gesperrt", [False, True])
def test_vom_anstossen_bis_zum_abruf(organisation: Any, gesperrt: bool) -> None:
    # Auch nach Vertragsende (AVV § 7)
    type(organisation).objects.filter(pk=organisation.pk).update(is_active=not gesperrt)
    pfad = f"work/KD-1001/exports/{KENNUNG}"
    antwort = _senden("put", pfad, {"requested_by": "KD-1001"})
    assert antwort.status_code == 201, antwort.content
    assert (antwort.json()["status"], antwort.json()["requested_by"]) == ("pending", "KD-1001")
    export = Gesamtexport.objects.get()
    assert (str(export.pk), export.source, export.requested_by) == (KENNUNG, "customer_account", None)
    # Wiederholung: derselbe Auftrag
    assert _senden("put", pfad, {"requested_by": "KD-1001"}).status_code == 200
    zweiter = _senden("put", f"work/KD-1001/exports/{uuid.uuid4()}", {"requested_by": "KD-1001"})
    assert (zweiter.status_code, zweiter.json()["error"]) == (409, "export_running")
    assert _senden("delete", pfad).status_code == 409

    auftraege.erzeugen(export)
    stand = _senden("get", pfad).json()
    assert stand["status"] == "completed"
    paket = _abruf(stand["download_url"])
    daten = b"".join(paket.streaming_content)
    assert len(daten) == stand["size"]
    assert stand["filename"] in paket["Content-Disposition"]
    with zipfile.ZipFile(io.BytesIO(daten)) as archiv:
        assert archiv.testzip() is None
    liste = _senden("get", "work/KD-1001/exports/").json()["exports"]
    assert [(eintrag["id"], eintrag["downloads"]) for eintrag in liste] == [(KENNUNG, 1)]
    assert "download_url" not in liste[0]

    assert _senden("delete", pfad).json()["status"] == "deleted"
    assert _senden("delete", pfad).status_code == 200
    assert _abruf(stand["download_url"]).status_code == 404
    eintraege = FactionAuditLog.objects.filter(organization=organisation).order_by("created_at")
    assert [eintrag.action for eintrag in eintraege] == ["full_export", "full_export_download", "full_export_delete"]


def test_session_mandant() -> None:
    mandant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")
    pfad = f"session/musterstadt/exports/{KENNUNG}"
    assert _senden("put", pfad, {"requested_by": "KD-2002"}).status_code == 201
    export = SessionGesamtexport.objects.get()
    # Der Vertragspartner bekommt alles, auch das Prüfprotokoll
    assert export.includes_audit_log
    auftraege.erzeugen(export)
    assert _abruf(_senden("get", pfad).json()["download_url"]).status_code == 200
    assert SessionAuditLog.objects.filter(tenant=mandant, action="full_export_download").count() == 1


def test_link_gilt_nur_kurz(organisation: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    export = auftraege.anlegen(
        Gesamtexport, organisation, source=Gesamtexport.Anlass.KUNDENKONTO, requested_by_name="KD-1001"
    )
    auftraege.erzeugen(export)
    link = bereitstellung.abruf_url(export)
    assert _abruf(link[:-3] + "xx/").status_code == 404
    vorher = time.time
    monkeypatch.setattr(time, "time", lambda: vorher() + bereitstellung.LINK_GUELTIG.total_seconds() + 1)
    assert _abruf(link).status_code == 404
    export.refresh_from_db()
    assert export.downloads == 0


def test_exporte_der_administration_bleiben_verborgen(organisation: Any) -> None:
    export = auftraege.anlegen(Gesamtexport, organisation, requested_by_name="Ada Lovelace")
    auftraege.erzeugen(export)
    pfad = f"work/KD-1001/exports/{export.pk}"
    assert _senden("get", "work/KD-1001/exports/").json() == {"exports": []}
    for methode in ("get", "delete"):
        assert _senden(methode, pfad).status_code == 404
    assert _senden("put", pfad, {"requested_by": "KD-1001"}).status_code == 409
    # Auch ein selbst gebauter Link auf einen solchen Export greift nicht
    assert _abruf(bereitstellung.abruf_url(export)).status_code == 404
    export.refresh_from_db()
    assert export.abrufbar


def test_fremde_referenz(organisation: Any) -> None:
    neue_organisation(provisioning_ref="KD-1002")
    _senden("put", f"work/KD-1001/exports/{KENNUNG}", {"requested_by": "KD-1001"})
    assert _senden("get", f"work/KD-1002/exports/{KENNUNG}").status_code == 404
    assert _senden("put", f"work/KD-1002/exports/{KENNUNG}", {"requested_by": "KD-1002"}).status_code == 409
    assert _senden("get", f"work/KD-1001/exports/{'-' * 36}").status_code == 404
    for unbekannt in ("work/KD-9", "session/nirgends", "session/KD-1001"):
        assert _senden("get", f"{unbekannt}/exports/").status_code == 404


@pytest.mark.parametrize(
    ("daten", "feld"),
    [
        ({}, "requested_by"),
        ({"requested_by": " "}, "requested_by"),
        ({"requested_by": 7}, "requested_by"),
        ({"requested_by": "x" * 201}, "requested_by"),
        ({"requested_by": "KD", "ziel": "s3://"}, "ziel"),
        ([], "__all__"),
    ],
)
def test_ungueltige_eingaben(organisation: Any, daten: Any, feld: str) -> None:
    antwort = _senden("put", f"work/KD-1001/exports/{KENNUNG}", daten)
    assert (antwort.status_code, list(antwort.json()["fields"])) == (400, [feld])
    assert not Gesamtexport.objects.exists()


def test_schalter_und_schluessel(organisation: Any, settings: Any) -> None:
    export = auftraege.anlegen(Gesamtexport, organisation, source=Gesamtexport.Anlass.KUNDENKONTO)
    auftraege.erzeugen(export)
    link = bereitstellung.abruf_url(export)
    assert _senden("get", "work/KD-1001/exports/", Authorization="Bearer falsch").status_code == 401
    settings.PROVISIONING_V2_EXPORTS = False
    assert _senden("get", "work/KD-1001/exports/").status_code == 404
    assert _senden("put", f"work/KD-1001/exports/{KENNUNG}", {"requested_by": "KD"}).status_code == 404
    assert _abruf(link).status_code == 404


def test_abgelaufen_heisst_geloescht(organisation: Any) -> None:
    export = auftraege.anlegen(Gesamtexport, organisation, source=Gesamtexport.Anlass.KUNDENKONTO)
    auftraege.erzeugen(export)
    link = bereitstellung.abruf_url(export)
    Gesamtexport.objects.update(expires_at=timezone.now())
    assert _abruf(link).status_code == 404
    assert "download_url" not in _senden("get", f"work/KD-1001/exports/{export.pk}").json()
