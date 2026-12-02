"""
OParl Database Models for Ingestor

SQLAlchemy models for OParl entities. These mirror the API models
to ensure database compatibility while keeping the ingestor self-contained.
"""

import datetime as dt
import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Base class for all OParl models."""

    pass


class OParlSource(Base):
    """A registered OParl data source (e.g., a city's RIS API)."""

    __tablename__ = "oparl_sources"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255))
    url: Mapped[str] = mapped_column(Text, unique=True)
    contact_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    contact_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    website: Mapped[str | None] = mapped_column(String(1000), nullable=True)

    # Sync configuration; neue Quellen sind inaktiv, bis sie im Admin aktiviert sind (Issue #555, upsert_source)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    last_sync: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_full_sync: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Aktualität (Issue #556): letzter vollständig erfolgreicher Abgleich bzw. Vollabgleich, ohne Lücke
    last_successful_sync: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_successful_full_sync: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sync_config: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    # User-Agent je Quelle (Issue #123); leer = Standard aus settings.user_agent
    user_agent: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Betriebsmonitor (Django-Admin): Fehlerstatus, bei Erfolg zurückgesetzt
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Fehlerklasse des letzten Fehlers: "ua_blocked", "server_error_series" oder NULL (Issue #123)
    last_error_kind: Mapped[str | None] = mapped_column(String(40), nullable=True)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    # Erkannte OParl-Version der Quelle ("1.0"/"1.1"), von der Autodiscovery
    # gesetzt (Issue #122). NULL = noch nicht erkannt.
    oparl_version: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # Raw OParl data
    raw_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    bodies: Mapped[list["OParlBody"]] = relationship(back_populates="source", cascade="all, delete-orphan")


class OParlBody(Base):
    """A body/municipality (Kommune/Körperschaft)."""

    __tablename__ = "oparl_bodies"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    external_id: Mapped[str] = mapped_column(Text, unique=True, index=True)
    source_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("oparl_sources.id"))

    name: Mapped[str] = mapped_column(String(255))
    short_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    website: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    license: Mapped[str | None] = mapped_column(Text, nullable=True)
    license_valid_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    classification: Mapped[str | None] = mapped_column(String(100), nullable=True)

    # List URLs for fetching
    organization_list_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    person_list_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    meeting_list_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    paper_list_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    membership_list_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    agenda_item_list_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    file_list_url: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Sync tracking
    last_sync: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Sichtbarkeit im Portal (Django-Spalte, im Admin gepflegt). Der Ingestor setzt sie nur beim Anlegen einer
    # Kommune, und zwar auf false, bei der eigenen Session-Schnittstelle eines Mandanten auf true (Issue #555/#869,
    # upsert_body, lists_new_bodies); der DB-Default true stammt aus Django.
    is_listed: Mapped[bool] = mapped_column(Boolean, server_default="true")

    # Tombstone: Quelle hat das Objekt geloescht (deleted:true) --
    # wir loeschen nie physisch, sondern markieren nur (Issue #17)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Grund der Markierung (Issue #524): quelle_geloescht, zurueckgenommen, nichtoeffentlich, datenschutz
    deletion_reason: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # OParl timestamps
    oparl_created: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    oparl_modified: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Letzte Änderung mit Ereignis (``modified`` ohne Zeitstempel der Quelle, Issue #1229)
    public_modified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Raw OParl data
    raw_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    source: Mapped["OParlSource"] = relationship(back_populates="bodies")
    meetings: Mapped[list["OParlMeeting"]] = relationship(back_populates="body", cascade="all, delete-orphan")
    papers: Mapped[list["OParlPaper"]] = relationship(back_populates="body", cascade="all, delete-orphan")
    persons: Mapped[list["OParlPerson"]] = relationship(back_populates="body", cascade="all, delete-orphan")
    organizations: Mapped[list["OParlOrganization"]] = relationship(back_populates="body", cascade="all, delete-orphan")
    locations: Mapped[list["OParlLocation"]] = relationship(back_populates="body", cascade="all, delete-orphan")
    legislative_terms: Mapped[list["OParlLegislativeTerm"]] = relationship(
        back_populates="body", cascade="all, delete-orphan"
    )


class OParlMeeting(Base):
    """A meeting (Sitzung)."""

    __tablename__ = "oparl_meetings"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    external_id: Mapped[str] = mapped_column(Text, unique=True, index=True)
    body_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("oparl_bodies.id"))

    name: Mapped[str | None] = mapped_column(String(500), nullable=True)
    meeting_state: Mapped[str | None] = mapped_column(String(100), nullable=True)
    cancelled: Mapped[bool] = mapped_column(Boolean, default=False)

    start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    location_name: Mapped[str | None] = mapped_column(String(500), nullable=True)
    location_address: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Genehmigung der Niederschrift (Erweiterung mandari:protocolApproval, Issue #525)
    protocol_approval_mode: Mapped[str | None] = mapped_column(String(20), nullable=True)
    protocol_approved_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    protocol_approved_in_external_id: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Tombstone: Quelle hat das Objekt geloescht (deleted:true) --
    # wir loeschen nie physisch, sondern markieren nur (Issue #17)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Grund der Markierung (Issue #524): quelle_geloescht, zurueckgenommen, nichtoeffentlich, datenschutz
    deletion_reason: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # OParl timestamps
    oparl_created: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    oparl_modified: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Letzte Änderung mit Ereignis (``modified`` ohne Zeitstempel der Quelle, Issue #1229)
    public_modified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Raw OParl data
    raw_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    body: Mapped["OParlBody"] = relationship(back_populates="meetings")
    agenda_items: Mapped[list["OParlAgendaItem"]] = relationship(back_populates="meeting", cascade="all, delete-orphan")
    files: Mapped[list["OParlFile"]] = relationship(back_populates="meeting", cascade="all, delete-orphan")


class OParlPaper(Base):
    """A paper/document (Vorlage/Vorgang)."""

    __tablename__ = "oparl_papers"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    external_id: Mapped[str] = mapped_column(Text, unique=True, index=True)
    body_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("oparl_bodies.id"))

    name: Mapped[str | None] = mapped_column(String(500), nullable=True)
    reference: Mapped[str | None] = mapped_column(String(100), nullable=True)
    paper_type: Mapped[str | None] = mapped_column(String(100), nullable=True)

    # dt.date statt date: Das Attribut heißt selbst "date" und verdeckt im Klassenrumpf den Typ. Python 3.14
    # wertet Annotationen erst später aus und fände dann die Spalte statt des Typs (SQLAlchemy 2.1 warnt davor).
    date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)

    # Tombstone: Quelle hat das Objekt geloescht (deleted:true) --
    # wir loeschen nie physisch, sondern markieren nur (Issue #17)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Grund der Markierung (Issue #524): quelle_geloescht, zurueckgenommen, nichtoeffentlich, datenschutz
    deletion_reason: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # OParl timestamps
    oparl_created: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    oparl_modified: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Letzte Änderung mit Ereignis (``modified`` ohne Zeitstempel der Quelle, Issue #1229)
    public_modified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Raw OParl data
    raw_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    # AI-enhanced fields
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Begleitfelder der Zusammenfassung (Django verwaltet). Der Ingestor schreibt sie nur, wenn er die Zusammenfassung
    # verwirft, weil die Quelle eine Anlage löscht (``DatabaseStorage.mark_entity_deleted``); beim Anlegen gelten die
    # Standardwerte der Datenbank
    summary_hinweis: Mapped[str] = mapped_column(String(300), server_default="")
    summary_einfach: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary_stand: Mapped[str] = mapped_column(String(64), server_default="")
    summary_prompt_fassung: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    # Finanzcheck (Django verwaltet, Issue #1513): der Ingestor setzt ihn nur zurück, wie die Zusammenfassung
    # ``none_as_null``: ``None`` schreibt SQL-NULL, nicht JSON-``null`` (die Anwendung sucht ``finanzcheck IS NULL``)
    finanzcheck: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    locations: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    # Georeferenzierung (Django verwaltet, Ingestor setzt Default)
    georef_status: Mapped[str] = mapped_column(String(20), server_default="pending", default="pending")

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    body: Mapped["OParlBody"] = relationship(back_populates="papers")
    files: Mapped[list["OParlFile"]] = relationship(back_populates="paper", cascade="all, delete-orphan")
    consultations: Mapped[list["OParlConsultation"]] = relationship(
        back_populates="paper", cascade="all, delete-orphan"
    )


class OParlPerson(Base):
    """A person (council member)."""

    __tablename__ = "oparl_persons"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    external_id: Mapped[str] = mapped_column(Text, unique=True, index=True)
    body_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("oparl_bodies.id"))

    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    family_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    given_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    title: Mapped[str | None] = mapped_column(String(100), nullable=True)
    gender: Mapped[str | None] = mapped_column(String(50), nullable=True)
    email: Mapped[str | None] = mapped_column(String(254), nullable=True)  # wie Django EmailField
    phone: Mapped[str | None] = mapped_column(String(100), nullable=True)

    # Tombstone: Quelle hat das Objekt geloescht (deleted:true) --
    # wir loeschen nie physisch, sondern markieren nur (Issue #17)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Grund der Markierung (Issue #524): quelle_geloescht, zurueckgenommen, nichtoeffentlich, datenschutz
    deletion_reason: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # OParl timestamps
    oparl_created: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    oparl_modified: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Letzte Änderung mit Ereignis (``modified`` ohne Zeitstempel der Quelle, Issue #1229)
    public_modified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Raw OParl data
    raw_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    body: Mapped["OParlBody"] = relationship(back_populates="persons")
    memberships: Mapped[list["OParlMembership"]] = relationship(back_populates="person", cascade="all, delete-orphan")


class OParlOrganization(Base):
    """An organization (Gremium/Fraktion)."""

    __tablename__ = "oparl_organizations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    external_id: Mapped[str] = mapped_column(Text, unique=True, index=True)
    body_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("oparl_bodies.id"))

    name: Mapped[str | None] = mapped_column(String(500), nullable=True)
    short_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    organization_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    classification: Mapped[str | None] = mapped_column(String(100), nullable=True)
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    website: Mapped[str | None] = mapped_column(String(1000), nullable=True)

    # Tombstone: Quelle hat das Objekt geloescht (deleted:true) --
    # wir loeschen nie physisch, sondern markieren nur (Issue #17)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Grund der Markierung (Issue #524): quelle_geloescht, zurueckgenommen, nichtoeffentlich, datenschutz
    deletion_reason: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # OParl timestamps
    oparl_created: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    oparl_modified: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Letzte Änderung mit Ereignis (``modified`` ohne Zeitstempel der Quelle, Issue #1229)
    public_modified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Raw OParl data
    raw_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    body: Mapped["OParlBody"] = relationship(back_populates="organizations")
    memberships: Mapped[list["OParlMembership"]] = relationship(
        back_populates="organization", cascade="all, delete-orphan"
    )


class OParlAgendaItem(Base):
    """An agenda item (Tagesordnungspunkt)."""

    __tablename__ = "oparl_agenda_items"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    external_id: Mapped[str] = mapped_column(Text, unique=True, index=True)
    meeting_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("oparl_meetings.id"))

    number: Mapped[str | None] = mapped_column(String(50), nullable=True)
    order: Mapped[int | None] = mapped_column(Integer, nullable=True)
    name: Mapped[str | None] = mapped_column(Text, nullable=True)
    public: Mapped[bool] = mapped_column(Boolean, default=True)
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolution_text: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Beschlussfassung (Erweiterungen mandari:vote, mandari:rollCall, mandari:resolutionNumber,
    # mandari:implementation; Issue #525)
    resolution_number: Mapped[str | None] = mapped_column(String(100), nullable=True)
    vote_method: Mapped[str | None] = mapped_column(String(20), nullable=True)
    vote_result: Mapped[str | None] = mapped_column(String(20), nullable=True)
    votes_yes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    votes_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    votes_abstain: Mapped[int | None] = mapped_column(Integer, nullable=True)
    roll_call: Mapped[list[dict[str, str]] | None] = mapped_column(JSONB, nullable=True)
    implementation_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    implementation_deadline: Mapped[date | None] = mapped_column(Date, nullable=True)
    implementation_public_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    implementation_modified: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Tombstone: Quelle hat das Objekt geloescht (deleted:true) --
    # wir loeschen nie physisch, sondern markieren nur (Issue #17)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Grund der Markierung (Issue #524): quelle_geloescht, zurueckgenommen, nichtoeffentlich, datenschutz
    deletion_reason: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # OParl timestamps
    oparl_created: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    oparl_modified: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Letzte Änderung mit Ereignis (``modified`` ohne Zeitstempel der Quelle, Issue #1229)
    public_modified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Raw OParl data
    raw_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    meeting: Mapped["OParlMeeting"] = relationship(back_populates="agenda_items")


class OParlFileBlob(Base):
    """Inhalt einer Datei in der Ablage nach SHA-256 (Django: ``OParlFileBlob``, Issue #788)."""

    __tablename__ = "oparl_file_blobs"

    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    size: Mapped[int] = mapped_column(BigInteger)
    ref_count: Mapped[int] = mapped_column(Integer, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    orphaned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    remote_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OParlFile(Base):
    """A file/document attachment."""

    __tablename__ = "oparl_files"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    external_id: Mapped[str] = mapped_column(Text, unique=True, index=True)
    body_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("oparl_bodies.id"), nullable=True)
    paper_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("oparl_papers.id"), nullable=True)
    meeting_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("oparl_meetings.id"), nullable=True)
    # Tagesordnungspunkt, an dem die Datei hängt (``auxiliaryFile``/``resolutionFile`` am AgendaItem, Rückverweis
    # ``File.agendaItem``); Django-Migration insight_core 0074. Die Sitzung steht dann zusätzlich in ``meeting_id``.
    agenda_item_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("oparl_agenda_items.id"), nullable=True, index=True
    )

    name: Mapped[str | None] = mapped_column(String(500), nullable=True)
    file_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    mime_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    access_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    download_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    file_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Local storage
    local_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Ablage nach SHA-256 (Django-verwaltet, Issue #786/#788): Zustand, gemessene Größe und Inhalt der Kopie.
    # Der Ingestor setzt sie nur beim Ablegen (attach_file_blob), nie im Upsert (ENRICHMENT_FIELDS).
    local_status: Mapped[str] = mapped_column(String(20), server_default="none")
    local_cached_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    local_error: Mapped[str] = mapped_column(String(500), server_default="")
    local_size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Abruf (Django, Issue #919, hub/ris/abruf.py): Fehlschläge in Folge, nächster Versuch, Fehlercode. Nur
    # Standard der Datenbank; der Ingestor setzt sie nur beim Ablegen zurück (attach_file_blob), nie im Upsert.
    fetch_attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    fetch_next_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    fetch_error: Mapped[str] = mapped_column(String(40), server_default="")
    blob_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("oparl_file_blobs.sha256"), nullable=True, index=True
    )
    text_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    sha256_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Text extraction tracking (managed by Django, populated here with defaults)
    text_extraction_status: Mapped[str] = mapped_column(String(20), default="pending", server_default="pending")
    text_extraction_method: Mapped[str | None] = mapped_column(String(20), nullable=True)
    text_extraction_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    text_extracted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Abgebrochene Versuche und Beginn der laufenden Bearbeitung (Issue #817, Django-Migration insight_core 0047).
    # Nur Standard der Datenbank: Upserts und ältere Ingestor-Images schreiben die Spalten nie.
    text_extraction_attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    text_extraction_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Herkunft des Texts (Django, Issue #919, Migration insight_core 0059): Inhalt (SHA-256) und Version der
    # Texterkennung. Schreibt nur der Auftrag file.extract_text der Anwendung.
    text_source_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    text_extraction_version: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # Texterkennung in zwei Stufen (Django, Issue #1107, Migration insight_core 0061): Inhalt, dessen Textebene nicht
    # reicht. Schreibt nur der Auftrag file.read_text_layer der Anwendung.
    text_ocr_needed_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Tombstone: Quelle hat das Objekt geloescht (deleted:true) --
    # wir loeschen nie physisch, sondern markieren nur (Issue #17)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Grund der Markierung (Issue #524): quelle_geloescht, zurueckgenommen, nichtoeffentlich, datenschutz
    deletion_reason: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # Löschabgleich (Django, Issue #787): Download-Adresse liefert 404/410 -> gesperrt. Der Ingestor
    # erkennt dann keinen Text und nimmt die Datei nicht in den Suchindex.
    source_missing_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # OParl timestamps
    oparl_created: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    oparl_modified: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Letzte Änderung mit Ereignis (``modified`` ohne Zeitstempel der Quelle, Issue #1229)
    public_modified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Raw OParl data
    raw_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    paper: Mapped["OParlPaper | None"] = relationship(back_populates="files")
    meeting: Mapped["OParlMeeting | None"] = relationship(back_populates="files")


class OParlLocation(Base):
    """A location."""

    __tablename__ = "oparl_locations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    external_id: Mapped[str] = mapped_column(Text, unique=True, index=True)
    body_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("oparl_bodies.id"), nullable=True)

    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    street_address: Mapped[str | None] = mapped_column(String(500), nullable=True)
    room: Mapped[str | None] = mapped_column(String(255), nullable=True)
    postal_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    locality: Mapped[str | None] = mapped_column(String(255), nullable=True)
    geojson: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    # Tombstone: Quelle hat das Objekt geloescht (deleted:true) --
    # wir loeschen nie physisch, sondern markieren nur (Issue #17)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Grund der Markierung (Issue #524): quelle_geloescht, zurueckgenommen, nichtoeffentlich, datenschutz
    deletion_reason: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # OParl timestamps
    oparl_created: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    oparl_modified: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Letzte Änderung mit Ereignis (``modified`` ohne Zeitstempel der Quelle, Issue #1229)
    public_modified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Raw OParl data
    raw_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    body: Mapped["OParlBody | None"] = relationship(back_populates="locations")


class OParlConsultation(Base):
    """A consultation."""

    __tablename__ = "oparl_consultations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    external_id: Mapped[str] = mapped_column(Text, unique=True, index=True)
    body_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("oparl_bodies.id"), nullable=True)
    paper_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("oparl_papers.id"), nullable=True)

    paper_external_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    meeting_external_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    agenda_item_external_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Sitzung und Tagesordnungspunkt hat der Abgleich über den Titel der Vorlage abgeleitet, die Quelle nennt sie
    #: (noch) nicht (Issue #1578, ``src/sync/beratungen_per_titel.py``)
    agenda_item_inferred: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    role: Mapped[str | None] = mapped_column(String(255), nullable=True)
    authoritative: Mapped[bool] = mapped_column(Boolean, default=False)

    # Tombstone: Quelle hat das Objekt geloescht (deleted:true) --
    # wir loeschen nie physisch, sondern markieren nur (Issue #17)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Grund der Markierung (Issue #524): quelle_geloescht, zurueckgenommen, nichtoeffentlich, datenschutz
    deletion_reason: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # OParl timestamps
    oparl_created: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    oparl_modified: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Letzte Änderung mit Ereignis (``modified`` ohne Zeitstempel der Quelle, Issue #1229)
    public_modified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Raw OParl data
    raw_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    paper: Mapped["OParlPaper | None"] = relationship(back_populates="consultations")


class OParlMembership(Base):
    """A membership (Person in Organization)."""

    __tablename__ = "oparl_memberships"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    external_id: Mapped[str] = mapped_column(Text, unique=True, index=True)
    # NOT NULL wie in Django (Schema-Contract): Mitgliedschaften ohne Person oder Gremium werden
    # in database.py vor dem INSERT verworfen.
    person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("oparl_persons.id"), nullable=False)
    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("oparl_organizations.id"), nullable=False)

    role: Mapped[str | None] = mapped_column(String(255), nullable=True)
    voting_right: Mapped[bool] = mapped_column(Boolean, default=True)
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    # Tombstone: Quelle hat das Objekt geloescht (deleted:true) --
    # wir loeschen nie physisch, sondern markieren nur (Issue #17)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Grund der Markierung (Issue #524): quelle_geloescht, zurueckgenommen, nichtoeffentlich, datenschutz
    deletion_reason: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # OParl timestamps
    oparl_created: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    oparl_modified: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Letzte Änderung mit Ereignis (``modified`` ohne Zeitstempel der Quelle, Issue #1229)
    public_modified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Raw OParl data
    raw_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    person: Mapped["OParlPerson | None"] = relationship(back_populates="memberships")
    organization: Mapped["OParlOrganization | None"] = relationship(back_populates="memberships")


class OParlLegislativeTerm(Base):
    """A legislative term (Wahlperiode)."""

    __tablename__ = "oparl_legislative_terms"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    external_id: Mapped[str] = mapped_column(Text, unique=True, index=True)
    body_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("oparl_bodies.id"), nullable=True)

    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    # Tombstone: Quelle hat das Objekt geloescht (deleted:true) --
    # wir loeschen nie physisch, sondern markieren nur (Issue #17)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Grund der Markierung (Issue #524): quelle_geloescht, zurueckgenommen, nichtoeffentlich, datenschutz
    deletion_reason: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # OParl timestamps
    oparl_created: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    oparl_modified: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Letzte Änderung mit Ereignis (``modified`` ohne Zeitstempel der Quelle, Issue #1229)
    public_modified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Raw OParl data
    raw_json: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    body: Mapped["OParlBody | None"] = relationship(back_populates="legislative_terms")


#: Geteilte Wahlperioden (Issue #1453): weitere Kommunen derselben Quelle je Wahlperiode. Die Tabelle legt Django an
#: (``OParlLegislativeTerm.shared_bodies``); der Ingestor schreibt sie per SQL (``upsert_legislative_term``).
oparl_legislative_terms_shared_bodies = Table(
    "oparl_legislative_terms_shared_bodies",
    Base.metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("oparllegislativeterm_id", UUID(as_uuid=True), ForeignKey("oparl_legislative_terms.id"), nullable=False),
    Column("oparlbody_id", UUID(as_uuid=True), ForeignKey("oparl_bodies.id"), nullable=False),
    UniqueConstraint("oparllegislativeterm_id", "oparlbody_id"),
)


class JournalEvent(Base):
    """
    Eine Zeile im Journal der Ereignistechnik (``events_event``, Django-App ``apps.events``).

    Der Ingestor schreibt Ereignisse in derselben Transaktion wie die Datenänderung
    (``src/storage/events.py``, ``docs/adr/20260929-ereignistechnik-postgres.md``). Er kennt nur die
    Spalten der Hülle. ``seq`` (Folgenummer, vergibt der Sequenzierer nach dem Commit), ``xid``
    (Transaktionskennung) und ``recorded_at`` setzt die Datenbank bzw. der Sequenzierer; sie fehlen
    hier mit Absicht, damit der Ingestor sie nie schreiben kann.
    """

    __tablename__ = "events_event"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), unique=True)
    type: Mapped[str] = mapped_column(Text)
    version: Mapped[int] = mapped_column(SmallInteger)
    aggregate_type: Mapped[str] = mapped_column(Text)
    aggregate_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    # session:<uuid>, org:<uuid> oder source:<uuid>; der Ingestor schreibt source:<Kennung der Quelle>
    tenant_ref: Mapped[str] = mapped_column(Text)
    body_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    visibility: Mapped[str] = mapped_column(Text)
    operation: Mapped[str] = mapped_column(Text, server_default="upsert")
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    correlation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    causation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    # nur Kennungen, Codes und Namen geänderter Felder, nie Inhalte
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
