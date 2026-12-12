# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Session API views.

Provides:
- OParl 1.1 compliant API for public data
- Extended Session API for non-public data (authenticated)
"""

import json
from datetime import UTC, datetime
from typing import Any

from django.http import Http404, JsonResponse
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from apps.common.api.deprecation import Deprecation
from apps.common.params import date_param, uuid_param
from apps.session.api.v1.endpoints import lesbare_vorlagen
from apps.session.models import (
    SessionAPIToken,
    SessionApplication,
    SessionMeeting,
    SessionTenant,
)
from apps.session.permissions import SessionPermissionChecker
from apps.session.rechte.pruefung import Zugriff, zugriff_fuer
from hub.ris.canonical import iso, iso_date


def get_client_ip(request) -> str:
    """Get the client's IP address from request."""
    x_forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
    if x_forwarded_for:
        return x_forwarded_for.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "")


def build_url(request, name: str, **kwargs) -> str:
    """Build absolute URL for API responses."""
    return request.build_absolute_uri(reverse(name, kwargs=kwargs))


class OParlMixin:
    """Mixin for OParl API views."""

    def get_tenant(self, tenant_slug: str) -> SessionTenant:
        """Get tenant by slug."""
        try:
            return SessionTenant.objects.get(slug=tenant_slug, is_active=True)
        except SessionTenant.DoesNotExist:
            raise Http404("Mandant nicht gefunden") from None

    def require_reader(self, request, tenant: SessionTenant, area: str | None = None) -> None:
        """
        Anonyme lesen erst nach der Freischaltung der OParl-Schnittstelle (Issue #319), vorher 404.

        Vorher nur Personen mit „API-Zugang“ und – je Bereich – dem Sichtrecht (wie die Session-API v1).
        """
        if tenant.oparl_public:
            return
        from apps.session.api.v1.auth import READ_RIGHTS, api_session_user

        session_user = api_session_user(request, tenant)
        if session_user is None:
            raise Http404("Mandant nicht gefunden")
        if area is not None and not SessionPermissionChecker(session_user).has_permission(READ_RIGHTS[area][0]):
            raise Http404("Mandant nicht gefunden")

    def json_response(self, data: Any, status: int = 200) -> JsonResponse:
        """Return JSON response with proper headers."""
        response = JsonResponse(data, safe=False, status=status, json_dumps_params={"ensure_ascii": False})
        response["Content-Type"] = "application/json; charset=utf-8"
        # CORS headers only for OParl (public) endpoints
        # Session API endpoints should not have wildcard CORS
        return response


# =============================================================================
# API ROOT
# =============================================================================


class APIRootView(OParlMixin, View):
    """API root endpoint."""

    def get(self, request, tenant_slug: str):
        tenant = self.get_tenant(tenant_slug)
        self.require_reader(request, tenant)

        return self.json_response(
            {
                "name": f"Session API - {tenant.name}",
                "version": "1.0",
                # Die OParl-Schnittstelle antwortet erst nach der Freischaltung (Issue #319) – vorher kein Link
                "oparl": build_url(request, "session:oparl_system", tenant_slug=tenant_slug)
                if tenant.oparl_public
                else None,
                # Session-API v1 (django-ninja, OpenAPI) – Nachfolger der Pfade unter "session"
                "v1": build_url(request, "session_api_v1:tenant_root", tenant_slug=tenant_slug),
                "openapi": build_url(request, "session_api_v1:openapi-json"),
                # Alte Pfade: bis zur Abschaltung erreichbar (Deprecation-/Sunset-Header)
                "session": {
                    "meetings": build_url(request, "session:api_meetings", tenant_slug=tenant_slug),
                    "papers": build_url(request, "session:api_papers", tenant_slug=tenant_slug),
                    "applications": build_url(request, "session:api_applications", tenant_slug=tenant_slug),
                },
            }
        )


# =============================================================================
# SESSION API (EXTENDED, AUTHENTICATED)
# =============================================================================


