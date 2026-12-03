# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abfragen von Work in der gemeinsamen Schnittstelle (Issue #1591): lesen im Namen einer Person mit ``work:lesen``.

Geschrieben wird in Work nur über Befehle (``apps.work.befehle``, ``POST /api/mandari/v1/work/<kurzname>/befehle/…``,
Scope ``work:schreiben``). Gelesen wird hier, unter demselben Präfix:

- ``GET /api/mandari/v1/work/``: die Organisationen, in denen die Person aktives Mitglied ist, mit ihren Rollen und
  Rechten. Eine Anwendung braucht das, um zu wissen, für welche Organisation sie Befehle schicken kann und welche.
- ``GET /api/mandari/v1/work/{organisation}/aufgaben/``: die Aufgaben der Organisation, die die Person sehen darf
  (``tasks.selectors.visible_tasks``, mit ``meine=true`` nur eigene, zugewiesene und geteilte), ohne Nichtöffentliches
  (:data:`NICHTOEFFENTLICH`): Aufgaben aus nichtöffentlichen TOPs einer Fraktions- oder Ratssitzung und aus
  Protokolleinträgen eines nichtöffentlichen TOPs oder ohne TOP. Nichtöffentliches gehört nie zu ``work:lesen``.

Anmeldung nur mit einem Access-Token des OpenID-Connect-Anbieters im Namen einer Person mit dem Scope ``work:lesen``;
eine Anwendung, die auch schreibt, fordert beide Scopes an (``work:schreiben`` öffnet nur die Befehle). Reihenfolge der Prüfungen und
Antworten wie bei den Befehlen (RFC 9457): ungültiges Token 401, Dienst-Token oder fehlender Scope 403, Grenze der
Anwendung 429, unbekannte Organisation 404, Anwendung einer anderen Organisation, keine aktive Mitgliedschaft oder
fehlendes Recht 403. Ein Token darf nie mehr als die Person. Jeder Aufruf steht im Prüfprotokoll je Token.

