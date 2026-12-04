# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mitgelieferte Rollen für Verwaltungen (Issue #775): Sitzungsdienst, Dezernat, Büro der Verwaltungsleitung,
Amtsleitung und Kämmerei neben den bisherigen Standardrollen – ohne Administrator-Vollmacht, ohne Kontrollrechte und
ohne Verwaltung von Konten oder Einstellungen (Funktionstrennung, #221).
"""

from __future__ import annotations

import pytest

from apps.session.models import SessionRole, SessionTenant
from apps.session.permissions import role_flags
from apps.session.rechte import katalog

pytestmark = pytest.mark.django_db

ERWARTET = {
    "session_office": {
        "view_meetings",
        "create_meetings",
        "edit_meetings",
        "delete_meetings",
        "view_non_public_meetings",
        "view_papers",
        "view_non_public_papers",
        "view_applications",
        "process_applications",
        "view_protocols",
        "create_protocols",
        "edit_protocols",
        "manage_attendance",
        "conduct_meetings",
        "manage_organizations",
    },
    "division": {"view_meetings", "view_non_public_meetings", "view_papers", "view_non_public_papers"},
    "executive_office": {"view_non_public_papers", "approve_papers", "process_applications"},
    "dept_head": {"create_papers", "edit_papers", "approve_papers", "view_non_public_papers"},
    "treasury": {"manage_allowances", "view_meetings", "view_papers"},
}
#: Rechte, die keine mitgelieferte Rolle der Verwaltung hat
NIE = {"manage_users", "manage_settings", "manage_devices", "access_api", "view_audit_log", "export_audit_log"}


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Samtgemeinde Rollen", slug="sg-rollen")


def test_neue_mandanten_erhalten_die_rollen(tenant: SessionTenant) -> None:
    rollen = SessionRole.create_default_roles(tenant)
    for schluessel, rechte in ERWARTET.items():
        rolle = rollen[schluessel]
        flags = role_flags(rolle)
        assert rechte <= flags, schluessel
        assert not flags & NIE, schluessel
        assert not rolle.is_admin and rolle.is_system_role
        # Im Rechtekatalog: nur Rechte, die auch die Administrator-Vollmacht kennt
        assert katalog.rechte_der_rolle(rolle) <= katalog.ADMIN_RECHTE, schluessel
    # Kämmerei sieht kein Nichtöffentliches; das Dezernat bearbeitet keine Vorlagen
    assert not role_flags(rollen["treasury"]) & {"view_non_public_meetings", "view_non_public_papers"}
    assert "edit_papers" not in role_flags(rollen["division"])
    assert len({rolle.name for rolle in rollen.values()}) == len(rollen)


def test_bestandsmandanten_werden_ergaenzt_ohne_vorhandene_zu_aendern(tenant: SessionTenant) -> None:
    for werte in {**SessionRole.BASE_ROLES, **SessionRole.CONTROL_ROLES}.values():
        SessionRole.objects.create(tenant=tenant, is_system_role=True, **werte)
    # Der Name ist verschlüsselt (#1695): in Python vergleichen statt in der Datenbank
    (sachbearbeiter,) = [r for r in SessionRole.objects.filter(tenant=tenant) if r.name == "Sachbearbeiter"]
    sachbearbeiter.can_manage_allowances = True
    sachbearbeiter.save()

    neu = SessionRole.ensure_default_roles(tenant)

    assert {rolle.name for rolle in neu.values()} == {werte["name"] for werte in SessionRole.VERWALTUNG_ROLES.values()}
    sachbearbeiter.refresh_from_db()
    assert sachbearbeiter.can_manage_allowances
    assert not SessionRole.ensure_default_roles(tenant)


def test_befehl_ergaenzt_bestandsmandanten(tenant: SessionTenant) -> None:
    from io import StringIO

    from django.core.management import call_command

    SessionRole.objects.create(tenant=tenant, is_system_role=True, **SessionRole.BASE_ROLES["admin"])
    ausgabe = StringIO()
    call_command("session_standardrollen", "--alle", "--dry-run", stdout=ausgabe)
    assert "fehlt" in ausgabe.getvalue() and "Kämmerei" in ausgabe.getvalue()
    assert SessionRole.objects.filter(tenant=tenant).count() == 1
    call_command("session_standardrollen", "--mandant", tenant.slug, stdout=StringIO())
    assert SessionRole.objects.filter(tenant=tenant).count() == len(SessionRole.default_role_definitions())
    ausgabe = StringIO()
    call_command("session_standardrollen", "--mandant", tenant.slug, stdout=ausgabe)
    assert "vollständig" in ausgabe.getvalue()
