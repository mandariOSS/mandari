# SPDX-License-Identifier: AGPL-3.0-or-later
"""Empfänger von Alarmen und Moderationshinweisen (Issue #1588, K7): eine Regel in der Plattform."""

from __future__ import annotations

from typing import Any

import pytest

from apps.accounts.models import User
from apps.common import betriebsempfaenger
from insight_core.services import question_service, source_health

pytestmark = pytest.mark.django_db


@pytest.fixture
def superuser() -> User:
    User.objects.create_user(email="ruhend@example.org", password="x", is_superuser=True, is_active=False)
    User.objects.create_user(email="nutzer@example.org", password="x")
    return User.objects.create_user(email="admin@example.org", password="x", is_superuser=True)


def test_eingestellte_empfaenger_gehen_vor(settings: Any, superuser: User) -> None:
    settings.INSIGHT_MODERATION_EMAILS = ["moderation@example.org", ""]
    settings.INSIGHT_ALERT_EMAILS = ["betrieb@example.org"]
    assert betriebsempfaenger.moderation() == ["moderation@example.org"]
    assert betriebsempfaenger.alarme() == ["betrieb@example.org"]


def test_ohne_einstellung_die_aktiven_superuser(settings: Any, superuser: User) -> None:
    settings.INSIGHT_MODERATION_EMAILS = []
    settings.INSIGHT_ALERT_EMAILS = []
    assert betriebsempfaenger.moderation() == ["admin@example.org"]
    assert betriebsempfaenger.alarme() == ["admin@example.org"], "Alarme fallen auf die Moderation zurück"


def test_alarme_fallen_auf_die_eingestellte_moderation_zurueck(settings: Any, superuser: User) -> None:
    settings.INSIGHT_MODERATION_EMAILS = ["moderation@example.org"]
    settings.INSIGHT_ALERT_EMAILS = []
    assert betriebsempfaenger.alarme() == ["moderation@example.org"]


def test_drehscheibe_fragt_die_plattform(settings: Any, superuser: User) -> None:
    settings.INSIGHT_MODERATION_EMAILS = ["moderation@example.org"]
    settings.INSIGHT_ALERT_EMAILS = []
    assert question_service.get_moderator_emails() == ["moderation@example.org"]
    assert source_health.get_alert_emails() == ["moderation@example.org"]
