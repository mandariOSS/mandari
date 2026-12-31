# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Nutzungsbedingungen für das Konto (Issue #1953): Wer ein Konto anlegt, stimmt der geltenden Fassung zu; alle anderen
Konten fragt der nächste Seitenaufruf. Ohne eingerichtete Fassung bleibt alles wie bisher.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts import nutzungsbedingungen
from apps.accounts.models import SecurityAuditLog, User
from apps.accounts.tests import oidc_hilfen
from apps.common.tests.factories import MembershipFactory, OrganizationFactory, RoleFactory, UserFactory
from apps.session.models import SessionInvitation, SessionTenant
from apps.tenants.models import UserInvitation
from apps.work.organization.export_service import DsgvoExportService

pytestmark = pytest.mark.django_db

PASSWORT = "Sicheres-Passwort-2026!"
FASSUNG = date(2026, 12, 1)
SEITE: Any = {"HTTP_ACCEPT": "text/html,application/xhtml+xml"}
ZUSTIMMEN = "/accounts/nutzungsbedingungen/"


@pytest.fixture(autouse=True)
def _grundstand(settings: Any) -> Iterator[None]:
    settings.TWO_FACTOR_ENFORCEMENT = False
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def gilt(settings: Any) -> date:
    settings.NUTZUNGSBEDINGUNGEN_FASSUNG = FASSUNG
    return FASSUNG


def _konto(email: str = "eva@example.org", **felder: Any) -> User:
    felder.setdefault("email_verified", True)
    return cast(User, User.objects.create_user(email=email, password=PASSWORT, **felder))  # type: ignore[no-untyped-call]


def _angemeldet(user: User) -> Client:
    client = Client()
    client.force_login(user)
    return client


def _arbeitsbereich(user: User) -> str:
    org = cast(Any, OrganizationFactory)()
    rolle = cast(Any, RoleFactory)(organization=org, is_admin=True)
    cast(Any, MembershipFactory)(user=user, organization=org).roles.add(rolle)
    return reverse("work:dashboard", kwargs={"org_slug": org.slug})


def _eintraege(user: User) -> list[dict[str, Any]]:
    return list(
        SecurityAuditLog.objects.filter(event="terms_accepted", user_ref=user.pk).values_list("details", flat=True)
    )


def _nachweis(email: str) -> User:
    """Konto mit vollständigem Nachweis: Fassung, Zeitpunkt und ein Eintrag im Sicherheitsprotokoll."""
    user = User.objects.mit_email(email).get()
    assert user.terms_version == FASSUNG
    assert user.terms_accepted_at is not None
    assert timezone.now() - user.terms_accepted_at < timedelta(minutes=1)
    assert _eintraege(user) == [{"fassung": "2026-12-01"}]
    return cast(User, user)


# --- Kontoanlage ------------------------------------------------------------------------------------------------------


def _selbst(client: Client | None = None, **weitere: Any) -> Any:
    org = cast(Any, OrganizationFactory)(registration_enabled=True, registration_auto_approve=True)
    return (client or Client()).post(
        reverse("accounts:self_register", kwargs={"org_slug": org.slug}),
        {
            "email": "eva@example.org",
            "first_name": "Eva",
            "last_name": "Muster",
            "password1": PASSWORT,
            "password2": PASSWORT,
            **weitere,
        },
    )


def _einladung(**weitere: Any) -> Any:
    einladung = cast(Any, UserInvitation).create_for_organization(
        organization=cast(Any, OrganizationFactory)(), email="eva@example.org", invited_by=cast(Any, UserFactory)()
    )
    client = Client()
    session = client.session
    session["pending_invitation_token"] = einladung.plain_token
    session.save()
    return client.post(
        reverse("accounts:register"),
        {"first_name": "Eva", "last_name": "Muster", "password1": PASSWORT, "password2": PASSWORT, **weitere},
    )


def _sitzungsdienst(**weitere: Any) -> Any:
    tenant = SessionTenant.objects.create(name="Stadt", slug="stadt")
    einladung = cast(Any, SessionInvitation.create_for_tenant(tenant, "eva@example.org"))
    return Client().post(
        reverse("session:invitation_accept", kwargs={"token": einladung.plain_token}),
        {"first_name": "Eva", "last_name": "Muster", "password": PASSWORT, "password_confirm": PASSWORT, **weitere},
        follow=not weitere,
    )


WEGE = pytest.mark.parametrize("anlegen", [_selbst, _einladung, _sitzungsdienst])


@WEGE
def test_ohne_zustimmung_entsteht_kein_konto(gilt: date, anlegen: Any) -> None:
    antwort = anlegen()

    assert nutzungsbedingungen.FEHLT in antwort.content.decode()
    assert not User.objects.mit_email("eva@example.org").exists()


@WEGE
def test_zustimmung_steht_mit_fassung_und_zeitpunkt_am_konto(gilt: date, anlegen: Any) -> None:
    anlegen(terms="on")

    assert not nutzungsbedingungen.offen(_nachweis("eva@example.org"))


