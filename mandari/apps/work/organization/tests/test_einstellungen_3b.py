# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einstellungen, Teil 3b (Issue #951): Mitglieder, Mitglied, Mitglied einladen, Gast
einladen, Rollen, Rolle anlegen und bearbeiten, Einladung annehmen.

Geprüft werden die Aktionen der Mitgliedsseite – Rollen, Rechte, Vereidigung, Fachgebiete, deaktivieren,
reaktivieren, entfernen, Eigentum übertragen –, die Sperren ohne Recht und die Antwortcodes je Rolle.
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any, cast

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.common.tests.factories import MembershipFactory, UserFactory
from apps.tenants.models import Role, Topic, UserInvitation
from apps.work.motions.models import DocumentFolder, FolderGuestShare, Motion, MotionShare

from .einstellungen_hilfen import codes_je_rolle, fixtures_uebernehmen, html, url, vorlagen

pytestmark = pytest.mark.django_db
fixtures_uebernehmen(globals())

SEITEN = {
    "members": "work/organization/neu/mitglieder.html",
    "member_invite": "work/organization/neu/einladen.html",
    "guest_invite": "work/organization/neu/gast_einladen.html",
    "roles": "work/organization/neu/rollen.html",
    "role_create": "work/organization/neu/rolle.html",
}


@pytest.fixture
def bestand(org: Any, admin: Any, make_member: Any) -> dict[str, Any]:
    """Alles, was die Mitgliederseiten zeigen können: Einladung, Registrierung, Gast mit Freigaben, Deaktivierte."""
    rolle = Role.objects.filter(organization=org, is_admin=False).first()
    assert rolle is not None
    mitglied = make_member(org, ["dashboard.view"], email="mitglied@example.org", first_name="Mia", last_name="Muster")
    mitglied.roles.add(rolle)
    mitglied.is_sworn_in = True
    mitglied.save(update_fields=["is_sworn_in"])
    Topic.objects.create(organization=org, name="Verkehr", color="blue")
    einladung = UserInvitation.objects.create(
        organization=org, email="neu@example.org", invited_by=admin.user, expires_at=timezone.now() + timedelta(days=7)
    )
    einladung.roles.add(rolle)
    anfrage = cast(Any, MembershipFactory)(
        user=cast(Any, UserFactory)(email="anfrage@example.org"),
        organization=org,
        is_active=False,
        registration_requested_at=timezone.now(),
    )
    weg = make_member(org, ["dashboard.view"], email="weg@example.org")
    weg.is_active = False
    weg.save(update_fields=["is_active"])
    gast = cast(Any, MembershipFactory)(
        user=cast(Any, UserFactory)(email="gast@example.org"), organization=org, is_guest=True
    )
    ordner = DocumentFolder.objects.create(organization=org, name="Haushalt", created_by=admin)
    FolderGuestShare.objects.create(
        folder=ordner, user=gast.user, level="view", allow_download=True, created_by=admin.user
    )
    antrag = Motion.objects.create(organization=org, author=admin, title="Antrag Radweg", visibility="organization")
    MotionShare.objects.create(motion=antrag, scope="user", user=gast.user, level="view", created_by=admin.user)
    return {"mitglied": mitglied, "einladung": einladung, "anfrage": anfrage, "weg": weg, "gast": gast, "rolle": rolle}


@pytest.mark.parametrize(("name", "vorlage"), SEITEN.items())
def test_seite_mit_ihrer_vorlage(org: Any, admin: Any, client_for: Any, name: str, vorlage: str, bestand: Any) -> None:
    assert vorlage in vorlagen(client_for(admin.user).get(url(name, org)))


def test_mitglieder_nennt_die_zahl(org: Any, admin: Any, client_for: Any, bestand: dict[str, Any]) -> None:
    """Kopfband und Abschnitt zählen die aktiven Mitglieder (die Liste ist sortiert, ``.count`` griff dort ins Leere)."""
    antwort = client_for(admin.user).get(url("members", org))
    anzahl = len(antwort.context["members"])
    html = antwort.content.decode()
    assert anzahl > 1 and f"{anzahl} aktive Mitglieder" in html


#: Aktionen der Mitgliedsseite für die Eigentümerin je Person: Mitglied, Gast, deaktiviertes Mitglied, sie selbst
_IMMER = {"update_sworn_in", "update_expertise"}
_RECHTE = {"update_roles", "update_permissions"}
AKTIONEN: dict[str, set[str]] = {
    "mitglied": _IMMER | _RECHTE | {"deactivate", "schedule_deletion", "remove", "transfer_ownership"},
    "gast": _IMMER | {"deactivate", "remove", "transfer_ownership"},
    "weg": _IMMER | _RECHTE | {"reactivate", "schedule_deletion", "remove"},
    "admin": _IMMER | _RECHTE,
}


