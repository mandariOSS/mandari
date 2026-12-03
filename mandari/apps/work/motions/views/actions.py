# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Motion/Antrag views for the Work module.
"""

import json
import logging
import uuid
from typing import Any

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string
from django.utils.http import content_disposition_header, url_has_allowed_host_and_scheme
from django.views.generic import TemplateView, View

logger = logging.getLogger("apps.work.motions")


from apps.common.mixins import WorkViewMixin
from apps.common.uploads import IMPORTABLE_DOCUMENTS, MB
from apps.work.befehle import antraege, antrag_dateien, antrag_details, ausfuehren, formulare
from apps.work.rahmen import NeueVorlageMixin

from .. import freigaben, references, vorschlaege
from ..forms import (
    AIAssistantForm,
)
from ..import_service import (
    FEHLER_TEXTE,
    IMPORT_FAILED_MESSAGE,
    IMPORT_MAX_BYTES,
    ablehnungsgrund,
    hinweis_text,
    import_ocr_max_pages,
)
from ..models import (
    Motion,
    MotionComment,
    MotionDocument,
    MotionType,
)
from ..services import MotionAIService
from ._helpers import _share_download_response, befehl_fehler, kennungen


class MotionAIAssistantView(WorkViewMixin, View):
    """API endpoint for AI assistant actions."""

    permission_required = "motions.edit"

    def post(self, request, *args, **kwargs):
        motion_ai_service = MotionAIService(organization=self.organization, user_id=request.user.id)
        if not motion_ai_service.is_available():
            return JsonResponse({"error": "AI-Service nicht verfuegbar"}, status=503)

        form = AIAssistantForm(request.POST)
        if not form.is_valid():
            return JsonResponse({"error": "Ungueltige Anfrage"}, status=400)

        action = form.cleaned_data["action"]
        if action == "ratsdaten":
            return self._ratsdaten(request, form.cleaned_data.get("instruction", ""), motion_ai_service)
        text = form.cleaned_data.get("text", "")
        instruction = form.cleaned_data.get("instruction", "")
        motion_type = form.cleaned_data.get("motion_type", "motion")
        selected_text = form.cleaned_data.get("selected_text", "")
        history = form.cleaned_data.get("history", [])

        try:
            if action == "improve":
                result = motion_ai_service.improve_text(text, instruction, motion_type)
            elif action == "check":
                result = motion_ai_service.check_formalities(text, motion_type)
            elif action == "suggest":
                result = motion_ai_service.suggest_improvements(text)
            elif action == "title":
                result = motion_ai_service.generate_title(text)
            elif action == "expand":
                result = motion_ai_service.expand_bullet_points(text, motion_type)
            elif action == "summary":
                result = motion_ai_service.generate_summary(text)
            elif action == "chat":
                result = motion_ai_service.chat_with_document(
                    document_html=text,
                    user_message=instruction,
                    selected_text=selected_text,
                    history=history,
                )
            else:
                return JsonResponse({"error": "Unbekannte Aktion"}, status=400)

            if result.success:
                quota = motion_ai_service.get_quota_status()
                # ``ai_generated`` kennzeichnet Inhalt und Vorschläge maschinenlesbar (EU AI Act Art. 50, Issue #938)
                return JsonResponse(
                    {
                        "success": True,
                        "content": result.content,
                        "ai_generated": True,
                        "suggestions": result.suggestions,
                        "tokens_used": result.total_tokens,
                        "quota": quota,
                    }
                )
            return JsonResponse({"error": result.error}, status=500)

        except Exception as e:
            logger.exception(f"[MotionAI] Action failed: {e}")
            return JsonResponse({"error": "KI-Aktion fehlgeschlagen."}, status=500)

    def _ratsdaten(self, request: Any, frage: str, dienst: MotionAIService) -> JsonResponse:
        """
        Recherche der Schreibhilfe in den öffentlichen Ratsdaten (Issue #1488, Schritt 3): dieselbe Antwort wie bei
        „Fragen an die Ratsdaten“ (``apps.work.ris.fragen``), mit Fußnoten, offenen Punkten und Belegprüfung. An den
        KI-Dienst geht nur die Frage, weder das Dokument noch die Markierung; mitgeschickter Text wird nicht gelesen.

        Antwort: ``html`` (Darstellung im KI-Bereich, vom Server maskiert wie jede Seite), ``vorschlag`` (dieselbe
        Antwort in einem Absatz mit Quellen, für einen Änderungsvorschlag der KI an der markierten Stelle, mit
        ``notiz``: Zeile „Belegprüfung“), ``einfuegen`` (Absätze mit ``[1]`` und Quellenverzeichnis mit öffentlichen
        Adressen, für den Editor bereinigt, „Direkt übernehmen“) und ``text`` (dasselbe als Text zum Kopieren). Ist
        keine Antwort möglich, steht der Grund in ``hinweis``.
        """
        from apps.work.motions import vorschlaege
        from apps.work.ris import fragen, selectors

        if not self.membership.has_permission("ris.view"):
            return JsonResponse({"error": "Ihnen fehlt das Recht, Ratsdaten zu sehen."}, status=403)
        antwort = fragen.beantworten(
            self.organization,
            self.membership,
            frage,
            selectors.primary_body(self.organization),
            zweck=fragen.SCHREIBHILFE,
        )
        inhalt: dict[str, Any] = {"success": True, "ai_generated": True, "quota": dienst.get_quota_status()}
        if antwort.hinweis:
            return JsonResponse({**inhalt, "hinweis": antwort.hinweis})
        html = render_to_string(
            "work/motions/partials/_ki_ratsdaten.html",
            {"antwort": antwort, "praefix": f"ki-{uuid.uuid4().hex[:8]}"},
            request=request,
        )
        if not antwort.absaetze:  # nur offene Punkte: nichts einzufügen
            return JsonResponse({**inhalt, "html": html, "vorschlag": "", "notiz": "", "einfuegen": "", "text": ""})
        return JsonResponse(
            {
                **inhalt,
                "html": html,
                "vorschlag": antwort.vorschlagstext(vorschlaege.VORSCHLAG_MAX),
                "notiz": f"Recherche in den Ratsdaten. {antwort.belegpruefung_text}",
                "einfuegen": antwort.editor_html(),
                "text": antwort.kopiertext(),
            }
        )


class MotionCommentView(WorkViewMixin, View):
    """API endpoint for motion comments (Befehl ``work.comment.create``)."""

    permission_required = "motions.comment"
    guest_allowed = True  # Zugriff wird share-basiert geprüft (can_comment)

    def post(self, request, *args, **kwargs):
        post = request.POST
        inhalt: dict[str, Any] = {"document": str(kwargs.get("motion_id"))}
        for feld in ("content", "selected_text"):
            if post.get(feld):
                inhalt[feld] = post[feld]
        for feld in ("selection_start", "selection_end"):
            wert = post.get(feld, "").strip()
            if wert.isascii() and wert.isdigit():
                inhalt[feld] = int(wert)
        antwort_auf = kennungen([post.get("parent", "")])
        if antwort_auf:
            inhalt["parent"] = antwort_auf[0]
        # Marke aus dem Editor für Inline-Kommentare; ohne gültige Angabe vergibt der Befehl eine neue
        marke = kennungen([post.get("mark_id", "")])
        if marke:
            inhalt["mark"] = marke[0]
        # Änderungsvorschlag (Modus „Vorschlagen“, #856), auch vom KI-Assistenten formuliert (#1584)
        if "vorschlag" in post:
            inhalt["suggestion"] = post.get("vorschlag", "")
            if post.get("ki") == "1":
                inhalt["ai_generated"] = True

        # Ende-zu-Ende verschlüsselt (Issue #1697): Chiffrat und Kennung kommen aus dem Browser, kein Klartext
        befehl = antrag_details.KOMMENTIEREN
        if post.get("e2e") == "1":
            befehl = antrag_details.VERSCHLUESSELT_KOMMENTIEREN
            inhalt.pop("content", None)
            inhalt["comment"] = post.get("comment", "")
            if post.get("ciphertext"):
                inhalt["ciphertext"] = post["ciphertext"]
        ergebnis = ausfuehren(request, befehl, inhalt)
        if not ergebnis.ok:
            return befehl_fehler(ergebnis)
        comment = MotionComment.objects.select_related("author__user").get(pk=ergebnis.quittung.reference)
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse(
                {
                    "success": True,
                    "comment": {
                        "id": str(comment.id),
                        "content": comment.content,
                        "author": self.membership.user.get_display_name(),
                        "created_at": comment.created_at.isoformat(),
                        "mark_id": str(comment.mark_id) if comment.mark_id else None,
                        "selected_text": comment.selected_text or None,
                        "vorschlag": comment.vorschlag,
                        "ki": comment.ki_erzeugt,
                    },
                }
            )

        messages.success(request, "Kommentar hinzugefügt.")
        return redirect("work:document_editor", org_slug=self.organization.slug, motion_id=comment.motion_id)


class MotionStatusView(WorkViewMixin, View):
    """API endpoint for changing motion status (Befehl ``work.document.change_status``)."""

    permission_required = "motions.edit"

    def post(self, request, *args, **kwargs):
        from ..consumers import fenster_kennung

        inhalt: dict[str, Any] = {"document": str(kwargs.get("motion_id")), "status": request.POST.get("status", "")}
        # Das auslösende Editorfenster hat vorher gesichert und lädt selbst neu (#1018)
        fenster = fenster_kennung(request.POST.get("fenster"))
        if fenster:
            inhalt["window"] = fenster
        ergebnis = ausfuehren(request, antraege.STATUS_AENDERN, inhalt)
        if not ergebnis.ok:
            return befehl_fehler(ergebnis)
        motion = Motion.objects.get(pk=ergebnis.quittung.reference)

        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse(
                {
                    "success": True,
                    "status": motion.status,
                    "status_display": motion.get_status_display(),
                }
            )

        messages.success(request, f"Status geändert zu '{motion.get_status_display()}'.")
        return redirect("work:document_editor", org_slug=self.organization.slug, motion_id=motion.id)


class MotionMetaUpdateView(WorkViewMixin, View):
    """API endpoint for updating tracking metadata (Zuständigkeit, Themen, Ordner, Frist, Bezüge) über Befehle."""

    permission_required = "motions.edit"

    def post(self, request, *args, **kwargs):
        post = request.POST
        dokument = str(kwargs.get("motion_id"))
        action = post.get("action")
        if action == "set_responsible":
            befehl = antrag_details.FEDERFUEHRUNG
            inhalt: dict[str, Any] = {"responsible": post.get("responsible", "").strip() or None}
        elif action == "set_contributors":
            befehl, inhalt = antrag_details.MITARBEIT, {"contributors": kennungen(post.getlist("contributors"))}
        elif action == "set_topics":
            befehl, inhalt = antrag_details.THEMEN, {"topics": kennungen(post.getlist("topics"))}
        elif action == "set_folder":
            befehl, inhalt = antrag_details.VERSCHIEBEN, {"folder": post.get("folder", "").strip() or None}
        elif action == "set_due_date":
            befehl, inhalt = antrag_details.FRIST, {"due_date": post.get("due_date", "").strip() or None}
        elif action == "set_parent":
            # Bezugsantrag: Dokument der Organisation oder RIS-Vorlage (Issue #586)
            befehl, inhalt = antrag_details.BEZUGSANTRAG, {}
            for feld, formularfeld in (("parent_document", "parent_motion"), ("parent_paper", "parent_paper")):
                wert = post.get(formularfeld, "").strip()
                if wert:
                    inhalt[feld] = wert
        elif action == "set_reference_meeting":
            befehl, inhalt = antrag_details.BEZUGSSITZUNG, {"meeting": post.get("meeting", "").strip() or None}
        else:
            return JsonResponse({"error": "Unbekannte Aktion"}, status=400)

        ergebnis = ausfuehren(request, befehl, {"document": dokument, **inhalt})
        if not ergebnis.ok:
            return befehl_fehler(ergebnis)
        return JsonResponse({"success": True})


class MotionReferenceSearchView(WorkViewMixin, TemplateView):
    """
    Suche für den Bezug eines Dokuments (Issue #586): Dokumente und RIS-Vorlagen als Bezugsantrag
    (``?art=antrag``) oder RIS-Sitzungen als Bezugssitzung (``?art=sitzung``). Liefert die Treffer
    als Fragment für die Details-Seitenleiste; setzen lässt sich ein Treffer über ``document_meta``.
    """

    template_name = "work/motions/partials/_reference_results.html"
    permission_required = "motions.edit"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        motion = get_object_or_404(Motion, id=kwargs.get("motion_id"), organization=self.organization)
        # Wie document_meta: nur wer das Dokument bearbeiten darf
        if not motion.can_edit(self.membership):
            raise PermissionDenied("Kein Zugriff auf dieses Dokument.")
        query = self.request.GET.get("q", "")
        kind = "sitzung" if self.request.GET.get("art") == "sitzung" else "antrag"
        context.update({"motion": motion, "kind": kind, "query": query.strip()})
        if kind == "sitzung":
            context["meetings"] = [
                (meeting, references.meeting_label(meeting))
                for meeting in references.search_meetings(self.organization, query)
            ]
        else:
            context["documents"] = references.search_documents(motion, self.membership, query)
            context["papers"] = [
                (paper, references.paper_label(paper)) for paper in references.search_papers(self.organization, query)
            ]
        context["min_length"] = references.MIN_QUERY_LENGTH
        return context


class MotionChecklistActionView(WorkViewMixin, View):
    """API endpoint for the document checklist (add, toggle, delete) über die Befehle der Checkliste."""

    permission_required = "motions.edit"

    def post(self, request, *args, **kwargs):
        dokument = str(kwargs.get("motion_id"))
        action = request.POST.get("action")
        if action == "add":
            befehl, inhalt = antrag_details.PUNKT_ANLEGEN, {"title": request.POST.get("title", "").strip()[:300]}
        elif action in ("toggle", "delete"):
            befehl = antrag_details.PUNKT_UMSCHALTEN if action == "toggle" else antrag_details.PUNKT_LOESCHEN
            inhalt = {"item": request.POST.get("item_id", "")}
        else:
            return JsonResponse({"error": "Unbekannte Aktion"}, status=400)
        ergebnis = ausfuehren(request, befehl, {"document": dokument, **inhalt})
        if not ergebnis.ok:
            return befehl_fehler(ergebnis)
        motion = get_object_or_404(Motion, id=kwargs.get("motion_id"), organization=self.organization)

        # Panel neu rendern (Fetch-Swap im Editor)
        from django.template.loader import render_to_string

        html = render_to_string(
            "work/motions/partials/_checklist_panel.html",
            {
                "motion": motion,
                "checklist_items": motion.checklist_items.all(),
                "checklist_progress": motion.checklist_progress,
                "can_edit": True,
                "organization": self.organization,
            },
            request=request,
        )
        progress = motion.checklist_progress
        return JsonResponse({"success": True, "html": html, "progress": progress})


class MotionApprovalRequestView(WorkViewMixin, View):
    """Request an approval from a member (Freigaben-Panel, Befehl ``work.approval.request``)."""

    permission_required = "motions.edit"

    def post(self, request, *args, **kwargs):
        inhalt = {
            "document": str(kwargs.get("motion_id")),
            "approver": request.POST.get("approver", ""),
            "approval_type": request.POST.get("approval_type", ""),
        }
        ergebnis = ausfuehren(request, antrag_details.FREIGABE_ANFRAGEN, inhalt)
        if not ergebnis.ok:
            return befehl_fehler(ergebnis)
        return JsonResponse({"success": True, "created": bool(ergebnis.quittung.data.get("created"))})


class MotionApprovalDecideView(WorkViewMixin, View):
    """Decide a requested approval (Freigeben/Ablehnen + Kommentar, Befehl ``work.approval.decide``)."""

    permission_required = "motions.view"

    def post(self, request, *args, **kwargs):
        inhalt = {
            "approval": str(kwargs.get("approval_id")),
            "decision": request.POST.get("decision", ""),
            "comment": request.POST.get("comment", "").strip(),
        }
        ergebnis = ausfuehren(request, antrag_details.FREIGABE_ENTSCHEIDEN, inhalt)
        if not ergebnis.ok:
            return befehl_fehler(ergebnis)
        return JsonResponse({"success": True, "approved": ergebnis.quittung.data.get("approved")})


class MotionDocumentDownloadView(WorkViewMixin, View):
    """
    Geschützte Auslieferung von Dokument-Anhängen (MotionDocument).

    Anhänge liegen unter media/motions/documents/ und werden vom
    Medien-Handler NICHT direkt ausgeliefert (siehe serve_media) – nur hier,
    nach derselben Zugriffsprüfung wie das Dokument selbst (can_access:
    Sichtbarkeit bzw. persönliche/Ordner-Freigabe, auch für Gäste). Gäste
    zusätzlich nur, wenn ihre Freigabe das Herunterladen erlaubt; ihre
    Downloads stehen in der Änderungshistorie (Issue #582).
    """

    permission_required = "motions.view"
    guest_allowed = True  # Zugriff wird share-basiert geprüft (can_access)

    def get(self, request, *args, **kwargs):
        motion = get_object_or_404(Motion, id=kwargs.get("motion_id"), organization=self.organization)
        if not motion.can_access(self.membership):
            raise PermissionDenied("Keine Berechtigung für dieses Dokument.")
        if not motion.can_download(self.membership):
            raise PermissionDenied("Herunterladen ist für diese Freigabe nicht erlaubt.")
        document = get_object_or_404(MotionDocument, id=kwargs.get("document_id"), motion=motion)
        if not document.file:
            raise Http404("Datei nicht gefunden.")
        # Mit ``?vorschau`` öffnen PDF und Bilder im Browser (wie Sitzungsunterlagen), alles andere bleibt ein
        # Download; der Inhaltstyp folgt der Dateiendung (``apps.work.files.attachment_response``). Erst die Datei
        # öffnen, dann protokollieren: Fehlt sie im Speicher (404), steht kein Download in der Hash-Kette
        from apps.work.files import attachment_response

        response = attachment_response(
            document.file,
            document.filename or document.file.name.rsplit("/", 1)[-1],
            allow_pdf_inline="vorschau" in request.GET,
        )
        if motion.is_sworn_in_only():
            from .. import non_public

            non_public.log_access(motion, self.membership, request, non_public.ACCESS_DOWNLOADED, document=document)
        freigaben.log_guest_download(motion, self.membership, request, freigaben.DOWNLOAD_ATTACHMENT, document=document)
        return response


class MotionCommentResolveView(WorkViewMixin, View):
    """Mark a comment as resolved oder einen Änderungsvorschlag entscheiden (Befehl ``work.comment.resolve``)."""

    permission_required = "motions.comment"
    guest_allowed = True  # Zugriff wird share-basiert geprüft (can_access)

    #: Entscheidung im Formular (``vorschlaege``) -> im Vertrag
    ENTSCHEIDUNGEN = {vorschlaege.ANNEHMEN: "accept", vorschlaege.ABLEHNEN: "reject"}

    def post(self, request, *args, **kwargs):
        inhalt: dict[str, Any] = {"comment": str(kwargs.get("comment_id"))}
        entscheidung = self.ENTSCHEIDUNGEN.get(vorschlaege.entscheidung_aus(request.POST))
        if entscheidung:
            inhalt["decision"] = entscheidung
        ergebnis = ausfuehren(request, antrag_details.KOMMENTAR_ERLEDIGEN, inhalt)
        if not ergebnis.ok:
            return befehl_fehler(ergebnis)
        daten = ergebnis.quittung.data
        if daten.get("already_decided"):
            # Schon entschieden: Der Editor ändert den Text nur, wenn die gespeicherte Entscheidung seine eigene ist
            return JsonResponse(
                {
                    "success": True,
                    "mark_id": daten.get("mark"),
                    "vorschlag_angenommen": daten.get("suggestion_accepted"),
                    "bereits_entschieden": True,
                    "selbst": bool(daten.get("own")),
                }
            )
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse(
                {
                    "success": True,
                    "mark_id": daten.get("mark"),
                    "vorschlag_angenommen": daten.get("suggestion_accepted"),
                }
            )

        messages.success(request, "Kommentar als erledigt markiert.")
        motion_id = MotionComment.objects.values_list("motion_id", flat=True).get(pk=ergebnis.quittung.reference)
        return redirect("work:document_editor", org_slug=self.organization.slug, motion_id=motion_id)


class MotionExportView(WorkViewMixin, View):
    """
    Export eines Dokuments: PDF, Druckansicht, Word, OpenDocument, Markdown oder Text (#1584).

    Gäste ab der Stufe „Lesen“, solange ihre Freigabe das Herunterladen erlaubt; jeder Export eines Gastes
    steht in der Änderungshistorie (Issue #582).
    """

    permission_required = "motions.view"
    guest_allowed = True  # Zugriff wird share-basiert geprüft (can_access)

    def get(self, request, *args, **kwargs):
        from django.http import HttpResponse

        from ..export_service import PDF_TABLES_TOO_LARGE, ExportTooLargeError, motion_export_service

        motion = get_object_or_404(Motion, id=kwargs.get("motion_id"), organization=self.organization)

        if not motion.can_access(self.membership):
            return JsonResponse({"error": "Keine Berechtigung"}, status=403)
        if not motion.can_download(self.membership):
            return JsonResponse({"error": "Herunterladen ist für diese Freigabe nicht erlaubt."}, status=403)

        export_format = request.GET.get("format", "pdf")
        if export_format in ("pdf", "docx", "odt", "md", "txt", "druck") and motion.is_sworn_in_only():
            from .. import non_public

            non_public.log_access(motion, self.membership, request, non_public.ACCESS_EXPORTED)

        if export_format == "druck":
            # Druckansicht der Satz-Kette (#1584): dieselben Seiten wie im Editor und im PDF, zum Drucken im Browser
            from django.template.response import TemplateResponse

            from ..druck import druck_kontext

            try:
                kontext = druck_kontext(motion, paket=False)
            except ExportTooLargeError:
                return JsonResponse({"error": PDF_TABLES_TOO_LARGE}, status=400)
            freigaben.log_guest_download(motion, self.membership, request, freigaben.DOWNLOAD_PDF)
            return TemplateResponse(request, "work/motions/satz/druck.html", kontext)

        if export_format == "pdf":
            try:
                pdf_content = motion_export_service.export_to_pdf(motion)

                # Create filename
                safe_title = "".join(c for c in motion.title if c.isalnum() or c in " -_").strip()
                filename = f"{safe_title[:50]}.pdf"

                response = HttpResponse(pdf_content, content_type="application/pdf")
                # „Vorschau (PDF)“ im Editor öffnet die Datei im Browser statt sie herunterzuladen (#1018)
                inline = request.GET.get("vorschau") == "1"
                # Umlaute im Titel als filename* (RFC 6266), sonst verwirft Chromium den Namen
                response["Content-Disposition"] = content_disposition_header(not inline, filename) or "attachment"
                freigaben.log_guest_download(motion, self.membership, request, freigaben.DOWNLOAD_PDF)
                return response

            except ExportTooLargeError:
                # Feste Meldung, nie der Text der Ausnahme (keine Angaben aus dem Dokument)
                return JsonResponse({"error": PDF_TABLES_TOO_LARGE}, status=400)
            except Exception as e:
                logger.exception(f"[MotionExport] PDF export failed: {e}")
                return JsonResponse({"error": "PDF-Export fehlgeschlagen."}, status=500)

        from ..formate import FORMATE, TABELLEN_ZU_GROSS, exportieren

        exportformat = FORMATE.get(export_format)
        if exportformat is None:
            return JsonResponse({"error": f"Unbekanntes Export-Format: {export_format}"}, status=400)
        # Word, OpenDocument, Markdown und Text aus dem Dokumentmodell (#1584)
        try:
            inhalt = exportieren(motion, exportformat.schluessel)
        except ExportTooLargeError:
            # Feste Meldung, nie der Text der Ausnahme
            return JsonResponse({"error": TABELLEN_ZU_GROSS}, status=400)
        except Exception as e:
            logger.exception(f"[MotionExport] {exportformat.name}-Export fehlgeschlagen: {e}")
            return JsonResponse({"error": f"{exportformat.name}-Export fehlgeschlagen."}, status=500)
        safe_title = "".join(c for c in motion.title if c.isalnum() or c in " -_").strip()
        response = HttpResponse(inhalt, content_type=exportformat.content_type)
        # Umlaute im Titel als filename* (RFC 6266), sonst verwirft Chromium den Namen („Prüfen.odt“ → „download“)
        response["Content-Disposition"] = (
            content_disposition_header(True, f"{safe_title[:50] or 'Dokument'}.{exportformat.endung}") or "attachment"
        )
        freigaben.log_guest_download(
            motion,
            self.membership,
            request,
            freigaben.DOWNLOAD_DOCX if exportformat.schluessel == "docx" else freigaben.DOWNLOAD_EXPORT,
        )
        return response


class MotionImportView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """
    PDF- und DOCX-Dateien als Dokumente übernehmen (Befehl ``work.document.import``, Issue #1590).

    Die Seite lässt Dateien mit falschem Typ oder zu groß mit Hinweis weg und sendet die übrigen in einem Befehl; die
    Quittung nennt je Datei das neue Dokument oder den Fehler, dazu Hinweise (etwa Texterkennung nur für die ersten
    Seiten).
    """

    template_name = "work/motions/import.html"
    neue_vorlage = "work/motions/neu/import.html"
    permission_required = "motions.create"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "documents"
        context["document_types"] = MotionType.objects.filter(organization=self.organization, is_active=True).order_by(
            "sort_order", "created_at"
        )
        context["import_max_mb"] = IMPORT_MAX_BYTES // MB
        context["import_ocr_max_pages"] = import_ocr_max_pages()
        context["import_config"] = {
            "maxBytes": IMPORT_MAX_BYTES,
            "extensions": sorted(IMPORTABLE_DOCUMENTS),
        }
        return context

    def post(self, request, *args, **kwargs):
        uploaded_files = request.FILES.getlist("import_files")

        if not uploaded_files:
            messages.error(request, "Bitte wählen Sie mindestens eine Datei aus.")
            return redirect("work:document_import", org_slug=self.organization.slug)

        # Nur PDF und DOCX in der erlaubten Größe; der Befehl prüft dieselbe Regel
        valid_files = []
        for f in uploaded_files:
            grund = ablehnungsgrund(f)
            if grund:
                messages.warning(request, f"'{f.name}' übersprungen: {grund}")
                continue
            valid_files.append(f)

        if not valid_files:
            messages.error(request, "Keine gültigen Dateien (PDF/DOCX) ausgewählt.")
            return redirect("work:document_import", org_slug=self.organization.slug)

        angaben, anlagen = formulare.anlagen(valid_files)
        inhalt: dict[str, Any] = {"files": angaben}
        visibility = request.POST.get("visibility", "private")
        inhalt["visibility"] = visibility if visibility in ("private", "shared", "organization") else "private"
        # Ein ungültiger oder fremder Dokumenttyp bleibt wie bisher unbeachtet
        document_type = kennungen([request.POST.get("document_type", "")])
        if document_type:
            inhalt["document_type"] = document_type[0]

        ergebnis = ausfuehren(request, antrag_dateien.IMPORTIEREN, inhalt, anlagen=anlagen)
        if not ergebnis.ok or ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return redirect("work:document_import", org_slug=self.organization.slug)

        dateien = ergebnis.quittung.data.get("files", [])
        titel = dict(
            Motion.objects.filter(
                organization=self.organization, id__in=ergebnis.quittung.data.get("documents", [])
            ).values_list("id", "title")
        )
        # Fehlschläge immer melden – auch wenn danach direkt in den Editor des einen Erfolgs gewechselt wird
        for datei in dateien:
            if "error" in datei:
                messages.error(
                    request, f"Import fehlgeschlagen: {FEHLER_TEXTE.get(datei['error'], IMPORT_FAILED_MESSAGE)}"
                )
        erfolge = [uuid.UUID(datei["document"]) for datei in dateien if "document" in datei]
        for datei in dateien:
            if "document" in datei and datei.get("notice"):
                messages.info(
                    request, f"{titel.get(uuid.UUID(datei['document']), '')}: {hinweis_text(datei['notice'])}"
                )

        if erfolge:
            if len(erfolge) == 1:
                messages.success(request, f"Dokument '{titel.get(erfolge[0], '')}' erfolgreich importiert.")
                return redirect("work:document_editor", org_slug=self.organization.slug, motion_id=erfolge[0])
            messages.success(request, f"{len(erfolge)} Dokumente erfolgreich importiert.")

        return redirect("work:documents", org_slug=self.organization.slug)


#: Im Teilen-Dialog wählbare Stufen (kein "admin" – Verwaltungsrecht bleibt
#: beim Autor bzw. motions.edit_all).
SHARE_DIALOG_LEVELS = ("view", "comment", "edit")


def _guest_share_choice_required(message: str, names: list[str]) -> JsonResponse:
    """
    Antwort auf den Wechsel zu „Privat“ ohne Wahl, obwohl Gäste eine persönliche Freigabe haben: nichts geändert.

    Die Meldung nennt die Gäste und erscheint im Dialog als Hinweis (``HX-Trigger``); der Dialog bleibt offen.
    """
    response = JsonResponse({"error": message, "guests": names}, status=409)
    response["HX-Trigger"] = json.dumps({"showToast": {"message": message, "type": "error"}})
    return response


def _kein_mitglied(ergebnis: Any, adresse: str) -> JsonResponse | None:
    """Adresse ohne Mitglied oder Gast: die bisherige Meldung mit der Adresse (die Schnittstelle nennt sie nicht)."""
    from apps.work.befehle.antrag_freigaben import KEIN_MITGLIED_ART

    if ergebnis.problem is None or ergebnis.problem.kind != KEIN_MITGLIED_ART:
        return None
    return JsonResponse({"error": f"'{adresse}' ist kein Mitglied bzw. Gast dieser Organisation."}, status=400)


class MotionShareUpdateView(WorkViewMixin, View):
    """HTMX endpoint for updating share settings via modal (Befehl ``work.document.share``)."""

    permission_required = "motions.share"

    def post(self, request, *args, **kwargs):
        from apps.work.befehle.antrag_freigaben import GAESTE_WAEHLEN_ART, TEILEN

        post = request.POST
        inhalt: dict[str, Any] = {"document": str(kwargs.get("motion_id"))}
        sichtbarkeit = post.get("visibility", "")
        if sichtbarkeit in ("private", "shared", "organization"):
            inhalt["visibility"] = sichtbarkeit
        if post.get("guest_shares") in (freigaben.GUEST_SHARES_REVOKE, freigaben.GUEST_SHARES_KEEP):
            inhalt["guest_shares"] = post["guest_shares"]
        adresse = post.get("add_user_email", "").strip()
        if adresse and sichtbarkeit == "shared":
            # Stufenwahl (Lesen/Kommentieren/Bearbeiten) – "admin" ist Verwaltungsrecht und wird nie vergeben
            level = post.get("level", "view")
            inhalt |= {"email": adresse, "level": level if level in SHARE_DIALOG_LEVELS else "view"}
            # Herunterladen für Gäste (Issue #582): nur eine ausdrückliche Angabe ändert den Schalter
            inhalt |= freigaben.download_update(post)

        ergebnis = ausfuehren(request, TEILEN, inhalt)
        if not ergebnis.ok:
            problem = ergebnis.problem
            if problem is not None and problem.kind == GAESTE_WAEHLEN_ART:
                return _guest_share_choice_required(problem.detail, list(problem.extensions.get("guests", [])))
            return _kein_mitglied(ergebnis, adresse) or befehl_fehler(ergebnis)

        # Return success for HTMX
        from django.http import HttpResponse

        return HttpResponse(status=204, headers={"HX-Refresh": "true"})


class MotionShareRemoveView(WorkViewMixin, View):
    """Remove a share entry (Befehl ``work.share.delete``)."""

    permission_required = "motions.share"

    def post(self, request, *args, **kwargs):
        from apps.work.befehle.antrag_freigaben import FREIGABE_ENTZIEHEN

        ergebnis = ausfuehren(request, FREIGABE_ENTZIEHEN, {"share": str(kwargs.get("share_id"))})
        if not ergebnis.ok:
            if ergebnis.problem is not None and ergebnis.problem.status == 404:
                raise Http404(ergebnis.meldung)
            return befehl_fehler(ergebnis)

        from django.http import HttpResponse

        next_url = request.POST.get("next", "")
        if next_url.startswith(f"/work/{self.organization.slug}/") and url_has_allowed_host_and_scheme(
            next_url, allowed_hosts=None
        ):
            messages.success(request, "Freigabe entzogen.")
            return redirect(next_url)
        return HttpResponse(status=204, headers={"HX-Refresh": "true"})


class MotionShareDownloadView(WorkViewMixin, View):
    """
    „Herunterladen erlauben“ einer persönlichen Freigabe an- oder abschalten (Issue #582, Befehl ``work.share.update``).

    Gleiche Berechtigung wie das Entziehen (MotionShareRemoveView): Freigaberecht am Dokument oder
    Gast-Verwaltung bei Gast-Freigaben.
    """

    permission_required = "motions.share"

    def post(self, request, *args, **kwargs):
        from apps.work.befehle.antrag_freigaben import FREIGABE_AENDERN

        inhalt = {
            "share": str(kwargs.get("share_id")),
            "allow_download": freigaben.download_choice(request.POST, default=False),
        }
        ergebnis = ausfuehren(request, FREIGABE_AENDERN, inhalt)
        if not ergebnis.ok:
            if ergebnis.problem is not None and ergebnis.problem.status == 404:
                raise Http404(ergebnis.meldung)
            return befehl_fehler(ergebnis)
        return _share_download_response(request, self.organization, bool(ergebnis.quittung.data.get("allow_download")))
