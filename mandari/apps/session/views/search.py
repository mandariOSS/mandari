# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Übergreifende Suche im Session-Bereich (Issue #45).

ORM-basierte Suche über Vorlagen, Sitzungen, TOPs/Beschlüsse, Protokolle,
Anlagen (inkl. extrahiertem Text) und Anträge. Jede Trefferart wird über
die jeweilige Berechtigung und Ö/NÖ-Sichtbarkeit gefiltert. Verschlüsselte
NÖ-Inhalte (z. B. NÖ-Protokollteile) sind bewusst nicht durchsuchbar.
"""

import contextlib
from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Q
from django.urls import reverse
from django.views.generic import TemplateView

from apps.common.feldverschluesselung import sortiert, treffer_im_speicher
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
from ..services import joint_meeting_service, resolution_service
from .resolutions import mit_recht
from .terms import meeting_term_filter, term_date_filter

RESULT_LIMIT = 25


class SessionSearchView(SessionViewMixin, TemplateView):
    """Suchseite mit Filtern nach Gremium, Wahlperiode, Jahr und Trefferart."""

    template_name = "session/neu/suche.html"
    permission_required = "view_dashboard"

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
        qs = qs.visible_to(self.session_permissions)
        if filters["organization"]:
            # Auch gemeinsame Sitzungen, an denen das Gremium beteiligt ist (Issue #317)
            qs = qs.filter(pk__in=SessionMeeting.objects.filter(SessionMeeting.organization_q(filters["organization"])))
        if filters["year"]:
            qs = qs.filter(start__year=filters["year"])
        if filters["term"]:
            qs = qs.filter(meeting_term_filter(filters["term"]))
        return qs

    def _ziel_des_punkts(self, item: SessionAgendaItem, sitzungen: set[Any]) -> str:
        """Seite, die diese Person zu einem Tagesordnungspunkt öffnen darf; leer, wenn es keine gibt."""
        slug = self.session_tenant.slug
        if item.pk in sitzungen:
            return reverse("session:meeting_detail", kwargs={"tenant_slug": slug, "meeting_id": item.meeting_id})
        if item.vote_result in resolution_service.DECIDED_RESULTS:
            return reverse("session:resolution_extract_pdf", kwargs={"tenant_slug": slug, "item_id": item.pk})
        return ""

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        query = text_param(self.request.GET.get("q"))
        filters = self._filters()
        # Bereiche, in denen die Person etwas sehen darf, auch nur mit Geltungsbereich (Issue #773): Die Filter
        # (``visible_to``, ``recht_q``, ``antrag_q``) lassen nur Treffer daraus zu
        zugriff = self.session_permissions
        irgendwo = zugriff.irgendwo_menge

        results = {}
        total = 0
        if len(query) >= 2:
            meetings_scope = self._meeting_scope(filters)
            wants = lambda kind: not filters["kind"] or filters["kind"] == kind  # noqa: E731

            # Vorlagen
            if wants("papers") and "view_papers" in irgendwo:
                papers = SessionPaper.objects.filter(tenant=self.session_tenant)
                papers = papers.visible_to(self.session_permissions)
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
                # Betreff, Sachverhalt und Beschlussvorschlag sind verschlüsselt (#1695): im Speicher gesucht, unter
                # den schon eingegrenzten Vorlagen
                papers = papers.filter(
                    Q(reference__icontains=query)
                    | Q(pk__in=treffer_im_speicher(papers, query, "name", "main_text", "resolution_text"))
                )
                results["papers"] = list(
                    papers.select_related("main_organization").order_by("-created_at")[:RESULT_LIMIT]
                )

            # Sitzungen
            if wants("meetings") and "view_meetings" in irgendwo:
                # Name, Ort und Raum sind verschlüsselt (#1695): im Speicher gesucht
                meetings = meetings_scope.filter(
                    pk__in=treffer_im_speicher(meetings_scope, query, "name", "location", "room")
                )
                results["meetings"] = list(
                    SessionMeeting.with_joint_flag(meetings.select_related("organization")).order_by("-start")[
                        :RESULT_LIMIT
                    ]
                )
                joint_meeting_service.prefetch_joint(results["meetings"])

            # TOPs / Beschlüsse
            if wants("resolutions") and "beschluss.sehen" in irgendwo:
                textfelder = ["name", "resolution_text"]
                items = SessionAgendaItem.objects.filter(meeting__in=meetings_scope)
                items = items.visible_to(zugriff).filter(zugriff.recht_q("beschluss.sehen", "meeting__"))
                # Protokolltext nur mit dem Recht für Niederschriften: Sonst zeigten Treffer und Nichttreffer,
                # was in einer Niederschrift steht, die die Person nicht öffnen darf
                treffer = Q(resolution_number__icontains=query)
                if zugriff.mandantenweit("niederschrift.sehen"):
                    textfelder.append("protocol_note")
                elif "niederschrift.sehen" in irgendwo:
                    mit_niederschrift = items.filter(zugriff.recht_q("niederschrift.sehen", "meeting__"))
                    treffer |= Q(pk__in=treffer_im_speicher(mit_niederschrift, query, "protocol_note"))
                # Betreff, Beschluss- und Protokolltext sind verschlüsselt (#1695): im Speicher gesucht
                items = items.filter(treffer | Q(pk__in=treffer_im_speicher(items, query, *textfelder)))
                results["resolutions"] = list(
                    items.select_related("meeting__organization").order_by("-meeting__start")[:RESULT_LIMIT]
                )
                # Ohne „Sitzungen sehen“ führt der Treffer auf den Beschlussauszug, ohne Beschluss nirgendwohin
                sitzungen = mit_recht(self, results["resolutions"], "sitzung.sehen")
                for item in results["resolutions"]:
                    item.ziel = self._ziel_des_punkts(item, sitzungen)

            # Protokolle (nur unverschlüsselter Ö-Teil)
            if wants("protocols") and "view_protocols" in irgendwo:
                # Der Inhalt ist verschlüsselt (#1695): im Speicher suchen
                protocols = SessionProtocol.objects.filter(
                    zugriff.recht_q("niederschrift.sehen", "meeting__"), meeting__in=meetings_scope
                )
                protocols = protocols.filter(pk__in=treffer_im_speicher(protocols, query, "content"))
                results["protocols"] = list(
                    protocols.select_related("meeting__organization").order_by("-meeting__start")[:RESULT_LIMIT]
                )

            # Anlagen (Dateiname + extrahierter Text): nur Anlagen, die die Person herunterladen dürfte –
            # Sichtrecht des Elternobjekts, NÖ-Anlage oder NÖ-Elternobjekt nur mit NÖ-Recht. Sonst nennte
            # die Trefferliste NÖ-Kontext, und die Volltextsuche verriete den Inhalt Wort für Wort.
            if wants("files") and irgendwo & {"view_meetings", "view_papers", "view_applications"}:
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
            if wants("applications") and "view_applications" in irgendwo:
                applications = SessionApplication.objects.filter(zugriff.antrag_q(), tenant=self.session_tenant)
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
                "organizations": sortiert(
                    SessionOrganization.objects.filter(tenant=self.session_tenant, is_active=True), "name"
                ),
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
