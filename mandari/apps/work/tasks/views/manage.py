# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Label-Verwaltung und Protokoll-Import für Aufgaben (Work-Modul).

Die Views lesen nur die Anfrage und rufen die Befehle ``work.task_label.create``, ``work.task_label.delete`` und
``work.task.import_from_protocol`` (``apps.work.befehle.aufgaben``); Lesen bleibt bei ``apps.work.tasks.selectors``.
"""

import logging

from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.generic import View

from apps.common.mixins import WorkViewMixin
from apps.common.params import uuid_param
from apps.work.befehle import ausfuehren
from apps.work.befehle.aufgaben import AUS_PROTOKOLL, LABEL_ANLEGEN, LABEL_LOESCHEN

from .. import anfrage, selectors
from ..models import TaskLabel

logger = logging.getLogger(__name__)


class TaskLabelManageView(WorkViewMixin, View):
    """Manage organization labels (create, delete)."""

    permission_required = "tasks.manage"

    def get(self, request, *args, **kwargs):
        """Return labels as JSON."""
        return JsonResponse({"labels": selectors.label_rows(self.organization)})

    def post(self, request, *args, **kwargs):
        """Create a new label."""
        ergebnis = ausfuehren(request, LABEL_ANLEGEN, anfrage.label(request.POST))
        if not ergebnis.ok or ergebnis.quittung is None:
            return JsonResponse({"error": "Ungültige Daten."}, status=400)
        label = selectors.find_label(self.organization, ergebnis.quittung.aggregate_id)
        return JsonResponse({"success": True, "id": str(label.id), "name": label.name, "color": label.color})

    def delete(self, request, *args, **kwargs):
        """Delete a label."""
        label = get_object_or_404(TaskLabel, id=kwargs.get("label_id"), organization=self.organization)
        ergebnis = ausfuehren(request, LABEL_LOESCHEN, {"task_label": str(label.pk)})
        if not ergebnis.ok:
            return JsonResponse(
                {"error": ergebnis.meldung}, status=ergebnis.problem.status if ergebnis.problem else 400
            )
        return JsonResponse({"success": True})


class TaskImportView(WorkViewMixin, View):
    """Import tasks from faction protocol entries."""

    permission_required = "tasks.create"

    def get(self, request, *args, **kwargs):
        action_items = selectors.open_protocol_action_items(self.organization, self.membership)
        return JsonResponse(
            {
                "items": [
                    {
                        "id": str(item.id),
                        "content": item.content[:200] if item.content else "",
                        "meeting": item.meeting.title,
                        "meeting_date": (
                            timezone.localtime(item.meeting.start).strftime("%d.%m.%Y") if item.meeting.start else ""
                        ),
                        "assignee": item.action_assignee.user.get_display_name() if item.action_assignee else None,
                        "due_date": item.action_due_date.strftime("%Y-%m-%d") if item.action_due_date else None,
                    }
                    for item in action_items
                ]
            }
        )

    def post(self, request, *args, **kwargs):
        # Nur Kennungen; anderes ließ die Übernahme schon bisher weg
        eintraege = [k for k in (uuid_param(wert) for wert in request.POST.getlist("entry_ids[]")) if k]
        ergebnis = ausfuehren(request, AUS_PROTOKOLL, {"entries": eintraege})
        if not ergebnis.ok or ergebnis.quittung is None:
            return JsonResponse(
                {"error": ergebnis.meldung}, status=ergebnis.problem.status if ergebnis.problem else 400
            )
        return JsonResponse({"success": True, "created": ergebnis.quittung.data["created"]})
