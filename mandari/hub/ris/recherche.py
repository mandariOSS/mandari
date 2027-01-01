# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Lese-Fassade für die Recherche in Work: Sitzungen, Gremien, Personen, Vorgänge und Dokumente der Kommunen einer
Organisation (Issue #1590, ``docs/adr/20260929-kanonisches-modell.md``).

Teil der Lese-Fassade wie ``hub/ris/selectors.py``, nur für Work: Hier stehen die Filter, Sortierungen und Zähler der
Seiten unter ``/work/<organisation>/ris/``, damit Work das Tabellenschema des RIS-Bestands nicht kennt
(``apps/work/tests/test_ris_nur_ueber_fassade.py``). ``apps.work.ris.selectors`` gibt die Funktionen unter ihren
bisherigen Namen weiter.

Anders als das Bürgerportal zeigt Work auch in der Quelle gelöschte Einträge. Was mandari Session aus der
Veröffentlichung zurückgenommen hat (``withdrawn_by_publisher``, etwa eine Sitzung, die nicht-öffentlich wurde), zeigt
Work wie das Bürgerportal nicht mehr: weder in Listen noch in Suche, Übersicht und Beratungsfolge (``withdrawn_q``).
Die Detailseite antwortet mit einem neutralen Hinweis (``withdrawn_meeting``, ``withdrawn_paper``; Issue #853).
Dasselbe gilt für Personen und Gremien samt ihren Mitgliedschaften (``withdrawn_person``, ``withdrawn_organization``).
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Final, cast
from uuid import UUID

from django.db.models import Count, Exists, OuterRef, Q, QuerySet, Subquery
from django.utils import timezone

from hub.ris import dokumentreihenfolge
from hub.ris import selectors as ris
from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlFile,
    OParlMeeting,
    OParlMembership,
    OParlOrganization,
    OParlPaper,
    OParlPerson,
    withdrawn_q,
)
from insight_core.services.personen_sichtbarkeit import mitgliedschaften_oeffentlicher, nur_oeffentliche

#: Kommunen einer Organisation (``Organization.get_all_bodies()``)
Bodies = QuerySet[OParlBody]


def _active_filter(today: date) -> Q:
    """Gremien/Mitgliedschaften ohne Enddatum oder mit Enddatum in der Zukunft."""
    return Q(end_date__isnull=True) | Q(end_date__gte=today)


def _start_of_today(now: datetime) -> datetime:
    """Sitzungen gelten erst ab Mitternacht (Ortszeit) als vergangen, nicht ab Sitzungsbeginn."""
    return timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)


# ---------------------------------------------------------------------------
# Übersicht
# ---------------------------------------------------------------------------


def overview_stats(bodies: Bodies) -> dict[str, int]:
    """Kennzahlen der Übersichtsseite (Vorgänge, Sitzungen, Gremien, Personen)."""
    now = timezone.now()
    today = timezone.localdate(now)
    organizations = organizations_in_bodies(bodies)
    papers = papers_in_bodies(bodies)
    meetings = meetings_in_bodies(bodies)
    return {
        "papers_total": papers.count(),
        "papers_this_year": papers.filter(date__year=today.year).count(),
        "meetings_total": meetings.count(),
        "meetings_upcoming": meetings.filter(start__gt=now, cancelled=False).count(),
        "organizations_total": organizations.count(),
        "organizations_active": organizations.filter(_active_filter(today)).count(),
        "persons_total": persons_in_bodies(bodies).count(),
    }


def recent_papers(bodies: Bodies, *, limit: int = 5) -> QuerySet[OParlPaper]:
    """Neueste Vorgänge."""
    return papers_in_bodies(bodies).order_by("-date", "-oparl_created")[:limit]


def upcoming_meetings(bodies: Bodies, *, limit: int = 5) -> QuerySet[OParlMeeting]:
    """Nächste, nicht abgesagte Sitzungen."""
    return (
        meetings_in_bodies(bodies)
        .filter(start__gt=timezone.now(), cancelled=False)
        .prefetch_related("organizations")
        .order_by("start")[:limit]
    )


# ---------------------------------------------------------------------------
# Sitzungen
# ---------------------------------------------------------------------------


def meetings_in_bodies(bodies: Bodies) -> QuerySet[OParlMeeting]:
    """Sitzungen der Kommunen (Basis für Listen und Detail-Lookups), ohne die von Session zurückgenommenen."""
    return ris.meetings(bodies).exclude(withdrawn_q())


def meeting_in_bodies(bodies: Bodies, meeting_id: Any) -> OParlMeeting | None:
    """Eine Sitzung der Kommunen für die Detailseite, ``None`` wenn es sie dort nicht gibt oder sie zurückgenommen ist."""
    return meetings_in_bodies(bodies).filter(pk=meeting_id).first()


def withdrawn_meeting(bodies: Bodies, meeting_id: Any) -> OParlMeeting | None:
    """Von Session zurückgenommene Sitzung der Kommunen (für den Hinweis statt der Detailseite), sonst ``None``."""
    return ris.meetings(bodies).filter(withdrawn_q(), pk=meeting_id).first()


def meetings_queryset(
    bodies: Bodies, *, view_mode: str = "upcoming", organization_id: str = "", year: int | None = None
) -> QuerySet[OParlMeeting]:
    """Sitzungsliste nach Ansicht (upcoming/past/all), Gremium und Jahr."""
    meetings = meetings_in_bodies(bodies).prefetch_related("organizations")
    now = timezone.now()
    if view_mode == "upcoming":
        meetings = meetings.filter(start__gt=now, cancelled=False).order_by("start")
    elif view_mode == "past":
        meetings = meetings.filter(start__lte=now).order_by("-start")
    else:
        meetings = meetings.order_by("-start")
    if organization_id:
        meetings = meetings.filter(organizations__id=organization_id)
    if year is not None:
        meetings = meetings.filter(start__year=year)
    return meetings


def meeting_years(bodies: Bodies) -> QuerySet[OParlMeeting, date]:
    """Jahre mit Sitzungen, absteigend."""
    return meetings_in_bodies(bodies).filter(start__isnull=False).dates("start", "year", order="DESC")


def organizations_for_filter(bodies: Bodies) -> QuerySet[OParlOrganization]:
    """Gremien der Kommunen alphabetisch (Filter-Dropdown)."""
    return organizations_in_bodies(bodies).order_by("name")


