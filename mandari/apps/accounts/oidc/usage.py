# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Prüfprotokoll je Token: jeder Aufruf der Schnittstelle mit einem Access-Token des Anbieters (Issue #1591).

Ausgabe und Widerruf eines Tokens stehen im Sicherheitsprotokoll (:mod:`.audit`). Hier steht, was eine Anwendung mit
einem Token getan hat: Zeitpunkt, Anwendung, Person, Token, Kette, Methode, Pfad, Antwortstatus und Adresse.

So entsteht ein Eintrag:

1. :class:`TokenUseMiddleware` legt für jede Anfrage mit ``Authorization: Bearer mandari_at_…`` einen leeren
   Merkzettel an (``contextvars``, je Anfrage).
2. Wer ein Token prüft, notiert es mit :func:`note`: :func:`.access.authenticate` für alle Ressourcen der
   Schnittstelle, der Validator für ``/oauth/userinfo/``. Ungültige Tokens werden nie notiert; sie haben keine Kennung.
3. Nach der Antwort schreibt die Middleware genau einen Eintrag mit dem Status der Antwort, auch bei 403 und 404 (die
   Anwendung hat es versucht). Abgewiesen wegen der Grenze der Anwendung (429) wird nicht protokolliert: Das hält die
   Tabelle klein, wenn eine Anwendung in einer Schleife hängt, und die Grenze selbst steht im Zähler.

Die Kennung des Tokens ist sein Primärschlüssel; ``kette`` ist die Familie seiner Refresh-Tokens (``token_family``
der Bibliothek) und fasst alle Tokens einer Anmeldung zusammen. Kein Fremdschlüssel auf das Token: Abgelaufene Tokens
löscht ``cleartokens``, das Protokoll bleibt bis zu seiner Frist (``OIDC_TOKEN_USE_RETENTION_DAYS``, Standard 90 Tage;
Löschung mit ``manage.py oidc_zugriffe_aufraeumen``). Nie im Protokoll: das Token selbst, Abfrageparameter, Inhalte.

Fehler beim Schreiben brechen die Antwort nicht ab (wie die Ausgabe von Tokens im Sicherheitsprotokoll).
"""

from __future__ import annotations

import contextvars
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final

from django.conf import settings
from django.db import transaction
from django.http import HttpRequest, HttpResponseBase
from django.utils import timezone

logger = logging.getLogger(__name__)

#: Höchstlänge des Pfads im Protokoll (längere werden gekürzt)
MAX_PATH_LENGTH: Final = 400
#: Standardfrist in Tagen (``OIDC_TOKEN_USE_RETENTION_DAYS``)
DEFAULT_RETENTION_DAYS: Final = 90
#: Präfix der Access-Tokens im Header (``access.ACCESS_TOKEN_PREFIX``), ohne Import zur Ladezeit der Einstellungen
_BEARER_PREFIX: Final = "bearer mandari_at_"
#: Antworten mit diesem Status werden nicht protokolliert (Grenze der Anwendung, siehe Moduldokumentation)
_NOT_RECORDED: Final = frozenset({429})


@dataclass
class _Noted:
    """Das geprüfte Token einer Anfrage."""

    token_id: int
    client_id: str
    application_id: int | None
    user_id: Any
    scopes: str
    chain: Any = None


@dataclass
class _Slip:
    """Merkzettel einer Anfrage; die Middleware legt ihn an, :func:`note` füllt ihn."""

    noted: _Noted | None = None


_CURRENT: contextvars.ContextVar[_Slip | None] = contextvars.ContextVar("oidc_token_use", default=None)


def retention_days() -> int:
    """Frist der Einträge in Tagen (``OIDC_TOKEN_USE_RETENTION_DAYS``); 0 = keine Löschung."""
    return int(getattr(settings, "OIDC_TOKEN_USE_RETENTION_DAYS", DEFAULT_RETENTION_DAYS))


def note(token: Any, scopes: Any = None) -> None:
    """
    Gültiges Access-Token dieser Anfrage merken (Modell ``OAuthAccessToken``). Ohne Middleware (Befehl, Test ohne
    Anfrage) geschieht nichts. ``scopes``: die wirksamen Scopes, sonst die des Tokens.
    """
    slip = _CURRENT.get()
    if slip is None or token is None or getattr(token, "pk", None) is None:
        return
    application = getattr(token, "application", None)
    if isinstance(scopes, str):
        scope_text = scopes
    elif scopes is not None:
        scope_text = " ".join(sorted(str(scope) for scope in scopes))
    else:
        scope_text = str(getattr(token, "scope", "") or "")
    slip.noted = _Noted(
        token_id=int(token.pk),
        client_id=str(getattr(application, "client_id", "") or ""),
        application_id=getattr(application, "pk", None),
        user_id=getattr(token, "user_id", None),
        scopes=scope_text[:500],
        chain=_chain_of(token),
    )


def _chain_of(token: Any) -> Any:
    """Familie der Refresh-Tokens: aus dem Refresh-Token, das dieses Token erzeugt hat, sonst aus seinem eigenen."""
    for attribute in ("source_refresh_token", "refresh_token"):
        try:
            refresh = getattr(token, attribute, None)
        except Exception:  # RelatedObjectDoesNotExist: kein Refresh-Token (Client Credentials)
            refresh = None
        family = getattr(refresh, "token_family", None) if refresh is not None else None
        if family:
            return family
    return None


def _wants_slip(request: HttpRequest) -> bool:
    header = str(request.META.get("HTTP_AUTHORIZATION", ""))
    return header[: len(_BEARER_PREFIX)].lower() == _BEARER_PREFIX


class TokenUseMiddleware:
    """Schreibt nach der Antwort einen Eintrag, wenn die Anfrage ein gültiges Access-Token trug (siehe oben)."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        if not _wants_slip(request):
            return self.get_response(request)
        slip = _Slip()
        marker = _CURRENT.set(slip)
        try:
            response = self.get_response(request)
        finally:
            _CURRENT.reset(marker)
        if slip.noted is not None and response.status_code not in _NOT_RECORDED:
            _record(request, slip.noted, response.status_code)
        return response


