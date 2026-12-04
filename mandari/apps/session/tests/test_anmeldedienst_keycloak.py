# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rauchtest des Anmeldedienstes gegen einen echten Keycloak (Issue #95), in der CI im Job „SSO-Rauchtest“.

Keycloak läuft dort als Container mit dem Realm ``keycloak/realm-verwaltung.json`` (``KEYCLOAK_URL``), mandari als
Live-Server auf ``localhost:8081``. Der Test spielt den Browser: Anmeldeformular von Keycloak ausfüllen, Weiterleitung
bzw. Formular zurück zu mandari. Ohne ``KEYCLOAK_URL`` wird er übersprungen.

- OpenID Connect: erster Login legt Konto und Zugang mit der Rolle aus der Gruppe an; ohne passende Gruppe kein
  Zugang; nach der Sperre im Keycloak keine Anmeldung mehr.
- SAML 2.0: Login mit signierter Assertion (Metadaten von Keycloak abgerufen), Konto und Rolle.
"""

from __future__ import annotations

import html
import os
import re
import urllib.parse
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from django.core.cache import cache
from django.test import override_settings

from apps.accounts.models import User
from apps.session.models import SessionAnmeldedienst, SessionRole, SessionSsoKonto, SessionTenant, SessionUser

KEYCLOAK = os.environ.get("KEYCLOAK_URL", "").rstrip("/")
REALM = f"{KEYCLOAK}/realms/verwaltung"
DOMAIN = "stadt-musterstadt.de"

pytestmark = [
    pytest.mark.skipif(not KEYCLOAK, reason="ohne Keycloak (KEYCLOAK_URL), nur im Job SSO-Rauchtest"),
    pytest.mark.django_db(transaction=True),
]


class _Browser(httpx.Client):
    """
    Spielt den Browser über http auf localhost: Keycloak (SameSite=None) und mandari ohne DEBUG setzen ihre Cookies mit
    Secure, die ein Client über http sonst nicht zurückschickt. Mit der Kennung eines Browsers, denn Abrufprogrammen
    wie ``python-httpx`` legt mandari keine Sitzung an (Issue #1091) – der Vorgang der Anmeldung stünde in keiner.
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(
            headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"}, **kwargs
        )

    def send(self, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        antwort = super().send(request, **kwargs)
        for cookie in self.cookies.jar:
            cookie.secure = False
        return antwort


@pytest.fixture
def mandari(live_server: Any) -> Iterator[str]:
    assert live_server.url == "http://localhost:8081", "pytest --liveserver localhost:8081"
    cache.clear()
    with override_settings(SITE_URL=live_server.url, SSO_ERLAUBTE_HOSTS=["localhost"], SSO_HTTP_ERLAUBT=True):
        yield live_server.url


def _mandant(slug: str, protokoll: str, **felder: Any) -> SessionTenant:
    tenant = SessionTenant.objects.create(name=f"Stadt {slug}", slug=slug)
    rollen = SessionRole.create_default_roles(tenant)
    dienst = SessionAnmeldedienst.objects.create(
        tenant=tenant,
        enabled=True,
        protocol=protokoll,
        display_name="Keycloak der Verwaltung",
        allowed_domains=[DOMAIN],
        confirmed_domains=[DOMAIN],
        group_roles=[{"gruppe": "ris-sachbearbeitung", "rolle": str(rollen["clerk"].pk)}],
        **felder,
    )
    if protokoll == SessionAnmeldedienst.OIDC:
        dienst.set_oidc_client_secret_encrypted("rauchtest-geheim")  # type: ignore[attr-defined]
        dienst.save()
    return tenant


def _formular(seite: str, form_id: str = "") -> tuple[str, dict[str, str]]:
    """Ziel und versteckte Felder eines Formulars der Seite."""
    # Keycloak schreibt das Formular der SAML-Antwort in Großbuchstaben (<FORM ACTION=…>, <INPUT NAME=… VALUE=…>)
    muster = rf'<form[^>]*id="{form_id}"[^>]*>' if form_id else r"<form[^>]*>"
    treffer = re.search(muster, seite, re.S | re.I)
    assert treffer, seite[:500]
    ziel = html.unescape(re.search(r'action="([^"]+)"', treffer.group(0), re.I).group(1))  # type: ignore[union-attr]
    felder = {
        html.unescape(name): html.unescape(wert)
        for name, wert in re.findall(r'<input[^>]*name="([^"]+)"[^>]*value="([^"]*)"', seite[treffer.start() :], re.I)
    }
    return ziel, felder


def _keycloak_anmelden(browser: httpx.Client, start: str, benutzer: str, passwort: str) -> httpx.Response:
    """Start bei mandari, Anmeldeformular von Keycloak ausfüllen; Ergebnis: die Antwort von Keycloak danach."""
    antwort = browser.get(start)
    assert antwort.status_code == 302 and antwort.headers["location"].startswith(REALM), antwort.text[:300]
    seite = browser.get(antwort.headers["location"])
    assert seite.status_code == 200, seite.text[:300]
    ziel, _felder = _formular(seite.text, "kc-form-login")
    return browser.post(ziel, data={"username": benutzer, "password": passwort, "credentialId": ""})


def _angemeldet(browser: httpx.Client, mandari: str, slug: str) -> bool:
    antwort = browser.get(f"{mandari}/session/{slug}/")
    return antwort.status_code == 200 and "/accounts/login/" not in str(antwort.url)


def _admin_token() -> str:
    antwort = httpx.post(
        f"{KEYCLOAK}/realms/master/protocol/openid-connect/token",
        data={"grant_type": "password", "client_id": "admin-cli", "username": "admin", "password": "admin"},
    )
    antwort.raise_for_status()
    return str(antwort.json()["access_token"])


def _sperren(benutzer: str) -> None:
    kopf = {"Authorization": f"Bearer {_admin_token()}"}
    nutzer = httpx.get(f"{KEYCLOAK}/admin/realms/verwaltung/users", params={"username": benutzer}, headers=kopf).json()
    httpx.put(
        f"{KEYCLOAK}/admin/realms/verwaltung/users/{nutzer[0]['id']}", json={"enabled": False}, headers=kopf
    ).raise_for_status()


def test_openid_connect(mandari: str) -> None:
    tenant = _mandant("musterstadt", SessionAnmeldedienst.OIDC, oidc_issuer=REALM, oidc_client_id="mandari-session")
    start = f"{mandari}/session/{tenant.slug}/anmelden/?next=/session/{tenant.slug}/"
    with _Browser(timeout=20) as browser:
        antwort = _keycloak_anmelden(browser, start, "paula", "rauchtest-paula")
        assert antwort.status_code == 302 and antwort.headers["location"].startswith(mandari), antwort.text[:300]
        zurueck = browser.get(antwort.headers["location"])
        assert zurueck.status_code == 302 and zurueck.headers["location"] == f"/session/{tenant.slug}/"
        assert _angemeldet(browser, mandari, tenant.slug)
    zugang = SessionUser.objects.get(tenant=tenant, user__in=User.objects.mit_email(f"paula.probe@{DOMAIN}"))
    assert [rolle.name for rolle in zugang.roles.all()] == ["Sachbearbeiter"]
    assert SessionSsoKonto.objects.get(user=zugang.user).issuer == REALM

    # Ohne passende Gruppe kein Zugang
    with _Browser(timeout=20) as browser:
        antwort = _keycloak_anmelden(browser, start, "karl", "rauchtest-karl")
        assert browser.get(antwort.headers["location"]).status_code == 403
    assert not SessionSsoKonto.objects.filter(user__in=User.objects.mit_email(f"karl.kantine@{DOMAIN}")).exists()

    # Im Keycloak gesperrt: keine Anmeldung mehr (Keycloak leitet nicht zurück)
    _sperren("paula")
    with _Browser(timeout=20) as browser:
        antwort = _keycloak_anmelden(browser, start, "paula", "rauchtest-paula")
        assert antwort.status_code == 200 and "location" not in antwort.headers
        assert not _angemeldet(browser, mandari, tenant.slug)


def test_saml(mandari: str) -> None:
    tenant = _mandant(
        "musterstadt-saml",
        SessionAnmeldedienst.SAML,
        saml_metadata_url=f"{REALM}/protocol/saml/descriptor",
    )
    from apps.session.sso import einstellungen

    # Metadaten so laden, wie es der Befehl beim Einschalten tut
    dienst = SessionAnmeldedienst.objects.get(tenant=tenant)
    einstellungen._saml_metadaten(dienst, "")
    dienst.save()
    start = f"{mandari}/session/{tenant.slug}/anmelden/?next=/session/{tenant.slug}/"
    with _Browser(timeout=20) as browser:
        antwort = _keycloak_anmelden(browser, start, "sara", "rauchtest-sara")
        assert antwort.status_code == 200, antwort.text[:300]
        ziel, felder = _formular(antwort.text)
        assert urllib.parse.urlsplit(ziel).path == f"/session/{tenant.slug}/anmeldedienst/saml/acs/"
        zurueck = browser.post(ziel, data=felder)
        assert zurueck.status_code == 302 and zurueck.headers["location"] == f"/session/{tenant.slug}/", zurueck.text[
            :500
        ]
        assert _angemeldet(browser, mandari, tenant.slug)
    zugang = SessionUser.objects.get(tenant=tenant, user__in=User.objects.mit_email(f"sara.saml@{DOMAIN}"))
    assert [rolle.name for rolle in zugang.roles.all()] == ["Sachbearbeiter"]