def agenda_items_with_papers(meeting: OParlMeeting) -> list[dict[str, Any]]:
    """
    Tagesordnung natürlich sortiert, je TOP mit verknüpften Vorgängen. Dieselbe Auswahl wie die neuen Seiten
    (``ris.visible_agenda_items``): ohne in der Quelle gelöschte und vom Herausgeber zurückgenommene Punkte.
    """
    return [{"item": item, "papers": cast(Any, item).get_papers()} for item in ris.visible_agenda_items(meeting)]


# ---------------------------------------------------------------------------
# Gremien
# ---------------------------------------------------------------------------


def organizations_in_bodies(bodies: Bodies) -> QuerySet[OParlOrganization]:
    """Gremien der Kommunen (Basis für Listen und Detail-Lookups), ohne die von Session zurückgenommenen."""
    return ris.organizations(bodies).exclude(withdrawn_q())


def organization_in_bodies(bodies: Bodies, organization_id: Any) -> OParlOrganization | None:
    """Ein Gremium der Kommunen für die Detailseite, ``None`` wenn es das dort nicht gibt oder es zurückgenommen ist."""
    return organizations_in_bodies(bodies).filter(pk=organization_id).first()


def withdrawn_organization(bodies: Bodies, organization_id: Any) -> OParlOrganization | None:
    """Von Session zurückgenommenes Gremium der Kommunen (für den Hinweis statt der Detailseite), sonst ``None``."""
    return ris.organizations(bodies).filter(withdrawn_q(), pk=organization_id).first()


def _has_any_meeting() -> Exists:
    return Exists(ris.meetings_of_each_organization().exclude(withdrawn_q()))


def organizations_with_meeting_info(bodies: Bodies) -> QuerySet[OParlOrganization]:
    """Gremien mit Annotationen ``next_meeting``, ``last_meeting`` und ``has_meetings`` (ohne zurückgenommene Sitzungen)."""
    today_start = _start_of_today(timezone.now())
    next_meeting = Subquery(
        ris.meetings_of_each_organization()
        .filter(start__gte=today_start, cancelled=False)
        .exclude(withdrawn_q())
        .order_by("start")
        .values("start")[:1]
    )
    last_meeting = Subquery(
        ris.meetings_of_each_organization()
        .filter(start__lt=today_start)
        .exclude(withdrawn_q())
        .order_by("-start")
        .values("start")[:1]
    )
    return organizations_in_bodies(bodies).annotate(
        next_meeting=next_meeting, last_meeting=last_meeting, has_meetings=_has_any_meeting()
    )


def filter_organizations(
    organizations: QuerySet[OParlOrganization], *, search: str = "", active_only: bool = True
) -> QuerySet[OParlOrganization]:
    """Suche nach Name/Kurzname und Tab-Filter (aktiv = laufend und mit Sitzungen)."""
    if search:
        organizations = organizations.filter(Q(name__icontains=search) | Q(short_name__icontains=search))
    if active_only:
        organizations = organizations.filter(_active_filter(timezone.localdate()), _has_any_meeting())
    return organizations


def ranked_organizations(organizations: QuerySet[OParlOrganization]) -> QuerySet[OParlOrganization]:
    """Nach Gremientyp und Aktivität sortieren (Rat zuerst, inaktive ans Ende)."""
    from insight_core.ranking import sort_organizations_by_ranking

    return cast(
        "QuerySet[OParlOrganization]",
        cast(Any, sort_organizations_by_ranking)(organizations, include_activity=True),
    )


def organization_tab_counts(bodies: Bodies) -> dict[str, int]:
    """Zähler der Tabs "aktiv" und "alle" (ohne Suchfilter)."""
    all_orgs = organizations_in_bodies(bodies)
    return {
        "active_count": all_orgs.filter(_active_filter(timezone.localdate()), _has_any_meeting()).count(),
        "all_count": all_orgs.count(),
    }


def organization_members(organization: OParlOrganization) -> dict[str, QuerySet[OParlMembership]]:
    """
    Aktive und ehemalige Mitglieder eines Gremiums, ohne zurückgenommene Mitgliedschaften und Personen. Genannt
    wird nur, wer derzeit ein Amt hat (Issue #1560): Ausgeschiedene ohne anderes Amt erscheinen nicht mehr.
    """
    today = timezone.localdate()
    memberships = mitgliedschaften_oeffentlicher(
        organization.memberships.exclude(withdrawn_q()).exclude(withdrawn_q("person"))
    ).select_related("person")
    return {
        "active": memberships.filter(_active_filter(today)).order_by("person__family_name", "person__name"),
        "past": memberships.filter(end_date__lt=today).order_by("-end_date"),
    }


def organization_meetings(
    organization: OParlOrganization, *, past_limit: int = 30
) -> dict[str, QuerySet[OParlMeeting]]:
    """Kommende (ab heute) und vergangene Sitzungen eines Gremiums."""
    today_start = _start_of_today(timezone.now())
    meetings = organization.meetings.exclude(withdrawn_q())
    return {
        "upcoming": meetings.filter(start__gte=today_start, cancelled=False).order_by("start"),
        "past": meetings.filter(start__lt=today_start).order_by("-start")[:past_limit],
    }


# ---------------------------------------------------------------------------
# Personen
# ---------------------------------------------------------------------------


def persons_in_bodies(bodies: Bodies) -> QuerySet[OParlPerson]:
    """
    Personen der Kommunen (Basis für Listen und Detail-Lookups): nur mit laufendem Amt (Issue #1560), ohne die von
    Session zurückgenommenen.
    """
    return nur_oeffentliche(ris.persons(bodies)).exclude(withdrawn_q())


def person_in_bodies(bodies: Bodies, person_id: Any) -> OParlPerson | None:
    """Eine Person der Kommunen für die Detailseite, ``None`` wenn es sie dort nicht gibt oder sie zurückgenommen ist."""
    return persons_in_bodies(bodies).filter(pk=person_id).first()


def withdrawn_person(bodies: Bodies, person_id: Any) -> OParlPerson | None:
    """Von Session zurückgenommene Person der Kommunen (für den Hinweis statt der Detailseite), sonst ``None``."""
    return ris.persons(bodies).filter(withdrawn_q(), pk=person_id).first()


