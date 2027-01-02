# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Migration tenants/0041: Rechte für die Website der Organisation (Issue #1961).

Administration bekommt alle vier Rechte, die Standardrolle „Fraktionspersonal“ ansehen, bearbeiten und veröffentlichen,
aber nicht die Verbindung (``website.manage``). Andere Rollen bleiben, wie sie sind.
"""

from __future__ import annotations

import importlib
from typing import Any, cast

import pytest
from django.apps import apps as django_apps

from apps.common.permissions import DEFAULT_ROLES
from apps.common.tests import factories
from apps.tenants.models import Role

MIGRATION = importlib.import_module("apps.tenants.migrations.0041_rechte_website")
ALLE = {"website.view", "website.edit", "website.publish", "website.manage"}


def _rechte(rolle: Any) -> set[str]:
    return set(rolle.permissions.values_list("codename", flat=True))


def test_standardrollen() -> None:
    personal = set(cast(list[str], DEFAULT_ROLES["faction_staff"].get("permissions", [])))
    assert {"website.view", "website.edit", "website.publish"} <= personal
    assert "website.manage" not in personal


@pytest.mark.django_db
def test_migration_vergibt_rechte() -> None:
    org: Any = cast(Any, factories).OrganizationFactory(name="Fraktion Website", slug="fraktion-website")
    admin: Any = cast(Any, factories).RoleFactory(organization=org, name="Eigene Administration", is_admin=True)
    leitung: Any = cast(Any, factories).RoleFactory(
        organization=org, name="Eigene Leitung", permissions=["organization.admin"]
    )
    mitglied: Any = cast(Any, factories).RoleFactory(
        organization=org, name="Eigenes Mitglied", permissions=["motions.view"]
    )
    # Der Name ist verschlüsselt: die Standardrolle beim Lesen suchen
    personal = next(
        r for r in Role.objects.filter(organization=org, is_system_role=True) if str(r.name) == "Fraktionspersonal"
    )
    # Stand vor der Migration: keine Website-Rechte
    personal.permissions.remove(*personal.permissions.filter(codename__startswith="website."))

    MIGRATION.rechte_vergeben(django_apps, None)

    assert _rechte(admin) >= ALLE
    assert _rechte(leitung) >= ALLE
    assert {"website.view", "website.edit", "website.publish"} <= _rechte(personal)
    assert "website.manage" not in _rechte(personal)
    assert not _rechte(mitglied) & ALLE

    # Wiederholbar: ein zweiter Lauf ändert nichts
    vorher = _rechte(personal)
    MIGRATION.rechte_vergeben(django_apps, None)
    assert _rechte(personal) == vorher
