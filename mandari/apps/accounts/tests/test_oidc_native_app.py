# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anmeldung nativer Apps über den OpenID-Connect-Anbieter (RFC 8252, App aus Epic #113).

Eine native App ist ein öffentlicher Client ohne Secret mit PKCE. Nach der Anmeldung im Systembrowser leitet mandari
auf das eigene Schema der App zurück, etwa ``de.mandari.app:/oauth/callback``. Geprüft wird: Nur öffentliche Clients
dürfen ein solches Schema eintragen, nur mit umgekehrtem Domainnamen und ohne Host; der Code-Ablauf leitet genau auf
die eingetragene Adresse zurück und tauscht den Code ohne Secret, aber nur mit dem passenden ``code_verifier``.

Client-ID und Schema einer App sind öffentlich (RFC 8252, Abschnitt 8.6). Einen Code gibt es deshalb nur nach einer
Anmeldung für genau diese Anfrage, nie aus einer bestehenden Sitzung.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import pytest
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import Client
from oauth2_provider.models import get_access_token_model, get_grant_model

from apps.accounts.models import User
from apps.accounts.oidc import catalog, reauth
from apps.accounts.oidc.models import OAuthApplication, is_private_use_scheme, redirect_uri_problem
from apps.accounts.tests import oidc_hilfen as h
from apps.accounts.tests.test_login_2fa import make_user, password_step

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


def _autorisieren(client: Client, app: OAuthApplication, challenge: str, **weitere: str) -> Any:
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


def _zur_anmeldung(antwort: Any) -> str:
    """Die Antwort führt zur Anmeldung; Ergebnis: das Ziel danach."""
    assert antwort.status_code == 302, antwort.status_code
    ziel = urlsplit(antwort["Location"])
    assert ziel.path == settings.LOGIN_URL, antwort["Location"]
    return str(parse_qs(ziel.query)["next"][0])


def _anmelden_fuer_anfrage(client: Client, person: User, app: OAuthApplication, challenge: str, **weitere: str) -> Any:
    """Anfrage stellen, an der Anmeldeseite von mandari anmelden und zurück zur Anfrage."""
    weiter = _zur_anmeldung(_autorisieren(client, app, challenge, **weitere))
    password_step(client, person, weiter)
    return client.get(weiter)


def _rueckweg(antwort: Any) -> dict[str, str]:
    assert antwort.status_code == 302, antwort.status_code
    ziel = urlsplit(antwort["Location"])
    assert f"{ziel.scheme}:{ziel.path}" == APP_REDIRECT, antwort["Location"]
    return {key: values[0] for key, values in parse_qs(ziel.query).items()}


class TestCodeAblauf:
    def test_anmeldung_bis_zum_token(self, anbieter: None, person: User) -> None:
        app = _app()
        app.save()
        client = Client()
        verifier, challenge = h.pkce()

        antwort = _anmelden_fuer_anfrage(client, person, app, challenge)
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
        _, challenge = h.pkce()
        antwort = _anmelden_fuer_anfrage(client, person, app, challenge)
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
        antwort = _autorisieren(client, app, challenge, redirect_uri="de.mandari.app:/anderswo")
        assert antwort.status_code != 302 or not antwort["Location"].startswith("de.mandari.app:")


