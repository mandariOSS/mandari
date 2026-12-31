# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Endpunkte der Session-API v1 unter ``/api/v1/session/{tenant_slug}/``.

Fachlich identisch mit den bisherigen Views unter ``/session/<slug>/api/session/…`` (die bleiben bis
zur angekündigten Abschaltung mit ``Deprecation``-Header erreichbar), zusätzlich: OpenAPI-Schema,
``limit``/``offset``, RFC-9457-Fehler. API-Token lesen nur Öffentliches; Nichtöffentliches und interne
Notizen gibt es nur für angemeldete Personen mit dem NÖ-Recht (``auth.TOKEN_PERMISSIONS``).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, cast
from uuid import UUID

from django.db.models import Q, QuerySet
from django.http import HttpRequest
from django.http.response import HttpResponseBase
from django.urls import reverse
from ninja import Header, Query, Router

from apps.common.api.idempotency import IDEMPOTENCY_HEADER, parse_idempotency_key
from apps.session import audit
from apps.session.models import (
    SessionApplication,
    SessionMeeting,
    SessionPaper,
    SessionTenant,
)
from apps.session.oparl_publication import visible_papers
from apps.session.rechte.pruefung import Zugriff, vorlagen_der_bereiche_q
from apps.session.services import application_feedback as application_feedback_service
from apps.session.services import file_service
from hub.commands import CommandError

from .auth import BearerOrSession, Principal, client_ip, resolve_principal
from .problems import Problem
from .schemas import (
    ApplicationCreated,
    ApplicationFeedbackOut,
    ApplicationIn,
    ApplicationList,
    ListMeta,
    MeetingList,
    PaperList,
    TenantRoot,
)

router = Router(auth=BearerOrSession(), tags=["Session"])

DEFAULT_LIMIT = 100
MAX_LIMIT = 200


def get_tenant(tenant_slug: str) -> SessionTenant:
    tenant = SessionTenant.objects.filter(slug=tenant_slug, is_active=True).first()
    if tenant is None:
        raise Problem(404, f"Mandant „{tenant_slug}“ nicht gefunden.", kind="nicht-gefunden")
    return tenant


def lesbare_vorlagen(tenant: SessionTenant, zugriff: Zugriff) -> QuerySet[SessionPaper]:
    """
    Vorlagen der Schnittstelle (zentrale Prüfung, #773): mit dem NÖ-Recht im ganzen Mandanten alle, auch Entwürfe, wie
    bisher; sonst die veröffentlichten (öffentlich und freigegeben) und, bei eingeschaltetem Schalter, die Vorlagen der
    eigenen Geltungsbereiche (Körperschaft, federführendes Amt). Auch für die abgekündigte Session-API.

    Veröffentlichte Vorlagen sind öffentlich (wie in der OParl-Schnittstelle); anders als die Liste der Oberfläche
    schränkt ein Leserecht nur mit Geltungsbereich sie hier nicht ein. Ob jemand die Schnittstelle vor der Freischaltung
    überhaupt lesen darf, prüft ``require_reader``. Vertrauliche Vorlagen (Issue #774) gibt es nur für Personen, die
    dafür benannt sind, nie für einen Dienst.
    """
    alle = SessionPaper.objects.filter(tenant=tenant).filter(zugriff.kreis.vorlage_q())
    if zugriff.alle_noe_vorlagen:
        return alle
    veroeffentlicht = cast(QuerySet[SessionPaper], cast(Any, visible_papers)(tenant))
    bereich = vorlagen_der_bereiche_q(zugriff.vorlage_koerperschaften, zugriff.vorlage_aemter, ())
    if bereich is None:
        return veroeffentlicht
    return alle.filter(Q(pk__in=veroeffentlicht.values("pk")) | bereich)


def require_reader(tenant: SessionTenant, principal: Principal, tenant_slug: str, area: str | None = None) -> None:
    """
    Anonyme lesen erst nach der Freischaltung der OParl-Schnittstelle (Issue #319) – vorher wie ein
    unbekannter Mandant. Vorher lesen einen Bereich nur API-Token mit dessen Lese-Flag und angemeldete
    Personen mit „API-Zugang“ und dem Sichtrecht des Bereichs (``auth.READ_RIGHTS``).
    """
    if tenant.oparl_public:
        return
    if not principal.authenticated:
        raise Problem(404, f"Mandant „{tenant_slug}“ nicht gefunden.", kind="nicht-gefunden")
    if area is not None and not principal.can_read(area):
        raise Problem(403, "Für diesen Bereich fehlt das Leserecht.", kind="keine-berechtigung")


