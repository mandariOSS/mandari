"""
PostgreSQL Storage for OParl Data

High-performance async database operations with proper upsert support.
Uses PostgreSQL ON CONFLICT for efficient insert-or-update operations.
"""

import contextlib
import logging
import os
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from datetime import date as date_type
from functools import lru_cache
from pathlib import Path
from typing import Any, Final
from uuid import UUID

from mandari_dokumente import MAX_TEXT_CHARS, personenbezug, truncation_note
from mandari_oparl import (
    IdBases,
    ProcessedAgendaItem,
    ProcessedBody,
    ProcessedConsultation,
    ProcessedFile,
    ProcessedLegislativeTerm,
    ProcessedLocation,
    ProcessedMeeting,
    ProcessedMembership,
    ProcessedOrganization,
    ProcessedPaper,
    ProcessedPerson,
)
from mandari_oparl.ergebnistext import DERIVED_AGENDA_ITEM_COLUMNS
from mandari_oparl.extensions import AGENDA_ITEM_COLUMNS, MEETING_COLUMNS
from mandari_oparl.utils import parse_datetime
from sqlalchemy import Text, and_, bindparam, case, func, literal, literal_column, or_, select, text, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased
from sqlalchemy.sql import ClauseElement, visitors

from src.client.filter_notes import (
    LEGACY_HOSTS_KEY,
    MODIFIED_SINCE_CHECK_KEY,
    UNFILTERED_HOSTS_KEY,
    UNFILTERED_LISTS_KEY,
)
from src.client.list_tally import LIST_COUNTS_KEY
from src.client.oparl_compat import RENAMED_MEETING_PREFIX, consultation_agenda_item, consultation_meeting
from src.client.source_options import SourceFetchOptions
from src.config import settings
from src.metrics import metrics
from src.redaction import MaskingConsole
from src.storage import beratungsschritte, events, ris_events
from src.storage.engine import engine_erzeugen
from src.storage.models import (
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlFile,
    OParlFileBlob,
    OParlLegislativeTerm,
    OParlLocation,
    OParlMeeting,
    OParlMembership,
    OParlOrganization,
    OParlPaper,
    OParlPerson,
    OParlSource,
)

console = MaskingConsole()
logger = logging.getLogger(__name__)


# Entity-Typ-Name -> SQLAlchemy-Modell (für generische Lookups, u. a.
# Content-Hash-Diffing und Verschwinde-Erkennung der Scraper-Quellen).
_ENTITY_MODEL_MAP: dict[str, type] = {
    "meeting": OParlMeeting,
    "paper": OParlPaper,
    "person": OParlPerson,
    "organization": OParlOrganization,
    "membership": OParlMembership,
    "location": OParlLocation,
    "agendaitem": OParlAgendaItem,
    "consultation": OParlConsultation,
    "file": OParlFile,
    "legislativeterm": OParlLegislativeTerm,
}


# ========== Bindung an die Quelle ==========
#
# Die Kennung eines Objekts ist die Adresse, die die Quelle liefert, und ``external_id`` ist über alle Quellen
# eindeutig. Eine Quelle schreibt, markiert und verknüpft deshalb nur Objekte, die im Bestand unter einer Kommune
# derselben Quelle stehen: Die Upserts tragen die Bedingung im ON-CONFLICT-Teil, Löschmarkierung und Auflösung von
# Verweisen in ihrem WHERE. Neue Kennungen legt die Quelle unter ihrer eigenen Kommune an.


class ForeignObjectError(Exception):
    """
    Die Kennung steht im Bestand unter einer Kommune einer anderen Quelle; das Objekt wurde nicht geschrieben.

    Der Abgleich überspringt das Objekt (es zählt zu den nicht gespeicherten) und nennt es im Sync-Log unter
    ``foreign``; eingebettete Objekte überspringt der Speicher selbst.
    """

    def __init__(self, entity_type: str, external_id: str) -> None:
        super().__init__(f"{entity_type} {external_id}: Kennung gehört einer anderen Quelle, nicht geschrieben")
        self.entity_type = entity_type
        self.external_id = external_id


#: Zusatz zur Art im Sync-Log (``foreign``): abgewiesene Löschmarkierung bzw. abgewiesener Verweis
FOREIGN_DELETION: Final = " (Löschung)"
FOREIGN_REFERENCE: Final = " (Verweis)"
#: So viele abgewiesene Kennungen je Art nennt das Log in einem Abgleich, danach zählt es nur noch
FOREIGN_IDS_LOGGED: Final = 5

#: Abgewiesene Kennungen des laufenden Abgleichs (Art -> Anzahl), siehe ``start_foreign_rejections``
_foreign_rejections: ContextVar[Counter[str] | None] = ContextVar("ingestor_foreign_rejections", default=None)


def start_foreign_rejections() -> Counter[str]:
    """
    Beginnt die Zählung abgewiesener Kennungen, etwa für den Abgleich einer Kommune: Upserts, Löschmarkierungen und
    Verweise auf Objekte anderer Quellen. Gilt wie die Korrelations-ID der Ereignisse für die laufende asyncio-Aufgabe
    und alle, die sie danach startet. Rückgabe: Art -> Anzahl, für das Sync-Log (``foreign``).
    """
    counts: Counter[str] = Counter()
    _foreign_rejections.set(counts)
    return counts


#: Verweise des laufenden Abgleichs, die sich im Bestand nicht auflösen lassen (Art -> Anzahl), siehe
#: ``start_unresolved_references``
_unresolved_references: ContextVar[Counter[str] | None] = ContextVar("ingestor_unresolved_references", default=None)

#: Arten nicht auflösbarer Verweise im Sync-Log (``unresolved``)
UNRESOLVED_MEETING_ORGANIZATION: Final = "meeting.organization"
UNRESOLVED_MEMBERSHIP_PERSON: Final = "membership.person"
#: Gremienname aus dem öffentlichen Kalender im Rohdatensatz einer Sitzung (``src/sync/gremien_kalender.SCHLUESSEL``);
#: ``upsert_meeting`` behält ihn, wenn der Abgleich die Sitzung neu schreibt
KALENDER_ANGABE: Final = "mandari:gremiumWeb"
UNRESOLVED_MEMBERSHIP_ORGANIZATION: Final = "membership.organization"


def start_unresolved_references() -> Counter[str]:
    """
    Beginnt die Zählung von Verweisen, die sich im Bestand nicht auflösen lassen, etwa für den Abgleich einer Kommune
    (Issue #1441): das Gremium einer Sitzung, das die Quelle nennt, aber nicht ausgibt (gesperrt, HTTP 401), oder
    Person und Gremium einer Mitgliedschaft. Gezählt wird je geschriebenem Objekt; die Sitzung bleibt gespeichert und
    behält den Verweis in den Rohdaten, eine Mitgliedschaft ohne Person oder Gremium wird nicht gespeichert. Gilt
    wie ``start_foreign_rejections`` für die laufende asyncio-Aufgabe und alle, die sie danach startet. Rückgabe:
    Art -> Anzahl, für das Sync-Log (``unresolved``).
    """
    counts: Counter[str] = Counter()
    _unresolved_references.set(counts)
    return counts


def _note_unresolved(kind: str, count: int = 1) -> None:
    """Nicht auflösbare Verweise zählen (nur Art und Anzahl, keine Kennungen)."""
    counts = _unresolved_references.get()
    if counts is not None and count > 0:
        counts[kind] += count


def _note_foreign(kind: str, external_id: str) -> None:
    """Abgewiesene Kennung zählen und die ersten je Art protokollieren (nur Art und Kennung, keine Inhalte)."""
    counts = _foreign_rejections.get()
    seen = 0
    if counts is not None:
        counts[kind] += 1
        seen = counts[kind]
    if seen <= FOREIGN_IDS_LOGGED:
        logger.warning("Kennung einer anderen Quelle abgewiesen (%s): %s", kind, external_id)


def _bodies_of_source_of(body_column: Any, body_id: UUID | None) -> Any:
    """``body_column`` nennt eine Kommune derselben Quelle wie ``body_id``; eine leere Spalte erfüllt das nie."""
    owner = aliased(OParlBody)
    writer = aliased(OParlBody)
    return body_column.in_(
        select(owner.id).join(writer, writer.source_id == owner.source_id).where(writer.id == body_id)
    )


def _row_column(model: type, name: str) -> Any:
    """
    Spalte der Bestandszeile in einer Unterabfrage. Im ON-CONFLICT-Teil eines Upserts bezöge SQLAlchemy die Tabelle
    nicht auf die vorhandene Zeile, sondern nähme sie ein zweites Mal ins FROM der Unterabfrage. PostgreSQL löst den
    Tabellennamen dort auf die vorhandene Zeile auf, in UPDATE und SELECT auf die Zeile der äußeren Abfrage.
    """
    return literal_column(f"{model.__tablename__}.{name}")


@lru_cache(maxsize=2048)
def _owned_by_source_of(model: type, body_id: UUID | None) -> Any:
    """
    Bedingung auf eine Bestandszeile von ``model``: Sie gehört einer Kommune derselben Quelle wie ``body_id``, der
    Kommune des Abgleichs.

    Gebunden wird an die Quelle, nicht an die Kommune: Kommunen einer Quelle teilen sich Objekte (Personen, Orte,
    Dateien), und die Upserts schreiben die Kommune einer vorhandenen Zeile nicht um. Tagesordnungspunkte gehören über
    ihre Sitzung, Mitgliedschaften über ihr Gremium zu einer Kommune. Eine Zeile ohne Kommune gehört keiner Quelle.

    Gemerkt je Objektart und Kommune: Der Ausdruck hängt nur daran, und jedes Objekt eines Abgleichs braucht ihn.
    """
    if model is OParlAgendaItem:
        return (
            select(OParlMeeting.id)
            .where(
                OParlMeeting.id == _row_column(OParlAgendaItem, "meeting_id"),
                _bodies_of_source_of(OParlMeeting.body_id, body_id),
            )
            .exists()
        )
    if model is OParlMembership:
        return (
            select(OParlOrganization.id)
            .where(
                OParlOrganization.id == _row_column(OParlMembership, "organization_id"),
                _bodies_of_source_of(OParlOrganization.body_id, body_id),
            )
            .exists()
        )
    return _bodies_of_source_of(model.body_id, body_id)  # type: ignore[attr-defined]


def keeps_withdrawal(model: type) -> Any:
    """
    Bedingung auf eine Bestandszeile von ``model``: Sie ist aus Datenschutzgründen zurückgenommen
    (``ris_events.REASON_PRIVACY``). Nur die Spalten der Zeile selbst: Im ON-CONFLICT-Teil wertet PostgreSQL sie am
    zuletzt festgeschriebenen Stand aus, auch wenn die Markierung erst während des Upserts gesetzt wurde.
    """
    return and_(model.deleted, model.deletion_reason == ris_events.REASON_PRIVACY)  # type: ignore[attr-defined]


def _withheld(prior: ris_events.Prior | None) -> bool:
    """
    Der Upsert trifft eine aus Datenschutzgründen zurückgenommene Zeile: Er schreibt dann kein Ereignis. Die Markierung
    bleibt stehen (``_tombstone_update``), und ein Ereignis nennte Abnehmern Kennung und Inhalt erneut.
    """
    return prior is not None and prior.withheld


def _tombstone_update(model: type, stmt: Any) -> dict[str, Any]:
    """
    Teil des ``update_set`` jedes Upserts: Löschmarkierung und ``oparl_modified``.

    Liefert die Quelle ein markiertes Objekt wieder regulär, hebt der Abgleich die Markierung auf: Die Quelle hat es
    gelöscht und wieder eingestellt, oder Session hat es zurückgenommen und wieder veröffentlicht. Eine Rücknahme aus
    Datenschutzgründen (``keeps_withdrawal``) setzt dagegen der Betrieb, gerade weil die Quelle das Objekt weiter
    liefert. Sie bleibt, bis der Betrieb sie selbst aufhebt; sonst stünde das Objekt nach dem nächsten Abgleich wieder
    in Portal, Suche und Schnittstelle. Die übrigen Felder folgen weiter der Quelle. ``oparl_modified`` bleibt dabei
    der Zeitpunkt der Rücknahme, damit die Löschmarkierung in den ``modified_since``-Abfragen der eigenen
    OParl-Schnittstelle an ihrer Stelle bleibt.
    """
    held = keeps_withdrawal(model)
    return {
        "oparl_modified": case((held, model.oparl_modified), else_=stmt.excluded.oparl_modified),  # type: ignore[attr-defined]
        "deleted": case((held, model.deleted), else_=False),  # type: ignore[attr-defined]
        "deleted_at": case((held, model.deleted_at), else_=None),  # type: ignore[attr-defined]
        "deletion_reason": case((held, model.deletion_reason), else_=None),  # type: ignore[attr-defined]
    }


def _latest(modified: datetime | None, source_modified: str | None) -> datetime | None:
    """Der jüngere aus gespeichertem ``oparl_modified`` und dem ``modified`` der Quelle in ``raw_json``."""
    parsed = parse_datetime(source_modified) if isinstance(source_modified, str) else None
    if parsed is not None and parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    if modified is not None and modified.tzinfo is None:
        modified = modified.replace(tzinfo=UTC)
    candidates = [moment for moment in (modified, parsed) if moment is not None]
    return max(candidates) if candidates else None


#: Felder der Rohdaten, in denen eine Vorlage bzw. Sitzung ihre Dateien nennt (``DatabaseStorage._still_lists``)
FILE_FIELDS: Final[dict[type, tuple[str, ...]]] = {
    OParlPaper: ("mainFile", "auxiliaryFile"),
    OParlMeeting: ("invitation", "resultsProtocol", "verbatimProtocol", "auxiliaryFile"),
}


def _stamp_update(model: type, update_set: dict[str, Any], *, keep: bool) -> dict[str, Any]:
    """
    ``oparl_modified``, ``public_modified_at`` und ``updated_at`` im ``update_set`` eines Upserts (Issue #1229).

    Die Schnittstelle gibt ``modified`` aus ``oparl_modified`` aus (Zeitstempel der Quelle), ohne ihn aus
    ``public_modified_at``: dem Zeitpunkt, zu dem der Abgleich die Zeile zuletzt mit einem Ereignis geschrieben hat.
    Das Profil Änderungsfeed von kommParl verlangt für jede Änderung von ``modified`` einen Eintrag.

    - Ändert der Upsert nichts, was ein Empfänger erfahren würde (``ris_events.unchanged``, ``keep``), bleiben
      ``oparl_modified`` und ``updated_at`` stehen: Manche Quellen stempeln ``modified`` bei jedem Abruf neu. Eine
      Zeile ohne ``public_modified_at`` (Altbestand) hält das ``modified`` fest, das die Schnittstelle bisher ausgab
      (``updated_at``).
    - Sonst ist ``public_modified_at`` jetzt.

    ``updated_at`` stempeln auch Arbeiten an der Zeile, die nichts an der Ausgabe ändern (Status der Texterkennung,
    Verortung, Löschabgleich); deshalb zählt es für ``modified`` nicht mehr. ``oparl_modified`` bleibt der Zeitstempel
    der Quelle: Der Abgleich vergleicht damit (gestrichene Beratungen, Löschabgleich). Ob er ein Objekt neu schreiben
    muss, vergleicht er mit dem ``modified`` der Quelle in ``raw_json`` (``batch_check_entities_exist``).
    """
    if keep:
        update_set["oparl_modified"] = model.oparl_modified  # type: ignore[attr-defined]
        update_set["public_modified_at"] = func.coalesce(model.public_modified_at, model.updated_at)  # type: ignore[attr-defined]
        update_set["updated_at"] = model.updated_at  # type: ignore[attr-defined]
    else:
        update_set["public_modified_at"] = func.now()
    return update_set


def _insert(model: type, **values: Any) -> tuple[Any, dict[str, Any]]:
    """``INSERT`` eines Upserts und seine Werte, die ``DatabaseStorage._stored_if_same`` mit dem Bestand vergleicht."""
    return pg_insert(model).values(**values), values


#: Spalten im ``update_set``, die allein keinen Schreibvorgang begründen: ohne Änderung bleiben sie stehen
#: (``_stamp_update``)
_STAMPS: Final = frozenset({"oparl_modified", "public_modified_at", "updated_at"})


def _with_values(expression: Any, values: Mapping[str, Any]) -> Any:
    """Ausdruck aus einem ``update_set`` mit den Werten des Upserts statt ``excluded``, für ein einfaches ``SELECT``."""

    def replace_excluded(element: Any, **_: Any) -> Any:
        if getattr(getattr(element, "table", None), "name", None) == "excluded":
            return literal(values[element.key], element.type)
        return None

    # Meist ist es die Spalte selbst; der Durchlauf durch den ganzen Ausdruck ist je Objekt das Teuerste
    direct = replace_excluded(expression)
    return direct if direct is not None else visitors.replacement_traverse(expression, {}, replace_excluded)


#: Abgelöste Kennung eines Tagesordnungspunkts in ``raw_json`` (Umstellung der Kennungen aus Sitzungsseiten,
#: Issue #863). Der Abruf schreibt sie bei jedem Speichern wieder an den Punkt, der Rückweg findet die Zeile daran.
PREVIOUS_ID_FIELD: Final = "mandari:previousId"

#: Beratungen je Abfrage, wenn der Bestand auf die heutige Kennung der Sitzung umgestellt wird
RELINK_PAGE: Final = 500


def agenda_item_consultation_reference(raw: Any) -> str | None:
    """Beratung, die ein Tagesordnungspunkt nennt (``AgendaItem.consultation``: Adresse oder Objekt mit ``id``)."""
    if not isinstance(raw, Mapping):
        return None
    value = raw.get("consultation")
    if isinstance(value, Mapping):
        value = value.get("id")
    return value if isinstance(value, str) and value else None


def _agenda_item_consultation_column() -> Any:
    """Beratung, die ein Tagesordnungspunkt nennt, in SQL: ``consultation`` als Adresse oder Objekt mit ``id``."""
    return func.coalesce(
        OParlAgendaItem.raw_json["consultation"]["id"].astext, OParlAgendaItem.raw_json["consultation"].astext
    )


def _consultation_link_returning() -> tuple[Any, ...]:
    """Spalten, die ein Ereignis zu einer geänderten Zuordnung Beratung → Punkt braucht (``_emit_consultation_*``)."""
    return (
        OParlConsultation.id,
        OParlConsultation.body_id,
        OParlConsultation.raw_json,
        OParlConsultation.paper_id,
        OParlConsultation.paper_external_id,
        OParlConsultation.meeting_external_id,
        OParlConsultation.deletion_reason,
    )


@dataclass(frozen=True)
class PendingConsultationLink:
    """Beratung ohne Tagesordnungspunkt, die ein Punkt derselben Quelle nennt (Nachziehen, Issue #1523)."""

    consultation_external_id: str
    agenda_item_external_id: str
    agenda_item_id: UUID
    meeting_id: UUID
    #: Kommune der Sitzung des Punkts (dieselbe Quelle wie die Beratung)
    body_id: UUID
    source_id: UUID
    source_name: str


#: Beratungen ohne Tagesordnungspunkt, die ein nicht gelöschter Punkt derselben Quelle nennt. Nennen mehrere Punkte
#: dieselbe Beratung, gilt der der jüngsten Sitzung. ``:source`` leer: alle Quellen.
_PENDING_CONSULTATION_LINKS = text(
    "SELECT DISTINCT ON (c.id) c.external_id, ai.external_id, ai.id, m.id, m.body_id, cb.source_id,"
    " coalesce(s.name, '')"
    " FROM oparl_consultations c"
    " JOIN oparl_bodies cb ON cb.id = c.body_id"
    " JOIN oparl_agenda_items ai"
    " ON coalesce(ai.raw_json->'consultation'->>'id', ai.raw_json->>'consultation') = c.external_id"
    " JOIN oparl_meetings m ON m.id = ai.meeting_id"
    " JOIN oparl_bodies mb ON mb.id = m.body_id AND mb.source_id = cb.source_id"
    " LEFT JOIN oparl_sources s ON s.id = cb.source_id"
    " WHERE c.agenda_item_external_id IS NULL AND c.deleted IS NOT TRUE AND ai.deleted IS NOT TRUE"
    " AND (CAST(:source AS uuid) IS NULL OR cb.source_id = CAST(:source AS uuid))"
    " ORDER BY c.id, m.start DESC NULLS LAST, ai.external_id"
)

#: Verweis einer Beratung auf einen umgeschriebenen Tagesordnungspunkt nachziehen (Spalte und ``raw_json``). Über
#: ``raw_json`` nur unter den Beratungen der Sitzung suchen: Beide Spalten haben einen Index, ``raw_json`` nicht. Nur
#: Beratungen derselben Quelle (``:source``) und solche ohne Kommune (Altbestand).
_RENAME_CONSULTATION_REFERENCE = text(
    "UPDATE oparl_consultations SET"
    " agenda_item_external_id = CASE WHEN agenda_item_external_id = :old THEN :new ELSE agenda_item_external_id END,"
    " raw_json = CASE WHEN raw_json->>'agendaItem' = :old"
    " THEN jsonb_set(raw_json, '{agendaItem}', to_jsonb(CAST(:new AS text))) ELSE raw_json END,"
    " updated_at = now()"
    " WHERE (agenda_item_external_id = :old OR (meeting_external_id = :meeting AND raw_json->>'agendaItem' = :old))"
    " AND (body_id IS NULL OR body_id IN (SELECT id FROM oparl_bodies WHERE source_id = :source))"
)


# Columns that are populated by enrichment workers AFTER the initial sync
# (text extraction pipeline, OCR workers, Django georeferencing / AI
# summaries, photo scraping, ...). They must NEVER appear in the
# ON CONFLICT update-set of an OParl upsert, otherwise a routine re-sync
# would silently wipe the workers' results.
#
# Some of these columns only exist in Django's schema (not in the
# ingestor's SQLAlchemy models) — they are listed anyway so the guard
# also catches future model additions.
#: Grund für Dateien, deren Bearbeitung wiederholt abbrach (Worker beendet, meist Speichermangel, Issue #817);
#: Django zählt sie über Status ``failed`` mit Abbruchzähler > 0, nicht über diesen Text.
STALE_GIVE_UP_REASON: Final = "Speichergrenze"

ENRICHMENT_FIELDS: frozenset[str] = frozenset(
    {
        # OParlFile: text extraction / OCR pipeline
        "text_content",
        "text_extraction_status",
        "text_extraction_method",
        "text_extraction_error",
        "text_extracted_at",
        "page_count",
        "text_extraction_attempts",
        "text_extraction_started_at",
        "sha256_hash",
        "local_path",
        "local_status",
        "local_cached_at",
        "local_error",
        "local_size",
        "blob_id",
        # OParlFile: Abruf und Herkunft des Texts (Django-managed, Issue #919, hub/ris/abruf.py)
        "fetch_attempts",
        "fetch_next_at",
        "fetch_error",
        "text_source_sha256",
        "text_extraction_version",
        # OParlFile: Textebene reicht nicht, Datei wartet auf die Erkennung aus dem Bild (Django, Issue #1107)
        "text_ocr_needed_sha256",
        # OParlPaper: AI enrichment + georeferencing (Django-managed)
        "summary",
        "summary_hinweis",
        "summary_einfach",
        "summary_stand",
        "summary_prompt_fassung",
        # OParlPaper: Finanzcheck (Django-managed, Issue #1513)
        "finanzcheck",
        "locations",
        "georef_status",
        # OParlBody: Sichtbarkeit im Portal (Django-managed); der Ingestor setzt sie nur beim Anlegen (Issue #555)
        "is_listed",
        # OParlBody: Django-managed presentation + geo fields
        "display_name",
        "logo",
        "slug",
        # OParlBody: festgeschriebenes Verzeichnis im Dokument-Cache (Django-managed, Issue #373)
        "file_cache_dir",
        "latitude",
        "longitude",
        "bbox_north",
        "bbox_south",
        "bbox_east",
        "bbox_west",
        "osm_relation_id",
        "ags",
        # OParlBody: automatische Geo-Zuordnung (Django-managed, resolve_body_geodata, Issue #351)
        "rgs",
        "is_non_territorial",
        "territory_parent_id",
        "territory_set_manually",
        # OParlBody: person photo scraping configuration (Django-managed)
        "person_photo_url_template",
        "person_photo_id_pattern",
        # OParlPerson: lokal gecachte Fotos (Django-managed, fetch_person_photos)
        "photo",
        "photo_status",
        "photo_fetched_at",
        "photo_error",
    }
)


#: Schlüsselraum der Sperre für neu erkannte Objekte (``pg_advisory_xact_lock`` mit zwei Schlüsseln).
#: Die Form mit zwei Schlüsseln überschneidet sich nicht mit der Form mit einem Schlüssel, die der
#: Scheduler für seine Einzelinstanz-Sperre nimmt (src/scheduler/singleton.py).
_NEW_OBJECT_LOCK_CLASS: Final = 513

#: Schlüssel in ``OParlSource.sync_config``: ``false`` nimmt die Quelle von den Ereignissen aus.
SYNC_CONFIG_EVENTS_KEY: Final = "events_enabled"

#: Schlüssel in ``OParlSource.sync_config``: Kürzel des Session-Mandanten, dessen eigene OParl-Schnittstelle die
#: Quelle ist (gesetzt von ``apps/session/services/insight_service.register_source``).
SYNC_CONFIG_SESSION_TENANT_KEY: Final = "session_tenant"


def lists_new_bodies(sync_config: dict[str, Any]) -> bool:
    """
    Ob neu entdeckte Kommunen dieser Quelle gleich gelistet sind (``is_listed``, Issue #555).

    Nur bei der eigenen Session-Schnittstelle eines Mandanten: Er hat die Veröffentlichung im Bürgerportal selbst
    eingeschaltet, und seine Kommune erscheint dort ohne weiteren Schritt (docs/SESSION_OPARL_API.md), so wie beim
    Spiegel ``insight_sync/session_mirror.py``. Kommunen aller übrigen Quellen bleiben ungelistet, bis wir sie im
    Admin listen.
    """
    return bool(sync_config.get(SYNC_CONFIG_SESSION_TENANT_KEY))


@dataclass(frozen=True)
class _Origin:
    """Herkunft der Ereignisse einer Kommune."""

    #: Quelle der Kommune (Mandant der Hülle, ``source:<uuid>``)
    source_id: UUID | None
    #: Name der Kommune, Label ``source`` der Metrik (wie bei ``mandari_ingestor_entities_synced_total``)
    label: str
    #: ``False``: Die Quelle ist über ``sync_config`` von den Ereignissen ausgenommen.
    events: bool


#: Schlüssel in ``OParlSource.sync_config``: Beginn des letzten vollständig erfolgreichen Abgleichs je Kommune
#: (Kennung der Kommune -> Zeitpunkt in UTC, ISO 8601), Anfang des Änderungsfensters (Issue #1025)
SYNC_CONFIG_BODY_SYNC_STARTED_KEY: Final = "body_sync_started"
#: Schlüssel in ``OParlSource.sync_config``: nicht gespeicherte Objekte, die das Änderungsfenster halten oder
#: zurückgestellt sind, je Kommune (Kennung der Kommune -> Kennung des Objekts -> ``type``, ``since``, ``seen``,
#: ``runs``, ``deferred``; Zeitpunkte in UTC, ``src/sync/orchestrator.py``, ``settle_unstored_holds``)
SYNC_CONFIG_UNSTORED_HOLDS_KEY: Final = "unstored_holds"
#: Schlüssel in ``OParlSource.sync_config``: Listen, deren ``modified`` nachweislich die Uhrzeit trägt (Adresse ->
#: Zeitpunkt des Nachweises). Nur sie bekommen das kurze Änderungsfenster, alle übrigen eines ab Tagesbeginn
#: (Issue #1025).
SYNC_CONFIG_TIMED_LISTS_KEY: Final = "timed_lists"
#: Schlüssel in ``OParlSource.sync_config``: Listen, die es bei der Quelle nicht gibt (Issue #1025) oder die sie nicht
#: freigibt (HTTP 403 für alle Clients, Issue #1086), mit Zeitpunkt der letzten Prüfung und Grund (Adresse ->
#: ``checked_at`` in UTC, ISO 8601, und ``reason``; ältere Einträge: Adresse -> Zeitpunkt)
SYNC_CONFIG_MISSING_LISTS_KEY: Final = "missing_lists"
#: Schlüssel in ``OParlSource.sync_config``: Fortschritt des Vollabgleichs in Zeitscheiben je Liste (Adresse -> Beginn
#: der ersten nicht vollständig gelesenen Scheibe, UTC, ISO 8601; Issue #1033)
SYNC_CONFIG_FULL_SYNC_PROGRESS_KEY: Final = "full_sync_progress"
#: Schlüssel in ``OParlSource.sync_config``: Befund „Server ignoriert den Filter einer Zeitscheibe“ (``checked_at``,
#: ``list``, ``detail``); solange er gilt, läuft der Vollabgleich der Quelle nicht in Zeitscheiben (Issue #1033)
SYNC_CONFIG_SLICE_FILTER_IGNORED_KEY: Final = "full_sync_filter_ignored"
#: Schlüssel in ``OParlSource.sync_config``: Fortsetzung eines am Fensterende abgebrochenen Vollabgleichs je Liste
#: (Adresse -> ``page`` und ``at`` bzw. ``done`` und ``at``; ``src/sync/fortsetzung.py``)
SYNC_CONFIG_FULL_SYNC_RESUME_KEY: Final = "full_sync_resume"
#: Schlüssel in ``OParlSource.sync_config``: optionale Listen, die nach Zeitüberschreitungen ausgesetzt sind (Adresse ->
#: ``failures``, ``until``, ``since``, ``reason``; Issue #1033)
SYNC_CONFIG_SLOW_LISTS_KEY: Final = "slow_lists"
#: Schlüssel in ``OParlSource.sync_config``: Fortschritt innerhalb einer Zeitscheibe des Vollabgleichs je Liste (Adresse
#: -> ``since``, ``until``, ``page``, ``ids``, ``at``; ``src/sync/slices.py``, Issue #1523)
SYNC_CONFIG_FULL_SYNC_SLICE_PAGE_KEY: Final = "full_sync_slice_page"
#: Schlüssel in ``OParlSource.sync_config``: Beratungen, deren Nachladen zuletzt versucht wurde (Kennung -> Zeitpunkt;
#: Issue #1523, ``src/sync/beratungen_nachladen.py``)
SYNC_CONFIG_CONSULTATION_FETCHES_KEY: Final = "beratungen_nachladen_versuche"
#: Schlüssel in ``OParlSource.sync_config``: Stand des Nachladens genannter, aber fehlender Sitzungen und Beratungen je
#: Kommune (``src/sync/luecken_nachladen.py``)
SYNC_CONFIG_GAP_ROUNDS_KEY: Final = "luecken_nachladen_stand"
#: Schlüssel in ``OParlSource.sync_config``: letzte Prüfung der Wahlperiodenliste je Kommune (``legislativeTermList``,
#: Adresse -> ``checked_at`` in UTC, ISO 8601, und ``result``; ``src/sync/wahlperioden.py``, Issue #1453)
SYNC_CONFIG_LEGISLATIVE_TERM_LISTS_KEY: Final = "legislative_term_lists"

#: Beratungen, die Punkte der Sitzungen einer Kommune in einem Zeitraum nennen und die es nicht gibt (Nachladen,
#: Issue #1523); je Beratung die früheste Sitzung
_UNKNOWN_CONSULTATIONS_OF_MEETINGS = text(
    "SELECT ai.raw_json->>'consultation', min(m.start)"
    " FROM oparl_agenda_items ai JOIN oparl_meetings m ON m.id = ai.meeting_id"
    " WHERE m.body_id = :body AND m.start >= :von AND m.start <= :bis"
    " AND ai.deleted IS NOT TRUE AND m.deleted IS NOT TRUE"
    " AND jsonb_typeof(ai.raw_json->'consultation') = 'string'"
    " AND NOT EXISTS (SELECT 1 FROM oparl_consultations c WHERE c.external_id = ai.raw_json->>'consultation')"
    " GROUP BY 1"
)

