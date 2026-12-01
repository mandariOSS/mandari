# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Aufgaben-Export und Datei-Import für das Work-Modul (Issue #7).

Die Formate, Validierung und Duplikat-Regel liegen in
``apps.work.tasks.export_service`` und ``apps.work.tasks.import_service``;
die Views reichen Upload bzw. Format durch und formen die Antwort. Geschrieben wird nur
über den Befehl ``work.task.import`` (``apps.work.befehle.aufgaben``); die Vorschau
(``dry_run``) liest nur.
"""

import logging

from django.core.exceptions import ValidationError
from django.http import HttpResponse, JsonResponse
from django.views.generic import View

from apps.common.mixins import WorkViewMixin
from apps.common.uploads import DATA, validate_upload
from apps.work.befehle import ausfuehren
from apps.work.befehle.aufgaben import IMPORTIEREN

from .. import export_service, import_service

logger = logging.getLogger(__name__)


class TaskExportView(WorkViewMixin, View):
    """Export der sichtbaren Aufgaben als CSV, JSON oder XML (Download)."""

    permission_required = "tasks.view"

    def get(self, request, *args, **kwargs):
        export_format = (request.GET.get("format") or "csv").lower()
        try:
            content, content_type, filename = export_service.export_tasks(
                self.organization, self.membership, export_format
            )
        except export_service.UnknownExportFormatError:
            return JsonResponse({"error": "Unbekanntes Format. Erlaubt: csv, json, xml."}, status=400)

        response = HttpResponse(content, content_type=content_type)
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response


class TaskFileImportView(WorkViewMixin, View):
    """
    Datei-Import von Aufgaben (CSV, JSON, XML).

    POST mit multipart "file". Mit dry_run=1 wird nur validiert und ein
    Vorschau-Bericht zurückgegeben, ohne Daten zu schreiben.
    """

    permission_required = "tasks.create"

    def post(self, request, *args, **kwargs):
        upload = request.FILES.get("file")
        if not upload:
            return JsonResponse({"error": "Keine Datei übermittelt."}, status=400)
        try:
            validate_upload(
                upload, allowed=DATA, max_bytes=import_service.MAX_IMPORT_FILE_SIZE, bezeichnung="Importdatei"
            )
        except ValidationError as exc:
            return JsonResponse({"error": " ".join(exc.messages)}, status=400)

        raw = upload.read()
        try:
            file_format, rows = import_service.parse_upload(upload.name or "", raw)
        except import_service.TaskImportError as exc:
            # Nur die kuratierte Meldung der eigenen Ausnahme, keine Fremdausnahme
            # und kein Stack-Trace – siehe Klassendoku von TaskImportError.
            return JsonResponse({"error": str(exc)}, status=400)

        dry_run = request.POST.get("dry_run") in ("1", "true")
        # Bericht für die Antwort (Fehler, Hinweise, Vorschau der Titel); er schreibt nichts
        summary = import_service.classify_rows(self.organization, self.membership, rows).summary()
        if not dry_run:
            inhalt = {"filename": upload.name or "", "content": raw.decode("utf-8-sig")}
            ergebnis = ausfuehren(request, IMPORTIEREN, inhalt)
            if not ergebnis.ok or ergebnis.quittung is None:
                return JsonResponse({"error": ergebnis.meldung}, status=400)
            # Gezählt ist, was der Befehl geschrieben hat (er prüft das Bearbeitungsrecht noch einmal)
            for zahl in ("total", "created", "updated", "skipped", "failed"):
                summary[zahl] = ergebnis.quittung.data[zahl]

        return JsonResponse({"success": True, "dry_run": dry_run, "format": file_format, "report": summary})
