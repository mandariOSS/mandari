# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Bereich ``ablage`` der Schnittstelle (Issue #154, ``apps/session/ablage/api.py``): ein angebundenes DMS holt Akten,
Dokumente, Inhalte und Änderungen ab.

Anmeldung nur mit einem Dienstkonto, das an den Mandanten gebunden ist und den Scope ``ablage:lesen`` hat, und nur,
solange ein Zielsystem eingestellt ist. Jeder Abruf von Akten, Dokumenten und Inhalten steht im Prüfprotokoll.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from apps.accounts.oidc import bindings, catalog
from apps.accounts.oidc.models import OAuthApplication
from apps.accounts.tests import oidc_hilfen as h
from apps.session.ablage import api as ablage_api
from apps.session.ablage import einstellungen
from apps.session.befehle import ablage as ab
from apps.session.models import (
    SessionAkte,
    SessionAktenplanEintrag,
    SessionAuditLog,
    SessionFile,
    SessionMeeting,
    SessionOrganization,
    SessionPaper,
    SessionTenant,
)
from hub.commands import Command, get_dispatcher

from .befehle_hilfen import konto

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _umgebung(settings: Any, tmp_path: Path) -> Iterator[None]:
    settings.MEDIA_ROOT = str(tmp_path)
    cache.clear()
    with h.eingeschaltet():
        yield
    cache.clear()


def dienstkonto(tenant: SessionTenant, *, scopes: list[str] | None = None, gebunden: bool = True) -> OAuthApplication:
    """Dienstkonto des DMS (Client Credentials) mit Bindung an ``tenant``."""
    app = OAuthApplication(
        name=f"DMS {tenant.slug}",
        client_type=OAuthApplication.CLIENT_CONFIDENTIAL,
        authorization_grant_type=OAuthApplication.GRANT_CLIENT_CREDENTIALS,
        algorithm=OAuthApplication.NO_ALGORITHM,
        allowed_scopes=scopes or [catalog.ABLAGE_LESEN],
        binding=bindings.compose(bindings.TENANT, str(tenant.pk)) if gebunden else "",
        client_secret="s" * 40,
    )
    app.save()
    return app


class Welt:
    def __init__(self) -> None:
        self.tenant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")
        self.fremd = SessionTenant.objects.create(name="Stadt Fremdstadt", slug="fremdstadt")
        self.gremium = SessionOrganization.objects.create(tenant=self.tenant, name="Rat")
        self.vorlage = SessionPaper.objects.create(
            tenant=self.tenant, name="Grundstücksverkauf", reference="V/2026/7", is_public=False, status="approved"
        )
        self.sitzung = SessionMeeting.objects.create(
            tenant=self.tenant, name="Rat", organization=self.gremium, start=timezone.now(), is_public=True
        )
        self.verwaltung = konto(
            self.tenant,
            can_manage_settings=True,
            can_edit_papers=True,
            can_view_non_public_papers=True,
            can_edit_meetings=True,
        )
        einstellungen.speichern(self.tenant, {"ziel": "abholen"})
        self.app = dienstkonto(self.tenant)
        self.token = h.access_token(self.app, None, scope=catalog.ABLAGE_LESEN)

    def befehl(self, name: str, inhalt: dict[str, Any], dateien: dict[str, Any] | None = None) -> Any:
        return get_dispatcher().dispatch(
            Command(
                name=name,
                version=1,
                body=inhalt,
                idempotency_key=str(uuid.uuid4()),
                tenant_ref=f"session:{self.tenant.pk}",
                actor_ref=f"user:{self.verwaltung[0].pk}",
                attachments=dateien or {},
            )
        )

    def ablegen(self, akte: SessionAkte, name: str, inhalt: bytes, **felder: Any) -> SessionFile:
        sha256 = hashlib.sha256(inhalt).hexdigest()
        angabe = {"name": name, "size": len(inhalt), "sha256": sha256}
        quittung = self.befehl(
            ab.ABLEGEN, {"record": str(akte.pk), "upload": angabe, **felder}, {sha256: BytesIO(inhalt)}
        )
        return SessionFile.objects.get(pk=quittung.aggregate_id)

    def get(self, pfad: str, token: str | None = None, slug: str | None = None) -> Any:
        kopf = {"Authorization": f"Bearer {token if token is not None else self.token}"}
        return Client().get(f"/api/mandari/v1/ablage/{slug or self.tenant.slug}/{pfad}", headers=kopf)


@pytest.fixture
def welt() -> Welt:
    return Welt()


