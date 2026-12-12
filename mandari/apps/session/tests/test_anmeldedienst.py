# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anmeldedienst je Session-Mandant (Issue #95): OpenID Connect gegen einen nachgebildeten Identitätsdienst.

- Erster Login legt Konto und Zugang an (nur erlaubte Domain), Rollen aus Gruppen; der nächste Login findet das Konto
  über die Verknüpfung, auch bei geänderter Adresse, und gleicht die Rollen ab (von Hand vergebene bleiben).
- Kontoübernahme: Ein vorhandenes Konto wird nie verknüpft; neue Konten nur mit vom Betrieb bestätigter Domain; Konten
  eines Anmeldedienstes melden sich nicht mit Passwort an und werden nie per Adresse woanders übernommen.
- Prüfungen des ID-Tokens und Replay: state, nonce, Aussteller, Empfänger, Ablauf, Signatur, Verfahren; ein Vorgang
  gilt nur einmal.
- Ohne Rolle, mit deaktiviertem Zugang oder gesperrtem Konto kein Zugang, und es bleibt nichts zurück.
- Zweiter Faktor: bleibt Pflicht, außer der Mandant erkennt die Mehr-Faktor-Anmeldung an und der Dienst belegt sie;
  ein eingerichteter Faktor wird bei der Anmeldung über den Dienst abgefragt. Höchstdauer der Anmeldung.
- „Passwort vergessen“ nur, wenn der Anmeldedienst abgeschaltet ist; Knopf auf der Anmeldeseite; Einstellungsseite
  speichert über den Befehl, mit Regeln für Adressen und Vollständigkeit.
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Iterator
from typing import Any, cast

import pytest
from django.core import mail
from django.core.cache import cache
from django.test import Client, override_settings
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.tests.test_login_2fa import current_code, enable_2fa
from apps.common.tests.factories import UserFactory
from apps.session.models import (
    SessionAnmeldedienst,
    SessionAuditLog,
    SessionRole,
    SessionSsoKonto,
    SessionTenant,
    SessionUser,
)
from apps.session.sso import ANMELDUNG, netz
from apps.session.sso import konten as sso_konten

from .sso_hilfen import AUSSTELLER, CLIENT_ID, CLIENT_SECRET, FalscherAnbieter, hs256_schluessel, mit_transport

pytestmark = pytest.mark.django_db

DOMAIN = "stadt-musterstadt.de"


def _nutzer(**felder: Any) -> User:
    return cast(User, cast(Any, UserFactory)(**felder))


@pytest.fixture(autouse=True)
def _umgebung() -> Iterator[None]:
    cache.clear()
    with override_settings(SSO_ERLAUBTE_HOSTS=["idp.example.org"], SITE_URL="https://mandari.example.org"):
        yield
    cache.clear()


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


@pytest.fixture
def rollen(tenant: SessionTenant) -> dict[str, SessionRole]:
    return SessionRole.create_default_roles(tenant)


@pytest.fixture
def dienst(tenant: SessionTenant, rollen: dict[str, SessionRole]) -> SessionAnmeldedienst:
    dienst = SessionAnmeldedienst(
        tenant=tenant,
        enabled=True,
        protocol=SessionAnmeldedienst.OIDC,
        display_name="Login Musterstadt",
        oidc_issuer=AUSSTELLER,
        oidc_client_id=CLIENT_ID,
        allowed_domains=[DOMAIN],
        confirmed_domains=[DOMAIN],
        group_roles=[
            {"gruppe": "ris-sachbearbeitung", "rolle": str(rollen["clerk"].pk)},
            {"gruppe": "ris-admins", "rolle": str(rollen["admin"].pk)},
        ],
    )
    dienst.save()
    dienst.set_oidc_client_secret_encrypted(CLIENT_SECRET)  # type: ignore[attr-defined]
    dienst.save()
    return dienst


@pytest.fixture
def anbieter(monkeypatch: pytest.MonkeyPatch) -> FalscherAnbieter:
    anbieter = FalscherAnbieter()
    anbieter.angaben = {
        "sub": "person-42",
        "email": f"paula.probe@{DOMAIN}",
        "email_verified": True,
        "given_name": "Paula",
        "family_name": "Probe",
        "groups": ["ris-sachbearbeitung"],
    }
    monkeypatch.setattr(netz, "client_argumente", mit_transport(anbieter))
    return anbieter


