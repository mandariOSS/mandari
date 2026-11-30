# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Motion/Antrag views for the Work module.
"""

import logging

from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.views.generic import View

logger = logging.getLogger("apps.work.motions")

from apps.common.formatting import member_name
from apps.common.mixins import WorkViewMixin
from apps.work.befehle import antraege, ausfuehren
from apps.work.sanitize import sanitize_editor_html

from ..models import (
    Motion,
)
from ._helpers import befehl_fehler

# =============================================================================
# Revision API Views (Version History)
# =============================================================================


class DocumentRevisionsAPIView(WorkViewMixin, View):
    """API endpoint listing all revisions for a document."""

    permission_required = "motions.view"
    guest_allowed = True  # Zugriff wird share-basiert geprüft (can_access)

    def get(self, request, *args, **kwargs):
        motion = get_object_or_404(Motion, id=kwargs.get("motion_id"), organization=self.organization)

        if not motion.can_access(self.membership):
            return JsonResponse({"error": "Keine Berechtigung"}, status=403)

        # Gäste: Historie erst ab Beginn ihrer Freigabe (Datenschutz)
        revisions = motion.revisions_for(self.membership).select_related("changed_by__user").order_by("-version")
        restricted_since = None
        if getattr(self.membership, "is_guest", False):
            since = motion.guest_share_since(self.membership)
            restricted_since = since.isoformat() if since else None

        data = []
        for rev in revisions:
            data.append(
                {
                    "id": str(rev.id),
                    "version": rev.version,
                    "change_summary": rev.change_summary,
                    "changed_by": member_name(rev.changed_by),
                    "created_at": rev.created_at.isoformat(),
                }
            )

        return JsonResponse({"success": True, "revisions": data, "restricted_since": restricted_since})


class DocumentRevisionDetailAPIView(WorkViewMixin, View):
    """API endpoint returning the content of a specific revision."""

    permission_required = "motions.view"
    guest_allowed = True  # Zugriff wird share-basiert geprüft (can_access)

    def get(self, request, *args, **kwargs):
        motion = get_object_or_404(Motion, id=kwargs.get("motion_id"), organization=self.organization)

        if not motion.can_access(self.membership):
            return JsonResponse({"error": "Keine Berechtigung"}, status=403)

        # Gäste: nur Versionen ab Beginn ihrer Freigabe (sonst 404 wie unbekannt)
        revision = get_object_or_404(motion.revisions_for(self.membership), id=kwargs.get("revision_id"))
        # „Nichtöffentliche Vorgänge“ (Issue #873): auch frühere Fassungen stehen in der Änderungshistorie
        if motion.is_sworn_in_only():
            from .. import non_public

            non_public.log_access(motion, self.membership, request, non_public.ACCESS_REVISION)

        return JsonResponse(
            {
                "success": True,
                "revision": {
                    "id": str(revision.id),
                    "version": revision.version,
                    # Wird im Editor als HTML angezeigt: nur die Positivliste (apps/work/sanitize.py)
                    "content": sanitize_editor_html(revision.get_content_decrypted()),
                    "change_summary": revision.change_summary,
                    "changed_by": member_name(revision.changed_by),
                    "created_at": revision.created_at.isoformat(),
                },
            }
        )


class DocumentRevisionRestoreView(WorkViewMixin, View):
    """Restore a document to a specific revision (Befehl ``work.revision.restore``)."""

    permission_required = "motions.edit"

    def post(self, request, *args, **kwargs):
        inhalt = {"document": str(kwargs.get("motion_id")), "revision": str(kwargs.get("revision_id"))}
        ergebnis = ausfuehren(request, antraege.FASSUNG_WIEDERHERSTELLEN, inhalt)
        if not ergebnis.ok:
            if ergebnis.problem is not None and ergebnis.problem.status == 404:
                raise Http404(ergebnis.meldung)
            if ergebnis.problem is not None and ergebnis.problem.status == 403:
                return JsonResponse({"error": "Keine Berechtigung"}, status=403)
            return befehl_fehler(ergebnis)
        return JsonResponse({"success": True, "version": ergebnis.quittung.data.get("version")})