def _protokoll(abruf: str | None = None) -> list[SessionAuditLog]:
    """Einträge der Schnittstelle im Prüfprotokoll (``changes`` ist verschlüsselt, daher in Python gefiltert)."""
    return [
        eintrag
        for eintrag in SessionAuditLog.objects.order_by("created_at")
        if isinstance(eintrag.changes, dict)
        and eintrag.changes.get("zugriff") == ablage_api.ZUGRIFF
        and abruf in (None, eintrag.changes.get("abruf"))
    ]


def test_anmeldung(welt: Welt) -> None:
    antwort = welt.get("")
    assert antwort.status_code == 200, antwort.content
    assert antwort.json()["ziel"] == "abholen"
    assert antwort.json()["akten"].endswith("/api/mandari/v1/ablage/musterstadt/akten/")

    # Ohne oder mit ungültigem Token 401
    antwort = Client().get("/api/mandari/v1/ablage/musterstadt/")
    assert antwort.status_code == 401
    assert welt.get("", token="falsch").status_code == 401

    def abgelehnt(antwort: Any, meldung: str) -> None:
        assert antwort.status_code == 403, antwort.content
        assert meldung in antwort.json()["detail"]

    # Person statt Dienst
    user, _ = welt.verwaltung
    person = h.anwendung(name="Ratsapp", scopes=["openid", catalog.ABLAGE_LESEN])[0]
    abgelehnt(welt.get("", token=h.access_token(person, user, scope=catalog.ABLAGE_LESEN)), ablage_api.NUR_DIENSTE)
    # Fehlender Scope
    lesen = dienstkonto(welt.tenant, scopes=[catalog.RATSDATEN_LESEN])
    abgelehnt(welt.get("", token=h.access_token(lesen, None, scope=catalog.RATSDATEN_LESEN)), catalog.ABLAGE_LESEN)
    # Anderer Mandant
    abgelehnt(welt.get("", slug="fremdstadt"), ablage_api.ANDERER_MANDANT)
    # Ungebunden gilt der gebundene Scope gar nicht
    ungebunden = dienstkonto(welt.tenant, gebunden=False)
    antwort = welt.get("", token=h.access_token(ungebunden, None, scope=catalog.ABLAGE_LESEN))
    assert antwort.status_code == 403
    # Kein Zielsystem: Der Bereich ist zu
    einstellungen.speichern(welt.tenant, {"ziel": ""})
    abgelehnt(welt.get(""), ablage_api.NICHT_ANGEBUNDEN)


def test_akten_und_dokumente_mit_metadaten_und_pruefprotokoll(welt: Welt) -> None:
    plan = SessionAktenplanEintrag.objects.create(
        tenant=welt.tenant, kennzeichen="022.30", titel="Ratsangelegenheiten", aufbewahrung_jahre=30
    )
    welt.befehl(ab.REGEL_ANLEGEN, {"file_plan": str(plan.pk), "aktenart": "vorgang"})
    vorgang = SessionAkte.objects.get(paper=welt.vorlage)
    anlage = SessionFile.objects.create(
        tenant=welt.tenant, paper=welt.vorlage, name="gutachten.txt", mime_type="text/plain", size=1, is_public=True
    )
    # Anhang eines Antrags ohne Vorlage gehört zu keiner Akte
    ohne = SessionFile.objects.create(tenant=welt.tenant, name="antrag.txt", size=1)

    antwort = welt.get("akten/?art=vorgang")
    assert antwort.status_code == 200, antwort.content
    daten = antwort.json()
    assert daten["gesamt"] == 1
    akte = daten["data"][0]
    assert (akte["id"], akte["titel"], akte["aktenzeichen"], akte["aufbewahrung_jahre"], akte["vorlage"]) == (
        str(vorgang.pk),
        "V/2026/7 Grundstücksverkauf",
        "022.30",
        30,
        str(welt.vorlage.pk),
    )
    assert antwort["Cache-Control"] == "private, no-store"
    eintrag = _protokoll("Akten")[0]
    assert (eintrag.changes["zugriff"], eintrag.changes["kennungen"], eintrag.user_id) == (
        ablage_api.ZUGRIFF,
        [str(vorgang.pk)],
        None,
    )

    # Seiten
    alle = welt.get("akten/?limit=1").json()
    assert alle["gesamt"] == 3 and alle["next"].endswith("akten/?limit=1&offset=1")

    # Das Dienstkonto sieht auch Nichtöffentliches (die Vorlage ist nichtöffentlich)
    dokumente = welt.get(f"akten/{vorgang.pk}/dokumente/").json()
    assert [d["id"] for d in dokumente["data"]] == [str(anlage.pk)]
    dokument = dokumente["data"][0]
    assert (dokument["vertraulichkeit"], dokument["status"], dokument["dokumentart"], dokument["fuehrung"]) == (
        "nichtoeffentlich",
        "endgueltig",
        "anlage",
        "mandari",
    )
    assert dokument["aufbewahrung_jahre"] == 30
    assert welt.get(f"dokumente/{anlage.pk}/").json()["akte"] == str(vorgang.pk)

    # Unbekanntes, Fremdes und Dokumente ohne Akte: 404
    assert welt.get(f"akten/{uuid.uuid4()}/").status_code == 404
    fremde_akte = SessionAkte.objects.create(tenant=welt.fremd, art="ordner", titel="Fremd")
    assert welt.get(f"akten/{fremde_akte.pk}/").status_code == 404
    assert welt.get(f"dokumente/{ohne.pk}/").status_code == 404