def persons_queryset(bodies: Bodies, *, search: str = "") -> QuerySet[OParlPerson]:
    """Personenliste mit Ratsrolle (falls ein Gremium "Rat" existiert), Suche und Mitgliedschaftszahl."""
    persons = persons_in_bodies(bodies)
    rat_orgs = organizations_in_bodies(bodies).filter(name="Rat")
    if rat_orgs.exists():
        council_role = Subquery(
            ris.memberships_of_each_person()
            .filter(organization__in=rat_orgs)
            .exclude(withdrawn_q())
            .filter(_active_filter(timezone.localdate()))
            .values("role")[:1]
        )
        persons = persons.annotate(council_role=council_role)
    if search:
        persons = persons.filter(
            Q(name__icontains=search) | Q(family_name__icontains=search) | Q(given_name__icontains=search)
        )
    # Gezählt wird, was die Detailseite auch zeigt (``person_memberships``)
    sichtbar = ~withdrawn_q("memberships") & ~withdrawn_q("memberships__organization")
    return persons.annotate(membership_count=Count("memberships", filter=sichtbar)).order_by(
        "family_name", "given_name"
    )


def person_memberships(person: OParlPerson) -> dict[str, QuerySet[OParlMembership]]:
    """Aktive und ehemalige Mitgliedschaften einer Person, ohne zurückgenommene Mitgliedschaften und Gremien."""
    today = timezone.localdate()
    memberships = (
        person.memberships.exclude(withdrawn_q()).exclude(withdrawn_q("organization")).select_related("organization")
    )
    return {
        "active": memberships.filter(_active_filter(today)).order_by("organization__name"),
        "past": memberships.filter(end_date__lt=today).order_by("-end_date"),
    }


# ---------------------------------------------------------------------------
# Vorgänge
# ---------------------------------------------------------------------------


def papers_in_bodies(bodies: Bodies) -> QuerySet[OParlPaper]:
    """Vorgänge der Kommunen (Basis für Listen und Detail-Lookups), ohne die von Session zurückgenommenen."""
    return ris.papers(bodies).exclude(withdrawn_q())


def paper_type_counts(bodies: Bodies, *, limit: int | None = 40) -> list[tuple[str, int]]:
    """Vorlagenarten (Originalwert) mit ihrer Zahl an Vorgängen, häufigste zuerst (Filter „Art“ der Recherche ohne
    Suchbegriff, Issue #1823). ``limit=None``: alle, etwa wenn der Aufrufer Originalwerte erst zusammenfasst."""
    zeilen = (
        papers_in_bodies(bodies)
        .exclude(paper_type__isnull=True)
        .exclude(paper_type="")
        .values("paper_type")
        .annotate(anzahl=Count("pk"))
        .order_by("-anzahl", "paper_type")[:limit]
    )
    return [(str(z["paper_type"]), int(z["anzahl"])) for z in zeilen]


def papers_in_order(bodies: Bodies, paper_ids: Sequence[str]) -> list[OParlPaper]:
    """Vorgänge der Kommunen in der Reihenfolge von ``paper_ids`` („Ähnliche Vorgänge“, Issue #1694); andere entfallen."""
    if not paper_ids:
        return []
    gefunden = {str(p.pk): p for p in papers_in_bodies(bodies).filter(pk__in=list(paper_ids))}
    return [gefunden[k] for k in paper_ids if k in gefunden]


def public_agenda_items_in_order(bodies: Bodies, agenda_item_ids: Sequence[str]) -> list[OParlAgendaItem]:
    """
    Öffentliche Tagesordnungspunkte der Kommunen mit ihrer Sitzung in der Reihenfolge von ``agenda_item_ids``
    („Ähnliche Vorgänge“, Issue #1694); nichtöffentliche, gelöschte und Punkte gelöschter Sitzungen entfallen.
    """
    if not agenda_item_ids:
        return []
    gefunden = {
        str(p.pk): p
        for p in OParlAgendaItem.objects.filter(
            pk__in=list(agenda_item_ids), public=True, deleted=False, meeting__deleted=False, meeting__body__in=bodies
        )
        .select_related("meeting")
        .prefetch_related("meeting__organizations")
    }
    return [gefunden[k] for k in agenda_item_ids if k in gefunden]


def paper_in_bodies(bodies: Bodies, paper_id: Any) -> OParlPaper | None:
    """Ein Vorgang der Kommunen für die Detailseite, ``None`` wenn es ihn dort nicht gibt oder er zurückgenommen ist."""
    return papers_in_bodies(bodies).filter(pk=paper_id).first()


def withdrawn_paper(bodies: Bodies, paper_id: Any) -> OParlPaper | None:
    """Von Session zurückgenommener Vorgang der Kommunen (für den Hinweis statt der Detailseite), sonst ``None``."""
    return ris.papers(bodies).filter(withdrawn_q(), pk=paper_id).first()


def papers_queryset(
    bodies: Bodies, *, search: str = "", paper_type: str = "", year: int | None = None
) -> QuerySet[OParlPaper]:
    """
    Vorgangsliste mit Suche (Name/Aktenzeichen), Art und Jahr, neueste zuerst; Vorlagennummern in jeder Schreibweise
    mit der passenden Nummer vorn (dieselbe Suche wie die Vorgangsliste in Insight, Issue #1102).
    """
    papers = papers_in_bodies(bodies)
    if paper_type:
        papers = papers.filter(paper_type=paper_type)
    if year is not None:
        papers = papers.filter(date__year=year)
    return ris.search_papers_in(papers, search)


def paper_types(bodies: Bodies) -> QuerySet[OParlPaper, Any]:
    """Vorhandene Vorlagenarten (inkl. leer/NULL, wie im Filter-Dropdown angezeigt)."""
    return papers_in_bodies(bodies).values_list("paper_type", flat=True).distinct().order_by("paper_type")


def paper_years(bodies: Bodies) -> QuerySet[OParlPaper, date]:
    """Jahre mit Vorgängen, absteigend."""
    return papers_in_bodies(bodies).filter(date__isnull=False).dates("date", "year", order="DESC")


def _raw_file(data: dict[str, Any], *, is_main: bool) -> dict[str, Any]:
    default_name = "Hauptdokument" if is_main else "Dokument"
    return {
        "name": data.get("name", data.get("fileName", default_name)),
        "file_name": data.get("fileName", ""),
        "mime_type": data.get("mimeType", ""),
        "access_url": data.get("accessUrl", ""),
        "download_url": data.get("downloadUrl", ""),
        "is_main": is_main,
    }


