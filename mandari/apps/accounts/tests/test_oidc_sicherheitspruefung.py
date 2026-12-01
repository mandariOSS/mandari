# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Befunde der Sicherheitsprüfung des OpenID-Connect-Anbieters vor dem Einschalten in Produktion (Issue #1206).

- Refresh: Eine offene Pflicht des Kontos (etwa eine neue Zwei-Faktor-Pflicht der Organisation) beendet die Kette wie
  die Anmeldung im Browser; jede Kette endet spätestens ``catalog.REFRESH_MAX_CHAIN_AGE`` nach der Anmeldung.
- ``work:schreiben`` ist geschützt wie ``sitzung:schreiben`` (zweiter Faktor, höchstens sieben Tage).
- Die Introspektion nennt nur Scopes, die das Token jetzt noch trägt: ohne zweiten Faktor keine geschützten.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.oidc import catalog
from apps.accounts.oidc.models import OAuthApplication, OAuthRefreshToken
from apps.accounts.tests import oidc_hilfen as h
from apps.accounts.tests.test_login_2fa import enable_2fa, make_user

pytestmark = pytest.mark.django_db

NOE = catalog.RATSDATEN_NICHTOEFFENTLICH


@pytest.fixture(autouse=True)
def anbieter() -> Iterator[None]:
    cache.clear()
    with h.eingeschaltet(OIDC_TOKEN_RATE_LIMIT=0):
        yield
    cache.clear()


@pytest.fixture
def person() -> User:
    user = make_user("rat@example.org")
    enable_2fa(user)
    return user


def _tokens(person: User, app: OAuthApplication, secret: str, scope: str) -> dict[str, Any]:
    client = Client()
    client.force_login(person)
    h.zweiter_faktor(client)
    verifier, challenge = h.pkce()
    code = h.code_holen(client, app, challenge, scope=scope)
    return h.tokens_holen(client, app, secret, code, verifier)


def _refresh(app: OAuthApplication, secret: str, refresh_token: str) -> Any:
    return Client().post(
        "/oauth/token/", {"grant_type": "refresh_token", "refresh_token": refresh_token}, **h.basic(app, secret)
    )


def _anmeldung_vor(refresh_token: str, tage: float) -> None:
    from apps.accounts.oidc.access import checksum

    OAuthRefreshToken.objects.filter(token_checksum=checksum(refresh_token)).update(
        auth_time=timezone.now() - timedelta(days=tage)
    )


class TestRefresh:
    def test_kette_endet_nach_der_hoechstdauer(self, person: User) -> None:
        app, secret = h.anwendung(name="Ratsapp", scopes=[catalog.OPENID, catalog.PROFILE])
        tokens = _tokens(person, app, secret, "openid profile")
        _anmeldung_vor(tokens["refresh_token"], catalog.REFRESH_MAX_CHAIN_AGE.days - 1)
        erneuert = _refresh(app, secret, tokens["refresh_token"])
        assert erneuert.status_code == 200, erneuert.content

        _anmeldung_vor(erneuert.json()["refresh_token"], catalog.REFRESH_MAX_CHAIN_AGE.days + 1)
        abgelaufen = _refresh(app, secret, erneuert.json()["refresh_token"])
        assert (abgelaufen.status_code, abgelaufen.json()["error"]) == (400, "invalid_grant")

    def test_offene_pflicht_des_kontos_beendet_die_kette(self, person: User, monkeypatch: pytest.MonkeyPatch) -> None:
        app, secret = h.anwendung(name="Ratsapp", scopes=[catalog.OPENID, catalog.PROFILE])
        tokens = _tokens(person, app, secret, "openid profile")
        monkeypatch.setattr("apps.accounts.middleware.open_requirement", lambda user: "security_key")

        antwort = _refresh(app, secret, tokens["refresh_token"])
        assert (antwort.status_code, antwort.json()["error"]) == (400, "invalid_grant")


class TestWorkSchreiben:
    def test_geschuetzt_wie_sitzung_schreiben(self) -> None:
        scope = catalog.get(catalog.WORK_SCHREIBEN)
        assert scope is not None and scope.protected and scope.writes
        assert catalog.WORK_SCHREIBEN in catalog.PROTECTED


class TestIntrospektion:
    def test_ohne_zweiten_faktor_keine_geschuetzten_scopes(self, person: User) -> None:
        app, secret = h.anwendung(name="Ratsapp", scopes=[catalog.OPENID, NOE])
        tokens = _tokens(person, app, secret, f"openid {NOE}")

        vorher = Client().post("/oauth/introspect/", {"token": tokens["access_token"]}, **h.basic(app, secret))
        assert NOE in vorher.json()["scope"].split()

        person.totp_device.delete()
        nachher = Client().post("/oauth/introspect/", {"token": tokens["access_token"]}, **h.basic(app, secret))
        assert nachher.json()["active"] is True
        assert nachher.json()["scope"].split() == ["openid"]
