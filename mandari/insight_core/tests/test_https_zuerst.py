# SPDX-License-Identifier: AGPL-3.0-or-later
"""HTTPS zuerst in der Anwendung (Issue #1950): Transport, Kennzeichnung in der Quellenliste, Anlegen einer Quelle."""

from __future__ import annotations

import uuid
from io import StringIO
from typing import Any

import httpx
import pytest
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from mandari_oparl import https_zuerst

from insight_core.management.commands import add_oparl_source
from insight_core.models import OParlSource
from insight_core.services import host_pacing, safe_fetch


@pytest.fixture(autouse=True)
def gedaechtnis(monkeypatch: pytest.MonkeyPatch) -> https_zuerst.Gedaechtnis:
    neu = https_zuerst.Gedaechtnis()
    monkeypatch.setattr(https_zuerst, "GEDAECHTNIS", neu)
    monkeypatch.setattr(add_oparl_source, "GEDAECHTNIS", neu)
    return neu


def _netz(monkeypatch: pytest.MonkeyPatch, *, https: bool) -> list[str]:
    """Ersetzt den eigentlichen Verbindungsaufbau; ohne ``https`` nimmt der Server nur http:// an."""
    anfragen: list[str] = []

    def antworten(selbst: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        anfragen.append(str(request.url))
        if request.url.scheme == "https" and not https:
            raise httpx.ConnectError("Verbindung abgelehnt", request=request)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, json={"id": str(request.url), "type": "https://schema.oparl.org/1.1/System"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", antworten)
    monkeypatch.setattr(safe_fetch, "_resolve", lambda host: ["93.184.215.14"])
    monkeypatch.setattr(host_pacing, "wait", lambda url, **kw: True)
    return anfragen


def test_transport_der_anwendung_nutzt_https_zuerst(monkeypatch: pytest.MonkeyPatch) -> None:
    anfragen = _netz(monkeypatch, https=True)

    with safe_fetch.guarded_client() as client:
        antwort = client.get("http://rat.example.de/datei.pdf")

    assert anfragen == ["https://rat.example.de/datei.pdf"]
    assert str(antwort.url) == "http://rat.example.de/datei.pdf"


def _anlegen(adresse: str) -> str:
    ausgabe = StringIO()
    call_command("add_oparl_source", adresse, stdout=ausgabe)
    return ausgabe.getvalue()


@pytest.mark.django_db
@pytest.mark.parametrize(("https", "schema"), [(True, "https"), (False, "http")])
def test_neue_quelle_bekommt_https_wenn_der_server_es_kann(
    monkeypatch: pytest.MonkeyPatch, https: bool, schema: str
) -> None:
    host = f"rat-{uuid.uuid4().hex[:8]}.example.de"
    _netz(monkeypatch, https=https)

    ausgabe = _anlegen(f"http://{host}/oparl/system")

    quelle = OParlSource.objects.get(url__contains=host)
    assert quelle.url == f"{schema}://{host}/oparl/system"
    assert quelle.nur_http is not https
    assert ("Kein HTTPS" in ausgabe) is not https


@pytest.mark.django_db
def test_vorhandene_quelle_behaelt_ihre_adresse(monkeypatch: pytest.MonkeyPatch) -> None:
    host = f"rat-{uuid.uuid4().hex[:8]}.example.de"
    OParlSource.objects.create(name="Alt", url=f"http://{host}/oparl/system")
    _netz(monkeypatch, https=True)

    ausgabe = _anlegen(f"http://{host}/oparl/system")

    assert OParlSource.objects.get(url__contains=host).url == f"http://{host}/oparl/system"
    assert f"ändern auf https://{host}/oparl/system" in ausgabe


@pytest.mark.django_db
def test_quellenliste_kennzeichnet_quellen_ohne_https(admin_client: Client) -> None:
    OParlSource.objects.create(name="Verschlüsselt", url="https://sicher.example.de/oparl")
    OParlSource.objects.create(name="Unverschlüsselt", url="http://offen.example.de/oparl")
    liste = reverse("admin:insight_core_oparlsource_changelist")

    def namen(**filter_: Any) -> tuple[set[str], str]:
        antwort = admin_client.get(liste, filter_)
        return {quelle.name for quelle in antwort.context["cl"].result_list}, antwort.content.decode()

    alle, html = namen()
    assert {"Verschlüsselt", "Unverschlüsselt"} <= alle
    assert "nur HTTP" in html
    nur_http, _ = namen(verbindung="http")
    assert "Unverschlüsselt" in nur_http
    assert "Verschlüsselt" not in nur_http
    https, _ = namen(verbindung="https")
    assert "Verschlüsselt" in https
    assert "Unverschlüsselt" not in https
