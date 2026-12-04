# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anmeldedienst über SAML 2.0 (Issue #95) gegen einen Identitätsdienst aus pysaml2 (signierte Assertions).

Braucht ``xmlsec1`` (Image und CI installieren es); ohne das Programm werden die Tests übersprungen.

- Anfrage an den Identitätsdienst, signierte Antwort an den Assertion Consumer Service: Konto, Zugang, Rollen.
- Kein Replay: dieselbe Antwort ein zweites Mal, eine Antwort ohne den Vorgang im Browser, eine Antwort auf eine
  andere Anfrage, eine unsignierte oder fremd signierte Antwort, ein fremder Aussteller und eine flüchtige NameID
  werden abgelehnt.
- Authentifizierungskontext als Beleg der Mehr-Faktor-Anmeldung; Metadaten des Service Providers.
"""

from __future__ import annotations

import base64
import datetime
import shutil
import urllib.parse
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from django.core.cache import cache
from django.test import Client, override_settings

from apps.accounts.models import User
from apps.session.models import SessionAnmeldedienst, SessionRole, SessionSsoKonto, SessionTenant, SessionUser
from apps.session.sso import ANMELDUNG, saml

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.skipif(shutil.which("xmlsec1") is None, reason="xmlsec1 fehlt (SAML-Signaturen)"),
]

IDP = "https://idp.example.org/saml/idp"
SSO_URL = "https://idp.example.org/saml/sso"
SITE = "https://mandari.example.org"
DOMAIN = "stadt-musterstadt.de"
KONTEXT_MFA = "http://schemas.microsoft.com/claims/multipleauthn"


def _schluessel(ordner: Path, name: str) -> tuple[str, str]:
    """Schlüssel und selbstsigniertes Zertifikat als Dateien (pysaml2 braucht Pfade)."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    jetzt = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(jetzt - datetime.timedelta(days=1))
        .not_valid_after(jetzt + datetime.timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    key_pfad, cert_pfad = ordner / f"{name}.key", ordner / f"{name}.crt"
    key_pfad.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    cert_pfad.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return str(key_pfad), str(cert_pfad)


def _idp_konfiguration(key: str, cert: str, sp_metadaten: str = "", entity_id: str = IDP) -> Any:
    from saml2 import BINDING_HTTP_REDIRECT
    from saml2.config import IdPConfig

    konfiguration = IdPConfig()
    konfiguration.load(
        {
            "entityid": entity_id,
            "xmlsec_binary": shutil.which("xmlsec1"),
            "key_file": key,
            "cert_file": cert,
            "service": {
                "idp": {
                    "endpoints": {"single_sign_on_service": [(SSO_URL, BINDING_HTTP_REDIRECT)]},
                    "name_id_format": ["urn:oasis:names:tc:SAML:2.0:nameid-format:persistent"],
                    "sign_assertion": True,
                    "sign_response": False,
                }
            },
            "metadata": {"inline": [sp_metadaten]} if sp_metadaten else {},
            "allow_unknown_attributes": True,
        }
    )
    return konfiguration


@pytest.fixture(autouse=True)
def _umgebung() -> Iterator[None]:
    cache.clear()
    with override_settings(SITE_URL=SITE):
        yield
    cache.clear()


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


@pytest.fixture
def idp(tmp_path: Path) -> dict[str, Any]:
    from saml2.metadata import entity_descriptor

    key, cert = _schluessel(tmp_path, "idp")
    return {"key": key, "cert": cert, "metadaten": str(entity_descriptor(_idp_konfiguration(key, cert)))}


@pytest.fixture
def dienst(tenant: SessionTenant, idp: dict[str, Any]) -> SessionAnmeldedienst:
    rollen = SessionRole.create_default_roles(tenant)
    return SessionAnmeldedienst.objects.create(
        tenant=tenant,
        enabled=True,
        protocol=SessionAnmeldedienst.SAML,
        display_name="Login Musterstadt",
        saml_metadata=idp["metadaten"],
        saml_idp_entity_id=saml.idp_kennung(idp["metadaten"]),
        email_attribute="email",
        groups_attribute="groups",
        allowed_domains=[DOMAIN],
        confirmed_domains=[DOMAIN],
        group_roles=[{"gruppe": "ris-sachbearbeitung", "rolle": str(rollen["clerk"].pk)}],
        mfa_values=[KONTEXT_MFA],
    )


def _server(idp: dict[str, Any], client: Client, tenant: SessionTenant, **weitere: Any) -> Any:
    from saml2.server import Server

    sp_metadaten = client.get(f"/session/{tenant.slug}/anmeldedienst/saml/metadaten/").content.decode()
    return Server(config=_idp_konfiguration(idp["key"], idp["cert"], sp_metadaten, **weitere))


def _anfrage(client: Client, tenant: SessionTenant) -> tuple[Any, dict[str, str]]:
    from saml2 import BINDING_HTTP_REDIRECT

    start = client.get(f"/session/{tenant.slug}/anmelden/", {"next": f"/session/{tenant.slug}/meetings/"})
    assert start.status_code == 302 and start["Location"].startswith(SSO_URL), start.status_code
    assert saml.COOKIE in start.cookies
    parameter = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(start["Location"]).query))
    return BINDING_HTTP_REDIRECT, parameter


