# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Session views.

Provides views for the Session RIS administration interface.
"""

from datetime import timedelta

from django.db.models import F
from django.urls import reverse
from django.utils import timezone
from django.views.generic import (
    TemplateView,
)

from ..models import (
    SessionAgendaItem,
    SessionApplication,
    SessionMeeting,
    SessionPaper,
)
from ..permissions import SessionViewMixin
from ..rahmen import OFFENE_ANTRAEGE
from ..rechte.katalog import SITZUNGSGELD
from ..services import audit_log_service, geschaeftsgang_service, joint_meeting_service

# =============================================================================
# DASHBOARD
# =============================================================================

#: Wegweiser für Rollen ohne Sitzungs-, Vorlagen- und Antragskacheln (Issue #708): Bereiche außerhalb des
#: Sitzungsdienstes, je mit genau den Rechten, die auch die Seite verlangt (eines genügt). Das Audit-Log hat
#: eine eigene Karte (Protokollkontrolle).
ROLE_AREAS = (
    (
        SITZUNGSGELD,
        "session:allowances",
        "Sitzungsgelder",
        "banknote",
        "Sitzungsgelder abrechnen, genehmigen und auszahlen",
    ),
    (("manage_devices",), "session:devices", "Endgeräte", "tablet", "Endgeräte für die digitale Ratsarbeit"),
    (
        ("manage_settings", "manage_users"),
        "session:settings",
        "Einstellungen",
        "settings",
        "Benutzer, Rollen und Einstellungen des Mandanten",
    ),
)


def role_areas(permissions, tenant_slug: str) -> list[dict]:
    """Bereiche aus :data:`ROLE_AREAS`, die die Person öffnen darf – ohne zusätzliche Rechte."""
    return [
        {"url": reverse(url_name, kwargs={"tenant_slug": tenant_slug}), "label": label, "icon": icon, "text": text}
        for needed, url_name, label, icon, text in ROLE_AREAS
        if any(perm in permissions for perm in needed)
    ]


def _anzahl(zahl: int, einzahl: str, mehrzahl: str) -> str:
    return f"{zahl} {einzahl if zahl == 1 else mehrzahl}"


def start_satz(stats: dict, review_count: int | None) -> str:
    """
    Ein Satz zum Stand für das Kopfband des Starts (Issue #944) statt Zählerkacheln: nur Zahlen, die die Person
    auch in den Listen sähe (``stats`` aus der Ansicht, ``review_count`` nur mit dem Prüfrecht).
    """
    teile = []
    if "meetings_upcoming" in stats:
        teile.append(_anzahl(stats["meetings_upcoming"], "anstehende Sitzung", "anstehende Sitzungen"))
    if "papers_draft" in stats:
        teile.append(_anzahl(stats["papers_draft"], "Vorlage in Bearbeitung", "Vorlagen in Bearbeitung"))
    if review_count is not None:
        teile.append(_anzahl(review_count, "Vorlage zur Prüfung", "Vorlagen zur Prüfung"))
    if "applications_pending" in stats:
        teile.append(_anzahl(stats["applications_pending"], "offener Antrag", "offene Anträge"))
    if not teile:
        return "Hier finden Sie die Bereiche Ihrer Rolle."
    if len(teile) == 1:
        return f"{teile[0]}."
    return f"{', '.join(teile[:-1])} und {teile[-1]}."


class DashboardView(SessionViewMixin, TemplateView):
    """Main dashboard for Session RIS."""

    template_name = "session/neu/start.html"
    permission_required = "view_dashboard"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        tenant = self.session_tenant
        today = timezone.localdate()  # Kalendertag in der Zeitzone der Kommune, wie die start__date-Filter
        permissions = self.session_permissions
        # Jede Kachel nur mit ihrem Fachrecht (Funktionstrennung, Issue #221): Das Dashboard-Recht
        # allein zeigt keine Sitzungen, Vorlagen oder Anträge
        # (mit Geltungsbereich die Objekte darin, Issue #773; die Filter grenzen die Listen ein)
        irgendwo = permissions.irgendwo_menge
        can_meetings = "view_meetings" in irgendwo
        can_papers = "view_papers" in irgendwo
        can_applications = "view_applications" in irgendwo
        can_review = "approve_papers" in irgendwo
        context.update(
            {
                "can_view_meetings": can_meetings,
                "can_view_papers": can_papers,
                "can_view_applications": can_applications,
            }
        )
        # Kontrollrollen (Revision, Datenschutz) sehen bewusst keine Fachinhalte; ohne Fachkachel bliebe das
        # Dashboard leer. Sie bekommen den Stand des Protokolls und Wegweiser in ihre Bereiche (Issue #708).
        if "view_audit_log" in permissions:
            context["audit_summary"] = audit_log_service.dashboard_summary(
                tenant, with_verify="export_audit_log" in permissions
            )
        if not (can_meetings or can_papers or can_applications or can_review):
            context["without_content_tiles"] = True
            context["role_areas"] = role_areas(permissions, tenant.slug)
        meetings = SessionMeeting.objects.filter(tenant=tenant).visible_to(permissions)
        papers = SessionPaper.objects.filter(tenant=tenant).visible_to(permissions)

        # Upcoming meetings (next 30 days) — Ö/NÖ nur für Berechtigte
        if can_meetings:
            upcoming = meetings.filter(
                start__date__gte=today,
                start__date__lte=today + timedelta(days=30),
                cancelled=False,
            )
            context["upcoming_meetings"] = upcoming.select_related("organization").order_by("start")[:5]

        # Fristwarnung Ladung (Issue #29): kommende Sitzungen ohne versandte
        # Einladung — „Ladung muss bis TT.MM. raus" (überfällige zuerst)
        if can_meetings:
            # Gemeinsame Sitzungen (Issue #317): längste Ladungsfrist der beteiligten Gremien
            pending_invitations = SessionMeeting.with_joint_flag(
                SessionMeeting.objects.filter(
                    tenant=tenant,
                    start__gte=timezone.now(),
                    cancelled=False,
                    invitation_sent_at__isnull=True,
                    meeting_state__in=["draft", "scheduled"],
                )
                .select_related("organization")
                .order_by("start")
            )
            pending_invitations = pending_invitations.visible_to(self.session_permissions)
            candidates = list(pending_invitations[:20])
            joint_meeting_service.prefetch_joint(candidates)
            warnings = sorted(candidates, key=lambda m: m.invitation_deadline)
            context["invitation_warnings"] = warnings

        # Beschlusskontrolle (Issue #37): überfällige Beschlüsse prominent warnen
        if can_meetings:
            overdue_resolutions = (
                SessionAgendaItem.objects.filter(
                    meeting__tenant=tenant,
                    vote_result="approved",
                    implementation_deadline__lt=today,
                )
                .exclude(implementation_status="done")
                .select_related("meeting__organization")
                .order_by("implementation_deadline")
            )
            overdue_resolutions = overdue_resolutions.visible_to(self.session_permissions)
            context["overdue_resolutions"] = list(overdue_resolutions[:5])
            context["overdue_resolutions_count"] = overdue_resolutions.count()

        # Recent papers — Ö/NÖ nur für Berechtigte
        if can_papers:
            context["recent_papers"] = papers.select_related("main_organization", "originator_organization").order_by(
                "-created_at"
            )[:5]

        # Pending applications
        open_applications = SessionApplication.objects.filter(
            permissions.antrag_q(),
            tenant=tenant,
            status__in=OFFENE_ANTRAEGE,
        )
        if can_applications:
            context["pending_applications"] = open_applications.order_by("-submitted_at")[:5]
            # Anträge der eigenen Ämter (Issue #1769), die nächste Antwortfrist zuerst; zuständig zu sein ersetzt das
            # Leserecht nicht
            context["department_applications"] = list(
                geschaeftsgang_service.meine_antraege(self.session_user)
                .filter(permissions.antrag_q())
                .order_by(F("response_due").asc(nulls_last=True), "submitted_at")[:5]
            )

        # Arbeitsvorrat „Meine zu prüfenden Vorlagen" (Issue #33)
        if can_review:
            review_papers = papers.filter(permissions.recht_q("vorlage.freigeben"), status="review")
            context["review_papers"] = review_papers.select_related("main_organization").order_by("created_at")[:5]

        # Zahlen für den Satz im Kopfband – nur, was die Person auch in den Listen sähe
        stats = {}
        if can_meetings:
            stats["meetings_upcoming"] = meetings.filter(start__date__gte=today, cancelled=False).count()
        if can_papers:
            stats["papers_draft"] = papers.filter(status="draft").count()
        if can_applications:
            stats["applications_pending"] = open_applications.count()
        context["stats"] = stats
        context["start_satz"] = start_satz(stats, context.get("papers_review_count", 0) if can_review else None)
        return context
