# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Lese-Fassade des RIS-Bestands (``docs/adr/20260929-kanonisches-modell.md``, Issue #522).

Fachmodule (Work, Session, Bürgerportal) lesen RIS-Daten über diese fachlichen Abfragen statt direkt
über ``OParl*.objects``. So hängen sie nicht am Tabellenschema von ``insight_core``, und Regeln wie
„zurückgenommene Beratungen zählen nicht“ stehen an einer Stelle.

- Abfragen über „die Kommunen“ nehmen ``bodies`` entgegen: ein QuerySet oder eine Liste von
  ``OParlBody`` (bzw. deren Kennungen), in der Regel ``organization.get_all_bodies()``.
- Einzelabfragen (``meeting``, ``paper`` …) nehmen die Kennung, wie sie aus einer URL oder einem
  Formular kommt; eine ungültige Kennung ergibt ``None`` bzw. ``False`` statt eines Fehlers.
- Rückgaben sind vorerst QuerySets der Bestandsmodelle, damit Aufrufer weiter vorladen
  (``prefetch_related``), begrenzen und zählen können. Filter auf Tabellenfelder gehören in neue
  Funktionen hier, nicht in den Aufrufer (für Work geprüft in ``apps/work/tests/test_ris_nur_ueber_fassade.py``).
- Die Seiten der Recherche in Work haben ihre Abfragen in ``hub/ris/recherche.py``, einem Teil dieser Fassade.

Die Fassade liest nur. Geschrieben wird der RIS-Bestand vom Ingestor und von der Abbildung für
Session-Mandanten. ``scripts/check_ris_access_ratchet.py`` zählt Direktzugriffe außerhalb von ``hub``
und ``insight_core`` und im Code des Bürgerportals, der noch in ``insight_core`` liegt (Issue #1593); die
Zahlen dürfen nur sinken.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Final, cast

from django.db.models import Count, Exists, F, OuterRef, Prefetch, Q, QuerySet, Subquery, prefetch_related_objects
from django.db.models.functions import Coalesce, ExtractYear, Length, Substr
from django.utils import timezone
from mandari_dokumente import MAX_TEXT_CHARS
from mandari_oparl.extensions import IMPLEMENTATION_LABELS

from hub.ris import dokumentreihenfolge, vorlagennummer
from hub.ris.canonical import implementation_extension, roll_call_extension, vote_extension
from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlBodyQuerySet,
    OParlConsultation,
    OParlFile,
    OParlLegislativeTerm,
    OParlLocation,
    OParlMeeting,
    OParlMembership,
    OParlOrganization,
    OParlPaper,
    OParlPerson,
    OParlSource,
    VorgangUrheber,
    withdrawn_q,
)

#: Kommunen, auf die sich eine Abfrage beschränkt.
Bodies = QuerySet[OParlBody] | Iterable[OParlBody | uuid.UUID]
#: Gremien als Objekte oder Kennungen.
Organizations = Iterable[OParlOrganization | uuid.UUID]


def _uuid(value: object) -> uuid.UUID | None:
    """Kennung aus URL oder Formular; ``None``, wenn es keine gültige UUID ist."""
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def _uuids(values: Iterable[object]) -> list[uuid.UUID]:
    """Gültige Kennungen aus ``values``, ungültige fallen weg."""
    return [pk for pk in (_uuid(value) for value in values) if pk is not None]


# =============================================================================
# Quellen
# =============================================================================


def anzahl_aktiver_quellen() -> int:
    """Zahl der aktiven Quellen, die der Ingestor abruft (``manage.py doctor``, Prüfung „Ingestor“)."""
    return OParlSource.objects.filter(is_active=True).count()


def active_source(source_id: object) -> OParlSource | None:
    """Aktive RIS-Quelle (Sync-Auslöser im Admin, Issue #1026); sonst ``None``."""
    pk = _uuid(source_id)
    return OParlSource.objects.filter(pk=pk, is_active=True).first() if pk else None


# =============================================================================
# Beratungen: Bezüge nur innerhalb einer Quelle
# =============================================================================
#
# Eine Beratung nennt ihre Sitzung und ihren Tagesordnungspunkt nur als Kennung der Quelle (Text), nicht als
# Fremdschlüssel. Ein solcher Bezug gilt nur, wenn Sitzung bzw. Punkt zur selben Quelle gehören wie die Kommune der
# Beratung (``body__source_id``); Beratungen ohne Kommune (Altbestand) schränkt das nicht ein. Jede Abfrage, die
# Beratungen über diese Kennungen mit Sitzungen oder Punkten verbindet, nimmt eine der Bedingungen hier.


def meeting_in_consultation_source() -> Q:
    """
    Bedingung auf ``OParlMeeting`` in einer Unterabfrage je Beratung (``OuterRef`` auf ``OParlConsultation``): Die
    Sitzung gehört zur Quelle der Kommune der Beratung; bei einer Beratung ohne Kommune gilt jede Sitzung.
    """
    return Q(body__source_id=Coalesce(OuterRef("body__source_id"), F("body__source_id")))


def agenda_item_in_consultation_source() -> Q:
    """Wie ``meeting_in_consultation_source`` für ``OParlAgendaItem`` (Quelle über die Sitzung des Punkts)."""
    return Q(meeting__body__source_id=Coalesce(OuterRef("body__source_id"), F("meeting__body__source_id")))


def consultation_meeting_in_source() -> Exists:
    """
    Bedingung auf ``OParlConsultation``: Die Sitzung aus ``meeting_external_id`` steht im Bestand und gehört zur
    Quelle der Beratung (``meeting_in_consultation_source``). Eine Abfrage, je Beratung ein Indexzugriff.
    """
    return Exists(
        OParlMeeting.objects.filter(meeting_in_consultation_source(), external_id=OuterRef("meeting_external_id"))
    )


def consultation_agenda_item_in_source() -> Exists:
    """Wie ``consultation_meeting_in_source`` für den Tagesordnungspunkt aus ``agenda_item_external_id``."""
    return Exists(
        OParlAgendaItem.objects.filter(
            agenda_item_in_consultation_source(), external_id=OuterRef("agenda_item_external_id")
        )
    )


def agenda_item_consultation_reference(agenda_item: OParlAgendaItem) -> str | None:
    """Beratung, die der Tagesordnungspunkt selbst nennt (``AgendaItem.consultation``: Adresse oder Objekt mit ``id``)."""
    raw = agenda_item.raw_json if isinstance(agenda_item.raw_json, dict) else {}
    value = raw.get("consultation")
    if isinstance(value, dict):
        value = value.get("id")
    return value if isinstance(value, str) and value else None


def agenda_item_sources(external_ids: Iterable[str]) -> dict[str, Any]:
    """Quelle je Tagesordnungspunkt (Kennung → ``source_id`` der Kommune seiner Sitzung). Eine Abfrage."""
    return dict(
        OParlAgendaItem.objects.filter(external_id__in=list(external_ids)).values_list(
            "external_id", "meeting__body__source_id"
        )
    )


def consultations_named_by_agenda_items(refs: Iterable[str], external_ids: Iterable[str]) -> Q:
    """
    Rückfall (Issue #1523): Beratungen aus ``refs``, die Tagesordnungspunkte selbst nennen, die aber keinen
    Tagesordnungspunkt tragen (SD.NET RIM setzt ``agendaItem`` erst nach dem Abgleich der Beratung, ohne ``modified``
    zu ändern). Nur nicht gelöschte Beratungen mit Vorlage aus der Quelle eines der Punkte ``external_ids``,
    Beratungen ohne Kommune (Altbestand) wie bei ``consultation_agenda_item_in_source``. Die Bindung an die Quelle des
    einzelnen Punkts prüft der Aufrufer (``agenda_item_sources``).
    """
    sources = OParlAgendaItem.objects.filter(external_id__in=list(external_ids)).values("meeting__body__source_id")
    return Q(external_id__in=list(refs), agenda_item_external_id__isnull=True, paper__isnull=False, deleted=False) & (
        Q(body__isnull=True) | Q(body__source_id__in=sources)
    )


def consultation_named_by_agenda_item(agenda_item: OParlAgendaItem) -> OParlConsultation | None:
    """Beratung mit Vorlage, die der Punkt nennt und die selbst keinen Punkt trägt (Rückfall, Issue #1523)."""
    ref = agenda_item_consultation_reference(agenda_item)
    if ref is None or not agenda_item.external_id:
        return None
    return (
        OParlConsultation.objects.filter(consultations_named_by_agenda_items([ref], [agenda_item.external_id]))
        .select_related("paper")
        .first()
    )


def with_reference_checks(consultations: QuerySet[OParlConsultation]) -> QuerySet[OParlConsultation]:
    """
    Beratungen mit ``meeting_in_source`` und ``agenda_item_in_source`` (bool): Sitzung bzw. Tagesordnungspunkt
    gehören zur Quelle der Beratung. Für Aufrufer, die die Bezüge selbst über ihre Kennung nachschlagen: Ist das Feld
    falsch, gilt der Bezug als unbekannt.
    """
    return consultations.annotate(
        meeting_in_source=consultation_meeting_in_source(),
        agenda_item_in_source=consultation_agenda_item_in_source(),
    )


def consultation_references_in_source(consultation_ids: Iterable[object]) -> tuple[set[uuid.UUID], set[uuid.UUID]]:
    """
    Kennungen der Beratungen, deren Sitzung bzw. Tagesordnungspunkt zu ihrer Quelle gehört (``with_reference_checks``),
    für schon geladene Beratungen. Eine Abfrage.
    """
    ids = [pk for pk in (_uuid(value) for value in consultation_ids) if pk is not None]
    sitzungen: set[uuid.UUID] = set()
    punkte: set[uuid.UUID] = set()
    if not ids:
        return sitzungen, punkte
    rows = with_reference_checks(OParlConsultation.objects.filter(pk__in=ids)).values_list(  # type: ignore[misc]
        "pk", "meeting_in_source", "agenda_item_in_source"
    )
    for pk, sitzung, punkt in rows:
        if sitzung:
            sitzungen.add(pk)
        if punkt:
            punkte.add(pk)
    return sitzungen, punkte


# =============================================================================
# Sitzungen
# =============================================================================


def body_ids_by_slug(slugs: Iterable[str]) -> dict[str, str]:
    """Kennungen von Kommunen zu ihren Kurznamen (``muenster`` → UUID als Text); unbekannte fehlen."""
    rows = OParlBody.objects.filter(slug__in=list(slugs)).values_list("slug", "id")
    return {str(slug): str(pk) for slug, pk in rows}


def meetings(bodies: Bodies) -> QuerySet[OParlMeeting]:
    """Sitzungen der Kommunen."""
    return OParlMeeting.objects.filter(body__in=bodies)


def meeting(bodies: Bodies, meeting_id: object) -> OParlMeeting | None:
    """Eine Sitzung der Kommunen; ``None``, wenn es sie dort nicht gibt."""
    pk = _uuid(meeting_id)
    return meetings(bodies).filter(pk=pk).first() if pk else None


def meeting_by_id(meeting_id: object) -> OParlMeeting | None:
    """
    Eine Sitzung über alle Kommunen – für Ausgaben, die nicht auf Kommunen beschränkt sind (der
    OParl-Aggregator). Auch eine in der Quelle gelöschte oder zurückgenommene Sitzung: Der Aufrufer
    entscheidet, was er dafür ausgibt. ``None``, wenn es sie nicht gibt.
    """
    pk = _uuid(meeting_id)
    return OParlMeeting.objects.filter(pk=pk).first() if pk else None


def upcoming_meetings(
    bodies: Bodies, *, since: datetime | None = None, until: datetime | None = None
) -> QuerySet[OParlMeeting]:
    """Nicht abgesagte Sitzungen ab ``since`` (Standard: jetzt), wahlweise bis ``until``, nach Beginn sortiert."""
    since = since or timezone.now()
    found = meetings(bodies).filter(start__gte=since, cancelled=False)
    if until is not None:
        found = found.filter(start__lte=until)
    return found.order_by("start")


def search_meetings(
    bodies: Bodies, text: str = "", *, on: date | None = None, include_withdrawn: bool = True
) -> QuerySet[OParlMeeting]:
    """
    Sitzungen an einem Tag (``on``) oder mit ``text`` im Namen, neueste zuerst. ``include_withdrawn=False`` lässt aus,
    was mandari Session zurückgenommen hat.
    """
    found = meetings(bodies)
    if not include_withdrawn:
        found = found.exclude(withdrawn_q())
    found = found.filter(start__date=on) if on else found.filter(name__icontains=text)
    return found.order_by("-start")


def meetings_of_organizations(
    organizations: Organizations,
    *,
    starts_from: datetime | None = None,
    starts_after: datetime | None = None,
    starts_until: datetime | None = None,
    include_cancelled: bool = True,
) -> QuerySet[OParlMeeting]:
    """
    Sitzungen, an denen mindestens eines der Gremien beteiligt ist, nach Beginn sortiert.

    Der Zeitraum ist wahlweise ab ``starts_from`` (einschließlich) oder nach ``starts_after``
    (ausschließlich) und bis ``starts_until`` (einschließlich); mit einer Grenze fallen Sitzungen
    ohne Beginn heraus. Jede Sitzung erscheint einmal, auch wenn mehrere Gremien sie abhalten.
    """
    found = OParlMeeting.objects.filter(organizations__in=list(organizations))
    if starts_from is not None:
        found = found.filter(start__gte=starts_from)
    if starts_after is not None:
        found = found.filter(start__gt=starts_after)
    if starts_until is not None:
        found = found.filter(start__lte=starts_until)
    if not include_cancelled:
        found = found.filter(cancelled=False)
    return found.distinct().order_by("start")


def meetings_by_external_id(external_ids: Iterable[str]) -> QuerySet[OParlMeeting]:
    """Sitzungen zu OParl-Kennungen (URLs), etwa aus einer Beratung."""
    return OParlMeeting.objects.filter(external_id__in=list(external_ids))


def not_withdrawn_meetings_by_external_id(external_ids: Iterable[str]) -> QuerySet[OParlMeeting]:
    """
    Sitzungen zu OParl-Kennungen, die mandari Session nicht zurückgenommen hat (in der Quelle gelöschte zählen mit);
    leere Kennungen entfallen. Etwa die Sitzungen der Beratungen einer Vorlage für ihre Zusammenfassung.
    """
    return OParlMeeting.objects.filter(external_id__in=[kennung for kennung in external_ids if kennung]).exclude(
        withdrawn_q()
    )


def meetings_by_external_id_suffix(suffix: str) -> QuerySet[OParlMeeting]:
    """
    Sitzungen, deren OParl-Kennung auf ``suffix`` endet: der Spiegel eines Session-Mandanten, dessen Kennungen mit
    der Adresse der Installation beginnen (``…/session/<slug>/api/oparl/meeting/<id>/``).
    """
    return OParlMeeting.objects.filter(external_id__endswith=suffix)


# =============================================================================
# Tagesordnungspunkte
# =============================================================================


def agenda_items(meeting: OParlMeeting) -> QuerySet[OParlAgendaItem]:
    """Tagesordnungspunkte einer Sitzung in ihrer Reihenfolge."""
    return OParlAgendaItem.objects.filter(meeting=meeting).order_by("order", "number")


def agenda_number_key(number: str | None) -> list[tuple[int, int | str]]:
    """Natürliche Sortierung von TOP-Nummern: 1, 2, 10 statt 1, 10, 2; Punkte ohne Nummer stehen hinten (wie „999“)."""
    return [(0, int(p)) if p.isdecimal() else (1, p.lower()) for p in re.split(r"(\d+)", number or "999") if p]


def visible_agenda_items(meeting: OParlMeeting) -> list[OParlAgendaItem]:
    """
    Tagesordnung, wie die Sitzungsseiten von Insight und Work sie zeigen (Issue #853): ohne in der Quelle gelöschte und
    von mandari Session zurückgenommene Punkte (etwa nachträglich nichtöffentlich gestellt), natürlich sortiert
    (``agenda_number_key``, bei gleicher Nummer in der Reihenfolge der Quelle). Eine Abfrage.

    Die Vorbereitung in Work zeigt weiter alle Punkte samt Positionen und Notizen der Organisation.
    """
    punkte = list(OParlAgendaItem.objects.filter(meeting=meeting, deleted=False).order_by("order", "number"))
    punkte.sort(key=lambda punkt: agenda_number_key(punkt.number))
    return punkte


def agenda_item_exists(agenda_item_id: object) -> bool:
    """Gibt es diesen Tagesordnungspunkt im RIS-Bestand?"""
    pk = _uuid(agenda_item_id)
    return pk is not None and OParlAgendaItem.objects.filter(pk=pk).exists()


def withdrawn_agenda_item_ids(agenda_item_ids: Iterable[object]) -> set[uuid.UUID]:
    """Welche dieser Tagesordnungspunkte sind zurückgenommen (``withdrawn_q``)? Eine Abfrage, leer ohne Kennungen."""
    ids = [pk for pk in (_uuid(value) for value in agenda_item_ids) if pk is not None]
    if not ids:
        return set()
    return set(OParlAgendaItem.objects.filter(pk__in=ids).filter(withdrawn_q()).values_list("pk", flat=True))


@dataclass(frozen=True)
class Decision:
    """
    Beschlussfassung an einem Tagesordnungspunkt (kanonisches Modell, Issue #525), in der Form der Erweiterungen
    ``mandari:*`` der offenen Schnittstelle: Beschlussnummer, Abstimmung (Art, Ergebnis, Summen, je mit Bezeichnung),
    Einzelstimmen nur bei namentlicher Abstimmung, veröffentlichter Umsetzungsstand. Fehlendes ist ``None``.
    """

    resolution_number: str | None
    vote: dict[str, Any] | None
    roll_call: list[dict[str, Any]] | None
    implementation: dict[str, Any] | None


def decision(agenda_item: OParlAgendaItem) -> Decision:
    """Beschlussfassung eines Tagesordnungspunkts aus dem RIS-Bestand (ohne Abfrage)."""
    return Decision(
        resolution_number=agenda_item.resolution_number or None,
        vote=vote_extension(agenda_item),
        roll_call=roll_call_extension(agenda_item),
        implementation=implementation_extension(agenda_item),
    )


@dataclass(frozen=True)
class ProtocolApproval:
    """Genehmigung der veröffentlichten Niederschrift einer Sitzung (Issue #525)."""

    #: ``follow_up`` (in der Folgesitzung) oder ``direct`` (ohne Genehmigungsschritt veröffentlicht)
    mode: str
    approved_on: date | None
    #: genehmigende Sitzung, sofern sie im Bestand ist
    approved_in: OParlMeeting | None


def protocol_approval(meeting: OParlMeeting) -> ProtocolApproval | None:
    """Genehmigung der Niederschrift; ``None`` ohne Angabe. Höchstens eine Abfrage (genehmigende Sitzung)."""
    if not meeting.protocol_approval_mode:
        return None
    approved_in = None
    if meeting.protocol_approved_in_external_id:
        approved_in = OParlMeeting.objects.filter(
            external_id=meeting.protocol_approved_in_external_id, deleted=False
        ).first()
    return ProtocolApproval(
        mode=meeting.protocol_approval_mode, approved_on=meeting.protocol_approved_on, approved_in=approved_in
    )


