# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Übergreifende Suche im Session-Bereich (Issue #45).

ORM-basierte Suche über Vorlagen, Sitzungen, TOPs/Beschlüsse, Protokolle,
Anlagen (inkl. extrahiertem Text) und Anträge. Jede Trefferart wird über
die jeweilige Berechtigung und Ö/NÖ-Sichtbarkeit gefiltert. Verschlüsselte
NÖ-Inhalte (z. B. NÖ-Protokollteile) sind bewusst nicht durchsuchbar.
"""

import contextlib

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Q
from django.views.generic import TemplateView

from apps.common.feldverschluesselung import treffer_im_speicher
from apps.common.params import text_param

from ..models import (
    SessionAgendaItem,
    SessionApplication,
    SessionFile,
    SessionLegislativeTerm,
    SessionMeeting,
    SessionOrganization,
    SessionPaper,
    SessionProtocol,
)
from ..permissions import SessionViewMixin
from ..rahmen import neues_design
from ..services import joint_meeting_service
from .terms import meeting_term_filter, term_date_filter

RESULT_LIMIT = 25


class SessionSearchView(SessionViewMixin, TemplateView):
    """Suchseite mit Filtern nach Gremium, Wahlperiode, Jahr und Trefferart."""

    template_name = "session/search/results.html"
    permission_required = "view_dashboard"

    def get_template_names(self):
        # Neues Erscheinungsbild je Mandant (Issue #944, Teil 3); die bisherige Seite bleibt unverändert
        return ["session/neu/suche.html"] if neues_design(self.session_tenant) else [self.template_name]

    def _filters(self):
        request = self.request
        filters = {"organization": None, "year": None, "term": None, "kind": ""}

        org_id = request.GET.get("organization")
        if org_id:
            with contextlib.suppress(ValueError, DjangoValidationError):
                filters["organization"] = SessionOrganization.objects.filter(
                    tenant=self.session_tenant, pk=org_id
                ).first()

        year = request.GET.get("year", "")
        if year.isdigit() and 2000 <= int(year) <= 2100:
            filters["year"] = int(year)

        term_id = request.GET.get("term")
        if term_id:
            with contextlib.suppress(ValueError, DjangoValidationError):
                filters["term"] = SessionLegislativeTerm.objects.filter(tenant=self.session_tenant, pk=term_id).first()

        kind = request.GET.get("kind", "")
        if kind in ("papers", "meetings", "resolutions", "protocols", "files", "applications"):
            filters["kind"] = kind
        return filters

    def _meeting_scope(self, filters):
        """Sitzungs-Queryset gemäß Filtern und Ö/NÖ-Recht (Basis für TOPs/Protokolle)."""
        qs = SessionMeeting.objects.filter(tenant=self.session_tenant)
        if not self.has_permission("view_non_public_meetings"):
            qs = qs.filter(is_public=True)
        if filters["organization"]:
            # Auch gemeinsame Sitzungen, an denen das Gremium beteiligt ist (Issue #317)
            qs = qs.filter(pk__in=SessionMeeting.objects.filter(SessionMeeting.organization_q(filters["organization"])))
        if filters["year"]:
            qs = qs.filter(start__year=filters["year"])
        if filters["term"]:
            qs = qs.filter(meeting_term_filter(filters["term"]))
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        query = text_param(self.request.GET.get("q"))
        filters = self._filters()

        results = {}
        total = 0
        if len(query) >= 2:
            meetings_scope = self._meeting_scope(filters)
            wants = lambda kind: not filters["kind"] or filters["kind"] == kind  # noqa: E731

            # Vorlagen
            if wants("papers") and self.has_permission("view_papers"):
                papers = SessionPaper.objects.filter(tenant=self.session_tenant)
                if not self.has_permission("view_non_public_papers"):
                    papers = papers.filter(is_public=True)
                if filters["organization"]:
                    papers = papers.filter(
                        Q(main_organization=filters["organization"])
                        | Q(originator_organization=filters["organization"])
                    )
                if filters["year"]:
                    papers = papers.filter(
                        Q(date__year=filters["year"]) | Q(date__isnull=True, created_at__year=filters["year"])
                    )
                if filters["term"]:
                    # Wie die Vorlagenliste (?term=): Vorlagendatum im Zeitraum der Wahlperiode
                    papers = papers.filter(term_date_filter(filters["term"]))
                # Sachverhalt und Beschlussvorschlag sind verschlüsselt (#1695): im Speicher gesucht, unter den schon
                # eingegrenzten Vorlagen
                papers = papers.filter(
                    Q(name__icontains=query)
                    | Q(reference__icontains=query)
                    | Q(pk__in=treffer_im_speicher(papers, query, "main_text", "resolution_text"))
                )
                results["papers"] = list(
                    papers.select_related("main_organization").order_by("-created_at")[:RESULT_LIMIT]
                )

            # Sitzungen
            if wants("meetings") and self.has_permission("view_meetings"):
                # Ort und Raum sind verschlüsselt (#1695): im Speicher gesucht
                meetings = meetings_scope.filter(
                    Q(name__icontains=query) | Q(pk__in=treffer_im_speicher(meetings_scope, query, "location", "room"))
                )
                results["meetings"] = list(
                    SessionMeeting.with_joint_flag(meetings.select_related("organization")).order_by("-start")[
                        :RESULT_LIMIT
                    ]
                )
                joint_meeting_service.prefetch_joint(results["meetings"])

            # TOPs / Beschlüsse
            if wants("resolutions") and self.has_permission("view_meetings"):
                textfelder = ["resolution_text"]
                # Protokolltext nur mit dem Recht für Niederschriften: Sonst zeigten Treffer und Nichttreffer,
                # was in einer Niederschrift steht, die die Person nicht öffnen darf
                if self.has_permission("view_protocols"):
                    textfelder.append("protocol_note")
                items = SessionAgendaItem.objects.filter(meeting__in=meetings_scope)
                if not self.has_permission("view_non_public_meetings"):
                    items = items.filter(is_public=True)
                # Beschluss- und Protokolltext sind verschlüsselt (#1695): im Speicher gesucht
                items = items.filter(
                    Q(name__icontains=query)
                    | Q(resolution_number__icontains=query)
                    | Q(pk__in=treffer_im_speicher(items, query, *textfelder))
                )
                results["resolutions"] = list(
                    items.select_related("meeting__organization").order_by("-meeting__start")[:RESULT_LIMIT]
                )

            # Protokolle (nur unverschlüsselter Ö-Teil)
            if wants("protocols") and self.has_permission("view_protocols"):
                # Der Inhalt ist verschlüsselt (#1695): im Speicher suchen
                protocols = SessionProtocol.objects.filter(meeting__in=meetings_scope)
                protocols = protocols.filter(pk__in=treffer_im_speicher(protocols, query, "content"))
                results["protocols"] = list(
                    protocols.select_related("meeting__organization").order_by("-meeting__start")[:RESULT_LIMIT]
                )

            # Anlagen (Dateiname + extrahierter Text): nur Anlagen, die die Person herunterladen dürfte –
            # Sichtrecht des Elternobjekts, NÖ-Anlage oder NÖ-Elternobjekt nur mit NÖ-Recht. Sonst nennte
            # die Trefferliste NÖ-Kontext, und die Volltextsuche verriete den Inhalt Wort für Wort.
            if wants("files") and self.session_permissions & {"view_meetings", "view_papers", "view_applications"}:
                files = SessionFile.objects.filter(tenant=self.session_tenant).visible_to(self.session_permissions)
                # Name und erkannter Text sind verschlüsselt (#1695): im Speicher suchen
                files = files.filter(pk__in=treffer_im_speicher(files, query, "name", "text_content"))
                if filters["organization"]:
                    files = files.filter(
                        SessionMeeting.organization_q(filters["organization"], "meeting__")
                        | SessionMeeting.organization_q(filters["organization"], "agenda_item__meeting__")
                        | Q(paper__main_organization=filters["organization"])
                    ).distinct()
                if filters["year"]:
                    files = files.filter(created_at__year=filters["year"])
                if filters["term"]:
                    # Wie der Jahresfilter: Zeitpunkt des Hochladens
                    files = files.filter(term_date_filter(filters["term"], "created_at__date"))
                # Gesucht wird im Text, angezeigt wird er nicht
                results["files"] = list(
                    files.select_related("paper", "meeting", "agenda_item__meeting", "application")
                    .defer("text_content")
                    .order_by("-created_at")[:RESULT_LIMIT]
                )

            # Anträge
            if wants("applications") and self.has_permission("view_applications"):
                applications = SessionApplication.objects.filter(tenant=self.session_tenant)
                # Titel und Einreicher sind verschlüsselt (#1695): im Speicher suchen, das Aktenzeichen in der Datenbank
                applications = applications.filter(
                    Q(pk__in=treffer_im_speicher(applications, query, "title", "submitter_name"))
                    | Q(reference__icontains=query)
                )
                if filters["organization"]:
                    # Gremienfilter: das Zielgremium des Antrags
                    applications = applications.filter(target_organization=filters["organization"])
                if filters["year"]:
                    applications = applications.filter(submitted_at__year=filters["year"])
                if filters["term"]:
                    applications = applications.filter(term_date_filter(filters["term"], "submitted_at__date"))
                results["applications"] = list(applications.order_by("-submitted_at")[:RESULT_LIMIT])

            total = sum(len(v) for v in results.values())

        context.update(
            {
                "query": query,
                "results": results,
                "total": total,
                "result_limit": RESULT_LIMIT,
                "filters": filters,
                "organizations": SessionOrganization.objects.filter(
                    tenant=self.session_tenant, is_active=True
                ).order_by("name"),
                "terms": SessionLegislativeTerm.objects.filter(tenant=self.session_tenant).order_by("-start_date"),
                "kind_choices": [
                    ("", "Alles"),
                    ("papers", "Vorlagen"),
                    ("meetings", "Sitzungen"),
                    ("resolutions", "TOPs & Beschlüsse"),
                    ("protocols", "Protokolle"),
                    ("files", "Anlagen"),
                    ("applications", "Anträge"),
                ],
            }
        )
        return context
