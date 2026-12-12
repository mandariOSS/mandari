# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abrufe beim Anmeldedienst (Issue #95): Discovery, Schlüssel, Token, ``userinfo`` und SAML-Metadaten.

Die Adressen trägt die Verwaltung eines Mandanten ein. Damit sie nicht ins eigene Netz der Installation zeigen
(SSRF), gilt beim Speichern und bei jedem Abruf:

- nur ``https`` und ein öffentlicher Name; beim Verbindungsaufbau prüft der Client die aufgelöste Adresse und
  verbindet nur mit ihr (``insight_core.services.safe_fetch``, streng), ohne Weiterleitungen;
- Hosts im eigenen Netz (etwa ein Keycloak der Verwaltung im Rechenzentrum) gibt nur der Betrieb frei:
  ``SSO_ERLAUBTE_HOSTS``. Für sie gilt die Prüfung der Adresse nicht; ``http`` nur zusätzlich mit ``SSO_HTTP_ERLAUBT``
  (Entwicklung und Rauchtest).

Antworten werden höchstens ``MAX_ANTWORT`` Bytes weit gelesen. Fehler nennen nur einen festen Grund, nie Inhalte.
"""

from __future__ import annotations

import ipaddress
import json
import time
from typing import Any, Final
from urllib.parse import urlsplit

import httpx
from django.conf import settings
from django.core.exceptions import ValidationError

TIMEOUT: Final = httpx.Timeout(10.0, connect=5.0)
USER_AGENT: Final = "mandari-session (Anmeldedienst)"
MAX_ANTWORT: Final = 1024 * 1024
#: Höchstdauer eines Abrufs insgesamt (Sekunden); ``TIMEOUT`` gilt je Lesevorgang, ein tröpfelnder Dienst hielte sonst
#: einen Worker lange fest
GESAMTFRIST: Final = 20.0
MAX_ADRESSE: Final = 500

UNGUELTIG: Final = "Bitte eine vollständige Adresse angeben, z. B. https://login.example.org/realms/verwaltung."
NUR_HTTPS: Final = "Der Anmeldedienst muss über https erreichbar sein."
EIGENES_NETZ: Final = "Die Adresse zeigt ins eigene Netz. Solche Hosts gibt nur der Betrieb frei."


class NetzError(Exception):
    """Abruf gescheitert; die Meldung ist ein fester Grund fürs Protokoll."""


def freigegebene_hosts() -> frozenset[str]:
    eintraege = getattr(settings, "SSO_ERLAUBTE_HOSTS", ()) or ()
    return frozenset(str(host).strip().lower().rstrip(".") for host in eintraege if str(host).strip())


def _host(adresse: str) -> str:
    return (urlsplit(adresse).hostname or "").lower().rstrip(".")


def freigegeben(adresse: str) -> bool:
    return _host(adresse) in freigegebene_hosts()


def adresse_pruefen(roh: str) -> str:
    """Adresse eines Anmeldedienstes (ohne abschließenden Schrägstrich); sonst ``ValidationError`` mit fester Meldung."""
    adresse = (roh or "").strip().rstrip("/")
    try:
        teile = urlsplit(adresse)
    except ValueError:
        raise ValidationError(UNGUELTIG) from None
    host = _host(adresse)
    if not host or teile.scheme not in ("http", "https") or len(adresse) > MAX_ADRESSE or teile.fragment:
        raise ValidationError(UNGUELTIG)
    if teile.username or teile.password:
        raise ValidationError(UNGUELTIG)
    if host in freigegebene_hosts():
        if teile.scheme != "https" and not getattr(settings, "SSO_HTTP_ERLAUBT", False):
            raise ValidationError(NUR_HTTPS)
        return adresse
    if teile.scheme != "https":
        raise ValidationError(NUR_HTTPS)
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        ip = None
    if ip is not None and not ip.is_global:
        raise ValidationError(EIGENES_NETZ)
    letzte = host.rsplit(".", 1)[-1]
    if ip is None and (
        "." not in host or host.endswith(".localhost") or not (letzte.isalpha() or letzte.startswith("xn--"))
    ):
        raise ValidationError(EIGENES_NETZ)
    return adresse


def zulaessig(adresse: str) -> bool:
    """Besteht die Adresse die Prüfung von ``adresse_pruefen``?"""
    try:
        adresse_pruefen(adresse)
    except ValidationError:
        return False
    return True


def client_argumente(adresse: str) -> dict[str, Any]:
    """Argumente für einen ``httpx.Client`` (auch Authlibs ``OAuth2Client``) zu Abrufen beim Anmeldedienst."""
    basis: dict[str, Any] = {
        "timeout": TIMEOUT,
        "follow_redirects": False,
        "headers": {"User-Agent": USER_AGENT, "Accept": "application/json"},
    }
    if freigegeben(adresse):
        return basis
    from insight_core.services import safe_fetch

    return safe_fetch.guarded_client_kwargs(strict=True, **basis)


def holen(
    adresse: str,
    *,
    accept: str = "application/json",
    methode: str = "GET",
    kopf: dict[str, str] | None = None,
    inhalt: bytes | None = None,
) -> bytes:
    """
    Abruf einer geprüften Adresse; Antwort höchstens ``MAX_ANTWORT`` Bytes (beim Lesen abgebrochen), sonst
    ``NetzError``. Nur Status 200 gilt.
    """
    if not zulaessig(adresse):
        raise NetzError("Adresse nicht zulässig")
    argumente = client_argumente(adresse)
    argumente["headers"] = {**argumente["headers"], "Accept": accept, **(kopf or {})}
    beginn = time.monotonic()
    try:
        with httpx.Client(**argumente) as client, client.stream(methode, adresse, content=inhalt) as antwort:
            if antwort.status_code != 200:
                raise NetzError(f"Status {antwort.status_code}")
            puffer = bytearray()
            for teil in antwort.iter_bytes():
                puffer.extend(teil)
                if len(puffer) > MAX_ANTWORT:
                    raise NetzError("Antwort zu groß")
                if time.monotonic() - beginn > GESAMTFRIST:
                    raise NetzError("Antwort zu langsam")
            return bytes(puffer)
    except httpx.HTTPError as exc:
        raise NetzError(type(exc).__name__) from None
    except Exception as exc:  # Abweisung durch die Prüfung der Adresse (safe_fetch)
        if isinstance(exc, NetzError):
            raise
        raise NetzError("Adresse nicht erreichbar") from None


def json_holen(adresse: str) -> dict[str, Any]:
    """JSON-Objekt von einer geprüften Adresse; sonst ``AnmeldeError`` (Anmeldedienst nicht erreichbar)."""
    from . import AnmeldeError

    try:
        daten = json.loads(holen(adresse))
    except NetzError as exc:
        raise AnmeldeError("Der Anmeldedienst ist nicht erreichbar.", protokoll=f"Abruf: {exc}") from None
    except ValueError:
        raise AnmeldeError("Der Anmeldedienst ist nicht erreichbar.", protokoll="Abruf: kein JSON") from None
    if not isinstance(daten, dict):
        raise AnmeldeError("Der Anmeldedienst ist nicht erreichbar.", protokoll="Abruf: kein Objekt")
    return daten