def paper_files(paper: OParlPaper) -> tuple[list[OParlFile] | list[dict[str, Any]], bool]:
    """
    Dateien eines Vorgangs: Hauptdokument, dann die Anlagen nacheinander (``hub.ris.dokumentreihenfolge``).

    Bevorzugt die Datenbank-Relation; ist sie leer, werden ``mainFile`` und
    ``auxiliaryFile`` aus ``raw_json`` gelesen. Zweiter Rückgabewert: ``True``,
    wenn die Dateien aus ``raw_json`` stammen. Dateien aus der Datenbank ohne Volltext und Rohdaten.
    """
    if paper.files.exists():
        # Zurückgenommene Dateien fallen weg; ``raw_json`` nennt sie womöglich noch und gilt deshalb nicht als Ersatz
        dateien = paper.files.exclude(withdrawn_q()).defer("text_content", "raw_json")
        return dokumentreihenfolge.ordnen(dateien, paper), False
    raw_json = paper.raw_json or {}
    raw_files: list[dict[str, Any]] = []
    main_file = raw_json.get("mainFile")
    if main_file and isinstance(main_file, dict):
        raw_files.append(_raw_file(main_file, is_main=True))
    aux_files = raw_json.get("auxiliaryFile", [])
    if isinstance(aux_files, list):
        raw_files.extend(_raw_file(af, is_main=False) for af in aux_files if isinstance(af, dict))
    return raw_files, True


def enriched_consultations(paper: OParlPaper) -> list[dict[str, Any]]:
    """
    Beratungsfolge eines Vorgangs mit aufgelösten Sitzungen und TOPs.

    OParl verknüpft Consultation → Meeting/AgendaItem nur über ``external_id``-Strings;
    beide werden gebündelt nachgeladen. Ergebnis chronologisch (älteste zuerst).
    """
    consultations: list[OParlConsultation] = list(ris.with_reference_checks(paper.consultations.exclude(withdrawn_q())))
    if not consultations:
        return []

    meeting_ids = [c.meeting_external_id for c in consultations if c.meeting_external_id]
    agenda_item_ids = [c.agenda_item_external_id for c in consultations if c.agenda_item_external_id]

    meetings_by_id: dict[str, OParlMeeting] = {}
    if meeting_ids:
        meetings = ris.meetings_by_external_id(meeting_ids).exclude(withdrawn_q()).prefetch_related("organizations")
        meetings_by_id = {m.external_id: m for m in meetings}
    agenda_items_by_id: dict[str, OParlAgendaItem] = {}
    if agenda_item_ids:
        # Wie der Verlauf der neuen Seiten (hub/ris/selectors.py): keine gelöschten oder zurückgenommenen Punkte und
        # keine Punkte einer zurückgenommenen Sitzung
        agenda_items_by_id = {
            a.external_id: a
            for a in ris.agenda_items_by_external_id(agenda_item_ids)
            .filter(deleted=False)
            .exclude(withdrawn_q())
            .exclude(withdrawn_q("meeting"))
        }

    result: list[dict[str, Any]] = []
    for consultation in consultations:
        # Sitzung und Punkt einer anderen Quelle gelten als unbekannt
        sitzung_in_quelle = consultation.meeting_in_source  # type: ignore[attr-defined]  # Annotation aus with_reference_checks
        punkt_in_quelle = consultation.agenda_item_in_source  # type: ignore[attr-defined]  # Annotation aus with_reference_checks
        meeting = meetings_by_id.get(consultation.meeting_external_id or "") if sitzung_in_quelle else None
        agenda_item = agenda_items_by_id.get(consultation.agenda_item_external_id or "") if punkt_in_quelle else None
        org_name = None
        if meeting:
            orgs = list(meeting.organizations.all())
            if orgs:
                org_name = orgs[0].name or orgs[0].short_name
        result.append(
            {
                "consultation": consultation,
                "meeting": meeting,
                "agenda_item": agenda_item,
                "date": meeting.start if meeting else None,
                "organization_name": org_name,
                "meeting_name": meeting.name if meeting else None,
                "agenda_number": agenda_item.number if agenda_item else None,
                "result": agenda_item.result if agenda_item else None,
                "public": agenda_item.public if agenda_item else True,
                "role": consultation.role,
                "authoritative": consultation.authoritative,
            }
        )
    now = timezone.now()
    result.sort(key=lambda entry: entry["date"] or now)
    return result


# ---------------------------------------------------------------------------
# Dokumente
# ---------------------------------------------------------------------------


def files_queryset(bodies: Bodies, *, search: str = "") -> QuerySet[OParlFile]:
    """Dokumente der Kommunen, neueste zuerst; Suche über Name, Dateiname und Vorgang. Ohne Volltext und Rohdaten."""
    files = (
        ris.files(bodies)
        .exclude(withdrawn_q())
        .exclude(withdrawn_q("paper"))
        .select_related("paper")
        .defer("text_content", "raw_json")
        .order_by("-file_date", "-created_at")
    )
    if search:
        files = files.filter(
            Q(name__icontains=search) | Q(file_name__icontains=search) | Q(paper__name__icontains=search)
        )
    return files


# ---------------------------------------------------------------------------
# Suche (Filteroptionen und ORM-Fallback)
# ---------------------------------------------------------------------------


def search_committees(bodies: Bodies) -> QuerySet[OParlOrganization, Any]:
    """Gremiennamen für das Filter-Dropdown."""
    return organizations_in_bodies(bodies).exclude(name="").order_by("name").values_list("name", flat=True)


def search_paper_types(bodies: Bodies) -> QuerySet[OParlPaper, Any]:
    """Vorlagenarten (ohne leer/NULL) für das Filter-Dropdown."""
    return (
        papers_in_bodies(bodies)
        .exclude(paper_type__isnull=True)
        .exclude(paper_type="")
        .values_list("paper_type", flat=True)
        .distinct()
        .order_by("paper_type")
    )


