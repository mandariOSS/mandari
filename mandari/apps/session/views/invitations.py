# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ladungs-/Einladungsversand für das Session RIS (Issue #29).

Views für:
- Versandseite (Empfängervorschau aus der Besetzung, Fristanzeige,
  Versandhistorie, Erstladung + Nachtrags-Tagesordnung); versendet wird über den Befehl
  ``session.invitation.send`` (``apps/session/befehle/ladung.py``)
- Einladungs-PDF-Download (Ö-/NÖ-Variante je Berechtigung)
- ICS-Download
"""

from __future__ import annotations

from typing import Any, cast

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import TemplateView

from ..befehle import ausfuehren, ladung
from ..models import SessionInvitationDispatch, SessionMeeting
from ..permissions import SessionViewMixin
from ..rahmen import neues_design
from ..services import invitation_service

#: Versandarten des Formulars mit ihrem Namen in den Meldungen (wie ``get_dispatch_type_display``)
VERSANDARTEN = {
    art: name
    for art, name in SessionInvitationDispatch._meta.get_field("dispatch_type").choices or ()
    if art in ("invitation", "supplementary")
}


def _get_meeting(view: Any, meeting_id: Any, require_non_public_permission: bool = True) -> SessionMeeting:
    """Sitzung tenant-gefiltert laden; NÖ-Sitzungen nur mit Berechtigung."""
    qs = SessionMeeting.objects.filter(tenant=view.session_tenant).select_related("organization", "tenant")
    if require_non_public_permission and not view.has_permission("view_non_public_meetings"):
        qs = qs.filter(is_public=True)
    return get_object_or_404(qs, pk=meeting_id)


class MeetingInvitationView(SessionViewMixin, TemplateView):
    """
    Versandseite: Empfängerkreis, Ladungsfrist, Versandhistorie und Versand.

    POST versendet die Ladung (dispatch_type=invitation) oder die
    Nachtrags-Tagesordnung (dispatch_type=supplementary).
    """

    template_name = "session/meetings/invitation.html"
    permission_required = "edit_meetings"

    def get_template_names(self) -> list[str]:
        # Neues Erscheinungsbild je Mandant (Issue #944); die bisherige Seite bleibt unverändert
        return ["session/neu/ladung.html"] if neues_design(self.session_tenant) else [self.template_name]

    def get_meeting(self) -> SessionMeeting:
        return _get_meeting(self, self.kwargs["meeting_id"])

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        meeting = self.get_meeting()
        recipients = invitation_service.get_recipients(meeting)

        supplementary_count = meeting.agenda_items.filter(is_supplementary=True).count()

        context.update(
            {
                "meeting": meeting,
                "recipients": recipients,
                # Zustellbar: per Mail (mit Adresse) oder per Brief (Issue #225)
                "recipients_with_email": [r for r in recipients if not r["missing_email"]],
                "recipients_without_email": [r for r in recipients if r["missing_email"]],
                "letter_recipients": [r for r in recipients if r["channel"] == "letter"],
                "invitation_deadline": meeting.invitation_deadline,
                "invitation_overdue": meeting.invitation_overdue,
                "invitation_period_days": meeting.invitation_period_days,
                "dispatches": meeting.invitation_dispatches.select_related("sent_by__user").prefetch_related(
                    "recipients"
                ),
                "supplementary_count": supplementary_count,
                "dispatch_blocker": invitation_service.dispatch_blocker(meeting, "invitation"),
                "default_subject": invitation_service._default_subject(meeting, supplementary=False),
            }
        )
        return context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        meeting = self.get_meeting()
        dispatch_type = request.POST.get("dispatch_type", "invitation")
        if dispatch_type not in VERSANDARTEN:
            messages.error(request, "Ungültige Versandart.")
            return self._back(meeting)

        # Sperren (abgesagt, Nachladung ohne Erstladung, Sitzungsformat, kein Empfänger) prüft der Befehl
        inhalt = {
            "meeting": str(meeting.pk),
            "dispatch_type": dispatch_type,
            "subject": request.POST.get("subject", ""),
            "message": request.POST.get("message", ""),
        }
        ergebnis = ausfuehren(request, ladung.VERSENDEN, inhalt)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return self._back(meeting)

        zaehlung = ergebnis.quittung.data
        sent, failed, letters = zaehlung["versandt"], zaehlung["fehlgeschlagen"], zaehlung["briefe"]
        label = VERSANDARTEN[dispatch_type]
        if failed and not (sent or letters):
            # Niemand erreicht: Die Sitzung gilt nicht als geladen, die Fristwarnung bleibt bestehen
            messages.error(
                request,
                f"{label} nicht versandt: Alle {failed} Zustellungen sind "
                "fehlgeschlagen. Bitte den Mailversand prüfen und erneut versenden.",
            )
        elif failed:
            messages.warning(request, f"{label} versandt: {sent} erfolgreich, {failed} fehlgeschlagen.")
        else:
            messages.success(request, f"{label} wurde an {sent} Empfänger versandt.")
        if letters:
            messages.info(
                request,
                f"{letters} Empfänger erhalten die Ladung per Brief – Serienbrief unter „Rückmeldungen“.",
            )
        return self._back(meeting)

    def _back(self, meeting: SessionMeeting) -> HttpResponse:
        return redirect(
            "session:meeting_invitation",
            tenant_slug=cast(Any, self.session_tenant).slug,
            meeting_id=meeting.id,
        )


class MeetingAgendaPdfView(SessionViewMixin, TemplateView):
    """
    Einladungs-PDF mit Tagesordnung herunterladen.

    Ö/NÖ: Die vollständige Variante (inkl. NÖ-Teil) erhalten nur Nutzer
    mit view_non_public_meetings; alle anderen die Ö-Fassung.

    Zugangsweg für Zugeschaltete (Issue #138): wie auf der Detailseite nur mit edit_meetings; der
    Abruf einer PDF mit Zugangsweg wird protokolliert.
    """

    permission_required = "view_meetings"

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        meeting = _get_meeting(self, self.kwargs["meeting_id"])
        include_np = self.has_permission("view_non_public_meetings")
        include_remote_access = (
            include_np
            and meeting.format != SessionMeeting.FORMAT_PRESENCE
            and bool(meeting.remote_access_encrypted)
            and self.has_permission("edit_meetings")
        )
        supplementary = request.GET.get("variante") == "nachtrag"
        pdf_bytes = invitation_service.build_agenda_pdf(
            meeting,
            include_non_public=include_np,
            supplementary_only=supplementary,
            permissions=self.session_permissions,
            include_remote_access=include_remote_access,
        )
        filename = "nachtrags-tagesordnung.pdf" if supplementary else "einladung-tagesordnung.pdf"
        # Vollständige Fassung mit nichtöffentlichem Teil (Issue #221) bzw. mit Zugangsweg: Abruf protokollieren
        with_np = include_np and (not meeting.is_public or meeting.agenda_items.filter(is_public=False).exists())
        if with_np or include_remote_access:
            from .. import audit

            parts = [
                label
                for label, included in (
                    ("nichtöffentlichem Teil", with_np),
                    ("Zugangsweg für Zugeschaltete", include_remote_access),
                )
                if included
            ]
            audit.log_read(
                request,
                meeting,
                tenant=self.session_tenant,
                user=self.session_user,
                action="download",
                changes={"dokument": f"Tagesordnung mit {' und '.join(parts)} (PDF)"},
            )
        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response


class MeetingIcsView(SessionViewMixin, TemplateView):
    """ICS-Kalenderdatei einer Sitzung herunterladen."""

    permission_required = "view_meetings"

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        meeting = _get_meeting(self, self.kwargs["meeting_id"])
        ics_bytes = invitation_service.build_meeting_ics(meeting)
        response = HttpResponse(ics_bytes, content_type="text/calendar; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="sitzung.ics"'
        return response
