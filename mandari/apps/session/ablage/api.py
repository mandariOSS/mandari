# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Bereich ``ablage`` der Schnittstelle unter ``/api/mandari/v1/ablage/{tenant_slug}/`` (Issue #154).

Ein angebundenes DMS liest hier Akten und Dokumente des Mandanten mit ihren Metadaten (Aktenzeichen, Dokumentart,
Vertraulichkeit, Status, Aufbewahrungsfrist, Führungsstatus) und holt die Inhalte ab („Abholen statt Liefern“). Was
sich geändert hat, nennt der Änderungsfeed; Inhalte stehen nie im Feed. Liefert mandari selbst (CMIS, xdomea, Datei),
nutzt der Ausgangsadapter der Datendrehscheibe dieselben Angaben (Paket 5b).

Anmeldung mit einem Access-Token des OpenID-Connect-Anbieters (``Authorization: Bearer <token>``) für ein Dienstkonto,
das an genau diesen Mandanten gebunden ist (Client Credentials mit private_key_jwt, Scope ``ablage:lesen``). Das
Dienstkonto richtet der Betrieb ein (Admin › Anwendungen, Bindung „Session-Mandant“). Der Bereich gilt nur, solange in
den Einstellungen der Ablage ein Zielsystem gewählt ist. Das Dienstkonto sieht alle Akten und Dokumente des Mandanten,
auch Nichtöffentliches; jeder Abruf von Akten, Dokumenten und Inhalten steht im Prüfprotokoll des Mandanten.

- ``GET /{tenant_slug}/``: Prüfung der Verbindung (Mandant, Zielsystem, Adressen).
- ``GET /{tenant_slug}/akten/?art=&limit=&offset=``: Akten mit Metadaten.
- ``GET /{tenant_slug}/akten/{id}/`` und ``…/akten/{id}/dokumente/``: eine Akte und ihre Dokumente.
- ``GET /{tenant_slug}/dokumente/{id}/`` und ``…/dokumente/{id}/inhalt/``: ein Dokument und seine aktuelle Fassung.
- ``GET /{tenant_slug}/aenderungen/?after=&limit=``: was sich an Akten und Dokumenten geändert hat oder gelöscht ist.
  Ein Cursor gilt zwölf Monate; danach 410 (Akten neu abgleichen, Feed ohne Cursor lesen).

**Übernahme beim Abholen:** Ist ein Dokument abgeschlossen, steht es auf Führung ``uebergabe`` und die Akte nennt die
laufende Übergabe (``uebergabe``). Das DMS bestätigt die Übernahme mit dem Befehl ``session.record.confirm_transfer``
(Kennungen im DMS) oder lehnt sie mit ``session.record.reject`` ab, über die Befehle der Schnittstelle mit einer
Anwendung, die „Einstellungen verwalten“ darf.

**Anmeldung zuerst:** ungültiges, abgelaufenes oder widerrufenes Token 401; Person statt Dienst, fehlender Scope,
anderer Mandant oder kein Zielsystem 403. Fehler nach RFC 9457 wie in allen Bereichen (``apps.common.api``).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Annotated, Any, Final, Literal, cast
from uuid import UUID

from django.core.cache import cache
from django.db.models import QuerySet
from django.http import FileResponse, HttpRequest, HttpResponse
from django.urls import reverse
from ninja import Field, NinjaAPI, Query, Router, Schema
from ninja.security.base import AuthBase

from apps.accounts.oidc import access as oidc_access
from apps.accounts.oidc import bindings, catalog
from apps.common.api.ninja import install_problem_handlers
from apps.common.api.problems import ProblemError
from apps.session import audit
from apps.session.models import (
    SessionAblageEinstellung,
    SessionAkte,
    SessionFile,
    SessionFileVersion,
    SessionTenant,
)
from apps.session.services import file_service
from hub.api.changes import CursorExpiredError
from hub.api.http import BadRequestError

from . import aenderungen, akten, einstellungen, uebergabe

