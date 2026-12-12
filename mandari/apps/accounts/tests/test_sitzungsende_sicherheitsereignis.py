# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungen enden bei Sicherheitsereignissen von selbst (Issue #1885).

Ereignisse: zweiter Faktor im Profil abgeschaltet, zweiter Faktor durch die Administration zurückgesetzt, Passwort
per Link neu gesetzt, Konto im Admin gesperrt. Mit den Sitzungen enden ihre Einträge in der Geräteliste, die
Zugänge verbundener Anwendungen (OpenID Connect) und die offenen WebSocket-Verbindungen (Signal ``sessions_ended``).
Nur die Sitzung, aus der die Person den Schritt selbst auslöst, bleibt bestehen.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from importlib import import_module
from io import StringIO
from typing import Any, cast

import pytest
from django.conf import settings
from django.contrib import admin
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client, RequestFactory
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from apps.accounts.admin import UserAdmin
from apps.accounts.models import User, UserSession
from apps.accounts.oidc import audit as oidc_audit
from apps.accounts.oidc import services as oidc_services
from apps.accounts.services import SessionService, TwoFactorService
from apps.accounts.signals import sessions_ended

pytestmark = pytest.mark.django_db

PASSWORT = "Sicheres-Passwort-2026!"
NEUES_PASSWORT = "Noch-sichereres-Passwort-2027!"