def _anmelden(client: Client, anbieter: FalscherAnbieter, tenant: SessionTenant, **rueckweg: str) -> Any:
    """Start beim Mandanten, dann die Rückleitung des Anbieters mit ``code-1`` (Abweichungen in ``rueckweg``)."""
    start = client.get(f"/session/{tenant.slug}/anmelden/", {"next": f"/session/{tenant.slug}/meetings/"})
    assert start.status_code == 302, start.status_code
    assert start["Location"].startswith(f"{AUSSTELLER}/auth?")
    parameter = anbieter.autorisierung_merken(start["Location"])
    assert parameter["code_challenge_method"] == "S256" and parameter["client_id"] == CLIENT_ID
    assert parameter["redirect_uri"] == "https://mandari.example.org/session/musterstadt/anmeldedienst/rueckweg/"
    werte = {"code": "code-1", "state": parameter["state"], "iss": AUSSTELLER, **rueckweg}
    return client.get(f"/session/{tenant.slug}/anmeldedienst/rueckweg/", {k: v for k, v in werte.items() if v})


def _angemeldet(client: Client) -> User | None:
    user_id = client.session.get("_auth_user_id")
    return User.objects.filter(pk=user_id).first() if user_id else None


class TestErsterLogin:
    def test_konto_zugang_und_rollen(self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any) -> None:
        client = Client()
        antwort = _anmelden(client, anbieter, tenant)
        assert antwort.status_code == 302 and antwort["Location"] == f"/session/{tenant.slug}/meetings/"
        user = _angemeldet(client)
        assert user is not None and user.email == f"paula.probe@{DOMAIN}"
        assert (user.first_name, user.last_name, user.has_usable_password()) == ("Paula", "Probe", False)
        zugang = SessionUser.objects.get(user=user, tenant=tenant)
        assert [rolle.name for rolle in zugang.roles.all()] == ["Sachbearbeiter"]
        konto = SessionSsoKonto.objects.get(user=user)
        assert (konto.issuer, konto.subject) == (AUSSTELLER, "person-42")
        assert client.session[ANMELDUNG]["mandant"] == str(tenant.pk) and client.session[ANMELDUNG]["mfa"] is False
        assert client.session[ANMELDUNG]["bis"] - client.session[ANMELDUNG]["zeit"] == dienst.max_session_hours * 3600
        # Endet mit dem Browser
        assert client.session.get_expire_at_browser_close()
        assert user.email_verified is True
        assert SessionAuditLog.objects.filter(tenant=tenant, action="create").exists()
        assert SessionAuditLog.objects.filter(tenant=tenant, action="login").exists()

    def test_naechster_login_ueber_die_verknuepfung(
        self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any, rollen: dict[str, SessionRole]
    ) -> None:
        _anmelden(Client(), anbieter, tenant)
        user = User.objects.mit_email(f"paula.probe@{DOMAIN}").get()
        zugang = SessionUser.objects.get(user=user, tenant=tenant)
        zugang.roles.add(rollen["recorder"])  # von Hand vergeben
        # Neue Adresse und andere Gruppe beim Anbieter: dasselbe Konto, Rolle aus der Gruppe getauscht
        anbieter.angaben.update(email=f"p.probe@{DOMAIN}", groups=["ris-admins"])
        client = Client()
        assert _anmelden(client, anbieter, tenant).status_code == 302
        assert _angemeldet(client) == user
        assert {rolle.name for rolle in zugang.roles.all()} == {"Administrator", "Protokollant"}
        assert SessionSsoKonto.objects.count() == 1

    def test_ohne_rolle_kein_zugang_und_nichts_bleibt(
        self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any
    ) -> None:
        anbieter.angaben["groups"] = ["kantine"]
        client = Client()
        antwort = _anmelden(client, anbieter, tenant)
        assert antwort.status_code == 403 and _angemeldet(client) is None
        assert not User.objects.mit_email(f"paula.probe@{DOMAIN}").exists()
        assert not SessionSsoKonto.objects.exists()
        assert SessionAuditLog.objects.filter(tenant=tenant, action="login_failed").exists()

    def test_standardrolle_ohne_passende_gruppe(
        self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any, rollen: dict[str, SessionRole]
    ) -> None:
        dienst.default_role = rollen["recorder"]
        dienst.save()
        anbieter.angaben["groups"] = []
        assert _anmelden(Client(), anbieter, tenant).status_code == 302
        zugang = SessionUser.objects.get(tenant=tenant, user__in=User.objects.mit_email(f"paula.probe@{DOMAIN}"))
        assert [rolle.name for rolle in zugang.roles.all()] == ["Protokollant"]

    @pytest.mark.parametrize(
        "aenderung",
        [{"email": "paula@example.com"}, {"email_verified": False}, {"email": ""}],
        ids=["fremde-domain", "unbestaetigt", "ohne-adresse"],
    )
    def test_ohne_passende_adresse_kein_konto(
        self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any, aenderung: dict[str, Any]
    ) -> None:
        anbieter.angaben.update(aenderung)
        assert _anmelden(Client(), anbieter, tenant).status_code == 403
        assert not SessionSsoKonto.objects.exists() and not SessionUser.objects.exists()

    def test_konten_anlegen_ausgeschaltet(
        self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any
    ) -> None:
        dienst.create_accounts = False
        dienst.save()
        assert _anmelden(Client(), anbieter, tenant).status_code == 403
        assert not User.objects.mit_email(f"paula.probe@{DOMAIN}").exists()