def orm_search(
    body_ids: Sequence[str | UUID],
    *,
    query: str = "",
    date_from: str = "",
    date_to: str = "",
    paper_type: str = "",
    committee: str = "",
    limit: int = 10,
    paper_types: Sequence[str] | None = None,
) -> dict[str, Any]:
    """
    Einfache ORM-Suche (Fallback ohne Elasticsearch, ohne OCR-Volltext).

    ``paper_types``: Vorgänge nur dieser Arten (Originalwerte, Mehrfachauswahl der Recherche); ``None``: alle.

    Returns:
        ``{"papers", "meetings", "organizations", "persons", "total"}``
    """
    ids = [UUID(str(body_id)) for body_id in body_ids]
    papers = ris.papers(ids).exclude(withdrawn_q())
    meetings = ris.meetings(ids).exclude(withdrawn_q())
    if query:
        meetings = meetings.filter(Q(name__icontains=query) | Q(location_name__icontains=query))
    if date_from:
        papers = papers.filter(date__gte=date_from)
        meetings = meetings.filter(start__gte=date_from)
    if date_to:
        papers = papers.filter(date__lte=date_to)
        meetings = meetings.filter(start__lte=date_to)
    if paper_type:
        papers = papers.filter(paper_type=paper_type)
    if paper_types is not None:
        papers = papers.filter(paper_type__in=list(paper_types))
    if committee:
        meetings = meetings.filter(organizations__name=committee)

    # Vorlagennummern in jeder Schreibweise, passende Nummer vorn (Issue #1102)
    papers = ris.search_papers_in(papers, query)[:limit]
    meetings = meetings.prefetch_related("organizations").order_by("-start")[:limit]
    organizations = (
        ris.organizations(ids)
        .exclude(withdrawn_q())
        .filter(Q(name__icontains=query) | Q(short_name__icontains=query))
        .order_by("name")[:limit]
        if query
        else ris.organizations(ids).none()
    )
    persons = (
        nur_oeffentliche(ris.persons(ids))
        .exclude(withdrawn_q())
        .filter(Q(name__icontains=query) | Q(family_name__icontains=query) | Q(given_name__icontains=query))
        .order_by("family_name")[:limit]
        if query
        else ris.persons(ids).none()
    )
    return {
        "papers": papers,
        "meetings": meetings,
        "organizations": organizations,
        "persons": persons,
        "total": len(papers) + len(meetings) + organizations.count() + persons.count(),
    }


# ---------------------------------------------------------------------------
# Vorlagen für die Tagesordnung einer Fraktionssitzung (Issue #1819)
# ---------------------------------------------------------------------------

#: Vorlagen, deren Beratung nur das Gremium nennt, zählen, wenn der Vorgang in diesem Zeitraum vorgelegt oder beraten
#: wurde (wie die Terminschätzung im Beratungsverlauf): Bei einem ruhenden Vorgang sagt eine offene Beratung nichts.
OHNE_SITZUNG_ZEITRAUM: Final = ris.VORAUSSICHTLICH_ZEITRAUM
#: Höchstzahl der anstehenden Beratungen, die die Auswahl liest (Schutz vor unbegrenztem Laden; eine große Kommune hat
#: einige tausend)
BERATUNGEN_HOECHSTENS: Final = 20000
#: Höchstzahl der Vorlagen, deren nächste Beratung je Abfrage bestimmt wird
KANDIDATEN_HOECHSTENS: Final = 200
#: Stand einer Vorlage in der Auswahl: steht auf der Tagesordnung einer anstehenden Sitzung bzw. noch nicht
AUF_TAGESORDNUNG: Final = "tagesordnung"
OHNE_TAGESORDNUNG: Final = "ohne"
#: Wie viele Gremien eine Beratung höchstens nennt, die die Abfrage prüft (OParl ``Consultation.organization``)
_GREMIEN_JE_BERATUNG: Final = 3


@dataclass
class Beratung:
    """
    Nächster Schritt einer Vorlage für die Auswahl: die früheste anstehende Sitzung (samt Tagesordnungspunkt, sobald
    die Tagesordnung steht), sonst die geplante Beratung, die nur das Gremium nennt, sonst die zuletzt bekannte.
    """

    paper: OParlPaper
    meeting: OParlMeeting | None = None
    agenda_item: OParlAgendaItem | None = None
    gremium: str = ""
    gremium_ids: frozenset[UUID] = frozenset()
    #: Die Beratung liegt zurück (nur bei Suchtreffern ohne anstehenden Schritt)
    vergangen: bool = False

    @property
    def ohne_sitzung(self) -> bool:
        """Die Beratung nennt noch keine Sitzung, nur das Gremium."""
        return self.meeting is None and not self.vergangen and bool(self.gremium)

    @property
    def auf_tagesordnung(self) -> bool:
        """Die Vorlage steht auf der Tagesordnung einer anstehenden Sitzung."""
        return self.agenda_item is not None and not self.vergangen


def _kennungen(werte: Iterable[Any]) -> list[UUID]:
    """Gültige Kennungen aus Formular oder Befehl (ungültige fallen weg)."""
    kennungen: list[UUID] = []
    for wert in werte:
        try:
            kennungen.append(wert if isinstance(wert, UUID) else UUID(str(wert)))
        except (TypeError, ValueError):
            continue
    return kennungen


def _nennt_gremium(adressen: Sequence[str], feld: str = "raw_json__organization") -> Q:
    """
    Rohdaten nennen eines der Gremien ``adressen`` (OParl ``organization``: Adresse, Liste von Adressen oder Objekten
    mit ``id``). Über Schlüssel und Stellen statt über Textsuche, damit ``…/organization/1`` nicht ``…/12`` trifft.
    """
    bedingung = Q(**{f"{feld}__in": list(adressen)})
    for stelle in range(_GREMIEN_JE_BERATUNG):
        bedingung |= Q(**{f"{feld}__{stelle}__in": list(adressen)}) | Q(**{f"{feld}__{stelle}__id__in": list(adressen)})
    return bedingung


def _adressen_der_beratung(wert: Any) -> list[str]:
    """Gremien, die eine Beratung in ihren Rohdaten nennt (Adressen), wie ``ris._gremien_der_beratung``."""
    werte = [wert] if isinstance(wert, str | dict) else wert if isinstance(wert, list) else []
    adressen: list[str] = []
    for eintrag in werte:
        adresse = eintrag.get("id") if isinstance(eintrag, dict) else eintrag
        if isinstance(adresse, str) and adresse:
            adressen.append(adresse)
    return adressen