#: Abkündigung der alten Session-API-Pfade (Release-Politik §6: mindestens 6 Monate Ankündigung): abgekündigt mit
#: Release 0.11.0 am 27.09.2026 (Issue #482), Wegfall am 31.05.2027 – dasselbe Datum steht im CHANGELOG unter
#: „Abgekündigt“ und in docs/SCHNITTSTELLE.md#session-api-v1. Header nach RFC 9745 und RFC 8594 (``apps.common.api.deprecation``).
SESSION_API_DEPRECATION_INFO = Deprecation(
    deprecated_at=datetime(2026, 9, 27, tzinfo=UTC), sunset=datetime(2027, 5, 31, tzinfo=UTC)
)

#: Zeitpunkt der Abkündigung: Release 0.11.0 am 27.09.2026 (Issue #482)
SESSION_API_DEPRECATED_AT = SESSION_API_DEPRECATION_INFO.deprecated_at

#: Wert des ``Sunset``-Headers (RFC 8594): ``Mon, 31 May 2027 00:00:00 GMT``
SESSION_API_SUNSET = SESSION_API_DEPRECATION_INFO.sunset_header

#: Wert des ``Deprecation``-Headers nach RFC 9745: Structured-Field-Date (RFC 9651), also „@“ und die
#: Unix-Sekunden des Abkündigungszeitpunkts. Bis 0.11.x stand hier ``true``.
SESSION_API_DEPRECATION = SESSION_API_DEPRECATION_INFO.deprecation_header


class SessionAPIMixin(OParlMixin):
    """Mixin for authenticated Session API views.

    Die Pfade unter ``/session/<slug>/api/session/…`` sind durch die Session-API v1
    (``/api/v1/session/<slug>/…``, django-ninja, OpenAPI) abgelöst und antworten bis zur
    Abschaltung mit ``Deprecation``-, ``Sunset``- und ``Link: rel="successor-version"``-Headern.
    """

    #: URL-Name des Nachfolgers in der API v1
    successor_url_name: str = ""

    def json_response(self, data: Any, status: int = 200) -> JsonResponse:
        response = super().json_response(data, status=status)
        tenant_slug = getattr(self, "_tenant_slug", None)
        successor = None
        if self.successor_url_name and tenant_slug:
            successor = reverse(self.successor_url_name, kwargs={"tenant_slug": tenant_slug})
        SESSION_API_DEPRECATION_INFO.apply(response, successor=successor)
        return response

    def get_tenant(self, tenant_slug: str) -> SessionTenant:
        self._tenant_slug = tenant_slug
        return super().get_tenant(tenant_slug)

    def get_session_user(self, request, tenant: SessionTenant):
        """Angemeldete Person mit „API-Zugang“ (sonst wie ein anonymer Aufruf), wie in der Session-API v1."""
        from apps.session.api.v1.auth import api_session_user

        return api_session_user(request, tenant)

    def check_permission(self, session_user, permission: str) -> bool:
        """Check if user has permission."""
        if not session_user:
            return False
        return SessionPermissionChecker(session_user).has_permission(permission)

    def log_non_public_reads(
        self, request, tenant: SessionTenant, session_user, instances, liste: str, umfang: str
    ) -> None:
        """Nichtöffentliches der Antwort als Lesezugriff protokollieren (Issue #366); nur Personen erhalten es."""
        if session_user is None or not instances:
            return
        from apps.session import audit

        audit.log_api_reads(
            request,
            instances,
            tenant=tenant,
            user=session_user,
            liste=liste,
            umfang=umfang,
            zugriff=audit.API_READ_LEGACY,
        )