@pytest.mark.parametrize("wer", AKTIONEN)
def test_aktionen_der_mitgliedsseite(org: Any, admin: Any, client_for: Any, bestand: dict[str, Any], wer: str) -> None:
    org.owner = admin.user
    org.save(update_fields=["owner"])
    ziel = admin if wer == "admin" else bestand[wer]
    client = client_for(admin.user)
    antwort = client.get(url("member_detail", org, member_id=ziel.id))
    assert "work/organization/neu/mitglied.html" in vorlagen(antwort)
    assert set(re.findall(r'name="action" value="([a-z_]+)"', html(antwort))) == AKTIONEN[wer]


def test_mitglied_nur_lesend(org: Any, leser: Any, client_for: Any, bestand: dict[str, Any]) -> None:
    seite = html(client_for(leser.user).get(url("member_detail", org, member_id=bestand["mitglied"].id)))
    assert 'value="update_roles"' not in seite
    assert 'value="remove"' not in seite
    # Ohne Bearbeitungsrecht bleiben die Rechte-Checkboxen gesperrt
    rechte = re.findall(r'<input[^>]*name="individual_permissions"[^>]*>', seite)
    assert rechte and all(" disabled" in feld for feld in rechte)


def test_rollen_bearbeiten(org: Any, admin: Any, client_for: Any) -> None:
    client = client_for(admin.user)
    for rolle in Role.objects.filter(organization=org):
        antwort = client.get(url("role_edit", org, role_id=rolle.id))
        assert "work/organization/neu/rolle.html" in vorlagen(antwort), rolle.name


def test_gast_einladen_am_limit_gesperrt(org: Any, admin: Any, client_for: Any, bestand: dict[str, Any]) -> None:
    org.guest_limit = 1
    org.save(update_fields=["guest_limit"])
    assert re.search(r"<button[^>]* disabled", html(client_for(admin.user).get(url("guest_invite", org))))


#: Antwortcodes je Rolle (einstellungen_hilfen.ROLLEN)
CODES = {
    "members": {"admin": 200, "leser": 200, "mitgliederverwaltung": 200, "mitglied": 403},
    "member_invite": {"admin": 200, "leser": 403, "mitgliederverwaltung": 200, "rollenverwaltung": 403},
    "guest_invite": {"admin": 200, "leser": 403, "mitgliederverwaltung": 200, "bearbeitung": 403},
    "roles": {"admin": 200, "leser": 403, "mitgliederverwaltung": 403, "rollenverwaltung": 200},
    "role_create": {"admin": 200, "leser": 403, "rollenverwaltung": 200},
    "member_detail": {"admin": 200, "leser": 200, "mitgliederverwaltung": 200, "mitglied": 403},
    "role_edit": {"admin": 200, "mitgliederverwaltung": 403, "rollenverwaltung": 200},
}


@pytest.mark.parametrize("name", CODES)
def test_rechte_je_rolle(org: Any, rollen: dict[str, Any], client_for: Any, bestand: dict[str, Any], name: str) -> None:
    kwargs: dict[str, Any] = {}
    if name == "member_detail":
        kwargs = {"member_id": bestand["mitglied"].id}
    elif name == "role_edit":
        kwargs = {"role_id": bestand["rolle"].id}
    codes = codes_je_rolle(client_for, rollen, url(name, org, **kwargs))
    assert {rolle: codes[rolle] for rolle in CODES[name]} == CODES[name]


def test_einladung_annehmen(org: Any, admin: Any) -> None:
    """Öffentliche Annahmeseite im Layout der Anmeldung."""
    from django.test import Client

    einladung = UserInvitation(
        organization=org,
        email="neu@example.org",
        invited_by=admin.user,
        expires_at=timezone.now() + timedelta(days=7),
        message="Willkommen in der Fraktion",
    )
    token = einladung.issue_token()
    einladung.save()
    client = Client()
    client.force_login(cast(Any, UserFactory)(email="neu@example.org"))
    pfad = reverse("work:accept_invitation", kwargs={"token": token})
    antwort = client.get(pfad)
    assert "work/organization/neu/einladung_annehmen.html" in vorlagen(antwort)
    assert "Willkommen in der Fraktion" in html(antwort)
