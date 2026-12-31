# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Öffentliche Protokolle von Fraktionssitzungen unter ``/public/<kommune>/protokolle/``, ohne Anmeldung.

Zu sehen ist ein Protokoll nur, wenn die Organisation die Veröffentlichung eingeschaltet hat (``publish_protocols``,
ab Werk aus), die Sitzung abgeschlossen, das Protokoll genehmigt und die Sitzungsart öffentlich ist. Die Seiten
gehören zu Work und stehen in der Hülle des Bürgerportals (Issue #1732); ohne eines der beiden gibt es sie nicht.
"""

from __future__ import annotations

from typing import Any

from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.views.generic import TemplateView

from hub.ris import selectors as ris_selectors
from insight_core import portaldomains, throttle

from ...ris.selectors import primary_body
from .. import oeffentlich

JE_SEITE = 20


class PublicProtocolListView(TemplateView):
    """Veröffentlichte Protokolle aller Organisationen einer Kommune, mit Jahr und Suche."""

    template_name = "pages/public/protocols/list.html"
    im_buergerportal = True  # Navigation und Archivhinweis der gewählten Kommune (insight_core.context_processors)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        body = ris_selectors.body_by_slug(kwargs["body_slug"])
        if body is None:
            raise Http404("Kommune nicht gefunden")
        if not portaldomains.gehoert_dazu(body.pk):
            raise Http404("Keine Protokolle dieser Kommune auf der Domain einer anderen")

        protokolle = oeffentlich.protokolle_der_kommune(body)
        jahre = oeffentlich.jahre(protokolle)
        # Jahr vor der Suche: Sie entschlüsselt jede verbleibende Zeile
        jahr = next((jahr for jahr in jahre if str(jahr) == self.request.GET.get("year")), None)
        if jahr is not None:
            protokolle = oeffentlich.im_jahr(protokolle, jahr)

        suche = self.request.GET.get("q", "").strip()
        if suche:
            # Ohne Anmeldung gedrosselt: Die Suche entschlüsselt im Speicher
            if throttle.suche_ip_exceeded(self.request):
                context["suche_gedrosselt"] = True
                protokolle = protokolle.none()
            else:
                protokolle = oeffentlich.mit_text(protokolle, suche)

        context.update(
            body=body,
            protocols=Paginator(protokolle, JE_SEITE).get_page(self.request.GET.get("page", 1)),
            available_years=jahre,
            search_query=suche,
            selected_year=str(jahr or ""),
        )
        return context


class PublicProtocolDetailView(TemplateView):
    """Ein veröffentlichtes Protokoll: nur die TOPs des öffentlichen Teils und ihre Einträge."""

    template_name = "pages/public/protocols/detail.html"
    im_buergerportal = True

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        meeting = get_object_or_404(oeffentlich.oeffentliche_protokolle(), id=kwargs["meeting_id"])
        body = primary_body(meeting.organization)
        if body is None or not portaldomains.gehoert_dazu(body.pk):
            raise Http404("Kein Protokoll dieser Kommune auf der Domain einer anderen")

        tops = oeffentlich.tagesordnung(meeting)
        vorher, danach = oeffentlich.nachbarn(meeting)
        context.update(
            meeting=meeting,
            organization=meeting.organization,
            body=body,
            agenda_items=tops,
            protocol_entries=oeffentlich.eintraege(meeting, tops),
            previous_meeting=vorher,
            next_meeting=danach,
        )
        return context
