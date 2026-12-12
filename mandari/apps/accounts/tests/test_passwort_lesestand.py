# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Passwortwechsel und Zurücksetzen schreiben nur das Passwort.

Das Konto einer Anfrage stammt von ihrem Beginn. Was inzwischen geschrieben wurde (ein anderer Passwortwechsel, ein
Zurücksetzen per Link, eine Sperre oder entzogene Plattformrechte), darf das Speichern nicht zurückdrehen.
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from apps.accounts.forms import SetPasswordForm
from apps.accounts.models import User
from apps.accounts.services import PasswordService

pytestmark = pytest.mark.django_db

PASSWORD = "Sicheres-Passwort-2026!"
ANDERES = "Inzwischen-Gesetzt-2027!"
NEU = "Neues-Sicheres-Passwort-2027"


def make_user(**extra: Any) -> User:
    manager = cast(Any, User.objects)
    return cast(User, manager.create_user(email="person@example.org", password=PASSWORD, **extra))


def alter_lesestand(user: User) -> User:
    """Eine zweite Instanz desselben Kontos, wie sie eine schon laufende Anfrage hält."""
    return cast(User, User.objects.get(pk=user.pk))


def test_passwortwechsel_aus_altem_lesestand_hebt_neueres_passwort_nicht_auf() -> None:
    user = make_user()
    anfrage = alter_lesestand(user)
    # Inzwischen: anderes Passwort gesetzt (Wechsel oder Zurücksetzen) und Konto gesperrt
    user.set_password(ANDERES)
    user.is_active = False
    user.save()

    ok, _meldung = PasswordService.change_password(anfrage, PASSWORD, NEU)

    assert not ok
    user.refresh_from_db()
    assert user.check_password(ANDERES)
    assert not user.check_password(PASSWORD)
    assert not user.check_password(NEU)
    assert user.is_active is False


def test_passwortwechsel_schreibt_sperre_und_plattformrechte_nicht_zurueck() -> None:
    user = make_user(is_staff=True, is_superuser=True)
    anfrage = alter_lesestand(user)
    User.objects.filter(pk=user.pk).update(is_active=False, is_staff=False, is_superuser=False)

    ok, _meldung = PasswordService.change_password(anfrage, PASSWORD, NEU)

    assert ok
    user.refresh_from_db()
    assert user.check_password(NEU)
    assert (user.is_active, user.is_staff, user.is_superuser) == (False, False, False)


def test_zuruecksetzen_per_link_hebt_sperre_nicht_auf() -> None:
    user = make_user(is_staff=True)
    anfrage = alter_lesestand(user)
    form = SetPasswordForm(anfrage, {"new_password1": NEU, "new_password2": NEU})
    assert form.is_valid(), form.errors
    User.objects.filter(pk=user.pk).update(is_active=False, is_staff=False)

    form.save()

    user.refresh_from_db()
    assert user.check_password(NEU)
    assert (user.is_active, user.is_staff) == (False, False)
