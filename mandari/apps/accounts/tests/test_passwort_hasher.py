# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Passwort-Speicherung mit Argon2id (#1885): Verfahren und Parameter in der Produktion, Prüfung und Umstellung alter
Hashes bei der Anmeldung.

Die Testeinstellungen nehmen schnelle MD5-Hashes. Diese Tests setzen deshalb die Liste aus ``mandari.settings``
ausdrücklich.
"""

from __future__ import annotations

import importlib
from typing import Any, cast

import pytest
from argon2 import PasswordHasher
from django.contrib.auth import authenticate
from django.contrib.auth.hashers import check_password, identify_hasher, make_password
from django.test import override_settings

from apps.accounts.hashers import MandariArgon2PasswordHasher
from apps.accounts.models import User

PASSWORT = "Ein-langes-Testpasswort-2026!"
OWASP_PRAEFIX = "argon2$argon2id$v=19$m=19456,t=2,p=1$"

PRODUKTION_HASHER: list[str] = list(importlib.import_module("mandari.settings").PASSWORD_HASHERS)


def _nutzer(email: str, passwort_hash: str) -> User:
    user = cast(User, User.objects.create_user(email=email, password=None))  # type: ignore[no-untyped-call]
    user.password = passwort_hash
    user.save(update_fields=["password"])
    return user


def test_produktion_nutzt_argon2id_als_erstes_verfahren() -> None:
    assert PRODUKTION_HASHER[0] == "apps.accounts.hashers.MandariArgon2PasswordHasher"
    # Djangos eigener Argon2-Hasher hat denselben Algorithmusnamen und würde unseren beim Prüfen verdrängen.
    assert "django.contrib.auth.hashers.Argon2PasswordHasher" not in PRODUKTION_HASHER
    # Alte PBKDF2-Hashes müssen weiter prüfbar sein, sonst kämen Bestandskonten nicht mehr hinein.
    assert "django.contrib.auth.hashers.PBKDF2PasswordHasher" in PRODUKTION_HASHER


def test_owasp_parameter() -> None:
    hasher = MandariArgon2PasswordHasher()
    assert (hasher.time_cost, hasher.memory_cost, hasher.parallelism) == (2, 19456, 1)


@override_settings(PASSWORD_HASHERS=PRODUKTION_HASHER)
def test_neuer_hash_ist_argon2id_mit_owasp_parametern() -> None:
    encoded = make_password(PASSWORT)
    assert encoded.startswith(OWASP_PRAEFIX)
    assert check_password(PASSWORT, encoded)
    assert not check_password(PASSWORT + "x", encoded)


@pytest.mark.django_db
@override_settings(PASSWORD_HASHERS=PRODUKTION_HASHER)
def test_pbkdf2_hash_wird_bei_der_anmeldung_umgestellt() -> None:
    alt = make_password(PASSWORT, hasher="pbkdf2_sha256")
    user = _nutzer("pbkdf2@example.org", alt)

    angemeldet = cast(Any, authenticate(email="pbkdf2@example.org", password=PASSWORT))

    assert angemeldet is not None and angemeldet.pk == user.pk
    user.refresh_from_db()
    assert user.password.startswith(OWASP_PRAEFIX)
    assert user.check_password(PASSWORT)


@pytest.mark.django_db
@override_settings(PASSWORD_HASHERS=PRODUKTION_HASHER)
def test_falsches_passwort_stellt_nicht_um() -> None:
    alt = make_password(PASSWORT, hasher="pbkdf2_sha256")
    user = _nutzer("falsch@example.org", alt)

    assert authenticate(email="falsch@example.org", password=PASSWORT + "x") is None

    user.refresh_from_db()
    assert user.password == alt


@pytest.mark.django_db
@override_settings(PASSWORD_HASHERS=PRODUKTION_HASHER)
def test_argon2_mit_django_vorgabe_wird_auf_owasp_parameter_umgestellt() -> None:
    # Ein Hash mit Djangos Vorgabe (100 MiB, acht Fäden) hat denselben Algorithmus, aber andere Parameter.
    vorgabe_hash = "argon2" + PasswordHasher(time_cost=2, memory_cost=102400, parallelism=8).hash(PASSWORT)
    assert identify_hasher(vorgabe_hash).algorithm == "argon2"
    user = _nutzer("vorgabe@example.org", vorgabe_hash)

    assert user.check_password(PASSWORT)

    user.refresh_from_db()
    assert user.password.startswith(OWASP_PRAEFIX)
