# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Profil: Daten & Datenschutz (DSGVO-Export, Sitzungen, Kontolöschung).

Export anstoßen und löschen sowie das Verlassen der Organisation sind Befehle (``apps/work/befehle/datenschutz.py``,
Issue #1590).
"""

from django.contrib import messages
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from apps.accounts import bestaetigung
from apps.common.mixins import WorkViewMixin
from apps.work.befehle import ausfuehren, datenschutz
from hub.commands import Ergebnis

from .. import selectors


def _export_payload(export, organization) -> dict:
    """Ein Export als JSON-Objekt: Statusabfrage und Startdaten der Seite (json_script) teilen sich das Format."""
    download_url = (
        reverse("work:export_download", kwargs={"org_slug": organization.slug, "export_id": export.id})
        if export.is_ready
        else None
    )
    return {
        "id": str(export.id),
        "status": export.status,
        "format": export.export_format,
        "file_size": export.file_size,
        "file_size_human": export.file_size_human,
        "is_ready": export.is_ready,
        "is_in_progress": export.is_in_progress,
        "download_url": download_url,
        "error_message": export.error_message,
        "created_at": export.created_at.isoformat() if export.created_at else None,
        "completed_at": export.completed_at.isoformat() if export.completed_at else None,
    }


class ProfileDataPrivacyView(WorkViewMixin, TemplateView):
    """DSGVO data export, activity log, and account deletion."""

    template_name = "work/profile/neu/daten.html"
    permission_required = "dashboard.view"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_tab"] = "data"
        context["recent_sessions"] = selectors.recent_sessions(self.request.user)
        context["is_owner"] = self.organization.owner == self.request.user
        context["exports"] = selectors.recent_exports(self.organization, self.membership)
        context["exports_data"] = [_export_payload(export, self.organization) for export in context["exports"]]
        context["has_active_export"] = selectors.has_active_export(self.organization, self.membership)
        return context

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        if action == "export_data":
            ergebnis = export_anstossen(request, request.POST.get("format", "json"))
            if ergebnis.ok:
                messages.success(request, "Ihr Datenexport wird erstellt. Sie können die Datei in Kürze herunterladen.")
        elif action == "request_deletion":
            inhalt = {"password": request.POST.get("password", "")}
            ergebnis = ausfuehren(request, datenschutz.AUSTRETEN, inhalt)
            if ergebnis.ok:
                messages.success(
                    request,
                    "Ihre Mitgliedschaft wurde deaktiviert. Kontaktieren Sie den Support für eine vollständige "
                    "Kontolöschung.",
                )
                return redirect("work:dashboard", org_slug=self.organization.slug)
            messages.error(request, ergebnis.meldung)
        return redirect("work:profile_data", org_slug=self.organization.slug)


def export_anstossen(request, export_format: str) -> Ergebnis:
    """
    Export der eigenen Daten als Befehl (Profil und Auslauf-Seite); ein laufender Export ist ein Hinweis, andere
    Ablehnungen ein Fehler. Die Meldung bei Erfolg zeigt die Seite.
    """
    if export_format not in ("json", "pdf"):
        export_format = "json"
    ergebnis = ausfuehren(request, datenschutz.EXPORT, {"format": export_format})
    if ergebnis.problem is not None and ergebnis.problem.kind == datenschutz.EXPORT_LAEUFT:
        messages.info(request, ergebnis.meldung)
    elif not ergebnis.ok:
        messages.error(request, ergebnis.meldung)
    return ergebnis


class DataExportStatusView(WorkViewMixin, View):
    """JSON API for polling export status."""

    permission_required = "dashboard.view"

    def get(self, request, *args, **kwargs):
        export = selectors.get_export_or_404(self.organization, self.membership, kwargs["export_id"])
        return JsonResponse(_export_payload(export, self.organization))


def export_file_response(organization, membership, export_id) -> HttpResponse:
    """
    Fertige Exportdatei der eigenen Mitgliedschaft ausliefern – der einzige Weg zu ``exports/`` (Profil und
    Auslauf-Seite, Issue #1237). Fremde oder unfertige Exporte: 404.
    """
    export = selectors.get_export_or_404(organization, membership, export_id, status="completed")
    file_path = export.get_absolute_path()
    if not file_path or not file_path.exists():
        raise Http404("Exportdatei nicht gefunden.")

    content_type = "application/pdf" if export.export_format == "pdf" else "application/json; charset=utf-8"
    filename = f"mandari-datenexport-{timezone.localtime(export.created_at).strftime('%Y%m%d')}.{export.export_format}"
    response = HttpResponse(file_path.read_bytes(), content_type=content_type)
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


class DataExportDownloadView(WorkViewMixin, View):
    """Exportdatei der eigenen Mitgliedschaft ausliefern (:func:`export_file_response`)."""

    permission_required = "dashboard.view"

    def get(self, request, *args, **kwargs):
        # Alle eigenen Daten in einer Datei: nicht für jemanden, der nur die offene Sitzung vorfindet (#1885)
        bestaetigung.verlangen(request)
        return export_file_response(self.organization, self.membership, kwargs["export_id"])


class DataExportDeleteView(WorkViewMixin, View):
    """Delete an export and its file."""

    permission_required = "dashboard.view"

    def post(self, request, *args, **kwargs):
        export = selectors.get_export_or_404(self.organization, self.membership, kwargs["export_id"])
        ergebnis = ausfuehren(request, datenschutz.EXPORT_LOESCHEN, {"data_export": str(export.pk)})
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            if not ergebnis.ok:
                return JsonResponse({"ok": False, "error": ergebnis.meldung}, status=ergebnis.problem.status)
            return JsonResponse({"ok": True})
        if ergebnis.ok:
            messages.success(request, "Export wurde gelöscht.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect("work:profile_data", org_slug=self.organization.slug)