def test_vertrauliches_steht_in_einem_eigenen_feld(welt: Welt) -> None:
    """Issue #774: ``vertraulichkeit`` bekommt keinen neuen Wert, sonst scheiterten Anwendungen, die ihn nicht kennen."""
    ordner = SessionAkte.objects.get(pk=welt.befehl(ab.AKTE_ANLEGEN, {"titel": "Verträge"}).aggregate_id)
    dokument = welt.ablegen(ordner, "Vertrag.txt", b"VERTRAG", dokumentart="sonstiges")
    assert welt.get(f"dokumente/{dokument.pk}/").json()["vertraulich"] is False

    SessionFile.objects.filter(pk=dokument.pk).update(is_public=False, is_confidential=True)

    angaben = welt.get(f"dokumente/{dokument.pk}/").json()
    assert (angaben["vertraulichkeit"], angaben["vertraulich"]) == ("nichtoeffentlich", True)


def test_inhalt_abholen(welt: Welt) -> None:
    ordner = SessionAkte.objects.get(pk=welt.befehl(ab.AKTE_ANLEGEN, {"titel": "Satzungen"}).aggregate_id)
    dokument = welt.ablegen(ordner, "Hauptsatzung.txt", b"HAUPTSATZUNG", dokumentart="satzung")

    angaben = welt.get(f"dokumente/{dokument.pk}/").json()
    assert angaben["sha256"] == hashlib.sha256(b"HAUPTSATZUNG").hexdigest()
    assert (angaben["fassung"], angaben["dokumentart"], angaben["vertraulichkeit"]) == (
        1,
        "satzung",
        "nichtoeffentlich",
    )

    antwort = welt.get(f"dokumente/{dokument.pk}/inhalt/")
    assert antwort.status_code == 200
    assert b"".join(antwort.streaming_content) == b"HAUPTSATZUNG"
    assert "Hauptsatzung.txt" in antwort["Content-Disposition"]
    eintrag = SessionAuditLog.objects.get(action="download", object_id=dokument.pk)
    assert (eintrag.changes["abruf"], eintrag.changes["fassung"], eintrag.changes["nichtoeffentlich"]) == (
        "Inhalt",
        1,
        True,
    )


def test_aenderungsfeed(welt: Welt) -> None:
    anfang = welt.get("aenderungen/")
    assert anfang.status_code == 200, anfang.content
    stand = anfang.json()["cursor"]
    arten = {(e["art"], e["aktion"]) for e in anfang.json()["data"]}
    assert arten == {("akte", "geaendert")}
    # Der Feed protokolliert nichts (er nennt nur Kennungen)
    assert _protokoll() == []

    ordner = SessionAkte.objects.get(pk=welt.befehl(ab.AKTE_ANLEGEN, {"titel": "Satzungen"}).aggregate_id)
    welt.befehl(ab.AKTE_LOESCHEN, {"record": str(ordner.pk)})
    neu = welt.get(f"aenderungen/?after={stand}").json()
    assert [(e["art"], e["id"], e["aktion"]) for e in neu["data"]] == [
        ("akte", str(ordner.pk), "geaendert"),
        ("akte", str(ordner.pk), "geloescht"),
    ]
    assert neu["next"] is None

    seite = welt.get("aenderungen/?limit=1").json()
    assert seite["next"] is not None and f"after={seite['cursor']}" in seite["next"]

    assert welt.get("aenderungen/?after=unsinn").status_code == 400
    # Cursor eines anderen Mandanten: 410
    fremd_einstellung = einstellungen.speichern(welt.fremd, {"ziel": "abholen"})[0]
    assert fremd_einstellung.ziel == "abholen"
    fremd_token = h.access_token(dienstkonto(welt.fremd), None, scope=catalog.ABLAGE_LESEN)
    antwort = welt.get(f"aenderungen/?after={stand}", token=fremd_token, slug="fremdstadt")
    assert antwort.status_code == 410


def test_ratenlimit(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ablage_api, "RATENLIMIT", 2)
    assert welt.get("").status_code == 200
    assert welt.get("").status_code == 200
    antwort = welt.get("")
    assert antwort.status_code == 429
    assert antwort["Retry-After"] == "60"
