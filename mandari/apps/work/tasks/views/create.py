# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Aufgaben anlegen und teilen (Work-Modul).

Die Views lesen nur die Anfrage und rufen die Befehle ``work.task.create`` und ``work.task.share``
(``apps.work.befehle.aufgaben``); geprüft und geschrieben wird dort. Lesen bleibt bei
``apps.work.tasks.selectors``.
"""

import logging

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import TemplateView, View

from apps.common.mixins import WorkViewMixin
from apps.common.params import uuid_param
from apps.work.befehle import ausfuehren, formulare
from apps.work.befehle.aufgaben import ANLEGEN, TEILEN, ZUM_FORMULAR
from apps.work.rahmen import NeueVorlageMixin

from .. import anfrage, selectors
from ..forms import TaskForm
from ..models import Task

logger = logging.getLogger(__name__)


class TaskCreateView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Create a new task."""

    template_name = "work/tasks/create.html"
    neue_vorlage = "work/tasks/neu/neu.html"
    permission_required = "tasks.create"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "tasks"
        context["form"] = TaskForm(organization=self.organization)

        # Prefill: Aufgabe aus einem Dokument heraus erstellen (?related_motion=)
        related_motion_id = self.request.GET.get("related_motion")
        if related_motion_id:
            motion = selectors.find_motion(self.organization, self.membership, related_motion_id)
            if motion is not None:
                context["related_motion"] = motion

        from_protocol = self.request.GET.get("from_protocol")
        if from_protocol:
            entry = selectors.find_protocol_entry(self.organization, self.membership, from_protocol)
            if entry is not None:
                context["form"] = TaskForm(
                    organization=self.organization,
                    initial={
                        "title": entry.content[:500] if entry.content else "",
                        "assigned_to": entry.action_assignee,
                        "due_date": entry.action_due_date,
                    },
                )
                context["from_protocol_entry"] = entry

        return context

    def post(self, request, *args, **kwargs):
        ergebnis = ausfuehren(request, ANLEGEN, anfrage.neue_aufgabe(request.POST))
        if ergebnis.ok:
            messages.success(request, "Aufgabe erfolgreich erstellt.")
            return redirect("work:tasks", org_slug=self.organization.slug)

        form = TaskForm(request.POST, organization=self.organization)
        formulare.ins_formular(form, ergebnis, ZUM_FORMULAR)
        context = self.get_context_data()
        context["form"] = form
        return self.render_to_response(context)


class TaskShareView(WorkViewMixin, View):
    """Handle task visibility and sharing."""

    permission_required = "tasks.manage"

    def post(self, request, *args, **kwargs):
        task = get_object_or_404(Task, id=kwargs.get("task_id"), organization=self.organization)
        inhalt = {
            "task": str(task.pk),
            "visibility": request.POST.get("visibility", "private"),
            # Nur Kennungen; anderes ließ der Dienst schon bisher weg
            "share_with": [k for k in (uuid_param(wert) for wert in request.POST.getlist("share_with[]")) if k],
        }
        ergebnis = ausfuehren(request, TEILEN, inhalt)
        if ergebnis.ok:
            messages.success(request, "Sichtbarkeit aktualisiert.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("work:tasks", org_slug=self.organization.slug)