class TestVorhandenesKonto:
    @pytest.mark.parametrize("schreibweise", ["paula.probe@{d}", "Paula.Probe@{d}"])
    def test_wird_nie_verknuepft(
        self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any, rollen: Any, schreibweise: str
    ) -> None:
        user = _nutzer(email=schreibweise.format(d=DOMAIN))
        user.set_password("altes-passwort-123")
        user.save()
        SessionUser.objects.create(user=user, tenant=tenant).roles.add(rollen["recorder"])
        client = Client()
        antwort = _anmelden(client, anbieter, tenant)
        assert antwort.status_code == 403 and "schon ein Konto" in antwort.content.decode()
        user.refresh_from_db()
        assert _angemeldet(client) is None and not SessionSsoKonto.objects.exists()
        assert user.has_usable_password()

    def test_domain_nur_mit_bestaetigung_des_betriebs(
        self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any
    ) -> None:
        dienst.confirmed_domains = []
        dienst.save()
        assert _anmelden(Client(), anbieter, tenant).status_code == 403
        assert not User.objects.mit_email(f"paula.probe@{DOMAIN}").exists()

    def test_ohne_email_verified_unbestaetigt(
        self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any
    ) -> None:
        anbieter.angaben.pop("email_verified")
        assert _anmelden(Client(), anbieter, tenant).status_code == 302
        assert User.objects.mit_email(f"paula.probe@{DOMAIN}").get().email_verified is False

    def test_konto_des_dienstes_ohne_passwort_und_ohne_uebernahme(
        self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any
    ) -> None:
        from apps.accounts.adoption import can_adopt_by_email

        _anmelden(Client(), anbieter, tenant)
        user = User.objects.mit_email(f"paula.probe@{DOMAIN}").get()
        # Selbst wenn das Konto ein Passwort bekommt (Link einer Gast-Einladung): kein Login damit
        user.set_password("neues-passwort-123")
        user.save()
        antwort = Client().post("/accounts/login/", {"email": user.email, "password": "neues-passwort-123"})
        assert antwort.status_code == 200 and "Login Musterstadt" in antwort.content.decode()
        assert not can_adopt_by_email(user)
        # Dienst aus: wieder normal
        dienst.enabled = False
        dienst.save()
        client = Client()
        client.post("/accounts/login/", {"email": user.email, "password": "neues-passwort-123"})
        assert _angemeldet(client) == user
        assert not can_adopt_by_email(user)

    def test_zweite_kennung_fuer_dieselbe_adresse_abgelehnt(
        self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any
    ) -> None:
        _anmelden(Client(), anbieter, tenant)
        anbieter.angaben["sub"] = "jemand-anderes"
        assert _anmelden(Client(), anbieter, tenant).status_code == 403
        assert SessionSsoKonto.objects.count() == 1

    def test_gesperrtes_konto_und_deaktivierter_zugang(
        self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any
    ) -> None:
        _anmelden(Client(), anbieter, tenant)
        zugang = SessionUser.objects.get(tenant=tenant)
        SessionUser.objects.filter(pk=zugang.pk).update(is_active=False)
        assert _anmelden(Client(), anbieter, tenant).status_code == 403
        SessionUser.objects.filter(pk=zugang.pk).update(is_active=True)
        User.objects.filter(pk=zugang.user_id).update(is_active=False)
        assert _anmelden(Client(), anbieter, tenant).status_code == 403