def _antwort(
    server: Any,
    anfrage_id: str,
    *,
    name_id: str = "person-42",
    nameid_format: str = "urn:oasis:names:tc:SAML:2.0:nameid-format:persistent",
    kontext: str = "urn:oasis:names:tc:SAML:2.0:ac:classes:PasswordProtectedTransport",
    signieren: bool = True,
    gruppen: tuple[str, ...] = ("ris-sachbearbeitung",),
) -> str:
    from saml2.saml import NameID

    xml = server.create_authn_response(
        identity={"email": [f"paula.probe@{DOMAIN}"], "givenName": ["Paula"], "sn": ["Probe"], "groups": list(gruppen)},
        in_response_to=anfrage_id,
        destination=f"{SITE}/session/musterstadt/anmeldedienst/saml/acs/",
        sp_entity_id=f"{SITE}/session/musterstadt/anmeldedienst/saml/metadaten/",
        name_id=NameID(format=nameid_format, text=name_id),
        authn={"class_ref": kontext, "authn_auth": IDP},
        sign_assertion=signieren,
        sign_response=False,
    )
    return base64.b64encode(str(xml).encode()).decode()


def _anmelden(client: Client, idp: dict[str, Any], tenant: SessionTenant, **antwort: Any) -> tuple[Any, str]:
    binding, parameter = _anfrage(client, tenant)
    server = _server(idp, client, tenant)
    info = server.parse_authn_request(parameter["SAMLRequest"], binding)
    daten = _antwort(server, info.message.id, **antwort)
    return client.post(f"/session/{tenant.slug}/anmeldedienst/saml/acs/", {"SAMLResponse": daten}), daten


def test_anmelden_legt_konto_und_zugang_an(tenant: SessionTenant, dienst: SessionAnmeldedienst, idp: Any) -> None:
    client = Client()
    antwort, _daten = _anmelden(client, idp, tenant)
    assert antwort.status_code == 302 and antwort["Location"] == f"/session/{tenant.slug}/meetings/", antwort.content
    user = User.objects.mit_email(f"paula.probe@{DOMAIN}").get()
    assert (user.first_name, user.last_name) == ("Paula", "Probe")
    assert [r.name for r in SessionUser.objects.get(user=user, tenant=tenant).roles.all()] == ["Sachbearbeiter"]
    konto = SessionSsoKonto.objects.get(user=user)
    assert (konto.issuer, konto.subject) == (IDP, "person-42")
    assert client.session[ANMELDUNG]["mfa"] is False


def test_kein_replay(tenant: SessionTenant, dienst: SessionAnmeldedienst, idp: Any) -> None:
    client = Client()
    antwort, daten = _anmelden(client, idp, tenant)
    assert antwort.status_code == 302
    client.logout()
    # Dieselbe Antwort noch einmal, auch mit neuem Vorgang im Browser
    _anfrage(client, tenant)
    assert client.post(f"/session/{tenant.slug}/anmeldedienst/saml/acs/", {"SAMLResponse": daten}).status_code == 403
    # Ohne Vorgang im Browser (Login-CSRF)
    assert Client().post(f"/session/{tenant.slug}/anmeldedienst/saml/acs/", {"SAMLResponse": daten}).status_code == 403


@pytest.mark.parametrize(
    "faelschung",
    [
        {"signieren": False},
        {"nameid_format": "urn:oasis:names:tc:SAML:2.0:nameid-format:transient"},
        {"gruppen": ("kantine",)},
    ],
    ids=["unsigniert", "fluechtig", "ohne-rolle"],
)
def test_abgelehnt(tenant: SessionTenant, dienst: SessionAnmeldedienst, idp: Any, faelschung: dict[str, Any]) -> None:
    client = Client()
    antwort, _daten = _anmelden(client, idp, tenant, **faelschung)
    assert antwort.status_code == 403
    assert not SessionSsoKonto.objects.exists() and client.session.get("_auth_user_id") is None


def test_fremder_schluessel_und_andere_anfrage(
    tenant: SessionTenant, dienst: SessionAnmeldedienst, idp: Any, tmp_path: Path
) -> None:
    client = Client()
    binding, parameter = _anfrage(client, tenant)
    fremd_key, fremd_cert = _schluessel(tmp_path, "fremd")
    fremd = _server({"key": fremd_key, "cert": fremd_cert}, client, tenant)
    info = fremd.parse_authn_request(parameter["SAMLRequest"], binding)
    daten = _antwort(fremd, info.message.id)
    assert client.post(f"/session/{tenant.slug}/anmeldedienst/saml/acs/", {"SAMLResponse": daten}).status_code == 403
    # Antwort auf eine Anfrage, die dieser Browser nicht gestellt hat
    _anfrage(client, tenant)
    daten = _antwort(_server(idp, client, tenant), "_andere-anfrage")
    assert client.post(f"/session/{tenant.slug}/anmeldedienst/saml/acs/", {"SAMLResponse": daten}).status_code == 403
    assert not SessionSsoKonto.objects.exists()


def test_mehr_faktor_ueber_den_kontext(tenant: SessionTenant, dienst: SessionAnmeldedienst, idp: Any) -> None:
    dienst.mfa_from_idp = True
    dienst.save()
    client = Client()
    antwort, _daten = _anmelden(client, idp, tenant, kontext=KONTEXT_MFA)
    assert antwort.status_code == 302 and client.session[ANMELDUNG]["mfa"] is True


def test_metadaten_des_service_providers(tenant: SessionTenant, dienst: SessionAnmeldedienst) -> None:
    antwort = Client().get(f"/session/{tenant.slug}/anmeldedienst/saml/metadaten/")
    inhalt = antwort.content.decode()
    assert antwort.status_code == 200 and antwort["Content-Type"] == "application/samlmetadata+xml"
    assert f'entityID="{SITE}/session/musterstadt/anmeldedienst/saml/metadaten/"' in inhalt
    assert f"{SITE}/session/musterstadt/anmeldedienst/saml/acs/" in inhalt
