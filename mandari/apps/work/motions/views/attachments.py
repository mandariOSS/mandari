# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anhänge im Dokument-Editor: hochladen, umbenennen, entfernen (Issue #584).

Rechte nach der Dokumentregel: ``motions.edit`` und ``Motion.can_edit`` (Schreibstufe ohne
Status-Sperre – die Sperre betrifft nur den Inhalt). Gäste bearbeiten keine Anhänge. Antwort
ist das Fragment ``partials/_attachments.html`` (HTMX) bzw. eine Weiterleitung in den Editor.
Der Download läuft über ``MotionDocumentDownloadView`` (``can_access``).

Die Views lesen nur das Formular und senden die Befehle ``work.document_attachment.create``, ``.rename`` und
``.delete`` (``apps/work/befehle/antrag_dateien.py``, Issue #1590). Dateien, die Typ oder Größe nicht erfüllen, lässt
die Seite mit Grund weg und sendet nur die übrigen; der Befehl prüft mit derselben Regel.
"""

from __future__ import annotations

from typing import Any

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View

from apps.common.mixins import WorkViewMixin
from apps.work.befehle import antrag_dateien, ausfuehren, formulare

from .. import attachments
from ..models import Motion, MotionDocument


class _AttachmentViewMixin(WorkViewMixin):
    permission_required = "motions.edit"

    def _motion(self, motion_id: Any) -> Motion:
        motion = get_object_or_404(Motion, id=motion_id, organization=self.organization)
        if not motion.can_edit(self.membership):
            raise PermissionDenied("Kein Zugriff auf dieses Dokument.")
        return motion

    def _respond(self, request: HttpRequest, motion: Motion, errors: list[str], notice: str = "") -> HttpResponse:
        if self.is_htmx or request.headers.get("x-requested-with") == "XMLHttpRequest":
            return render(
                request,
                "work/motions/partials/_attachments.html",
                {
                    "organization": self.organization,
                    "motion": motion,
                    "documents": motion.documents.all(),
                    "can_edit_attachments": True,
                    "attachment_errors": errors,
                    "attachment_notice": notice,
                    "attachment_accept": attachments.ACCEPT,
                    "attachment_max_mb": attachments.ATTACHMENT_MAX_BYTES // (1024 * 1024),
                },
            )
        for error in errors:
            messages.error(request, error)
        if notice:
            messages.success(request, notice)
        return redirect("work:document_editor", org_slug=motion.organization.slug, motion_id=motion.id)


class MotionDocumentUploadView(_AttachmentViewMixin, View):
    """Eine oder mehrere Dateien an ein Dokument hängen (Befehl ``work.document_attachment.create``)."""

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        motion = self._motion(kwargs.get("motion_id"))
        files = request.FILES.getlist("file")
        if not files:
            return self._respond(request, motion, ["Bitte eine Datei auswählen."])
        errors: list[str] = []
        geeignet = []
        for upload in files:
            grund = attachments.pruefen(upload)
            if grund:
                errors.append(f"„{attachments.anzeigename(upload)}“: {grund}")
            else:
                geeignet.append(upload)
        if not geeignet:
            return self._respond(request, motion, errors)

        angaben, anlagen = formulare.anlagen(geeignet)
        inhalt = {"document": str(motion.pk), "files": angaben}
        ergebnis = ausfuehren(request, antrag_dateien.ANHAENGEN, inhalt, anlagen=anlagen)
        if not ergebnis.ok or ergebnis.quittung is None:
            return self._respond(request, motion, [*errors, ergebnis.meldung])
        daten = ergebnis.quittung.data
        for stelle in daten.get("over_limit", []):
            errors.append(f"„{attachments.anzeigename(geeignet[stelle])}“: {attachments.zu_viele()}")
        angelegt = len(daten.get("attachments", []))
        notice = ""
        if angelegt:
            notice = "Anhang hinzugefügt." if angelegt == 1 else f"{angelegt} Anhänge hinzugefügt."
        return self._respond(request, motion, errors, notice)


class MotionDocumentRenameView(_AttachmentViewMixin, View):
    """Anzeigenamen eines Anhangs ändern, die Endung bleibt (Befehl ``work.document_attachment.rename``)."""

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        motion = self._motion(kwargs.get("motion_id"))
        document = get_object_or_404(MotionDocument, id=kwargs.get("document_id"), motion=motion)
        inhalt = {"document_attachment": str(document.pk), "filename": request.POST.get("filename", "")[:255]}
        ergebnis = ausfuehren(request, antrag_dateien.UMBENENNEN, inhalt)
        if not ergebnis.ok:
            return self._respond(request, motion, [ergebnis.meldung])
        return self._respond(request, motion, [], "Anhang umbenannt.")


class MotionDocumentDeleteView(_AttachmentViewMixin, View):
    """Anhang entfernen, die Datei im Speicher nach dem Festschreiben (Befehl ``work.document_attachment.delete``)."""

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        motion = self._motion(kwargs.get("motion_id"))
        document = get_object_or_404(MotionDocument, id=kwargs.get("document_id"), motion=motion)
        ergebnis = ausfuehren(request, antrag_dateien.ENTFERNEN, {"document_attachment": str(document.pk)})
        if not ergebnis.ok:
            return self._respond(request, motion, [ergebnis.meldung])
        return self._respond(request, motion, [], "Anhang entfernt.")