class TestPruefungen:
    @pytest.mark.parametrize(
        "faelschung",
        [
            {"nonce": "fremd"},
            {"iss": "https://boese.example.org"},
            {"aud": "andere-anwendung"},
            {"aud": [CLIENT_ID, "andere"], "azp": "andere"},
            {"exp": 1000},
            {"iat": 4_000_000_000},
        ],
        ids=["nonce", "iss", "aud", "azp", "abgelaufen", "zukunft"],
    )
    def test_id_token(
        self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any, faelschung: dict[str, Any]
    ) -> None:
        anbieter.id_token_angaben = faelschung
        client = Client()
        assert _anmelden(client, anbieter, tenant).status_code == 403
        assert _angemeldet(client) is None and not SessionSsoKonto.objects.exists()

    def test_fremder_schluessel_und_hs256(
        self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any
    ) -> None:
        anbieter.signierschluessel = FalscherAnbieter().schluessel
        assert _anmelden(Client(), anbieter, tenant).status_code == 403
        anbieter.signierschluessel = hs256_schluessel()
        anbieter.kopf = {"alg": "HS256", "kid": "k1"}
        assert _anmelden(Client(), anbieter, tenant).status_code == 403
        assert not SessionSsoKonto.objects.exists()

    def test_state_iss_und_replay(self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any) -> None:
        assert _anmelden(Client(), anbieter, tenant, state="falsch").status_code == 403
        assert _anmelden(Client(), anbieter, tenant, iss="https://boese.example.org").status_code == 403
        client = Client()
        start = client.get(f"/session/{tenant.slug}/anmelden/")
        parameter = anbieter.autorisierung_merken(start["Location"])
        rueckweg = {"code": "code-1", "state": parameter["state"]}
        assert client.get(f"/session/{tenant.slug}/anmeldedienst/rueckweg/", rueckweg).status_code == 302
        client.logout()
        # Dieselbe Rückleitung noch einmal: Der Vorgang ist verbraucht
        assert client.get(f"/session/{tenant.slug}/anmeldedienst/rueckweg/", rueckweg).status_code == 403
        # Ohne begonnenen Vorgang im Browser (Login-CSRF)
        assert Client().get(f"/session/{tenant.slug}/anmeldedienst/rueckweg/", rueckweg).status_code == 403

    def test_ziel_nur_im_mandanten(self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any) -> None:
        client = Client()
        start = client.get(f"/session/{tenant.slug}/anmelden/", {"next": "https://boese.example.org/"})
        parameter = anbieter.autorisierung_merken(start["Location"])
        antwort = client.get(
            f"/session/{tenant.slug}/anmeldedienst/rueckweg/", {"code": "code-1", "state": parameter["state"]}
        )
        assert antwort["Location"] == f"/session/{tenant.slug}/"

    def test_ausgeschaltet(self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any) -> None:
        dienst.enabled = False
        dienst.save()
        antwort = Client().get(f"/session/{tenant.slug}/anmelden/", {"next": f"/session/{tenant.slug}/"})
        assert antwort.status_code == 302 and antwort["Location"].startswith("/accounts/login/")