REALM: Final = "mandari Ablage"
SCOPE: Final = catalog.ABLAGE_LESEN
UNAUTHENTICATED: Final = "Access-Token eines Dienstkontos erforderlich (Authorization: Bearer <token>)."
NUR_DIENSTE: Final = "Diesen Bereich nutzen nur Dienstkonten, keine Anmeldungen im Namen einer Person."
ANDERER_MANDANT: Final = "Das Dienstkonto ist an einen anderen Mandanten gebunden."
NICHT_ANGEBUNDEN: Final = "Für diesen Mandanten ist kein DMS angebunden (Einstellungen › Ablage › DMS-Anbindung)."
AKTE_UNBEKANNT: Final = "Die Akte ist nicht bekannt."
DOKUMENT_UNBEKANNT: Final = "Das Dokument ist nicht bekannt."
INHALT_FEHLT: Final = "Der Inhalt dieses Dokuments ist nicht mehr gespeichert."
CURSOR_ABGELAUFEN: Final = (
    "Der Cursor gilt nicht mehr: Er stammt nicht aus diesem Feed oder ist zu alt. Bitte die Akten neu abgleichen und "
    "den Feed ohne Cursor lesen."
)
#: Vermerk im Prüfprotokoll
ZUGRIFF: Final = "Ablage (DMS-Schnittstelle)"
#: Anfragen je Mandant und Minute
RATENLIMIT: Final = 120
SEITE_STANDARD: Final = 50
SEITE_MAX: Final = 200
#: Höchstzahl der Kennungen je Eintrag im Prüfprotokoll
MAX_KENNUNGEN: Final = 200

DESCRIPTION = """
Akten und Dokumente eines Session-Mandanten für sein DMS: Metadaten (Aktenzeichen, Dokumentart, Vertraulichkeit,
Status, Aufbewahrungsfrist, Führungsstatus), Inhalte der aktuellen Fassung und ein Änderungsfeed. Anmeldung mit einem
Dienstkonto (Client Credentials mit private_key_jwt, Scope ablage:lesen), das an genau diesen Mandanten gebunden ist;
nur, solange in den Einstellungen der Ablage ein Zielsystem gewählt ist.
"""

Aktenart = Literal["vorgang", "sitzung", "gremium", "ordner"]


class Ablagedienst(AuthBase):
    """
    Bearer-Schema für das Dienstkonto des Mandanten aus dem Pfad; läuft vor der Prüfung der Anfrage (ohne gültiges
    Token 401, nie 422). Ergebnis (``request.auth``): Mandant, Einstellung der Ablage und Zugriff.
    """

    openapi_type = "http"
    openapi_scheme = "bearer"

    def __call__(self, request: HttpRequest) -> Any:
        treffer = getattr(request, "resolver_match", None)
        tenant_slug = str(treffer.kwargs.get("tenant_slug", "")) if treffer is not None else ""
        return _anmelden(request, tenant_slug)


class AblageEinstiegOut(Schema):
    tenant: str
    name: str
    ziel: str = Field(description="Zielsystem aus den Einstellungen der Ablage (cmis, xdomea, datei, abholen)")
    akten: str = Field(description="Adresse der Akten")
    aenderungen: str = Field(description="Adresse des Änderungsfeeds")


class AblageAkteOut(Schema):
    id: UUID
    art: Aktenart = Field(description="Vorgangs-, Sitzungs-, Gremienakte oder freier Ordner")
    titel: str = Field(description="Nummer und Betreff der Vorlage, Name und Datum der Sitzung, Gremium bzw. Ordner")
    aktenzeichen: str | None = Field(None, description="Kennzeichen im Aktenplan (von Hand oder nach Regel)")
    aktenplan_titel: str | None = Field(None, description="Titel des Eintrags im Aktenplan")
    aufbewahrung_jahre: int | None = Field(None, description="Aufbewahrungsfrist der Akte (sonst des Aktenplans)")
    aussonderung: str | None = Field(None, description="Nach Ablauf der Frist: bewerten, archivieren, vernichten")
    vorlage: UUID | None = Field(None, description="Kennung der Vorlage (Vorgangsakte)")
    sitzung: UUID | None = Field(None, description="Kennung der Sitzung (Sitzungsakte)")
    gremium: UUID | None = Field(None, description="Kennung des Gremiums (Gremienakte)")
    dms_kennung: str | None = Field(None, description="Kennung der Akte im DMS, falls schon übergeben")
    uebergabe: UUID | None = Field(
        None,
        description=(
            "Laufende Übergabe an das DMS: Ihre Dokumente stehen auf Führung „uebergabe“. Das abholende DMS bestätigt "
            "sie mit dem Befehl session.record.confirm_transfer oder lehnt sie mit session.record.reject ab."
        ),
    )
    angelegt_am: datetime
    geaendert_am: datetime
    dokumente: str = Field(description="Adresse der Dokumente dieser Akte")