class TestAnmeldungJeAnfrage:
    """Einen Code gibt es nur nach einer Anmeldung für genau diese Anfrage (RFC 8252, Abschnitt 8.6)."""

    def test_bestehende_sitzung_gibt_keinen_code(self, anbieter: None, person: User) -> None:
        app = _app()
        app.save()
        client = Client()
        client.force_login(person)
        antwort = _autorisieren(client, app, h.pkce()[1])
        weiter = _zur_anmeldung(antwort)
        assert parse_qs(urlsplit(antwort["Location"]).query)["erneut"] == ["1"]
        # Wer das Ziel ohne Anmeldung aufruft, landet wieder an der Anmeldung
        _zur_anmeldung(client.get(weiter))

    def test_prompt_none_bekommt_nie_einen_code(self, anbieter: None, person: User) -> None:
        app = _app()
        app.save()
        client = Client()
        client.force_login(person)
        antwort = _autorisieren(client, app, h.pkce()[1], prompt="none")
        # login_required; die Bibliothek leitet Fehler dieser Stelle nicht auf ein eigenes Schema um (400)
        assert antwort.status_code == 400 or _rueckweg(antwort)["error"] == "login_required"
        assert "code=" not in antwort.get("Location", "")

    def test_ohne_sitzung_genuegt_eine_anmeldung(self, anbieter: None, person: User) -> None:
        app = _app()
        app.save()
        client = Client()
        verifier, challenge = h.pkce()
        werte = _rueckweg(_anmelden_fuer_anfrage(client, person, app, challenge, prompt="login"))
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

    def test_mit_sitzung_und_prompt_login_genuegt_eine_anmeldung(self, anbieter: None, person: User) -> None:
        app = _app()
        app.save()
        client = Client()
        client.force_login(person)
        werte = _rueckweg(_anmelden_fuer_anfrage(client, person, app, h.pkce()[1], prompt="login", max_age="600"))
        assert "code" in werte

    def test_anmeldung_gilt_fuer_einen_code(self, anbieter: None, person: User) -> None:
        app = _app()
        app.save()
        client = Client()
        _, challenge = h.pkce()
        assert "code" in _rueckweg(_anmelden_fuer_anfrage(client, person, app, challenge))
        _zur_anmeldung(_autorisieren(client, app, challenge))

    def test_andere_anfrage_braucht_eigene_anmeldung(self, anbieter: None, person: User) -> None:
        app = _app()
        app.save()
        client = Client()
        weiter = _zur_anmeldung(_autorisieren(client, app, h.pkce()[1]))
        password_step(client, person, weiter)
        # Eine zweite Anfrage in derselben Sitzung: Die Anmeldung gilt nicht für sie
        _zur_anmeldung(_autorisieren(client, app, h.pkce()[1], state="fremde-app"))
        assert "code" in _rueckweg(client.get(weiter))

    def test_anmeldung_gilt_zehn_minuten(self, anbieter: None, person: User) -> None:
        app = _app()
        app.save()
        client = Client()
        weiter = _zur_anmeldung(_autorisieren(client, app, h.pkce()[1]))
        password_step(client, person, weiter)
        h.anmeldung_zurueckdatieren(client, reauth.LOGIN_FOR_SECONDS + 1)
        _zur_anmeldung(client.get(weiter))

    def test_zustimmungsseite_braucht_die_anmeldung_ebenso(self, anbieter: None, person: User) -> None:
        app = _app(skip_authorization=False)
        app.save()
        client = Client()
        client.force_login(person)
        _, challenge = h.pkce()
        werte = {
            "client_id": app.client_id,
            "response_type": "code",
            "redirect_uri": APP_REDIRECT,
            "scope": "openid profile ratsdaten:lesen",
            "state": "zustand-app",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "allow": "on",
        }
        # Das Formular der Zustimmungsseite direkt abschicken, ohne Anmeldung für die Anfrage
        antwort = client.post("/oauth/authorize/", werte)
        _zur_anmeldung(antwort)

    def test_prompt_none_auch_nach_anmeldung_fuer_die_anfrage_ohne_code(self, anbieter: None, person: User) -> None:
        app = _app()
        app.save()
        client = Client()
        challenge = h.pkce()[1]
        weiter = _zur_anmeldung(_autorisieren(client, app, challenge))
        password_step(client, person, weiter)
        still = _autorisieren(client, app, challenge, prompt="none")
        assert "code=" not in still.get("Location", "")
        # Auch mit der Kennung des Rückwegs: still gibt es keinen Code, und die Anmeldung bleibt unverbraucht
        mit_kennung = client.get(f"{weiter}&prompt=none")
        assert mit_kennung.status_code == 400 or _rueckweg(mit_kennung)["error"] == "login_required"
        assert "code=" not in mit_kennung.get("Location", "")
        assert "code" in _rueckweg(client.get(weiter))

    def test_parallele_aufrufe_bekommen_einen_code(self, anbieter: None, person: User) -> None:
        app = _app()
        app.save()
        client = Client()
        weiter = _zur_anmeldung(_autorisieren(client, app, h.pkce()[1]))
        password_step(client, person, weiter)
        # Ein paralleler Aufruf desselben Rückwegs hält die Sperre schon
        assert reauth.reserve(app.client_id, h.parse_qs_first(weiter, reauth.PROOF_PARAM))
        _zur_anmeldung(client.get(weiter))

    @pytest.mark.parametrize("stand", ["offen", "eingeloest", "widerrufen"])
    def test_zurueckgeschriebene_kennung_gibt_keinen_zweiten_code(
        self, anbieter: None, person: User, stand: str
    ) -> None:
        app = _app()
        app.save()
        client = Client()
        verifier, challenge = h.pkce()
        weiter = _zur_anmeldung(_autorisieren(client, app, challenge))
        password_step(client, person, weiter)
        # Sitzungsstand vor der Antwort, wie ihn ein paralleler Aufruf noch hält
        frueher = dict(client.session[reauth.REQUESTED_KEY])
        code = _rueckweg(client.get(weiter))["code"]
        if stand != "offen":
            tokens = Client().post(
                "/oauth/token/",
                {
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": APP_REDIRECT,
                    "client_id": app.client_id,
                    "code_verifier": verifier,
                },
            )
            assert tokens.status_code == 200, tokens.content
        if stand == "widerrufen":
            # Wie „Verbundene Anwendungen“ beim Widerruf: Codes und Tokens sind gelöscht
            get_grant_model().objects.filter(user=person).delete()
            get_access_token_model().objects.filter(user=person).delete()
        # Ein paralleler Aufruf schreibt seinen älteren Stand zurück, und der Cache ist leer
        session = client.session
        session[reauth.REQUESTED_KEY] = frueher
        session.save()
        cache.clear()
        _zur_anmeldung(client.get(weiter))

    def test_anmeldung_auf_anderem_weg_gibt_die_anfrage_nicht_frei(self, anbieter: None, person: User) -> None:
        app = _app()
        app.save()
        client = Client()
        weiter = _zur_anmeldung(_autorisieren(client, app, h.pkce()[1]))
        # Angemeldet, aber nicht an der Anmeldeseite von mandari (etwa über den Anmeldedienst eines Mandanten)
        client.force_login(person)
        _zur_anmeldung(client.get(weiter))

    def test_zwei_browsersitzungen_derselben_person(self, anbieter: None, person: User) -> None:
        app = _app()
        app.save()
        erste, zweite = Client(), Client()
        weiter_erste = _zur_anmeldung(_autorisieren(erste, app, h.pkce()[1]))
        password_step(erste, person, weiter_erste)
        # Die zweite Sitzung meldet sich danach an und bekommt ihren Code zuerst
        assert "code" in _rueckweg(_anmelden_fuer_anfrage(zweite, person, app, h.pkce()[1]))
        assert "code" in _rueckweg(erste.get(weiter_erste))

    def test_geltung_wird_je_aufruf_einmal_bestimmt(self, anbieter: None, person: User) -> None:
        app = _app()
        app.save()
        client = Client()
        weiter = _zur_anmeldung(_autorisieren(client, app, h.pkce()[1]))
        password_step(client, person, weiter)
        # Liefe die Geltung mitten im Aufruf ab, sähen Vorprüfung und Antwort trotzdem dasselbe
        with mock.patch.object(reauth, "login_for", side_effect=[True, False, False]) as pruefung:
            antwort = client.get(weiter)
        assert pruefung.call_count == 1
        assert "code" in _rueckweg(antwort)
        _zur_anmeldung(client.get(weiter))

    def test_anmeldung_fuer_anderes_gibt_die_anfrage_nicht_frei(self, anbieter: None, person: User) -> None:
        app = _app()
        app.save()
        client = Client()
        challenge = h.pkce()[1]
        # Eine Anfrage wartet auf die Anmeldung; die Person meldet sich in derselben Browsersitzung für etwas anderes an
        weiter = _zur_anmeldung(_autorisieren(client, app, challenge))
        password_step(client, person)
        # Wer die Anfrage erneut stellt, kennt die Kennung des Rückwegs nicht; sie wartet dann wieder auf eine Anmeldung
        _zur_anmeldung(_autorisieren(client, app, challenge))
        _zur_anmeldung(client.get(weiter))

    def test_anmeldung_vor_der_anforderung_zaehlt_nicht(self, anbieter: None, person: User) -> None:
        app = _app()
        app.save()
        client = Client()
        client.force_login(person)
        h.anmeldung_zurueckdatieren(client, 5)
        weiter = _zur_anmeldung(_autorisieren(client, app, h.pkce()[1]))
        _zur_anmeldung(client.get(weiter))

    def test_fremde_kennung_gilt_nicht(self, anbieter: None, person: User) -> None:
        app = _app()
        app.save()
        client = Client()
        weiter = _zur_anmeldung(_autorisieren(client, app, h.pkce()[1]))
        password_step(client, person, weiter)
        kennung = h.parse_qs_first(weiter, reauth.PROOF_PARAM)
        _zur_anmeldung(client.get(weiter.replace(kennung, "erfunden")))
        # Die Kennung gehört zu genau dieser Anfrage
        _zur_anmeldung(_autorisieren(client, app, h.pkce()[1], state="andere", **{reauth.PROOF_PARAM: kennung}))

    def test_zustimmungsseite_verbraucht_die_anmeldung_nicht(self, anbieter: None, person: User) -> None:
        app = _app(skip_authorization=False)
        app.save()
        client = Client()
        weiter = _zur_anmeldung(_autorisieren(client, app, h.pkce()[1]))
        password_step(client, person, weiter)
        seite = client.get(weiter)
        assert seite.status_code == 200
        form = seite.context["form"]
        daten = {name: form[name].value() or "" for name in form.fields if name != "allow"}
        # Das Formular geht an dieselbe Adresse wie die Seite, samt Kennung
        antwort = client.post(weiter, {**daten, "allow": "on"})
        assert "code" in _rueckweg(antwort)

    def test_viele_offene_anfragen_eine_anmeldung_genuegt(self, anbieter: None, person: User) -> None:
        app = _app()
        app.save()
        client = Client()
        client.force_login(person)
        challenge = h.pkce()[1]
        for nummer in range(reauth.MAX_PENDING + 5):
            _zur_anmeldung(_autorisieren(client, app, challenge, state=f"s{nummer}"))
        weiter = _zur_anmeldung(_autorisieren(client, app, challenge, state="jetzt"))
        password_step(client, person, weiter)
        assert "code" in _rueckweg(client.get(weiter))

    def test_kontowechsel_eine_anmeldung_genuegt(self, anbieter: None, person: User) -> None:
        app = _app()
        app.save()
        andere = make_user("andere-person@example.org")
        andere.email_verified = True
        andere.save()
        client = Client()
        client.force_login(person)
        weiter = _zur_anmeldung(_autorisieren(client, app, h.pkce()[1]))
        # An der Anmeldeseite meldet sich jemand anderes an
        password_step(client, andere, weiter)
        assert client.session["_auth_user_id"] == str(andere.pk)
        assert "code" in _rueckweg(client.get(weiter))

    def test_kontowechsel_nimmt_erfuellte_anfragen_nicht_mit(self, anbieter: None, person: User) -> None:
        app = _app()
        app.save()
        andere = make_user("dritte-person@example.org")
        andere.email_verified = True
        andere.save()
        client = Client()
        # Konto A meldet sich für Anfrage 1 an; deren Rückweg ist noch nicht aufgerufen
        erste = _zur_anmeldung(_autorisieren(client, app, h.pkce()[1], state="erste"))
        password_step(client, person, erste)
        # Anfrage 2 führt zur Anmeldung; dort meldet sich Konto B an
        zweite = _zur_anmeldung(_autorisieren(client, app, h.pkce()[1], state="zweite"))
        password_step(client, andere, zweite)
        assert client.session["_auth_user_id"] == str(andere.pk)
        _zur_anmeldung(client.get(erste))
        assert "code" in _rueckweg(client.get(zweite))

    def test_vertrauliche_anwendung_unveraendert(self, anbieter: None, person: User) -> None:
        app, _ = h.anwendung(vertrauenswuerdig=True)
        client = Client()
        client.force_login(person)
        antwort = client.get("/oauth/authorize/", h.autorisierung(app, h.pkce()[1]))
        assert "code" in h.rueckweg(antwort["Location"])
