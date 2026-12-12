# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anmeldung über OpenID Connect: mandari als Client des Identitätsdienstes eines Mandanten (Issue #95).

Code-Ablauf mit PKCE (S256), ``state`` und ``nonce`` je Anmeldung, in der Sitzung der Person (``VORGANG``) und nur
einmal einlösbar. Den Code löst mandari am Token-Endpunkt ein (``client_secret_basic`` oder ``client_secret_post``,
wie die Discovery es nennt), das ID-Token prüft joserfc:

- Signatur mit einem Schlüssel aus ``jwks_uri`` (bei unbekannter Schlüsselkennung einmal neu geladen), nur
  asymmetrische Verfahren (RS, PS, ES), nie ``none`` oder ``HS*``.
- ``iss`` gleich dem Aussteller der Discovery, ``aud`` enthält die Client-ID, bei mehreren Empfängern ``azp`` gleich
  der Client-ID, ``exp``, ``iat`` und ``nbf`` mit 60 Sekunden Spielraum, ``nonce`` gleich dem gemerkten Wert.
- ``iss`` in der Rückleitung (RFC 9207), wenn der Dienst ihn mitschickt, gleich dem Aussteller.

``userinfo`` ergänzt Angaben nur bei gleichem ``sub``. Alle Abrufe gehen über den geprüften Client
(``netz.client_argumente``): keine Adressen im eigenen Netz, keine Weiterleitungen, Antworten höchstens ``netz.MAX_ANTWORT``.
Discovery und Schlüssel liegen eine Stunde im Cache.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from collections.abc import Mapping
from typing import Any, Final
from urllib.parse import quote, urlencode

from django.core.cache import cache
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet

from ..models import SessionAnmeldedienst
from . import Angaben, AnmeldeError, netz

#: Erlaubte Signaturverfahren des ID-Tokens
ALGORITHMEN: Final = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512")
#: Spielraum für Zeitangaben im ID-Token (Sekunden)
SPIELRAUM: Final = 60
#: So lange liegen Discovery und Schlüssel im Cache (Sekunden)
CACHE_DAUER: Final = 3600
#: So lange gilt ein Fehlschlag der Discovery, bevor sie neu abgerufen wird (Sekunden)
FEHLER_CACHE_DAUER: Final = 60
FEHLGESCHLAGEN: Final = "fehlgeschlagen"
#: Werte von ``amr`` (RFC 8176), die eine Anmeldung mit mehreren Faktoren belegen
AMR_MFA: Final = frozenset({"mfa"})

#: Fehlercodes der Rückleitung (RFC 6749, OpenID Connect Core), die ins Prüfprotokoll dürfen; sonst „unbekannt“
FEHLERCODES: Final = frozenset(
    {
        "access_denied",
        "invalid_request",
        "unauthorized_client",
        "unsupported_response_type",
        "invalid_scope",
        "server_error",
        "temporarily_unavailable",
        "interaction_required",
        "login_required",
        "account_selection_required",
        "consent_required",
    }
)
FEHLER_DISCOVERY: Final = "Der Anmeldedienst ist nicht erreichbar oder falsch eingerichtet."
FEHLER_TOKEN: Final = "Die Anmeldung beim Anmeldedienst konnte nicht abgeschlossen werden."
FEHLER_ID_TOKEN: Final = "Die Antwort des Anmeldedienstes ist ungültig."


def _cache_schluessel(art: str, adresse: str) -> str:
    return f"sso:oidc:{art}:" + hashlib.sha256(adresse.encode()).hexdigest()


def discovery(dienst: SessionAnmeldedienst) -> dict[str, Any]:
    """``/.well-known/openid-configuration`` des Ausstellers, geprüft und eine Stunde im Cache."""
    aussteller = dienst.oidc_issuer.rstrip("/")
    schluessel = _cache_schluessel("discovery", aussteller)
    daten = cache.get(schluessel)
    if isinstance(daten, dict):
        return daten
    if daten == FEHLGESCHLAGEN:
        # Kurz gemerkter Fehlschlag: Jeder Aufruf der Anmeldeseite löste sonst einen Abruf aus
        raise AnmeldeError(FEHLER_DISCOVERY, protokoll="Discovery: kürzlich nicht erreichbar")
    try:
        daten = netz.json_holen(f"{aussteller}/.well-known/openid-configuration")
    except AnmeldeError:
        cache.set(schluessel, FEHLGESCHLAGEN, FEHLER_CACHE_DAUER)
        raise
    if str(daten.get("issuer", "")).rstrip("/") != aussteller:
        raise AnmeldeError(FEHLER_DISCOVERY, protokoll="Discovery: anderer Aussteller")
    for feld in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        if not netz.zulaessig(str(daten.get(feld, ""))):
            raise AnmeldeError(FEHLER_DISCOVERY, protokoll=f"Discovery: {feld} fehlt oder nicht zulässig")
    cache.set(schluessel, daten, CACHE_DAUER)
    return dict(daten)


