# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mitgliederliste: Offene Einladungen und Registrierungen sehen nur Mitglieder mit „Mitglieder einladen“.

Beide nennen die Adresse von Personen, die noch nicht Mitglied sind. Bearbeiten (erneut senden, zurückziehen,
freischalten, ablehnen) verlangt ``members.invite``; dasselbe Recht gilt jetzt fürs Lesen. Die Liste selbst bleibt
mit ``members.view`` offen.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, cast

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.common.tests.factories import MembershipFactory, UserFactory
from apps.tenants.models import UserInvitation

pytestmark = pytest.mark.django_db

EINGELADEN = "eingeladen@example.org"
ANGEFRAGT = "angefragt@example.org"


@pytest.fixture
def offen(org: Any, make_member: Any) -> None:
    admin = make_member(org, ["members.view", "members.invite"], email="einladend@example.org")
    UserInvitation.objects.create(
        organization=org, email=EINGELADEN, invited_by=admin.user, expires_at=timezone.now() + timedelta(days=7)
    )
    cast(Any, MembershipFactory)(
        user=cast(Any, UserFactory)(email=ANGEFRAGT),
        organization=org,
        is_active=False,
        registration_requested_at=timezone.now(),
    )


@pytest.mark.parametrize("neues_design", [False, True])
def test_offene_einladungen_nur_mit_einladerecht(
    org: Any, make_member: Any, client_for: Any, offen: None, neues_design: bool
) -> None:
    org.work_new_design = neues_design
    org.save(update_fields=["work_new_design"])
    leser = make_member(org, ["members.view"], email="leser@example.org")
    einladend = make_member(org, ["members.view", "members.invite"], email="verwaltung@example.org")
    url = reverse("work:members", kwargs={"org_slug": org.slug})

    ohne = client_for(leser.user).get(url)
    mit = client_for(einladend.user).get(url)

    assert ohne.status_code == 200 and mit.status_code == 200
    assert EINGELADEN not in ohne.content.decode() and ANGEFRAGT not in ohne.content.decode()
    assert EINGELADEN in mit.content.decode() and ANGEFRAGT in mit.content.decode()
