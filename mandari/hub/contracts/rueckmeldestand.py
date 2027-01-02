# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rückmeldestand eines eingereichten Antrags: Vertrag zwischen Session und Work (Issues #316, #542, #1590, #1769).

Session baut den Stand nach den Ö/NÖ-Regeln (``apps.session.services.application_feedback.build``) und gibt ihn in
der Form der Session-API v1 heraus (``Feedback.as_dict``): über die Schnittstelle an eine andere Installation und über
die Abfrage ``session.application.feedback`` an Work in derselben Installation. Work liest beide Wege mit derselben
Funktion zurück in diese Klassen (``apps.work.motions.administration_feedback.feedback_from_dict``). Die Klassen
liegen hier, damit keines der beiden Module das andere importiert; Fachlogik steht nur beim Eigentümer.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

#: Anzeige einer Station, deren Beratung nicht öffentlich ist
NOT_PUBLIC_LABEL = "nicht-öffentlich beraten"
#: Farbton je Ergebnis für Badges (gray, green, amber, red, blue)
RESULT_TONES = {"approved": "green", "rejected": "red", "deferred": "amber", "noted": "blue", "withdrawn": "gray"}


@dataclass(frozen=True)
class Station:
    """Eine Station der Beratungsfolge, so wie die Fraktion sie sehen darf."""

    key: str
    order: int
    public: bool
    organization: str = ""
    role: str = ""
    role_label: str = ""
    decisive: bool = False
    meeting_key: str = ""
    meeting_name: str = ""
    start: datetime | None = None
    cancelled: bool = False
    agenda_number: str = ""
    removed_from_agenda: bool = False
    result: str = ""
    result_label: str = ""
    resolution_number: str = ""

    @property
    def scheduled(self) -> bool:
        """Einer (öffentlichen) Sitzung zugeordnet?"""
        return bool(self.meeting_key)

    @property
    def not_public_label(self) -> str:
        return NOT_PUBLIC_LABEL

    @property
    def result_tone(self) -> str:
        return RESULT_TONES.get(self.result, "gray")

    def as_dict(self) -> dict[str, Any]:
        """Form für die API: nicht-öffentliche Stationen nur mit Reihenfolge und Hinweis."""
        if not self.public:
            return {"order": self.order, "public": False, "label": NOT_PUBLIC_LABEL}
        return {
            "key": self.key,
            "order": self.order,
            "public": True,
            "meeting": self.meeting_key or None,
            "organization": self.organization,
            "role": self.role,
            "role_label": self.role_label,
            "decisive": self.decisive,
            "meeting_name": self.meeting_name or None,
            "start": self.start,
            "cancelled": self.cancelled,
            "agenda_number": self.agenda_number or None,
            "removed_from_agenda": self.removed_from_agenda,
            "result": self.result or None,
            "result_label": self.result_label or None,
            "resolution_number": self.resolution_number or None,
        }


@dataclass(frozen=True)
class Decision:
    """Abschließendes Ergebnis aus einer öffentlichen, entscheidenden Station."""

    station_key: str
    result: str
    result_label: str
    organization: str
    decided_on: date | None
    resolution_number: str

    @property
    def result_tone(self) -> str:
        return RESULT_TONES.get(self.result, "gray")

    def as_dict(self) -> dict[str, Any]:
        return {
            "station": self.station_key,
            "result": self.result,
            "result_label": self.result_label,
            "organization": self.organization,
            "decided_on": self.decided_on,
            "resolution_number": self.resolution_number or None,
        }


@dataclass(frozen=True)
class DepartmentStation:
    """Beteiligtes Amt im Geschäftsgang (Issue #1769): Stand und der für die Einreichenden bestimmte Satz."""

    key: str
    department: str
    #: ``active`` (an der Reihe), ``waiting`` (kommt nach den Stationen davor) oder ``given``
    status: str
    status_label: str
    since: date | None = None
    completed_on: date | None = None
    result: str = ""

    @property
    def active(self) -> bool:
        return self.status == "active"

    @property
    def given(self) -> bool:
        return self.status == "given"

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "department": self.department,
            "status": self.status,
            "status_label": self.status_label,
            "since": self.since,
            "completed_on": self.completed_on,
            "result": self.result or None,
        }