def discovery_vergessen(dienst: SessionAnmeldedienst) -> None:
    """Discovery und gemerkten Fehlschlag verwerfen (beim Speichern der Einrichtung)."""
    cache.delete(_cache_schluessel("discovery", dienst.oidc_issuer.rstrip("/")))


def _schluessel(dienst: SessionAnmeldedienst, *, neu: bool = False) -> KeySet:
    adresse = str(discovery(dienst)["jwks_uri"])
    schluessel = _cache_schluessel("jwks", adresse)
    daten = None if neu else cache.get(schluessel)
    if not isinstance(daten, dict):
        daten = netz.json_holen(adresse)
        cache.set(schluessel, daten, CACHE_DAUER)
    try:
        return KeySet.import_key_set(daten)  # type: ignore[arg-type]
    except (JoseError, ValueError, TypeError, KeyError):
        raise AnmeldeError(FEHLER_DISCOVERY, protokoll="JWKS unlesbar") from None


def _challenge(verifier: str) -> str:
    """``code_challenge`` nach RFC 7636 (S256)."""
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode()


def anmeldeadresse(dienst: SessionAnmeldedienst, vorgang: dict[str, Any], redirect_uri: str) -> str:
    """Adresse beim Anmeldedienst; ``vorgang`` bekommt ``state``, ``nonce`` und ``verifier`` (für die Sitzung)."""
    vorgang.update(state=secrets.token_urlsafe(32), nonce=secrets.token_urlsafe(32), verifier=secrets.token_urlsafe(64))
    parameter: dict[str, str] = {
        "response_type": "code",
        "client_id": dienst.oidc_client_id,
        "redirect_uri": redirect_uri,
        "scope": dienst.oidc_scopes,
        "state": vorgang["state"],
        "nonce": vorgang["nonce"],
        "code_challenge": _challenge(vorgang["verifier"]),
        "code_challenge_method": "S256",
    }
    if dienst.mfa_from_idp and dienst.mfa_values:
        # Mehr-Faktor-Anmeldung anfordern; ob sie stattfand, zeigt erst das ID-Token
        parameter["acr_values"] = " ".join(str(wert) for wert in dienst.mfa_values)
    ziel = str(discovery(dienst)["authorization_endpoint"])
    return f"{ziel}{'&' if '?' in ziel else '?'}{urlencode(parameter)}"


def _token(
    dienst: SessionAnmeldedienst, meta: Mapping[str, Any], code: str, verifier: str, redirect_uri: str
) -> dict[str, Any]:
    """Code am Token-Endpunkt einlösen (Client-Anmeldung wie in der Discovery angeboten)."""
    from .einstellungen import client_secret

    felder = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri, "code_verifier": verifier}
    kopf = {"Content-Type": "application/x-www-form-urlencoded"}
    methoden = meta.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
    geheim = client_secret(dienst)
    if "client_secret_basic" in methoden:
        paar = f"{quote(dienst.oidc_client_id, safe='')}:{quote(geheim, safe='')}"
        kopf["Authorization"] = "Basic " + base64.b64encode(paar.encode()).decode()
    else:
        felder.update(client_id=dienst.oidc_client_id, client_secret=geheim)
    try:
        roh = netz.holen(str(meta["token_endpoint"]), methode="POST", kopf=kopf, inhalt=urlencode(felder).encode())
    except netz.NetzError as exc:
        raise AnmeldeError(FEHLER_TOKEN, protokoll=f"Token-Endpunkt: {exc}") from None
    try:
        daten = json.loads(roh)
    except ValueError:
        raise AnmeldeError(FEHLER_TOKEN, protokoll="Token-Endpunkt: kein JSON") from None
    if not isinstance(daten, dict):
        raise AnmeldeError(FEHLER_TOKEN, protokoll="Token-Endpunkt: kein Objekt")
    return daten