class AblageAktenOut(Schema):
    data: list[AblageAkteOut]
    gesamt: int = Field(description="Anzahl aller Akten der Auswahl")
    next: str | None = Field(None, description="Adresse der nächsten Seite")


class AblageDokumentOut(Schema):
    id: UUID
    akte: UUID | None = Field(None, description="Kennung der Akte")
    name: str = Field(description="Dateiname")
    mime_type: str
    size: int = Field(description="Größe der aktuellen Fassung in Bytes")
    sha256: str | None = Field(None, description="SHA-256 der aktuellen Fassung")
    fassung: int = Field(description="Nummer der aktuellen Fassung")
    dokumentart: str = Field(description="vorlage, anlage, einladung, niederschrift, beschlussauszug, …")
    status: Literal["entwurf", "endgueltig"]
    vertraulichkeit: Literal["oeffentlich", "nichtoeffentlich"]
    vertraulich: bool = Field(
        False, description="Nur ein benannter Kreis darf das Dokument sehen; vertraulichkeit ist dann nichtoeffentlich"
    )
    aufbewahrung_jahre: int | None = Field(None, description="Aufbewahrungsfrist (Dokument, sonst Akte, sonst Plan)")
    fuehrung: Literal["mandari", "uebergabe", "dms"] = Field(
        description="mandari führt, Übergabe an das DMS läuft, oder das Original liegt im DMS"
    )
    dms_kennung: str | None = Field(None, description="Kennung im DMS, falls übergeben")
    uebergeben_am: datetime | None = None
    uebergeben_fassung: int | None = Field(None, description="Die Fassung, die im DMS liegt")
    herkunft: Literal["mandari", "dms"]
    angelegt_am: datetime
    geaendert_am: datetime
    inhalt: str = Field(description="Adresse des Inhalts der aktuellen Fassung")


class AblageDokumenteOut(Schema):
    data: list[AblageDokumentOut]
    gesamt: int
    next: str | None = None


class AblageAenderungOut(Schema):
    cursor: str = Field(description="Stand hinter diesem Eintrag; als after weiterlesen")
    art: Literal["akte", "dokument"]
    id: UUID = Field(description="Kennung der Akte bzw. des Dokuments")
    aktion: Literal["geaendert", "geloescht"]
    zeitpunkt: datetime


class AblageAenderungenOut(Schema):
    data: list[AblageAenderungOut]
    cursor: str = Field(description="Stand hinter dem letzten Eintrag (ohne Einträge: der angefragte Stand)")
    next: str | None = Field(None, description="Adresse der nächsten Seite, solange weitere Einträge vorliegen")


api = NinjaAPI(
    title="mandari Ablage-Schnittstelle",
    version="1",
    description=DESCRIPTION.strip(),
    urls_namespace="ablage_api",
)
install_problem_handlers(api, realm=REALM, unauthenticated=UNAUTHENTICATED)
router = Router(auth=Ablagedienst(), tags=["Ablage"])


# =============================================================================
# Anmeldung
# =============================================================================


def _bearer(request: HttpRequest) -> str:
    kopf = str(request.META.get("HTTP_AUTHORIZATION", ""))
    return kopf[7:].strip() if kopf.startswith("Bearer ") else ""


def _abgelehnt(meldung: str, *, scope: bool = False) -> ProblemError:
    fehler = f'error="insufficient_scope", scope="{SCOPE}"' if scope else 'error="insufficient_scope"'
    return ProblemError(
        403, meldung, kind="keine-berechtigung", headers={"WWW-Authenticate": f'Bearer realm="{REALM}", {fehler}'}
    )


