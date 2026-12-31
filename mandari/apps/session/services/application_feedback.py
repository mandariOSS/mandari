# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rückmeldestand eines eingereichten Antrags für die einreichende Fraktion (Issue #316).

Einzige Stelle, an der Session-Daten für die Rückmeldung an die Fraktion aufbereitet werden – für das
Work-Portal derselben Installation ebenso wie für die Session-API v1. Maßstab ist, was die Fraktion
auch öffentlich sehen dürfte. Es gelten dieselben Ö/NÖ-Regeln wie für die OParl-Schnittstelle
(:mod:`apps.session.oparl_publication`):

- Die Vorlagen- bzw. Drucksachennummer erscheint nur, wenn die Vorlage veröffentlicht ist
  (öffentlich und über Entwurf und Prüfung hinaus).
- Eine Station der Beratungsfolge zeigt Gremium, Rolle, Sitzung (Datum) und Ergebnis nur, wenn
  Vorlage, Sitzung und Tagesordnungspunkt öffentlich sind. Sonst erscheint sie nur als
  „nicht-öffentlich beraten“ – ohne Gremium, Sitzung, Ergebnis oder Beschlussnummer.
- Das Beschlussergebnis stammt ausschließlich aus einer öffentlichen, entscheidenden Station.

**Bearbeitung in der Verwaltung** (Issue #1769): Ämter, Zwischenstand, Fristen und Antwort sind für die Einreichenden
bestimmt. Wie viel davon hinausgeht, legt der Mandant fest (``SessionTenant.processing_feedback``); die Antwort bekommen
sie immer. Genannt werden nur Organisationseinheiten, nie Personen; Fragen an die Ämter und ihre Stellungnahmen bleiben
in Session, hinaus geht je Amt nur das Ergebnis, das dafür eingetragen ist.

Interna der Verwaltung (Bearbeitungsnotizen, nicht-öffentliche Beschluss- und Protokolltexte,
Abstimmungsdetails) werden hier nie gelesen.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

from django.db.models import Q
from django.utils import timezone

from apps.session.models import (
    SessionAgendaItem,
    SessionAPIToken,
    SessionApplication,
    SessionApplicationStation,
    SessionConsultation,
    SessionFile,
    SessionMeeting,
    SessionPaper,
    SessionTenant,
)
from apps.session.oparl_publication import UNVEROEFFENTLICHT
from apps.session.services import file_service, geschaeftsgang_service
from hub.contracts.rueckmeldestand import Answer, Decision, DepartmentStation, Feedback, Processing, Progress, Station

#: Ergebnisse, die eine Vorlage abschließend erledigen (vertagt oder ausstehend zählen nicht)
FINAL_RESULTS = ("approved", "rejected", "noted", "withdrawn")
#: Rollenbezeichnung eines TOP, der die Vorlage ohne Station der Beratungsfolge behandelt
DIRECT_ROLE_LABEL = "Beratung"
#: TOPs ohne Station in zeitlicher Folge. Sitzung, TOP-Nummer und Primärschlüssel als eindeutiger Nachrang:
#: Bei gleichzeitigen Sitzungen oder gleicher Reihenfolge bestimmte sonst die Datenbank die Folge der
#: Stationen – und damit, welche Station als letzte das Beschlussergebnis liefert (Issue #653).
DIRECT_ITEM_ORDERING = ("meeting__start", "meeting_id", "order", "number", "pk")

#: Stand eines beteiligten Amts für die Einreichenden
DEPARTMENT_LABELS = {
    "active": "Stellungnahme angefordert",
    "waiting": "kommt danach",
    "given": "Stellungnahme abgegeben",
}

_RESULT_LABELS: dict[str, str] = {str(value): str(label) for value, label in SessionConsultation.RESULT_CHOICES}
_ROLE_LABELS: dict[str, str] = {str(value): str(label) for value, label in SessionConsultation.ROLE_CHOICES}
_STATUS_LABELS: dict[str, str] = {
    str(value): str(label) for value, label in SessionApplication._meta.get_field("status").flatchoices
}


# =============================================================================
# Aufbau
# =============================================================================


def build(application: SessionApplication) -> Feedback:
    """Rückmeldestand eines Antrags nach den Ö/NÖ-Regeln aufbauen (reine Leseoperation)."""
    tenant = application.tenant
    paper = paper_for(application)
    paper_public = paper is not None and _paper_published(paper)
    stations = _stations(paper, paper_public) if paper is not None else []
    reference = paper.reference if paper is not None and paper_public else ""
    return Feedback(
        application_id=str(application.pk),
        application_reference=application.reference,
        application_status=application.status,
        application_status_label=_STATUS_LABELS.get(application.status, application.status),
        submitted_at=application.submitted_at,
        received_at=application.received_at,
        tenant_name=tenant.name,
        reference_label=tenant.reference_label or "Vorlagen-Nr.",
        converted=paper is not None,
        paper_public=paper_public,
        paper_reference=reference,
        stations=tuple(stations),
        decision=_decision(stations),
        processing=_processing(application),
    )


def answer_document(application: SessionApplication) -> SessionFile | None:
    """Dokument der Antwort, sobald die Verwaltung geantwortet hat."""
    if application.status != SessionApplication.ANSWERED:
        return None
    return application.answer_file


def application_for_token(token: SessionAPIToken, application_id: UUID | str) -> SessionApplication | None:
    """
    Antrag, dessen Rückmeldestand dieses API-Token abrufen darf (Session-API v1).

    Erlaubt sind Anträge desselben Mandanten, die mit diesem Token eingereicht wurden, und – für den
    Tokenwechsel innerhalb einer Installation – Anträge der Organisation, die das Token in mandari Work
    verbunden hat. Alles andere ist für das Token nicht vorhanden.
    """
    from apps.session.services.application_service import submitting_organization_for_token

    access = Q(submitted_via_token=token)
    bound = submitting_organization_for_token(token)
    if bound is not None:
        access |= Q(submitting_organization=bound)
    return (
        SessionApplication.objects.select_related("tenant")
        .filter(access, pk=application_id, tenant_id=token.tenant_id)
        .first()
    )


def paper_for(application: SessionApplication) -> SessionPaper | None:
    """Die aus dem Antrag entstandene Vorlage (die erste, falls mehrere angelegt wurden)."""
    return (
        SessionPaper.objects.filter(tenant_id=application.tenant_id, source_application=application)
        .order_by("created_at", "pk")
        .first()
    )


def published_reference(paper: SessionPaper) -> str:
    """Drucksachennummer, wie die einreichende Fraktion sie sieht: nur bei veröffentlichter Vorlage, sonst leer."""
    return paper.reference if _paper_published(paper) else ""


def _processing(application: SessionApplication) -> Processing | None:
    """Bearbeitung in der Verwaltung in dem Umfang, den der Mandant festgelegt hat (siehe Moduldokumentation)."""
    umfang = application.tenant.processing_feedback
    antwort = _answer(application)
    if umfang == SessionTenant.PROCESSING_STATUS:
        return Processing(answer=antwort) if antwort is not None else None
    aemter = umfang == SessionTenant.PROCESSING_FULL
    amt = application.lead_department if aemter else None
    offen = application.is_open
    stand = Processing(
        lead_department=amt.name if amt is not None else "",
        assigned_on=_day(application.lead_assigned_at) if amt is not None else None,
        stations=tuple(_department_stations(application)) if aemter else (),
        progress=_progress(application, aemter=aemter) if offen else None,
        response_due=application.response_due,
        expected_on=application.expected_on if offen else None,
        overdue=application.response_overdue,
        answer=antwort,
    )
    return stand if stand != Processing() else None


def _department_stations(application: SessionApplication) -> list[DepartmentStation]:
    """Beteiligte Ämter in der Reihenfolge des Geschäftsgangs; zurückgezogene Anforderungen fehlen."""
    stationen = []
    for station in application.stations.exclude(status=SessionApplicationStation.CANCELLED).select_related(
        "department"
    ):
        abgegeben = station.status == SessionApplicationStation.GIVEN
        stand = "given" if abgegeben else "active" if station.is_active else "waiting"
        stationen.append(
            DepartmentStation(
                key=str(station.pk),
                department=station.department.name,
                status=stand,
                status_label=DEPARTMENT_LABELS[stand],
                since=_day(station.started_at),
                completed_on=_day(station.completed_at) if abgegeben else None,
                result=station.result if abgegeben else "",
            )
        )
    return stationen


def _progress(application: SessionApplication, *, aemter: bool) -> Progress | None:
    stand = geschaeftsgang_service.zwischenstand(application)
    if stand is None:
        return None
    return Progress(
        key=str(stand.pk),
        message=stand.message,
        waiting_reason=stand.waiting_reason,
        waiting_reason_label=str(stand.get_waiting_reason_display()) if stand.waiting_reason else "",
        department=stand.department.name if aemter and stand.department is not None else "",
        reported_on=_day(stand.created_at),
    )


def _answer(application: SessionApplication) -> Answer | None:
    if application.status != SessionApplication.ANSWERED:
        return None
    dokument = answer_document(application)
    return Answer(
        answered_on=application.completed_on,
        text=application.answer_text,
        document=file_service.download_name(dokument) if dokument is not None else "",
    )


def _day(zeitpunkt: datetime | None) -> date | None:
    return timezone.localtime(zeitpunkt).date() if zeitpunkt is not None else None


def _paper_published(paper: SessionPaper) -> bool:
    """Dieselbe Regel wie ``oparl_publication.visible_papers``."""
    return bool(paper.is_public) and paper.status not in UNVEROEFFENTLICHT


def _meeting_public(meeting: SessionMeeting | None, tenant_id: Any) -> bool:
    return meeting is None or (bool(meeting.is_public) and meeting.tenant_id == tenant_id)


def _item_public(item: SessionAgendaItem | None, tenant_id: Any) -> bool:
    """Ö-TOP einer Ö-Sitzung desselben Mandanten (wie ``oparl_publication.visible_agenda_items``)."""
    if item is None:
        return True
    return bool(item.is_public) and bool(item.meeting.is_public) and item.meeting.tenant_id == tenant_id


def _stations(paper: SessionPaper, paper_public: bool) -> list[Station]:
    consultations = list(
        SessionConsultation.objects.filter(paper=paper)
        .select_related("organization", "meeting", "agenda_item__meeting")
        .order_by("order", "created_at", "pk")
    )
    has_decisive = any(c.authoritative or c.role == "decision" for c in consultations)
    stations = [
        _from_consultation(consultation, index, paper, paper_public)
        for index, consultation in enumerate(consultations, start=1)
    ]
    # TOPs, die die Vorlage ohne Station der Beratungsfolge behandeln (direkt auf die Tagesordnung gesetzt)
    direct = (
        SessionAgendaItem.objects.filter(paper=paper, meeting__tenant_id=paper.tenant_id, consultation__isnull=True)
        .select_related("meeting__organization")
        .order_by(*DIRECT_ITEM_ORDERING)
    )
    for item in direct:
        stations.append(_from_agenda_item(item, len(stations) + 1, paper, paper_public, decisive=not has_decisive))
    return stations


def _from_consultation(
    consultation: SessionConsultation, order: int, paper: SessionPaper, paper_public: bool
) -> Station:
    key = f"station:{consultation.pk}"
    item = consultation.agenda_item
    meeting = consultation.meeting or (item.meeting if item is not None else None)
    tenant_id = paper.tenant_id
    public = (
        paper_public
        and consultation.organization.tenant_id == tenant_id
        and _meeting_public(meeting, tenant_id)
        and _item_public(item, tenant_id)
    )
    if not public:
        return Station(key=key, order=order, public=False)
    # Ergebnis nur mit öffentlicher Sitzung – ohne Sitzung lässt sich nicht prüfen, ob es öffentlich gefasst wurde
    result = consultation.result if meeting is not None and consultation.result != "pending" else ""
    return Station(
        key=key,
        order=order,
        public=True,
        organization=consultation.organization.name,
        role=consultation.role,
        role_label=_ROLE_LABELS.get(consultation.role, consultation.role),
        decisive=bool(consultation.authoritative or consultation.role == "decision"),
        **_meeting_fields(meeting, item),
        result=result,
        result_label=_RESULT_LABELS.get(result, "") if result else "",
    )


def _from_agenda_item(
    item: SessionAgendaItem, order: int, paper: SessionPaper, paper_public: bool, *, decisive: bool
) -> Station:
    key = f"top:{item.pk}"
    meeting = item.meeting
    tenant_id = paper.tenant_id
    public = paper_public and _item_public(item, tenant_id) and meeting.organization.tenant_id == tenant_id
    if not public:
        return Station(key=key, order=order, public=False)
    result = item.vote_result if item.vote_result != "pending" else ""
    return Station(
        key=key,
        order=order,
        public=True,
        organization=meeting.organization.name,
        role="",
        role_label=DIRECT_ROLE_LABEL,
        decisive=decisive,
        **_meeting_fields(meeting, item),
        result=result,
        result_label=_RESULT_LABELS.get(result, "") if result else "",
    )


def _meeting_fields(meeting: SessionMeeting | None, item: SessionAgendaItem | None) -> dict[str, Any]:
    """Sitzungsangaben einer öffentlichen Station (Aufrufer hat die Sichtbarkeit geprüft)."""
    if meeting is None:
        return {}
    fields: dict[str, Any] = {
        "meeting_key": str(meeting.pk),
        "meeting_name": meeting.name,
        "start": meeting.start,
        "cancelled": bool(meeting.cancelled),
    }
    if item is not None:
        fields.update(
            agenda_number=item.number if item.number and item.number != "?" else "",
            removed_from_agenda=bool(item.is_withdrawn),
            resolution_number=item.resolution_number,
        )
    return fields


def _decision(stations: list[Station]) -> Decision | None:
    """Letzte öffentliche, entscheidende Station mit abschließendem Ergebnis."""
    for station in reversed(stations):
        if (
            station.public
            and station.decisive
            and station.result in FINAL_RESULTS
            and not station.removed_from_agenda
            and not station.cancelled
        ):
            return Decision(
                station_key=station.key,
                result=station.result,
                result_label=station.result_label,
                organization=station.organization,
                decided_on=timezone.localtime(station.start).date() if station.start else None,
                resolution_number=station.resolution_number,
            )
    return None
