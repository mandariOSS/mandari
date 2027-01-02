# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anmeldung ohne Passwort (Issue #1923): Passkey als erster Schritt und Anmeldelink per E-Mail.

Die kryptografische Prüfung des Passkeys (py_webauthn) wird ersetzt; getestet wird der Ablauf drumherum: Beleg der
Challenge, Zuordnung zum Konto, Sperren, Protokoll, und dass der Link das Passwort ersetzt, nie den zweiten Faktor.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, cast

import pytest
from django.core import mail as django_mail
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from webauthn.helpers import bytes_to_base64url
from webauthn.helpers.exceptions import InvalidAuthenticationResponse

from apps.accounts import anbindungen, anmeldelink, anmeldeschritt, views_webauthn, webauthn_service
from apps.accounts.models import LoginAttempt, SecurityAuditLog, TwoFactorDevice, User, WebAuthnCredential
from apps.accounts.oidc import reauth
from apps.accounts.services import TwoFactorService
from apps.accounts.two_factor_policy import client_ip
from apps.accounts.views import ENROLL_SETUP_SESSION_KEY
from apps.common import demo, mail

pytestmark = pytest.mark.django_db

PASSWORT = "Sicheres-Passwort-2026!"
ADRESSE = "person@example.org"


@pytest.fixture(autouse=True)
def _einstellungen(settings: Any) -> Iterator[None]:
    settings.WEBAUTHN_RP_ID = "testserver"
    settings.TWO_FACTOR_ENFORCEMENT = True
    settings.TWO_FACTOR_REQUIRE_SECURITY_KEY_FOR_SUPERUSERS = False
    settings.LOGIN_LINK_ENABLED = True
    cache.clear()
    yield
    cache.clear()


def konto(email: str = ADRESSE, **angaben: Any) -> User:
    """Konto mit bestätigter Adresse, wenn nicht anders verlangt."""
    angaben.setdefault("email_verified", True)
    return cast(User, User.objects.create_user(email=email, password=PASSWORT, **angaben))  # type: ignore[no-untyped-call]


def passkey(
    user: User, raw_id: bytes = b"passkey-1", sign_count: int = 0, ohne_passwort: bool | None = True
) -> WebAuthnCredential:
    """Schlüssel des Kontos; ``ohne_passwort``: schon mit Prüfung der Person benutzt (``standalone_login``)."""
    return WebAuthnCredential.objects.create(
        user=user,
        name="Laptop",
        credential_id=bytes_to_base64url(raw_id),
        public_key=b"public-key",
        sign_count=sign_count,
        transports=["internal"],
        device_type="multi_device",
        standalone_login=ohne_passwort,
    )


def abgelaufene_demo(monkeypatch: Any) -> None:
    """Das Konto hätte nur noch über eine abgelaufene Demo-Organisation Zugang."""
    monkeypatch.setattr("apps.tenants.demo.abgelaufene_demo_fuer", lambda user: object())
    monkeypatch.setattr("apps.tenants.demo.hinweis", lambda organisation: "Die Demo ist abgelaufen.")


def app_einrichten(user: User) -> str:
    dienst = TwoFactorService()
    daten = dienst.setup_2fa(user)
    assert dienst.confirm_2fa(user, aktueller_code(str(daten["secret"])))
    return str(daten["secret"])


