# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Öffentliche Sitzungen einer Fraktion, ohne Anmeldung (Issue #1590): der Nachfolger der Fraktions-API v1.

Fraktionen binden ihre öffentlichen Sitzungstermine und Tagesordnungen auf der eigenen Webseite ein. Bisher lief das
über ``/api/public/v1/`` (``apps.work.faction.public_api``, abgekündigt); jetzt ist es ein Bereich der gemeinsamen
Schnittstelle, beschrieben in ``/api/openapi.json`` wie alle anderen.

- Freischaltung je Organisation in den Einstellungen von Work (Reiter „API“, Recht „Fraktion verwalten“). Der Zugang
  ist das Token in der Adresse, derselbe wie bisher; unbekannte und abgeschaltete Zugänge antworten mit 404, ohne zu
  verraten, ob es das Token gibt.
- Ausgeliefert wird genau, was die alte Fraktions-API ausliefert, mit denselben Funktionen ausgewählt
  (``apps.work.faction.fraktions_api``): Sitzungen mit öffentlichem Status und öffentlicher Sitzungsart im
  eingestellten Zeitraum; je Sitzung nur öffentliche, angenommene TOPs (Nummer und Titel). Der Ort nur, wenn die
  Fraktion ihn ausliefert; die Tagesordnung nur, wenn sie sie ausliefert.
- Niemals: nichtöffentliche TOPs (auch nicht als Platzhalter), Entwürfe, Beschreibungen, Video-Links, Protokolle,
  Beschlüsse, Teilnehmende.
- CORS nach den erlaubten Origins des Zugangs (ohne Angabe ``*``), ``Cache-Control`` nach der eingestellten
  Cache-Dauer. Listen haben ``data`` und ``meta`` wie die übrigen Abfragen der Schnittstelle.