@dataclass(frozen=True)
class Progress:
    """Geltender Zwischenstand: Meldung und Wartegrund, wahlweise mit dem Amt, das ihn gemeldet hat."""

    key: str
    message: str
    waiting_reason: str
    waiting_reason_label: str
    department: str
    reported_on: date | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "message": self.message or None,
            "waiting_reason": self.waiting_reason or None,
            "waiting_reason_label": self.waiting_reason_label or None,
            "department": self.department or None,
            "reported_on": self.reported_on,
        }


@dataclass(frozen=True)
class Answer:
    """Antwort der Verwaltung als Text, als Dokument oder beides."""

    answered_on: date | None
    text: str
    #: Dateiname des Dokuments; leer ohne Dokument
    document: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "answered_on": self.answered_on,
            "text": self.text or None,
            "document": self.document or None,
        }


@dataclass(frozen=True)
class Processing:
    """
    Bearbeitung in der Verwaltung (Issue #1769). Nennt nur Organisationseinheiten, nie Personen, und nichts Internes.
    Wie viel davon hinausgeht, legt die Verwaltung fest; was sie nicht zeigt, ist leer.
    """

    lead_department: str = ""
    assigned_on: date | None = None
    stations: tuple[DepartmentStation, ...] = ()
    progress: Progress | None = None
    response_due: date | None = None
    expected_on: date | None = None
    overdue: bool = False
    answer: Answer | None = None

    @property
    def current(self) -> tuple[str, ...]:
        """Wo der Antrag gerade liegt: die Ämter an der Reihe, sonst das federführende; mit der Antwort nirgends."""
        if self.answer is not None:
            return ()
        aktiv = tuple(station.department for station in self.stations if station.active)
        return aktiv or ((self.lead_department,) if self.lead_department else ())

    def as_dict(self) -> dict[str, Any]:
        return {
            "lead_department": self.lead_department or None,
            "assigned_on": self.assigned_on,
            "current": list(self.current),
            "stations": [station.as_dict() for station in self.stations],
            "progress": self.progress.as_dict() if self.progress else None,
            "response_due": self.response_due,
            "expected_on": self.expected_on,
            "overdue": self.overdue,
            "answer": self.answer.as_dict() if self.answer else None,
        }


@dataclass(frozen=True)
class Feedback:
    """Rückmeldestand eines Antrags: Eingang, Bearbeitung, Vorlage, Beratungsfolge, Beschluss."""

    application_id: str
    application_reference: str
    application_status: str
    application_status_label: str
    submitted_at: datetime | None
    received_at: datetime | None
    tenant_name: str
    reference_label: str
    converted: bool
    paper_public: bool
    paper_reference: str
    stations: tuple[Station, ...]
    decision: Decision | None
    #: Bearbeitung in der Verwaltung; ``None``, solange es dazu nichts zu zeigen gibt
    processing: Processing | None = None

    @property
    def public_stations(self) -> tuple[Station, ...]:
        return tuple(station for station in self.stations if station.public)

    @property
    def display_reference(self) -> str:
        """Drucksachennummer, sonst Eingangsnummer – für Überschriften und Benachrichtigungen."""
        return self.paper_reference or self.application_reference

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.application_id,
            "tenant_name": self.tenant_name,
            "reference": self.application_reference,
            "status": self.application_status,
            "status_label": self.application_status_label,
            "submitted_at": self.submitted_at,
            "received_at": self.received_at,
            "paper": {
                "converted": self.converted,
                "public": self.paper_public,
                "reference": self.paper_reference or None,
                "reference_label": self.reference_label,
            },
            "stations": [station.as_dict() for station in self.stations],
            "decision": self.decision.as_dict() if self.decision else None,
            "processing": self.processing.as_dict() if self.processing else None,
        }