def _offene_beratungen(bodies: Bodies, heute: datetime) -> QuerySet[OParlConsultation]:
    """
    Beratungen von Vorlagen der Kommunen, die noch anstehen: in einer nicht abgesagten Sitzung ab ``heute`` oder ohne
    Sitzung (die Beratung nennt nur das Gremium), wenn der Vorgang in ``OHNE_SITZUNG_ZEITRAUM`` vorgelegt oder beraten
    wurde. Ohne gelöschte und zurückgenommene Beratungen und Vorlagen.
    """
    kommende = ris.upcoming_meetings(bodies, since=heute).values("external_id")
    ohne_sitzung = Q(meeting_external_id__isnull=True) | Q(meeting_external_id="")
    seit = heute - OHNE_SITZUNG_ZEITRAUM
    juengere = ris.meetings(bodies).filter(start__gte=seit, cancelled=False).values("external_id")
    kuerzlich_beraten = Exists(
        OParlConsultation.objects.filter(paper_id=OuterRef("paper_id"), deleted=False, meeting_external_id__in=juengere)
    )
    return OParlConsultation.objects.filter(
        Q(meeting_external_id__in=kommende) | (ohne_sitzung & (Q(paper__date__gte=seit.date()) | Q(kuerzlich_beraten))),
        paper__body__in=bodies,
        paper__deleted=False,
        deleted=False,
    )


def _in_gremien(bodies: Bodies, gremien: Sequence[OParlOrganization]) -> Q:
    """Beratung in einer Sitzung eines der Gremien oder ohne Sitzung mit einem der Gremien in den Rohdaten."""
    adressen = [g.external_id for g in gremien if g.external_id]
    sitzungen = (
        ris.meetings(bodies).filter(Q(organizations__in=gremien) | _nennt_gremium(adressen)).values("external_id")
    )
    return Q(meeting_external_id__in=sitzungen) | _nennt_gremium(adressen)


def gremium_for_import(bodies: Bodies, organization_id: Any) -> OParlOrganization | None:
    """Ein nicht gelöschtes Gremium der Kommunen für den Filter der Auswahl, sonst ``None``."""
    kennungen = _kennungen([organization_id]) if organization_id else []
    if not kennungen:
        return None
    return ris.organizations(bodies).filter(pk=kennungen[0], deleted=False).exclude(withdrawn_q()).first()


def gremien_mit_vorlagen(bodies: Bodies, *, heute: datetime | None = None) -> list[dict[str, Any]]:
    """
    Gremien mit anstehenden Beratungen (``_offene_beratungen``) als ``{"id", "name", "anzahl"}``, die meisten Vorlagen
    zuerst: für die Filter der Auswahl „Vorlagen importieren“. Gremium einer Beratung ist das ihrer Sitzung, ohne
    Sitzung das, das sie selbst nennt. Drei Abfragen.
    """
    heute = heute or _start_of_today(timezone.now())
    zeilen = list(
        _offene_beratungen(bodies, heute)
        .order_by("-paper__date", "pk")
        .values_list("paper_id", "meeting_external_id", "raw_json__organization")[:BERATUNGEN_HOECHSTENS]
    )
    sitzungen = {ext for _, ext, _ in zeilen if ext}
    gremien_je_sitzung: dict[str, set[UUID]] = {}
    if sitzungen:
        zuordnung = OParlMeeting.organizations.through.objects.filter(oparlmeeting__external_id__in=sitzungen)
        for sitzung_ext, gremium_id in zuordnung.values_list("oparlmeeting__external_id", "oparlorganization_id"):
            gremien_je_sitzung.setdefault(sitzung_ext, set()).add(gremium_id)
    adressen = {a for _, ext, roh in zeilen if not ext for a in _adressen_der_beratung(roh)}
    gremium_je_adresse = dict(
        ris.organizations(bodies).filter(external_id__in=adressen).values_list("external_id", "id")
    )
    vorlagen: dict[UUID, set[UUID]] = {}
    for paper_id, ext, roh in zeilen:
        ids = (
            gremien_je_sitzung.get(ext, set())
            if ext
            else {gremium_je_adresse[a] for a in _adressen_der_beratung(roh) if a in gremium_je_adresse}
        )
        for gremium_id in ids:
            vorlagen.setdefault(gremium_id, set()).add(paper_id)
    namen = (
        ris.organizations(bodies)
        .filter(pk__in=list(vorlagen), deleted=False)
        .exclude(withdrawn_q())
        .values_list("id", "name", "short_name")
    )
    gremien = [
        {"id": str(pk), "name": " ".join((name or kurz or "").split()), "anzahl": len(vorlagen[pk])}
        for pk, name, kurz in namen
        if name or kurz
    ]
    return sorted(gremien, key=lambda g: (-g["anzahl"], g["name"].lower()))


def vorlagen_in_beratung(
    bodies: Bodies,
    *,
    text: str = "",
    gremium: OParlOrganization | None = None,
    stand: str = "",
    heute: datetime | None = None,
    limit: int = 40,
) -> list[Beratung]:
    """
    Vorlagen der Kommunen mit ihrer nächsten Beratung für die Auswahl „Vorlagen importieren“ (Issue #1819).

    Ohne ``text`` die Vorlagen mit anstehender Beratung (``_offene_beratungen``), nach dem Termin, Vorlagen ohne Sitzung
    danach; ``gremium`` beschränkt auf Beratungen dieses Gremiums (in seiner Sitzung oder ohne Sitzung, wenn die
    Beratung es nennt). Mit ``text`` sucht sie in Name und Nummer (jede Schreibweise, passende Nummer vorn, Issue
    #1102), ohne weitere Filter in allen Vorlagen, sonst unter den anstehenden. ``stand`` (``AUF_TAGESORDNUNG``,
    ``OHNE_TAGESORDNUNG``) trennt, ob die Vorlage schon auf einer Tagesordnung steht. Gelöschte und zurückgenommene
    Vorlagen fehlen immer.
    """
    heute = heute or _start_of_today(timezone.now())
    text = text.strip()
    gefunden = ris.public_papers(bodies).defer("raw_json", "summary", "summary_einfach", "finanzcheck")
    beratungen = None
    if gremium is not None or stand or not text:
        beratungen = _offene_beratungen(bodies, heute)
        if gremium is not None:
            beratungen = beratungen.filter(_in_gremien(bodies, [gremium]))
        gefunden = gefunden.filter(pk__in=beratungen.values("paper_id"))
    if text:
        kandidaten = list(ris.search_papers_in(gefunden, text)[:KANDIDATEN_HOECHSTENS])
    else:
        # Ohne Suchtext: die nächsten Termine zuerst, nicht die jüngsten Vorlagen (Ratsvorlagen sind oft älter)
        assert beratungen is not None
        ids = _nach_termin(bodies, beratungen, heute, stand)
        gefunden_je_id = {p.pk: p for p in gefunden.filter(pk__in=ids)}
        kandidaten = [gefunden_je_id[pk] for pk in ids if pk in gefunden_je_id]
    naechste = naechste_beratungen(bodies, kandidaten, heute=heute, gremien=[gremium.pk] if gremium else ())
    ergebnis = [naechste[p.pk] for p in kandidaten]
    if stand == AUF_TAGESORDNUNG:
        ergebnis = [b for b in ergebnis if b.auf_tagesordnung]
    elif stand == OHNE_TAGESORDNUNG:
        ergebnis = [b for b in ergebnis if not b.auf_tagesordnung and not b.vergangen]
    if not text:
        spaeter = datetime.max.replace(tzinfo=UTC)

        def reihenfolge(b: Beratung) -> tuple[int, datetime]:
            beginn = b.meeting.start if b.meeting is not None and b.meeting.start else spaeter
            return (0 if b.meeting is not None else 1), beginn

        ergebnis.sort(key=reihenfolge)
    return ergebnis[:limit]


