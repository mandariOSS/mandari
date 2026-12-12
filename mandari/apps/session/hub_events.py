# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Session meldet ihre fachlichen Änderungen an die Datendrehscheibe (Etappe E4, Issues #533–#535, #860).

Fachfunktionen legen ``track()`` um ihre Änderung und nennen die betroffenen Objekte, bevor sie sie ändern::

    with hub_events.track(tenant) as tracked:
        tracked.meeting(meeting)
        tracked.agenda(meeting)
        ...  # Sitzung ändern, Tagesordnung neu nummerieren
    # beim Verlassen: Ereignisse aus Zustand vorher/nachher, in derselben Transaktion wie die Änderung

``track`` hält den Zustand vor der Änderung aus der Datenbank fest, liest ihn am Ende des Blocks erneut und
lässt die Drehscheibe daraus die Ereignisse bilden und schreiben (``hub.ris.session_events``): genau eines je
geändertem Objekt und Empfängerkreis, keines für Änderungen, die das kanonische Modell nicht kennt. Ereignisse
entstehen nur hier, aus Fachfunktionen – nie aus Signalen (``docs/adr/20260929-ereignistechnik-postgres.md``).

Ein ``track`` innerhalb eines anderen für denselben Mandanten schließt sich dem äußeren an: Das äußere hält den
früheren Zustand und schreibt am Ende einmal. So meldet etwa „Sitzung anlegen“ mit den Standard-TOPs erst die
Sitzung, dann die Punkte, ohne Doppel. Die laufende Erfassung endet noch in ihrer Transaktion: Rückrufe nach dem
Commit (``transaction.on_commit``) öffnen eine eigene, statt sich der schon geschriebenen anzuschließen.