def aktueller_code(secret: str) -> str:
    dienst = TwoFactorService()
    return dienst._get_totp_code(secret, int(time.time() // dienst.TOTP_INTERVAL))


def angemeldet(client: Client) -> bool:
    return "_auth_user_id" in client.session


def post_json(client: Client, name: str, body: dict[str, Any] | None = None) -> Any:
    return client.post(reverse(name), data=json.dumps(body or {}), content_type="application/json")


def pruefung_gelingt(monkeypatch: Any, person_geprueft: bool = True) -> dict[str, Any]:
    """Ersetzt die Signaturprüfung; liefert die Argumente des letzten Aufrufs."""
    aufruf: dict[str, Any] = {}

    def pruefen(**kwargs: Any) -> Any:
        aufruf.update(kwargs)
        return SimpleNamespace(
            new_sign_count=kwargs["credential_current_sign_count"] + 1, user_verified=person_geprueft
        )

    monkeypatch.setattr(webauthn_service, "verify_authentication_response", pruefen)
    return aufruf


def vorlegen(client: Client, schluessel: WebAuthnCredential, **angaben: Any) -> Any:
    """Optionen holen und den Passkey vorlegen, wie es ``webauthn.ts`` tut."""
    anfrage = post_json(client, "accounts:passkey_options").json()
    antwort = {"userHandle": bytes_to_base64url(schluessel.user.pk.bytes)}
    body = {"credential": {"id": schluessel.credential_id, "response": antwort}, "beleg": anfrage["beleg"], **angaben}
    return post_json(client, "accounts:passkey_login", body)


# ---------------------------------------------------------------- Passkey als erster Schritt


class TestPasskey:
    def test_optionen_ohne_konto_und_ohne_sitzung(self, client: Client) -> None:
        antwort = post_json(client, "accounts:passkey_options")
        assert antwort.status_code == 200
        optionen = antwort.json()["options"]
        assert optionen["rpId"] == "testserver"
        assert optionen["userVerification"] == "required"
        assert not optionen.get("allowCredentials"), "der Browser bietet die Passkeys des Geräts selbst an"
        assert antwort.json()["beleg"]
        assert "sessionid" not in antwort.cookies, "die Anmeldeseite legt für Besucher keine Sitzung an"

    def test_anmeldung_ohne_passwort(self, client: Client, monkeypatch: Any) -> None:
        user = konto()
        schluessel = passkey(user, sign_count=4)
        aufruf = pruefung_gelingt(monkeypatch)

        antwort = vorlegen(client, schluessel, remember=True)

        assert antwort.status_code == 200, antwort.content
        assert antwort.json()["redirect"]
        assert angemeldet(client)
        assert aufruf["require_user_verification"] is True
        assert aufruf["expected_rp_id"] == "testserver"
        schluessel.refresh_from_db()
        assert schluessel.sign_count == 5
        assert schluessel.standalone_login is True
        assert LoginAttempt.objects.filter(email=user.email, was_successful=True).exists()
        eintrag = SecurityAuditLog.objects.get(event="login", user_ref=user.pk)
        assert eintrag.details == {"grund": "Passkey"}
        assert client.session.get_expiry_age() > 60 * 60 * 24, "„Angemeldet bleiben“ gilt auch hier"

    def test_ohne_app_meldet_der_passkey_allein_an_zaehlt_aber_nicht_als_zweiter_faktor(
        self, client: Client, monkeypatch: Any
    ) -> None:
        pruefung_gelingt(monkeypatch)

        antwort = vorlegen(client, passkey(konto()))

        assert antwort.status_code == 200
        assert angemeldet(client)
        assert client.session.get(reauth.SECOND_FACTOR_KEY) is not True
        assert client.session.get(reauth.PASSKEY_ONLY_KEY) is True

    def test_ersetzt_das_passwort_nicht_den_zweiten_faktor(self, client: Client, monkeypatch: Any) -> None:
        """Hat das Konto eine Authenticator-App, folgt nach dem Passkey ihr Code; ein Schlüssel gilt dort nicht mehr."""
        user = konto()
        secret = app_einrichten(user)
        schluessel = passkey(user)
        pruefung_gelingt(monkeypatch)

        antwort = vorlegen(client, schluessel, remember=True, next="/insight/")

        assert antwort.status_code == 200
        assert antwort.json()["redirect"] == reverse("accounts:login_2fa")
        assert not angemeldet(client)
        seite = client.get(reverse("accounts:login_2fa")).content.decode()
        assert 'name="code"' in seite
        assert "Mit Sicherheitsschlüssel anmelden" not in seite
        assert "Dein Passkey ersetzt das Passwort" in seite
        assert post_json(client, "accounts:webauthn_login_options").status_code == 403
        zweiter = post_json(client, "accounts:webauthn_login", {"credential": {"id": schluessel.credential_id}})
        assert zweiter.status_code == 403
        assert not angemeldet(client), "derselbe Passkey ist nicht auch noch der zweite Schritt"

        fertig = client.post(reverse("accounts:login_2fa"), {"code": aktueller_code(secret)})

        assert fertig["Location"] == "/insight/"
        assert angemeldet(client)
        assert client.session.get(reauth.SECOND_FACTOR_KEY) is True
        assert client.session.get_expiry_age() > 60 * 60 * 24, "„Angemeldet bleiben“ gilt über den Code hinweg"
        assert SecurityAuditLog.objects.get(event="login", user_ref=user.pk).details == {"grund": "Passkey"}

    def test_pflicht_ohne_app_fuehrt_nach_dem_passkey_zur_einrichtung(self, client: Client, monkeypatch: Any) -> None:
        """Der Passkey erfüllt die Zwei-Faktor-Pflicht nicht: Die Authenticator-App bleibt Pflicht."""
        pruefung_gelingt(monkeypatch)

        antwort = vorlegen(client, passkey(konto(is_staff=True)))

        assert antwort.json()["redirect"] == reverse("accounts:two_factor_enroll")
        assert not angemeldet(client)

    def test_pflicht_zum_schluessel_ist_mit_dem_passkey_erfuellt(
        self, client: Client, monkeypatch: Any, settings: Any
    ) -> None:
        """Wo sonst nur der Schlüssel gilt und kein App-Code: Nach dem Passkey ist er vorgelegt, der Code gilt."""
        settings.TWO_FACTOR_REQUIRE_SECURITY_KEY_FOR_SUPERUSERS = True
        user = konto(is_staff=True, is_superuser=True)
        secret = app_einrichten(user)
        pruefung_gelingt(monkeypatch)
        vorlegen(client, passkey(user))

        client.post(reverse("accounts:login_2fa"), {"code": aktueller_code(secret)})

        assert angemeldet(client)

    def test_kontowechsel_mit_passkey_richtet_das_neue_konto_ein(self, client: Client, monkeypatch: Any) -> None:
        """Angemeldet als A, erneut angemeldet mit dem Passkey von B (Pflicht ohne App): Eingerichtet wird B."""
        client.force_login(konto("a@example.org"))
        anderes = konto(is_staff=True)
        pruefung_gelingt(monkeypatch)

        antwort = vorlegen(client, passkey(anderes))

        assert antwort.json()["redirect"] == reverse("accounts:two_factor_enroll")
        assert not angemeldet(client), "das bisherige Konto ist abgemeldet"
        assert client.session[anmeldeschritt.PENDING_2FA_SESSION_KEY]["user_id"] == str(anderes.pk)
        assert client.get(reverse("accounts:two_factor_enroll")).status_code == 200

    def test_einrichtung_trotz_alter_sitzung_desselben_kontos(self, client: Client, monkeypatch: Any) -> None:
        """Pflicht ohne App, die Sitzung ist noch offen: Der Passkey eben zählt als Bestätigung, keine Schleife."""
        user = konto(is_staff=True)
        client.force_login(user)
        sitzung = client.session
        sitzung[reauth.LOGIN_TIME_KEY] = int(time.time()) - 24 * 60 * 60
        sitzung.save()
        pruefung_gelingt(monkeypatch)

        antwort = vorlegen(client, passkey(user))

        einrichten = reverse("accounts:two_factor_enroll")
        assert antwort.json()["redirect"] == einrichten
        assert client.get(einrichten).status_code == 200
        secret = client.session[ENROLL_SETUP_SESSION_KEY]["secret"]
        client.post(einrichten, {"code": aktueller_code(secret)})
        client.post(einrichten, {"action": "finish"})
        assert angemeldet(client)
        assert client.session[reauth.LOGIN_TIME_KEY] > time.time() - 60, "die neue Anmeldung gilt"

    def test_einrichtung_nach_dem_passkey_behaelt_dessen_weg(self, client: Client, monkeypatch: Any) -> None:
        """Pflicht ohne App: Richtet das Konto sie inzwischen anderswo ein, folgt ihr Code; ein Schlüssel gilt nicht."""
        user = konto(is_staff=True)
        schluessel = passkey(user)
        pruefung_gelingt(monkeypatch)
        vorlegen(client, schluessel)
        secret = app_einrichten(user)

        antwort = client.get(reverse("accounts:two_factor_enroll"))

        assert antwort["Location"] == reverse("accounts:login_2fa")
        assert post_json(client, "accounts:webauthn_login_options").status_code == 403
        client.post(reverse("accounts:login_2fa"), {"code": aktueller_code(secret)})
        assert angemeldet(client)

    def test_passkey_nach_angefangenem_passwortweg_ersetzt_dessen_zweiten_schritt(
        self, client: Client, monkeypatch: Any
    ) -> None:
        """Passwort eingegeben, dann doch den Passkey benutzt: Es gilt der Weg des Passkeys, kein Schlüssel als Zweites."""
        user = konto()
        app_einrichten(user)
        schluessel = passkey(user)
        pruefung_gelingt(monkeypatch)
        client.post(reverse("accounts:login"), {"email": user.email, "password": PASSWORT})
        assert post_json(client, "accounts:webauthn_login_options").status_code == 200

        vorlegen(client, schluessel)

        assert post_json(client, "accounts:webauthn_login_options").status_code == 403
        assert not angemeldet(client)

    def test_beleg_gilt_einmal(self, client: Client, monkeypatch: Any) -> None:
        schluessel = passkey(konto())
        pruefung_gelingt(monkeypatch)
        beleg = post_json(client, "accounts:passkey_options").json()["beleg"]
        body = {"credential": {"id": schluessel.credential_id}, "beleg": beleg}

        assert post_json(client, "accounts:passkey_login", body).status_code == 200
        zweiter = post_json(Client(), "accounts:passkey_login", body)

        assert zweiter.status_code == 400
        assert "abgelaufen" in zweiter.json()["error"]

    @pytest.mark.parametrize("beleg", ["", "gefaelscht:1:2", None])
    def test_ohne_gueltigen_beleg_keine_anmeldung(self, client: Client, monkeypatch: Any, beleg: Any) -> None:
        schluessel = passkey(konto())
        pruefung_gelingt(monkeypatch)

        antwort = post_json(
            client, "accounts:passkey_login", {"credential": {"id": schluessel.credential_id}, "beleg": beleg}
        )

        assert antwort.status_code == 400
        assert not angemeldet(client)

    def test_abgelaufener_beleg(self, client: Client, monkeypatch: Any) -> None:
        schluessel = passkey(konto())
        pruefung_gelingt(monkeypatch)
        monkeypatch.setattr(webauthn_service, "PASSKEY_CHALLENGE_MAX_AGE_SECONDS", -1)

        assert vorlegen(client, schluessel).status_code == 400
        assert not angemeldet(client)

    def test_unbekannter_passkey(self, client: Client, monkeypatch: Any) -> None:
        pruefung_gelingt(monkeypatch)
        beleg = post_json(client, "accounts:passkey_options").json()["beleg"]

        antwort = post_json(client, "accounts:passkey_login", {"credential": {"id": "unbekannt"}, "beleg": beleg})

        assert antwort.status_code == 400
        assert "gehört zu keinem Konto" in antwort.json()["error"]
        assert LoginAttempt.objects.filter(was_successful=False).count() == 1

    def test_gescheiterte_pruefung_zaehlt_fuer_das_konto(self, client: Client, monkeypatch: Any) -> None:
        user = konto()

        def scheitert(**kwargs: Any) -> Any:
            raise InvalidAuthenticationResponse("Prüfung der Person fehlt")

        monkeypatch.setattr(webauthn_service, "verify_authentication_response", scheitert)

        antwort = vorlegen(client, passkey(user))

        assert antwort.status_code == 400
        assert not angemeldet(client)
        assert LoginAttempt.objects.filter(email=user.email, was_successful=False).count() == 1
        assert SecurityAuditLog.objects.filter(event="login_failed", user_ref=user.pk).exists()

    def test_passkey_eines_anderen_kontos(self, client: Client, monkeypatch: Any) -> None:
        schluessel = passkey(konto())
        fremd = konto("fremd@example.org")
        pruefung_gelingt(monkeypatch)
        beleg = post_json(client, "accounts:passkey_options").json()["beleg"]
        antwort_des_geraets = {"userHandle": bytes_to_base64url(fremd.pk.bytes)}

        antwort = post_json(
            client,
            "accounts:passkey_login",
            {"credential": {"id": schluessel.credential_id, "response": antwort_des_geraets}, "beleg": beleg},
        )

        assert antwort.status_code == 400
        assert not angemeldet(client)

    def test_deaktiviertes_konto(self, client: Client, monkeypatch: Any) -> None:
        schluessel = passkey(konto(is_active=False))
        pruefung_gelingt(monkeypatch)

        assert vorlegen(client, schluessel).status_code == 400
        assert not angemeldet(client)

    def test_konto_eines_anmeldedienstes(self, client: Client, monkeypatch: Any) -> None:
        schluessel = passkey(konto())
        pruefung_gelingt(monkeypatch)
        monkeypatch.setattr(anbindungen, "anmeldedienst", lambda user: "Stadt-Login")

        antwort = vorlegen(client, schluessel)

        assert antwort.status_code == 403
        assert "Stadt-Login" in antwort.json()["error"]
        assert "mit Passkey" in antwort.json()["error"]
        assert not angemeldet(client)

    def test_abgelaufene_demo(self, client: Client, monkeypatch: Any) -> None:
        schluessel = passkey(konto())
        pruefung_gelingt(monkeypatch)
        abgelaufene_demo(monkeypatch)

        antwort = vorlegen(client, schluessel)

        assert antwort.status_code == 403
        assert "Demo" in antwort.json()["error"]
        assert not angemeldet(client)

    @pytest.mark.parametrize("merkmal", [False, None])
    def test_schluessel_ohne_bekannte_pruefung_der_person_meldet_nicht_an(
        self, client: Client, monkeypatch: Any, merkmal: bool | None
    ) -> None:
        """
        Ein Schlüssel ohne PIN lässt sich nach einem Diebstahl mit einer neuen PIN versehen. Dass das Gerät die Person
        in dieser Anmeldung geprüft hat, reicht deshalb nicht: Das Konto muss ihn schon so benutzt haben.
        """
        user = konto()
        schluessel = passkey(user, ohne_passwort=merkmal)
        aufruf = pruefung_gelingt(monkeypatch)

        antwort = vorlegen(client, schluessel)

        assert antwort.status_code == 400
        assert "einmal mit Passwort oder Anmeldelink" in antwort.json()["error"]
        assert not angemeldet(client)
        assert not aufruf, "abgewiesen vor der Signaturprüfung"
        schluessel.refresh_from_db()
        assert schluessel.standalone_login is merkmal
        assert LoginAttempt.objects.filter(email=user.email, was_successful=False).count() == 1

    @pytest.mark.parametrize(
        ("merkmal", "person_geprueft", "danach"),
        [(None, True, True), (None, False, None), (False, True, False), (True, False, True)],
    )
    def test_zweiter_schritt_mit_pruefung_der_person_schaltet_frei(
        self, client: Client, monkeypatch: Any, merkmal: bool | None, person_geprueft: bool, danach: bool | None
    ) -> None:
        """Nach Passwort oder Anmeldelink ist das Konto ausgewiesen: Prüft das Gerät dann die Person, gilt der Schlüssel."""
        user = konto()
        schluessel = passkey(user, ohne_passwort=merkmal)
        pruefung_gelingt(monkeypatch, person_geprueft=person_geprueft)
        client.post(reverse("accounts:login"), {"email": user.email, "password": PASSWORT})
        assert post_json(client, "accounts:webauthn_login_options").status_code == 200

        antwort = post_json(client, "accounts:webauthn_login", {"credential": {"id": schluessel.credential_id}})

        assert antwort.status_code == 200, antwort.content
        assert angemeldet(client)
        schluessel.refresh_from_db()
        assert schluessel.standalone_login is danach

    def test_sperre_nach_fehlversuchen(self, client: Client, monkeypatch: Any) -> None:
        pruefung_gelingt(monkeypatch)
        for _ in range(5):
            beleg = post_json(client, "accounts:passkey_options").json()["beleg"]
            post_json(client, "accounts:passkey_login", {"credential": {"id": "unbekannt"}, "beleg": beleg})

        antwort = vorlegen(client, passkey(konto()))

        assert antwort.status_code == 429
        assert not angemeldet(client)
        assert SecurityAuditLog.objects.filter(event="login_throttled").count() == 1

    def test_ziel_nur_auf_derselben_adresse(self, client: Client, monkeypatch: Any) -> None:
        schluessel = passkey(konto())
        pruefung_gelingt(monkeypatch)

        antwort = vorlegen(client, schluessel, next="https://boese.example/")

        assert antwort.status_code == 200
        assert "boese.example" not in antwort.json()["redirect"]


class TestPasskeyRegistrierung:
    @pytest.mark.parametrize(
        ("ergebnisse", "geprueft", "erwartet"),
        [
            ({"credProps": {"rk": True}}, True, True),
            ({"credProps": {"rk": False}}, True, False),
            ({"credProps": {"rk": True}}, False, False),
            ({}, True, None),
        ],
    )
    def test_merkt_ob_der_schluessel_ohne_passwort_anmeldet(
        self, client: Client, monkeypatch: Any, ergebnisse: dict[str, Any], geprueft: bool, erwartet: bool | None
    ) -> None:
        user = konto()
        client.force_login(user)
        assert post_json(client, "accounts:webauthn_register_options").status_code == 200, "ohne Authenticator-App"
        monkeypatch.setattr(
            webauthn_service,
            "verify_registration_response",
            lambda **kwargs: SimpleNamespace(
                credential_id=b"neu",
                credential_public_key=b"public-key",
                sign_count=0,
                aaguid="",
                credential_device_type=SimpleNamespace(value="multi_device"),
                credential_backed_up=True,
                user_verified=geprueft,
            ),
        )

        antwort = post_json(
            client,
            "accounts:webauthn_register",
            {"credential": {"id": "x", "clientExtensionResults": ergebnisse}, "name": "Laptop"},
        )

        assert antwort.status_code == 200, antwort.content
        assert WebAuthnCredential.objects.get(user=user).standalone_login is erwartet

    def test_hinzufuegen_nur_kurz_nach_der_anmeldung(self, client: Client) -> None:
        """Eine offene Sitzung allein (unbeaufsichtigter Browser, abgegriffenes Cookie) hinterlegt keinen Passkey."""
        client.force_login(konto())
        seite = reverse("accounts:security_keys")
        assert "data-webauthn-register" in client.get(seite).content.decode()

        sitzung = client.session
        sitzung[reauth.LOGIN_TIME_KEY] = int(time.time()) - views_webauthn.REGISTRATION_FRESH_SECONDS - 60
        sitzung.save()

        antwort = post_json(client, "accounts:webauthn_register_options")
        assert antwort.status_code == 403
        assert "erneut an" in antwort.json()["error"]
        inhalt = client.get(seite + "?next=/insight/").content.decode()
        assert "data-webauthn-register" not in inhalt
        assert "Erneut anmelden" in inhalt
        assert "erneut=1" in inhalt
        assert "next=%2Faccounts%2Fsicherheitsschluessel%2F%3Fnext%3D%2Finsight%2F" in inhalt

    def test_erneute_anmeldung_macht_die_sitzung_wieder_frisch(self, client: Client) -> None:
        user = konto()
        client.force_login(user)
        sitzung = client.session
        del sitzung[reauth.LOGIN_TIME_KEY]
        sitzung.save()
        assert post_json(client, "accounts:webauthn_register_options").status_code == 403

        seite = client.get(reverse("accounts:login") + "?erneut=1")
        assert seite.status_code == 200, "angemeldet zeigt die Anmeldeseite nur mit dem Wunsch nach erneuter Anmeldung"
        client.post(reverse("accounts:login"), {"email": user.email, "password": PASSWORT})

        assert post_json(client, "accounts:webauthn_register_options").status_code == 200

    def test_hinzufuegen_nur_mit_bestaetigter_adresse(self, client: Client) -> None:
        """
        Wer ein Konto mit fremder Adresse anlegt, hinterlegt keinen Passkey, der bleibt, wenn die Inhaberin des
        Postfachs das Passwort neu setzt.
        """
        client.force_login(konto(email_verified=False))

        antwort = post_json(client, "accounts:webauthn_register_options")

        assert antwort.status_code == 403
        assert "Bestätige zuerst" in antwort.json()["error"]
        inhalt = client.get(reverse("accounts:security_keys")).content.decode()
        assert "data-webauthn-register" not in inhalt
        assert "Bestätige zuerst deine E-Mail-Adresse" in inhalt
        # Der Weg dorthin ist die eigene Seite zum Bestätigen (test_adresse_bestaetigen.py)
        assert reverse("accounts:adresse_bestaetigen") in inhalt

    def test_ohne_optionen_keine_registrierung(self, client: Client, monkeypatch: Any) -> None:
        """Die Sperre sitzt bei den Optionen: Ohne sie gibt es keine Challenge, also auch keinen neuen Schlüssel."""
        user = konto(email_verified=False)
        client.force_login(user)
        monkeypatch.setattr(webauthn_service, "verify_registration_response", lambda **kwargs: pytest.fail("geprüft"))

        antwort = post_json(client, "accounts:webauthn_register", {"credential": {"id": "x"}, "name": "Fremd"})

        assert antwort.status_code == 400
        assert not WebAuthnCredential.objects.filter(user=user).exists()

    def test_konto_der_betreiberin_gilt_als_bestaetigt(self, client: Client) -> None:
        """Sonst käme ein an der Kommandozeile angelegtes Konto nicht an die Schlüssel, die es registrieren muss."""
        user = User.objects.create_superuser(email="betrieb@example.org", password=PASSWORT)  # type: ignore[no-untyped-call]
        assert user.email_verified
        client.force_login(user)

        assert post_json(client, "accounts:webauthn_register_options").status_code == 200

    def test_abschalten_der_app_laesst_passkeys_stehen(self) -> None:
        user = konto()
        app_einrichten(user)
        passkey(user)

        assert TwoFactorService().disable_2fa(user)

        assert not TwoFactorDevice.objects.filter(user=user).exists()
        assert WebAuthnCredential.objects.filter(user=user).count() == 1


class TestPasskeySchuetztJedenWeg:
    def test_passwort_allein_reicht_nicht_mehr(self, client: Client) -> None:
        user = konto()
        passkey(user)

        antwort = client.post(reverse("accounts:login"), {"email": user.email, "password": PASSWORT})

        assert antwort.status_code == 302
        assert antwort["Location"] == reverse("accounts:login_2fa")
        assert not angemeldet(client)
        seite = client.get(reverse("accounts:login_2fa")).content.decode()
        assert "Mit Sicherheitsschlüssel anmelden" in seite
        assert 'name="code"' not in seite, "ohne Authenticator-App gibt es keinen Code"

    def test_mit_app_bleibt_der_code_als_zweiter_weg(self, client: Client) -> None:
        user = konto()
        app_einrichten(user)
        passkey(user)

        client.post(reverse("accounts:login"), {"email": user.email, "password": PASSWORT})

        assert 'name="code"' in client.get(reverse("accounts:login_2fa")).content.decode()


class TestProfilSicherheit:
    def test_passkey_ohne_app_zeigt_das_konto_als_geschuetzt(self, org: Any, make_member: Any, client_for: Any) -> None:
        """Die Anmeldung verlangt den Schlüssel schon; „Nicht aktiv“ wäre falsch."""
        mitglied = make_member(org, ["dashboard.view"], email="mitglied@example.org")
        adresse = reverse("work:security", kwargs={"org_slug": org.slug})
        browser = client_for(mitglied.user)

        ohne = browser.get(adresse).content.decode()
        assert "2FA einrichten" in ohne
        assert "Passkey oder Sicherheitsschlüssel geschützt" not in ohne

        passkey(mitglied.user)
        mit = browser.get(adresse).content.decode()

        assert "Authenticator-App einrichten" in mit
        assert "verlangt Work Ihren Passkey oder Sicherheitsschlüssel" in mit
        assert "Nicht aktiv" not in mit
        assert ">Inaktiv<" not in mit


# ---------------------------------------------------------------- Anmeldelink per E-Mail


def anfordern(client: Client, adresse: str = ADRESSE, **angaben: Any) -> Any:
    return client.post(reverse("accounts:login_link_request"), {"email": adresse, **angaben})


def link_aus_der_mail(nummer: int | None = None) -> str:
    """Link aus der einzigen Mail; mit ``nummer`` aus dieser von mehreren."""
    if nummer is None:
        [nachricht] = django_mail.outbox
    else:
        nachricht = django_mail.outbox[nummer]
    treffer = re.search(r"https?://[^/\s]+(/accounts/login/link/\S+)", str(nachricht.body))
    assert treffer, nachricht.body
    return treffer.group(1)


def eigener_link(client: Client, user: User) -> str:
    """Gültiger Link für ``user``, als hätte dieser Browser ihn angefordert (ohne Mail)."""
    sitzung = client.session
    sitzung[anmeldelink.BROWSER_SESSION_KEY] = ["dieser-browser"]
    sitzung.save()
    return anmeldelink.pfad(user, "dieser-browser")


class TestAnmeldelink:
    def test_link_zeigt_auf_die_installation_nicht_auf_den_host_der_anfrage(
        self, client: Client, settings: Any
    ) -> None:
        """Wer den Link unter einem selbst gewählten Namen anfordert, bringt diesen Namen nicht in die Mail."""
        settings.SITE_URL = "https://mandari.example"
        settings.ALLOWED_HOSTS = ["testserver", ".mandari.example"]
        konto()

        client.post(reverse("accounts:login_link_request"), {"email": ADRESSE}, HTTP_HOST="testserver:8443")

        [nachricht] = django_mail.outbox
        assert "https://mandari.example/accounts/login/link/" in str(nachricht.body)
        assert "testserver" not in str(nachricht.body)

    def test_anmeldeseite_bietet_beide_wege(self, client: Client) -> None:
        seite = client.get(reverse("accounts:login")).content.decode()
        assert "Mit Passkey anmelden" in seite
        assert "Anmeldelink per E-Mail" in seite
        assert reverse("accounts:login_link_request") in seite
        assert 'autocomplete="username webauthn"' in seite

    def test_mail_mit_link_und_gleiche_antwort_fuer_jede_adresse(self, client: Client) -> None:
        konto()

        mit_konto = anfordern(client)
        ohne_konto = anfordern(Client(), "niemand@example.org")

        assert mit_konto.status_code == ohne_konto.status_code == 302
        assert mit_konto["Location"] == ohne_konto["Location"] == reverse("accounts:login_link_sent")
        [nachricht] = django_mail.outbox
        assert nachricht.to == [ADRESSE]
        assert "15 Minuten" in nachricht.body
        assert ADRESSE in client.get(mit_konto["Location"]).content.decode()

    def test_versand_als_auftrag_ohne_adresse_im_journal(self, client: Client, settings: Any) -> None:
        """Mit dem Journal der Aufträge geht die Mail erst im Worker hinaus; der Auftrag nennt nur das Konto."""
        from apps.events.models import Task as Auftrag
        from apps.events.task_runner import run_pending

        settings.TASKS = {
            "default": {**settings.TASKS["default"], "BACKEND": "apps.events.tasks_backend.JournalBackend"}
        }
        user = konto()

        anfordern(client)

        assert not django_mail.outbox, "die Mail ging noch in der Anfrage hinaus"
        [auftrag] = Auftrag.objects.filter(task_path="apps.accounts.anmeldelink.link_senden")
        assert auftrag.queue == "mail"
        assert str(user.pk) in json.dumps(auftrag.args)
        assert ADRESSE not in json.dumps(auftrag.args)

        run_pending()

        [nachricht] = django_mail.outbox
        assert nachricht.to == [ADRESSE]
        assert client.post(link_aus_der_mail()).status_code == 302

    def test_auftrag_sendet_nicht_an_ein_inzwischen_gesperrtes_konto(self) -> None:
        user = konto()
        user.is_active = False
        user.save(update_fields=["is_active"])

        assert anmeldelink.link_senden.call(str(user.pk), "https://mandari.example", "b") is False
        assert not django_mail.outbox

    def test_scheitert_die_uebergabe_scheitert_der_auftrag(self, client: Client, monkeypatch: Any) -> None:
        """Der Worker wiederholt einen gescheiterten Auftrag, mit einem neuen Link. Die Seite bleibt davon unberührt."""
        user = konto()

        def scheitert(**kwargs: Any) -> bool:
            raise RuntimeError("Postausgang nicht erreichbar")

        monkeypatch.setattr(mail, "send", scheitert)

        with pytest.raises(RuntimeError):
            anmeldelink.link_senden.call(str(user.pk), "http://testserver", "b")
        assert anfordern(client)["Location"] == reverse("accounts:login_link_sent")

    def test_abgewiesene_anfrage_gibt_ihren_platz_zurueck(self, client: Client) -> None:
        """
        Das Kontingent wird erst belegt und dann verglichen (gleichzeitige Anfragen überschreiten es so nicht). Eine
        Anfrage über der Grenze je Adresse gibt den Platz je IP-Adresse zurück.
        """
        konto()
        for _ in range(anmeldelink.MAILS_PER_ADDRESS_PER_HOUR + 4):
            anfordern(client)
        assert len(django_mail.outbox) == anmeldelink.MAILS_PER_ADDRESS_PER_HOUR
        django_mail.outbox.clear()

        for nummer in range(anmeldelink.MAILS_PER_IP_PER_HOUR):
            konto(f"person{nummer}@example.org")
            anfordern(client, f"person{nummer}@example.org")

        frei = anmeldelink.MAILS_PER_IP_PER_HOUR - anmeldelink.MAILS_PER_ADDRESS_PER_HOUR
        assert len(django_mail.outbox) == frei

    def test_zaehler_der_gerade_ablaeuft_laesst_keine_anfrage_ungezaehlt(self, monkeypatch: Any) -> None:
        """
        Der Zähler läuft zwischen Anlegen und Erhöhen ab, und eine andere Anfrage legt ihn inzwischen neu an: Der
        Versuch beginnt von vorn und zählt mit, statt als Erster zu gelten.
        """
        from apps.accounts import views

        cache.set("zaehler", 1, 60)
        echt = cache.incr
        aufrufe: list[str] = []

        def erst_abgelaufen(key: str, delta: int = 1) -> int:
            aufrufe.append(key)
            if len(aufrufe) == 1:
                raise ValueError("abgelaufen")
            return int(echt(key, delta))

        monkeypatch.setattr(cache, "incr", erst_abgelaufen)

        assert views._platz_belegen("zaehler", 60) == 2
        assert len(aufrufe) == 2

    def test_zaehler_der_sich_nicht_belegen_laesst_weist_ab(self, client: Client, monkeypatch: Any) -> None:
        konto()
        cache.set("zaehler", 1, 60)

        def immer_abgelaufen(key: str, delta: int = 1) -> int:
            raise ValueError("abgelaufen")

        monkeypatch.setattr(cache, "incr", immer_abgelaufen)
        from apps.accounts import views

        assert views._platz_belegen("zaehler", 60) is None
        monkeypatch.setattr(views, "_platz_belegen", lambda key, dauer: None)
        assert anfordern(client)["Location"] == reverse("accounts:login_link_sent")
        assert not django_mail.outbox

    def test_link_meldet_erst_mit_dem_knopf_an(self, client: Client) -> None:
        user = konto()
        anfordern(client)
        link = link_aus_der_mail()

        seite = client.get(link)

        assert seite.status_code == 200
        assert ADRESSE in seite.content.decode()
        assert seite["Referrer-Policy"] == "same-origin"
        assert not angemeldet(client), "ein Abruf (Link-Prüfer im Mailprogramm) meldet nicht an"

        antwort = client.post(link)

        assert antwort.status_code == 302
        assert angemeldet(client)
        assert anmeldelink.BROWSER_SESSION_KEY not in client.session, "die Kennung des eingelösten Links ist vergessen"
        assert SecurityAuditLog.objects.get(event="login", user_ref=user.pk).details == {"grund": anmeldelink.GRUND}
        assert LoginAttempt.objects.filter(email=ADRESSE, was_successful=True).exists()

    def test_unbestaetigte_adresse_oeffnet_kein_konto(self, client: Client) -> None:
        """
        Jemand hat das Konto mit einer fremden Adresse und eigenem Passwort angelegt. Der Link meldet die Inhaberin
        des Postfachs dort nicht an und bestätigt die Adresse nicht: Das Passwort der anderen Person gälte weiter.
        """
        user = konto(email_verified=False)

        assert anfordern(client)["Location"] == reverse("accounts:login_link_sent")
        assert anmeldelink.link_senden.call(str(user.pk), "http://testserver", "b") is False
        assert not django_mail.outbox

        link = eigener_link(client, user)
        assert client.get(link).status_code == 410
        assert client.post(link).status_code == 410
        assert not angemeldet(client)
        user.refresh_from_db()
        assert not user.email_verified

    def test_einloesen_gelingt_nur_einmal(self) -> None:
        user = konto()

        assert anmeldelink.einloesen(user, "wert") is True
        assert anmeldelink.einloesen(user, "wert") is False, "auch zwei Anfragen zur selben Zeit lösen nur einmal ein"

    def test_link_gilt_einmal(self, client: Client) -> None:
        konto()
        anfordern(client)
        link = link_aus_der_mail()

        assert client.post(link).status_code == 302
        assert client.post(link).status_code == 410
        zweiter = Client()

        assert zweiter.get(link).status_code == 410
        assert zweiter.post(link).status_code == 410
        assert not angemeldet(zweiter)

    def test_link_laeuft_ab(self, client: Client, monkeypatch: Any) -> None:
        konto()
        anfordern(client)
        link = link_aus_der_mail()
        monkeypatch.setattr(anmeldelink, "GUELTIG_SEKUNDEN", -1)

        antwort = client.post(link)

        assert antwort.status_code == 410
        assert "gilt nicht mehr" in antwort.content.decode()
        assert not angemeldet(client)

    def test_neues_passwort_macht_den_link_ungueltig(self, client: Client) -> None:
        user = konto()
        anfordern(client)
        link = link_aus_der_mail()
        user.set_password("Ganz-anderes-Passwort-2027!")
        user.save()

        assert client.post(link).status_code == 410

    def test_link_ersetzt_nie_den_zweiten_faktor(self, client: Client) -> None:
        user = konto()
        secret = app_einrichten(user)
        anfordern(client)
        link = link_aus_der_mail()

        antwort = client.post(link)

        assert antwort["Location"] == reverse("accounts:login_2fa")
        assert not angemeldet(client)
        assert Client().post(link).status_code == 410, "auch vor dem Code ist der Link verbraucht"

        client.post(reverse("accounts:login_2fa"), {"code": aktueller_code(secret)})

        assert angemeldet(client)
        assert SecurityAuditLog.objects.get(event="login", user_ref=user.pk).details == {"grund": anmeldelink.GRUND}

    def test_link_ersetzt_nie_den_passkey(self, client: Client) -> None:
        passkey(konto())
        anfordern(client)

        antwort = client.post(link_aus_der_mail())

        assert antwort["Location"] == reverse("accounts:login_2fa")
        assert not angemeldet(client)

    def test_pflicht_ohne_faktor_fuehrt_zur_einrichtung(self, client: Client) -> None:
        konto(is_staff=True)
        anfordern(client)

        antwort = client.post(link_aus_der_mail())

        assert antwort["Location"] == reverse("accounts:two_factor_enroll")
        assert not angemeldet(client)

    def test_ziel_bleibt_im_browser_der_den_link_angefordert_hat(self, client: Client) -> None:
        konto()
        anfordern(client, next="/insight/")
        link = link_aus_der_mail()
        assert "insight" not in django_mail.outbox[0].body, "das Ziel reist nicht in der Mail"

        assert client.post(link)["Location"] == "/insight/"
        assert "anmeldelink_ziel" not in client.session

    def test_link_gilt_nur_im_browser_der_ihn_angefordert_hat(self, client: Client) -> None:
        """Ein abgeflossener Link (weitergeleitete Mail, fremdes Protokoll) meldet auf einem anderen Gerät niemanden an."""
        konto()
        anfordern(client)
        link = link_aus_der_mail()
        fremder_browser = Client()

        seite = fremder_browser.get(link)
        knopf = fremder_browser.post(link, {"next": "/insight/"})

        assert seite.status_code == knopf.status_code == 403
        assert "Link gilt in diesem Browser nicht" in seite.content.decode()
        assert seite["Referrer-Policy"] == "same-origin"
        assert not angemeldet(fremder_browser)
        # Der Versuch verbraucht nichts: Im richtigen Browser gilt der Link weiter
        assert client.post(link).status_code == 302
        assert angemeldet(client)

    def test_anderer_browser_fordert_dort_einen_neuen_link_an(self, client: Client) -> None:
        """Am Rechner angefordert, die Mail am Handy geöffnet: Die Seite schickt einen Link, der am Handy gilt."""
        konto()
        anfordern(client)
        alter = link_aus_der_mail()
        handy = Client()
        seite = handy.get(alter).content.decode()
        assert 'name="neu"' in seite
        assert 'name="email"' not in seite

        antwort = handy.post(alter, {"neu": "1"})

        assert antwort["Location"] == reverse("accounts:login_link_sent")
        assert len(django_mail.outbox) == 2
        neuer = link_aus_der_mail(-1)
        assert handy.post(neuer).status_code == 302
        assert angemeldet(handy)
        # Der erste Link bleibt für seinen Browser gültig, bis sich das Konto anmeldet; danach gilt er nicht mehr
        assert client.get(alter).status_code == 410

    def test_neuer_link_haengt_am_vorgelegten_link_nicht_am_kontingent_der_adresse(self, client: Client) -> None:
        """Wer für eine fremde Adresse Links anfordert, sperrt die Inhaberin nicht aus: Jede Mail holt ihr einen."""
        konto()
        fremder = Client()
        for _ in range(anmeldelink.MAILS_PER_ADDRESS_PER_HOUR):
            anfordern(fremder)
        anfordern(client)
        voll = anmeldelink.MAILS_PER_ADDRESS_PER_HOUR
        assert len(django_mail.outbox) == voll, "das Kontingent der Adresse ist aufgebraucht"
        fremd_angefordert = link_aus_der_mail(0)

        client.post(fremd_angefordert, {"neu": "1"})
        client.post(fremd_angefordert, {"neu": "1"})

        assert len(django_mail.outbox) == voll + 1, "je vorgelegtem Link genau ein neuer"
        assert client.post(link_aus_der_mail(-1)).status_code == 302
        assert angemeldet(client)

    def test_wiederholtes_anfordern_laesst_den_verschickten_link_gelten(self, client: Client) -> None:
        """Mehrmals geklickt: Es bleibt bei einer Mail, und ihr Link gilt in diesem Browser weiter."""
        konto()
        anfordern(client)
        alter = link_aus_der_mail()
        handy = Client()

        for _ in range(anmeldelink.BROWSER_HOECHSTENS + 1):
            handy.post(alter, {"neu": "1"})

        assert len(django_mail.outbox) == 2
        assert handy.post(link_aus_der_mail(-1)).status_code == 302
        assert angemeldet(handy)

    def test_gescheiterter_auftrag_gibt_die_vormerkung_zurueck(self, client: Client, monkeypatch: Any) -> None:
        """Kommt der Auftrag nicht zustande, sendet der nächste Versuch mit demselben Link wieder."""
        konto()
        anfordern(client)
        alter = link_aus_der_mail()
        handy = Client()

        def scheitert(*args: Any) -> Any:
            raise RuntimeError("Journal nicht erreichbar")

        with monkeypatch.context() as ersatz:
            ersatz.setattr(anmeldelink, "link_senden", SimpleNamespace(enqueue=scheitert))
            handy.post(alter, {"neu": "1"})
        assert len(django_mail.outbox) == 1

        handy.post(alter, {"neu": "1"})

        assert len(django_mail.outbox) == 2
        assert handy.post(link_aus_der_mail(-1)).status_code == 302

    def test_neuer_link_nur_mit_gueltigem_link_und_innerhalb_der_grenze_je_ip(self, client: Client) -> None:
        konto()
        anfordern(client)
        alter = link_aus_der_mail()
        kaputt = alter.rstrip("/")[:-1] + ("b" if alter.rstrip("/").endswith("a") else "a") + "/"

        assert Client().post(kaputt, {"neu": "1"}).status_code == 410
        assert len(django_mail.outbox) == 1

        handy = Client()
        anfrage = handy.get(alter).wsgi_request
        cache.set(f"login-link:ip:{client_ip(anfrage)}", anmeldelink.MAILS_PER_IP_PER_HOUR, 60)
        antwort = handy.post(alter, {"neu": "1"})

        assert antwort["Location"] == reverse("accounts:login_link_sent"), "dieselbe Antwort, nur ohne Versand"
        assert len(django_mail.outbox) == 1
        assert not angemeldet(handy)

    def test_kennung_eines_anderen_browsers_laesst_sich_nicht_einsetzen(self, client: Client) -> None:
        """Die Signatur schließt die Kennung ein: Mit der eigenen Kennung im fremden Link gilt er nicht."""
        konto()
        anfordern(client)
        link = link_aus_der_mail()
        fremder_browser = Client()
        anfordern(fremder_browser, "niemand@example.org")
        [eigene] = fremder_browser.session[anmeldelink.BROWSER_SESSION_KEY]
        teile = link.strip("/").split("/")
        teile[-2] = eigene

        antwort = fremder_browser.post("/" + "/".join(teile) + "/")

        assert antwort.status_code == 410
        assert not angemeldet(fremder_browser)

    def test_sitzung_merkt_nur_die_juengsten_kennungen(self, client: Client) -> None:
        konto()
        for _ in range(anmeldelink.BROWSER_HOECHSTENS + 1):
            cache.clear()
            anfordern(client)

        assert len(client.session[anmeldelink.BROWSER_SESSION_KEY]) == anmeldelink.BROWSER_HOECHSTENS
        assert client.get(link_aus_der_mail(0)).status_code == 403, "der älteste Link gilt hier nicht mehr"
        assert client.get(link_aus_der_mail(-1)).status_code == 200

    def test_ziel_fuer_ein_anderes_konto_gilt_nicht(self, client: Client) -> None:
        konto()
        anderes = konto("andere@example.org")
        anfordern(client, next="/insight/")
        [kennung] = client.session[anmeldelink.BROWSER_SESSION_KEY]

        assert client.post(anmeldelink.pfad(anderes, kennung))["Location"] != "/insight/"

    def test_ziel_ausserhalb_der_installation_wird_verworfen(self, client: Client) -> None:
        konto()
        anfordern(client, next="https://boese.example/")

        assert "boese.example" not in django_mail.outbox[0].body
        assert "boese.example" not in client.post(link_aus_der_mail())["Location"]

    def test_hoechstens_zehn_mails_je_ip_adresse_und_stunde(self, client: Client) -> None:
        for nummer in range(anmeldelink.MAILS_PER_IP_PER_HOUR + 2):
            konto(f"person{nummer}@example.org")
            anfordern(client, f"person{nummer}@example.org")

        assert len(django_mail.outbox) == anmeldelink.MAILS_PER_IP_PER_HOUR

    def test_hoechstens_drei_mails_je_adresse_und_stunde(self, client: Client) -> None:
        konto()

        antworten = [anfordern(client) for _ in range(5)]

        assert {antwort["Location"] for antwort in antworten} == {reverse("accounts:login_link_sent")}
        assert len(django_mail.outbox) == anmeldelink.MAILS_PER_ADDRESS_PER_HOUR

    def test_ohne_adresse_ein_hinweis_auf_der_anmeldeseite(self, client: Client) -> None:
        antwort = anfordern(client, "keine-adresse", next="/insight/")

        assert antwort.status_code == 302
        assert antwort["Location"].startswith(reverse("accounts:login") + "?hinweis=link-adresse")
        assert "next=%2Finsight%2F" in antwort["Location"]
        assert "Gib zuerst deine E-Mail-Adresse ein" in client.get(antwort["Location"]).content.decode()
        assert not django_mail.outbox

    def test_hinweis_zeigt_nur_festen_text(self, client: Client) -> None:
        seite = client.get(reverse("accounts:login") + "?hinweis=<script>alert(1)</script>").content.decode()
        assert "alert(1)" not in seite

    @pytest.mark.parametrize("hindernis", ["deaktiviert", "anmeldedienst", "unbestaetigt", "demo"])
    def test_kein_link_fuer_konten_die_sich_so_nicht_anmelden(
        self, client: Client, monkeypatch: Any, hindernis: str
    ) -> None:
        konto(is_active=hindernis != "deaktiviert", email_verified=hindernis != "unbestaetigt")
        if hindernis == "anmeldedienst":
            monkeypatch.setattr(anbindungen, "anmeldedienst", lambda user: "Stadt-Login")
        if hindernis == "demo":
            abgelaufene_demo(monkeypatch)

        antwort = anfordern(client)

        assert antwort["Location"] == reverse("accounts:login_link_sent")
        assert not django_mail.outbox

    def test_hindernis_nach_dem_versand(self, client: Client, monkeypatch: Any) -> None:
        konto()
        anfordern(client)
        link = link_aus_der_mail()
        monkeypatch.setattr(anbindungen, "anmeldedienst", lambda user: "Stadt-Login")

        antwort = client.post(link)

        assert antwort.status_code == 410
        assert "Stadt-Login" in antwort.content.decode()
        assert not angemeldet(client)

    def test_abgeschaltet(self, client: Client, settings: Any) -> None:
        user = konto()
        link = eigener_link(client, user)
        settings.LOGIN_LINK_ENABLED = False

        assert anfordern(client).status_code == 404
        assert client.get(reverse("accounts:login_link_sent")).status_code == 404
        assert client.post(link).status_code == 404
        seite = client.get(reverse("accounts:login")).content.decode()
        assert "Anmeldelink per E-Mail" not in seite
        assert "Mit Passkey anmelden" in seite, "der Passkey hängt nicht am Schalter"

    def test_ohne_einstellung_ist_der_link_aus(self, settings: Any) -> None:
        """Der Link soll das Passwort ablösen, nicht neben ihm stehen: Er geht erst mit dessen Ende an."""
        del settings.LOGIN_LINK_ENABLED
        assert anmeldelink.aktiv() is False

    def test_versand_als_auftrag_und_in_der_demo_gesperrt(self) -> None:
        assert anmeldelink.MAILART in mail.ALWAYS_QUEUED
        assert "accounts:login_link_request" in demo.GESPERRT_IN_DER_DEMO

    def test_link_zum_zuruecksetzen_des_passworts_meldet_nicht_an(self, client: Client) -> None:
        from django.contrib.auth.tokens import default_token_generator
        from django.utils.encoding import force_bytes
        from django.utils.http import urlsafe_base64_encode

        user = konto()
        kennung = urlsafe_base64_encode(force_bytes(user.pk))
        eigener_link(client, user)
        fremd = reverse(
            "accounts:login_link_confirm",
            kwargs={"uidb64": kennung, "bindung": "dieser-browser", "token": default_token_generator.make_token(user)},
        )

        assert client.post(fremd).status_code == 410
        assert not angemeldet(client)
