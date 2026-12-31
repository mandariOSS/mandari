"""
OParl Entity Processor

Processes, validates, and normalizes OParl entities.
Handles nested objects and extracts relationships.
"""

import re
from datetime import datetime
from typing import Any
from uuid import UUID

from mandari_oparl import (
    OPARL_TYPE_MAP,
    IdBases,
    OParlType,
    ProcessedAgendaItem,
    ProcessedBody,
    ProcessedConsultation,
    ProcessedEntity,
    ProcessedFile,
    ProcessedLegislativeTerm,
    ProcessedLocation,
    ProcessedMeeting,
    ProcessedMembership,
    ProcessedOrganization,
    ProcessedPaper,
    ProcessedPerson,
    parse_date,
    parse_datetime,
)
from mandari_oparl.base import speicherbar
from mandari_oparl.beschlussdatei import ergebnistext
from mandari_oparl.ergebnistext import derived_agenda_item_columns
from mandari_oparl.extensions import agenda_item_columns, meeting_columns
from mandari_oparl.qualitaet import plausibles_ende, sitzungsangaben

from src.client.oparl_compat import consultation_agenda_item, consultation_meeting, oparl_type_url

# Sitzung in der Session-Schnittstelle von mandari: …/session/<Mandant>/api/oparl/meeting/<Kennung>/
_SESSION_MEETING_ID = re.compile(r"^(?P<base>.+/session/[^/]+/api/oparl/)meeting/(?P<key>[^/]+)/$")


#: Größte Größenangabe, die wir übernehmen. Die Spalte ist in älteren Installationen ``integer``; eine
#: unsinnige Angabe der Quelle (negativ, Text, mehr als 2 GiB) ließe sonst den ganzen Abgleich scheitern.
MAX_FILE_SIZE = 2**31 - 1


