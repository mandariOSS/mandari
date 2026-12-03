# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Access-Tokens des OpenID-Connect-Anbieters erzeugen und prüfen (Issue #1206).

Ressourcen wie die Session-API rufen :func:`authenticate` auf und bekommen ein :class:`OAuthAccess`: wer
handelt (eine Person oder ein Dienst), für welche Anwendung, mit welchen Scopes und, bei einem gebundenen Dienst,
mit welcher Bindung (:mod:`.bindings`). Was daraus an Rechten folgt, entscheidet die Ressource; die Plattform kennt
keine Fachbegriffe.

Geschützte Scopes (``catalog.PROTECTED``, #565) wirken nur, solange die Person einen zweiten Faktor hat; das prüft
:func:`authenticate` bei jedem Abruf.

Grenzen je Anwendung (#1591): :func:`authenticate` zählt jede Anfrage über alle Tokens der Anwendung und lehnt über
``rate_limit_per_minute`` hinaus mit :class:`RateLimited` ab (Ressourcen antworten mit 429). ``OAuthAccess.page_size``
begrenzt Listen auf ``max_page_size`` Einträge je Seite. ``OAuthAccess.owner`` nennt den Bereich, der die Anwendung
registriert hat (Kommune oder Fraktion); bei Ressourcen derselben Art gilt sie nur dort (``bindings.allows``).

Prüfprotokoll je Token (#1591): Jedes gültige Token, das :func:`authenticate` prüft, steht mit Methode, Pfad und Status
der Antwort im Protokoll der Zugriffe (:mod:`.usage`).

Tokens tragen ein Präfix (``mandari_at_`` bzw. ``mandari_rt_``). So erkennen Secret-Scanner sie, und die
Session-API unterscheidet sie ohne Datenbankzugriff von ihren eigenen API-Tokens (64 Zeichen ohne Präfix).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from typing import Any

from . import bindings, catalog, provider_enabled, throttle, usage

ACCESS_TOKEN_PREFIX = "mandari_at_"
REFRESH_TOKEN_PREFIX = "mandari_rt_"
#: Zufallsbytes je Token (256 Bit; ``token_urlsafe`` liefert daraus 43 Zeichen)
TOKEN_BYTES = 32
#: Längere Eingaben sind nie ein Token und werden gar nicht erst gehasht
MAX_TOKEN_LENGTH = 256


def generate_access_token(request: Any = None) -> str:
    """Neues Access-Token (``ACCESS_TOKEN_GENERATOR``)."""
    return ACCESS_TOKEN_PREFIX + secrets.token_urlsafe(TOKEN_BYTES)


def generate_refresh_token(request: Any = None) -> str:
    """Neues Refresh-Token (``REFRESH_TOKEN_GENERATOR``)."""
    return REFRESH_TOKEN_PREFIX + secrets.token_urlsafe(TOKEN_BYTES)


def checksum(raw: str) -> str:
    """SHA-256 über das Token, wie ``token_checksum`` der Bibliothek."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class InvalidAccessToken(Exception):  # noqa: N818 – Begriff aus RFC 6750 (invalid_token)
    """Das Token ist unbekannt, abgelaufen, widerrufen, oder seine Anwendung bzw. Person ist gesperrt."""


class RateLimited(InvalidAccessToken):
    """
    Die Anwendung hat ihre Anfragen dieser Minute verbraucht (``rate_limit_per_minute``, #1591).

    Unterklasse von :class:`InvalidAccessToken`: Eine Ressource, die die Grenze nicht eigens meldet, lehnt die Anfrage
    trotzdem ab. Ressourcen der Schnittstelle antworten mit 429 und ``Retry-After`` (:attr:`retry_after` Sekunden).
    """

    def __init__(self, retry_after: int) -> None:
        super().__init__(f"Ratenlimit der Anwendung, erneut in {retry_after} s")
        self.retry_after = retry_after


@dataclass(frozen=True)
class OAuthAccess:
    """Ein gültiges Access-Token: Anwendung, handelnde Person (oder keine) und wirksame Scopes."""

    token_id: int
    client_id: str
    application_name: str
    #: die Person, in deren Namen die Anwendung handelt; ``None`` bei einem Dienst (Client Credentials)
    user: Any | None
    scopes: frozenset[str]
    #: Bindung der Anwendung an genau einen Bereich (``OAuthApplication.binding``), sonst ``""``
    binding: str = ""
    #: Bereich, der die Anwendung registriert hat (``OAuthApplication.owner``, #1591), sonst ``""``
    owner: str = ""
    #: Höchstens so viele Einträge je Seite in Listen (``OAuthApplication.max_page_size``)
    max_page_size: int = 100

    @property
    def acts_for_person(self) -> bool:
        return self.user is not None

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes

    def has_any_scope(self, scopes: tuple[str, ...] | frozenset[str]) -> bool:
        """Hat das Token wenigstens einen dieser Scopes (Operation mit mehreren gleichwertigen Scopes)?"""
        return bool(self.scopes & frozenset(scopes))

    def page_size(self, requested: int) -> int:
        """Einträge je Seite: höchstens ``max_page_size`` der Anwendung, mindestens einer."""
        return max(1, min(int(requested), int(self.max_page_size)))

    def allows(self, kind: str, key: str) -> bool:
        """Gilt die Anwendung für den Bereich ``kind:key`` (Anwendung einer Kommune nur bei ihr, ``bindings.allows``)?"""
        return bindings.allows(self.owner, kind, key)


def has_second_factor(user: Any) -> bool:
    """Hat das Konto einen zweiten Faktor (bestätigter TOTP-Generator oder Sicherheitsschlüssel)?"""
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    from ..services import TwoFactorService
    from ..webauthn_service import has_credentials

    return bool(TwoFactorService().is_2fa_enabled(user) or has_credentials(user))


def looks_like_access_token(raw: str) -> bool:
    """Trägt ``raw`` das Präfix der Access-Tokens, und ist der Anbieter eingeschaltet?"""
    return provider_enabled() and isinstance(raw, str) and raw.startswith(ACCESS_TOKEN_PREFIX)


def effective_scopes(granted: str, application: Any, user: Any) -> frozenset[str]:
    """
    Scopes eines Tokens, die jetzt wirken: nur solche, die die Anwendung noch haben darf, und geschützte nur, solange
    die Person einen zweiten Faktor hat (#565). Gilt für Anfragen mit dem Token und für die Introspektion (#1206).
    """
    scopes = frozenset(granted.split()) & frozenset(application.scope_list)
    if scopes & catalog.PROTECTED and not has_second_factor(user):
        # Zweiter Faktor entfernt: geschützte Scopes gelten ab sofort nicht mehr (#565)
        scopes -= catalog.PROTECTED
    return scopes


def authenticate(raw: str, *, resource_uri: str = "") -> OAuthAccess:
    """
    Prüft ein Access-Token und liefert, wofür es gilt.

    Wirksam sind nur Scopes, die die Anwendung jetzt noch haben darf: Nimmt die Plattform-Administration einer
    Anwendung einen Scope weg, verlieren auch ihre bestehenden Tokens ihn. Ist das Token an Ressourcen gebunden
    (RFC 8707), muss ``resource_uri`` dazu passen.

    Jeder Aufruf zählt als Anfrage der Anwendung (``rate_limit_per_minute`` über alle ihre Tokens).

    Raises: :class:`InvalidAccessToken`, bei überschrittener Grenze der Anwendung :class:`RateLimited`
    """
    if not looks_like_access_token(raw) or len(raw) > MAX_TOKEN_LENGTH:
        raise InvalidAccessToken
    from .models import OAuthAccessToken

    digest = checksum(raw)
    token = (
        OAuthAccessToken.objects.select_related("application", "user", "source_refresh_token", "refresh_token")
        .filter(token_checksum=digest)
        .first()
    )
    if token is None or not hmac.compare_digest(str(token.token_checksum), digest) or token.is_expired():
        raise InvalidAccessToken
    application = token.application
    if application is None or not application.is_usable(None):
        raise InvalidAccessToken
    user = token.user
    if user is not None and not user.is_active:
        raise InvalidAccessToken
    if token.resource and not (resource_uri and token.allows_audience(resource_uri)):
        raise InvalidAccessToken
    scopes = effective_scopes(str(token.scope), application, user)
    # Prüfprotokoll je Token (#1591): die Middleware schreibt den Eintrag mit dem Status der Antwort
    usage.note(token, scopes)
    if throttle.application_exceeded(int(application.pk), int(application.rate_limit_per_minute or 0)):
        raise RateLimited(throttle.seconds_until_next_window())
    return OAuthAccess(
        token_id=int(token.pk),
        client_id=str(application.client_id),
        application_name=str(application.name or application.client_id),
        user=user,
        scopes=scopes,
        binding=str(application.binding or ""),
        owner=str(application.owner or ""),
        max_page_size=int(application.max_page_size or 1),
    )