@pytest.fixture(autouse=True)
def _umgebung(settings: Any) -> Iterator[None]:
    # Wie in Produktion: Sitzungen im Cache mit Datenbank dahinter. Beendet heißt auch aus dem Cache verschwunden.
    settings.SESSION_ENGINE = "django.contrib.sessions.backends.cached_db"
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def widerrufe(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Auslöser (``by``) jedes Widerrufs aller Anwendungszugänge einer Person."""
    gerufen: list[str] = []
    original = oidc_services.revoke_all_for_user

    def mitschreiben(request: Any, user: Any, *, by: str) -> int:
        gerufen.append(by)
        return original(request, user, by=by)

    monkeypatch.setattr(oidc_services, "revoke_all_for_user", mitschreiben)
    return gerufen


@pytest.fixture
def signale() -> Iterator[list[Any]]:
    """Konten, für die ``sessions_ended`` gesendet wurde (darauf beenden die Consumer ihre Verbindungen)."""
    empfangen: list[Any] = []

    def empfaenger(sender: Any, user: Any, **kwargs: Any) -> None:
        empfangen.append(user.pk)

    sessions_ended.connect(empfaenger, dispatch_uid="test_sitzungsende_sicherheitsereignis")
    yield empfangen
    sessions_ended.disconnect(dispatch_uid="test_sitzungsende_sicherheitsereignis")


def konto(email: str = "person@example.org", **extra: Any) -> User:
    return cast(User, User.objects.create_user(email=email, password=PASSWORT, **extra))  # type: ignore[no-untyped-call]


def anmelden(user: User, ip: str) -> Client:
    client = Client()
    antwort = client.post(reverse("accounts:login"), {"email": user.email, "password": PASSWORT}, REMOTE_ADDR=ip)
    assert antwort.status_code == 302
    assert angemeldet(client)
    return client


def angemeldet(client: Client) -> bool:
    """Was eine Anfrage (oder ein WebSocket) mit diesem Cookie als Sitzung vorfindet."""
    store = import_module(settings.SESSION_ENGINE).SessionStore(session_key=client.session.session_key)
    return "_auth_user_id" in store.load()


def schluessel(client: Client) -> str:
    return str(client.session.session_key)


def zweiten_faktor_einrichten(user: User) -> None:
    dienst = TwoFactorService()
    daten = dienst.setup_2fa(user)
    code = dienst._get_totp_code(daten["secret"], int(time.time() // dienst.TOTP_INTERVAL))
    assert dienst.confirm_2fa(user, code)


# ---------------------------------------------------------------- zweiter Faktor


class TestZweiterFaktorAbgeschaltet:
    def test_andere_sitzungen_enden_eigene_bleibt(self, widerrufe: list[str], signale: list[Any]) -> None:
        user = konto()
        fremd, eigen = anmelden(user, "198.51.100.1"), anmelden(user, "198.51.100.2")
        zweiten_faktor_einrichten(user)

        assert TwoFactorService().disable_2fa(user, except_current=schluessel(eigen))

        assert not angemeldet(fremd)
        assert angemeldet(eigen)
        assert list(UserSession.objects.filter(user=user).values_list("session_key", flat=True)) == [schluessel(eigen)]
        assert widerrufe == [oidc_audit.BY_PERSON]
        assert signale == [user.pk]

    def test_im_profil_endet_alles_ausser_der_abschaltenden_sitzung(self, org: Any) -> None:
        from apps.common.tests.factories import MembershipFactory, RoleFactory

        user = konto()
        rolle = RoleFactory(organization=org, permissions=["dashboard.view"])  # type: ignore[no-untyped-call]
        MembershipFactory(user=user, organization=org, roles=[rolle])  # type: ignore[no-untyped-call]
        fremd, eigen = anmelden(user, "198.51.100.1"), anmelden(user, "198.51.100.2")
        zweiten_faktor_einrichten(user)

        antwort = eigen.post(
            reverse("work:security", kwargs={"org_slug": org.slug}), {"action": "disable_2fa", "password": PASSWORT}
        )

        assert antwort.status_code == 302
        # Frisch gelesen: Das Objekt im Test hält das Gerät aus der Einrichtung im Zwischenspeicher der Relation
        assert not TwoFactorService().is_2fa_enabled(User.objects.get(pk=user.pk))
        assert not angemeldet(fremd)
        assert angemeldet(eigen)

    def test_scheitert_das_sitzungsende_bleibt_der_faktor(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Gemeinsam oder gar nicht: Sonst fände ein neuer Versuch kein Gerät und ließe die Sitzungen stehen."""
        user = konto()
        fremd = anmelden(user, "198.51.100.1")
        zweiten_faktor_einrichten(user)

        def scheitern(*args: Any, **kwargs: Any) -> int:
            raise RuntimeError("Sitzungsspeicher nicht erreichbar")

        monkeypatch.setattr(SessionService, "end_sessions_after_security_event", scheitern)
        with pytest.raises(RuntimeError):
            TwoFactorService().disable_2fa(User.objects.get(pk=user.pk))

        assert TwoFactorService().is_2fa_enabled(User.objects.get(pk=user.pk))
        assert angemeldet(fremd)

    def test_ohne_zweiten_faktor_endet_nichts(self, signale: list[Any]) -> None:
        user = konto()
        fremd = anmelden(user, "198.51.100.1")

        assert not TwoFactorService().disable_2fa(user)

        assert angemeldet(fremd)
        assert signale == []

    def test_zuruecksetzen_durch_administration_beendet_alle_sitzungen(
        self, widerrufe: list[str], signale: list[Any]
    ) -> None:
        user = konto()
        erste, zweite = anmelden(user, "198.51.100.1"), anmelden(user, "198.51.100.2")
        zweiten_faktor_einrichten(user)
        ausgabe = StringIO()

        call_command("reset_two_factor", user.email, "--reason", "Ticket 1", "--yes", stdout=ausgabe)

        assert not angemeldet(erste)
        assert not angemeldet(zweite)
        assert not UserSession.objects.filter(user=user).exists()
        assert widerrufe == [oidc_audit.BY_ADMINISTRATION]
        assert signale == [user.pk]
        assert "beendete Sitzungen 2" in ausgabe.getvalue()


# ---------------------------------------------------------------- Passwort per Link


class TestPasswortPerLink:
    def test_alle_sitzungen_enden_samt_geraeteliste(self, widerrufe: list[str], signale: list[Any]) -> None:
        user = konto()
        alte = anmelden(user, "198.51.100.1")
        assert UserSession.objects.filter(user=user).exists()

        # Der Token hängt an der letzten Anmeldung; die hat sich mit ``anmelden`` geändert
        user.refresh_from_db()
        link = Client()
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        token = default_token_generator.make_token(user)
        formular = link.get(reverse("accounts:password_reset_confirm", kwargs={"uidb64": uid, "token": token}))
        antwort = link.post(formular["Location"], {"new_password1": NEUES_PASSWORT, "new_password2": NEUES_PASSWORT})

        assert antwort.status_code == 302
        assert not angemeldet(alte)
        assert not UserSession.objects.filter(user=user).exists()
        assert widerrufe == [oidc_audit.BY_PASSWORD_CHANGE]
        assert signale == [user.pk]

    def test_angemeldeter_browser_loest_den_link_fuer_das_eigene_konto_ein(self) -> None:
        """Auch seine Sitzung endet; die Antwort leitet trotzdem weiter (kein Fehler beim Speichern der Sitzung)."""
        user = konto()
        browser = anmelden(user, "198.51.100.1")
        user.refresh_from_db()
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        token = default_token_generator.make_token(user)
        formular = browser.get(reverse("accounts:password_reset_confirm", kwargs={"uidb64": uid, "token": token}))
        antwort = browser.post(formular["Location"], {"new_password1": NEUES_PASSWORT, "new_password2": NEUES_PASSWORT})

        assert antwort.status_code == 302
        assert antwort["Location"] == reverse("accounts:password_reset_complete")
        assert "_auth_user_id" not in browser.session
        assert not UserSession.objects.filter(user=user).exists()
        assert User.objects.get(pk=user.pk).check_password(NEUES_PASSWORT)


# ---------------------------------------------------------------- Konto gesperrt


class TestKontoGesperrt:
    class _Formular:
        def __init__(self, geaendert: list[str]) -> None:
            self.changed_data = geaendert

    def _speichern(self, ziel: User, geaendert: list[str]) -> None:
        verwaltung = konto("admin@example.org", is_staff=True, is_superuser=True)
        anfrage = RequestFactory().post("/admin/accounts/user/")
        anfrage.user = verwaltung
        UserAdmin(User, admin.site).save_model(anfrage, ziel, self._Formular(geaendert), change=True)

    def test_sperre_beendet_alle_sitzungen(self, widerrufe: list[str], signale: list[Any]) -> None:
        user = konto()
        erste, zweite = anmelden(user, "198.51.100.1"), anmelden(user, "198.51.100.2")

        user.is_active = False
        self._speichern(user, ["is_active"])

        assert not angemeldet(erste)
        assert not angemeldet(zweite)
        assert not UserSession.objects.filter(user=user).exists()
        assert widerrufe == [oidc_audit.BY_ADMINISTRATION]
        assert signale == [user.pk]

    def test_andere_aenderung_laesst_sitzungen_stehen(self, signale: list[Any]) -> None:
        user = konto()
        sitzung = anmelden(user, "198.51.100.1")

        user.first_name = "Neu"
        self._speichern(user, ["first_name"])

        assert angemeldet(sitzung)
        assert signale == []

    def test_entsperren_beendet_nichts(self, signale: list[Any]) -> None:
        user = konto()
        sitzung = anmelden(user, "198.51.100.1")

        user.is_active = True
        self._speichern(user, ["is_active"])

        assert angemeldet(sitzung)
        assert signale == []