class TestZweiterFaktor:
    @pytest.fixture(autouse=True)
    def _pflicht(self, tenant: SessionTenant, settings: Any) -> None:
        settings.TWO_FACTOR_ENFORCEMENT = True
        tenant.require_2fa = True
        tenant.save()

    def _dashboard(self, client: Client, tenant: SessionTenant) -> Any:
        return client.get(f"/session/{tenant.slug}/")

    def test_pflicht_bleibt_ohne_einstellung(
        self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any
    ) -> None:
        anbieter.angaben["amr"] = ["pwd", "mfa"]
        client = Client()
        _anmelden(client, anbieter, tenant)
        antwort = self._dashboard(client, tenant)
        assert antwort.status_code == 302 and "/accounts/" in antwort["Location"]

    def test_pflicht_bleibt_ohne_beleg(
        self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any
    ) -> None:
        dienst.mfa_from_idp = True
        dienst.save()
        anbieter.angaben["amr"] = ["pwd"]
        client = Client()
        _anmelden(client, anbieter, tenant)
        assert client.session[ANMELDUNG]["mfa"] is False
        assert "/accounts/" in self._dashboard(client, tenant)["Location"]

    @pytest.mark.parametrize("beleg", [{"amr": ["pwd", "mfa"]}, {"acr": "urn:verwaltung:mfa"}], ids=["amr", "acr"])
    def test_entfaellt_mit_einstellung_und_beleg(
        self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any, beleg: dict[str, Any]
    ) -> None:
        dienst.mfa_from_idp = True
        dienst.mfa_values = ["urn:verwaltung:mfa"]
        dienst.save()
        anbieter.angaben.update(beleg)
        client = Client()
        _anmelden(client, anbieter, tenant)
        assert client.session[ANMELDUNG]["mfa"] is True
        antwort = self._dashboard(client, tenant)
        assert antwort.status_code != 302 or "/accounts/" not in antwort["Location"]

    def test_eingerichteter_faktor_wird_abgefragt(
        self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any
    ) -> None:
        _anmelden(Client(), anbieter, tenant)
        user = User.objects.mit_email(f"paula.probe@{DOMAIN}").get()
        geheim = enable_2fa(user)
        client = Client()
        antwort = _anmelden(client, anbieter, tenant)
        assert antwort.status_code == 302 and antwort["Location"] == "/accounts/login/zwei-faktor/"
        assert _angemeldet(client) is None
        antwort = client.post("/accounts/login/zwei-faktor/", {"code": current_code(geheim)})
        assert antwort.status_code == 302 and antwort["Location"] == f"/session/{tenant.slug}/meetings/"
        assert _angemeldet(client) == user and client.session[ANMELDUNG]["mandant"] == str(tenant.pk)
        assert client.session["anmeldung_bis"] == client.session[ANMELDUNG]["bis"]
        eintrag = SessionAuditLog.objects.filter(tenant=tenant, action="login").latest("created_at")
        assert "Anmeldedienst" in str(eintrag.changes)

    def test_faktor_entfaellt_nur_mit_ausnahme_ohne_weitere_gruende(
        self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any
    ) -> None:
        dienst.mfa_from_idp = True
        dienst.save()
        anbieter.angaben["amr"] = ["mfa"]
        _anmelden(Client(), anbieter, tenant)
        enable_2fa(User.objects.mit_email(f"paula.probe@{DOMAIN}").get())
        client = Client()
        antwort = _anmelden(client, anbieter, tenant)
        assert antwort["Location"] == f"/session/{tenant.slug}/meetings/" and _angemeldet(client) is not None

    def test_andere_gruende_bleiben(
        self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any, rollen: dict[str, SessionRole]
    ) -> None:
        from apps.accounts.two_factor_policy import two_factor_reasons

        dienst.mfa_from_idp = True
        dienst.save()
        anbieter.angaben["amr"] = ["mfa"]
        client = Client()
        _anmelden(client, anbieter, tenant)
        user = _angemeldet(client)
        assert user is not None
        nachbar = SessionTenant.objects.create(name="Nachbarort", slug="nachbar", require_2fa=True)
        SessionUser.objects.create(user=user, tenant=nachbar)
        assert two_factor_reasons(user, client.session) == ["Verwaltung Nachbarort"]
        assert len(two_factor_reasons(user)) == 2


def test_hoechstdauer_meldet_ab(tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any) -> None:
    client = Client()
    _anmelden(client, anbieter, tenant)
    sitzung = client.session
    assert sitzung["anmeldung_bis"] == sitzung[ANMELDUNG]["bis"]
    sitzung["anmeldung_bis"] = 1000
    sitzung.save()
    antwort = client.get(f"/session/{tenant.slug}/")
    assert antwort.status_code == 302 and _angemeldet(client) is None


