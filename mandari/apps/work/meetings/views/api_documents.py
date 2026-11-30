# SPDX-License-Identifier: AGPL-3.0-or-later
"""
JSON-APIs für ergänzende Dokumente (Links, Uploads, OParl-Referenzen) und
seitenbezogene Datei-Anmerkungen der Sitzungsvorbereitung. Jede Änderung ist ein
Befehl (``apps/work/befehle/vorbereitung.py``, Issue #1590).
"""

from django.http import JsonResponse
from django.views import View

from apps.common.mixins import WorkViewMixin
from apps.work.befehle import ausfuehren, formulare
from apps.work.befehle import vorbereitung as befehle
from apps.work.files import attachment_response

from .. import selectors
from ..serializers import serialize_document, serialize_file_annotation, serialize_new_document
from ._helpers import befehl_fehler, request_payload, unauthorized


class SupplementaryDocumentAPIView(WorkViewMixin, View):
    """
    API: Ergänzende Dokumente (Links + Uploads + OParl-Referenzen).

    POST mit JSON ergänzt einen Verweis (``work.supplementary_document.add_link``), mit Multipart eine Datei
    (``work.supplementary_document.upload``, die Datei geht als Anlage des Befehls mit); DELETE entfernt eine eigene
    Anlage (``work.supplementary_document.delete``).
    """

    permission_required = "meetings.prepare"

    def get(self, request, *args, **kwargs):
        agenda_item = selectors.get_org_agenda_item_or_404(self.organization, self.kwargs["item_id"])
        # TOP-Anhänge + über Gremien geteilte Vorlagen-Anhänge der eigenen Org
        docs = selectors.documents_with_annotation_counts(self.organization, agenda_item)
        return JsonResponse({"documents": [serialize_document(d, agenda_item.id, count) for d, count in docs]})

    def post(self, request, *args, **kwargs):
        bodies = selectors.organization_bodies(self.organization)
        if bodies is None or not self.membership:
            return unauthorized()
        meeting = selectors.get_meeting_or_404(bodies, self.kwargs["meeting_id"])
        agenda_item = selectors.get_agenda_item_or_404(self.kwargs["item_id"], meeting)

        # Unterstützt sowohl JSON (Links) als auch Multipart (Uploads)
        if request.content_type and "multipart" in request.content_type:
            datei = request.FILES.get("file")
            angaben, anlagen = formulare.anlagen([datei] if datei else [])
            inhalt = befehle.inhalt_datei(agenda_item.id, request.POST, angaben[0] if angaben else None)
            ergebnis = ausfuehren(request, befehle.DATEI_HOCHLADEN, inhalt, anlagen=anlagen)
        else:
            inhalt = befehle.inhalt_verweis(agenda_item.id, request_payload(request))
            ergebnis = ausfuehren(request, befehle.VERWEIS_ANLEGEN, inhalt)
        if ergebnis.quittung is None:
            return befehl_fehler(ergebnis)
        doc = selectors.get_supplementary_document(self.organization, ergebnis.quittung.aggregate_id)
        return JsonResponse({"success": True, "document": serialize_new_document(doc) if doc else None})

    def delete(self, request, *args, **kwargs):
        if not self.membership:
            return unauthorized()
        doc_id = self.kwargs.get("doc_id") or self.kwargs.get("link_id")
        ergebnis = ausfuehren(request, befehle.ANLAGE_ENTFERNEN, {"document": str(doc_id)})
        if not ergebnis.ok:
            return befehl_fehler(ergebnis)
        return JsonResponse({"success": True})


class SupplementaryDocumentDownloadView(WorkViewMixin, View):
    """
    Hochgeladene Anlage der Sitzungsvorbereitung herunterladen bzw. als PDF-Vorschau zeigen.

    Anlagen gehen nicht über ``/media/`` hinaus (apps/work/files.py), sondern nur hier: für
    Mitglieder der eigenen Organisation mit Vorbereitungsrecht (wie die Dokument-API).
    ``?vorschau=1`` liefert PDF eingebettet für den Vorschau-Rahmen.
    """

    permission_required = "meetings.prepare"

    def get(self, request, *args, **kwargs):
        doc = selectors.get_uploaded_document_or_404(self.organization, self.kwargs["doc_id"])
        return attachment_response(doc.file, doc.filename, allow_pdf_inline="vorschau" in request.GET)


class FileAnnotationAPIView(WorkViewMixin, View):
    """
    API: Seitenbezogene Anmerkungen direkt an PDF-Dateien.

    Anker-Typen (anchor_type in der URL):
    - "oparl": OParlFile aus dem Ratsinformationssystem — Org-Grenze über die
      Körperschaften der Organisation (Datei muss zu einem verknüpften Body
      gehören, sonst 404)
    - "doc": eigene Anlage (AgendaSupplementaryDocument, organization=eigene
      Org, sonst 404)

    Anmerkungen sind org-weit sichtbar (wie Fraktionskommentare);
    DELETE darf nur der Autor (sonst 403). POST sendet ``work.file_annotation.create``,
    DELETE ``work.file_annotation.delete``.
    """

    permission_required = "meetings.prepare"

    def _resolve_anchor(self):
        """Anker auflösen; außerhalb der Org-Grenze wird 404 geworfen."""
        return selectors.resolve_file_anchor(self.organization, self.kwargs.get("anchor_type"), self.kwargs["file_id"])

    def get(self, request, *args, **kwargs):
        if not self.membership:
            return unauthorized()
        annotations = selectors.file_annotations(self.organization, self._resolve_anchor())
        return JsonResponse(
            {
                "annotations": [serialize_file_annotation(a, self.membership) for a in annotations],
                "count": len(annotations),
            }
        )

    def post(self, request, *args, **kwargs):
        if not self.membership:
            return unauthorized()
        # Unbekannte Art oder Datei außerhalb der Org-Grenze: 404 wie bisher, vor dem Befehl
        self._resolve_anchor()
        inhalt = befehle.inhalt_anmerkung(
            self.kwargs.get("anchor_type"), self.kwargs["file_id"], request_payload(request)
        )
        ergebnis = ausfuehren(request, befehle.ANMERKUNG_SCHREIBEN, inhalt)
        if ergebnis.quittung is None:
            return befehl_fehler(ergebnis)
        annotation = selectors.get_file_annotation(self.organization, ergebnis.quittung.aggregate_id)
        return JsonResponse(
            {
                "success": True,
                "annotation": serialize_file_annotation(annotation, self.membership) if annotation else None,
                "count": ergebnis.quittung.data.get("count", 0),
            }
        )

    def delete(self, request, *args, **kwargs):
        if not self.membership:
            return unauthorized()
        # Org-Grenze strikt: fremde Organisationen sehen die Anmerkung nicht (404), fremde Autoren 403
        ergebnis = ausfuehren(request, befehle.ANMERKUNG_LOESCHEN, {"annotation": str(self.kwargs["annotation_id"])})
        if not ergebnis.ok:
            return befehl_fehler(ergebnis)
        return JsonResponse({"success": True})
