# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gemeinsame Fixtures und Helfer der Tests zu den Einstellungen (Issue #951, Teilpaket 3).

Die Testmodule test_einstellungen_3a/3b/3c.py übernehmen die Fixtures per Import. ``codes_je_rolle`` öffnet eine Seite
für jede Rolle aus ``ROLLEN`` und liefert die Antwortcodes.
"""

from __future__ import annotations

from typing import Any

import pytest
from django.urls import reverse

from apps.tenants.models import PartyGroup

#: Rollen für die Prüfung je Recht (neben ``admin`` und ``leser``): Einzelrechte, wie Fraktionen sie verteilen
ROLLEN: dict[str, list[str]] = {
    "bearbeitung": ["dashboard.view", "organization.view", "organization.edit", "members.view"],
    "fraktionsleitung": ["dashboard.view", "organization.view", "faction.manage", "protocols.publish", "members.view"],
    "mitgliederverwaltung": [
        "dashboard.view",
        "organization.view",
        "members.view",
        "members.view_details",
        "members.invite",
        "members.edit",
        "members.remove",
        "members.manage_roles",
        "guests.invite",
        "guests.manage",
    ],
    "rollenverwaltung": ["dashboard.view", "organization.view", "organization.manage_roles", "members.view"],
    "mitglied": ["dashboard.view", "motions.view"],
}


@pytest.fixture
def org(org: Any) -> Any:
    """Organisation mit Beschreibung, Kontakt und Partei."""
    org.description = "Fraktion im Rat"
    org.contact_email = "info@fraktion.example.org"
    org.address = "Rathausplatz 1\n12345 Stadt"
    partei = PartyGroup.objects.create(name="Musterpartei", slug="musterpartei", abbreviation="MP")
    org.party_group = partei
    org.save()
    PartyGroup.objects.create(name="Andere Partei", slug="andere-partei", abbreviation="AP")
    return org


@pytest.fixture
def admin(org: Any, make_member: Any) -> Any:
    return make_member(org, [], email="admin@example.org", is_admin=True)


@pytest.fixture
def leser(org: Any, make_member: Any) -> Any:
    """Sieht die Einstellungen, darf aber nichts ändern."""
    return make_member(org, ["dashboard.view", "organization.view", "members.view"], email="leser@example.org")


@pytest.fixture
def rollen(org: Any, admin: Any, leser: Any, make_member: Any) -> dict[str, Any]:
    """Administration, Leserin und je eine Person mit den Rechten aus ``ROLLEN``."""
    weitere = {name: make_member(org, rechte, email=f"rolle-{name}@example.org") for name, rechte in ROLLEN.items()}
    return {"admin": admin, "leser": leser, **weitere}


def url(name: str, org: Any, **kwargs: Any) -> str:
    return reverse(f"work:{name}", kwargs={"org_slug": org.slug, **kwargs})


def html(antwort: Any) -> str:
    assert antwort.status_code == 200, antwort.status_code
    return str(antwort.content.decode())


def vorlagen(antwort: Any) -> set[str]:
    return {t.name for t in antwort.templates if t.name}


def codes_je_rolle(client_for: Any, rollen: dict[str, Any], pfad: str) -> dict[str, int]:
    """Antwortcode der Seite je Rolle."""
    return {name: client_for(person.user).get(pfad).status_code for name, person in rollen.items()}


def fixtures_uebernehmen(ziel: dict[str, Any]) -> None:
    """Fixtures ``org``, ``admin``, ``leser`` und ``rollen`` in den Namensraum eines Testmoduls übernehmen."""
    ziel.update({"org": org, "admin": admin, "leser": leser, "rollen": rollen})
