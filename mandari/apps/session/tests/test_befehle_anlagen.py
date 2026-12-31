# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anlagen als Befehle (Issue #1589, ``apps/session/befehle/anlagen.py``).

Hochladen, Ändern, Ersetzen, Löschen und die Datenschutz-Löschung eines Inhalts über beide Wege: die Oberfläche und
die gemeinsame Schnittstelle. Dateien gehen als Anlage des Befehls mit (``Command.attachments``): im selben Prozess
direkt, über die Schnittstelle als ``multipart/form-data`` mit dem Inhalt im Teil ``body`` und der Datei im Teil
``attachment``, mit der Browser-Sitzung wie mit einem Access-Token (Issue #1589). Ohne Datei lehnt der Befehl mit 422
ab. Dazu die Ablehnungen (Recht des Elternobjekts, fremder Mandant, Vertrag, Festschreibung). Fassungen und Wettläufe
prüft ``test_fassungen.py`` über dieselben Befehle.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client

from apps.accounts.oidc import catalog
from apps.accounts.tests import oidc_hilfen as h
from apps.accounts.tests.test_login_2fa import enable_2fa
from apps.session.befehle import anlagen as an
from apps.session.models import (
    SessionAuditLog,
    SessionFile,
    SessionFileBlob,
    SessionMeeting,
    SessionOrganization,
    SessionPaper,
    SessionTenant,
)
from apps.session.services import paper_version_service
from hub.commands import Command, CommandError, get_dispatcher

from .befehle_hilfen import angemeldet, api, formular, konto, pruefe_ablehnungen, pruefe_freigabe

pytestmark = pytest.mark.django_db

ALLE = [
    (an.HOCHLADEN, an.hochladen),
    (an.AENDERN, an.aendern),
    (an.ERSETZEN, an.ersetzen),
    (an.LOESCHEN, an.loeschen),
    (an.INHALT_LOESCHEN, an.inhalt_loeschen),
]


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def media(settings: Any, tmp_path: Path) -> Path:
    settings.MEDIA_ROOT = str(tmp_path)
    return tmp_path


@dataclass
class Welt:
    tenant: SessionTenant
    fremd: SessionTenant
    paper: SessionPaper
    sachbearbeitung: Any

    def url(self, pfad: str) -> str:
        return f"/session/{self.tenant.slug}{pfad}"

    def hochladen(self, name: str = "gutachten.txt", inhalt: bytes = b"GUTACHTEN", **felder: Any) -> SessionFile:
        antwort, meldungen = formular(
            self.sachbearbeitung[0],
            self.url("/files/upload/"),
            {"target_type": "paper", "target_id": str(self.paper.pk), "files": _datei(name, inhalt), **felder},
        )
        assert antwort.status_code == 302, meldungen
        return SessionFile.objects.filter(paper=self.paper).latest("created_at")


@pytest.fixture
def welt(media: Path) -> Welt:
    tenant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")
    fremd = SessionTenant.objects.create(name="Stadt Fremdstadt", slug="fremdstadt")
    paper = SessionPaper.objects.create(tenant=tenant, name="Radweg Hauptstraße")
    sachbearbeitung = konto(tenant, can_edit_papers=True, can_view_non_public_papers=True, can_manage_settings=True)
    return Welt(tenant, fremd, paper, sachbearbeitung)


def _datei(name: str, inhalt: bytes) -> SimpleUploadedFile:
    return SimpleUploadedFile(name, inhalt, content_type="text/plain")


def _angabe(name: str, inhalt: bytes) -> dict[str, Any]:
    return {"name": name, "size": len(inhalt), "sha256": hashlib.sha256(inhalt).hexdigest()}


def _im_prozess(welt: Welt, befehl: str, inhalt: dict[str, Any], dateien: dict[str, Any]) -> Any:
    """Befehl mit Dateien über den Dispatcher (wie die Oberfläche im selben Prozess)."""
    user = welt.sachbearbeitung[0]
    return get_dispatcher().dispatch(
        Command(
            name=befehl,
            version=1,
            body=inhalt,
            idempotency_key=str(uuid.uuid4()),
            tenant_ref=f"session:{welt.tenant.pk}",
            actor_ref=f"user:{user.pk}",
            attachments=dateien,
        )
    )


@pytest.mark.parametrize(("name", "fachfunktion"), ALLE)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: Any) -> None:
    pruefe_freigabe(name, fachfunktion)


@pytest.mark.parametrize("name", [name for name, _ in ALLE])
def test_ablehnungen_jedes_befehls(welt: Welt, name: str) -> None:
    pruefe_ablehnungen(welt.tenant, welt.fremd, name, is_admin=True)


# =============================================================================
# Hochladen und Ersetzen
# =============================================================================