def _anmelden(
    request: HttpRequest, tenant_slug: str
) -> tuple[SessionTenant, SessionAblageEinstellung, oidc_access.OAuthAccess]:
    """Mandant, Einstellung und Zugriff zum Token; 401 bei ungültigem Token, 403 bei allem anderen (siehe oben)."""
    try:
        zugriff = oidc_access.authenticate(_bearer(request))
    except oidc_access.RateLimited as grenze:
        raise ProblemError(
            429,
            "Das Dienstkonto hat seine Anfragen dieser Minute verbraucht.",
            kind="ratenlimit",
            headers={"Retry-After": str(grenze.retry_after)},
        ) from None
    except oidc_access.InvalidAccessToken:
        raise ProblemError(
            401,
            UNAUTHENTICATED,
            kind="nicht-authentifiziert",
            headers={"WWW-Authenticate": f'Bearer realm="{REALM}", error="invalid_token"'},
        ) from None
    if zugriff.acts_for_person:
        raise _abgelehnt(NUR_DIENSTE)
    if not zugriff.has_scope(SCOPE):
        raise _abgelehnt(f"Dem Zugriffstoken fehlt der Scope „{SCOPE}“.", scope=True)
    tenant = SessionTenant.objects.filter(slug=tenant_slug, is_active=True).first() if tenant_slug else None
    if tenant is None or bindings.key_of(zugriff.binding, bindings.TENANT) != str(tenant.pk):
        raise _abgelehnt(ANDERER_MANDANT)
    einstellung = einstellungen.eingerichtet(tenant)
    if einstellung is None:
        raise _abgelehnt(NICHT_ANGEBUNDEN)
    schluessel = f"ablage:rate:{tenant.pk}"
    if not cache.add(schluessel, 1, timeout=60):
        try:
            anzahl = int(cache.incr(schluessel))
        except ValueError:
            anzahl = 1
        if anzahl > RATENLIMIT:
            raise ProblemError(
                429,
                "Zu viele Anfragen; bitte in einer Minute erneut.",
                kind="ratenlimit",
                headers={"Retry-After": "60"},
            )
    return tenant, einstellung, zugriff


def _angemeldet(request: HttpRequest) -> tuple[SessionTenant, SessionAblageEinstellung, oidc_access.OAuthAccess]:
    return cast(tuple[SessionTenant, SessionAblageEinstellung, oidc_access.OAuthAccess], cast(Any, request).auth)


def _protokollieren(
    request: HttpRequest,
    tenant: SessionTenant,
    zugriff: oidc_access.OAuthAccess,
    *,
    abruf: str,
    kennungen: Iterable[Any],
    instance: Any = None,
    action: str = "view",
    **angaben: Any,
) -> None:
    """
    Abruf im Prüfprotokoll des Mandanten: Dienst, Anwendung und Kennungen, nie Namen oder Inhalte. Scheitert der
    Eintrag, scheitert der Abruf (kein Abruf ohne Eintrag).
    """
    liste = [str(kennung) for kennung in dict.fromkeys(kennungen)]
    changes: dict[str, Any] = {
        "zugriff": ZUGRIFF,
        "abruf": abruf,
        "anwendung": zugriff.client_id,
        "anwendung_name": zugriff.application_name,
        "handelnd": "Dienst",
        "anzahl": len(liste),
        "kennungen": liste[:MAX_KENNUNGEN],
        **angaben,
    }
    if len(liste) > MAX_KENNUNGEN:
        changes["weitere"] = len(liste) - MAX_KENNUNGEN
    audit.log_event(
        action,
        instance if instance is not None else tenant,
        tenant=tenant,
        user=None,
        changes=changes,
        request=request,
        object_repr=f"{abruf} ({ZUGRIFF}, {zugriff.application_name})",
        actor_from_request=False,
    )


# =============================================================================
# Darstellung
# =============================================================================


def _adresse(request: HttpRequest, name: str, tenant: SessionTenant, **kwargs: Any) -> str:
    return request.build_absolute_uri(reverse(f"ablage_api:{name}", kwargs={"tenant_slug": tenant.slug, **kwargs}))


def _weiter(request: HttpRequest, adresse: str, *, offset: int, limit: int, gesamt: int, **filter: str) -> str | None:
    if offset + limit >= gesamt:
        return None
    teile = [f"{name}={wert}" for name, wert in filter.items() if wert]
    teile += [f"limit={limit}", f"offset={offset + limit}"]
    return f"{adresse}?{'&'.join(teile)}"


