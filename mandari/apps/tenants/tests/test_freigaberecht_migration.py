# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Migration tenants/0040: Rollen mit „Alle Anträge bearbeiten“ erhalten „Anträge freigeben“.

Den Status „Freigegeben“ setzt nur noch, wer ``motions.approve`` hat. Leitungsrollen (Geschäftsführung, angepasste
Rollen mit ``motions.edit_all``) geben damit weiter frei; Rollen, die nur eigene Anträge bearbeiten, nicht.
"""

from __future__ import annotations

import importlib
from typing import Any, cast

import pytest
from django.apps import apps as django_apps

from apps.common.permissions import DEFAULT_ROLES
from apps.common.tests import factories

MIGRATION = importlib.import_module("apps.tenants.migrations.0040_freigaberecht_fuer_leitungsrollen")


def test_standardrollen_mit_edit_all_duerfen_freigeben() -> None:
    for schluessel, rolle in DEFAULT_ROLES.items():
        rechte = set(cast(list[str], rolle.get("permissions", [])))
        if "motions.edit_all" in rechte:
            assert "motions.approve" in rechte, schluessel


@pytest.mark.django_db
def test_migration_ergaenzt_freigaberecht_nur_bei_edit_all() -> None:
    org: Any = cast(Any, factories).OrganizationFactory(name="Fraktion Freigabe", slug="fraktion-freigabe")
    leitung: Any = cast(Any, factories).RoleFactory(
        organization=org, name="Eigene Leitung", permissions=["motions.edit_all"]
    )
    mitglied: Any = cast(Any, factories).RoleFactory(
        organization=org, name="Eigenes Mitglied", permissions=["motions.edit"]
    )

    MIGRATION.freigaberecht_ergaenzen(django_apps, None)

    def rechte(rolle: Any) -> set[str]:
        return set(rolle.permissions.values_list("codename", flat=True))

    assert "motions.approve" in rechte(leitung)
    assert "motions.approve" not in rechte(mitglied)

    # Wiederholbar: ein zweiter Lauf ändert nichts
    MIGRATION.freigaberecht_ergaenzen(django_apps, None)
    assert rechte(leitung) == {"motions.edit_all", "motions.approve"}
