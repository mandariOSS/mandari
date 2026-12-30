# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Work lädt Organisation, Mitgliedschaft, Rollen und Rechte je Seitenaufruf einmal.

Die ``OrganizationMiddleware`` liest sie aus der Adresse, ``OrganizationMixin`` übernimmt sie. Ohne die Middleware
(``RequestFactory``) fragt die Ansicht selbst ab, und eine Mitgliedschaft einer anderen Organisation oder Person
übernimmt sie nie.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test import Client, RequestFactory
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.common.mixins import OrganizationMixin
from apps.tenants.models import Membership

pytestmark = pytest.mark.django_db


def _kontext(request: Any, slug: str) -> Any:
    ansicht: Any = OrganizationMixin()
    ansicht.setup_organization_context(request, org_slug=slug)
    return ansicht


def test_seite_laedt_organisation_und_rechte_einmal(
    org: Any, make_member: Any, client_for: Callable[[Any], Client]
) -> None:
    client = client_for(make_member(org, ["dashboard.view"], email="einmal@example.org").user)
    adresse = reverse("work:dashboard", kwargs={"org_slug": org.slug})
    # Die Leerlauf-Grenze liest die Rechte alle fünf Minuten selbst (apps.accounts.leerlauf), hier vorweg
    client.get(reverse("accounts:aktiv"))
    with CaptureQueriesContext(connection) as abfragen:
        assert client.get(adresse).status_code == 200

    sql = [abfrage["sql"] for abfrage in abfragen]
    assert len([s for s in sql if 'FROM "tenants_organization"' in s and '"slug" =' in s]) == 1
    assert len([s for s in sql if '"tenants_role_permissions"."role_id" IN' in s]) == 1


def test_ohne_middleware_fragt_die_ansicht_selbst(org: Any, make_member: Any) -> None:
    mitglied = make_member(org, ["dashboard.view"], email="ohne@example.org")
    request: Any = RequestFactory().get("/")
    request.user = mitglied.user

    ansicht = _kontext(request, org.slug)

    assert ansicht.membership == mitglied
    assert ansicht.organization == org


def test_fremde_mitgliedschaft_wird_nicht_uebernommen(org: Any, make_member: Any) -> None:
    """Liegt am Aufruf die Mitgliedschaft einer anderen Person, zählt sie nicht."""
    mitglied = make_member(org, ["dashboard.view"], email="eine@example.org")
    andere = make_member(org, ["dashboard.view"], email="andere@example.org")
    request: Any = RequestFactory().get("/")
    request.user = andere.user
    request.organization, request.membership = org, mitglied

    assert _kontext(request, org.slug).membership == andere

    Membership.objects.filter(pk=andere.pk).delete()
    request.membership = mitglied
    with pytest.raises(PermissionDenied):
        _kontext(request, org.slug)
