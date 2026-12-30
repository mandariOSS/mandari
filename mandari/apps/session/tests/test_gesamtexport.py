# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gesamtexport in Session (Issue #1795): Seite, Rechte, Prüfprotokoll nur mit eigenem Recht, Protokoll und E-Mail an die
übrige Administration. Inhalt und Ablage des Pakets prüft ``hub/export/tests``.
"""

from __future__ import annotations

import io
import zipfile
from typing import Any

import pytest
from django.contrib.messages import get_messages
from django.core import mail
from django.urls import reverse

from apps.session.befehle import gesamtexport as befehle
from apps.session.models import SessionAuditLog, SessionGesamtexport, SessionTenant, SessionUser
from apps.session.tests._befehle import mit_token
from apps.session.tests.test_befehle_benutzer import _client, konto
from hub.export import auftrag as auftraege

pytestmark = pytest.mark.django_db
Status = SessionGesamtexport.Status


@pytest.fixture(autouse=True)
def _ablage(settings: Any, tmp_path: Any) -> None:
    settings.MEDIA_ROOT = str(tmp_path)


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


@pytest.fixture
def leitung(tenant: SessionTenant) -> SessionUser:
    """Administration ohne Kontrollrechte (Vorgabe: Funktionstrennung)."""
    return konto(tenant, "leitung@example.org", is_admin=True)


def _pfad(tenant: SessionTenant, export: Any = None) -> str:
    if export is None:
        return reverse("session:full_export", kwargs={"tenant_slug": tenant.slug})
    return reverse("session:full_export_download", kwargs={"tenant_slug": tenant.slug, "export_id": export.pk})


def _senden(person: SessionUser, tenant: SessionTenant, **daten: str) -> list[str]:
    antwort = _client(person).post(_pfad(tenant), daten)
    assert antwort.status_code == 302, antwort.status_code
    return [str(meldung) for meldung in get_messages(antwort.wsgi_request)]


def _seite(person: SessionUser, tenant: SessionTenant) -> str:
    antwort = _client(person).get(_pfad(tenant))
    assert antwort.status_code == 200, antwort.status_code
    return str(antwort.content.decode())


def _namen(antwort: Any) -> set[str]:
    with zipfile.ZipFile(io.BytesIO(b"".join(antwort.streaming_content))) as archiv:
        return {name.split("/", 1)[1] for name in archiv.namelist()}


def test_wer_ihn_anstossen_darf(tenant: SessionTenant, leitung: SessionUser) -> None:
    sachbearbeitung = konto(tenant, can_view_meetings=True)
    assert _client(sachbearbeitung).get(_pfad(tenant)).status_code == 403
    # Einstellungen verwalten genügt nicht: Die Person sieht, was fehlt
    einstellungen = konto(tenant, can_manage_settings=True)
    seite = _seite(einstellungen, tenant)
    assert "Zugang zu allen nichtöffentlichen" in seite
    assert "Export erstellen" not in seite
    assert _senden(einstellungen, tenant) == [befehle.NICHT_ERLAUBT]
    assert not SessionGesamtexport.objects.exists()
    assert "Export erstellen" in _seite(leitung, tenant)


def test_nie_mit_access_token(tenant: SessionTenant, leitung: SessionUser) -> None:
    antwort, _app = mit_token(leitung, tenant, befehle.ANSTOSSEN, {})
    assert antwort.status_code == 403
    assert not SessionGesamtexport.objects.exists()


def test_ohne_kontrollrecht_ohne_pruefprotokoll(tenant: SessionTenant, leitung: SessionUser) -> None:
    andere = konto(tenant, "zweite@example.org", is_admin=True)
    konto(tenant, "sachbearbeitung@example.org", can_view_meetings=True)
    assert 'data-testid="export-ohne-pruefprotokoll"' in _seite(leitung, tenant)
    assert "wird erstellt" in _senden(leitung, tenant)[0]
    export = SessionGesamtexport.objects.get()
    assert not export.includes_audit_log
    # E-Mail an die übrige Administration
    assert [nachricht.to for nachricht in mail.outbox] == [[andere.user.email]]
    assert _pfad(tenant) in str(mail.outbox[0].body)

    auftraege.erzeugen(export)
    assert "ohne Prüfprotokoll" in _seite(leitung, tenant)
    antwort = _client(leitung).get(_pfad(tenant, export))
    assert antwort.status_code == 200
    namen = _namen(antwort)
    assert "data/session/SessionTenant.json" in namen or any(name.startswith("data/session/") for name in namen)
    assert "data/session/SessionAuditLog.json" not in namen
    _senden(leitung, tenant, aktion="loeschen", export=str(export.pk))
    export.refresh_from_db()
    assert export.status == Status.GELOESCHT
    aktionen = SessionAuditLog.objects.filter(tenant=tenant, action__startswith="full_export").order_by("created_at")
    assert [eintrag.action for eintrag in aktionen] == ["full_export", "full_export_download", "full_export_delete"]


def test_mit_kontrollrecht_vollstaendig(tenant: SessionTenant, leitung: SessionUser) -> None:
    beides = konto(tenant, "beides@example.org", is_admin=True, can_export_audit_log=True)
    assert 'data-testid="export-ohne-pruefprotokoll"' not in _seite(beides, tenant)
    _senden(beides, tenant)
    export = SessionGesamtexport.objects.get()
    assert export.includes_audit_log
    auftraege.erzeugen(export)
    # Wer das Prüfprotokoll nicht exportieren darf, bekommt auch dieses Paket nicht
    assert _pfad(tenant, export) not in _seite(leitung, tenant)
    assert _client(leitung).get(_pfad(tenant, export)).status_code == 404
    antwort = _client(beides).get(_pfad(tenant, export))
    assert "data/session/SessionAuditLog.json" in _namen(antwort)


def test_fremder_mandant(tenant: SessionTenant, leitung: SessionUser) -> None:
    fremd = SessionTenant.objects.create(name="Stadt Fremdstadt", slug="fremdstadt")
    export: Any = auftraege.anlegen(SessionGesamtexport, tenant, includes_audit_log=False)
    auftraege.erzeugen(export)
    person = konto(fremd, is_admin=True)
    assert _client(person).get(_pfad(fremd, export)).status_code == 404
    assert "nicht bekannt" in _senden(person, fremd, aktion="loeschen", export=str(export.pk))[0]
    export.refresh_from_db()
    assert export.abrufbar