@WEGE
def test_ohne_eingerichtete_fassung_wie_bisher(anlegen: Any) -> None:
    anlegen()

    user = User.objects.mit_email("eva@example.org").get()
    assert (user.terms_version, user.terms_accepted_at) == (None, None)
    assert not _eintraege(user)


def test_seite_zur_kontoanlage_nennt_beide_texte(gilt: date, settings: Any) -> None:
    settings.NUTZUNGSBEDINGUNGEN_URL = "https://example.org/nutzung/"
    settings.DATENSCHUTZ_URL = "https://example.org/datenschutz/"
    org = cast(Any, OrganizationFactory)(registration_enabled=True)
    adresse = reverse("accounts:self_register", kwargs={"org_slug": org.slug})

    seite = Client().get(adresse).content.decode()
    assert 'name="terms"' in seite
    assert 'href="https://example.org/nutzung/"' in seite
    assert 'href="https://example.org/datenschutz/"' in seite

    settings.NUTZUNGSBEDINGUNGEN_FASSUNG = None
    seite = Client().get(adresse).content.decode()
    assert 'name="terms"' not in seite
    assert "nutzung/" not in seite
    assert 'href="https://example.org/datenschutz/"' in seite


def test_vorhandene_adresse_ist_nicht_zu_erkennen(gilt: date) -> None:
    """Auch ohne Häkchen antwortet die Selbstregistrierung für ein bestehendes Konto wie für eine neue Adresse."""
    user = _konto()

    assert nutzungsbedingungen.FEHLT in _selbst().content.decode()
    _selbst(terms="on")

    user.refresh_from_db()
    assert user.terms_version is None


def test_angemeldete_person_ohne_haekchen_im_formular(gilt: date) -> None:
    """Die Selbstregistrierung legt kein Konto an, wenn jemand angemeldet ist; gefragt wird auf der eigenen Seite."""
    user = _konto()
    antwort = _selbst(_angemeldet(user))

    assert nutzungsbedingungen.FEHLT not in antwort.content.decode()
    assert antwort.status_code == 302


# --- Vorhandene Konten ------------------------------------------------------------------------------------------------


def test_naechster_seitenaufruf_fragt_und_fuehrt_zurueck(gilt: date) -> None:
    user = _konto()
    ziel = _arbeitsbereich(user) + "?ansicht=woche"
    client = _angemeldet(user)

    antwort = client.get(ziel, **SEITE)
    assert antwort.status_code == 302
    assert antwort["Location"].startswith(f"{ZUSTIMMEN}?next=")

    seite = client.get(antwort["Location"], **SEITE)
    assert "Für dieses Konto gelten Nutzungsbedingungen" in seite.content.decode()
    assert seite.context["next"] == ziel

    antwort = client.post(ZUSTIMMEN, {"next": ziel})
    assert antwort["Location"] == ziel
    _nachweis(user.email)
    assert client.get(ziel, **SEITE).status_code == 200


def test_zweiter_aufruf_aendert_den_nachweis_nicht(gilt: date) -> None:
    user = _konto()
    client = _angemeldet(user)
    client.post(ZUSTIMMEN)
    vorher = _nachweis(user.email).terms_accepted_at

    client.post(ZUSTIMMEN)

    assert _nachweis(user.email).terms_accepted_at == vorher
    seite = client.get(ZUSTIMMEN, **SEITE).content.decode()
    assert "Zustimmen und weiter" not in seite
    assert "Dieser Fassung wurde am" in seite


def test_neue_fassung_fragt_erneut(gilt: date, settings: Any) -> None:
    user = _konto(terms_version=FASSUNG, terms_accepted_at=timezone.now())
    client = _angemeldet(user)
    ziel = _arbeitsbereich(user)
    assert client.get(ziel, **SEITE).status_code == 200

    settings.NUTZUNGSBEDINGUNGEN_FASSUNG = FASSUNG + timedelta(days=7)

    assert client.get(ziel, **SEITE).status_code == 302
    assert "haben sich geändert" in client.get(ZUSTIMMEN, **SEITE).content.decode()


def test_fassung_gilt_erst_ab_ihrem_tag(settings: Any) -> None:
    user = _konto()
    ziel = _arbeitsbereich(user)
    settings.NUTZUNGSBEDINGUNGEN_FASSUNG = timezone.localdate() + timedelta(days=1)
    assert _angemeldet(user).get(ziel, **SEITE).status_code == 200
    assert _angemeldet(user).get(ZUSTIMMEN, **SEITE).status_code == 404

    settings.NUTZUNGSBEDINGUNGEN_FASSUNG = timezone.localdate()
    assert _angemeldet(user).get(ziel, **SEITE).status_code == 302


def test_eingaben_und_teile_einer_seite_laufen_durch(gilt: date) -> None:
    user = _konto()
    ziel = _arbeitsbereich(user)
    client = _angemeldet(user)

    assert client.get(ziel, HTTP_HX_REQUEST="true", **SEITE).status_code == 200
    assert client.get(ziel, HTTP_ACCEPT="application/json").status_code == 200
    # Abgeschickte Formulare: Die Ansicht antwortet selbst (hier: kein POST vorgesehen), nichts geht verloren
    assert client.post(ziel, **SEITE).status_code == 405


