# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Passkeys und Sicherheitsschlüssel (WebAuthn/FIDO2): Anmeldung ohne Passwort und zweiter Anmeldeschritt.

Registrierung und Anmeldung laufen in zwei Schritten: Der Server erzeugt
Optionen mit einer Einmal-Challenge, der Browser signiert mit
dem Schlüssel, der Server prüft die Antwort. Relying-Party-ID ist die
Hauptdomain (``WEBAUTHN_RP_ID``, Standard ``MAIN_DOMAIN``) – Schlüssel gelten
damit auch auf Organisations-Subdomains. Gespeichert werden nur öffentliche
Schlüsseldaten.

Zwei Wege der Anmeldung (Issue #1923):

- **Passkey als erster Schritt** (``passkey_options``, ``passkey_authenticate``): ohne Adresse und ohne Passwort.
  Der Browser bietet die auf dem Gerät gespeicherten Passkeys an, das Gerät prüft die Person (Fingerabdruck,
  Gesicht, PIN); das verlangt der Server. Die Challenge liegt nicht in der Sitzung, sondern reist signiert mit
  (``beleg``): Die Anmeldeseite fragt sie schon beim Laden an, und anonyme Besucher sollen dabei keine Sitzung
  anlegen. Einmalig ist sie über den Cache.
- **Zweiter Schritt** (``authentication_options``, ``authenticate``): nach Passwort oder Anmeldelink, für die
  Schlüssel des Kontos; die Challenge liegt in der Sitzung.

Ohne Passwort meldet nur ein Schlüssel an, den das Konto schon mit Prüfung der Person benutzt hat
(``standalone_login``): bei der Registrierung oder im zweiten Schritt. Die Prüfung allein in der Anmeldung reicht
nicht. Ein Schlüssel ohne PIN, der als reiner zweiter Schritt registriert wurde, lässt sich nach einem Diebstahl mit
einer neuen PIN versehen; er meldete den Dieb sonst ohne Passwort an.
"""

from __future__ import annotations

import hashlib
import time
from typing import Any

from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.db import IntegrityError
from django.http import HttpRequest
from django.utils import timezone
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from .models import WebAuthnCredential

REGISTRATION_SESSION_KEY = "auth_webauthn_registration"
AUTHENTICATION_SESSION_KEY = "auth_webauthn_authentication"
CHALLENGE_MAX_AGE_SECONDS = 300
#: Die Anmeldeseite fragt die Challenge beim Laden an; so lange darf sie offen stehen, bevor jemand den Passkey wählt
PASSKEY_CHALLENGE_MAX_AGE_SECONDS = 900
PASSKEY_SALT = "apps.accounts.passkey.challenge"
TIMEOUT_MS = 120_000
_TRANSPORTS = {transport.value for transport in AuthenticatorTransport}


class WebAuthnError(Exception):
    """Fehler mit einer für Nutzerinnen und Nutzer verständlichen Meldung."""

    #: Konto, zu dem der vorgelegte Passkey gehört, wenn die Anmeldung erst danach scheiterte (für Zählung und Protokoll)
    konto: Any = None


def rp_id() -> str:
    """Relying-Party-ID (Hauptdomain ohne Port)."""
    configured = getattr(settings, "WEBAUTHN_RP_ID", "") or getattr(settings, "MAIN_DOMAIN", "") or "localhost"
    return str(configured).split(":")[0].lower()


def expected_origin(request: HttpRequest) -> str:
    """Origin der Anfrage – nur für die Relying-Party-ID oder deren Subdomains."""
    host = request.get_host()
    hostname = host.split(":")[0].lower()
    relying_party = rp_id()
    if hostname != relying_party and not hostname.endswith("." + relying_party):
        raise WebAuthnError("Sicherheitsschlüssel sind unter dieser Adresse nicht verfügbar.")
    return f"{request.scheme}://{host}"


def has_credentials(user: Any) -> bool:
    return WebAuthnCredential.objects.filter(user=user).exists()


def _descriptors(user: Any) -> list[PublicKeyCredentialDescriptor]:
    return [
        PublicKeyCredentialDescriptor(
            id=base64url_to_bytes(credential.credential_id),
            transports=[AuthenticatorTransport(t) for t in credential.transports if t in _TRANSPORTS] or None,
        )
        for credential in WebAuthnCredential.objects.filter(user=user)
    ]


def _store_challenge(request: HttpRequest, key: str, user: Any, challenge: bytes) -> None:
    request.session[key] = {"user": str(user.pk), "challenge": bytes_to_base64url(challenge), "at": int(time.time())}


def _take_challenge(request: HttpRequest, key: str, user: Any) -> bytes:
    """Challenge einmalig entnehmen; abgelaufene oder fremde Challenges scheitern."""
    state = request.session.pop(key, None)
    if (
        not isinstance(state, dict)
        or state.get("user") != str(user.pk)
        or int(time.time()) - int(state.get("at", 0)) > CHALLENGE_MAX_AGE_SECONDS
    ):
        raise WebAuthnError("Die Anfrage ist abgelaufen. Bitte versuche es erneut.")
    return base64url_to_bytes(str(state["challenge"]))


def registration_options(request: HttpRequest, user: Any) -> str:
    """Optionen für ``navigator.credentials.create`` (JSON) erzeugen."""
    options = generate_registration_options(
        rp_id=rp_id(),
        rp_name=str(getattr(settings, "WEBAUTHN_RP_NAME", "mandari")),
        user_name=user.email,
        user_id=user.pk.bytes,
        user_display_name=user.get_full_name() or user.email,
        exclude_credentials=_descriptors(user),
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.PREFERRED,
            user_verification=UserVerificationRequirement.PREFERRED,
        ),
        timeout=TIMEOUT_MS,
    )
    _store_challenge(request, REGISTRATION_SESSION_KEY, user, options.challenge)
    return options_to_json(options)


def register(request: HttpRequest, user: Any, credential: dict[str, Any], name: str) -> WebAuthnCredential:
    """Antwort des Browsers prüfen und den Schlüssel speichern."""
    challenge = _take_challenge(request, REGISTRATION_SESSION_KEY, user)
    try:
        verified = verify_registration_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=rp_id(),
            expected_origin=expected_origin(request),
        )
    except WebAuthnException as exc:
        raise WebAuthnError("Der Sicherheitsschlüssel konnte nicht registriert werden.") from exc

    response = credential.get("response")
    raw_transports = response.get("transports", []) if isinstance(response, dict) else []
    device_type = getattr(verified.credential_device_type, "value", verified.credential_device_type)
    # Auffindbar (der Browser meldet es über ``credProps``) und mit Prüfung der Person registriert: Anmeldung ohne
    # Passwort möglich. Meldet der Browser nichts, bleibt es offen, bis der Schlüssel im zweiten Schritt mit Prüfung
    # der Person benutzt wird (``authenticate``).
    results = credential.get("clientExtensionResults")
    props = results.get("credProps") if isinstance(results, dict) else None
    discoverable = props.get("rk") if isinstance(props, dict) else None
    standalone: bool | None = None
    if discoverable is False or not getattr(verified, "user_verified", False):
        standalone = False
    elif discoverable is True:
        standalone = True
    try:
        return WebAuthnCredential.objects.create(
            user=user,
            name=(name or "").strip()[:100] or "Sicherheitsschlüssel",
            credential_id=bytes_to_base64url(verified.credential_id),
            public_key=verified.credential_public_key,
            sign_count=verified.sign_count,
            transports=[t for t in raw_transports if t in _TRANSPORTS],
            aaguid=str(verified.aaguid or ""),
            device_type=str(device_type or ""),
            backed_up=bool(verified.credential_backed_up),
            standalone_login=standalone,
        )
    except IntegrityError as exc:
        raise WebAuthnError("Dieser Sicherheitsschlüssel ist bereits registriert.") from exc


def authentication_options(request: HttpRequest, user: Any) -> str:
    """Optionen für ``navigator.credentials.get`` (JSON) mit den Schlüsseln des Kontos."""
    descriptors = _descriptors(user)
    if not descriptors:
        raise WebAuthnError("Für dieses Konto ist kein Sicherheitsschlüssel registriert.")
    options = generate_authentication_options(
        rp_id=rp_id(),
        allow_credentials=descriptors,
        user_verification=UserVerificationRequirement.PREFERRED,
        timeout=TIMEOUT_MS,
    )
    _store_challenge(request, AUTHENTICATION_SESSION_KEY, user, options.challenge)
    return options_to_json(options)


def authenticate(request: HttpRequest, user: Any, credential: dict[str, Any]) -> WebAuthnCredential:
    """Signierte Anmeldung prüfen; der Signaturzähler erkennt geklonte Schlüssel."""
    challenge = _take_challenge(request, AUTHENTICATION_SESSION_KEY, user)
    stored = WebAuthnCredential.objects.filter(user=user, credential_id=str(credential.get("id", ""))).first()
    if stored is None:
        raise WebAuthnError("Dieser Sicherheitsschlüssel ist für das Konto nicht registriert.")
    try:
        verified = verify_authentication_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=rp_id(),
            expected_origin=expected_origin(request),
            credential_public_key=bytes(stored.public_key),
            credential_current_sign_count=stored.sign_count,
        )
    except WebAuthnException as exc:
        raise WebAuthnError("Die Anmeldung mit dem Sicherheitsschlüssel ist fehlgeschlagen.") from exc
    stored.sign_count = verified.new_sign_count
    stored.last_used_at = timezone.now()
    if stored.standalone_login is None and getattr(verified, "user_verified", False):
        # Das Konto war schon ausgewiesen (Passwort oder Anmeldelink), und das Gerät hat die Person geprüft: Ab jetzt
        # meldet der Schlüssel auch ohne Passwort an. ``False`` (bei der Registrierung festgestellt) bleibt.
        stored.standalone_login = True
    stored.save(update_fields=["sign_count", "last_used_at", "standalone_login"])
    return stored


def passkey_options() -> tuple[str, str]:
    """
    Optionen für die Anmeldung mit Passkey als erstem Schritt: ohne Liste von Schlüsseln (der Browser bietet die
    gespeicherten an), Prüfung der Person am Gerät verlangt. Liefert die Optionen als JSON und den Beleg der Challenge.
    """
    options = generate_authentication_options(
        rp_id=rp_id(),
        user_verification=UserVerificationRequirement.REQUIRED,
        timeout=TIMEOUT_MS,
    )
    beleg = signing.dumps(bytes_to_base64url(options.challenge), salt=PASSKEY_SALT)
    return options_to_json(options), beleg


def _passkey_challenge(beleg: str) -> bytes:
    """Challenge aus dem Beleg: von diesem Server, noch gültig und zum ersten Mal vorgelegt."""
    abgelaufen = WebAuthnError("Die Anfrage ist abgelaufen. Bitte versuche es erneut.")
    try:
        challenge = str(signing.loads(beleg or "", salt=PASSKEY_SALT, max_age=PASSKEY_CHALLENGE_MAX_AGE_SECONDS))
    except signing.BadSignature as exc:
        raise abgelaufen from exc
    einmalig = "accounts:passkey-challenge:" + hashlib.sha256(challenge.encode()).hexdigest()
    if not cache.add(einmalig, True, timeout=PASSKEY_CHALLENGE_MAX_AGE_SECONDS):
        raise abgelaufen
    return base64url_to_bytes(challenge)


def passkey_authenticate(request: HttpRequest, credential: dict[str, Any], beleg: str) -> WebAuthnCredential:
    """
    Anmeldung mit Passkey als erstem Schritt prüfen: Das Konto ergibt sich aus dem vorgelegten Schlüssel. Verlangt ist
    die Prüfung der Person am Gerät; ein Schlüssel, der nur berührt wurde, meldet nicht an (er bleibt zweiter Schritt).
    Ebenso ein Schlüssel, den das Konto noch nie mit Prüfung der Person benutzt hat (``standalone_login``, siehe oben).
    Scheitert die Prüfung, obwohl der Schlüssel zu einem Konto gehört, nennt der Fehler es in ``konto``.
    """
    challenge = _passkey_challenge(beleg)
    stored = (
        WebAuthnCredential.objects.select_related("user").filter(credential_id=str(credential.get("id", ""))).first()
    )
    if stored is None or not stored.user.is_active:
        raise WebAuthnError("Dieser Passkey gehört zu keinem Konto. Melde dich auf einem anderen Weg an.")
    fehler = WebAuthnError(
        "Die Anmeldung mit dem Passkey ist fehlgeschlagen. Ohne Passwort meldet ein Schlüssel erst an, wenn er mit "
        "PIN, Fingerabdruck oder Gesicht bestätigt wurde: Melde dich dazu einmal mit Passwort oder Anmeldelink und "
        "diesem Schlüssel an."
    )
    fehler.konto = stored.user
    if stored.standalone_login is not True:
        raise fehler
    response = credential.get("response")
    handle = response.get("userHandle") if isinstance(response, dict) else None
    try:
        if handle and base64url_to_bytes(str(handle)) != stored.user.pk.bytes:
            raise fehler
        verified = verify_authentication_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=rp_id(),
            expected_origin=expected_origin(request),
            credential_public_key=bytes(stored.public_key),
            credential_current_sign_count=stored.sign_count,
            require_user_verification=True,
        )
    except (WebAuthnException, ValueError) as exc:
        raise fehler from exc
    stored.sign_count = verified.new_sign_count
    stored.last_used_at = timezone.now()
    stored.save(update_fields=["sign_count", "last_used_at"])
    return stored
