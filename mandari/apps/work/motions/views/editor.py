# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Motion/Antrag views for the Work module.
"""

import logging
from typing import Any

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.views.generic import TemplateView

logger = logging.getLogger("apps.work.motions")


from apps.common.feldverschluesselung import sortiert
from apps.common.formatting import member_initials, member_name
from apps.common.mixins import WorkViewMixin
from apps.work.befehle import antraege, ausfuehren
from apps.work.rahmen import NeueVorlageMixin, neues_design
from apps.work.ris import wissensbasis
from apps.work.sanitize import safe_editor_html

from .. import editor_neu, references, vorschlaege
from ..forms import (
    MotionCommentForm,
    MotionStatusForm,
)
from ..models import (
    DocumentFolder,
    Motion,
    MotionApproval,
    MotionShare,
    MotionTemplate,
    MotionType,
    OrganizationLetterhead,
    content_fingerprint,
)
from ..satz import editor_schriften, satz_konfig
from ..services import MotionAIService
from ._helpers import _flatten_folder_tree, _get_org_folder_or_404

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


def e2e_daten(kommentar: Any, motion: Any) -> dict[str, Any] | None:
    """Verschlüsselter Kommentar für den Browser: Ereignis, Stelle und angezeigter Autor (Issue #1697)."""
    from apps.work.e2e.dienste import ereignis_fuer
    from apps.work.e2e.models import matrix_kennung

    ereignis = ereignis_fuer(kommentar, motion.organization_id)
    if ereignis is None:
        return None
    autor = matrix_kennung(kommentar.author_id) if kommentar.author_id else ""
    return {
        "ereignis": ereignis,
        "art": "dokument",
        "ort": str(motion.pk),
        "kommentar": str(kommentar.pk),
        "autor": autor,
    }


def _cursor_farbe(user_id: Any) -> str:
    """Farbe des Cursors in der Live-Bearbeitung (fest je Person)."""
    farben = ["#3b82f6", "#ef4444", "#22c55e", "#f59e0b", "#8b5cf6", "#ec4899", "#14b8a6", "#f97316"]
    return farben[hash(str(user_id)) % len(farben)]


def _externe_kennzeichnen(comments: Any, motion: Any) -> None:
    """
    Kommentare und Antworten von Mitgliedern anderer Organisationen kennzeichnen (Issue #582): ``extern_org`` ist deren
    Organisation, sonst ``None``. Die Antworten müssen vorgeladen sein (``prefetch_related``), sonst ginge die Angabe
    beim nächsten Abruf verloren.
    """
    for comment in comments:
        for eintrag in (comment, *comment.replies.all()):
            autor = eintrag.author
            eintrag.extern_org = (
                autor.organization if autor is not None and autor.organization_id != motion.organization_id else None
            )


def _autor_name(eintrag: Any, e2e: bool = False) -> str:
    """
    Name der verfassenden Person, bei Mitgliedern anderer Organisationen mit deren Namen („Extern · …“) und, wenn die
    Eigentümerin Kommentare Ende-zu-Ende verschlüsselt (``e2e``), mit dem Vermerk, dass dieser es nicht ist.
    """
    name = member_name(eintrag.author)
    extern = getattr(eintrag, "extern_org", None)
    if extern is None:
        return name
    vermerk = ", nicht Ende-zu-Ende verschlüsselt" if e2e else ""
    return f"{name} (Extern · {extern.name}{vermerk})"


def _inline_kommentare(comments: Any, motion: Any) -> list[dict[str, Any]]:
    """Kommentare mit markierter Stelle (``mark_id``) als JSON für den Editor (Popup und Rand)."""
    daten = []
    e2e = motion.comments_end_to_end()
    for comment in comments:
        if not comment.mark_id:
            continue
        daten.append(
            {
                "id": str(comment.id),
                "author_id": str(comment.author_id) if comment.author_id else "",
                "mark_id": str(comment.mark_id),
                "content": comment.content,
                # Ende-zu-Ende verschlüsselt (Issue #1697): der Browser entschlüsselt und füllt ``content``
                "e2e": e2e_daten(comment, motion),
                "selected_text": comment.selected_text or "",
                # Änderungsvorschlag (#856): Ersatz für die Stelle, None = gewöhnlicher Kommentar
                "vorschlag": comment.vorschlag,
                "vorschlag_angenommen": comment.vorschlag_angenommen,
                # Vom KI-Assistenten formuliert (#1584): am Rand als KI-Vorschlag gekennzeichnet
                "ki": comment.ki_erzeugt,
                "notiz": vorschlaege.notiz(comment),
                "author_name": _autor_name(comment, e2e),
                "author_initials": member_initials(comment.author),
                "created_at": comment.created_at.isoformat(),
                "is_resolved": comment.is_resolved,
                "replies": [
                    {
                        "id": str(reply.id),
                        "content": reply.content,
                        "e2e": e2e_daten(reply, motion),
                        "author_name": _autor_name(reply, e2e),
                        "author_initials": member_initials(reply.author),
                        "created_at": reply.created_at.isoformat(),
                    }
                    for reply in comment.replies.all()
                ],
            }
        )
    return daten


def e2e_konfig(motion: Any, membership: Any) -> dict[str, Any]:
    """
    Schreibt diese Person im Editor verschlüsselt? Nur Mitglieder der Gruppe der eigenen Organisation. Den Schalter
    liest sie aus der mit dem Dokument vorgeladenen Organisation (``organization__e2e_raum``), ohne eigene Abfrage.
    """
    from apps.work.e2e import dienste

    raum = getattr(motion.organization, "e2e_raum", None)
    aktiv = bool(
        motion.organization_id == membership.organization_id
        and raum is not None
        and raum.aktiv
        and dienste.darf_teilnehmen(membership)
    )
    return {"aktiv": aktiv, "org": motion.organization.slug, "ort": str(motion.pk)}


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
            "sort_order", "created_at"
        )

        # Get templates
        context["templates"] = (
            MotionTemplate.objects.filter(organization=self.organization, is_active=True)
            .select_related("motion_type", "letterhead")
            .order_by("-is_default", "created_at")
        )
        # Für die Alpine-Komponente createMotion (json_script statt Inline-Skript, #172)
        context["template_options"] = [_template_option(template) for template in context["templates"]]
        default_type = next((t for t in context["document_types"] if t.is_default), None)
        context["default_document_type"] = str(default_type.id) if default_type else ""

        # Get letterheads
        context["letterheads"] = OrganizationLetterhead.objects.filter(
            organization=self.organization, is_active=True
        ).order_by("-is_default", "created_at")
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
        # Formular in die Form des Vertrags (work.document.create); geprüft und angelegt wird beim Befehl
        inhalt: dict[str, Any] = {"title": request.POST.get("title", "").strip()}
        summary = request.POST.get("summary", "").strip()
        if summary:
            inhalt["summary"] = summary
        for feld, formularfeld in (
            ("folder", "folder"),
            ("document_type", "document_type"),
            ("motion_type", "motion_type"),
            ("template", "template"),
            ("letterhead", "letterhead"),
            ("parent_document", "parent_motion"),
            ("visibility", "visibility"),
        ):
            wert = request.POST.get(formularfeld, "").strip()
            if wert:
                inhalt[feld] = wert
        ergebnis = ausfuehren(request, antraege.ANLEGEN, inhalt)
        if not ergebnis.ok:
            if ergebnis.problem is not None and ergebnis.problem.status == 404:
                raise Http404(ergebnis.meldung)
            messages.error(request, ergebnis.meldung)
            return self.render_to_response(self.get_context_data(**kwargs))
        messages.success(request, "Dokument erstellt. Sie können jetzt den Inhalt bearbeiten.")
        return redirect("work:document_editor", org_slug=self.organization.slug, motion_id=ergebnis.quittung.reference)


