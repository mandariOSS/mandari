# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Web Push: eine Mitteilung an einen Browser schicken, auch wenn mandari dort gerade nicht offen ist (Issue #1987).

Der Browser legt ein Abonnement bei seinem Hersteller an und nennt uns dessen Adresse und zwei Schlüssel. Wir
verschlüsseln die Mitteilung für genau diesen Browser und geben sie beim Pushdienst des Herstellers ab:

- **Inhalt:** Ende-zu-Ende verschlüsselt nach RFC 8291 mit der Bibliothek ``http-ece``. Der Pushdienst sieht, dass
  und wann etwas kommt und wie groß es ist, nie den Inhalt.
- **Ausweis:** VAPID nach RFC 8292, ein kurz gültiges JWT mit ES256 (``joserfc``). Das Schlüsselpaar entsteht beim
  ersten Gebrauch zufällig und liegt mit dem Hauptschlüssel verpackt in ``common.Indexschluessel``.
- **Ziel:** Die Adresse kommt vom Browser, also von außen. Zulässig sind nur die Pushdienste der Browserhersteller
  (``DIENSTE``, erweiterbar mit ``WEB_PUSH_DIENSTE``), nur über https, ohne Weiterleitungen und nie ins eigene Netz
  (``safe_fetch``).
"""

from __future__ import annotations

import base64
import binascii
import logging
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal
from urllib.parse import urlsplit

import http_ece
import httpx
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat
from django.conf import settings
from joserfc import jwt
from joserfc.jwk import ECKey

from insight_core.services import safe_fetch

logger = logging.getLogger(__name__)

#: Pushdienste der Browser: Chrome, Edge und weitere auf Chromium-Basis, Firefox, Safari (auch die auf dem
#: Startbildschirm abgelegte App unter iOS), Windows. Ein Eintrag gilt auch für die Hosts darunter.
DIENSTE: Final = (
    "fcm.googleapis.com",
    "push.services.mozilla.com",
    "push.apple.com",
    "notify.windows.com",
)
#: Zweck, unter dem der eigene Schlüssel in ``common.Indexschluessel`` liegt
ZWECK_SCHLUESSEL: Final = "push.vapid"
#: So lange gilt ein Ausweis; RFC 8292 erlaubt höchstens 24 Stunden
AUSWEIS_GILT: Final = 12 * 3600
ZEITGRENZE: Final = 10.0
#: Größe des Klartexts: Pushdienste nehmen mindestens 4096 Bytes an, Verschlüsselung und Kopf brauchen davon 103
MAX_NUTZLAST: Final = 3900
MAX_ZIEL: Final = 1000

_BASE64URL: Final = re.compile(r"^[A-Za-z0-9_-]+={0,2}$")

Dringlichkeit = Literal["low", "normal", "high"]


class AboUngueltigError(ValueError):
    """Die Angaben des Browsers taugen nicht als Abonnement; der Text steht so in der Oberfläche."""


class AboErloschenError(Exception):
    """Der Pushdienst kennt das Abonnement nicht mehr (404, 410) oder es gehört zu einem anderen Schlüssel (403)."""


class PushFehlgeschlagenError(Exception):
    """Der Pushdienst war nicht zu erreichen oder lehnte vorübergehend ab; ein weiterer Versuch lohnt sich."""


def _b64url(daten: bytes) -> str:
    return base64.urlsafe_b64encode(daten).rstrip(b"=").decode("ascii")


def _bytes(wert: object, laenge: int) -> bytes:
    if not isinstance(wert, str) or len(wert) > 200 or not _BASE64URL.match(wert):
        raise AboUngueltigError("Der Browser hat kein gültiges Abonnement geliefert.")
    try:
        daten = base64.urlsafe_b64decode(wert.rstrip("=") + "=" * (-len(wert.rstrip("=")) % 4))
    except (ValueError, binascii.Error):
        daten = b""
    if len(daten) != laenge:
        raise AboUngueltigError("Der Browser hat kein gültiges Abonnement geliefert.")
    return daten


def zulaessiges_ziel(ziel: str) -> bool:
    """Gehört die Adresse zu einem bekannten Pushdienst, über https und ohne Anmeldedaten?"""
    try:
        teile = urlsplit(ziel)
        port = teile.port
    except ValueError:
        return False
    host = (teile.hostname or "").lower().rstrip(".")
    if teile.scheme != "https" or teile.username or teile.password or port not in (None, 443) or len(ziel) > MAX_ZIEL:
        return False
    weitere = tuple(getattr(settings, "WEB_PUSH_DIENSTE", ()) or ())
    return any(host == dienst or host.endswith(f".{dienst}") for dienst in (*DIENSTE, *weitere))


@dataclass(frozen=True)
class Abo:
    """Abonnement eines Browsers (``PushSubscription.toJSON()``)."""

    ziel: str
    p256dh: bytes
    auth: bytes

    @classmethod
    def aus(cls, ziel: object, p256dh: object, auth: object) -> Abo:
        """Prüft Adresse und Schlüssel; wirft ``AboUngueltigError``."""
        if not isinstance(ziel, str) or not zulaessiges_ziel(ziel):
            raise AboUngueltigError("Den Pushdienst dieses Browsers unterstützt mandari nicht.")
        punkt = _bytes(p256dh, 65)
        try:
            ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), punkt)
        except ValueError:
            raise AboUngueltigError("Der Browser hat kein gültiges Abonnement geliefert.") from None
        return cls(ziel, punkt, _bytes(auth, 16))

    @classmethod
    def aus_ablage(cls, daten: Mapping[str, Any]) -> Abo:
        return cls.aus(daten.get("ziel"), daten.get("p256dh"), daten.get("auth"))

    def als_ablage(self) -> dict[str, str]:
        return {"ziel": self.ziel, "p256dh": _b64url(self.p256dh), "auth": _b64url(self.auth)}


# ---------------------------------------------------------------------------
# Eigener Schlüssel (VAPID)
# ---------------------------------------------------------------------------


def _schluessel() -> ec.EllipticCurvePrivateKey:
    """Das Schlüsselpaar dieser Installation; beim ersten Gebrauch zufällig erzeugt."""
    from django.db import IntegrityError, transaction

    from apps.common.encryption import decrypt_key, encrypt_key
    from apps.common.models import Indexschluessel

    zeile = Indexschluessel.objects.filter(zweck=ZWECK_SCHLUESSEL).first()
    if zeile is None:
        neu = ec.generate_private_key(ec.SECP256R1()).private_numbers().private_value.to_bytes(32, "big")
        try:
            with transaction.atomic():
                zeile = Indexschluessel.objects.create(zweck=ZWECK_SCHLUESSEL, eingepackt=encrypt_key(neu))
        except IntegrityError:
            zeile = Indexschluessel.objects.get(zweck=ZWECK_SCHLUESSEL)  # gleichzeitig angelegt
    zahl = int.from_bytes(decrypt_key(bytes(zeile.eingepackt)), "big")
    return ec.derive_private_key(zahl, ec.SECP256R1())


def _punkt(schluessel: ec.EllipticCurvePrivateKey) -> str:
    return _b64url(schluessel.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint))


def oeffentlicher_schluessel() -> str:
    """Öffentlicher Schlüssel für ``pushManager.subscribe({applicationServerKey})``, Base64url."""
    return _punkt(_schluessel())


def ausweis(ziel: str, jetzt: float | None = None) -> str:
    """Kopfzeile ``Authorization`` für den Pushdienst von ``ziel`` (RFC 8292)."""
    schluessel = _schluessel()
    teile = urlsplit(ziel)
    angaben = {
        "aud": f"{teile.scheme}://{teile.netloc}",
        "exp": int(time.time() if jetzt is None else jetzt) + AUSWEIS_GILT,
        "sub": str(getattr(settings, "SITE_URL", "")).rstrip("/"),
    }
    pem = schluessel.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    token = jwt.encode({"typ": "JWT", "alg": "ES256"}, angaben, ECKey.import_key(pem))
    return f"vapid t={token}, k={_punkt(schluessel)}"


# ---------------------------------------------------------------------------
# Versand
# ---------------------------------------------------------------------------


def verschluesseln(abo: Abo, klartext: bytes) -> bytes:
    """Nutzlast für diesen Browser verschlüsseln (RFC 8291, ``aes128gcm``) mit einem Schlüsselpaar nur für sie."""
    if len(klartext) > MAX_NUTZLAST:
        raise ValueError("Die Mitteilung ist zu groß für Web Push")
    fluechtig = ec.generate_private_key(ec.SECP256R1())
    daten: bytes = http_ece.encrypt(
        klartext, private_key=fluechtig, dh=abo.p256dh, auth_secret=abo.auth, version="aes128gcm"
    )
    return daten


def senden(abo: Abo, klartext: bytes, *, ttl: int, dringlichkeit: Dringlichkeit = "normal", thema: str = "") -> None:
    """
    Mitteilung beim Pushdienst abgeben. ``thema`` (höchstens 32 Zeichen Base64url) ersetzt eine noch nicht zugestellte
    Mitteilung mit demselben Thema. Wirft ``AboErloschenError`` oder ``PushFehlgeschlagenError``.
    """
    kopf = {
        "Authorization": ausweis(abo.ziel),
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": str(ttl),
        "Urgency": dringlichkeit,
    }
    if thema:
        kopf["Topic"] = thema[:32]
    dienst = urlsplit(abo.ziel).hostname
    try:
        with safe_fetch.guarded_client(strict=True, timeout=ZEITGRENZE, follow_redirects=False) as client:
            antwort = client.post(abo.ziel, content=verschluesseln(abo, klartext), headers=kopf)
    except httpx.HTTPError as exc:
        # Ohne Adresse: Sie ist ein Geheimnis des Browsers
        raise PushFehlgeschlagenError(f"{dienst}: {type(exc).__name__}") from None
    if antwort.is_success:
        return
    if antwort.status_code in (403, 404, 410):
        raise AboErloschenError(f"{dienst}: HTTP {antwort.status_code}")
    logger.warning("Pushdienst %s antwortet mit HTTP %s", dienst, antwort.status_code)
    raise PushFehlgeschlagenError(f"{dienst}: HTTP {antwort.status_code}")