# =============================================================================
# Beschlusskontrolle (Issue #538)
# =============================================================================
#
# Beschlüsse und ihr Umsetzungsstand aus den Spalten des kanonischen Modells (Issue #525), für jede Quelle mit den
# Erweiterungen ``mandari:vote`` und ``mandari:implementation``: Work zeigt die Beschlusskontrolle, das Bürgerportal
# „Was wurde aus …?“, beide ohne Session-Tabellen. Im Bestand steht der Umsetzungsstand nur, wenn der Herausgeber ihn
# veröffentlicht; den internen Erledigungsvermerk und die Zuständigkeit gibt es hier nicht.
#
# Für Kommunen mit verknüpfter Verwaltung in mandari Session kennt Work zusätzlich den internen Umsetzungsstand, den
# Session über die Drehscheibe nennt (``hub/contracts/beschlussstand.py``). Filter und Zahlen nehmen ihn als ``intern``
# entgegen (Punkt im Bestand -> ``InternerStand``): Für diese Punkte gilt dann nur er, nie der veröffentlichte; für alle
# anderen bleibt es beim Bestand. Das Bürgerportal übergibt nie einen internen Stand.

#: Ergebnisse, die als Entscheidung zählen (wie in mandari Session); „zurückgezogen“ und „vertagt“ (Issue #592) sind keine
DECIDED_RESULTS: Final = ("approved", "rejected", "noted")
#: Umsetzungsstände mit Bezeichnung, in der Reihenfolge der Auswahl
IMPLEMENTATION_CHOICES: Final = tuple(IMPLEMENTATION_LABELS.items())
#: Neueste Sitzung zuerst, die Punkte einer Sitzung in Tagesordnungsreihenfolge; Sitzung, Nummer und Kennung als
#: eindeutiger Nachrang, damit die Folge auch über Seitengrenzen feststeht (Issue #653)
DECISIONS_ORDERING: Final = ("-meeting__start", "meeting_id", "order", "number", "id")


def ergebnis_q(*codes: str) -> Q:
    """
    Geltendes Ergebnis in ``codes``: das der Quelle (``vote_result``), ohne es das aus dem Ergebnistext abgeleitete
    (``vote_result_derived``, Issue #538). Eine Angabe der Quelle geht immer vor, auch wenn sie nicht passt.
    """
    return Q(vote_result__in=codes) | Q(vote_result__isnull=True, vote_result_derived__in=codes)


def _decided(bodies: Bodies | None, *, published_only: bool) -> QuerySet[OParlAgendaItem]:
    """Auswahl der Beschlüsse ohne Laden und Reihenfolge; ``bodies=None``: alle Kommunen."""
    items = OParlAgendaItem.objects.filter(
        ergebnis_q(*DECIDED_RESULTS), meeting__deleted=False, deleted=False, public=True
    )
    if bodies is not None:
        items = items.filter(meeting__body__in=bodies)
    if published_only:
        items = items.filter(ergebnis_q("approved"), implementation_status__in=list(IMPLEMENTATION_LABELS))
    return items


def decided_agenda_items(bodies: Bodies, *, published_only: bool = False) -> QuerySet[OParlAgendaItem]:
    """
    Beschlüsse der Kommunen: öffentliche Tagesordnungspunkte mit Ergebnis der Abstimmung in nicht gelöschten Sitzungen,
    ohne gelöschte und zurückgenommene Punkte, in ``DECISIONS_ORDERING``. Sitzung und Kommune sind geladen, die Gremien
    der Sitzung vorgeladen.

    ``published_only``: nur angenommene Beschlüsse mit veröffentlichtem Umsetzungsstand (Bürgerportal).
    """
    return (
        _decided(bodies, published_only=published_only)
        .select_related("meeting__body")
        .prefetch_related("meeting__organizations")
        .order_by(*DECISIONS_ORDERING)
    )


def decided_agenda_item(
    bodies: Bodies | None, item_id: object, *, published_only: bool = False
) -> OParlAgendaItem | None:
    """
    Ein Beschluss aus derselben Auswahl wie ``decided_agenda_items``; ``None``, wenn es ihn dort nicht gibt.
    ``bodies=None`` sucht in allen Kommunen (Detailseite im Bürgerportal, die Kommune folgt dem Beschluss).
    """
    pk = _uuid(item_id)
    if pk is None:
        return None
    found = _decided(bodies, published_only=published_only).filter(pk=pk)
    return found.select_related("meeting__body").prefetch_related("meeting__organizations").first()


def filter_decisions(
    items: QuerySet[OParlAgendaItem],
    *,
    organization_id: object = "",
    year: object = "",
    query: str = "",
    extra_matches: Iterable[object] = (),
    without_public_note: Iterable[object] = (),
) -> QuerySet[OParlAgendaItem]:
    """
    Beschlüsse nach Gremium (Kennung; eine ungültige ergibt eine leere Liste statt eines Fehlers), Jahr der Sitzung
    (außerhalb von 1 bis 9999 ohne Wirkung, wie ein fehlendes) und Text (Name, Beschlusstext, Beschlussnummer,
    veröffentlichte Statusmeldung). ``extra_matches``: Punkte, die der Text außerdem trifft, etwa in der Zuständigkeit,
    die nur die Verwaltung kennt (wirkt nur mit ``query``). ``without_public_note``: Punkte, bei denen statt der
    veröffentlichten Statusmeldung der Vermerk der Verwaltung erscheint; dort sucht der Text nicht in der Meldung.
    """
    if organization_id:
        pk = _uuid(organization_id)
        if pk is None:
            return items.none()
        items = items.filter(meeting__organizations=pk)
    jahr = _year(year)
    if jahr is not None:
        items = items.filter(meeting__start__year=jahr)
    if query:
        treffer = (
            Q(name__icontains=query)
            | Q(resolution_text__icontains=query)
            | Q(resolution_number__icontains=query)
            | (Q(implementation_public_note__icontains=query) & ~Q(pk__in=_uuids(without_public_note)))
        )
        zusaetzlich = _uuids(extra_matches)
        if zusaetzlich:
            treffer |= Q(pk__in=zusaetzlich)
        items = items.filter(treffer)
    return items


def _year(value: object) -> int | None:
    """Jahr aus der Adresse; ``None`` ohne gültige Zahl von 1 bis 9999 (sonst scheitert die Datumsgrenze)."""
    try:
        jahr = int(str(value or "").strip())
    except ValueError:
        return None
    return jahr if 1 <= jahr <= 9999 else None


#: Umsetzungsstände, die noch nicht erledigt sind (ohne Stand zählt ein Beschluss nie als überfällig)
_NOT_DONE: Final = tuple(status for status in IMPLEMENTATION_LABELS if status != "done")


def implementation_overdue_q(today: date) -> Q:
    """Angenommen, Frist überschritten und mit einem Stand, der nicht erledigt ist (wie ``implementation_overdue``)."""
    return ergebnis_q("approved") & Q(implementation_deadline__lt=today, implementation_status__in=_NOT_DONE)


@dataclass(frozen=True)
class InternerStand:
    """Umsetzungsstand eines angenommenen Beschlusses in der Verwaltung (mandari Session), auch unveröffentlicht."""

    status: str
    deadline: date | None

    def overdue(self, today: date) -> bool:
        """Frist überschritten und nicht erledigt (wie ``implementation_overdue`` in Session)."""
        return self.deadline is not None and self.deadline < today and self.status != "done"


#: Interner Stand je Punkt im Bestand (``intern`` der Filter und Zahlen)
Intern = Mapping[uuid.UUID, InternerStand]


def _stand_q(bestand: Q, intern: Intern | None, passt: Callable[[InternerStand], bool]) -> Q:
    """Bedingung an den Umsetzungsstand: für Punkte mit internem Stand nach ``passt``, sonst nach ``bestand``."""
    if not intern:
        return bestand
    return (bestand & ~Q(pk__in=list(intern))) | Q(pk__in=[pk for pk, stand in intern.items() if passt(stand)])


def filter_implementation(
    items: QuerySet[OParlAgendaItem],
    *,
    status: str = "",
    open_only: bool = False,
    overdue_only: bool = False,
    today: date,
    intern: Intern | None = None,
) -> QuerySet[OParlAgendaItem]:
    """
    Beschlüsse nach Umsetzungsstand (nur angenommene), ohne erledigte bzw. nur mit überschrittener Frist; für Punkte in
    ``intern`` nach deren internem Stand.
    """
    if status in IMPLEMENTATION_LABELS:
        items = items.filter(
            ergebnis_q("approved")
            & _stand_q(Q(implementation_status=status), intern, lambda stand: stand.status == status)
        )
    if open_only:
        items = items.filter(_stand_q(~Q(implementation_status="done"), intern, lambda stand: stand.status != "done"))
    if overdue_only:
        items = items.filter(
            ergebnis_q("approved")
            & _stand_q(implementation_overdue_q(today), intern, lambda stand: stand.overdue(today))
        )
    return items


def implementation_stats(
    items: QuerySet[OParlAgendaItem], today: date, *, intern: Intern | None = None
) -> dict[str, int]:
    """
    Zahlen zum Umsetzungsstand in einer Abfrage: angenommene Beschlüsse je Stand (``open``, ``in_progress``, ``done``,
    ``deferred``), überfällige (``overdue``) und alle (``total``). Punkte in ``intern`` zählen nach ihrem internen
    Stand (eine zweite Abfrage, nur Kennung und Ergebnis).
    """
    approved = ergebnis_q("approved")
    rest = items.exclude(pk__in=list(intern)) if intern else items
    counts = rest.order_by().aggregate(
        **{status: Count("pk", filter=approved & Q(implementation_status=status)) for status in IMPLEMENTATION_LABELS},
        overdue=Count("pk", filter=implementation_overdue_q(today)),
        total=Count("pk"),
    )
    zahlen = {key: int(value or 0) for key, value in counts.items()}
    if intern:
        zeilen = items.filter(pk__in=list(intern)).order_by().values_list("pk", "vote_result", "vote_result_derived")
        for pk, ergebnis, abgeleitet in zeilen:
            zahlen["total"] += 1
            stand = intern[pk]
            if (ergebnis or abgeleitet) == "approved" and stand.status in IMPLEMENTATION_LABELS:
                zahlen[stand.status] += 1
                zahlen["overdue"] += int(stand.overdue(today))
    return zahlen


def decision_organizations(bodies: Bodies, *, published_only: bool = False) -> QuerySet[OParlOrganization]:
    """Gremien der Kommunen mit mindestens einem Beschluss aus ``decided_agenda_items``, nach Name."""
    if not isinstance(bodies, QuerySet):
        bodies = list(bodies)  # zweimal gebraucht
    beschluesse = _decided(bodies, published_only=published_only).filter(meeting__organizations=OuterRef("pk"))
    return OParlOrganization.objects.filter(body__in=bodies).filter(Exists(beschluesse)).order_by("name", "id")


def decision_years(bodies: Bodies, *, published_only: bool = False) -> list[int]:
    """Jahre mit Beschlüssen aus ``decided_agenda_items``, absteigend."""
    years = (
        _decided(bodies, published_only=published_only)
        .annotate(jahr=ExtractYear("meeting__start"))
        .order_by()
        .values_list("jahr", flat=True)
        .distinct()
    )
    return sorted((int(jahr) for jahr in years if jahr), reverse=True)


#: Adresse eines Tagesordnungspunkts in der OParl-Schnittstelle eines Session-Mandanten (``hub.ris.mapping.session``)
_SESSION_PUNKT: Final = re.compile(r"/session/[^/]+/api/oparl/agendaitem/(?P<id>[0-9a-fA-F-]{36})/?$")


def session_agenda_item_id(item: OParlAgendaItem) -> uuid.UUID | None:
    """
    Kennung des Tagesordnungspunkts in mandari Session, aus dem dieser Punkt gespiegelt ist: Der Spiegel eines
    Session-Mandanten nennt sie in seiner Adresse (``…/session/<slug>/api/oparl/agendaitem/<id>/``). ``None`` bei
    fremden Quellen. Ohne Abfrage.
    """
    treffer = _SESSION_PUNKT.search(item.external_id or "")
    return _uuid(treffer["id"]) if treffer else None


def session_agenda_item_ids(
    items: QuerySet[OParlAgendaItem], bodies: Bodies
) -> dict[uuid.UUID, tuple[uuid.UUID, uuid.UUID]]:
    """
    Wie ``session_agenda_item_id`` für die Punkte aus ``items`` in den Kommunen ``bodies``, mit der Kommune:
    ``{Punkt: (Session-TOP, Kommune)}``; Punkte fremder Quellen fehlen. Eine Abfrage (Kennung, Adresse, Kommune).
    """
    zeilen = (
        items.filter(meeting__body__in=bodies, external_id__contains="/api/oparl/agendaitem/")
        .order_by()
        .values_list("pk", "external_id", "meeting__body_id")
    )
    gefunden: dict[uuid.UUID, tuple[uuid.UUID, uuid.UUID]] = {}
    for pk, adresse, body in zeilen:
        treffer = _SESSION_PUNKT.search(adresse or "")
        kennung = _uuid(treffer["id"]) if treffer else None
        if kennung is not None:
            gefunden[pk] = (kennung, body)
    return gefunden


def agenda_items_by_external_id(external_ids: Iterable[str]) -> QuerySet[OParlAgendaItem]:
    """Tagesordnungspunkte zu OParl-Kennungen (URLs), etwa aus einer Beratung."""
    return OParlAgendaItem.objects.filter(external_id__in=list(external_ids))


def papers_of_agenda_item(agenda_item: OParlAgendaItem) -> QuerySet[OParlPaper]:
    """Vorlagen, die unter einem Tagesordnungspunkt beraten werden (ohne zurückgenommene Beratungen)."""
    consultations = (
        OParlConsultation.objects.filter(agenda_item_external_id=agenda_item.external_id, paper__isnull=False)
        .filter(consultation_agenda_item_in_source())
        .exclude(withdrawn_q())
        .exclude(withdrawn_q("paper"))
    )
    return OParlPaper.objects.filter(id__in=consultations.values("paper_id")).distinct()


def _consultations_of_papers(paper_ids: Iterable[object]) -> QuerySet[OParlConsultation]:
    """Beratungen dieser Vorlagen ohne zurückgenommene Beratungen und Vorlagen (Grundlage der beiden Funktionen unten)."""
    return (
        OParlConsultation.objects.filter(paper_id__in=_uuids(paper_ids))
        .exclude(withdrawn_q())
        .exclude(withdrawn_q("paper"))
    )


def agenda_items_of_papers_q(paper_ids: Iterable[object], prefix: str = "") -> Q:
    """
    Bedingung auf ``OParlAgendaItem`` (mit ``prefix`` über einen Bezug, etwa ``"agenda_item__"``): Der Punkt berät eine
    dieser Vorlagen (ohne zurückgenommene Beratungen und Vorlagen). Über den Rückverweis der Beratung auf einen Punkt
    ihrer Quelle, als Rückfall über die Beratung, die der Punkt selbst nennt (SD.NET, Issue #1523; Punkt aus der Quelle
    der Beratung). Etwa für Anlagen, die in jedem Gremium stehen, das die Vorlage berät (#1875). Höchstens eine
    Abfrage beim Aufbau (die Beratungen des Rückfalls), der Rest ist Unterabfrage.
    """
    beratungen = _consultations_of_papers(paper_ids)
    unter_punkten = beratungen.filter(consultation_agenda_item_in_source()).values("agenda_item_external_id")
    bedingung = Q(**{f"{prefix}external_id__in": unter_punkten})
    genannt = beratungen.filter(agenda_item_external_id__isnull=True, deleted=False).values_list(
        "external_id", "body__source_id"
    )
    # Jede genannte Beratung nur für Punkte ihrer eigenen Quelle; ohne Kommune (Altbestand) für jeden Punkt
    refs_je_quelle: dict[Any, list[str]] = {}
    for ref, quelle in genannt:
        refs_je_quelle.setdefault(quelle, []).append(ref)
    for quelle, refs in refs_je_quelle.items():
        nennt = Q(**{f"{prefix}raw_json__consultation__in": refs}) | Q(
            **{f"{prefix}raw_json__consultation__id__in": refs}
        )
        if quelle is not None:
            nennt &= Q(**{f"{prefix}meeting__body__source_id": quelle})
        bedingung |= nennt
    return bedingung


def papers_of_agenda_items_among(
    agenda_items: Iterable[OParlAgendaItem], paper_ids: Iterable[object]
) -> dict[uuid.UUID, set[uuid.UUID]]:
    """
    Welche der Vorlagen ``paper_ids`` jeder Punkt berät (Punkt → Vorlagen; Punkte ohne Treffer fehlen), nach denselben
    Regeln wie ``agenda_items_of_papers_q``, für schon geladene Punkte. Eine Abfrage, zwei weitere nur, wenn ein Punkt
    selbst eine Beratung nennt.
    """
    punkte = {item.id: item for item in agenda_items if item.external_id}
    ids = _uuids(paper_ids)
    if not punkte or not ids:
        return {}
    beratungen = _consultations_of_papers(ids)
    je_kennung: dict[str | None, set[uuid.UUID]] = {}
    for kennung, paper_id in beratungen.filter(
        consultation_agenda_item_in_source(),
        agenda_item_external_id__in={item.external_id for item in punkte.values()},
    ).values_list("agenda_item_external_id", "paper_id"):
        je_kennung.setdefault(kennung, set()).add(paper_id)
    ergebnis = {pk: set(je_kennung.get(item.external_id, ())) for pk, item in punkte.items()}

    genannt = {pk: ref for pk, item in punkte.items() if (ref := agenda_item_consultation_reference(item)) is not None}
    if genannt:
        quelle_je_punkt = agenda_item_sources(punkte[pk].external_id for pk in genannt)
        for ref, paper_id, quelle in beratungen.filter(
            external_id__in=set(genannt.values()), agenda_item_external_id__isnull=True, deleted=False
        ).values_list("external_id", "paper_id", "body__source_id"):
            for pk, nennt in genannt.items():
                if nennt == ref and (quelle is None or quelle == quelle_je_punkt.get(punkte[pk].external_id)):
                    ergebnis[pk].add(paper_id)
    return {pk: vorlagen for pk, vorlagen in ergebnis.items() if vorlagen}


def paper_ids_of_agenda_items(agenda_item_ids: Iterable[object], *, public_only: bool = True) -> set[uuid.UUID]:
    """
    Kennungen der Vorlagen, die unter diesen Tagesordnungspunkten beraten werden (ohne zurückgenommene Beratungen
    und Vorlagen). Eine Abfrage, etwa für den Bezug einer Fraktion in der Suche (Issue #853).

    ``public_only`` (Standard): nur öffentliche Tagesordnungspunkte. Was jemand zu einem nichtöffentlichen Punkt
    vermerkt hat, soll sich nicht in der Reihenfolge öffentlicher Vorlagen zeigen (wie bei Fraktionssitzungen).
    """
    ids = [pk for pk in (_uuid(value) for value in agenda_item_ids) if pk is not None]
    if not ids:
        return set()
    items = OParlAgendaItem.objects.filter(id__in=ids)
    if public_only:
        items = items.filter(public=True)
    return set(
        OParlConsultation.objects.filter(agenda_item_external_id__in=items.values("external_id"), paper__isnull=False)
        .filter(consultation_agenda_item_in_source())
        .exclude(withdrawn_q())
        .exclude(withdrawn_q("paper"))
        .values_list("paper_id", flat=True)
    )


def paper_ids_on_upcoming_agendas(bodies: Bodies, *, until: datetime, limit: int = 2000) -> set[uuid.UUID]:
    """
    Kennungen der Vorlagen, die von jetzt bis ``until`` in einer nicht abgesagten Sitzung der Kommunen beraten werden
    (ohne zurückgenommene Beratungen und Vorlagen). Eine Abfrage, etwa für die Aktualität in der Suche (Issue #853).
    """
    sitzungen = upcoming_meetings(bodies).filter(start__lte=until).values("external_id")
    return set(
        OParlConsultation.objects.filter(meeting_external_id__in=sitzungen, paper__isnull=False)
        .filter(consultation_meeting_in_source())
        .exclude(withdrawn_q())
        .exclude(withdrawn_q("paper"))
        .values_list("paper_id", flat=True)[:limit]
    )