class SessionMeetingListAPIView(SessionAPIMixin, View):
    """Session Meeting API - includes non-public meetings for authorized users."""

    successor_url_name = "session_api_v1:meetings"

    def get(self, request, tenant_slug: str):
        tenant = self.get_tenant(tenant_slug)
        session_user = self.get_session_user(request, tenant)
        self.require_reader(request, tenant, "meetings")

        # Ö/NÖ über die zentrale Prüfung wie in der Session-API v1 und der Oberfläche (#773)
        zugriff = zugriff_fuer(session_user) if session_user else Zugriff()
        # Weitere Gremien gemeinsamer Sitzungen nur laden, wenn es welche gibt (Geltungsbereich, Issue #317)
        meetings = list(
            SessionMeeting.with_joint_flag(
                SessionMeeting.objects.filter(tenant=tenant).visible_to(zugriff).select_related("organization")
            ).order_by("-start")[:100]
        )

        data = []
        for meeting in meetings:
            item = {
                "id": str(meeting.id),
                "name": meeting.name,
                "organization": {
                    "id": str(meeting.organization_id),
                    "name": meeting.organization.name,
                },
                "start": iso(meeting.start),
                "end": iso(meeting.end),
                "location": meeting.location,
                "meeting_state": meeting.meeting_state,
                "cancelled": meeting.cancelled,
                "is_public": meeting.is_public,
            }

            # Add non-public fields for authorized users
            if session_user and not meeting.is_public and zugriff.sieht_noe_sitzung(meeting):
                item["internal_notes"] = (
                    meeting.get_internal_notes_decrypted() if hasattr(meeting, "get_internal_notes_decrypted") else None
                )

            data.append(item)

        # Lesezugriffe auf Nichtöffentliches wie in der Session-API v1 (Issue #366)
        self.log_non_public_reads(
            request,
            tenant,
            session_user,
            [m for m in meetings if not m.is_public],
            "Sitzungen",
            "nichtöffentliche Sitzungen",
        )
        return self.json_response(
            {
                "data": data,
                "meta": {
                    "total": len(data),
                    "authenticated": session_user is not None,
                },
            }
        )


class SessionPaperListAPIView(SessionAPIMixin, View):
    """Session Paper API - includes non-public papers for authorized users."""

    successor_url_name = "session_api_v1:papers"

    def get(self, request, tenant_slug: str):
        tenant = self.get_tenant(tenant_slug)
        session_user = self.get_session_user(request, tenant)
        self.require_reader(request, tenant, "papers")

        # Ohne NÖ-Leserecht gilt die Veröffentlichungsregel der OParl-Schnittstelle:
        # öffentlich UND freigegeben (Entwürfe und Vorlagen in Prüfung sind Verwaltungsinterna); mit NÖ-Recht wie in
        # der Session-API v1 über die zentrale Prüfung (#773)
        zugriff = zugriff_fuer(session_user) if session_user else Zugriff()
        papers = list(
            lesbare_vorlagen(tenant, zugriff)
            .select_related("main_organization", "originator_organization")
            .order_by("-date", "-created_at")[:100]
        )

        data = []
        for paper in papers:
            item = {
                "id": str(paper.id),
                "reference": paper.reference,
                "name": paper.name,
                "paper_type": paper.paper_type,
                "status": paper.status,
                "date": iso_date(paper.date),
                "is_public": paper.is_public,
                "main_organization": {
                    "id": str(paper.main_organization_id),
                    "name": paper.main_organization.name,
                }
                if paper.main_organization
                else None,
            }

            # Add non-public content for authorized users
            if session_user and zugriff.sieht_noe_vorlage(paper):
                item["main_text"] = paper.main_text
                item["resolution_text"] = paper.resolution_text

            data.append(item)

        # Lesezugriffe auf Nichtöffentliches wie in der Session-API v1 (Issue #366)
        self.log_non_public_reads(
            request,
            tenant,
            session_user,
            [p for p in papers if not p.is_public],
            "Vorlagen",
            "nichtöffentliche Vorlagen",
        )
        return self.json_response(
            {
                "data": data,
                "meta": {
                    "total": len(data),
                    "authenticated": session_user is not None,
                },
            }
        )