Weitere Abfragen (Anträge, Fraktionssitzungen, Termine) kommen mit der Abfrage-Schicht der Befehlsschicht (#1588).
"""

from __future__ import annotations

import copy
from datetime import date, datetime
from typing import Annotated, Any, Final, cast
from uuid import UUID

from django.db.models import Exists, OuterRef, Q
from django.http import HttpRequest
from ninja import Field, NinjaAPI, Query, Router, Schema
from ninja.security.base import AuthBase

from apps.accounts.oidc import access as oidc_access
from apps.accounts.oidc import bindings, catalog
from apps.common.api.ninja import install_problem_handlers
from apps.common.api.problems import ProblemError
from hub.api.openapi import Area, Description
from hub.api.openapi import security as oidc_security

REALM: Final = "mandari"
#: Scopes der Abfragen (Beschreibung und Laufzeit aus derselben Tabelle)
SCOPES: Final = (catalog.WORK_LESEN,)
#: Recht, ohne das es keine Aufgaben gibt (wie die Aufgabenseiten)
RECHT_AUFGABEN: Final = "tasks.view"
DEFAULT_LIMIT: Final = 50
MAX_LIMIT: Final = 200

#: Aufgaben, die zum Nichtöffentlichen gehören (auch für Vereidigte nie über die Schnittstelle)
NICHTOEFFENTLICH: Final = (
    Q(related_faction_agenda_item__visibility="internal")
    | Q(related_faction_agenda_item__parent__visibility="internal")
    | Q(related_agenda_item__public=False)
    | Q(related_protocol_entry__agenda_item__visibility="internal")
    | Q(related_protocol_entry__agenda_item__parent__visibility="internal")
    # Protokolleinträge ohne TOP stehen in der Niederschrift nur Vereidigten offen
    | Q(related_protocol_entry__isnull=False, related_protocol_entry__agenda_item__isnull=True)
)

#: Feste Meldungen (nie mit Werten aus der Anfrage)
UNAUTHENTICATED: Final = "Anmeldung erforderlich: Access-Token im Namen einer Person (Authorization: Bearer)."
TOKEN_INVALID: Final = "Das Zugriffstoken ist ungültig, abgelaufen oder widerrufen."
PERSON_REQUIRED: Final = "Die Abfragen von Work nehmen nur Tokens im Namen einer Person an, keine Dienst-Tokens."
SCOPE_MISSING: Final = "Dem Zugriffstoken fehlt der Scope work:lesen."
APPLICATION_RATE_LIMITED: Final = "Die Anwendung hat ihre Anfragen dieser Minute verbraucht."
ORGANISATION_UNBEKANNT: Final = "Die Organisation ist nicht bekannt oder deaktiviert."
FREMDE_ORGANISATION: Final = "Die Anwendung ist für eine andere Organisation registriert."
KEIN_ZUGANG: Final = "Diese Anmeldung hat keinen Zugang zu dieser Organisation."
KEIN_RECHT: Final = "Für diese Abfrage fehlt das Recht in dieser Organisation."


def _challenge(error: str | None = None) -> dict[str, str]:
    value = f'Bearer realm="{REALM}", scope="{" ".join(SCOPES)}"'
    if error:
        value += f', error="{error}"'
    return {"WWW-Authenticate": value}


def anmelden(request: HttpRequest) -> oidc_access.OAuthAccess:
    """Access-Token im Namen einer Person mit einem der :data:`SCOPES` (siehe Moduldokumentation)."""
    header = str(request.META.get("HTTP_AUTHORIZATION", ""))
    raw = header[7:].strip() if header[:7].lower() == "bearer " else ""
    if not raw:
        raise ProblemError(401, UNAUTHENTICATED, kind="nicht-authentifiziert", headers=_challenge())
    if not oidc_access.looks_like_access_token(raw):
        raise ProblemError(401, TOKEN_INVALID, kind="nicht-authentifiziert", headers=_challenge("invalid_token"))
    try:
        zugriff = oidc_access.authenticate(raw, resource_uri=request.build_absolute_uri(request.path))
    except oidc_access.RateLimited as grenze:
        raise ProblemError(
            429, APPLICATION_RATE_LIMITED, kind="ratenlimit", headers={"Retry-After": str(grenze.retry_after)}
        ) from None
    except oidc_access.InvalidAccessToken:
        raise ProblemError(
            401, TOKEN_INVALID, kind="nicht-authentifiziert", headers=_challenge("invalid_token")
        ) from None
    if zugriff.user is None:
        raise ProblemError(403, PERSON_REQUIRED, kind="keine-berechtigung")
    if not zugriff.has_any_scope(SCOPES):
        raise ProblemError(403, SCOPE_MISSING, kind="keine-berechtigung", headers=_challenge("insufficient_scope"))
    return zugriff


class Person(AuthBase):
    """Bearer-Schema der Abfragen; läuft vor der Prüfung der Parameter (ohne Token 401, nie 422)."""

    openapi_type = "http"
    openapi_scheme = "bearer"

    def __call__(self, request: HttpRequest) -> Any:
        return anmelden(request)


def _zugriff(request: HttpRequest) -> oidc_access.OAuthAccess:
    return cast(oidc_access.OAuthAccess, cast(Any, request).auth)


def _mitgliedschaften(zugriff: oidc_access.OAuthAccess) -> Any:
    from apps.tenants.models import Membership

    return (
        Membership.objects.filter(user=zugriff.user, user__is_active=True, is_active=True, organization__is_active=True)
        .select_related("organization")
        .prefetch_related("roles__permissions", "individual_permissions", "denied_permissions")
        .order_by("organization__name")
    )


def _mitgliedschaft(zugriff: oidc_access.OAuthAccess, kurzname: str, recht: str) -> Any:
    """Aktive Mitgliedschaft der Person in der Organisation ``kurzname`` mit dem Recht ``recht``."""
    from apps.tenants.models import Organization

    organisation = Organization.objects.filter(slug=kurzname, is_active=True).first()
    if organisation is None:
        raise ProblemError(404, ORGANISATION_UNBEKANNT, kind="mandant-unbekannt")
    if not zugriff.allows(bindings.ORGANIZATION, str(organisation.pk)):
        raise ProblemError(403, FREMDE_ORGANISATION, kind="keine-berechtigung")
    mitgliedschaft = _mitgliedschaften(zugriff).filter(organization=organisation).first()
    if mitgliedschaft is None:
        raise ProblemError(403, KEIN_ZUGANG, kind="keine-berechtigung")
    if not mitgliedschaft.has_permission(recht):
        raise ProblemError(403, KEIN_RECHT, kind="keine-berechtigung")
    return mitgliedschaft


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class WorkRolle(Schema):
    name: str = Field(description="Name der Rolle in der Organisation")


class WorkOrganisation(Schema):
    kurzname: str = Field(description="Kurzname wie in /work/<kurzname>/ und in den Adressen der Befehle")
    name: str
    gast: bool = Field(description="Gastzugang (ohne Rechte in der Organisation)")
    rollen: list[WorkRolle]
    rechte: list[str] = Field(description="Wirksame Rechte der Person (Rechtemodell von Work)")
    befehle: str = Field(description="Präfix der Befehle dieser Organisation")
    aufgaben: str = Field(description="Adresse der Aufgaben dieser Organisation")


class WorkOrganisationen(Schema):
    data: list[WorkOrganisation]


class WorkSeite(Schema):
    total: int
    limit: int
    offset: int


class WorkAufgabe(Schema):
    id: UUID
    titel: str
    beschreibung: str
    status: str = Field(description="todo, in_progress oder done")
    prioritaet: str = Field(description="urgent, high, medium oder low")
    erledigt: bool
    erledigt_am: datetime | None
    faellig_am: date | None
    sichtbarkeit: str = Field(description="private, shared oder organization")
    zustaendig: str | None = Field(description="Name der zuständigen Person")
    meine: bool = Field(description="Die Person hat sie angelegt, ist zuständig oder hat sie geteilt bekommen")
    geaendert_am: datetime


class WorkAufgaben(Schema):
    data: list[WorkAufgabe]
    meta: WorkSeite


# ---------------------------------------------------------------------------
# Endpunkte
# ---------------------------------------------------------------------------

DESCRIPTION: Final = __doc__ or ""

api = NinjaAPI(
    title="mandari Work: Abfragen",
    version="1",
    description=DESCRIPTION.strip(),
    urls_namespace="work_abfragen",
    docs_url=None,
    openapi_url=None,
)
install_problem_handlers(api, realm=REALM, unauthenticated=UNAUTHENTICATED)
router = Router(auth=Person(), tags=["Work"])


def _rechte(mitgliedschaft: Any) -> list[str]:
    """Wirksame Rechte nach dem Rechtemodell von Work (Rollen, Einzelrechte, verweigerte Rechte); Gäste haben keine."""
    from apps.common.permissions import PERMISSIONS

    if mitgliedschaft.is_guest:
        return []
    return sorted(recht for recht in PERMISSIONS if mitgliedschaft.has_permission(recht))


@router.get("/", response=WorkOrganisationen, url_name="organisationen", summary="Meine Organisationen")
def organisationen(request: HttpRequest) -> dict[str, Any]:
    zugriff = _zugriff(request)
    eintraege = []
    for mitgliedschaft in _mitgliedschaften(zugriff):
        organisation = mitgliedschaft.organization
        if not zugriff.allows(bindings.ORGANIZATION, str(organisation.pk)):
            continue
        basis = request.build_absolute_uri(f"/api/mandari/v1/work/{organisation.slug}/")
        eintraege.append(
            {
                "kurzname": organisation.slug,
                "name": organisation.name,
                "gast": bool(mitgliedschaft.is_guest),
                "rollen": [{"name": rolle.name} for rolle in mitgliedschaft.roles.all()],
                "rechte": _rechte(mitgliedschaft),
                "befehle": f"{basis}befehle/",
                "aufgaben": f"{basis}aufgaben/",
            }
        )
    return {"data": eintraege}


@router.get(
    "/{organisation}/aufgaben/", response=WorkAufgaben, url_name="aufgaben", summary="Aufgaben einer Organisation"
)
def aufgaben(
    request: HttpRequest,
    organisation: str,
    meine: Annotated[bool, Query(description="Nur eigene, zugewiesene und geteilte Aufgaben")] = False,
    erledigte: Annotated[bool, Query(description="Auch erledigte Aufgaben")] = False,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    from apps.work.tasks import selectors

    zugriff = _zugriff(request)
    mitgliedschaft = _mitgliedschaft(zugriff, organisation, RECHT_AUFGABEN)
    org = mitgliedschaft.organization
    # Nichtöffentliches gehört nie zu work:lesen, auch nicht für Vereidigte
    sichtbar = selectors.visible_tasks(org, mitgliedschaft).exclude(NICHTOEFFENTLICH)
    eigene = selectors.own_tasks(mitgliedschaft, base=sichtbar.model.objects.filter(organization=org))
    sichtbar = sichtbar.annotate(ist_meine=Exists(eigene.filter(pk=OuterRef("pk"))))
    if meine:
        sichtbar = sichtbar.filter(ist_meine=True)
    if not erledigte:
        sichtbar = sichtbar.filter(is_completed=False)
    limit = zugriff.page_size(limit)
    total = sichtbar.count()
    zeilen = list(
        sichtbar.select_related("assigned_to__user").order_by("is_completed", "due_date", "-updated_at")[
            offset : offset + limit
        ]
    )
    return {
        "data": [_aufgabe(aufgabe, bool(aufgabe.ist_meine)) for aufgabe in zeilen],
        "meta": {"total": total, "limit": limit, "offset": offset},
    }


def _aufgabe(aufgabe: Any, meine: bool) -> dict[str, Any]:
    zustaendig = aufgabe.assigned_to.user.get_display_name() if aufgabe.assigned_to_id else None
    return {
        "id": aufgabe.pk,
        "titel": aufgabe.title,
        "beschreibung": aufgabe.description,
        "status": aufgabe.status,
        "prioritaet": aufgabe.priority,
        "erledigt": aufgabe.is_completed,
        "erledigt_am": aufgabe.completed_at,
        "faellig_am": aufgabe.due_date,
        "sichtbarkeit": aufgabe.visibility,
        "zustaendig": zustaendig,
        "meine": meine,
        "geaendert_am": aufgabe.updated_at,
    }


api.add_router("", router)


# ---------------------------------------------------------------------------
# Beschreibung in der gemeinsamen Schnittstelle
# ---------------------------------------------------------------------------


def beschreibung() -> Description:
    """Die Beschreibung, wie django-ninja sie erzeugt, mit dem Sicherheitsschema ``mandariOidc`` und den Scopes."""
    document: dict[str, Any] = copy.deepcopy(dict(api.get_openapi_schema(path_prefix="/api/mandari/v1/work")))
    for item in document.get("paths", {}).values():
        for operation in item.values():
            if isinstance(operation, dict) and operation.get("security"):
                operation["security"] = oidc_security.requirement(*SCOPES)
    document.setdefault("components", {})["securitySchemes"] = oidc_security.components()["securitySchemes"]
    return document


BEREICH: Final = Area(
    key="work",
    title="Work",
    description=(
        "Abfragen von Work im Namen einer Person: ihre Organisationen mit Rollen und Rechten und die Aufgaben, die sie "
        f"sehen darf; nie Nichtöffentliches. Scope {catalog.WORK_LESEN}; geschrieben wird über die Befehle von Work "
        f"({catalog.WORK_SCHREIBEN})."
    ),
    entry="/api/mandari/v1/work/",
    openapi=beschreibung,
    order=45,
)
