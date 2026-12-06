# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ladungen der Verwaltung im Work-Portal (Issue #225).

Mandatstragende, deren Work-Konto eindeutig einer Person im Sitzungsdienst zugeordnet ist (bestätigte, identische
E-Mail-Adresse bei aktiver Verbindung Fraktion ↔ Verwaltung), sehen hier ihre Ladungen, laden die Tagesordnung und
melden sich zurück – ohne Rückmeldelink. Gelesen wird über die Abfragen von Session (``apps.work.meetings.ladungen``,
Issue #1590); Rückmeldung und Empfangsbestätigung sind die Befehle ``attendance.respond`` und
``invitation.acknowledge`` von Session (Issue #541), dieselben wie über den Rückmeldelink, im Sitzungsdienst und über
die Schnittstelle. Work importiert dafür nichts aus Session.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final, cast

from django.contrib import messages
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.views import View
from django.views.generic import TemplateView

from apps.common.mixins import WorkViewMixin
from apps.work.motions.verwaltung_lokal import Verwaltung, verbundene_verwaltung
from apps.work.rahmen import NeueVorlageMixin
from hub.commands import CommandError, ausfuehren

from .. import ladungen

#: Meldung des Portals, wenn die Sitzung keine Rückmeldung mehr annimmt
CLOSED: Final = "Die Sitzung hat bereits begonnen oder ist abgesagt."
RESPONSES_CLOSED: Final = "rueckmeldung-geschlossen"
#: Antworten der Abfragen, nach denen es den Versand für dieses Konto nicht gibt: keine Zuordnung, fremd oder
#: unbekannt, Session abgeschaltet
_NICHT_DA: Final = frozenset({403, 404, 422, 501})


def _verwaltung_or_404(view: Any) -> Verwaltung:
    verwaltung = verbundene_verwaltung(view.organization)
    if verwaltung is None:
        raise Http404("Keine Zuordnung zum Sitzungsdienst")
    return verwaltung


def _or_404[T](abfrage: Callable[[], T]) -> T:
    """Ergebnis einer Abfrage an Session; kein Versand für dieses Konto (siehe ``_NICHT_DA``): 404."""
    try:
        return abfrage()
    except CommandError as fehler:
        if fehler.problem.status in _NICHT_DA:
            raise Http404("Ladung nicht gefunden") from None
        raise


class SessionInvitationListView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Anstehende Ladungen der Verwaltung mit Empfangsbestätigung und Rückmeldung (neues Erscheinungsbild: #951)."""

    template_name = "work/meetings/session_invitations.html"
    neue_vorlage = "work/meetings/neu/ladungen.html"
    permission_required = "meetings.view"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        verwaltung = verbundene_verwaltung(cast(Any, self).organization)
        person, invitations = ladungen.portal(verwaltung, self.request.user) if verwaltung else (None, [])
        context["active_nav"] = "meetings"
        context["person"] = person
        context["connected_tenant"] = verwaltung
        context["invitations"] = invitations
        return context


class SessionInvitationRespondView(WorkViewMixin, View):
    """Erhalt bestätigen, zu- oder absagen (POST)."""

    http_method_names = ["post"]
    permission_required = "meetings.view"

    def post(self, request: HttpRequest, org_slug: str, recipient_id: Any) -> HttpResponse:
        verwaltung = _verwaltung_or_404(self)
        versand = _or_404(lambda: ladungen.eigener_versand(verwaltung, request.user, recipient_id))
        form = ladungen.formular(request.POST)
        back = redirect("work:session_invitations", org_slug=org_slug)
        if form.action == "acknowledge":
            if not versand.offen:
                # Im Portal endet mit dem Sitzungsbeginn auch die Empfangsbestätigung (wie bisher)
                messages.error(request, CLOSED)
                return back
            name, body = ladungen.ACKNOWLEDGE, ladungen.empfang(versand)
        elif form.zusage is not None:
            name, body = ladungen.RESPOND, ladungen.rueckmeldung(versand, form)
        else:
            messages.error(request, "Unbekannte Aktion.")
            return back
        # Work sendet den Befehl an Session als Eigentümer, im Namen der angemeldeten Person
        ergebnis = ausfuehren(request, name, body, mandant=verwaltung.mandant)
        if ergebnis.quittung is None:
            closed = ergebnis.problem is not None and ergebnis.problem.kind == RESPONSES_CLOSED
            messages.error(request, CLOSED if closed else ergebnis.meldung)
            return back
        try:
            notified = ladungen.namen(verwaltung, request.user, ergebnis.quittung.data.get("benachrichtigt", []))
        except CommandError:
            # Gespeichert ist die Rückmeldung schon; ohne Namen (Verbindung zwischendurch beendet) bleibt die Meldung
            notified = []
        if name == ladungen.ACKNOWLEDGE:
            messages.success(request, "Empfang bestätigt.")
        elif notified:
            messages.success(
                request, f"Absage gespeichert. Ihre Stellvertretung wurde benachrichtigt: {', '.join(notified)}."
            )
        else:
            messages.success(request, "Ihre Rückmeldung ist gespeichert.")
        if ergebnis.quittung.data.get("vertretungsanfrage_abgebrochen"):
            messages.warning(request, ladungen.SUBSTITUTION_FAILED)
        return back


class SessionInvitationAgendaView(WorkViewMixin, View):
    """
    Tagesordnung als PDF in der Variante, die der Person heute zusteht (Ö/NÖ, Nachtrag).

    Fassung und Dateiname bestimmt Session (``session.invitation.portal_agenda``): Das PDF entsteht bei jedem Abruf aus
    dem heutigen Stand; den nichtöffentlichen Teil gibt es nur, solange die Person zum Empfängerkreis der vollständigen
    Ladung gehört.
    """

    http_method_names = ["get"]
    permission_required = "meetings.view"

    def get(self, request: HttpRequest, org_slug: str, recipient_id: Any) -> HttpResponse:
        verwaltung = _verwaltung_or_404(self)
        datei = _or_404(lambda: ladungen.tagesordnung(verwaltung, request.user, recipient_id))
        response = HttpResponse(datei.inhalt, content_type=datei.typ)
        response["Content-Disposition"] = f'attachment; filename="{datei.name}"'
        return response