class SessionApplicationListAPIView(SessionAPIMixin, View):
    """Session Application API - for viewing submitted applications."""

    successor_url_name = "session_api_v1:applications"

    def get(self, request, tenant_slug: str):
        tenant = self.get_tenant(tenant_slug)
        session_user = self.get_session_user(request, tenant)

        if not session_user or not self.check_permission(session_user, "view_applications"):
            return self.json_response({"error": "Unauthorized"}, status=403)

        applications = (
            SessionApplication.objects.filter(tenant=tenant)
            .select_related("submitting_organization", "target_organization")
            .order_by("-submitted_at")[:100]
        )

        data = []
        for app in applications:
            data.append(
                {
                    "id": str(app.id),
                    "reference": app.reference,
                    "title": app.title,
                    "application_type": app.application_type,
                    "status": app.status,
                    "submitter_name": app.submitter_name,
                    "submitting_organization": {
                        "id": str(app.submitting_organization_id),
                        "name": app.submitting_organization.name,
                    }
                    if app.submitting_organization
                    else None,
                    "target_organization": {
                        "id": str(app.target_organization_id),
                        "name": app.target_organization.name,
                    }
                    if app.target_organization
                    else None,
                    "is_urgent": app.is_urgent,
                    "submitted_at": iso(app.submitted_at),
                }
            )

        return self.json_response(
            {
                "data": data,
                "meta": {
                    "total": len(data),
                },
            }
        )