def test_fehler_ohne_vorgang_nicht_im_protokoll(tenant: SessionTenant, dienst: SessionAnmeldedienst) -> None:
    antwort = Client().get(f"/session/{tenant.slug}/anmeldedienst/rueckweg/", {"code": "x", "state": "y"})
    assert antwort.status_code == 403
    assert not SessionAuditLog.objects.filter(tenant=tenant, action="login_failed").exists()


def test_fehlercode_nur_aus_der_liste(tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any) -> None:
    assert _anmelden(Client(), anbieter, tenant, code="", error="<script>frei gewählt</script>").status_code == 403
    eintrag = SessionAuditLog.objects.get(tenant=tenant, action="login_failed")
    assert "frei" not in str(eintrag.changes) and "unbekannt" in str(eintrag.changes)


class TestPasswortUndAnmeldeseite:
    def test_kein_passwort_link_solange_eingeschaltet(
        self, tenant: SessionTenant, dienst: SessionAnmeldedienst, anbieter: Any
    ) -> None:
        _anmelden(Client(), anbieter, tenant)
        Client().post("/accounts/password-reset/", {"email": f"paula.probe@{DOMAIN}"})
        assert len(mail.outbox) == 0
        dienst.enabled = False
        dienst.save()
        Client().post("/accounts/password-reset/", {"email": f"paula.probe@{DOMAIN}"})
        assert len(mail.outbox) == 1

    def test_knopf_auf_der_anmeldeseite(self, tenant: SessionTenant, dienst: SessionAnmeldedienst) -> None:
        seite = Client().get("/accounts/login/", {"next": f"/session/{tenant.slug}/meetings/"}).content.decode()
        ziel = urllib.parse.quote(f"/session/{tenant.slug}/meetings/", safe="")
        assert "Mit Login Musterstadt (Stadt Musterstadt) anmelden" in seite
        assert f"/session/{tenant.slug}/anmelden/?next={ziel}" in seite
        assert "Login Musterstadt" not in Client().get("/accounts/login/", {"next": "/work/"}).content.decode()


