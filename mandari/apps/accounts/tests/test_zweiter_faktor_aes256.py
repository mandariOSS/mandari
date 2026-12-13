# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Geheimnisse des zweiten Faktors mit AES-256-GCM (Issue #1924): Gelesen werden immer beide Formate, geschrieben wird
das neue nur mit ``TWO_FACTOR_AES256``. So bleibt der Rückschritt auf die Vorversion möglich, bis der Betrieb den
Schalter setzt.
"""

from __future__ import annotations

import base64
import json
import secrets
from typing import Any, cast

import pytest
from django.conf import settings as einstellungen
from django.core.cache import cache
from django.test import override_settings

from apps.accounts.models import TwoFactorDevice, User
from apps.accounts.services import TwoFactorService
from apps.accounts.tests.test_login_2fa import BACKUP_CODES, current_code, enable_2fa, make_user
from apps.common.encryption import FERNET_PREFIX, TWO_FACTOR_PREFIX, aes_seal, decode_master_key, two_factor_key

pytestmark = pytest.mark.django_db

FERNET = FERNET_PREFIX
AN = override_settings(TWO_FACTOR_AES256=True)


def _roh(user: User) -> tuple[bytes, bytes]:
    geraet = TwoFactorDevice.objects.get(user=user)
    return bytes(cast(Any, geraet.secret_encrypted)), bytes(cast(Any, geraet.backup_codes_encrypted))


def test_schalter_ist_standardmaessig_aus_und_schreibt_das_bisherige_format(settings: Any) -> None:
    assert settings.TWO_FACTOR_AES256 is False
    user = make_user()
    enable_2fa(user)

    assert all(wert.startswith(FERNET) for wert in _roh(user))


def test_mit_schalter_schreibt_die_einrichtung_aes256() -> None:
    user = make_user()
    with AN:
        secret = enable_2fa(user)
        geheim, codes = _roh(user)

        assert geheim.startswith(TWO_FACTOR_PREFIX) and codes.startswith(TWO_FACTOR_PREFIX)
        assert secret.encode() not in geheim
        assert TwoFactorService().verify_2fa(user, current_code(secret))


def test_ohne_schalter_bleibt_aes256_lesbar() -> None:
    """Schalter gesetzt und wieder genommen: Was schon im neuen Format steht, gilt weiter; der Einsatz ändert es nicht."""
    user = make_user()
    with AN:
        secret = enable_2fa(user)
    vorher = _roh(user)

    assert TwoFactorService().verify_2fa(user, current_code(secret))
    assert _roh(user) == vorher


def test_einsatz_stellt_mit_schalter_auf_aes256_um() -> None:
    user = make_user()
    secret = enable_2fa(user)
    assert all(wert.startswith(FERNET) for wert in _roh(user))

    with AN:
        dienst = TwoFactorService()
        assert dienst.verify_2fa(user, current_code(secret))
        geheim, codes = _roh(user)
        assert geheim.startswith(TWO_FACTOR_PREFIX) and codes.startswith(TWO_FACTOR_PREFIX)
        assert json.loads(dienst._decrypt(codes)) == BACKUP_CODES
        cache.clear()
        assert dienst.verify_2fa(user, BACKUP_CODES[0]), "Backup-Codes gelten nach der Umstellung weiter"
        assert dienst.verify_2fa(user, current_code(secret))


def test_ohne_schalter_stellt_der_einsatz_nichts_um() -> None:
    user = make_user()
    secret = enable_2fa(user)
    vorher = _roh(user)

    assert TwoFactorService().verify_2fa(user, current_code(secret))

    assert _roh(user) == vorher


def test_wert_gilt_nur_als_geheimnis_des_zweiten_faktors() -> None:
    """Die zusätzlichen authentifizierten Daten werden geprüft: Ohne sie versiegelt, öffnet sich der Wert nicht."""
    schluessel = two_factor_key(decode_master_key(einstellungen.ENCRYPTION_MASTER_KEY))
    fremd = TWO_FACTOR_PREFIX + aes_seal(schluessel, b"JBSWY3DPEHPK3PXP")

    assert TwoFactorService()._decrypt(fremd) == ""


def test_schluessel_haengt_am_hauptschluessel() -> None:
    user = make_user()
    with AN:
        secret = enable_2fa(user)
        anderer = base64.b64encode(secrets.token_bytes(32)).decode()
        with override_settings(ENCRYPTION_MASTER_KEY=anderer, ENCRYPTION_MASTER_KEY_PREVIOUS=""):
            assert not TwoFactorService().verify_2fa(user, current_code(secret))
        mit_vorherigem = override_settings(
            ENCRYPTION_MASTER_KEY=anderer, ENCRYPTION_MASTER_KEY_PREVIOUS=einstellungen.ENCRYPTION_MASTER_KEY
        )
        with mit_vorherigem:
            assert TwoFactorService().verify_2fa(user, current_code(secret)), "im Übergang mit dem vorherigen lesbar"


# Feste Werte und feste Namen: Zufall in der Parametrisierung gibt jedem xdist-Arbeiter eine andere Testliste.
@pytest.mark.parametrize(
    "kaputt",
    [TWO_FACTOR_PREFIX + bytes(range(48)), FERNET_PREFIX + b"A" * 120],
    ids=["aes256", "fernet"],
)
def test_unlesbarer_wert_wird_beim_einsatz_nicht_ueberschrieben(kaputt: bytes) -> None:
    """Beide Formate: Was kein Schlüssel öffnet, gilt nicht als Klartext-Altbestand und bleibt stehen."""
    user = make_user()
    secret = enable_2fa(user)
    TwoFactorDevice.objects.filter(user=user).update(backup_codes_encrypted=kaputt)
    user = User.objects.get(pk=user.pk)  # ohne das gemerkte Gerät von eben

    with AN:
        assert TwoFactorService().verify_2fa(user, current_code(secret))
        assert _roh(user)[0].startswith(TWO_FACTOR_PREFIX), "das lesbare Geheimnis ist umgestellt"

    assert _roh(user)[1] == kaputt


def test_unlesbares_geheimnis_gilt_nie() -> None:
    """Ein Fernet-Token unter einem fremden Schlüssel ist kein Geheimnis: Der Dienst liest es als leer."""
    user = make_user()
    enable_2fa(user)
    fremd = base64.b64encode(secrets.token_bytes(32)).decode()

    with override_settings(ENCRYPTION_MASTER_KEY=fremd, ENCRYPTION_MASTER_KEY_PREVIOUS=""):
        dienst = TwoFactorService()
        assert dienst._decrypt(_roh(user)[0]) == ""
        assert not dienst.verify_2fa(User.objects.get(pk=user.pk), "000000")


def test_umstellung_ueberschreibt_keine_inzwischen_geaenderten_backup_codes() -> None:
    """Der Einsatz ersetzt nur den Wert, den er gelesen hat: Neue Backup-Codes aus einer anderen Anfrage bleiben."""
    user = make_user()
    secret = enable_2fa(user)
    with AN:
        dienst = TwoFactorService()
        geraet = TwoFactorDevice.objects.get(user=user)  # Stand der Anfrage, die gleich den Code prüft
        neue = TwoFactorService().regenerate_backup_codes(User.objects.get(pk=user.pk))
        inzwischen = _roh(user)[1]

        dienst._reencrypt_legacy(geraet)

        assert _roh(user)[1] == inzwischen
        assert json.loads(dienst._decrypt(inzwischen)) == neue
        assert _roh(user)[0].startswith(TWO_FACTOR_PREFIX)
        assert dienst.verify_2fa(User.objects.get(pk=user.pk), current_code(secret))
