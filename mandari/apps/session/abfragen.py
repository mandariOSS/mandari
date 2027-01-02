# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abfragen, die Session als Eigentümer beantwortet (``hub.abfragen``, Issue #1590).

mandari Work liest Daten des Sitzungsdienstes nur über diese Abfragen und schreibt über die Befehle von Session; es
importiert weder Modelle noch Dienste von Session (Vertrag „Fachmodule kennen sich nicht“). Ergebnisse sind JSON-Werte
wie über die Schnittstelle, Zeitpunkte in ISO 8601.

**Verbindung einer Fraktion** – ein Auslöser ist nicht nötig: Den Hash kennt nur, wer das Token hatte, und die
Antwort nennt nichts, was über das Token und den Namen der Verwaltung hinausgeht.

- ``session.api_token.status``: Stand des Einreichungs-Tokens mit dem Hash ``token_hash`` beim Mandanten (so speichert
  Work seine Verbindung zur Verwaltung): Name des Mandanten und ob er aktiv ist, dazu ``token`` mit gültig, darf
  einreichen und Präfix, oder ``null``, wenn es das Token beim Mandanten nicht (mehr) gibt. Ein unbekannter Mandant
  ergibt 404.
- ``session.api_token.lookup``: dasselbe für einen Hash in allen Mandanten, ohne Mandant (Work verbindet eine
  Organisation mit dem Token, das die Verwaltung ausgestellt hat). Ein unbekanntes Token ergibt 404.

