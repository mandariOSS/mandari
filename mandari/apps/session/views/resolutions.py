# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Beschlussregister, Beschlussauszüge (Issue #32) und Beschlusskontrolle (Issue #37).

Views für:
- Beschlussregister je Mandant (filterbar nach Gremium, Jahr, Ergebnis, Umsetzungsstand)
- Sammel-Ausfertigung: Nummernvergabe + Sammel-PDF je Sitzung
- Beschlussauszug-PDF je TOP
- Versand-/Übergabevermerk mit Audit-Eintrag
- Beschlusskontrolle: Umsetzungsstand, Zuständigkeit, Frist mit Audit-Eintrag
- CSV-Export des Registers inkl. Umsetzungsstand

Geschrieben wird nur über Befehle (``apps/session/befehle/beschluesse.py``, Issue #1589): Die Views lesen das
Formular und rufen den Befehl auf, den auch die Schnittstelle anbietet. Rechte, Vier-Augen-Prinzip, Prüfprotokoll und
Ereignisse liegen beim Befehl.
"""

from urllib.parse import urlencode

from django.contrib import messages
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from apps.common import csv_safety
from apps.common.feldverschluesselung import sortiert
from apps.common.formatting import parse_iso_date
from apps.common.params import uuid_param

from .. import audit
from ..befehle import ausfuehren, beschluesse
from ..models import SessionAgendaItem, SessionMeeting, SessionOrganization
from ..permissions import AM_OBJEKT, LISTE, SessionViewMixin
from ..services import resolution_service
from .dokumentvorlagen import dokument, will_word
from .nexturl import safe_next_url


def _get_meeting(view, meeting_id):
    qs = SessionMeeting.objects.filter(tenant=view.session_tenant).select_related("organization", "tenant")
    qs = qs.visible_to(view.session_permissions)
    return view.bezug(get_object_or_404(qs, pk=meeting_id))


def _get_item(view, item_id):
    qs = SessionAgendaItem.objects.filter(meeting__tenant=view.session_tenant).select_related(
        "meeting__organization", "meeting__tenant"
    )
    qs = qs.visible_to(view.session_permissions)
    return view.bezug(get_object_or_404(qs, pk=item_id))


#: Filter des Beschlussregisters – der CSV-Export übernimmt alle
REGISTER_FILTERS = ("organization", "year", "result", "status", "overdue")
IMPLEMENTATION_VALUES = frozenset(value for value, _ in SessionAgendaItem.IMPLEMENTATION_CHOICES)


def _decided_items(view):
    """Gefasste Beschlüsse, die diese Person sehen darf (ungefiltert)."""
    zugriff = view.session_permissions
    sichtbar = resolution_service.decided_items(view.session_tenant).visible_to(zugriff)
    return sichtbar.filter(zugriff.recht_q("beschluss.sehen", "meeting__"))


def mit_recht(view, items, recht):
    """Kennungen der Beschlüsse, an denen ``recht`` gilt: mit dem Recht im ganzen Mandanten ohne Abfrage alle."""
    zugriff = view.session_permissions
    kennungen = {item.pk for item in items}
    if zugriff.mandantenweit(recht):
        return kennungen
    if recht not in zugriff.irgendwo_menge:
        return set()
    auswahl = SessionAgendaItem.objects.filter(zugriff.recht_q(recht, "meeting__"), pk__in=kennungen)
    return set(auswahl.values_list("pk", flat=True))


def _overdue_q():
    return Q(vote_result="approved", implementation_deadline__lt=timezone.localdate()) & ~Q(
        implementation_status="done"
    )


def _jahr(raw):
    """Jahr aus dem Filter (1–9999); sonst None – ``year=0`` oder Riesenzahlen sprengen den Datumsbereich."""
    if raw and raw.isascii() and raw.isdigit() and len(raw) <= 4 and int(raw) >= 1:
        return int(raw)
    return None


def _filter_basis(qs, params):
    """Gremium, Jahr und Ergebnis – darüber zählt auch die Ampel der Beschlusskontrolle."""
    org_id = params.get("organization")
    if org_id:
        org_uuid = uuid_param(org_id)  # ungültig: kein Treffer statt Serverfehler
        qs = qs.filter(meeting__organization_id=org_uuid) if org_uuid else qs.none()
    year = _jahr(params.get("year"))
    if year is not None:
        # Ortszeit: Eine Sitzung am 1. Januar um 0:30 Uhr gehört zum neuen Jahr
        qs = qs.filter(meeting__start__year=year)
    result = params.get("result")
    if result in resolution_service.DECIDED_RESULTS:
        qs = qs.filter(vote_result=result)
    return qs


def _filter_umsetzung(qs, params):
    """Umsetzungsstand und „nur überfällige“ (Beschlusskontrolle, Issue #37)."""
    impl_status = params.get("status")
    if impl_status in IMPLEMENTATION_VALUES:
        qs = qs.filter(vote_result="approved", implementation_status=impl_status)
    if params.get("overdue") == "1":
        qs = qs.filter(_overdue_q())
    return qs


def _register_years(qs):
    """Jahre mit Beschlüssen (Ortszeit, neueste zuerst) – unabhängig von den gesetzten Filtern."""
    return [moment.year for moment in qs.datetimes("meeting__start", "year", order="DESC")]


class ResolutionRegisterView(SessionViewMixin, TemplateView):
    """Beschlussregister: alle gefassten Beschlüsse mit Nummer und Filtern."""

    template_name = "session/neu/beschlussregister.html"
    permission_required = "beschluss.sehen"
    im_bereich = LISTE

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        params = self.request.GET
        alle = _decided_items(self)
        qs = _filter_basis(alle, params)

        today = timezone.localdate()

        # Beschlusskontrolle: Ampel-Zahlen über den Gremium-/Jahresfilter
        # hinweg (nur angenommene Beschlüsse haben einen Umsetzungsstand).
        approved = qs.filter(vote_result="approved")
        tracking_stats = {
            "open": approved.filter(implementation_status="open").count(),
            "in_progress": approved.filter(implementation_status="in_progress").count(),
            "done": approved.filter(implementation_status="done").count(),
            "deferred": approved.filter(implementation_status="deferred").count(),
            "overdue": qs.filter(_overdue_q()).count(),
        }

        qs = _filter_umsetzung(qs, params)
        impl_status = params.get("status")
        overdue = params.get("overdue") == "1"
        org_id = params.get("organization")
        year = params.get("year")
        result = params.get("result")

        items = list(qs.prefetch_related("forwardings")[:300])
        sitzungen, umsetzung, uebergabe = (
            mit_recht(self, items, recht)
            for recht in ("sitzung.sehen", "beschluss.umsetzung_bearbeiten", "beschluss.auszug_uebergeben")
        )
        for item in items:
            item.can_view_meeting = item.pk in sitzungen
            item.can_track = item.pk in umsetzung and item.vote_result == "approved"
            item.can_forward = item.pk in uebergabe

        context.update(
            {
                "items": items,
                "organizations": sortiert(
                    SessionOrganization.objects.filter(tenant=self.session_tenant, is_active=True), "name"
                ),
                # Alle Jahre, nicht nur die gefilterten – sonst ließe sich das Jahr nicht mehr wechseln
                "years": _register_years(alle),
                # Der Export liefert, was die Seite zeigt
                "export_query": urlencode({key: params[key] for key in REGISTER_FILTERS if params.get(key)}),
                "result_choices": [
                    (value, label)
                    for value, label in SessionAgendaItem._meta.get_field("vote_result").choices
                    if value in resolution_service.DECIDED_RESULTS
                ],
                "filter_organization": org_id or "",
                "filter_year": year or "",
                "filter_result": result or "",
                "filter_status": impl_status or "",
                "filter_overdue": overdue,
                "tracking_stats": tracking_stats,
                "implementation_choices": SessionAgendaItem.IMPLEMENTATION_CHOICES,
                "today": today,
            }
        )
        return context


class ResolutionBatchView(SessionViewMixin, View):
    """
    Sammel-Ausfertigung einer Sitzung: vergibt Beschlussnummern für alle
    gefassten Beschlüsse (Audit über Signale) und meldet das Ergebnis.
    """

    permission_required = "edit_meetings"
    im_bereich = AM_OBJEKT
    http_method_names = ["post"]

    def post(self, request, tenant_slug, meeting_id):
        meeting = _get_meeting(self, meeting_id)
        ergebnis = ausfuehren(request, beschluesse.NUMMERN_VERGEBEN, {"meeting": str(meeting.pk)})
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
        elif assigned := ergebnis.quittung.data.get("vergeben"):
            messages.success(request, f"Beschlussausfertigung: {assigned} Beschlussnummer(n) vergeben.")
        else:
            messages.info(request, "Alle gefassten Beschlüsse dieser Sitzung haben bereits Beschlussnummern.")
        next_url = safe_next_url(request, self.session_tenant.slug)
        if next_url:
            return redirect(next_url)
        return redirect(
            "session:meeting_detail",
            tenant_slug=self.session_tenant.slug,
            meeting_id=meeting.id,
        )


class ResolutionMeetingPdfView(SessionViewMixin, TemplateView):
    """Alle Beschlussauszüge einer Sitzung in einem PDF, mit ``?format=word`` in einer Word-Datei (Issue #1902)."""

    permission_required = "beschluss.sehen"
    im_bereich = AM_OBJEKT

    def get(self, request, *args, **kwargs):
        meeting = _get_meeting(self, self.kwargs["meeting_id"])
        include_np = self.session_permissions.sieht_noe_sitzung(meeting)

        items = list(
            meeting.agenda_items.visible_to(self.session_permissions)
            .filter(vote_result__in=resolution_service.DECIDED_RESULTS)
            .exclude(is_withdrawn=True)
            .order_by("order", "number")
        )
        if not items:
            messages.error(request, "Diese Sitzung enthält keine gefassten Beschlüsse.")
            return redirect(
                "session:meeting_detail",
                tenant_slug=self.session_tenant.slug,
                meeting_id=meeting.id,
            )

        word = will_word(request)
        erzeugen = resolution_service.build_extract_docx if word else resolution_service.build_extract_pdf
        daten = erzeugen(items, internal=include_np, permissions=self.session_permissions)
        # Nichtöffentliche Beschlüsse im Dokument: Abruf protokollieren (Issue #221)
        if not meeting.is_public or any(not i.is_public for i in items):
            audit.log_read(
                request,
                meeting,
                tenant=self.session_tenant,
                user=self.session_user,
                action="download",
                changes={
                    "dokument": f"Beschlussauszüge mit nichtöffentlichen Beschlüssen ({'Word' if word else 'PDF'})"
                },
            )
        return dokument(daten, "beschlussauszuege", word=word)


class ResolutionExtractPdfView(SessionViewMixin, TemplateView):
    """Beschlussauszug für einen einzelnen TOP: PDF, mit ``?format=word`` als Word-Datei (Issue #1902)."""

    permission_required = "beschluss.sehen"
    im_bereich = AM_OBJEKT

    def get(self, request, *args, **kwargs):
        item = _get_item(self, self.kwargs["item_id"])
        if item.vote_result not in resolution_service.DECIDED_RESULTS:
            messages.error(request, "Für diesen TOP liegt noch kein Beschluss vor.")
            return redirect(
                "session:meeting_detail",
                tenant_slug=self.session_tenant.slug,
                meeting_id=item.meeting_id,
            )
        # Vertraulicher TOP: Wer ihn sieht (benannter Kreis), sieht auch seinen nichtöffentlichen Beschlusstext
        include_np = item.is_confidential or self.session_permissions.sieht_noe_sitzung(item.meeting)
        word = will_word(request)
        erzeugen = resolution_service.build_extract_docx if word else resolution_service.build_extract_pdf
        daten = erzeugen([item], internal=include_np, permissions=self.session_permissions)
        # Beschlussauszug eines nichtöffentlichen TOP: Abruf protokollieren (Issue #221)
        if not item.is_public or not item.meeting.is_public:
            audit.log_read(
                request,
                item,
                tenant=self.session_tenant,
                user=self.session_user,
                action="download",
                changes={"dokument": f"Beschlussauszug, nichtöffentlicher TOP ({'Word' if word else 'PDF'})"},
            )
        return dokument(daten, "beschlussauszug", word=word)


class ResolutionForwardingCreateView(SessionViewMixin, View):
    """Versand-/Übergabevermerk für einen Beschlussauszug dokumentieren."""

    permission_required = "beschluss.auszug_uebergeben"
    im_bereich = AM_OBJEKT
    http_method_names = ["post"]

    def post(self, request, tenant_slug, item_id):
        item = _get_item(self, item_id)
        inhalt = {
            "agenda_item": str(item.pk),
            "recipient": request.POST.get("recipient", "").strip()[:255],
            "method": request.POST.get("method", "internal"),
            "note": request.POST.get("note", "").strip(),
        }
        ergebnis = ausfuehren(request, beschluesse.UEBERGABE, inhalt)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return redirect("session:resolutions", tenant_slug=self.session_tenant.slug)
        messages.success(request, f"Übergabe an „{inhalt['recipient']}“ wurde dokumentiert.")
        next_url = safe_next_url(request, self.session_tenant.slug)
        if next_url:
            return redirect(next_url)
        return redirect("session:resolutions", tenant_slug=self.session_tenant.slug)


class ResolutionTrackingUpdateView(SessionViewMixin, View):
    """
    Beschlusskontrolle (Issue #37): Umsetzungsstand, Zuständigkeit, Frist und
    Erledigungsvermerk eines angenommenen Beschlusses pflegen.
    """

    permission_required = "beschluss.umsetzung_bearbeiten"
    im_bereich = AM_OBJEKT
    http_method_names = ["post"]

    def post(self, request, tenant_slug, item_id):
        item = _get_item(self, item_id)
        deadline_raw = request.POST.get("deadline", "").strip()
        deadline = None
        if deadline_raw:
            deadline = parse_iso_date(deadline_raw)
            if deadline is None:
                messages.error(request, "Ungültiges Datum für die Erledigungsfrist.")
                return self._redirect(request)
        inhalt = {
            "agenda_item": str(item.pk),
            "status": request.POST.get("status", ""),
            "recipient": request.POST.get("recipient", "").strip()[:255],
            "deadline": deadline.isoformat() if deadline else None,
            "note": request.POST.get("note", "").strip(),
            "public_note": request.POST.get("public_note", "").strip()[:2000],
            "public": request.POST.get("public") != "0",
        }
        ergebnis = ausfuehren(request, beschluesse.BESCHLUSSKONTROLLE, inhalt)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return self._redirect(request)
        status = dict(SessionAgendaItem.IMPLEMENTATION_CHOICES).get(ergebnis.quittung.data["umsetzungsstand"], "")
        messages.success(request, f"Beschlusskontrolle aktualisiert: {status}.")
        return self._redirect(request)

    def _redirect(self, request):
        next_url = safe_next_url(request, self.session_tenant.slug)
        if next_url:
            return redirect(next_url)
        return redirect("session:resolutions", tenant_slug=self.session_tenant.slug)


class ResolutionCsvExportView(SessionViewMixin, View):
    """CSV-Export des Beschlussregisters inkl. Umsetzungsstand (Issue #37)."""

    permission_required = "beschluss.sehen"
    im_bereich = LISTE
    http_method_names = ["get"]

    def get(self, request, tenant_slug):
        # Dieselben Filter wie das Register, einschließlich Umsetzungsstand und „nur überfällige“
        qs = _filter_umsetzung(_filter_basis(_decided_items(self), request.GET), request.GET)

        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="beschlussregister.csv"'
        response.write("﻿")  # BOM für Excel

        writer = csv_safety.writer(response, delimiter=";")
        writer.writerow(
            [
                "Beschluss-Nr.",
                "TOP",
                "Betreff",
                "Gremium",
                "Sitzung",
                "Datum",
                "Ergebnis",
                "Ja",
                "Nein",
                "Enthaltung",
                "Öffentlich",
                "Umsetzungsstand",
                "Zuständige Stelle",
                "Erledigungsfrist",
                "Überfällig",
                "Erledigungsvermerk",
            ]
        )
        for item in qs.select_related("meeting__organization"):
            is_approved = item.vote_result == "approved"
            writer.writerow(
                [
                    item.resolution_number,
                    item.number,
                    item.name,
                    item.meeting.organization.name if item.meeting.organization else "",
                    item.meeting.name,
                    timezone.localtime(item.meeting.start).strftime("%d.%m.%Y") if item.meeting.start else "",
                    item.get_vote_result_display(),
                    item.votes_yes,
                    item.votes_no,
                    item.votes_abstain,
                    "ja" if item.is_public else "nein",
                    item.get_implementation_status_display() if is_approved else "",
                    item.implementation_recipient if is_approved else "",
                    item.implementation_deadline.strftime("%d.%m.%Y")
                    if is_approved and item.implementation_deadline
                    else "",
                    "ja" if is_approved and item.implementation_overdue else "",
                    item.implementation_note if is_approved else "",
                ]
            )

        audit.log_event(
            "download",
            self.session_tenant,
            tenant=self.session_tenant,
            user=self.session_user,
            request=request,
            changes={"export": "beschlussregister_csv", "anzahl": qs.count()},
        )
        return response
