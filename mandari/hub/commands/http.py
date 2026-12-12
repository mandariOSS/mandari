# SPDX-License-Identifier: AGPL-3.0-or-later
"""
HTTP-Weg für Befehle: ``POST …/<befehl>/v<version>`` (``docs/adr/20260929-befehle-synchron.md``).

- Anmeldung: Die Installation übergibt ``authenticate``; es bildet die Anfrage (z. B. ein Token mit
  Berechtigungsumfang) auf einen ``Principal`` ab: Mandant, Auslöser und erlaubte Befehle. Ohne
  gültige Anmeldung 401, ohne Berechtigung 403. Mandant und Auslöser stammen immer aus der Anmeldung;
  ein abweichender Header ``Mandari-Tenant`` ergibt 403.
- Pflicht-Header ``Idempotency-Key`` (IETF-Entwurf, als String mit oder ohne Anführungszeichen),
  sonst 400. Inhalt als JSON-Objekt, höchstens 64 Ebenen tief verschachtelt (sonst 400).
- **Anlagen** (#540): Ein Befehl mit Dateien kommt als ``multipart/form-data``. Der Teil ``body`` trägt den Inhalt als
  JSON-Objekt, jede Datei steht in einem Teil ``attachment``. Der Inhalt nennt die Dateien wie im selben Prozess mit
  Name, Größe und SHA-256; die Anlagen des Befehls sind die Dateien je SHA-256, und der Eigentümer prüft, dass beides
  zusammenpasst. Höchstens ``MAX_ATTACHMENTS`` Dateien mit zusammen ``MAX_ATTACHMENT_BYTES`` (sonst 413), andere
  Teile ergeben 400.
- Erfolg: ``201`` mit der Quittung als JSON, bei Wiederholung dieselbe. Fehler:
  ``application/problem+json`` nach RFC 9457, gleich den Problemen des ``InProcessClient``.

Die Adressen bindet die Installation ein, sobald ein Eigentümer Befehle über HTTP anbietet (etwa das
Profil Einreichung):

    path("api/v1/befehle/", include(command_urlpatterns(authenticate=token_principal)))

Die gemeinsame Schnittstelle (``hub.api.befehle``) nutzt dieselben Bausteine (``command_from_request``,
``receipt_response``, ``problem_for``) für ihre Adressen je Mandantenbereich. Dort nennt die Adresse den Mandanten,
und die Anmeldung gilt einer Person, nicht einem Mandanten (``Principal.tenant_ref`` ist ``None``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, replace
from typing import Any, Final

from django.core.exceptions import RequestDataTooBig, SuspiciousOperation
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.http.multipartparser import MultiPartParserError
from django.urls import URLPattern, path
from django.views.decorators.csrf import csrf_exempt

from apps.common.api.idempotency import IDEMPOTENCY_HEADER, KEY_MISSING, KEY_MISSING_KIND, parse_idempotency_key
from apps.common.api.problems import problem_response

from .dispatcher import Dispatcher, get_dispatcher
from .problems import CommandError, Problem
from .types import ACTOR_REF_RE, TENANT_REF_RE, TOO_DEEP, Command, Receipt, exceeds_depth

logger = logging.getLogger("hub.commands")

TENANT_HEADER: Final = "Mandari-Tenant"
CORRELATION_HEADER: Final = "X-Correlation-ID"
ALL_COMMANDS: Final = "*"
#: Feste Meldung bei einer anderen Methode als POST
POST_ONLY: Final = "Befehle werden per POST gesendet."

JSON: Final = "application/json"
MULTIPART: Final = "multipart/form-data"
#: Teile einer Anfrage mit Dateien: der Inhalt als JSON-Objekt und je Datei ein Teil ``attachment``
BODY_PART: Final = "body"
ATTACHMENT_PART: Final = "attachment"
#: Höchstzahl der Dateien je Befehl und ihre Größe zusammen; die Grenze je Datei prüft der Eigentümer.
MAX_ATTACHMENTS: Final = 20
MAX_ATTACHMENT_BYTES: Final = 100 * 1024 * 1024

#: Feste Meldungen zum Format (nie mit Werten aus der Anfrage)
UNSUPPORTED_FORMAT: Final = "Der Inhalt muss application/json sein, mit Dateien multipart/form-data."
TOO_LARGE: Final = "Der Inhalt ist zu groß."
NO_JSON: Final = "Der Inhalt ist kein gültiges JSON."
NO_OBJECT: Final = "Der Inhalt muss ein JSON-Objekt sein."
BAD_PARTS: Final = (
    "Mit Dateien kommt der Inhalt als genau ein Teil body (JSON-Objekt) und jede Datei als Teil attachment."
)
BAD_MULTIPART: Final = "Die Anfrage lässt sich nicht als multipart/form-data lesen."
TOO_MANY_ATTACHMENTS: Final = (
    f"Höchstens {MAX_ATTACHMENTS} Dateien mit zusammen {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB je Befehl."
)
_BLOCK: Final = 1024 * 1024


@dataclass(frozen=True)
class Principal:
    """
    Angemeldeter Aufrufer: Mandant, Auslöser und erlaubte Befehle (``*`` für alle).

    ``tenant_ref`` ``None``: Die Anmeldung gilt keinem bestimmten Mandanten (eine Person mit Access-Token oder
    Browser-Sitzung). Den Mandanten nennt dann die Adresse, und der Handler des Eigentümers prüft, was die Person
    dort darf. Der allgemeine Weg zwischen Installationen (``command_urlpatterns``) verlangt einen Mandanten.
    """

    tenant_ref: str | None
    actor_ref: str | None
    commands: Collection[str]

    def __post_init__(self) -> None:
        if self.tenant_ref is not None and not TENANT_REF_RE.fullmatch(self.tenant_ref):
            raise ValueError("tenant_ref muss session:<uuid>, org:<uuid> oder source:<uuid> sein")
        if self.actor_ref is not None and not ACTOR_REF_RE.fullmatch(self.actor_ref):
            raise ValueError("actor_ref muss user:<uuid> oder system:<auftrag> sein")

    def may(self, name: str) -> bool:
        return ALL_COMMANDS in self.commands or name in self.commands


Authenticator = Callable[[HttpRequest], Principal | None]


def command_urlpatterns(
    authenticate: Authenticator, dispatcher: Dispatcher | None = None, *, realm: str = "mandari"
) -> list[URLPattern]:
    """Adressen des HTTP-Wegs; ``dispatcher`` Standard: der Dispatcher der Installation."""
    view = csrf_exempt(CommandView(authenticate, dispatcher, realm=realm))
    return [path("<str:name>/v<int:version>", view, name="command")]


class CommandView:
    """Nimmt einen Befehl über HTTP an und gibt ihn an den Dispatcher weiter."""

    def __init__(self, authenticate: Authenticator, dispatcher: Dispatcher | None, *, realm: str) -> None:
        self.authenticate = authenticate
        self.dispatcher = dispatcher
        self.realm = realm

    def __call__(self, request: HttpRequest, name: str, version: int) -> HttpResponse:
        try:
            command = self._command(request, name, version)
            receipt = (self.dispatcher or get_dispatcher()).dispatch(command)
        except CommandError as exc:
            return problem_for(request, exc.problem, realm=self.realm)
        return receipt_response(receipt)

    def _command(self, request: HttpRequest, name: str, version: int) -> Command:
        if request.method != "POST":
            raise CommandError.of(405, "methode-nicht-erlaubt", POST_ONLY, allow="POST")
        principal = self.authenticate(request)
        if principal is None:
            raise CommandError.of(
                401, "nicht-authentifiziert", "Gültige Anmeldung erforderlich (Authorization: Bearer)."
            )
        if parse_idempotency_key(request.headers.get(IDEMPOTENCY_HEADER)) is None:
            raise CommandError.of(400, KEY_MISSING_KIND, KEY_MISSING)
        tenant = request.headers.get(TENANT_HEADER)
        if principal.tenant_ref is None or (tenant and tenant != principal.tenant_ref) or not principal.may(name):
            raise CommandError.of(403, "keine-berechtigung", "Diese Anmeldung darf den Befehl hier nicht senden.")
        return command_from_request(
            request, name, version, tenant_ref=principal.tenant_ref, actor_ref=principal.actor_ref
        )


def command_from_request(
    request: HttpRequest, name: str, version: int, *, tenant_ref: str, actor_ref: str | None
) -> Command:
    """
    Befehl aus einer angemeldeten Anfrage: ``Idempotency-Key`` (sonst 400), Inhalt als JSON-Objekt, mit Dateien als
    ``multipart/form-data`` (sonst 400, 413 oder 415), Korrelation aus ``X-Correlation-ID`` (sonst neu). Mandant und
    Auslöser kommen vom Aufrufer, immer aus Anmeldung und Adresse, nie aus dem Inhalt.
    """
    key = parse_idempotency_key(request.headers.get(IDEMPOTENCY_HEADER))
    if key is None:
        raise CommandError.of(400, KEY_MISSING_KIND, KEY_MISSING)
    if request.content_type == MULTIPART:
        body, attachments = _multipart(request)
    elif request.content_type == JSON:
        body, attachments = _json_object(_raw_body(request)), {}
    else:
        raise CommandError.of(415, "format-nicht-unterstuetzt", UNSUPPORTED_FORMAT)
    return Command(
        name=name,
        version=version,
        body=body,
        idempotency_key=key,
        tenant_ref=tenant_ref,
        actor_ref=actor_ref,
        correlation_id=_uuid_or_new(request.headers.get(CORRELATION_HEADER)),
        attachments=attachments,
    )


def read_form(request: HttpRequest) -> None:
    """
    Liest die Teile einer ``multipart/form-data``-Anfrage einmal (danach in ``request.POST`` und ``request.FILES``);
    eine zu große Anfrage ergibt 413, eine unlesbare 400. Wer ``request.POST`` vor ``command_from_request`` liest
    (etwa die CSRF-Prüfung der Oberfläche), ruft das vorher auf.
    """
    if request.content_type != MULTIPART:
        return
    try:
        request.POST  # noqa: B018 - liest und merkt sich die Teile
        request.FILES  # noqa: B018
    except RequestDataTooBig:
        raise CommandError.of(413, "anfrage-zu-gross", TOO_LARGE) from None
    except (MultiPartParserError, SuspiciousOperation, ValueError):
        raise CommandError.of(400, "ungueltiges-format", BAD_MULTIPART) from None


def receipt_response(receipt: Receipt) -> HttpResponse:
    """``201`` mit der Quittung als JSON, nie zwischengespeichert."""
    response = JsonResponse(receipt.to_dict(), status=201, json_dumps_params={"ensure_ascii": False})
    response["Cache-Control"] = "no-store"
    return response


def problem_for(
    request: HttpRequest, problem: Problem, *, realm: str, headers: Mapping[str, str] | None = None
) -> HttpResponse:
    """
    ``application/problem+json``, nie zwischengespeichert. Eine 401 trägt ``WWW-Authenticate`` (sofern ``headers`` den
    Header nicht schon nennen), die Erweiterungen ``allow`` und ``retry_after`` werden zu den Headern ``Allow`` und
    ``Retry-After`` (Sekunden).
    """
    merged = {"Cache-Control": "no-store", **(headers or {})}
    if problem.status == 401:
        merged.setdefault("WWW-Authenticate", f'Bearer realm="{realm}"')
    for extension, header in _HEADER_EXTENSIONS.items():
        value = problem.extensions.get(extension)
        if value:
            merged[header] = str(value)
            problem = replace(problem, extensions={k: v for k, v in problem.extensions.items() if k != extension})
    return problem_response(problem, instance=request.path, headers=merged)


#: Erweiterungen eines Problems, die als Header der Antwort gehen
_HEADER_EXTENSIONS: Final = {"allow": "Allow", "retry_after": "Retry-After"}


def _raw_body(request: HttpRequest) -> bytes:
    try:
        return request.body or b"null"
    except RequestDataTooBig:
        raise CommandError.of(413, "anfrage-zu-gross", TOO_LARGE) from None


def _json_object(raw: bytes | str) -> dict[str, Any]:
    try:
        data = json.loads(raw)
    except RecursionError:
        # Ab welcher Tiefe der JSON-Leser aufgibt, hängt von Plattform und Python-Version ab.
        raise CommandError.of(400, "ungueltiges-json", TOO_DEEP) from None
    except (ValueError, UnicodeDecodeError):
        raise CommandError.of(400, "ungueltiges-json", NO_JSON) from None
    if not isinstance(data, dict):
        raise CommandError.of(400, "ungueltiges-json", NO_OBJECT)
    if exceeds_depth(data):
        raise CommandError.of(400, "ungueltiges-json", TOO_DEEP)
    return data


def _multipart(request: HttpRequest) -> tuple[dict[str, Any], dict[str, Any]]:
    """Inhalt aus dem Teil ``body`` und die Dateien der Teile ``attachment`` je SHA-256 (siehe Moduldokumentation)."""
    read_form(request)
    bodies = request.POST.getlist(BODY_PART)
    # Das CSRF-Token eines Formulars der Oberfläche darf als eigener Teil mitkommen.
    fields = set(request.POST) - {"csrfmiddlewaretoken"}
    if len(bodies) != 1 or fields != {BODY_PART} or set(request.FILES) - {ATTACHMENT_PART}:
        raise CommandError.of(400, "ungueltiges-format", BAD_PARTS)
    files = request.FILES.getlist(ATTACHMENT_PART)
    if len(files) > MAX_ATTACHMENTS or sum(int(file.size or 0) for file in files) > MAX_ATTACHMENT_BYTES:
        raise CommandError.of(413, "anfrage-zu-gross", TOO_MANY_ATTACHMENTS)
    return _json_object(bodies[0]), {_sha256(file): file for file in files}


def _sha256(handle: Any) -> str:
    """SHA-256 einer Datei, hexadezimal; liest sie einmal ganz und setzt sie an den Anfang zurück."""
    digest = hashlib.sha256()
    handle.seek(0)
    for block in iter(lambda: handle.read(_BLOCK), b""):
        digest.update(block)
    handle.seek(0)
    return digest.hexdigest()


def _uuid_or_new(raw: str | None) -> uuid.UUID:
    try:
        return uuid.UUID(str(raw)) if raw else uuid.uuid4()
    except ValueError:
        return uuid.uuid4()
