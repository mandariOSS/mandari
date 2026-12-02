# SPDX-License-Identifier: AGPL-3.0-or-later
"""Liste (mit Anlage per POST) und Detail-/Protokollseite der Fraktionssitzungen."""

import logging
import uuid

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.views.generic import TemplateView

from apps.common import local_time
from apps.common.feldverschluesselung import treffer_im_speicher
from apps.common.mixins import WorkViewMixin
from apps.work.befehle import ausfuehren, fraktionssitzungen
from apps.work.rahmen import NeueVorlageMixin
from apps.work.stats_text import faction_meetings_sentence
from hub.commands import Ergebnis
from hub.commands.problems import VALIDATION_KIND

from ..models import (
    FactionMeeting,
)

logger = logging.getLogger(__name__)
from ..agenda import standard_agenda_preview
from ..sitzungsarten import sichtbar_fuer, sitzung_oder_404
from ..visibility import can_view_internal
from ._helpers import _get_meeting_context

# Platzhalter in der Panel-URL (identisch mit PANEL_ITEM_PLACEHOLDER in frontend/alpine/faction-detail.ts)
PANEL_ITEM_PLACEHOLDER = uuid.UUID(int=0)


def _wants_standard_agenda(form) -> bool:
    """
    Standard-TOPs übernehmen? Der Dialog bietet sie als vorausgewähltes Kästchen an (``standard_agenda_offered``);
    nur wer es abwählt, legt die Sitzung ohne sie an.
    """
    return not form.get("standard_agenda_offered") or form.get("standard_agenda") == "on"