**Ladungen im Portal** (Issue #225): Auslöser ist die angemeldete Person (``user:<id>``). Ihre Person im Sitzungsdienst
ermittelt ``portal_link_service.person_for_user_in_tenant`` mit denselben Bedingungen wie für die Befehle
``attendance.respond`` und ``invitation.acknowledge``: Konto aktiv mit bestätigter Adresse, Mitglied (kein Gast, mit
„Sitzungen ansehen“) einer Organisation, die aktiv und mit gültigem Token mit dem Mandanten verbunden ist, und genau eine
aktive Person des Mandanten mit dieser Adresse.

- ``session.invitation.portal_list``: anstehende Ladungen der Person (Sitzungen ab heute), älteste zuerst: je Sitzung
  die Versände mit Empfangsstand, die eigene Rückmeldung, eine Vertretungsanfrage und ob die Sitzung noch Rückmeldungen
  annimmt. Ohne Zuordnung ``person: null`` und keine Ladungen.
- ``session.invitation.portal_recipient``: ein Versand an die Person (``recipient``) mit Sitzung und Person, wie sie
  die Befehle brauchen, und ob die Sitzung noch Rückmeldungen annimmt. Ohne Zuordnung 403, ein fremder oder
  unbekannter Versand 404.
- ``session.invitation.portal_agenda``: die Tagesordnung dieses Versands als PDF aus dem heutigen Stand. Den
  nichtöffentlichen Teil gibt es nur, solange die Person zum Empfängerkreis der vollständigen Ladung gehört (dieselbe
  Regel wie beim Versand); eine Nachladung enthält nur die Nachtrags-TOPs.
- ``session.person.names``: Namen von Personen des Mandanten in der Reihenfolge der Kennungen (``ids``), etwa der
  benachrichtigten Stellvertretungen aus der Quittung von ``attendance.respond``; nur für eine zugeordnete Person.

**Eigene Mandate** (Issue #152):

- ``session.mandate.own``: Verwaltungen, bei denen das Konto des Auslösers mit einer Person verknüpft ist
  (``SessionPerson.account``), je mit Name und Adresse der Seite „Meine Entschädigung“, dazu die Einstiegsseite. Nennt
  nichts über die Person und keine Beträge; ohne Mandat eine leere Liste.

**Fraktionssitzungen melden** (Issue #152):

- ``session.faction_meeting.report_state``: Stand einer Fraktionssitzung (``meeting``) der Organisation
  (``organization``) für den Vorstand: ob die Verwaltung Meldungen annimmt, welche der bestätigten Anwesenden sie als
  Person führt, mögliche Fraktionen und die Meldung mit ihrem Stand, bei einer Ablehnung mit Begründung. Voraussetzungen
  wie beim Befehl ``session.faction_meeting.submit``: Die Rechte prüft Work, die Verbindung prüft Session.

**Einreichung und Rückmeldung** (Issues #316, #540, #584): Work fragt für eine seiner Organisationen
(``organization``) und nur nach dem, was diese Organisation selbst eingereicht hat; die Rückmeldung ist für sie bestimmt
und enthält nur, was sie auch öffentlich sehen dürfte (``application_feedback``). Ob die angemeldete Person die
Organisation vertreten darf, prüft Work vor der Abfrage mit seinen Rechten.

- ``session.application.feedback``: Rückmeldestand des Antrags ``application`` in der Form der Session-API v1
  (``Feedback.as_dict``). Unbekannt oder von einer anderen Organisation eingereicht: 404 (verrät nicht, ob es den
  Antrag gibt).
- ``session.application.answer_document``: das Dokument, mit dem die Verwaltung den Antrag ``application`` beantwortet
  hat (Issue #1769). Ohne Antwort oder ohne Dokument 404; Inhalt nicht mehr gespeichert: 410. Der Abruf steht im
  Prüfprotokoll des Mandanten.
- ``session.application.paper_references``: veröffentlichte Drucksachennummer der ersten Vorlage je Antrag
  (``applications``, höchstens 200) für Listen; leer, solange die Vorlage nicht veröffentlicht ist.
- ``session.application.submission``: der Antrag ``application``, den der Auslöser für die Organisation beim Mandanten
  eingereicht hat (Eingangsnummer, Verwaltung, auf Wunsch Zahl der Anhänge); sonst 404.
- ``session.application.submitted_list``: die letzten 20 Einreichungen der Organisation in dieser Installation.
- ``session.application.target_organizations``: Gremien des Mandanten, an die sich ein Antrag richten kann.
- ``session.application.attachment_check``: warum Dateien (``files``: Name und Größe) nicht als Anhang angenommen
  würden, je Datei ``null`` oder der Grund; dieselbe Regel wie beim Einreichen.

**Beschlusskontrolle in Work** (Issue #538): Mit ``RIS_DECISION_TRACKING=bestand`` liest Work die öffentlichen
Beschlüsse aus dem RIS-Bestand. Für die Kommunen einer Organisation (``organization``), die mit einer aktiven Verwaltung
verknüpft sind, kommen hierüber Zuständigkeit, interner Erledigungsvermerk und der Umsetzungsstand auch ohne
Veröffentlichung dazu; Vertrag und Schema in ``hub/contracts/beschlussstand.py``. Ob die angemeldete Person die
Beschlüsse der Organisation sehen darf (``ris.view``), prüft Work vor der Abfrage. Es gilt dieselbe Auswahl wie bisher
in Work: öffentliche, entschiedene, nicht abgesetzte TOPs öffentlicher Sitzungen, nie Nichtöffentliches. Eine
unbekannte Organisation ergibt 404.

- ``session.implementation.states``: Kommunen mit verknüpfter Verwaltung, Stand und Frist je Beschluss (Filter und
  Zahlen der Liste) und mit ``query`` die Beschlüsse, deren Zuständigkeit den Text enthält.
- ``session.implementation.details``: Stand, Frist, Vermerk, Zuständigkeit und Zeitpunkt der letzten Änderung für
  höchstens 200 Beschlüsse (``items``); fremde und unbekannte fehlen im Ergebnis.

**Finanzverfahren** (Issue #593): Nur der Ausgangsadapter der Drehscheibe fragt, als
``system:adapter.finanzverfahren.sap_s4``; jeder andere Auslöser erhält 403.

- ``session.payment_order.export``: Inhalt des Zahlungsauftrags ``payment_order`` zum Buchen
  (``zahlungsauftrag_service.inhalt``: Referenz, Kreditornummer, Zeitraum, Beträge je Postenart und Steuerart; keine
  Namen, keine Bankdaten). Unbekannt: 404; Profil gerade nicht lesbar: 503.
- ``session.payment_order.open``: noch nicht abgeschlossene Aufträge für den Abgleich, mit Stand (``angeordnet``:
  Rückmeldung der Buchung fehlt noch; ``uebergeben``: gebucht, noch nicht ausgezahlt) und Belegnummer. Seitenweise
  nach Kennung: höchstens ``limit`` (Vorgabe 200), die nächste Seite mit ``after`` = ``next`` der vorigen; ``next``
  fehlt auf der letzten Seite.

**Übergabe an das DMS** (Issue #154): Nur die Ausgangsadapter der Ablage fragen, als ``system:adapter.dms.cmis``,
``system:adapter.dms.xdomea`` oder ``system:adapter.dms.datei``; jeder andere Auslöser erhält 403.

- ``session.record_transfer.export``: die Übergabe ``transfer`` mit Stand, Zielsystem, Akte (Titel, Aktenzeichen,
  Aufbewahrung, Aussonderung, Kennung im DMS) und Dokumenten (Name, Typ, Größe, SHA-256, Fassung, Dokumentart,
  Vertraulichkeit; ``uebergabe.angaben``), keine Inhalte. Unbekannt: 404.
- ``session.record_transfer.file``: Inhalt des Dokuments ``file`` dieser Übergabe in der übergebenen Fassung. Gehört
  es nicht zur Übergabe: 404; Inhalt nicht mehr gespeichert oder inzwischen eine andere Fassung: 410.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Final

from django.db.models import F
from django.urls import reverse

from apps.common.feldverschluesselung import treffer_im_speicher
from hub.abfragen import Abfrage, Datei, abfrage_handler
from hub.commands import CommandError
from hub.commands.fachfunktion import person_aus
from hub.contracts import beschlussstand

from . import audit
from .commands import DELIVERED, INVITATION_UNKNOWN, NOT_THIS_PERSON, TENANT_UNKNOWN
from .models import (
    SessionAgendaItem,
    SessionAPIToken,
    SessionApplication,
    SessionInvitationRecipient,
    SessionPaper,
    SessionPerson,
    SessionTenant,
)
from .services import (
    application_feedback,
    file_service,
    fraktionsmeldung,
    invitation_response_service,
    invitation_service,
    meine_entschaedigung,
)
from .services.application_service import ApplicationService, attachment_accepted
from .services.resolution_service import DECIDED_RESULTS
from .visibility import SICHTBARKEITSFELD

TOKEN_STATUS: Final = "session.api_token.status"
TOKEN_LOOKUP: Final = "session.api_token.lookup"
PORTAL_LIST: Final = "session.invitation.portal_list"
PORTAL_RECIPIENT: Final = "session.invitation.portal_recipient"
PORTAL_AGENDA: Final = "session.invitation.portal_agenda"
PERSON_NAMES: Final = "session.person.names"
MANDATE_OWN: Final = "session.mandate.own"
FACTION_MEETING_STATE: Final = "session.faction_meeting.report_state"
APPLICATION_FEEDBACK: Final = "session.application.feedback"
ANSWER_DOCUMENT: Final = "session.application.answer_document"
PAPER_REFERENCES: Final = "session.application.paper_references"
SUBMITTED: Final = "session.application.submission"
SUBMITTED_LIST: Final = "session.application.submitted_list"
TARGET_ORGANIZATIONS: Final = "session.application.target_organizations"
ATTACHMENT_CHECK: Final = "session.application.attachment_check"
IMPLEMENTATION_STATES: Final = beschlussstand.STATES
IMPLEMENTATION_DETAILS: Final = beschlussstand.DETAILS

#: Feste Meldungen (nie mit Werten aus den Parametern)
TOKEN_UNKNOWN: Final = "Dieses Token ist bei der Verwaltung nicht bekannt."
INVALID: Final = "Die Angaben der Abfrage sind ungültig."
ANSWER_UNKNOWN: Final = "Zu diesem Antrag gibt es kein Dokument der Antwort."
APPLICATION_UNKNOWN: Final = "Dieser Antrag ist bei der Verwaltung nicht bekannt."
ORGANIZATION_UNKNOWN: Final = "Diese Organisation ist nicht bekannt."
#: So viele Anträge (Listen) und Dateien (Anhänge) höchstens je Abfrage, die letzten Einreichungen je Organisation
MAX_APPLICATIONS: Final = 200
MAX_FILES: Final = 200
MAX_SUBMITTED: Final = 20
#: So viele Namen höchstens je Abfrage (die Quittung nennt die benachrichtigten Stellvertretungen)
MAX_NAMES: Final = 100
_TOKEN_HASH_LENGTH: Final = 64


# =============================================================================
# Verbindung einer Fraktion
# =============================================================================


@abfrage_handler(TOKEN_STATUS)
def token_status(abfrage: Abfrage) -> dict[str, Any]:
    """Stand eines Einreichungs-Tokens beim Mandanten (siehe Moduldokumentation)."""
    kennung = _mandant_kennung(abfrage)
    token_hash = _token_hash(abfrage)
    token = SessionAPIToken.objects.select_related("tenant").filter(token=token_hash, tenant_id=kennung).first()
    if token is not None:
        return {"tenant": _verwaltung(token.tenant), "token": _token(token)}
    tenant = SessionTenant.objects.filter(pk=kennung).first()
    if tenant is None:
        raise CommandError.of(404, "mandant-unbekannt", TENANT_UNKNOWN)
    return {"tenant": _verwaltung(tenant), "token": None}


@abfrage_handler(TOKEN_LOOKUP)
def token_lookup(abfrage: Abfrage) -> dict[str, Any]:
    """Einreichungs-Token zu einem Hash in allen Mandanten, zum Verbinden (siehe Moduldokumentation)."""
    token = SessionAPIToken.objects.select_related("tenant").filter(token=_token_hash(abfrage)).first()
    if token is None:
        raise CommandError.of(404, "nicht-gefunden", TOKEN_UNKNOWN)
    return {"tenant": _verwaltung(token.tenant), "token": _token(token)}


def _token_hash(abfrage: Abfrage) -> str:
    token_hash = abfrage.parameter.get("token_hash")
    if not isinstance(token_hash, str) or len(token_hash) != _TOKEN_HASH_LENGTH:
        raise CommandError.invalid(INVALID, {"token_hash": "fehlt oder hat nicht die Form eines Hashes"})
    return token_hash


def _verwaltung(tenant: SessionTenant) -> dict[str, Any]:
    return {"id": str(tenant.pk), "name": tenant.name, "active": bool(tenant.is_active)}


def _token(token: SessionAPIToken) -> dict[str, Any]:
    return {
        "valid": bool(token.is_valid()),
        "can_submit": bool(token.can_submit_applications),
        "prefix": token.token_prefix,
    }


# =============================================================================
# Ladungen im Portal (mandari Work)
# =============================================================================


@abfrage_handler(PORTAL_LIST)
def portal_list(abfrage: Abfrage) -> dict[str, Any]:
    """Anstehende Ladungen der Person des Auslösers (siehe Moduldokumentation)."""
    tenant = _mandant(abfrage)
    person = _person(abfrage, tenant)
    if person is None:
        return {"person": None, "invitations": []}
    return {
        "person": {"id": str(person.pk), "name": person.display_name},
        "invitations": [_ladung(entry) for entry in invitation_response_service.portal_invitations(person)],
    }


@abfrage_handler(PORTAL_RECIPIENT)
def portal_recipient(abfrage: Abfrage) -> dict[str, Any]:
    """Ein Versand an die Person des Auslösers mit Sitzung und Rückmeldefrist (siehe Moduldokumentation)."""
    person, recipient = _versand(abfrage)
    meeting = recipient.dispatch.meeting
    return {
        "recipient": str(recipient.pk),
        "meeting": str(meeting.pk),
        "person": str(person.pk),
        "open_for_responses": invitation_response_service.is_open_for_responses(meeting),
    }


@abfrage_handler(PORTAL_AGENDA)
def portal_agenda(abfrage: Abfrage) -> Datei:
    """
    Tagesordnung eines Versands als PDF in der Fassung, die der Person nach heutigem Stand zusteht.

    Das PDF entsteht bei jedem Abruf aus dem heutigen Stand der Tagesordnung. Den nichtöffentlichen Teil und den
    Zugangsweg für Zugeschaltete gibt es deshalb nur, solange die Person zum Empfängerkreis der vollständigen Ladung
    gehört (Sitz in einem beteiligten Gremium zum Sitzungsdatum, mehr als Gast). Wer vor der Sitzung ausgeschieden oder
    Gast geworden ist, erhält die öffentliche Fassung.
    """
    person, recipient = _versand(abfrage)
    meeting = recipient.dispatch.meeting
    supplementary = recipient.dispatch.dispatch_type == "supplementary"
    # Dieselbe Regel wie beim Versand: Empfängerkreis nach heutigem Stand, nicht nach dem der Ladung
    full_agenda = recipient.includes_non_public and any(
        entry["person"].pk == person.pk and entry["include_non_public"]
        for entry in invitation_service.get_recipients(meeting)
    )
    pdf = invitation_service.build_agenda_pdf(meeting, include_non_public=full_agenda, supplementary_only=supplementary)
    name = "nachtrags-tagesordnung.pdf" if supplementary else "einladung-tagesordnung.pdf"
    return Datei(name=name, inhalt=pdf, typ="application/pdf")


@abfrage_handler(PERSON_NAMES)
def person_names(abfrage: Abfrage) -> dict[str, Any]:
    """Namen von Personen des Mandanten in der Reihenfolge der Kennungen (siehe Moduldokumentation)."""
    tenant = _mandant(abfrage)
    if _person(abfrage, tenant) is None:
        raise CommandError.of(403, "keine-berechtigung", NOT_THIS_PERSON)
    ids = abfrage.parameter.get("ids")
    if not isinstance(ids, list) or len(ids) > MAX_NAMES or not all(isinstance(i, str) and _uuid(i) for i in ids):
        raise CommandError.invalid(INVALID, {"ids": f"Liste von höchstens {MAX_NAMES} Kennungen"})
    names = {str(p.pk): p.display_name for p in SessionPerson.objects.filter(tenant=tenant, pk__in=ids)}
    return {"names": [names[pk] for pk in ids if pk in names]}


# =============================================================================
# Hilfen
# =============================================================================


def _ladung(entry: invitation_response_service.PortalInvitation) -> dict[str, Any]:
    """Eine Sitzung mit allen Versänden an die Person und ihrer Rückmeldung als JSON-Werte."""
    meeting = entry.meeting
    attendance = entry.attendance
    substitute_for = entry.substitute_for
    return {
        "meeting": {
            "id": str(meeting.pk),
            "name": meeting.name,
            "organization": meeting.organization.name,
            "start": _zeit(meeting.start),
            "cancelled": bool(meeting.cancelled),
            "location": meeting.location or "",
            "room": meeting.room or "",
        },
        "dispatches": [
            {
                "recipient": str(row.pk),
                "type": row.dispatch.dispatch_type,
                "type_label": row.dispatch.get_dispatch_type_display(),
                "sent_at": _zeit(row.dispatch.sent_at),
                "acknowledged_at": _zeit(row.acknowledged_at),
                "acknowledgeable": row.acknowledged_at is None and row.status in DELIVERED,
            }
            for row in entry.rows
        ],
        "attendance": (
            {
                "status": attendance.status,
                "substitute_requested": bool(attendance.substitute_requested),
                "responded_at": _zeit(attendance.responded_at),
            }
            if attendance is not None
            else None
        ),
        "substitute_for": substitute_for.display_name if substitute_for is not None else None,
        "open_for_responses": entry.can_respond,
    }


def _versand(abfrage: Abfrage) -> tuple[SessionPerson, SessionInvitationRecipient]:
    """Person des Auslösers und ihr Versand ``recipient``; ohne Zuordnung 403, fremd oder unbekannt 404."""
    tenant = _mandant(abfrage)
    person = _person(abfrage, tenant)
    if person is None:
        raise CommandError.of(403, "keine-berechtigung", NOT_THIS_PERSON)
    kennung = _uuid(abfrage.parameter.get("recipient"))
    recipient = invitation_response_service.portal_recipient(person, kennung) if kennung else None
    if recipient is None:
        raise CommandError.of(404, "nicht-gefunden", INVITATION_UNKNOWN)
    return person, recipient


def _mandant_kennung(abfrage: Abfrage) -> uuid.UUID:
    art, _, roh = (abfrage.mandant or "").partition(":")
    kennung = _uuid(roh) if art == "session" else None
    if kennung is None:
        raise CommandError.of(404, "mandant-unbekannt", TENANT_UNKNOWN)
    return kennung


def _mandant(abfrage: Abfrage) -> SessionTenant:
    """Aktiver Mandant der Abfrage (``session:<uuid>``), sonst 404."""
    tenant = SessionTenant.objects.filter(pk=_mandant_kennung(abfrage), is_active=True).first()
    if tenant is None:
        raise CommandError.of(404, "mandant-unbekannt", TENANT_UNKNOWN)
    return tenant


def _person(abfrage: Abfrage, tenant: SessionTenant) -> SessionPerson | None:
    """Person des Auslösers ``user:<id>`` im Mandanten (Zuordnung wie bei den Rückmeldebefehlen), sonst ``None``."""
    from apps.accounts.models import User

    from .services.portal_link_service import person_for_user_in_tenant

    kennung = person_aus(abfrage.akteur)
    user = User.objects.filter(pk=kennung, is_active=True).first() if kennung is not None else None
    return person_for_user_in_tenant(user, tenant) if user is not None else None


def _uuid(roh: Any) -> uuid.UUID | None:
    if isinstance(roh, uuid.UUID):
        return roh
    if not isinstance(roh, str):
        return None
    try:
        return uuid.UUID(roh)
    except ValueError:
        return None


def _zeit(wert: datetime | None) -> str | None:
    return wert.isoformat() if wert is not None else None


# =============================================================================
# Eigene Mandate (Issue #152)
# =============================================================================


@abfrage_handler(MANDATE_OWN)
def mandate_own(abfrage: Abfrage) -> dict[str, Any]:
    """Verwaltungen, bei denen das Konto des Auslösers ein Mandat hat (siehe Moduldokumentation)."""
    konto = person_aus(abfrage.akteur)
    mandate = meine_entschaedigung.mandate(konto) if konto is not None else []
    return {
        "start_url": reverse("session:mandate_start") if mandate else "",
        "mandates": [
            {
                "name": person.tenant.name,
                "compensation_url": reverse("session:mandate_compensation", kwargs={"mandant": person.tenant.slug}),
            }
            for person in mandate
        ],
    }


# =============================================================================
# Fraktionssitzungen melden (Issue #152)
# =============================================================================


@abfrage_handler(FACTION_MEETING_STATE)
def faction_meeting_state(abfrage: Abfrage) -> dict[str, Any]:
    """Stand der Meldung einer Fraktionssitzung aus Work (siehe Moduldokumentation)."""
    tenant = _mandant(abfrage)
    organization, meeting = _uuid(abfrage.parameter.get("organization")), _uuid(abfrage.parameter.get("meeting"))
    if organization is None or meeting is None:
        raise CommandError.of(404, "nicht-gefunden", "Die Fraktionssitzung ist nicht bekannt.")
    return fraktionsmeldung.auskunft(tenant, fraktionsmeldung.lage(tenant, organization, meeting, abfrage.akteur))


# =============================================================================
# Einreichung und Rückmeldung (mandari Work, Issues #316, #540, #584)
# =============================================================================


@abfrage_handler(APPLICATION_FEEDBACK)
def application_feedback_stand(abfrage: Abfrage) -> dict[str, Any]:
    """Rückmeldestand eines Antrags für die einreichende Organisation (siehe Moduldokumentation)."""
    application = _eingereicht(abfrage)
    return {"feedback": _json(application_feedback.build(application).as_dict())}


@abfrage_handler(ANSWER_DOCUMENT)
def answer_document(abfrage: Abfrage) -> Datei:
    """Dokument der Antwort für die einreichende Organisation (siehe Moduldokumentation)."""
    application = _eingereicht(abfrage)
    dokument = application_feedback.answer_document(application)
    if dokument is None:
        raise CommandError.of(404, "nicht-gefunden", ANSWER_UNKNOWN)
    try:
        with dokument.file.open("rb") as handle:
            inhalt = handle.read()
    except (OSError, ValueError):  # fehlt im Speicher oder nicht lesbar
        raise CommandError.of(410, "inhalt-fehlt", INHALT_NICHT_MEHR_DA) from None
    audit.log_event(
        "download",
        dokument,
        tenant=application.tenant,
        changes={"antwort_abgerufen": True, "ueber": "mandari Work"},
        actor_from_request=False,
    )
    return Datei(
        name=file_service.download_name(dokument), inhalt=inhalt, typ=dokument.mime_type or "application/octet-stream"
    )


@abfrage_handler(PAPER_REFERENCES)
def paper_references(abfrage: Abfrage) -> dict[str, Any]:
    """Veröffentlichte Drucksachennummer der ersten Vorlage je Antrag der Organisation (Listen in Work)."""
    organization = _organisation(abfrage)
    kennungen = _kennungen(abfrage, "applications", MAX_APPLICATIONS)
    papers = SessionPaper.objects.filter(
        source_application_id__in=kennungen,
        source_application__submitting_organization_id=organization,
        tenant_id=F("source_application__tenant_id"),
    )
    # Nur die Felder der Regel: Sachverhalt und Beschlusstext sind verschlüsselt und werden hier nicht gebraucht
    papers = papers.only(
        "id", "source_application_id", "reference", SICHTBARKEITSFELD, "status", "created_at"
    ).order_by("source_application_id", "created_at")
    references: dict[str, str] = {}
    for paper in papers:
        # Nur die erste Vorlage je Antrag; ihre Nummer nur, wenn sie veröffentlicht ist (wie im Rückmeldestand)
        references.setdefault(str(paper.source_application_id), application_feedback.published_reference(paper))
    return {"references": references}


@abfrage_handler(SUBMITTED)
def submitted(abfrage: Abfrage) -> dict[str, Any]:
    """Antrag, den der Auslöser für die Organisation bei diesem Mandanten eingereicht hat (Quittung festhalten)."""
    kennung = _mandant_kennung(abfrage)
    user = person_aus(abfrage.akteur)
    application = _eingereicht(abfrage)
    if user is None or application.tenant_id != kennung or application.submitted_by_user_id != user:
        raise CommandError.of(404, "nicht-gefunden", APPLICATION_UNKNOWN)
    daten: dict[str, Any] = {
        "id": str(application.pk),
        "reference": application.reference,
        "tenant_name": application.tenant.name,
    }
    if abfrage.parameter.get("with_attachments") is True:
        # Die automatisch erzeugte Antragsfassung (PDF) und die Antwort der Verwaltung zählen nicht als Anhang
        anhaenge = application.files.exclude(is_application_pdf=True)
        daten["attachments"] = anhaenge.filter(answered_applications__isnull=True).count()
    return daten


@abfrage_handler(SUBMITTED_LIST)
def submitted_list(abfrage: Abfrage) -> dict[str, Any]:
    """Die letzten 20 Anträge, die die Organisation bei Verwaltungen dieser Installation eingereicht hat."""
    applications = (
        SessionApplication.objects.filter(submitting_organization_id=_organisation(abfrage))
        .select_related("tenant")
        .order_by("-submitted_at")[:MAX_SUBMITTED]
    )
    return {
        "applications": [
            {
                "id": str(application.pk),
                "title": application.title,
                "reference": application.reference,
                "tenant_name": application.tenant.name,
                "submitted_at": _zeit(application.submitted_at),
                "status_label": str(application.get_status_display()),
            }
            for application in applications
        ]
    }


@abfrage_handler(TARGET_ORGANIZATIONS)
def target_organizations(abfrage: Abfrage) -> dict[str, Any]:
    """Gremien des Mandanten, an die ein Antrag gerichtet werden kann, alphabetisch."""
    tenant = SessionTenant.objects.filter(pk=_mandant_kennung(abfrage)).first()
    if tenant is None:
        raise CommandError.of(404, "mandant-unbekannt", TENANT_UNKNOWN)
    return {
        "organizations": [
            {"id": str(organization.pk), "name": organization.name}
            for organization in ApplicationService.get_target_organizations(tenant)
        ]
    }


@abfrage_handler(ATTACHMENT_CHECK)
def attachment_check(abfrage: Abfrage) -> dict[str, Any]:
    """Warum Dateien nicht als Antrags-Anhang angenommen würden (Dateityp, Größe), je Datei ``null`` oder Grund."""
    files = abfrage.parameter.get("files")
    if not isinstance(files, list) or len(files) > MAX_FILES:
        raise CommandError.invalid(INVALID, {"files": f"fehlt oder mehr als {MAX_FILES} Dateien"})
    reasons: list[str | None] = []
    for item in files:
        name = item.get("name") if isinstance(item, dict) else None
        size = item.get("size") if isinstance(item, dict) else None
        if not isinstance(name, str) or not isinstance(size, int) or isinstance(size, bool):
            raise CommandError.invalid(INVALID, {"files": "je Datei name (Text) und size (Bytes)"})
        reasons.append(attachment_accepted(name, size))
    return {"reasons": reasons}


def _organisation(abfrage: Abfrage) -> uuid.UUID:
    """Kennung der Work-Organisation (``organization``), für die Work fragt; ungültig: 422."""
    kennung = _uuid(abfrage.parameter.get("organization"))
    if kennung is None:
        raise CommandError.invalid(INVALID, {"organization": "fehlt oder ist keine Kennung"})
    return kennung


def _eingereicht(abfrage: Abfrage) -> SessionApplication:
    """
    Der Antrag ``application``, wenn ihn die Organisation ``organization`` eingereicht hat (eine Abfrage). Unbekannt
    oder von einer anderen Organisation eingereicht: 404 mit demselben Text (``hub.abfragen``: was der Fragende nicht
    sehen darf, gibt es für ihn nicht).
    """
    organization = _organisation(abfrage)
    kennung = _uuid(abfrage.parameter.get("application"))
    application = (
        SessionApplication.objects.select_related("tenant")
        .filter(pk=kennung, submitting_organization_id=organization)
        .first()
        if kennung is not None
        else None
    )
    if application is None:
        raise CommandError.of(404, "nicht-gefunden", APPLICATION_UNKNOWN)
    return application


def _kennungen(abfrage: Abfrage, name: str, hoechstens: int) -> list[uuid.UUID]:
    roh = abfrage.parameter.get(name)
    kennungen = [_uuid(wert) for wert in roh] if isinstance(roh, list) and len(roh) <= hoechstens else None
    if kennungen is None or None in kennungen:
        raise CommandError.invalid(INVALID, {name: f"Liste von höchstens {hoechstens} Kennungen"})
    return [kennung for kennung in kennungen if kennung is not None]


def _json(wert: Any) -> Any:
    """Zeitpunkte und Tage als ISO 8601 (Form der Session-API v1), sonst unverändert."""
    if isinstance(wert, dict):
        return {str(schluessel): _json(inhalt) for schluessel, inhalt in wert.items()}
    if isinstance(wert, list | tuple):
        return [_json(inhalt) for inhalt in wert]
    if isinstance(wert, date):
        return wert.isoformat()
    return wert


# =============================================================================
# Beschlusskontrolle in Work (Issue #538)
# =============================================================================


@abfrage_handler(IMPLEMENTATION_STATES)
def implementation_states(abfrage: Abfrage) -> dict[str, Any]:
    """Stand und Frist der Beschlüsse der Organisation, Treffer in der Zuständigkeit (siehe Moduldokumentation)."""
    query = abfrage.parameter.get("query", "")
    if not isinstance(query, str) or len(query) > beschlussstand.MAX_QUERY_LENGTH:
        raise CommandError.invalid(INVALID, {"query": f"Text mit höchstens {beschlussstand.MAX_QUERY_LENGTH} Zeichen"})
    bodies, items = _beschluesse(abfrage)
    staende = items.values_list(
        "pk", "meeting__tenant__oparl_body_id", "implementation_status", "implementation_deadline"
    )
    # Die Zuständigkeit ist verschlüsselt (#1695): im Speicher gesucht, unter den Beschlüssen der Organisation
    matches = treffer_im_speicher(items, query.strip(), "implementation_recipient") if query.strip() else []
    return {
        "version": beschlussstand.VERSION,
        "bodies": bodies,
        "items": [
            {"id": str(pk), "body": str(body), "status": status, "deadline": _tag(deadline)}
            for pk, body, status, deadline in staende.order_by()
        ],
        "matches": [str(pk) for pk in matches],
    }


@abfrage_handler(IMPLEMENTATION_DETAILS)
def implementation_details(abfrage: Abfrage) -> dict[str, Any]:
    """Interne Angaben zu einzelnen Beschlüssen der Organisation; fremde und unbekannte fehlen (Moduldokumentation)."""
    kennungen = _kennungen(abfrage, "items", beschlussstand.MAX_ITEMS)
    _, items = _beschluesse(abfrage)
    return {
        "version": beschlussstand.VERSION,
        "items": [
            {
                "id": str(item.pk),
                "body": str(item.meeting.tenant.oparl_body_id),
                "status": item.implementation_status,
                "deadline": _tag(item.implementation_deadline),
                "note": item.implementation_note or "",
                "recipient": item.implementation_recipient or "",
                "updated_at": _zeit(item.implementation_updated_at),
            }
            for item in items.filter(pk__in=kennungen).select_related("meeting__tenant").order_by()
        ],
    }


def _beschluesse(abfrage: Abfrage) -> tuple[list[str], Any]:
    """
    Kommunen der Organisation ``organization`` mit aktiver, verknüpfter Verwaltung und deren Beschlüsse: öffentliche,
    entschiedene, nicht abgesetzte TOPs öffentlicher Sitzungen (wie bisher die Beschlusskontrolle in Work). Eine
    unbekannte Organisation ergibt 404.
    """
    from apps.tenants.models import Organization

    organization = Organization.objects.filter(pk=_organisation(abfrage)).first()
    if organization is None:
        raise CommandError.of(404, "nicht-gefunden", ORGANIZATION_UNKNOWN)
    tenants = SessionTenant.objects.filter(oparl_body_id__in=organization.all_body_ids, is_active=True)
    bodies = sorted({str(body) for body in tenants.values_list("oparl_body_id", flat=True)})
    # Ohne Recht auf Nichtöffentliches (zentrale Prüfung): nur öffentliche TOPs öffentlicher Sitzungen
    items = (
        SessionAgendaItem.objects.visible_to(())
        .filter(meeting__tenant__in=tenants, vote_result__in=DECIDED_RESULTS)
        .exclude(is_withdrawn=True)
    )
    return bodies, items


def _tag(wert: date | None) -> str | None:
    return wert.isoformat() if wert is not None else None


# =============================================================================
# Finanzverfahren (Issue #593)
# =============================================================================

FINANZVERFAHREN_NUR_ADAPTER: Final = "Diese Abfrage beantwortet Session nur dem Adapter des Finanzverfahrens."
ZAHLUNGSAUFTRAG_UNBEKANNT: Final = "Der Zahlungsauftrag ist nicht bekannt."
PROFIL_NICHT_LESBAR: Final = "Das Entschädigungsprofil der Person ist gerade nicht lesbar."


def _finanzverfahren(abfrage: Abfrage) -> SessionTenant:
    from .services import zahlungsauftrag_service

    if abfrage.akteur != f"system:{zahlungsauftrag_service.SYSTEMAUFTRAG}":
        raise CommandError.of(403, "keine-berechtigung", FINANZVERFAHREN_NUR_ADAPTER)
    return _mandant(abfrage)


@abfrage_handler("session.payment_order.export")
def zahlungsauftrag_inhalt(abfrage: Abfrage) -> dict[str, Any]:
    from .models import SessionZahlungsauftrag
    from .services import entschaedigung_service, zahlungsauftrag_service

    tenant = _finanzverfahren(abfrage)
    kennung = _uuid(abfrage.parameter.get("payment_order"))
    auftrag = SessionZahlungsauftrag.objects.filter(tenant=tenant, pk=kennung).first() if kennung else None
    if auftrag is None:
        raise CommandError.of(404, "nicht-gefunden", ZAHLUNGSAUFTRAG_UNBEKANNT)
    try:
        return zahlungsauftrag_service.inhalt(auftrag)
    except entschaedigung_service.ProfilUnlesbarError:
        raise CommandError.of(503, "profil-nicht-lesbar", PROFIL_NICHT_LESBAR) from None


@abfrage_handler("session.payment_order.open")
def zahlungsauftraege_offen(abfrage: Abfrage) -> dict[str, Any]:
    from .services import zahlungsauftrag_service

    tenant = _finanzverfahren(abfrage)
    try:
        grenze = max(1, min(int(abfrage.parameter.get("limit", 200)), 1000))
    except (TypeError, ValueError):
        raise CommandError.rule("Ungültige Grenze.", "limit") from None
    nach = abfrage.parameter.get("after")
    nach_kennung = _uuid(nach) if nach else None
    if nach and nach_kennung is None:
        raise CommandError.rule("Ungültige Fortsetzung.", "after")
    auftraege = zahlungsauftrag_service.offene(tenant, grenze=grenze, nach=nach_kennung)
    ergebnis: dict[str, Any] = {"orders": auftraege}
    if len(auftraege) == grenze:
        ergebnis["next"] = auftraege[-1]["payment_order"]
    return ergebnis


# =============================================================================
# Übergabe an das DMS (Issue #154)
# =============================================================================

DMS_NUR_ADAPTER: Final = "Diese Abfrage beantwortet Session nur dem Adapter des DMS."
UEBERGABE_UNBEKANNT: Final = "Die Übergabe ist nicht bekannt."
DOKUMENT_NICHT_IN_UEBERGABE: Final = "Das Dokument gehört nicht zu dieser Übergabe."
INHALT_NICHT_MEHR_DA: Final = "Diese Fassung des Dokuments ist nicht mehr gespeichert."


def _uebergabe(abfrage: Abfrage) -> Any:
    from .ablage import einstellungen
    from .models import SessionAblageUebergabe

    erlaubt = {f"system:adapter.{name}" for name in einstellungen.ADAPTER.values()}
    if abfrage.akteur not in erlaubt:
        raise CommandError.of(403, "keine-berechtigung", DMS_NUR_ADAPTER)
    tenant = _mandant(abfrage)
    kennung = _uuid(abfrage.parameter.get("transfer"))
    gefunden = (
        SessionAblageUebergabe.objects.filter(tenant=tenant, pk=kennung)
        .select_related("akte__tenant", "akte__paper", "akte__meeting", "akte__organization", "akte__aktenplan")
        .first()
        if kennung
        else None
    )
    if gefunden is None:
        raise CommandError.of(404, "nicht-gefunden", UEBERGABE_UNBEKANNT)
    return gefunden


@abfrage_handler("session.record_transfer.export")
def uebergabe_angaben(abfrage: Abfrage) -> dict[str, Any]:
    from .ablage import uebergabe

    return uebergabe.angaben(_uebergabe(abfrage))


@abfrage_handler("session.record_transfer.file")
def uebergabe_datei(abfrage: Abfrage) -> Datei:
    from .ablage import uebergabe
    from .models import SessionFile

    gefunden = _uebergabe(abfrage)
    kennung = _uuid(abfrage.parameter.get("file"))
    fassungen = {eintrag["file"]: eintrag["version"] for eintrag in gefunden.dokumente}
    datei = (
        SessionFile.objects.filter(tenant_id=gefunden.tenant_id, pk=kennung).defer("text_content").first()
        if kennung is not None and str(kennung) in fassungen
        else None
    )
    if datei is None:
        raise CommandError.of(404, "nicht-gefunden", DOKUMENT_NICHT_IN_UEBERGABE)
    inhalt = uebergabe.inhalt(datei) if datei.version == fassungen[str(kennung)] else None
    if inhalt is None:
        raise CommandError.of(410, "inhalt-fehlt", INHALT_NICHT_MEHR_DA)
    return Datei(name=str(datei.name or "dokument"), inhalt=inhalt, typ=datei.mime_type or "application/octet-stream")