def _akte(
    request: HttpRequest, akte: SessionAkte, regelwerk: akten.Regelwerk, laufend: dict[UUID, UUID]
) -> dict[str, Any]:
    eintrag = regelwerk.eintrag(akte)
    tenant = akte.tenant
    return {
        "id": akte.pk,
        "art": akte.art,
        "titel": akten.titel(akte),
        "aktenzeichen": eintrag.kennzeichen if eintrag is not None else None,
        "aktenplan_titel": eintrag.titel if eintrag is not None else None,
        "aufbewahrung_jahre": regelwerk.aufbewahrung(akte),
        "aussonderung": eintrag.aussonderung if eintrag is not None else None,
        "vorlage": akte.paper_id,
        "sitzung": akte.meeting_id,
        "gremium": akte.organization_id,
        "dms_kennung": akte.dms_kennung or None,
        "uebergabe": laufend.get(akte.pk),
        "angelegt_am": akte.created_at,
        "geaendert_am": akte.updated_at,
        "dokumente": _adresse(request, "dokumente_der_akte", tenant, akte_id=akte.pk),
    }


def _pruefsummen(dateien: list[SessionFile]) -> dict[UUID, str]:
    """SHA-256 der aktuellen Fassung je Dokument (eine Abfrage für die Seite)."""
    if not dateien:
        return {}
    fassungen = {datei.pk: datei.version for datei in dateien}
    zeilen = SessionFileVersion.objects.filter(session_file_id__in=list(fassungen)).values_list(
        "session_file_id", "number", "blob__sha256"
    )
    return {datei_id: str(sha) for datei_id, nummer, sha in zeilen if fassungen.get(datei_id) == nummer and sha}


def _dokument(
    request: HttpRequest,
    datei: SessionFile,
    akte: SessionAkte | None,
    regelwerk: akten.Regelwerk,
    pruefsummen: dict[UUID, str],
) -> dict[str, Any]:
    tenant, stufe = datei.tenant, akten.vertraulichkeit(datei)
    return {
        "id": datei.pk,
        "akte": akte.pk if akte is not None else None,
        "name": str(datei.name or ""),
        "mime_type": datei.mime_type,
        "size": datei.size,
        "sha256": pruefsummen.get(datei.pk),
        "fassung": datei.version,
        "dokumentart": akten.dokumentart(datei),
        "status": akten.status(datei),
        # Kein neuer Wert in vertraulichkeit: Anwendungen, die „vertraulich“ nicht kennen, behandeln es wie nichtöffentlich
        "vertraulichkeit": "oeffentlich" if stufe == "oeffentlich" else "nichtoeffentlich",
        "vertraulich": stufe == "vertraulich",
        "aufbewahrung_jahre": regelwerk.aufbewahrung(akte, datei) if akte is not None else datei.aufbewahrung_jahre,
        "fuehrung": datei.fuehrung,
        "dms_kennung": datei.dms_kennung or None,
        "uebergeben_am": datei.uebergeben_am,
        "uebergeben_fassung": datei.uebergeben_fassung,
        "herkunft": datei.herkunft,
        "angelegt_am": datei.created_at,
        "geaendert_am": datei.updated_at,
        "inhalt": _adresse(request, "inhalt", tenant, dokument_id=datei.pk),
    }


def _akten(tenant: SessionTenant) -> QuerySet[SessionAkte]:
    return SessionAkte.objects.filter(tenant=tenant).select_related(
        "tenant", "paper", "meeting", "organization", "aktenplan"
    )


def _hole_akte(tenant: SessionTenant, akte_id: UUID) -> SessionAkte:
    akte = _akten(tenant).filter(pk=akte_id).first()
    if akte is None:
        raise ProblemError(404, AKTE_UNBEKANNT, kind="nicht-gefunden")
    return akte


def _hole_dokument(tenant: SessionTenant, dokument_id: UUID) -> tuple[SessionFile, SessionAkte]:
    """Dokument einer Akte des Mandanten; Anhänge eingereichter Anträge ohne Vorlage gehören zu keiner Akte (404)."""
    datei = (
        SessionFile.objects.filter(tenant=tenant, pk=dokument_id)
        .select_related("tenant", "paper", "meeting", "agenda_item__meeting", "akte")
        .defer("text_content")
        .first()
    )
    akte = akten.akte_von(datei) if datei is not None else None
    if datei is None or akte is None:
        raise ProblemError(404, DOKUMENT_UNBEKANNT, kind="nicht-gefunden")
    return datei, akte