class FactionMeetingListView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """List of faction meetings. POST creates a new meeting (from modal). Neues Erscheinungsbild: Issue #951."""

    template_name = "work/faction/list.html"
    neue_vorlage = "work/faction/neu/sitzungen.html"
    permission_required = "faction.view_public"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "faction"

        # Sitzungsarten (Issue #1239): nur Sitzungen, die das Mitglied sehen darf
        sichtbar = sichtbar_fuer(self.membership, FactionMeeting.objects.filter(organization=self.organization))
        meetings = sichtbar.select_related("created_by__user", "schedule")

        # Filter by status
        status = self.request.GET.get("status")
        if status:
            meetings = meetings.filter(status=status)
            context["selected_status"] = status

        # Filter by time — meetings become "past" at midnight, not at start time
        time_filter = self.request.GET.get("time", "upcoming")
        now = timezone.now()
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if time_filter == "upcoming":
            meetings = meetings.filter(start__gte=today_start)
            context["selected_time"] = "upcoming"
        elif time_filter == "past":
            meetings = meetings.filter(start__lt=today_start)
            context["selected_time"] = "past"
        else:
            context["selected_time"] = "all"

        # Search
        search = self.request.GET.get("q", "").strip()
        if search:
            # Die Beschreibung ist verschlüsselt (#1695): im Speicher suchen
            meetings = meetings.filter(
                Q(title__icontains=search) | Q(pk__in=treffer_im_speicher(meetings, search, "description"))
            )
            context["search_query"] = search

        # Order
        meetings = meetings.order_by("start") if time_filter == "upcoming" else meetings.order_by("-start")

        # Annotate
        meetings = meetings.annotate(
            attendee_count=Count(
                "attendances", filter=Q(attendances__status__in=["confirmed", "present"]), distinct=True
            )
        )
        if self.neue_ansicht():
            from ..liste import mit_zahlen

            # TOPs je Sitzung für die Liste nach dem Muster (Issue #1071)
            meetings = mit_zahlen(meetings)

        # Pagination
        paginator = Paginator(meetings, 15)
        page = self.request.GET.get("page", 1)
        context["meetings"] = paginator.get_page(page)

        # Statistics
        all_meetings = sichtbar
        context["stats"] = {
            "total": all_meetings.count(),
            "upcoming": all_meetings.filter(start__gte=today_start).count(),
            "pending_protocol": all_meetings.filter(status="completed", protocol_approved=False).count(),
        }
        # Zahlen im Satz statt als Zählerkacheln (Issue #851)
        context["stats_sentence"] = faction_meetings_sentence(context["stats"])

        context["status_choices"] = FactionMeeting.STATUS_CHOICES
        if self.neue_ansicht():
            from apps.work.meetings.neu import ZEITRAEUME

            # Zeitraum als drei Textlinks (Issue #951), dieselben Werte wie bisher
            context["zeitraeume"] = ZEITRAEUME
            context.update(self._muster_kontext(context, time_filter, today_start))

        # Teilnahmenachweis (Issue #68): Standard-Zeitraum + Sammel-Export-Recht
        from datetime import date as _date

        from ..invitations import can_confirm_attendance

        today = timezone.localdate()
        context["certificate_default_from"] = _date(today.year, 1, 1)
        context["certificate_default_to"] = today
        context["can_export_attendance"] = can_confirm_attendance(self.membership)

        # Dialog „Neue Sitzung“: Tagesordnung, die die Sitzung erhält (Issue #872)
        if self.membership.has_permission("faction.create"):
            context["standard_agenda_preview"] = standard_agenda_preview(
                self.organization, may_view_internal=can_view_internal(self.membership)
            )

        return context

    def _muster_kontext(self, context, time_filter, today_start) -> dict:
        """
        Liste nach dem Muster (Issue #1071): Stand je Zeile, „Vergangene“ unter den kommenden Sitzungen,
        Satz im Kopfband und die Nebenspalte (Sitzungsreihe, Automatik, Pausen). Nur lesend.
        """
        from .. import liste

        intern = can_view_internal(self.membership)
        seite = context["meetings"]
        kontext = {
            "zeilen": liste.zeilen(seite, self.organization, intern=intern),
            "kopf_satz": liste.naechste_satz(self.organization, context["stats_sentence"], self.membership),
            "reihen": liste.reihen(self.organization, self.membership),
            "automatik": liste.automatik(self.organization, self.membership),
            "zuletzt": [],
        }
        # Wie im Muster: unter den kommenden die letzten drei vergangenen, „Ältere Sitzungen anzeigen“ führt zu
        # Zeitraum „Vergangene“. Nur auf der ersten Seite ohne Suche und Statusfilter.
        ungefiltert = not context.get("search_query") and not context.get("selected_status")
        if time_filter == "upcoming" and ungefiltert and seite.number == 1:
            vergangen = liste.mit_zahlen(
                sichtbar_fuer(self.membership, FactionMeeting.objects.filter(organization=self.organization))
                .filter(start__lt=today_start)
                .select_related("schedule")
                .annotate(
                    attendee_count=Count(
                        "attendances", filter=Q(attendances__status__in=["confirmed", "present"]), distinct=True
                    )
                )
                .order_by("-start")
            )[:3]
            kontext["zuletzt"] = liste.zeilen(vergangen, self.organization, intern=intern)
        return kontext

    def post(self, request, *args, **kwargs):
        """
        Neue Sitzung aus dem Dialog anlegen (Befehl ``work.factionmeeting.create``, Issue #1590). Die View liest nur
        das Formular; Rechte, Tag und Uhrzeit, Videolink und das Anlegen prüft der Befehl.
        """
        form = request.POST
        inhalt = {
            "title": form.get("title", "").strip(),
            "location": form.get("location", "").strip(),
            "is_virtual": form.get("is_virtual") == "on",
            "video_link": form.get("video_link", "").strip(),
            "description": form.get("description", ""),
            "status": "draft" if form.get("save_as") == "draft" else "planned",
            "rsvp_enabled": form.get("rsvp_enabled") == "on",
            # Standard-Tagesordnung (Issue #872): im Dialog abwählbar, sonst immer übernommen
            "standard_agenda": _wants_standard_agenda(form),
        }
        if form.get("start_date"):
            inhalt["start_date"] = form["start_date"]
        if "start_time" in form:
            inhalt["start_time"] = form["start_time"]
        ergebnis = ausfuehren(request, fraktionssitzungen.ANLEGEN, inhalt)
        if not ergebnis.ok or ergebnis.quittung is None:
            messages.error(request, _anlegen_meldung(ergebnis))
            return redirect("work:faction", org_slug=self.organization.slug)

        meeting = sitzung_oder_404(self.membership, self.organization, ergebnis.quittung.aggregate_id)
        messages.success(request, "Sitzung erfolgreich erstellt.")
        notice = local_time.ambiguous_notice(meeting.start, label="Beginn")
        if notice:
            messages.warning(request, notice)
        return redirect("work:faction_detail", org_slug=self.organization.slug, meeting_id=meeting.id)


