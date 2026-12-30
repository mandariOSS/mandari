# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gesamtexport in Work (Issue #1795): Seite, Rechte, Protokoll und Hinweise. Inhalt und Ablage des Pakets prüft
``hub/export/tests``.
"""

from __future__ import annotations

import io
import time
import zipfile
from datetime import timedelta
from typing import Any

import pytest
from django.contrib.messages import get_messages
from django.utils import timezone

from apps.accounts.oidc import reauth
from apps.common.tests.factories import OrganizationFactory
from apps.tenants.models import Membership
from apps.work import echtzeit
from apps.work.befehle import gesamtexport as befehle
from apps.work.faction.models import FactionAuditLog
from apps.work.notifications.models import Notification
from apps.work.organization import gesamtexport
from apps.work.organization.models import Gesamtexport
from hub.export import auftrag as auftraege
from hub.export import openpgp

from .einstellungen_hilfen import codes_je_rolle, fixtures_uebernehmen, html, url

#: Fabriken ohne Typangaben
neue_organisation: Any = OrganizationFactory
pytestmark = pytest.mark.django_db
fixtures_uebernehmen(globals())
Status = Gesamtexport.Status


@pytest.fixture(autouse=True)
def _ablage(settings: Any, tmp_path: Any) -> None:
    settings.MEDIA_ROOT = str(tmp_path)


@pytest.fixture
def verpflichtet(admin: Any) -> Any:
    Membership.objects.filter(pk=admin.pk).update(is_sworn_in=True)
    admin.refresh_from_db()
    return admin


def _senden(client: Any, org: Any, **daten: str) -> list[str]:
    antwort = client.post(url("organization_full_export", org), daten)
    assert antwort.status_code == 302
    return [str(meldung) for meldung in get_messages(antwort.wsgi_request)]


def _aktionen(org: Any) -> list[str]:
    eintraege = FactionAuditLog.objects.filter(organization=org, action__startswith="full_export")
    return [eintrag.action for eintrag in eintraege.order_by("created_at")]


def test_seite_nur_fuer_die_administration(org: Any, rollen: dict[str, Any], client_for: Any) -> None:
    codes = codes_je_rolle(client_for, rollen, url("organization_full_export", org))
    assert codes.pop("admin") == 200
    assert set(codes.values()) == {403}


def test_ohne_verpflichtung_kein_export(org: Any, admin: Any, client_for: Any) -> None:
    client = client_for(admin.user)
    seite = html(client.get(url("organization_full_export", org)))
    assert "Verpflichtungserklärung" in seite
    assert 'data-testid="export-nicht-erlaubt"' in seite
    assert "Export erstellen" not in seite
    assert _senden(client, org) == [befehle.NICHT_ERLAUBT]
    assert not Gesamtexport.objects.exists()


def test_vom_anstossen_bis_zum_loeschen(org: Any, verpflichtet: Any, make_member: Any, client_for: Any) -> None:
    andere = make_member(org, [], email="zweite@example.org", is_admin=True)
    mitglied = make_member(org, ["organization.view"])
    client = client_for(verpflichtet.user)
    assert "Export erstellen" in html(client.get(url("organization_full_export", org)))
    assert "wird erstellt" in _senden(client, org)[0]
    export = Gesamtexport.objects.get()
    assert (export.requested_by, export.status, export.source) == (verpflichtet, Status.WARTET, "person")

    # Hinweis an die übrige Administration, nicht an die Person selbst und nicht an Mitglieder
    empfaenger = set(Notification.objects.values_list("recipient", flat=True))
    assert empfaenger == {andere.pk}
    assert mitglied.pk not in empfaenger

    # Solange er läuft, zeigt die Seite den Stand und kein Formular; ein zweiter wird abgelehnt
    seite = html(client.get(url("organization_full_export", org)))
    assert f'data-echtzeit="{echtzeit.gesamtexport(org.pk)}"' in seite
    assert "Export erstellen" not in seite
    assert "läuft schon" in _senden(client, org)[0]
    teil = html(client.get(url("organization_full_export", org) + "?teil=stand"))
    assert teil.strip().startswith('<div id="gesamtexport"')

    assert auftraege.erzeugen(export)
    seite = html(client.get(url("organization_full_export", org)))
    ziel = url("organization_full_export_download", org, export_id=export.pk)
    assert ziel in seite
    assert export.sha256 in seite
    assert 'data-echtzeit="gesamtexport.' not in seite
    antwort = client.get(ziel)
    assert antwort.status_code == 200
    with zipfile.ZipFile(io.BytesIO(b"".join(antwort.streaming_content))) as archiv:
        assert any(name.endswith("/mandari-export.json") for name in archiv.namelist())

    assert _senden(client, org, aktion="loeschen", export=str(export.pk)) == ["Das Paket ist gelöscht."]
    export.refresh_from_db()
    assert export.status == Status.GELOESCHT
    assert client.get(ziel).status_code == 404
    # Der Nachweis bleibt sichtbar
    assert "Paket gelöscht" in html(client.get(url("organization_full_export", org)))
    assert _aktionen(org) == ["full_export", "full_export_download", "full_export_delete"]


@pytest.fixture
def fertig(org: Any, verpflichtet: Any) -> Gesamtexport:
    export = auftraege.anlegen(Gesamtexport, org, requested_by=verpflichtet, requested_by_name="Ada Lovelace")
    assert isinstance(export, Gesamtexport)
    auftraege.erzeugen(export)
    return export


def test_herunterladen_nur_mit_frischer_bestaetigung(
    org: Any, verpflichtet: Any, fertig: Gesamtexport, client_for: Any
) -> None:
    client = client_for(verpflichtet.user)
    sitzung = client.session
    sitzung[reauth.LOGIN_TIME_KEY] = int(time.time()) - 3600
    sitzung.save()
    antwort = client.get(url("organization_full_export_download", org, export_id=fertig.pk))
    assert antwort.status_code == 302
    assert antwort.url.startswith("/accounts/bestaetigen/")
    fertig.refresh_from_db()
    assert fertig.downloads == 0


def test_herunterladen_sonst_niemand(
    org: Any, admin: Any, fertig: Gesamtexport, make_member: Any, client_for: Any
) -> None:
    pfad = url("organization_full_export_download", org, export_id=fertig.pk)
    unverpflichtet = make_member(org, [], email="neu@example.org", is_admin=True)
    assert client_for(unverpflichtet.user).get(pfad).status_code == 404
    assert client_for(make_member(org, ["organization.view"]).user).get(pfad).status_code == 403
    # Eine andere Organisation kommt mit der Kennung nicht heran
    fremd = neue_organisation()
    person = make_member(fremd, [], email="fremd@example.org", is_admin=True)
    Membership.objects.filter(pk=person.pk).update(is_sworn_in=True)
    fremder_pfad = url("organization_full_export_download", fremd, export_id=fertig.pk)
    assert client_for(person.user).get(fremder_pfad).status_code == 404
    # Abgelaufen: auch bevor der Zeitplan das Paket löscht
    Gesamtexport.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    assert client_for(admin.user).get(pfad).status_code == 404


def test_ueber_das_kundenkonto_angestossen_ist_sichtbar(org: Any, admin: Any, client_for: Any) -> None:
    auftraege.anlegen(Gesamtexport, org, source=Gesamtexport.Anlass.KUNDENKONTO, requested_by_name="KD-1001")
    assert "KD-1001 (Kundenkonto)" in html(client_for(admin.user).get(url("organization_full_export", org)))
    # Hier bekommen alle Administrator:innen den Hinweis
    hinweis = Notification.objects.get()
    assert hinweis.recipient == admin
    assert "KD-1001 (Kundenkonto)" in hinweis.message


def test_unbrauchbarer_schluessel(org: Any, verpflichtet: Any, client_for: Any) -> None:
    if not openpgp.verfuegbar():
        pytest.skip("GnuPG ist nicht installiert")
    assert "kein öffentlicher OpenPGP-Schlüssel" in _senden(client_for(verpflichtet.user), org, openpgp_key="Hallo")[0]
    assert not Gesamtexport.objects.exists()


def test_liste_ist_begrenzt(org: Any) -> None:
    for _ in range(gesamtexport.ANZEIGEN + 2):
        Gesamtexport.objects.create(organization=org, status=Status.GELOESCHT)
    assert len(gesamtexport.exporte(org)) == gesamtexport.ANZEIGEN