def organization_names(organization_ids: Iterable[object], *, exclude_classifications: Iterable[str] = ()) -> list[str]:
    """
    Namen der Gremien zu diesen Kennungen (ohne leere Namen), alphabetisch. ``exclude_classifications`` lässt Gremien
    mit dieser Einordnung aus (ohne Rücksicht auf Groß- und Kleinschreibung), etwa die Vertretung selbst („Rat“).
    """
    ids = [pk for pk in (_uuid(value) for value in organization_ids) if pk is not None]
    if not ids:
        return []
    ohne = {str(value).strip().lower() for value in exclude_classifications}
    rows = OParlOrganization.objects.filter(id__in=ids).exclude(name="").values_list("name", "classification")
    return sorted(
        {name for name, classification in rows if name and (classification or "").strip().lower() not in ohne}
    )


@dataclass(frozen=True)
class AgendaOverview:
    """Umfang einer Tagesordnung: Zahl der Punkte und die Punkte, unter denen eine Vorlage beraten wird."""

    items: int
    with_paper: frozenset[uuid.UUID]


def agenda_overview(meeting_ids: Iterable[object]) -> dict[uuid.UUID, AgendaOverview]:
    """
    Je Sitzung die Zahl der Tagesordnungspunkte und die Punkte mit Vorlage (ohne zurückgenommene Beratungen),
    für den Vorbereitungsstand („2 von 9 Vorlagen“). Eine Abfrage für alle Sitzungen; Sitzungen ohne Punkte fehlen.
    """
    ids = [pk for pk in (_uuid(value) for value in meeting_ids) if pk is not None]
    if not ids:
        return {}
    mit_vorlage = (
        OParlConsultation.objects.filter(agenda_item_external_id=OuterRef("external_id"), paper__isnull=False)
        .filter(consultation_agenda_item_in_source())
        .exclude(withdrawn_q())
        .exclude(withdrawn_q("paper"))
    )
    zeilen = (
        OParlAgendaItem.objects.filter(meeting_id__in=ids)
        .annotate(hat_vorlage=Exists(mit_vorlage))
        .values_list("meeting_id", "id", "hat_vorlage")
    )
    anzahl: dict[uuid.UUID, int] = {}
    vorlagen: dict[uuid.UUID, set[uuid.UUID]] = {}
    for meeting_id, item_id, hat_vorlage in zeilen:
        anzahl[meeting_id] = anzahl.get(meeting_id, 0) + 1
        if hat_vorlage:
            vorlagen.setdefault(meeting_id, set()).add(item_id)
    return {mid: AgendaOverview(items=n, with_paper=frozenset(vorlagen.get(mid, ()))) for mid, n in anzahl.items()}


@dataclass(frozen=True)
class PaperOnAgenda:
    """Vorlage auf der Tagesordnung einer Sitzung: die Vorlage und die früheste Sitzung im gefragten Zeitraum."""

    paper: OParlPaper
    meeting: OParlMeeting


def papers_on_agendas(
    meetings_qs: QuerySet[OParlMeeting], *, limit: int = 5, exclude_papers: Iterable[uuid.UUID] = ()
) -> list[PaperOnAgenda]:
    """
    Vorlagen, die in den gegebenen Sitzungen beraten werden (ohne zurückgenommene Beratungen), neueste Vorlage
    zuerst, je Vorlage einmal mit der frühesten dieser Sitzungen. Zwei Abfragen.
    """
    sitzungen = {m.external_id: m for m in meetings_qs.order_by("start")}
    if not sitzungen:
        return []
    beratungen = (
        OParlConsultation.objects.filter(meeting_external_id__in=list(sitzungen), paper__isnull=False)
        .filter(consultation_meeting_in_source())
        .exclude(withdrawn_q())
        .exclude(withdrawn_q("paper"))
        .exclude(paper_id__in=list(exclude_papers))
        .select_related("paper")
        # Ohne Rohdaten und Zusammenfassungen: Die Abfrage liefert je Beratung eine Zeile samt Vorlage. Eine
        # Vorlage mit vielen Beratungen käme sonst mit ihrem ganzen Rohobjekt je Zeile erneut; die Grenze auf
        # ``limit`` Vorlagen wirkt erst danach. Wer die Felder braucht, lädt sie für die wenigen Treffer nach.
        .defer("raw_json", "paper__raw_json", "paper__summary", "paper__summary_einfach", "paper__locations")
        .order_by("-paper__date", "-paper__oparl_created")
    )
    gefunden: dict[uuid.UUID, PaperOnAgenda] = {}
    for beratung in beratungen:
        sitzung = sitzungen.get(beratung.meeting_external_id or "")
        vorlage = beratung.paper
        if sitzung is None or vorlage is None:
            continue
        bisher = gefunden.get(vorlage.pk)
        if bisher is None:
            if len(gefunden) >= limit:
                continue
            gefunden[vorlage.pk] = PaperOnAgenda(paper=vorlage, meeting=sitzung)
        elif sitzung.start and bisher.meeting.start and sitzung.start < bisher.meeting.start:
            gefunden[vorlage.pk] = PaperOnAgenda(paper=vorlage, meeting=sitzung)
    return list(gefunden.values())


# =============================================================================
# Vorlagen
# =============================================================================


def papers(bodies: Bodies) -> QuerySet[OParlPaper]:
    """Vorlagen der Kommunen."""
    return OParlPaper.objects.filter(body__in=bodies)


def paper(bodies: Bodies, paper_id: object) -> OParlPaper | None:
    """Eine Vorlage der Kommunen; ``None``, wenn es sie dort nicht gibt."""
    pk = _uuid(paper_id)
    return papers(bodies).filter(pk=pk).first() if pk else None


def papers_by_external_id(external_ids: Iterable[str]) -> QuerySet[OParlPaper]:
    """Vorgänge zu OParl-Kennungen (URLs)."""
    return OParlPaper.objects.filter(external_id__in=list(external_ids))


def paper_exists(paper_id: object) -> bool:
    """Gibt es diese Vorlage im RIS-Bestand?"""
    pk = _uuid(paper_id)
    return pk is not None and OParlPaper.objects.filter(pk=pk).exists()


def paper_deleted(paper_id: object) -> bool:
    """Ist die Vorlage gelöscht (in der Quelle oder von mandari Session zurückgenommen)? Unbekannte: ``False``."""
    pk = _uuid(paper_id)
    return pk is not None and OParlPaper.objects.filter(pk=pk, deleted=True).exists()


def search_papers(
    bodies: Bodies, text: str, *, include_withdrawn: bool = True, without: Iterable[object] | QuerySet[Any] = ()
) -> QuerySet[OParlPaper]:
    """
    Vorlagen mit ``text`` im Namen oder in der Drucksachennummer, neueste zuerst.

    Sieht ``text`` wie eine Vorlagennummer aus, auch jede andere Schreibweise dieser Nummer; die passende Nummer steht
    dann vorn (``vorlagennummer.suchen``, Issue #1102). ``include_withdrawn=False`` lässt aus, was mandari Session
    zurückgenommen hat; ``without`` nennt Vorlagen (Kennungen oder eine Unterabfrage), die schon gewählt sind.
    """
    found = papers(bodies)
    if not include_withdrawn:
        found = found.exclude(withdrawn_q())
    ohne = without if isinstance(without, QuerySet) else [pk for pk in (_uuid(value) for value in without) if pk]
    if isinstance(ohne, QuerySet) or ohne:
        found = found.exclude(pk__in=ohne)
    return vorlagennummer.suchen(found, text, reihenfolge=("-date",))


def search_papers_in(found: QuerySet[OParlPaper], text: str) -> QuerySet[OParlPaper]:
    """
    Vorgangslisten: ``found`` (Vorlagen der Kommunen samt Filtern des Aufrufers) eingeschränkt auf ``text`` in Name
    oder Nummer, bei einer Vorlagennummer in jeder Schreibweise und mit der passenden Nummer vorn, sonst neueste
    zuerst. Ohne ``text`` nur sortiert. Die eine Suche der Vorgangslisten in Insight und Work (Issue #1102).
    """
    if not text.strip():
        return found.order_by("-date", "-oparl_created")
    return vorlagennummer.suchen(found, text)


def public_papers_by_number(bodies: Bodies, text: str, *, limit: int = 10) -> list[OParlPaper]:
    """
    Nicht gelöschte, nicht zurückgenommene Vorlagen, deren Nummer zu ``text`` passt (jede Schreibweise, Issue #1102),
    genau passende zuerst, dann Folgevorlagen; leer, wenn ``text`` keine Vorlagennummer ist. Für Treffer, die die
    Suche oben anheftet (``nummer_rang`` je Vorlage).
    """
    if vorlagennummer.nummer(text) is None:
        return []
    return list(vorlagennummer.passend(public_papers(bodies).exclude(withdrawn_q()), text)[:limit])


def recent_papers(bodies: Bodies, *, limit: int = 5) -> QuerySet[OParlPaper]:
    """Neueste Vorlagen (nach Datum, dann Anlage im RIS)."""
    return papers(bodies).order_by("-date", "-oparl_created")[:limit]


def consultations_of_paper(paper: OParlPaper) -> QuerySet[OParlConsultation]:
    """Beratungsfolge einer Vorlage (ohne zurückgenommene Beratungen)."""
    return OParlConsultation.objects.filter(paper=paper).exclude(withdrawn_q())


def files_of_paper(paper: OParlPaper, *, without_text: bool = False) -> QuerySet[OParlFile]:
    """Dateien (Anlagen) einer Vorlage; ``without_text``: ohne Volltext und Rohdaten (Listen mit Name, Art, Größe)."""
    found = OParlFile.objects.filter(paper=paper)
    return found.defer("text_content", "raw_json") if without_text else found


def files_without_text() -> QuerySet[OParlFile]:
    """Dateien ohne Volltext und Rohdaten, etwa zum Vorladen für Seiten, die nur Name, Art und Größe zeigen."""
    return OParlFile.objects.defer("text_content", "raw_json")


#: Dokumentzeilen (Vorgang, Sitzung): Anfang des erkannten Texts, höchstens so viele Zeichen je Datei …
TEXTANFANG_ZEICHEN: Final = 100_000
#: … und alle Dateien einer Seite zusammen höchstens so viele (bei vielen Dateien bekommt jede denselben Anteil)
TEXTANFANG_JE_SEITE: Final = 1_000_000


