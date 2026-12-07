# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Kanban-Board und Board-API für Aufgaben (Work-Modul).

Das Board liest über ``apps.work.tasks.selectors``; seine Aktionen (verschieben, Schnelleingabe, Status,
abhaken) sind Befehle aus ``apps.work.befehle.aufgaben``. Die View liest nur die Anfrage und formt die Antwort.
"""

import json
import logging

from django.contrib import messages
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.generic import TemplateView, View

from apps.common.feldverschluesselung import sortiert
from apps.common.mixins import WorkViewMixin
from apps.work.befehle import ausfuehren
from apps.work.befehle.aufgaben import ANLEGEN, ERLEDIGEN, STATUS_AENDERN, VERSCHIEBEN
from apps.work.rahmen import NeueVorlageMixin, fragment_neu
from hub.commands import Ergebnis

from .. import anfrage, selectors
from ..forms import QuickTaskForm
from ..models import Task

logger = logging.getLogger(__name__)

# Platzhalter-UUID in der Panel-URL, die das Frontend clientseitig durch die Aufgaben-ID ersetzt
TASK_URL_PLACEHOLDER = "00000000-0000-0000-0000-000000000000"


class TaskListView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Kanban board view for tasks."""

    template_name = "work/tasks/list.html"
    neue_vorlage = "work/tasks/neu/board.html"
    permission_required = "tasks.view"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "tasks"

        params = self.request.GET
        view_mode = params.get("view", "my")
        show_completed = params.get("completed", "0") == "1"
        search = params.get("q", "").strip()
        priority_filter = params.get("priority", "")
        label_filter = params.get("label", "")
        assignee_filter = params.get("assignee", "")
        overdue_only = params.get("overdue", "0") == "1"

        base = selectors.card_queryset(self.organization)
        if view_mode == "my":
            visible_tasks = selectors.own_tasks(self.membership, base=base)
            context["view_mode"] = "my"
        else:
            visible_tasks = selectors.visible_tasks(self.organization, self.membership, base=base)
            context["view_mode"] = "all"

        # Statistiken auf sichtbarkeitsgefilterter Basis, bevor Such-/Detailfilter greifen (Issue #6)
        tasks = selectors.apply_board_filters(
            visible_tasks,
            search=search,
            priority=priority_filter,
            label_id=label_filter,
            assignee_id=assignee_filter,
            overdue_only=overdue_only,
        )
        if search:
            context["search_query"] = search
        if priority_filter:
            context["priority_filter"] = priority_filter
        if label_filter:
            context["label_filter"] = label_filter
        if assignee_filter:
            context["assignee_filter"] = assignee_filter
        if overdue_only:
            context["overdue_only"] = True

        columns = selectors.board_columns(tasks, show_completed=show_completed)
        context["todo_tasks"] = columns["todo"]
        context["in_progress_tasks"] = columns["in_progress"]
        context["done_tasks"] = columns["done"]
        context["show_completed"] = show_completed
        context["stats"] = selectors.board_stats(visible_tasks)

        context["quick_form"] = QuickTaskForm()
        context["members"] = sortiert(
            selectors.active_members(self.organization), "user__first_name", "user__last_name"
        )
        context["priority_choices"] = Task.PRIORITY_CHOICES
        context["labels"] = selectors.labels_nach_name(self.organization)
        context["auto_open_task_id"] = params.get("open", "")
        # Import (Datei/Protokolle) nur mit Erstell-Berechtigung anbieten; das neue Board zeigt die Schnellanlage
        # ebenso nur mit diesem Recht (Knöpfe ohne Recht ausblenden, Issue #951)
        context["can_create"] = context["can_import"] = self.has_permission("tasks.create")

        # Konfiguration der Alpine-Komponenten kanbanBoard/importManager/fileImportManager
        # (frontend/alpine/task-board.ts, task-import.ts), geht per json_script ins Template;
        # die Panel-URL trägt eine Platzhalter-UUID, die das Frontend ersetzt.
        org_kwargs = {"org_slug": self.organization.slug}
        context["board_config"] = {
            "autoOpenTaskId": context["auto_open_task_id"],
            "urls": {
                "api": reverse("work:tasks_api", kwargs=org_kwargs),
                "panel": reverse("work:task_panel", kwargs={**org_kwargs, "task_id": TASK_URL_PLACEHOLDER}),
                "labels": reverse("work:task_labels", kwargs=org_kwargs),
                "importProtocol": reverse("work:tasks_import", kwargs=org_kwargs),
                "importFile": reverse("work:tasks_import_file", kwargs=org_kwargs),
            },
        }

        return context