def file_size(value: Any) -> int | None:
    """Größenangabe einer Datei aus OParl (Bytes) oder ``None``, wenn sie fehlt oder unbrauchbar ist."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if not isinstance(value, int) or value < 0 or value > MAX_FILE_SIZE:
        return None
    return value


def _as_list(value: Any) -> list[Any]:
    """Verweis oder Liste von Verweisen als Liste (eine einzelne Adresse zerfiele sonst in Zeichen)."""
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _angaben(*werte: Any) -> str:
    """Texte und Zahlen einer Anschrift mit Leerzeichen verbunden (Quellen liefern die Postleitzahl auch als Zahl)."""
    return " ".join(str(wert) for wert in werte if wert and isinstance(wert, (str, int)))


def unique_nested(entities: list[ProcessedEntity]) -> list[ProcessedEntity]:
    """
    Eingebettete Objekte ohne doppelte Kennung (Issue #1025).

    Manche Quellen betten dasselbe Objekt mehrfach mit unterschiedlichem Inhalt ein, etwa Münster zwei
    Beratungen einer Vorlage unter einer Kennung. Gespeichert wird je Kennung nur eine Zeile; schrieben wir alle
    Fassungen nacheinander, änderte jeder Abgleich die Zeile mehrmals und meldete Scheinänderungen. Es bleibt je
    Typ und Kennung die zuletzt geänderte Fassung (``modified``), bei gleichem Stand die letzte; die Reihenfolge
    der ersten Nennung bleibt erhalten. Objekte ohne Kennung bleiben alle.

    Beratungen unter verschiedenen Tagesordnungspunkten sind Schritte einer vertagten Beratung: Sie bleiben alle, der
    Speicher führt jeden Schritt in seiner eigenen Zeile (``src/storage/beratungsschritte.py``). Eine Fassung ohne
    Punkt fällt neben ihnen weg.
    """
    scheduled = {
        entity.external_id
        for entity in entities
        if isinstance(entity, ProcessedConsultation) and entity.agenda_item_external_id
    }
    chosen: dict[tuple[OParlType, str, str | None], tuple[int, ProcessedEntity]] = {}
    without_id: list[tuple[int, ProcessedEntity]] = []
    for position, entity in enumerate(entities):
        if not entity.external_id:
            without_id.append((position, entity))
            continue
        step = entity.agenda_item_external_id if isinstance(entity, ProcessedConsultation) else None
        if step is None and isinstance(entity, ProcessedConsultation) and entity.external_id in scheduled:
            continue
        key = (entity.oparl_type, entity.external_id, step)
        earlier = chosen.get(key)
        if earlier is None:
            chosen[key] = (position, entity)
            continue
        previous = earlier[1].oparl_modified
        current = entity.oparl_modified
        if previous is None or (current is not None and _not_older(current, previous)):
            chosen[key] = (earlier[0], entity)
    return [entity for _position, entity in sorted([*chosen.values(), *without_id], key=lambda pair: pair[0])]


def _not_older(current: datetime, previous: datetime) -> bool:
    """``current`` ist mindestens so neu wie ``previous`` (Zeitstempel mit und ohne Zeitzone vergleichbar)."""
    if (current.tzinfo is None) != (previous.tzinfo is None):
        current, previous = current.replace(tzinfo=None), previous.replace(tzinfo=None)
    return current >= previous


def session_location_id(meeting_external_id: str | None) -> str | None:
    """
    Kennung des Sitzungsortes im Session-RIS von mandari, ``None`` für Sitzungen anderer Quellen.

    Session führt den Ort an der Sitzung: Das Location-Objekt trägt die Kennung der Sitzung
    (``…/location/<Kennung der Sitzung>/``), gehört nur zu ihr und hat keine eigene Liste. Im Bestand
    steht ein solcher Ort deshalb als Text an der Sitzung und nicht als eigenes Objekt – sonst bliebe er
    abrufbar, wenn die Sitzung zurückgenommen wird.
    """
    match = _SESSION_MEETING_ID.match(meeting_external_id or "")
    if match is None:
        return None
    return f"{match['base']}location/{match['key']}/"


class OParlProcessor:
    """
    Processes OParl data into normalized entities.

    Handles:
    - Type detection
    - Datetime parsing
    - Nested entity extraction
    - Reference extraction
    - UUID generation from external IDs
    """

    def __init__(self, id_bases: IdBases | None = None) -> None:
        self._id_cache: dict[str, UUID] = {}
        #: Festgeschriebene Basen der Kennungen umgezogener Quellen (Issue #733), vom Orchestrator gepflegt
        self.id_bases = id_bases if id_bases is not None else IdBases()

    def generate_uuid(self, external_id: str) -> UUID:
        """
        Kanonische Kennung aus der externen ID (``mandari_oparl.ids``).

        Ohne Umzug der Quelle ist das ``canonical_id(external_id)``; bei umgezogenen Quellen die Kennung
        der Adresse auf der festgeschriebenen Basis (``id_bases``, Issue #733). Dieselben Funktionen nutzt
        Django für neue RIS-Objekte (ADR 20260929-kanonisches-modell). Ergebnisse werden zwischengespeichert.
        """
        if external_id in self._id_cache:
            return self._id_cache[external_id]

        uuid = self.id_bases.id(external_id)
        self._id_cache[external_id] = uuid
        return uuid

    def clear_id_cache(self) -> None:
        """Zwischengespeicherte Kennungen verwerfen (nach einer Änderung von ``id_bases``)."""
        self._id_cache.clear()

    def parse_datetime(self, value: str | None):
        """Parse OParl datetime string to datetime object."""
        return parse_datetime(value)

    def get_type(self, data: dict[str, Any]) -> OParlType | None:
        """OParl-Typ eines Objekts (``type``, bei ALLRIS-Organisationen ``Type``, siehe ``oparl_type_url``)."""
        return OPARL_TYPE_MAP.get(oparl_type_url(data))

    def process(
        self,
        data: dict[str, Any],
        body_external_id: str | None = None,
    ) -> ProcessedEntity | None:
        """
        Process any OParl object.

        Automatically detects type and delegates to specific processor.
        """
        oparl_type = self.get_type(data)
        if not oparl_type:
            return None

        processors = {
            OParlType.BODY: self.process_body,
            OParlType.MEETING: self.process_meeting,
            OParlType.PAPER: self.process_paper,
            OParlType.PERSON: self.process_person,
            OParlType.ORGANIZATION: self.process_organization,
            OParlType.AGENDA_ITEM: self.process_agenda_item,
            OParlType.FILE: self.process_file,
            OParlType.LOCATION: self.process_location,
            OParlType.CONSULTATION: self.process_consultation,
            OParlType.MEMBERSHIP: self.process_membership,
            OParlType.LEGISLATIVE_TERM: self.process_legislative_term,
        }

        processor = processors.get(oparl_type)
        if processor:
            return processor(data, body_external_id)

        # Generic processing for unknown types
        return self._process_base(data, oparl_type, body_external_id)

    @staticmethod
    def _kennung(data: dict[str, Any]) -> str:
        """Externe Kennung eines Objekts; ein Wert, der keine Adresse sein kann, gilt als fehlend."""
        kennung = data.get("id")
        return speicherbar(kennung) if isinstance(kennung, str) else ""

    def _process_base(
        self,
        data: dict[str, Any],
        oparl_type: OParlType,
        body_external_id: str | None = None,
    ) -> ProcessedEntity:
        """Process base entity fields."""
        external_id = self._kennung(data)
        return ProcessedEntity(
            id=self.generate_uuid(external_id),
            external_id=external_id,
            oparl_type=oparl_type,
            raw_json=data,
            body_external_id=body_external_id or self._extract_body_id(data),
            oparl_created=parse_datetime(data.get("created")),
            oparl_modified=parse_datetime(data.get("modified")),
        )

    def process_body(
        self,
        data: dict[str, Any],
        body_external_id: str | None = None,
    ) -> ProcessedBody:
        """Process an OParl Body."""
        external_id = self._kennung(data)

        body = ProcessedBody(
            id=self.generate_uuid(external_id),
            external_id=external_id,
            oparl_type=OParlType.BODY,
            raw_json=data,
            body_external_id=external_id,  # Body references itself
            oparl_created=parse_datetime(data.get("created")),
            oparl_modified=parse_datetime(data.get("modified")),
            name=data.get("name"),
            short_name=data.get("shortName"),
            website=data.get("website"),
            license=data.get("license"),
            classification=data.get("classification"),
            # List URLs - support both naming conventions used by different OParl servers
            organization_list_url=data.get("organization"),
            person_list_url=data.get("person"),
            meeting_list_url=data.get("meeting"),
            paper_list_url=data.get("paper"),
            membership_list_url=data.get("membership"),
            # Different servers use different field names - support all variants
            location_list_url=data.get("locationList"),  # Münster & Bonn use "locationList"
            agenda_item_list_url=data.get("agendaItem"),  # Both use "agendaItem"
            consultation_list_url=data.get("consultation")
            or data.get("consultations"),  # Bonn: "consultation", Münster: "consultations"
            file_list_url=data.get("file") or data.get("files"),  # Bonn: "file", Münster: "files"
            legislative_term_list_url=data.get("legislativeTermList"),  # Both use "legislativeTermList"
        )

        # Process embedded legislative terms
        for lt_data in _as_list(data.get("legislativeTerm")):
            if isinstance(lt_data, dict):
                lt = self.process_legislative_term(lt_data, external_id)
                body.nested_entities.append(lt)

        body.nested_entities = unique_nested(body.nested_entities)
        return body

    def process_meeting(
        self,
        data: dict[str, Any],
        body_external_id: str | None = None,
    ) -> ProcessedMeeting:
        """
        Process an OParl Meeting.

        Name, Absage und Ende sind geprüft (Issue #1441, ``mandari_oparl.qualitaet``): Eine Absage, die die Quelle nur
        in den Namen schreibt, setzt ``cancelled`` und fällt aus dem Namen; ein Ende, das nicht nach dem Beginn liegt,
        gilt als nicht angegeben. Die Angaben der Quelle bleiben in ``raw_json``.
        """
        external_id = self._kennung(data)
        angaben = sitzungsangaben(data)
        start = parse_datetime(data.get("start"))

        meeting = ProcessedMeeting(
            id=self.generate_uuid(external_id),
            external_id=external_id,
            oparl_type=OParlType.MEETING,
            raw_json=data,
            body_external_id=body_external_id or self._extract_body_id(data),
            oparl_created=parse_datetime(data.get("created")),
            oparl_modified=parse_datetime(data.get("modified")),
            name=angaben.name,
            meeting_state=data.get("meetingState"),
            cancelled=angaben.abgesagt,
            start=start,
            end=plausibles_ende(start, parse_datetime(data.get("end"))),
            protocol_approval=meeting_columns(data),
        )

        # Extract location
        location = data.get("location")
        if isinstance(location, dict) and location.get("id") == session_location_id(external_id):
            # Ort des Session-RIS von mandari: gehört zur Sitzung und steht im Bestand als Text an ihr,
            # nicht als eigenes Objekt (session_location_id). Gebäude vor Raum, Anschrift mit
            # Postleitzahl und Ort – wie der Text, den Session zusätzlich mitliefert (siehe unten).
            meeting.location_name = location.get("description") or location.get("room") or None
            locality = _angaben(location.get("postalCode"), location.get("locality"))
            meeting.location_address = (
                ", ".join(part for part in (_angaben(location.get("streetAddress")), locality) if part) or None
            )
        elif isinstance(location, dict):
            meeting.location_external_id = location.get("id")
            meeting.location_name = location.get("room") or location.get("description")
            meeting.location_address = location.get("streetAddress")
            # Process nested location
            loc_entity = self.process_location(location, body_external_id)
            meeting.nested_entities.append(loc_entity)
        elif isinstance(location, str):
            meeting.location_external_id = location

        # Das Session-RIS von mandari liefert den Ort als OParl-Location und zusätzlich als fertigen
        # Text (mandari:locationName/-Room/-Address, apps/session/api/oparl.py; abgekündigt). Der Text
        # gilt, wo er vorhanden ist. Dieselbe Abbildung wie insight_sync/session_mirror.py, damit beide
        # Wege gleich schreiben: Ort und Anschrift als Text an der Sitzung, kein eigenes Location-Objekt.
        session_name = data.get("mandari:locationName") or data.get("mandari:locationRoom")
        if session_name:
            meeting.location_name = session_name
        session_address = data.get("mandari:locationAddress")
        if session_address:
            meeting.location_address = session_address

        # Extract organization references
        orgs = self._extract_refs(_as_list(data.get("organization")))
        if orgs:
            meeting.references["organization"] = orgs

        # Process nested agenda items
        for ai_data in _as_list(data.get("agendaItem")):
            if isinstance(ai_data, dict):
                ai = self.process_agenda_item(ai_data, body_external_id, beginn=start)
                ai.meeting_external_id = external_id
                meeting.nested_entities.append(ai)

        # Process nested files (invitation, resultsProtocol, etc.)
        self._extract_files(meeting, data, body_external_id)

        meeting.nested_entities = unique_nested(meeting.nested_entities)
        return meeting

    def process_paper(
        self,
        data: dict[str, Any],
        body_external_id: str | None = None,
    ) -> ProcessedPaper:
        """Process an OParl Paper."""
        external_id = self._kennung(data)

        paper = ProcessedPaper(
            id=self.generate_uuid(external_id),
            external_id=external_id,
            oparl_type=OParlType.PAPER,
            raw_json=data,
            body_external_id=body_external_id or self._extract_body_id(data),
            oparl_created=parse_datetime(data.get("created")),
            oparl_modified=parse_datetime(data.get("modified")),
            name=data.get("name"),
            reference=data.get("reference"),
            paper_type=data.get("paperType"),
            date=parse_date(data.get("date")),
        )

        # Process nested files
        self._extract_files(paper, data, body_external_id)

        # Extract official OParl locations (list of refs or embedded objects)
        for loc_data in _as_list(data.get("location")):
            if isinstance(loc_data, dict) and self._kennung(loc_data):
                loc = self.process_location(loc_data, body_external_id)
                paper.nested_entities.append(loc)
                paper.location_external_ids.append(loc.external_id)
            elif isinstance(loc_data, str) and loc_data:
                paper.location_external_ids.append(loc_data)

        # Process nested consultations
        for cons_data in _as_list(data.get("consultation")):
            if isinstance(cons_data, dict):
                cons = self.process_consultation(cons_data, body_external_id)
                cons.paper_external_id = external_id
                paper.nested_entities.append(cons)

        # Extract references
        if data.get("originatorPerson"):
            paper.references["originator_person"] = self._extract_refs(_as_list(data["originatorPerson"]))
        if data.get("originatorOrganization"):
            paper.references["originator_organization"] = self._extract_refs(_as_list(data["originatorOrganization"]))
        if data.get("underDirectionOf"):
            paper.references["under_direction_of"] = self._extract_refs(_as_list(data["underDirectionOf"]))

        paper.nested_entities = unique_nested(paper.nested_entities)
        return paper

    def _normalize_string_field(self, value: Any) -> str | None:
        """Normalize a field that should be a string but might be a list."""
        if value is None:
            return None
        if isinstance(value, str):
            return value
        if isinstance(value, list) and value:
            # Take the first value if it's a list
            return str(value[0]) if value[0] else None
        return str(value) if value else None

    def process_person(
        self,
        data: dict[str, Any],
        body_external_id: str | None = None,
    ) -> ProcessedPerson:
        """Process an OParl Person."""
        external_id = self._kennung(data)

        person = ProcessedPerson(
            id=self.generate_uuid(external_id),
            external_id=external_id,
            oparl_type=OParlType.PERSON,
            raw_json=data,
            body_external_id=body_external_id or self._extract_body_id(data),
            oparl_created=parse_datetime(data.get("created")),
            oparl_modified=parse_datetime(data.get("modified")),
            name=data.get("name"),
            family_name=data.get("familyName"),
            given_name=data.get("givenName"),
            title=self._normalize_string_field(data.get("title")),
            gender=data.get("gender"),
            email=self._normalize_string_field(data.get("email")),
            phone=self._normalize_string_field(data.get("phone")),
        )

        # Extract embedded memberships (OParl 1.0: memberships nested in Person)
        for mem_data in _as_list(data.get("membership")):
            if isinstance(mem_data, dict):
                mem = self.process_membership(mem_data, body_external_id)
                if not mem.person_external_id:
                    mem.person_external_id = external_id
                person.nested_entities.append(mem)

        person.nested_entities = unique_nested(person.nested_entities)
        return person

    def process_organization(
        self,
        data: dict[str, Any],
        body_external_id: str | None = None,
    ) -> ProcessedOrganization:
        """Process an OParl Organization."""
        external_id = self._kennung(data)

        return ProcessedOrganization(
            id=self.generate_uuid(external_id),
            external_id=external_id,
            oparl_type=OParlType.ORGANIZATION,
            raw_json=data,
            body_external_id=body_external_id or self._extract_body_id(data),
            oparl_created=parse_datetime(data.get("created")),
            oparl_modified=parse_datetime(data.get("modified")),
            name=data.get("name"),
            short_name=data.get("shortName"),
            organization_type=data.get("organizationType"),
            classification=data.get("classification"),
            start_date=parse_date(data.get("startDate")),
            end_date=parse_date(data.get("endDate")),
            website=data.get("website"),
        )

    def process_agenda_item(
        self,
        data: dict[str, Any],
        body_external_id: str | None = None,
        *,
        beginn: datetime | None = None,
    ) -> ProcessedAgendaItem:
        """
        Process an OParl AgendaItem.

        Nennt die Quelle kein ``result``, gilt der Beschlusssatz aus dem Text der Beschlussdatei
        (``mandari_oparl.beschlussdatei``); ``beginn`` ist der Beginn der Sitzung, an dem die Datei hängt.
        """
        external_id = self._kennung(data)

        item = ProcessedAgendaItem(
            id=self.generate_uuid(external_id),
            external_id=external_id,
            oparl_type=OParlType.AGENDA_ITEM,
            raw_json=data,
            body_external_id=body_external_id,
            oparl_created=parse_datetime(data.get("created")),
            oparl_modified=parse_datetime(data.get("modified")),
            number=data.get("number"),
            order=data.get("order"),
            name=data.get("name"),
            public=data.get("public", True),
            resolution_text=data.get("resolutionText"),
            meeting_external_id=data.get("meeting") if isinstance(data.get("meeting"), str) else None,
            decision=agenda_item_columns(data),
        )
        self.set_result(item, beginn)

        # Extract consultation reference
        cons = data.get("consultation")
        if isinstance(cons, str):
            item.references["consultation"] = [cons]
        elif isinstance(cons, dict):
            item.references["consultation"] = [self._kennung(cons)]

        # Dateien direkt am Punkt (``auxiliaryFile``, ``resolutionFile``), etwa Anträge ohne Vorlage; gespeichert
        # mit Bezug zum Punkt (``DatabaseStorage.upsert_agenda_item_files``)
        self._extract_files(item, data, body_external_id)
        item.nested_entities = unique_nested(item.nested_entities)
        return item

    @staticmethod
    def set_result(item: ProcessedAgendaItem, beginn: datetime | None) -> None:
        """
        Ergebnis des Punkts mit seiner Herkunft. Ein Punkt aus einer eigenen Liste (OParl 1.1) kommt ohne seine Sitzung;
        deren Beginn reicht der Lauf vor dem Speichern nach.
        """
        item.result, item.result_from_file = ergebnistext(item.raw_json, beginn)
        item.decision.update(derived_agenda_item_columns(item.result))

    def process_file(
        self,
        data: dict[str, Any],
        body_external_id: str | None = None,
    ) -> ProcessedFile:
        """Process an OParl File."""
        external_id = self._kennung(data)

        # Extract paper and meeting back-references (OParl spec: standalone files have these)
        paper_external_ids = self._extract_refs(_as_list(data.get("paper")))
        meeting_external_ids = self._extract_refs(_as_list(data.get("meeting")))
        agenda_item_external_ids = self._extract_refs(_as_list(data.get("agendaItem")))

        return ProcessedFile(
            id=self.generate_uuid(external_id),
            external_id=external_id,
            oparl_type=OParlType.FILE,
            raw_json=data,
            body_external_id=body_external_id,
            oparl_created=parse_datetime(data.get("created")),
            oparl_modified=parse_datetime(data.get("modified")),
            name=data.get("name"),
            file_name=data.get("fileName"),
            mime_type=data.get("mimeType"),
            size=file_size(data.get("size")),
            access_url=data.get("accessUrl"),
            download_url=data.get("downloadUrl"),
            date=parse_datetime(data.get("date")),
            paper_external_ids=paper_external_ids,
            meeting_external_ids=meeting_external_ids,
            agenda_item_external_ids=agenda_item_external_ids,
        )

    def process_location(
        self,
        data: dict[str, Any],
        body_external_id: str | None = None,
    ) -> ProcessedLocation:
        """Process an OParl Location."""
        external_id = self._kennung(data)

        return ProcessedLocation(
            id=self.generate_uuid(external_id),
            external_id=external_id,
            oparl_type=OParlType.LOCATION,
            raw_json=data,
            body_external_id=body_external_id,
            oparl_created=parse_datetime(data.get("created")),
            oparl_modified=parse_datetime(data.get("modified")),
            description=data.get("description"),
            street_address=data.get("streetAddress"),
            room=data.get("room"),
            postal_code=data.get("postalCode"),
            locality=data.get("locality"),
            geojson=data.get("geojson"),
        )

    def process_consultation(
        self,
        data: dict[str, Any],
        body_external_id: str | None = None,
    ) -> ProcessedConsultation:
        """Process an OParl Consultation."""
        external_id = self._kennung(data)

        cons = ProcessedConsultation(
            id=self.generate_uuid(external_id),
            external_id=external_id,
            oparl_type=OParlType.CONSULTATION,
            raw_json=data,
            body_external_id=body_external_id,
            oparl_created=parse_datetime(data.get("created")),
            oparl_modified=parse_datetime(data.get("modified")),
            paper_external_id=data.get("paper") if isinstance(data.get("paper"), str) else None,
            meeting_external_id=consultation_meeting(data),
            agenda_item_external_id=consultation_agenda_item(data),
            role=data.get("role"),
            authoritative=data.get("authoritative", False),
        )

        # Extract organization references
        orgs = self._extract_refs(_as_list(data.get("organization")))
        if orgs:
            cons.references["organization"] = orgs

        return cons

    def process_membership(
        self,
        data: dict[str, Any],
        body_external_id: str | None = None,
    ) -> ProcessedMembership:
        """Process an OParl Membership."""
        external_id = self._kennung(data)

        return ProcessedMembership(
            id=self.generate_uuid(external_id),
            external_id=external_id,
            oparl_type=OParlType.MEMBERSHIP,
            raw_json=data,
            body_external_id=body_external_id,
            oparl_created=parse_datetime(data.get("created")),
            oparl_modified=parse_datetime(data.get("modified")),
            person_external_id=data.get("person") if isinstance(data.get("person"), str) else None,
            organization_external_id=data.get("organization") if isinstance(data.get("organization"), str) else None,
            role=data.get("role"),
            voting_right=data.get("votingRight", True),
            start_date=parse_date(data.get("startDate")),
            end_date=parse_date(data.get("endDate")),
        )

    def process_legislative_term(
        self,
        data: dict[str, Any],
        body_external_id: str | None = None,
    ) -> ProcessedLegislativeTerm:
        """Process an OParl LegislativeTerm."""
        external_id = self._kennung(data)

        return ProcessedLegislativeTerm(
            id=self.generate_uuid(external_id),
            external_id=external_id,
            oparl_type=OParlType.LEGISLATIVE_TERM,
            raw_json=data,
            body_external_id=body_external_id or self._extract_body_id(data),
            oparl_created=parse_datetime(data.get("created")),
            oparl_modified=parse_datetime(data.get("modified")),
            name=data.get("name"),
            start_date=parse_date(data.get("startDate")),
            end_date=parse_date(data.get("endDate")),
        )

    def _extract_body_id(self, data: dict[str, Any]) -> str | None:
        """Extract body external ID from data."""
        body = data.get("body")
        if isinstance(body, str):
            return body
        if isinstance(body, dict):
            return self._kennung(body) or None
        return None

    def _extract_refs(self, items: list[Any]) -> list[str]:
        """Extract list of external IDs from references."""
        refs = []
        for item in items:
            if isinstance(item, str):
                refs.append(item)
            elif isinstance(item, dict) and self._kennung(item):
                refs.append(self._kennung(item))
        return refs

    def _extract_files(
        self,
        entity: ProcessedEntity,
        data: dict[str, Any],
        body_external_id: str | None,
    ) -> None:
        """Extract and process nested file objects."""
        file_fields = [
            "mainFile",
            "auxiliaryFile",
            "invitation",
            "resultsProtocol",
            "verbatimProtocol",
            "derivativeFile",
            # Tagesordnungspunkt: Beschlussdatei
            "resolutionFile",
        ]

        file_refs: list[str] = []

        for field in file_fields:
            files = data.get(field)
            if files is None:
                continue

            # Single file
            if isinstance(files, dict):
                file_entity = self.process_file(files, body_external_id)
                entity.nested_entities.append(file_entity)
                file_refs.append(file_entity.external_id)

            # List of files
            elif isinstance(files, list):
                for f in files:
                    if isinstance(f, dict):
                        file_entity = self.process_file(f, body_external_id)
                        entity.nested_entities.append(file_entity)
                        file_refs.append(file_entity.external_id)
                    elif isinstance(f, str):
                        file_refs.append(f)

        if file_refs:
            entity.references["files"] = file_refs