def with_text_start(files: Iterable[OParlFile]) -> list[OParlFile]:
    """
    Anfang des erkannten Texts für Dokumentzeilen, ohne den Volltext zu laden: setzt an jeder Datei ``text_anfang``
    (höchstens ``TEXTANFANG_ZEICHEN`` Zeichen, alle zusammen höchstens ``TEXTANFANG_JE_SEITE``) und ``text_gekuerzt``
    (der Text geht weiter). Eine Abfrage für alle Dateien; gekürzt wird in der Datenbank (``Substr``).

    Die Dateien sollen ohne ``text_content`` geladen sein (``defer``): Der Volltext kann Millionen Zeichen lang sein
    und gehört nicht in den Speicher einer Seite.
    """
    liste = list(files)
    if not liste:
        return liste
    je_datei = max(1, min(TEXTANFANG_ZEICHEN, TEXTANFANG_JE_SEITE // len(liste)))
    # Ein Zeichen mehr: zeigt, ob der Text weitergeht
    anfaenge = dict(
        OParlFile.objects.filter(pk__in=[datei.pk for datei in liste])
        .annotate(anfang=Substr("text_content", 1, je_datei + 1))
        .values_list("pk", "anfang")
    )
    for datei in liste:
        anfang = anfaenge.get(datei.pk) or ""
        datei.text_anfang = anfang[:je_datei]  # type: ignore[attr-defined]
        datei.text_gekuerzt = len(anfang) > je_datei  # type: ignore[attr-defined]
    return liste


def files_of_papers(paper_ids: Iterable[object], *, without_text: bool = False) -> QuerySet[OParlFile]:
    """
    Dateien mehrerer Vorlagen in einer Abfrage (Seite einer Fraktionssitzung, Issue #1071); ``without_text``: ohne
    Volltext und Rohdaten.
    """
    found = OParlFile.objects.filter(paper_id__in=list(paper_ids))
    return found.defer("text_content", "raw_json") if without_text else found


def visible_files_of_papers(paper_ids: Iterable[object]) -> QuerySet[OParlFile]:
    """
    Abrufbare Dateien mehrerer Vorlagen in einer Abfrage, ohne Volltext und Rohdaten (Vorgangslisten, Issue #1103).

    Es gelten die Regeln der Vorgangsseiten: keine von Session zurückgenommenen Dateien und keine, die der Löschabgleich
    sperrt (in der Quelle gelöscht oder dort nicht mehr abrufbar, #787). Zurückgenommen setzt ``deleted`` voraus, die
    beiden Bedingungen decken also ``withdrawn_by_publisher`` und ``file_reconcile.is_blocked`` ab.
    """
    return OParlFile.objects.filter(
        paper_id__in=list(paper_ids), deleted=False, source_missing_since__isnull=True
    ).defer("text_content", "raw_json")


def any_file_blocked(file_ids: Iterable[object]) -> bool:
    """
    Ist eine der Dateien nicht mehr abrufbar: gelöscht, von mandari Session zurückgenommen oder vom Löschabgleich
    gesperrt (in der Quelle nicht mehr abrufbar, #787)? Dieselben Regeln wie ``visible_files_of_papers``.
    """
    return (
        OParlFile.objects.filter(pk__in=list(file_ids))
        .filter(Q(deleted=True) | Q(source_missing_since__isnull=False))
        .exists()
    )


def protocol_file(meeting: OParlMeeting) -> OParlFile | None:
    """
    Öffentliche Niederschrift einer Sitzung (OParl ``resultsProtocol``, sonst ``verbatimProtocol``), Issue #318.

    Quelle ist das gespiegelte Meeting-Objekt; angezeigt wird nur eine nicht zurückgenommene Datei derselben Kommune
    (mandari Session veröffentlicht hier ausschließlich den öffentlichen Teil, eine Rücknahme markiert die Datei sofort
    als gelöscht). Sitzungsseiten von Insight und Work (Issue #853).
    """
    raw = meeting.raw_json if isinstance(meeting.raw_json, dict) else {}
    for key in ("resultsProtocol", "verbatimProtocol"):
        ref = raw.get(key)
        external_id = ref.get("id") if isinstance(ref, dict) else ref if isinstance(ref, str) else None
        if not external_id:
            continue
        found = (
            OParlFile.objects.filter(external_id=external_id, deleted=False).defer("text_content", "raw_json").first()
        )
        if found is not None and (found.body_id is None or found.body_id == meeting.body_id):
            return found
    return None


#: Sitzungsformate aus der OParl-Erweiterung von mandari Session (Issue #138)
BROADCAST_LABELS = {
    "hybrid": "Hybride Sitzung: Einzelne Mitglieder sind per Bild-Ton-Übertragung zugeschaltet.",
    "digital": "Digitale Sitzung: Die Mitglieder tagen per Videokonferenz.",
}


def broadcast_info(meeting: Any) -> dict[str, str] | None:
    """
    Sitzungsformat und Hinweis für die Öffentlichkeit (Übertragung, Anmeldung), Issue #138.

    Quelle ist die OParl-Erweiterung ``mandari:meetingFormat``/``mandari:publicAccess``. Die Daten stammen von einer
    externen Quelle: nur erwartete Typen, eigene Texte für das Format, Links nur mit http(s). Sitzungsseiten von
    Insight und Work (Issue #853).
    """
    raw = meeting.raw_json if isinstance(meeting.raw_json, dict) else {}
    access = raw.get("mandari:publicAccess")
    access = access if isinstance(access, dict) else {}
    url = access.get("url")
    hint = access.get("hint")
    format_ = raw.get("mandari:meetingFormat")
    info = {
        "label": BROADCAST_LABELS.get(format_, "") if isinstance(format_, str) else "",
        "url": url[:500] if isinstance(url, str) and url.startswith(("https://", "http://")) else "",
        "hint": hint[:1000] if isinstance(hint, str) else "",
    }
    return info if any(info.values()) else None


def files_of_meeting(meeting: OParlMeeting, *, ohne: Iterable[object] = ()) -> list[OParlFile]:
    """
    Dateien einer Sitzung (Einladung, Anlagen, Niederschrift) nach Name, ohne gelöschte und von mandari Session
    zurückgenommene; ``ohne`` lässt Dateien weg, die die Seite schon an anderer Stelle zeigt (etwa die Niederschrift).
    Dateien an einem Tagesordnungspunkt stehen dort (``files_of_agenda_items``), nicht hier. Ohne Volltext geladen;
    den Anfang für Dokumentzeilen liefert ``with_text_start``.
    """
    ausgelassen = [pk for pk in (_uuid(value) for value in ohne) if pk is not None]
    return list(
        OParlFile.objects.filter(meeting=meeting, deleted=False, agenda_item__isnull=True)
        .exclude(withdrawn_q())
        .exclude(pk__in=ausgelassen)
        .defer("text_content", "raw_json")
        .order_by("name", "file_name")
    )


def files_of_agenda_items(agenda_items: Iterable[OParlAgendaItem]) -> dict[uuid.UUID, list[OParlFile]]:
    """
    Dateien direkt an den Tagesordnungspunkten (OParl ``auxiliaryFile``/``resolutionFile`` am Punkt, Issue #1528),
    je Punkt Hauptdokument, dann Anlagen nacheinander (``dokumentreihenfolge``), in einer Abfrage für alle Punkte
    einer Sitzung. Ohne gelöschte und zurückgenommene Dateien und
    ohne Dateien zurückgenommener Punkte und Sitzungen, ohne Volltext und Rohdaten. Punkte ohne Dateien fehlen.
    Sitzungsseiten von Insight und Work.
    """
    punkte = [item.pk for item in agenda_items]
    if not punkte:
        return {}
    dateien = (
        OParlFile.objects.filter(agenda_item_id__in=punkte, deleted=False)
        .exclude(withdrawn_q())
        .exclude(withdrawn_q("agenda_item"))
        .exclude(withdrawn_q("meeting"))
        .defer("text_content", "raw_json")
        .order_by("name", "file_name", "pk")
    )
    ergebnis: dict[uuid.UUID, list[OParlFile]] = {}
    for datei in dateien:
        ergebnis.setdefault(datei.agenda_item_id, []).append(datei)  # type: ignore[arg-type]
    return {punkt: dokumentreihenfolge.ordnen(liste) for punkt, liste in ergebnis.items()}


def organization_count(meeting: OParlMeeting) -> int | None:
    """
    Anzahl der Gremien hinter ``OParlMeeting.get_display_name`` (Namen mit Komma verbunden) für den Stand-Satz.

    Aus den vorgeladenen Gremien und ohne weitere Abfrage; ``None``, wenn sie so nicht feststeht. Der Stand-Satz beugt
    danach auch Gremiennamen mit Komma („im Ausschuss für Planung, Bau und Umwelt“). Mehr als zwei zählt nicht: Für
    den Satz heißt es dann nur „mehrere“.
    """
    named = [org for org in list(meeting.organizations.all())[:2] if org.name]
    if named:
        return len(named)
    urls = meeting.raw_json.get("organization") if isinstance(meeting.raw_json, dict) else None
    return 1 if isinstance(urls, list) and len(urls) == 1 else None


#: Zeitraum der Terminschätzung für Beratungen ohne Sitzung (``consultation_history``): Der Vorgang wurde in diesem
#: Zeitraum zuletzt beraten oder vorgelegt, und die geschätzte Sitzung liegt höchstens so weit in der Zukunft.
VORAUSSICHTLICH_ZEITRAUM: Final = timedelta(days=180)

#: Ende der Beratungsfolge: Dort stehen Beratungen, für die die Quelle noch keine Sitzung nennt und die wir nicht schätzen
_ENDE: Final = datetime.max.replace(tzinfo=UTC)


def _gremien_der_beratung(consultation: OParlConsultation) -> list[str]:
    """Gremien, die die Beratung selbst nennt (OParl ``Consultation.organization``: Adressen oder Objekte mit ``id``)."""
    raw = consultation.raw_json if isinstance(consultation.raw_json, dict) else {}
    werte = raw.get("organization")
    if isinstance(werte, str | dict):
        werte = [werte]
    kennungen: list[str] = []
    for wert in werte if isinstance(werte, list) else []:
        kennung = wert.get("id") if isinstance(wert, dict) else wert
        if isinstance(kennung, str) and kennung:
            kennungen.append(kennung)
    return kennungen


def _entscheidet(eintrag: dict[str, Any]) -> bool:
    """Entscheidende Beratung (federführend oder Rolle „Entscheidung“, „Beschlussfassung“): folgt auf Vorberatungen."""
    rolle = str(eintrag.get("role") or "").lower()
    return bool(eintrag.get("authoritative")) or "entscheid" in rolle or "beschlussfassung" in rolle


def _als_zeitpunkt(wert: date | datetime | None) -> datetime | None:
    """Datum oder Zeitpunkt als Zeitpunkt mit Zeitzone (``OParlPaper.date`` ist je nach Installation beides)."""
    if wert is None:
        return None
    if isinstance(wert, datetime):
        return wert if timezone.is_aware(wert) else timezone.make_aware(wert)
    return timezone.make_aware(datetime.combine(wert, time.min))


def _ohne_sitzung_ergaenzen(verlauf: list[dict[str, Any]], paper: OParlPaper, jetzt: datetime) -> None:
    """
    Beratungen ohne bekannte Sitzung im Verlauf ergänzen: das Gremium aus der Beratung selbst (``organization``) und
    für geplante Beratungen (die Quelle nennt noch keine Sitzung) die voraussichtliche Sitzung. Höchstens zwei Abfragen.

    Viele Ratsinformationssysteme (etwa die Stadt Münster) verknüpfen eine Beratung erst mit einer Sitzung, wenn die
    Vorlage auf deren Tagesordnung steht. Bis dahin nennen sie nur Gremium und Rolle, auch wenn der Termin des Gremiums
    längst feststeht. Voraussichtlich ist die nächste Sitzung des Gremiums nach dem letzten Schritt mit Termin
    (frühestens jetzt), die nicht abgesagt ist und noch keine Tagesordnung hat: Steht die Tagesordnung ohne die
    Vorlage, kommt sie frühestens in die Sitzung danach. Entscheidende Beratungen folgen auf die Vorberatungen: Ihre
    Sitzung liegt nicht vor deren Sitzungen, und fehlt einer geplanten Vorberatung die Sitzung, schätzen wir die
    Entscheidung nicht. Geschätzt wird nur für Vorgänge, die in ``VORAUSSICHTLICH_ZEITRAUM`` beraten oder vorgelegt
    wurden (letzter Termin oder Vorlagedatum), und nur mit Sitzungen, die höchstens so weit in der Zukunft liegen: Bei
    einem ruhenden Vorgang sagt die nächste Sitzung nichts.
    """
    offen = [eintrag for eintrag in verlauf if eintrag["meeting"] is None]
    kennungen = {id(eintrag): _gremien_der_beratung(eintrag["consultation"]) for eintrag in offen}
    gesucht = {kennung for liste in kennungen.values() for kennung in liste}
    if not gesucht or paper.body_id is None:
        return
    gremien = {
        external_id: (pk, " ".join((name or "").split()))
        for external_id, pk, name in OParlOrganization.objects.filter(
            body_id=paper.body_id, external_id__in=gesucht, deleted=False
        )
        .exclude(name__isnull=True)
        .exclude(name="")
        .values_list("external_id", "pk", "name")
    }
    gremien_je_eintrag: dict[int, set[uuid.UUID]] = {}
    for eintrag in offen:
        bekannt = [gremien[kennung] for kennung in kennungen[id(eintrag)] if kennung in gremien]
        if bekannt:
            namen = list(dict.fromkeys(name for _, name in bekannt))
            eintrag["organization_name"] = ", ".join(namen)
            eintrag["organization_count"] = min(len(namen), 2)
            gremien_je_eintrag[id(eintrag)] = {pk for pk, _ in bekannt}

    geplant = [eintrag for eintrag in offen if eintrag["planned"]]
    if not any(id(eintrag) in gremien_je_eintrag for eintrag in geplant):
        return
    termine = [e["date"] for e in verlauf if e["date"] is not None and not getattr(e["meeting"], "cancelled", False)]
    letzter = max(termine, default=None)
    zuletzt = max((d for d in (letzter, _als_zeitpunkt(paper.date)) if d is not None), default=None)
    if zuletzt is None or zuletzt < jetzt - VORAUSSICHTLICH_ZEITRAUM:
        return
    bezug = max(jetzt, letzter) if letzter is not None else jetzt
    zuordnung = OParlMeeting.organizations.through
    kandidaten = [
        (z.oparlorganization_id, z.oparlmeeting)
        for z in zuordnung.objects.filter(
            oparlorganization_id__in=set().union(*gremien_je_eintrag.values()),
            oparlmeeting__start__gt=bezug,
            oparlmeeting__start__lte=jetzt + VORAUSSICHTLICH_ZEITRAUM,
            oparlmeeting__cancelled=False,
            oparlmeeting__deleted=False,
        )
        .exclude(Exists(OParlAgendaItem.objects.filter(meeting_id=OuterRef("oparlmeeting_id"), deleted=False)))
        .select_related("oparlmeeting")
        .order_by("oparlmeeting__start", "oparlmeeting_id")
    ]

    def schaetzen(eintrag: dict[str, Any], ab: datetime, *, einschliesslich: bool) -> bool:
        ids = gremien_je_eintrag.get(id(eintrag), set())
        for gremium, sitzung in kandidaten:
            beginn = sitzung.start
            if beginn is not None and gremium in ids and (beginn >= ab if einschliesslich else beginn > ab):
                eintrag["expected_meeting"] = sitzung
                eintrag["expected_date"] = beginn
                return True
        return False

    vorberatungen = [eintrag for eintrag in geplant if not _entscheidet(eintrag)]
    geschaetzt = [schaetzen(eintrag, bezug, einschliesslich=False) for eintrag in vorberatungen]
    if not all(geschaetzt):
        return
    spaetester = max([bezug, *(eintrag["expected_date"] for eintrag in vorberatungen)])
    for eintrag in geplant:
        if _entscheidet(eintrag):
            schaetzen(eintrag, spaetester, einschliesslich=bool(vorberatungen))


def consultation_history(paper: OParlPaper) -> list[dict[str, Any]]:
    """
    Beratungsverlauf einer Vorlage, chronologisch, wie ihn der Stand-Satz und der Zeitstrahl
    (``insight_core.services.paper_status``) erwarten: je Beratung ``consultation``, ``meeting``, ``agenda_item``,
    ``date``, ``organization_name``, ``organization_count``, ``agenda_number``, ``result``, ``public``, ``role``,
    ``authoritative``, ``planned`` (die Quelle nennt noch keine Sitzung) sowie ``expected_meeting`` und
    ``expected_date``, die voraussichtliche Sitzung einer geplanten Beratung (``_ohne_sitzung_ergaenzen``).

    Ohne Sitzung nennen wir das Gremium, das die Beratung selbst nennt. Eine geplante Beratung steht an ihrem
    voraussichtlichen Termin; ohne ihn am Ende, entscheidende Beratungen zuletzt. Nennt die Beratung eine Sitzung, die
    wir nicht kennen, steht sie an der Stelle von „jetzt“ (zwischen vergangenen und kommenden). ``date`` bleibt bei
    beiden leer: Stand-Satz und Termine zählen nur Sitzungen, die die Quelle nennt.

    Zurückgenommene Beratungen, Sitzungen und Tagesordnungspunkte fehlen – wie in der Session-OParl-API,
    die solche Verweise auslässt. In der Quelle gelöschte Beratungen fehlen ebenfalls: Eine Beratung, die es nicht mehr
    gibt, ist kein Schritt der Beratungsfolge (more! rubin legt sie bei jeder Änderung der Vorlage neu an, der
    Ingestor markiert die alten). Nennt eine Beratung nur den Tagesordnungspunkt, gilt dessen Sitzung. Höchstens sechs
    Abfragen, zwei weitere für Punkte ohne genannte Sitzung.

    Grundlage der Vorgangsseiten von Insight und Work (Issue #853, vorher je eine eigene Abfrage).
    """
    consultations = list(with_reference_checks(OParlConsultation.objects.filter(paper=paper, deleted=False)))
    if not consultations:
        return []
    meeting_ids = [c.meeting_external_id for c in consultations if c.meeting_external_id]
    item_ids = [c.agenda_item_external_id for c in consultations if c.agenda_item_external_id]
    sitzungen: dict[str, OParlMeeting] = {}
    if meeting_ids:
        sitzungen = {
            m.external_id: m
            for m in OParlMeeting.objects.filter(external_id__in=meeting_ids)
            .exclude(withdrawn_q())
            .prefetch_related("organizations")
        }
    punkte: dict[str, OParlAgendaItem] = {}
    if item_ids:
        punkte = {
            a.external_id: a
            for a in OParlAgendaItem.objects.filter(external_id__in=item_ids)
            .exclude(withdrawn_q())
            .exclude(withdrawn_q("meeting"))
        }
    # Ratsinformationssysteme ohne Beratungsfolge nennen nur den Tagesordnungspunkt: seine Sitzung ist die der Beratung
    nur_punkt = [
        punkte[c.agenda_item_external_id]
        for c in consultations
        if not c.meeting_external_id and c.agenda_item_external_id in punkte
    ]
    if nur_punkt:
        prefetch_related_objects(nur_punkt, "meeting__organizations")
    verlauf: list[dict[str, Any]] = []
    for consultation in consultations:
        # Sitzung bzw. Punkt einer anderen Quelle gilt als unbekannt
        sitzung = sitzungen.get(consultation.meeting_external_id or "") if consultation.meeting_in_source else None  # type: ignore[attr-defined]  # Annotation aus with_reference_checks
        punkt = punkte.get(consultation.agenda_item_external_id or "") if consultation.agenda_item_in_source else None  # type: ignore[attr-defined]  # Annotation aus with_reference_checks
        if punkt is not None and not consultation.meeting_external_id:
            sitzung = punkt.meeting
        verlauf.append(
            {
                "consultation": consultation,
                "meeting": sitzung,
                "agenda_item": punkt,
                "date": sitzung.start if sitzung else None,
                "organization_name": sitzung.get_display_name() if sitzung else None,
                "organization_count": organization_count(sitzung) if sitzung else None,
                "agenda_number": punkt.number if punkt else None,
                "result": punkt.result if punkt else None,
                "public": punkt.public if punkt else True,
                "role": consultation.role,
                "authoritative": consultation.authoritative,
                "planned": sitzung is None and not consultation.meeting_external_id,
                "expected_meeting": None,
                "expected_date": None,
            }
        )
    jetzt = timezone.now()
    _ohne_sitzung_ergaenzen(verlauf, paper, jetzt)

    def reihenfolge(eintrag: dict[str, Any]) -> tuple[datetime, int]:
        # Zur selben Zeit (auch am Ende) steht die Entscheidung nach der Vorberatung
        rang = 1 if _entscheidet(eintrag) else 0
        zeitpunkt = eintrag["date"] or eintrag["expected_date"]
        if zeitpunkt is not None:
            return zeitpunkt, rang
        return (_ENDE if eintrag["planned"] else jetzt), rang

    verlauf.sort(key=reihenfolge)
    return verlauf


def agenda_items_of_papers(paper_ids: Iterable[object]) -> dict[uuid.UUID, set[uuid.UUID]]:
    """
    Je Vorlage die Tagesordnungspunkte, unter denen sie beraten wird (ohne zurückgenommene Beratungen), etwa um
    Positionen einer Organisation den Vorlagen einer Liste zuzuordnen. Zwei Abfragen für alle Vorlagen.
    """
    ids = [pk for pk in (_uuid(value) for value in paper_ids) if pk is not None]
    if not ids:
        return {}
    beratungen = (
        OParlConsultation.objects.filter(paper_id__in=ids)
        .filter(consultation_agenda_item_in_source())
        .exclude(withdrawn_q())
        .exclude(agenda_item_external_id__isnull=True)
        .exclude(agenda_item_external_id="")
        .values_list("paper_id", "agenda_item_external_id")
    )
    vorlagen_je_punkt: dict[str, set[uuid.UUID]] = {}
    for paper_id, punkt in beratungen:
        if punkt:
            vorlagen_je_punkt.setdefault(punkt, set()).add(paper_id)
    ergebnis: dict[uuid.UUID, set[uuid.UUID]] = {}
    punkte = OParlAgendaItem.objects.filter(external_id__in=list(vorlagen_je_punkt)).values_list("id", "external_id")
    for item_id, external_id in punkte:
        for paper_id in vorlagen_je_punkt.get(external_id, ()):
            ergebnis.setdefault(paper_id, set()).add(item_id)
    return ergebnis


def papers_of_agenda_items(agenda_items: Iterable[OParlAgendaItem]) -> dict[uuid.UUID, list[OParlPaper]]:
    """
    Vorlagen je Tagesordnungspunkt (ohne zurückgenommene Beratungen und Vorlagen), in einer Abfrage für alle Punkte
    einer Sitzung statt einer je Punkt, je Punkt nach Vorlagen-Nr. und jede Vorlage einmal. Punkte ohne Vorlage fehlen.
    Sitzungsseiten von Insight und Work (Issue #853).
    """
    punkte = {item.external_id: item.pk for item in agenda_items if item.external_id}
    if not punkte:
        return {}
    beratungen = (
        OParlConsultation.objects.filter(agenda_item_external_id__in=list(punkte), paper__isnull=False)
        .filter(consultation_agenda_item_in_source())
        .exclude(withdrawn_q())
        .exclude(withdrawn_q("paper"))
        .select_related("paper")
        .order_by("paper__reference", "paper__name", "paper_id")
    )
    ergebnis: dict[uuid.UUID, list[OParlPaper]] = {}
    for beratung in beratungen:
        liste = ergebnis.setdefault(punkte[beratung.agenda_item_external_id or ""], [])
        if beratung.paper is not None and all(p.pk != beratung.paper_id for p in liste):
            liste.append(beratung.paper)
    return ergebnis


# =============================================================================
# Gremien und Personen
# =============================================================================


def organizations(bodies: Bodies) -> QuerySet[OParlOrganization]:
    """Gremien der Kommunen."""
    return OParlOrganization.objects.filter(body__in=bodies)


def organization(bodies: Bodies, organization_id: object) -> OParlOrganization | None:
    """Ein Gremium der Kommunen; ``None``, wenn es das dort nicht gibt."""
    pk = _uuid(organization_id)
    return organizations(bodies).filter(pk=pk).first() if pk else None


def active_organizations(bodies: Bodies, *, on: date | None = None) -> QuerySet[OParlOrganization]:
    """Gremien ohne Enddatum oder mit Enddatum ab ``on`` (Standard: heute)."""
    on = on or timezone.localdate()
    return organizations(bodies).filter(Q(end_date__isnull=True) | Q(end_date__gte=on))


def organizations_by_external_id(external_ids: Iterable[str]) -> QuerySet[OParlOrganization]:
    """Gremien zu OParl-Kennungen (URLs), etwa aus den Rohdaten einer Sitzung."""
    return OParlOrganization.objects.filter(external_id__in=list(external_ids))


def persons(bodies: Bodies) -> QuerySet[OParlPerson]:
    """Personen der Kommunen."""
    return OParlPerson.objects.filter(body__in=bodies)


def persons_by_external_id(external_ids: Iterable[str]) -> QuerySet[OParlPerson]:
    """Personen zu OParl-Kennungen (URLs), etwa zum Verknüpfen von Mitgliedschaften."""
    return OParlPerson.objects.filter(external_id__in=list(external_ids))


def memberships_of_person(person: OParlPerson, *, bodies: Bodies | None = None) -> QuerySet[OParlMembership]:
    """Mitgliedschaften einer Person in Gremien, wahlweise nur in Gremien der Kommunen."""
    found = OParlMembership.objects.filter(person=person)
    if bodies is not None:
        found = found.filter(organization__body__in=bodies)
    return found


def current_organization_ids_of_persons(person_ids: Any, *, on: date | None = None) -> set[uuid.UUID]:
    """
    Gremien, in denen eine der Personen am Tag ``on`` (Standard: heute) Mitglied ist: Mitgliedschaften, die bis dahin
    begonnen und nicht geendet haben und die die Quelle nicht gelöscht hat. ``person_ids`` darf eine Liste oder eine
    Unterabfrage (``values("oparl_person")``) sein.
    """
    on = on or timezone.localdate()
    return set(
        OParlMembership.objects.filter(person__in=person_ids, deleted=False)
        .filter(Q(start_date__isnull=True) | Q(start_date__lte=on))
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=on))
        .values_list("organization_id", flat=True)
        .distinct()
    )


def current_organization_ids_by_person(
    person_ids: Iterable[object], *, on: date | None = None
) -> dict[uuid.UUID, set[uuid.UUID]]:
    """Wie :func:`current_organization_ids_of_persons`, aber je Person die Gremien, in denen sie am Tag ``on`` sitzt."""
    on = on or timezone.localdate()
    je_person: dict[uuid.UUID, set[uuid.UUID]] = {}
    for person_id, organization_id in (
        OParlMembership.objects.filter(person__in=list(person_ids), deleted=False)
        .filter(Q(start_date__isnull=True) | Q(start_date__lte=on))
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=on))
        .values_list("person_id", "organization_id")
    ):
        if person_id is not None and organization_id is not None:
            je_person.setdefault(person_id, set()).add(organization_id)
    return je_person


def organization_external_ids(organization_ids: Iterable[object]) -> set[str]:
    """OParl-Kennungen (URLs) der Gremien, etwa zum Abgleich mit den Rohdaten einer Sitzung."""
    return set(OParlOrganization.objects.filter(pk__in=list(organization_ids)).values_list("external_id", flat=True))


# =============================================================================
# Orte
# =============================================================================


def locations(bodies: Bodies) -> QuerySet[OParlLocation]:
    """Orte der Kommunen (eigene Location-Objekte der Quellen, nicht die Ortsangaben an Sitzungen)."""
    return OParlLocation.objects.filter(body__in=bodies)


@dataclass(frozen=True)
class PaperPlace:
    """Ein verorteter Vorgang auf einer Karte: Punkt, Ortsbezeichnung und Angaben der Vorlage."""

    paper_id: uuid.UUID
    latitude: float
    longitude: float
    place: str
    title: str
    reference: str
    paper_date: date | None
    paper_type: str = ""


#: Kartenausschnitt als (West, Süd, Ost, Nord) in Grad
Area = tuple[float, float, float, float]