#: Sitzungen, die Beratungen der Kommune nennen und die es im Bestand nicht gibt, ab der Kennung ``:nach``
#: (``src/sync/luecken_nachladen.py``). Eine als gelöscht markierte Sitzung steht im Bestand und zählt nicht; ebenso
#: wenig eine, die more! rubin nach dem Termin mit ``:vorsatz`` vor der Kennung weiterführt (``ersetzte_sitzungen``).
_UNKNOWN_MEETINGS_OF_CONSULTATIONS = text(
    "SELECT DISTINCT c.meeting_external_id FROM oparl_consultations c"
    " WHERE c.body_id = :body AND c.deleted IS NOT TRUE AND c.meeting_external_id > :nach"
    " AND NOT EXISTS (SELECT 1 FROM oparl_meetings m WHERE m.external_id = c.meeting_external_id)"
    " AND NOT EXISTS (SELECT 1 FROM oparl_meetings n WHERE n.external_id"
    " = regexp_replace(c.meeting_external_id, '([^/]+)$', CAST(:vorsatz AS text) || '\\1'))"
    " ORDER BY 1 LIMIT :hoechstens"
)

#: Beratungen, die Tagesordnungspunkte der Kommune nennen und die es im Bestand nicht gibt, ab der Kennung ``:nach``
_UNKNOWN_CONSULTATIONS_OF_BODY = text(
    "SELECT DISTINCT ai.raw_json->>'consultation'"
    " FROM oparl_agenda_items ai JOIN oparl_meetings m ON m.id = ai.meeting_id"
    " WHERE m.body_id = :body AND ai.deleted IS NOT TRUE AND m.deleted IS NOT TRUE"
    " AND jsonb_typeof(ai.raw_json->'consultation') = 'string' AND ai.raw_json->>'consultation' > :nach"
    " AND NOT EXISTS (SELECT 1 FROM oparl_consultations c WHERE c.external_id = ai.raw_json->>'consultation')"
    " ORDER BY 1 LIMIT :hoechstens"
)

#: Vorlagen und Sitzungen der Kommune, die die Quelle seit ``:seit`` gelöscht hat oder zu denen sie seitdem Beratungen,
#: Punkte oder Dateien gelöscht hat, ab der Kennung ``:nach``; ohne Rücknahmen aus Datenschutzgründen
_DELETED_AT_SOURCE = text(
    "SELECT art, kennung FROM ("
    "SELECT 'paper' AS art, p.external_id AS kennung FROM oparl_papers p WHERE p.body_id = :body"
    " AND p.deleted AND p.deletion_reason = :grund AND p.deleted_at >= :seit"
    " UNION SELECT 'paper', p.external_id FROM oparl_consultations c JOIN oparl_papers p ON p.id = c.paper_id"
    " WHERE c.body_id = :body AND c.deleted AND c.deletion_reason = :grund AND c.deleted_at >= :seit"
    " AND p.deletion_reason IS DISTINCT FROM :datenschutz"
    " UNION SELECT 'paper', p.external_id FROM oparl_files f JOIN oparl_papers p ON p.id = f.paper_id"
    " WHERE f.body_id = :body AND f.deleted AND f.deletion_reason = :grund AND f.deleted_at >= :seit"
    " AND p.deletion_reason IS DISTINCT FROM :datenschutz"
    " UNION SELECT 'meeting', m.external_id FROM oparl_meetings m WHERE m.body_id = :body"
    " AND m.deleted AND m.deletion_reason = :grund AND m.deleted_at >= :seit"
    " UNION SELECT 'meeting', m.external_id FROM oparl_agenda_items ai JOIN oparl_meetings m ON m.id = ai.meeting_id"
    " WHERE m.body_id = :body AND ai.deleted AND ai.deletion_reason = :grund AND ai.deleted_at >= :seit"
    " AND m.deletion_reason IS DISTINCT FROM :datenschutz"
    " UNION SELECT 'meeting', m.external_id FROM oparl_files f JOIN oparl_meetings m ON m.id = f.meeting_id"
    " WHERE f.body_id = :body AND f.deleted AND f.deletion_reason = :grund AND f.deleted_at >= :seit"
    " AND m.deletion_reason IS DISTINCT FROM :datenschutz"
    ") x WHERE kennung > :nach ORDER BY kennung LIMIT :hoechstens"
)

#: Gremien, die nicht gelöschte Sitzungen der Kommune nennen (``organization`` als Adressen oder Objekte) und die es im
#: Bestand nicht gibt, mit den meisten Sitzungen zuerst
_UNKNOWN_MEETING_ORGANIZATIONS = text(
    "SELECT g.kennung FROM oparl_meetings m"
    " CROSS JOIN LATERAL (SELECT DISTINCT CASE WHEN jsonb_typeof(e) = 'object' THEN e->>'id' ELSE e #>> '{}' END"
    " AS kennung FROM jsonb_array_elements(CASE WHEN jsonb_typeof(m.raw_json->'organization') = 'array'"
    " THEN m.raw_json->'organization' ELSE '[]'::jsonb END) e) g"
    " WHERE m.body_id = :body AND m.deleted IS NOT TRUE AND g.kennung LIKE 'http%'"
    " AND NOT EXISTS (SELECT 1 FROM oparl_organizations o WHERE o.external_id = g.kennung)"
    " GROUP BY g.kennung ORDER BY count(*) DESC, g.kennung"
)

#: Titel in SQL vergleichbar machen (Groß- und Kleinschreibung, Leerraum egal), wie ``beratungen_per_titel``
#: (Leerraum am Rand erst nach dem Zusammenfassen entfernen: ``btrim`` kennt nur Leerzeichen, keine Umbrüche.)
_TITEL_SQL = "lower(btrim(regexp_replace({spalte}, '\\s+', ' ', 'g')))"

#: Kandidaten für die Zuordnung über den Titel (Issue #1578): Punkte der Sitzungen dieser Kommune zwischen ``:von`` und
#: ``:bis``, die keine Beratung nennen und noch keine derselben Quelle haben, mit den Beratungen derselben Kommune ohne
#: Sitzung und ohne Punkt, deren Vorlage den Titel des Punkts trägt (normalisiert mindestens ``:mindestens`` Zeichen)
#: und deren Gremium (``organization`` als Adresse oder Objekt) in der Sitzung tagt. Eindeutig macht die Zuordnung erst
#: ``beratungen_per_titel.eindeutige_paare``.
_CONSULTATION_TITLE_CANDIDATES = text(
    "WITH punkte AS ("
    " SELECT ai.id, ai.external_id, ai.meeting_id, " + _TITEL_SQL.format(spalte="ai.name") + " AS titel"
    " FROM oparl_agenda_items ai JOIN oparl_meetings m ON m.id = ai.meeting_id"
    " WHERE m.body_id = :body AND m.start >= :von AND m.start <= :bis"
    " AND ai.deleted IS NOT TRUE AND m.deleted IS NOT TRUE AND m.cancelled IS NOT TRUE"
    " AND jsonb_typeof(ai.raw_json->'consultation') IS DISTINCT FROM 'string'"
    " AND jsonb_typeof(ai.raw_json->'consultation') IS DISTINCT FROM 'object'"
    " AND NOT EXISTS (SELECT 1 FROM oparl_consultations b"
    " WHERE b.agenda_item_external_id = ai.external_id AND b.deleted IS NOT TRUE"
    " AND b.body_id IN (SELECT ob.id FROM oparl_bodies ob JOIN oparl_bodies wb ON wb.source_id = ob.source_id"
    " WHERE wb.id = :body)))"
    " SELECT DISTINCT pu.external_id, pu.id, pu.meeting_id, c.external_id"
    " FROM punkte pu"
    " JOIN oparl_papers p ON p.body_id = :body AND p.deleted IS NOT TRUE"
    " AND " + _TITEL_SQL.format(spalte="p.name") + " = pu.titel"
    " JOIN oparl_consultations c ON c.paper_id = p.id AND c.body_id = :body AND c.deleted IS NOT TRUE"
    " AND coalesce(c.meeting_external_id, '') = '' AND coalesce(c.agenda_item_external_id, '') = ''"
    " WHERE char_length(pu.titel) >= :mindestens"
    " AND EXISTS (SELECT 1 FROM oparl_meetings_organizations mo"
    " JOIN oparl_organizations o ON o.id = mo.oparlorganization_id"
    " CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(c.raw_json->'organization') = 'array'"
    " THEN c.raw_json->'organization' ELSE '[]'::jsonb END) g"
    " WHERE mo.oparlmeeting_id = pu.meeting_id"
    " AND o.external_id = CASE WHEN jsonb_typeof(g) = 'object' THEN g->>'id' ELSE g #>> '{}' END)"
)


def _utc_stamp(value: Any) -> datetime | None:
    """Zeitpunkt aus ISO 8601 (ohne Zone als UTC), sonst ``None``."""
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=UTC)


def _missing_list_entries(sync_config: Any) -> dict[str, Any]:
    """Einträge in ``sync_config["missing_lists"]`` mit gültiger Adresse."""
    if not isinstance(sync_config, dict):
        return {}
    stored = sync_config.get(SYNC_CONFIG_MISSING_LISTS_KEY)
    if not isinstance(stored, dict):
        return {}
    return {url: entry for url, entry in stored.items() if isinstance(url, str) and url}


def missing_lists_of(sync_config: Any) -> dict[str, datetime | None]:
    """
    Vermerkte fehlende oder nicht freigegebene Listen einer Quelle (``sync_config["missing_lists"]``): Adresse ->
    letzte Prüfung (``checked_at``, in älteren Einträgen der Wert selbst).

    Ungültige Adressen zählen nicht; ein ungültiger Zeitpunkt wird ``None`` (die Liste ist neu zu prüfen).
    """
    return {
        url: _utc_stamp(entry.get("checked_at") if isinstance(entry, dict) else entry)
        for url, entry in _missing_list_entries(sync_config).items()
    }


def missing_list_reasons_of(sync_config: Any) -> dict[str, str]:
    """Grund je vermerkter Liste (``reason``, Issue #1086); ältere Einträge ohne Grund fehlen."""
    return {
        url: entry["reason"]
        for url, entry in _missing_list_entries(sync_config).items()
        if isinstance(entry, dict) and isinstance(entry.get("reason"), str) and entry["reason"]
    }


def legislative_term_lists_of(sync_config: Any) -> dict[str, datetime | None]:
    """Letzte Prüfung je Wahlperiodenliste (``sync_config["legislative_term_lists"]``); ungültig: ``None``."""
    stored = sync_config.get(SYNC_CONFIG_LEGISLATIVE_TERM_LISTS_KEY) if isinstance(sync_config, dict) else None
    if not isinstance(stored, dict):
        return {}
    return {
        url: _utc_stamp(entry.get("checked_at") if isinstance(entry, dict) else None)
        for url, entry in stored.items()
        if isinstance(url, str) and url
    }


def timed_lists_of(sync_config: Any) -> set[str]:
    """Listen einer Quelle, deren ``modified`` nachweislich die Uhrzeit trägt (``sync_config["timed_lists"]``)."""
    if not isinstance(sync_config, dict):
        return set()
    stored = sync_config.get(SYNC_CONFIG_TIMED_LISTS_KEY)
    if not isinstance(stored, dict):
        return set()
    return {url for url in stored if isinstance(url, str) and url}


def full_sync_resume_of(sync_config: Any) -> dict[str, Any]:
    """Einträge der Fortsetzung eines abgebrochenen Vollabgleichs (``sync_config["full_sync_resume"]``), roh."""
    stored = sync_config.get(SYNC_CONFIG_FULL_SYNC_RESUME_KEY) if isinstance(sync_config, dict) else None
    return dict(stored) if isinstance(stored, dict) else {}


def full_sync_progress_of(sync_config: Any) -> dict[str, datetime]:
    """Fortschritt des Vollabgleichs in Zeitscheiben (``sync_config["full_sync_progress"]``); Ungültiges zählt nicht."""
    if not isinstance(sync_config, dict):
        return {}
    stored = sync_config.get(SYNC_CONFIG_FULL_SYNC_PROGRESS_KEY)
    if not isinstance(stored, dict):
        return {}
    progress: dict[str, datetime] = {}
    for url, value in stored.items():
        stamp = _utc_stamp(value)
        if isinstance(url, str) and url and stamp is not None:
            progress[url] = stamp
    return progress


def slow_lists_of(sync_config: Any) -> dict[str, dict[str, Any]]:
    """Ausgesetzte langsame Listen (``sync_config["slow_lists"]``): Adresse -> Eintrag; nur Einträge als Objekt."""
    if not isinstance(sync_config, dict):
        return {}
    stored = sync_config.get(SYNC_CONFIG_SLOW_LISTS_KEY)
    if not isinstance(stored, dict):
        return {}
    return {
        url: dict(entry) for url, entry in stored.items() if isinstance(url, str) and url and isinstance(entry, dict)
    }


def full_sync_slice_pages_of(sync_config: Any) -> dict[str, Any]:
    """Fortschritt innerhalb einer Zeitscheibe (``sync_config["full_sync_slice_page"]``, Issue #1523), roh."""
    stored = sync_config.get(SYNC_CONFIG_FULL_SYNC_SLICE_PAGE_KEY) if isinstance(sync_config, dict) else None
    return dict(stored) if isinstance(stored, dict) else {}


def slice_filter_ignored_of(sync_config: Any) -> dict[str, Any] | None:
    """Befund „Server ignoriert den Filter einer Zeitscheibe“ (``sync_config["full_sync_filter_ignored"]``)."""
    if not isinstance(sync_config, dict):
        return None
    stored = sync_config.get(SYNC_CONFIG_SLICE_FILTER_IGNORED_KEY)
    return dict(stored) if isinstance(stored, dict) else None


def body_sync_started_of(sync_config: Any, body_external_id: str) -> datetime | None:
    """Beginn des letzten vollständigen Abgleichs der Kommune aus ``sync_config``; Ungültiges zählt nicht."""
    if not isinstance(sync_config, dict):
        return None
    stored = sync_config.get(SYNC_CONFIG_BODY_SYNC_STARTED_KEY)
    return _utc_stamp(stored.get(body_external_id) if isinstance(stored, dict) else None)


def unstored_holds_of(sync_config: Any, body_external_id: str) -> dict[str, dict[str, Any]]:
    """Vermerk der nicht gespeicherten Objekte einer Kommune (``sync_config["unstored_holds"]``); nur Einträge als
    Objekt."""
    if not isinstance(sync_config, dict):
        return {}
    stored = sync_config.get(SYNC_CONFIG_UNSTORED_HOLDS_KEY)
    entries = stored.get(body_external_id) if isinstance(stored, dict) else None
    if not isinstance(entries, dict):
        return {}
    return {
        key: dict(entry) for key, entry in entries.items() if isinstance(key, str) and key and isinstance(entry, dict)
    }


def _put_entry(sync_config: dict[str, Any], key: str, entry: str, value: Any) -> bool:
    """
    Eintrag ``entry`` im Wörterbuch ``sync_config[key]`` setzen (``None`` löscht ihn; ein leeres Wörterbuch fällt
    weg). ``True``, wenn sich etwas geändert hat.
    """
    stored = sync_config.get(key)
    entries = (
        {name: item for name, item in stored.items() if isinstance(name, str) and name}
        if isinstance(stored, dict)
        else {}
    )
    if value is None:
        if entry not in entries:
            return False
        del entries[entry]
    elif entries.get(entry) == value:
        return False
    else:
        entries[entry] = value
    if entries:
        sync_config[key] = dict(sorted(entries.items()))
    else:
        sync_config.pop(key, None)
    return True


def _normalized_urls(value: Any) -> list[str]:
    """Verweise als Liste von URLs: eine URL, eine Liste von URLs oder eingebettete Objekte mit ``id``."""
    items = value if isinstance(value, list) else [value]
    urls: list[str] = []
    for item in items:
        if isinstance(item, dict):
            item = item.get("id")
        if isinstance(item, str) and item and item not in urls:
            urls.append(item)
    return urls


def _extension_columns(values: dict[str, Any], columns: tuple[str, ...]) -> dict[str, Any]:
    """
    Spalten der Beschlussfassung bzw. der Genehmigung (``mandari_oparl.extensions``, Issue #525): immer alle,
    fehlende als ``None``. Liefert die Quelle eine Erweiterung nicht mehr, wird die Spalte geleert.
    """
    return {name: values.get(name) for name in columns}


def _assert_no_enrichment_overwrite(update_set: dict) -> None:
    """
    Guard rail for upsert update-sets.

    Raises immediately (in every build) if an ON CONFLICT update-set would
    overwrite worker-populated enrichment columns. Call this before every
    ``on_conflict_do_update(set_=...)`` so a future edit cannot silently
    add a protected column.
    """
    overlap = ENRICHMENT_FIELDS.intersection(update_set)
    if overlap:
        raise AssertionError(
            "Upsert update-set would overwrite worker-populated enrichment "
            f"columns: {sorted(overlap)}. See ENRICHMENT_FIELDS in "
            "src/storage/database.py — these columns must never be part of "
            "an ON CONFLICT update-set."
        )


def _pages_by_text_bytes(heads: list[Any], budget: int, max_chars: int | None) -> Iterator[list[UUID]]:
    """
    Teilt eine Seite (Kennung und ``text_bytes`` je Datei) in Teilseiten von höchstens ``budget`` Bytes Text.

    Ein Text, der nicht mehr passt, beginnt die nächste Teilseite; nur ein einzelner Text kann allein darüber
    liegen. Mit ``max_chars`` zählt je Text höchstens, was nach der Kürzung bleiben kann (UTF-8: bis zu vier
    Bytes je Zeichen).
    """
    per_text = None if max_chars is None else 4 * max_chars
    ids: list[UUID] = []
    total = 0
    for head in heads:
        text_bytes = int(head.text_bytes or 0)
        if per_text is not None:
            text_bytes = min(text_bytes, per_text)
        if ids and total + text_bytes > budget:
            yield ids
            ids, total = [], 0
        ids.append(head.id)
        total += text_bytes
    if ids:
        yield ids