class TestEinstellungen:
    @pytest.fixture
    def verwaltung(self, tenant: SessionTenant, rollen: dict[str, SessionRole]) -> Client:
        user = _nutzer(email="verwaltung@example.org")
        enable_2fa(user)
        SessionUser.objects.create(user=user, tenant=tenant).roles.add(rollen["admin"])
        client = Client()
        client.force_login(user)
        return client

    def _formular(self, rollen: dict[str, SessionRole], **werte: str) -> dict[str, str]:
        return {
            "enabled": "on",
            "protocol": "oidc",
            "display_name": "Login Musterstadt",
            "oidc_issuer": AUSSTELLER,
            "oidc_client_id": CLIENT_ID,
            "oidc_client_secret": CLIENT_SECRET,
            "allowed_domains": DOMAIN,
            "create_accounts": "on",
            "group_roles": "ris-sachbearbeitung = Sachbearbeiter",
            "max_session_hours": "8",
            **werte,
        }

    def test_speichern_und_secret_verschluesselt(
        self, tenant: SessionTenant, rollen: dict[str, SessionRole], verwaltung: Client, anbieter: Any
    ) -> None:
        seite = verwaltung.get(f"/session/{tenant.slug}/settings/anmeldedienst/")
        assert seite.status_code == 200
        verwaltung.post(f"/session/{tenant.slug}/settings/anmeldedienst/", self._formular(rollen))
        dienst = SessionAnmeldedienst.objects.get(tenant=tenant)
        assert dienst.enabled and dienst.max_session_hours == 8 and dienst.allowed_domains == [DOMAIN]
        assert dienst.group_roles == [{"gruppe": "ris-sachbearbeitung", "rolle": str(rollen["clerk"].pk)}]
        assert CLIENT_SECRET not in str(dienst.oidc_client_secret_encrypted)
        inhalt = verwaltung.get(f"/session/{tenant.slug}/settings/anmeldedienst/").content.decode()
        assert CLIENT_SECRET not in inhalt and "Hinterlegt" in inhalt
        eintrag = SessionAuditLog.objects.filter(tenant=tenant, action="update").latest("created_at")
        assert CLIENT_SECRET not in str(eintrag.changes)

    @pytest.mark.parametrize(
        ("werte", "teil"),
        [
            ({"allowed_domains": ""}, "Domain"),
            ({"group_roles": ""}, "Rolle"),
            ({"group_roles": "x = Gibt es nicht"}, "keine Rolle"),
            ({"oidc_client_secret": ""}, "Client-Secret"),
            ({"oidc_issuer": "https://localhost/realms/x"}, "eigene Netz"),
            ({"oidc_issuer": "http://10.0.0.5/realms/x"}, "https"),
        ],
        ids=["domain", "rolle", "unbekannte-rolle", "secret", "localhost", "privat"],
    )
    def test_regeln(
        self,
        tenant: SessionTenant,
        rollen: dict[str, SessionRole],
        verwaltung: Client,
        anbieter: Any,
        werte: dict[str, str],
        teil: str,
    ) -> None:
        antwort = verwaltung.post(
            f"/session/{tenant.slug}/settings/anmeldedienst/", self._formular(rollen, **werte), follow=True
        )
        assert teil in antwort.content.decode()
        assert not SessionAnmeldedienst.objects.filter(tenant=tenant, enabled=True).exists()

    def test_nur_administratoren(self, tenant: SessionTenant, rollen: dict[str, SessionRole], anbieter: Any) -> None:
        rolle = SessionRole.objects.create(tenant=tenant, name="Einstellungen", can_manage_settings=True)
        user = _nutzer(email="einstellungen@example.org")
        enable_2fa(user)
        SessionUser.objects.create(user=user, tenant=tenant).roles.add(rolle)
        client = Client()
        client.force_login(user)
        assert client.get(f"/session/{tenant.slug}/settings/anmeldedienst/").status_code == 200
        antwort = client.post(
            f"/session/{tenant.slug}/settings/anmeldedienst/",
            {**self._formular(rollen), "group_roles": "ris-admins = Administrator"},
            follow=True,
        )
        assert "nur Administratorinnen und Administratoren" in antwort.content.decode()
        assert not SessionAnmeldedienst.objects.filter(tenant=tenant).exists()

    def test_neuer_aussteller_braucht_neues_secret(
        self, tenant: SessionTenant, rollen: dict[str, SessionRole], verwaltung: Client, anbieter: Any
    ) -> None:
        verwaltung.post(f"/session/{tenant.slug}/settings/anmeldedienst/", self._formular(rollen))
        anders = self._formular(rollen, oidc_issuer="https://idp.example.org/realms/andere", oidc_client_secret="")
        antwort = verwaltung.post(f"/session/{tenant.slug}/settings/anmeldedienst/", anders, follow=True)
        assert "Client-Secret" in antwort.content.decode()
        dienst = SessionAnmeldedienst.objects.get(tenant=tenant)
        assert dienst.oidc_issuer == AUSSTELLER and dienst.oidc_client_secret_encrypted

    def test_ohne_recht(self, tenant: SessionTenant, rollen: dict[str, SessionRole]) -> None:
        user = _nutzer(email="sb@example.org")
        SessionUser.objects.create(user=user, tenant=tenant).roles.add(rollen["clerk"])
        client = Client()
        client.force_login(user)
        assert client.get(f"/session/{tenant.slug}/settings/anmeldedienst/").status_code == 403
        assert client.post(f"/session/{tenant.slug}/settings/anmeldedienst/", {}).status_code == 403


def test_zeit_der_anmeldung_begrenzt_den_zweiten_faktor(tenant: SessionTenant, dienst: SessionAnmeldedienst) -> None:
    from apps.session.sso import zweiter_faktor_erfuellt

    dienst.mfa_from_idp = True
    dienst.save()
    jetzt = timezone.now().timestamp()
    assert zweiter_faktor_erfuellt({ANMELDUNG: {"mandant": str(tenant.pk), "zeit": jetzt, "mfa": True}}) == str(
        tenant.pk
    )
    assert (
        zweiter_faktor_erfuellt({ANMELDUNG: {"mandant": str(tenant.pk), "zeit": jetzt - 11 * 3600, "mfa": True}}) == ""
    )
    assert zweiter_faktor_erfuellt({ANMELDUNG: {"mandant": str(tenant.pk), "zeit": jetzt, "mfa": False}}) == ""
    assert sso_konten.domain_erlaubt(dienst, f"x@{DOMAIN.upper()}")