def paper_places(
    bodies: Bodies, *, area: Area | None = None, since: date | None = None, limit: int = 2000
) -> list[PaperPlace]:
    """
    Verortungen von Vorgängen der Kommunen für Karten, neueste Vorgänge zuerst, höchstens ``limit`` Punkte.

    Liest die Tabelle der Verortungen (Index auf Kommune, Breite, Länge) statt des JSON am Vorgang, ohne entfernte
    und aus Datenschutzgründen ausgeblendete Verortungen (#1269) und ohne Vorgänge, die in der Quelle gelöscht oder zurückgenommen sind. ``area`` begrenzt auf einen
    Kartenausschnitt, ``since`` auf Vorgänge ab diesem Datum (Vorgänge ohne Datum fallen dann heraus). Eine Abfrage.
    """
    from insight_core.models import PaperLocation

    rows = PaperLocation.objects.filter(body__in=bodies, paper__deleted=False).exclude(
        status__in=PaperLocation.STATUS_UNSICHTBAR
    )
    if area is not None:
        west, south, east, north = area
        rows = rows.filter(latitude__gte=south, latitude__lte=north, longitude__gte=west, longitude__lte=east)
    if since is not None:
        rows = rows.filter(paper__date__gte=since)
    rows = rows.order_by(F("paper__date").desc(nulls_last=True), "paper_id", "pk")
    return [
        PaperPlace(
            paper_id=paper_id,
            latitude=float(lat),
            longitude=float(lon),
            place=str(place or ""),
            title=str(title or reference or "Vorgang"),
            reference=str(reference or ""),
            paper_date=paper_date,
            paper_type=str(paper_type or ""),
        )
        for paper_id, lat, lon, place, title, reference, paper_date, paper_type in rows.values_list(
            "paper_id",
            "latitude",
            "longitude",
            "name",
            "paper__name",
            "paper__reference",
            "paper__date",
            "paper__paper_type",
        )[: max(limit, 0)]
    ]


# =============================================================================
# Dateien
# =============================================================================


def files(bodies: Bodies) -> QuerySet[OParlFile]:
    """Dateien der Kommunen."""
    return OParlFile.objects.filter(body__in=bodies)


# =============================================================================
# Öffentlicher Bestand für den KI-Assistenten und offene Schnittstellen (Issue #899)
# =============================================================================
#
# Diese Abfragen liefern nur, was das Bürgerportal öffentlich zeigt, und eher weniger: keine gelöschten oder
# zurückgenommenen Einträge, keine Dateien, die die Kommune entfernt hat. Nichtöffentliche Tagesordnungspunkte
# erscheinen nur als Nummer mit Kennzeichen; Name, Ergebnis und Beschlusstext bleiben leer.


def public_body(body_id: object) -> OParlBody | None:
    """Eine nicht gelöschte Kommune; ``None`` bei ungültiger oder unbekannter Kennung."""
    pk = _uuid(body_id)
    return OParlBody.objects.filter(pk=pk, deleted=False).first() if pk else None


def listed_bodies(text: str = "") -> QuerySet[OParlBody]:
    """Gelistete Kommunen (Kommunenauswahl), wahlweise mit ``text`` im Namen oder Kurznamen, nach Namen sortiert."""
    found = OParlBody.objects.listed()
    if text:
        found = found.filter(
            Q(name__icontains=text) | Q(display_name__icontains=text) | Q(short_name__icontains=text) | Q(slug=text)
        )
    return found.order_by("name")


def listed_body(reference: str) -> OParlBody | None:
    """Eine gelistete Kommune zu Kurzname (``slug``) oder Kennung; ``None``, wenn es sie so nicht gibt."""
    reference = reference.strip()
    if not reference:
        return None
    pk = _uuid(reference)
    found = OParlBody.objects.listed()
    return (found.filter(pk=pk) if pk else found.filter(slug=reference.lower())).first()


def public_meetings_between(
    bodies: Bodies, start: datetime, end: datetime, *, organizations: Organizations | None = None
) -> QuerySet[OParlMeeting]:
    """
    Nicht gelöschte Sitzungen der Kommunen mit Beginn zwischen ``start`` und ``end`` (beide einschließlich), nach
    Beginn sortiert, mit vorgeladenen Gremien. Abgesagte Sitzungen bleiben drin (der Aufrufer kennzeichnet sie);
    mit ``organizations`` nur Sitzungen, an denen eines der Gremien beteiligt ist.
    """
    found = meetings(bodies).filter(deleted=False, start__gte=start, start__lte=end)
    if organizations is not None:
        gremien = list(organizations)
        found = found.filter(organizations__in=gremien)
        # Mit einem Gremium gibt es keine doppelten Zeilen; DISTINCT liefe sonst über alle Spalten samt Rohdaten
        if len(gremien) > 1:
            found = found.distinct()
    return found.prefetch_related("organizations").order_by("start")


def public_meeting(bodies: Bodies, meeting_id: object) -> OParlMeeting | None:
    """Eine nicht gelöschte Sitzung der Kommunen mit vorgeladenen Gremien; sonst ``None``."""
    pk = _uuid(meeting_id)
    if pk is None:
        return None
    return meetings(bodies).filter(pk=pk, deleted=False).prefetch_related("organizations").first()


def _natural_key(number: str | None) -> list[tuple[int, int | str]]:
    """Sortierschlüssel für TOP-Nummern: 1, 2, 10 statt 1, 10, 2."""
    return [
        (0, int(part)) if part.isdigit() else (1, part.lower()) for part in re.split(r"(\d+)", number or "999") if part
    ]


@dataclass(frozen=True)
class AgendaEntry:
    """Tagesordnungspunkt mit den darunter beratenen öffentlichen Vorlagen."""

    item: OParlAgendaItem
    papers: list[OParlPaper]


def public_agenda(meeting: OParlMeeting) -> list[AgendaEntry]:
    """
    Tagesordnung einer Sitzung ohne gelöschte Punkte, in natürlicher Reihenfolge der Nummern; je Punkt die
    Vorlagen ohne zurückgenommene Beratungen und ohne gelöschte Vorlagen. Zwei Abfragen.
    """
    items = list(OParlAgendaItem.objects.filter(meeting=meeting, deleted=False))
    items.sort(key=lambda item: (item.order is None, item.order or 0, _natural_key(item.number)))
    by_item: dict[str, list[OParlPaper]] = {}
    if items:
        consultations = (
            OParlConsultation.objects.filter(
                agenda_item_external_id__in=[item.external_id for item in items],
                paper__isnull=False,
                paper__deleted=False,
            )
            .filter(consultation_agenda_item_in_source())
            .exclude(withdrawn_q())
            .select_related("paper")
        )
        for consultation in consultations:
            if consultation.paper is not None and consultation.agenda_item_external_id:
                found = by_item.setdefault(consultation.agenda_item_external_id, [])
                if consultation.paper not in found:
                    found.append(consultation.paper)
    return [AgendaEntry(item=item, papers=by_item.get(item.external_id, [])) for item in items]


def public_papers(bodies: Bodies) -> QuerySet[OParlPaper]:
    """Nicht gelöschte Vorlagen der Kommunen."""
    return papers(bodies).filter(deleted=False)


def public_paper(bodies: Bodies, paper_id: object) -> OParlPaper | None:
    """Eine nicht gelöschte Vorlage der Kommunen; sonst ``None``."""
    pk = _uuid(paper_id)
    return public_papers(bodies).filter(pk=pk).first() if pk else None


def public_papers_by_ids(bodies: Bodies, paper_ids: Iterable[object]) -> dict[uuid.UUID, OParlPaper]:
    """Nicht gelöschte Vorlagen der Kommunen zu Kennungen (etwa Treffer der Suche); unbekannte fehlen."""
    ids = [pk for pk in (_uuid(value) for value in paper_ids) if pk is not None]
    if not ids:
        return {}
    return {paper.pk: paper for paper in public_papers(bodies).filter(pk__in=ids)}


def public_papers_by_reference(bodies: Bodies, reference: str) -> QuerySet[OParlPaper]:
    """Nicht gelöschte Vorlagen mit genau dieser Drucksachennummer (ohne Groß-/Kleinschreibung), neueste zuerst."""
    reference = reference.strip()
    if not reference:
        return public_papers(bodies).none()
    return public_papers(bodies).filter(reference__iexact=reference).order_by("-date", "-oparl_created")


def public_papers_by_references(bodies: Bodies, references: Iterable[str]) -> dict[str, OParlPaper]:
    """
    Nicht gelöschte Vorlagen je Drucksachennummer (genaue Schreibweise). Unbekannte und mehrfach vergebene Nummern
    fehlen: Welche Vorlage gemeint ist, stünde dann nicht fest.
    """
    wanted = {reference for reference in references if reference}
    if not wanted:
        return {}
    found: dict[str, list[OParlPaper]] = {}
    rows = public_papers(bodies).filter(reference__in=wanted)
    for paper in rows.defer("summary", "summary_einfach", "locations", "raw_json"):
        found.setdefault(paper.reference or "", []).append(paper)
    return {reference: papers_[0] for reference, papers_ in found.items() if len(papers_) == 1}


def visible_files_of_papers_named(text: str, *, file_ids: Iterable[object] | None = None) -> QuerySet[OParlFile]:
    """
    Sichtbare Dateien mit erkanntem Text, deren Vorlage ``text`` im Titel trägt, samt Vorlage und ohne Volltext;
    ``file_ids`` grenzt auf bestimmte Dateien ein (etwa die eines Ereignisses). Älteste Vorlage zuerst.
    """
    rows = OParlFile.objects.filter(
        paper__name__icontains=text,
        paper__deleted=False,
        deleted=False,
        source_missing_since__isnull=True,
        text_extraction_status="completed",
    )
    if file_ids is not None:
        rows = rows.filter(pk__in=[pk for pk in (_uuid(value) for value in file_ids) if pk is not None])
    return (
        rows.select_related("paper").defer("text_content", "raw_json", "paper__raw_json").order_by("paper__date", "pk")
    )


def search_public_papers(
    bodies: Bodies,
    text: str,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    organizations: Organizations | None = None,
) -> QuerySet[OParlPaper]:
    """
    Nicht gelöschte Vorlagen, deren Name oder Drucksachennummer jedes Wort aus ``text`` enthält, neueste zuerst.

    Datenbank-Rückfall, wenn die Volltextsuche nicht antwortet. Wahlweise mit Datum der Vorlage im Zeitraum und
    beraten in einer Sitzung eines der Gremien (ohne zurückgenommene Beratungen). Ist ``text`` eine Vorlagennummer,
    passt auch jede andere Schreibweise; die passende Nummer steht dann vorn (Issue #1102).
    """
    found = public_papers(bodies)
    woerter = Q()
    for word in text.split()[:8]:
        woerter &= Q(name__icontains=word) | Q(reference__icontains=word)
    if date_from is not None:
        found = found.filter(date__gte=date_from)
    if date_to is not None:
        found = found.filter(date__lte=date_to)
    if organizations is not None:
        sitzungen = OParlMeeting.objects.filter(organizations__in=list(organizations)).values("external_id")
        beraten = (
            OParlConsultation.objects.filter(paper=OuterRef("pk"), meeting_external_id__in=sitzungen)
            .filter(consultation_meeting_in_source())
            .exclude(withdrawn_q())
        )
        found = found.filter(Exists(beraten))
    return vorlagennummer.suchen(found, text, bedingung=woerter)


def public_papers_of_originators(
    bodies: Bodies, organization_ids: Iterable[object], text: str = "", *, limit: int = 8
) -> list[OParlPaper]:
    """
    Nicht gelöschte Vorlagen der Kommunen, die eine der Fraktionen beantragt hat (antragstellende Fraktionen,
    ``VorgangUrheber``, Issue #1138), neueste zuerst. Mit ``text`` nur solche, deren Name oder Drucksachennummer jedes
    Wort enthält (Datenbank, wie ``search_public_papers``). Ohne bekannte Fraktion leer.
    """
    ids = [pk for pk in (_uuid(value) for value in organization_ids) if pk is not None]
    if not ids:
        return []
    beantragt = VorgangUrheber.objects.filter(paper_id=OuterRef("pk"), organisation_id__in=ids)
    found = public_papers(bodies).filter(Exists(beantragt))
    for word in text.split()[:8]:
        found = found.filter(Q(name__icontains=word) | Q(reference__icontains=word))
    return list(found.order_by(F("date").desc(nulls_last=True), "-oparl_created")[:limit])


@dataclass(frozen=True)
class ConsultationStep:
    """
    Eine Beratung im Verlauf einer Vorlage, nur mit öffentlichen Angaben: Bei einem nichtöffentlichen
    Tagesordnungspunkt bleiben Ergebnis und Beschlusstext leer.
    """

    meeting_id: uuid.UUID | None
    date: datetime | None
    cancelled: bool
    organization_name: str | None
    agenda_number: str | None
    public: bool
    result: str | None
    resolution_text: str | None
    role: str | None
    authoritative: bool


def public_consultation_history(paper_ids: Iterable[object]) -> dict[uuid.UUID, list[ConsultationStep]]:
    """
    Beratungsverlauf je Vorlage (ohne zurückgenommene und in der Quelle gelöschte Beratungen wie
    ``consultation_history``, ohne gelöschte Sitzungen und Punkte), chronologisch, Beratungen ohne Termin zuletzt.
    Eine Abfrage für alle Vorlagen.
    """
    ids = [pk for pk in (_uuid(value) for value in paper_ids) if pk is not None]
    if not ids:
        return {}
    # Sitzung und Punkt nur aus der Quelle der Beratung
    sitzungen = OParlMeeting.objects.filter(
        meeting_in_consultation_source(), external_id=OuterRef("meeting_external_id"), deleted=False
    )
    punkte = OParlAgendaItem.objects.filter(
        agenda_item_in_consultation_source(),
        external_id=OuterRef("agenda_item_external_id"),
        deleted=False,
        meeting__deleted=False,
    )
    rows = (
        OParlConsultation.objects.filter(paper_id__in=ids, deleted=False)
        .annotate(
            sitzung_id=Subquery(sitzungen.values("id")[:1]),
            sitzung_beginn=Subquery(sitzungen.values("start")[:1]),
            sitzung_abgesagt=Subquery(sitzungen.values("cancelled")[:1]),
            sitzung_name=Subquery(sitzungen.values("name")[:1]),
            gremium=Subquery(sitzungen.filter(organizations__name__gt="").values("organizations__name")[:1]),
            top_nummer=Subquery(punkte.values("number")[:1]),
            top_oeffentlich=Subquery(punkte.values("public")[:1]),
            top_ergebnis=Subquery(punkte.values("result")[:1]),
            top_beschluss=Subquery(punkte.values("resolution_text")[:1]),
        )
        .values(
            "paper_id",
            "role",
            "authoritative",
            "sitzung_id",
            "sitzung_beginn",
            "sitzung_abgesagt",
            "sitzung_name",
            "gremium",
            "top_nummer",
            "top_oeffentlich",
            "top_ergebnis",
            "top_beschluss",
        )
    )
    history: dict[uuid.UUID, list[ConsultationStep]] = {}
    for row in rows:
        public = row["top_oeffentlich"] is not False
        sitzung_name = row["sitzung_name"] or ""
        history.setdefault(row["paper_id"], []).append(
            ConsultationStep(
                meeting_id=row["sitzung_id"],
                date=row["sitzung_beginn"],
                cancelled=bool(row["sitzung_abgesagt"]),
                organization_name=row["gremium"] or (sitzung_name if sitzung_name.lower() != "sitzung" else None),
                agenda_number=row["top_nummer"],
                public=public,
                result=row["top_ergebnis"] if public else None,
                resolution_text=row["top_beschluss"] if public else None,
                role=row["role"],
                authoritative=bool(row["authoritative"]),
            )
        )
    for steps in history.values():
        steps.sort(key=lambda step: (step.date is None, step.date.timestamp() if step.date else 0.0))
    return history


def public_consultation_dates(paper_ids: Iterable[object]) -> dict[uuid.UUID, list[datetime]]:
    """
    Beginn der nicht abgesagten Beratungen je Vorlage, chronologisch; dieselben Beratungen wie
    ``public_consultation_history``, ohne die übrigen Angaben. Zum Sortieren vieler Vorlagen in einer Abfrage.
    """
    ids = [pk for pk in (_uuid(value) for value in paper_ids) if pk is not None]
    if not ids:
        return {}
    sitzungen = OParlMeeting.objects.filter(
        meeting_in_consultation_source(), external_id=OuterRef("meeting_external_id"), deleted=False
    )
    termine: dict[uuid.UUID, list[datetime]] = {}
    for paper_id, beginn, abgesagt in (
        OParlConsultation.objects.filter(paper_id__in=ids, deleted=False)
        .annotate(
            sitzung_beginn=Subquery(sitzungen.values("start")[:1]),
            sitzung_abgesagt=Subquery(sitzungen.values("cancelled")[:1]),
        )
        .values_list("paper_id", "sitzung_beginn", "sitzung_abgesagt")
    ):
        if beginn is not None and not abgesagt:
            termine.setdefault(paper_id, []).append(beginn)
    for beginne in termine.values():
        beginne.sort()
    return termine


def _public_files(bodies: Bodies) -> QuerySet[OParlFile]:
    """Dateien der Kommunen, die das Bürgerportal zeigt: nicht gelöscht, in der Quelle abrufbar, Vorgang/Sitzung da."""
    return (
        files(bodies)
        .filter(deleted=False, source_missing_since__isnull=True)
        .filter(Q(paper__isnull=True) | Q(paper__deleted=False))
        .filter(Q(meeting__isnull=True) | Q(meeting__deleted=False))
    )


def public_files_of_paper(paper: OParlPaper) -> QuerySet[OParlFile]:
    """Öffentliche Dateien einer Vorlage, ohne Volltext geladen."""
    return _public_files([paper.body_id]).filter(paper=paper).defer("text_content", "raw_json").order_by("name")


def public_files_by_ids(bodies: Bodies, file_ids: Iterable[object]) -> dict[uuid.UUID, OParlFile]:
    """Öffentliche Dateien der Kommunen zu Kennungen (etwa Treffer der Suche), ohne Volltext; unbekannte fehlen."""
    ids = [pk for pk in (_uuid(value) for value in file_ids) if pk is not None]
    if not ids:
        return {}
    found = _public_files(bodies).filter(pk__in=ids).defer("text_content", "raw_json").select_related("paper")
    return {datei.pk: datei for datei in found}


def public_file_with_text(bodies: Bodies, file_id: object, *, max_chars: int = MAX_TEXT_CHARS) -> OParlFile | None:
    """
    Eine öffentliche Datei der Kommunen samt erkanntem Text; sonst ``None``. Den Text liest
    ``hub.ris.canonical.file_text``: höchstens ``max_chars`` (und nie mehr als ``MAX_TEXT_CHARS``) Zeichen vom Anfang,
    gekürzt in der Datenbank; ``text_content`` selbst ist nicht geladen. ``text_laenge`` nennt die Länge des
    gespeicherten Texts.
    """
    pk = _uuid(file_id)
    if not pk:
        return None
    dateien = (
        _public_files(bodies)
        .filter(pk=pk)
        .defer("text_content", "raw_json")
        .annotate(
            text_begrenzt=Substr("text_content", 1, max(1, min(max_chars, MAX_TEXT_CHARS))),
            text_laenge=Length("text_content"),
        )
    )
    return cast(OParlFile | None, dateien.select_related("paper").first())


def public_organizations(
    bodies: Bodies, text: str = "", *, on: date | None = None, include_ended: bool = False
) -> QuerySet[OParlOrganization]:
    """
    Nicht gelöschte, am Stichtag (Standard heute) bestehende Gremien der Kommunen, wahlweise mit ``text`` im Namen,
    nach Namen. ``include_ended`` nimmt aufgelöste Gremien dazu (Reiter „Alle“ der Gremienliste).
    """
    found = (organizations(bodies) if include_ended else active_organizations(bodies, on=on)).filter(deleted=False)
    if text:
        found = found.filter(Q(name__icontains=text) | Q(short_name__icontains=text))
    return found.order_by("name")