class DocumentEditorView(WorkViewMixin, TemplateView):
    """Merged document editor view (combines former detail + edit pages, Google Docs style)."""

    template_name = "work/motions/editor.html"
    permission_required = "motions.view"
    guest_allowed = True  # Zugriff wird share-basiert geprüft (can_access)

    def _neuer_editor(self) -> bool:
        return neues_design(self.organization) and self.request.GET.get("ansicht") != "bisher"

    def get_template_names(self) -> list[str]:
        return [EDITOR_NEU if self._neuer_editor() else EDITOR_BISHER]

    def _eingebettet(self) -> bool:
        """Editor im Fenster der Sitzungsvorbereitung (Redebeitrag als Dokument): ohne Seitenleiste von Work, rahmbar."""
        return self.request.GET.get("eingebettet") == "1"

    def _dokument(self, motion_id: Any) -> Motion:
        """
        Dokument der Organisation, sonst eines einer anderen Organisation, das die Person über eine Freigabe an ihre
        Organisation erreicht (Issue #582). Ohne Zugriff auf ein fremdes Dokument 404, wie bei jeder fremden Kennung.
        Organisation samt Schalter der Ende-zu-Ende-Verschlüsselung in derselben Abfrage (``e2e_konfig``).
        """
        gemerkt = getattr(self, "_dokument_gemerkt", None)
        if gemerkt is not None and str(gemerkt.id) == str(motion_id):
            return gemerkt
        abfrage = Motion.objects.select_related("organization__e2e_raum")
        motion = abfrage.filter(id=motion_id, organization=self.organization).first()
        if motion is None:
            motion = abfrage.filter(id=motion_id).exclude(organization=self.organization).first()
            if motion is None or motion.access_level(self.membership, status_lock=False) == "none":
                raise Http404("Dokument nicht gefunden")
        self._dokument_gemerkt = motion
        return motion

    def get(self, request, *args, **kwargs):
        motion = self._dokument(kwargs.get("motion_id"))
        if motion.is_external_for(self.membership) and self._get_access_level(motion) == "view":
            # Nur Lesen: die Leseansicht unter „Mit uns geteilt“ (Issue #582)
            return redirect("work:geteiltes_dokument", org_slug=self.organization.slug, motion_id=motion.id)
        response = super().get(request, *args, **kwargs)
        if self._eingebettet():
            # Nur Seiten derselben Herkunft dürfen den Editor rahmen (wie frame-ancestors 'self' der CSP); sonst bleibt
            # die Voreinstellung DENY der XFrameOptionsMiddleware
            response["X-Frame-Options"] = "SAMEORIGIN"
        return response

    def _kontext_extern(self, context: dict[str, Any], motion: Motion, access_level: str) -> dict[str, Any]:
        """
        Editor für Mitglieder anderer Organisationen (Issue #582): Titel und Text mit der Stufe „Bearbeiten“, Kommentare
        und Änderungsvorschläge ab „Kommentieren“, sonst nichts. Keine Angaben, Aufgaben, Abstimmung, Freigaben, KI,
        Briefpapier, Versionen oder Verwaltung; die Seite gilt wie für Gäste (``is_guest``), dazu ``ist_extern``.
        Kommentare nur aus ``Motion.comments_for``.
        """
        from django.db.models import Prefetch

        membership = self.membership
        sichtbar = motion.comments_for(membership).select_related("author__user", "author__organization")
        comments = list(
            sichtbar.filter(parent__isnull=True)
            .prefetch_related(Prefetch("replies", queryset=sichtbar.order_by("created_at")))
            .order_by("created_at")
        )
        _externe_kennzeichnen(comments, motion)
        inline_comments_data = _inline_kommentare(comments, motion)
        neu = self._neuer_editor()
        can_edit = access_level in ("edit", "admin")
        context.update(
            {
                "motion": motion,
                "motion_content": safe_editor_html(motion.get_content_decrypted()),
                "access_level": access_level,
                "is_author": False,
                "can_edit": can_edit,
                "can_comment": motion.can_comment(membership),
                # Die Eigentümerin verschlüsselt Kommentare Ende-zu-Ende: eigene Kommentare sind es nicht (Hinweis)
                "kommentare_e2e": motion.comments_end_to_end(),
                "can_delete": False,
                # Oberfläche wie für Gäste: keine Verwaltung, kein Status, keine KI (Entscheidung 10)
                "is_guest": True,
                "ist_extern": True,
                "eigentuemerin": motion.organization,
                "is_sworn_in_only": False,
                "download_blocked": not motion.can_download(membership),
                "comments": comments,
                "inline_comments_data": inline_comments_data,
                "documents": [],
                "can_edit_attachments": False,
                "revisions": [],
                "can_share": False,
                "approvals": [],
                "ai_available": False,
                "ai_quota": {},
                "letterheads_json": [],
                "collab_color": _cursor_farbe(self.request.user.id),
            }
        )
        if neu:
            context |= editor_neu.kontext(
                motion=motion, membership=membership, comments=comments, approvals=[], darf_steuern=False
            )
        konfig = self._build_editor_config(
            motion=motion,
            access_level=access_level,
            ai_quota={},
            letterhead=None,
            letterheads_json=[],
            inline_comments_data=inline_comments_data,
            collab_color=context["collab_color"],
            neu=neu,
        )
        konfig.update(
            {
                # Briefpapier, Dokumenttyp und Entscheidungen der Eigentümerin bleiben dort
                "letterheadName": "",
                "erledigenAlle": False,
                "entwurfKennzeichnen": False,
                "vorlageSpeichern": None,
                "extern": {"organisation": motion.organization.name},
            }
        )
        konfig["urls"]["documents"] = reverse(
            "work:organisationsfreigaben", kwargs={"org_slug": self.organization.slug}
        )
        context["editor_config"] = konfig
        return context

    def _zugriff_protokollieren(self, motion: Motion) -> bool:
        """
        Aufruf eines nichtöffentlichen Dokuments protokollieren? Immer, außer beim Nachladen der offenen Seite
        (Echtzeit, Kopf ``X-Echtzeit``, Issue #1821): dann ein Eintrag je Person und Dokument in zehn Minuten wie bei der
        Live-Kollaboration. Der Kopf lässt sich setzen; mehr als die Drosselung erreicht er nicht.
        """
        if not self.request.headers.get("X-Echtzeit"):
            return True
        from django.core.cache import cache

        from ..consumers import LIVE_ACCESS_LOG_SECONDS

        schluessel = f"work:noe-zugriff:echtzeit:{self.membership.pk}:{motion.pk}"
        return bool(cache.add(schluessel, 1, timeout=LIVE_ACCESS_LOG_SECONDS))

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
        context["eingebettet"] = self._eingebettet()

        motion = self._dokument(kwargs.get("motion_id"))

        access_level = self._get_access_level(motion)
        if access_level == "none":
            raise PermissionDenied("Keine Berechtigung für dieses Dokument.")
        if motion.is_external_for(self.membership):
            # Dokument einer anderen Organisation über eine Freigabe an diese (Issue #582): eigener, enger Kontext
            return self._kontext_extern(context, motion, access_level)
        # „Nichtöffentliche Vorgänge“ (Issue #873): jeder Aufruf steht in der Änderungshistorie
        context["is_sworn_in_only"] = motion.is_sworn_in_only()
        if context["is_sworn_in_only"] and self._zugriff_protokollieren(motion):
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

        # Comments (Organisation der Verfassenden für die Kennzeichnung „Extern“, Issue #582)
        comments = list(
            motion.comments.filter(parent__isnull=True)
            .select_related("author__user", "author__organization")
            .prefetch_related("replies__author__user", "replies__author__organization")
            .order_by("created_at")
        )
        _externe_kennzeichnen(comments, motion)
        context["comments"] = comments
        # Kommentare von Mitgliedern anderer Organisationen sind dann als nicht Ende-zu-Ende verschlüsselt gekennzeichnet
        context["kommentare_e2e"] = motion.comments_end_to_end()

        # Serialize inline comments (with mark_id) as JSON for click-on-mark popup
        inline_comments_data = _inline_kommentare(comments, motion)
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

        context["org_members"] = sortiert(
            Membership.objects.filter(organization=self.organization, is_active=True).select_related("user"),
            "user__first_name",
            "user__last_name",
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

        # Antrag in dieser oder einer anderen Installation (Issue #542), mit denselben Angaben für die Seite. Eine
        # Einreichung bei einer anderen Installation setzt immer administration_status; ohne ihn keine Abfrage
        # (Abfragebudget der Editor-Seite)
        context["ris_application"] = motion.session_application or (
            administration_feedback.remote_application(motion) if motion.administration_status else None
        )
        # Bei ausgeschaltetem Sitzungsdienst der zuletzt bekannte Stand mit Datum (Issue #1590)
        context["ris_feedback_stand"] = administration_feedback.anzeigestand(motion)
        context["ris_feedback"] = context["ris_feedback_stand"].feedback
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
        # Recherche der Schreibhilfe in den Ratsdaten (Issue #1488, Schritt 3): KI und das Recht, Ratsdaten zu sehen
        context["ki_ratsdaten"] = context["ai_available"] and self.membership.has_permission("ris.view")
        context["ki_eigene_quellen"] = context["ki_ratsdaten"] and wissensbasis.verfuegbar(
            self.organization, self.membership
        )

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
        context["collab_color"] = _cursor_farbe(self.request.user.id)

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
            # Ende-zu-Ende-Verschlüsselung der Kommentare (Issue #1697): Kommentare der Gruppe nur verschlüsselt
            "e2e": e2e_konfig(motion, self.membership),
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
        # Auch ein Dokument einer anderen Organisation über eine Freigabe (Issue #582); die Befehle prüfen selbst
        motion = self._dokument(motion_id)

        # Ohne Schreibstufe: 403 für den Editor bzw. zurück zur Liste (die Befehle prüfen dieselbe Regel selbst)
        if self._get_access_level(motion) not in ("edit", "admin"):
            if motion.is_external_for(self.membership):
                # Dokument einer anderen Organisation ohne Schreibstufe (Issue #582): 403, keine Weiterleitung in die
                # eigene Dokumentliste
                raise PermissionDenied("Keine Berechtigung für dieses Dokument.")
            return self._keine_berechtigung(request)

        action = request.POST.get("action", "save")
        # Gäste und Mitglieder anderer Organisationen bearbeiten nur Titel und Inhalt; Papierkorb, Metadaten und das
        # Formular bleiben Mitgliedern vorbehalten (Issue #76, #582)
        eingeschraenkt = getattr(self.membership, "is_guest", False) or motion.is_external_for(self.membership)
        if eingeschraenkt and action != "save":
            return JsonResponse({"error": "Keine Berechtigung"}, status=403)
        if action == "delete":
            return self._in_den_papierkorb(request, motion)
        if action == "save":
            # Nur, was der Editor schickt: Fremde Formulare, die versehentlich hierher posten (der Teilen-Dialog tat es
            # mit leerem Ziel), leerten sonst Text, Dokumenttyp und Briefpapier (#1018)
            if not {"content", "title", "document_type_id", "letterhead_id", "summary"} & set(request.POST):
                return JsonResponse({"error": "Unbekannte Aktion"}, status=400)
            return self._speichern(request, motion)
        # Metadaten (Bezug, Zuständigkeit …) setzt document_meta (Issue #586)
        return JsonResponse({"error": "Unbekannte Aktion"}, status=400)

    def _in_den_papierkorb(self, request: HttpRequest, motion: Motion) -> HttpResponse:
        """Dokument in den Papierkorb (Befehl ``work.document.trash``): eigene Dokumente bzw. motions.delete."""
        ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
        ergebnis = ausfuehren(request, antraege.IN_DEN_PAPIERKORB, {"document": str(motion.id)})
        if ergebnis.ok:
            if ajax:
                return JsonResponse({"success": True, "redirect": True})
            messages.success(request, "Dokument wurde in den Papierkorb verschoben.")
            return redirect("work:documents", org_slug=self.organization.slug)
        problem = ergebnis.problem
        if problem is not None and problem.status >= 500:
            logger.error("[DocumentEditor] DELETE FAILED (%s)", problem.kind)
            if ajax:
                return JsonResponse({"error": "Löschen fehlgeschlagen."}, status=500)
            messages.error(request, "Löschen fehlgeschlagen.")
            return redirect("work:document_editor", org_slug=self.organization.slug, motion_id=motion.id)
        if ajax:
            return JsonResponse({"error": "Keine Berechtigung"}, status=403)
        messages.error(request, "Keine Berechtigung.")
        return redirect("work:document_editor", org_slug=self.organization.slug, motion_id=motion.id)

    @staticmethod
    def _speicher_inhalt(request: HttpRequest, motion: Motion) -> dict[str, Any]:
        """Speicher-POST des Editors in die Form des Vertrags ``work.document.save``; nur mitgeschickte Felder."""
        post = request.POST
        inhalt: dict[str, Any] = {"document": str(motion.id)}
        if "title" in post:
            inhalt["title"] = post.get("title", "").strip()
        if "summary" in post:
            inhalt["summary"] = post.get("summary", "").strip()
        if "document_type_id" in post:
            inhalt["document_type"] = post.get("document_type_id", "").strip() or None
        if "letterhead_id" in post:
            inhalt["letterhead"] = post.get("letterhead_id", "").strip() or None
        if "content" in post:
            inhalt["content"] = post.get("content", "")
            if "change_summary" in post:
                inhalt["change_summary"] = post.get("change_summary", "")
        for feld in ("base_content_hash", "meta_version"):
            wert = post.get(feld, "").strip()
            if wert:
                inhalt[feld] = wert
        if post.get("force") == "1":
            inhalt["force"] = True
        return inhalt

    def _speichern(self, request: HttpRequest, motion: Motion) -> HttpResponse:
        """Titel, Angaben und Text speichern (Befehl ``work.document.save``); Antworten wie bisher."""
        ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
        inhalt = self._speicher_inhalt(request, motion)
        ergebnis = ausfuehren(request, antraege.SPEICHERN, inhalt)
        if ergebnis.ok:
            daten = ergebnis.quittung.data if ergebnis.quittung else {}
            if not ajax:
                messages.success(request, "Änderungen gespeichert.")
                return redirect("work:document_editor", org_slug=self.organization.slug, motion_id=motion.id)
            antwort: dict[str, Any] = {"success": True, "saved_at": timezone.now().isoformat()}
            if "content" in inhalt:
                antwort["content_hash"] = daten.get("content_hash")
                if {"title", "document_type", "letterhead"} & set(inhalt):
                    antwort["meta_version"] = daten.get("meta_version")
            else:
                antwort["meta_version"] = daten.get("meta_version")
            return JsonResponse(antwort)

        problem = ergebnis.problem
        assert problem is not None
        if problem.status == 403:
            return self._keine_berechtigung(request)
        if problem.status == 409:
            # Text inzwischen anders gespeichert (#184) bzw. Titel, Typ oder Briefpapier überholt (#1199)
            if not ajax:
                messages.error(request, problem.detail)
                return redirect("work:document_editor", org_slug=self.organization.slug, motion_id=motion.id)
            fehler = "conflict" if problem.kind == "konflikt" else "meta_ueberholt"
            return JsonResponse({"error": fehler, "message": problem.detail, **problem.extensions}, status=409)
        if problem.status >= 500:
            logger.error("[DocumentEditor] SAVE FAILED (%s)", problem.kind)
            if ajax:
                return JsonResponse({"error": "Speichern fehlgeschlagen."}, status=500)
            messages.error(request, "Speichern fehlgeschlagen.")
            return redirect("work:document_editor", org_slug=self.organization.slug, motion_id=motion.id)
        return JsonResponse({"error": ergebnis.meldung}, status=400 if problem.status == 422 else problem.status)

    def _keine_berechtigung(self, request: HttpRequest) -> HttpResponse:
        """Antwort ohne Schreibstufe: 403 für den Editor, sonst Hinweis und zurück zur Liste."""
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse({"error": "Keine Berechtigung"}, status=403)
        messages.error(request, "Keine Berechtigung.")
        return redirect("work:documents", org_slug=self.organization.slug)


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
                .order_by("-updated_at")
            )
            if sort == "name":
                # Der Titel ist verschlüsselt (#1695): nach dem Laden sortieren
                folder_documents.sort(key=lambda d: (d.title or "").casefold())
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