class DatabaseStorage:
    """
    High-performance async PostgreSQL storage for OParl data.

    Features:
    - Async SQLAlchemy with asyncpg driver
    - Efficient upsert using PostgreSQL ON CONFLICT
    - Batch operations for performance
    - Automatic relationship handling
    """

    def __init__(self, database_url: str | None = None, *, events_enabled: bool | None = None) -> None:
        """
        Initialize database storage.

        Args:
            database_url: Database connection URL. Defaults to settings.
            events_enabled: RIS-Ereignisse ins Journal schreiben. Defaults to settings
                (``INGESTOR_EVENTS_ENABLED``, Standard aus).
        """
        self.database_url = database_url or settings.database_url
        # Ereignistechnik: Änderungen am RIS-Bestand als ris.*-Ereignisse melden, in derselben
        # Transaktion wie die Datenänderung (src/storage/events.py, src/storage/ris_events.py).
        self.events_enabled = settings.events_enabled if events_enabled is None else events_enabled
        # Über engine_erzeugen(), damit die SQLAlchemy-Instrumentierung auch hier Spans je Anweisung liefert
        self._engine = engine_erzeugen(
            self.database_url,
            echo=False,
            pool_size=10,
            max_overflow=20,
            pool_pre_ping=True,
        )
        self._session_factory = async_sessionmaker(
            self._engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )

        # Festgeschriebene Basen der Kennungen umgezogener Quellen (Issue #733): Verweise in Ereignissen
        # tragen dieselben Kennungen wie die Objekte. Der Orchestrator trägt sie je Quelle ein und teilt sie
        # mit dem Prozessor.
        self.id_bases = IdBases()

        # Letztes Auflösen abgebrochener Textextraktionen (Uhr des Extraktors, Issue #817): gilt für alle
        # Extraktoren an diesem Speicher, auch wenn Sync und Scraper je Kommune einen eigenen anlegen
        self.stale_extractions_released_at: float | None = None
        # Zurückgestellte Quellen und vorübergehende Downloadfehler je Datei (Issue #1121, ``SourceBackoff`` des
        # Extraktors): geteilt von allen Extraktoren an diesem Speicher
        self.extraction_backoff: Any = None

        # Cache for body UUIDs (external_id -> UUID)
        self._body_uuid_cache: dict[str, UUID] = {}
        # Aufgelöste Verweise je Kommune des Abgleichs: (Kommune, external_id) -> UUID. Ein Eintrag entsteht nur für
        # Objekte derselben Quelle (Upsert oder gebundene Abfrage), siehe ``_owned_by_source_of``.
        self._meeting_uuid_cache: dict[tuple[UUID, str], UUID] = {}
        self._paper_uuid_cache: dict[tuple[UUID, str], UUID] = {}
        self._person_uuid_cache: dict[tuple[UUID, str], UUID] = {}
        self._organization_uuid_cache: dict[tuple[UUID, str], UUID] = {}
        # Herkunft der Ereignisse: Kommune -> Quelle (tenant_ref, Ausnahme) und Sitzung -> Kommune
        self._origin_cache: dict[UUID, _Origin] = {}
        self._meeting_body_cache: dict[UUID, UUID | None] = {}
        # Gibt es die Zwischentabelle oparl_papers_locations? (None: in diesem Zyklus noch nicht geprüft)
        self._paper_locations_table: bool | None = None

    async def initialize(self) -> None:
        """
        Verify database schema exists.

        Django owns the schema via migrations. The ingestor must NOT create tables.
        If tables are missing, raise an error pointing to Django migrate.
        """
        async with self._engine.begin() as conn:
            result = await conn.execute(
                text("SELECT EXISTS (  SELECT 1 FROM information_schema.tables   WHERE table_name = 'oparl_bodies')")
            )
            exists = result.scalar()
            if not exists:
                raise RuntimeError(
                    "Database schema not found! "
                    "Django owns the schema. Please run: "
                    "cd mandari && python manage.py migrate"
                )
            if self.events_enabled:
                # Eingeschaltet, aber ohne Journal scheiterte jeder Upsert an seinem Ereignis und
                # nähme die Datenänderung mit zurück. Lieber beim Start abbrechen.
                journal = await conn.execute(text("SELECT to_regclass('events_event') IS NOT NULL"))
                if not journal.scalar():
                    raise RuntimeError(
                        "INGESTOR_EVENTS_ENABLED ist gesetzt, aber die Tabelle events_event fehlt. "
                        "Zuerst die Django-Migrationen einspielen (cd mandari && python manage.py migrate) "
                        "oder den Schalter ausschalten."
                    )

    async def close(self) -> None:
        """Close the database connection."""
        await self._engine.dispose()

    async def __aenter__(self) -> "DatabaseStorage":
        """Async context manager entry."""
        await self.initialize()
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        """Async context manager exit."""
        await self.close()

    def get_session(self) -> AsyncSession:
        """Get a new database session."""
        return self._session_factory()

    async def write_sync_log(
        self,
        *,
        source_id: UUID | None,
        sync_type: str,
        status: str,
        started_at: datetime,
        finished_at: datetime,
        duration_seconds: float,
        entities_synced: int,
        errors: list[str],
        details: dict,
        triggered_by: str = "daemon",
    ) -> None:
        """Write a sync log entry to insight_sync_synclog (Django's SyncLog table)."""
        import json

        errors_json = json.dumps(errors or [])
        details_json = json.dumps(details or {})

        async with self.get_session() as session, session.begin():
            await session.execute(
                text(
                    "INSERT INTO insight_sync_synclog"
                    " (sync_type, status, started_at, finished_at, duration_seconds,"
                    "  entities_synced, errors, details, triggered_by, source_id)"
                    " VALUES"
                    " (:sync_type, :status, :started_at, :finished_at, :duration_seconds,"
                    "  :entities_synced, cast(:errors as jsonb), cast(:details as jsonb),"
                    "  :triggered_by, :source_id)"
                ),
                {
                    "sync_type": sync_type,
                    "status": status,
                    "started_at": started_at,
                    "finished_at": finished_at,
                    "duration_seconds": duration_seconds,
                    "entities_synced": entities_synced,
                    "errors": errors_json,
                    "details": details_json,
                    "triggered_by": triggered_by,
                    "source_id": source_id,
                },
            )

    # ========== Source Operations ==========

    async def upsert_source(
        self,
        url: str,
        name: str,
        raw_json: dict[str, Any] | None = None,
        oparl_version: str | None = None,
    ) -> UUID:
        """
        Insert or update an OParl source.

        ``oparl_version`` ("1.0"/"1.1") stammt aus der Autodiscovery und wird
        nur überschrieben, wenn ein Wert erkannt wurde (Issue #122).

        Eine neue Quelle ist inaktiv (Issue #555): Der Daemon gleicht sie erst ab, wenn sie im Admin bewusst
        aktiviert ist. Bei einer vorhandenen Quelle bleibt ``is_active``, wie es ist; eine abgeschaltete Quelle
        wird hier nie wieder aktiv.

        Returns the source UUID.
        """
        async with self.get_session() as session:
            stmt = pg_insert(OParlSource).values(
                url=url,
                name=name,
                raw_json=raw_json or {},
                oparl_version=oparl_version,
                is_active=False,
                created_at=func.now(),
                updated_at=func.now(),
            )
            update_set = {
                "name": stmt.excluded.name,
                "raw_json": stmt.excluded.raw_json,
                "oparl_version": func.coalesce(stmt.excluded.oparl_version, OParlSource.oparl_version),
                "updated_at": func.now(),
            }
            _assert_no_enrichment_overwrite(update_set)
            stmt = stmt.on_conflict_do_update(
                index_elements=["url"],
                set_=update_set,
            ).returning(OParlSource.id)

            result = await session.execute(stmt)
            source_id = result.scalar_one()
            await session.commit()

            return source_id

    async def get_download_headers_for_body(self, body_id: UUID) -> dict[str, str]:
        """
        Download-Header der Quelle eines Bodies (``sync_config["download_headers"]``, Issue #116).
        Nur String-Werte; leer, wenn nichts konfiguriert ist.
        """
        async with self.get_session() as session:
            result = await session.execute(
                select(OParlSource.sync_config)
                .join(OParlBody, OParlBody.source_id == OParlSource.id)
                .where(OParlBody.id == body_id)
            )
            sync_config = result.scalar_one_or_none() or {}
        headers = sync_config.get("download_headers") if isinstance(sync_config, dict) else None
        if not isinstance(headers, dict):
            return {}
        return {str(k): str(v) for k, v in headers.items() if isinstance(v, str | int | float) and str(k).strip()}

    async def file_downloads_enabled_for_body(self, body_id: UUID) -> bool:
        """
        Ob Dateien der Quelle eines Bodies automatisch abgerufen werden dürfen
        (``sync_config["file_downloads"]``, ``src/client/source_options.py``). Ohne Quelle: ja.
        """
        async with self.get_session() as session:
            result = await session.execute(
                select(OParlSource.sync_config)
                .join(OParlBody, OParlBody.source_id == OParlSource.id)
                .where(OParlBody.id == body_id)
            )
            sync_config = result.scalar_one_or_none()
        return SourceFetchOptions.from_sync_config(sync_config).file_downloads

    async def get_fetch_options_for_body(self, body_id: UUID) -> SourceFetchOptions:
        """Abrufoptionen der Quelle eines Bodies (Abstand, robots-Ausnahme mit Vermerk; ``sync_config``)."""
        async with self.get_session() as session:
            result = await session.execute(
                select(OParlSource.sync_config)
                .join(OParlBody, OParlBody.source_id == OParlSource.id)
                .where(OParlBody.id == body_id)
            )
            sync_config = result.scalar_one_or_none()
        return SourceFetchOptions.from_sync_config(sync_config)

    async def get_source_by_url(self, url: str) -> OParlSource | None:
        """Get a source by URL."""
        async with self.get_session() as session:
            stmt = select(OParlSource).where(OParlSource.url == url)
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def get_body_source(self, url: str) -> tuple[str, OParlSource] | None:
        """Kennung und Quelle der Kommune mit dieser Adresse, auch mit oder ohne Schrägstrich am Ende; sonst None."""
        address = url.rstrip("/")
        async with self.get_session() as session:
            stmt = (
                select(OParlBody.external_id, OParlSource)
                .select_from(OParlBody)
                .join(OParlSource, OParlBody.source_id == OParlSource.id)
                .where(OParlBody.external_id.in_([address, f"{address}/"]))
            )
            row = (await session.execute(stmt)).first()
            return (row[0], row[1]) if row is not None else None

    async def get_all_sources(self, active_only: bool = True) -> list[OParlSource]:
        """
        Get all registered sources.

        Args:
            active_only: If True (default), only return sources with is_active=True.
                        Set to False to get ALL sources including inactive ones.
        """
        async with self.get_session() as session:
            stmt = select(OParlSource)
            if active_only:
                stmt = stmt.where(OParlSource.is_active.is_(True))
            stmt = stmt.order_by(OParlSource.name)
            result = await session.execute(stmt)
            return list(result.scalars().all())

    async def update_source_sync_time(
        self,
        source_id: UUID,
        full_sync: bool = False,
        complete: bool = False,
        full_complete: bool | None = None,
    ) -> None:
        """
        Update the last sync timestamp for a source.

        ``complete``: Der Abgleich hat alles gelesen, was er lesen wollte (keine Liste und keine Seite
        fehlte, Issue #556). Nur dann rücken ``last_successful_sync`` bzw. ``last_successful_full_sync``
        vor – die Aktualität der Quelle in Admin und Änderungsfeed. ``last_sync`` zählt jeden
        durchgelaufenen Abgleich, auch mit Lücken.

        ``full_complete`` (Standard: ``complete``): Der Vollabgleich hat jede Liste ganz gelesen. Eine im Vollabgleich
        ausgesetzte langsame Liste ist keine Lücke, ``last_successful_full_sync`` rückt dann aber nicht vor und der
        Vollabgleich bleibt fällig (Issue #1033).
        """
        if full_complete is None:
            full_complete = complete
        async with self.get_session() as session:
            source = await session.get(OParlSource, source_id)
            if source:
                now = datetime.now(UTC)
                source.last_sync = now
                if full_sync:
                    source.last_full_sync = now
                if complete:
                    source.last_successful_sync = now
                    if full_sync and full_complete:
                        source.last_successful_full_sync = now
                # Erfolg setzt den Fehlerstatus des Betriebsmonitors zurück
                source.last_error = None
                source.last_error_at = None
                source.last_error_kind = None
                source.consecutive_failures = 0
                await session.commit()

    async def update_source_sync_config(self, source_id: UUID, sync_config: dict[str, Any]) -> None:
        """
        sync_config einer Quelle ganz ersetzen (Tests, Werkzeuge). Für einzelne Schlüssel
        ``set_source_sync_config_value``: Das Ersetzen aus einem älteren Stand stellte gerade geänderte Schlüssel
        des Ingestors wieder her.
        """
        async with self.get_session() as session:
            source = await session.get(OParlSource, source_id)
            if source:
                source.sync_config = sync_config
                await session.commit()

    async def _change_sync_config(self, where: Any, change: Callable[[dict[str, Any]], bool]) -> None:
        """
        ``sync_config`` einer Quelle unter Zeilensperre lesen, ändern und schreiben (Issue #1025).

        Mehrere Schreiber teilen sich ``sync_config``: parallel laufende Kommunen einer Quelle, Vermerke
        „filtert nicht“, Scraper-Zustand, Zensus. Ohne Sperre stellte ein Schreiber mit älterem Stand einen gerade
        geänderten Schlüssel wieder her, etwa einen eben gelöschten Vermerk in ``missing_lists``. ``change`` ändert
        die Kopie und meldet, ob sich etwas geändert hat; nur dann wird geschrieben.
        """
        async with self.get_session() as session:
            result = await session.execute(select(OParlSource).where(where).with_for_update())
            source = result.scalar_one_or_none()
            if source is None:
                return
            sync_config = dict(source.sync_config or {})
            if not change(sync_config):
                return
            source.sync_config = sync_config
            await session.commit()

    async def set_source_sync_config_value(self, source_id: UUID, key: str, value: Any) -> None:
        """Einen Schlüssel in ``sync_config`` setzen (z. B. Zensus-Ergebnis unter ``probe``), die übrigen bleiben."""

        def change(sync_config: dict[str, Any]) -> bool:
            if sync_config.get(key) == value:
                return False
            sync_config[key] = value
            return True

        await self._change_sync_config(OParlSource.id == source_id, change)

    async def record_source_failure(self, url: str, error: str, error_kind: str | None = None) -> None:
        """
        Fehlgeschlagenen Sync-Versuch an der Quelle festhalten (Betriebsmonitor
        im Django-Admin). Die Quelle wird über ihre URL gefunden, weil bei einem
        Verbindungsfehler noch keine Source-ID vorliegt. ``error_kind`` ordnet
        den Fehler einer Sperre oder Störung zu (Issue #123) und steuert die
        Quellen-Schonung im nächsten Zyklus.
        """
        async with self.get_session() as session:
            result = await session.execute(select(OParlSource).where(OParlSource.url == url))
            source = result.scalar_one_or_none()
            if source is None:
                return
            source.last_error = (error or "Unbekannter Fehler")[:2000]
            source.last_error_at = datetime.now(UTC)
            source.last_error_kind = error_kind
            source.consecutive_failures = (source.consecutive_failures or 0) + 1
            await session.commit()

    async def save_filter_notes(
        self,
        source_url: str,
        lists: Mapping[str, dict[str, str] | None],
        hosts: Mapping[str, dict[str, str] | None],
        *,
        drop_legacy: bool = False,
    ) -> None:
        """
        Vermerke „filtert nicht“ einer Quelle speichern (Issue #1041): je Liste in ``unfiltered_lists``, je Server in
        ``unfiltered_hosts`` (``None`` löscht einen Eintrag). ``drop_legacy`` löscht den bisherigen Schlüssel
        ``modified_since_unsupported_hosts``, nachdem ``FilterNotes.from_sync_config`` ihn übernommen hat. Nur in
        der ``sync_config`` dieser Quelle, unter Zeilensperre.
        """

        def change(sync_config: dict[str, Any]) -> bool:
            changed = False
            for list_url, entry in lists.items():
                if _put_entry(sync_config, UNFILTERED_LISTS_KEY, list_url, entry):
                    changed = True
            for host, entry in hosts.items():
                if _put_entry(sync_config, UNFILTERED_HOSTS_KEY, host, entry):
                    changed = True
            if drop_legacy and LEGACY_HOSTS_KEY in sync_config:
                del sync_config[LEGACY_HOSTS_KEY]
                changed = True
            return changed

        await self._change_sync_config(OParlSource.url == source_url, change)

    async def save_list_counts(self, source_url: str, counts: Mapping[str, dict[str, Any] | None]) -> None:
        """
        Zählungen ganz gelesener Listen in ``sync_config["listenzaehlung"]`` der Quelle ablegen (``None`` löscht einen
        Eintrag), unter Zeilensperre. Den Inhalt bestimmt ``src/sync/datenabgleich.py``.
        """

        def change(sync_config: dict[str, Any]) -> bool:
            changed = [_put_entry(sync_config, LIST_COUNTS_KEY, url, entry) for url, entry in counts.items()]
            return any(changed)

        await self._change_sync_config(OParlSource.url == source_url, change)

    async def set_modified_since_check(self, source_url: str, host: str, verdict: str) -> None:
        """Ergebnis der Prüfung von ``modified_since`` nach einem Vollabgleich an der Quelle festhalten (nur dort)."""
        finding = {"checked_at": datetime.now(UTC).isoformat(timespec="seconds"), "host": host, "result": verdict}

        def change(sync_config: dict[str, Any]) -> bool:
            sync_config[MODIFIED_SINCE_CHECK_KEY] = finding
            return True

        await self._change_sync_config(OParlSource.url == source_url, change)

    async def get_body_sync_started(self, source_id: UUID, body_external_id: str) -> datetime | None:
        """Beginn des letzten vollständig erfolgreichen Abgleichs der Kommune (Issue #1025), sonst ``None``."""
        async with self.get_session() as session:
            result = await session.execute(select(OParlSource.sync_config).where(OParlSource.id == source_id))
            return body_sync_started_of(result.scalar_one_or_none(), body_external_id)

    async def set_body_sync_started(self, source_id: UUID, body_external_id: str, started_at: datetime | None) -> None:
        """
        Anfang des Änderungsfensters der Kommune festhalten (Issue #1025); ``None`` löscht ihn, dann gilt das
        Fenster von sieben Tagen.

        Unter Zeilensperre gelesen und geschrieben: Die Kommunen einer Quelle laufen parallel und schreiben in
        dieselbe ``sync_config``. Gespeichert auf die Sekunde abgerundet (nie später als der echte Zeitpunkt).
        """
        value: str | None = None
        if started_at is not None:
            if started_at.tzinfo is None:
                started_at = started_at.replace(tzinfo=UTC)
            value = started_at.astimezone(UTC).isoformat(timespec="seconds")

        def change(sync_config: dict[str, Any]) -> bool:
            return _put_entry(sync_config, SYNC_CONFIG_BODY_SYNC_STARTED_KEY, body_external_id, value)

        await self._change_sync_config(OParlSource.id == source_id, change)

    async def get_unstored_holds(self, source_id: UUID, body_external_id: str) -> dict[str, dict[str, Any]]:
        """Vermerk der nicht gespeicherten Objekte der Kommune (``unstored_holds_of``)."""
        async with self.get_session() as session:
            result = await session.execute(select(OParlSource.sync_config).where(OParlSource.id == source_id))
            return unstored_holds_of(result.scalar_one_or_none(), body_external_id)

    async def set_unstored_holds(
        self, source_id: UUID, body_external_id: str, entries: Mapping[str, dict[str, Any]]
    ) -> None:
        """Vermerk der nicht gespeicherten Objekte der Kommune ersetzen (leer: löschen). Unter Zeilensperre."""
        value = dict(sorted(entries.items())) or None

        def change(sync_config: dict[str, Any]) -> bool:
            return _put_entry(sync_config, SYNC_CONFIG_UNSTORED_HOLDS_KEY, body_external_id, value)

        await self._change_sync_config(OParlSource.id == source_id, change)

    async def set_list_missing(
        self,
        source_url: str,
        list_url: str,
        missing: bool,
        checked_at: datetime | None = None,
        reason: str | None = None,
    ) -> None:
        """
        Liste der Quelle als „gibt es nicht“ bzw. „nicht freigegeben“ vermerken, mit dem Zeitpunkt der Prüfung
        (Standard: jetzt) und dem Grund (``checked_at``, ``reason``; ohne Grund nur der Zeitpunkt), oder den Vermerk
        löschen (Issues #1025, #1086). Unter Zeilensperre.
        """
        checked = (checked_at or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="seconds")
        entry: str | dict[str, str] | None = None
        if missing:
            entry = {"checked_at": checked, "reason": reason} if reason else checked

        def change(sync_config: dict[str, Any]) -> bool:
            return _put_entry(sync_config, SYNC_CONFIG_MISSING_LISTS_KEY, list_url, entry)

        await self._change_sync_config(OParlSource.url == source_url, change)

    async def note_legislative_term_list(self, source_url: str, list_url: str, result: str) -> None:
        """
        Prüfung der Wahlperiodenliste einer Kommune vermerken: Zeitpunkt (jetzt) und Ergebnis, etwa „3 gelesen“,
        „leer“ oder „HTTP 401“ (Issue #1453). Der Abgleich fragt die Liste danach erst wieder nach einem Tag an.
        Unter Zeilensperre.
        """
        entry = {"checked_at": datetime.now(UTC).isoformat(timespec="seconds"), "result": result}

        def change(sync_config: dict[str, Any]) -> bool:
            return _put_entry(sync_config, SYNC_CONFIG_LEGISLATIVE_TERM_LISTS_KEY, list_url, entry)

        await self._change_sync_config(OParlSource.url == source_url, change)

    async def set_full_sync_progress(self, source_url: str, list_url: str, next_start: datetime | None) -> None:
        """
        Fortschritt des Vollabgleichs in Zeitscheiben für eine Liste festhalten (Beginn der nächsten Scheibe) oder
        löschen (``None``; Issue #1033). Unter Zeilensperre.
        """
        value = None if next_start is None else next_start.astimezone(UTC).isoformat(timespec="seconds")

        def change(sync_config: dict[str, Any]) -> bool:
            return _put_entry(sync_config, SYNC_CONFIG_FULL_SYNC_PROGRESS_KEY, list_url, value)

        await self._change_sync_config(OParlSource.url == source_url, change)

    async def set_full_sync_resume(self, source_url: str, changes: Mapping[str, dict[str, Any] | None]) -> None:
        """
        Fortsetzung eines am Fensterende abgebrochenen Vollabgleichs festhalten (``sync_config["full_sync_resume"]``,
        ``src/sync/fortsetzung.py``): Eintrag je Liste setzen oder löschen (``None``). Unter Zeilensperre.
        """

        def change(sync_config: dict[str, Any]) -> bool:
            changed = False
            for list_url, entry in changes.items():
                changed = _put_entry(sync_config, SYNC_CONFIG_FULL_SYNC_RESUME_KEY, list_url, entry) or changed
            return changed

        await self._change_sync_config(OParlSource.url == source_url, change)

    async def set_slow_list(self, source_url: str, list_url: str, entry: dict[str, Any] | None) -> None:
        """Ausgesetzte langsame Liste festhalten oder austragen (``None``; Issue #1033). Unter Zeilensperre."""

        def change(sync_config: dict[str, Any]) -> bool:
            return _put_entry(sync_config, SYNC_CONFIG_SLOW_LISTS_KEY, list_url, entry)

        await self._change_sync_config(OParlSource.url == source_url, change)

    async def set_full_sync_slice_page(self, source_url: str, list_url: str, entry: dict[str, Any] | None) -> None:
        """
        Fortschritt innerhalb einer Zeitscheibe des Vollabgleichs festhalten oder löschen (``None``; Issue #1523).
        Unter Zeilensperre.
        """

        def change(sync_config: dict[str, Any]) -> bool:
            return _put_entry(sync_config, SYNC_CONFIG_FULL_SYNC_SLICE_PAGE_KEY, list_url, entry)

        await self._change_sync_config(OParlSource.url == source_url, change)

    async def set_slice_filter_ignored(self, source_url: str, finding: dict[str, Any] | None) -> None:
        """Befund „Server ignoriert den Filter einer Zeitscheibe“ festhalten oder löschen (Issue #1033)."""

        def change(sync_config: dict[str, Any]) -> bool:
            if finding is None:
                return sync_config.pop(SYNC_CONFIG_SLICE_FILTER_IGNORED_KEY, None) is not None
            if sync_config.get(SYNC_CONFIG_SLICE_FILTER_IGNORED_KEY) == finding:
                return False
            sync_config[SYNC_CONFIG_SLICE_FILTER_IGNORED_KEY] = finding
            return True

        await self._change_sync_config(OParlSource.url == source_url, change)

    async def set_list_timed(self, source_url: str, list_url: str, timed: bool) -> None:
        """Liste der Quelle als „``modified`` mit Uhrzeit“ vermerken oder den Vermerk löschen (Issue #1025)."""
        detected = datetime.now(UTC).isoformat(timespec="seconds")

        def change(sync_config: dict[str, Any]) -> bool:
            stored = sync_config.get(SYNC_CONFIG_TIMED_LISTS_KEY)
            if timed and isinstance(stored, dict) and list_url in stored:
                return False  # bleibt beim Zeitpunkt des ersten Nachweises
            return _put_entry(sync_config, SYNC_CONFIG_TIMED_LISTS_KEY, list_url, detected if timed else None)

        await self._change_sync_config(OParlSource.url == source_url, change)

    # Schlüssel in OParlSource.sync_config für den persistierten
    # Scraper-Zustand (Listen-Snapshots, Missing-Counter, letzte Läufe).
    SYNC_CONFIG_SCRAPER_STATE_KEY = "scraper_state"

    async def update_scraper_state(self, source_url: str, state: dict[str, Any]) -> None:
        """
        Persistiert den Scraper-Zustand einer Quelle additiv in sync_config
        (Schlüssel "scraper_state"); andere Schlüssel bleiben unberührt (unter Zeilensperre).
        """

        def change(sync_config: dict[str, Any]) -> bool:
            sync_config[self.SYNC_CONFIG_SCRAPER_STATE_KEY] = state
            return True

        await self._change_sync_config(OParlSource.url == source_url, change)

    async def get_entity_content_hashes(
        self,
        entity_type: str,
        external_ids: list[str],
    ) -> dict[str, str | None]:
        """
        Liest die gespeicherten Content-Hashes ("mandari:contentHash" im
        raw_json) für Feld-Diffing von Scraper-Quellen. Unbekannte IDs und
        Objekte ohne Hash liefern None (=> Upsert).
        """
        model = _ENTITY_MODEL_MAP.get(entity_type)
        if not model or not external_ids:
            return {}

        async with self.get_session() as session:
            stmt = select(
                model.external_id,
                model.raw_json["mandari:contentHash"].astext,
            ).where(model.external_id.in_(external_ids))
            result = await session.execute(stmt)
            hashes: dict[str, str | None] = dict.fromkeys(external_ids)
            for external_id, stored_hash in result.all():
                hashes[external_id] = stored_hash
            return hashes

    async def get_html_ergaenzung(
        self,
        entity_type: str,
        external_ids: list[str],
        fields: tuple[str, ...],
        marker_key: str,
    ) -> dict[str, dict[str, Any]]:
        """
        Gespeicherte Ergänzung aus Detailseiten (Issue #1431): je Kennung der Vermerk ``marker_key`` und die
        ergänzbaren Felder ``fields`` aus dem ``raw_json``. Objekte ohne Vermerk fehlen im Ergebnis.
        """
        model = _ENTITY_MODEL_MAP.get(entity_type)
        if not model or not external_ids:
            return {}
        columns = [model.raw_json[marker_key], *(model.raw_json[name] for name in fields)]
        async with self.get_session() as session:
            stmt = select(model.external_id, *columns).where(
                model.external_id.in_(external_ids), model.raw_json.has_key(marker_key)
            )
            result = await session.execute(stmt)
            stored: dict[str, dict[str, Any]] = {}
            for row in result.all():
                values = dict(zip((marker_key, *fields), row[1:], strict=True))
                stored[row[0]] = {key: value for key, value in values.items() if value is not None}
            return stored

    async def get_meetings_ohne_gremium(
        self, body_ids: Sequence[UUID], von: datetime, bis: datetime, erneut_ab: datetime, schluessel: str
    ) -> list[tuple[UUID, str, datetime, datetime, datetime | None]]:
        """
        Sitzungen der Kommunen im Zeitraum, die ein Gremium nennen, dem keines im Bestand zugeordnet ist (die Quelle
        gibt es nicht heraus, Issue #1441), und die unter ``schluessel`` weder einen Namen noch eine Prüfung nach
        ``erneut_ab`` haben (``src/sync/gremien_kalender.py``). Mit Änderungszeit als Stand für das Schreiben und dem
        Zeitpunkt der letzten Prüfung (sonst ``None``).
        """
        async with self.get_session() as session:
            result = await session.execute(
                text(
                    "SELECT m.id, m.external_id, m.start, m.updated_at, "
                    "CAST(m.raw_json -> CAST(:schluessel AS text) ->> 'geprueft' AS timestamptz) "
                    "FROM oparl_meetings m "
                    "WHERE m.body_id = ANY(CAST(:bodies AS uuid[])) AND m.deleted = false "
                    "AND m.start BETWEEN :von AND :bis "
                    "AND jsonb_typeof(m.raw_json->'organization') = 'array' "
                    "AND jsonb_array_length(m.raw_json->'organization') > 0 "
                    "AND NOT COALESCE("
                    "COALESCE(m.raw_json -> CAST(:schluessel AS text) ->> 'name', '') <> '' "
                    "OR CAST(m.raw_json -> CAST(:schluessel AS text) ->> 'geprueft' AS timestamptz) > :erneut_ab, "
                    "false) "
                    "AND NOT EXISTS (SELECT 1 FROM oparl_meetings_organizations mo WHERE mo.oparlmeeting_id = m.id) "
                    "ORDER BY m.start"
                ),
                {"bodies": list(body_ids), "von": von, "bis": bis, "erneut_ab": erneut_ab, "schluessel": schluessel},
            )
            return [(row[0], row[1], row[2], row[3], row[4]) for row in result.all()]

    async def set_meeting_raw_extension(
        self, meeting_id: UUID, schluessel: str, wert: Mapping[str, Any], *, stand: datetime | None
    ) -> bool:
        """
        Eine Erweiterung in den Rohdatensatz einer Sitzung schreiben, ohne die übrigen Angaben zu ändern; nur, wenn die
        Sitzung noch den gelesenen Stand (``updated_at``) hat und weiterhin kein Gremium zugeordnet ist. Der Stand
        rückt dabei vor, damit ein zweiter Schreibversuch mit demselben Stand (paralleler Lauf) nichts überschreibt.
        """
        import json

        async with self.get_session() as session:
            result = await session.execute(
                text(
                    "UPDATE oparl_meetings SET raw_json = COALESCE(raw_json, '{}'::jsonb) "
                    "|| jsonb_build_object(CAST(:schluessel AS text), CAST(:wert AS jsonb)), "
                    "updated_at = GREATEST(clock_timestamp(), updated_at + interval '1 microsecond') "
                    "WHERE id = :id AND updated_at IS NOT DISTINCT FROM CAST(:stand AS timestamptz) "
                    "AND NOT EXISTS (SELECT 1 FROM oparl_meetings_organizations mo "
                    "WHERE mo.oparlmeeting_id = oparl_meetings.id)"
                ),
                {
                    "id": meeting_id,
                    "schluessel": schluessel,
                    "wert": json.dumps(dict(wert), ensure_ascii=False),
                    "stand": stand,
                },
            )
            await session.commit()
            return bool(getattr(result, "rowcount", 0))

    async def get_active_external_ids_for_body(
        self,
        entity_type: str,
        body_id: UUID,
    ) -> set[str]:
        """
        Alle nicht-tombstoneden external_ids eines Entity-Typs eines Bodies
        (für die Verschwinde-Erkennung von Scraper-Quellen). Nur für Typen
        mit body_id-Spalte.
        """
        model = _ENTITY_MODEL_MAP.get(entity_type)
        if not model or not hasattr(model, "body_id"):
            return set()
        async with self.get_session() as session:
            stmt = select(model.external_id).where(
                model.body_id == body_id,
                model.deleted == False,  # noqa: E712
            )
            result = await session.execute(stmt)
            return {row[0] for row in result.all()}

    async def get_active_meeting_ids_in_window(
        self,
        body_id: UUID,
        window_start: "date_type",
        window_end: "date_type",
    ) -> set[str]:
        """
        Nicht-tombstonede Sitzungen eines Bodies mit Start im Crawl-Fenster
        (Kandidatenmenge der Verschwinde-Erkennung — nur Objekte, die ein
        Full-Crawl des Fensters sicher gesehen haben muss).
        """
        async with self.get_session() as session:
            stmt = select(OParlMeeting.external_id).where(
                OParlMeeting.body_id == body_id,
                OParlMeeting.deleted == False,  # noqa: E712
                OParlMeeting.start.isnot(None),
                func.date(OParlMeeting.start) >= window_start,
                func.date(OParlMeeting.start) <= window_end,
            )
            result = await session.execute(stmt)
            return {row[0] for row in result.all()}

    async def get_meeting_starts(self, source_id: UUID, start: datetime, end: datetime) -> list[datetime]:
        """
        Beginn der Sitzungen aller Kommunen einer Quelle mit Beginn in ``[start, end)``, ohne abgesagte und ohne
        von der Quelle gelöschte (Sitzungstage für den Takt je Quelle, Issue #1026). Höchstens 500 Einträge.
        """
        async with self.get_session() as session:
            stmt = (
                select(OParlMeeting.start)
                .join(OParlBody, OParlMeeting.body_id == OParlBody.id)
                .where(
                    OParlBody.source_id == source_id,
                    OParlMeeting.start >= start,
                    OParlMeeting.start < end,
                    OParlMeeting.cancelled.isnot(True),
                    OParlMeeting.deleted.isnot(True),
                )
                .order_by(OParlMeeting.start)
                .limit(500)
            )
            result = await session.execute(stmt)
            return [row[0] for row in result.all() if row[0] is not None]

    def clear_uuid_caches(self) -> None:
        """
        Leert die FK-UUID-Caches (external_id -> UUID).

        Die Caches beschleunigen FK-Lookups innerhalb eines Sync-Zyklus,
        wachsen im Daemon aber sonst monoton über Zyklen hinweg (Issue #22).
        Der Orchestrator ruft dies am Ende jedes Zyklus auf; Cache-Misses
        danach fallen auf die DB-Lookups zurück.
        """
        self._body_uuid_cache.clear()
        self._meeting_uuid_cache.clear()
        self._paper_uuid_cache.clear()
        self._person_uuid_cache.clear()
        self._organization_uuid_cache.clear()
        self._origin_cache.clear()
        self._meeting_body_cache.clear()
        self._paper_locations_table = None

    # ========== Ereignisse (Journal der Ereignistechnik) ==========

    async def _events_for(self, session: AsyncSession, body_id: UUID | None) -> bool:
        """
        Ob Änderungen an Objekten dieser Kommune Ereignisse schreiben.

        Der Schalter ``INGESTOR_EVENTS_ENABLED`` gilt für alle Quellen. Eine einzelne Quelle nimmt
        ``sync_config["events_enabled"] = false`` aus; ihre Upserts laufen dann wie ausgeschaltet,
        ohne Abfrage des bisherigen Stands. Ohne Quelle gibt es keinen Mandanten für die Hülle.
        """
        if not self.events_enabled or body_id is None:
            return False
        origin = await self._origin(session, body_id)
        return origin.source_id is not None and origin.events

    async def _source_config(self, session: AsyncSession, source_id: UUID) -> dict[str, Any]:
        """``sync_config`` der Quelle (leer, wenn es sie nicht gibt oder der Wert kein Objekt ist)."""
        found = await session.execute(select(OParlSource.sync_config).where(OParlSource.id == source_id))
        sync_config = found.scalar_one_or_none()
        return sync_config if isinstance(sync_config, dict) else {}

    def _source_emits(self, sync_config: dict[str, Any]) -> bool:
        """
        Ob Änderungen aus dieser Quelle Ereignisse schreiben (Schalter und Ausnahme in ``sync_config``).

        Für die Kommune selbst: Vor ihrem ersten Upsert gibt es keine Zeile, über die ``_events_for``
        die Quelle fände.
        """
        return self.events_enabled and sync_config.get(SYNC_CONFIG_EVENTS_KEY) is not False

    async def _origin(self, session: AsyncSession, body_id: UUID) -> _Origin:
        """Herkunft der Ereignisse einer Kommune (zwischengespeichert bis zum Ende des Zyklus)."""
        origin = self._origin_cache.get(body_id)
        if origin is None:
            result = await session.execute(
                select(OParlBody.source_id, OParlBody.name, OParlSource.sync_config)
                .outerjoin(OParlSource, OParlSource.id == OParlBody.source_id)
                .where(OParlBody.id == body_id)
            )
            row = result.first()
            sync_config = row[2] if row is not None and isinstance(row[2], dict) else {}
            origin = _Origin(
                source_id=row[0] if row is not None else None,
                label=(row[1] if row is not None else None) or "unknown",
                events=sync_config.get(SYNC_CONFIG_EVENTS_KEY) is not False,
            )
            self._origin_cache[body_id] = origin
            # Einmal je Zyklus und Kommune, nicht je Objekt
            if origin.source_id is None:
                logger.warning("Kommune %s ohne Quelle: Ihre Änderungen schreiben keine Ereignisse", body_id)
            elif not origin.events:
                logger.info("Quelle %s ist von den Ereignissen ausgenommen (sync_config)", origin.source_id)
        return origin

    @staticmethod
    async def _advance_stamp(session: AsyncSession, model: type, row_id: UUID, modified: datetime | None) -> None:
        """
        ``modified`` und ``updated_at`` doch fortschreiben, wenn sich nach dem Upsert eine Zuordnung geändert hat, die
        das Ereignis nennt (``_stamp_update`` ließ sie stehen). Selten: nur bei geänderten Gremien bzw. Orten.
        """
        await session.execute(
            update(model)
            .where(model.id == row_id)  # type: ignore[attr-defined]
            .values(oparl_modified=modified, public_modified_at=func.now(), updated_at=func.now())
        )

    async def _prior(
        self, session: AsyncSession, model: type, external_id: str, *, lock: bool = True
    ) -> ris_events.Prior | None:
        """
        Stand einer Zeile vor dem Upsert, für den Vergleich, ob sich etwas geändert hat.

        Nur mit eingeschalteten Ereignissen aufrufen. Die Zeile bleibt bis zum Commit gesperrt: Der
        Vergleich gilt damit für genau den Stand, den der folgende Upsert überschreibt, auch wenn ein
        zweiter Abgleich dasselbe Objekt gleichzeitig schreibt. ``None``: Das Objekt ist neu.

        - Gesperrt wird mit ``FOR NO KEY UPDATE``, so stark wie der folgende Upsert selbst (er ändert
          keine Schlüsselspalte). ``FOR UPDATE`` wartete zusätzlich auf jede offene Transaktion, die
          gerade eine Zeile mit Fremdschlüssel auf dieses Objekt einfügt, und hielte solche
          Einfügungen auf.
        - Ein neues Objekt hat noch keine Zeile, die sich sperren ließe. Für diesen Fall nimmt der
          Abgleich eine Sperre auf die Kennung, die bis zum Ende der Transaktion gilt, und liest
          danach noch einmal. Schreiben zwei Abgleiche dasselbe neue Objekt gleichzeitig (etwa eine
          Datei, die in einer Sitzung und in einer Vorlage eingebettet ist), sieht der zweite die
          Zeile des ersten und meldet das Objekt nicht ein zweites Mal als neu.
        - ``lock=False``: Der Upsert entfällt (``_stored_if_same``), gelesen wird ohne Sperre. Schon die Sperre schriebe
          ins Protokoll der Datenbank.
        """
        columns = [model.raw_json, model.deleted, model.deletion_reason]
        if model is OParlAgendaItem:
            columns += [OParlAgendaItem.meeting_id, OParlAgendaItem.public, OParlAgendaItem.result]
        elif model is OParlFile:
            columns += [OParlFile.meeting_id, OParlFile.paper_id, OParlFile.agenda_item_id]
        stmt = select(*columns).where(model.external_id == external_id)
        if lock:
            stmt = stmt.with_for_update(key_share=True)
        row = (await session.execute(stmt)).first()
        if row is None and not lock:
            return None
        if row is None:
            await session.execute(
                text("SELECT pg_advisory_xact_lock(CAST(:space AS integer), hashtext(CAST(:external_id AS text)))"),
                {"space": _NEW_OBJECT_LOCK_CLASS, "external_id": external_id},
            )
            row = (await session.execute(stmt)).first()
            if row is None:
                return None
        stand: dict[str, Any] = {"raw_json": row[0] or {}, "deleted": bool(row[1]), "deletion_reason": row[2]}
        if model is OParlAgendaItem:
            return ris_events.Prior(**stand, meeting_id=row[3], public=row[4] is not False, result=row[5])
        if model is OParlFile:
            return ris_events.Prior(**stand, meeting_id=row[3], paper_id=row[4], agenda_item_id=row[5])
        return ris_events.Prior(**stand)

    async def _emit(
        self,
        session: AsyncSession,
        body_id: UUID | None,
        drafts: list[ris_events.Draft],
        modified: datetime | None = None,
    ) -> None:
        """
        Schreibt Ereignisse in die laufende Transaktion der Sitzung, also vor deren Commit.

        Nur aufrufen, wenn ``_events_for`` die Kommune freigibt. Mandant ist die Quelle der Kommune
        (``source:<uuid>``). ``modified`` ist der Änderungszeitpunkt laut Quelle; liegt er in der
        Zukunft oder fehlt die Zeitzone, gilt der Zeitpunkt des Abgleichs.
        """
        if not drafts or body_id is None:
            return
        origin = await self._origin(session, body_id)
        source_id = origin.source_id
        if source_id is None:
            return
        drafts = await self._without_hidden_agenda_items(session, drafts)
        now = datetime.now(UTC)
        occurred_at = modified if modified is not None and modified.utcoffset() is not None and modified <= now else now
        await events.publish_many(
            session,
            [
                events.NewEvent(
                    type=draft.type,
                    version=draft.version,
                    aggregate_type=draft.aggregate_type,
                    aggregate_id=draft.aggregate_id,
                    tenant_ref=f"source:{source_id}",
                    body_id=body_id,
                    visibility=draft.visibility,
                    operation=draft.operation,
                    occurred_at=occurred_at,
                    payload=draft.payload,
                )
                for draft in drafts
            ],
        )
        for draft in drafts:
            metrics.record_event_published(draft.type, origin.label)

    async def _without_hidden_agenda_items(
        self, session: AsyncSession, drafts: list[ris_events.Draft]
    ) -> list[ris_events.Draft]:
        """
        Ein öffentliches Ereignis nennt keinen nichtöffentlichen Tagesordnungspunkt (Issue #1229): ``agenda_item`` und
        ``previous_agenda_item`` in der Nutzlast fallen weg, wenn der Punkt im Bestand nichtöffentlich ist. Betrifft
        etwa Beratungen an solchen Punkten; die Ereignisse des Punkts selbst gehen nur an nichtöffentliche Empfänger.
        Ein Punkt, den der Bestand noch nicht kennt, bleibt genannt (eine Beratung kommt oft vor ihrem Punkt). Eine
        Abfrage je Aufruf, nur wenn ein öffentliches Ereignis einen Punkt nennt.
        """
        keys = ("agenda_item", "previous_agenda_item")
        named: set[UUID] = set()
        for draft in drafts:
            if draft.visibility != ris_events.OEFFENTLICH or draft.aggregate_type == "AgendaItem":
                continue
            for key in keys:
                value = draft.payload.get(key)
                if not value:
                    continue
                with contextlib.suppress(ValueError):
                    named.add(UUID(str(value)))
        if not named:
            return drafts
        rows = await session.execute(
            select(OParlAgendaItem.id).where(OParlAgendaItem.id.in_(named), OParlAgendaItem.public.is_(False))
        )
        hidden_items = {str(row[0]) for row in rows}
        if not hidden_items:
            return drafts
        result: list[ris_events.Draft] = []
        for draft in drafts:
            hidden = [
                key
                for key in keys
                if draft.visibility == ris_events.OEFFENTLICH
                and draft.aggregate_type != "AgendaItem"
                and str(draft.payload.get(key) or "") in hidden_items
            ]
            if hidden:
                draft = replace(draft, payload={k: v for k, v in draft.payload.items() if k not in hidden})
            result.append(draft)
        return result

    async def _body_of_meeting(self, session: AsyncSession, meeting_id: UUID | None) -> UUID | None:
        """Kommune einer Sitzung (zwischengespeichert bis zum Ende des Zyklus)."""
        if meeting_id is None:
            return None
        if meeting_id not in self._meeting_body_cache:
            result = await session.execute(select(OParlMeeting.body_id).where(OParlMeeting.id == meeting_id))
            self._meeting_body_cache[meeting_id] = result.scalar_one_or_none()
        return self._meeting_body_cache[meeting_id]

    # ========== Bindung an die Quelle ==========

    @staticmethod
    async def _upserted(session: AsyncSession, stmt: Any, entity_type: str, external_id: str) -> Any:
        """
        Upsert ausführen, dessen ON-CONFLICT-Teil an die Quelle gebunden ist (``_owned_by_source_of``), und die Zeile
        aus RETURNING liefern. Ohne Zeile steht die Kennung unter einer anderen Quelle: Nichts wurde geschrieben, die
        Transaktion endet ohne Commit, ``ForeignObjectError``.
        """
        row = (await session.execute(stmt)).first()
        if row is None:
            _note_foreign(entity_type, external_id)
            raise ForeignObjectError(entity_type, external_id)
        return row

    @staticmethod
    async def _stored_if_same(
        session: AsyncSession,
        model: type,
        values: Mapping[str, Any],
        update_set: Mapping[str, Any],
        *,
        where: Any,
        returning: Sequence[Any] | None = None,
        ignore: Sequence[str] = (),
    ) -> Any:
        """
        Die Bestandszeile (``returning``, sonst ihre ``id``), wenn der Upsert sie nicht ändern würde, sonst ``None``.

        Fast jedes Objekt eines Abgleichs ist unverändert. Der Upsert schriebe es trotzdem: eine neue Fassung der Zeile,
        Einträge in ihren Indizes und das Schreibprotokoll dazu, mit der Sperre davor (``_prior``) gleich zweimal. Hier
        vergleicht PostgreSQL jede Spalte des ``update_set`` mit dem Wert, den es ihr gäbe, ohne Sperre und ohne zu
        schreiben. Der Vergleich folgt damit von selbst jeder Änderung am ``update_set``.

        Nicht verglichen werden die Zeitstempel (``_STAMPS``) und ``ignore``. Eine Zeile einer anderen Quelle
        (``where``) gilt als verschieden; der Upsert weist sie dann ab.
        """
        same = []
        for name, value in update_set.items():
            if name in _STAMPS or name in ignore:
                continue
            column = getattr(model, name)
            target = _with_values(value, values) if isinstance(value, ClauseElement) else literal(value, column.type)
            same.append(column.is_not_distinct_from(target))
        columns = returning if returning is not None else [model.id]  # type: ignore[attr-defined]
        stmt = select(*columns).where(model.external_id == values["external_id"], where, *same)  # type: ignore[attr-defined]
        return (await session.execute(stmt)).first()

    @staticmethod
    async def _note_foreign_reference(session: AsyncSession, model: type, entity_type: str, external_id: str) -> None:
        """Verweis, der in der eigenen Quelle nicht auflöst: als abgewiesen zählen, wenn eine andere Quelle ihn hat."""
        stmt = select(model.id).where(model.external_id == external_id).limit(1)  # type: ignore[attr-defined]
        found = await session.execute(stmt)
        if found.first() is not None:
            _note_foreign(f"{entity_type}{FOREIGN_REFERENCE}", external_id)

    # ========== Body Operations ==========

    async def upsert_body(
        self,
        body: ProcessedBody,
        source_id: UUID,
    ) -> UUID:
        """
        Insert or update a body.

        Returns the body UUID. Zeile und Ereignis (``ris.body.changed``) entstehen in einer Transaktion.
        Die Herkunft der Ereignisse ergibt sich erst nach dem Upsert (eine neue Kommune hat vorher keine
        Zeile); ob die Quelle ausgenommen ist, steht vorher an der Quelle selbst.

        Eine neu entdeckte Kommune ist nicht gelistet (``is_listed = false``, Issue #555/#869): Sie erscheint
        weder in Kommunenauswahl, Übersichten und Sitemaps noch legt der Ingestor ihre Dokumente ab, bis sie im
        Admin bewusst gelistet ist. Ausnahme ist die eigene Session-Schnittstelle eines Mandanten
        (``lists_new_bodies``): Ihre Kommune ist gleich gelistet. Bei einer vorhandenen Kommune bleibt
        ``is_listed`` unverändert.

        Eine vorhandene Kommune schreibt nur ihre eigene Quelle (``source_id``); unter einer anderen Quelle bleibt sie
        unverändert, und der Abgleich bricht mit ``ForeignObjectError`` ab, statt ihre Listen zu lesen.
        """
        async with self.get_session() as session:
            sync_config = await self._source_config(session, source_id)
            emit = self._source_emits(sync_config)
            stmt, values = _insert(
                OParlBody,
                id=body.id,
                external_id=body.external_id,
                source_id=source_id,
                name=body.name,
                short_name=body.short_name,
                website=body.website,
                license=body.license,
                classification=body.classification,
                organization_list_url=body.organization_list_url,
                person_list_url=body.person_list_url,
                meeting_list_url=body.meeting_list_url,
                paper_list_url=body.paper_list_url,
                membership_list_url=body.membership_list_url,
                agenda_item_list_url=body.agenda_item_list_url,
                file_list_url=body.file_list_url,
                oparl_created=body.oparl_created,
                oparl_modified=body.oparl_modified,
                public_modified_at=func.now(),
                raw_json=body.raw_json,
                # Nur beim Anlegen; update_set lässt die Spalte aus (ENRICHMENT_FIELDS)
                is_listed=lists_new_bodies(sync_config),
                created_at=func.now(),
                updated_at=func.now(),
            )
            update_set = {
                "name": stmt.excluded.name,
                "short_name": stmt.excluded.short_name,
                "website": stmt.excluded.website,
                "license": stmt.excluded.license,
                # Manuell gepflegte Klassifikation (z. B. "Kreisfreie Stadt")
                # nicht mit NULL ueberschreiben, wenn die Quelle keine liefert
                "classification": func.coalesce(stmt.excluded.classification, OParlBody.classification),
                "organization_list_url": stmt.excluded.organization_list_url,
                "person_list_url": stmt.excluded.person_list_url,
                "meeting_list_url": stmt.excluded.meeting_list_url,
                "paper_list_url": stmt.excluded.paper_list_url,
                "membership_list_url": stmt.excluded.membership_list_url,
                "agenda_item_list_url": stmt.excluded.agenda_item_list_url,
                "file_list_url": stmt.excluded.file_list_url,
                "oparl_created": stmt.excluded.oparl_created,
                "raw_json": stmt.excluded.raw_json,
                # Markierung aufheben, außer bei einer Rücknahme aus Datenschutzgründen
                **_tombstone_update(OParlBody, stmt),
                "updated_at": func.now(),
            }
            owned = OParlBody.source_id == source_id
            stored = await self._stored_if_same(session, OParlBody, values, update_set, where=owned)
            prior = await self._prior(session, OParlBody, body.external_id, lock=stored is None) if emit else None
            emit = emit and not _withheld(prior)
            # Ohne Änderung bleiben ``modified`` und ``updated_at`` stehen (Issue #1229)
            keep = emit and ris_events.unchanged(prior, ris_events.body_events(body.id, body.raw_json or {}, prior))
            _stamp_update(OParlBody, update_set, keep=keep)
            _assert_no_enrichment_overwrite(update_set)
            stmt = stmt.on_conflict_do_update(
                index_elements=["external_id"],
                set_=update_set,
                where=owned,
            ).returning(OParlBody.id)

            row = stored or await self._upserted(session, stmt, "body", body.external_id)
            body_id = row[0]
            if emit and await self._events_for(session, body_id):
                drafts = ris_events.body_events(body_id, body.raw_json or {}, prior)
                await self._emit(session, body_id, drafts, body.oparl_modified)
            await session.commit()

            # Cache the UUID
            self._body_uuid_cache[body.external_id] = body_id

            # Process nested legislative terms; eine Wahlperiode einer anderen Quelle bleibt aus (gezählt)
            for nested in body.nested_entities:
                if isinstance(nested, ProcessedLegislativeTerm):
                    try:
                        await self.upsert_legislative_term(nested, body_id)
                    except ForeignObjectError:
                        continue

            return body_id

    async def update_body_sync_time(self, body_id: UUID) -> None:
        """Update the last sync timestamp for a body."""
        async with self.get_session() as session:
            body = await session.get(OParlBody, body_id)
            if body:
                body.last_sync = datetime.now(UTC)
                await session.commit()

    # ========== Entity Existence Check ==========

    async def batch_check_entities_exist(
        self,
        entity_type: str,
        external_ids: list[str],
    ) -> dict[str, datetime | None]:
        """
        Batch check which entities exist and get their modified dates.

        More efficient than individual checks for a whole page.

        Args:
            entity_type: Type of entity
            external_ids: List of external IDs to check

        Returns:
            Dict mapping external_id -> oparl_modified (or None if not found)

        Maßgeblich ist der jüngere Zeitpunkt aus ``oparl_modified`` und dem ``modified`` der Quelle in ``raw_json``: Ein
        Upsert ohne inhaltliche Änderung lässt ``oparl_modified`` stehen (``_stamp_update``, Issue #1229), die Rohdaten
        tragen aber den Stand der Quelle. Sonst schriebe jeder Lauf ein solches Objekt erneut.
        """
        model_map = {
            "meeting": OParlMeeting,
            "paper": OParlPaper,
            "person": OParlPerson,
            "organization": OParlOrganization,
            "membership": OParlMembership,
            "location": OParlLocation,
            "agendaitem": OParlAgendaItem,
            "consultation": OParlConsultation,
            "file": OParlFile,
            "legislativeterm": OParlLegislativeTerm,
        }

        model = model_map.get(entity_type)
        if not model:
            return {}

        async with self.get_session() as session:
            stmt = select(model.external_id, model.oparl_modified, model.raw_json["modified"].astext).where(
                model.external_id.in_(external_ids)
            )
            result = await session.execute(stmt)
            rows = result.all()

            # Create dict with all IDs defaulting to None
            result_dict: dict[str, datetime | None] = dict.fromkeys(external_ids)
            # Update with found entries
            for external_id, modified, source_modified in rows:
                result_dict[external_id] = _latest(modified, source_modified)

            return result_dict

    async def active_external_ids(self, entity_type: str, body_id: UUID) -> list[str]:
        """
        Kennungen der nicht gelöschten Sitzungen, Vorlagen, TOPs, Beratungen oder Dateien einer Kommune, zuletzt
        Geändertes zuerst (``src/sync/nicht_mehr_gelistet.py``). TOPs gelöschter Sitzungen zählen nicht.
        """
        if entity_type == "agendaitem":
            stmt = (
                select(OParlAgendaItem.external_id)
                .join(OParlMeeting, OParlMeeting.id == OParlAgendaItem.meeting_id)
                .where(
                    OParlMeeting.body_id == body_id,
                    OParlMeeting.deleted.isnot(True),
                    OParlAgendaItem.deleted.isnot(True),
                )
                .order_by(OParlAgendaItem.oparl_modified.desc().nulls_last())
            )
        else:
            model: Any = {
                "meeting": OParlMeeting,
                "paper": OParlPaper,
                "consultation": OParlConsultation,
                "file": OParlFile,
            }[entity_type]
            stmt = (
                select(model.external_id)
                .where(model.body_id == body_id, model.deleted.isnot(True))
                .order_by(model.oparl_modified.desc().nulls_last())
            )
            if entity_type == "consultation":
                # Weitere Schritte einer Beratung führt nur der Bestand (``beratungsschritte``)
                stmt = stmt.where(func.strpos(OParlConsultation.external_id, beratungsschritte.TRENNER) == 0)
        async with self.get_session() as session:
            return list((await session.execute(stmt)).scalars())

    async def mark_entity_deleted(
        self,
        entity_type: str,
        external_id: str,
        modified: datetime | None = None,
        *,
        body_id: UUID,
    ) -> UUID | None:
        """
        Mark an entity as deleted by the source (OParl tombstone).

        Used when OParl servers return items with deleted=true
        (Bonn, Aachen, Köln, ITK Rheinland support this).

        We NEVER physically delete synced objects — they are only flagged
        (deleted=true, deleted_at=now) so the public portals can hide them
        and our own OParl API can serve spec-compliant tombstones. Physical
        deletion happens exclusively via Django's ``purge_deleted`` command
        after an explicit request from the municipality.

        ``oparl_modified`` is advanced to the tombstone's ``modified`` (or
        the detection time) so incremental clients of our OParl API pick up
        the deletion via ``modified_since``.

        Markiert wird nur ein Objekt derselben Quelle wie ``body_id`` (``_owned_by_source_of``); die
        Löschmarkierung einer anderen Quelle zählt als abgewiesen (Sync-Log ``foreign``).

        Mit einer Datei verfällt die KI-Zusammenfassung ihres Vorgangs, in derselben Transaktion und unabhängig vom
        Schalter der Ereignisse (``_forget_summary``).

        Args:
            entity_type: Type of entity
            external_id: The OParl external ID
            modified: ``modified`` timestamp of the source tombstone, if any
            body_id: Kommune des Abgleichs, dessen Quelle den Tombstone liefert

        Returns:
            The internal UUID if the entity was newly marked, else None
            (not found, already marked or belonging to another source).
        """
        model_map = {
            "meeting": OParlMeeting,
            "paper": OParlPaper,
            "person": OParlPerson,
            "organization": OParlOrganization,
            "membership": OParlMembership,
            "location": OParlLocation,
            "agendaitem": OParlAgendaItem,
            "consultation": OParlConsultation,
            "file": OParlFile,
            "legislativeterm": OParlLegislativeTerm,
        }

        model = model_map.get(entity_type)
        if not model:
            return None

        now = datetime.now(UTC)
        # Spalte, über die sich die Kommune des Objekts ergibt (für die Herkunft des Ereignisses)
        if entity_type == "agendaitem":
            parent = OParlAgendaItem.meeting_id
        elif entity_type == "membership":
            parent = OParlMembership.organization_id
        else:
            parent = model.body_id
        returning = [model.id, parent]
        if entity_type == "agendaitem":
            # Ein nichtöffentlicher Punkt meldet seine Löschung nicht öffentlich.
            returning.append(OParlAgendaItem.public)
        elif entity_type == "file":
            returning.append(OParlFile.paper_id)
        async with self.get_session() as session:
            stmt = (
                update(model)
                .where(
                    model.external_id == external_id,
                    model.deleted == False,  # noqa: E712
                    _owned_by_source_of(model, body_id),
                )
                .values(
                    deleted=True,
                    deleted_at=now,
                    deletion_reason=ris_events.REASON_DELETED_AT_SOURCE,
                    oparl_modified=modified or now,
                    updated_at=func.now(),
                )
                .returning(*returning)
            )
            result = await session.execute(stmt)
            row = result.first()
            entity_id = row[0] if row is not None else None
            if row is None:
                # Nichts markiert: unbekannt, schon markiert oder ein Objekt einer anderen Quelle
                found = await session.execute(
                    select(model.id).where(model.external_id == external_id, model.deleted == False).limit(1)  # noqa: E712
                )
                if found.first() is not None:
                    _note_foreign(f"{entity_type}{FOREIGN_DELETION}", external_id)
            if row is not None and entity_type == "file":
                await self._forget_summary(session, row[2])
            if row is not None and self.events_enabled:
                # Rücknahme melden, in derselben Transaktion wie die Markierung
                public, meeting_id = True, None
                if entity_type == "agendaitem":
                    body_id = await self._body_of_meeting(session, row[1])
                    public, meeting_id = row[2] is not False, row[1]
                elif entity_type == "membership":
                    found = await session.execute(
                        select(OParlOrganization.body_id).where(OParlOrganization.id == row[1])
                    )
                    body_id = found.scalar_one_or_none()
                else:
                    body_id = row[1]
                drafts = ris_events.depublished_events(entity_type, row[0], public=public, meeting_id=meeting_id)
                # Eine geteilte Wahlperiode verschwindet für jede Kommune, die sie nutzt (Issue #1453)
                kommunen = (
                    await self._nutzer_der_wahlperiode(session, row[0], body_id)
                    if entity_type == "legislativeterm" and body_id is not None
                    else [body_id]
                )
                for kommune in kommunen:
                    if await self._events_for(session, kommune):
                        await self._emit(session, kommune, drafts, modified)
            await session.commit()
            return entity_id

    @staticmethod
    async def _forget_summary(session: AsyncSession, paper_id: UUID | None) -> None:
        """
        KI-Zusammenfassung und Finanzcheck eines Vorgangs verwerfen, dessen Anlage die Quelle gelöscht hat (ohne
        eigenen Commit).

        Die Zusammenfassung fasst alle Anlagen zusammen. Eine gelöschte Anlage ist gesperrt: Ihr Inhalt darf nicht
        über die öffentliche Zusammenfassung weiterleben, bis der Löschlauf der Anwendung sie nach Wochen verwirft.
        Dieselben Felder wie ``insight_core.models.SourceDeletionModel._forget_summaries``; die Anwendung erstellt
        die Zusammenfassung bei Bedarf neu, ohne diese Anlage. Sitzungsdokumente haben keinen Vorgang.

        Ohne Bedingung auf eine vorhandene Zusammenfassung: Das UPDATE trifft die Zeile des Vorgangs immer und wartet
        damit auf die Anwendung, wenn sie gerade eine Zusammenfassung speichert; danach verwirft es auch diese.
        """
        if paper_id is None:
            return
        await session.execute(
            update(OParlPaper)
            .where(OParlPaper.id == paper_id)
            .values(
                summary=None,
                summary_hinweis="",
                summary_einfach=None,
                summary_stand="",
                summary_prompt_fassung=0,
                finanzcheck=None,
            )
        )

    # ========== Meeting Operations ==========

    async def superseded_meetings(self, body_id: UUID, vorsatz: str) -> list[tuple[str, list[str]]]:
        """
        Sitzungen der Kommune, die die Quelle unter neuer Kennung weiterführt, mit den Kennungen ihrer noch nicht
        markierten Tagesordnungspunkte (Issue #868, Regeln in ``src/sync/ersetzte_sitzungen.py``): Eine nicht
        markierte Sitzung derselben Kommune steht unter der Kennung mit ``vorsatz`` vor dem letzten Teil, beginnt am
        selben Tag, und die Quelle hat die alte Fassung zuletzt vor der neuen geändert. Nur lesend.
        """
        alt = aliased(OParlMeeting)
        neu = aliased(OParlMeeting)
        # Letzter Teil der Adresse bekommt den Vorsatz; Kennungen, die ihn schon tragen, haben keinen Nachfolger
        nachfolger = func.regexp_replace(alt.external_id, r"/([^/?#]+)$", rf"/{vorsatz}\1")
        async with self.get_session() as session:
            result = await session.execute(
                select(alt.id, alt.external_id)
                .join(
                    neu,
                    and_(
                        neu.external_id == nachfolger,
                        neu.body_id == alt.body_id,
                        neu.deleted == False,  # noqa: E712
                    ),
                )
                .where(
                    alt.body_id == body_id,
                    alt.deleted == False,  # noqa: E712
                    alt.external_id.op("!~")(rf"/{vorsatz}[^/?#]+$"),
                    func.date(alt.start) == func.date(neu.start),
                    alt.oparl_modified < neu.oparl_modified,
                )
                .order_by(alt.external_id)
            )
            sitzungen = [(row[0], row[1]) for row in result.all()]
            if not sitzungen:
                return []
            punkte: dict[UUID, list[str]] = {meeting_id: [] for meeting_id, _ in sitzungen}
            result = await session.execute(
                select(OParlAgendaItem.meeting_id, OParlAgendaItem.external_id)
                .where(
                    OParlAgendaItem.meeting_id.in_(list(punkte)),
                    OParlAgendaItem.deleted == False,  # noqa: E712
                )
                .order_by(OParlAgendaItem.external_id)
            )
            for meeting_id, external_id in result.all():
                punkte[meeting_id].append(external_id)
        return [(external_id, punkte[meeting_id]) for meeting_id, external_id in sitzungen]

    async def upsert_meeting(
        self,
        meeting: ProcessedMeeting,
        body_id: UUID,
    ) -> UUID:
        """
        Insert or update a meeting.

        Zeile, Zuordnung der Gremien und Ereignis entstehen in einer Transaktion: Wer auf das
        Ereignis hin beim Bestand nachliest, sieht die Sitzung mit ihren Gremien.

        Nur an die eigene Quelle gebunden (``_owned_by_source_of``): Eine Sitzung einer anderen Quelle bleibt
        unverändert (``ForeignObjectError``), zugeordnet werden nur Gremien der eigenen Quelle, und eingebettete
        Objekte einer anderen Quelle bleiben aus.
        """
        # Gremien vorab auflösen (eigene Lesesitzung), damit die Zuordnung in die Transaktion des
        # Upserts passt. Batched lookup (cache-first, DB fallback).
        org_ids: list[UUID] = []
        #: Gremien, die die Quelle nennt, die aber nicht im Bestand stehen (Issue #1441); gezählt erst nach dem
        #: Schreiben, damit eine als fremd abgewiesene Sitzung nicht mitzählt (Issue #1453)
        org_unresolved = 0
        org_urls = _normalized_urls((meeting.raw_json or {}).get("organization"))
        if org_urls:
            org_map = await self.get_organization_ids_by_external_ids(org_urls, body_id)
            org_ids = [org_map[url] for url in org_urls if url in org_map]
            org_unresolved = len(set(org_urls) - set(org_map))

        async with self.get_session() as session:
            stmt, values = _insert(
                OParlMeeting,
                id=meeting.id,
                external_id=meeting.external_id,
                body_id=body_id,
                name=meeting.name,
                meeting_state=meeting.meeting_state,
                cancelled=meeting.cancelled,
                start=meeting.start,
                end=meeting.end,
                location_name=meeting.location_name,
                location_address=meeting.location_address,
                oparl_created=meeting.oparl_created,
                oparl_modified=meeting.oparl_modified,
                public_modified_at=func.now(),
                raw_json=meeting.raw_json,
                created_at=func.now(),
                updated_at=func.now(),
                **_extension_columns(meeting.protocol_approval, MEETING_COLUMNS),
            )
            update_set = {
                "name": stmt.excluded.name,
                "meeting_state": stmt.excluded.meeting_state,
                "cancelled": stmt.excluded.cancelled,
                "start": stmt.excluded.start,
                "end": stmt.excluded.end,
                "location_name": stmt.excluded.location_name,
                "location_address": stmt.excluded.location_address,
                **{name: getattr(stmt.excluded, name) for name in MEETING_COLUMNS},
                "oparl_created": stmt.excluded.oparl_created,
                # Der Name aus dem öffentlichen Kalender (Issue #1505) übersteht den Abgleich, auch den vollen
                "raw_json": stmt.excluded.raw_json.op("||")(
                    func.jsonb_strip_nulls(
                        func.jsonb_build_object(KALENDER_ANGABE, OParlMeeting.raw_json[KALENDER_ANGABE])
                    )
                ),
                # Markierung aufheben, außer bei einer Rücknahme aus Datenschutzgründen
                **_tombstone_update(OParlMeeting, stmt),
                "updated_at": func.now(),
            }
            owned = _owned_by_source_of(OParlMeeting, body_id)
            stored = await self._stored_if_same(session, OParlMeeting, values, update_set, where=owned)
            if stored is not None and await self._organizations_of(session, stored[0]) != set(org_ids):
                stored = None  # Neue Zuordnung der Gremien: unter der Sperre schreiben wie jede andere Änderung
            emit = await self._events_for(session, body_id)
            prior = await self._prior(session, OParlMeeting, meeting.external_id, lock=stored is None) if emit else None
            emit = emit and not _withheld(prior)
            # Ohne Änderung bleiben ``modified`` und ``updated_at`` stehen (Issue #1229)
            keep = emit and ris_events.unchanged(
                prior, ris_events.meeting_events(meeting.id, meeting.raw_json or {}, prior, ids=self.id_bases)
            )
            _stamp_update(OParlMeeting, update_set, keep=keep)
            _assert_no_enrichment_overwrite(update_set)
            stmt = stmt.on_conflict_do_update(
                index_elements=["external_id"],
                set_=update_set,
                where=owned,
            ).returning(OParlMeeting.id)

            row = stored or await self._upserted(session, stmt, "meeting", meeting.external_id)
            meeting_id = row[0]
            # Link M2M organizations from raw_json, vor dem Commit
            organizations_changed = stored is None and await self._link_meeting_organizations(
                session, meeting_id, org_ids, compare=prior is not None
            )
            if keep and organizations_changed:
                # Die Zuordnung der Gremien ist eine Änderung der Sitzung (``meeting_events``)
                await self._advance_stamp(session, OParlMeeting, meeting_id, meeting.oparl_modified)
            if emit:
                drafts = ris_events.meeting_events(
                    meeting_id,
                    meeting.raw_json or {},
                    prior,
                    organizations_changed=organizations_changed,
                    ids=self.id_bases,
                )
                await self._emit(session, body_id, drafts, meeting.oparl_modified)
            await session.commit()
            _note_unresolved(UNRESOLVED_MEETING_ORGANIZATION, org_unresolved)

            self._meeting_uuid_cache[(body_id, meeting.external_id)] = meeting_id
            self._meeting_body_cache[meeting_id] = body_id

            # Process nested entities; Objekte einer anderen Quelle bleiben aus (gezählt), die übrigen laufen weiter
            for nested in meeting.nested_entities:
                try:
                    if isinstance(nested, ProcessedAgendaItem):
                        await self.upsert_agenda_item(nested, meeting_id)
                    elif isinstance(nested, ProcessedFile):
                        await self.upsert_file(nested, body_id, meeting_id=meeting_id)
                    elif isinstance(nested, ProcessedLocation):
                        await self.upsert_location(nested, body_id)
                except ForeignObjectError:
                    continue

            return meeting_id

    @staticmethod
    async def _organizations_of(session: AsyncSession, meeting_id: UUID) -> set[UUID]:
        """Gremien, die der Sitzung zugeordnet sind (``oparl_meetings_organizations``)."""
        found = await session.execute(
            text("SELECT oparlorganization_id FROM oparl_meetings_organizations WHERE oparlmeeting_id = :mid"),
            {"mid": meeting_id},
        )
        return {row[0] for row in found}

    async def _link_meeting_organizations(
        self,
        session: AsyncSession,
        meeting_id: UUID,
        org_ids: list[UUID],
        *,
        compare: bool,
    ) -> bool:
        """
        Ordnet einer Sitzung ihre Gremien zu (``oparl_meetings_organizations``), in der Transaktion
        des Upserts und ohne eigenen Commit.

        Nennt die Quelle kein Gremium mehr oder ist keines davon im Bestand, wird die bisherige
        Zuordnung entfernt (Issue #553): Die Zuordnung folgt dem Objekt der Quelle, sonst nennte das
        Ereignis ``organization`` als geändert, der Bestand aber noch das alte Gremium. Eine unveränderte
        Zuordnung wird nicht neu geschrieben. Rückgabe ``True``, wenn sie sich geändert hat (beim Entfernen
        immer, sonst nur mit ``compare``: die Sitzung stand schon im Bestand; für das Ereignis).
        """
        if not org_ids:
            removed = await session.execute(
                text(
                    "DELETE FROM oparl_meetings_organizations WHERE oparlmeeting_id = :mid "
                    "RETURNING oparlorganization_id"
                ),
                {"mid": meeting_id},
            )
            return removed.first() is not None
        if await self._organizations_of(session, meeting_id) == set(org_ids):
            return False
        # Clear existing M2M links
        await session.execute(
            text("DELETE FROM oparl_meetings_organizations WHERE oparlmeeting_id = :mid"),
            {"mid": meeting_id},
        )
        # Insert new M2M links
        for oid in org_ids:
            await session.execute(
                text(
                    "INSERT INTO oparl_meetings_organizations (oparlmeeting_id, oparlorganization_id) "
                    "VALUES (:mid, :oid) ON CONFLICT DO NOTHING"
                ),
                {"mid": meeting_id, "oid": oid},
            )
        return compare

    async def get_meeting_uuid(self, external_id: str, body_id: UUID) -> UUID | None:
        """
        UUID einer Sitzung derselben Quelle wie die Kommune ``body_id`` (zwischengespeichert). Eine Sitzung einer
        anderen Quelle löst nicht auf; der Verweis zählt als abgewiesen (Sync-Log ``foreign``).
        """
        key = (body_id, external_id)
        if key in self._meeting_uuid_cache:
            return self._meeting_uuid_cache[key]

        async with self.get_session() as session:
            stmt = select(OParlMeeting.id).where(
                OParlMeeting.external_id == external_id, _owned_by_source_of(OParlMeeting, body_id)
            )
            result = await session.execute(stmt)
            uuid = result.scalar_one_or_none()
            if uuid:
                self._meeting_uuid_cache[key] = uuid
            else:
                await self._note_foreign_reference(session, OParlMeeting, "meeting", external_id)
            return uuid

    async def get_meeting_start(self, meeting_id: UUID) -> datetime | None:
        """Beginn einer Sitzung im Bestand."""
        async with self.get_session() as session:
            stmt = select(OParlMeeting.start).where(OParlMeeting.id == meeting_id)
            return (await session.execute(stmt)).scalar_one_or_none()

    # ========== Paper Operations ==========

    async def upsert_paper(
        self,
        paper: ProcessedPaper,
        body_id: UUID,
    ) -> UUID:
        """
        Insert or update a paper.

        Zeile, Zuordnung der Orte und Ereignis entstehen in einer Transaktion: Wer auf das Ereignis
        hin beim Bestand nachliest, sieht die Vorlage mit ihren Orten.

        Nur an die eigene Quelle gebunden wie ``upsert_meeting`` (Vorlage, Orte, eingebettete Objekte).
        """
        # Eingebettete Orte zuerst (eigene Transaktion je Ort, kein Bezug auf die Vorlage): Die
        # Verknüpfung unten findet sie dann im Bestand. Ein Ort einer anderen Quelle bleibt aus (gezählt).
        for nested in paper.nested_entities:
            if isinstance(nested, ProcessedLocation):
                try:
                    await self.upsert_location(nested, body_id)
                except ForeignObjectError:
                    continue

        async with self.get_session() as session:
            stmt, values = _insert(
                OParlPaper,
                id=paper.id,
                external_id=paper.external_id,
                body_id=body_id,
                name=paper.name,
                reference=paper.reference,
                paper_type=paper.paper_type,
                date=paper.date,
                oparl_created=paper.oparl_created,
                oparl_modified=paper.oparl_modified,
                public_modified_at=func.now(),
                raw_json=paper.raw_json,
                created_at=func.now(),
                updated_at=func.now(),
            )
            update_set = {
                "name": stmt.excluded.name,
                "reference": stmt.excluded.reference,
                "paper_type": stmt.excluded.paper_type,
                "date": stmt.excluded.date,
                "oparl_created": stmt.excluded.oparl_created,
                "raw_json": stmt.excluded.raw_json,
                # Markierung aufheben, außer bei einer Rücknahme aus Datenschutzgründen
                **_tombstone_update(OParlPaper, stmt),
                "updated_at": func.now(),
            }
            owned = _owned_by_source_of(OParlPaper, body_id)
            stored = await self._stored_if_same(session, OParlPaper, values, update_set, where=owned)
            emit = await self._events_for(session, body_id)
            prior = await self._prior(session, OParlPaper, paper.external_id, lock=stored is None) if emit else None
            emit = emit and not _withheld(prior)
            # Ohne Änderung bleiben ``modified`` und ``updated_at`` stehen (Issue #1229)
            keep = emit and ris_events.unchanged(prior, ris_events.paper_events(paper.id, paper.raw_json or {}, prior))
            _stamp_update(OParlPaper, update_set, keep=keep)
            _assert_no_enrichment_overwrite(update_set)
            stmt = stmt.on_conflict_do_update(
                index_elements=["external_id"],
                set_=update_set,
                where=owned,
            ).returning(OParlPaper.id)

            row = stored or await self._upserted(session, stmt, "paper", paper.external_id)
            paper_id = row[0]
            # Link official OParl locations (M2M table managed by Django), vor dem Commit. Auch ohne Orte:
            # Nennt die Quelle keinen mehr, wird die bisherige Zuordnung entfernt (Issue #553).
            locations_changed = await self._link_paper_locations(
                session, paper_id, paper.location_external_ids, body_id
            )
            if keep and locations_changed:
                # Die Zuordnung der Orte ist eine Änderung der Vorlage (``paper_events``)
                await self._advance_stamp(session, OParlPaper, paper_id, paper.oparl_modified)
            # Beratungen, die die Vorlage nicht mehr nennt, mit der neuen Liste der Vorlage festschreiben
            unlisted = await self._mark_unlisted_consultations(session, paper_id, paper, body_id)
            if emit:
                drafts = ris_events.paper_events(
                    paper_id, paper.raw_json or {}, prior, locations_changed=locations_changed
                )
                for consultation_id in unlisted:
                    drafts += ris_events.depublished_events("consultation", consultation_id)
                await self._emit(session, body_id, drafts, paper.oparl_modified)
            await session.commit()

            self._paper_uuid_cache[(body_id, paper.external_id)] = paper_id

            # Process nested entities (Orte stehen schon im Bestand, siehe oben); Objekte einer anderen Quelle bleiben
            # aus (gezählt), die übrigen laufen weiter
            for nested in paper.nested_entities:
                try:
                    if isinstance(nested, ProcessedFile):
                        await self.upsert_file(nested, body_id, paper_id=paper_id)
                    elif isinstance(nested, ProcessedConsultation):
                        await self.upsert_consultation(nested, body_id, paper_id)
                except ForeignObjectError:
                    continue

            return paper_id

    async def _mark_unlisted_consultations(
        self, session: AsyncSession, paper_id: UUID, paper: ProcessedPaper, body_id: UUID
    ) -> list[UUID]:
        """
        Beratungen der Vorlage, die ihre eingebettete Liste nicht mehr nennt, als in der Quelle gelöscht markieren
        (ohne eigenen Commit, in der Transaktion der Vorlage). Liefert die neu markierten Zeilen.

        Die eingebettete Liste einer Vorlage ist vollständig (OParl: ``Paper.consultation``). more! rubin (OParl 1.0,
        ohne Beratungsliste am Body) legt bei jeder Änderung einer Vorlage alle ihre Beratungen unter neuen Kennungen
        an; die alten liefert die Quelle nicht mehr (Einzelabruf: leere Liste). Auch Kommunen mit eigener
        Beratungsliste melden eine gestrichene Beratung nicht immer dort als gelöscht (``deleted: true``): Die Stadt
        Münster lässt eine aus der Beratungsfolge gestrichene Beratung einfach weg (Einzelabruf: HTTP 401 wie für
        jede unbekannte Kennung). Ohne Markierung blieben solche Beratungen stehen, die Beratungsfolge zeigte Phantome.

        Die Vorlage muss ``consultation`` als Liste eingebetteter Objekte nennen, jedes mit Kennung; sonst bleibt
        alles, wie es ist (Scraper-Quellen, Vorlagen ohne die Angabe, unlesbare Einträge, bloße Verweise). Ein
        bloßer Verweis brächte keine Beratung mit, deren Upsert eine frühere Markierung aufhöbe. Eine leere Liste
        markiert alle. Nennt die Vorlage ihren Stand (``modified``), bleibt eine Beratung, die die Quelle danach
        geändert hat: Die Liste der Vorlage kann sie dann noch nicht kennen.
        Markiert wird wie bei ``mark_entity_deleted``: nur unmarkierte Zeilen der eigenen Quelle, Grund
        ``quelle_geloescht``; eine Rücknahme aus Datenschutzgründen bleibt unberührt. Nennt die Quelle eine solche
        Beratung später wieder, hebt ``upsert_consultation`` die Markierung auf (``_tombstone_update``).
        """
        listed = (paper.raw_json or {}).get("consultation")
        if not isinstance(listed, list):
            return []
        external_ids: list[str] = []
        for entry in listed:
            external_id = entry.get("id") if isinstance(entry, dict) else None
            if not isinstance(external_id, str) or not external_id:
                return []
            external_ids.append(external_id)
        now = datetime.now(UTC)
        conditions = [
            OParlConsultation.paper_id == paper_id,
            OParlConsultation.deleted == False,  # noqa: E712
            _owned_by_source_of(OParlConsultation, body_id),
        ]
        if external_ids:
            # Ein weiterer Schritt (Vertagung) steht mit seiner Beratung in der Liste
            beratung = func.split_part(OParlConsultation.external_id, beratungsschritte.TRENNER, 1)
            conditions.append(beratung.not_in(external_ids))
        if paper.oparl_modified is not None:
            conditions.append(
                or_(
                    OParlConsultation.oparl_modified.is_(None),
                    OParlConsultation.oparl_modified <= paper.oparl_modified,
                )
            )
        result = await session.execute(
            update(OParlConsultation)
            .where(*conditions)
            .values(
                deleted=True,
                deleted_at=now,
                deletion_reason=ris_events.REASON_DELETED_AT_SOURCE,
                oparl_modified=now,
                updated_at=func.now(),
            )
            .returning(OParlConsultation.id)
        )
        marked = [row[0] for row in result.fetchall()]
        if marked:
            console.print(
                f"[dim]  Vorlage {paper.external_id}: {len(marked)} Beratung(en) nicht mehr genannt, "
                "als gelöscht markiert[/dim]"
            )
        return marked

    async def _link_paper_locations(
        self,
        session: AsyncSession,
        paper_id: UUID,
        location_external_ids: list[str],
        body_id: UUID,
    ) -> bool:
        """
        Link a paper to its official OParl locations via oparl_papers_locations, in der Transaktion
        des Upserts und ohne eigenen Commit.

        Only links locations that already exist in the database (embedded
        objects are upserted beforehand; unresolved string refs are skipped
        and picked up on a later sync once the location list is fetched).
        Defensive: if the M2M table does not exist yet (Django migration
        not applied), the link step is skipped with a warning. Das wird vorab geprüft (einmal je
        Zyklus), nicht am Fehler erkannt: Ein Fehler machte die Transaktion des Upserts ungültig.
        Jeder Fehler beim Zuordnen bricht deshalb den Upsert ab; Vorlage und Ereignis werden nie
        ohne die Zuordnung festgeschrieben.

        Die Zuordnung folgt dem Objekt der Quelle (Issue #553): Orte, die die Quelle nicht mehr nennt
        oder die nicht im Bestand sind, werden entfernt, auch wenn sie keinen Ort mehr nennt. Die
        übernommenen Koordinaten (``OParlPaper.locations``, Herkunft ``oparl``) räumt Django danach
        auf (``apply_oparl_locations`` im Georef-Lauf); der Ingestor schreibt dieses Feld nie.

        Zugeordnet werden nur Orte derselben Quelle wie die Kommune ``body_id`` (``_owned_by_source_of``).

        Rückgabe ``True``, wenn ein Ort neu zugeordnet oder entfernt wurde (für das Ereignis).
        """
        if self._paper_locations_table is None:
            found = await session.execute(text("SELECT to_regclass('oparl_papers_locations') IS NOT NULL"))
            self._paper_locations_table = bool(found.scalar())
            if not self._paper_locations_table:
                console.print("[yellow]Paper-Location-Link übersprungen (Tabelle fehlt)[/yellow]")
        if not self._paper_locations_table:
            return False

        location_ids: list[UUID] = []
        if location_external_ids:
            stmt = select(OParlLocation.id).where(
                OParlLocation.external_id.in_(location_external_ids), _owned_by_source_of(OParlLocation, body_id)
            )
            location_ids = [row[0] for row in (await session.execute(stmt)).fetchall()]
        # Entfernen, was die Quelle nicht mehr nennt (Index über oparlpaper_id, oparllocation_id)
        if location_ids:
            remove = text(
                "DELETE FROM oparl_papers_locations WHERE oparlpaper_id = :pid "
                "AND oparllocation_id NOT IN :lids RETURNING oparllocation_id"
            ).bindparams(bindparam("lids", expanding=True))
            removed = await session.execute(remove, {"pid": paper_id, "lids": location_ids})
        else:
            removed = await session.execute(
                text("DELETE FROM oparl_papers_locations WHERE oparlpaper_id = :pid RETURNING oparllocation_id"),
                {"pid": paper_id},
            )
        changed = removed.first() is not None
        for loc_id in location_ids:
            inserted = await session.execute(
                text(
                    "INSERT INTO oparl_papers_locations (oparlpaper_id, oparllocation_id) "
                    "VALUES (:pid, :lid) ON CONFLICT DO NOTHING RETURNING oparllocation_id"
                ),
                {"pid": paper_id, "lid": loc_id},
            )
            changed = inserted.first() is not None or changed
        return changed

    async def get_paper_uuid(self, external_id: str, body_id: UUID) -> UUID | None:
        """
        UUID einer Vorlage derselben Quelle wie die Kommune ``body_id`` (zwischengespeichert). Eine Vorlage einer
        anderen Quelle löst nicht auf; der Verweis zählt als abgewiesen (Sync-Log ``foreign``).
        """
        key = (body_id, external_id)
        if key in self._paper_uuid_cache:
            return self._paper_uuid_cache[key]

        async with self.get_session() as session:
            stmt = select(OParlPaper.id).where(
                OParlPaper.external_id == external_id, _owned_by_source_of(OParlPaper, body_id)
            )
            result = await session.execute(stmt)
            uuid = result.scalar_one_or_none()
            if uuid:
                self._paper_uuid_cache[key] = uuid
            else:
                await self._note_foreign_reference(session, OParlPaper, "paper", external_id)
            return uuid

    async def unknown_consultations_of_meetings(
        self, body_id: UUID, since: datetime, until: datetime
    ) -> list[tuple[str, datetime | None]]:
        """
        Beratungen, die Tagesordnungspunkte der Sitzungen dieser Kommune zwischen ``since`` und ``until`` nennen und
        die es im Bestand nicht gibt (Nachladen, Issue #1523): Kennung und Beginn der frühesten Sitzung, die sie
        nennt. Nur nicht gelöschte Punkte und Sitzungen, nur Verweise als Adresse. Eine Abfrage.
        """
        async with self.get_session() as session:
            rows = await session.execute(
                _UNKNOWN_CONSULTATIONS_OF_MEETINGS, {"body": body_id, "von": since, "bis": until}
            )
            return [(row[0], row[1]) for row in rows]

    async def unknown_meetings_of_consultations(self, body_id: UUID, after: str, limit: int) -> list[str]:
        """Sitzungen, die Beratungen der Kommune nennen und die fehlen, der Kennung nach ab ``after``."""
        return await self._unknown_references(
            _UNKNOWN_MEETINGS_OF_CONSULTATIONS, body_id, after, limit, vorsatz=RENAMED_MEETING_PREFIX
        )

    async def unknown_consultations_of_body(self, body_id: UUID, after: str, limit: int) -> list[str]:
        """Beratungen, die Tagesordnungspunkte der Kommune nennen und die fehlen, der Kennung nach ab ``after``."""
        return await self._unknown_references(_UNKNOWN_CONSULTATIONS_OF_BODY, body_id, after, limit)

    async def _unknown_references(
        self, statement: Any, body_id: UUID, after: str, limit: int, **weitere: str
    ) -> list[str]:
        async with self.get_session() as session:
            rows = await session.execute(statement, {"body": body_id, "nach": after, "hoechstens": limit, **weitere})
            return [row[0] for row in rows]

    async def deleted_at_source(self, body_id: UUID, since: datetime, after: str, limit: int) -> list[tuple[str, str]]:
        """
        Vorlagen und Sitzungen (``("paper"|"meeting", Kennung)``), die die Quelle seit ``since`` ganz oder in Teilen
        gelöscht hat, der Kennung nach ab ``after`` (``src/sync/loeschmarken_pruefen.py``).
        """
        async with self.get_session() as session:
            rows = await session.execute(
                _DELETED_AT_SOURCE,
                {
                    "body": body_id,
                    "seit": since,
                    "nach": after,
                    "hoechstens": limit,
                    "grund": ris_events.REASON_DELETED_AT_SOURCE,
                    "datenschutz": ris_events.REASON_PRIVACY,
                },
            )
            return [(row[0], row[1]) for row in rows]

    async def note_gap_round(self, source_id: UUID, body: str, kind: str, state: dict[str, str]) -> None:
        """Stand des Nachladens einer Kommune für ``kind`` festhalten (``src/sync/luecken_nachladen.py``)."""

        def change(sync_config: dict[str, Any]) -> bool:
            stored = sync_config.get(SYNC_CONFIG_GAP_ROUNDS_KEY)
            bodies = dict(stored) if isinstance(stored, dict) else {}
            before = bodies.get(body)
            entry = {**(before if isinstance(before, dict) else {}), kind: state}
            if entry == before:
                return False
            sync_config[SYNC_CONFIG_GAP_ROUNDS_KEY] = {**bodies, body: entry}
            return True

        await self._change_sync_config(OParlSource.id == source_id, change)

    async def source_sync_config(self, source_id: UUID) -> dict[str, Any]:
        """``sync_config`` der Quelle (leer, wenn es sie nicht gibt)."""
        async with self.get_session() as session:
            return await self._source_config(session, source_id)

    async def note_consultation_fetches(
        self, source_id: UUID, attempts: Mapping[str, str], keep_after: datetime
    ) -> None:
        """
        Versuche des Nachladens festhalten (``sync_config[key]``: Beratung → Zeitpunkt, Issue #1523), unter
        Zeilensperre; Einträge vor ``keep_after`` fallen dabei weg.
        """

        def change(sync_config: dict[str, Any]) -> bool:
            stored = sync_config.get(SYNC_CONFIG_CONSULTATION_FETCHES_KEY)
            before = dict(stored) if isinstance(stored, dict) else {}
            kept: dict[str, str] = {}
            for ref, stamp in {**before, **attempts}.items():
                when = _utc_stamp(stamp)
                if isinstance(ref, str) and when is not None and when >= keep_after:
                    kept[ref] = stamp
            if kept == before:
                return False
            if kept:
                sync_config[SYNC_CONFIG_CONSULTATION_FETCHES_KEY] = kept
            else:
                sync_config.pop(SYNC_CONFIG_CONSULTATION_FETCHES_KEY, None)
            return True

        await self._change_sync_config(OParlSource.id == source_id, change)

    # ========== Person Operations ==========

    async def upsert_person(
        self,
        person: ProcessedPerson,
        body_id: UUID,
    ) -> UUID:
        """Insert or update a person; Zeile und Ereignis (``ris.person.changed``) in einer Transaktion."""
        async with self.get_session() as session:
            stmt, values = _insert(
                OParlPerson,
                id=person.id,
                external_id=person.external_id,
                body_id=body_id,
                name=person.name,
                family_name=person.family_name,
                given_name=person.given_name,
                title=person.title,
                gender=person.gender,
                email=person.email,
                phone=person.phone,
                oparl_created=person.oparl_created,
                oparl_modified=person.oparl_modified,
                public_modified_at=func.now(),
                raw_json=person.raw_json,
                created_at=func.now(),
                updated_at=func.now(),
            )
            update_set = {
                "name": stmt.excluded.name,
                "family_name": stmt.excluded.family_name,
                "given_name": stmt.excluded.given_name,
                "title": stmt.excluded.title,
                "gender": stmt.excluded.gender,
                "email": stmt.excluded.email,
                "phone": stmt.excluded.phone,
                "oparl_created": stmt.excluded.oparl_created,
                "raw_json": stmt.excluded.raw_json,
                # Markierung aufheben, außer bei einer Rücknahme aus Datenschutzgründen
                **_tombstone_update(OParlPerson, stmt),
                "updated_at": func.now(),
            }
            owned = _owned_by_source_of(OParlPerson, body_id)
            stored = await self._stored_if_same(session, OParlPerson, values, update_set, where=owned)
            if stored is not None:
                self._person_uuid_cache[(body_id, person.external_id)] = stored[0]
                return stored[0]
            emit = await self._events_for(session, body_id)
            prior = await self._prior(session, OParlPerson, person.external_id) if emit else None
            emit = emit and not _withheld(prior)
            # Ohne Änderung bleiben ``modified`` und ``updated_at`` stehen (Issue #1229)
            keep = emit and ris_events.unchanged(
                prior, ris_events.person_events(person.id, person.raw_json or {}, prior)
            )
            _stamp_update(OParlPerson, update_set, keep=keep)
            _assert_no_enrichment_overwrite(update_set)
            stmt = stmt.on_conflict_do_update(
                index_elements=["external_id"],
                set_=update_set,
                where=owned,
            ).returning(OParlPerson.id)

            person_id = (await self._upserted(session, stmt, "person", person.external_id))[0]
            if emit:
                drafts = ris_events.person_events(person_id, person.raw_json or {}, prior)
                await self._emit(session, body_id, drafts, person.oparl_modified)
            await session.commit()

            self._person_uuid_cache[(body_id, person.external_id)] = person_id
            return person_id

    # ========== Organization Operations ==========

    async def upsert_organization(
        self,
        org: ProcessedOrganization,
        body_id: UUID,
    ) -> UUID:
        """Insert or update an organization; Zeile und Ereignis (``ris.organization.changed``) in einer Transaktion."""
        async with self.get_session() as session:
            stmt, values = _insert(
                OParlOrganization,
                id=org.id,
                external_id=org.external_id,
                body_id=body_id,
                name=org.name,
                short_name=org.short_name,
                organization_type=org.organization_type,
                classification=org.classification,
                start_date=org.start_date,
                end_date=org.end_date,
                website=org.website,
                oparl_created=org.oparl_created,
                oparl_modified=org.oparl_modified,
                public_modified_at=func.now(),
                raw_json=org.raw_json,
                created_at=func.now(),
                updated_at=func.now(),
            )
            update_set = {
                "name": stmt.excluded.name,
                "short_name": stmt.excluded.short_name,
                "organization_type": stmt.excluded.organization_type,
                "classification": stmt.excluded.classification,
                "start_date": stmt.excluded.start_date,
                "end_date": stmt.excluded.end_date,
                "website": stmt.excluded.website,
                "oparl_created": stmt.excluded.oparl_created,
                "raw_json": stmt.excluded.raw_json,
                # Markierung aufheben, außer bei einer Rücknahme aus Datenschutzgründen
                **_tombstone_update(OParlOrganization, stmt),
                "updated_at": func.now(),
            }
            owned = _owned_by_source_of(OParlOrganization, body_id)
            stored = await self._stored_if_same(session, OParlOrganization, values, update_set, where=owned)
            if stored is not None:
                self._organization_uuid_cache[(body_id, org.external_id)] = stored[0]
                return stored[0]
            emit = await self._events_for(session, body_id)
            prior = await self._prior(session, OParlOrganization, org.external_id) if emit else None
            emit = emit and not _withheld(prior)
            # Ohne Änderung bleiben ``modified`` und ``updated_at`` stehen (Issue #1229)
            keep = emit and ris_events.unchanged(
                prior, ris_events.organization_events(org.id, org.raw_json or {}, prior)
            )
            _stamp_update(OParlOrganization, update_set, keep=keep)
            _assert_no_enrichment_overwrite(update_set)
            stmt = stmt.on_conflict_do_update(
                index_elements=["external_id"],
                set_=update_set,
                where=owned,
            ).returning(OParlOrganization.id)

            org_id = (await self._upserted(session, stmt, "organization", org.external_id))[0]
            if emit:
                drafts = ris_events.organization_events(org_id, org.raw_json or {}, prior)
                await self._emit(session, body_id, drafts, org.oparl_modified)
            await session.commit()

            self._organization_uuid_cache[(body_id, org.external_id)] = org_id
            return org_id

    async def get_person_ids_by_external_ids(
        self,
        external_ids: list[str],
        body_id: UUID,
    ) -> dict[str, UUID]:
        """
        Resolve person external_ids to UUIDs with one batched SELECT.

        Replaces the former global FK cache pre-load (which pulled ALL
        persons into memory). Resolved IDs are added to the instance cache
        so subsequent lookups (e.g. upsert_membership) are free.

        Nur Personen derselben Quelle wie die Kommune ``body_id`` (``_owned_by_source_of``); Personen anderer
        Quellen fehlen im Ergebnis wie unbekannte.

        Returns:
            Dict mapping external_id -> UUID. External IDs not found in the
            database are absent from the result.
        """
        return await self._resolve_ids(OParlPerson, self._person_uuid_cache, external_ids, body_id)

    async def get_organization_ids_by_external_ids(
        self,
        external_ids: list[str],
        body_id: UUID,
    ) -> dict[str, UUID]:
        """
        Resolve organization external_ids to UUIDs with one batched SELECT.

        Same contract as get_person_ids_by_external_ids: cached-first,
        missing IDs resolved in a single WHERE external_id IN (...) query,
        results cached; not-found IDs are absent from the result dict. Nur Gremien derselben Quelle wie ``body_id``.
        """
        return await self._resolve_ids(OParlOrganization, self._organization_uuid_cache, external_ids, body_id)

    async def _resolve_ids(
        self,
        model: type,
        cache: dict[tuple[UUID, str], UUID],
        external_ids: list[str],
        body_id: UUID,
    ) -> dict[str, UUID]:
        """Kennungen derselben Quelle wie ``body_id`` auflösen: erst Zwischenspeicher, dann eine Abfrage."""
        result_map: dict[str, UUID] = {}
        missing: list[str] = []
        for ext_id in external_ids:
            cached = cache.get((body_id, ext_id))
            if cached is not None:
                result_map[ext_id] = cached
            else:
                missing.append(ext_id)

        if missing:
            async with self.get_session() as session:
                stmt = select(model.external_id, model.id).where(  # type: ignore[attr-defined]
                    model.external_id.in_(missing),  # type: ignore[attr-defined]
                    _owned_by_source_of(model, body_id),
                )
                result = await session.execute(stmt)
                for ext_id, uuid in result.all():
                    cache[(body_id, ext_id)] = uuid
                    result_map[ext_id] = uuid

        return result_map

    # ========== Agenda Item Operations ==========

    async def get_agenda_items_of_meeting(self, meeting_external_id: str) -> list[dict[str, Any]]:
        """
        Tagesordnungspunkte einer Sitzung im Bestand, auch als gelöscht markierte: ``id``, ``external_id``,
        ``number``, ``name``, ``public``, ``order``, ``deleted``, die Beratung aus ``raw_json`` (``consultation``, als
        Verweis) und die abgelöste Kennung (``previous_id``, :data:`PREVIOUS_ID_FIELD`). Für die Umstellung der
        Kennungen beim Abruf aus Sitzungsseiten und ihren Rückweg (Issue #863). Leer ohne die Sitzung im Bestand.
        """
        async with self.get_session() as session:
            stmt = (
                select(
                    OParlAgendaItem.id,
                    OParlAgendaItem.external_id,
                    OParlAgendaItem.number,
                    OParlAgendaItem.name,
                    OParlAgendaItem.public,
                    OParlAgendaItem.order,
                    OParlAgendaItem.deleted,
                    OParlAgendaItem.raw_json["consultation"].astext,
                    OParlAgendaItem.raw_json[PREVIOUS_ID_FIELD].astext,
                )
                .join(OParlMeeting, OParlMeeting.id == OParlAgendaItem.meeting_id)
                .where(OParlMeeting.external_id == meeting_external_id)
            )
            rows = (await session.execute(stmt)).all()
        fields = ("id", "external_id", "number", "name", "public", "order", "deleted", "consultation", "previous_id")
        return [dict(zip(fields, row, strict=True)) for row in rows]

    async def get_active_agenda_item_ids(self, meeting_external_ids: list[str]) -> dict[str, set[str]]:
        """
        Kennungen der nicht als gelöscht markierten Tagesordnungspunkte je Sitzung (Löschabgleich der Tagesordnung,
        Issue #863). Sitzungen ohne solche Punkte fehlen.
        """
        result: dict[str, set[str]] = {}
        async with self.get_session() as session:
            for start in range(0, len(meeting_external_ids), 500):
                stmt = (
                    select(OParlMeeting.external_id, OParlAgendaItem.external_id)
                    .join(OParlMeeting, OParlMeeting.id == OParlAgendaItem.meeting_id)
                    .where(
                        OParlMeeting.external_id.in_(meeting_external_ids[start : start + 500]),
                        OParlAgendaItem.deleted.is_(False),
                    )
                )
                for meeting, item in (await session.execute(stmt)).all():
                    result.setdefault(meeting, set()).add(item)
        return result

    async def get_meeting_agendas_of_source(self, source_id: UUID) -> list[tuple[str, list[Any]]]:
        """Sitzungen einer Quelle mit der Tagesordnung, wie die Quelle sie zuletzt lieferte (``raw_json``, #863)."""
        async with self.get_session() as session:
            stmt = (
                select(OParlMeeting.external_id, OParlMeeting.raw_json["agendaItem"])
                .join(OParlBody, OParlBody.id == OParlMeeting.body_id)
                .where(OParlBody.source_id == source_id)
                .order_by(OParlMeeting.external_id)
            )
            rows = (await session.execute(stmt)).all()
        return [(external_id, agenda if isinstance(agenda, list) else []) for external_id, agenda in rows]

    async def rename_agenda_items(
        self, meeting_external_id: str, renames: Mapping[str, str], *, source_id: UUID, keep_previous: bool = True
    ) -> int:
        """
        Schreibt die Kennung (``external_id``) von Tagesordnungspunkten einer Sitzung in place um; ``id`` bleibt.

        Wie beim Umzug einer Quelle mit neuer Form der Adressen (ADR ``docs/adr/20260929-kanonisches-modell.md``,
        Nachtrag #88): Notizen, Positionen, Suchindex und Ereignisse hängen an der Zeile und bleiben gültig;
        ``check_ris_ids`` zählt die Zeilen danach als „Kennung abweichend“, das ist gewollt. Mit um ziehen die Kennung
        in ``raw_json`` des Punkts, die Verweise der Beratungen (Spalte und ``raw_json["agendaItem"]``) und die
        Tagesordnung in ``raw_json`` der Sitzung: Der folgende Abruf meldet so keine Änderung, die keine ist.

        ``keep_previous``: die bisherige Kennung als :data:`PREVIOUS_ID_FIELD` am Punkt festhalten (Umstellung);
        ``False`` entfernt sie (Rückweg). Nur Punkte dieser Sitzung; ein Ziel, das schon vergeben ist, und Ketten
        (Ziel einer Umschreibung ist Quelle einer anderen) bleiben unberührt. Eine Transaktion. Rückgabe: Zahl der
        umgeschriebenen Punkte.

        ``source_id``: Quelle, deren Abruf umschreibt. Gehört die Sitzung zu einer anderen Quelle, geschieht nichts;
        nachgezogen werden nur Beratungen dieser Quelle (und solche ohne Kommune).
        """
        targets = set(renames.values())
        pairs = [(old, new) for old, new in renames.items() if old != new and old not in targets]
        if not pairs:
            return 0
        async with self.get_session() as session:
            meeting = (
                await session.execute(
                    select(OParlMeeting.id, OParlMeeting.raw_json)
                    .join(OParlBody, OParlBody.id == OParlMeeting.body_id)
                    .where(OParlMeeting.external_id == meeting_external_id, OParlBody.source_id == source_id)
                )
            ).first()
            if meeting is None:
                return 0
            meeting_id, meeting_raw = meeting
            taken = set(
                (
                    await session.execute(
                        select(OParlAgendaItem.external_id).where(OParlAgendaItem.external_id.in_(sorted(targets)))
                    )
                ).scalars()
            )
            done: dict[str, str] = {}
            for old, new in pairs:
                if new in taken:
                    continue
                kept = {"id": new, PREVIOUS_ID_FIELD: old} if keep_previous else {"id": new}
                raw = (
                    func.coalesce(OParlAgendaItem.raw_json, literal({}, JSONB))
                    .op("-", return_type=JSONB)(literal(PREVIOUS_ID_FIELD, Text))
                    .op("||", return_type=JSONB)(literal(kept, JSONB))
                )
                row = (
                    await session.execute(
                        update(OParlAgendaItem)
                        .where(OParlAgendaItem.external_id == old, OParlAgendaItem.meeting_id == meeting_id)
                        .values(
                            external_id=new,
                            raw_json=raw,
                            updated_at=func.now(),
                        )
                        .returning(OParlAgendaItem.id)
                    )
                ).first()
                if row is None:
                    continue
                await session.execute(
                    _RENAME_CONSULTATION_REFERENCE,
                    {"old": old, "new": new, "meeting": meeting_external_id, "source": source_id},
                )
                taken.add(new)
                done[old] = new
            agenda = meeting_raw.get("agendaItem") if isinstance(meeting_raw, dict) else None
            if done and isinstance(agenda, list):
                for entry in agenda:
                    if isinstance(entry, dict) and entry.get("id") in done:
                        old = entry["id"]
                        entry["id"] = done[old]
                        if keep_previous:
                            entry[PREVIOUS_ID_FIELD] = old
                        else:
                            entry.pop(PREVIOUS_ID_FIELD, None)
                await session.execute(
                    update(OParlMeeting).where(OParlMeeting.id == meeting_id).values(raw_json=meeting_raw)
                )
            await session.commit()
        return len(done)

    async def upsert_agenda_item(
        self,
        item: ProcessedAgendaItem,
        meeting_id: UUID,
    ) -> UUID:
        """
        Insert or update an agenda item.

        Ein vorhandener Punkt wird nur geschrieben, wenn seine Sitzung derselben Quelle gehört wie ``meeting_id``
        (``_owned_by_source_of``), sonst ``ForeignObjectError``.
        """
        async with self.get_session() as session:
            # Kommune der Sitzung: Herkunft der Ereignisse und Quelle, an die der Upsert gebunden ist
            body_id = await self._body_of_meeting(session, meeting_id)
            stmt, values = _insert(
                OParlAgendaItem,
                id=item.id,
                external_id=item.external_id,
                meeting_id=meeting_id,
                number=item.number,
                order=item.order,
                name=item.name,
                public=item.public,
                result=item.result,
                result_from_file=item.result_from_file,
                resolution_text=item.resolution_text,
                oparl_created=item.oparl_created,
                oparl_modified=item.oparl_modified,
                public_modified_at=func.now(),
                raw_json=item.raw_json,
                created_at=func.now(),
                updated_at=func.now(),
                **_extension_columns(item.decision, AGENDA_ITEM_COLUMNS + DERIVED_AGENDA_ITEM_COLUMNS),
            )
            update_set = {
                "meeting_id": meeting_id,
                "number": stmt.excluded.number,
                "order": stmt.excluded.order,
                "name": stmt.excluded.name,
                "public": stmt.excluded.public,
                "result": stmt.excluded.result,
                "result_from_file": stmt.excluded.result_from_file,
                "resolution_text": stmt.excluded.resolution_text,
                **{name: getattr(stmt.excluded, name) for name in AGENDA_ITEM_COLUMNS + DERIVED_AGENDA_ITEM_COLUMNS},
                "oparl_created": stmt.excluded.oparl_created,
                "raw_json": stmt.excluded.raw_json,
                # Markierung aufheben, außer bei einer Rücknahme aus Datenschutzgründen
                **_tombstone_update(OParlAgendaItem, stmt),
                "updated_at": func.now(),
            }
            owned = _owned_by_source_of(OParlAgendaItem, body_id)
            stored = await self._stored_if_same(session, OParlAgendaItem, values, update_set, where=owned)
            emit = await self._events_for(session, body_id)
            prior = await self._prior(session, OParlAgendaItem, item.external_id) if emit and stored is None else None
            emit = emit and not _withheld(prior)
            # Auch das Ergebnis aus der Beschlussdatei gibt die Schnittstelle als ``result`` aus
            stand: dict[str, Any] = {
                "meeting_id": meeting_id,
                "public": item.public is not False,
                "result_changed": prior is not None and prior.result != item.result,
            }
            # Ohne Änderung bleiben ``modified`` und ``updated_at`` stehen (Issue #1229)
            keep = emit and ris_events.unchanged(
                prior, ris_events.agenda_item_events(item.id, item.raw_json or {}, prior, **stand)
            )
            _stamp_update(OParlAgendaItem, update_set, keep=keep)
            _assert_no_enrichment_overwrite(update_set)
            stmt = stmt.on_conflict_do_update(
                index_elements=["external_id"],
                set_=update_set,
                where=owned,
            ).returning(OParlAgendaItem.id)

            row = stored or await self._upserted(session, stmt, "agendaitem", item.external_id)
            item_id = row[0]
            if emit and stored is None:
                drafts = ris_events.agenda_item_events(item_id, item.raw_json or {}, prior, **stand)
                await self._emit(session, body_id, drafts, item.oparl_modified)
            # Rückverweis: Nennt der Punkt eine Beratung ohne Tagesordnungspunkt, bekommt sie diesen (Issue #1523)
            consultation_ref = agenda_item_consultation_reference(item.raw_json)
            if consultation_ref is not None:
                await self._link_consultation_to_agenda_item(
                    session,
                    consultation_ref,
                    agenda_item_external_id=item.external_id,
                    agenda_item_id=item_id,
                    meeting_id=meeting_id,
                    body_id=body_id,
                )
            await session.commit()
            return item_id

    # ========== File Operations ==========

    async def upsert_file(
        self,
        file: ProcessedFile,
        body_id: UUID,
        paper_id: UUID | None = None,
        meeting_id: UUID | None = None,
        agenda_item_id: UUID | None = None,
        agenda_item_public: bool = True,
    ) -> UUID:
        """
        Insert or update a file.

        Eine vorhandene Datei schreibt nur ihre eigene Quelle (``_owned_by_source_of``), sonst ``ForeignObjectError``.
        ``paper_id``, ``meeting_id`` und ``agenda_item_id`` kommen aus Verweisen, die nur in der eigenen Quelle
        auflösen; ohne Angabe bleibt ein vorhandener Bezug stehen. Hängt die Datei an einem nichtöffentlichen Punkt
        (``agenda_item_public``), ist ihr Ereignis trotzdem öffentlich, nennt den Punkt aber nicht
        (``ris_events.without_agenda_item``): Die Schnittstelle gibt die Datei aus, und der Änderungsfeed muss sie
        nennen (Issue #1229).

        Hängt die Datei an einer anderen Vorlage oder Sitzung, bleibt sie dort, solange diese sie nennt
        (``_keep_parents``). Sonst wechselt sie, und das Ereignis nennt die frühere (``previous_paper`` bzw.
        ``previous_meeting``, Issue #1229), ebenso einen früheren Tagesordnungspunkt, wenn er öffentlich ist.
        """
        async with self.get_session() as session:
            # Unverändert? Dann ohne Sperre fertig. Größe und Format ergänzt die Ablage der Anwendung: kein Unterschied
            owned = _owned_by_source_of(OParlFile, body_id)
            parents = await self._keep_parents(session, file.external_id, None, paper_id, meeting_id)
            _, values, update_set = self._file_upsert(file, body_id, *parents, agenda_item_id)
            stored = await self._stored_if_same(
                session, OParlFile, values, update_set, where=owned, ignore=("size", "mime_type")
            )
            if stored is not None:
                return stored[0]

            emit = await self._events_for(session, body_id)
            prior = await self._prior(session, OParlFile, file.external_id) if emit else None
            emit = emit and not _withheld(prior)
            # Eine Datei an mehreren Vorlagen oder Sitzungen bleibt an der bisherigen (sonst Wechsel mit jedem Abgleich)
            paper_id, meeting_id = await self._keep_parents(session, file.external_id, prior, paper_id, meeting_id)
            stmt, _, update_set = self._file_upsert(file, body_id, paper_id, meeting_id, agenda_item_id)
            # Ohne Änderung bleiben ``modified`` und ``updated_at`` stehen (Issue #1229)
            keep = emit and ris_events.unchanged(
                prior,
                ris_events.file_events(
                    file.id,
                    file.raw_json or {},
                    prior,
                    paper_id=paper_id,
                    meeting_id=meeting_id,
                    ids=self.id_bases,
                    agenda_item_id=agenda_item_id,
                ),
            )
            _stamp_update(OParlFile, update_set, keep=keep)
            if keep:
                # Größe und Format ergänzt die Ablage der Anwendung (mit Ereignis); ein Abgleich ohne Änderung der
                # Quelle setzt sie nicht ohne Ereignis zurück (Issue #1229)
                update_set["size"] = OParlFile.size
                update_set["mime_type"] = OParlFile.mime_type

            _assert_no_enrichment_overwrite(update_set)
            stmt = stmt.on_conflict_do_update(
                index_elements=["external_id"],
                set_=update_set,
                where=owned,
            ).returning(OParlFile.id)

            file_id = (await self._upserted(session, stmt, "file", file.external_id))[0]
            if emit:
                drafts = ris_events.file_events(
                    file_id,
                    file.raw_json or {},
                    prior,
                    paper_id=paper_id,
                    meeting_id=meeting_id,
                    ids=self.id_bases,
                    agenda_item_id=agenda_item_id,
                )
                if any(draft.payload.get("agenda_item") for draft in drafts) and not (
                    agenda_item_public
                    and await self._agenda_item_public(session, body_id, agenda_item_id, file.raw_json or {})
                ):
                    drafts = [ris_events.without_agenda_item(draft) for draft in drafts]
                drafts = [await self._without_hidden_previous(session, body_id, draft) for draft in drafts]
                await self._emit(session, body_id, drafts, file.oparl_modified)
            await session.commit()
            return file_id

    @staticmethod
    def _file_upsert(
        file: ProcessedFile,
        body_id: UUID,
        paper_id: UUID | None,
        meeting_id: UUID | None,
        agenda_item_id: UUID | None,
    ) -> tuple[Any, dict[str, Any], dict[str, Any]]:
        """``INSERT`` einer Datei, seine Werte und das ``update_set``; ohne Angabe bleibt ein Bezug stehen."""
        stmt, values = _insert(
            OParlFile,
            id=file.id,
            external_id=file.external_id,
            body_id=body_id,
            paper_id=paper_id,
            meeting_id=meeting_id,
            agenda_item_id=agenda_item_id,
            name=file.name,
            file_name=file.file_name,
            mime_type=file.mime_type,
            size=file.size,
            access_url=file.access_url,
            download_url=file.download_url,
            file_date=file.date,
            oparl_created=file.oparl_created,
            oparl_modified=file.oparl_modified,
            public_modified_at=func.now(),
            raw_json=file.raw_json,
            text_extraction_status="pending",
            created_at=func.now(),
            updated_at=func.now(),
        )

        # Build update set - only update paper_id/meeting_id if we have values
        # This prevents overwriting existing links when syncing standalone files
        update_set = {
            "name": stmt.excluded.name,
            "file_name": stmt.excluded.file_name,
            "mime_type": stmt.excluded.mime_type,
            # Ohne Größenangabe der Quelle bleibt eine vorhandene Größe stehen (Issue #786)
            "size": func.coalesce(stmt.excluded.size, OParlFile.size),
            "access_url": stmt.excluded.access_url,
            "download_url": stmt.excluded.download_url,
            "file_date": stmt.excluded.file_date,
            "oparl_created": stmt.excluded.oparl_created,
            "raw_json": stmt.excluded.raw_json,
            # Markierung aufheben, außer bei einer Rücknahme aus Datenschutzgründen
            **_tombstone_update(OParlFile, stmt),
            "updated_at": func.now(),
        }

        # Only update paper_id if provided (don't overwrite existing link)
        if paper_id is not None:
            update_set["paper_id"] = paper_id
        # Only update meeting_id if provided
        if meeting_id is not None:
            update_set["meeting_id"] = meeting_id
        if agenda_item_id is not None:
            update_set["agenda_item_id"] = agenda_item_id
        return stmt, values, update_set

    async def _keep_parents(
        self,
        session: AsyncSession,
        external_id: str,
        prior: ris_events.Prior | None,
        paper_id: UUID | None,
        meeting_id: UUID | None,
    ) -> tuple[UUID | None, UUID | None]:
        """
        Vorlage und Sitzung, die der Upsert der Datei ``external_id`` schreiben soll: ``None``, wo die bisherige bleibt.

        Die Zeile kennt nur eine Vorlage und eine Sitzung. Bettet jetzt eine andere die Datei ein, bleibt die bisherige,
        solange sie nicht gelöscht ist und die Datei in ihren Rohdaten nennt (``FILE_FIELDS``, als Adresse oder
        eingebettetes Objekt). Eine Datei an zwei Vorlagen (oder als Niederschrift der einen und Anlage der nächsten
        Sitzung) wechselte sonst mit jedem Abgleich hin und her, und jeder Wechsel wäre eine Änderung beider. Nennt die
        bisherige sie nicht mehr, ist es ein echter Wechsel.
        """
        if paper_id is None and meeting_id is None:
            return paper_id, meeting_id
        if prior is not None:
            current_paper, current_meeting = prior.paper_id, prior.meeting_id
        else:
            row = (
                await session.execute(
                    select(OParlFile.paper_id, OParlFile.meeting_id).where(OParlFile.external_id == external_id)
                )
            ).first()
            current_paper, current_meeting = (row[0], row[1]) if row is not None else (None, None)
        if (
            paper_id is not None
            and current_paper not in (None, paper_id)
            and await self._still_lists(session, OParlPaper, current_paper, external_id)
        ):
            paper_id = None
        if (
            meeting_id is not None
            and current_meeting not in (None, meeting_id)
            and await self._still_lists(session, OParlMeeting, current_meeting, external_id)
        ):
            meeting_id = None
        return paper_id, meeting_id

    @staticmethod
    async def _still_lists(session: AsyncSession, model: type, row_id: UUID, external_id: str) -> bool:
        """Nennt die Vorlage bzw. Sitzung ``row_id`` (nicht gelöscht) die Datei in ihren Rohdaten (``FILE_FIELDS``)?"""
        raw = model.raw_json  # type: ignore[attr-defined]
        named = [
            condition
            for name in FILE_FIELDS[model]
            for condition in (
                raw[name].astext == external_id,
                raw[name]["id"].astext == external_id,
                raw[name].contains([external_id]),
                raw[name].contains([{"id": external_id}]),
            )
        ]
        listed = select(model.id).where(  # type: ignore[attr-defined]
            model.id == row_id,  # type: ignore[attr-defined]
            model.deleted.is_(False),  # type: ignore[attr-defined]
            or_(*named),
        )
        return (await session.execute(listed)).first() is not None

    async def _without_hidden_previous(
        self, session: AsyncSession, body_id: UUID, draft: ris_events.Draft
    ) -> ris_events.Draft:
        """
        Ereignis einer Datei ohne ``previous_agenda_item``, wenn der frühere Tagesordnungspunkt nichtöffentlich ist: Ein
        Ereignis nennt keine Kennung eines nichtöffentlichen Punkts, und öffentlich hat er die Datei nie ausgegeben.
        """
        earlier = draft.payload.get("previous_agenda_item")
        if not earlier or draft.visibility != ris_events.OEFFENTLICH:
            return draft
        if await self._agenda_item_public(session, body_id, UUID(str(earlier)), {}):
            return draft
        payload = {key: value for key, value in draft.payload.items() if key != "previous_agenda_item"}
        return replace(draft, payload=payload)

    async def _agenda_item_public(
        self, session: AsyncSession, body_id: UUID, item_id: UUID | None, raw: Mapping[str, Any]
    ) -> bool:
        """
        Ist der Tagesordnungspunkt, den ein Datei-Ereignis nennt, öffentlich? Gelesen in der Transaktion, die das
        Ereignis veröffentlicht, und bis zum Commit geteilt gesperrt (``FOR SHARE``): Stellt der Abgleich der Punkte
        ihn gleichzeitig nichtöffentlich, wartet einer auf den anderen, und das Ereignis trägt die Sichtbarkeit zum
        Zeitpunkt der Veröffentlichung. Der Punkt kommt aus ``item_id`` oder, bei eingebetteten Dateien, aus dem
        Rückverweis ``agendaItem`` derselben Quelle. Ist er nicht zu finden, gilt er als nichtöffentlich: Das
        Ereignis nennt seine Kennung.
        """
        query = select(OParlAgendaItem.public)
        if item_id is not None:
            query = query.where(OParlAgendaItem.id == item_id)
        else:
            ref = raw.get("agendaItem")
            if isinstance(ref, list | tuple):
                ref = ref[0] if ref else None
            if isinstance(ref, Mapping):
                ref = ref.get("id")
            if not isinstance(ref, str) or not ref:
                return False
            query = query.where(OParlAgendaItem.external_id == ref, _owned_by_source_of(OParlAgendaItem, body_id))
        row = (await session.execute(query.with_for_update(read=True))).first()
        return row is not None and row[0] is not False

    async def get_agenda_item_ref(self, external_id: str, body_id: UUID) -> tuple[UUID, UUID, bool] | None:
        """
        Zeile, Sitzung und ``public`` eines Tagesordnungspunkts derselben Quelle wie die Kommune ``body_id``;
        ``None``, wenn es ihn dort nicht gibt (ein Punkt einer anderen Quelle zählt als abgewiesener Verweis).
        """
        async with self.get_session() as session:
            found = await session.execute(
                select(OParlAgendaItem.id, OParlAgendaItem.meeting_id, OParlAgendaItem.public).where(
                    OParlAgendaItem.external_id == external_id, _owned_by_source_of(OParlAgendaItem, body_id)
                )
            )
            row = found.first()
            if row is None:
                await self._note_foreign_reference(session, OParlAgendaItem, "agendaitem", external_id)
                return None
            return row[0], row[1], row[2] is not False

    async def upsert_agenda_item_files(self, item: ProcessedAgendaItem, body_id: UUID) -> int:
        """
        Dateien direkt am Tagesordnungspunkt (``auxiliaryFile``, ``resolutionFile``) mit Bezug zum Punkt und zu seiner
        Sitzung schreiben, nachdem der Punkt gespeichert ist. Anträge hängen so etwa als Datei am Punkt, ohne
        Beratung und Vorlage; bisher übernahm der Ingestor sie nicht. Wie Sitzungsdokumente haben sie keinen Vorgang.

        Der Punkt muss im Bestand derselben Quelle stehen; eine Datei einer anderen Quelle bleibt aus (gezählt), die
        übrigen laufen weiter, auch nach einem anderen Fehler beim Schreiben einer Datei (im Log genannt): Der Punkt
        ist dann schon geschrieben, und eine fehlende Datei holt die nächste Änderung des Punkts oder der Vollabgleich
        nach. Nennt der Punkt eine Datei nur als Verweis, bekommt eine schon gespeicherte Datei den Bezug
        (``_link_agenda_item_files``); die Reihenfolge von Datei- und Punkteliste spielt so keine Rolle. Liefert die
        Zahl der geschriebenen Dateien.
        """
        files = [nested for nested in item.nested_entities if isinstance(nested, ProcessedFile)]
        embedded = {file.external_id for file in files}
        referenced = [ref for ref in item.references.get("files", []) if ref and ref not in embedded]
        if (not files and not referenced) or not item.external_id:
            return 0
        ref = await self.get_agenda_item_ref(item.external_id, body_id)
        if ref is None:
            return 0
        item_id, meeting_id, public = ref
        stored = 0
        for file in files:
            try:
                await self.upsert_file(
                    file, body_id, meeting_id=meeting_id, agenda_item_id=item_id, agenda_item_public=public
                )
            except ForeignObjectError:
                continue
            except Exception as e:  # noqa: BLE001 - die übrigen Dateien des Punkts trotzdem schreiben
                console.print(
                    f"[yellow]  Datei {file.external_id} am Punkt {item.external_id} nicht gespeichert: {e}[/yellow]"
                )
                continue
            stored += 1
        if referenced:
            await self._link_agenda_item_files(referenced, item_id, meeting_id, body_id, public=public)
        return stored

    async def _link_agenda_item_files(
        self, external_ids: list[str], item_id: UUID, meeting_id: UUID, body_id: UUID, *, public: bool = True
    ) -> None:
        """
        Gespeicherten Dateien, die ein Punkt nur als Verweis nennt, den Bezug zum Punkt (und, wenn leer, zur Sitzung)
        geben; ein vorhandener Bezug zu einem Punkt bleibt. Nur Dateien derselben Quelle; mit ``ris.file.changed``
        (``added``, neue Zugehörigkeit, Sitzung aus der Zeile), in einer Transaktion. Bei einem nichtöffentlichen
        Punkt nennt das (öffentliche) Ereignis den Punkt nicht (``ris_events.without_agenda_item``, Issue #1229).
        """
        async with self.get_session() as session:
            result = await session.execute(
                update(OParlFile)
                .where(
                    OParlFile.external_id.in_(external_ids),
                    OParlFile.agenda_item_id.is_(None),
                    _owned_by_source_of(OParlFile, body_id),
                )
                .values(
                    agenda_item_id=item_id,
                    meeting_id=func.coalesce(OParlFile.meeting_id, meeting_id),
                    updated_at=func.now(),
                )
                .returning(
                    OParlFile.id, OParlFile.raw_json, OParlFile.paper_id, OParlFile.meeting_id, OParlFile.deleted
                )
            )
            linked = result.fetchall()
            if linked and await self._events_for(session, body_id):
                drafts: list[ris_events.Draft] = []
                for file_id, raw, paper_id, file_meeting_id, deleted in linked:
                    if deleted:
                        continue
                    prior = ris_events.Prior(raw_json=raw or {}, paper_id=paper_id, meeting_id=file_meeting_id)
                    drafts += ris_events.file_events(
                        file_id,
                        raw or {},
                        prior,
                        paper_id=paper_id,
                        meeting_id=file_meeting_id,
                        ids=self.id_bases,
                        agenda_item_id=item_id,
                    )
                if drafts and not (public and await self._agenda_item_public(session, body_id, item_id, {})):
                    drafts = [ris_events.without_agenda_item(draft) for draft in drafts]
                await self._emit(session, body_id, drafts, None)
            await session.commit()

    # ========== Location Operations ==========

    async def upsert_location(
        self,
        location: ProcessedLocation,
        body_id: UUID,
    ) -> UUID:
        """Insert or update a location; Zeile und Ereignis (``ris.location.changed``) in einer Transaktion."""
        async with self.get_session() as session:
            stmt, values = _insert(
                OParlLocation,
                id=location.id,
                external_id=location.external_id,
                body_id=body_id,
                description=location.description,
                street_address=location.street_address,
                room=location.room,
                postal_code=location.postal_code,
                locality=location.locality,
                geojson=location.geojson,
                oparl_created=location.oparl_created,
                oparl_modified=location.oparl_modified,
                public_modified_at=func.now(),
                raw_json=location.raw_json,
                created_at=func.now(),
                updated_at=func.now(),
            )
            update_set = {
                "description": stmt.excluded.description,
                "street_address": stmt.excluded.street_address,
                "room": stmt.excluded.room,
                "postal_code": stmt.excluded.postal_code,
                "locality": stmt.excluded.locality,
                "geojson": stmt.excluded.geojson,
                "oparl_created": stmt.excluded.oparl_created,
                "raw_json": stmt.excluded.raw_json,
                # Markierung aufheben, außer bei einer Rücknahme aus Datenschutzgründen
                **_tombstone_update(OParlLocation, stmt),
                "updated_at": func.now(),
            }
            owned = _owned_by_source_of(OParlLocation, body_id)
            stored = await self._stored_if_same(session, OParlLocation, values, update_set, where=owned)
            if stored is not None:
                return stored[0]
            emit = await self._events_for(session, body_id)
            prior = await self._prior(session, OParlLocation, location.external_id) if emit else None
            emit = emit and not _withheld(prior)
            # Ohne Änderung bleiben ``modified`` und ``updated_at`` stehen (Issue #1229)
            keep = emit and ris_events.unchanged(
                prior, ris_events.location_events(location.id, location.raw_json or {}, prior)
            )
            _stamp_update(OParlLocation, update_set, keep=keep)
            _assert_no_enrichment_overwrite(update_set)
            stmt = stmt.on_conflict_do_update(
                index_elements=["external_id"],
                set_=update_set,
                where=owned,
            ).returning(OParlLocation.id)

            location_id = (await self._upserted(session, stmt, "location", location.external_id))[0]
            if emit:
                drafts = ris_events.location_events(location_id, location.raw_json or {}, prior)
                await self._emit(session, body_id, drafts, location.oparl_modified)
            await session.commit()
            return location_id

    # ========== Consultation Operations ==========

    async def upsert_consultation(
        self,
        consultation: ProcessedConsultation,
        body_id: UUID,
        paper_id: UUID | None = None,
        *,
        complete: bool = False,
    ) -> UUID:
        """
        Insert or update a consultation.

        Eine vorhandene Beratung schreibt nur ihre eigene Quelle (``_owned_by_source_of``), sonst
        ``ForeignObjectError``; ``paper_id`` kommt aus einem Verweis, der nur in der eigenen Quelle auflöst.

        Steht die Beratung im Bestand an einem anderen, noch gültigen Tagesordnungspunkt (Vertagung), geht diese
        Fassung an die Zeile ihres eigenen Schritts (``src/storage/beratungsschritte.py``). ``complete``: Die Fassung
        kommt aus der Beratungsliste oder dem Einzelabruf und nennt Sitzung und Punkt, wenn es sie gibt; eine Sitzung,
        deren Punkt es nicht mehr gibt, fällt dann weg. Sonst kommt sie eingebettet in ihrer Vorlage, und was sie
        auslässt, bleibt (``_with_stored_references``).
        """
        async with self.get_session() as session:
            step = await self._own_step(session, consultation, body_id)
            if step is None:
                return consultation.id
            # Eingebettet sagt die Beratung oft nichts Neues; dann bleiben ihre Rohdaten, wie sie beim Schreiben stehen
            consultation, nothing_new = (
                (step, False) if complete else await self._with_stored_references(session, step, body_id)
            )
            unscheduled = await self._no_longer_scheduled(session, consultation, body_id) if complete else None
            stmt, values = _insert(
                OParlConsultation,
                id=consultation.id,
                external_id=consultation.external_id,
                body_id=body_id,
                paper_id=paper_id,
                paper_external_id=consultation.paper_external_id,
                meeting_external_id=consultation.meeting_external_id,
                agenda_item_external_id=consultation.agenda_item_external_id,
                role=consultation.role,
                authoritative=consultation.authoritative,
                oparl_created=consultation.oparl_created,
                oparl_modified=consultation.oparl_modified,
                public_modified_at=func.now(),
                raw_json=consultation.raw_json,
                created_at=func.now(),
                updated_at=func.now(),
            )
            # Bezüge nur ersetzen, nicht leeren: In Vorlagen eingebettete Beratungen nennen Sitzung und
            # Tagesordnungspunkt oft nicht (ALLRIS); ohne COALESCE löschte jeder Vorlagen-Abgleich die
            # Verknüpfung, die die Beratungsliste derselben Quelle liefert.
            # Eine über den Titel abgeleitete Zuordnung (Issue #1578) weicht der Quelle: Nennt sie einen Punkt, gilt
            # er (die abgeleitete Sitzung bleibt nur, wenn es derselbe Punkt ist); nennt sie eine andere Sitzung, fällt
            # der abgeleitete Punkt weg. Markiert bleibt nur, was die Quelle weiterhin nicht nennt.
            quelle_andere_sitzung = and_(
                OParlConsultation.agenda_item_inferred.is_(True),
                stmt.excluded.meeting_external_id.isnot(None),
                stmt.excluded.meeting_external_id.is_distinct_from(OParlConsultation.meeting_external_id),
            )
            quelle_anderer_punkt = and_(
                OParlConsultation.agenda_item_inferred.is_(True),
                stmt.excluded.agenda_item_external_id.isnot(None),
                stmt.excluded.agenda_item_external_id.is_distinct_from(OParlConsultation.agenda_item_external_id),
            )
            update_set = {
                "paper_id": func.coalesce(stmt.excluded.paper_id, OParlConsultation.paper_id),
                "paper_external_id": func.coalesce(
                    stmt.excluded.paper_external_id, OParlConsultation.paper_external_id
                ),
                "meeting_external_id": func.coalesce(
                    stmt.excluded.meeting_external_id,
                    case((quelle_anderer_punkt, None), else_=OParlConsultation.meeting_external_id),
                ),
                "agenda_item_external_id": func.coalesce(
                    stmt.excluded.agenda_item_external_id,
                    case((quelle_andere_sitzung, None), else_=OParlConsultation.agenda_item_external_id),
                ),
                "agenda_item_inferred": and_(
                    OParlConsultation.agenda_item_inferred.is_(True),
                    stmt.excluded.agenda_item_external_id.is_(None),
                    or_(
                        stmt.excluded.meeting_external_id.is_(None),
                        stmt.excluded.meeting_external_id.is_not_distinct_from(OParlConsultation.meeting_external_id),
                    ),
                ),
                "role": stmt.excluded.role,
                "authoritative": stmt.excluded.authoritative,
                "oparl_created": stmt.excluded.oparl_created,
                "raw_json": stmt.excluded.raw_json,
                # Markierung aufheben, außer bei einer Rücknahme aus Datenschutzgründen
                **_tombstone_update(OParlConsultation, stmt),
                "updated_at": func.now(),
            }
            if nothing_new:
                del update_set["raw_json"]
            if unscheduled:
                update_set["meeting_external_id"] = None
                update_set["agenda_item_external_id"] = None
            emit = await self._events_for(session, body_id)
            # Für das Ereignis die Zeile des Punkts im Bestand, nicht die Kennung aus seiner Adresse (umgeschriebene
            # Punkte, Issue #863); im selben Befehl, ohne eigene Abfrage, nur ein Punkt der eigenen Quelle
            agenda_ref = (
                consultation.agenda_item_external_id or consultation_agenda_item(consultation.raw_json)
                if emit
                else None
            )
            # Zweite Spalte: Tagesordnungspunkt der Zeile nach dem Upsert (auch einer früher gesetzte)
            returning: list[Any] = [OParlConsultation.id, OParlConsultation.agenda_item_external_id]
            if agenda_ref:
                returning.append(
                    select(OParlAgendaItem.id)
                    .where(OParlAgendaItem.external_id == agenda_ref, _owned_by_source_of(OParlAgendaItem, body_id))
                    .scalar_subquery()
                )
            owned = _owned_by_source_of(OParlConsultation, body_id)
            stored = await self._stored_if_same(
                session, OParlConsultation, values, update_set, where=owned, returning=returning
            )
            prior = (
                await self._prior(session, OParlConsultation, consultation.external_id, lock=stored is None)
                if emit
                else None
            )
            emit = emit and not _withheld(prior)
            if prior is not None and unscheduled:
                # Auch melden, wenn die Quelle die Bezüge nie an der Beratung nannte (Rückverweis des Punkts)
                prior = replace(prior, raw_json={**prior.raw_json, **unscheduled})
            raw_for_event: Mapping[str, Any] = consultation.raw_json or {}
            if nothing_new and prior is not None:
                raw_for_event = prior.raw_json
            sitzung = consultation.meeting_external_id
            if sitzung and sitzung != raw_for_event.get("meeting"):
                # more! rubin: Die Beratung nennt die Sitzung unter der alten Kennung (``consultation_meeting``),
                # das Ereignis die im Bestand
                raw_for_event = {**raw_for_event, "meeting": sitzung}
            if prior is not None and sitzung and prior.raw_json.get("meeting") not in (None, "", sitzung):
                # Verglichen wird mit der Sitzung, die die Zeile bisher nannte, nicht mit der in den Rohdaten: Der
                # nachgezogene Verweis gilt einmal als Änderung, danach nicht mehr
                bisher: str | None = sitzung
                if stored is None:
                    bisher = await self._stored_meeting_reference(session, consultation.external_id)
                prior = replace(prior, raw_json={**prior.raw_json, "meeting": bisher})
            # Ohne Änderung bleiben ``modified`` und ``updated_at`` stehen (Issue #1229)
            keep = (
                emit
                and not unscheduled
                and ris_events.unchanged(
                    prior,
                    ris_events.consultation_events(
                        consultation.id,
                        raw_for_event,
                        prior,
                        paper_id=paper_id,
                        paper_external_id=consultation.paper_external_id,
                        ids=self.id_bases,
                    ),
                )
            )
            _stamp_update(OParlConsultation, update_set, keep=keep)
            _assert_no_enrichment_overwrite(update_set)
            stmt = stmt.on_conflict_do_update(
                index_elements=["external_id"],
                set_=update_set,
                where=owned,
            ).returning(*returning)

            row = stored or await self._upserted(session, stmt, "consultation", consultation.external_id)
            consultation_id = row[0]
            await self._note_foreign_consultation_references(session, consultation, body_id)
            # Rückverweis: Nennt die Beratung keinen Tagesordnungspunkt, aber ein Punkt ihrer Sitzung sie, gilt er
            # (SD.NET RIM setzt ``agendaItem`` nachträglich, ohne ``modified`` zu ändern; Issue #1523)
            linked: tuple[UUID, str] | None = None
            if row[1] is None and consultation.meeting_external_id:
                linked = await self._agenda_item_naming(
                    session, consultation.external_id, consultation.meeting_external_id, body_id
                )
                if linked is not None:
                    await session.execute(
                        update(OParlConsultation)
                        .where(
                            OParlConsultation.id == consultation_id,
                            OParlConsultation.agenda_item_external_id.is_(None),
                        )
                        .values(agenda_item_external_id=linked[1])
                    )
            if emit:
                agenda_item_id = row[2] if agenda_ref else None
                if linked is not None:
                    raw_for_event = {**raw_for_event, "agendaItem": linked[1]}
                    agenda_item_id = linked[0]
                drafts = ris_events.consultation_events(
                    consultation_id,
                    raw_for_event,
                    prior,
                    paper_id=paper_id,
                    paper_external_id=consultation.paper_external_id,
                    ids=self.id_bases,
                    agenda_item_id=agenda_item_id,
                )
                await self._emit(session, body_id, drafts, consultation.oparl_modified)
            await session.commit()
            return consultation_id

    async def _own_step(
        self, session: AsyncSession, consultation: ProcessedConsultation, body_id: UUID
    ) -> ProcessedConsultation | None:
        """
        Die Beratung unter der Kennung, unter der diese Fassung gespeichert wird: die der Quelle, oder die ihres
        eigenen Schritts, wenn die Zeile der Quelle an einem anderen, noch gültigen Punkt steht
        (``src/storage/beratungsschritte.py``); ``None``, wenn der Bestand den Punkt dieses Schritts nicht kennt. Eine
        Abfrage über Indizes.
        """
        punkt = consultation.agenda_item_external_id
        if not punkt or not beratungsschritte.mehrere_punkte_moeglich(consultation.external_id):
            return consultation
        parameter = {"c": consultation.external_id, "t": punkt, "body": body_id}
        anderer = (await session.execute(beratungsschritte.HAELT_ANDEREN_PUNKT, parameter)).first()
        if anderer is None:
            return consultation
        if not anderer[0]:
            return None
        kennung = beratungsschritte.schritt_kennung(consultation.external_id, punkt)
        return consultation.model_copy(update={"id": self.id_bases.id(kennung), "external_id": kennung})

    @staticmethod
    async def _with_stored_references(
        session: AsyncSession, consultation: ProcessedConsultation, body_id: UUID
    ) -> tuple[ProcessedConsultation, bool]:
        """
        Eine eingebettete Beratung, ihre Rohdaten ergänzt um die Bezüge, die sie auslässt und der Bestand kennt
        (``beratungsschritte.ergaenzte_fassung``), und ob sie nichts Neues sagt. Die Felder für Sitzung und Punkt
        bleiben, wie die Quelle sie nennt: Der Upsert ersetzt die Spalten nur und leert sie nicht.

        Gelesen wird ohne Sperre; sagt die Beratung etwas Neues, noch einmal mit Sperre. So schreibt sie keine Bezüge
        zurück, die ein gleichzeitiger Abgleich gerade entfernt hat.
        """
        stmt = select(OParlConsultation.raw_json).where(
            OParlConsultation.external_id == consultation.external_id,
            _owned_by_source_of(OParlConsultation, body_id),
        )
        for query in (stmt, stmt.with_for_update(key_share=True)):
            stored = (await session.execute(query)).scalar_one_or_none()
            if not isinstance(stored, Mapping):
                return consultation, False
            merged = beratungsschritte.ergaenzte_fassung(
                stored, consultation.raw_json or {}, consultation.paper_external_id
            )
            if merged == stored:
                return consultation.model_copy(update={"raw_json": merged}), True
        return consultation.model_copy(update={"raw_json": merged}), False

    @staticmethod
    async def _stored_meeting_reference(session: AsyncSession, consultation_external_id: str) -> str | None:
        """Sitzung, die die Zeile einer Beratung vor dem Upsert nennt."""
        found = await session.execute(
            select(OParlConsultation.meeting_external_id).where(
                OParlConsultation.external_id == consultation_external_id
            )
        )
        return found.scalar_one_or_none()

    async def link_consultations_to_papers(self, source_id: UUID, *, apply: bool = True) -> int:
        """
        Beratungen einer Quelle ohne Vorlage mit der Vorlage verbinden, die sie nennen und die inzwischen im Bestand
        steht (Issue #2000). Kam die Beratung vor ihrer Vorlage und blieb danach unverändert, fehlte die Verbindung auf
        Dauer. Eine Transaktion mit den Ereignissen, keine Abrufe. ``apply=False`` zählt nur. Rückgabe: Zahl der
        Beratungen.
        """
        kommunen = select(OParlBody.id).where(OParlBody.source_id == source_id).scalar_subquery()
        bedingung = and_(
            OParlConsultation.body_id.in_(kommunen),
            OParlConsultation.paper_id.is_(None),
            OParlConsultation.deleted.isnot(True),
            OParlPaper.external_id == OParlConsultation.paper_external_id,
            OParlPaper.body_id.in_(kommunen),
            OParlPaper.deleted.isnot(True),
        )
        async with self.get_session() as session:
            if not apply:
                found = await session.execute(select(func.count()).select_from(OParlConsultation).where(bedingung))
                return int(found.scalar_one())
            verbunden = (
                await session.execute(
                    update(OParlConsultation)
                    .where(bedingung)
                    .values(paper_id=OParlPaper.id, updated_at=func.now(), public_modified_at=func.now())
                    .returning(*_consultation_link_returning())
                    .execution_options(synchronize_session=False)
                )
            ).all()
            for row in verbunden:
                await self._emit_consultation_relink(session, row, paper_linked=True)
            await session.commit()
            return len(verbunden)

    async def relink_renamed_meetings(self, body_id: UUID, *, apply: bool = True) -> int:
        """
        Beratungen einer Kommune, die ihre Sitzung noch unter der alten Kennung nennen (more! rubin,
        ``consultation_meeting``), auf die heutige umstellen. Nur Bestand, keine Abrufe; ein zweiter Lauf findet nichts
        mehr. ``apply=False`` zählt nur. Rückgabe: Zahl der Beratungen.

        Je Beratung eine Transaktion mit Ereignis, die nur den Verweis schreibt, und nur, solange Sitzung und Punkt noch
        die gelesenen sind und die Beratung steht: Ein gleichzeitiger Abgleich behält damit recht.
        """
        zahl = 0
        nach = ""
        while True:
            async with self.get_session() as session:
                seite = (
                    await session.execute(
                        select(
                            OParlConsultation.external_id,
                            OParlConsultation.meeting_external_id,
                            OParlConsultation.agenda_item_external_id,
                        )
                        .where(
                            OParlConsultation.body_id == body_id,
                            OParlConsultation.external_id > nach,
                            OParlConsultation.deleted.isnot(True),
                            OParlConsultation.agenda_item_external_id.contains(
                                f"/agendaItem/{RENAMED_MEETING_PREFIX}", autoescape=True
                            ),
                            OParlConsultation.meeting_external_id.contains("/meeting/"),
                            ~OParlConsultation.meeting_external_id.contains(
                                f"/meeting/{RENAMED_MEETING_PREFIX}", autoescape=True
                            ),
                        )
                        .order_by(OParlConsultation.external_id)
                        .limit(RELINK_PAGE)
                    )
                ).all()
            for kennung, bisher, punkt in seite:
                sitzung = consultation_meeting({"meeting": bisher, "agendaItem": punkt})
                if sitzung == bisher:
                    continue
                if not apply or await self._relink_meeting(kennung, bisher, punkt, sitzung):
                    zahl += 1
            if len(seite) < RELINK_PAGE:
                return zahl
            nach = seite[-1][0]

    async def _relink_meeting(self, consultation_external_id: str, old: str, agenda_item: str, new: str | None) -> bool:
        """Sitzung einer Beratung von ``old`` auf ``new`` umstellen, wenn die Zeile noch so steht; ob geschrieben."""
        async with self.get_session() as session:
            found = await session.execute(
                update(OParlConsultation)
                .where(
                    OParlConsultation.external_id == consultation_external_id,
                    OParlConsultation.meeting_external_id == old,
                    OParlConsultation.agenda_item_external_id == agenda_item,
                    OParlConsultation.deleted.isnot(True),
                )
                .values(meeting_external_id=new, updated_at=func.now(), public_modified_at=func.now())
                .returning(*_consultation_link_returning(), OParlConsultation.agenda_item_external_id)
            )
            row = found.first()
            if row is None:
                return False
            await self._emit_consultation_relink(session, row[:-1], previous_meeting=old, agenda_item=row[-1])
            await session.commit()
            return True

    async def _emit_consultation_relink(
        self,
        session: AsyncSession,
        row: Sequence[Any],
        *,
        previous_meeting: str | None = None,
        agenda_item: str | None = None,
        paper_linked: bool = False,
    ) -> None:
        """
        Ereignis zu einem im Bestand nachgezogenen Bezug einer Beratung (``_consultation_link_returning``, Zeile nach
        dem Schreiben): neue Sitzung (``previous_meeting``: die bisherige) oder erstmals ihre Vorlage. Für eine aus
        Datenschutzgründen zurückgenommene Beratung kein Ereignis.
        """
        consultation_id, body_id, raw, paper_id, paper_external_id, meeting_external_id, reason = row
        if reason == ris_events.REASON_PRIVACY or not await self._events_for(session, body_id):
            return
        jetzt: dict[str, Any] = dict(raw) if isinstance(raw, Mapping) else {}
        if meeting_external_id:
            jetzt["meeting"] = meeting_external_id
        if agenda_item:
            jetzt["agendaItem"] = agenda_item
        punkt = jetzt.get("agendaItem") or jetzt.get("agendaitem")
        agenda_item_id = None
        if isinstance(punkt, str):
            found = await session.execute(
                select(OParlAgendaItem.id).where(
                    OParlAgendaItem.external_id == punkt, _owned_by_source_of(OParlAgendaItem, body_id)
                )
            )
            agenda_item_id = found.scalar_one_or_none()
        vorher = {**jetzt, "meeting": previous_meeting} if previous_meeting else jetzt
        drafts = ris_events.consultation_events(
            consultation_id,
            jetzt,
            ris_events.Prior(raw_json=vorher, deleted=False, deletion_reason=reason),
            paper_id=paper_id,
            paper_external_id=paper_external_id,
            ids=self.id_bases,
            agenda_item_id=agenda_item_id,
            paper_linked=paper_linked,
        )
        await self._emit(session, body_id, drafts)

    @staticmethod
    async def _no_longer_scheduled(
        session: AsyncSession, consultation: ProcessedConsultation, body_id: UUID
    ) -> dict[str, Any] | None:
        """
        Nennt die Quelle weder Sitzung noch Punkt, und trägt die Zeile eine Sitzung ohne gültigen Punkt? Dann diese
        bisherigen Bezüge, sonst ``None``.
        """
        if consultation.meeting_external_id or consultation.agenda_item_external_id:
            return None
        found = await session.execute(
            beratungsschritte.BEZUG_ENTFALLEN, {"c": consultation.external_id, "body": body_id}
        )
        row = found.first()
        return {"meeting": row[0], "agendaItem": row[1]} if row is not None else None

    async def sync_consultation_steps(
        self,
        body_id: UUID,
        process: Callable[[dict[str, Any]], ProcessedConsultation],
        *,
        since: datetime | None = None,
        apply: bool = True,
    ) -> tuple[int, int]:
        """
        Beratungsschritte einer Kommune nachführen (``src/storage/beratungsschritte.py``): Punkte, die eine Beratung
        nennen und keine Zeile haben, bekommen eine (``since``: nur Sitzungen ab dann), überholte Schritte gelten als
        gelöscht. Je Schritt eine Transaktion mit Ereignis wie im Abgleich. Nur Bestand, keine Abrufe; ein zweiter
        Lauf findet nichts mehr. ``apply=False`` zählt nur. Rückgabe: Zahl der ergänzten und der überholten Schritte.
        """
        async with self.get_session() as session:
            fehlend = (
                await session.execute(beratungsschritte.FEHLENDE_SCHRITTE, {"body": body_id, "seit": since})
            ).all()
        for beratung, punkt, sitzung, raw, paper_external_id, paper_id in fehlend if apply else ():
            fassung = {key: value for key, value in (raw or {}).items() if key != "agendaitem"}
            schritt = process({**fassung, "id": beratung, "meeting": sitzung, "agendaItem": punkt})
            schritt.paper_external_id = paper_external_id
            await self.upsert_consultation(schritt, body_id, paper_id)
        async with self.get_session() as session:
            ueberholt = list(
                (
                    await session.execute(
                        beratungsschritte.UEBERHOLTE_SCHRITTE,
                        {"body": body_id, "trenner": beratungsschritte.TRENNER},
                    )
                ).scalars()
            )
        for kennung in ueberholt if apply else ():
            await self.mark_entity_deleted("consultation", kennung, body_id=body_id)
        return len(fehlend), len(ueberholt)

    async def unknown_organizations_of_meetings(self, body_id: UUID) -> list[str]:
        """
        Gremien, die Sitzungen der Kommune nennen und die nicht im Bestand stehen, die mit den meisten Sitzungen zuerst
        (``src/sync/fehlende_gremien.py``).
        """
        async with self.get_session() as session:
            rows = await session.execute(_UNKNOWN_MEETING_ORGANIZATIONS, {"body": body_id})
            return [row[0] for row in rows]

    @staticmethod
    async def _agenda_item_naming(
        session: AsyncSession, consultation_external_id: str, meeting_external_id: str, body_id: UUID
    ) -> tuple[UUID, str] | None:
        """
        Tagesordnungspunkt der Sitzung ``meeting_external_id`` (dieselbe Quelle wie ``body_id``), der die Beratung
        nennt (``AgendaItem.consultation``): Zeile und Kennung, sonst ``None``. Gesucht wird nur unter den Punkten
        dieser einen Sitzung (Index auf Sitzung und Punkt, ``raw_json`` hat keinen).
        """
        found = await session.execute(
            select(OParlAgendaItem.id, OParlAgendaItem.external_id)
            .join(OParlMeeting, OParlMeeting.id == OParlAgendaItem.meeting_id)
            .where(
                OParlMeeting.external_id == meeting_external_id,
                _bodies_of_source_of(OParlMeeting.body_id, body_id),
                _agenda_item_consultation_column() == consultation_external_id,
                OParlAgendaItem.deleted.isnot(True),
            )
            .order_by(OParlAgendaItem.external_id)
            .limit(1)
        )
        row = found.first()
        return (row[0], row[1]) if row is not None else None

    async def _link_consultation_to_agenda_item(
        self,
        session: AsyncSession,
        consultation_external_id: str,
        *,
        agenda_item_external_id: str,
        agenda_item_id: UUID,
        meeting_id: UUID,
        body_id: UUID | None,
    ) -> UUID | None:
        """
        Rückverweis vom Tagesordnungspunkt auf seine Beratung nachtragen (Issue #1523), in der Transaktion des Aufrufers
        und ohne eigenen Commit.

        Nur eine nicht gelöschte Beratung derselben Quelle wie ``body_id``, die noch keinen Tagesordnungspunkt hat;
        ein vorhandener Bezug bleibt (auch einer, den die Quelle selbst nennt). Die Sitzung kommt dazu, wenn die
        Beratung keine nennt. ``raw_json`` bleibt, wie die Quelle es liefert: Ein späterer Abgleich der Beratung
        meldet so keine Scheinänderung. Das Ereignis (``ris.consultation.changed`` mit ``agenda_item``) entsteht wie
        beim Upsert aus dem Stand vorher und dem Stand mit dem Punkt. Rückgabe: Zeile der Beratung, ``None`` ohne
        Änderung.
        """
        meeting_ref = select(OParlMeeting.external_id).where(OParlMeeting.id == meeting_id).scalar_subquery()
        # Der Punkt muss noch stehen (nicht gelöscht, auch nicht zurückgenommen) und die Beratung nennen: Das
        # Nachziehen liest seine Vorschläge vor den Schreibtransaktionen
        naming_item = (
            select(OParlAgendaItem.id)
            .where(
                OParlAgendaItem.id == agenda_item_id,
                OParlAgendaItem.external_id == agenda_item_external_id,
                OParlAgendaItem.meeting_id == meeting_id,
                OParlAgendaItem.deleted.isnot(True),
                _agenda_item_consultation_column() == consultation_external_id,
            )
            .exists()
        )
        found = await session.execute(
            update(OParlConsultation)
            .where(
                OParlConsultation.external_id == consultation_external_id,
                OParlConsultation.agenda_item_external_id.is_(None),
                OParlConsultation.deleted.isnot(True),
                _owned_by_source_of(OParlConsultation, body_id),
                naming_item,
            )
            .values(
                agenda_item_external_id=agenda_item_external_id,
                meeting_external_id=func.coalesce(OParlConsultation.meeting_external_id, meeting_ref),
                updated_at=func.now(),
            )
            .returning(*_consultation_link_returning())
        )
        row = found.first()
        if row is None:
            return None
        await self._emit_consultation_link(session, row, agenda_item_external_id, agenda_item_id)
        consultation_id: UUID = row[0]
        return consultation_id

    async def _emit_consultation_link(
        self, session: AsyncSession, row: Sequence[Any], agenda_item_external_id: str, agenda_item_id: UUID
    ) -> None:
        """
        Ereignis zu einer Beratung, die gerade ihren Tagesordnungspunkt bekommen hat (``_consultation_link_returning``):
        aus dem Stand vorher (``raw_json`` wie von der Quelle) und dem Stand mit Punkt und Sitzung, wie beim Upsert.
        """
        consultation_id, consultation_body_id, raw, paper_id, paper_external_id, meeting_external_id, reason = row
        if not await self._events_for(session, consultation_body_id):
            return
        stored: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
        prior = ris_events.Prior(raw_json=stored, deleted=False, deletion_reason=reason)
        linked_raw = {**stored, "agendaItem": agenda_item_external_id}
        if not linked_raw.get("meeting") and meeting_external_id:
            linked_raw["meeting"] = meeting_external_id
        drafts = ris_events.consultation_events(
            consultation_id,
            linked_raw,
            prior,
            paper_id=paper_id,
            paper_external_id=paper_external_id,
            ids=self.id_bases,
            agenda_item_id=agenda_item_id,
        )
        await self._emit(session, consultation_body_id, drafts)

    async def consultation_title_candidates(
        self, body_id: UUID, since: datetime, until: datetime, *, min_length: int
    ) -> list[tuple[str, UUID, UUID, str]]:
        """
        Kandidaten für die Zuordnung über den Titel (Issue #1578, ``_CONSULTATION_TITLE_CANDIDATES``): Kennung und
        Zeile des Punkts, Zeile seiner Sitzung, Kennung der Beratung. Eine Abfrage, ohne Eindeutigkeit.
        """
        async with self.get_session() as session:
            rows = await session.execute(
                _CONSULTATION_TITLE_CANDIDATES,
                {"body": body_id, "von": since, "bis": until, "mindestens": min_length},
            )
            return [(row[0], row[1], row[2], row[3]) for row in rows]

    async def link_consultation_by_title(
        self,
        consultation_external_id: str,
        *,
        agenda_item_external_id: str,
        agenda_item_id: UUID,
        meeting_id: UUID,
        body_id: UUID,
    ) -> UUID | None:
        """
        Eine Beratung über den Titel ihrer Vorlage dem Tagesordnungspunkt zuordnen (Issue #1578), mit Sitzung und
        Markierung ``agenda_item_inferred``; eigene Transaktion, Ereignis wie beim Rückverweis (#1523).

        Geschrieben wird nur, was beim Schreiben noch gilt: Die Beratung derselben Quelle hat weder Sitzung noch Punkt
        und ist nicht gelöscht; der Punkt steht noch in dieser Sitzung, nennt keine Beratung und hat keine.
        ``raw_json`` bleibt, wie die Quelle es liefert. Rückgabe: Zeile der Beratung, ``None`` ohne Änderung.
        """
        andere = aliased(OParlConsultation)
        meeting_ref = select(OParlMeeting.external_id).where(OParlMeeting.id == meeting_id).scalar_subquery()
        freier_punkt = (
            select(OParlAgendaItem.id)
            .where(
                OParlAgendaItem.id == agenda_item_id,
                OParlAgendaItem.external_id == agenda_item_external_id,
                OParlAgendaItem.meeting_id == meeting_id,
                OParlAgendaItem.deleted.isnot(True),
                _agenda_item_consultation_column().is_(None),
            )
            .exists()
        )
        # Nur Beratungen derselben Quelle belegen einen Punkt: Verweise fremder Quellen wertet die Anwendung nicht aus
        schon_belegt = (
            select(andere.id)
            .where(
                andere.agenda_item_external_id == agenda_item_external_id,
                andere.deleted.isnot(True),
                _bodies_of_source_of(andere.body_id, body_id),
            )
            .exists()
        )
        async with self.get_session() as session:
            found = await session.execute(
                update(OParlConsultation)
                .where(
                    OParlConsultation.external_id == consultation_external_id,
                    func.coalesce(OParlConsultation.agenda_item_external_id, "") == "",
                    func.coalesce(OParlConsultation.meeting_external_id, "") == "",
                    OParlConsultation.deleted.isnot(True),
                    _owned_by_source_of(OParlConsultation, body_id),
                    freier_punkt,
                    ~schon_belegt,
                )
                .values(
                    agenda_item_external_id=agenda_item_external_id,
                    meeting_external_id=meeting_ref,
                    agenda_item_inferred=True,
                    updated_at=func.now(),
                )
                .returning(*_consultation_link_returning())
            )
            row = found.first()
            if row is None:
                return None
            await self._emit_consultation_link(session, row, agenda_item_external_id, agenda_item_id)
            await session.commit()
            consultation_id: UUID = row[0]
            return consultation_id

    async def release_inferred_consultation_links(self, body_id: UUID) -> dict[str, int]:
        """
        Abgeleitete Zuordnungen der Beratungen dieser Kommune prüfen (Issue #1578), je Beratung eine Transaktion:

        - ``bestaetigt``: Der Punkt nennt jetzt selbst diese Beratung; nur die Markierung fällt weg.
        - ``zurueckgenommen``: Der Punkt ist gelöscht oder verschwunden, nennt eine andere Beratung, oder eine Beratung
          derselben Quelle mit Zuordnung der Quelle zeigt auf ihn. Der Punkt wird wieder leer, die Sitzung auch, außer
          die Quelle nennt sie (``raw_json``); Ereignis wie beim Upsert. Die Bedingung gilt beim Schreiben erneut.

        Nur nicht gelöschte Beratungen: Eine gelöschte zeigt keine Seite, und eine aus Datenschutzgründen
        zurückgenommene darf in keinem Ereignis erscheinen.
        """
        punkt = aliased(OParlAgendaItem)
        andere = aliased(OParlConsultation)
        genannt = func.coalesce(punkt.raw_json["consultation"]["id"].astext, punkt.raw_json["consultation"].astext)
        punkt_nennt_sie = (
            select(punkt.id)
            .where(
                punkt.external_id == OParlConsultation.agenda_item_external_id,
                punkt.deleted.isnot(True),
                genannt == OParlConsultation.external_id,
            )
            .exists()
        )
        punkt_steht = (
            select(punkt.id)
            .where(
                punkt.external_id == OParlConsultation.agenda_item_external_id,
                punkt.deleted.isnot(True),
                or_(genannt.is_(None), genannt == OParlConsultation.external_id),
            )
            .exists()
        )
        quelle_belegt = (
            select(andere.id)
            .where(
                andere.agenda_item_external_id == OParlConsultation.agenda_item_external_id,
                andere.id != OParlConsultation.id,
                andere.agenda_item_inferred.isnot(True),
                andere.deleted.isnot(True),
                # Verweise fremder Quellen wertet die Anwendung nicht aus, sie belegen keinen Punkt
                _bodies_of_source_of(andere.body_id, body_id),
            )
            .exists()
        )
        ueberholt = or_(~punkt_steht, quelle_belegt)
        # Eine Sitzung, die die Quelle selbst nennt, bleibt; die abgeleitete fällt weg
        sitzung_der_quelle = case(
            (
                func.jsonb_typeof(OParlConsultation.raw_json["meeting"]) == "string",
                OParlConsultation.meeting_external_id,
            ),
            else_=None,
        )
        ergebnis = {"bestaetigt": 0, "zurueckgenommen": 0}
        async with self.get_session() as session:
            bestaetigt = await session.execute(
                update(OParlConsultation)
                .where(
                    OParlConsultation.body_id == body_id,
                    OParlConsultation.agenda_item_inferred.is_(True),
                    OParlConsultation.deleted.isnot(True),
                    punkt_nennt_sie,
                )
                .values(agenda_item_inferred=False, updated_at=func.now())
            )
            ergebnis["bestaetigt"] = int(getattr(bestaetigt, "rowcount", 0) or 0)
            await session.commit()
            kandidaten = (
                await session.execute(
                    select(OParlConsultation.id, OParlConsultation.agenda_item_external_id).where(
                        OParlConsultation.body_id == body_id,
                        OParlConsultation.agenda_item_inferred.is_(True),
                        OParlConsultation.deleted.isnot(True),
                        ueberholt,
                    )
                )
            ).all()
        for consultation_id, agenda_item_external_id in kandidaten:
            if not agenda_item_external_id:
                continue
            async with self.get_session() as session:
                found = await session.execute(
                    update(OParlConsultation)
                    .where(
                        OParlConsultation.id == consultation_id,
                        OParlConsultation.agenda_item_inferred.is_(True),
                        OParlConsultation.agenda_item_external_id == agenda_item_external_id,
                        OParlConsultation.deleted.isnot(True),
                        ueberholt,
                    )
                    .values(
                        agenda_item_external_id=None,
                        meeting_external_id=sitzung_der_quelle,
                        agenda_item_inferred=False,
                        updated_at=func.now(),
                    )
                    .returning(*_consultation_link_returning())
                )
                row = found.first()
                if row is None:
                    continue
                await self._emit_consultation_release(session, row, agenda_item_external_id)
                await session.commit()
                ergebnis["zurueckgenommen"] += 1
        return ergebnis

    async def _emit_consultation_release(
        self, session: AsyncSession, row: Sequence[Any], agenda_item_external_id: str
    ) -> None:
        """
        Ereignis zu einer zurückgenommenen abgeleiteten Zuordnung: Vorher galten Sitzung und Punkt, jetzt der Stand der
        Quelle (``raw_json``, ohne Punkt). ``row`` ist die Zeile nach dem Zurücknehmen; nennt die Quelle keine Sitzung,
        kommt die Sitzung vorher aus dem Punkt. Für eine aus Datenschutzgründen zurückgenommene Beratung kein Ereignis.
        """
        consultation_id, consultation_body_id, raw, paper_id, paper_external_id, _meeting, reason = row
        if reason == ris_events.REASON_PRIVACY or not await self._events_for(session, consultation_body_id):
            return
        stored: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
        meeting_vorher = (
            await session.execute(
                select(OParlMeeting.external_id)
                .join(OParlAgendaItem, OParlAgendaItem.meeting_id == OParlMeeting.id)
                .where(OParlAgendaItem.external_id == agenda_item_external_id)
                .limit(1)
            )
        ).scalar_one_or_none()
        vorher = {**stored, "agendaItem": agenda_item_external_id}
        if meeting_vorher and not vorher.get("meeting"):
            vorher["meeting"] = meeting_vorher
        prior = ris_events.Prior(raw_json=vorher, deleted=False, deletion_reason=reason)
        drafts = ris_events.consultation_events(
            consultation_id,
            stored,
            prior,
            paper_id=paper_id,
            paper_external_id=paper_external_id,
            ids=self.id_bases,
        )
        await self._emit(session, consultation_body_id, drafts)

    async def pending_consultation_links(self, source_id: UUID | None = None) -> list[PendingConsultationLink]:
        """
        Beratungen ohne Tagesordnungspunkt, die ein Punkt derselben Quelle nennt (Bestand vor Issue #1523), für
        ``link_pending_consultations``. Eine Abfrage; ``source_id`` beschränkt auf eine Quelle.
        """
        async with self.get_session() as session:
            rows = await session.execute(_PENDING_CONSULTATION_LINKS, {"source": source_id})
            return [PendingConsultationLink(*row) for row in rows]

    async def link_pending_consultations(self, source_id: UUID | None = None, *, apply: bool = False) -> dict[str, int]:
        """
        Rückverweise TOP → Beratung im Bestand nachziehen (Issue #1523). Ohne ``apply`` nur zählen. Je Beratung eine
        Transaktion mit Ereignis wie im Abgleich (``_link_consultation_to_agenda_item``); idempotent, weil nur
        Beratungen ohne Tagesordnungspunkt geschrieben werden. Rückgabe: Anzahl je Quelle (Name, sonst Kennung),
        mit ``apply`` die tatsächlich geschriebenen.
        """
        counts: Counter[str] = Counter()
        for link in await self.pending_consultation_links(source_id):
            label = link.source_name or str(link.source_id)
            if not apply:
                counts[label] += 1
                continue
            async with self.get_session() as session:
                written = await self._link_consultation_to_agenda_item(
                    session,
                    link.consultation_external_id,
                    agenda_item_external_id=link.agenda_item_external_id,
                    agenda_item_id=link.agenda_item_id,
                    meeting_id=link.meeting_id,
                    body_id=link.body_id,
                )
                await session.commit()
            if written is not None:
                counts[label] += 1
        return dict(counts)

    @staticmethod
    async def _note_foreign_consultation_references(
        session: AsyncSession, consultation: ProcessedConsultation, body_id: UUID
    ) -> None:
        """
        Beratung, die eine Sitzung oder einen Tagesordnungspunkt einer anderen Quelle nennt: als abgewiesenen Verweis
        zählen (``consultation (Verweis)``). Die Beratung nennt beide nur als Kennung (Text); gespeichert bleibt sie,
        die Anwendung wertet solche Bezüge nur innerhalb einer Quelle aus (``hub.ris.selectors``). Eine Abfrage.
        """
        checks = []
        if consultation.meeting_external_id:
            checks.append(
                select(OParlMeeting.id)
                .where(
                    OParlMeeting.external_id == consultation.meeting_external_id,
                    ~_owned_by_source_of(OParlMeeting, body_id),
                )
                .exists()
            )
        if consultation.agenda_item_external_id:
            checks.append(
                select(OParlAgendaItem.id)
                .where(
                    OParlAgendaItem.external_id == consultation.agenda_item_external_id,
                    ~_owned_by_source_of(OParlAgendaItem, body_id),
                )
                .exists()
            )
        if not checks:
            return
        if (await session.execute(select(or_(*checks)))).scalar():
            _note_foreign(f"consultation{FOREIGN_REFERENCE}", consultation.external_id)

    # ========== Membership Operations ==========

    async def upsert_membership(
        self,
        membership: ProcessedMembership,
        body_id: UUID,
    ) -> UUID | None:
        """
        Insert or update a membership. Returns None if FKs can't be resolved.

        Zeile und Ereignis (``ris.membership.changed``) entstehen in einer Transaktion; die Kommune der
        Ereignisse ist ``body_id`` (die Tabelle selbst hat keine).

        Person und Gremium lösen nur in der Quelle von ``body_id`` auf; eine vorhandene Mitgliedschaft, deren Gremium
        einer anderen Quelle gehört, bleibt unverändert (``ForeignObjectError``).
        """
        # Resolve person and organization UUIDs (both required by Django schema).
        # Cache-first with targeted DB fallback (no global cache pre-load).
        person_id = None
        organization_id = None

        if membership.person_external_id:
            person_map = await self.get_person_ids_by_external_ids([membership.person_external_id], body_id)
            person_id = person_map.get(membership.person_external_id)

        if membership.organization_external_id:
            org_map = await self.get_organization_ids_by_external_ids([membership.organization_external_id], body_id)
            organization_id = org_map.get(membership.organization_external_id)

        # Both FKs are NOT NULL in Django schema - skip if unresolved
        if not person_id or not organization_id:
            if membership.person_external_id and not person_id:
                _note_unresolved(UNRESOLVED_MEMBERSHIP_PERSON)
            if membership.organization_external_id and not organization_id:
                _note_unresolved(UNRESOLVED_MEMBERSHIP_ORGANIZATION)
            return None

        async with self.get_session() as session:
            stmt, values = _insert(
                OParlMembership,
                id=membership.id,
                external_id=membership.external_id,
                person_id=person_id,
                organization_id=organization_id,
                role=membership.role,
                voting_right=membership.voting_right,
                start_date=membership.start_date,
                end_date=membership.end_date,
                oparl_created=membership.oparl_created,
                oparl_modified=membership.oparl_modified,
                public_modified_at=func.now(),
                raw_json=membership.raw_json,
                created_at=func.now(),
                updated_at=func.now(),
            )
            update_set = {
                "person_id": person_id,
                "organization_id": organization_id,
                "role": stmt.excluded.role,
                "voting_right": stmt.excluded.voting_right,
                "start_date": stmt.excluded.start_date,
                "end_date": stmt.excluded.end_date,
                "oparl_created": stmt.excluded.oparl_created,
                "raw_json": stmt.excluded.raw_json,
                # Markierung aufheben, außer bei einer Rücknahme aus Datenschutzgründen
                **_tombstone_update(OParlMembership, stmt),
                "updated_at": func.now(),
            }
            owned = _owned_by_source_of(OParlMembership, body_id)
            stored = await self._stored_if_same(session, OParlMembership, values, update_set, where=owned)
            if stored is not None:
                return stored[0]
            emit = await self._events_for(session, body_id)
            prior = await self._prior(session, OParlMembership, membership.external_id) if emit else None
            emit = emit and not _withheld(prior)
            # Ohne Änderung bleiben ``modified`` und ``updated_at`` stehen (Issue #1229)
            keep = emit and ris_events.unchanged(
                prior,
                ris_events.membership_events(
                    membership.id,
                    membership.raw_json or {},
                    prior,
                    person_id=person_id,
                    organization_id=organization_id,
                ),
            )
            _stamp_update(OParlMembership, update_set, keep=keep)
            _assert_no_enrichment_overwrite(update_set)
            stmt = stmt.on_conflict_do_update(
                index_elements=["external_id"],
                set_=update_set,
                where=owned,
            ).returning(OParlMembership.id)

            membership_id = (await self._upserted(session, stmt, "membership", membership.external_id))[0]
            if emit:
                drafts = ris_events.membership_events(
                    membership_id,
                    membership.raw_json or {},
                    prior,
                    person_id=person_id,
                    organization_id=organization_id,
                )
                await self._emit(session, body_id, drafts, membership.oparl_modified)
            await session.commit()
            return membership_id

    # ========== Legislative Term Operations ==========

    async def upsert_legislative_term(
        self,
        term: ProcessedLegislativeTerm,
        body_id: UUID,
    ) -> UUID:
        """
        Insert or update a legislative term; Zeile und Ereignis (``ris.legislativeterm.changed``) zusammen.

        Geteilte Wahlperioden (Issue #1453): Gehört die Zeile einer anderen Kommune derselben Quelle, wird diese Kommune
        verknüpft (``oparl_legislative_terms_shared_bodies``). Das Ereignis geht an jede Kommune, die die Wahlperiode
        nutzt; eine neu verknüpfte bekommt sie als neu (``added``). So bleibt der Änderungsfeed jeder Kommune bei ihren
        Wahlperioden vollständig, gleich welcher Abgleich die Änderung zuerst sieht.
        """
        async with self.get_session() as session:
            stmt, values = _insert(
                OParlLegislativeTerm,
                id=term.id,
                external_id=term.external_id,
                body_id=body_id,
                name=term.name,
                start_date=term.start_date,
                end_date=term.end_date,
                oparl_created=term.oparl_created,
                oparl_modified=term.oparl_modified,
                public_modified_at=func.now(),
                raw_json=term.raw_json,
                created_at=func.now(),
                updated_at=func.now(),
            )
            update_set = {
                "name": stmt.excluded.name,
                "start_date": stmt.excluded.start_date,
                "end_date": stmt.excluded.end_date,
                "oparl_created": stmt.excluded.oparl_created,
                "raw_json": stmt.excluded.raw_json,
                # Markierung aufheben, außer bei einer Rücknahme aus Datenschutzgründen
                **_tombstone_update(OParlLegislativeTerm, stmt),
                "updated_at": func.now(),
            }
            owned = _owned_by_source_of(OParlLegislativeTerm, body_id)
            returning = [OParlLegislativeTerm.id, OParlLegislativeTerm.body_id]
            stored = await self._stored_if_same(
                session, OParlLegislativeTerm, values, update_set, where=owned, returning=returning
            )
            prior = (
                await self._prior(session, OParlLegislativeTerm, term.external_id, lock=stored is None)
                if self.events_enabled
                else None
            )
            # Ohne Änderung bleiben ``modified`` und ``updated_at`` stehen (Issue #1229)
            keep = (
                self.events_enabled
                and not _withheld(prior)
                and ris_events.unchanged(prior, ris_events.legislative_term_events(term.id, term.raw_json or {}, prior))
            )
            _stamp_update(OParlLegislativeTerm, update_set, keep=keep)
            _assert_no_enrichment_overwrite(update_set)
            stmt = stmt.on_conflict_do_update(
                index_elements=["external_id"],
                set_=update_set,
                where=owned,
            ).returning(*returning)

            term_id, owner = stored or await self._upserted(session, stmt, "legislativeterm", term.external_id)
            neu_verknuepft = False
            if owner is not None and owner != body_id:
                # Dieselbe Kennung bei einer weiteren Kommune der Quelle (Issue #1453): Die Zeile bleibt bei der
                # ersten, diese Kommune wird verknüpft
                verknuepft = await session.execute(
                    text(
                        "INSERT INTO oparl_legislative_terms_shared_bodies (oparllegislativeterm_id, oparlbody_id) "
                        "VALUES (:term, :body) ON CONFLICT DO NOTHING RETURNING 1"
                    ),
                    {"term": term_id, "body": body_id},
                )
                neu_verknuepft = verknuepft.first() is not None
            if self.events_enabled and not _withheld(prior):
                drafts = ris_events.legislative_term_events(term_id, term.raw_json or {}, prior)
                for kommune in await self._nutzer_der_wahlperiode(session, term_id, owner or body_id):
                    if not await self._events_for(session, kommune):
                        continue
                    if kommune == body_id and neu_verknuepft:
                        # Für die neu verknüpfte Kommune ist die Wahlperiode neu
                        neu = ris_events.legislative_term_events(term_id, term.raw_json or {}, None)
                        await self._emit(session, kommune, neu, term.oparl_modified)
                    else:
                        await self._emit(session, kommune, drafts, term.oparl_modified)
            await session.commit()
            return term_id

    @staticmethod
    async def _nutzer_der_wahlperiode(session: AsyncSession, term_id: UUID, owner: UUID) -> list[UUID]:
        """Kommunen, die eine Wahlperiode nutzen: die Eigentümerin, dann die verknüpften (Issue #1453)."""
        found = await session.execute(
            text(
                "SELECT oparlbody_id FROM oparl_legislative_terms_shared_bodies WHERE oparllegislativeterm_id = :term"
                " ORDER BY id"
            ),
            {"term": term_id},
        )
        return [owner, *(row[0] for row in found if row[0] != owner)]

    # ========== Statistics ==========

    async def get_stats(self) -> dict[str, Any]:
        """Get storage statistics."""
        async with self.get_session() as session:
            stats = {}

            tables = [
                ("sources", OParlSource),
                ("bodies", OParlBody),
                ("meetings", OParlMeeting),
                ("papers", OParlPaper),
                ("persons", OParlPerson),
                ("organizations", OParlOrganization),
                ("agenda_items", OParlAgendaItem),
                ("files", OParlFile),
                ("locations", OParlLocation),
                ("consultations", OParlConsultation),
                ("memberships", OParlMembership),
                ("legislative_terms", OParlLegislativeTerm),
            ]

            for name, model in tables:
                stmt = select(func.count()).select_from(model)
                result = await session.execute(stmt)
                stats[name] = result.scalar_one()

            return stats

    async def get_all_bodies(self) -> list[OParlBody]:
        """Get all bodies from the database."""
        async with self.get_session() as session:
            stmt = select(OParlBody).order_by(OParlBody.name)
            result = await session.execute(stmt)
            return list(result.scalars().all())

    # ========== Text Extraction Queries ==========

    # Dateien in "processing", deren Bearbeitung länger zurückliegt, gelten als abgebrochen (Worker beendet).
    # Gilt bei Aufruf ohne eigene Grenze; der Extraktor nimmt TEXT_EXTRACTION_STALE_MINUTES (Issue #817).
    PROCESSING_STALE_AFTER = timedelta(hours=1)

    @staticmethod
    def _stale_processing(cutoff: datetime) -> Any:
        """
        Bedingung für abgebrochene Bearbeitungen: Status ``processing`` und Beginn vor ``cutoff``. Ohne
        Beginn (Zeilen aus der Zeit vor Issue #817) zählt die letzte Änderung der Zeile.
        """
        return and_(
            OParlFile.text_extraction_status == "processing",
            or_(
                OParlFile.text_extraction_started_at < cutoff,
                and_(OParlFile.text_extraction_started_at.is_(None), OParlFile.updated_at < cutoff),
            ),
        )

    async def release_stale_extractions(
        self, stale_after: timedelta | None = None, max_attempts: int = 3
    ) -> tuple[int, int]:
        """
        Abgebrochene Bearbeitungen auflösen (Issue #817), über alle Kommunen.

        Stirbt der Worker mitten in der Arbeit (etwa durch den Speicherwächter des Kernels), bleiben seine
        Dateien in ``processing``. Nach ``stale_after``:

        - Dateien, deren Bearbeitung schon ``max_attempts``-mal begonnen und nie beendet wurde, werden
          ``failed`` mit dem Grund „Speichergrenze“ – keine Endlosschleife über dieselbe Datei. Der Zeitpunkt
          der Aufgabe steht in ``text_extracted_at`` (Prüfung ``texterkennung``: aufgegeben in 24 h), nicht nur
          in ``updated_at``, das jede spätere Änderung der Zeile verschiebt.
        - alle anderen zurück nach ``pending``; der Zähler bleibt, der nächste Versuch läuft allein.

        Rückgabe: (zurückgestellt, aufgegeben).
        """
        cutoff = datetime.now(UTC) - (stale_after or self.PROCESSING_STALE_AFTER)
        stale = self._stale_processing(cutoff)
        async with self.get_session() as session:
            given_up = await session.execute(
                update(OParlFile)
                .where(stale, OParlFile.text_extraction_attempts >= max_attempts)
                .values(
                    text_extraction_status="failed",
                    text_extraction_error=(
                        f"{STALE_GIVE_UP_REASON}: Bearbeitung {max_attempts}-mal abgebrochen (Worker beendet)"
                    ),
                    text_extraction_started_at=None,
                    text_extracted_at=func.now(),
                    updated_at=func.now(),
                )
                .returning(OParlFile.id)
            )
            aufgegeben = len(given_up.all())
            released = await session.execute(
                update(OParlFile)
                .where(stale)
                .values(text_extraction_status="pending", text_extraction_started_at=None, updated_at=func.now())
                .returning(OParlFile.id)
            )
            zurueck = len(released.all())
            await session.commit()
        return zurueck, aufgegeben

    async def get_pending_files(
        self,
        body_id: UUID,
        batch_size: int = 100,
        max_size_bytes: int | None = None,
        retried: bool | None = None,
    ) -> list[OParlFile]:
        """
        Atomically CLAIM files pending text extraction (multi-worker safe).

        Candidate rows are selected with FOR UPDATE SKIP LOCKED and their
        text_extraction_status is set to 'processing' in one atomic
        UPDATE ... WHERE id IN (SELECT ... FOR UPDATE SKIP LOCKED) RETURNING
        statement, so two concurrent extraction workers (e.g. server + local
        PC) never claim the same file twice.

        The extractor later overwrites the transient 'processing' status with
        completed/failed/skipped via update_file_text. Abgebrochene Bearbeitungen
        stellt ``release_stale_extractions`` zurück (bzw. gibt sie nach mehreren
        Abbrüchen auf); beansprucht wird nur ``pending``.

        Das Beanspruchen setzt den Beginn (``text_extraction_started_at``); ab dann läuft die Zeitgrenze für
        abgebrochene Bearbeitungen. Aufrufer beanspruchen deshalb nur, was sie gleich bearbeiten (kleine
        Portionen, Issue #817), sonst gelten wartende Dateien eines langen Stapels als abgebrochen.

        Args:
            body_id: Body to query files for
            batch_size: Maximum number of files to claim
            max_size_bytes: Skip files larger than this (optional)
            retried: ``False`` nur Dateien ohne Abbruch, ``True`` nur Dateien nach einem Abbruch
                (``text_extraction_attempts`` > 0), ``None`` alle
        """
        async with self.get_session() as session:
            candidates = select(OParlFile.id).where(
                OParlFile.body_id == body_id,
                # Keine Textextraktion fuer von der Quelle geloeschte oder dort fehlende Dateien (#787)
                OParlFile.deleted == False,  # noqa: E712
                OParlFile.source_missing_since.is_(None),
                OParlFile.text_extraction_status == "pending",
                or_(
                    OParlFile.download_url.isnot(None),
                    OParlFile.access_url.isnot(None),
                ),
            )

            if max_size_bytes is not None:
                candidates = candidates.where(
                    or_(
                        OParlFile.size.is_(None),
                        OParlFile.size <= max_size_bytes,
                    )
                )
            if retried is True:
                candidates = candidates.where(OParlFile.text_extraction_attempts > 0)
            elif retried is False:
                candidates = candidates.where(OParlFile.text_extraction_attempts <= 0)

            candidates = candidates.order_by(OParlFile.created_at).limit(batch_size).with_for_update(skip_locked=True)

            claim_stmt = (
                update(OParlFile)
                .where(OParlFile.id.in_(candidates.scalar_subquery()))
                .values(
                    text_extraction_status="processing",
                    text_extraction_started_at=func.now(),
                    updated_at=func.now(),
                )
                .returning(OParlFile)
            )

            result = await session.execute(claim_stmt)
            files = list(result.scalars().all())
            await session.commit()
            return files

    async def mark_extraction_started(self, file_id: UUID) -> int | None:
        """
        Bearbeitung einer beanspruchten Datei beginnt: Versuch zählen, Beginn festhalten (Issue #817).

        Endet die Bearbeitung nie (Worker stirbt), bleibt der Zähler stehen; ``release_stale_extractions``
        gibt die Datei nach ``TEXT_EXTRACTION_MAX_ATTEMPTS`` Abbrüchen auf. ``update_file_text`` setzt ihn
        zurück. Wurde die Datei inzwischen zurückgestellt, nimmt dieser Aufruf sie wieder in Bearbeitung.
        Rückgabe: Zahl der begonnenen Versuche, ``None``, wenn die Datei nicht mehr zu bearbeiten ist.
        """
        async with self.get_session() as session:
            result = await session.execute(
                update(OParlFile)
                .where(
                    OParlFile.id == file_id,
                    OParlFile.text_extraction_status.in_(("processing", "pending")),
                )
                .values(
                    text_extraction_status="processing",
                    text_extraction_attempts=OParlFile.text_extraction_attempts + 1,
                    text_extraction_started_at=func.now(),
                    updated_at=func.now(),
                )
                .returning(OParlFile.text_extraction_attempts)
            )
            attempts = result.scalar()
            await session.commit()
            return None if attempts is None else int(attempts)

    async def release_cancelled_extractions(self, file_ids: list[UUID], *, undo_attempt: bool) -> int:
        """
        Dateien eines abgebrochenen Durchgangs der Texterkennung zurückstellen (Gesamtfrist des Laufs, Daemon stoppt,
        Quelle abgeschaltet): wieder ``pending``, aber nur, was noch ``processing`` ist. Fertige und gescheiterte
        Dateien behalten ihr Ergebnis.

        ``undo_attempt=True`` für Dateien, deren Bearbeitung begonnen hatte (``mark_extraction_started``): Der
        Abbruch sagt nichts über die Datei, der begonnene Versuch zählt nicht; frühere Abbrüche bleiben gezählt.
        Ohne das Zurückstellen blieben die Dateien liegen, bis ``release_stale_extractions`` sie nach
        ``TEXT_EXTRACTION_STALE_MINUTES`` freigibt, und jeder Abbruch zählte als Versuch der Datei.
        Rückgabe: Zahl der zurückgestellten Dateien.
        """
        if not file_ids:
            return 0
        values: dict[str, Any] = {
            "text_extraction_status": "pending",
            "text_extraction_started_at": None,
            "updated_at": func.now(),
        }
        if undo_attempt:
            values["text_extraction_attempts"] = func.greatest(OParlFile.text_extraction_attempts - 1, 0)
        async with self.get_session() as session:
            result = await session.execute(
                update(OParlFile)
                .where(OParlFile.id.in_(file_ids), OParlFile.text_extraction_status == "processing")
                .values(**values)
            )
            await session.commit()
            return int(getattr(result, "rowcount", 0) or 0)

    async def update_file_text(
        self,
        file_id: UUID,
        text_content: str | None = None,
        method: str | None = None,
        status: str = "completed",
        error: str | None = None,
        page_count: int | None = None,
        sha256_hash: str | None = None,
        reset_attempts: bool = True,
        undo_attempt: bool = False,
    ) -> None:
        """
        Update a file with text extraction results.

        ``reset_attempts=False``: Die Datei wird zurückgestellt, bevor ihre Bearbeitung begann (robots.txt
        nicht erreichbar); der Abbruchzähler bleibt, sonst liefe eine Datei, an der der Worker schon starb,
        wieder parallel statt einzeln und zuletzt (Issue #817).

        ``undo_attempt=True``: Die Datei wird nach dem Beginn zurückgestellt, ohne dass die Bearbeitung etwas
        über die Datei sagt (Quelle nicht erreichbar, Issue #1121); der begonnene Versuch zählt nicht, frühere
        Abbrüche bleiben gezählt.

        Liegt ein Text vor (``completed`` mit ``text_content``), meldet ``ris.file.text_extracted`` das in
        derselben Transaktion (Issue #821): Wer auf das Ereignis hin den Bestand liest, sieht den Text. Schreibt die
        Erkennung Text, Seitenzahl oder Prüfsumme, die die Schnittstelle ausgibt, meldet das öffentlich
        ``ris.file.changed`` mit ``enriched`` (Issue #1229); bloße Statuswechsel melden nichts.

        Gespeichert werden höchstens ``MAX_TEXT_CHARS`` Zeichen; die Texterkennung kürzt schon selbst, hier gilt die
        Grenze auch für Texte, die an ihr vorbei kommen (Schnitt vermerkt in ``text_extraction_error``).
        """
        from datetime import datetime

        # PostgreSQL lehnt Null-Bytes in Textfeldern ab („invalid byte sequence for encoding UTF8:
        # 0x00“). Manche PDFs enthalten sie im Textstrom; ohne diese Bereinigung scheiterte das
        # Speichern, die Datei blieb in „processing“ und wurde nach PROCESSING_STALE_AFTER immer
        # wieder neu verarbeitet (Sept. 2026: ~14 000 Fehlversuche am Tag).
        if text_content is not None:
            text_content = text_content.replace("\x00", "")
            if len(text_content) > MAX_TEXT_CHARS:
                text_content = text_content[:MAX_TEXT_CHARS]
                error = "; ".join(teil for teil in (error, truncation_note(MAX_TEXT_CHARS)) if teil)
        if error is not None:
            error = error.replace("\x00", "")

        async with self.get_session() as session:
            values: dict = {
                "text_extraction_status": status,
                "text_extraction_started_at": None,
                # ``modified`` einer Zeile ohne Zeitstempel der Quelle bleibt, was die Schnittstelle bisher ausgab
                # (``_stamp_update``): Der Status der Erkennung ändert die Ausgabe nicht (Issue #1229)
                "public_modified_at": func.coalesce(OParlFile.public_modified_at, OParlFile.updated_at),
                "updated_at": func.now(),
            }
            if undo_attempt:
                values["text_extraction_attempts"] = func.greatest(OParlFile.text_extraction_attempts - 1, 0)
            elif reset_attempts:
                # Bearbeitung beendet (gleich wie): kein Abbruch, Zähler zurücksetzen (Issue #817)
                values["text_extraction_attempts"] = 0
            if text_content is not None:
                values["text_content"] = text_content
            if method is not None:
                values["text_extraction_method"] = method
            if error is not None:
                values["text_extraction_error"] = error
            if page_count is not None:
                values["page_count"] = page_count
            if sha256_hash is not None:
                values["sha256_hash"] = sha256_hash
            if status == "completed":
                values["text_extracted_at"] = datetime.now(UTC)

            # Was die Schnittstelle bisher ausgab: gemeldet wird nur eine Änderung (Issue #1229)
            vorher = (
                await session.execute(
                    select(
                        OParlFile.text_content, OParlFile.page_count, OParlFile.sha256_hash, OParlFile.deleted
                    ).where(OParlFile.id == file_id)
                )
            ).first()
            stmt = update(OParlFile).where(OParlFile.id == file_id).values(**values).returning(OParlFile.body_id)
            body_id = (await session.execute(stmt)).scalar_one_or_none()
            enriched = (
                vorher is not None
                and not vorher.deleted
                and any(
                    neu is not None and neu != alt
                    for neu, alt in (
                        (values.get("text_content"), vorher.text_content),
                        (page_count, vorher.page_count),
                        (sha256_hash, vorher.sha256_hash),
                    )
                )
            )
            if (enriched or (status == "completed" and text_content)) and await self._events_for(session, body_id):
                if enriched:
                    # Mit dem Ereignis rückt ``modified`` einer Datei ohne Zeitstempel der Quelle vor (Issue #1229):
                    # Abnehmer mit ``modified_since`` finden den ergänzten Text
                    await session.execute(
                        update(OParlFile)
                        .where(OParlFile.id == file_id, OParlFile.oparl_modified.is_(None))
                        .values(public_modified_at=func.now())
                    )
                drafts = ris_events.enriched_events(file_id) if enriched else []
                if status == "completed" and text_content:
                    drafts += ris_events.text_extracted_events(file_id, method, len(text_content))
                await self._emit(session, body_id, drafts)
            await session.commit()

    async def standardzeilen(self, body_id: UUID) -> frozenset[str]:
        """
        Standardzeilen der Kommune (Django-Tabelle ``suche_standardtext``, Issue #1824) in der Vergleichsform von
        ``mandari_dokumente.standardtexte``. Ohne Tabelle (älteres Schema) oder Zeilen: leer, der Text bleibt.
        """
        try:
            async with self.get_session() as session:
                result = await session.execute(
                    text("SELECT zeile FROM suche_standardtext WHERE body_id = :id"), {"id": body_id}
                )
                return frozenset(str(zeile) for zeile in result.scalars())
        except Exception as e:  # noqa: BLE001 - ohne Tabelle bleibt der Text unverändert
            logger.debug("Standardzeilen für Body %s nicht lesbar: %s", body_id, e)
            return frozenset()

    # ========== Dokumentablage nach SHA-256 (Issue #788) ==========

    async def body_stores_files(self, body_id: UUID) -> bool:
        """Ist die Kommune gelistet (Django-Spalte ``is_listed``)? Im Zweifel nicht ablegen."""
        try:
            async with self.get_session() as session:
                result = await session.execute(
                    text("SELECT is_listed FROM oparl_bodies WHERE id = :id"), {"id": body_id}
                )
                return bool(result.scalar())
        except Exception as e:  # noqa: BLE001 - ohne Spalte (älteres Schema) wird nichts abgelegt
            logger.debug("is_listed für Body %s nicht lesbar: %s", body_id, e)
            return False

    async def attach_file_blob(self, file_id: UUID, sha256: str, size: int, source: Path, target: Path) -> bool:
        """
        Inhalt unter seinem SHA-256 ablegen und die Datei darauf verweisen lassen.

        Gleiches Vorgehen wie ``file_store.attach`` in Django: Zeile des Inhalts sperren (bzw. anlegen),
        Datei verschieben, solange die Sperre gilt, Referenz zählen, eine bisherige Referenz freigeben.
        ``source`` liegt im selben Dateisystem wie ``target`` (``sha256/tmp``). Rückgabe: abgelegt?
        """
        remove_after: list[Path] = []
        async with self.get_session() as session:
            for _ in range(3):
                await session.execute(
                    pg_insert(OParlFileBlob)
                    .values(sha256=sha256, size=size, ref_count=0)
                    .on_conflict_do_nothing(index_elements=["sha256"])
                )
                locked = await session.execute(
                    select(OParlFileBlob.sha256).where(OParlFileBlob.sha256 == sha256).with_for_update()
                )
                if locked.scalar() is not None:
                    break
            else:
                await session.rollback()
                return False
            if target.is_file():
                remove_after.append(source)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                # Temporäre Dateien entstehen mit 0600; Webserver und Anwendung müssen den Inhalt lesen
                os.chmod(source, 0o644)
                os.replace(source, target)
            current = (
                await session.execute(
                    select(OParlFile.blob_id, OParlFile.local_path).where(OParlFile.id == file_id).with_for_update()
                )
            ).first()
            if current is None:
                await session.rollback()
                source.unlink(missing_ok=True)
                return False
            old_blob, old_path = current
            if old_blob != sha256:
                await session.execute(
                    update(OParlFileBlob)
                    .where(OParlFileBlob.sha256 == sha256)
                    .values(ref_count=OParlFileBlob.ref_count + 1, orphaned_at=None)
                )
                if old_blob:
                    await session.execute(
                        update(OParlFileBlob)
                        .where(OParlFileBlob.sha256 == old_blob)
                        .values(ref_count=OParlFileBlob.ref_count - 1)
                    )
                    await session.execute(
                        update(OParlFileBlob)
                        .where(
                            OParlFileBlob.sha256 == old_blob,
                            OParlFileBlob.ref_count <= 0,
                            OParlFileBlob.orphaned_at.is_(None),
                        )
                        .values(orphaned_at=func.now())
                    )
                elif old_path and Path(old_path) != target and not Path(old_path).is_relative_to(target.parent.parent):
                    # Kopie im bisherigen Layout je Kommune: nach dem Commit löschen. Ein Pfad unter sha256/
                    # ohne Referenz gehört anderen Dateien und bleibt.
                    remove_after.append(Path(old_path))
            await session.execute(
                update(OParlFile)
                .where(OParlFile.id == file_id)
                .values(
                    blob_id=sha256,
                    local_path=str(target),
                    local_size=size,
                    sha256_hash=sha256,
                    local_status="ok",
                    local_error="",
                    local_cached_at=func.now(),
                    # Inhalt liegt vor: Zähler des Abrufs zurück (Django, Issue #919)
                    fetch_attempts=0,
                    fetch_next_at=None,
                    fetch_error="",
                )
            )
            await session.commit()
        for path in remove_after:
            path.unlink(missing_ok=True)
        return True

    # ========== Search Indexing Query Helpers ==========

    #: Einträge je Seite beim Aufbau des Suchindex (Speicher bleibt je Seite begrenzt)
    INDEX_PAGE_SIZE: Final = 500

    async def get_body_last_sync(self, body_id: UUID) -> datetime | None:
        """Letzter Abgleich eines Bodies (``last_sync``); Grundlage für die Indexierung geänderter Objekte."""
        async with self.get_session() as session:
            result = await session.execute(select(OParlBody.last_sync).where(OParlBody.id == body_id))
            value: datetime | None = result.scalar_one_or_none()
            return value

    async def iter_for_body(
        self,
        body_id: UUID,
        model_class: Any,
        page_size: int | None = None,
        *,
        updated_since: datetime | None = None,
        with_changed_files: bool = False,
    ) -> AsyncIterator[list[Any]]:
        """
        Alle nicht gelöschten Objekte einer Art eines Bodies, seitenweise nach ``id`` (Keyset).

        Ersetzt die frühere Abfrage mit fester Obergrenze (10.000 je Art): Größere Kommunen fehlten
        danach teilweise im Suchindex. Jede Seite kommt aus einer eigenen kurzen Sitzung.

        ``updated_since``: nur Objekte, die seitdem geschrieben wurden (inkrementeller Abgleich). Mit
        ``with_changed_files`` (Vorgänge) zählen auch Vorgänge, deren Dateien seitdem geändert wurden, etwa
        durch eine neue Textextraktion: Deren Text fließt in die Gewichtung des Vorgangs ein.

        Keyset über die UUID mit kurzer Sitzung je Seite: Ein Objekt, das während des Laufs mit kleinerer ID
        hinzukommt, fehlt bis zum nächsten Lauf. Das ist hinnehmbar; der Speicher bleibt je Seite begrenzt.
        """
        size = max(1, page_size or self.INDEX_PAGE_SIZE)
        last_id: UUID | None = None
        while True:
            async with self.get_session() as session:
                stmt = select(model_class).where(
                    model_class.body_id == body_id,
                    model_class.deleted == False,  # noqa: E712
                )
                if updated_since is not None:
                    changed = model_class.updated_at >= updated_since
                    if with_changed_files:
                        changed_files = select(OParlFile.paper_id).where(
                            OParlFile.body_id == body_id,
                            OParlFile.paper_id.isnot(None),
                            OParlFile.updated_at >= updated_since,
                        )
                        changed = or_(changed, model_class.id.in_(changed_files))
                    stmt = stmt.where(changed)
                if last_id is not None:
                    stmt = stmt.where(model_class.id > last_id)
                stmt = stmt.order_by(model_class.id).limit(size)
                rows: list[Any] = list((await session.execute(stmt)).scalars().all())
            if not rows:
                return
            yield rows
            if len(rows) < size:
                return
            last_id = rows[-1].id

    #: Höchstens so viele Bytes Dateitext (UTF-8, wie in der Datenbank) je Teilseite beim Aufbau des Suchindex;
    #: dieselbe Grenze wie je Bulk-Anfrage (``indexing.elasticsearch.BULK_MAX_BYTES``)
    INDEX_TEXT_PAGE_BYTES: Final = 8 * 1024 * 1024

    #: Spalten einer Datei, die das Suchdokument braucht (``document_builders.file_to_doc``), ohne den Text
    _FILE_INDEX_COLUMNS: Final = (
        OParlFile.id,
        OParlFile.body_id,
        OParlFile.paper_id,
        OParlFile.meeting_id,
        OParlFile.name,
        OParlFile.file_name,
        OParlFile.mime_type,
        OParlFile.oparl_modified,
    )

    def _files_with_text(self, body_id: UUID, *columns: Any) -> Any:
        return select(*columns).where(
            OParlFile.body_id == body_id,
            OParlFile.deleted == False,  # noqa: E712
            # In der Quelle nicht mehr abrufbar (Löschabgleich, #787): nicht wieder indexieren
            OParlFile.source_missing_since.is_(None),
            OParlFile.text_content.isnot(None),
            OParlFile.text_extraction_status == "completed",
        )

    async def iter_files_with_text(
        self,
        body_id: UUID,
        page_size: int | None = None,
        *,
        updated_since: datetime | None = None,
        max_chars: int | None = None,
        max_bytes: int | None = None,
        paper_ids: Sequence[UUID | str] | None = None,
    ) -> AsyncIterator[list[Any]]:
        """
        Dateien eines Bodies mit extrahiertem Text für den Suchindex, nach ``id``.

        Volltexte können groß sein; eine Seite nach Zeilenzahl hielte dann viele davon zugleich im Speicher.
        Deshalb liest jede Seite (``page_size`` Dateien, Keyset nach ``id``) zuerst nur Kennung und Textgröße,
        dann die Texte in Teilseiten von höchstens ``max_bytes`` Bytes (Vorgabe ``INDEX_TEXT_PAGE_BYTES``); ein
        einzelner größerer Text kommt allein. ``max_chars``: nur so viele Zeichen je Text aus der Datenbank
        (Kürzung für den Index, ``document_builders.FILE_TEXT_MAX_CHARS``). ``updated_since``: nur seitdem
        geschriebene Dateien (inkrementeller Abgleich). ``paper_ids``: nur Dateien dieser Vorgänge.

        Geliefert werden Zeilen mit den Feldern, die ``document_builders.file_to_doc`` liest.
        """
        size = max(1, page_size or self.INDEX_PAGE_SIZE)
        budget = max(1, max_bytes or self.INDEX_TEXT_PAGE_BYTES)
        text_content: Any = OParlFile.text_content
        if max_chars is not None:
            text_content = func.substr(OParlFile.text_content, 1, max_chars)
        last_id: UUID | None = None
        while True:
            async with self.get_session() as session:
                stmt = self._files_with_text(
                    body_id, OParlFile.id, func.octet_length(OParlFile.text_content).label("text_bytes")
                )
                if updated_since is not None:
                    stmt = stmt.where(OParlFile.updated_at >= updated_since)
                if paper_ids is not None:
                    stmt = stmt.where(OParlFile.paper_id.in_(list(paper_ids)))
                if last_id is not None:
                    stmt = stmt.where(OParlFile.id > last_id)
                heads = list((await session.execute(stmt.order_by(OParlFile.id).limit(size))).all())
            if not heads:
                return
            for ids in _pages_by_text_bytes(heads, budget, max_chars):
                async with self.get_session() as session:
                    stmt = (
                        self._files_with_text(body_id, *self._FILE_INDEX_COLUMNS, text_content.label("text_content"))
                        .where(OParlFile.id.in_(ids))
                        .order_by(OParlFile.id)
                    )
                    rows = list((await session.execute(stmt)).all())
                if rows:
                    yield rows
                del rows
            if len(heads) < size:
                return
            last_id = heads[-1].id

    async def get_files_with_text_for_papers(
        self, body_id: UUID, paper_ids: list[UUID], max_chars: int | None = None
    ) -> list[Any]:
        """
        Dateien mit extrahiertem Text zu einer Seite von Vorgängen, für die Gewichtung im Suchindex: nur
        ``paper_id``, ``file_name`` und die ersten ``max_chars`` Zeichen des Textes (mehr nutzt der Vorgang nicht;
        die Volltexte lädt nur die Indexierung der Dateien selbst).
        """
        if not paper_ids:
            return []
        text_content: Any = OParlFile.text_content
        if max_chars is not None:
            text_content = func.substr(OParlFile.text_content, 1, max_chars)
        async with self.get_session() as session:
            stmt = (
                select(OParlFile.paper_id, OParlFile.file_name, text_content.label("text_content"))
                .where(
                    OParlFile.body_id == body_id,
                    OParlFile.deleted == False,  # noqa: E712
                    # In der Quelle nicht mehr abrufbar (Löschabgleich, #787): nicht in den Vorgang übernehmen
                    OParlFile.source_missing_since.is_(None),
                    OParlFile.text_content.isnot(None),
                    OParlFile.text_extraction_status == "completed",
                    OParlFile.paper_id.in_(paper_ids),
                )
                .order_by(OParlFile.id)
            )
            return list((await session.execute(stmt)).all())

    async def vorgaenge_ohne_volltext(self, paper_ids: Sequence[UUID | str]) -> set[str]:
        """
        Vorgänge, deren Volltext nicht in den Suchindex gehört (kritischer Personenbezug, Issue #1560, Regeln:
        ``mandari_dokumente.personenbezug``): nach Art und Titel oder weil ein Dokument des Vorgangs Angaben zu
        Privatpersonen nennt. Geprüft wird dafür der ganze erkannte Text in der Datenbank (``TEXT_MUSTER``), wie in
        Django (``personenbezug.mit_angaben_q``), in einer Abfrage je Seite. Kennungen als Text.
        """
        if not paper_ids:
            return set()
        mit_angaben = (
            select(OParlFile.id)
            .where(
                OParlFile.paper_id == OParlPaper.id,
                OParlFile.deleted == False,  # noqa: E712
                OParlFile.text_content.op("~*")(personenbezug.TEXT_MUSTER),
            )
            .exists()
        )
        async with self.get_session() as session:
            stmt = select(
                OParlPaper.id, OParlPaper.paper_type, OParlPaper.name, mit_angaben.label("mit_angaben")
            ).where(OParlPaper.id.in_(list(paper_ids)))
            rows = (await session.execute(stmt)).all()
        return {
            str(row.id)
            for row in rows
            if personenbezug.ohne_volltext(row.paper_type, row.name, dokumente_mit_angaben=bool(row.mit_angaben))
        }
