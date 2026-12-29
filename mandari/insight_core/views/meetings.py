# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Views für Mandari Insight Core.

Server-Side Rendering mit Django Templates + HTMX.
"""

import contextlib
from datetime import datetime, timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.http import Http404, HttpResponse, JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET
from django.views.generic import DetailView, ListView, TemplateView

from apps.common.formatting import MONTH_ABBREVIATIONS
from hub.live import selectors as live_selectors
from hub.ris import selectors as ris_selectors
from hub.ris.original import seite_im_ris

from .. import sitzung_stand
from ..models import OParlBody
from ..services import indexierung, mitreden, ortsschutz, sitzungsabbruch
from ..services.ergebnis import angekuendigt, ergebnis
from ..services.feed_eintraege import ANGEKUENDIGT_SATZ
from ..services.sitzung_kalender import ics_ereignis, tagesordnung_vorhanden
from ._helpers import ActiveBodyRequiredMixin, BegrenzteSeitenMixin, FilterInAdresseMixin, get_active_body
from ._withdrawn import withdrawn_response

# =============================================================================
# Termine (Meetings)
# =============================================================================


class MeetingListView(FilterInAdresseMixin, ActiveBodyRequiredMixin, BegrenzteSeitenMixin, ListView):
    """Liste aller Sitzungen."""

    template_name = "pages/meetings/list.html"
    context_object_name = "meetings"
    paginate_by = 25
    teil_vorlage = "partials/meeting_list_items.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from ..seo import get_list_seo

        body = get_active_body(self.request)
        # Kanonisch ist die Adresse je Kommune (Issue #939)
        context["seo"] = get_list_seo(
            self.request,
            "meeting_list",
            title="Sitzungen & Termine",
            description=(
                f"Aktuelle und vergangene Sitzungen der Gremien {body.ortsangabe} mit Tagesordnungen und Dokumenten."
                if body
                else "Aktuelle und vergangene Sitzungen der kommunalen Gremien mit Tagesordnungen und Dokumenten."
            ),
            body=body,
        ).to_dict()
        # Kommende Sitzung ohne Tagesordnung: Etikett „angekündigt“ wie auf der Sitzungsseite (Issue #1274)
        jetzt = timezone.now()
        meetings = list(context["meetings"])
        for meeting in meetings:
            if not meeting.cancelled and meeting.start and meeting.start > jetzt and not meeting.hat_tagesordnung:
                meeting.angekuendigt = angekuendigt(ANGEKUENDIGT_SATZ)
        context["meetings"] = meetings
        return context

    def get_queryset(self):
        body = get_active_body(self.request)
        if not body:
            return ris_selectors.meetings([]).none()

        # Zahl der öffentlichen Tagesordnungspunkte (Spalte „Tagesordnung“ auf breiten Bildschirmen, Issue #841)
        qs = (
            ris_selectors.public_meetings([body])
            .prefetch_related("organizations")
            .annotate(anzahl_tops=ris_selectors.public_agenda_item_count(), hat_tagesordnung=tagesordnung_vorhanden())
        )

        # Suche
        q = self.request.GET.get("q", "").strip()
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(location_name__icontains=q))

        # Zeitraum-Filter
        period = self.request.GET.get("period", "upcoming")
        now = timezone.now()

        if period == "upcoming":
            qs = qs.filter(start__gte=now, cancelled=False)
            return qs.order_by("start")
        if period == "past":
            qs = qs.filter(start__lt=now)
        # "all" zeigt alles

        return qs.order_by("-start")


def _select_body_from_query(request):
    """?kommune=<uuid> wählt die Kommune (Deep-Link, z. B. aus dem Session-RIS)."""
    body_id = request.GET.get("kommune")
    if not body_id:
        return
    body = ris_selectors.public_body(body_id)
    if body is None:
        return
    request.session["active_body_id"] = str(body.id)
    request.session.modified = True


def _organizations_with_meetings(body):
    """Gremien der Kommune, die Sitzungen haben (für Abo-Auswahl und Jahresplan)."""
    return ris_selectors.public_organizations_with_meetings([body])


class MeetingCalendarView(ActiveBodyRequiredMixin, TemplateView):
    """Kalenderansicht der Sitzungen."""

    template_name = "pages/meetings/calendar.html"

    def dispatch(self, request, *args, **kwargs):
        _select_body_from_query(request)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from ..seo import get_page_seo

        body = get_active_body(self.request)
        context["feed_organizations"] = _organizations_with_meetings(body)[:200] if body else []
        context["seo"] = get_page_seo(
            self.request,
            title="Sitzungskalender",
            description="Alle Sitzungen der kommunalen Gremien im Kalender: Monats- und Wochenansicht mit Details.",
            body=body,
        ).to_dict()
        return context


class MeetingYearPlanView(ActiveBodyRequiredMixin, TemplateView):
    """
    Öffentlicher Sitzungsplan (Issue #82): Jahresübersicht Gremium × Monat.

    Zeigt alle öffentlichen Sitzungen eines Jahres, wie sie das RIS bzw. das
    Session-Modul veröffentlicht — druckbar und je Gremium abonnierbar.
    """

    template_name = "pages/meetings/year_plan.html"

    def dispatch(self, request, *args, **kwargs):
        _select_body_from_query(request)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        body = get_active_body(self.request)
        today = timezone.localdate()
        try:
            year = int(self.request.GET.get("year", today.year))
            if not 2000 <= year <= 2100:
                raise ValueError
        except (TypeError, ValueError):
            year = today.year

        # Das Kalenderjahr in Ortszeit, wie ``start__year``
        meetings = ris_selectors.public_meetings_between(
            [body],
            timezone.make_aware(datetime(year, 1, 1)),
            timezone.make_aware(datetime(year + 1, 1, 1)) - timedelta(microseconds=1),
        )
        rows_by_org: dict = {}
        for meeting in meetings:
            month_index = timezone.localtime(meeting.start).month - 1
            orgs = [org for org in meeting.organizations.all() if not org.deleted] or [None]
            for org in orgs:
                key = org.id if org else None
                row = rows_by_org.setdefault(
                    key, {"organization": org, "months": [[] for _ in range(12)], "count": 0, "cancelled": 0}
                )
                row["months"][month_index].append(meeting)
                row["count"] += 1
                if meeting.cancelled:
                    row["cancelled"] += 1
        rows = sorted(
            rows_by_org.values(),
            key=lambda r: (
                r["organization"] is None,
                (r["organization"].get_display_name() if r["organization"] else ""),
            ),
        )

        context.update(
            {
                "year": year,
                "rows": rows,
                "month_names": MONTH_ABBREVIATIONS,
                "total_meetings": meetings.count(),
                "cancelled_meetings": meetings.filter(cancelled=True).count(),
            }
        )
        from ..seo import get_page_seo

        context["seo"] = get_page_seo(
            self.request,
            title=f"Sitzungsplan {year}",
            description=f"Jahresübersicht aller öffentlichen Sitzungen {year} nach Gremium – druckbar und als Kalender abonnierbar.",
            body=body,
            keywords=["Sitzungsplan", "Sitzungskalender", "Gremien", "Termine"],
        ).to_dict()
        return context


@require_GET
def calendar_feed(request):
    """
    Abonnierbarer ICS-Feed der öffentlichen Sitzungen (Issue #82):
    ganze Kommune oder ein Gremium (?gremium=<uuid>), 3 Monate zurück, 13 Monate voraus.
    Kein Login — die Daten sind ohnehin öffentlich.
    """
    from apps.common.ical import build_ics_feed

    _select_body_from_query(request)
    body = get_active_body(request)
    if not body:
        raise Http404("Keine Kommune gewählt")

    organization = None
    org_id = request.GET.get("gremium")
    if org_id:
        organization = ris_selectors.public_organization([body], org_id)
        if organization is None:
            raise Http404("Gremium nicht gefunden")

    now = timezone.now()
    qs = ris_selectors.public_meetings_between(
        [body],
        now - timedelta(days=90),
        now + timedelta(days=400),
        organizations=[organization] if organization is not None else None,
    ).annotate(hat_tagesordnung=tagesordnung_vorhanden())

    # Dieselbe UID wie die Kalenderdatei je Sitzung (Issue #1274), „angekündigt“ ohne Tagesordnung
    site_url = getattr(settings, "SITE_URL", "https://mandari.de").rstrip("/")
    events = [
        ics_ereignis(meeting, site_url, angekuendigt=not meeting.hat_tagesordnung) for meeting in qs if meeting.start
    ]
    name = f"{body.get_display_name()} – {organization.get_display_name() if organization else 'Sitzungen'}"
    response = HttpResponse(build_ics_feed(events, name=name), content_type="text/calendar; charset=utf-8")
    response["Content-Disposition"] = 'inline; filename="sitzungen.ics"'
    response["Cache-Control"] = "public, max-age=3600"
    return response


#: Niederschrift und Sitzungsformat lesen Insight und Work gemeinsam aus der Lese-Fassade (Issue #853); die bisherigen
#: Namen bleiben für Aufrufer und Tests
_protocol_file = ris_selectors.protocol_file
_broadcast_info = ris_selectors.broadcast_info


def sitzung_teile_kontext(meeting) -> dict:
    """
    Kontext der Bereiche, die sich während einer Sitzung ändern (Kopfzeile, Tagesordnung, Niederschrift und Übertragung):
    für die Sitzungsseite und für ihre Teile beim Live-Stand (Issue #1821, ``views/sitzung_stand.py``). Für alle
    Besucher gleich, ohne Anfrage und Sitzung.
    """
    # Tagesordnung und Vorlagen je Punkt aus der Lese-Fassade, gemeinsam mit der Sitzungsseite in Work (Issue #853):
    # natürlich sortiert, zurückgezogene TOPs (z. B. in Session nicht-öffentlich gestellt) erscheinen nicht mehr,
    # ebenso wenig von Session zurückgenommene Vorlagen und Beratungen; zwei Abfragen statt einer je Punkt
    agenda_items = ris_selectors.visible_agenda_items(meeting)
    papers_by_item = ris_selectors.papers_of_agenda_items(agenda_items)
    # Dateien direkt an den Punkten, etwa Anträge ohne Vorlage (Issue #1528); eine Abfrage
    files_by_item = ris_selectors.files_of_agenda_items(agenda_items)
    for item in agenda_items:
        item._prefetched_papers = papers_by_item.get(item.pk, [])
        item.top_dateien = files_by_item.get(item.pk, [])
    # Abstimmungsergebnisse aus dem Quell-RIS (Issue #41): Summen + namentliche Stimmen, aus dem kanonischen
    # Modell über die Lese-Fassade (Issue #525)
    for item in agenda_items:
        beschluss = ris_selectors.decision(item)
        item.vote_info = beschluss.vote
        item.roll_call_entries = beschluss.roll_call
        # Ergebnis als Etikett aus dem festen Vokabular (Issue #1260)
        item.ergebnis = ergebnis(item.result)
        # Titel ohne Hausnummer, wenn der Punkt eine Eingabe aus der Einwohnerschaft oder einen Bauantrag
        # betrifft (Issue #1269)
        item._ortsschutz = next(
            (g for p in item._prefetched_papers if (g := ortsschutz.grund_nach_art(p.paper_type, p.name))),
            ortsschutz.grund_nach_art(None, item.name),
        )
    context = {
        "agenda_items": agenda_items,
        # Abgebrochene bzw. insgesamt vertagte Sitzung: ein Hinweis statt vieler Zeilen „vertagt“ (Issue #1269)
        "abbruch": sitzungsabbruch.buendeln(agenda_items),
        "protocol_file": _protocol_file(meeting),
        "broadcast": _broadcast_info(meeting),
        # Live-Seite, wenn die Sitzung übertragen wird, wurde oder werden kann (Issue #951)
        "live": live_selectors.live_verweis(meeting),
    }
    # Kommende Sitzung ohne veröffentlichte Tagesordnung: „angekündigt“ statt einer leeren Liste
    if not agenda_items and not meeting.cancelled and meeting.start and meeting.start > timezone.now():
        context["angekuendigt"] = angekuendigt(ANGEKUENDIGT_SATZ)
    # Kommende Sitzung mit Einwohnerfragestunde und der Weg zur Seite „Mitreden“ (Issue #2034)
    context["fragestunde"] = mitreden.der_sitzung(meeting, agenda_items)
    if context["fragestunde"] is not None:
        context["mitreden_adresse"] = mitreden.adresse(meeting.body)
    # Punkt, der laut Übertragung gerade beraten wird: nur ein öffentlicher, sichtbarer (Issue #1821)
    top_id = context["live"].top_id if context["live"] is not None else None
    context["jetzt_beraten"] = next(
        (
            item
            for item in agenda_items
            if item.pk == top_id
            and item.public
            and not item.deleted
            and not (isinstance(item.raw_json, dict) and item.raw_json.get("public") is False)
        ),
        None,
    )
    return context


class MeetingDetailView(DetailView):
    """Detailseite einer Sitzung."""

    template_name = "pages/meetings/detail.html"
    context_object_name = "meeting"

    def get_object(self, queryset=None):
        meeting = ris_selectors.meeting_with_organizations(self.kwargs.get(self.pk_url_kwarg))
        if meeting is None:
            raise Http404("Sitzung nicht gefunden")
        return meeting

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        if self.object.withdrawn_by_publisher:
            return withdrawn_response(request, self.object)
        context = self.get_context_data(object=self.object)
        return self.render_to_response(context)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        meeting = self.object

        context.update(sitzung_teile_kontext(meeting))
        agenda_items = context["agenda_items"]
        # „Termin speichern“: Kalenderdatei mit derselben UID wie im Kalender-Abo (Issue #1274), nur für kommende
        if not meeting.cancelled and meeting.start and meeting.start > timezone.now():
            context["termin_ics"] = reverse("insight_core:insight:meeting_ics", kwargs={"pk": meeting.pk})
        # Live-Stand (Issue #1821): Die Seite fragt die Versionsadresse ab, solange die Sitzung heute stattfindet oder
        # übertragen wird, und lädt Kopfzeile, Tagesordnung und Hinweise bei neuer Version nach. Ohne JavaScript und an
        # anderen Tagen bleibt sie, wie sie ist.
        live = context["live"]
        stand = None
        # Erst prüfen, ob die Sitzung überhaupt in Frage kommt: Seiten anderer Tage (Crawler) kosten keine Abfrage mehr
        if sitzung_stand.oeffentlich(meeting) and sitzung_stand.nachfragen(
            meeting, timezone.now(), live.status if live is not None else None
        ):
            stand = sitzung_stand.stand(meeting.pk)
        if stand is not None and stand.nachfragen:
            context["sitzung_stand"] = {
                "version": stand.version,
                "etag": stand.etag,
                "url": reverse("insight_core:insight:meeting_stand", kwargs={"pk": meeting.pk}),
                "teile": reverse("insight_core:insight:meeting_stand_teile", kwargs={"pk": meeting.pk}),
                "intervall": sitzung_stand.INTERVALL,
            }
        # Seite der Sitzung im Ratsinformationssystem (OParl ``web`` bzw. Detailseite der Scraper-Quelle, #1259)
        context["source_url"] = seite_im_ris(meeting)

        # Location Koordinaten für Karte (body kann fehlen bei verwaisten Meetings)
        try:
            meeting_body = meeting.body
        except OParlBody.DoesNotExist:
            meeting_body = None
        if meeting.location_name and meeting_body:
            from ..models import LocationMapping

            coords = LocationMapping.get_coordinates_for_location(meeting_body, meeting.location_name)
            context["location_coordinates"] = coords

        # SEO-Kontext (verwaiste Meetings ohne Body dürfen die Seite nicht crashen)
        try:
            from ..seo import get_meeting_seo

            seo = get_meeting_seo(
                meeting,
                self.request,
                agenda_count=len(agenda_items),
                tagesordnung=agenda_items,
                original=context["source_url"],
            )
            # Gremium und Datum allein sind keine Seite für den Suchindex (Issue #1145); den Links folgen sie weiter
            if not indexierung.sitzung_mit_inhalt(
                meeting.start, len(agenda_items), context["protocol_file"], timezone.now()
            ):
                seo.robots = indexierung.NOINDEX_FOLLOW
            context["seo"] = seo.to_dict()
        except Exception:
            import logging

            logging.getLogger(__name__).warning("SEO-Kontext für Meeting %s fehlgeschlagen", meeting.pk, exc_info=True)
            context["seo"] = {}

        return context


@require_GET
def calendar_events(request):
    """JSON-Endpoint für Kalender-Events (FullCalendar/Alpine.js)."""
    body = get_active_body(request)
    if not body:
        return JsonResponse([], safe=False)

    # Zeitraum aus Request (FullCalendar sendet start/end)
    start_str = request.GET.get("start")
    end_str = request.GET.get("end")

    qs = ris_selectors.public_meetings([body]).filter(cancelled=False).prefetch_related("organizations")

    # Optional: nur ein Gremium (Issue #82)
    org_id = request.GET.get("gremium")
    if org_id:
        with contextlib.suppress(ValueError, ValidationError):
            qs = qs.filter(organizations__id=org_id)

    if start_str:
        try:
            start = datetime.fromisoformat(start_str.replace("Z", "+00:00"))
            qs = qs.filter(start__gte=start)
        except ValueError:
            pass

    if end_str:
        try:
            end = datetime.fromisoformat(end_str.replace("Z", "+00:00"))
            qs = qs.filter(start__lte=end)
        except ValueError:
            pass

    events = []
    for meeting in qs:
        full_title = meeting.get_display_name()
        # Truncate long titles for calendar display
        title = full_title[:37] + "..." if len(full_title) > 40 else full_title

        events.append(
            {
                "id": str(meeting.id),
                "title": title,
                "start": meeting.start.isoformat() if meeting.start else None,
                "end": meeting.end.isoformat() if meeting.end else None,
                "url": f"/insight/termine/{meeting.id}/",
                "extendedProps": {
                    "location": meeting.location_name,
                    "fullTitle": full_title,
                },
            }
        )

    return JsonResponse(events, safe=False)
