# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Motion/Antrag views for the Work module.
"""

import logging
from typing import Any

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.generic import TemplateView

logger = logging.getLogger("apps.work.motions")

import contextlib

from apps.common.formatting import member_initials, member_name
from apps.common.mixins import WorkViewMixin
from apps.work.rahmen import NeueVorlageMixin, neues_design
from apps.work.sanitize import safe_editor_html, sanitize_editor_html

from .. import editor_neu, references, vorschlaege
from ..forms import (
    MotionCommentForm,
    MotionStatusForm,
)
from ..models import (
    DocumentFolder,
    Motion,
    MotionApproval,
    MotionRevision,
    MotionShare,
    MotionTemplate,
    MotionType,
    OrganizationLetterhead,
    content_fingerprint,
)
from ..satz import editor_schriften, satz_konfig
from ..services import (
    FremdeAuswahlError,
    MotionAIService,
    document_type_for,
    hat_meta_felder,
    letterhead_for,
    lock_for_save,
    meta_ueberholt,
    speicherkonflikt,
)
from ._helpers import _broadcast_doc_reload, _flatten_folder_tree, _get_org_folder_or_404

#: Neuer Antragseditor (Teil von #856) bzw. der bisherige; ``?ansicht=bisher`` öffnet den bisherigen auch bei
#: eingeschaltetem neuen Erscheinungsbild (Rückweg, falls eine Funktion fehlt)
EDITOR_NEU = "work/motions/editor_neu.html"
EDITOR_BISHER = "work/motions/editor.html"


def _current_content(motion) -> str:
    """Entschlüsselter Inhalt oder leer, wenn er nicht lesbar ist."""
    try:
        return motion.get_content_decrypted() or ""
    except Exception:
        return ""


def _store_content(motion, new_content: str, old_content: str) -> bool:
    """
    Inhalt setzen und einen veralteten Kollaborationsstand verwerfen (#184).

    Ein per POST gespeicherter Inhalt macht den gespeicherten Yjs-Zustand
    veraltet. Bliebe er stehen, gewänne er beim nächsten Öffnen mit
    Kollaboration und setzte die Änderung stillschweigend zurück. Wie bei der
    Versionswiederherstellung wird er deshalb verworfen; der Client übernimmt
    dann den gespeicherten HTML-Inhalt.

    Returns:
        True, wenn sich der Inhalt geändert hat (verbundene Clients neu laden).
    """
    motion.set_content_encrypted(new_content)
    if new_content == old_content:
        return False
    motion.set_yjs_state(None)
    return True


def _template_option(template) -> dict:
    """
    Eine Dokumentvorlage für die Auswahl beim Anlegen: Typ- und Briefkopfname für die Vorschau, die Kennung des
    Briefkopfs für die Auswahl „Briefkopf“, die der Vorlage folgt.
    """
    return {
        "id": str(template.id),
        "name": template.name,
        "description": template.description or "",
        "type_name": template.motion_type.name if template.motion_type else None,
        "letterhead_name": template.letterhead.name if template.letterhead else None,
        "letterhead_id": str(template.letterhead_id) if template.letterhead_id else None,
        "motion_type_id": str(template.motion_type_id) if template.motion_type_id else None,
        "is_default": template.is_default,
    }


class MotionCreateView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Create a new document (Step 1: Basic data)."""

    template_name = "work/motions/create.html"
    neue_vorlage = "work/motions/neu/neu.html"
    permission_required = "motions.create"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "documents"
        context["ai_available"] = MotionAIService(
            organization=self.organization, user_id=self.request.user.id
        ).is_available()

        # Get custom document types for this organization
        context["document_types"] = MotionType.objects.filter(organization=self.organization, is_active=True).order_by(
            "sort_order", "name"
        )

        # Get templates
        context["templates"] = (
            MotionTemplate.objects.filter(organization=self.organization, is_active=True)
            .select_related("motion_type", "letterhead")
            .order_by("-is_default", "name")
        )
        # Für die Alpine-Komponente createMotion (json_script statt Inline-Skript, #172)
        context["template_options"] = [_template_option(template) for template in context["templates"]]
        default_type = next((t for t in context["document_types"] if t.is_default), None)
        context["default_document_type"] = str(default_type.id) if default_type else ""

        # Get letterheads
        context["letterheads"] = OrganizationLetterhead.objects.filter(
            organization=self.organization, is_active=True
        ).order_by("-is_default", "name")
        # Standard-Briefkopf der Auswahl, solange keine Vorlage einen eigenen mitbringt (createMotion)
        default_letterhead = next((lh for lh in context["letterheads"] if lh.is_default), None)
        context["default_letterhead"] = str(default_letterhead.id) if default_letterhead else ""

        # Aktuell gewählter Ordner aus der Liste (?ordner=<id>):
        # neues Dokument landet dort
        folder_param = self.request.GET.get("ordner")
        context["current_folder"] = (
            _get_org_folder_or_404(self.organization, folder_param, self.membership) if folder_param else None
        )

        # Änderungsantrag (?bezug=<id>): Bezugsantrag und vorgeschlagene Sichtbarkeit (Issue #735)
        context |= references.new_document_context(self.organization, self.membership, self.request.GET)

        return context

    def post(self, request, *args, **kwargs):
        title = request.POST.get("title", "").strip()
        summary = request.POST.get("summary", "").strip()

        if not title:
            messages.error(request, "Titel ist erforderlich.")
            return self.render_to_response(self.get_context_data(**kwargs))

        # Create the motion
        motion = Motion(
            organization=self.organization,
            author=self.membership,
            title=title,
            summary=summary,
            status="draft",
            responsible=self.membership,  # Standard: Federführung = Autor
        )

        # Bezugsantrag und Sichtbarkeit (Issue #735): nur sichtbare Bezugsanträge, Sichtbarkeit nur mit Freigaberecht
        error = references.apply_to_new_document(motion, self.membership, request.POST)
        if error:
            messages.error(request, error)
            return self.render_to_response(self.get_context_data(**kwargs))

        # Ordner-Ablage: Dokument im aktuell gewählten Ordner anlegen
        folder_id = request.POST.get("folder", "").strip()
        if folder_id:
            motion.folder = _get_org_folder_or_404(self.organization, folder_id, self.membership)
            # „Nichtöffentliche Vorgänge“: alle Vereidigten sehen es über den Ordner; gespeichert als „privat“
            # für den Rückfall auf eine ältere Version, Freigaben gibt es dort nicht (Issue #873)
            if motion.folder.is_sworn_in_only():
                motion.visibility = "private"

        # Handle document type (new system)
        document_type_id = request.POST.get("document_type")
        if document_type_id:
            with contextlib.suppress(MotionType.DoesNotExist):
                motion.document_type = MotionType.objects.get(id=document_type_id, organization=self.organization)

        # Handle legacy type (fallback)
        motion_type = request.POST.get("motion_type", "motion")
        if motion_type in dict(Motion.LEGACY_TYPE_CHOICES):
            motion.motion_type = motion_type

        # Handle template
        template_id = request.POST.get("template")
        if template_id:
            try:
                template = MotionTemplate.objects.get(id=template_id, organization=self.organization)
                motion.template = template

                # Use template's letterhead if set
                if template.letterhead:
                    motion.letterhead = template.letterhead

                # Pre-fill content from template (placeholders replaced)
                if template.content_template:
                    from ..export_service import replace_placeholders

                    motion.set_content_encrypted(
                        sanitize_editor_html(replace_placeholders(template.content_template, motion))
                    )
            except MotionTemplate.DoesNotExist:
                pass

        # Handle letterhead (overrides template letterhead)
        letterhead_id = request.POST.get("letterhead")
        if letterhead_id:
            with contextlib.suppress(OrganizationLetterhead.DoesNotExist):
                motion.letterhead = OrganizationLetterhead.objects.get(id=letterhead_id, organization=self.organization)

        motion.save()

        # Standard-Checkliste des Dokumenttyps anlegen
        motion.apply_default_checklist()

        messages.success(request, "Dokument erstellt. Sie können jetzt den Inhalt bearbeiten.")
        return redirect("work:document_editor", org_slug=self.organization.slug, motion_id=motion.id)


class DocumentEditorView(WorkViewMixin, TemplateView):
    """Merged document editor view (combines former detail + edit pages, Google Docs style)."""

    template_name = "work/motions/editor.html"
    permission_required = "motions.view"
    guest_allowed = True  # Zugriff wird share-basiert geprüft (can_access)

    def _neuer_editor(self) -> bool:
        return neues_design(self.organization) and self.request.GET.get("ansicht") != "bisher"

    def get_template_names(self) -> list[str]:
        return [EDITOR_NEU if self._neuer_editor() else EDITOR_BISHER]

    def _get_access_level(self, motion):
        """
        Determine access level: 'view', 'comment', 'edit', or 'admin'.

        Stufenlogik und Status-Sperre liegen zentral in Motion.editor_access_level —
        dieselbe Stufe erhält der WebSocket-Consumer (Live-Kollaboration).
        """
        return motion.editor_access_level(self.membership)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "documents"

        motion = get_object_or_404(Motion, id=kwargs.get("motion_id"), organization=self.organization)

        access_level = self._get_access_level(motion)
        if access_level == "none":
            raise PermissionDenied("Keine Berechtigung für dieses Dokument.")
        # „Nichtöffentliche Vorgänge“ (Issue #873): jeder Aufruf steht in der Änderungshistorie
        context["is_sworn_in_only"] = motion.is_sworn_in_only()
        if context["is_sworn_in_only"]:
            from .. import non_public

            non_public.log_access(motion, self.membership, self.request, non_public.ACCESS_OPENED)

        context["motion"] = motion
        # Nur bereinigt als HTML ausgeben – auch Altbestand vor der Positivliste (apps/work/sanitize.py)
        context["motion_content"] = safe_editor_html(motion.get_content_decrypted())
        context["access_level"] = access_level
        context["is_author"] = motion.author == self.membership
        context["can_edit"] = access_level in ("edit", "admin")
        context["can_comment"] = access_level in ("comment", "edit", "admin")
        # In den Papierkorb: Schreibstufe im Editor und Löschrecht (Motion.can_delete)
        context["can_delete"] = context["can_edit"] and motion.can_delete(self.membership)
        # Gäste dürfen inhaltlich bearbeiten (Stufe „Bearbeiten“), aber keine
        # Verwaltungsaktionen: Status, Dokumenttyp, KI, Zuständigkeit, Themen,
        # Frist, Freigaben, Papierkorb — die Views sind nicht guest_allowed (Issue #76)
        context["is_guest"] = bool(getattr(self.membership, "is_guest", False))
        # Export und Anhänge: Gäste nur, wenn ihre Freigabe das Herunterladen erlaubt (Issue #582)
        context["download_blocked"] = context["is_guest"] and not motion.can_download(self.membership)

        # Comments
        comments = (
            motion.comments.filter(parent__isnull=True)
            .select_related("author__user")
            .prefetch_related("replies__author__user")
            .order_by("created_at")
        )
        context["comments"] = comments

        # Serialize inline comments (with mark_id) as JSON for click-on-mark popup
        inline_comments_data = []
        for comment in comments:
            if comment.mark_id:
                inline_comments_data.append(
                    {
                        "id": str(comment.id),
                        "author_id": str(comment.author_id) if comment.author_id else "",
                        "mark_id": str(comment.mark_id),
                        "content": comment.content,
                        "selected_text": comment.selected_text or "",
                        # Änderungsvorschlag (#856): Ersatz für die Stelle, None = gewöhnlicher Kommentar
                        "vorschlag": comment.vorschlag,
                        "vorschlag_angenommen": comment.vorschlag_angenommen,
                        # Vom KI-Assistenten formuliert (#1584): am Rand als KI-Vorschlag gekennzeichnet
                        "ki": comment.ki_erzeugt,
                        "notiz": vorschlaege.notiz(comment),
                        "author_name": member_name(comment.author),
                        "author_initials": member_initials(comment.author),
                        "created_at": comment.created_at.isoformat(),
                        "is_resolved": comment.is_resolved,
                        "replies": [
                            {
                                "id": str(reply.id),
                                "content": reply.content,
                                "author_name": member_name(reply.author),
                                "author_initials": member_initials(reply.author),
                                "created_at": reply.created_at.isoformat(),
                            }
                            for reply in comment.replies.all()
                        ],
                    }
                )
        context["inline_comments_data"] = inline_comments_data

        # Anhänge (#584): Bearbeiten nach der Dokumentregel ohne Status-Sperre, ohne Gäste
        from .. import attachments

        context["documents"] = motion.documents.all()
        context["can_edit_attachments"] = (
            not getattr(self.membership, "is_guest", False)
            and self.membership.has_permission("motions.edit")
            and motion.can_edit(self.membership)
        )
        context["attachment_accept"] = attachments.ACCEPT
        context["attachment_max_mb"] = attachments.ATTACHMENT_MAX_BYTES // (1024 * 1024)

        # Revisions
        context["revisions"] = motion.revisions.all()[:10]

        # Shares (for share modal) – dieselbe Regel wie die Freigabe-Endpunkte (Motion.can_share)
        if motion.can_share(self.membership):
            context["shares"] = motion.shares.select_related("user", "role", "organization").order_by("-created_at")
            context["can_share"] = True
        else:
            context["can_share"] = False

        context["comment_form"] = MotionCommentForm()
        context["status_form"] = MotionStatusForm(initial={"status": motion.status})

        # Zuständigkeit, Themen, Checkliste, Aufgaben und Freigaben (Sidebar)
        from apps.tenants.models import Membership, Topic
        from apps.work.tasks import selectors as task_selectors

        context["org_members"] = (
            Membership.objects.filter(organization=self.organization, is_active=True)
            .select_related("user")
            .order_by("user__first_name", "user__last_name")
        )
        context["org_topics"] = Topic.objects.filter(organization=self.organization)
        context["motion_topic_ids"] = set(motion.topics.values_list("id", flat=True))
        context["contributor_ids"] = set(motion.contributors.values_list("id", flat=True))

        # Kompetenz im Thema: Mitglieder, deren Fachgebiete sich mit den
        # Dokument-Themen schneiden (eine Query)
        context["competent_members"] = (
            Membership.objects.filter(
                organization=self.organization,
                is_active=True,
                expertise_topics__in=motion.topics.all(),
            )
            .select_related("user")
            .distinct()
            .order_by("user__first_name", "user__last_name")
        )

        # Ordner-Feld (Details-Sidebar): alle Ordner der Org, eingerückt
        context["org_folders"] = _flatten_folder_tree(self.organization, self.membership)

        # Bezugsantrag, Bezugssitzung und Änderungsanträge (Details-Sidebar, Issue #586)
        context["bezug"] = references.reference_context(motion, self.membership, self.organization)

        context["checklist_items"] = motion.checklist_items.all()
        context["checklist_progress"] = motion.checklist_progress
        # Nur Aufgaben, die das Mitglied sehen darf; Gäste sehen keine Aufgaben
        context["linked_tasks"] = task_selectors.tasks_for_motion(self.organization, self.membership, motion)

        approvals = motion.approvals.select_related("approver__user").order_by("created_at")
        context["approvals"] = approvals

        # Digitale Einreichung bei der Verwaltung (Issue #40) und Rückmeldung (Issue #316)
        from .. import administration_feedback, email_submission

        context["ris_application"] = motion.session_application
        context["ris_feedback"] = administration_feedback.feedback_for(motion)
        # Einreichung per E-Mail (Issue #580); nie eingereichte Dokumente ohne Abfrage (submitted_at
        # setzt jede Einreichung, auch die per E-Mail)
        context["email_submission"] = email_submission.latest_submission(motion) if motion.submitted_at else None
        context["can_submit_ris"] = (
            not context["is_guest"] and context["can_edit"] and self.membership.has_permission("motions.submit_to_ris")
        )
        context["approval_summary"] = motion.approval_summary
        context["my_pending_approval"] = next(
            (a for a in approvals if a.approver_id == self.membership.id and a.approved is None), None
        )
        context["approval_type_choices"] = MotionApproval.APPROVAL_TYPE_CHOICES
        ai_service = MotionAIService(organization=self.organization, user_id=self.request.user.id)
        context["ai_available"] = ai_service.is_available()
        context["ai_quota"] = ai_service.get_quota_status()

        # Document types for dropdown
        context["document_types"] = MotionType.objects.filter(organization=self.organization, is_active=True)

        # Letterheads for dropdown
        letterheads = list(OrganizationLetterhead.objects.filter(organization=self.organization, is_active=True))
        # Dokumenteigenes Briefpapier eines treu übernommenen PDFs (#1600): nur in der Auswahl dieses Dokuments
        letterheads = [*OrganizationLetterhead.alle.filter(dokument=motion), *letterheads]
        context["letterheads"] = letterheads

        # Current letterhead for editor background preview
        if motion.letterhead and (motion.letterhead.is_generated or motion.letterhead.pdf_file):
            context["letterhead"] = motion.letterhead

        # Serialize letterheads as JSON for dynamic JS-side rendering
        letterheads_json = []
        neu_editor = self._neuer_editor()
        for lh in letterheads:
            if not lh.is_generated and not lh.pdf_file:
                continue
            lh_pdf_url = (
                reverse(
                    "work:document_letterhead_file",
                    kwargs={"org_slug": self.organization.slug, "letterhead_id": lh.id},
                )
                if not lh.is_generated
                else ""
            )
            letterheads_json.append(
                {
                    "id": str(lh.id),
                    "name": lh.name,
                    "kind": lh.kind,
                    "pdf_url": (
                        reverse(
                            "work:document_letterhead_file",
                            kwargs={"org_slug": self.organization.slug, "letterhead_id": lh.id},
                        )
                        if (not lh.is_generated and lh.pdf_file)
                        else ""
                    ),
                    "preview_url": (
                        reverse(
                            "work:document_letterhead_editor_preview",
                            kwargs={"org_slug": self.organization.slug, "letterhead_id": lh.id},
                        )
                        if lh.is_generated
                        else ""
                    ),
                    "margin_top": lh.content_margin_top,
                    "margin_right": lh.content_margin_right,
                    "margin_bottom": lh.content_margin_bottom,
                    "margin_left": lh.content_margin_left,
                    "font_family": lh.font_family,
                    "font_size": lh.font_size,
                    # Seitenansicht mit echten Seiten (Satz-Kette, #1584)
                    "satz": satz_konfig(lh, pdf_url=lh_pdf_url) if neu_editor else None,
                }
            )
        context["letterheads_json"] = letterheads_json

        # Collaboration cursor color (deterministic from user ID)
        cursor_colors = ["#3b82f6", "#ef4444", "#22c55e", "#f59e0b", "#8b5cf6", "#ec4899", "#14b8a6", "#f97316"]
        context["collab_color"] = cursor_colors[hash(str(self.request.user.id)) % len(cursor_colors)]

        # Neuer Editor (Teil von #856): Ablauf Entwurf → Abstimmung → Freigabe → Einreichung über die vorhandenen
        # Status, Freigabe-Anfragen und Einreichungswege; der bisherige Editor braucht das nicht
        neu = self._neuer_editor()
        if neu:
            context |= editor_neu.kontext(
                motion=motion,
                membership=self.membership,
                comments=comments,
                approvals=approvals,
                # Status steuern wie MotionStatusView: Bearbeiten-Stufe ohne Status-Sperre (die Sperre gilt nur dem
                # Text), sonst ließe sich ein freigegebener Antrag im Editor nicht mehr einreichen
                darf_steuern=motion.can_edit(self.membership) and not context["is_guest"],
            )

        # Konfiguration für die Alpine-Komponente `documentEditor`
        # (frontend/alpine/document-editor.ts), im Template per json_script
        context["editor_config"] = self._build_editor_config(
            motion=motion,
            access_level=access_level,
            ai_quota=context["ai_quota"],
            letterhead=context.get("letterhead"),
            letterheads_json=letterheads_json,
            inline_comments_data=inline_comments_data,
            collab_color=context["collab_color"],
            neu=neu,
        )

        return context

    def _build_editor_config(
        self,
        *,
        motion,
        access_level,
        ai_quota,
        letterhead,
        letterheads_json,
        inline_comments_data,
        collab_color,
        neu=False,
    ) -> dict:
        """Server-Werte für den Editor als ein JSON-Objekt (keine String-Interpolation in JS)."""
        org_slug = self.organization.slug
        user = self.request.user
        is_guest = bool(getattr(self.membership, "is_guest", False))

        letterhead_config = None
        if letterhead:
            margins = {
                "top": letterhead.content_margin_top or 25,
                "right": letterhead.content_margin_right or 20,
                "bottom": letterhead.content_margin_bottom or 25,
                "left": letterhead.content_margin_left or 20,
            }
            if letterhead.is_generated:
                letterhead_config = {
                    "kind": "generated",
                    "previewUrl": reverse(
                        "work:document_letterhead_editor_preview",
                        kwargs={"org_slug": org_slug, "letterhead_id": letterhead.id},
                    ),
                    "pdfUrl": "",
                    "margins": margins,
                }
            else:
                letterhead_config = {
                    "kind": "pdf",
                    "previewUrl": "",
                    "pdfUrl": reverse(
                        "work:document_letterhead_file",
                        kwargs={"org_slug": org_slug, "letterhead_id": letterhead.id},
                    ),
                    "margins": margins,
                }

        motion_kwargs = {"org_slug": org_slug, "motion_id": motion.id}
        return {
            "motionId": str(motion.id),
            "title": motion.title,
            "visibility": motion.visibility,
            "contentHash": content_fingerprint(_current_content(motion)),
            # Stand von Titel, Dokumenttyp und Briefpapier; geht mit jedem POST dieser Felder mit (#1199)
            "metaVersion": motion.meta_version,
            "motionType": motion.motion_type,
            "documentTypeId": str(motion.document_type_id) if motion.document_type_id else "",
            "documentTypeName": motion.get_type_display(),
            "letterheadId": str(motion.letterhead_id) if motion.letterhead_id else "",
            "letterheadName": (motion.letterhead.name if motion.letterhead_id else "") or "Kein Briefpapier",
            "accessLevel": access_level,
            "aiQuotaLimit": ai_quota.get("limit") if ai_quota else None,
            "aiQuotaUsed": (ai_quota.get("used") if ai_quota else None) or 0,
            "collabUserName": user.get_full_name() or user.email,
            "collabUserColor": collab_color or "#3b82f6",
            "letterhead": letterhead_config,
            "letterheads": letterheads_json,
            # Satz ohne Briefpapier und Schriftauswahl (neuer Editor, #1584)
            "satzOhne": satz_konfig(None) if neu else None,
            "schriften": editor_schriften() if neu else None,
            "inlineComments": inline_comments_data,
            # Ansicht des Editors: „neu“ (Kommentare am Rand, Ablauf in der Kopfzeile) oder „bisher“
            "ansicht": "neu" if neu else "bisher",
            "status": motion.status,
            # Kommentare erledigen dürfen ihre Verfasser und wer alle Dokumente bearbeiten darf (MotionCommentResolveView)
            "membershipId": str(self.membership.id),
            "erledigenAlle": self.membership.has_permission("motions.edit_all"),
            # Wasserzeichen „Entwurf“ (Befehl work.document.set_draft_mark, #1600)
            "draftMark": motion.draft_mark,
            "entwurfKennzeichnen": not is_guest
            and self.membership.has_permission("motions.edit")
            and motion.can_edit(self.membership),
            # „Als Vorlage speichern“ (Befehl work.template.create_from_document): Textzeilen des dokumenteigenen Briefpapiers
            "vorlageSpeichern": self._vorlage_speichern(motion) if neu and not is_guest else None,
            "urls": {
                "comment": reverse("work:document_comment", kwargs=motion_kwargs),
                "status": reverse("work:document_status", kwargs=motion_kwargs),
                "documents": reverse("work:documents", kwargs={"org_slug": org_slug}),
                "ai": reverse("work:document_ai", kwargs={"org_slug": org_slug}),
                "revisions": reverse("work:document_revisions", kwargs=motion_kwargs),
                "checklist": reverse("work:document_checklist", kwargs=motion_kwargs),
                # POST: Zustimmung (Freigabe) bei einem Mitglied anfragen (Dialog „Zur Abstimmung geben“)
                "approvalRequest": reverse("work:document_approval_request", kwargs=motion_kwargs),
                # Befehle von Work über die Schnittstelle, mit der Browser-Sitzung (#1590)
                "befehle": f"/api/mandari/v1/work/{org_slug}/befehle/",
                "vorlagen": reverse("work:document_template_list", kwargs={"org_slug": org_slug}),
            },
        }

    def _vorlage_speichern(self, motion: Motion) -> dict[str, Any] | None:
        """Angaben für „Als Vorlage speichern“; nur mit dem Recht, Vorlagen und Briefpapier anzulegen."""
        if not self.membership.has_permission("organization.edit"):
            return None
        from ..vorlagen import briefpapier_texte_fuer_dialog, eigenes_briefpapier

        return {
            "eigenesBriefpapier": eigenes_briefpapier(motion) is not None,
            # Vermerke der Verwaltung (Antragsnummer, Eingang) sind vorab abgewählt
            "briefpapierTexte": briefpapier_texte_fuer_dialog(motion),
        }

    def post(self, request, *args, **kwargs):
        motion_id = kwargs.get("motion_id")
        motion = get_object_or_404(Motion, id=motion_id, organization=self.organization)

        # Check edit permission
        access_level = self._get_access_level(motion)
        if access_level not in ("edit", "admin"):
            return self._keine_berechtigung(request)

        action = request.POST.get("action", "save")
        # Gäste bearbeiten nur Titel und Inhalt; Papierkorb, Metadaten und das Formular
        # bleiben Mitgliedern vorbehalten (Issue #76)
        is_guest = bool(getattr(self.membership, "is_guest", False))
        if is_guest and action != "save":
            return JsonResponse({"error": "Keine Berechtigung"}, status=403)

        # Handle delete action (soft delete - move to trash): eigene Dokumente bzw. motions.delete
        if action == "delete":
            if not motion.can_delete(self.membership):
                if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                    return JsonResponse({"error": "Keine Berechtigung"}, status=403)
                messages.error(request, "Keine Berechtigung.")
                return redirect("work:document_editor", org_slug=self.organization.slug, motion_id=motion.id)
            try:
                motion.status = "deleted"
                motion.deleted_at = timezone.now()
                # Nur diese Felder: Was inzwischen an anderer Stelle gespeichert wurde, bleibt unberührt
                motion.save(update_fields=["status", "deleted_at", "updated_at"])

                if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                    return JsonResponse({"success": True, "redirect": True})

                messages.success(request, "Dokument wurde in den Papierkorb verschoben.")
                return redirect("work:documents", org_slug=self.organization.slug)
            except Exception as e:
                logger.exception(f"[DocumentEditor] DELETE FAILED: {e}")
                if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                    return JsonResponse({"error": "Löschen fehlgeschlagen."}, status=500)
                raise

        # Handle save action
        if action == "save":
            # Nur, was der Editor schickt: Fremde Formulare, die versehentlich hierher posten (der Teilen-Dialog tat es
            # mit leerem Ziel), leerten sonst Text, Dokumenttyp und Briefpapier (#1018)
            if not {"content", "title", "document_type_id", "letterhead_id", "summary"} & set(request.POST):
                return JsonResponse({"error": "Unbekannte Aktion"}, status=400)
            try:
                # Mitgeschickte Angaben (Feld des Dokuments: neuer Wert). Sie werden auf den Stand angewandt, der
                # gespeichert wird, und nur diese Felder werden geschrieben.
                aenderungen: dict[str, Any] = {}
                title = request.POST.get("title", "").strip()
                if title:
                    aenderungen["title"] = title

                if not is_guest:
                    # Nur übernehmen, wenn mitgeschickt: Der Editor sendet die beim Anlegen
                    # erfasste Zusammenfassung nicht mit und würde sie sonst leeren (#183).
                    if "summary" in request.POST:
                        aenderungen["summary"] = request.POST.get("summary", "").strip()

                    # Dokumenttyp und Briefkopf nur aus der eigenen Organisation (leer = keiner), nur wenn mitgeschickt
                    try:
                        if "document_type_id" in request.POST:
                            aenderungen["document_type"] = document_type_for(
                                self.organization, request.POST.get("document_type_id", "").strip()
                            )
                        if "letterhead_id" in request.POST:
                            gewaehlt = request.POST.get("letterhead_id", "").strip()
                            # Das dokumenteigene Briefpapier (#1600) steht in keiner Auswahl der Organisation
                            eigenes = next(
                                (
                                    b
                                    for b in OrganizationLetterhead.alle.filter(dokument=motion)
                                    if str(b.id) == gewaehlt
                                ),
                                None,
                            )
                            aenderungen["letterhead"] = eigenes or letterhead_for(self.organization, gewaehlt)
                    except FremdeAuswahlError:
                        return JsonResponse({"error": "Ungültiger Dokumenttyp oder Briefkopf."}, status=400)

                if "content" not in request.POST:
                    # Mit Live-Zusammenarbeit sichert Yjs den Text; der Editor schickt dann nur die geänderten Felder
                    # von Titel, Dokumenttyp und Briefpapier (#1018). Nur die mitgeschickten Felder schreiben: Text und
                    # Kollaborationsstand bleiben unberührt, ein gleichzeitiges Sichern über die Verbindung oder aus
                    # einem anderen Fenster wird nicht mit dem hier geladenen Stand überschrieben.
                    for feld, wert in aenderungen.items():
                        setattr(motion, feld, wert)
                    felder = ["updated_at", *aenderungen]
                    with transaction.atomic():
                        # Überholte Requests schreiben nichts; die Zeilensperre des Zählers hält bis zum Schreiben (#1199)
                        ueberholt = meta_ueberholt(request, motion)
                        if ueberholt is not None:
                            return self._meta_ueberholt(request, motion, ueberholt)
                        motion.save(update_fields=felder)
                    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                        return JsonResponse(
                            {
                                "success": True,
                                "saved_at": timezone.now().isoformat(),
                                "meta_version": motion.meta_version,
                            }
                        )
                    messages.success(request, "Änderungen gespeichert.")
                    return redirect("work:document_editor", org_slug=self.organization.slug, motion_id=motion.id)

                # Gespeichert wird nur die Positivliste des Editors (apps/work/sanitize.py). Die Bereinigung läuft vor
                # der Zeilensperre, damit eine lange Eingabe die Zeile nicht hält.
                new_content = sanitize_editor_html(request.POST.get("content", ""))

                with transaction.atomic():
                    # Frisch und mit Zeilensperre lesen: Seit dem Laden oben können Status, Sichtbarkeit, Ordner,
                    # Papierkorb oder die Einreichung an anderer Stelle geändert worden sein. Die Stufe gilt für
                    # diesen Stand (ein inzwischen freigegebenes Dokument nimmt keinen Text mehr an), und geschrieben
                    # werden unten nur die Felder dieses Speicherns.
                    motion = lock_for_save(motion)
                    if self._get_access_level(motion) not in ("edit", "admin"):
                        return self._keine_berechtigung(request)
                    for feld, wert in aenderungen.items():
                        setattr(motion, feld, wert)

                    try:
                        old_content = motion.get_content_decrypted()
                    except Exception:
                        old_content = ""

                    # Konflikt sichtbar machen statt still überschreiben (#184)
                    konflikt = speicherkonflikt(request, old_content, new_content)
                    if konflikt is not None:
                        if isinstance(konflikt, JsonResponse):
                            return konflikt
                        messages.error(request, konflikt)
                        return redirect("work:document_editor", org_slug=self.organization.slug, motion_id=motion.id)

                    # Gehen Titel, Dokumenttyp oder Briefpapier mit, gilt deren Reihenfolge auch hier: Ein überholter
                    # Request schreibt nichts, auch nicht den Text (#1199)
                    ueberholt = meta_ueberholt(request, motion)
                    if ueberholt is not None:
                        return self._meta_ueberholt(request, motion, ueberholt)

                    # Create revision if content changed
                    if old_content != new_content and old_content:
                        try:
                            # Eigener Sicherungspunkt: Scheitert die Revision, bleibt die Transaktion benutzbar
                            with transaction.atomic():
                                version = motion.revisions.count() + 1
                                revision = MotionRevision(
                                    motion=motion,
                                    version=version,
                                    changed_by=self.membership,
                                    change_summary=request.POST.get("change_summary", "Automatische Speicherung"),
                                )
                                revision.set_content_encrypted(old_content)
                                revision.save()
                        except Exception as e:
                            logger.exception(f"[DocumentEditor] REVISION CREATION FAILED: {e}")

                    content_changed = _store_content(motion, new_content, old_content)
                    felder = ["content_encrypted", "updated_at", *aenderungen]
                    if content_changed:
                        # Nur dann wurde der Kollaborationsstand verworfen
                        felder += Motion.YJS_FIELDS
                    motion.save(update_fields=felder)
                if content_changed:
                    _broadcast_doc_reload(motion)

                if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                    antwort: dict[str, Any] = {
                        "success": True,
                        "saved_at": timezone.now().isoformat(),
                        "content_hash": content_fingerprint(new_content),
                    }
                    if hat_meta_felder(request):
                        antwort["meta_version"] = motion.meta_version
                    return JsonResponse(antwort)

                messages.success(request, "Änderungen gespeichert.")
                return redirect("work:document_editor", org_slug=self.organization.slug, motion_id=motion.id)

            except Exception as e:
                logger.exception(f"[DocumentEditor] SAVE FAILED: {e}")
                if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                    return JsonResponse({"error": "Speichern fehlgeschlagen."}, status=500)
                messages.error(request, "Speichern fehlgeschlagen.")
                return redirect("work:document_editor", org_slug=self.organization.slug, motion_id=motion.id)

        # Metadaten (Bezug, Zuständigkeit …) setzt document_meta (Issue #586)
        return JsonResponse({"error": "Unbekannte Aktion"}, status=400)

    def _keine_berechtigung(self, request: HttpRequest) -> HttpResponse:
        """Antwort ohne Schreibstufe: 403 für den Editor, sonst Hinweis und zurück zur Liste."""
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse({"error": "Keine Berechtigung"}, status=403)
        messages.error(request, "Keine Berechtigung.")
        return redirect("work:documents", org_slug=self.organization.slug)

    def _meta_ueberholt(self, request: HttpRequest, motion: Motion, ueberholt: JsonResponse | str) -> HttpResponse:
        """Antwort auf einen überholten Speicher-POST (#1199): 409 für den Editor, sonst Hinweis und zurück."""
        if isinstance(ueberholt, JsonResponse):
            return ueberholt
        messages.error(request, ueberholt)
        return redirect("work:document_editor", org_slug=self.organization.slug, motion_id=motion.id)


class GuestSharedDocumentsView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """
    Gast-Übersicht: "Freigegebene Dokumente".

    Landing-Page für Gast-Zugänge — listet alle Dokumente, die per
    persönlicher Freigabe (MotionShare, scope=user) geteilt wurden, sowie
    freigegebene Ordner (FolderGuestShare) als navigierbaren Baum.
    Auch für reguläre Mitglieder aufrufbar (zeigt deren persönliche Freigaben).
    """

    template_name = "work/motions/guest_documents.html"
    neue_vorlage = "work/motions/neu/freigaben.html"
    permission_required = None  # Gäste haben keine Berechtigungen
    guest_allowed = True

    def get_context_data(self, **kwargs):
        from django.http import Http404

        from ..models import FolderGuestShare

        context = super().get_context_data(**kwargs)
        context["active_nav"] = "guest_documents"

        level_rank = {"view": 0, "comment": 1, "edit": 2, "admin": 3}
        level_labels = dict(MotionShare.LEVEL_CHOICES)

        # === Ordner-Freigaben (rekursiv inkl. Unterordner) ===
        folder_levels = FolderGuestShare.shared_folder_levels(self.request.user, self.organization)

        current_folder = None
        folder_param = self.request.GET.get("ordner")
        if folder_param:
            current_folder = _get_org_folder_or_404(self.organization, folder_param, self.membership)
            # Nur innerhalb des freigegebenen Teilbaums navigierbar
            if current_folder.id not in folder_levels:
                raise Http404("Ordner nicht freigegeben")

        # Sortierung (Name/Datum) und „neu/geändert“ seit dem letzten Login (Issue #79)
        sort = self.request.GET.get("sort", "date")
        if sort not in ("date", "name"):
            sort = "date"
        context["sort"] = sort
        last_visit = self.request.user.last_login
        context["last_visit"] = last_visit

        def _flags(obj, since):
            """(is_new, is_updated) relativ zum letzten Login des Gastes."""
            if last_visit is None:
                return False, False
            is_new = since is not None and since > last_visit
            is_updated = (not is_new) and getattr(obj, "updated_at", None) is not None and obj.updated_at > last_visit
            return is_new, is_updated

        context["current_folder"] = current_folder
        context["folder_level_label"] = (
            level_labels.get(folder_levels.get(current_folder.id)) if current_folder else None
        )
        context["folder_breadcrumbs"] = (
            [a for a in current_folder.get_ancestors() if a.id in folder_levels] if current_folder else []
        )

        if current_folder is not None:
            # Innerhalb eines Ordners: Unterordner + enthaltene Dokumente
            subfolders = current_folder.children.all()
            # Nur, was die Freigabe umfasst (Motion.visible_to wie Motion._folder_share_applies:
            # organisationsweite und geteilte Dokumente der freigebenden Person, nie private; dazu
            # persönliche Freigaben)
            folder_documents = list(
                Motion.visible_to(self.membership)
                .filter(folder=current_folder)
                .select_related("author__user")
                .order_by("title" if sort == "name" else "-updated_at")
            )
            for doc in folder_documents:
                doc.is_new, doc.is_updated = _flags(doc, doc.created_at)
        else:
            # Übersicht: nur direkt freigegebene Wurzeln des Teilbaums
            # (Ordner, deren Parent nicht ebenfalls freigegeben ist)
            subfolders = [
                folder
                for folder in DocumentFolder.objects.filter(organization=self.organization, id__in=folder_levels)
                if folder.parent_id not in folder_levels
            ]
            folder_documents = Motion.objects.none()

        shared_folders = [
            {
                "folder": folder,
                "level": folder_levels.get(folder.id),
                "level_label": level_labels.get(folder_levels.get(folder.id), ""),
            }
            for folder in subfolders
        ]
        shared_folders.sort(key=lambda e: e["folder"].name.lower())
        context["shared_folders"] = shared_folders
        context["folder_documents"] = folder_documents

        # === Dokument-Freigaben (nur auf der Übersichtsseite) ===
        entries = {}
        if current_folder is None:
            # Nur Dokumente, die die Person öffnen darf (Motion.visible_to) – bei Mitgliedern z. B.
            # keine Freigaben an inzwischen privaten Dokumenten
            shares = (
                MotionShare.objects.filter(
                    scope="user",
                    user=self.request.user,
                    motion__organization=self.organization,
                    motion__in=Motion.visible_to(self.membership),
                )
                .exclude(motion__status="deleted")
                .select_related("motion", "motion__author__user", "created_by")
                .order_by("-created_at")
            )

            # Ein Eintrag je Dokument mit dem höchsten Freigabe-Level
            for share in shares:
                entry = entries.get(share.motion_id)
                if entry is None:
                    entries[share.motion_id] = {
                        "motion": share.motion,
                        "level": share.level,
                        "level_label": level_labels.get(share.level, share.level),
                        "shared_at": share.created_at,
                        "shared_by": share.created_by,
                    }
                elif level_rank.get(share.level, 0) > level_rank.get(entry["level"], 0):
                    entry["level"] = share.level
                    entry["level_label"] = level_labels.get(share.level, share.level)

        shared_entries = list(entries.values())
        for entry in shared_entries:
            entry["is_new"], entry["is_updated"] = _flags(entry["motion"], entry["shared_at"])
        if sort == "name":
            shared_entries.sort(key=lambda e: (e["motion"].title or "").lower())
        else:
            shared_entries.sort(key=lambda e: e["shared_at"], reverse=True)
        context["shared_entries"] = shared_entries
        context["new_count"] = sum(1 for e in shared_entries if e["is_new"]) + sum(
            1 for d in folder_documents if getattr(d, "is_new", False)
        )
        context["updated_count"] = sum(1 for e in shared_entries if e["is_updated"]) + sum(
            1 for d in folder_documents if getattr(d, "is_updated", False)
        )
        return context
