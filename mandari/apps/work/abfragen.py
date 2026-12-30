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
  ``…/aufgaben/{id}/`` liefert eine davon mit Checkliste, allen Zuständigen und den Bezügen, die die Person sehen
  darf (#1927); Kommentare sind Ende-zu-Ende verschlüsselt und gehören nicht dazu.
- ``GET …/{organisation}/mitglieder/``: aktive Mitglieder mit Namen und Rollen (Recht „Mitgliederliste anzeigen“),
  damit eine Anwendung Zuständige und Vertretungen wählen kann; ohne E-Mail und weitere Angaben (#1927).
- ``GET …/{organisation}/antraege/`` und ``…/antraege/{id}/``: Anträge, Anfragen und weitere Dokumente, die die Person
  sehen darf (``Motion.visible_to``, Recht „Anträge anzeigen“), ohne den Ordner „Nichtöffentliche Vorgänge“, auch
  nicht für Vereidigte. Der Einzelabruf liefert den Inhalt (Editor-HTML, bereinigt wie im Editor).
- ``GET …/{organisation}/fraktionssitzungen/`` und ``…/fraktionssitzungen/{id}/``: Fraktionssitzungen, die die Person
  sehen darf (``sitzungsarten.sichtbar_fuer``, Recht „Öffentlichen Teil der Fraktionssitzung anzeigen“); der
  Einzelabruf mit der Tagesordnung, nur angenommene, öffentliche TOPs ohne Bezug zu einem nichtöffentlichen TOP des
  RIS. Nichtöffentliche TOPs fehlen ganz, auch als Platzhalter; Notizen, Protokoll und Beschlüsse gehören nicht dazu.
  Beide tragen die eigene Antwort auf die Einladung (``meine_antwort``, #1927).
- ``GET …/{organisation}/termine/`` und ``…/termine/{id}/``: eigene Termine der Organisation, die die Person sehen
  darf (``termine.sichtbare``, Recht „Öffentliche Sitzungen anzeigen“ wie der Kalender), mit ihrer Antwort auf die
  Einladung; die verknüpfte Fraktionssitzung nur, wenn sie die Person sehen darf.
- ``GET …/{organisation}/vorlagen/{id}/beratungsverlauf/``: der Weg einer Vorlage des Ratsinformationssystems mit
  Stand-Satz, Beratungen, neuen Fassungen und der Spur der Organisation (``ris.weg``, Recht „Sitzungen vorbereiten“ wie
  der Reiter „Beratungsverlauf“, #1855). Nichtöffentliche Beratungen stehen ohne Ergebnis und Position da,
  nichtöffentliche TOPs der Fraktion fehlen.

Inhalte, die die Organisation auf dem Server verschlüsselt (#1695), kommen entschlüsselt wie in der Oberfläche.
Ende-zu-Ende verschlüsselte Inhalte (#1697, Kommentare) gehören zu keiner Abfrage; der Server kann sie nicht lesen.
Gäste sehen über die Abfragen nichts außer ihren Organisationen (wie in der Oberfläche nur die Gastübersicht).

Anmeldung nur mit einem Access-Token des OpenID-Connect-Anbieters im Namen einer Person mit dem Scope ``work:lesen``;
eine Anwendung, die auch schreibt, fordert beide Scopes an (``work:schreiben`` öffnet nur die Befehle). Reihenfolge der Prüfungen und
Antworten wie bei den Befehlen (RFC 9457): ungültiges Token 401, Dienst-Token oder fehlender Scope 403, Grenze der
Anwendung 429, unbekannte Organisation 404, Anwendung einer anderen Organisation, keine aktive Mitgliedschaft oder
fehlendes Recht 403; ein Eintrag, den es nicht gibt oder den die Person nicht sehen darf, 404. Listen kommen in Seiten
(``limit``, ``offset``, höchstens die Grenze der Anwendung). Ein Token darf nie mehr als die Person. Jeder Aufruf
steht im Prüfprotokoll je Token.
"""

from __future__ import annotations

import copy
from datetime import date, datetime, time, timedelta
from typing import Annotated, Any, Final, Literal, cast
from uuid import UUID

from django.db.models import Exists, OuterRef, Q
from django.http import HttpRequest
from django.urls import reverse
from django.utils import timezone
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
#: Rechte der übrigen Abfragen, jeweils wie die Seiten der Oberfläche
RECHT_ANTRAEGE: Final = "motions.view"
RECHT_SITZUNGEN: Final = "faction.view_public"
RECHT_TERMINE: Final = "meetings.view"
RECHT_MITGLIEDER: Final = "members.view"
RECHT_VORBEREITUNG: Final = "meetings.prepare"
DEFAULT_LIMIT: Final = 50
MAX_LIMIT: Final = 200
#: Ab diesem ``offset`` gibt es keine Einträge mehr: PostgreSQL nimmt OFFSET als bigint, größere Zahlen gäben einen
#: Serverfehler. Eine Grenze in der Beschreibung wäre für die Aufgaben ein Bruch, daher eine leere Seite.
MAX_OFFSET: Final = 1_000_000_000
#: Datumsgrenzen der Termine: außerhalb ließe sich die Ortszeit nicht in UTC umrechnen (422 statt 500)
FRUEHESTENS: Final = date(1900, 1, 1)
SPAETESTENS: Final = date(2999, 12, 31)

#: Aufgaben, die zum Nichtöffentlichen gehören (auch für Vereidigte nie über die Schnittstelle). Ein TOP der
#: Fraktionssitzung mit Bezug zu einem nichtöffentlichen TOP des RIS zählt dazu, auch wenn die Fraktion ihn öffentlich
#: gestellt hat (wie bei der Tagesordnung, :func:`oeffentliche_tops`); Unterpunkte gibt es in Work nur eine Ebene tief.
NICHTOEFFENTLICH: Final = (
    Q(related_faction_agenda_item__visibility="internal")
    | Q(related_faction_agenda_item__parent__visibility="internal")
    | Q(related_faction_agenda_item__related_agenda_item__public=False)
    | Q(related_faction_agenda_item__parent__related_agenda_item__public=False)
    | Q(related_agenda_item__public=False)
    | Q(related_protocol_entry__agenda_item__visibility="internal")
    | Q(related_protocol_entry__agenda_item__parent__visibility="internal")
    | Q(related_protocol_entry__agenda_item__related_agenda_item__public=False)
    | Q(related_protocol_entry__agenda_item__parent__related_agenda_item__public=False)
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
NICHT_GEFUNDEN: Final = "Diesen Eintrag gibt es nicht, oder die Anmeldung darf ihn nicht sehen."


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


class WorkVerlaufPosition(Schema):
    code: str = Field(description="for, against, abstain, amended, defer, … wie in der Vorbereitung")
    text: str = Field(description="Position wie in der Oberfläche")
    endgueltig: bool
    begruendung: str
    ergebnis: str = Field(description="Ergebnis der Beratung, das die Organisation festgehalten hat")
    abweichend: bool = Field(description="Das Gremium hat anders entschieden, als die Organisation wollte")
    rede: str = Field(description="Wer in der Sitzung redet, leer ohne Festlegung")


class WorkVerlaufStation(Schema):
    art: str = Field(
        description="beratung, fraktion, fassung (neue Fassung, Ergänzung, Änderungsantrag), stammvorlage, "
        "folgevorlage, antwort, bericht (der Verwaltung) oder luecke (was fehlt oder als Nächstes kommt)"
    )
    titel: str = Field(description="Gremium, Fraktionssitzung oder Art der verbundenen Vorlage")
    datum: date | None
    voraussichtlich: bool = Field(description="Das Datum ist geschätzt, das RIS nennt noch keine Sitzung")
    zustand: str = Field(description="past, latest, upcoming, expected, cancelled, undated oder open")
    sonderweg: str = Field(description="vertagt, verwiesen, abgesetzt oder zurückgezogen, sonst leer")
    angaben: str = Field(description="Etwa „TOP 5.1, Entscheidung“")
    ergebnis: str = Field(description="Ergebnis im Ratsinformationssystem, bei der Fraktion ihr Beschluss")
    entscheidet: bool
    oeffentlich: bool
    hinweis: str
    position: WorkVerlaufPosition | None
    sitzung: UUID | None = Field(description="Sitzung im RIS-Bestand")
    tagesordnungspunkt: UUID | None
    vorlage: UUID | None = Field(description="Verbundene Vorlage im RIS-Bestand")


class WorkBeratungsverlauf(Schema):
    id: UUID
    titel: str
    nummer: str = Field(description="Vorlagen-Nr. im Ratsinformationssystem")
    art: str
    eingebracht_am: date | None
    eingebracht_von: str = Field(description="Antragstellende Fraktionen laut Ratsinformationssystem")
    stand: str = Field(description="Stand der Vorlage in einem Satz, derselbe wie in der Oberfläche")
    stationen: list[WorkVerlaufStation] = Field(description="In zeitlicher Reihenfolge, ohne Termin am Ende")
    web: str = Field(description="Vorgang in der Recherche von Work")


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
    antraege: str = Field(description="Adresse der Anträge und Anfragen dieser Organisation")
    fraktionssitzungen: str = Field(description="Adresse der Fraktionssitzungen dieser Organisation")
    termine: str = Field(description="Adresse der Termine dieser Organisation")
    mitglieder: str = Field(description="Adresse der Mitglieder dieser Organisation")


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


class WorkChecklistenpunkt(Schema):
    id: UUID
    titel: str
    erledigt: bool


class WorkZustaendige(Schema):
    mitgliedschaft: UUID = Field(description="Kennung der Mitgliedschaft wie in …/mitglieder/ und in den Befehlen")
    name: str


class WorkAufgabeMitDetails(WorkAufgabe):
    zustaendige: list[WorkZustaendige] = Field(description="Zuständige Person zuerst, dann die weiteren Zuständigen")
    checkliste: list[WorkChecklistenpunkt]
    antrag: UUID | None = Field(description="Bezogenes Dokument, nur wenn die Person es sehen darf")
    fraktionssitzung: UUID | None = Field(description="Bezogene Fraktionssitzung, nur wenn die Person sie sehen darf")
    erstellt_am: datetime
    web: str = Field(description="Aufgabenseite der Organisation in Work")


class WorkMitglied(Schema):
    mitgliedschaft: UUID = Field(description="Kennung der Mitgliedschaft (für assigned_to, deputy und ähnliche Felder)")
    name: str
    rollen: list[WorkRolle]
    ich: bool = Field(description="Die angemeldete Person selbst")


class WorkMitglieder(Schema):
    data: list[WorkMitglied]
    meta: WorkSeite


class WorkAntrag(Schema):
    id: UUID
    adresse: str = Field(description="Adresse dieses Dokuments in der Schnittstelle")
    titel: str
    art: str = Field(
        description="Dokumenttyp der Organisation, sonst Antrag, Anfrage, Stellungnahme oder Änderungsantrag"
    )
    status: str = Field(description="Status im Ablauf, z. B. draft, internal_review, approved, submitted, adopted")
    status_text: str = Field(description="Status wie in der Oberfläche")
    sichtbarkeit: str = Field(description="private, shared oder organization")
    zusammenfassung: str
    autor: str | None = Field(description="Name der Person, die das Dokument angelegt hat")
    federfuehrung: str | None = Field(description="Name der federführenden Person")
    meine: bool = Field(description="Die Person hat das Dokument angelegt")
    frist: date | None
    aenderungsantrag_zu: UUID | None = Field(
        description="Bezugsdokument eines Änderungsantrags, nur wenn die Person es sehen darf"
    )
    eingereicht_am: datetime | None
    erstellt_am: datetime
    geaendert_am: datetime


class WorkAntraege(Schema):
    data: list[WorkAntrag]
    meta: WorkSeite


class WorkAntragMitInhalt(WorkAntrag):
    inhalt: str = Field(description="Inhalt als HTML des Editors (bereinigt wie in der Oberfläche)")


class WorkUnterpunkt(Schema):
    id: UUID
    nummer: str
    titel: str
    beschreibung: str


class WorkTagesordnungspunkt(WorkUnterpunkt):
    unterpunkte: list[WorkUnterpunkt] = Field(description="Öffentliche Unterpunkte (TOP 1.1, 1.2 …)")


class WorkFraktionssitzung(Schema):
    id: UUID
    adresse: str = Field(description="Adresse dieser Sitzung mit Tagesordnung in der Schnittstelle")
    titel: str
    nummer: int | None = Field(description="Laufende Nummer der Sitzung")
    art: str = Field(description="Sitzungsart der Organisation")
    status: str = Field(description="draft, planned, invited, ongoing, completed oder cancelled")
    beginn: datetime
    ende: datetime | None
    ort: str
    online: bool
    abgesagt: bool
    absagegrund: str
    protokoll_genehmigt: bool
    meine_antwort: str | None = Field(
        description="Antwort der Person auf die Einladung (invited, confirmed, tentative, declined, nach der Sitzung "
        "auch present, absent oder excused), ohne Einladung leer"
    )


class WorkFraktionssitzungen(Schema):
    data: list[WorkFraktionssitzung]
    meta: WorkSeite


class WorkFraktionssitzungMitTagesordnung(WorkFraktionssitzung):
    beschreibung: str
    videolink: str = Field(description="Link zur Videokonferenz, sonst leer")
    tagesordnung: list[WorkTagesordnungspunkt] = Field(
        description="Angenommene, öffentliche TOPs; nichtöffentliche fehlen ganz"
    )


class WorkTermin(Schema):
    id: UUID
    adresse: str = Field(description="Adresse dieses Termins in der Schnittstelle")
    titel: str
    beginn: datetime
    ende: datetime | None = Field(description="Bei ganztägigen Terminen der Beginn des Folgetags")
    ganztaegig: bool
    ort: str
    videolink: str
    beschreibung: str
    sichtbarkeit: str = Field(description="organization, meeting_type oder private")
    fraktionssitzung: UUID | None = Field(description="Verknüpfte Fraktionssitzung, nur wenn die Person sie sehen darf")
    meine_antwort: str | None = Field(
        description="Antwort der Person auf die Einladung (offen, zugesagt, vielleicht, abgesagt), ohne Einladung leer"
    )


class WorkTermine(Schema):
    data: list[WorkTermin]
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
                "antraege": f"{basis}antraege/",
                "fraktionssitzungen": f"{basis}fraktionssitzungen/",
                "termine": f"{basis}termine/",
                "mitglieder": f"{basis}mitglieder/",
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
    zugriff = _zugriff(request)
    mitgliedschaft = _mitgliedschaft(zugriff, organisation, RECHT_AUFGABEN)
    sichtbar = _sichtbare_aufgaben(mitgliedschaft)
    if meine:
        sichtbar = sichtbar.filter(ist_meine=True)
    if not erledigte:
        sichtbar = sichtbar.filter(is_completed=False)
    limit = zugriff.page_size(limit)
    total = sichtbar.count()
    zeilen = ausschnitt(
        sichtbar.select_related("assigned_to__user").order_by("is_completed", "due_date", "-updated_at"), offset, limit
    )
    return {
        "data": [_aufgabe(aufgabe, bool(aufgabe.ist_meine)) for aufgabe in zeilen],
        "meta": {"total": total, "limit": limit, "offset": offset},
    }


def _sichtbare_aufgaben(mitgliedschaft: Any) -> Any:
    """Aufgaben, die die Person sehen darf, ohne Nichtöffentliches, mit ``ist_meine`` (eigen, zuständig, geteilt)."""
    from apps.work.tasks import selectors

    org = mitgliedschaft.organization
    # Nichtöffentliches gehört nie zu work:lesen, auch nicht für Vereidigte
    sichtbar = selectors.visible_tasks(org, mitgliedschaft).exclude(NICHTOEFFENTLICH)
    eigene = selectors.own_tasks(mitgliedschaft, base=sichtbar.model.objects.filter(organization=org))
    return sichtbar.annotate(ist_meine=Exists(eigene.filter(pk=OuterRef("pk"))))


@router.get(
    "/{organisation}/aufgaben/{aufgabe}/",
    response=WorkAufgabeMitDetails,
    url_name="aufgabe",
    summary="Eine Aufgabe mit Checkliste und Zuständigen",
)
def aufgabe(request: HttpRequest, organisation: str, aufgabe: UUID) -> dict[str, Any]:
    zugriff = _zugriff(request)
    mitgliedschaft = _mitgliedschaft(zugriff, organisation, RECHT_AUFGABEN)
    eintrag = _sichtbare_aufgaben(mitgliedschaft).select_related("assigned_to__user").filter(pk=aufgabe).first()
    if eintrag is None:
        raise _nicht_gefunden()
    org = mitgliedschaft.organization
    zustaendige = [eintrag.assigned_to] if eintrag.assigned_to_id else []
    # Namen sind verschlüsselt (#1695): nach dem Klartext sortieren, nicht in der Datenbank
    weitere = sorted(eintrag.weitere_zustaendige.select_related("user"), key=_nach_namen)
    zustaendige += [person for person in weitere if person.pk != eintrag.assigned_to_id]
    antrag = None
    if (
        eintrag.related_motion_id
        and mitgliedschaft.has_permission(RECHT_ANTRAEGE)
        and _sichtbare_antraege(mitgliedschaft).filter(pk=eintrag.related_motion_id).exists()
    ):
        antrag = eintrag.related_motion_id
    sitzung = None
    if (
        eintrag.related_faction_meeting_id
        and mitgliedschaft.has_permission(RECHT_SITZUNGEN)
        and _sichtbare_sitzungen(mitgliedschaft).filter(pk=eintrag.related_faction_meeting_id).exists()
    ):
        sitzung = eintrag.related_faction_meeting_id
    return {
        **_aufgabe(eintrag, bool(eintrag.ist_meine)),
        "zustaendige": [
            {"mitgliedschaft": person.pk, "name": person.user.get_display_name()} for person in zustaendige
        ],
        "checkliste": [
            {"id": punkt.pk, "titel": punkt.title, "erledigt": punkt.is_completed}
            for punkt in eintrag.checklist_items.order_by("position", "created_at")
        ],
        "antrag": antrag,
        "fraktionssitzung": sitzung,
        "erstellt_am": _ortszeit(eintrag.created_at),
        "web": request.build_absolute_uri(reverse("work:tasks", kwargs={"org_slug": org.slug})),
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
        "erledigt_am": _ortszeit(aufgabe.completed_at),
        "faellig_am": aufgabe.due_date,
        "sichtbarkeit": aufgabe.visibility,
        "zustaendig": zustaendig,
        "meine": meine,
        "geaendert_am": _ortszeit(aufgabe.updated_at),
    }


def _ortszeit(wert: datetime | None) -> datetime | None:
    """Zeitpunkt in der Zeitzone der Installation, wie die Oberfläche ihn zeigt (sonst käme UTC mit „Z“ heraus)."""
    return timezone.localtime(wert) if wert is not None else None


def ausschnitt(zeilen: Any, offset: int, limit: int) -> list[Any]:
    """Die Einträge ab ``offset``; jenseits von ``MAX_OFFSET`` keine (ohne Abfrage, die PostgreSQL ablehnen würde)."""
    return [] if offset > MAX_OFFSET else list(zeilen[offset : offset + limit])


def _seite(zugriff: oidc_access.OAuthAccess, zeilen: Any, limit: int, offset: int) -> tuple[list[Any], dict[str, int]]:
    """Eine Seite aus ``zeilen`` (sortierte Abfrage) mit ``meta`` wie bei den Aufgaben; höchstens die Grenze der Anwendung."""
    limit = zugriff.page_size(limit)
    total = zeilen.count()
    return ausschnitt(zeilen, offset, limit), {"total": total, "limit": limit, "offset": offset}


def _adresse(request: HttpRequest, organisation: Any, *teile: Any) -> str:
    pfad = "/".join(str(teil) for teil in teile)
    return request.build_absolute_uri(f"/api/mandari/v1/work/{organisation.slug}/{pfad}/")


def _nicht_gefunden() -> ProblemError:
    return ProblemError(404, NICHT_GEFUNDEN, kind="nicht-gefunden")


# --- Anträge und Anfragen ------------------------------------------------------------------------------------------


def _sichtbare_antraege(mitgliedschaft: Any) -> Any:
    """Dokumente, die die Person sehen darf, ohne „Nichtöffentliche Vorgänge“ (auch nicht für Vereidigte)."""
    from apps.work.motions.models import Motion, sworn_in_only_q

    # visible_to ist (noch) nicht typisiert; cast hält dieses Modul außerhalb der mypy-Allowlist
    return cast(Any, Motion).visible_to(mitgliedschaft).exclude(sworn_in_only_q())


def _antrag(request: HttpRequest, motion: Any, mitgliedschaft: Any, sichtbare_bezuege: set[Any]) -> dict[str, Any]:
    art = motion.document_type.name if motion.document_type_id else motion.get_motion_type_display()
    return {
        "id": motion.pk,
        "adresse": _adresse(request, mitgliedschaft.organization, "antraege", motion.pk),
        "titel": motion.title,
        "art": str(art or ""),
        "status": motion.status,
        "status_text": str(motion.get_status_display()),
        "sichtbarkeit": motion.visibility,
        "zusammenfassung": motion.summary or "",
        "autor": motion.author.user.get_display_name() if motion.author_id else None,
        "federfuehrung": motion.responsible.user.get_display_name() if motion.responsible_id else None,
        "meine": motion.author_id == mitgliedschaft.pk,
        "frist": motion.due_date,
        "aenderungsantrag_zu": motion.parent_motion_id if motion.parent_motion_id in sichtbare_bezuege else None,
        "eingereicht_am": _ortszeit(motion.submitted_at),
        "erstellt_am": _ortszeit(motion.created_at),
        "geaendert_am": _ortszeit(motion.updated_at),
    }


def _sichtbare_bezuege(sichtbar: Any, dokumente: list[Any]) -> set[Any]:
    """Bezugsdokumente der Änderungsanträge, die die Person sehen darf (sonst bleibt der Verweis leer)."""
    bezuege = {dokument.parent_motion_id for dokument in dokumente if dokument.parent_motion_id}
    if not bezuege:
        return set()
    return set(sichtbar.filter(pk__in=bezuege).values_list("pk", flat=True))


_ANTRAG_FELDER: Final = ("author__user", "responsible__user", "document_type")


@router.get(
    "/{organisation}/antraege/",
    response=WorkAntraege,
    url_name="antraege",
    summary="Anträge und Anfragen einer Organisation",
)
def antraege(
    request: HttpRequest,
    organisation: str,
    status: Annotated[str | None, Query(description="Nur Dokumente mit diesem Status")] = None,
    meine: Annotated[bool, Query(description="Nur Dokumente, die die Person angelegt hat")] = False,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    zugriff = _zugriff(request)
    mitgliedschaft = _mitgliedschaft(zugriff, organisation, RECHT_ANTRAEGE)
    sichtbar = _sichtbare_antraege(mitgliedschaft)
    auswahl = sichtbar
    if status:
        auswahl = auswahl.filter(status=status)
    if meine:
        auswahl = auswahl.filter(author=mitgliedschaft)
    # Nicht nach Titel: Er ist verschlüsselt (#1695), die Datenbank sortierte nach Geheimtext
    zeilen, meta = _seite(zugriff, auswahl.select_related(*_ANTRAG_FELDER).order_by("-updated_at", "pk"), limit, offset)
    bezuege = _sichtbare_bezuege(sichtbar, zeilen)
    return {"data": [_antrag(request, motion, mitgliedschaft, bezuege) for motion in zeilen], "meta": meta}


@router.get(
    "/{organisation}/antraege/{antrag}/",
    response=WorkAntragMitInhalt,
    url_name="antrag",
    summary="Ein Antrag oder eine Anfrage mit Inhalt",
)
def antrag(request: HttpRequest, organisation: str, antrag: UUID) -> dict[str, Any]:
    from apps.work.sanitize import sanitize_editor_html

    zugriff = _zugriff(request)
    mitgliedschaft = _mitgliedschaft(zugriff, organisation, RECHT_ANTRAEGE)
    sichtbar = _sichtbare_antraege(mitgliedschaft)
    motion = sichtbar.select_related(*_ANTRAG_FELDER).filter(pk=antrag).first()
    if motion is None:
        raise _nicht_gefunden()
    eintrag = _antrag(request, motion, mitgliedschaft, _sichtbare_bezuege(sichtbar, [motion]))
    eintrag["inhalt"] = sanitize_editor_html(motion.get_content_decrypted() or "")
    return eintrag


# --- Fraktionssitzungen --------------------------------------------------------------------------------------------


def _sichtbare_sitzungen(mitgliedschaft: Any) -> Any:
    from apps.work.faction.models import FactionMeeting
    from apps.work.faction.sitzungsarten import sichtbar_fuer

    alle = FactionMeeting.objects.filter(organization=mitgliedschaft.organization)
    return sichtbar_fuer(mitgliedschaft, alle).select_related("meeting_type")


def _sitzungsantworten(mitgliedschaft: Any, sitzungen: list[Any]) -> dict[Any, str]:
    """Eigene Antwort auf die Einladung je Sitzung, für eine ganze Seite in einer Abfrage."""
    from apps.work.faction.models import FactionAttendance

    zeilen = FactionAttendance.objects.filter(membership=mitgliedschaft, meeting__in=[s.pk for s in sitzungen])
    return dict(zeilen.values_list("meeting_id", "status"))


def _sitzung(request: HttpRequest, sitzung: Any, organisation: Any, antworten: dict[Any, str]) -> dict[str, Any]:
    return {
        "id": sitzung.pk,
        "adresse": _adresse(request, organisation, "fraktionssitzungen", sitzung.pk),
        "titel": sitzung.title,
        "nummer": sitzung.meeting_number or None,
        "art": str(sitzung.meeting_type.name) if sitzung.meeting_type_id else "",
        "status": sitzung.status,
        "beginn": _ortszeit(sitzung.start),
        "ende": _ortszeit(sitzung.end),
        "ort": sitzung.location or "",
        "online": sitzung.is_virtual,
        "abgesagt": sitzung.status == "cancelled",
        "absagegrund": sitzung.cancellation_reason or "",
        "protokoll_genehmigt": sitzung.protocol_approved,
        "meine_antwort": antworten.get(sitzung.pk),
    }


def oeffentliche_tops(sitzung: Any) -> list[tuple[Any, list[Any]]]:
    """
    Tagesordnung für ``work:lesen``: angenommene, öffentliche TOPs mit ihren öffentlichen Unterpunkten in der
    Reihenfolge der Sitzung. Nichtöffentliche TOPs (und ihre Unterpunkte) fehlen ganz, ebenso TOPs mit Bezug zu einem
    nichtöffentlichen TOP des RIS, auch wenn die Fraktion sie öffentlich gestellt hat.
    """
    from apps.work.faction.models import FactionAgendaItem

    def oeffentlich(qs: Any) -> Any:
        return qs.filter(visibility="public", proposal_status="active").exclude(related_agenda_item__public=False)

    tops = list(oeffentlich(sitzung.agenda_items.filter(parent__isnull=True)).order_by("order", "number"))
    kinder: dict[Any, list[Any]] = {}
    # Die Beschreibung entschlüsselt über meeting.organization; vorladen statt zwei Abfragen je Unterpunkt
    unterpunkte = FactionAgendaItem.objects.filter(parent__in=tops).select_related("meeting__organization")
    for kind in oeffentlich(unterpunkte).order_by("order", "number"):
        kinder.setdefault(kind.parent_id, []).append(kind)
    return [(top, kinder.get(top.pk, [])) for top in tops]


def _top(top: Any) -> dict[str, Any]:
    return {
        "id": top.pk,
        "nummer": top.number,
        "titel": top.title,
        "beschreibung": cast(Any, top).get_description_decrypted() or "",
    }


@router.get(
    "/{organisation}/fraktionssitzungen/",
    response=WorkFraktionssitzungen,
    url_name="fraktionssitzungen",
    summary="Fraktionssitzungen einer Organisation",
)
def fraktionssitzungen(
    request: HttpRequest,
    organisation: str,
    zeitraum: Annotated[
        Literal["kommende", "vergangene", "alle"],
        Query(
            description="kommende (ab heute, aufsteigend), vergangene (vor heute, absteigend) oder alle (absteigend)"
        ),
    ] = "kommende",
    status: Annotated[str | None, Query(description="Nur Sitzungen mit diesem Status")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    zugriff = _zugriff(request)
    mitgliedschaft = _mitgliedschaft(zugriff, organisation, RECHT_SITZUNGEN)
    auswahl = _sichtbare_sitzungen(mitgliedschaft)
    if status:
        auswahl = auswahl.filter(status=status)
    # Wie die Liste der Oberfläche: Eine Sitzung ist ab Mitternacht vergangen, nicht ab ihrem Beginn
    heute = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    if zeitraum == "kommende":
        auswahl = auswahl.filter(start__gte=heute).order_by("start", "pk")
    elif zeitraum == "vergangene":
        auswahl = auswahl.filter(start__lt=heute).order_by("-start", "pk")
    else:
        auswahl = auswahl.order_by("-start", "pk")
    zeilen, meta = _seite(zugriff, auswahl, limit, offset)
    antworten = _sitzungsantworten(mitgliedschaft, zeilen)
    return {
        "data": [_sitzung(request, sitzung, mitgliedschaft.organization, antworten) for sitzung in zeilen],
        "meta": meta,
    }


@router.get(
    "/{organisation}/fraktionssitzungen/{sitzung}/",
    response=WorkFraktionssitzungMitTagesordnung,
    url_name="fraktionssitzung",
    summary="Eine Fraktionssitzung mit Tagesordnung",
)
def fraktionssitzung(request: HttpRequest, organisation: str, sitzung: UUID) -> dict[str, Any]:
    zugriff = _zugriff(request)
    mitgliedschaft = _mitgliedschaft(zugriff, organisation, RECHT_SITZUNGEN)
    eintrag = _sichtbare_sitzungen(mitgliedschaft).filter(pk=sitzung).first()
    if eintrag is None:
        raise _nicht_gefunden()
    daten = _sitzung(request, eintrag, mitgliedschaft.organization, _sitzungsantworten(mitgliedschaft, [eintrag]))
    daten["beschreibung"] = eintrag.description or ""
    daten["videolink"] = eintrag.video_link or ""
    daten["tagesordnung"] = [
        {**_top(top), "unterpunkte": [_top(kind) for kind in kinder]} for top, kinder in oeffentliche_tops(eintrag)
    ]
    return daten


# --- Mitglieder ----------------------------------------------------------------------------------------------------


def _nach_namen(mitgliedschaft: Any) -> tuple[str, str]:
    return (mitgliedschaft.user.get_display_name().casefold(), str(mitgliedschaft.pk))


@router.get(
    "/{organisation}/mitglieder/",
    response=WorkMitglieder,
    url_name="mitglieder",
    summary="Mitglieder einer Organisation",
)
def mitglieder(
    request: HttpRequest,
    organisation: str,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    from apps.tenants.models import Membership

    zugriff = _zugriff(request)
    mitgliedschaft = _mitgliedschaft(zugriff, organisation, RECHT_MITGLIEDER)
    # Wie die Mitgliederliste: aktive Mitglieder ohne Gäste, nach Namen. Die Namen sind verschlüsselt (#1695), daher
    # sortiert Python nach dem Klartext; eine Fraktion hat wenige hundert Mitglieder, nicht Tausende.
    auswahl = sorted(
        Membership.objects.filter(
            organization=mitgliedschaft.organization, is_active=True, user__is_active=True, is_guest=False
        )
        .select_related("user")
        .prefetch_related("roles"),
        key=_nach_namen,
    )
    limit = zugriff.page_size(limit)
    zeilen = ausschnitt(auswahl, offset, limit)
    meta = {"total": len(auswahl), "limit": limit, "offset": offset}
    return {
        "data": [
            {
                "mitgliedschaft": person.pk,
                "name": person.user.get_display_name(),
                "rollen": [{"name": rolle.name} for rolle in person.roles.all()],
                "ich": person.pk == mitgliedschaft.pk,
            }
            for person in zeilen
        ],
        "meta": meta,
    }


# --- Termine -------------------------------------------------------------------------------------------------------


def _sitzungen_der_seite(mitgliedschaft: Any, termine: list[Any]) -> set[Any]:
    """
    Kennungen der verknüpften Sitzungen, die die Person sehen darf, für eine ganze Seite in einer Abfrage: dieselbe
    Regel wie ``termine.sitzung_fuer`` (Recht „Öffentlichen Teil der Fraktionssitzung anzeigen“ und
    ``sitzungsarten.sichtbar_fuer``), ohne Abfragen je Termin bei Arten „nur Teilnehmende“.
    """
    kennungen = {termin.faction_meeting_id for termin in termine if termin.faction_meeting_id}
    if not kennungen or not mitgliedschaft.has_permission(RECHT_SITZUNGEN):
        return set()
    return set(_sichtbare_sitzungen(mitgliedschaft).filter(pk__in=kennungen).values_list("pk", flat=True))


def _termin(
    request: HttpRequest,
    termin: Any,
    mitgliedschaft: Any,
    antworten: dict[Any, str],
    sitzungen: set[Any] | None = None,
) -> dict[str, Any]:
    from apps.work.termine import termine as termin_logik

    if sitzungen is None:
        sitzung_id = getattr(termin_logik.sitzung_fuer(termin, mitgliedschaft), "pk", None)
    else:
        sitzung_id = termin.faction_meeting_id if termin.faction_meeting_id in sitzungen else None
    return {
        "id": termin.pk,
        "adresse": _adresse(request, mitgliedschaft.organization, "termine", termin.pk),
        "titel": termin.title,
        "beginn": _ortszeit(termin.start),
        "ende": _ortszeit(termin.end),
        "ganztaegig": termin.all_day,
        "ort": termin.location or "",
        "videolink": termin.video_url or "",
        "beschreibung": cast(Any, termin).get_description_decrypted() or "",
        "sichtbarkeit": termin.visibility,
        "fraktionssitzung": sitzung_id,
        "meine_antwort": antworten.get(termin.pk),
    }


def _antworten(mitgliedschaft: Any, termine: list[Any]) -> dict[Any, str]:
    from apps.work.termine.models import TerminTeilnahme

    zeilen = TerminTeilnahme.objects.filter(membership=mitgliedschaft, termin__in=[termin.pk for termin in termine])
    return dict(zeilen.values_list("termin_id", "status"))


@router.get("/{organisation}/termine/", response=WorkTermine, url_name="termine", summary="Termine einer Organisation")
def termine(
    request: HttpRequest,
    organisation: str,
    von: Annotated[
        date | None,
        Query(
            ge=FRUEHESTENS,
            le=SPAETESTENS,
            description="Termine, die an diesem Tag oder später enden (ohne Angabe: heute)",
        ),
    ] = None,
    bis: Annotated[
        date | None,
        Query(ge=FRUEHESTENS, le=SPAETESTENS, description="Termine, die spätestens an diesem Tag beginnen"),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    from apps.work.termine import termine as termin_logik

    zugriff = _zugriff(request)
    mitgliedschaft = _mitgliedschaft(zugriff, organisation, RECHT_TERMINE)
    beginn = timezone.make_aware(datetime.combine(von or timezone.localdate(), time.min))
    auswahl = termin_logik.sichtbare(mitgliedschaft).filter(Q(start__gte=beginn) | Q(end__gt=beginn))
    if bis is not None:
        # bis einschließlich: vor Mitternacht des Folgetags
        auswahl = auswahl.filter(start__lt=timezone.make_aware(datetime.combine(bis + timedelta(days=1), time.min)))
    # Organisation für die Entschlüsselung der Beschreibung vorladen, Sitzungen für die Seite gesammelt prüfen
    auswahl = auswahl.select_related("organization").order_by("start", "pk")
    zeilen, meta = _seite(zugriff, auswahl, limit, offset)
    antworten = _antworten(mitgliedschaft, zeilen)
    sitzungen = _sitzungen_der_seite(mitgliedschaft, zeilen)
    return {
        "data": [_termin(request, termin, mitgliedschaft, antworten, sitzungen) for termin in zeilen],
        "meta": meta,
    }


@router.get("/{organisation}/termine/{termin}/", response=WorkTermin, url_name="termin", summary="Ein Termin")
def termin(request: HttpRequest, organisation: str, termin: UUID) -> dict[str, Any]:
    from apps.work.termine import termine as termin_logik

    zugriff = _zugriff(request)
    mitgliedschaft = _mitgliedschaft(zugriff, organisation, RECHT_TERMINE)
    eintrag = termin_logik.finden(mitgliedschaft, termin)
    if eintrag is None:
        raise _nicht_gefunden()
    return _termin(request, eintrag, mitgliedschaft, _antworten(mitgliedschaft, [eintrag]))


api.add_router("", router)


# ---------------------------------------------------------------------------
# Beschreibung in der gemeinsamen Schnittstelle
# ---------------------------------------------------------------------------


# --- Beratungsverlauf einer Vorlage --------------------------------------------------------------------------------


def _station(station: Any) -> dict[str, Any]:
    position = station.position
    wann = _ortszeit(station.wann) if isinstance(station.wann, datetime) else station.wann
    return {
        "art": station.art,
        "titel": station.titel,
        "datum": wann.date() if isinstance(wann, datetime) else wann,
        "voraussichtlich": station.voraussichtlich,
        "zustand": station.zustand,
        "sonderweg": station.sonderweg,
        "angaben": station.detail,
        "ergebnis": station.beratung.beschluss if station.beratung is not None else station.ergebnis,
        "entscheidet": station.entscheidet,
        "oeffentlich": station.oeffentlich,
        "hinweis": station.hinweis,
        "position": {
            "code": position.code,
            "text": position.label,
            "endgueltig": position.endgueltig,
            "begruendung": position.begruendung,
            "ergebnis": position.ergebnis,
            "abweichend": position.abweichend,
            "rede": position.rede,
        }
        if position is not None
        else None,
        "sitzung": station.sitzung_id,
        "tagesordnungspunkt": station.punkt_id,
        "vorlage": station.vorlage_id,
    }


@router.get(
    "/{organisation}/vorlagen/{vorlage}/beratungsverlauf/",
    response=WorkBeratungsverlauf,
    url_name="beratungsverlauf",
    summary="Beratungsverlauf einer Vorlage",
)
def beratungsverlauf(request: HttpRequest, organisation: str, vorlage: UUID) -> dict[str, Any]:
    from .meetings.selectors import organization_bodies
    from .ris.selectors import paper_in_bodies
    from .ris.weg import weg_der_vorlage

    zugriff = _zugriff(request)
    mitgliedschaft = _mitgliedschaft(zugriff, organisation, RECHT_VORBEREITUNG)
    bodies = organization_bodies(mitgliedschaft.organization)
    paper = paper_in_bodies(bodies, vorlage) if bodies is not None else None
    if paper is None:
        raise _nicht_gefunden()
    weg = weg_der_vorlage(mitgliedschaft.organization, paper, membership=mitgliedschaft, nur_oeffentlich=True)
    return {
        "id": paper.pk,
        "titel": paper.name or "Ohne Titel",
        "nummer": paper.reference or "",
        "art": paper.paper_type or "",
        "eingebracht_am": paper.date,
        "eingebracht_von": weg.eingebracht.von if weg.eingebracht is not None else "",
        "stand": weg.stand,
        "stationen": [_station(station) for station in weg.stationen],
        "web": request.build_absolute_uri(
            reverse(
                "work:ris_paper_detail", kwargs={"org_slug": mitgliedschaft.organization.slug, "paper_id": paper.pk}
            )
        ),
    }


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
        "Abfragen von Work im Namen einer Person: ihre Organisationen mit Rollen und Rechten, Aufgaben, Anträge und "
        "Anfragen, Fraktionssitzungen mit Tagesordnung, Termine und der Beratungsverlauf von Vorlagen, soweit sie sie "
        "sehen darf; nie Nichtöffentliches. "
        f"Scope {catalog.WORK_LESEN}; geschrieben wird über die Befehle von Work ({catalog.WORK_SCHREIBEN})."
    ),
    entry="/api/mandari/v1/work/",
    openapi=beschreibung,
    order=45,
)
