# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Org-weite Sitzungsvorbereitung — Hauptansicht mit 5 Sektionen pro TOP:
1. Position/Beschluss (org-weit)
2. Private Notizen (pro User)
3. Redebeitrag (pro User, teilbar)
4. Fraktionsdiskussion (org-weit)
5. Dokumente (org-weit)

Die Seite liest nur: Die Vorbereitung der Organisation entsteht mit dem ersten Befehl, der etwas zur Sitzung
speichert (``apps/work/befehle/vorbereitung.py``, Issue #1590), nie beim Ansehen.
"""

from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import redirect
from django.views.generic import TemplateView

from apps.common.mixins import WorkViewMixin
from apps.common.params import json_body
from apps.work.befehle import ausfuehren
from apps.work.befehle import vorbereitung as befehle
from apps.work.ris import verknuepfungen

from .. import selectors, vorbereitung
from ..models import AgendaItemNote, AgendaItemPosition
from ..serializers import build_prepare_config
from ._helpers import befehl_fehler, unauthorized

#: Formular-Aktionen der Seite (früher ``services.apply_preparation_action``) und ihre Befehle
AKTIONEN = {
    "save_notes": befehle.NOTIZEN_SPEICHERN,
    "mark_prepared": befehle.ABSCHLIESSEN,
    "unmark_prepared": befehle.WIEDER_OEFFNEN,
}


class MeetingPrepareView(WorkViewMixin, TemplateView):
    """Org-weite Sitzungsvorbereitung — Hauptansicht."""

    template_name = "work/meetings/prepare.html"
    permission_required = "meetings.prepare"

    def neue_ansicht(self) -> bool:
        """Neue Seite (#856) mit dem Schalter der Organisation."""
        return vorbereitung.neue_ansicht(self.organization)

    def get_template_names(self) -> list[str]:
        if self.neue_ansicht():
            return [vorbereitung.NEUE_VORLAGE]
        return [self.template_name]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "meetings"

        bodies = selectors.organization_bodies(self.organization)
        if bodies is None:
            context["no_body_linked"] = True
            return context

        meeting = selectors.get_meeting_or_404(bodies, self.kwargs["meeting_id"], with_agenda=True)
        selectors.attach(meeting, committee_name=selectors.committee_name_for_meeting(meeting, {}))
        context["meeting"] = meeting

        if not self.membership:
            return context

        # Übernahme der Work-Daten aus einer früheren Veröffentlichung dieser Sitzung (Issue #868), wie auf der
        # Sitzungsseite der Recherche; zurücknehmen darf, wer die Organisation bearbeiten darf
        context["uebernahme"] = verknuepfungen.uebernahme_der_sitzung(self.organization, meeting.pk)
        context["darf_zuruecknehmen"] = context["uebernahme"] is not None and self.has_permission("organization.edit")

        # Org-weite Preparation (eine pro Org+Meeting); ``None``, solange niemand etwas gespeichert hat
        preparation = selectors.get_preparation(self.organization, meeting)
        data = selectors.load_preparation_data(self.organization, self.membership, meeting)

        context["preparation"] = preparation
        context["prepared_items"] = [entry.as_template_dict() for entry in data.prepared_items]
        context["position_choices"] = AgendaItemPosition.POSITION_CHOICES
        context["position_text_max"] = AgendaItemPosition.POSITION_TEXT_MAX
        context["outcome_choices"] = AgendaItemPosition.OUTCOME_CHOICES
        context["visibility_choices"] = AgendaItemNote.VISIBILITY_CHOICES
        context["stats"] = data.stats
        context |= vorbereitung.positionen_fuer_leiste()

        # Daten für die Alpine-Komponente `preparationApp` (frontend/alpine/prepare-meeting.ts):
        # ein JSON-Objekt für den Client (json_script im Template), keine String-Interpolation in JS
        context["prepare_config"] = build_prepare_config(
            organization=self.organization,
            meeting=meeting,
            preparation=preparation,
            data=data,
            current_user_name=self.request.user.get_display_name(),
            account_id=str(self.request.user.pk),
            membership=self.membership,
        )
        if self.neue_ansicht():
            context["aufgaben_config"] = vorbereitung.aufgaben_config(
                self.organization,
                self.membership,
                [item.id for item in data.agenda_items],
                darf_sehen=self.has_permission("tasks.view"),
                darf_anlegen=self.has_permission("tasks.create"),
            )
            # Redebeitrag als Dokument im Dokumenteditor (#1861): nur mit dem Recht, Dokumente anzulegen
            context["rede_config"] = {"darfDokument": self.has_permission("motions.create")}
        return context

    def post(self, request, *args, **kwargs):
        """
        Form-/JSON-Submissions verarbeiten.

        JSON (Auto-Save der UI): {"notes": "..."} speichert die org-weiten Sitzungsnotizen idempotent
        (``work.meeting_preparation.update_notes``) und liefert JSON zurück.

        Form-Actions: save_notes (Notizen), mark_prepared und unmark_prepared (``work.meeting_preparation.complete``
        bzw. ``.reopen``; der Status wird inzwischen aus der inhaltlichen Arbeit abgeleitet, die Aktionen bleiben).
        """
        bodies = selectors.organization_bodies(self.organization)
        if bodies is None:
            return redirect("work:meetings", org_slug=self.organization.slug)

        meeting = selectors.get_meeting_or_404(bodies, self.kwargs["meeting_id"])

        # JSON-Auto-Save der org-weiten Sitzungsnotizen
        if request.content_type == "application/json":
            if not self.membership:
                return unauthorized()
            data = json_body(request)
            if data is None:
                return JsonResponse({"error": "Ungültige Anfrage."}, status=400)
            if "notes" in data:
                ergebnis = ausfuehren(
                    request, befehle.NOTIZEN_SPEICHERN, befehle.inhalt_notizen(meeting.id, data.get("notes") or "")
                )
                if not ergebnis.ok:
                    return befehl_fehler(ergebnis)
            return JsonResponse({"success": True})

        befehl = AKTIONEN.get(request.POST.get("action") or "")
        if self.membership and befehl is not None:
            if befehl == befehle.NOTIZEN_SPEICHERN:
                inhalt = befehle.inhalt_notizen(meeting.id, request.POST.get("notes", ""))
            else:
                inhalt = {"meeting": str(meeting.id)}
            ergebnis = ausfuehren(request, befehl, inhalt)
            if not ergebnis.ok:
                messages.error(request, ergebnis.meldung)

        return redirect("work:meeting_prepare", org_slug=self.organization.slug, meeting_id=self.kwargs["meeting_id"])