def rueckweg(
    dienst: SessionAnmeldedienst, vorgang: Mapping[str, Any], parameter: Mapping[str, str], redirect_uri: str
) -> Angaben:
    """Rückleitung prüfen, Code einlösen, ID-Token prüfen; Ergebnis: die Angaben der Person."""
    if not secrets.compare_digest(str(parameter.get("state", "")), str(vorgang.get("state", ""))):
        raise AnmeldeError(FEHLER_TOKEN, protokoll="state passt nicht")
    meta = discovery(dienst)
    aussteller = str(meta["issuer"])
    if ("iss" in parameter or meta.get("authorization_response_iss_parameter_supported")) and parameter.get(
        "iss"
    ) != aussteller:
        raise AnmeldeError(FEHLER_TOKEN, protokoll="iss der Rückleitung passt nicht")
    if parameter.get("error"):
        code = str(parameter["error"])
        raise AnmeldeError(
            "Der Anmeldedienst hat die Anmeldung abgelehnt.",
            protokoll=f"Fehler {code if code in FEHLERCODES else 'unbekannt'}",
        )
    code = str(parameter.get("code", ""))
    if not code:
        raise AnmeldeError(FEHLER_TOKEN, protokoll="kein Code")
    token = _token(dienst, meta, code, str(vorgang["verifier"]), redirect_uri)
    angaben = _id_token_pruefen(
        dienst, str(token.get("id_token", "")), aussteller=aussteller, nonce=str(vorgang["nonce"])
    )
    zusatz = _userinfo(meta, str(token.get("access_token", "")), angaben)
    return _angaben(dienst, {**zusatz, **angaben}, aussteller)


def _id_token_pruefen(dienst: SessionAnmeldedienst, id_token: str, *, aussteller: str, nonce: str) -> dict[str, Any]:
    if not id_token:
        raise AnmeldeError(FEHLER_ID_TOKEN, protokoll="kein ID-Token")
    token = None
    for neu in (False, True):
        try:
            token = jwt.decode(id_token, _schluessel(dienst, neu=neu), algorithms=list(ALGORITHMEN))
            break
        except JoseError:
            continue
    if token is None:
        raise AnmeldeError(FEHLER_ID_TOKEN, protokoll="Signatur des ID-Tokens ungültig")
    claims = dict(token.claims)
    pruefung = jwt.JWTClaimsRegistry(
        leeway=SPIELRAUM,
        iss={"essential": True, "value": aussteller},
        aud={"essential": True, "value": dienst.oidc_client_id},
        sub={"essential": True},
        exp={"essential": True},
        iat={"essential": True},
        nonce={"essential": True, "value": nonce},
    )
    try:
        pruefung.validate(claims)
    except JoseError as exc:
        raise AnmeldeError(FEHLER_ID_TOKEN, protokoll=f"ID-Token: {type(exc).__name__}") from None
    empfaenger = claims.get("aud")
    mehrere = isinstance(empfaenger, list) and len(empfaenger) > 1
    if (mehrere or "azp" in claims) and claims.get("azp") != dienst.oidc_client_id:
        raise AnmeldeError(FEHLER_ID_TOKEN, protokoll="azp passt nicht")
    return claims


def _userinfo(meta: Mapping[str, Any], access_token: str, claims: Mapping[str, Any]) -> dict[str, Any]:
    """Angaben von ``userinfo``, nur bei gleichem ``sub``; ohne Endpunkt oder Token nichts."""
    adresse = str(meta.get("userinfo_endpoint", ""))
    if not adresse or not access_token:
        return {}
    try:
        daten = json.loads(netz.holen(adresse, kopf={"Authorization": f"Bearer {access_token}"}))
    except (netz.NetzError, ValueError):
        return {}
    if not isinstance(daten, dict) or str(daten.get("sub", "")) != str(claims.get("sub", "")):
        return {}
    return daten


def _liste(wert: Any) -> tuple[str, ...]:
    if isinstance(wert, str):
        return (wert,)
    if isinstance(wert, list | tuple):
        return tuple(str(eintrag) for eintrag in wert if isinstance(eintrag, str | int))
    return ()


def _angaben(dienst: SessionAnmeldedienst, claims: Mapping[str, Any], aussteller: str) -> Angaben:
    amr = set(_liste(claims.get("amr")))
    acr = str(claims.get("acr", "") or "")
    erlaubte = {str(wert) for wert in dienst.mfa_values}
    bestaetigt = claims.get("email_verified")
    if isinstance(bestaetigt, str):
        bestaetigt = {"true": True, "false": False}.get(bestaetigt.strip().lower())
    return Angaben(
        issuer=aussteller,
        subject=str(claims["sub"]),
        email=str(claims.get(dienst.email_attribute or "email", "") or "").strip(),
        email_verified=bestaetigt if isinstance(bestaetigt, bool) else None,
        vorname=str(claims.get("given_name", "") or "")[:150],
        nachname=str(claims.get("family_name", "") or "")[:150],
        gruppen=_liste(claims.get(dienst.groups_attribute or "groups")),
        mfa=bool(amr & AMR_MFA) or (bool(acr) and acr in erlaubte),
        nachweis=f"amr={','.join(sorted(amr))[:80]} acr={acr[:80]}",
    )
