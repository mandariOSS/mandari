# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einreichen aus einer anderen mandari-Installation (Issue #542, ``docs/adr/20260929-befehle-synchron.md``).

Läuft mandari Work in einer anderen Installation als die Session der Verwaltung (etwa Work gehostet, Session im
Rechenzentrum der Kommune), sendet Work dieselben Befehle wie im selben Prozess, nur mit dem ``HttpClient``
(``hub.commands.clients``) über den allgemeinen Weg zwischen Installationen:

- ``GET  /api/v1/befehle/``: Verbindung prüfen. Antwortet mit dem Mandanten des Tokens (``mandant`` wie in
  ``tenant_ref``, Name, Kurzname), den erlaubten Befehlen und der Adresse des Rückmeldestands je Antrag.
- ``POST /api/v1/befehle/<befehl>/v<version>``: ``submission.submit`` und ``submission.withdraw``
  (``hub.commands.http.command_urlpatterns``) mit Pflicht-Header ``Idempotency-Key``; Anlagen als
  ``multipart/form-data``. Erfolg 201 mit der Quittung, Fehler nach RFC 9457.

**Anmeldung** mit dem Einreichungs-Token, das die Verwaltung der Fraktion ausstellt (``SessionAPIToken`` mit „Anträge
einreichen“, ``Authorization: Bearer <64 Zeichen>``), dieselben Regeln wie in der Session-API v1: gültig, Mandant
aktiv, erlaubte IP-Adressen (sonst 403) und Ratenlimit des Tokens (429 mit ``Retry-After``). Mandant und Auslöser
stehen im Token, nie in der Anfrage: Auslöser ist ``system:session.api-token.<Kennung>`` wie bei der Session-API v1,
ein abweichender Header ``Mandari-Tenant`` ergibt 403. Geprüft wird im Handler von Session
(``apps/session/commands.py``): Eine Organisation der anderen Installation kennt Session nicht, die Einreichung gehört
zum Token (``submitted_via_token``). Den Rückmeldestand liest Work mit demselben Token über die Session-API v1
(``GET /api/v1/session/<kurzname>/applications/<id>/feedback/``).

Access-Tokens des OpenID-Connect-Anbieters gelten hier nicht: Sie stehen für eine Person dieser Installation, die
Fraktion einer anderen Installation hat hier kein Konto.
"""

from __future__ import annotations

from typing import Final

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.urls import URLPattern, path, reverse
from django.views.decorators.csrf import csrf_exempt

from apps.session.commands import WITHDRAW, token_actor_ref
from apps.session.models import SessionAPIToken
from hub.commands import CommandError, Principal, command_urlpatterns
from hub.commands.http import problem_for

from .v1.auth import TOKEN_LENGTH, client_ip, rate_limit_exceeded

#: Befehle, die eine andere Installation mit einem Einreichungs-Token senden darf
BEFEHLE: Final = frozenset({"submission.submit", WITHDRAW})
REALM: Final = "mandari-session"

#: Feste Meldungen (nie mit Werten aus der Anfrage)
ANMELDUNG_FEHLT: Final = "Anmeldung mit dem Einreichungs-Token der Verwaltung erforderlich (Authorization: Bearer)."
TOKEN_UNGUELTIG: Final = "Das Einreichungs-Token ist unbekannt, deaktiviert oder abgelaufen."
DARF_NICHT_EINREICHEN: Final = "Dieses Token darf keine Anträge einreichen."
IP_NICHT_ERLAUBT: Final = "Das Token darf von dieser IP-Adresse nicht verwendet werden."
ZU_VIELE: Final = "Zu viele Anfragen mit diesem Token. Bitte in einer Minute erneut versuchen."
NUR_GET: Final = "Die Verbindung wird per GET geprüft."


def einreichungs_token(request: HttpRequest) -> SessionAPIToken | None:
    """
    Einreichungs-Token der Anfrage nach den Regeln oben; ``None`` ohne Bearer-Kopf, sonst ``CommandError``.

    Zählt jeden Aufruf für das Ratenlimit des Tokens und hält die letzte Nutzung fest (Betriebsdaten).
    """
    header = str(request.META.get("HTTP_AUTHORIZATION", ""))
    if not header.startswith("Bearer "):
        return None
    raw = header[7:].strip()
    token = (
        SessionAPIToken.objects.select_related("tenant").filter(token=SessionAPIToken.hash_token(raw)).first()
        if len(raw) == TOKEN_LENGTH
        else None
    )
    if token is None or not token.is_valid() or not token.tenant.is_active:
        raise CommandError.of(401, "nicht-authentifiziert", TOKEN_UNGUELTIG)
    if not token.can_submit_applications:
        raise CommandError.of(403, "keine-berechtigung", DARF_NICHT_EINREICHEN)
    ip = client_ip(request)
    if not token.check_ip(ip):
        raise CommandError.of(403, "keine-berechtigung", IP_NICHT_ERLAUBT)
    if rate_limit_exceeded(token):
        raise CommandError.of(429, "ratenlimit", ZU_VIELE, retry_after=60)
    token.record_usage(ip)
    return token


def anmeldung(request: HttpRequest) -> Principal | None:
    """Mandant, Auslöser und erlaubte Befehle aus dem Einreichungs-Token (``hub.commands.http.Authenticator``)."""
    token = einreichungs_token(request)
    if token is None:
        return None
    return Principal(tenant_ref=f"session:{token.tenant_id}", actor_ref=token_actor_ref(token), commands=BEFEHLE)


@csrf_exempt
def verbindung(request: HttpRequest) -> HttpResponse:
    """``GET /api/v1/befehle/``: Mandant des Tokens und erlaubte Befehle (Verbindung prüfen)."""
    try:
        if request.method != "GET":
            raise CommandError.of(405, "methode-nicht-erlaubt", NUR_GET, allow="GET")
        token = einreichungs_token(request)
        if token is None:
            raise CommandError.of(401, "nicht-authentifiziert", ANMELDUNG_FEHLT)
    except CommandError as exc:
        return problem_for(request, exc.problem, realm=REALM)
    tenant = token.tenant
    rueckmeldung = reverse(
        "session_api_v1:application_feedback", kwargs={"tenant_slug": tenant.slug, "application_id": _PLATZHALTER}
    )
    response = JsonResponse(
        {
            "mandant": f"session:{tenant.pk}",
            "name": tenant.name,
            "kurzname": tenant.slug,
            "befehle": sorted(BEFEHLE),
            "rueckmeldung": request.build_absolute_uri(rueckmeldung).replace(_PLATZHALTER, "{id}"),
        },
        json_dumps_params={"ensure_ascii": False},
    )
    response["Cache-Control"] = "no-store"
    return response


#: Platzhalter für die Kennung eines Antrags in der Adresse des Rückmeldestands
_PLATZHALTER: Final = "00000000-0000-4000-8000-000000000000"


def urlpatterns() -> list[URLPattern]:
    """Adressen unter ``api/v1/befehle/`` (eingebunden mit dem Modul Session)."""
    return [path("", verbindung, name="verbindung"), *command_urlpatterns(anmeldung, realm=REALM)]
