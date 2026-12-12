# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anmeldung nativer Apps über den OpenID-Connect-Anbieter (RFC 8252, App aus Epic #113).

Eine native App ist ein öffentlicher Client ohne Secret mit PKCE. Nach der Anmeldung im Systembrowser leitet mandari
auf das eigene Schema der App zurück, etwa ``de.mandari.app:/oauth/callback``. Geprüft wird: Nur öffentliche Clients
dürfen ein solches Schema eintragen, nur mit umgekehrtem Domainnamen und ohne Host; der Code-Ablauf leitet genau auf
die eingetragene Adresse zurück und tauscht den Code ohne Secret, aber nur mit dem passenden ``code_verifier``.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import Client

from apps.accounts.models import User
from apps.accounts.oidc import catalog
from apps.accounts.oidc.models import OAuthApplication, is_private_use_scheme, redirect_uri_problem
from apps.accounts.tests import oidc_hilfen as h
from apps.accounts.tests.test_login_2fa import make_user

pytestmark = pytest.mark.django_db

APP_REDIRECT = "de.mandari.app:/oauth/callback"
SCOPES = [catalog.OPENID, catalog.PROFILE, catalog.RATSDATEN_LESEN]


@pytest.fixture(autouse=True)
def _cache_leeren() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def anbieter() -> Iterator[None]:
    with h.eingeschaltet():
        yield


@pytest.fixture
def person() -> User:
    user = make_user("app-person@example.org")
    user.email_verified = True
    user.save()
    return user


def _app(**werte: Any) -> OAuthApplication:
    basis: dict[str, Any] = {
        "name": "mandari App",
        "client_type": OAuthApplication.CLIENT_PUBLIC,
        "authorization_grant_type": OAuthApplication.GRANT_AUTHORIZATION_CODE,
        "redirect_uris": APP_REDIRECT,
        "algorithm": OAuthApplication.RS256_ALGORITHM,
        "allowed_scopes": list(SCOPES),
        "skip_authorization": True,
    }
    return OAuthApplication(**{**basis, **werte})


def _fehler(app: OAuthApplication) -> dict[str, list[str]]:
    try:
        app.clean()
    except ValidationError as exc:
        return exc.message_dict
    return {}


class TestEigenesSchema:
    @pytest.mark.parametrize("schema", ["de.mandari.app", "com.example.ratsinfo", "org.example.app2"])
    def test_umgekehrter_domainname(self, schema: str) -> None:
        assert is_private_use_scheme(schema)

    @pytest.mark.parametrize("schema", ["app", "mandari", "https", "http", "javascript", "data", "file", "Intent"])
    def test_kein_eigenes_schema(self, schema: str) -> None:
        assert not is_private_use_scheme(schema)

    def test_oeffentlicher_client_darf_eigenes_schema(self, anbieter: None) -> None:
        assert _fehler(_app()) == {}
        assert redirect_uri_problem(APP_REDIRECT, debug=False, public=True) == ""

    def test_vertraulicher_client_nie(self, anbieter: None) -> None:
        app = _app(client_type=OAuthApplication.CLIENT_CONFIDENTIAL, client_secret="s" * 40)
        assert "redirect_uris" in _fehler(app)
        assert redirect_uri_problem(APP_REDIRECT, debug=False) != ""

    @pytest.mark.parametrize(
        "uri",
        [
            "app:/oauth/callback",  # ohne Punkt: kann jede App beanspruchen
            "de.mandari.app://oauth/callback",  # mit Host
            "de.mandari.app:oauth/callback",  # ohne Schrägstrich
            "de.mandari.app:/oauth/callback#x",  # Fragment
            "javascript:alert(1)",
        ],
    )
    def test_ungueltige_adressen(self, anbieter: None, uri: str) -> None:
        assert "redirect_uris" in _fehler(_app(redirect_uris=uri))

    def test_unlesbare_adresse_meldet_die_pruefung(self, anbieter: None) -> None:
        app = _app(redirect_uris="https://[kaputt/")
        assert app.get_allowed_schemes() == ["https"]
        assert "redirect_uris" in _fehler(app)

    def test_erlaubte_schemas_nur_aus_eigenen_adressen(self, anbieter: None) -> None:
        assert _app().get_allowed_schemes() == ["https", "de.mandari.app"]
        vertraulich = _app(client_type=OAuthApplication.CLIENT_CONFIDENTIAL)
        assert vertraulich.get_allowed_schemes() == ["https"]


class TestCodeAblauf:
    def _autorisieren(self, client: Client, app: OAuthApplication, challenge: str, **weitere: str) -> Any:
        werte = {
            "client_id": app.client_id,
            "response_type": "code",
            "redirect_uri": APP_REDIRECT,
            "scope": "openid profile ratsdaten:lesen",
            "state": "zustand-app",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            **weitere,
        }
        return client.get("/oauth/authorize/", werte)

    def test_anmeldung_bis_zum_token(self, anbieter: None, person: User) -> None:
        app = _app()
        app.save()
        client = Client()
        client.force_login(person)
        verifier, challenge = h.pkce()

        antwort = self._autorisieren(client, app, challenge)
        assert antwort.status_code == 302
        ziel = urlsplit(antwort["Location"])
        assert f"{ziel.scheme}:{ziel.path}" == APP_REDIRECT
        werte = {key: values[0] for key, values in parse_qs(ziel.query).items()}
        assert werte["state"] == "zustand-app"

        tokens = Client().post(
            "/oauth/token/",
            {
                "grant_type": "authorization_code",
                "code": werte["code"],
                "redirect_uri": APP_REDIRECT,
                "client_id": app.client_id,
                "code_verifier": verifier,
            },
        )
        assert tokens.status_code == 200, tokens.content
        assert {"access_token", "refresh_token", "id_token"} <= set(tokens.json())

    def test_ohne_passenden_verifier_kein_token(self, anbieter: None, person: User) -> None:
        app = _app()
        app.save()
        client = Client()
        client.force_login(person)
        _, challenge = h.pkce()
        antwort = self._autorisieren(client, app, challenge)
        code = parse_qs(urlsplit(antwort["Location"]).query)["code"][0]
        tokens = Client().post(
            "/oauth/token/",
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": APP_REDIRECT,
                "client_id": app.client_id,
                "code_verifier": h.pkce()[0],
            },
        )
        assert tokens.status_code == 400

    def test_fremde_adresse_mit_gleichem_schema_wird_nicht_angesprungen(self, anbieter: None, person: User) -> None:
        app = _app()
        app.save()
        client = Client()
        client.force_login(person)
        _, challenge = h.pkce()
        antwort = self._autorisieren(client, app, challenge, redirect_uri="de.mandari.app:/anderswo")
        assert antwort.status_code != 302 or not antwort["Location"].startswith("de.mandari.app:")
