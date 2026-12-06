# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rückmeldestand eines eingereichten Antrags: Vertrag zwischen Session und Work (Issues #316, #542, #1590).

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
class Feedback:
    """Rückmeldestand eines Antrags: Eingang, Vorlage, Beratungsfolge, Beschluss."""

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
        }