def _limit(principal: Principal, limit: int) -> int:
    """Einträge je Seite: höchstens ``MAX_LIMIT``, mit Access-Token höchstens die Grenze der Anwendung (#1591)."""
    limit = max(1, min(limit, MAX_LIMIT))
    return principal.oidc.page_size(limit) if principal.oidc is not None else limit


def _page(qs: QuerySet[Any], limit: int, offset: int) -> tuple[list[Any], int]:
    limit = max(1, min(limit, MAX_LIMIT))
    offset = max(0, offset)
    total = qs.count()
    return list(qs[offset : offset + limit]), total


def _meta(total: int, limit: int, offset: int, principal: Principal) -> ListMeta:
    return ListMeta(
        total=total, limit=max(1, min(limit, MAX_LIMIT)), offset=max(0, offset), authenticated=principal.authenticated
    )


def _org(obj: Any) -> dict[str, Any] | None:
    return {"id": obj.id, "name": obj.name} if obj is not None else None


def _log_non_public_reads(
    request: HttpRequest, tenant: SessionTenant, principal: Principal, instances: list[Any], liste: str, umfang: str
) -> None:
    """
    Nichtöffentliches der Antwort als Lesezugriff protokollieren wie in der Oberfläche (Issue #366).

    Nichtöffentliches erhalten nur angemeldete Personen mit dem NÖ-Recht, nie API-Token (``auth``).
    """
    if principal.session_user is None or not instances:
        return
    audit.log_api_reads(
        request,
        instances,
        tenant=tenant,
        user=principal.session_user,
        liste=liste,
        umfang=umfang,
        zugriff=audit.API_READ_V1,
    )


# ---------------------------------------------------------------------------


@router.get("/{tenant_slug}/", response=TenantRoot, summary="Einstiegspunkt je Mandant")
def tenant_root(request: HttpRequest, tenant_slug: str) -> dict[str, Any]:
    tenant = get_tenant(tenant_slug)
    require_reader(tenant, resolve_principal(request, tenant, "tenant_root"), tenant_slug)
    base = request.build_absolute_uri
    return {
        "name": f"mandari Session-API – {tenant.name}",
        "version": "1",
        "tenant": tenant.slug,
        # Die OParl-Schnittstelle antwortet erst nach der Freischaltung (Issue #319) – vorher kein Link
        "oparl": base(reverse("session:oparl_system", kwargs={"tenant_slug": tenant.slug}))
        if tenant.oparl_public
        else None,
        "meetings": base(reverse("session_api_v1:meetings", kwargs={"tenant_slug": tenant.slug})),
        "papers": base(reverse("session_api_v1:papers", kwargs={"tenant_slug": tenant.slug})),
        "applications": base(reverse("session_api_v1:applications", kwargs={"tenant_slug": tenant.slug})),
        "submit_application": base(reverse("session_api_v1:submit_application", kwargs={"tenant_slug": tenant.slug})),
        "openapi": base(reverse("session_api_v1:openapi-json")),
        "docs": base(reverse("session_api_v1:openapi-view")),
    }