# =============================================================================
# Endpunkte
# =============================================================================


@router.get("/{tenant_slug}/", response=AblageEinstiegOut, url_name="einstieg", summary="Verbindung prüfen")
def einstieg(request: HttpRequest, tenant_slug: str) -> dict[str, Any]:
    tenant, einstellung, _ = _angemeldet(request)
    return {
        "tenant": tenant.slug,
        "name": tenant.name,
        "ziel": einstellung.ziel,
        "akten": _adresse(request, "akten", tenant),
        "aenderungen": _adresse(request, "aenderungen", tenant),
    }


@router.get("/{tenant_slug}/akten/", response=AblageAktenOut, url_name="akten", summary="Akten lesen")
def akten_lesen(
    request: HttpRequest,
    response: HttpResponse,
    tenant_slug: str,
    art: Annotated[Aktenart | None, Query(description="Nur Akten dieser Art")] = None,
    limit: Annotated[int, Query(ge=1, le=SEITE_MAX, description="Einträge je Seite")] = SEITE_STANDARD,
    offset: Annotated[int, Query(ge=0, description="Einträge überspringen")] = 0,
) -> dict[str, Any]:
    """Akten des Mandanten in der Reihenfolge ihres Anlegens, mit Aktenzeichen und Aufbewahrungsfrist."""
    tenant, _, zugriff = _angemeldet(request)
    limit = zugriff.page_size(limit)
    auswahl = _akten(tenant).order_by("created_at", "id")
    if art:
        auswahl = auswahl.filter(art=art)
    gesamt = auswahl.count()
    seite = list(auswahl[offset : offset + limit])
    regelwerk = akten.Regelwerk.laden(tenant)
    laufend = uebergabe.laufende(akte.pk for akte in seite)
    _protokollieren(request, tenant, zugriff, abruf="Akten", kennungen=(akte.pk for akte in seite))
    response["Cache-Control"] = "private, no-store"
    return {
        "data": [_akte(request, akte, regelwerk, laufend) for akte in seite],
        "gesamt": gesamt,
        "next": _weiter(
            request, _adresse(request, "akten", tenant), offset=offset, limit=limit, gesamt=gesamt, art=art or ""
        ),
    }


@router.get("/{tenant_slug}/akten/{akte_id}/", response=AblageAkteOut, url_name="akte", summary="Akte lesen")
def akte_lesen(request: HttpRequest, response: HttpResponse, tenant_slug: str, akte_id: UUID) -> dict[str, Any]:
    tenant, _, zugriff = _angemeldet(request)
    akte = _hole_akte(tenant, akte_id)
    _protokollieren(request, tenant, zugriff, abruf="Akte", kennungen=[akte.pk])
    response["Cache-Control"] = "private, no-store"
    return _akte(request, akte, akten.Regelwerk.laden(tenant), uebergabe.laufende([akte.pk]))


@router.get(
    "/{tenant_slug}/akten/{akte_id}/dokumente/",
    response=AblageDokumenteOut,
    url_name="dokumente_der_akte",
    summary="Dokumente einer Akte lesen",
)
def dokumente_lesen(
    request: HttpRequest,
    response: HttpResponse,
    tenant_slug: str,
    akte_id: UUID,
    limit: Annotated[int, Query(ge=1, le=SEITE_MAX, description="Einträge je Seite")] = SEITE_STANDARD,
    offset: Annotated[int, Query(ge=0, description="Einträge überspringen")] = 0,
) -> dict[str, Any]:
    """Alle Dokumente der Akte, auch nichtöffentliche, neueste zuerst."""
    tenant, _, zugriff = _angemeldet(request)
    limit = zugriff.page_size(limit)
    akte = _hole_akte(tenant, akte_id)
    auswahl = akten.alle_dokumente(akte).select_related("tenant").order_by("-created_at", "id")
    gesamt = auswahl.count()
    seite = list(auswahl[offset : offset + limit])
    regelwerk = akten.Regelwerk.laden(tenant)
    pruefsummen = _pruefsummen(seite)
    _protokollieren(request, tenant, zugriff, abruf="Dokumente einer Akte", kennungen=(d.pk for d in seite))
    response["Cache-Control"] = "private, no-store"
    adresse = _adresse(request, "dokumente_der_akte", tenant, akte_id=akte.pk)
    return {
        "data": [_dokument(request, datei, akte, regelwerk, pruefsummen) for datei in seite],
        "gesamt": gesamt,
        "next": _weiter(request, adresse, offset=offset, limit=limit, gesamt=gesamt),
    }