**Öffentlich** ist nur, was die Session-Schnittstelle des Mandanten ausliefert: Ist sie nicht freigeschaltet
(``SessionTenant.oparl_public_since``, Issue #319) oder der Mandant deaktiviert, gilt alles als nichtöffentlich.

**Schalter** ``SESSION_EVENTS`` (Installation) und ``SessionTenant.hub_events`` (Mandant; leer: wie die
Installation):

- ``aus`` (Standard): nichts, keine zusätzliche Abfrage, keine zusätzliche Transaktion.
- ``schatten``: Ereignisse werden geschrieben und erreichen wie im aktiven Betrieb den Änderungsfeed und alle
  Abonnenten. Anders ist nur der Fehlerfall: Scheitert das Bilden oder Schreiben, bleibt die Änderung bestehen
  (eigener Sicherungspunkt), der Fehler steht im Protokoll (nur Fehlerklasse und Aufrufstellen, keine Inhalte).
  Für den Parallelbetrieb neben den bisherigen Wegen.
- ``aktiv``: Änderung und Ereignisse sind atomar; scheitert ein Ereignis, bleibt auch die Änderung aus.

Ereignisse brauchen den Sequenzierer (Worker); ``EVENTS_WORKER_REQUIRED`` verlangt ihn, sobald die Installation
nicht ``aus`` ist. Wer nur einzelne Mandanten einschaltet, setzt ``EVENTS_WORKER_REQUIRED=true``.

**Ausdrücklich gemeldete Vorgänge** (nach den Zustandsänderungen): Ladung (``invited``), Vorschläge eines angebundenen
Protokolldienstes (``proposal``, ``ris.protocol.draft_*``) und der Ablauf einer öffentlichen Sitzung im Cockpit für
externe Sitzungsdienste (``course``, ``ris.broadcast.*`` aus ``hub.live``, nur bei freigeschalteter Schnittstelle).
"""

from __future__ import annotations

import logging
import traceback
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Final

from django.conf import settings
from django.db import transaction
from django.db.models import F, Max, Q
from django.utils import timezone

from apps.session import oparl_publication
from apps.session.models import (
    SessionAgendaItem,
    SessionConsultation,
    SessionFile,
    SessionLegislativeTerm,
    SessionMeeting,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPaper,
    SessionPerson,
    SessionProtocol,
    SessionTenant,
)
from hub.live import ereignisse as live
from hub.ris.mapping.session import SessionUris, public_modified
from hub.ris.retraction import Draft
from hub.ris.session_events import (
    AgendaItemState,
    ConsultationState,
    FileState,
    MeetingState,
    PaperState,
    ProtocolState,
    RecordState,
    SessionEvents,
    agenda_item_state,
    body_state,
    consultation_state,
    file_state,
    legislative_term_state,
    meeting_state,
    membership_state,
    organization_state,
    paper_state,
    person_state,
    protocol_state,
)

logger = logging.getLogger(__name__)

#: Objekte der Schnittstelle mit ``public_modified_at`` und ``nonpublic_updated_at`` je Art ihrer Adresse
STAMPED: Final[dict[str, type[Any]]] = {
    "body": SessionTenant,
    "legislativeterm": SessionLegislativeTerm,
    "organization": SessionOrganization,
    "person": SessionPerson,
    "membership": SessionOrganizationMembership,
    "meeting": SessionMeeting,
    "agendaitem": SessionAgendaItem,
    "paper": SessionPaper,
    "consultation": SessionConsultation,
    "file": SessionFile,
}

AUS: Final = "aus"
SCHATTEN: Final = "schatten"
AKTIV: Final = "aktiv"
MODES: Final = (AUS, SCHATTEN, AKTIV)


def installation_mode() -> str:
    """Schalter der Installation (``SESSION_EVENTS``); Unbekanntes gilt als ``aus``."""
    value = str(getattr(settings, "SESSION_EVENTS", AUS) or AUS).strip().lower()
    return value if value in MODES else AUS


def mode(tenant: Any) -> str:
    """Wirksamer Schalter eines Mandanten: eigener Wert, sonst der der Installation."""
    own = str(getattr(tenant, "hub_events", "") or "").strip().lower()
    return own if own in MODES else installation_mode()


def enabled(tenant: Any) -> bool:
    return mode(tenant) != AUS


def events_for(tenant: Any) -> SessionEvents:
    """Ereignisse des Mandanten mit den Adressen seiner OParl-Schnittstelle (Basis der kanonischen Kennungen)."""
    from apps.session.services.insight_service import oparl_id_base, oparl_system_url

    return SessionEvents(tenant_id=tenant.pk, uris=SessionUris(oparl_system_url(tenant), lambda: oparl_id_base(tenant)))


def interface_open(tenant: Any) -> bool:
    """
    Liefert die Session-Schnittstelle des Mandanten aus? Nur dann ist etwas öffentlich.

    Vor der Freischaltung (Issue #319: Einführung, Testdaten, Schulung, Umstieg) und bei deaktiviertem Mandanten
    antwortet jeder Endpunkt mit 404 (``apps.session.api.oparl``); Ereignisse sind dann nur ``nichtoeffentlich``.
    """
    return bool(getattr(tenant, "is_active", True) and getattr(tenant, "oparl_public_since", None) is not None)


# =============================================================================
# Zustände aus der Datenbank
# =============================================================================


class Reader:
    """
    Liest Zustände von Objekten eines Mandanten – nur seine, auch wenn eine Kennung woanders hinzeigt – mit der
    Veröffentlichungsregel seiner Schnittstelle.
    """

    #: Stammdaten (``hub.ris.session_events.RECORD_KINDS`` ohne die Körperschaft), in der Reihenfolge der Meldung
    RECORDS: Final = ("legislativeterm", "organization", "person", "membership")
    #: Sammlungen, die über einen Bereich beobachtet werden (alle Objekte, die ihn erfüllen, auch neue)
    KINDS: Final = (*RECORDS, "item", "consultation", "file")

    def __init__(self, tenant: Any) -> None:
        self.tenant_id = tenant.pk
        self.open = interface_open(tenant)
        #: Je gelesenem Objekt (Art der Adresse, Kennung): ``updated_at`` und ``modified`` beim ersten Lesen (vor der
        #: Änderung) und ``updated_at`` beim letzten (danach), für ``Tracker._stamp``
        self.first: dict[tuple[str, uuid.UUID], tuple[Any, Any]] = {}
        self.last: dict[tuple[str, uuid.UUID], Any] = {}

    def _note(self, kind: str, obj: Any) -> None:
        key = (kind, obj.pk)
        self.first.setdefault(key, (obj.updated_at, public_modified(obj)))
        self.last[key] = obj.updated_at

    def _seen(self, kind: str, objects: Iterable[Any]) -> Iterator[Any]:
        """Die Objekte durchreichen und ihre Zeitstempel festhalten (``first``, ``last``)."""
        for obj in objects:
            self._note(kind, obj)
            yield obj

    def is_published(self, obj: Any) -> bool:
        """Liefert die Schnittstelle das Objekt aus (``oparl_publication``, nur bei freigeschalteter Schnittstelle)?"""
        return self.open and oparl_publication._is_published(obj)

    def implementation_public(self, item: Any) -> bool:
        """
        Ist der Umsetzungsstand des Beschlusses öffentlich? Dieselbe Regel wie die Beschlussseiten im Bürgerportal
        (``decision_tracking``): Opt-in der Verwaltung am Mandanten und am Beschluss, angenommen, nicht abgesetzt,
        öffentlicher TOP einer öffentlichen Sitzung, aktiv veröffentlicht.
        """
        from insight_core.services import decision_tracking

        return self.open and decision_tracking.is_publicly_visible(item)

    def meetings(self, ids: set[uuid.UUID]) -> dict[uuid.UUID, MeetingState]:
        if not ids:
            return {}
        meetings = SessionMeeting.objects.filter(tenant_id=self.tenant_id, pk__in=ids).prefetch_related(
            "joint_organizations"
        )
        return {
            meeting.pk: meeting_state(meeting, is_published=self.is_published)
            for meeting in self._seen("meeting", meetings)
        }

    def protocols(self, meeting_ids: set[uuid.UUID]) -> dict[uuid.UUID, tuple[ProtocolState, bool]]:
        """Niederschriften der Sitzungen (Schlüssel: Sitzung) und ob die Sitzung öffentlich ist."""
        if not meeting_ids:
            return {}
        protocols = (
            SessionProtocol.objects.filter(meeting__tenant_id=self.tenant_id, meeting_id__in=meeting_ids)
            .select_related("meeting", "public_file")
            .annotate(last_correction_at=Max("corrections__applied_at", filter=Q(corrections__status="applied")))
        )
        found = {}
        for p in protocols:
            if p.public_file_id and p.public_file is not None:
                # Die öffentliche Fassung ist eine Datei der Sitzung (eigene Meldung)
                self._note("file", p.public_file)
            found[p.meeting_id] = (protocol_state(p, interface_open=self.open), self.open and bool(p.meeting.is_public))
        return found

    def papers(self, ids: set[uuid.UUID]) -> dict[uuid.UUID, PaperState]:
        if not ids:
            return {}
        papers = SessionPaper.objects.filter(tenant_id=self.tenant_id, pk__in=ids)
        return {paper.pk: paper_state(paper, is_published=self.is_published) for paper in self._seen("paper", papers)}

    def body(self) -> RecordState | None:
        """
        Körperschaft der Schnittstelle (der Mandant, frisch aus der Datenbank): öffentlich, solange die Schnittstelle
        nach dem gespeicherten Stand ausliefert.
        """
        tenant = SessionTenant.objects.filter(pk=self.tenant_id).first()
        if tenant is None:
            return None
        self._note("body", tenant)
        return body_state(tenant, published=interface_open(tenant))

    def load(self, kind: str, scope: Q) -> dict[uuid.UUID, Any]:
        """Zustände der Sammlung ``kind`` (``KINDS``) im Bereich ``scope``."""
        if kind == "item":
            return self._items(scope)
        if kind == "consultation":
            return self._consultations(scope)
        if kind == "file":
            return self._files(scope)
        if kind in self.RECORDS:
            return self._records(kind, scope)
        raise ValueError("Unbekannte Sammlung.")

    def _records(self, kind: str, scope: Q) -> dict[uuid.UUID, RecordState]:
        """Stammdaten des Mandanten; die Schnittstelle liefert sie alle aus, sobald sie freigeschaltet ist."""
        if kind == "legislativeterm":
            terms = SessionLegislativeTerm.objects.filter(tenant_id=self.tenant_id).filter(scope)
            return {term.pk: legislative_term_state(term, published=self.open) for term in self._seen(kind, terms)}
        if kind == "organization":
            orgs = SessionOrganization.objects.filter(tenant_id=self.tenant_id).filter(scope)
            return {org.pk: organization_state(org, published=self.open) for org in self._seen(kind, orgs)}
        if kind == "person":
            persons = SessionPerson.objects.filter(tenant_id=self.tenant_id).filter(scope)
            return {person.pk: person_state(person, published=self.open) for person in self._seen(kind, persons)}
        memberships = SessionOrganizationMembership.objects.filter(organization__tenant_id=self.tenant_id).filter(scope)
        return {m.pk: membership_state(m, published=self.open) for m in self._seen(kind, memberships)}

    def _items(self, scope: Q) -> dict[uuid.UUID, AgendaItemState]:
        items = (
            SessionAgendaItem.objects.filter(meeting__tenant_id=self.tenant_id)
            .filter(scope)
            .select_related("meeting__tenant", "paper", "consultation")
            # Einzelstimmen für die Erweiterungen des Zustands (``mandari:rollCall``), in einer Abfrage
            .prefetch_related("votes")
        )
        return {
            item.pk: agenda_item_state(
                item, is_published=self.is_published, implementation_public=self.implementation_public
            )
            for item in self._seen("agendaitem", items)
        }

    def _consultations(self, scope: Q) -> dict[uuid.UUID, ConsultationState]:
        consultations = (
            SessionConsultation.objects.filter(paper__tenant_id=self.tenant_id)
            .filter(scope)
            .select_related("paper", "meeting", "agenda_item__meeting")
        )
        return {
            c.pk: consultation_state(c, is_published=self.is_published)
            for c in self._seen("consultation", consultations)
        }

    def _files(self, scope: Q) -> dict[uuid.UUID, FileState]:
        """Anlagen an Vorlagen, Sitzungen und TOPs; ohne die öffentliche Fassung der Niederschrift (eigene Meldung)."""
        files = (
            SessionFile.objects.filter(tenant_id=self.tenant_id)
            .filter(scope)
            .filter(Q(paper__isnull=False) | Q(meeting__isnull=False) | Q(agenda_item__isnull=False))
            .exclude(public_protocol__isnull=False)
            .select_related("paper", "meeting", "agenda_item__meeting")
            # Der Zustand braucht den erkannten Text nicht
            .defer("text_content")
        )
        return {f.pk: file_state(f, is_published=self.is_published) for f in self._seen("file", files)}


# =============================================================================
# Erfassung einer Änderung
# =============================================================================


class Tracker:
    """Betroffene Objekte einer Änderung mit ihrem Zustand davor; schreibt am Ende die Ereignisse."""

    def __init__(self, tenant: Any, *, strict: bool) -> None:
        self.tenant = tenant
        self.tenant_id = tenant.pk
        self.strict = strict
        self.events = events_for(tenant)
        self.reader = Reader(tenant)
        #: Geschrieben (bzw. abgeschlossen): Eine spätere Erfassung schließt sich nicht mehr an
        self.closed = False
        self._meetings: dict[uuid.UUID, MeetingState | None] = {}
        self._papers: dict[uuid.UUID, PaperState | None] = {}
        #: Niederschriften je Sitzung (Zustand davor; ``None``: es gab noch keine)
        self._protocols: dict[uuid.UUID, ProtocolState | None] = {}
        #: je Sammlung: beobachteter Bereich und Zustände davor
        self._scopes: dict[str, Q] = {}
        self._before: dict[str, dict[uuid.UUID, Any]] = {kind: {} for kind in Reader.KINDS}
        self._watched: set[tuple[str, Any]] = set()
        #: Körperschaft: beobachtet und Zustand davor
        self._body_watched = False
        self._body: RecordState | None = None
        self._explicit: list[Draft] = []
        #: Ablauf von Sitzungen aus dem Cockpit (``ris.broadcast.*``, Eigentümer ``hub.live``): Typ, Übertragung, Nutzlast
        self._course: list[tuple[str, uuid.UUID, dict[str, Any]]] = []
        self._broken = False

    @property
    def active(self) -> bool:
        return not self._broken

    def _guard(self, step: str, work: Callable[[], None]) -> None:
        """Im Schattenbetrieb Fehler abfangen (eigener Sicherungspunkt), sonst durchreichen."""
        if self._broken:
            return
        if self.strict:
            work()
            return
        try:
            with transaction.atomic():
                work()
        except Exception as exc:  # noqa: BLE001 – Schattenbetrieb: die Änderung geht vor
            self._broken = True
            # Fehlerklasse und Aufrufstellen (Datei, Zeile, Funktion), nie die Meldung oder Quelltext: Datenbankfehler
            # nennen in der Meldung Werte der Zeile
            stelle = " < ".join(
                f"{frame.filename.replace(chr(92), '/').rsplit('/', 1)[-1]}:{frame.lineno} {frame.name}"
                for frame in reversed(traceback.extract_tb(exc.__traceback__)[-3:])
            )
            logger.warning(
                "Session-Ereignisse im Schattenbetrieb übersprungen (%s, %s) bei %s", step, type(exc).__name__, stelle
            )

    def _scope(self, kind: str, scope: Q, *, read: bool = True) -> None:
        """
        Alle Objekte der Sammlung ``kind`` im Bereich ``scope`` beobachten (Zustand jetzt, vor der Änderung).

        ``read=False``: Die Objekte sind gerade erst angelegt; vorher gab es sie nicht.
        """
        if read:
            for key, state in self.reader.load(kind, scope).items():
                self._before[kind].setdefault(key, state)
        self._scopes[kind] = self._scopes[kind] | scope if kind in self._scopes else scope

    def _once(self, label: str, key: Any, step: str, work: Callable[[], None]) -> None:
        if key is None or (label, key) in self._watched:
            return
        self._watched.add((label, key))
        self._guard(step, work)

    def meeting(self, meeting: Any, *, created: bool = False) -> None:
        """
        Sitzung beobachten – vor der Änderung; ``created``: gerade erst angelegt (vorher gab es sie nicht).

        Mit ihr die Anlagen der Sitzung und die Beratungen, die in ihr stattfinden (ihre Öffentlichkeit folgt der
        Sitzung).
        """
        key = meeting.pk

        def read() -> None:
            self._meetings[key] = None if created else self.reader.meetings({key}).get(key)
            self._scope("file", Q(meeting_id=key))
            self._scope("consultation", Q(meeting_id=key))

        self._once("meeting", key, "Sitzung", read)

    def agenda(self, meeting: Any) -> None:
        """Tagesordnung einer Sitzung beobachten (alle Punkte, auch neue und gelöschte, mit Anlagen und Beratungen)."""
        key = meeting.pk

        def read() -> None:
            self._scope("item", Q(meeting_id=key))
            self._scope("file", Q(agenda_item__meeting_id=key))
            self._scope("consultation", Q(agenda_item__meeting_id=key))

        self._once("agenda", key, "Tagesordnung", read)

    def paper(self, paper: Any, *, created: bool = False) -> None:
        """
        Vorlage beobachten – vor der Änderung – samt Beratungsfolge, Anlagen und den TOPs, auf denen sie steht.

        Ohne ``created`` gilt eine Vorlage, die es noch nicht gibt, ebenfalls als neu.
        """
        key = paper.pk

        def read() -> None:
            self._papers[key] = None if created else self.reader.papers({key}).get(key)
            self._scope("consultation", Q(paper_id=key))
            self._scope("file", Q(paper_id=key))
            self._scope("item", Q(paper_id=key))

        self._once("paper", key, "Vorlage", read)

    def protocol(self, meeting: Any) -> None:
        """
        Niederschrift einer Sitzung beobachten – Entwurf, Prüfung, Genehmigung, öffentliche Fassung und ihre
        Rücknahme – samt Tagesordnung (Berichtigungen ändern Ergebnisse und Texte der TOPs).
        """
        key = meeting.pk

        def read() -> None:
            found = self.reader.protocols({key}).get(key)
            self._protocols[key] = found[0] if found is not None else None

        self._once("protocol", key, "Niederschrift", read)
        self.agenda(meeting)

    def file(self, file_obj: Any) -> None:
        """Eine Anlage beobachten (vor dem Hochladen, Ersetzen, Umbenennen oder Löschen)."""
        key = file_obj.pk
        self._once("file", key, "Anlage", lambda: self._scope("file", Q(pk=key)))

    # -- Stammdaten (Issue #860) -------------------------------------------------------------------

    def _record(self, kind: str, obj: Any, created: bool, step: str) -> None:
        key = obj.pk
        self._once(kind, key, step, lambda: self._scope(kind, Q(pk=key), read=not created))

    def body(self) -> None:
        """Körperschaft der Schnittstelle beobachten (Stammdaten des Mandanten, Lizenz der offenen Daten)."""

        def read() -> None:
            self._body_watched = True
            self._body = self.reader.body()

        self._once("body", self.tenant_id, "Körperschaft", read)

    def legislative_term(self, term: Any, *, created: bool = False) -> None:
        """Wahlperiode beobachten – vor der Änderung; ``created``: gerade erst angelegt."""
        self._record("legislativeterm", term, created, "Wahlperiode")

    def organization(self, org: Any, *, created: bool = False) -> None:
        """Gremium beobachten – vor der Änderung; ``created``: gerade erst angelegt."""
        self._record("organization", org, created, "Gremium")

    def person(self, person: Any, *, created: bool = False) -> None:
        """Person beobachten – vor der Änderung; ``created``: gerade erst angelegt."""
        self._record("person", person, created, "Person")

    def membership(self, membership: Any, *, created: bool = False) -> None:
        """Mitgliedschaft beobachten – vor der Änderung; ``created``: gerade erst angelegt."""
        self._record("membership", membership, created, "Mitgliedschaft")

    def memberships(self, organization: Any) -> None:
        """Alle Mitgliedschaften eines Gremiums beobachten (auch neue), etwa beim Nachrücken."""
        key = organization.pk
        self._once("memberships", key, "Besetzung", lambda: self._scope("membership", Q(organization_id=key)))

    def implementation_items(self) -> None:
        """
        Alle TOPs beobachten, deren Umsetzungsstand öffentlich sein kann: vor dem Ein- oder Ausschalten der
        Veröffentlichung am Mandanten (``implementation_publish``), die für alle diese TOPs zugleich gilt (Issue #1229).
        """
        self._once(
            "implementation",
            self.tenant_id,
            "Umsetzungsstand",
            lambda: self._scope("item", Q(implementation_public=True)),
        )

    def master_data(self) -> None:
        """
        Alle Stammdaten des Mandanten beobachten: Wahlperioden, Gremien, Personen und Mitgliedschaften, auch neue
        (Import, Periodenwechsel).
        """

        def read() -> None:
            # Nicht ``Q()``: Ein leerer Bereich fiele beim Verknüpfen mit ``|`` weg, und neue Objekte fehlten danach
            for kind in Reader.RECORDS:
                self._scope(kind, Q(pk__isnull=False))

        self._once("master_data", self.tenant_id, "Stammdaten", read)

    def invited(self, meeting: Any, dispatch: Any) -> None:
        """Versandvorgang einer Ladung melden (nach den Zustandsänderungen)."""

        def build() -> None:
            self._explicit.append(self.events.invited_draft(meeting.pk, dispatch.pk, dispatch.dispatch_type))

        self._guard("Ladung", build)

    def proposal(self, event_type: str, proposal: Any) -> None:
        """
        Vorschlag des Protokolldienstes übergeben, übernommen oder verworfen (``ris.protocol.draft_*``, Issue #1592).

        ``intern`` für öffentliche TOPs öffentlicher Sitzungen, sonst ``nichtoeffentlich``; nur Kennungen.
        """

        def build() -> None:
            item, meeting = proposal.agenda_item, proposal.meeting
            self._explicit.append(
                self.events.proposal_draft(
                    event_type,
                    proposal_id=proposal.pk,
                    meeting_id=meeting.pk,
                    item_id=item.pk,
                    source_document=proposal.source_document,
                    revision=proposal.revision,
                    public=bool(item.is_public and meeting.is_public),
                )
            )

        self._guard("Vorschlag", build)

    def course(self, event_type: str, meeting: Any, *, item: Any = None, section: Any = None, **codes: str) -> None:
        """
        Ablauf einer öffentlichen Sitzung im Cockpit (``ris.broadcast.*``, Issue #1592): TOP aufgerufen, Pause,
        Ende der Pause. Nur öffentlich, also nur bei öffentlicher Sitzung und freigeschalteter Schnittstelle; sonst
        nichts. ``item`` nur für einen öffentlichen TOP, ``section`` ist die Kennung des Aufrufs, ``codes`` Nummer,
        Herkunft oder Grund.
        """

        def build() -> None:
            if not (interface_open(self.tenant) and meeting.is_public):
                return
            broadcast = self.events.broadcast_id(meeting.pk)
            payload: dict[str, Any] = {
                "broadcast": str(broadcast),
                "meeting": str(self.events.ref("meeting", meeting.pk)),
            }
            if section is not None:
                payload["section"] = str(section)
            if item is not None:
                payload["agenda_item"] = str(self.events.ref("agendaitem", item.pk))
            payload.update(codes)
            self._course.append((event_type, broadcast, payload))

        self._guard("Ablauf", build)

    def _after(self, kind: str) -> dict[uuid.UUID, Any]:
        """Zustand danach: alles im beobachteten Bereich und alles, was vorher darin lag (gelöscht, verschoben)."""
        if kind not in self._scopes:
            return {}
        return self.reader.load(kind, self._scopes[kind] | Q(pk__in=list(self._before[kind])))

    def flush(self) -> int:
        """
        Zustand danach lesen, Ereignisse bilden und schreiben (in der laufenden Transaktion); danach ``modified`` der
        Schnittstelle festhalten (``_stamp``).
        """
        written = 0

        def write() -> None:
            nonlocal written
            events = self.events
            drafts: list[Draft] = []
            if self._body_watched:
                drafts.extend(events.record_drafts(self._body, self.reader.body()))
            for kind in Reader.RECORDS:
                drafts.extend(events.records_drafts(self._before[kind], self._after(kind)))
            after_meetings = self.reader.meetings(set(self._meetings))
            for key, before in self._meetings.items():
                drafts.extend(events.meeting_drafts(before, after_meetings.get(key)))
            drafts.extend(events.papers_drafts(self._papers, self.reader.papers(set(self._papers))))
            drafts.extend(events.agenda_drafts(self._before["item"], self._after("item")))
            drafts.extend(events.consultation_drafts(self._before["consultation"], self._after("consultation")))
            drafts.extend(events.file_drafts(self._before["file"], self._after("file")))
            after_protocols = self.reader.protocols(set(self._protocols))
            for key, before_protocol in self._protocols.items():
                found = after_protocols.get(key)
                after_protocol, full = found if found is not None else (None, False)
                drafts.extend(events.protocol_drafts(before_protocol, after_protocol, meeting_full=full))
            drafts.extend(self._explicit)
            written = events.publish(drafts)
            self._stamp(drafts)
            for event_type, broadcast, payload in self._course:
                live.sitzung_melden(
                    event_type,
                    tenant_id=self.tenant_id,
                    body_id=events.body_id,
                    broadcast_id=broadcast,
                    payload=payload,
                )
                written += 1

        self._guard("Schreiben", write)
        return written

    def _stamp(self, drafts: list[Draft]) -> None:
        """
        ``modified`` der Schnittstelle zu dieser Änderung festhalten (Issue #1229, ``mapping.session.public_modified``),
        in derselben Transaktion:

        - Objekte, die der Änderungsfeed zu den Ereignissen nennt (``SessionEvents.announced``): ``modified`` ist jetzt
          (``updated_at``, eine frühere Markierung entfällt).
        - Objekte, die sich geändert haben (``updated_at`` vor und nach der Änderung verschieden), ohne dass der Feed
          sie nennt: Die Änderung ist nicht öffentlich. ``public_modified_at`` hält das ``modified`` davor fest,
          ``nonpublic_updated_at`` das jetzige ``updated_at``; solange sich nichts weiter ändert, bleibt ``modified``.

        Änderungen ohne Erfassung (Verwaltung, Wartung) verschieben ``updated_at`` und zeigen sich wie bisher.
        """
        announced = self.events.announced(drafts)
        now = timezone.now()
        shown: dict[str, list[uuid.UUID]] = {}
        for (kind, key), (updated_before, modified_before) in self.reader.first.items():
            ref = self.events.body_id if kind == "body" else self.events.ref(kind, key)
            if ref in announced:
                shown.setdefault(kind, []).append(key)
            elif self.reader.last.get((kind, key), updated_before) != updated_before:
                STAMPED[kind].objects.filter(pk=key).update(
                    public_modified_at=modified_before, nonpublic_updated_at=F("updated_at")
                )
        for kind, keys in shown.items():
            STAMPED[kind].objects.filter(pk__in=keys).update(updated_at=now, nonpublic_updated_at=None)


#: Laufende Erfassung (je Thread bzw. Kontext): Innere ``track`` schließen sich ihr an
_current: ContextVar[Tracker | None] = ContextVar("session_hub_events", default=None)


class _Off:
    """Ausgeschaltet: nimmt alles an und tut nichts."""

    active = False

    def meeting(self, meeting: Any, *, created: bool = False) -> None:
        return None

    def agenda(self, meeting: Any) -> None:
        return None

    def paper(self, paper: Any, *, created: bool = False) -> None:
        return None

    def file(self, file_obj: Any) -> None:
        return None

    def protocol(self, meeting: Any) -> None:
        return None

    def invited(self, meeting: Any, dispatch: Any) -> None:
        return None

    def proposal(self, event_type: str, proposal: Any) -> None:
        return None

    def course(self, event_type: str, meeting: Any, *, item: Any = None, section: Any = None, **codes: str) -> None:
        return None

    def body(self) -> None:
        return None

    def legislative_term(self, term: Any, *, created: bool = False) -> None:
        return None

    def organization(self, org: Any, *, created: bool = False) -> None:
        return None

    def person(self, person: Any, *, created: bool = False) -> None:
        return None

    def membership(self, membership: Any, *, created: bool = False) -> None:
        return None

    def memberships(self, organization: Any) -> None:
        return None

    def implementation_items(self) -> None:
        return None

    def master_data(self) -> None:
        return None


_OFF: Final = _Off()


@contextmanager
def track(tenant: Any) -> Iterator[Tracker | _Off]:
    """
    Änderung an Objekten des Mandanten erfassen und am Ende als Ereignisse melden.

    Ausgeschaltet ein Durchreichen ohne Transaktion; eingeschaltet umschließt der Block eine Transaktion, in der
    am Ende die Ereignisse geschrieben werden.

    Die Erfassung endet, bevor ihre Transaktion endet: Ist diese die äußerste, laufen beim Verlassen die Rückrufe
    nach dem Commit (``transaction.on_commit``). Eine Erfassung darin ist eine neue – sie schlösse sich sonst
    einer an, die schon geschrieben hat, und ihre Änderungen blieben ungemeldet.
    """
    outer = _current.get()
    if outer is not None and not outer.closed and outer.tenant_id == tenant.pk:
        yield outer
        return
    current = mode(tenant)
    if current == AUS:
        yield _OFF
        return
    tracker = Tracker(tenant, strict=current == AKTIV)
    with transaction.atomic():
        token = _current.set(tracker)
        try:
            yield tracker
            tracker.flush()
        finally:
            tracker.closed = True
            _current.reset(token)
