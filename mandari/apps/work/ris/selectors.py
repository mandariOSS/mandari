# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Lesende Zugriffe für die RIS-Datenansicht im Work-Portal (Issue #160, Service-Layer).

Die Abfragen auf den RIS-Bestand stehen in der Lese-Fassade ``hub.ris.recherche`` (Issue #1590); dieses Modul gibt sie
unter ihren bisherigen Namen weiter, damit die Views wie bisher ``selectors.<funktion>`` rufen. Alle Abfragen sind an
die Kommunen (``OParlBody``) einer Organisation gebunden; was mandari Session zurückgenommen hat, lässt die Fassade aus.

Die Beschlusskontrolle liest auf dem bisherigen Weg (``RIS_DECISION_TRACKING=session``) die Session-Mandanten, die mit
diesen Kommunen verknüpft sind (unten); der Weg über den RIS-Bestand steht in ``apps.work.ris.beschluesse``.
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from django.db.models import Q, QuerySet
from django.utils import timezone

from apps.common.feldverschluesselung import sortiert, treffer_im_speicher
from apps.session.models import SessionAgendaItem, SessionOrganization, SessionTenant
from apps.session.services.resolution_service import DECIDED_ITEMS_ORDERING, DECIDED_RESULTS
from apps.tenants.models import Organization
from hub.ris import recherche

if TYPE_CHECKING:
    from insight_core.models import OParlBody

Bodies = QuerySet["OParlBody"]

# Abfragen der Recherche aus der Lese-Fassade (Issue #1590), unter den bisherigen Namen
agenda_items_with_papers = recherche.agenda_items_with_papers
enriched_consultations = recherche.enriched_consultations
files_queryset = recherche.files_queryset
filter_organizations = recherche.filter_organizations
meeting_in_bodies = recherche.meeting_in_bodies
meeting_years = recherche.meeting_years
meetings_in_bodies = recherche.meetings_in_bodies
meetings_queryset = recherche.meetings_queryset
organization_in_bodies = recherche.organization_in_bodies
organization_meetings = recherche.organization_meetings
organization_members = recherche.organization_members
organization_tab_counts = recherche.organization_tab_counts
organizations_for_filter = recherche.organizations_for_filter
organizations_in_bodies = recherche.organizations_in_bodies
organizations_with_meeting_info = recherche.organizations_with_meeting_info
orm_search = recherche.orm_search
overview_stats = recherche.overview_stats
paper_files = recherche.paper_files
paper_in_bodies = recherche.paper_in_bodies
paper_types = recherche.paper_types
paper_years = recherche.paper_years
papers_in_bodies = recherche.papers_in_bodies
papers_in_order = recherche.papers_in_order
paper_type_counts = recherche.paper_type_counts
public_agenda_items_in_order = recherche.public_agenda_items_in_order
papers_queryset = recherche.papers_queryset
person_in_bodies = recherche.person_in_bodies
person_memberships = recherche.person_memberships
persons_in_bodies = recherche.persons_in_bodies
persons_queryset = recherche.persons_queryset
ranked_organizations = recherche.ranked_organizations
recent_papers = recherche.recent_papers
search_committees = recherche.search_committees
search_paper_types = recherche.search_paper_types
upcoming_meetings = recherche.upcoming_meetings
withdrawn_meeting = recherche.withdrawn_meeting
withdrawn_organization = recherche.withdrawn_organization
withdrawn_paper = recherche.withdrawn_paper
withdrawn_person = recherche.withdrawn_person

#: Ortsräte bzw. Stadtbezirksräte beschließen in ihrer Ortschaft ebenfalls (Issue #757)
DECISION_ORGANIZATION_TYPES = ("council", "committee", "advisory", "local_council")


# ---------------------------------------------------------------------------
# Kommunen der Organisation
# ---------------------------------------------------------------------------


def bodies_for_organization(organization: Organization) -> Bodies:
    """Alle verknüpften Kommunen (M2M ``bodies`` + primärer FK ``body``), dedupliziert."""
    return cast("QuerySet[OParlBody]", cast(Any, organization).get_all_bodies())


def primary_body(organization: Organization) -> OParlBody | None:
    """Primäre Kommune (FK), Fallback: erste verknüpfte Kommune."""
    return cast("OParlBody | None", cast(Any, organization).get_primary_body())


# ---------------------------------------------------------------------------
# Dokumente
# ---------------------------------------------------------------------------


def annotate_files_with_context(files: Any) -> None:
    """Hängt ``context_info`` (Gremium, Sitzung, TOP) an eine Seite Dateien."""
    from insight_core.views import _annotate_files_with_context

    cast(Any, _annotate_files_with_context)(files)


# ---------------------------------------------------------------------------
# Beschlusskontrolle (Session-Mandanten der Kommunen)
# ---------------------------------------------------------------------------


def session_tenants(bodies: Bodies) -> QuerySet[SessionTenant]:
    """Aktive Verwaltungs-Mandanten, die mit den Kommunen verknüpft sind."""
    return SessionTenant.objects.filter(oparl_body__in=bodies, is_active=True)


def decided_items(tenants: QuerySet[SessionTenant]) -> QuerySet[SessionAgendaItem]:
    """Öffentliche, entschiedene TOPs öffentlicher Sitzungen (nie nicht-öffentliche Inhalte)."""
    return (
        SessionAgendaItem.objects.filter(
            meeting__tenant__in=tenants,
            vote_result__in=DECIDED_RESULTS,
            is_public=True,
            meeting__is_public=True,
        )
        .exclude(is_withdrawn=True)
        .select_related("meeting__organization", "meeting__tenant", "paper")
        .order_by(*DECIDED_ITEMS_ORDERING)
    )


def decision_detail(bodies: Bodies, item_id: Any) -> tuple[QuerySet[SessionTenant] | None, SessionAgendaItem | None]:
    """
    Ein Beschluss für die Detailseite (Issue #951) aus derselben Auswahl wie die Liste (öffentlich, entschieden,
    Verwaltungen der eigenen Kommunen): (Verwaltungen, Beschluss). Ohne verknüpfte Verwaltung (None, None), ohne
    passenden Beschluss (Verwaltungen, None).
    """
    tenants = session_tenants(bodies)
    if not tenants.exists():
        return None, None
    return tenants, decided_items(tenants).filter(pk=item_id).first()


def filter_decisions(
    items: QuerySet[SessionAgendaItem], *, organization_id: str = "", year: str = "", query: str = ""
) -> QuerySet[SessionAgendaItem]:
    """Filter nach Gremium, Jahr und Volltext (Titel, Beschlusstext, Nummer, Adressat)."""
    if organization_id:
        # Unbekannte Kennung aus der Adresse (etwa ?organization=abc) ergibt eine leere Liste statt eines Serverfehlers
        try:
            UUID(organization_id)
        except ValueError:
            return items.none()
        items = items.filter(Q(meeting__organization_id=organization_id))
    if year.isdigit():
        items = items.filter(meeting__start__year=int(year))
    if query:
        # Betreff, Beschlusstext und Adressat sind verschlüsselt (#1695): im Speicher gesucht, unter den schon
        # gefilterten
        items = items.filter(
            Q(resolution_number__icontains=query)
            | Q(pk__in=treffer_im_speicher(items, query, "name", "resolution_text", "implementation_recipient"))
        )
    return items


def overdue_filter(today: date) -> Q:
    """Beschlossen, Frist überschritten und nicht umgesetzt."""
    return Q(vote_result="approved", implementation_deadline__lt=today) & ~Q(implementation_status="done")


def filter_implementation(
    items: QuerySet[SessionAgendaItem], *, status: str = "", overdue_only: bool = False, today: date
) -> QuerySet[SessionAgendaItem]:
    """Filter nach Umsetzungsstand (nur beschlossene) und Fristüberschreitung."""
    if status in dict(SessionAgendaItem.IMPLEMENTATION_CHOICES):
        items = items.filter(vote_result="approved", implementation_status=status)
    if overdue_only:
        items = items.filter(overdue_filter(today))
    return items


def tracking_stats(items: QuerySet[SessionAgendaItem], today: date) -> dict[str, int]:
    """Ampel-Kennzahlen zum Umsetzungsstand."""
    approved = items.filter(vote_result="approved")
    return {
        "open": approved.filter(implementation_status="open").count(),
        "in_progress": approved.filter(implementation_status="in_progress").count(),
        "done": approved.filter(implementation_status="done").count(),
        "deferred": approved.filter(implementation_status="deferred").count(),
        "overdue": items.filter(overdue_filter(today)).count(),
        "total": items.count(),
    }


def decision_organizations(tenants: QuerySet[SessionTenant]) -> list[SessionOrganization]:
    """Beschlussfassende Gremien der Mandanten (Rat, Ausschüsse, Beiräte), nach Namen (verschlüsselt, #1695)."""
    return sortiert(
        SessionOrganization.objects.filter(
            tenant__in=tenants, is_active=True, organization_type__in=DECISION_ORGANIZATION_TYPES
        ),
        "name",
    )


def decision_years(tenants: QuerySet[SessionTenant]) -> list[int]:
    """Jahre mit öffentlichen Beschlüssen, absteigend."""
    starts = SessionAgendaItem.objects.filter(
        meeting__tenant__in=tenants, vote_result__in=DECIDED_RESULTS, is_public=True
    ).values_list("meeting__start", flat=True)
    return sorted({timezone.localtime(d).year for d in starts if d}, reverse=True)
