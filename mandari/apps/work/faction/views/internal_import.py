# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Nichtöffentliche Unterlage einlesen und TOPs übernehmen (Issue #873).

- ``FactionInternalImportView``: GET Formular, POST PDF hochladen → Datei in „Nichtöffentliche Vorgänge“
  ablegen, TOPs erkennen und gleich zur Bestätigung anzeigen.
- ``FactionInternalImportConfirmView``: GET Vorschläge einer abgelegten Unterlage erneut anzeigen, POST die
  ausgewählten Vorschläge als nichtöffentliche TOPs anlegen.

Nur vereidigte Mitglieder mit Genehmigungsrecht (``internal_documents.can_import``); alle anderen erhalten 403,
fremde oder nicht nichtöffentliche Unterlagen 404. Einlesen und Übernehmen sind Befehle
(:mod:`apps.work.befehle.nichtoeffentliche_unterlagen`, Issue #1590); die Views lesen nur das Formular.

Im neuen Erscheinungsbild (Schalter je Organisation, Issue #951) zeigen beide Schritte eine Vorlage aus
``work/faction/neu/``; ``?ansicht=bisher`` öffnet die bisherige (wie ``apps.work.rahmen.NeueVorlageMixin``).
"""

from __future__ import annotations

import logging
from typing import Any, cast

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.views import View
from django.views.generic.base import ContextMixin

from apps.common.mixins import WorkViewMixin
from apps.common.uploads import MB
from apps.tenants.models import Membership, Organization
from apps.work.befehle import ausfuehren, formulare, nichtoeffentliche_unterlagen
from apps.work.motions import non_public
from apps.work.motions.models import Motion
from apps.work.rahmen import neues_design

from .. import internal_documents
from ..models import FactionMeeting
from ..sitzungsarten import sitzung_oder_404

logger = logging.getLogger(__name__)

#: Größte Unterlage (gescannte Sitzungsunterlagen sind selten größer), wie im Befehl
MAX_BYTES = nichtoeffentliche_unterlagen.MAX_BYTES

UPLOAD_TEMPLATE = "work/faction/internal_import.html"
CONFIRM_TEMPLATE = "work/faction/internal_import_confirm.html"
#: Dieselben Schritte im neuen Erscheinungsbild (Issue #951)
NEUE_VORLAGEN = {
    UPLOAD_TEMPLATE: "work/faction/neu/unterlage_einlesen.html",
    CONFIRM_TEMPLATE: "work/faction/neu/unterlage_uebernehmen.html",
}


class _InternalImportMixin(WorkViewMixin):
    permission_required = "faction.view_public"

    @property
    def _org(self) -> Organization:
        return cast(Organization, self.organization)

    @property
    def _member(self) -> Membership:
        return cast(Membership, self.membership)

    def _meeting(self, meeting_id: Any) -> FactionMeeting:
        meeting = sitzung_oder_404(self._member, self._org, meeting_id)
        if not internal_documents.can_import(self._member, meeting):
            raise PermissionDenied(internal_documents.NOT_ALLOWED)
        return meeting

    def _not_editable(self, request: HttpRequest, meeting: FactionMeeting) -> HttpResponse:
        messages.error(request, internal_documents.NOT_EDITABLE)
        return redirect("work:faction_detail", org_slug=self._org.slug, meeting_id=meeting.id)

    def _abgelehnt(self, request: HttpRequest, meeting: FactionMeeting, ergebnis: Any) -> HttpResponse | None:
        """Ablehnung des Befehls wie bisher: 403, 404 und gesperrte Tagesordnung; sonst ``None`` (Meldung)."""
        status = ergebnis.problem.status if ergebnis.problem is not None else 500
        if status == 403:
            raise PermissionDenied(internal_documents.NOT_ALLOWED)
        if status == 404:
            raise Http404("Unterlage nicht gefunden.")
        if status == 409:
            return self._not_editable(request, meeting)
        return None

    def _render(self, request: HttpRequest, template: str, context: dict[str, Any], status: int = 200) -> HttpResponse:
        if neues_design(self._org) and request.GET.get("ansicht") != "bisher":
            template = NEUE_VORLAGEN.get(template, template)
        base = cast(dict[str, Any], cast(Any, self).get_context_data())
        return TemplateResponse(request, template, {**base, "active_nav": "faction", **context}, status=status)

    def _confirm(
        self,
        request: HttpRequest,
        meeting: FactionMeeting,
        motion: Motion,
        proposals: list[internal_documents.AgendaProposal],
        notice: str = "",
    ) -> HttpResponse:
        folder = motion.folder
        # Schon übernommene Vorschläge (erneutes Öffnen der Auswahl) sind gekennzeichnet und nicht vorausgewählt
        taken = internal_documents.taken_keys(meeting, motion)
        rows = [{"proposal": p, "taken": internal_documents.is_taken(p, taken)} for p in proposals]
        return self._render(
            request,
            CONFIRM_TEMPLATE,
            {
                "meeting": meeting,
                "motion": motion,
                "rows": rows,
                "notice": notice,
                "folder_name": folder.name if folder is not None else "",
            },
        )


class FactionInternalImportView(_InternalImportMixin, ContextMixin, View):
    """Formular und Upload: PDF ablegen, TOPs erkennen, Bestätigung anzeigen."""

    def _form(self, request: HttpRequest, meeting: FactionMeeting, error: str = "", status: int = 200) -> HttpResponse:
        context = {"meeting": meeting, "max_mb": MAX_BYTES // MB, "error": error}
        return self._render(request, UPLOAD_TEMPLATE, context, status=status)

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        meeting = self._meeting(kwargs["meeting_id"])
        if not internal_documents.is_editable(meeting):
            return self._not_editable(request, meeting)
        return self._form(request, meeting)

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        meeting = self._meeting(kwargs["meeting_id"])
        if not internal_documents.is_editable(meeting):
            return self._not_editable(request, meeting)

        # Die Datei geht als Anlage des Befehls mit; prüfen, ablegen und TOPs erkennen tut der Befehl
        inhalt: dict[str, Any] = {"meeting": str(meeting.pk)}
        angaben, anlagen = formulare.anlagen(request.FILES.getlist("datei")[:1])
        if angaben:
            inhalt["file"] = angaben[0]
        ergebnis = ausfuehren(request, nichtoeffentliche_unterlagen.EINLESEN, inhalt, anlagen=anlagen)
        if not ergebnis.ok or ergebnis.quittung is None:
            abgelehnt = self._abgelehnt(request, meeting, ergebnis)
            if abgelehnt is not None:
                return abgelehnt
            return self._form(request, meeting, ergebnis.meldung or non_public.UNREADABLE, status=400)
        motion = get_object_or_404(Motion, id=ergebnis.quittung.aggregate_id, organization=self._org)
        # Die Vorschläge hat der Befehl verschlüsselt zwischengespeichert; ohne Zwischenspeicher neu erkannt
        proposals, notice = internal_documents.proposals_for(motion)
        return self._confirm(request, meeting, motion, proposals, notice)


class FactionInternalImportConfirmView(_InternalImportMixin, ContextMixin, View):
    """Vorschläge einer abgelegten Unterlage anzeigen (GET) und als NÖ-TOPs übernehmen (POST)."""

    def _motion(self, motion_id: Any) -> Motion:
        motion = get_object_or_404(Motion, id=motion_id, organization=self._org)
        if not motion.is_sworn_in_only() or not motion.can_access(self._member):
            raise Http404("Unterlage nicht gefunden.")
        return motion

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        meeting = self._meeting(kwargs["meeting_id"])
        if not internal_documents.is_editable(meeting):
            return self._not_editable(request, meeting)
        motion = self._motion(kwargs["motion_id"])
        proposals, notice = internal_documents.proposals_for(motion)
        non_public.log_access(motion, self._member, request, non_public.ACCESS_PROPOSALS)
        return self._confirm(request, meeting, motion, proposals, notice)

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        meeting = self._meeting(kwargs["meeting_id"])
        if not internal_documents.is_editable(meeting):
            return self._not_editable(request, meeting)

        # Ausgewählte Zeilen des Formulars (Nummer und Titel, ohne leere Titel); übernehmen tut der Befehl
        selected = internal_documents.selected_proposals(
            numbers=request.POST.getlist("nr"),
            titles=request.POST.getlist("titel"),
            chosen=request.POST.getlist("auswahl"),
        )
        inhalt = {
            "meeting": str(meeting.pk),
            "document": str(kwargs["motion_id"]),
            "items": [{"number": p.source_number, "title": p.title} for p in selected],
        }
        ergebnis = ausfuehren(request, nichtoeffentliche_unterlagen.UEBERNEHMEN, inhalt)
        if not ergebnis.ok or ergebnis.quittung is None:
            abgelehnt = self._abgelehnt(request, meeting, ergebnis)
            if abgelehnt is not None:
                return abgelehnt
            messages.error(request, ergebnis.meldung)
            return redirect(
                "work:faction_internal_import_confirm",
                org_slug=self._org.slug,
                meeting_id=meeting.id,
                motion_id=kwargs["motion_id"],
            )
        angelegt = int(ergebnis.quittung.data.get("angelegt", 0))
        message = f"{angelegt} nichtöffentliche TOPs übernommen."
        if angelegt < len(selected):
            message += f" {len(selected) - angelegt} waren bereits übernommen."
        messages.success(request, message)
        return redirect("work:faction_detail", org_slug=self._org.slug, meeting_id=meeting.id)