@router.get(
    "/{tenant_slug}/dokumente/{dokument_id}/", response=AblageDokumentOut, url_name="dokument", summary="Dokument lesen"
)
def dokument_lesen(request: HttpRequest, response: HttpResponse, tenant_slug: str, dokument_id: UUID) -> dict[str, Any]:
    tenant, _, zugriff = _angemeldet(request)
    datei, akte = _hole_dokument(tenant, dokument_id)
    _protokollieren(request, tenant, zugriff, abruf="Dokument", kennungen=[datei.pk])
    response["Cache-Control"] = "private, no-store"
    return _dokument(request, datei, akte, akten.Regelwerk.laden(tenant), _pruefsummen([datei]))


@router.get(
    "/{tenant_slug}/dokumente/{dokument_id}/inhalt/",
    url_name="inhalt",
    summary="Inhalt eines Dokuments abholen",
    openapi_extra={
        "responses": {
            "200": {
                "description": "Inhalt der aktuellen Fassung, immer als Download",
                "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
            }
        }
    },
)
def inhalt_lesen(request: HttpRequest, tenant_slug: str, dokument_id: UUID) -> FileResponse:
    """Inhalt der aktuellen Fassung (``fassung``); der Dateiname steht in ``Content-Disposition``."""
    tenant, _, zugriff = _angemeldet(request)
    datei, _ = _hole_dokument(tenant, dokument_id)
    angaben: dict[str, Any] = {"fassung": datei.version}
    if file_service.is_non_public(datei):
        angaben["nichtoeffentlich"] = True
    _protokollieren(
        request, tenant, zugriff, abruf="Inhalt", kennungen=[datei.pk], instance=datei, action="download", **angaben
    )
    try:
        handle = datei.file.open("rb")
    except (OSError, ValueError):
        raise ProblemError(404, INHALT_FEHLT, kind="nicht-gefunden") from None
    antwort = file_service.file_response(handle, file_service.download_name(datei))
    antwort["Cache-Control"] = "private, no-store"
    return antwort


@router.get(
    "/{tenant_slug}/aenderungen/", response=AblageAenderungenOut, url_name="aenderungen", summary="Änderungen lesen"
)
def aenderungen_lesen(
    request: HttpRequest,
    response: HttpResponse,
    tenant_slug: str,
    after: Annotated[
        str | None, Query(description="Cursor aus einer früheren Antwort (cursor); ohne: ab dem ersten Eintrag")
    ] = None,
    limit: Annotated[
        int, Query(ge=1, le=aenderungen.MAX_LIMIT, description="Einträge je Seite")
    ] = aenderungen.DEFAULT_LIMIT,
) -> dict[str, Any]:
    """
    Welche Akte oder welches Dokument sich geändert hat oder gelöscht ist, in der Reihenfolge der Änderungen, ohne
    Inhalte. Ein Eintrag kann wiederkommen; maßgeblich ist der Stand beim Abruf des Objekts. Ein fremder oder zu alter
    Cursor ergibt 410.
    """
    tenant, _, zugriff = _angemeldet(request)
    limit = zugriff.page_size(limit)
    try:
        seite = aenderungen.lesen(tenant, after=(after or "").strip() or None, limit=limit)
    except BadRequestError as exc:
        raise ProblemError(400, exc.message, kind="ungueltige-anfrage") from None
    except CursorExpiredError:
        raise ProblemError(410, CURSOR_ABGELAUFEN, kind="cursor-abgelaufen") from None
    response["Cache-Control"] = "private, no-store"
    weiter = None
    if seite.weitere:
        weiter = f"{_adresse(request, 'aenderungen', tenant)}?after={seite.cursor}&limit={limit}"
    return {
        "data": [
            {
                "cursor": eintrag.cursor,
                "art": eintrag.art,
                "id": eintrag.objekt,
                "aktion": eintrag.aktion,
                "zeitpunkt": eintrag.zeitpunkt,
            }
            for eintrag in seite.eintraege
        ],
        "cursor": seite.cursor,
        "next": weiter,
    }


api.add_router("", router)