def public_organizations_named(bodies: Bodies, name: str) -> list[OParlOrganization]:
    """
    Gremien zu einem Namen aus einer Frage: genau gleich (auch Kurzname, ohne Groß-/Kleinschreibung), sonst
    höchstens zehn, deren Name ihn enthält. Bestehende Gremien zuerst, aufgelöste nur ohne Treffer.
    """
    name = name.strip()
    if not name:
        return []
    alle = organizations(bodies).filter(deleted=False)
    for found in (active_organizations(bodies).filter(deleted=False), alle):
        exact = list(found.filter(Q(name__iexact=name) | Q(short_name__iexact=name))[:10])
        if exact:
            return exact
        partial = list(found.filter(Q(name__icontains=name) | Q(short_name__icontains=name)).order_by("name")[:10])
        if partial:
            return partial
    return []


def search_public_persons(bodies: Bodies, name: str) -> QuerySet[OParlPerson]:
    """Personen der Kommunen mit laufendem Amt (Issue #1560), deren Name jedes Wort aus ``name`` enthält."""
    from insight_core.services.personen_sichtbarkeit import nur_oeffentliche

    found = nur_oeffentliche(persons(bodies))
    for word in name.split()[:4]:
        found = found.filter(Q(name__icontains=word) | Q(given_name__icontains=word) | Q(family_name__icontains=word))
    return found.order_by("family_name", "name")


def public_current_memberships(person: OParlPerson, *, on: date | None = None) -> QuerySet[OParlMembership]:
    """Laufende Mitgliedschaften einer Person in nicht gelöschten Gremien ihrer Kommune (Stichtag Standard heute)."""
    on = on or timezone.localdate()
    return (
        OParlMembership.objects.filter(person=person, deleted=False, organization__deleted=False)
        .filter(organization__body_id=person.body_id)
        .filter(Q(start_date__isnull=True) | Q(start_date__lte=on))
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=on))
        .select_related("organization")
        .order_by("organization__name")
    )


# =============================================================================
# Weg eines Vorgangs: verbundene Vorlagen, Federführung, Texte (Issue #1273)
# =============================================================================

#: OParl-Felder einer Vorlage mit Verweisen auf andere Vorlagen: übergeordnete Vorlage (etwa die Anfrage zu einer
#: Stellungnahme), Folgevorlagen (Stellungnahmen, Änderungsanträge, Ergänzungen) und sonst verwandte Vorlagen
VORLAGEN_VERWEISE: Final = ("superordinatedPaper", "subordinatedPaper", "relatedPaper")
#: Höchstens so viele verbundene Vorlagen je Feld (die Seite bleibt lesbar, die Abfrage klein)
MAX_VERBUNDENE_VORLAGEN: Final = 20


def oparl_references(raw: object, key: str) -> list[str]:
    """
    Kennungen (URLs) eines OParl-Verweisfelds aus den Rohdaten, in der Reihenfolge der Quelle und ohne Dubletten.

    Ein Feld ist eine Liste aus URLs oder eingebetteten Objekten mit ``id``; manche Systeme liefern einen einzelnen
    Wert statt einer Liste. Alles andere zählt nicht.
    """
    value = raw.get(key) if isinstance(raw, dict) else None
    values = value if isinstance(value, list) else [value]
    found: list[str] = []
    for item in values:
        reference = item.get("id") if isinstance(item, dict) else item
        if isinstance(reference, str) and reference.strip() and reference.strip() not in found:
            found.append(reference.strip())
    return found


def related_public_papers(paper: OParlPaper) -> dict[str, list[OParlPaper]]:
    """
    Verbundene Vorlagen laut OParl je Feld aus ``VORLAGEN_VERWEISE``, in einer Abfrage für alle Felder.

    Nur nicht gelöschte und nicht zurückgenommene Vorlagen derselben Kommune, ohne die Vorlage selbst, je Feld
    höchstens ``MAX_VERBUNDENE_VORLAGEN`` und nach Datum (ohne Datum zuletzt). Verweise auf Vorlagen, die nicht im
    Bestand liegen, fehlen. Felder ohne Treffer stehen mit leerer Liste da.
    """
    return related_public_papers_of([paper])[paper.pk]


def related_public_papers_of(papers: Sequence[OParlPaper]) -> dict[uuid.UUID, dict[str, list[OParlPaper]]]:
    """Wie ``related_public_papers`` für mehrere Vorlagen, je Vorlage; eine Abfrage (Kennzahlen, Issue #1769)."""
    per_paper: dict[uuid.UUID, dict[str, list[str]]] = {
        paper.pk: {key: oparl_references(paper.raw_json, key)[:MAX_VERBUNDENE_VORLAGEN] for key in VORLAGEN_VERWEISE}
        for paper in papers
    }
    wanted = {
        reference
        for paper in papers
        for references in per_paper[paper.pk].values()
        for reference in references
        if reference != paper.external_id
    }
    found: dict[str, OParlPaper] = {}
    if wanted:
        found = {
            other.external_id: other
            for other in public_papers({paper.body_id for paper in papers})
            .filter(external_id__in=list(wanted))
            .exclude(withdrawn_q())
            .defer("summary", "summary_einfach", "locations")
        }

    def _order(other: OParlPaper) -> tuple[bool, date]:
        return (other.date is None, other.date or date.min)

    def _related(paper: OParlPaper, references: list[str]) -> list[OParlPaper]:
        others = (found[reference] for reference in references if reference in found)
        return sorted((o for o in others if o.pk != paper.pk and o.body_id == paper.body_id), key=_order)

    return {
        paper.pk: {key: _related(paper, references) for key, references in per_paper[paper.pk].items()}
        for paper in papers
    }


#: Vorauswahl möglicher Anfragen in der Datenbank; die Entscheidung trifft ``insight_core.services.vorgang_weg``
_ANFRAGE_ART: Final = r"anfrage|einwohnerfrage|fragestunde"


def public_inquiry_candidates(bodies: Bodies, *, since: date) -> QuerySet[OParlPaper]:
    """
    Vorlagen ab ``since``, die eine Anfrage sein können: Die Art nennt eine Anfrage, oder sie fehlt und der Titel tut es
    (Issue #1769). Nicht gelöscht und nicht zurückgenommen, ohne die KI-Felder.
    """
    ohne_art = Q(paper_type__isnull=True) | Q(paper_type="")
    return (
        public_papers(bodies)
        .filter(date__gte=since)
        .filter(Q(paper_type__iregex=_ANFRAGE_ART) | (ohne_art & Q(name__iregex=_ANFRAGE_ART)))
        .exclude(withdrawn_q())
        .defer("summary", "summary_einfach", "locations", "finanzcheck")
        .order_by("pk")
    )


def organization_names_by_external_id(body_id: object, external_ids: Iterable[str]) -> dict[str, str]:
    """
    Namen nicht gelöschter Gremien und Organisationseinheiten einer Kommune zu OParl-Kennungen, etwa aus
    ``underDirectionOf``. Kennungen, die auf etwas anderes zeigen (manche Systeme nennen dort eine Person), und
    unbekannte fehlen; Personen geben wir so nie aus.
    """
    ids = [external_id for external_id in dict.fromkeys(external_ids) if external_id]
    pk = _uuid(body_id)
    if not ids or pk is None:
        return {}
    rows = (
        OParlOrganization.objects.filter(body_id=pk, external_id__in=ids, deleted=False)
        .exclude(name__isnull=True)
        .exclude(name="")
        .values_list("external_id", "name")
    )
    return {external_id: " ".join(name.split()) for external_id, name in rows if name}


def text_starts_of_files(file_ids: Iterable[object], *, max_chars: int) -> dict[uuid.UUID, str]:
    """
    Anfang des erkannten Texts ausgewählter Dateien je Primärschlüssel (höchstens ``max_chars`` Zeichen und nie mehr
    als ``MAX_TEXT_CHARS``, gekürzt in der Datenbank). Es gelten die Regeln der Vorgangsseiten
    (``visible_files_of_papers``); Dateien ohne Text stehen mit leerem Text da. Eine Abfrage nur für die genannten
    Dateien, ``text_content`` selbst ist nicht geladen.
    """
    ids = [pk for pk in (_uuid(value) for value in file_ids) if pk is not None]
    if not ids:
        return {}
    rows = (
        OParlFile.objects.filter(pk__in=ids, deleted=False, source_missing_since__isnull=True)
        .annotate(text_begrenzt=Substr("text_content", 1, max(1, min(max_chars, MAX_TEXT_CHARS))))
        .values_list("pk", "text_begrenzt")
    )
    return {pk: text or "" for pk, text in rows}


# =============================================================================
# Bürgerportal: Kommunenauswahl, Listen und Feeds (Issue #1593)
# =============================================================================
#
# Das Bürgerportal liest den Bestand über diese Fassade (Etappe 7 der Datendrehscheibe), auch solange sein Code noch
# in ``insight_core`` liegt; ``scripts/check_ris_access_ratchet.py`` zählt Direktzugriffe dort als K5b. Listen zeigen
# nur nicht gelöschte Einträge. Die Ausdrücke für ``annotate`` beziehen sich über ``OuterRef("pk")`` auf die Sitzung
# bzw. das Gremium der äußeren Abfrage.


def body_by_id(body_id: object) -> OParlBody | None:
    """Eine Kommune in jedem Zustand (auch gelöscht oder nicht gelistet), etwa die gewählte der Sitzung; sonst ``None``."""
    pk = _uuid(body_id)
    return OParlBody.objects.filter(pk=pk).first() if pk else None


def listed_body_by_id(body_id: object) -> OParlBody | None:
    """Eine gelistete Kommune zur Kennung; ``None`` bei ungültiger Kennung oder wenn sie nicht gelistet ist."""
    pk = _uuid(body_id)
    return OParlBody.objects.listed().filter(pk=pk).first() if pk else None


def listed_body_by_slug(slug: str) -> OParlBody | None:
    """Die gelistete Kommune mit genau diesem Kurznamen (Einstieg ``/insight/k/<slug>/``, Sitemap); sonst ``None``."""
    return OParlBody.objects.listed().filter(slug=slug).first() if slug else None


def body_id_by_reference(reference: str) -> uuid.UUID | None:
    """Kennung einer Kommune in jedem Zustand zu Kurzname (``slug``) oder Kennung; ``None``, wenn es keine gibt."""
    reference = reference.strip()
    if not reference:
        return None
    pk = _uuid(reference)
    kennung = (Q(slug=reference) | Q(pk=pk)) if pk else Q(slug=reference)
    return OParlBody.objects.filter(kennung).values_list("id", flat=True).first()


def bodies_of_sources(sources: QuerySet[OParlSource] | Iterable[OParlSource | uuid.UUID]) -> OParlBodyQuerySet:
    """Kommunen der Quellen in jedem Zustand; ``.listed()`` schränkt auf die gelisteten ein."""
    return OParlBody.objects.filter(source__in=sources)


def public_meetings(bodies: Bodies) -> QuerySet[OParlMeeting]:
    """Nicht gelöschte Sitzungen der Kommunen, auch abgesagte."""
    return meetings(bodies).filter(deleted=False)


def public_upcoming_meetings(bodies: Bodies, *, since: datetime | None = None) -> QuerySet[OParlMeeting]:
    """Nicht gelöschte, nicht abgesagte Sitzungen ab ``since`` (Standard: jetzt), nach Beginn sortiert."""
    return upcoming_meetings(bodies, since=since).filter(deleted=False)


def public_meetings_of_organizations(
    organizations: Organizations,
    *,
    starts_from: datetime | None = None,
    starts_until: datetime | None = None,
    starts_before: datetime | None = None,
    include_cancelled: bool = True,
) -> QuerySet[OParlMeeting]:
    """
    Nicht gelöschte Sitzungen, an denen mindestens eines der Gremien beteiligt ist, nach Beginn sortiert: ab
    ``starts_from`` und bis ``starts_until`` (beide einschließlich) bzw. vor ``starts_before`` (ausschließlich). Jede
    Sitzung einmal; ``DISTINCT`` nur bei mehreren Gremien, sonst liefe es über alle Spalten samt Rohdaten.
    """
    gremien = list(organizations)
    found = OParlMeeting.objects.filter(organizations__in=gremien, deleted=False)
    if starts_from is not None:
        found = found.filter(start__gte=starts_from)
    if starts_until is not None:
        found = found.filter(start__lte=starts_until)
    if starts_before is not None:
        found = found.filter(start__lt=starts_before)
    if not include_cancelled:
        found = found.filter(cancelled=False)
    if len(gremien) > 1:
        found = found.distinct()
    return found.order_by("start")


def meeting_with_organizations(meeting_id: object) -> OParlMeeting | None:
    """Eine Sitzung in jedem Zustand mit vorgeladenen Gremien (Sitzungsseite, Kalenderdatei); sonst ``None``."""
    pk = _uuid(meeting_id)
    return OParlMeeting.objects.filter(pk=pk).prefetch_related("organizations").first() if pk else None


def has_agenda() -> Exists:
    """Ausdruck je Sitzung: Gibt es Tagesordnungspunkte (ohne gelöschte, damit auch ohne zurückgenommene)?"""
    return Exists(OParlAgendaItem.objects.filter(meeting=OuterRef("pk"), deleted=False))


def meeting_has_agenda(meeting: OParlMeeting) -> bool:
    """Gibt es zur Sitzung Tagesordnungspunkte (wie die Sitzungsseite: ohne gelöschte)?"""
    return OParlAgendaItem.objects.filter(meeting=meeting, deleted=False).exists()


def _public_agenda_items_of_meeting() -> QuerySet[OParlAgendaItem]:
    return OParlAgendaItem.objects.filter(meeting=OuterRef("pk"), public=True, deleted=False)


def with_public_agenda(meetings: QuerySet[OParlMeeting]) -> QuerySet[OParlMeeting]:
    """Nur Sitzungen mit veröffentlichter Tagesordnung (mindestens ein öffentlicher, nicht gelöschter Punkt)."""
    return meetings.filter(Exists(_public_agenda_items_of_meeting()))


def with_agenda(meetings: QuerySet[OParlMeeting]) -> QuerySet[OParlMeeting]:
    """Nur Sitzungen, deren Tagesordnung vorliegt, auch wenn alle Punkte nichtöffentlich sind."""
    return meetings.filter(Exists(OParlAgendaItem.objects.filter(meeting=OuterRef("pk"), deleted=False)))


def public_agenda_items_titled(meetings: QuerySet[OParlMeeting], pattern: str) -> QuerySet[OParlAgendaItem]:
    """
    Öffentliche, nicht gelöschte Tagesordnungspunkte der Sitzungen, deren Titel zum regulären Ausdruck passt (Groß- und
    Kleinschreibung gleich), in ihrer Reihenfolge; geladen sind nur Sitzung, Nummer und Titel (Issue #2034).
    """
    return (
        OParlAgendaItem.objects.filter(
            meeting__in=meetings.order_by().values("pk"), public=True, deleted=False, name__iregex=pattern
        )
        .only("meeting_id", "number", "name", "public")
        .order_by("order", "number")
    )


def public_agenda_item_count() -> Coalesce:
    """Ausdruck je Sitzung: Zahl ihrer öffentlichen, nicht gelöschten Tagesordnungspunkte (0 ohne Punkte)."""
    zahl = _public_agenda_items_of_meeting().order_by().values("meeting").annotate(n=Count("pk")).values("n")[:1]
    return Coalesce(Subquery(zahl), 0)


def first_public_agenda_item_created() -> Subquery:
    """Ausdruck je Sitzung: Zeitpunkt, zu dem ihr erster öffentlicher Tagesordnungspunkt im Bestand ankam."""
    return Subquery(_public_agenda_items_of_meeting().order_by("created_at").values("created_at")[:1])


def recent_public_results(
    bodies: Bodies, *, since: datetime, until: datetime, exclude: Q | None = None
) -> QuerySet[OParlAgendaItem]:
    """
    Öffentliche Tagesordnungspunkte mit Ergebnis aus Sitzungen der Kommunen mit Beginn ab ``since`` und vor ``until``
    (Punkt und Sitzung nicht gelöscht und nicht zurückgenommen, Sitzung nicht abgesagt), neueste Sitzung zuerst, dann
    in der Reihenfolge der Tagesordnung. ``exclude`` lässt weitere Punkte aus, etwa Ergebnisse ohne Entscheidung. Jeder
    Punkt trägt ``gremium``, den alphabetisch ersten Gremiennamen seiner Sitzung (Unterabfrage über die Zuordnung).
    """
    gremien = OParlOrganization.objects.filter(meetings=OuterRef("meeting_id")).order_by("name")
    found = (
        OParlAgendaItem.objects.filter(
            meeting__body__in=bodies,
            meeting__deleted=False,
            meeting__cancelled=False,
            meeting__start__lt=until,
            meeting__start__gte=since,
            public=True,
            deleted=False,
        )
        .exclude(result__isnull=True)
        .exclude(result="")
    )
    if exclude is not None:
        found = found.exclude(exclude)
    return (
        found.exclude(withdrawn_q())
        .exclude(withdrawn_q("meeting"))
        .annotate(gremium=Subquery(gremien.values("name")[:1]))
        .select_related("meeting")
        .order_by("-meeting__start", "order", "number")
    )


def first_public_paper_of_agenda_items(external_ids: Iterable[str]) -> dict[str, OParlPaper]:
    """
    Je Tagesordnungspunkt (OParl-Kennung) die zuerst erfasste dort beratene Vorlage: ohne gelöschte und zurückgenommene
    Vorlagen und Beratungen, Bezug nur innerhalb der Quelle. Eine Abfrage; Punkte ohne Vorlage fehlen.
    """
    kennungen = [kennung for kennung in external_ids if kennung]
    if not kennungen:
        return {}
    beratungen = (
        OParlConsultation.objects.filter(
            agenda_item_external_id__in=kennungen, paper__isnull=False, paper__deleted=False
        )
        .filter(consultation_agenda_item_in_source())
        .exclude(withdrawn_q())
        .exclude(withdrawn_q("paper"))
        .select_related("paper")
        .order_by("pk")
    )
    ergebnis: dict[str, OParlPaper] = {}
    for beratung in beratungen:
        if beratung.paper is not None:
            ergebnis.setdefault(str(beratung.agenda_item_external_id), beratung.paper)
    return ergebnis


def recent_public_papers(bodies: Bodies, *, limit: int = 5) -> QuerySet[OParlPaper]:
    """Neueste nicht gelöschte Vorlagen der Kommunen (nach Datum, dann Anlage im RIS)."""
    return public_papers(bodies).order_by("-date", "-oparl_created")[:limit]


def public_paper_types(bodies: Bodies) -> QuerySet[OParlPaper, str | None]:
    """Arten der nicht gelöschten Vorlagen der Kommunen (``paper_type``) für den Filter der Liste, alphabetisch."""
    return (
        public_papers(bodies)
        .exclude(paper_type__isnull=True)
        .values_list("paper_type", flat=True)
        .distinct()
        .order_by("paper_type")
    )


def paper_by_id(paper_id: object) -> OParlPaper | None:
    """Eine Vorlage in jedem Zustand samt Kommune (der Aufrufer prüft die Rücknahme); sonst ``None``."""
    pk = _uuid(paper_id)
    return OParlPaper.objects.filter(pk=pk).select_related("body").first() if pk else None


def not_withdrawn_paper(paper_id: object) -> OParlPaper | None:
    """Eine Vorlage, die mandari Session nicht zurückgenommen hat (in der Quelle gelöschte zählen mit); sonst ``None``."""
    pk = _uuid(paper_id)
    if pk is None:
        return None
    return OParlPaper.objects.exclude(withdrawn_q()).filter(pk=pk).defer("raw_json").first()


