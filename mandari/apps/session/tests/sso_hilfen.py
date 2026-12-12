# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Nachgebildeter OpenID-Connect-Anbieter für die Tests des Anmeldedienstes (Issue #95).

``FalscherAnbieter`` beantwortet Discovery, JWKS, Token-Endpunkt und ``userinfo`` über einen ``httpx.MockTransport``
und prüft PKCE und Client-Anmeldung wie ein echter Dienst. Der Test legt fest, was im ID-Token steht
(``angaben``), und kann einzelne Teile verfälschen (``id_token_angaben``, ``kopf``, ``schluessel``).
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
from joserfc import jwt
from joserfc.jwk import OctKey, RSAKey

AUSSTELLER = "https://idp.example.org/realms/verwaltung"
CLIENT_ID = "mandari-session"
CLIENT_SECRET = "geheimnis-der-verwaltung"


@dataclass
class FalscherAnbieter:
    aussteller: str = AUSSTELLER
    schluessel: RSAKey = field(default_factory=lambda: RSAKey.generate_key(2048, parameters={"kid": "k1"}))
    #: Angaben für das nächste ID-Token (ohne iss, aud, nonce, iat, exp, die setzt der Anbieter)
    angaben: dict[str, Any] = field(default_factory=dict)
    #: Überschreibt Angaben im ID-Token nach dem Setzen (für Fälschungen)
    id_token_angaben: dict[str, Any] = field(default_factory=dict)
    kopf: dict[str, Any] = field(default_factory=lambda: {"alg": "RS256", "kid": "k1"})
    #: Mit diesem Schlüssel signieren statt mit ``schluessel`` (fremder Schlüssel, HS256)
    signierschluessel: Any = None
    userinfo: dict[str, Any] = field(default_factory=dict)
    challenge: str = ""
    nonce: str = ""
    abrufe: list[str] = field(default_factory=list)

    def autorisierung_merken(self, adresse: str) -> dict[str, str]:
        parameter = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(adresse).query))
        self.challenge = parameter.get("code_challenge", "")
        self.nonce = parameter.get("nonce", "")
        return parameter

    def id_token(self) -> str:
        jetzt = int(time.time())
        angaben = {
            "iss": self.aussteller,
            "aud": CLIENT_ID,
            "nonce": self.nonce,
            "iat": jetzt,
            "exp": jetzt + 300,
            **self.angaben,
            **self.id_token_angaben,
        }
        schluessel = self.signierschluessel or self.schluessel
        return jwt.encode(self.kopf, angaben, schluessel, algorithms=[self.kopf["alg"]])

    def antworten(self, request: httpx.Request) -> httpx.Response:
        adresse = str(request.url)
        self.abrufe.append(adresse)
        if adresse == f"{self.aussteller}/.well-known/openid-configuration":
            return httpx.Response(
                200,
                json={
                    "issuer": self.aussteller,
                    "authorization_endpoint": f"{self.aussteller}/auth",
                    "token_endpoint": f"{self.aussteller}/token",
                    "userinfo_endpoint": f"{self.aussteller}/userinfo",
                    "jwks_uri": f"{self.aussteller}/certs",
                    "token_endpoint_auth_methods_supported": ["client_secret_basic"],
                },
            )
        if adresse == f"{self.aussteller}/certs":
            return httpx.Response(200, json={"keys": [self.schluessel.as_dict(private=False)]})
        if adresse == f"{self.aussteller}/token":
            erwartet = "Basic " + base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
            if request.headers.get("Authorization") != erwartet:
                return httpx.Response(401, json={"error": "invalid_client"})
            felder = dict(urllib.parse.parse_qsl(request.content.decode()))
            pruef = base64.urlsafe_b64encode(hashlib.sha256(felder.get("code_verifier", "").encode()).digest())
            if felder.get("code") != "code-1" or pruef.rstrip(b"=").decode() != self.challenge:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(
                200,
                json={"access_token": "at-1", "token_type": "Bearer", "expires_in": 300, "id_token": self.id_token()},
            )
        if adresse == f"{self.aussteller}/userinfo":
            if request.headers.get("Authorization") != "Bearer at-1":
                return httpx.Response(401)
            return httpx.Response(200, json={"sub": self.angaben.get("sub", ""), **self.userinfo})
        return httpx.Response(404)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.antworten)


def mit_transport(anbieter: FalscherAnbieter) -> Callable[[str], dict[str, Any]]:
    """Ersatz für ``netz.client_argumente``: alle Abrufe beim nachgebildeten Anbieter."""
    from apps.session.sso import netz

    original = netz.client_argumente

    def argumente(adresse: str) -> dict[str, Any]:
        return {**original(adresse), "transport": anbieter.transport()}

    return argumente


def hs256_schluessel() -> OctKey:
    return OctKey.import_key(b"x" * 32)


def json_von(antwort: Any) -> dict[str, Any]:
    return dict(json.loads(antwort.content))