@router.get("/{tenant_slug}/meetings/", response=MeetingList, url_name="meetings", summary="Sitzungen")
def meetings(
    request: HttpRequest,
    tenant_slug: str,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    """Öffentliche Sitzungen für alle; nicht-öffentliche mit Recht ``view_non_public_meetings``."""
    tenant = get_tenant(tenant_slug)
    principal = resolve_principal(request, tenant, "meetings")
    limit = _limit(principal, limit)
    require_reader(tenant, principal, tenant_slug, "meetings")
    zugriff = principal.zugriff
    qs = SessionMeeting.objects.filter(tenant=tenant).visible_to(zugriff)
    rows, total = _page(
        qs.select_related("organization").prefetch_related("joint_organizations").order_by("-start"), limit, offset
    )
    data = []
    for meeting in rows:
        item: dict[str, Any] = {
            "id": meeting.id,
            "name": meeting.name,
            "organization": _org(meeting.organization),
            "joint_organizations": [_org(org) for org in meeting.joint_organization_list],
            "start": meeting.start,
            "end": meeting.end,
            "location": meeting.location or "",
            "meeting_state": meeting.meeting_state or "",
            "cancelled": meeting.cancelled,
            "is_public": meeting.is_public,
        }
        # Interne Notizen nur für angemeldete Personen mit NÖ-Recht, nie für API-Token
        if (
            principal.session_user is not None
            and not meeting.is_public
            and zugriff.sieht_noe_sitzung(meeting)
            and hasattr(meeting, "get_internal_notes_decrypted")
        ):
            item["internal_notes"] = meeting.get_internal_notes_decrypted()
        data.append(item)
    _log_non_public_reads(
        request, tenant, principal, [m for m in rows if not m.is_public], "Sitzungen", "nichtöffentliche Sitzungen"
    )
    return {"data": data, "meta": _meta(total, limit, offset, principal)}


@router.get("/{tenant_slug}/papers/", response=PaperList, url_name="papers", summary="Vorlagen")
def papers(
    request: HttpRequest,
    tenant_slug: str,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    """
    Veröffentlichte Vorlagen für alle; nicht-öffentliche samt Texten mit Recht ``view_non_public_papers``.

    Veröffentlicht heißt wie in der OParl-Schnittstelle: öffentlich UND freigegeben – Entwürfe und
    Vorlagen in Prüfung erscheinen nur mit dem Leserecht.
    """
    tenant = get_tenant(tenant_slug)
    principal = resolve_principal(request, tenant, "papers")
    limit = _limit(principal, limit)
    require_reader(tenant, principal, tenant_slug, "papers")
    zugriff = principal.zugriff
    qs = lesbare_vorlagen(tenant, zugriff)
    rows, total = _page(
        qs.select_related("main_organization", "originator_organization").order_by("-date", "-created_at"),
        limit,
        offset,
    )
    data = []
    for paper in rows:
        item: dict[str, Any] = {
            "id": paper.id,
            "reference": paper.reference,
            "name": paper.name,
            "paper_type": paper.paper_type or "",
            "status": paper.status or "",
            "date": paper.date,
            "is_public": paper.is_public,
            "main_organization": _org(paper.main_organization),
        }
        if zugriff.sieht_noe_vorlage(paper):
            item["main_text"] = paper.main_text
            item["resolution_text"] = paper.resolution_text
        data.append(item)
    _log_non_public_reads(
        request, tenant, principal, [p for p in rows if not p.is_public], "Vorlagen", "nichtöffentliche Vorlagen"
    )
    return {"data": data, "meta": _meta(total, limit, offset, principal)}


@router.get("/{tenant_slug}/applications/", response=ApplicationList, url_name="applications", summary="Anträge")
def applications(
    request: HttpRequest,
    tenant_slug: str,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    """Eingereichte Anträge – nur mit Recht ``view_applications`` (Sitzung) bzw. Token-Flag."""
    tenant = get_tenant(tenant_slug)
    principal = resolve_principal(request, tenant, "applications")
    limit = _limit(principal, limit)
    principal.require("view_applications", "Anträge sind nur mit dem Recht „Anträge anzeigen“ abrufbar.")
    qs = (
        SessionApplication.objects.filter(tenant=tenant)
        .select_related("submitting_organization", "target_organization")
        .order_by("-submitted_at")
    )
    rows, total = _page(qs, limit, offset)
    data = [
        {
            "id": app.id,
            "reference": app.reference,
            "title": app.title,
            "application_type": app.application_type,
            "status": app.status,
            "submitter_name": app.submitter_name,
            "submitting_organization": _org(app.submitting_organization),
            "target_organization": _org(app.target_organization),
            "is_urgent": app.is_urgent,
            "submitted_at": app.submitted_at,
        }
        for app in rows
    ]
    return {"data": data, "meta": _meta(total, limit, offset, principal)}


#: Felder der API zu Stellen im Befehl ``submission.submit`` (für ``errors`` im Format der API)
_COMMAND_FIELDS = {
    "submitter": "submitter_name",
    "target_organization": "target_organization_id",
    "submitting_organization": "submitting_organization_id",
}


def command_problem(error: CommandError) -> Problem:
    """Problem des Befehls als Fehler der API; ``errors`` mit ``loc``/``msg``/``type`` wie bei Pydantic."""
    problem = error.problem
    extensions: dict[str, Any] = {}
    if problem.errors:
        extensions["errors"] = [_api_error(item) for item in problem.errors]
    return Problem(problem.status, problem.detail, kind=problem.kind, **extensions)


def _api_error(item: Mapping[str, str]) -> dict[str, Any]:
    parts = [part for part in item.get("pointer", "").split("/") if part]
    field = parts[0] if parts else ""
    if field == "submitter" and len(parts) > 1:
        field = f"submitter_{parts[1]}"
    field = _COMMAND_FIELDS.get(field, field)
    return {
        "loc": ["body", "payload", field] if field else ["body", "payload"],
        "msg": item.get("detail", ""),
        "type": "befehl",
    }


# Nimmt den Befehl submission.submit an; die gemeinsame Beschreibung nennt ihn in x-mandari-command
# (SESSION_V1_COMMANDS in apps/session/api/schnittstelle.py, Issue #1205)
@router.post(
    "/{tenant_slug}/applications/submit/",
    response={201: ApplicationCreated},
    url_name="submit_application",
    summary="Antrag einreichen (API-Token)",
)
def submit_application(
    request: HttpRequest,
    tenant_slug: str,
    payload: ApplicationIn,
    idempotency_key: Annotated[
        str | None,
        Header(
            alias=IDEMPOTENCY_HEADER,
            description=(
                "Optional, empfohlen: Wiederholungen mit demselben Schlüssel und demselben Inhalt liefern dieselbe "
                "Quittung, ohne erneut einzureichen; derselbe Schlüssel mit anderem Inhalt ergibt 422."
            ),
        ),
    ] = None,
) -> tuple[int, dict[str, Any]]:
    """
    Legt einen Antrag an. Erfordert ein API-Token des Mandanten mit ``can_submit_applications``.

    Die Einreichung läuft über den Befehl ``submission.submit`` (Issue #540): dieselbe Prüfung wie aus mandari
    Work, Quittung mit Eingangsnummer (``reference``), Eingangszeit (``submitted_at``) und Inhalts-Hash
    (``content_hash``, SHA-256 über das kanonische JSON des Befehlsinhalts nach RFC 8785).
    """
    tenant = get_tenant(tenant_slug)
    principal = resolve_principal(request, tenant, "submit_application")
    if principal.token is None:
        raise Problem(
            401,
            "Zum Einreichen ist ein API-Token erforderlich (Authorization: Bearer <token>).",
            kind="nicht-authentifiziert",
        )
    if not principal.has_permission("submit_applications"):
        raise Problem(403, "Dieses Token darf keine Anträge einreichen.", kind="keine-berechtigung")

    from apps.session.services.application_service import submit_with_token

    try:
        receipt = submit_with_token(
            tenant, principal.token, payload.model_dump(), idempotency_key=parse_idempotency_key(idempotency_key)
        )
    except CommandError as exc:
        raise command_problem(exc) from None
    principal.token.record_usage(client_ip(request))
    feedback_url = request.build_absolute_uri(
        reverse(
            "session_api_v1:application_feedback",
            kwargs={"tenant_slug": tenant.slug, "application_id": receipt.aggregate_id},
        )
    )
    return 201, {
        "id": receipt.aggregate_id,
        "reference": receipt.reference,
        "status": str(receipt.data.get("status") or "submitted"),
        "feedback": feedback_url,
        "submitted_at": receipt.received_at,
        "content_hash": receipt.content_hash,
    }


@router.get(
    "/{tenant_slug}/applications/{application_id}/feedback/",
    response=ApplicationFeedbackOut,
    url_name="application_feedback",
    summary="Rückmeldestand eines eingereichten Antrags (API-Token)",
    exclude_none=True,
)
def application_feedback(request: HttpRequest, tenant_slug: str, application_id: UUID) -> dict[str, Any]:
    """
    Eingang, Bearbeitung, Vorlagennummer, Beratungsfolge und Beschluss eines eingereichten Antrags (Issues #316, #1769).

    Nur mit dem API-Token, mit dem der Antrag eingereicht wurde, oder einem Token, das dieselbe
    Organisation in mandari Work verbunden hat. Fremde Anträge sind nicht auffindbar (404). Es gelten
    die Ö/NÖ-Regeln der OParl-Schnittstelle: Nicht-öffentliche Stationen erscheinen nur als
    „nicht-öffentlich beraten“. ``processing`` zeigt die Bearbeitung in der Verwaltung so weit, wie sie es festgelegt
    hat; es nennt Ämter, nie Personen.
    """
    tenant = get_tenant(tenant_slug)
    principal = resolve_principal(request, tenant, "application_feedback")
    application = _submitted_application(request, tenant, principal, application_id)
    daten = application_feedback_service.build(application).as_dict()
    antwort = (daten["processing"] or {}).get("answer")
    if antwort and antwort["document"]:
        antwort["document_url"] = request.build_absolute_uri(
            reverse(
                "session_api_v1:application_answer",
                kwargs={"tenant_slug": tenant_slug, "application_id": application.pk},
            )
        )
    return daten


@router.get(
    "/{tenant_slug}/applications/{application_id}/answer/",
    url_name="application_answer",
    summary="Dokument der Antwort auf einen Antrag",
    openapi_extra={
        "responses": {
            200: {
                "description": "Dokument als Download",
                "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
            }
        }
    },
)
def application_answer(request: HttpRequest, tenant_slug: str, application_id: UUID) -> HttpResponseBase:
    """
    Dokument, mit dem die Verwaltung geantwortet hat (Issue #1769).

    Für das API-Token, mit dem der Antrag eingereicht wurde, wie beim Rückmeldestand, und für Personen mit dem Recht,
    Anträge zu sehen. Ohne Antwort oder ohne Dokument 404. Der Abruf steht im Prüfprotokoll.
    """
    tenant = get_tenant(tenant_slug)
    principal = resolve_principal(request, tenant, "application_answer")
    if principal.token is not None:
        application = _submitted_application(request, tenant, principal, application_id)
    else:
        # Anlagen eines Antrags sieht, wer Anträge sehen darf (file_service.file_visible)
        principal.require("view_applications", "Dieses Dokument ist nur mit dem Recht „Anträge anzeigen“ abrufbar.")
        gefunden = SessionApplication.objects.filter(tenant=tenant, pk=application_id).first()
        if gefunden is None:
            raise Problem(404, "Antrag nicht gefunden.", kind="nicht-gefunden")
        application = gefunden
    dokument = application_feedback_service.answer_document(application)
    handle = None
    if dokument is not None:
        try:
            handle = dokument.file.open("rb")
        except (OSError, ValueError):  # fehlt im Speicher oder nicht lesbar
            handle = None
    if dokument is None or handle is None:
        raise Problem(404, "Zu diesem Antrag gibt es kein Dokument der Antwort.", kind="nicht-gefunden")
    audit.log_event(
        "download",
        dokument,
        tenant=tenant,
        user=principal.session_user,
        changes={"antwort_abgerufen": True, "ueber": "API-Token" if principal.token is not None else "Session-API"},
        request=request,
        actor_from_request=False,
    )
    response = file_service.file_response(handle, file_service.download_name(dokument))
    response["Cache-Control"] = "private, no-store"
    return response


def _submitted_application(
    request: HttpRequest, tenant: SessionTenant, principal: Principal, application_id: UUID
) -> SessionApplication:
    """Antrag, den dieses API-Token (oder seine Organisation) eingereicht hat; hält die Nutzung des Tokens fest."""
    if principal.token is None:
        raise Problem(
            401,
            "Der Rückmeldestand ist nur mit dem API-Token abrufbar, mit dem der Antrag eingereicht wurde.",
            kind="nicht-authentifiziert",
        )
    if not principal.has_permission("submit_applications"):
        raise Problem(403, "Dieses Token darf keine Anträge einreichen.", kind="keine-berechtigung")
    application = application_feedback_service.application_for_token(principal.token, application_id)
    if application is None:
        raise Problem(404, "Antrag nicht gefunden.", kind="nicht-gefunden")
    principal.token.record_usage(client_ip(request))
    return application


__all__ = ["router", "UUID"]