def paper_ids_consulted_between(bodies: Bodies, start: datetime, end: datetime) -> QuerySet[OParlConsultation, Any]:
    """
    Kennungen der Vorlagen (``paper_id``) mit einer Beratung in einer nicht gelöschten Sitzung der Kommunen mit Beginn
    zwischen ``start`` und ``end`` (beide einschließlich), ohne zurückgenommene Beratungen und Vorlagen. Als
    Unterabfrage für ``pk__in``.
    """
    sitzungen = public_meetings(bodies).filter(start__gte=start, start__lte=end).values("external_id")
    return (
        OParlConsultation.objects.filter(meeting_external_id__in=sitzungen, paper__isnull=False)
        .filter(consultation_meeting_in_source())
        .exclude(withdrawn_q())
        .exclude(withdrawn_q("paper"))
        .values("paper_id")
    )


def public_organization(bodies: Bodies, organization_id: object) -> OParlOrganization | None:
    """Ein nicht gelöschtes Gremium der Kommunen; ``None`` bei ungültiger Kennung oder wenn es das dort nicht gibt."""
    pk = _uuid(organization_id)
    return organizations(bodies).filter(pk=pk, deleted=False).first() if pk else None


def organization_by_id(organization_id: object) -> OParlOrganization | None:
    """Ein Gremium in jedem Zustand samt Kommune (der Aufrufer prüft die Rücknahme); sonst ``None``."""
    pk = _uuid(organization_id)
    return OParlOrganization.objects.filter(pk=pk).select_related("body").first() if pk else None


def not_withdrawn_organization(organization_id: object) -> OParlOrganization | None:
    """Ein Gremium, das mandari Session nicht zurückgenommen hat (in der Quelle gelöschte zählen mit); sonst ``None``."""
    pk = _uuid(organization_id)
    if pk is None:
        return None
    return OParlOrganization.objects.exclude(withdrawn_q()).filter(pk=pk).defer("raw_json").first()


def organizations_by_ids(organization_ids: Iterable[object]) -> QuerySet[OParlOrganization]:
    """Gremien zu Kennungen (etwa die Fraktionen einer Personenliste), nach Namen; unbekannte fehlen."""
    ids = [pk for pk in (_uuid(value) for value in organization_ids) if pk is not None]
    return OParlOrganization.objects.filter(pk__in=ids).order_by("name")


def public_organizations_with_meetings(bodies: Bodies) -> QuerySet[OParlOrganization]:
    """
    Nicht gelöschte Gremien der Kommunen (auch aufgelöste) mit mindestens einer nicht gelöschten Sitzung, nach Namen;
    ``meeting_count`` zählt diese Sitzungen (Auswahl im Kalender-Abo und im Sitzungsplan).
    """
    return (
        organizations(bodies)
        .filter(deleted=False)
        .annotate(meeting_count=Count("meetings", filter=Q(meetings__deleted=False)))
        .filter(meeting_count__gt=0)
        .order_by("name")
    )


def next_meeting_start(now: datetime) -> Subquery:
    """Ausdruck je Gremium: Beginn seiner nächsten nicht abgesagten, nicht gelöschten Sitzung ab ``now``."""
    return Subquery(
        OParlMeeting.objects.filter(organizations=OuterRef("pk"), start__gte=now, cancelled=False, deleted=False)
        .order_by("start")
        .values("start")[:1]
    )


def last_meeting_start(now: datetime) -> Subquery:
    """Ausdruck je Gremium: Beginn seiner letzten nicht gelöschten Sitzung vor ``now``."""
    return Subquery(
        OParlMeeting.objects.filter(organizations=OuterRef("pk"), start__lt=now, deleted=False)
        .order_by("-start")
        .values("start")[:1]
    )


def has_public_meetings() -> Exists:
    """Ausdruck je Gremium: Hat es mindestens eine nicht gelöschte Sitzung?"""
    return Exists(OParlMeeting.objects.filter(organizations=OuterRef("pk"), deleted=False))


def current_member_count(on: date, *, exclude: Q | None = None) -> Coalesce:
    """
    Ausdruck je Gremium: Zahl der nicht gelöschten Mitgliedschaften ohne Ende oder mit Ende ab ``on``; ``exclude``
    lässt Mitgliedschaften aus, etwa Test- und Systemkonten des RIS.
    """
    laufende = OParlMembership.objects.filter(organization=OuterRef("pk"), deleted=False).filter(
        Q(end_date__isnull=True) | Q(end_date__gte=on)
    )
    if exclude is not None:
        laufende = laufende.exclude(exclude)
    zahl = laufende.order_by().values("organization").annotate(n=Count("pk")).values("n")[:1]
    return Coalesce(Subquery(zahl), 0)


def public_person(bodies: Bodies, person_id: object) -> OParlPerson | None:
    """Eine Person der Kommunen mit laufendem Amt (Issue #1560); sonst ``None``, auch bei ungültiger Kennung."""
    from insight_core.services.personen_sichtbarkeit import nur_oeffentliche

    pk = _uuid(person_id)
    return nur_oeffentliche(persons(bodies).filter(pk=pk)).first() if pk else None


# =============================================================================
# Bürgerportal: Dienste und Befehle (Issue #1593)
# =============================================================================
#
# Zweiter Schritt der Etappe 7: Auch die Dienste und Befehle des Bürgerportals (Zahlen, Liste der Entscheidungen,
# Feeds, Sitemaps, Indexierung, Abos, Ratsfragen) lesen nur über die Fassade; K5b ist damit null. Die Abfragen sind
# unverändert aus den Diensten übernommen. Was das Portal zeigt (Formalien, Gremiengruppen, Abo-Treffer), entscheidet
# weiter das Portal; hier steht nur, welche Zeilen des Bestands dazu gehören. Ausdrücke für ``annotate`` und
# ``filter`` beziehen sich über ``OuterRef`` auf die Zeile der äußeren Abfrage.


def public_persons(bodies: Bodies | None = None) -> QuerySet[OParlPerson]:
    """Personen mit laufendem Amt (Issue #1560), die das Portal zeigt; ohne ``bodies`` die aller Kommunen."""
    from insight_core.services.personen_sichtbarkeit import nur_oeffentliche

    return nur_oeffentliche(OParlPerson.objects.all() if bodies is None else persons(bodies))


def existing_persons(bodies: Bodies) -> QuerySet[OParlPerson]:
    """Nicht gelöschte Personen der Kommunen, auch ohne laufendes Amt (Ratsfragen prüfen das Mandat selbst)."""
    return persons(bodies).filter(deleted=False)


def existing_persons_by_ids(person_ids: Iterable[object]) -> QuerySet[OParlPerson]:
    """Nicht gelöschte Personen zu den Kennungen, ungültige Kennungen fallen weg."""
    ids = [pk for pk in (_uuid(value) for value in person_ids) if pk is not None]
    return OParlPerson.objects.filter(id__in=ids, deleted=False)


def person_by_id(person_id: object) -> OParlPerson | None:
    """Eine Person in jedem Zustand (die Personenseite zeigt Zurückgenommenes selbst als solches an); sonst ``None``."""
    pk = _uuid(person_id)
    return OParlPerson.objects.filter(pk=pk).first() if pk else None


def body_by_slug(slug: str) -> OParlBody | None:
    """Eine Kommune in jedem Zustand mit genau diesem Kurznamen (``slug``); sonst ``None``."""
    return OParlBody.objects.filter(slug=slug).first() if slug else None


def existing_meetings_by_ids(meeting_ids: Iterable[object]) -> QuerySet[OParlMeeting]:
    """Nicht gelöschte Sitzungen zu den Kennungen, ungültige Kennungen fallen weg."""
    ids = [pk for pk in (_uuid(value) for value in meeting_ids) if pk is not None]
    return OParlMeeting.objects.filter(id__in=ids, deleted=False)


def papers_by_ids(paper_ids: Iterable[object]) -> QuerySet[OParlPaper]:
    """Vorlagen in jedem Zustand zu den Kennungen (auch gelöschte, zum Prüfen gespeicherter Hinweise)."""
    ids = [pk for pk in (_uuid(value) for value in paper_ids) if pk is not None]
    return OParlPaper.objects.filter(pk__in=ids)


def papers_with_summary(paper_ids: Iterable[object]) -> QuerySet[OParlPaper]:
    """Vorlagen zu den Kennungen, die eine gespeicherte Zusammenfassung haben (Vorschau in Listen und Suche)."""
    ids = [pk for pk in (_uuid(value) for value in paper_ids) if pk is not None]
    return OParlPaper.objects.filter(pk__in=ids, summary__isnull=False)


def public_papers_named_since(bodies: Bodies, text: str, *, since: datetime) -> QuerySet[OParlPaper]:
    """
    Nicht gelöschte Vorlagen der Kommunen, die seit ``since`` im Bestand angekommen sind und ``text`` im Namen oder in
    der Nummer tragen (Stichwort-Abos, wenn der Suchindex nicht erreichbar ist).
    """
    return (
        public_papers(bodies)
        .filter(created_at__gte=since)
        .filter(Q(name__icontains=text) | Q(reference__icontains=text))
    )


def listed_body_ids() -> list[uuid.UUID]:
    """Kennungen der gelisteten Kommunen, nach Kennung sortiert (Sitemaps, IndexNow)."""
    return list(OParlBody.objects.listed().order_by("id").values_list("id", flat=True))


def listed_bodies_with_slug() -> OParlBodyQuerySet:
    """Gelistete Kommunen mit Kurznamen (``slug``), also mit eigener Stadtseite ``/insight/k/<slug>/``; unsortiert."""
    return OParlBody.objects.listed().exclude(slug__isnull=True).exclude(slug="")


def location_address(external_id: str) -> OParlLocation | None:
    """Anschrift eines nicht gelöschten Orts zur OParl-Kennung (nur Anschrift, Raum und Beschreibung); sonst ``None``."""
    if not external_id:
        return None
    return (
        OParlLocation.objects.filter(external_id=external_id, deleted=False)
        .only("street_address", "postal_code", "locality", "room", "description")
        .first()
    )


def current_legislative_term_start(body: OParlBody | uuid.UUID, on: date) -> date | None:
    """
    Beginn der am Stichtag laufenden Wahlperiode der Kommune: die jüngste nicht gelöschte Wahlperiode mit Beginn
    spätestens ``on``, eigene und geteilte (``OParlLegislativeTerm.of_body``); ``None`` ohne Angabe. Eine Abfrage.
    """
    body_id = body.pk if isinstance(body, OParlBody) else body
    return (
        OParlLegislativeTerm.objects.filter(
            OParlLegislativeTerm.of_body(body_id), deleted=False, start_date__isnull=False, start_date__lte=on
        )
        .order_by("-start_date")
        .values_list("start_date", flat=True)
        .first()
    )


# -----------------------------------------------------------------------------
# Zahlen der Startseite und der offenen Zahlen (``/api/stats/``)
# -----------------------------------------------------------------------------


def public_counts_by_body(kind: str) -> dict[str, int]:
    """
    Nicht gelöschte Vorlagen (``papers``), Gremien (``organizations``) oder Sitzungen (``meetings``) bzw. Personen mit
    laufendem Amt (``persons``) je Kommune; Schlüssel ist die Kennung der Kommune als Text. Eine Abfrage über die
    ganze Tabelle.
    """
    bestand: QuerySet[Any]
    if kind == "persons":
        bestand = public_persons()
    elif kind == "papers":
        bestand = OParlPaper.objects.filter(deleted=False)
    elif kind == "organizations":
        bestand = OParlOrganization.objects.filter(deleted=False)
    elif kind == "meetings":
        bestand = OParlMeeting.objects.filter(deleted=False)
    else:
        raise ValueError(f"Unbekannte Art: {kind}")
    rows = bestand.values("body").annotate(n=Count("id"))
    return {str(row["body"]): int(row["n"]) for row in rows}


def listed_totals() -> dict[str, int]:
    """
    Gremien, Personen mit laufendem Amt, Sitzungen, Vorlagen und Dateien ohne gelöschte, über die Kommunen der
    Kommunenauswahl: Nicht gelistete (etwa die Demo-Kommune) zählen nicht mit, sonst wiche die Summe von der
    angezeigten Liste ab.
    """
    return {
        "organizations": OParlOrganization.objects.filter(deleted=False).exclude(body__is_listed=False).count(),
        "persons": public_persons().exclude(body__is_listed=False).count(),
        "meetings": OParlMeeting.objects.filter(deleted=False).exclude(body__is_listed=False).count(),
        "papers": OParlPaper.objects.filter(deleted=False).exclude(body__is_listed=False).count(),
        "files": OParlFile.objects.filter(deleted=False).exclude(body__is_listed=False).count(),
    }


def body_totals(body: OParlBody) -> dict[str, int]:
    """Gremien, Personen mit laufendem Amt, Sitzungen, Vorlagen und Dateien einer Kommune, ohne gelöschte."""
    return {
        "organizations": OParlOrganization.objects.filter(body=body, deleted=False).count(),
        "persons": public_persons([body]).count(),
        "meetings": OParlMeeting.objects.filter(body=body, deleted=False).count(),
        "papers": OParlPaper.objects.filter(body=body, deleted=False).count(),
        "files": OParlFile.objects.filter(paper__body=body, deleted=False).count(),
    }


# -----------------------------------------------------------------------------
# Sitemaps und Indexierung (Issues #914, #1145)
# -----------------------------------------------------------------------------


def has_extracted_text() -> Exists:
    """Ausdruck je Vorlage: Hat sie eine nicht gelöschte Datei mit ausgelesenem Text?"""
    return Exists(OParlFile.objects.filter(paper=OuterRef("pk"), deleted=False, text_extraction_status="completed"))


def has_current_membership(on: date, *, exclude: Q | None = None) -> Exists:
    """
    Ausdruck je Person: Hat sie am Stichtag eine laufende Mitgliedschaft (nicht gelöscht, in einem nicht gelöschten
    Gremium, ohne Ende oder mit Ende ab ``on``)? ``exclude`` lässt Mitgliedschaften aus, etwa Zugänge zum RIS.
    """
    laufende = OParlMembership.objects.filter(
        Q(end_date__isnull=True) | Q(end_date__gte=on),
        person=OuterRef("pk"),
        deleted=False,
        organization__deleted=False,
    )
    if exclude is not None:
        laufende = laufende.exclude(exclude)
    return Exists(laufende)


# -----------------------------------------------------------------------------
# Ratsfragen: Mitgliedschaften, die das Portal zeigt
# -----------------------------------------------------------------------------


def visible_memberships() -> QuerySet[OParlMembership]:
    """
    Sichtbare Mitgliedschaften: ohne gelöschte Mitgliedschaften und Gremien und ohne von mandari Session
    zurückgenommene Gremien (Issue #841). Laufzeit und Art des Gremiums prüft der Aufrufer.
    """
    return OParlMembership.objects.filter(deleted=False, organization__deleted=False).exclude(
        withdrawn_q("organization")
    )


def visible_memberships_of(person: OParlPerson | uuid.UUID | OuterRef | None) -> QuerySet[OParlMembership]:
    """Sichtbare Mitgliedschaften einer Person (Objekt, Kennung oder ``OuterRef("pk")``); ohne Person keine."""
    return visible_memberships().filter(person=person)


def not_withdrawn_entries(kind: str) -> QuerySet[Any]:
    """
    Vorlagen (``paper``), Sitzungen (``meeting``), Gremien (``organization``) oder Personen (``person``) ohne das, was
    mandari Session zurückgenommen hat; in der Quelle gelöschte bleiben (Merkliste des Bürgerportals).
    """
    modelle: dict[str, Any] = {
        "paper": OParlPaper,
        "meeting": OParlMeeting,
        "organization": OParlOrganization,
        "person": OParlPerson,
    }
    if kind not in modelle:
        raise ValueError(f"Unbekannte Art: {kind}")
    return cast("QuerySet[Any]", modelle[kind].objects.exclude(withdrawn_q()))


# -----------------------------------------------------------------------------
# Beschlüsse: Liste der Entscheidungen (Issue #1270) und Beschluss-Feeds
# -----------------------------------------------------------------------------

_MEETING_ORGANIZATION = OParlMeeting.organizations.through


def public_results_between(body: OParlBody, *, start: datetime, end: datetime) -> QuerySet[OParlAgendaItem]:
    """
    Öffentliche, nicht gelöschte Tagesordnungspunkte mit Ergebnis aus nicht gelöschten, nicht abgesagten Sitzungen
    der Kommune mit Beginn zwischen ``start`` und ``end`` (beide einschließlich), unsortiert. Grundlage der Liste der
    Entscheidungen; Formalien und Auswahl filtert das Portal.
    """
    return (
        OParlAgendaItem.objects.filter(
            meeting__body=body,
            meeting__deleted=False,
            meeting__cancelled=False,
            meeting__start__gte=start,
            meeting__start__lte=end,
            public=True,
            deleted=False,
        )
        .exclude(result__isnull=True)
        .exclude(result="")
    )


def public_results_for_feed(
    body: OParlBody, *, start: datetime, end: datetime, organization: OParlOrganization | None = None
) -> QuerySet[OParlAgendaItem]:
    """
    Öffentliche Tagesordnungspunkte mit Ergebnis in Sitzungen der Kommune mit Beginn zwischen ``start`` und ``end``
    (beide einschließlich), neueste Sitzung zuerst; ohne gelöschte (und damit ohne von Session zurückgenommene) Punkte
    und Sitzungen, mit ``organization`` nur dessen Sitzungen. Sitzung und Gremien vorgeladen, ohne Rohdaten.
    """
    punkte = OParlAgendaItem.objects.filter(
        meeting__body=body,
        meeting__deleted=False,
        meeting__start__lte=end,
        meeting__start__gte=start,
        deleted=False,
        public=True,
        result__gt="",
    )
    if organization is not None:
        punkte = punkte.filter(meeting__organizations=organization)
    return (
        punkte.select_related("meeting")
        .prefetch_related("meeting__organizations")
        .defer("raw_json", "roll_call")
        .order_by("-meeting__start", "order", "number")
    )


def consults_paper(
    *, paper_type_regex: str | None = None, paper_ids: QuerySet[Any] | Iterable[object] | None = None
) -> Exists:
    """
    Ausdruck je Tagesordnungspunkt (``OuterRef("external_id")``): Wird dort eine Vorlage beraten, deren Art auf
    ``paper_type_regex`` passt (ohne Groß-/Kleinschreibung) bzw. die unter ``paper_ids`` ist (Kennungen oder eine
    Unterabfrage)?
    """
    bedingungen: dict[str, Any] = {}
    if paper_type_regex is not None:
        bedingungen["paper__paper_type__iregex"] = paper_type_regex
    if paper_ids is not None:
        bedingungen["paper_id__in"] = paper_ids
    return Exists(OParlConsultation.objects.filter(agenda_item_external_id=OuterRef("external_id"), **bedingungen))


def meeting_ids_of_organizations(organization_ids: Iterable[object]) -> QuerySet[Any]:
    """Unterabfrage: Kennungen der Sitzungen, an denen eines der Gremien beteiligt ist (für ``meeting_id__in``)."""
    return _MEETING_ORGANIZATION.objects.filter(oparlorganization_id__in=list(organization_ids)).values(
        "oparlmeeting_id"
    )


def organization_ids_meeting_between(body: OParlBody, *, start: datetime, end: datetime) -> set[uuid.UUID]:
    """Kennungen der Gremien mit einer nicht gelöschten Sitzung der Kommune zwischen ``start`` und ``end``. Eine Abfrage."""
    return set(
        _MEETING_ORGANIZATION.objects.filter(
            oparlmeeting__body=body,
            oparlmeeting__deleted=False,
            oparlmeeting__start__gte=start,
            oparlmeeting__start__lte=end,
        )
        .values_list("oparlorganization_id", flat=True)
        .distinct()
    )


