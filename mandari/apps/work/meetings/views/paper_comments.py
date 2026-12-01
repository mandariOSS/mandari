# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Kommentare zu OParl-Vorlagen (gremienübergreifende Zusammenarbeit). Anlegen und Löschen sind Befehle
(``work.paper_comment.create`` und ``.delete`` in ``apps/work/befehle/vorbereitung.py``, Issue #1590).
"""

from django.http import JsonResponse
from django.views import View

from apps.common.mixins import WorkViewMixin
from apps.work.befehle import ausfuehren
from apps.work.befehle import vorbereitung as befehle

from .. import selectors
from ..serializers import decrypted, serialize_paper_comment
from ._helpers import befehl_fehler, request_payload, unauthorized


class PaperCommentAPIView(WorkViewMixin, View):
    """API endpoint for comments on OParl Papers (cross-committee collaboration)."""

    permission_required = "meetings.prepare"

    def get(self, request, *args, **kwargs):
        if not self.membership:
            return unauthorized()
        paper = selectors.get_org_paper_or_404(self.organization, self.kwargs["paper_id"])
        comments = selectors.visible_paper_comments(paper, self.membership)
        return JsonResponse({"comments": [serialize_paper_comment(c, self.membership) for c in comments]})

    def post(self, request, *args, **kwargs):
        if not self.membership:
            return unauthorized()
        paper = selectors.get_org_paper_or_404(self.organization, self.kwargs["paper_id"])
        ergebnis = ausfuehren(
            request, befehle.KOMMENTAR_SCHREIBEN, befehle.inhalt_kommentar(paper.id, request_payload(request))
        )
        if ergebnis.quittung is None:
            return befehl_fehler(ergebnis)
        comment = selectors.get_paper_comment(self.organization, ergebnis.quittung.aggregate_id)
        if comment is None:
            # Inzwischen wieder gelöscht (etwa aus einem zweiten Fenster): gespeichert war er
            return JsonResponse({"success": True, "comment": None})
        return JsonResponse(
            {
                "success": True,
                "comment": {
                    "id": str(comment.id),
                    "content": decrypted(comment, "content"),
                    "visibility_display": comment.get_visibility_display(),
                    "is_recommendation": comment.is_recommendation,
                    "author": self.membership.user.get_display_name(),
                    "organization": self.organization.name,
                },
            }
        )

    def delete(self, request, *args, **kwargs):
        if not self.membership:
            return unauthorized()
        ergebnis = ausfuehren(request, befehle.KOMMENTAR_LOESCHEN, {"comment": str(self.kwargs["comment_id"])})
        if not ergebnis.ok:
            return befehl_fehler(ergebnis)
        return JsonResponse({"success": True})
