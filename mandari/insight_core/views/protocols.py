# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Views für Mandari Insight Core.

Server-Side Rendering mit Django Templates + HTMX.
"""

from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.views.generic import TemplateView

from apps.common.feldverschluesselung import treffer_im_speicher
from hub.ris import selectors as ris_selectors

from .. import portaldomains, throttle
from ._helpers import get_active_body

# =============================================================================
# Öffentliche Fraktionsprotokolle
# =============================================================================


def _oeffentliche_tops(meeting, kandidaten) -> list:
    """
    TOPs aus ``kandidaten``, die zum öffentlichen Teil gehören: Weder der TOP selbst noch ein übergeordneter
    ist nichtöffentlich.

    Dieselbe Regel wie in Work (``apps.work.faction.visibility.is_item_internal``): Ein Unterpunkt erbt den
    nichtöffentlichen Teil, auch wenn an seiner eigenen Zeile „öffentlich“ steht (etwa nachdem der übergeordnete
    TOP verschoben wurde). Ein TOP mit Bezug zu einem nichtöffentlichen TOP des RIS gehört ebenfalls nicht dazu, auch
    wenn die Fraktion ihn öffentlich gestellt hat; seine Unterpunkte erben das (dieselbe Regel wie die Schnittstelle,
    ``apps.work.abfragen``). Die Elternkette wird aus einer Abfrage über die Sitzung gelesen; ein Verweis, der sich
    nicht auflösen lässt, zählt als nichtöffentlich.
    """
    zeilen = {
        pk: (parent_id, visibility, ris_oeffentlich)
        for pk, parent_id, visibility, ris_oeffentlich in meeting.agenda_items.values_list(
            "id", "parent_id", "visibility", "related_agenda_item__public"
        )
    }

    def oeffentlich(pk) -> bool:
        gesehen = set()
        while pk is not None:
            if pk in gesehen or pk not in zeilen:
                return False
            gesehen.add(pk)
            parent_id, visibility, ris_oeffentlich = zeilen[pk]
            if visibility != "public" or ris_oeffentlich is False:
                return False
            pk = parent_id
        return True

    return [item for item in kandidaten if oeffentlich(item.pk)]


class PublicProtocolListView(TemplateView):
    """
    Öffentliches Dashboard für genehmigte Fraktionsprotokolle.

    Zeigt nur Protokolle die:
    - Status 'approved' haben
    - Zu einer Organisation gehören die öffentliche Protokolle erlaubt

    Keine Authentifizierung erforderlich.
    """

    template_name = "pages/public/protocols/list.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        # Get body from URL slug
        body_slug = kwargs.get("body_slug")
        body = ris_selectors.body_by_slug(body_slug) if body_slug else get_active_body(self.request)
        if body_slug and body is None:
            raise Http404("Kommune nicht gefunden")
        if body is not None and not portaldomains.gehoert_dazu(body.pk):
            raise Http404("Keine Protokolle dieser Kommune auf der Domain einer anderen")

        if not body:
            context["protocols"] = []
            context["body"] = None
            return context

        context["body"] = body

        # Find organizations linked to this body that allow public protocols
        # (expliziter Opt-in je Organisation, Default: aus)
        from apps.tenants.models import Organization

        organizations = Organization.objects.filter(
            body=body,
            is_active=True,
            publish_protocols=True,
        )

        # Get approved protocols from these organizations
        from apps.work.faction.models import FactionMeeting

        # Nur Sitzungsarten mit der Sichtbarkeit „öffentlich“ (Issue #1239)
        protocols = (
            FactionMeeting.objects.filter(
                organization__in=organizations,
                protocol_status="approved",
                status="completed",
                meeting_type__visibility="public",
            )
            .select_related("organization")
            .order_by("-start")
        )

        # Year filter (vor der Suche: sie entschlüsselt jede verbleibende Zeile)
        year = self.request.GET.get("year")
        if year:
            protocols = protocols.filter(start__year=year)

        # Filter and search
        search = self.request.GET.get("q", "").strip()
        if search:
            if throttle.suche_ip_exceeded(self.request):
                # Titel und Beschreibung sind verschlüsselt: ohne Suche im Speicher kein Treffer
                context["suche_gedrosselt"] = True
                protocols = protocols.none()
            else:
                # Titel und Beschreibung sind verschlüsselt (#1695): im Speicher suchen (ohne Anmeldung, gedrosselt)
                protocols = protocols.filter(pk__in=treffer_im_speicher(protocols, search, "title", "description"))

        # Pagination
        paginator = Paginator(protocols, 20)
        page = self.request.GET.get("page", 1)
        context["protocols"] = paginator.get_page(page)

        # Available years for filter
        years = FactionMeeting.objects.filter(
            organization__in=organizations,
            protocol_status="approved",
            meeting_type__visibility="public",
        ).dates("start", "year", order="DESC")
        context["available_years"] = [d.year for d in years]

        context["search_query"] = search
        context["selected_year"] = year

        return context


class PublicProtocolDetailView(TemplateView):
    """
    Öffentliche Detailansicht eines genehmigten Fraktionsprotokolls.

    Zeigt nur TOPs des öffentlichen Teils (``_oeffentliche_tops``).
    Keine Authentifizierung erforderlich.
    """

    template_name = "pages/public/protocols/detail.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        from apps.work.faction.models import FactionMeeting

        # Get the meeting — nur genehmigte Protokolle von Organisationen,
        # die die Veröffentlichung explizit eingeschaltet haben
        meeting_id = kwargs.get("meeting_id")
        # mandant: öffentlich für alle; die Organisation hat die Veröffentlichung ihrer Protokolle eingeschaltet
        meeting = get_object_or_404(
            FactionMeeting,
            id=meeting_id,
            protocol_status="approved",  # Only approved protocols
            status="completed",
            organization__is_active=True,
            organization__publish_protocols=True,
            meeting_type__visibility="public",  # Sitzungsarten (Issue #1239)
        )
        body = meeting.organization.get_primary_body() if meeting.organization else None
        if not portaldomains.gehoert_dazu(body.pk if body is not None else None):
            raise Http404("Kein Protokoll dieser Kommune auf der Domain einer anderen")

        context["meeting"] = meeting
        context["organization"] = meeting.organization
        context["body"] = body

        # Only show public agenda items; Unterpunkte erben den nichtöffentlichen Teil vom übergeordneten TOP
        # Abstimmungsergebnis aus FactionDecision (recorded_decision), nicht aus der Kopie am TOP
        agenda_items = _oeffentliche_tops(
            meeting,
            meeting.agenda_items.filter(
                visibility="public",
                proposal_status="active",  # Only accepted items
            )
            .select_related("decision")
            .order_by("order", "number"),
        )

        context["agenda_items"] = agenda_items

        # Get public protocol entries — AUSSCHLIESSLICH Einträge, die einem
        # öffentlichen TOP zugeordnet sind. TOP-lose Einträge (agenda_item=None)
        # können interne Notizen sein und werden nie öffentlich ausgegeben.
        public_item_ids = [item.pk for item in agenda_items]
        protocol_entries = (
            meeting.protocol_entries.filter(agenda_item_id__in=public_item_ids)
            .select_related("agenda_item", "speaker__user")
            .order_by("order", "created_at")
        )

        context["protocol_entries"] = protocol_entries

        # Previous/Next navigation
        context["previous_meeting"] = (
            FactionMeeting.objects.filter(
                organization=meeting.organization,
                protocol_status="approved",
                meeting_type__visibility="public",
                start__lt=meeting.start,
            )
            .order_by("-start")
            .first()
        )

        context["next_meeting"] = (
            FactionMeeting.objects.filter(
                organization=meeting.organization,
                protocol_status="approved",
                meeting_type__visibility="public",
                start__gt=meeting.start,
            )
            .order_by("start")
            .first()
        )

        return context
