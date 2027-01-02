# SPDX-License-Identifier: AGPL-3.0-or-later
"""Ein Browser mit Abonnement und ein Pushdienst zum Prüfen (Issue #1987)."""

from __future__ import annotations

import base64
import json
import os
from collections.abc import Callable
from typing import Any

import http_ece
import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from insight_core.services import safe_fetch

ZIEL = "https://updates.push.services.mozilla.com/wpush/v2/"
FIREFOX = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:146.0) Gecko/20100101 Firefox/146.0"


def b64(daten: bytes) -> str:
    return base64.urlsafe_b64encode(daten).rstrip(b"=").decode()


class Browser:
    """Schlüssel eines Abonnements wie aus ``PushSubscription`` und das Entschlüsseln im Browser."""

    def __init__(self, ziel: str = f"{ZIEL}abc") -> None:
        self.ziel = ziel
        self.privat = ec.generate_private_key(ec.SECP256R1())
        self.auth = os.urandom(16)

    @property
    def p256dh(self) -> str:
        return b64(self.privat.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint))

    def abo(self) -> dict[str, str]:
        return {"endpoint": self.ziel, "p256dh": self.p256dh, "auth": b64(self.auth)}

    def lesen(self, koerper: bytes) -> dict[str, Any]:
        klar = http_ece.decrypt(koerper, private_key=self.privat, auth_secret=self.auth, version="aes128gcm")
        daten: dict[str, Any] = json.loads(klar)
        return daten


class Pushdienst:
    """Nimmt Anfragen an und antwortet mit ``status``."""

    def __init__(self) -> None:
        self.anfragen: list[httpx.Request] = []
        self.status = 201

    def __call__(self, anfrage: httpx.Request) -> httpx.Response:
        self.anfragen.append(anfrage)
        return httpx.Response(self.status)


def pushdienst_statt_netz(monkeypatch: pytest.MonkeyPatch) -> Pushdienst:
    dienst = Pushdienst()
    echt: Callable[..., httpx.Client] = httpx.Client

    def client(**optionen: Any) -> httpx.Client:
        assert optionen.pop("strict") is True, "nie ins eigene Netz"
        assert optionen["follow_redirects"] is False
        return echt(transport=httpx.MockTransport(dienst), **optionen)

    monkeypatch.setattr(safe_fetch, "guarded_client", client)
    return dienst