@pytest.mark.parametrize("name", ["accounts:logout", "accounts:security_keys", "accounts:adresse_bestaetigen"])
def test_kontoseiten_bleiben_erreichbar(gilt: date, name: str) -> None:
    antwort = _angemeldet(_konto()).get(reverse(name), **SEITE)

    assert not str(antwort.headers.get("Location", "")).startswith(ZUSTIMMEN)


def test_rechtstexte_auf_derselben_adresse_bleiben_lesbar(gilt: date, settings: Any) -> None:
    settings.NUTZUNGSBEDINGUNGEN_URL = "/insight/nutzung/"

    antwort = _angemeldet(_konto()).get("/insight/nutzung/", **SEITE)

    assert ZUSTIMMEN not in str(antwort.headers.get("Location", ""))


def test_ohne_anmeldung_und_demo_zugang_keine_abfrage(gilt: date, settings: Any) -> None:
    settings.TWO_FACTOR_EXEMPT_EMAIL_DOMAINS = ["demo.example.org"]
    demo = _konto("vorstand@demo.example.org")
    ziel = _arbeitsbereich(demo)

    assert _angemeldet(demo).get(ziel, **SEITE).status_code == 200
    assert "/accounts/login/" in Client().get(ziel, **SEITE)["Location"]
    assert "/accounts/login/" in Client().get(ZUSTIMMEN, **SEITE)["Location"]


def test_rueckweg_bleibt_auf_der_eigenen_adresse(gilt: date) -> None:
    client = _angemeldet(_konto())

    assert client.get(ZUSTIMMEN + "?next=https://boese.example/", **SEITE).context["next"] == ""
    assert client.post(ZUSTIMMEN, {"next": "https://boese.example/"})["Location"] == "/"


def test_zustimmung_vor_dem_zweiten_faktor(gilt: date, settings: Any) -> None:
    settings.TWO_FACTOR_ENFORCEMENT = True
    user = _konto(is_staff=True)
    client = _angemeldet(user)
    ziel = _arbeitsbereich(user)

    assert client.get(ziel, **SEITE)["Location"].startswith(ZUSTIMMEN)
    client.post(ZUSTIMMEN)
    assert client.get(ziel, **SEITE)["Location"].startswith(reverse("accounts:two_factor_enroll"))


# --- Anwendungen, Auskunft, Einstellungen -----------------------------------------------------------------------------


def test_anmeldung_einer_anwendung_fragt_zuerst(gilt: date) -> None:
    user = _konto()
    with oidc_hilfen.eingeschaltet():
        app, _secret = oidc_hilfen.anwendung()
        _verifier, challenge = oidc_hilfen.pkce()
        client = _angemeldet(user)
        mit_seite = client.get("/oauth/authorize/", oidc_hilfen.autorisierung(app, challenge), **SEITE)
        ohne_seite = client.get("/oauth/authorize/", oidc_hilfen.autorisierung(app, challenge, prompt="none"), **SEITE)
        client.post(ZUSTIMMEN)
        danach = client.get("/oauth/authorize/", oidc_hilfen.autorisierung(app, challenge), **SEITE)

    assert mit_seite["Location"].startswith(ZUSTIMMEN)
    assert oidc_hilfen.rueckweg(ohne_seite["Location"])["error"] == "login_required"
    assert danach.status_code == 200


def test_protokollfehler_verhindert_kein_konto(gilt: date, monkeypatch: pytest.MonkeyPatch) -> None:
    def kaputt(**_: Any) -> None:
        raise RuntimeError("Protokoll nicht erreichbar")

    monkeypatch.setattr(SecurityAuditLog.objects, "create", kaputt)
    _selbst(terms="on")

    assert User.objects.mit_email("eva@example.org").get().terms_version == FASSUNG


def test_export_der_eigenen_daten_nennt_die_zustimmung() -> None:
    sammeln = cast(Any, DsgvoExportService)._collect_account
    zeitpunkt = datetime(2026, 12, 2, 10, 15, tzinfo=UTC)
    mit = sammeln(None, _konto(terms_version=FASSUNG, terms_accepted_at=zeitpunkt))
    ohne = sammeln(None, _konto("ohne@example.org"))

    assert mit["terms_version"] == "01.12.2026"
    assert mit["terms_accepted_at"].startswith("02.12.2026")
    assert (ohne["terms_version"], ohne["terms_accepted_at"]) == (None, None)


def test_unlesbares_datum_haelt_den_start_an() -> None:
    umgebung = {
        **os.environ,
        "DEBUG": "true",
        "SECRET_KEY": "x" * 60,
        "NUTZUNGSBEDINGUNGEN_FASSUNG": "1.2.2027",
        "PYTHONUTF8": "1",
    }
    lauf = subprocess.run(
        [sys.executable, "-c", "import mandari.settings"],
        cwd=Path(__file__).resolve().parents[3],
        env=umgebung,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )

    assert lauf.returncode != 0
    assert "NUTZUNGSBEDINGUNGEN_FASSUNG muss ein Datum wie 2027-02-01 sein" in lauf.stderr