"""

from __future__ import annotations

import copy
from datetime import datetime
from typing import Annotated, Any, Final, Literal
from uuid import UUID

from django.http import HttpRequest, HttpResponse
from django.utils import timezone
from ninja import Field, NinjaAPI, Query, Router, Schema

from apps.common.api.ninja import install_problem_handlers
from apps.common.api.problems import ProblemError
from apps.work.abfragen import MAX_OFFSET
from apps.work.faction import fraktions_api
from hub.api.openapi import Area, Description

#: Pfad des Bereichs
PRAEFIX: Final = fraktions_api.ADRESSE

DEFAULT_LIMIT: Final = 100
MAX_LIMIT: Final = 200

ZUGANG_UNBEKANNT: Final = "Unbekannter oder abgeschalteter Zugang."
SITZUNG_UNBEKANNT: Final = "Diese Sitzung gibt es nicht, oder sie ist nicht öffentlich."


# ---------------------------------------------------------------------------
# Schemas (Namen mit „Oeffentlich…“, damit sie in der Gesamtbeschreibung eindeutig sind)
# ---------------------------------------------------------------------------


class OeffentlicheOrganisation(Schema):
    name: str


class OeffentlicherZugang(Schema):
    organisation: OeffentlicheOrganisation
    sitzungen: str = Field(description="Adresse der öffentlichen Sitzungen")
    vergangene_tage: int = Field(description="So viele Tage zurück erscheinen Sitzungen")
    kommende_tage: int = Field(description="So viele Tage voraus erscheinen Sitzungen")
    tagesordnung: bool = Field(description="Ob die Fraktion die öffentliche Tagesordnung ausliefert")


class OeffentlicheSitzung(Schema):
    id: UUID
    adresse: str
    titel: str
    nummer: int | None = Field(description="Laufende Nummer der Sitzung, ohne Nummer leer")
    beginn: datetime | None
    ende: datetime | None
    ort: str = Field(
        description="Ort; „Online“ bei Online-Sitzungen ohne Ort; leer, wenn die Fraktion den Ort nicht ausliefert"
    )
    online: bool
    status: str = Field(description="planned, invited, ongoing, completed oder cancelled; nie Entwürfe")
    abgesagt: bool


class OeffentlicheSeite(Schema):
    total: int
    limit: int
    offset: int


class OeffentlicheSitzungen(Schema):
    organisation: OeffentlicheOrganisation
    data: list[OeffentlicheSitzung]
    meta: OeffentlicheSeite


class OeffentlicherUnterpunkt(Schema):
    nummer: str
    titel: str


class OeffentlicherTagesordnungspunkt(Schema):
    nummer: str
    titel: str
    unterpunkte: list[OeffentlicherUnterpunkt] = Field(description="Öffentliche, angenommene Unterpunkte")


class OeffentlicheSitzungMitTagesordnung(OeffentlicheSitzung):
    organisation: OeffentlicheOrganisation
    tagesordnung: list[OeffentlicherTagesordnungspunkt] | None = Field(
        description="Nur öffentliche, angenommene TOPs; leer (null), wenn die Fraktion keine Tagesordnung ausliefert"
    )


# ---------------------------------------------------------------------------
# Antworten
# ---------------------------------------------------------------------------


class _OeffentlicheApi(NinjaAPI):
    """Auch Fehler sind aus dem Browser lesbar und werden nicht zwischengespeichert."""

    def on_exception[F: Exception](self, request: HttpRequest, exc: F | type[F]) -> HttpResponse:
        response = super().on_exception(request, exc)
        response.setdefault("Access-Control-Allow-Origin", "*")
        response.setdefault("Cache-Control", "no-store")
        response.setdefault("X-Content-Type-Options", "nosniff")
        return response


DESCRIPTION: Final = __doc__ or ""

api = _OeffentlicheApi(
    title="mandari: öffentliche Sitzungen der Fraktionen",
    version="1",
    description=DESCRIPTION.strip(),
    urls_namespace="fraktionen_oeffentlich",
    docs_url=None,
    openapi_url=None,
)
install_problem_handlers(api, realm="mandari", unauthenticated="Dieser Bereich braucht keine Anmeldung.")
router = Router(tags=["Fraktionen (öffentlich)"])


def _zugang(token: str) -> Any:
    access = fraktions_api.zugang(token)
    if access is None:
        raise ProblemError(404, ZUGANG_UNBEKANNT, kind="nicht-gefunden")
    return access


def _kopf(response: HttpResponse, request: HttpRequest, access: Any) -> None:
    """CORS und Cache wie die alte Fraktions-API."""
    sekunden = fraktions_api.cache_sekunden(access)
    response["Cache-Control"] = f"public, max-age={sekunden}" if sekunden else "no-store"
    response["X-Content-Type-Options"] = "nosniff"
    fraktions_api.cors(response, access=access, request=request)


def _adresse(request: HttpRequest, access: Any, *teile: Any) -> str:
    pfad = "".join(f"{teil}/" for teil in teile)
    return request.build_absolute_uri(f"{PRAEFIX}/{access.token}/{pfad}")


def _organisation(access: Any) -> dict[str, str]:
    return {"name": access.organization.name}


def _sitzung(request: HttpRequest, access: Any, meeting: Any) -> dict[str, Any]:
    return {
        "id": meeting.id,
        "adresse": _adresse(request, access, "sitzungen", meeting.id),
        "titel": meeting.title,
        "nummer": meeting.meeting_number or None,
        # In der Zeitzone der Installation, wie die Abfragen von Work (die Fraktions-API v1 lieferte UTC)
        "beginn": timezone.localtime(meeting.start) if meeting.start else None,
        "ende": timezone.localtime(meeting.end) if meeting.end else None,
        "ort": fraktions_api.ort(meeting, access),
        "online": meeting.is_virtual,
        "status": meeting.status,
        "abgesagt": meeting.status == "cancelled",
    }


def _tagesordnung(meeting: Any) -> list[dict[str, Any]]:
    return [
        {
            "nummer": item.number,
            "titel": item.title,
            "unterpunkte": [{"nummer": child.number, "titel": child.title} for child in children],
        }
        for item, children in fraktions_api.oeffentliche_tagesordnung(meeting)
    ]


def _preflight(request: HttpRequest) -> HttpResponse:
    """Antwort auf den CORS-Preflight; wie bisher ohne Prüfung des Zugangs (die folgende Abfrage prüft ihn)."""
    response = HttpResponse(status=204)
    fraktions_api.cors(response)
    return response


# ---------------------------------------------------------------------------
# Endpunkte
# ---------------------------------------------------------------------------


@router.get("/{zugang}/", response=OeffentlicherZugang, url_name="zugang", summary="Zugang einer Fraktion")
def zugang(request: HttpRequest, response: HttpResponse, zugang: str) -> dict[str, Any]:
    access = _zugang(zugang)
    _kopf(response, request, access)
    return {
        "organisation": _organisation(access),
        "sitzungen": _adresse(request, access, "sitzungen"),
        "vergangene_tage": access.past_days,
        "kommende_tage": access.future_days,
        "tagesordnung": access.show_agenda,
    }


@router.get(
    "/{zugang}/sitzungen/",
    response=OeffentlicheSitzungen,
    url_name="sitzungen",
    summary="Öffentliche Sitzungen einer Fraktion",
)
def sitzungen(
    request: HttpRequest,
    response: HttpResponse,
    zugang: str,
    zeitraum: Annotated[
        Literal["alle", "kommende", "vergangene"],
        Query(
            description=(
                "alle (aufsteigend, wie die Fraktions-API v1), kommende (ab heute, aufsteigend) oder vergangene (vor "
                "heute, absteigend); immer innerhalb des Zeitraums, den die Fraktion eingestellt hat"
            )
        ),
    ] = "alle",
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0, le=MAX_OFFSET)] = 0,
) -> dict[str, Any]:
    access = _zugang(zugang)
    auswahl = fraktions_api.oeffentliche_sitzungen(access)
    # Wie die Abfragen von Work: Eine Sitzung ist ab Mitternacht vergangen, nicht ab ihrem Beginn
    heute = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    if zeitraum == "kommende":
        auswahl = auswahl.filter(start__gte=heute)
    elif zeitraum == "vergangene":
        auswahl = auswahl.filter(start__lt=heute).order_by("-start", "pk")
    total = auswahl.count()
    _kopf(response, request, access)
    return {
        "organisation": _organisation(access),
        "data": [_sitzung(request, access, meeting) for meeting in auswahl[offset : offset + limit]],
        "meta": {"total": total, "limit": limit, "offset": offset},
    }


@router.get(
    "/{zugang}/sitzungen/{sitzung}/",
    response=OeffentlicheSitzungMitTagesordnung,
    url_name="sitzung",
    summary="Eine öffentliche Sitzung mit Tagesordnung",
)
def sitzung(request: HttpRequest, response: HttpResponse, zugang: str, sitzung: UUID) -> dict[str, Any]:
    access = _zugang(zugang)
    meeting = fraktions_api.oeffentliche_sitzung(access, sitzung)
    if meeting is None:
        raise ProblemError(404, SITZUNG_UNBEKANNT, kind="nicht-gefunden")
    _kopf(response, request, access)
    return {
        **_sitzung(request, access, meeting),
        "organisation": _organisation(access),
        "tagesordnung": _tagesordnung(meeting) if access.show_agenda else None,
    }


# CORS-Preflight der Browser (nicht Teil der Beschreibung)


@router.api_operation(["OPTIONS"], "/{zugang}/", include_in_schema=False)
def zugang_preflight(request: HttpRequest, zugang: str) -> HttpResponse:
    return _preflight(request)


@router.api_operation(["OPTIONS"], "/{zugang}/sitzungen/", include_in_schema=False)
def sitzungen_preflight(request: HttpRequest, zugang: str) -> HttpResponse:
    return _preflight(request)


@router.api_operation(["OPTIONS"], "/{zugang}/sitzungen/{sitzung}/", include_in_schema=False)
def sitzung_preflight(request: HttpRequest, zugang: str, sitzung: str) -> HttpResponse:
    return _preflight(request)


api.add_router("", router)


def beschreibung() -> Description:
    """Die Beschreibung, wie django-ninja sie erzeugt; ohne Anmeldung, also ohne Sicherheitsschema."""
    document: dict[str, Any] = copy.deepcopy(dict(api.get_openapi_schema(path_prefix=PRAEFIX)))
    return document


BEREICH: Final = Area(
    key="fraktionen",
    title="Fraktionen (öffentlich)",
    description=(
        "Öffentliche Sitzungstermine und Tagesordnungen einer Fraktion für die eigene Webseite, ohne Anmeldung: "
        "Freischaltung und Token in den Einstellungen von Work (Reiter „API“). Nur öffentliche Sitzungen und "
        "öffentliche TOPs, nie Nichtöffentliches. Nachfolger der Fraktions-API v1 unter /api/public/v1/, die "
        "abgekündigt ist."
    ),
    entry=f"{PRAEFIX}/{{zugang}}/",
    openapi=beschreibung,
    order=46,
)