def test_hochladen_ueber_die_oberflaeche(welt: Welt) -> None:
    antwort, meldungen = formular(
        welt.sachbearbeitung[0],
        welt.url("/files/upload/"),
        {
            "target_type": "paper",
            "target_id": str(welt.paper.pk),
            "files": [_datei("gutachten.txt", b"GUTACHTEN"), _datei("schadcode.exe", b"MZ")],
            "is_public": "on",
        },
    )
    assert antwort["Location"] == welt.url(f"/papers/{welt.paper.pk}/")
    assert meldungen[0].startswith("Dateityp '.exe' ist nicht erlaubt.")
    assert meldungen[1] == "1 Anlage hochgeladen."
    anlage = SessionFile.objects.get(paper=welt.paper)
    assert (anlage.name, anlage.is_public, anlage.created_by_id) == ("gutachten.txt", True, welt.sachbearbeitung[1].pk)
    assert anlage.versions.count() == 1


def test_hochladen_im_prozess_und_ueber_die_schnittstelle(welt: Welt) -> None:
    inhalt: dict[str, Any] = {
        "target_type": "paper",
        "target": str(welt.paper.pk),
        "upload": _angabe("plan.txt", b"PLAN"),
    }
    quittung = _im_prozess(welt, an.HOCHLADEN, inhalt, {inhalt["upload"]["sha256"]: BytesIO(b"PLAN")})
    anlage = SessionFile.objects.get(pk=quittung.aggregate_id)
    assert (anlage.name, anlage.is_public, quittung.data) == ("plan.txt", False, {"version": 1})

    # Über HTTP ohne Datei (nur JSON): 422 am Feld
    antwort = api(welt.sachbearbeitung[0], welt.tenant, an.HOCHLADEN, inhalt)
    assert antwort.status_code == 422
    assert antwort.json()["errors"] == [{"pointer": "/upload", "detail": an.DATEI_FEHLT}]

    # Die Datei muss zu Größe und SHA-256 im Inhalt passen
    with pytest.raises(CommandError) as fehler:
        _im_prozess(welt, an.HOCHLADEN, inhalt, {inhalt["upload"]["sha256"]: BytesIO(b"ANDERS")})
    assert fehler.value.problem.detail == an.DATEI_PASST_NICHT


def test_ersetzen_ueber_beide_wege(welt: Welt) -> None:
    anlage = welt.hochladen()
    url = welt.url(f"/files/{anlage.pk}/replace/")
    _, meldungen = formular(welt.sachbearbeitung[0], url, {"file": _datei("gutachten.txt", b"GUTACHTEN")})
    assert meldungen == ["Die Datei gleicht der aktuellen Fassung – es wurde nichts geändert."]
    _, meldungen = formular(welt.sachbearbeitung[0], url, {"file": _datei("gutachten-v2.txt", b"NEU")})
    assert meldungen == ["Anlage wurde ersetzt (Version 2). Die bisherige Fassung bleibt im Verlauf abrufbar."]
    anlage.refresh_from_db()
    assert (anlage.name, anlage.version) == ("gutachten-v2.txt", 2)
    eintrag = SessionAuditLog.objects.get(object_id=anlage.pk, action="replace")
    assert eintrag.changes["version"] == {"alt": 1, "neu": 2}

    inhalt: dict[str, Any] = {"file": str(anlage.pk), "upload": _angabe("v3.txt", b"DREI")}
    quittung = _im_prozess(welt, an.ERSETZEN, inhalt, {inhalt["upload"]["sha256"]: BytesIO(b"DREI")})
    assert quittung.data == {"version": 3, "replaced": True}
    antwort = api(welt.sachbearbeitung[0], welt.tenant, an.ERSETZEN, inhalt)
    assert antwort.status_code == 422 and antwort.json()["detail"] == an.DATEI_FEHLT


def _mit_datei(client: Client, welt: Welt, befehl: str, inhalt: dict[str, Any], datei: bytes, **kopf: str) -> Any:
    """Befehl über die Schnittstelle als ``multipart/form-data``: Inhalt im Teil ``body``, Datei im Teil ``attachment``."""
    return client.post(
        f"/api/mandari/v1/session/{welt.tenant.slug}/befehle/{befehl}/v1",
        data={"body": json.dumps(inhalt), "attachment": _datei("upload.bin", datei)},
        headers={"Idempotency-Key": str(uuid.uuid4()), **kopf},
    )


