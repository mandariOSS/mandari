"""
OParl Entity Models

Pydantic models for all OParl entity types.
Date-only fields (start_date, end_date, Paper.date) use `date` type
to match the OParl spec and Django DateField columns.
"""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Any

from pydantic import Field

from .base import ProcessedEntity


class ProcessedBody(ProcessedEntity):
    """Processed OParl Body."""

    LAENGEN = {"name": 255, "short_name": 100, "website": 1000, "classification": 100}

    name: str = "Unknown"
    short_name: str | None = None
    website: str | None = None
    license: str | None = None
    classification: str | None = None

    # List URLs for fetching
    organization_list_url: str | None = None
    person_list_url: str | None = None
    meeting_list_url: str | None = None
    paper_list_url: str | None = None
    membership_list_url: str | None = None
    location_list_url: str | None = None
    agenda_item_list_url: str | None = None
    consultation_list_url: str | None = None
    file_list_url: str | None = None
    legislative_term_list_url: str | None = None


class ProcessedMeeting(ProcessedEntity):
    """Processed OParl Meeting."""

    LAENGEN = {"name": 500, "meeting_state": 100, "location_name": 500}

    name: str | None = None
    meeting_state: str | None = None
    cancelled: bool = False
    start: dt.datetime | None = None
    end: dt.datetime | None = None
    location_external_id: str | None = None
    location_name: str | None = None
    location_address: str | None = None
    # Genehmigung der Niederschrift (Erweiterung ``mandari:protocolApproval``): Spalten des RIS-Bestands
    # aus ``mandari_oparl.extensions.meeting_columns`` (Issue #525)
    protocol_approval: dict[str, Any] = Field(default_factory=dict)


class ProcessedPaper(ProcessedEntity):
    """Processed OParl Paper."""

    LAENGEN = {"name": 500, "reference": 100, "paper_type": 100}

    name: str | None = None
    reference: str | None = None
    paper_type: str | None = None
    date: dt.date | None = None

    # OParl `location` references (external IDs). Embedded location objects
    # are additionally appended to nested_entities for upserting.
    location_external_ids: list[str] = Field(default_factory=list)


class ProcessedPerson(ProcessedEntity):
    """Processed OParl Person."""

    LAENGEN = {
        "name": 255,
        "family_name": 255,
        "given_name": 255,
        "title": 100,
        "gender": 50,
        "email": 254,
        "phone": 100,
    }

    name: str | None = None
    family_name: str | None = None
    given_name: str | None = None
    title: str | None = None
    gender: str | None = None
    email: str | None = None
    phone: str | None = None


class ProcessedOrganization(ProcessedEntity):
    """Processed OParl Organization."""

    LAENGEN = {"name": 500, "short_name": 100, "organization_type": 100, "classification": 100, "website": 1000}

    name: str | None = None
    short_name: str | None = None
    organization_type: str | None = None
    classification: str | None = None
    start_date: dt.date | None = None
    end_date: dt.date | None = None
    website: str | None = None


class ProcessedAgendaItem(ProcessedEntity):
    """Processed OParl AgendaItem."""

    LAENGEN = {"number": 50}
    # Unlesbar heißt nicht öffentlich: Im Zweifel erscheint ein Punkt nicht
    BEI_UNLESBAR = {"public": False}

    number: str | None = None
    order: Annotated[int, Field(ge=-(2**31), lt=2**31)] | None = None
    name: str | None = None
    public: bool = True
    result: str | None = None
    # ``result`` stammt aus dem Text des Beschlusses, nicht aus der Angabe der Quelle (``beschlussdatei``)
    result_from_file: bool = False
    resolution_text: str | None = None
    meeting_external_id: str | None = None
    # Beschlussfassung (Erweiterungen ``mandari:vote``, ``mandari:rollCall``, ``mandari:resolutionNumber``,
    # ``mandari:implementation``): Spalten aus ``mandari_oparl.extensions.agenda_item_columns`` (Issue #525)
    decision: dict[str, Any] = Field(default_factory=dict)


class ProcessedFile(ProcessedEntity):
    """Processed OParl File."""

    LAENGEN = {"name": 500, "file_name": 255, "mime_type": 100, "access_url": 1000, "download_url": 1000}

    name: str | None = None
    file_name: str | None = None
    mime_type: str | None = None
    size: int | None = None
    access_url: str | None = None
    download_url: str | None = None
    date: dt.datetime | None = None

    # Back-references (from standalone files fetched via /files endpoint)
    # OParl spec: File objects contain 'paper' and 'meeting' arrays
    # when fetched individually (not embedded)
    paper_external_ids: list[str] = Field(default_factory=list)
    meeting_external_ids: list[str] = Field(default_factory=list)
    # OParl 1.1: Tagesordnungspunkte, an denen die Datei hängt (``agendaItem``)
    agenda_item_external_ids: list[str] = Field(default_factory=list)


class ProcessedLocation(ProcessedEntity):
    """Processed OParl Location."""

    LAENGEN = {"street_address": 500, "room": 255, "postal_code": 20, "locality": 255}

    description: str | None = None
    street_address: str | None = None
    room: str | None = None
    postal_code: str | None = None
    locality: str | None = None
    geojson: dict[str, Any] | None = None


class ProcessedConsultation(ProcessedEntity):
    """Processed OParl Consultation."""

    LAENGEN = {"role": 255}

    paper_external_id: str | None = None
    meeting_external_id: str | None = None
    agenda_item_external_id: str | None = None
    role: str | None = None
    authoritative: bool = False


class ProcessedMembership(ProcessedEntity):
    """Processed OParl Membership."""

    LAENGEN = {"role": 255}

    person_external_id: str | None = None
    organization_external_id: str | None = None
    role: str | None = None
    voting_right: bool = True
    start_date: dt.date | None = None
    end_date: dt.date | None = None


class ProcessedLegislativeTerm(ProcessedEntity):
    """Processed OParl LegislativeTerm."""

    LAENGEN = {"name": 255}

    name: str | None = None
    start_date: dt.date | None = None
    end_date: dt.date | None = None
