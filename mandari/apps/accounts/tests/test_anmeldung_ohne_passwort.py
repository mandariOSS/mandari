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

from apps.accounts import anbindungen, anmeldelink, webauthn_service
from apps.accounts.models import LoginAttempt, SecurityAuditLog, TwoFactorDevice, User, WebAuthnCredential
from apps.accounts.oidc import reauth
from apps.accounts.services import TwoFactorService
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
    return cast(User, User.objects.create_user(email=email, password=PASSWORT, **angaben))  # type: ignore[no-untyped-call]


def passkey(user: User, raw_id: bytes = b"passkey-1", sign_count: int = 0) -> WebAuthnCredential:
    return WebAuthnCredential.objects.create(
        user=user,
        name="Laptop",
        credential_id=bytes_to_base64url(raw_id),
        public_key=b"public-key",
        sign_count=sign_count,
        transports=["internal"],
        device_type="multi_device",
    )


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


def pruefung_gelingt(monkeypatch: Any) -> dict[str, Any]:
    """Ersetzt die Signaturprüfung; liefert die Argumente des letzten Aufrufs."""
    aufruf: dict[str, Any] = {}

    def pruefen(**kwargs: Any) -> Any:
        aufruf.update(kwargs)
        return SimpleNamespace(new_sign_count=kwargs["credential_current_sign_count"] + 1)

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

    def test_gilt_als_anmeldung_mit_zweitem_faktor(self, client: Client, monkeypatch: Any) -> None:
        user = konto()
        app_einrichten(user)
        pruefung_gelingt(monkeypatch)

        antwort = vorlegen(client, passkey(user))

        assert antwort.status_code == 200
        assert angemeldet(client), "kein Code mehr nach dem Passkey"
        assert client.session.get(reauth.SECOND_FACTOR_KEY) is True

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


# ---------------------------------------------------------------- Anmeldelink per E-Mail


def anfordern(client: Client, adresse: str = ADRESSE, **angaben: Any) -> Any:
    return client.post(reverse("accounts:login_link_request"), {"email": adresse, **angaben})


def link_aus_der_mail() -> str:
    [nachricht] = django_mail.outbox
    treffer = re.search(r"http://testserver(/accounts/login/link/\S+)", str(nachricht.body))
    assert treffer, nachricht.body
    return treffer.group(1)


class TestAnmeldelink:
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
        assert Client().post(link_aus_der_mail()).status_code == 302

    def test_auftrag_sendet_nicht_an_ein_inzwischen_gesperrtes_konto(self) -> None:
        user = konto()
        user.is_active = False
        user.save(update_fields=["is_active"])

        assert anmeldelink.link_senden.call(str(user.pk), "https://mandari.example") is False
        assert not django_mail.outbox

    def test_link_meldet_erst_mit_dem_knopf_an(self, client: Client) -> None:
        user = konto()
        anfordern(client)
        link = link_aus_der_mail()
        browser = Client()

        seite = browser.get(link)

        assert seite.status_code == 200
        assert ADRESSE in seite.content.decode()
        assert seite["Referrer-Policy"] == "no-referrer"
        assert not angemeldet(browser), "ein Abruf (Link-Prüfer im Mailprogramm) meldet nicht an"

        antwort = browser.post(link)

        assert antwort.status_code == 302
        assert angemeldet(browser)
        user.refresh_from_db()
        assert user.email_verified
        assert SecurityAuditLog.objects.get(event="login", user_ref=user.pk).details == {"grund": anmeldelink.GRUND}
        assert LoginAttempt.objects.filter(email=ADRESSE, was_successful=True).exists()

    def test_link_gilt_einmal(self, client: Client) -> None:
        konto()
        anfordern(client)
        link = link_aus_der_mail()

        assert Client().post(link).status_code == 302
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

    def test_ziel_reist_mit_und_wird_geprueft(self, client: Client) -> None:
        konto()
        anfordern(client, next="/insight/")
        link = link_aus_der_mail()
        assert "next=%2Finsight%2F" in link

        assert client.post(link.split("?")[0], {"next": "/insight/"})["Location"] == "/insight/"

        anfordern(Client(), next="https://boese.example/")
        assert "boese.example" not in django_mail.outbox[-1].body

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

    @pytest.mark.parametrize("hindernis", ["deaktiviert", "anmeldedienst"])
    def test_kein_link_fuer_konten_die_sich_so_nicht_anmelden(
        self, client: Client, monkeypatch: Any, hindernis: str
    ) -> None:
        konto(is_active=hindernis != "deaktiviert")
        if hindernis == "anmeldedienst":
            monkeypatch.setattr(anbindungen, "anmeldedienst", lambda user: "Stadt-Login")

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
        link = anmeldelink.pfad(user)
        settings.LOGIN_LINK_ENABLED = False

        assert anfordern(client).status_code == 404
        assert client.get(reverse("accounts:login_link_sent")).status_code == 404
        assert client.post(link).status_code == 404
        seite = client.get(reverse("accounts:login")).content.decode()
        assert "Anmeldelink per E-Mail" not in seite
        assert "Mit Passkey anmelden" in seite, "der Passkey hängt nicht am Schalter"

    def test_versand_als_auftrag_und_in_der_demo_gesperrt(self) -> None:
        assert anmeldelink.MAILART in mail.ALWAYS_QUEUED
        assert "accounts:login_link_request" in demo.GESPERRT_IN_DER_DEMO

    def test_link_zum_zuruecksetzen_des_passworts_meldet_nicht_an(self, client: Client) -> None:
        from django.contrib.auth.tokens import default_token_generator
        from django.utils.encoding import force_bytes
        from django.utils.http import urlsafe_base64_encode

        user = konto()
        kennung = urlsafe_base64_encode(force_bytes(user.pk))
        fremd = reverse(
            "accounts:login_link_confirm", kwargs={"uidb64": kennung, "token": default_token_generator.make_token(user)}
        )

        assert client.post(fremd).status_code == 410
        assert not angemeldet(client)
