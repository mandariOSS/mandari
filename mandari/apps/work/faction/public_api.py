# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Öffentliche API v1 für Fraktionssitzungen (Issue #71), abgekündigt (Issue #1590).

Read-only-JSON-API für die Einbindung öffentlicher Sitzungstermine und
Tagesordnungen auf der Fraktions-Webseite:

- Stabile, versionierte Pfade unter ``/api/public/v1/...`` (pfadbasiert —
  ein späteres Routing über die Subdomain api.mandari.de ist ein reines
  Caddy-Thema und ändert die Pfade nicht).
- Aktivierung je Organisation als bewusstes Opt-in (Default: AUS,
  Fraktionseinstellungen).
- Zugriff über ein opakes Zufalls-Token in der URL (kein Org-Slug, nicht
  enumerierbar; Token regenerierbar). Unbekannte, deaktivierte oder
  inaktive Zugänge liefern einheitlich 404.
- CORS (``Access-Control-Allow-Origin: *``) für die Browser-Einbindung,
  Cache-Header für sinnvolles Caching.

Inhalte — STRIKT öffentlich:
- Sitzungen (kommende + vergangene im konfigurierten Zeitraum) mit
  Datum/Ort/Status; Entwürfe erscheinen nie. Nur Sitzungsarten mit der
  Sichtbarkeit „öffentlich“ (Issue #1239).
- Je Sitzung ausschließlich ÖFFENTLICHE, angenommene TOPs (Nummer,
  Titel). NÖ-TOPs erscheinen niemals — auch nicht als Platzhalter.
- Niemals Protokollinhalte, Beschlüsse, Teilnehmer, Video-Links oder
  interne Beschreibungen.

Abkündigung (Issue #1590): Nachfolger ist der Bereich „Fraktionen (öffentlich)“ der gemeinsamen Schnittstelle unter
``/api/mandari/v1/fraktionen/<token>/`` (``apps.work.abfragen_oeffentlich``) mit demselben Zugang und denselben
Inhalten. Welche Sitzungen und TOPs öffentlich sind, entscheiden für beide Wege dieselben Funktionen
(``apps.work.faction.fraktions_api``). Jede Antwort dieser Pfade trägt ``Deprecation`` (RFC 9745), ``Sunset``
(RFC 8594) und ``Link`` auf den Nachfolger (:data:`ABKUENDIGUNG`); Frist nach ``docs/RELEASE_POLITIK.md``
Abschnitt 6 (sechs Monate).

Dokumentation: https://docs.mandari.de/work/fraktions-api/ + OpenAPI-Schema-Endpoint.
"""

from urllib.parse import quote

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.urls import path, re_path
from django.utils import timezone
from django.views.generic import View

from .fraktions_api import (
    ABKUENDIGUNG_V1,
    ADRESSE,
    PUBLIC_STATUSES,
    cache_sekunden,
    oeffentliche_sitzung,
    oeffentliche_sitzungen,
    oeffentliche_tagesordnung,
    ort,
    zugang,
)
from .fraktions_api import cors as _apply_cors

API_VERSION = "1.0"

#: Abkündigung mit Release 0.15 (15.12.2026), Wegfall frühestens am 30.06.2027 (``fraktions_api.ABKUENDIGUNG_V1``)
ABKUENDIGUNG = ABKUENDIGUNG_V1

#: Adresse des Nachfolgers (gemeinsame Schnittstelle, ``apps.work.abfragen_oeffentlich``)
NACHFOLGER = f"{ADRESSE}/"

#: Präfix der Fraktions-API v1; Pfade darunter stehen beim Nachfolger 1:1 unter ``NACHFOLGER``
ALTE_ADRESSE = "/api/public/v1/fraktionen/"


def _nachfolger_von(pfad: str) -> str:
    """
    Adresse des Nachfolgers zu einer Adresse der v1: derselbe Pfad unter ``NACHFOLGER``, sonst die Beschreibung unter
    ``/api/openapi.json``. Kodiert, weil auch unbekannte Pfade ihn bekommen (``PublicApiNotFoundView``).
    """
    if pfad.startswith(ALTE_ADRESSE):
        return f"{NACHFOLGER}{quote(pfad.removeprefix(ALTE_ADRESSE), safe='/')}"
    return "/api/openapi.json"


# =============================================================================
# Antwort-Helfer (JSON + CORS + Caching)
# =============================================================================


def _abkuendigen(response, successor: str):
    """Header der Abkündigung; Browser auf Fraktions-Webseiten dürfen sie lesen."""
    ABKUENDIGUNG.apply(response, successor=successor)
    response["Access-Control-Expose-Headers"] = "Deprecation, Sunset, Link"
    return response


def _json_response(
    data: dict, status: int = 200, cache_seconds: int = 300, *, access=None, request=None, successor: str = NACHFOLGER
) -> JsonResponse:
    if access is not None and status == 200:
        cache_seconds = cache_sekunden(access)
    response = JsonResponse(data, status=status, json_dumps_params={"ensure_ascii": False})
    if status == 200 and cache_seconds:
        response["Cache-Control"] = f"public, max-age={cache_seconds}"
    else:
        response["Cache-Control"] = "no-store"
    response["X-Content-Type-Options"] = "nosniff"
    _abkuendigen(response, successor)
    return _apply_cors(response, access=access, request=request)


def _not_found(request) -> JsonResponse:
    """Einheitliche 404-Antwort — verrät nicht, ob ein Token existiert."""
    return _json_response(
        {"error": "not_found", "detail": "Unbekannter oder deaktivierter API-Zugang."},
        status=404,
        cache_seconds=0,
        successor=_nachfolger_von(request.path_info),
    )


def _resolve_access(token: str):
    """Aktivierten API-Zugang zum Token auflösen (None bei unbekannt/deaktiviert)."""
    return zugang(token)


# =============================================================================
# Serialisierung — ausschließlich öffentliche Felder
# =============================================================================


def _serialize_meeting(meeting, *, include_agenda: bool = False, access=None) -> dict:
    """
    Sitzung als öffentliches JSON.

    Bewusst NICHT enthalten: Beschreibung, Video-Link, Protokoll,
    Beschlüsse, Teilnehmer — und niemals NÖ-TOPs.
    """
    data = {
        "id": str(meeting.id),
        "title": meeting.title,
        "number": meeting.meeting_number or None,
        "start": meeting.start.isoformat() if meeting.start else None,
        "end": meeting.end.isoformat() if meeting.end else None,
        "location": ort(meeting, access),
        "is_virtual": meeting.is_virtual,
        "status": meeting.status,
        "cancelled": meeting.status == "cancelled",
    }
    if include_agenda and (access is None or access.show_agenda):
        agenda = []
        for item, children in oeffentliche_tagesordnung(meeting):
            agenda.append({"number": item.number, "title": item.title})
            agenda.extend({"number": child.number, "title": child.title} for child in children)
        data["agenda"] = agenda
    return data


# =============================================================================
# Endpoints
# =============================================================================


class PublicApiBaseView(View):
    """Basis: OPTIONS-Preflight für CORS, auch er trägt die Abkündigung."""

    def options(self, request, *args, **kwargs):
        return _apply_cors(_abkuendigen(HttpResponse(status=204), _nachfolger_von(request.path_info)))


class PublicApiRootView(PublicApiBaseView):
    """Informationen zum API-Zugang einer Organisation."""

    def get(self, request, *args, **kwargs):
        access = _resolve_access(kwargs.get("token", ""))
        if access is None:
            return _not_found(request)
        base = f"/api/public/v1/fraktionen/{access.token}"
        return _json_response(
            {
                "api_version": API_VERSION,
                "organization": {"name": access.organization.name},
                "endpoints": {
                    "meetings": f"{base}/sitzungen/",
                    "meeting_detail": f"{base}/sitzungen/{{id}}/",
                    "openapi": "/api/public/v1/openapi.json",
                },
            },
            access=access,
            request=request,
            successor=f"{NACHFOLGER}{access.token}/",
        )


class PublicMeetingListView(PublicApiBaseView):
    """Öffentliche Terminliste: kommende + vergangene Sitzungen (Zeitraum konfigurierbar)."""

    def get(self, request, *args, **kwargs):
        access = _resolve_access(kwargs.get("token", ""))
        if access is None:
            return _not_found(request)

        meetings = oeffentliche_sitzungen(access)
        return _json_response(
            {
                "api_version": API_VERSION,
                "organization": {"name": access.organization.name},
                "count": meetings.count(),
                "meetings": [_serialize_meeting(m, access=access) for m in meetings],
            },
            access=access,
            request=request,
            successor=f"{NACHFOLGER}{access.token}/sitzungen/",
        )


class PublicMeetingDetailView(PublicApiBaseView):
    """Sitzungsdetail mit öffentlicher Tagesordnung (nur Ö-TOPs: Nummer, Titel)."""

    def get(self, request, *args, **kwargs):
        access = _resolve_access(kwargs.get("token", ""))
        if access is None:
            return _not_found(request)

        meeting = oeffentliche_sitzung(access, kwargs.get("meeting_id"))
        if meeting is None:
            return _json_response(
                {"error": "not_found", "detail": "Unbekannte Sitzung."},
                status=404,
                cache_seconds=0,
                successor=_nachfolger_von(request.path_info),
            )

        data = _serialize_meeting(meeting, include_agenda=True, access=access)
        data["api_version"] = API_VERSION
        data["organization"] = {"name": access.organization.name}
        return _json_response(
            data, access=access, request=request, successor=f"{NACHFOLGER}{access.token}/sitzungen/{meeting.id}/"
        )


class PublicApiNotFoundView(PublicApiBaseView):
    """Jede andere Adresse unter ``/api/public/v1/``: dieselbe 404 wie für unbekannte Zugänge, mit Abkündigung."""

    def get(self, request, *args, **kwargs):
        return _not_found(request)


class OpenApiSchemaView(PublicApiBaseView):
    """OpenAPI-3-Schema der öffentlichen API v1 (ohne Token abrufbar)."""

    def get(self, request, *args, **kwargs):
        return _json_response(build_openapi_schema(), cache_seconds=3600, successor="/api/openapi.json")


def build_openapi_schema() -> dict:
    """OpenAPI-3.0-Schema der öffentlichen Fraktions-API v1 (abgekündigt: jede Operation ``deprecated``)."""
    base_url = getattr(settings, "SITE_URL", "").rstrip("/")
    meeting_schema = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "format": "uuid"},
            "title": {"type": "string"},
            "number": {"type": "integer", "nullable": True},
            "start": {"type": "string", "format": "date-time", "nullable": True},
            "end": {"type": "string", "format": "date-time", "nullable": True},
            "location": {"type": "string"},
            "is_virtual": {"type": "boolean"},
            "status": {
                "type": "string",
                "enum": list(PUBLIC_STATUSES),
            },
            "cancelled": {"type": "boolean"},
        },
    }
    agenda_item_schema = {
        "type": "object",
        "description": "Öffentlicher Tagesordnungspunkt (nicht-öffentliche TOPs erscheinen niemals).",
        "properties": {
            "number": {"type": "string"},
            "title": {"type": "string"},
        },
    }
    token_param = {
        "name": "token",
        "in": "path",
        "required": True,
        "description": "Opakes API-Token der Organisation (Fraktionseinstellungen).",
        "schema": {"type": "string"},
    }
    sunset = timezone.localtime(ABKUENDIGUNG.sunset).strftime("%d.%m.%Y")
    return {
        "openapi": "3.0.3",
        "info": {
            "title": "Mandari — Öffentliche Fraktions-API",
            "version": API_VERSION,
            "description": (
                "Read-only-API für öffentliche Termine und Tagesordnungen von "
                "Fraktionssitzungen. Aktivierung je Organisation (Opt-in); Zugriff "
                "über ein opakes Token in der URL. Ausschließlich öffentliche "
                "Inhalte — keine nicht-öffentlichen Tagesordnungspunkte, keine "
                "Protokolle, keine Beschlüsse, keine Teilnehmerdaten.\n\n"
                f"Abgekündigt: Diese Pfade entfallen frühestens am {sunset}. Nachfolger mit demselben Token ist "
                f"der Bereich „Fraktionen (öffentlich)“ der gemeinsamen Schnittstelle unter {NACHFOLGER}<token>/, "
                "beschrieben in /api/openapi.json."
            ),
        },
        "servers": [{"url": f"{base_url}/api/public/v1"}],
        "paths": {
            "/fraktionen/{token}/": {
                "get": {
                    "summary": "API-Zugang und Endpunkte",
                    "deprecated": True,
                    "parameters": [token_param],
                    "responses": {
                        "200": {"description": "Zugang aktiv"},
                        "404": {"description": "Unbekannter oder deaktivierter Zugang"},
                    },
                }
            },
            "/fraktionen/{token}/sitzungen/": {
                "get": {
                    "summary": "Öffentliche Sitzungstermine (kommend + vergangen)",
                    "deprecated": True,
                    "parameters": [token_param],
                    "responses": {
                        "200": {
                            "description": "Terminliste",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "properties": {
                                            "api_version": {"type": "string"},
                                            "organization": {
                                                "type": "object",
                                                "properties": {"name": {"type": "string"}},
                                            },
                                            "count": {"type": "integer"},
                                            "meetings": {
                                                "type": "array",
                                                "items": {"$ref": "#/components/schemas/Meeting"},
                                            },
                                        },
                                    }
                                }
                            },
                        },
                        "404": {"description": "Unbekannter oder deaktivierter Zugang"},
                    },
                }
            },
            "/fraktionen/{token}/sitzungen/{id}/": {
                "get": {
                    "summary": "Sitzungsdetail mit öffentlicher Tagesordnung",
                    "deprecated": True,
                    "parameters": [
                        token_param,
                        {
                            "name": "id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string", "format": "uuid"},
                        },
                    ],
                    "responses": {
                        "200": {
                            "description": "Sitzung mit öffentlichen TOPs",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "allOf": [
                                            {"$ref": "#/components/schemas/Meeting"},
                                            {
                                                "type": "object",
                                                "properties": {
                                                    "agenda": {
                                                        "type": "array",
                                                        "items": {"$ref": "#/components/schemas/AgendaItem"},
                                                    }
                                                },
                                            },
                                        ]
                                    }
                                }
                            },
                        },
                        "404": {"description": "Unbekannte Sitzung oder unbekannter Zugang"},
                    },
                }
            },
            "/openapi.json": {
                "get": {
                    "summary": "Dieses OpenAPI-Schema",
                    "deprecated": True,
                    "responses": {"200": {"description": "OpenAPI-3.0-Schema"}},
                }
            },
        },
        "components": {
            "schemas": {
                "Meeting": meeting_schema,
                "AgendaItem": agenda_item_schema,
            }
        },
    }


# =============================================================================
# URL-Patterns (eingebunden unter /api/public/v1/ in mandari/urls.py)
# =============================================================================

app_name = "faction_public_api"

urlpatterns = [
    path("openapi.json", OpenApiSchemaView.as_view(), name="openapi"),
    path("fraktionen/<slug:token>/", PublicApiRootView.as_view(), name="root"),
    path("fraktionen/<slug:token>/sitzungen/", PublicMeetingListView.as_view(), name="meetings"),
    path(
        "fraktionen/<slug:token>/sitzungen/<uuid:meeting_id>/",
        PublicMeetingDetailView.as_view(),
        name="meeting_detail",
    ),
    # Zuletzt: Auch falsche Adressen (etwa eine Sitzung ohne UUID) antworten als JSON mit CORS und Abkündigung. Nur
    # Pfade mit Schrägstrich am Ende, damit APPEND_SLASH Adressen ohne ihn wie bisher weiterleitet.
    re_path(r"^(.*/)?$", PublicApiNotFoundView.as_view(), name="not_found"),
]