def organization_ids_of_meetings(meeting_ids: Iterable[object]) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """Paare (Sitzung, Gremium) für die Sitzungen, in der Reihenfolge der Datenbank. Eine Abfrage."""
    return list(
        _MEETING_ORGANIZATION.objects.filter(oparlmeeting_id__in=list(meeting_ids)).values_list(
            "oparlmeeting_id", "oparlorganization_id"
        )
    )


def meetings_of_agenda_items(agenda_items: QuerySet[OParlAgendaItem]) -> QuerySet[OParlMeeting]:
    """Sitzungen der Punkte, neueste zuerst, nur mit Kennung, Beginn und Name (zum Blättern nach Sitzungen)."""
    return (
        OParlMeeting.objects.filter(pk__in=agenda_items.values("meeting_id"))
        .order_by("-start", "pk")
        .only("id", "start", "name")
    )


def paper_rows_of_agenda_items(external_ids: Iterable[str]) -> dict[str, list[dict[str, Any]]]:
    """
    Beratene Vorlagen je Tagesordnungspunkt (OParl-Kennung) als Zeilen mit ``paper_id``, Name, Nummer, Art, Kennung
    der Quelle und übergeordneter Vorlage (``paper__raw_json__superordinatedPaper``): wie die Sitzungsseite
    (``papers_of_agenda_items``) ohne zurückgenommene Beratungen und Vorlagen, Bezug nur innerhalb der Quelle, je
    Punkt nach Nummer und jede Vorlage einmal. Eine Abfrage; Punkte ohne Vorlage fehlen.
    """
    kennungen = [kennung for kennung in external_ids if kennung]
    if not kennungen:
        return {}
    zeilen = (
        OParlConsultation.objects.filter(agenda_item_external_id__in=kennungen, paper__isnull=False)
        .filter(consultation_agenda_item_in_source())
        .exclude(withdrawn_q())
        .exclude(withdrawn_q("paper"))
        .order_by("paper__reference", "paper__name", "paper_id")
        .values(
            "agenda_item_external_id",
            "paper_id",
            "paper__name",
            "paper__reference",
            "paper__paper_type",
            "paper__external_id",
            "paper__raw_json__superordinatedPaper",
        )
    )
    je_punkt: dict[str, list[dict[str, Any]]] = {}
    for zeile in zeilen:
        liste = je_punkt.setdefault(zeile["agenda_item_external_id"] or "", [])
        if all(v["paper_id"] != zeile["paper_id"] for v in liste):
            liste.append(dict(zeile))
    return je_punkt


# =============================================================================
# Work: Recherche, Sitzungsvorbereitung und Gremien der Mitglieder (Issue #1590)
# =============================================================================
#
# Work liest den Bestand nur über diese Fassade und ``hub.ris.recherche`` (Seiten der Recherche): ohne Modelle zur
# Laufzeit, ohne eigene Filter auf Ergebnissen der Fassade (Kennzahl K5, ``apps/work/tests/test_ris_nur_ueber_fassade.py``).
# Anders als das Bürgerportal zeigt Work auch in der Quelle gelöschte Einträge und lässt nur aus, was mandari Session
# zurückgenommen hat; das entscheiden die Funktionen hier. Ausdrücke für ``annotate`` beziehen sich über
# ``OuterRef("pk")`` auf das Gremium bzw. die Person der äußeren Abfrage.


def meetings_of_each_organization() -> QuerySet[OParlMeeting]:
    """Sitzungen des Gremiums der äußeren Abfrage (``OuterRef("pk")``), für ``Exists`` und ``Subquery`` je Gremium."""
    return OParlMeeting.objects.filter(organizations=OuterRef("pk"))


def memberships_of_each_person() -> QuerySet[OParlMembership]:
    """Mitgliedschaften der Person der äußeren Abfrage (``OuterRef("pk")``), für ``Subquery`` je Person."""
    return OParlMembership.objects.filter(person=OuterRef("pk"))


def organizations_for_labels() -> QuerySet[OParlOrganization]:
    """Gremien nur mit Kennung, Name und Kurzname, zum Vorladen an Sitzungen (``Prefetch``), ohne Rohdaten."""
    return OParlOrganization.objects.only("id", "name", "short_name")


def agenda_items_in_bodies(bodies: Bodies) -> QuerySet[OParlAgendaItem]:
    """Tagesordnungspunkte der Sitzungen dieser Kommunen."""
    return OParlAgendaItem.objects.filter(meeting__body__in=bodies)


def agenda_item_by_id(agenda_item_id: object) -> OParlAgendaItem | None:
    """Ein Tagesordnungspunkt in jedem Zustand über alle Kommunen; ``None`` bei ungültiger oder unbekannter Kennung."""
    pk = _uuid(agenda_item_id)
    return OParlAgendaItem.objects.filter(pk=pk).first() if pk else None


def consultations_of_agenda_items(external_ids: Iterable[str]) -> QuerySet[OParlConsultation]:
    """
    Beratungen mit Vorlage unter diesen Tagesordnungspunkten (OParl-Kennungen); der Punkt gehört zur Quelle der
    Beratung (``consultation_agenda_item_in_source``).
    """
    return OParlConsultation.objects.filter(agenda_item_external_id__in=list(external_ids), paper__isnull=False).filter(
        consultation_agenda_item_in_source()
    )


def first_consultation_of_agenda_item(external_id: str) -> OParlConsultation | None:
    """
    Erste Beratung mit Vorlage unter einem Tagesordnungspunkt (kleinste Kennung), Vorlage mitgeladen. Dieselbe
    Reihenfolge wie ``preparation_papers_of_agenda_items``: Die Diskussion eines TOPs hängt an der Vorlage, die die Seite
    zuerst zeigt (Issue #1697).
    """
    return consultations_of_agenda_items([external_id]).select_related("paper").order_by("pk").first()


def consultations_at_other_agenda_items(
    paper_ids: Iterable[object], agenda_item_external_ids: Iterable[str]
) -> QuerySet[OParlConsultation]:
    """
    Beratungen dieser Vorlagen unter anderen Tagesordnungspunkten als den genannten (OParl-Kennungen), nur mit Punkt
    aus der Quelle der Beratung: wo dieselbe Vorlage sonst noch beraten wird.
    """
    return (
        OParlConsultation.objects.filter(paper_id__in=list(paper_ids))
        .filter(consultation_agenda_item_in_source())
        .exclude(agenda_item_external_id__isnull=True)
        .exclude(agenda_item_external_id="")
        .exclude(agenda_item_external_id__in=list(agenda_item_external_ids))
    )


def consultations_for_agenda_items(
    external_ids: Iterable[str], named: Iterable[str] = ()
) -> QuerySet[OParlConsultation]:
    """
    Beratungen unter diesen Tagesordnungspunkten (OParl-Kennungen, Punkt aus der Quelle der Beratung) und als Rückfall
    die Beratungen ``named``, die Punkte selbst nennen (``consultations_named_by_agenda_items``, Issue #1523). Eine
    Abfrage; die Bindung des Rückfalls an die Quelle des einzelnen Punkts prüft der Aufrufer (``agenda_item_sources``).
    """
    ids = list(external_ids)
    bedingung = Q(agenda_item_external_id__in=ids) & Q(consultation_agenda_item_in_source())
    refs = list(named)
    if refs:
        bedingung |= consultations_named_by_agenda_items(refs, ids)
    return OParlConsultation.objects.filter(bedingung)


def consultations_of_papers(paper_ids: Iterable[object]) -> QuerySet[OParlConsultation]:
    """Nicht gelöschte Beratungen mehrerer Vorlagen in einer Abfrage."""
    return OParlConsultation.objects.filter(paper_id__in=list(paper_ids), deleted=False)


def consultation_counts(paper_ids: Iterable[object]) -> dict[uuid.UUID, int]:
    """Zahl aller Beratungen je Vorlage (auch gelöschter); Vorlagen ohne Beratung mit 0. Eine Abfrage."""
    ids = [pk for pk in (_uuid(value) for value in paper_ids) if pk is not None]
    if not ids:
        return {}
    rows = OParlPaper.objects.filter(pk__in=ids).annotate(anzahl=Count("consultations")).values_list("pk", "anzahl")
    return {pk: int(anzahl) for pk, anzahl in rows}


def file_in_bodies(bodies: Bodies, file_id: object) -> OParlFile | None:
    """
    Eine Datei dieser Kommunen (an der Kommune, an einer Vorlage oder an einer Sitzung dort) ohne Volltext und
    Rohdaten; ``None`` bei ungültiger Kennung oder wenn es sie dort nicht gibt.
    """
    pk = _uuid(file_id)
    if pk is None:
        return None
    return (
        OParlFile.objects.filter(Q(body__in=bodies) | Q(paper__body__in=bodies) | Q(meeting__body__in=bodies))
        .filter(pk=pk)
        .defer("text_content", "raw_json")
        .distinct()
        .first()
    )


def consultations_of_paper_at_agenda_items(paper: OParlPaper) -> QuerySet[OParlConsultation]:
    """
    Beratungsfolge einer Vorlage (ohne zurückgenommene Beratungen), nur Beratungen unter einem Tagesordnungspunkt aus
    der Quelle der Beratung: wo die Vorlage beraten wird, etwa für den Rats-TOP eines Fraktions-TOPs.
    """
    return (
        consultations_of_paper(paper)
        .exclude(agenda_item_external_id__isnull=True)
        .exclude(agenda_item_external_id="")
        .filter(consultation_agenda_item_in_source())
    )


# -----------------------------------------------------------------------------
# Work: Sitzungsliste, Kalender und Vorlagen der Sitzungsvorbereitung (Issue #1590)
# -----------------------------------------------------------------------------
#
# Die Sitzungsvorbereitung zeigt jede Sitzung der Kommunen, auch zurückgenommene: An ihnen hängen Vorbereitung,
# Positionen und Redebeiträge der Organisation.

#: Zeitfilter der Sitzungsliste in der Vorbereitung
KOMMENDE: Final = "upcoming"
VERGANGENE: Final = "past"


def preparation_meetings(
    bodies: Bodies, time_filter: str, now: datetime, *, horizon: timedelta, limit: int
) -> list[OParlMeeting]:
    """
    Sitzungen der Kommunen für die Liste der Vorbereitung, mit Gremien: kommende (ab zwei Stunden vor ``now``, nach
    Beginn) bzw. vergangene (neueste zuerst) innerhalb von ``horizon``, sonst alle (neueste zuerst); höchstens
    ``limit``.
    """
    found = meetings(bodies).prefetch_related("organizations")
    if time_filter == KOMMENDE:
        found = found.filter(start__gte=now - timedelta(hours=2), start__lte=now + horizon).order_by("start")
    elif time_filter == VERGANGENE:
        found = found.filter(start__lt=now, start__gte=now - horizon).order_by("-start")
    else:
        found = found.order_by("-start")
    return list(found[:limit])


def meetings_between(bodies: Bodies, start: datetime, end: datetime) -> QuerySet[OParlMeeting]:
    """Sitzungen der Kommunen in einem Zeitfenster (beide Grenzen eingeschlossen), mit Gremien, etwa für den Kalender."""
    return meetings(bodies).filter(start__gte=start, start__lte=end).prefetch_related("organizations")


def calendar_meetings(
    bodies: Bodies, start: datetime, end: datetime, committees: Iterable[object] = ()
) -> tuple[QuerySet[OParlMeeting], QuerySet[OParlMeeting] | None]:
    """
    Sitzungen der Kommunen im Zeitfenster für den Kalender, nach Beginn: (Sitzungen der Gremien ``committees``,
    übrige Sitzungen), jede Art eine eigene Abfrage. Ohne Gremien alle Sitzungen und ``None``.

    Zu einem Gremium gehört eine Sitzung, die ihm zugeordnet ist oder (ohne Zuordnung) seine Adresse an erster oder
    zweiter Stelle im Rohdatensatz nennt, so wie ``OParlMeeting.get_display_name`` die Gremien liest.
    """
    alle = meetings_between(bodies, start, end).order_by("start", "pk")
    ids = list(committees)
    if not ids:
        return alle, None
    bedingung = Q(organizations__in=ids)
    adressen = list(organization_external_ids(ids))
    if adressen:
        bedingung |= Q(raw_json__organization__0__in=adressen) | Q(raw_json__organization__1__in=adressen)
    eigene = alle.filter(bedingung).distinct()
    return eigene, alle.exclude(pk__in=eigene.values("pk"))


def organization_labels_by_external_id(external_ids: Iterable[str]) -> QuerySet[OParlOrganization]:
    """Gremien zu OParl-Kennungen nur mit Kennung, Adresse, Name und Kurzname (Beschriftung), ohne Rohdaten."""
    return organizations_by_external_id(external_ids).only("id", "external_id", "name", "short_name")


def committee_choices(bodies: Bodies) -> list[dict[str, Any]]:
    """
    Ausschüsse der Kommunen als ``{"id", "name"}`` nach Namen, etwa für ein Auswahlfeld.

    OParl kennt als ``organizationType`` nur „Gremium“; die Art steht in ``classification``. Ältere Spiegelungen eines
    Session-Mandanten tragen noch dessen Schlüssel ``committee``.
    """
    rows = (
        organizations(bodies)
        .filter(Q(organization_type__icontains="committee") | Q(classification__iexact="Ausschuss"))
        .order_by("name")
        .values("id", "name")
    )
    return [dict(row) for row in rows]


def preparation_papers_of_agenda_items(agenda_items: list[OParlAgendaItem]) -> dict[Any, list[OParlPaper]]:
    """
    Vorlagen je Tagesordnungspunkt für die Sitzungsvorbereitung: ``{agenda_item.id: [OParlPaper, …]}`` für alle Punkte
    einer Sitzung in wenigen Abfragen. Jede Vorlage trägt ``_prefetched_consultation_count`` (Zahl ihrer Beratungen)
    und ihre Dateien ohne Volltext und Rohdaten.

    Über den Rückverweis der Beratung auf den Punkt, als Rückfall über die Beratung, die der Punkt selbst nennt
    (Issue #1523); der Rückfall gilt nur für Beratungen aus der Quelle des Punkts, der sie nennt.
    """
    if not agenda_items:
        return {}
    external_ids = [item.external_id for item in agenda_items if item.external_id]
    if not external_ids:
        return {}

    tops_of_named: dict[str, list[str]] = {}
    for item in agenda_items:
        if item.external_id and (ref := agenda_item_consultation_reference(item)) is not None:
            tops_of_named.setdefault(ref, []).append(item.external_id)
    source_of_top: dict[str, Any] = agenda_item_sources(external_ids) if tops_of_named else {}
    consultations = (
        consultations_for_agenda_items(external_ids, tops_of_named)
        .annotate(source_of_body=F("body__source_id"))
        .select_related("paper")
        .prefetch_related(Prefetch("paper__files", queryset=files_without_text()), "paper__consultations")
    )
    paper_ids = {consultation.paper.id for consultation in consultations if consultation.paper}
    counts = consultation_counts(paper_ids)

    papers_by_ext_id: dict[str, list[OParlPaper]] = {}
    # Feste Reihenfolge wie ``get_primary_paper_for_item`` (work.meetings.selectors): zuerst Beratungen unter dem
    # Punkt, je nach Kennung. Die erste Vorlage ist dann dieselbe, an die die Diskussion des TOPs hängt (Issue #1697)
    for consultation in sorted(consultations, key=lambda c: (not c.agenda_item_external_id, c.pk)):
        if not consultation.paper:
            continue
        if consultation.agenda_item_external_id:
            ext_ids = [consultation.agenda_item_external_id]
        else:
            source = getattr(consultation, "source_of_body", None)
            ext_ids = [
                top
                for top in tops_of_named.get(consultation.external_id, [])
                if consultation.body_id is None or source == source_of_top.get(top)
            ]
        for ext_id in ext_ids:
            bucket = papers_by_ext_id.setdefault(ext_id, [])
            if consultation.paper not in bucket:
                consultation.paper._prefetched_consultation_count = counts.get(consultation.paper.id, 0)  # type: ignore[attr-defined]
                bucket.append(consultation.paper)

    return {item.id: papers_by_ext_id.get(item.external_id, []) if item.external_id else [] for item in agenda_items}


# -----------------------------------------------------------------------------
# Work: Gremien und RIS-Personen der Mitglieder (Issue #1590)
# -----------------------------------------------------------------------------
#
# Die Mitgliederverwaltung schlägt nichts vor, was mandari Session zurückgenommen hat.


def active_committees(bodies: Bodies, *, on: date) -> QuerySet[OParlOrganization]:
    """Gremien ohne Enddatum oder mit Enddatum ab ``on``, ohne zurückgenommene, nach Namen."""
    return active_organizations(bodies, on=on).exclude(withdrawn_q()).order_by("name")


def inactive_committees(bodies: Bodies, *, on: date) -> QuerySet[OParlOrganization]:
    """Gremien, deren Enddatum vor ``on`` liegt, ohne zurückgenommene, nach Namen."""
    return organizations(bodies).filter(end_date__lt=on).exclude(withdrawn_q()).order_by("name")


def organizations_in_bodies_by_ids(bodies: Bodies, organization_ids: Iterable[object]) -> QuerySet[OParlOrganization]:
    """Gremien der Kommunen zu Kennungen; fremde und ungültige Kennungen fallen weg."""
    ids = [pk for pk in (_uuid(value) for value in organization_ids) if pk is not None]
    return organizations(bodies).filter(pk__in=ids)


def organizations_by_name(bodies: Bodies) -> QuerySet[OParlOrganization]:
    """Alle Gremien der Kommunen nach Namen."""
    return organizations(bodies).order_by("name")


def persons_named(bodies: Bodies, *, given_name: str = "", family_name: str = "", limit: int = 5) -> list[OParlPerson]:
    """
    Personen der Kommunen, die zu einem Namen passen (Vorschläge für die Zuordnung eines Kontos), ohne zurückgenommene:
    mit Vor- und Nachnamen genau diese oder der Name in der Form „Vorname Nachname“ bzw. „Nachname, Vorname“; nur mit
    Nachnamen dieser oder ein Name, der ihn enthält. Ohne Nachnamen keine.
    """
    first, last = given_name.strip(), family_name.strip()
    if first and last:
        query = (
            Q(given_name__iexact=first, family_name__iexact=last)
            | Q(name__icontains=f"{first} {last}")
            | Q(name__icontains=f"{last}, {first}")
        )
    elif last:
        query = Q(family_name__iexact=last) | Q(name__icontains=last)
    else:
        return []
    return list(persons(bodies).filter(query).exclude(withdrawn_q())[:limit])


def not_withdrawn_person(bodies: Bodies, person_id: object) -> OParlPerson | None:
    """Eine Person der Kommunen, die mandari Session nicht zurückgenommen hat; sonst ``None``."""
    pk = _uuid(person_id)
    return persons(bodies).exclude(withdrawn_q()).filter(pk=pk).first() if pk else None


def current_committees_of_person(person: OParlPerson, bodies: Bodies, *, on: date) -> list[OParlOrganization]:
    """
    Gremien der Kommunen, in denen die Person am Tag ``on`` Mitglied ist (Mitgliedschaft ohne Ende oder mit Ende ab
    ``on``), ohne zurückgenommene Mitgliedschaften und Gremien.
    """
    memberships = (
        memberships_of_person(person, bodies=bodies)
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=on))
        .exclude(withdrawn_q())
        .exclude(withdrawn_q("organization"))
        .select_related("organization")
    )
    return [membership.organization for membership in memberships]