def _record(request: HttpRequest, noted: _Noted, status: int) -> None:
    from apps.common import audit_core

    from .models import OAuthTokenUse

    ip_address, _user_agent = audit_core.get_client_meta(request)
    try:
        with transaction.atomic():
            OAuthTokenUse.objects.create(
                token_id=noted.token_id,
                chain=noted.chain,
                application_id=noted.application_id,
                client_id=noted.client_id[:100],
                user_id=noted.user_id,
                method=str(request.method or "")[:10],
                path=str(request.path or "")[:MAX_PATH_LENGTH],
                status=int(status),
                scopes=noted.scopes,
                ip_address=ip_address,
            )
    except Exception:
        logger.exception("Zugriff mit Access-Token konnte nicht protokolliert werden")


#: Zeilen je Löschschritt (kurze Transaktionen)
PURGE_BATCH_SIZE: Final = 5000


def purge(cutoff: datetime, *, batch_size: int = PURGE_BATCH_SIZE) -> int:
    """Einträge vor ``cutoff`` schrittweise löschen; Ergebnis: Anzahl."""
    from .models import OAuthTokenUse

    deleted = 0
    while True:
        ids = list(OAuthTokenUse.objects.filter(created__lt=cutoff).values_list("pk", flat=True)[:batch_size])
        if not ids:
            return deleted
        count, _per_model = OAuthTokenUse.objects.filter(pk__in=ids).delete()
        deleted += int(count)


def cutoff_for(days: int) -> datetime:
    return timezone.now() - timedelta(days=days)


# ---------------------------------------------------------------------------
# Lesen: für die Person, den Bereich der Anwendung und die Plattform-Administration
# ---------------------------------------------------------------------------

#: Höchstzahl der Einträge auf einer Seite der Oberfläche
LIST_LIMIT: Final = 50


def for_person(user: Any, application_id: Any, *, limit: int = LIST_LIMIT) -> list[Any]:
    """Die jüngsten Zugriffe einer Anwendung im Namen dieser Person."""
    from .models import OAuthTokenUse

    if getattr(user, "pk", None) is None:
        return []
    return list(
        OAuthTokenUse.objects.filter(user_id=user.pk, application_id=application_id).order_by("-created")[:limit]
    )


def for_application(application: Any, *, limit: int = LIST_LIMIT) -> list[Any]:
    """Die jüngsten Zugriffe einer Anwendung, mit Person (für den Bereich, der sie registriert hat)."""
    from .models import OAuthTokenUse

    return list(
        OAuthTokenUse.objects.filter(application_id=application.pk).select_related("user").order_by("-created")[:limit]
    )


def last_use_by_application(user: Any) -> dict[int, Any]:
    """Letzter Zugriff je Anwendung im Namen der Person (für „Verbundene Anwendungen“)."""
    from django.db.models import Max

    from .models import OAuthTokenUse

    if getattr(user, "pk", None) is None:
        return {}
    rows = (
        OAuthTokenUse.objects.filter(user_id=user.pk, application_id__isnull=False)
        .values("application_id")
        .annotate(last=Max("created"))
    )
    return {int(row["application_id"]): row["last"] for row in rows}