def test_hochladen_und_ersetzen_ueber_die_schnittstelle_mit_datei(welt: Welt) -> None:
    """Browser-Sitzung der Oberfläche (JavaScript): dieselben Befehle, Datei als Teil der Anfrage."""
    client = angemeldet(welt.sachbearbeitung[0])
    inhalt: dict[str, Any] = {
        "target_type": "paper",
        "target": str(welt.paper.pk),
        "upload": _angabe("plan.txt", b"PLAN"),
    }

    antwort = _mit_datei(client, welt, an.HOCHLADEN, inhalt, b"PLAN")

    assert antwort.status_code == 201, antwort.content
    anlage = SessionFile.objects.get(pk=antwort.json()["aggregate_id"])
    assert (anlage.name, anlage.version, anlage.paper_id) == ("plan.txt", 1, welt.paper.pk)
    with anlage.file.open("rb") as handle:
        assert handle.read() == b"PLAN"

    ersetzen = {"file": str(anlage.pk), "upload": _angabe("plan-v2.txt", b"PLAN 2")}
    antwort = _mit_datei(client, welt, an.ERSETZEN, ersetzen, b"PLAN 2")
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"] == {"version": 2, "replaced": True}
    anlage.refresh_from_db()
    assert (anlage.name, anlage.version) == ("plan-v2.txt", 2)

    # Die Datei muss zur Angabe im Inhalt passen, auch über HTTP
    antwort = _mit_datei(client, welt, an.ERSETZEN, ersetzen, b"ANDERS")
    assert antwort.status_code == 422
    assert antwort.json()["detail"] == an.DATEI_PASST_NICHT


def test_hochladen_mit_access_token(welt: Welt) -> None:
    """Eine eigene Oberfläche oder ein Dienst mit Access-Token im Namen der Person, Recht „API-Zugang“ im Mandanten."""
    user, session_user = konto(welt.tenant, can_edit_papers=True, can_view_non_public_papers=True, can_access_api=True)
    enable_2fa(user)
    inhalt: dict[str, Any] = {"target_type": "paper", "target": str(welt.paper.pk), "upload": _angabe("a.txt", b"A")}
    with h.eingeschaltet():
        app = h.anwendung(name="Ratsapp", scopes=["openid", catalog.SITZUNG_SCHREIBEN])[0]
        token = h.access_token(app, user, scope=f"openid {catalog.SITZUNG_SCHREIBEN}")
        antwort = _mit_datei(Client(), welt, an.HOCHLADEN, inhalt, b"A", Authorization=f"Bearer {token}")

    assert antwort.status_code == 201, antwort.content
    anlage = SessionFile.objects.get(pk=antwort.json()["aggregate_id"])
    assert (anlage.name, anlage.created_by_id) == ("a.txt", session_user.pk)


# =============================================================================
# Ändern und Löschen
# =============================================================================


def test_aendern_und_loeschen_ueber_beide_wege(welt: Welt) -> None:
    anlage = welt.hochladen()
    _, meldungen = formular(
        welt.sachbearbeitung[0], welt.url(f"/files/{anlage.pk}/update/"), {"name": " Lageplan.txt ", "is_public": "on"}
    )
    assert meldungen == ["Anlage „Lageplan.txt“ wurde aktualisiert."]
    anlage.refresh_from_db()
    assert (anlage.name, anlage.is_public) == ("Lageplan.txt", True)

    antwort = api(welt.sachbearbeitung[0], welt.tenant, an.AENDERN, {"file": str(anlage.pk), "is_public": False})
    assert antwort.status_code == 201 and antwort.json()["data"] == {"is_public": False, "is_confidential": False}

    antwort, meldungen = formular(welt.sachbearbeitung[0], welt.url(f"/files/{anlage.pk}/delete/"))
    assert antwort["Location"] == welt.url(f"/papers/{welt.paper.pk}/")
    assert meldungen == ["Anlage „Lageplan.txt“ wurde gelöscht."]
    assert not SessionFile.objects.filter(pk=anlage.pk).exists()

    zweite = welt.hochladen("zweite.txt", b"ZWEI")
    antwort = api(welt.sachbearbeitung[0], welt.tenant, an.LOESCHEN, {"file": str(zweite.pk)})
    assert antwort.status_code == 201
    assert not SessionFile.objects.filter(pk=zweite.pk).exists()


def test_festschreibung_ab_der_vorlage_zur_freigabe(welt: Welt) -> None:
    anlage = welt.hochladen()
    SessionPaper.objects.filter(pk=welt.paper.pk).update(status="review")
    user = welt.sachbearbeitung[0]

    for befehl, inhalt in ((an.AENDERN, {"name": "anders.txt"}), (an.LOESCHEN, {})):
        antwort = api(user, welt.tenant, befehl, {"file": str(anlage.pk), **inhalt})
        assert antwort.status_code == 409, befehl
        assert antwort.json()["detail"] == paper_version_service.CONTENT_LOCKED_MESSAGE
    # Ö/NÖ bleibt umstellbar (Datenschutz)
    assert api(user, welt.tenant, an.AENDERN, {"file": str(anlage.pk), "is_public": False}).status_code == 201
    _, meldungen = formular(
        user,
        welt.url("/files/upload/"),
        {"target_type": "paper", "target_id": str(welt.paper.pk), "files": _datei("neu.txt", b"NEU")},
    )
    assert meldungen == [paper_version_service.CONTENT_LOCKED_MESSAGE]
    assert SessionFile.objects.filter(paper=welt.paper).count() == 1