@method_decorator(csrf_exempt, name="dispatch")
class ApplicationSubmitAPIView(SessionAPIMixin, View):
    """
    API endpoint for submitting applications from Work module.

    This allows political organizations to submit applications (Anträge)
    directly via API without document uploads.

    Authentication: Requires API token in Authorization header.
    Format: Authorization: Bearer <token>
    """

    successor_url_name = "session_api_v1:submit_application"

    def _authenticate_token(self, request, tenant: SessionTenant) -> SessionAPIToken | None:
        """Authenticate request using API token."""
        auth_header = request.META.get("HTTP_AUTHORIZATION", "")

        if not auth_header.startswith("Bearer "):
            return None

        raw_token = auth_header[7:]  # Remove "Bearer " prefix

        if not raw_token or len(raw_token) != 64:
            return None

        # Hash the token and look it up
        hashed = SessionAPIToken.hash_token(raw_token)

        try:
            token = SessionAPIToken.objects.get(
                token=hashed,
                tenant=tenant,
            )
        except SessionAPIToken.DoesNotExist:
            return None

        # Check if token is valid
        if not token.is_valid():
            return None

        # Check IP restrictions
        client_ip = get_client_ip(request)
        if not token.check_ip(client_ip):
            return None

        return token

    def post(self, request, tenant_slug: str):
        tenant = self.get_tenant(tenant_slug)

        # Authenticate using API token
        api_token = self._authenticate_token(request, tenant)
        if not api_token:
            return self.json_response(
                {
                    "error": "Unauthorized",
                    "message": "Valid API token required. Use Authorization: Bearer <token>",
                },
                status=401,
            )

        # Ratenlimit des Tokens – derselbe Zähler wie in der Session-API v1
        from apps.session.api.v1.auth import rate_limit_exceeded

        if rate_limit_exceeded(api_token):
            response = self.json_response(
                {
                    "error": "Too Many Requests",
                    "message": "Rate limit for this token reached. Please retry in one minute.",
                },
                status=429,
            )
            response["Retry-After"] = "60"
            return response

        # Check permission
        if not api_token.can_submit_applications:
            return self.json_response(
                {
                    "error": "Forbidden",
                    "message": "This token does not have permission to submit applications",
                },
                status=403,
            )

        # Parse JSON body
        try:
            data = json.loads(request.body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return self.json_response({"error": "Invalid JSON"}, status=400)
        if not isinstance(data, dict):
            return self.json_response({"error": "Invalid JSON"}, status=400)

        # Validate and sanitize required fields
        required_fields = [
            "title",
            "justification",
            "resolution_proposal",
            "submitter_name",
            "submitter_email",
        ]

        # Input validation - limit field lengths to prevent abuse
        max_lengths = {
            "title": 500,
            "justification": 50000,
            "resolution_proposal": 50000,
            "financial_impact": 10000,
            "submitter_name": 200,
            "submitter_email": 254,
            "submitter_phone": 50,
            "co_signers": 5000,
            "urgency_reason": 5000,
        }

        for field in required_fields:
            value = data.get(field, "")
            if not value:
                return self.json_response(
                    {"error": f"Missing required field: {field}"},
                    status=400,
                )
            if len(str(value)) > max_lengths.get(field, 10000):
                return self.json_response(
                    {"error": f"Field '{field}' exceeds maximum length"},
                    status=400,
                )
        # Textfelder müssen Texte sein (sonst Serverfehler beim Kürzen bzw. Speichern)
        for field in [*max_lengths, "application_type"]:
            if field in data and data[field] is not None and not isinstance(data[field], str):
                return self.json_response({"error": f"Field '{field}' must be a string"}, status=400)
        deadline = None
        if data.get("deadline"):
            deadline = date_param(data["deadline"])
            if deadline is None:
                return self.json_response({"error": "Invalid deadline (expected YYYY-MM-DD)"}, status=400)
        if data.get("target_organization_id") and not uuid_param(data["target_organization_id"]):
            return self.json_response({"error": "Invalid target_organization_id"}, status=400)

        # Validate email format (basic validation)
        submitter_email = data.get("submitter_email", "")
        if "@" not in submitter_email or "." not in submitter_email:
            return self.json_response(
                {"error": "Invalid email format"},
                status=400,
            )

        # Validate application type — die Choices des Models sind führend.
        # Legacy-Aliase früherer API-Versionen werden auf Model-Werte gemappt,
        # damit bestehende Clients nicht brechen.
        legacy_type_aliases = {
            "proposal": "motion",
            "urgent_motion": "urgent",
        }
        valid_types = [choice[0] for choice in SessionApplication._meta.get_field("application_type").choices]
        application_type = data.get("application_type", "motion")
        application_type = legacy_type_aliases.get(application_type, application_type)
        if application_type not in valid_types:
            return self.json_response(
                {"error": f"Invalid application_type. Valid types: {', '.join(valid_types)}"},
                status=400,
            )

        # Einreichung über den Befehl submission.submit (Issue #540): Organisation, Zielgremium und Inhalt prüft
        # der Handler. Hier bleibt das alte Format: optionale Felder werden wie bisher gekürzt, Fehler als
        # {"error": …}. Ein Zielgremium, das es beim Mandanten nicht gibt, bleibt wie bisher unbeachtet.
        from apps.session.services.application_service import submit_with_token
        from hub.commands import CommandError

        fields = {
            "title": data["title"],
            "application_type": application_type,
            "justification": data["justification"],
            "resolution_proposal": data["resolution_proposal"],
            "financial_impact": (data.get("financial_impact") or "")[: max_lengths["financial_impact"]],
            "submitter_name": data["submitter_name"],
            "submitter_email": submitter_email,
            "submitter_phone": (data.get("submitter_phone") or "")[: max_lengths["submitter_phone"]],
            "co_signers": (data.get("co_signers") or "")[: max_lengths["co_signers"]],
            "is_urgent": bool(data.get("is_urgent", False)),
            "urgency_reason": (data.get("urgency_reason") or "")[: max_lengths["urgency_reason"]],
            "deadline": deadline,
            "submitting_organization_id": data.get("submitting_organization_id"),
            "target_organization_id": data.get("target_organization_id"),
        }
        try:
            receipt = submit_with_token(tenant, api_token, fields)
        except CommandError as exc:
            return self.json_response(legacy_error(exc.problem), status=legacy_status(exc.problem.status))

        # Record token usage
        api_token.record_usage(get_client_ip(request))

        return self.json_response(
            {
                "success": True,
                "application": {
                    "id": str(receipt.aggregate_id),
                    "reference": receipt.reference,
                    "status": str(receipt.data.get("status") or "submitted"),
                },
            },
            status=201,
        )


def legacy_status(status: int) -> int:
    """Status der alten API: Prüfungen des Inhalts melden 400 (die API v1 meldet sie mit 422)."""
    return 400 if status == 422 else status


def legacy_error(problem: Any) -> dict[str, Any]:
    """Problem des Befehls im alten Format ``{"error": …}`` (feste Texte, Felder nur mit Namen)."""
    fields = sorted({str(item.get("pointer", "")).strip("/").split("/")[0] for item in problem.errors} - {""})
    if fields:
        return {"error": f"Invalid field: {', '.join(fields)}", "message": problem.detail}
    return {"error": problem.detail}
