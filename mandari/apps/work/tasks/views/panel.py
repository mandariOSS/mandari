# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Slide-over-Panel einer Aufgabe (HTMX-Fragmente) und zentrale Aktions-View.

Das Panel liest über ``apps.work.tasks.selectors``; jede Aktion ist ein Befehl aus ``apps.work.befehle.aufgaben``.
Die View liest nur die Anfrage, ruft den Befehl und zeichnet die Fragmente.
"""

import json
import logging

from django.core.exceptions import PermissionDenied
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.template.loader import render_to_string
from django.utils.html import format_html
from django.views.generic import TemplateView, View

from apps.common.mixins import WorkViewMixin
from apps.work.befehle import aufgaben, ausfuehren, formulare
from apps.work.e2e import dienste as e2e_dienste
from apps.work.files import attachment_response
from apps.work.rahmen import fragment_neu
from hub.commands import Ergebnis

from .. import anfrage, selectors, services
from ..forms import WEITERE_STAND, TaskChecklistItemForm, TaskPanelForm
from ..models import TaskAttachment, TaskChecklistItem, TaskLabel

logger = logging.getLogger(__name__)


def panel_context(task, organization, membership) -> dict:
    """Gemeinsamer Template-Kontext für ``work/tasks/_panel.html``."""
    can_edit = services.can_edit_task(task, membership)
    context = {
        "task": task,
        "can_edit": can_edit,
        "organization": organization,
        "membership": membership,
        "checklist_items": task.checklist_items.all(),
        "attachments": task.attachments.all(),
        "activities": selectors.task_activities(task),
        "available_labels": selectors.labels_nach_name(organization),
        "task_label_ids": selectors.task_label_ids(task),
        # Labels anlegen und löschen: Label-Verwaltung der Organisation (Issue #585)
        "can_manage_labels": membership.has_permission("tasks.manage"),
        "checklist_form": TaskChecklistItemForm(),
        "shared_members": selectors.task_shares(task),
        # Ende-zu-Ende verschlüsselte Kommentare (Issue #1697): Eingabefeld verschlüsselt im Browser
        "e2e_aktiv": e2e_dienste.ist_aktiv(organization),
    }
    if can_edit:
        context["form"] = TaskPanelForm(instance=task, organization=organization)
    return context


# Panel im neuen Erscheinungsbild (Issue #951): Das neue Board fordert seine Fragmente mit dem Kopf
# ``X-Work-Gestaltung: neu`` an (apps.work.rahmen.fragment_neu); ohne Kopf bleibt die bisherige Fassung.
PANEL_VORLAGEN = {
    "panel": ("work/tasks/_panel.html", "work/tasks/neu/_panel.html"),
    "checkliste": ("work/tasks/_panel_checklist.html", "work/tasks/neu/_panel_checkliste.html"),
    "anhaenge": ("work/tasks/_panel_attachments.html", "work/tasks/neu/_panel_anhaenge.html"),
    "labels": ("work/tasks/_panel_labels.html", "work/tasks/neu/_panel_labels.html"),
    "aktivitaet": ("work/tasks/_panel_activity.html", "work/tasks/neu/_panel_aktivitaet.html"),
}


def panel_vorlage(request, teil: str) -> str:
    """Vorlage eines Panel-Teils in der Fassung, die das anfragende Board zeigt."""
    bisher, neu = PANEL_VORLAGEN[teil]
    return neu if fragment_neu(request) else bisher


def oob_activity(html: str) -> str:
    """Aktivitätsbereich als Out-of-band-Swap verpacken."""
    return f'<div id="panel-activity" hx-swap-oob="innerHTML:#panel-activity">{html}</div>'


class TaskPanelView(WorkViewMixin, TemplateView):
    """Panel view for a task (HTMX fragment). Inline-editable when can_edit."""

    template_name = "work/tasks/_panel.html"
    permission_required = "tasks.view"

    def get_template_names(self):
        return [panel_vorlage(self.request, "panel")]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        task = get_object_or_404(selectors.panel_queryset(self.organization), id=kwargs.get("task_id"))
        # Sichtbarkeit prüfen: private/geteilte Aufgaben dürfen nur von
        # Zugriffsberechtigten geöffnet werden (die Listenansicht blendet sie
        # aus - das Panel muss dieselbe Grenze ziehen).
        if not task.can_access(self.membership):
            raise PermissionDenied("Kein Zugriff auf diese Aufgabe.")
        context.update(panel_context(task, self.organization, self.membership))
        return context


class TaskAttachmentDownloadView(WorkViewMixin, View):
    """
    Anhang einer Aufgabe herunterladen.

    Anhänge gehen nicht über ``/media/`` hinaus (apps/work/files.py), sondern nur hier – mit
    derselben Grenze wie das Panel: Organisation und Zugriff auf die Aufgabe (private und
    geteilte Aufgaben nur für Beteiligte).
    """

    permission_required = "tasks.view"

    def get(self, request, *args, **kwargs):
        task = get_object_or_404(selectors.tasks_for_organization(self.organization), id=kwargs["task_id"])
        if not task.can_access(self.membership):
            raise PermissionDenied("Kein Zugriff auf diese Aufgabe.")
        attachment = get_object_or_404(TaskAttachment, id=kwargs["attachment_id"], task=task)
        # Mit ``?vorschau`` öffnen PDF und Bilder im Browser, alles andere bleibt ein Download
        return attachment_response(attachment.file, attachment.filename, allow_pdf_inline="vorschau" in request.GET)


class TaskPanelActionView(WorkViewMixin, View):
    """Central POST handler for all panel actions."""

    permission_required = "tasks.view"

    # ----- Rendering -------------------------------------------------------

    def _render(self, template: str, context: dict) -> str:
        return render_to_string(template, context, request=self.request)

    def _render_panel(self, task, form=None, autosave_abgelehnt=False):
        context = panel_context(task, self.organization, self.membership)
        if form is not None:
            context["form"] = form
        # Automatisches Speichern abgelehnt: Das neu gezeichnete Panel zeigt „Nicht gespeichert“ (#854)
        context["autosave_abgelehnt"] = autosave_abgelehnt
        return self._render(panel_vorlage(self.request, "panel"), context)

    def _render_oob_card(self, task):
        task = selectors.reload_for_card(task)
        # Das Board im neuen Erscheinungsbild fordert seine Karten an (hx-headers, Issue #951)
        vorlage = "work/tasks/neu/_karte_oob.html" if fragment_neu(self.request) else "work/tasks/_card_oob.html"
        return self._render(vorlage, {"task": task, "organization": self.organization})

    def _render_oob_counts(self):
        return self._render("work/tasks/_column_counts_oob.html", selectors.column_counts(self.organization))

    def _render_checklist(self, task):
        context = {
            "task": task,
            "checklist_items": task.checklist_items.all(),
            "checklist_form": TaskChecklistItemForm(),
            "can_edit": True,
            "organization": self.organization,
        }
        return self._render(panel_vorlage(self.request, "checkliste"), context)

    def _render_attachments(self, task):
        context = {
            "task": task,
            "attachments": task.attachments.all(),
            "can_edit": True,
            "organization": self.organization,
        }
        return self._render(panel_vorlage(self.request, "anhaenge"), context)

    def _render_labels(self, task):
        context = {
            "task": task,
            "available_labels": selectors.labels_nach_name(self.organization),
            "task_label_ids": selectors.task_label_ids(task),
            "can_edit": True,
            "can_manage_labels": self.membership.has_permission("tasks.manage"),
            "organization": self.organization,
        }
        return self._render(panel_vorlage(self.request, "labels"), context)

    def _render_activity(self, task):
        context = {"task": task, "activities": selectors.task_activities(task), "organization": self.organization}
        return self._render(panel_vorlage(self.request, "aktivitaet"), context)

    def _make_response(self, html, toast_message, toast_type="success"):
        response = HttpResponse(html)
        response["HX-Trigger"] = json.dumps({"show-toast": {"message": toast_message, "type": toast_type}})
        return response

    def _full_panel_response(self, task, toast_message):
        """Panel neu rendern plus OOB-Karte und -Zähler."""
        task = selectors.reload_for_panel(task)
        html = self._render_panel(task) + self._render_oob_card(task) + self._render_oob_counts()
        return self._make_response(html, toast_message)

    # ----- Dispatch --------------------------------------------------------

    ACTIONS = {
        "update": "_handle_update",
        "save": "_handle_save",
        "add_comment": "_handle_add_comment",
        "add_encrypted_comment": "_handle_add_encrypted_comment",
        "toggle_complete": "_handle_toggle_complete",
        "delete": "_handle_delete",
        "upload_attachment": "_handle_upload_attachment",
        "delete_attachment": "_handle_delete_attachment",
        "add_checklist_item": "_handle_add_checklist_item",
        "toggle_checklist_item": "_handle_toggle_checklist_item",
        "delete_checklist_item": "_handle_delete_checklist_item",
        "toggle_label": "_handle_toggle_label",
        "reorder_checklist": "_handle_reorder_checklist",
    }
    # Aktionen, die auch ohne Bearbeitungsrecht erlaubt sind (nur Zugriff nötig)
    READ_ACTIONS = {"add_comment", "add_encrypted_comment"}

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        task = get_object_or_404(selectors.tasks_for_organization(self.organization), id=kwargs.get("task_id"))

        # Zugriffsgrenze wie in der Listenansicht: ohne can_access keine Aktion
        # (schützt insb. add_comment auf privaten/fremden Aufgaben).
        if not task.can_access(self.membership):
            return HttpResponse(status=403)

        handler_name = self.ACTIONS.get(action or "")
        if handler_name is None:
            return HttpResponse(status=400)
        if action not in self.READ_ACTIONS and not services.can_edit_task(task, self.membership):
            if action == "reorder_checklist":
                return JsonResponse({"error": "Keine Berechtigung."}, status=403)
            return HttpResponse(status=403)
        return getattr(self, handler_name)(request, task)

    # ----- Befehle ----------------------------------------------------------

    def _befehl(self, name: str, inhalt: dict, anlagen: dict | None = None) -> Ergebnis:
        return ausfuehren(self.request, name, inhalt, anlagen=anlagen)

    @staticmethod
    def _abgelehnt(ergebnis: Ergebnis, status: int = 400) -> HttpResponse:
        """Ablehnung als leere Antwort wie bisher: Recht 403, sonst ``status`` (ungültige Angaben)."""
        problem = ergebnis.problem
        return HttpResponse(status=403 if problem is not None and problem.status in (403, 404) else status)

    @staticmethod
    def _verwehrt(ergebnis: Ergebnis) -> bool:
        return ergebnis.problem is not None and ergebnis.problem.status in (403, 404)

    # ----- Formular --------------------------------------------------------

    def _abgelehntes_formular(self, request, task, ergebnis: Ergebnis) -> TaskPanelForm:
        """Gesendetes Formular mit den Fehlern des Befehls, für das neu gezeichnete Panel."""
        form = TaskPanelForm(request.POST, instance=task, organization=self.organization)
        formulare.ins_formular(form, ergebnis, aufgaben.ZUM_FORMULAR)
        return form

    @staticmethod
    def _oob_weitere_stand(ergebnis: Ergebnis) -> str:
        """
        Stand der weiteren Zuständigen im Panel nachziehen. Das Formular bleibt nach dem automatischen Speichern stehen
        (hx-swap=none); sein verstecktes Feld nennt danach, was aus seiner Auswahl gespeichert ist (Quittung des
        Befehls), damit das nächste Speichern wieder nur den Unterschied anwendet. Nicht die ganze Auswahl: Wer
        angekreuzt und zugleich zugewiesen ist, steht nicht unter den weiteren Zuständigen und muss nach einem Wechsel
        der Zuweisung wieder dazukommen. Auch nicht der Bestand der Datenbank: Was andere inzwischen ergänzt haben,
        kennt dieses Panel nicht.
        """
        gespeichert = ergebnis.quittung.data.get("additional_assignees") if ergebnis.quittung else None
        if gespeichert is None:
            return ""
        return format_html(
            '<input type="hidden" id="weitere-zustaendige-stand" name="{}" value="{}" hx-swap-oob="true">',
            WEITERE_STAND,
            ",".join(gespeichert),
        )

    def _handle_update(self, request, task):
        """Auto-save: hx-swap=none, only OOB card + counts."""
        ergebnis = self._befehl(aufgaben.AENDERN, anfrage.panel(request.POST, task))
        if ergebnis.ok:
            return HttpResponse(
                self._render_oob_card(task) + self._render_oob_counts() + self._oob_weitere_stand(ergebnis)
            )
        if self._verwehrt(ergebnis):
            return self._abgelehnt(ergebnis)
        # Ungültig (z. B. Titel nur aus Leerzeichen): Panel mit markierten Feldern neu zeichnen. Status 422, damit das
        # automatische Speichern als gescheitert gilt und kein Haken erscheint; frontend/js/htmx-setup.ts zeichnet 422
        # dieser Formulare trotzdem ein. Den Hinweis zeigt das Panel selbst, ohne zusätzlichen Toast (#854).
        task = selectors.reload_for_panel(task)
        form = self._abgelehntes_formular(request, task, ergebnis)
        response = HttpResponse(self._render_panel(task, form=form, autosave_abgelehnt=True), status=422)
        response["HX-Reswap"] = "innerHTML"
        response["HX-Retarget"] = "#task-panel-container"
        return response

    def _handle_save(self, request, task):
        """Explicit save button: re-render full panel."""
        ergebnis = self._befehl(aufgaben.AENDERN, anfrage.panel(request.POST, task))
        if ergebnis.ok:
            return self._full_panel_response(task, "Gespeichert.")
        if self._verwehrt(ergebnis):
            return self._abgelehnt(ergebnis)
        task = selectors.reload_for_panel(task)
        html = self._render_panel(task, form=self._abgelehntes_formular(request, task, ergebnis))
        return self._make_response(html, "Fehler beim Speichern.", "error")

    # ----- Kommentar, Status, Löschen ----------------------------------------

    def _handle_add_comment(self, request, task):
        content = request.POST.get("content", "").strip()
        if not content:
            return HttpResponse(status=400)
        ergebnis = self._befehl(aufgaben.KOMMENTIEREN, {"task": str(task.pk), "content": content})
        if not ergebnis.ok:
            return self._abgelehnt(ergebnis)
        return self._make_response(self._render_activity(task), "Kommentar hinzugefügt.")

    def _handle_add_encrypted_comment(self, request, task):
        """Ende-zu-Ende verschlüsselter Kommentar (Issue #1697): nur Chiffrat aus dem Browser, Kennung vom Browser."""
        felder = request.POST.dict()
        inhalt = {
            "task": str(task.pk),
            "comment": felder.pop("comment", "").strip(),
            "ciphertext": felder.pop("ciphertext", ""),
        }
        ergebnis = self._befehl(aufgaben.VERSCHLUESSELT_KOMMENTIEREN, inhalt)
        if not ergebnis.ok:
            return self._make_response(self._render_activity(task), ergebnis.meldung, "error")
        return self._make_response(self._render_activity(task), "Kommentar verschlüsselt gespeichert.")

    def _handle_toggle_complete(self, request, task):
        ergebnis = self._befehl(aufgaben.ERLEDIGEN, {"task": str(task.pk), "reopen_status": "in_progress"})
        if not ergebnis.ok or ergebnis.quittung is None:
            return self._abgelehnt(ergebnis)
        erledigt = ergebnis.quittung.data["is_completed"]
        return self._full_panel_response(
            task, "Aufgabe als erledigt markiert." if erledigt else "Aufgabe wieder geöffnet."
        )

    def _handle_delete(self, request, task):
        task_id = task.id
        card_id = f"task-card-{task_id}"
        ergebnis = self._befehl(aufgaben.LOESCHEN, {"task": str(task_id)})
        if not ergebnis.ok:
            return self._abgelehnt(ergebnis)

        oob_delete = f'<div id="{card_id}" hx-swap-oob="delete"></div>'
        response = HttpResponse(oob_delete + self._render_oob_counts())
        response["HX-Trigger"] = json.dumps(
            {
                "show-toast": {"message": "Aufgabe gelöscht.", "type": "success"},
                "taskDeleted": {"taskId": str(task_id)},
            }
        )
        return response

    # ----- Anhänge -----------------------------------------------------------

    def _handle_upload_attachment(self, request, task):
        uploaded = request.FILES.get("file")
        if uploaded is None:
            return self._make_response("", "Fehler beim Hochladen.", "error")
        angaben, anlagen = formulare.anlagen([uploaded])
        ergebnis = self._befehl(aufgaben.ANHANG_HOCHLADEN, {"task": str(task.pk), "file": angaben[0]}, anlagen)
        if ergebnis.ok:
            html = self._render_attachments(task) + oob_activity(self._render_activity(task))
            return self._make_response(html, f'"{uploaded.name}" hochgeladen.')
        if self._verwehrt(ergebnis):
            return self._abgelehnt(ergebnis)
        return self._make_response("", "Fehler beim Hochladen.", "error")

    def _handle_delete_attachment(self, request, task):
        attachment = get_object_or_404(TaskAttachment, id=request.POST.get("attachment_id"), task=task)
        filename = attachment.filename
        ergebnis = self._befehl(aufgaben.ANHANG_ENTFERNEN, {"task_attachment": str(attachment.pk)})
        if not ergebnis.ok:
            return self._abgelehnt(ergebnis)
        html = self._render_attachments(task) + oob_activity(self._render_activity(task))
        return self._make_response(html, f'"{filename}" entfernt.')

    # ----- Checkliste --------------------------------------------------------

    def _handle_add_checklist_item(self, request, task):
        inhalt = {"task": str(task.pk), "title": str(request.POST.get("title", "")).strip()}
        ergebnis = self._befehl(aufgaben.PUNKT_ANLEGEN, inhalt)
        if not ergebnis.ok:
            return self._abgelehnt(ergebnis)
        # OOB card update for checklist progress
        html = self._render_checklist(task) + oob_activity(self._render_activity(task)) + self._render_oob_card(task)
        return self._make_response(html, "Punkt hinzugefügt.")

    def _handle_toggle_checklist_item(self, request, task):
        item = get_object_or_404(TaskChecklistItem, id=request.POST.get("item_id"), task=task)
        ergebnis = self._befehl(aufgaben.PUNKT_ABHAKEN, {"task_checklist_item": str(item.pk)})
        if not ergebnis.ok:
            return self._abgelehnt(ergebnis)
        return HttpResponse(self._render_checklist(task) + self._render_oob_card(task))

    def _handle_delete_checklist_item(self, request, task):
        item = get_object_or_404(TaskChecklistItem, id=request.POST.get("item_id"), task=task)
        ergebnis = self._befehl(aufgaben.PUNKT_LOESCHEN, {"task_checklist_item": str(item.pk)})
        if not ergebnis.ok:
            return self._abgelehnt(ergebnis)
        return HttpResponse(self._render_checklist(task) + self._render_oob_card(task))

    def _handle_reorder_checklist(self, request, task):
        try:
            order = json.loads(request.POST.get("order", "[]"))
        except json.JSONDecodeError:
            return JsonResponse({"error": "Ungültige Daten."}, status=400)
        ergebnis = self._befehl(aufgaben.PUNKTE_ORDNEN, {"task": str(task.pk), "order": order})
        if not ergebnis.ok:
            if self._verwehrt(ergebnis):
                return JsonResponse({"error": "Keine Berechtigung."}, status=403)
            return JsonResponse({"error": "Ungültige Daten."}, status=400)
        return JsonResponse({"success": True})

    # ----- Labels ------------------------------------------------------------

    def _handle_toggle_label(self, request, task):
        label = get_object_or_404(TaskLabel, id=request.POST.get("label_id"), organization=self.organization)
        ergebnis = self._befehl(aufgaben.LABEL_UMSCHALTEN, {"task": str(task.pk), "label": str(label.pk)})
        if not ergebnis.ok:
            return self._abgelehnt(ergebnis)
        html = self._render_labels(task) + self._render_oob_card(task) + oob_activity(self._render_activity(task))
        return HttpResponse(html)
