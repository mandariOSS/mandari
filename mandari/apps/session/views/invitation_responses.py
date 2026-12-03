# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ladung mit Empfangsbestätigung und Rückmeldung (Issue #225).

- öffentlicher Rückmeldelink (ohne Anmeldung, signiertes Token, Ratenbegrenzung): Erhalt
  bestätigen, Zusage, Absage mit Grund und Vertretungswunsch – GET zeigt nur an, erst ein
  Klick (POST) bestätigt oder meldet zurück
- Übersicht im Sitzungsdienst: Status je Empfänger, Erinnerung nach den Einstellungen (Issue #619),
  manuelle Einträge des Sitzungsdienstes, Ladungsnachweis (PDF) und Serienbrief (PDF/CSV)

Erinnerung, Einträge des Sitzungsdienstes und „Briefe versandt“ sind Befehle (``apps/session/befehle/ladung.py``,
``session.invitation.*``); die Views lesen nur das Formular. Der öffentliche Rückmeldelink hat keine Anmeldung, sein
Recht ist das signierte Token: Er sendet die Befehle ``attendance.respond`` und ``invitation.acknowledge`` mit dem
Token im Inhalt (``source: link``, Issue #541), dieselben wie das Portal in Work und die Schnittstelle.
"""

from __future__ import annotations

from typing import Any, cast

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views import View
from django.views.generic import TemplateView

from hub.commands import ausfuehren as befehl_ausfuehren

from .. import audit, commands
from ..befehle import ausfuehren, ladung
from ..models import SessionInvitationDispatch, SessionMeeting, SessionPerson, SessionTenant
from ..permissions import SessionViewMixin
from ..rahmen import neues_design
from ..services import invitation_export_service, invitation_response_service, invitation_token, rsvp_reminders

_log_event = cast(Any, audit).log_event

PUBLIC_TEMPLATE = "session/public/invitation_response.html"


# =============================================================================
# Öffentlicher Rückmeldelink
# =============================================================================


def _no_store(response: HttpResponse) -> HttpResponse:
    """Token-Seiten weder zwischenspeichern noch indexieren, keinen Referrer weitergeben."""
    response["Cache-Control"] = "no-store"
    # same-origin statt no-referrer: Bei no-referrer senden Browser beim Absenden des Formulars „Origin: null“, und die
    # CSRF-Prüfung lehnt die Rückmeldung ab. same-origin gibt die Adresse mit dem Token ebenfalls nie an fremde Seiten
    response["Referrer-Policy"] = "same-origin"
    response["X-Robots-Tag"] = "noindex, nofollow"
    return response


class InvitationResponseView(View):
    """
    Rückmeldung per Link aus der Ladungsmail (ohne Anmeldung).

    Sicherheit: Das Token ist signiert, an Empfänger und Sitzung gebunden und läuft mit
    Sitzungsbeginn ab (apps/session/services/invitation_token.py). Aufrufe je IP-Adresse sind
    begrenzt, ungültige Tokens zählen strenger. Ein bloßer Aufruf (GET, z. B. durch
    Link-Vorschauen oder Virenscanner) bestätigt nichts.
    """

    http_method_names = ["get", "post"]

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if invitation_token.rate_limited(request):
            return self._render(request, {"state": "rate_limited"}, status=429)
        return cast(HttpResponse, super().dispatch(request, *args, **kwargs))

    def _render(self, request: HttpRequest, context: dict[str, Any], status: int = 200) -> HttpResponse:
        return _no_store(render(request, PUBLIC_TEMPLATE, context, status=status))

    def _check(self, request: HttpRequest, token: str) -> invitation_token.TokenCheck:
        check = invitation_token.check_token(token)
        if check.state == "invalid":
            invitation_token.record_failure(request)
        return check

    def _page(self, request: HttpRequest, check: invitation_token.TokenCheck, **extra: Any) -> HttpResponse:
        if check.recipient is None:
            return self._render(request, {"state": check.state}, status=404 if check.state == "invalid" else 410)
        recipient = check.recipient
        meeting = recipient.dispatch.meeting
        person = cast(SessionPerson, recipient.person)
        attendance = meeting.attendances.filter(person=person).first()
        context = {
            "state": check.state,
            "recipient": recipient,
            "meeting": meeting,
            "tenant": meeting.tenant,
            "person": person,
            "attendance": attendance,
            "location": invitation_response_service.meeting_location(meeting),
            "has_substitutes": bool(invitation_response_service.substitute_memberships(meeting, person)),
            "substitution_rows": invitation_response_service.substitution_requests(attendance),
            "is_substitution": recipient.dispatch.dispatch_type == "substitution",
            "page_title": "Vertretungsanfrage"
            if recipient.dispatch.dispatch_type == "substitution"
            else "Rückmeldung zur Ladung",
            **extra,
        }
        return self._render(request, context)

    def get(self, request: HttpRequest, token: str) -> HttpResponse:
        return self._page(request, self._check(request, token), saved=request.GET.get("gespeichert") == "1")

    def post(self, request: HttpRequest, token: str) -> HttpResponse:
        check = self._check(request, token)
        if not check.ok or check.recipient is None:
            return self._page(request, check)
        recipient = check.recipient
        meeting = recipient.dispatch.meeting
        person = cast(SessionPerson, recipient.person)
        form = invitation_response_service.parse_response_form(request.POST)
        if form.action == "acknowledge":
            name = commands.ACKNOWLEDGE
            body: dict[str, Any] = {"recipient": str(recipient.pk), "meeting": str(meeting.pk), "source": commands.LINK}
        elif form.decision is not None:
            name = commands.RESPOND
            body = invitation_response_service.command_body(meeting, person, form, commands.LINK)
        else:
            return self._page(request, check, error="Unbekannte Aktion.")
        # Ohne Anmeldung: Das Token im Inhalt berechtigt, der Befehl prüft es erneut (Issue #541)
        ergebnis = befehl_ausfuehren(
            request, name, {**body, "token": token}, mandant=commands.tenant_ref(meeting.tenant)
        )
        if not ergebnis.ok:
            return self._page(request, check, error=ergebnis.meldung)
        return redirect(f"{reverse('session_invitation_response', kwargs={'token': token})}?gespeichert=1")


# =============================================================================
# Sitzungsdienst: Übersicht, Erinnerung, manuelle Einträge
# =============================================================================


def _get_meeting(view: Any, meeting_id: Any) -> SessionMeeting:
    """Sitzung tenant-gefiltert laden; NÖ-Sitzungen nur mit Berechtigung."""
    qs = SessionMeeting.objects.filter(tenant=view.session_tenant).select_related("organization", "tenant")
    if not view.has_permission("view_non_public_meetings"):
        qs = qs.filter(is_public=True)
    return get_object_or_404(qs, pk=meeting_id)


def _status_redirect(tenant: SessionTenant, meeting: SessionMeeting) -> HttpResponse:
    return redirect("session:meeting_invitation_status", tenant_slug=tenant.slug, meeting_id=meeting.id)


class MeetingInvitationStatusView(SessionViewMixin, TemplateView):
    """Übersicht je Sitzung: Status je Empfänger (Versand, Bestätigung, Rückmeldung, Zeitstempel)."""

    template_name = "session/meetings/invitation_status.html"
    permission_required = "edit_meetings"

    def get_template_names(self) -> list[str]:
        # Neues Erscheinungsbild je Mandant (Issue #944); die bisherige Seite bleibt unverändert
        return ["session/neu/rueckmeldungen.html"] if neues_design(self.session_tenant) else [self.template_name]

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        meeting = _get_meeting(self, self.kwargs["meeting_id"])
        overview = invitation_response_service.meeting_overview(meeting, include_reasons=True)
        config = meeting.tenant.reminder_config()
        letter_batches = invitation_export_service.letter_batches(meeting)
        # Versände, deren Serienbrief-PDF den nichtöffentlichen Teil druckt: ohne Sichtrecht kein PDF-Link
        # (MeetingSerialLetterView lehnt den Abruf ab), die Datei für den eigenen Serienbrief bleibt
        letter_pdf_blocked = set()
        if not self.has_permission("view_non_public_meetings"):
            letter_pdf_blocked = {
                batch.dispatch.pk
                for batch in letter_batches
                if any(r.includes_non_public for r in invitation_export_service.letter_recipients(batch.dispatch))
            }
        context.update(
            {
                "meeting": meeting,
                "overview": overview,
                # Dieselbe Regel und Einstellungen wie der tägliche Lauf (Issue #619)
                "reminders_enabled": config["rsvp_enabled"],
                "reminder_count": len(rsvp_reminders.targets(meeting, config)),
                "reminder_reason": dict(SessionTenant.RSVP_REASON_CHOICES)[config["rsvp_reason"]],
                "reminder_audience": dict(SessionTenant.RSVP_AUDIENCE_CHOICES)[config["rsvp_audience"]],
                "is_open": invitation_response_service.is_open_for_responses(meeting),
                "letter_batches": letter_batches,
                "letter_pdf_blocked": letter_pdf_blocked,
                "can_enter_responses": self.has_permission("manage_attendance"),
                # Der Serienbrief enthält die persönlichen Rückmeldelinks (MeetingSerialLetterView)
                "can_export_letters": self.has_permission("manage_attendance"),
            }
        )
        return context


class MeetingInvitationReminderView(SessionViewMixin, View):
    """Sofort erinnern – nach Anlass und Empfängerkreis aus den Einstellungen des Mandanten (Issue #619)."""

    http_method_names = ["post"]
    permission_required = "edit_meetings"

    def post(self, request: HttpRequest, tenant_slug: str, meeting_id: Any) -> HttpResponse:
        meeting = _get_meeting(self, meeting_id)
        tenant = cast(SessionTenant, self.session_tenant)
        # Begonnene oder abgesagte Sitzung und abgeschaltete Erinnerungen prüft der Befehl
        ergebnis = ausfuehren(request, ladung.ERINNERN, {"meeting": str(meeting.pk)})
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return _status_redirect(tenant, meeting)
        sent, failed = ergebnis.quittung.data["versandt"], ergebnis.quittung.data["fehlgeschlagen"]
        if not sent and not failed:
            messages.info(request, "Niemand ist nach den eingestellten Regeln zu erinnern.")
        elif failed:
            messages.warning(request, f"Erinnerung an {sent} Empfänger versandt, {failed} fehlgeschlagen.")
        else:
            messages.success(request, f"Erinnerung an {sent} Empfänger versandt.")
        return _status_redirect(tenant, meeting)


class MeetingResponseEntryView(SessionViewMixin, View):
    """Rückmeldung oder Empfangsbestätigung durch den Sitzungsdienst eintragen (z. B. nach Anruf oder Brief)."""

    http_method_names = ["post"]
    permission_required = ["edit_meetings", "manage_attendance"]

    def post(self, request: HttpRequest, tenant_slug: str, meeting_id: Any, person_id: Any) -> HttpResponse:
        meeting = _get_meeting(self, meeting_id)
        tenant = cast(SessionTenant, self.session_tenant)
        person = get_object_or_404(
            SessionPerson.objects.filter(tenant=tenant, invitation_receipts__dispatch__meeting=meeting).distinct(),
            pk=person_id,
        )
        form = invitation_response_service.parse_response_form(request.POST)
        decision = form.decision
        inhalt: dict[str, Any] = {"meeting": str(meeting.pk), "person": str(person.pk)}
        # Begonnene oder abgesagte Sitzung prüft der Befehl (dann gilt die Anwesenheitsliste)
        if form.action == "acknowledge":
            ergebnis = ausfuehren(request, ladung.EMPFANG_VERMERKEN, inhalt)
            if ergebnis.quittung is None:
                messages.error(request, ergebnis.meldung)
            elif count := ergebnis.quittung.data["bestaetigt"]:
                messages.success(request, f"Empfang für {person.display_name} vermerkt ({count} Versand/Versände).")
            else:
                messages.info(request, "Kein zugestellter Versand offen – Briefe bitte zuerst als versandt vermerken.")
        elif decision is not None:
            inhalt["response"] = "confirmed" if decision == "confirm" else "declined"
            if decision == "decline":
                # Grund und Vertretungswunsch gelten nur für eine Absage; bei einer Zusage bleiben sie wie bisher außen vor
                inhalt.update(reason=form.reason, substitute_requested=form.substitute_requested)
            ergebnis = ausfuehren(request, ladung.RUECKMELDUNG_EINTRAGEN, inhalt)
            if ergebnis.quittung is None:
                messages.error(request, ergebnis.meldung)
                return _status_redirect(tenant, meeting)
            text = f"Rückmeldung für {person.display_name} gespeichert."
            benachrichtigt = invitation_response_service.person_names(tenant, ergebnis.quittung.data["benachrichtigt"])
            if benachrichtigt:
                text += f" Stellvertretung benachrichtigt: {', '.join(benachrichtigt)}."
            elif ergebnis.quittung.data["per_brief"]:
                text += " Die Stellvertretung erhält die Anfrage per Brief (Serienbrief)."
            messages.success(request, text)
            if ergebnis.quittung.data.get("vertretungsanfrage_abgebrochen"):
                messages.warning(request, invitation_response_service.SUBSTITUTION_FAILED)
        else:
            messages.error(request, "Unbekannte Aktion.")
        return _status_redirect(tenant, meeting)


# =============================================================================
# Ladungsnachweis und Serienbrief
# =============================================================================


class MeetingInvitationProofView(SessionViewMixin, View):
    """Ladungsnachweis als PDF für die Akte (ohne Absagegründe)."""

    http_method_names = ["get"]
    permission_required = "edit_meetings"

    def get(self, request: HttpRequest, tenant_slug: str, meeting_id: Any) -> HttpResponse:
        meeting = _get_meeting(self, meeting_id)
        overview = invitation_response_service.meeting_overview(meeting, include_reasons=False)
        user = cast(Any, request.user)
        pdf = invitation_export_service.build_proof_pdf(
            meeting, overview, generated_by=user.get_display_name() or user.email
        )
        _log_event("download", meeting, changes={"dokument": "Ladungsnachweis"}, request=request)
        response = HttpResponse(pdf, content_type="application/pdf")
        response["Content-Disposition"] = 'attachment; filename="ladungsnachweis.pdf"'
        return response


def _dispatch_for(view: Any, meeting: SessionMeeting, dispatch_id: Any) -> SessionInvitationDispatch:
    return get_object_or_404(
        SessionInvitationDispatch.objects.select_related("meeting__tenant", "meeting__organization"),
        pk=dispatch_id,
        meeting=meeting,
    )


class MeetingSerialLetterView(SessionViewMixin, View):
    """
    Serienbrief für Personen mit Zustellweg Brief: PDF (ein Anschreiben je Person) oder CSV.

    Beide Fassungen enthalten je Person den persönlichen Rückmeldelink. Wer sie abruft, kann damit Rückmeldungen
    im Namen der Person abgeben; deshalb gilt dieselbe Grenze wie für das Eintragen (``manage_attendance``).
    """

    http_method_names = ["get"]
    permission_required = ["edit_meetings", "manage_attendance"]

    def get(self, request: HttpRequest, tenant_slug: str, meeting_id: Any, dispatch_id: Any, fmt: str) -> HttpResponse:
        if fmt not in ("pdf", "csv"):
            raise Http404("Unbekanntes Format")
        meeting = _get_meeting(self, meeting_id)
        dispatch = _dispatch_for(self, meeting, dispatch_id)
        recipients = invitation_export_service.letter_recipients(dispatch)
        if not recipients:
            raise Http404("Keine Briefempfänger in diesem Versand")
        if (
            fmt == "pdf"
            and not self.has_permission("view_non_public_meetings")
            and any(recipient.includes_non_public for recipient in recipients)
        ):
            # Das Anschreiben druckt für diese Personen die vollständige Tagesordnung samt nichtöffentlichem Teil.
            # Ohne das Recht dafür gibt es den Serienbrief nicht (eine gekürzte Ladung wäre unvollständig).
            raise PermissionDenied("Der Serienbrief enthält den nichtöffentlichen Teil der Tagesordnung.")
        _log_event("download", meeting, changes={"dokument": f"Serienbrief ({fmt.upper()})"}, request=request)
        if fmt == "csv":
            csv_text = invitation_export_service.build_serial_letter_csv(dispatch)
            # BOM für Excel-kompatible UTF-8-Erkennung
            response = HttpResponse("﻿" + csv_text, content_type="text/csv; charset=utf-8")
            response["Content-Disposition"] = 'attachment; filename="serienbrief-ladung.csv"'
            return response
        response = HttpResponse(
            invitation_export_service.build_serial_letter_pdf(dispatch), content_type="application/pdf"
        )
        response["Content-Disposition"] = 'attachment; filename="serienbrief-ladung.pdf"'
        return response


class MeetingLettersSentView(SessionViewMixin, View):
    """Briefe eines Versands als zur Post gegeben vermerken (Versandzeitpunkt für den Nachweis)."""

    http_method_names = ["post"]
    permission_required = "edit_meetings"

    def post(self, request: HttpRequest, tenant_slug: str, meeting_id: Any, dispatch_id: Any) -> HttpResponse:
        meeting = _get_meeting(self, meeting_id)
        dispatch = _dispatch_for(self, meeting, dispatch_id)
        ergebnis = ausfuehren(request, ladung.BRIEFE_VERSANDT, {"dispatch": str(dispatch.pk)})
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
        elif count := ergebnis.quittung.data["briefe"]:
            messages.success(request, f"{count} Brief(e) als versandt vermerkt.")
        else:
            messages.info(request, "Keine offenen Briefe in diesem Versand.")
        return _status_redirect(cast(SessionTenant, self.session_tenant), meeting)