def anstehende_beratungen(
    bodies: Bodies,
    *,
    gremien: Collection[UUID] = (),
    bis: datetime | None = None,
    ohne_sitzung_seit: date | None = None,
    heute: datetime | None = None,
) -> list[Beratung]:
    """
    Anstehende Beratungen für die automatischen Vorschläge der Fraktionssitzung (Issue #1826), nach dem Termin: je
    Vorlage die nächste in einem der ``gremien`` (ohne Angabe in irgendeinem). Mit Sitzung nur bis ``bis``; ohne
    Sitzung (die Beratung nennt nur das Gremium) nur, wenn die Vorlage seit ``ohne_sitzung_seit`` vorgelegt ist, ohne
    diese Angabe gar nicht. Höchstens ``KANDIDATEN_HOECHSTENS`` Vorlagen, die frühesten Termine zuerst.
    """
    heute = heute or _start_of_today(timezone.now())
    beratungen = _offene_beratungen(bodies, heute)
    if gremien:
        auswahl = list(ris.organizations(bodies).filter(pk__in=list(gremien), deleted=False).exclude(withdrawn_q()))
        if not auswahl:
            return []
        beratungen = beratungen.filter(_in_gremien(bodies, auswahl))
    ids = _nach_termin(bodies, beratungen, heute, "")
    vorlagen = {
        p.pk: p
        for p in ris.public_papers(bodies)
        .filter(pk__in=ids)
        .defer("raw_json", "summary", "summary_einfach", "finanzcheck")
    }
    papiere = [vorlagen[pk] for pk in ids if pk in vorlagen]
    naechste = naechste_beratungen(bodies, papiere, heute=heute, gremien=gremien)
    gewuenscht = frozenset(gremien)

    def passt(b: Beratung) -> bool:
        if b.vergangen or (gewuenscht and not gewuenscht & b.gremium_ids):
            return False
        if b.meeting is not None:
            return bis is None or (b.meeting.start is not None and b.meeting.start <= bis)
        return ohne_sitzung_seit is not None and b.paper.date is not None and b.paper.date >= ohne_sitzung_seit

    return [b for b in (naechste[p.pk] for p in papiere) if passt(b)]


def _nach_termin(bodies: Bodies, beratungen: QuerySet[OParlConsultation], heute: datetime, stand: str) -> list[UUID]:
    """
    Vorlagen der ``beratungen`` für die Auswahl ohne Suchtext, höchstens ``KANDIDATEN_HOECHSTENS``: zuerst die mit dem
    frühesten anstehenden Termin, dann die ohne Sitzung (jüngste zuerst). ``stand`` grenzt schon hier grob ein (mit
    bzw. ohne Punkt auf einer anstehenden Tagesordnung), damit die Höchstzahl nicht die falschen trifft. Zwei Abfragen.
    """
    zeilen = list(
        beratungen.order_by("-paper__date", "pk").values_list(
            "paper_id", "meeting_external_id", "agenda_item_external_id", "paper__date"
        )[:BERATUNGEN_HOECHSTENS]
    )
    beginn = dict(ris.upcoming_meetings(bodies, since=heute).values_list("external_id", "start"))
    termin: dict[UUID, datetime] = {}
    mit_punkt: set[UUID] = set()
    datum: dict[UUID, date | None] = {}
    for paper_id, sitzung_ext, punkt_ext, vorgelegt in zeilen:
        datum[paper_id] = vorgelegt
        start = beginn.get(sitzung_ext or "")
        if start is None:
            continue
        if paper_id not in termin or start < termin[paper_id]:
            termin[paper_id] = start
        if punkt_ext:
            mit_punkt.add(paper_id)
    ids = list(datum)
    if stand == AUF_TAGESORDNUNG:
        ids = [pk for pk in ids if pk in mit_punkt]
    elif stand == OHNE_TAGESORDNUNG:
        ids = [pk for pk in ids if pk not in mit_punkt]

    def reihenfolge(pk: UUID) -> tuple[int, float, str]:
        if pk in termin:
            return 0, termin[pk].timestamp(), str(pk)
        vorgelegt = datum.get(pk)
        return 1, -(vorgelegt.toordinal() if vorgelegt else 0), str(pk)

    return sorted(ids, key=reihenfolge)[:KANDIDATEN_HOECHSTENS]


def gremien_ohne_fraktionen(bodies: Bodies, kennungen: Iterable[UUID]) -> frozenset[UUID]:
    """Die beratenden unter den Gremien ``kennungen`` der Kommunen: Fraktionen führt das RIS als Gremium, beraten wird dort nicht."""
    ids = list(kennungen)
    if not ids:
        return frozenset()
    fraktion = Q()
    for feld in ("organization_type", "classification", "name"):
        fraktion |= Q(**{f"{feld}__icontains": "fraktion"})
    return frozenset(
        ris.organizations(bodies).filter(pk__in=ids, deleted=False).exclude(fraktion).values_list("pk", flat=True)
    )