def _anlegen_meldung(ergebnis: Ergebnis) -> str:
    """Meldung zu einem abgelehnten Anlegen wie bisher: Recht, ungültiger Tag oder Uhrzeit, sonst der Satz des Befehls."""
    problem = ergebnis.problem
    if problem is not None and problem.status == 403:
        return "Keine Berechtigung zum Erstellen von Sitzungen."
    if (
        problem is not None
        and problem.kind == VALIDATION_KIND
        and {"start_date", "start_time"} & set(ergebnis.feldfehler)
    ):
        return fraktionssitzungen.DATUM_UNGUELTIG
    return ergebnis.meldung


# ---------------------------------------------------------------------------
# 2. Detail (= Protocol page)
# ---------------------------------------------------------------------------


class FactionMeetingDetailView(WorkViewMixin, TemplateView):
    """Combined detail + protocol page."""

    template_name = "work/faction/detail.html"
    permission_required = "faction.view_public"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "faction"

        meeting = sitzung_oder_404(self.membership, self.organization, kwargs.get("meeting_id"))

        # Neue Sitzungsansicht der laufenden Sitzung (Issue #874) hinter dem Schalter der Organisation;
        # ``?ansicht=bisher`` öffnet weiterhin die bisherige Seite mit allen Funktionen
        from .. import sitzung
        from . import session

        if sitzung.zeigt_sitzungsansicht(meeting, self.request.GET.get("ansicht")):
            self.template_name = session.SEITE
            context.update(session.seiten_kontext(self, meeting, self.request.GET.get("top")))
            return context

        # Vor der Sitzung (Entwurf, geplant, eingeladen) die Seite nach dem Muster (Issue #1071, Schritt 2)
        from .. import vorbereiten as vorbereiten_logik
        from . import vorbereiten

        if vorbereiten_logik.zeigt_vorbereitung(meeting, self.request.GET.get("ansicht")):
            self.template_name = vorbereiten_logik.SEITE
            context.update(vorbereiten.seiten_kontext(self, meeting, self.request))
            return context

        # Nach der Sitzung (abgeschlossen, abgesagt) die Seite nach dem Muster (Issue #1071, Schritt 3)
        from .. import protokoll as protokoll_logik
        from . import protokoll

        if protokoll_logik.zeigt_protokoll(meeting, self.request.GET.get("ansicht")):
            self.template_name = protokoll_logik.SEITE
            context.update(protokoll.seiten_kontext(self, meeting, self.request))
            return context

        context.update(_get_meeting_context(self, meeting))
        # Versandergebnis und Hinweis auf die Testmail wie auf der neuen Seite (Issue #855)
        context.update(vorbereiten_logik.bisherige_ansicht(meeting, self.membership))
        # Konfiguration der Alpine-Komponente `factionDetail` (frontend/alpine/faction-detail.ts):
        # Panel-URL mit Platzhalter-UUID, die clientseitig durch die TOP-ID ersetzt wird; Aktions-URL für die
        # Löschdialoge, die ihre Folgen beim Öffnen laden (Issue #897)
        context["detail_config"] = {
            "actionUrl": reverse(
                "work:faction_action", kwargs={"org_slug": self.organization.slug, "meeting_id": meeting.id}
            ),
            "panelUrlTemplate": reverse(
                "work:faction_item_panel",
                kwargs={
                    "org_slug": self.organization.slug,
                    "meeting_id": meeting.id,
                    "item_id": PANEL_ITEM_PLACEHOLDER,
                },
            ),
        }
        return context


# ---------------------------------------------------------------------------
# 3. Central Action Handler
# ---------------------------------------------------------------------------
