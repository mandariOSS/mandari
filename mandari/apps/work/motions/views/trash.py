# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Motion/Antrag views for the Work module.
"""

import logging

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import TemplateView, View

logger = logging.getLogger("apps.work.motions")

from apps.common.feldverschluesselung import treffer_im_speicher
from apps.common.mixins import WorkViewMixin
from apps.work.befehle import antraege, ausfuehren
from apps.work.rahmen import NeueVorlageMixin

from .. import papierkorb
from ..models import (
    Motion,
)


def _visible_trash(membership):
    """Gelöschte Dokumente, die das Mitglied sehen darf – nie fremde private (Regel beim Befehl)."""
    return antraege.sichtbarer_papierkorb(membership)


def _can_purge(membership, motion):
    """Endgültig löschen: eigene Dokumente bzw. motions.delete (Motion.can_delete)."""
    return motion.can_delete(membership)


def _abgelehnt(ergebnis) -> None:
    """Wie bisher: nicht sichtbar 404, ohne Bearbeiten-Recht 403."""
    problem = ergebnis.problem
    if problem is not None and problem.status == 404:
        raise Http404(ergebnis.meldung)
    raise PermissionDenied(ergebnis.meldung)


# =============================================================================
# Trash (Papierkorb) Views
# =============================================================================


class MotionTrashView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """View deleted documents (Papierkorb)."""

    template_name = "work/motions/trash.html"
    neue_vorlage = "work/motions/neu/papierkorb.html"
    permission_required = "motions.view"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "documents"

        # Get only deleted motions
        deleted_motions = (
            _visible_trash(self.membership).select_related("author__user", "folder").order_by("-deleted_at")
        )

        # Search
        search = self.request.GET.get("q", "").strip()
        if search:
            # Die Zusammenfassung ist verschlüsselt (#1695): im Speicher suchen
            deleted_motions = deleted_motions.filter(
                pk__in=treffer_im_speicher(deleted_motions, search, "title", "summary")
            )
            context["search_query"] = search

        # Pagination
        paginator = Paginator(deleted_motions, 20)
        page = self.request.GET.get("page", 1)
        context["motions"] = paginator.get_page(page)
        context["paginator"] = paginator
        # „Endgültig löschen“ nur anbieten, wo es erlaubt ist (Motion.can_delete)
        context["purgeable_ids"] = {motion.id for motion in context["motions"] if _can_purge(self.membership, motion)}
        context["trash_count"] = _visible_trash(self.membership).count()
        # Mehrfachauswahl (Issue #1820): Wiederherstellen und endgültig Löschen verlangen „Eigene Anträge bearbeiten“
        context["auswahl_erlaubt"] = self.membership.has_permission("motions.edit")
        # Automatisch leeren (Issue #1820): je Dokument, wann es endgültig gelöscht wird
        for motion in context["motions"]:
            motion.loeschung_am = papierkorb.loeschung_am(motion, self.organization)
        tage = self.organization.papierkorb_tage
        context["papierkorb_frist"] = "3 Monaten" if tage == 90 else f"{tage} Tagen" if tage else ""

        return context


class MotionRestoreView(WorkViewMixin, View):
    """Restore a motion from trash (Befehl ``work.document.restore``)."""

    permission_required = "motions.edit"

    def post(self, request, *args, **kwargs):
        ergebnis = ausfuehren(request, antraege.WIEDERHERSTELLEN, {"document": str(kwargs.get("motion_id"))})
        if not ergebnis.ok:
            _abgelehnt(ergebnis)

        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse({"success": True})

        title = Motion.objects.values_list("title", flat=True).get(pk=ergebnis.quittung.reference)
        messages.success(request, f"'{title}' wurde wiederhergestellt.")
        return redirect("work:document_trash", org_slug=self.organization.slug)


class MotionPermanentDeleteView(WorkViewMixin, View):
    """Permanently delete a motion from trash (Befehl ``work.document.purge``)."""

    permission_required = "motions.edit"

    def post(self, request, *args, **kwargs):
        motion = get_object_or_404(_visible_trash(self.membership), id=kwargs.get("motion_id"))
        title = motion.title
        ergebnis = ausfuehren(request, antraege.ENDGUELTIG_LOESCHEN, {"document": str(motion.id)})
        if not ergebnis.ok:
            _abgelehnt(ergebnis)

        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse({"success": True})

        messages.success(request, f"'{title}' wurde endgültig gelöscht.")
        return redirect("work:document_trash", org_slug=self.organization.slug)


class MotionEmptyTrashView(WorkViewMixin, View):
    """Empty all items from trash (Befehl ``work.trash.empty``)."""

    permission_required = "motions.edit"

    def post(self, request, *args, **kwargs):
        # Nur, was das Mitglied endgültig löschen darf – nie fremde Dokumente
        ergebnis = ausfuehren(request, antraege.PAPIERKORB_LEEREN, {})
        if not ergebnis.ok:
            if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                return JsonResponse({"error": ergebnis.meldung}, status=ergebnis.problem.status)
            messages.error(request, ergebnis.meldung)
            return redirect("work:document_trash", org_slug=self.organization.slug)
        count = int(ergebnis.quittung.data.get("count", 0))

        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse({"success": True, "count": count})

        messages.success(request, f"Papierkorb geleert ({count} Dokumente gelöscht).")
        return redirect("work:document_trash", org_slug=self.organization.slug)