def test_recht_des_elternobjekts_und_fremder_mandant(welt: Welt) -> None:
    anlage = welt.hochladen()
    sitzungsdienst, _ = konto(welt.tenant, can_edit_meetings=True)
    antwort = api(sitzungsdienst, welt.tenant, an.AENDERN, {"file": str(anlage.pk), "is_public": True})
    assert antwort.status_code == 403 and antwort.json()["detail"] == an.FEHLENDES_RECHT
    inhalt: dict[str, Any] = {"target_type": "paper", "target": str(welt.paper.pk), "upload": _angabe("x.txt", b"X")}
    assert api(sitzungsdienst, welt.tenant, an.HOCHLADEN, inhalt).status_code == 403

    fremde_vorlage = SessionPaper.objects.create(tenant=welt.fremd, name="Fremd")
    fremde = SessionFile.objects.create(tenant=welt.fremd, paper=fremde_vorlage, name="fremd.txt")
    antwort = api(welt.sachbearbeitung[0], welt.tenant, an.LOESCHEN, {"file": str(fremde.pk)})
    assert antwort.status_code == 404 and antwort.json()["detail"] == an.UNBEKANNT
    fremdes_gremium = SessionOrganization.objects.create(tenant=welt.fremd, name="Rat", organization_type="council")
    fremde_sitzung = SessionMeeting.objects.create(
        tenant=welt.fremd, name="Fremd", organization=fremdes_gremium, start=welt.paper.created_at
    )
    inhalt = {"target_type": "meeting", "target": str(fremde_sitzung.pk), "upload": _angabe("x.txt", b"X")}
    admin, _ = konto(welt.tenant, is_admin=True)
    antwort = api(admin, welt.tenant, an.HOCHLADEN, inhalt)
    assert antwort.status_code == 404 and antwort.json()["detail"] == an.ZIEL_UNBEKANNT


# =============================================================================
# Datenschutz-Löschung eines Inhalts
# =============================================================================


def test_inhalt_endgueltig_loeschen_ueber_beide_wege(welt: Welt) -> None:
    anlage = welt.hochladen("alt.txt", b"ALT")
    url = welt.url(f"/files/{anlage.pk}/replace/")
    formular(welt.sachbearbeitung[0], url, {"file": _datei("neu.txt", b"NEU")})
    formular(welt.sachbearbeitung[0], url, {"file": _datei("neuer.txt", b"NEUER")})
    alt, mittel = (
        SessionFileBlob.objects.get(sha256=hashlib.sha256(inhalt).hexdigest()) for inhalt in (b"ALT", b"NEU")
    )
    user = welt.sachbearbeitung[0]

    _, meldungen = formular(user, welt.url(f"/files/inhalte/{alt.pk}/loeschen/"), {"reason": " "})
    assert meldungen == [an.GRUND_FEHLT]
    _, meldungen = formular(user, welt.url(f"/files/inhalte/{alt.pk}/loeschen/"), {"reason": "Personendaten"})
    assert meldungen == ["Der Inhalt wurde endgültig gelöscht. Die Fassungen zeigen ihn als gelöscht an."]
    alt.refresh_from_db()
    assert alt.purged_at is not None and alt.purge_reason == "Personendaten"

    antwort = api(user, welt.tenant, an.INHALT_LOESCHEN, {"blob": str(mittel.pk), "reason": "Versehen"})
    assert antwort.status_code == 201, antwort.content
    nochmal = api(user, welt.tenant, an.INHALT_LOESCHEN, {"blob": str(mittel.pk), "reason": "Versehen"})
    assert nochmal.status_code == 409 and nochmal.json()["detail"] == "Der Inhalt ist bereits gelöscht."


def test_voller_speicher_lehnt_uploads_ab(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    """Speicherkontingent des Mandanten (Issue #2076): Der Upload von Hand scheitert mit Meldung, sonst nichts."""
    monkeypatch.setattr("apps.common.speicher.GB", 1000)
    welt.tenant.speicher_gb = 1
    welt.tenant.save()
    welt.hochladen()
    antwort, meldungen = formular(
        welt.sachbearbeitung[0],
        welt.url("/files/upload/"),
        {"target_type": "paper", "target_id": str(welt.paper.pk), "files": _datei("gross.txt", b"x" * 1000)},
    )
    assert antwort.status_code == 302 and "passt nicht mehr in den Speicher" in str(meldungen)
    assert SessionFile.objects.filter(paper=welt.paper).count() == 1