def naechste_beratungen(
    bodies: Bodies, papers: Sequence[OParlPaper], *, heute: datetime, gremien: Collection[UUID] = ()
) -> dict[UUID, Beratung]:
    """
    Je Vorlage die nächste Beratung (``Beratung``): früheste anstehende Sitzung, sonst eine geplante Beratung ohne
    Sitzung (Vorberatung vor Entscheidung; nur, wenn der Vorgang in ``OHNE_SITZUNG_ZEITRAUM`` vorgelegt oder beraten
    wurde), sonst die zuletzt bekannte Sitzung. Mit ``gremien`` zählen zuerst die Beratungen dieser Gremien. Vier
    Abfragen für alle Vorlagen.
    """
    ids = [p.pk for p in papers]
    ergebnis = {p.pk: Beratung(paper=p) for p in papers}
    if not ids:
        return ergebnis
    zeilen = list(
        OParlConsultation.objects.filter(paper_id__in=ids, deleted=False).values_list(
            "paper_id",
            "meeting_external_id",
            "agenda_item_external_id",
            "role",
            "authoritative",
            "raw_json__organization",
        )
    )
    sitzungen = {
        m.external_id: m
        for m in ris.meetings(bodies)
        .filter(external_id__in={z[1] for z in zeilen if z[1]}, deleted=False)
        .only("id", "external_id", "name", "start", "cancelled", "raw_json", "body_id")
        .prefetch_related("organizations")
    }
    punkte = {
        p.external_id: p
        for p in OParlAgendaItem.objects.filter(
            external_id__in={z[2] for z in zeilen if z[2]}, deleted=False, meeting__deleted=False
        ).only("id", "external_id", "meeting_id", "number", "name", "public")
    }
    adressen = {a for z in zeilen for a in _adressen_der_beratung(z[5])}
    genannte = {
        g.external_id: g
        for g in ris.organizations(bodies)
        .filter(external_id__in=adressen, deleted=False)
        .only("id", "external_id", "name", "short_name")
    }
    gewuenscht = frozenset(gremien)
    # Ruhender Vorgang: weder vorgelegt noch beraten im Zeitraum, dann ist eine Beratung ohne Sitzung nicht „geplant“
    seit = heute - OHNE_SITZUNG_ZEITRAUM
    zuletzt: dict[UUID, datetime] = {}
    for paper_id, sitzung_ext, *_ in zeilen:
        sitzung = sitzungen.get(sitzung_ext or "")
        if sitzung is not None and sitzung.start is not None and not sitzung.cancelled:
            zuletzt[paper_id] = max(zuletzt.get(paper_id, sitzung.start), sitzung.start)

    def gremien_der_sitzung(sitzung: OParlMeeting) -> tuple[str, frozenset[UUID]]:
        orgs = list(sitzung.organizations.all())
        name = ", ".join(o.short_name or o.name or "" for o in orgs if o.short_name or o.name)
        return name or sitzung.get_display_name(), frozenset(o.pk for o in orgs)

    kandidaten: dict[UUID, list[tuple[tuple[Any, ...], Beratung]]] = {}
    for paper_id, sitzung_ext, punkt_ext, rolle, entscheidet, roh in zeilen:
        vorlage = ergebnis[paper_id].paper
        sitzung = sitzungen.get(sitzung_ext or "")
        if sitzung is not None and sitzung.start is not None:
            name, gremium_ids = gremien_der_sitzung(sitzung)
            punkt = punkte.get(punkt_ext or "")
            if punkt is not None and punkt.meeting_id != sitzung.pk:
                punkt = None
            kommend = sitzung.start >= heute and not sitzung.cancelled
            beratung = Beratung(
                paper=vorlage,
                meeting=sitzung,
                agenda_item=punkt,
                gremium=name,
                gremium_ids=gremium_ids,
                vergangen=not kommend,
            )
            # Anstehende vor geplanten vor vergangenen; anstehende früh zuerst, vergangene spät zuerst
            rang: tuple[Any, ...] = (0, sitzung.start.timestamp()) if kommend else (2, -sitzung.start.timestamp())
        elif not sitzung_ext:
            bekannte = [genannte[a] for a in _adressen_der_beratung(roh) if a in genannte]
            vorgelegt = vorlage.date
            aktiv = (vorgelegt is not None and vorgelegt >= seit.date()) or (
                paper_id in zuletzt and zuletzt[paper_id] >= seit
            )
            if not bekannte or not aktiv:
                continue
            name = ", ".join(dict.fromkeys(" ".join((g.name or g.short_name or "").split()) for g in bekannte))
            beratung = Beratung(paper=vorlage, gremium=name, gremium_ids=frozenset(g.pk for g in bekannte))
            rolle_text = str(rolle or "").lower()
            entscheidend = bool(entscheidet) or "entscheid" in rolle_text or "beschlussfassung" in rolle_text
            rang = (1, 1 if entscheidend else 0)
        else:
            continue
        passend = 0 if not gewuenscht or gewuenscht & beratung.gremium_ids else 1
        kandidaten.setdefault(paper_id, []).append(((passend, *rang), beratung))
    for paper_id, liste in kandidaten.items():
        ergebnis[paper_id] = min(liste, key=lambda eintrag: eintrag[0])[1]
    return ergebnis


def agenda_items_for_import(bodies: Bodies, agenda_item_ids: Iterable[Any]) -> list[OParlAgendaItem]:
    """
    Nicht gelöschte Tagesordnungspunkte der Kommunen zu Kennungen, mit ihrer Sitzung, nach Sitzungsbeginn und Nummer:
    für den Import in die Tagesordnung einer Fraktionssitzung über Sitzungen hinweg. Unbekannte und fremde fehlen.
    """
    ids = _kennungen(agenda_item_ids)
    if not ids:
        return []
    punkte = list(
        OParlAgendaItem.objects.filter(
            pk__in=ids, deleted=False, meeting__deleted=False, meeting__body__in=bodies
        ).select_related("meeting")
    )
    punkte.sort(key=lambda p: (p.meeting.start or datetime.max.replace(tzinfo=UTC), ris.agenda_number_key(p.number)))
    return punkte


def papers_for_import(bodies: Bodies, paper_ids: Iterable[Any]) -> list[OParlPaper]:
    """Nicht gelöschte (und damit nicht zurückgenommene) Vorlagen der Kommunen in der Reihenfolge der Kennungen."""
    gefunden = ris.public_papers_by_ids(bodies, paper_ids)
    reihenfolge = _kennungen(paper_ids)
    return [gefunden[pk] for pk in dict.fromkeys(reihenfolge) if pk in gefunden]