class TaskBoardAPIView(WorkViewMixin, View):
    """API endpoint for Kanban board operations."""

    permission_required = "tasks.view"

    def post(self, request, *args, **kwargs):
        content_type = request.content_type or ""
        if "application/json" in content_type:
            try:
                data = json.loads(request.body)
                action = data.get("action", "move")
            except json.JSONDecodeError:
                return JsonResponse({"error": "Ungültiges JSON."}, status=400)

            if action == "move":
                return self._move_task(data)
            return JsonResponse({"error": "Unknown action"}, status=400)

        action = request.POST.get("action")

        if action == "quick_add":
            if not self.membership.has_permission("tasks.create"):
                return JsonResponse({"error": "Keine Berechtigung."}, status=403)
            return self._quick_add(request)
        if action == "update_status":
            return self._update_status(request)
        if action == "toggle_complete":
            return self._toggle_complete(request)

        return JsonResponse({"error": "Unknown action"}, status=400)

    @staticmethod
    def _abgelehnt(ergebnis: Ergebnis) -> JsonResponse:
        """Antwort wie bisher: fehlendes Recht und fremde Aufgaben 403, ungültige Angaben 400."""
        status = ergebnis.problem.status if ergebnis.problem else 400
        if status in (403, 404):
            return JsonResponse({"error": "Keine Berechtigung."}, status=403)
        if status == 422:
            return JsonResponse({"error": "Ungültige Anfrage."}, status=400)
        return JsonResponse({"error": ergebnis.meldung}, status=status)

    def _move_task(self, data):
        task_id = data.get("task_id")
        new_status = data.get("status")
        if not task_id or not new_status:
            return JsonResponse({"error": "task_id und status erforderlich."}, status=400)
        get_object_or_404(Task, id=task_id, organization=self.organization)
        inhalt = {"task": str(task_id), "status": new_status, "position": data.get("position", 0)}
        ergebnis = ausfuehren(self.request, VERSCHIEBEN, inhalt)
        if not ergebnis.ok or ergebnis.quittung is None:
            if ergebnis.problem is not None and ergebnis.problem.status == 422:
                logger.warning("[Tasks] Invalid move request")
            return self._abgelehnt(ergebnis)
        quittung = ergebnis.quittung
        return JsonResponse(
            {
                "success": True,
                "task_id": quittung.reference,
                "status": quittung.data["status"],
                "is_completed": quittung.data["is_completed"],
            }
        )

    def _quick_add(self, request):
        inhalt = anfrage.schnelle_aufgabe(request.POST)
        if not inhalt["title"]:
            return JsonResponse({"error": "Title required"}, status=400)
        ergebnis = ausfuehren(request, ANLEGEN, inhalt)
        if not ergebnis.ok or ergebnis.quittung is None:
            return self._abgelehnt(ergebnis)
        task = selectors.find_card(self.organization, ergebnis.quittung.aggregate_id)

        if self.is_htmx:
            context = {"task": task, "organization": self.organization}
            # Das Board im neuen Erscheinungsbild fordert seine Karten an (hx-headers, Issue #951)
            karte = "work/tasks/neu/_karte.html" if fragment_neu(request) else "work/tasks/_card.html"
            card_html = render_to_string(karte, context, request=request)
            counts = selectors.column_counts(self.organization)
            counts_html = render_to_string("work/tasks/_column_counts_oob.html", counts, request=request)
            response = HttpResponse(card_html + counts_html)
            response["HX-Trigger"] = json.dumps({"show-toast": {"message": "Aufgabe erstellt.", "type": "success"}})
            return response

        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse(
                {
                    "success": True,
                    "task": {
                        "id": str(task.id),
                        "title": task.title,
                        "status": task.status,
                        "priority": task.priority,
                    },
                }
            )

        messages.success(request, "Aufgabe erstellt.")
        return redirect("work:tasks", org_slug=self.organization.slug)

    def _update_status(self, request):
        task = get_object_or_404(Task, id=request.POST.get("task_id"), organization=self.organization)
        new_status = request.POST.get("status")
        ergebnis = ausfuehren(request, STATUS_AENDERN, {"task": str(task.pk), "status": new_status})
        if not ergebnis.ok:
            if ergebnis.problem is not None and ergebnis.problem.status == 422:
                return JsonResponse({"error": "Ungültiger Status."}, status=400)
            return self._abgelehnt(ergebnis)
        return JsonResponse({"success": True})

    def _toggle_complete(self, request):
        task = get_object_or_404(Task, id=request.POST.get("task_id"), organization=self.organization)
        # Wie bisher auf dem Board (Sitzungsvorbereitung): wieder offen in „Zu erledigen“, ohne Verlauf
        inhalt = {"task": str(task.pk), "reopen_status": "todo", "record_activity": False}
        ergebnis = ausfuehren(request, ERLEDIGEN, inhalt)
        if not ergebnis.ok or ergebnis.quittung is None:
            return self._abgelehnt(ergebnis)
        return JsonResponse(
            {
                "success": True,
                "is_completed": ergebnis.quittung.data["is_completed"],
                "status": ergebnis.quittung.data["status"],
            }
        )
