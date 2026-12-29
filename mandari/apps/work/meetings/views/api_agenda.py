# SPDX-License-Identifier: AGPL-3.0-or-later
"""
JSON-APIs der Sitzungsvorbereitung je TOP: Position, private Notiz, Redebeitrag (auch als Dokument),
Diskussions-Thread und Beratungsverlauf. Die Views parsen die Anfrage, prüfen Mitgliedschaft und
Org-Grenze, lesen über ``selectors`` und senden jede Änderung als Befehl
(``apps/work/befehle/vorbereitung.py``, Issue #1590).
"""

from django.http import Http404, JsonResponse
from django.urls import reverse
from django.views import View

from apps.common.mixins import WorkViewMixin
from apps.work.befehle import ausfuehren
from apps.work.befehle import vorbereitung as befehle

from .. import selectors, verlauf
from ..models import PaperComment
from ..serializers import (
    decrypted,
    serialize_agenda_note,
    serialize_paper_comment_as_note,
    serialize_position,
    serialize_shared_speech,
    serialize_speech_note,
)
from ._helpers import befehl_fehler, request_payload, unauthorized


class AgendaPositionAPIView(WorkViewMixin, View):
    """
    API: Org-weite Position zu einem TOP (Position, Begründung, Ergebnis).

    POST unterstützt partielle, idempotente Saves (Debounce-Auto-Save):
    nur die übergebenen Felder position / position_text / is_final / reasoning /
    outcome / speaker werden geändert (Befehl ``work.agenda_item_position.save``).

    GET liefert die eigene Position plus die Positionen derselben
    Organisation aus anderen Gremien/Sitzungen zur selben Vorlage
    ("Entscheidungen übergreifend").
    """

    permission_required = "meetings.prepare"

    def _get_item(self):
        bodies = selectors.organization_bodies(self.organization)
        if bodies is None:
            return None, None
        meeting = selectors.get_meeting_or_404(bodies, self.kwargs["meeting_id"])
        agenda_item = selectors.get_agenda_item_or_404(self.kwargs["item_id"], meeting)
        return meeting, agenda_item

    def get(self, request, *args, **kwargs):
        meeting, agenda_item = self._get_item()
        if agenda_item is None or not self.membership:
            return unauthorized()

        position = selectors.get_position(self.organization, agenda_item)
        cross = selectors.cross_positions(self.organization, [agenda_item])
        return JsonResponse(
            {"position": serialize_position(position), "cross_positions": cross.get(agenda_item.id, [])}
        )

    def post(self, request, *args, **kwargs):
        meeting, agenda_item = self._get_item()
        if agenda_item is None or not self.membership:
            return unauthorized()

        inhalt = befehle.inhalt_position(agenda_item.id, request_payload(request))
        ergebnis = ausfuehren(request, befehle.POSITION_SPEICHERN, inhalt)
        if not ergebnis.ok:
            return befehl_fehler(ergebnis)
        position = selectors.get_position(self.organization, agenda_item)
        return JsonResponse(
            {"success": True, **serialize_position(position), "set_by": self.membership.user.get_display_name()}
        )


class AgendaPositionEntscheidungView(WorkViewMixin, View):
    """
    API: Entscheidungen zu den Abläufen einer Vorlage (Issue #1839), nur POST. ``uebernehmen`` und ``verwerfen``: die
    vorgeschlagene Position aus der letzten Beratung; ``kenntnis``: der Hinweis auf ein abweichendes Ergebnis. Die Antwort
    nennt Position und eigenen Redebeitrag, denn „Übernehmen“ bringt auch die Redenotizen mit.
    """

    permission_required = "meetings.prepare"
    http_method_names = ["post"]
    BEFEHLE = {
        "uebernehmen": befehle.POSITION_UEBERNEHMEN,
        "verwerfen": befehle.POSITION_VERWERFEN,
        "kenntnis": befehle.ERGEBNIS_BESTAETIGEN,
    }

    def post(self, request, *args, **kwargs):
        if not self.membership:
            return unauthorized()
        aktion = self.kwargs["aktion"]
        if aktion not in self.BEFEHLE:
            raise Http404
        agenda_item = selectors.get_org_agenda_item_or_404(self.organization, self.kwargs["item_id"])
        ergebnis = ausfuehren(request, self.BEFEHLE[aktion], befehle.inhalt_top(agenda_item.id))
        if not ergebnis.ok:
            return befehl_fehler(ergebnis)
        position = selectors.get_position(self.organization, agenda_item)
        gesetzt_von = position.set_by.user.get_display_name() if position and position.set_by else None
        eigener = selectors.get_own_speech(self.membership, agenda_item)
        return JsonResponse(
            {
                "success": True,
                **serialize_position(position),
                "set_by": gesetzt_von,
                "speech": serialize_speech_note(eigener, self.membership),
            }
        )


class PrivateNoteAPIView(WorkViewMixin, View):
    """API: Private Notiz pro User pro TOP (idempotenter Auto-Save, Befehl ``work.agenda_private_note.save``)."""

    permission_required = "meetings.prepare"

    def get(self, request, *args, **kwargs):
        if not self.membership:
            return unauthorized()
        note = selectors.get_private_note(self.membership, self.kwargs["item_id"])
        return JsonResponse({"content": decrypted(note, "content") if note else ""})

    def post(self, request, *args, **kwargs):
        if not self.membership:
            return unauthorized()
        agenda_item = selectors.get_org_agenda_item_or_404(self.organization, self.kwargs["item_id"])
        inhalt = befehle.inhalt_notiz(agenda_item.id, request_payload(request))
        ergebnis = ausfuehren(request, befehle.NOTIZ_SPEICHERN, inhalt)
        if not ergebnis.ok:
            return befehl_fehler(ergebnis)
        return JsonResponse({"success": True})


class SpeechNoteAPIView(WorkViewMixin, View):
    """
    API: Redebeitrag (pro User, mit Share-Toggle).

    POST unterstützt partielle, idempotente Saves: title / content /
    estimated_duration / is_shared / linked_document sind einzeln patchbar
    (Befehl ``work.agenda_speech_note.save``, DELETE ``work.agenda_speech_note.delete``).
    content enthält HTML (WYSIWYG); beim Speichern und Ausgeben wird es auf
    die Positivliste des Editors reduziert (apps/work/sanitize.py), der
    Teleprompter nutzt die noch engere Liste aus ``..sanitize``.

    "Dokument als Redebeitrag": linked_document verknüpft ein work.Motion-
    Dokument; die API liefert dessen Inhalt read-only als Redetext
    (can_access-Prüfung, sonst 403).
    """

    permission_required = "meetings.prepare"

    def get(self, request, *args, **kwargs):
        if not self.membership:
            return unauthorized()
        agenda_item = selectors.get_org_agenda_item_or_404(self.organization, self.kwargs["item_id"])
        own = selectors.get_own_speech(self.membership, agenda_item)
        shared = selectors.shared_speeches(self.organization, agenda_item, exclude_author=self.membership)
        return JsonResponse(
            {
                "own": serialize_speech_note(own, self.membership),
                "shared": [serialize_shared_speech(s) for s in shared],
            }
        )

    def post(self, request, *args, **kwargs):
        if not self.membership:
            return unauthorized()
        agenda_item = selectors.get_org_agenda_item_or_404(self.organization, self.kwargs["item_id"])
        inhalt = befehle.inhalt_redebeitrag(agenda_item.id, request_payload(request))
        ergebnis = ausfuehren(request, befehle.REDEBEITRAG_SPEICHERN, inhalt)
        if not ergebnis.ok:
            return befehl_fehler(ergebnis)
        note = selectors.get_own_speech(self.membership, agenda_item)
        return JsonResponse(
            {
                "success": True,
                "is_shared": bool(note is not None and note.is_shared),
                "speech": serialize_speech_note(note, self.membership),
            }
        )

    def delete(self, request, *args, **kwargs):
        if not self.membership:
            return unauthorized()
        agenda_item = selectors.get_org_agenda_item_or_404(self.organization, self.kwargs["item_id"])
        ergebnis = ausfuehren(request, befehle.REDEBEITRAG_LOESCHEN, {"agenda_item": str(agenda_item.id)})
        if not ergebnis.ok:
            return befehl_fehler(ergebnis)
        return JsonResponse({"success": True})


class SpeechDocumentAPIView(WorkViewMixin, View):
    """
    API: Redebeitrag als Dokument (Issue #1861). POST sendet ``work.agenda_speech_note.create_document`` und liefert
    den Redebeitrag mit dem verknüpften Dokument und die Adresse des Dokumenteditors. Ein zweiter Aufruf legt nichts
    an, sondern liefert das schon verknüpfte Dokument.
    """

    permission_required = "meetings.prepare"

    def post(self, request, *args, **kwargs):
        if not self.membership:
            return unauthorized()
        agenda_item = selectors.get_org_agenda_item_or_404(self.organization, self.kwargs["item_id"])
        ergebnis = ausfuehren(
            request, befehle.REDEBEITRAG_ALS_DOKUMENT, befehle.inhalt_redebeitrag_dokument(agenda_item.id)
        )
        if ergebnis.quittung is None:
            return befehl_fehler(ergebnis)
        note = selectors.get_own_speech(self.membership, agenda_item)
        daten = ergebnis.quittung.data
        dokument = daten["document"]
        return JsonResponse(
            {
                "success": True,
                "created": bool(daten["created"]),
                "speech": serialize_speech_note(note, self.membership),
                "editor_url": reverse(
                    "work:document_editor", kwargs={"org_slug": self.organization.slug, "motion_id": dokument}
                ),
            }
        )


class AgendaVerlaufAPIView(WorkViewMixin, View):
    """
    API: Weg der Vorlage eines TOPs für den Reiter „Beratungsverlauf“ (Issue #1855): Stand-Satz, Einbringung,
    Stationen mit Ergebnis und Position der Organisation, dazwischen die Fraktionssitzungen (Issue #1826). Nur lesen; geladen erst beim Öffnen des Reiters.
    """

    permission_required = "meetings.prepare"

    def get(self, request, *args, **kwargs):
        if not self.membership:
            return unauthorized()
        bodies = selectors.organization_bodies(self.organization)
        if bodies is None:
            return unauthorized()
        meeting = selectors.get_meeting_or_404(bodies, self.kwargs["meeting_id"])
        agenda_item = selectors.get_agenda_item_or_404(self.kwargs["item_id"], meeting)
        return JsonResponse(verlauf.weg_der_vorlage(self.organization, agenda_item, self.membership))


class SpeechLinkableDocumentsAPIView(WorkViewMixin, View):
    """API: Dokumente der Organisation, die als Redebeitrag verknüpfbar sind."""

    permission_required = "meetings.prepare"

    def get(self, request, *args, **kwargs):
        if not self.membership:
            return unauthorized()
        docs = selectors.linkable_documents(self.membership, request.GET.get("q", "").strip())
        return JsonResponse(
            {"documents": [{"id": str(d.id), "title": d.title, "updated_at": d.updated_at.isoformat()} for d in docs]}
        )


class AgendaNotesAPIView(WorkViewMixin, View):
    """
    API: Einheitlicher Diskussions-Thread pro TOP.

    ARCHITEKTUR-ENTSCHEIDUNG:
    - TOP MIT Vorlage: Der Thread ist PaperComment (hängt am OParlPaper und
      ist damit automatisch im gesamten Beratungsverlauf sichtbar). POST
      legt hier einen PaperComment an, GET liefert die sichtbaren
      PaperComments plus (noch nicht migrierte) Alt-Notizen.
    - TOP OHNE Vorlage: AgendaItemNote (org-lokal) wie bisher.

    POST sendet ``work.agenda_item_note.create``, DELETE ``work.agenda_item_note.delete``. Nach jedem Speichern wird
    in die Channels-Gruppen gebroadcastet (Echtzeit); das 5-Sekunden-Polling der UI bleibt Fallback.
    """

    permission_required = "meetings.prepare"

    def get(self, request, *args, **kwargs):
        if not self.membership:
            return unauthorized()
        membership = self.membership
        item_id = self.kwargs["item_id"]
        agenda_item = selectors.find_agenda_item(item_id)

        result = [
            serialize_agenda_note(n, membership) for n in selectors.thread_notes(self.organization, item_id, membership)
        ]
        if agenda_item:
            foreign = selectors.consulting_notes(self.organization, [agenda_item]).get(agenda_item.id, [])
            foreign = sorted(foreign, key=lambda n: n.created_at, reverse=True)
            result += [
                serialize_agenda_note(n, membership, origin_meeting=getattr(n, "origin_meeting", None)) for n in foreign
            ]

        # TOP mit Vorlage: PaperComments sind der eigentliche Thread
        paper = selectors.get_primary_paper_for_item(agenda_item)
        if paper:
            comments = selectors.visible_paper_comments(paper, membership)
            result = [serialize_paper_comment_as_note(c, membership) for c in comments] + result

        result.sort(key=lambda n: n["created_at"], reverse=True)
        return JsonResponse({"notes": result})

    def post(self, request, *args, **kwargs):
        if not self.membership:
            return unauthorized()
        bodies = selectors.organization_bodies(self.organization)
        if bodies is None:
            return unauthorized()
        meeting = selectors.get_meeting_or_404(bodies, self.kwargs["meeting_id"])
        agenda_item = selectors.get_agenda_item_or_404(self.kwargs["item_id"], meeting)

        angaben = request_payload(request)
        verschluesselt = befehle.inhalt_verschluesselt(agenda_item.id, angaben)
        if verschluesselt is not None:
            ergebnis = ausfuehren(request, befehle.VERSCHLUESSELT_SCHREIBEN, verschluesselt)
        else:
            inhalt = befehle.inhalt_beitrag(agenda_item.id, angaben)
            ergebnis = ausfuehren(request, befehle.BEITRAG_SCHREIBEN, inhalt)
        if ergebnis.quittung is None:
            return befehl_fehler(ergebnis)
        quelle = str(ergebnis.quittung.data.get("source", ""))
        eintrag = selectors.thread_entry(self.organization, quelle, ergebnis.quittung.aggregate_id)
        if isinstance(eintrag, PaperComment):
            serialized = serialize_paper_comment_as_note(eintrag, self.membership)
        elif eintrag is not None:
            serialized = serialize_agenda_note(eintrag, self.membership)
        else:
            # Inzwischen wieder gelöscht (etwa aus einem zweiten Fenster): gespeichert war er
            serialized = None
        return JsonResponse({"success": True, "note": serialized})

    def delete(self, request, *args, **kwargs):
        if not self.membership:
            return unauthorized()
        # Einheitlicher Thread: ID kann Alt-Notiz ODER PaperComment sein
        ergebnis = ausfuehren(request, befehle.BEITRAG_LOESCHEN, {"note": str(self.kwargs["note_id"])})
        if not ergebnis.ok:
            return befehl_fehler(ergebnis)
        return JsonResponse({"success": True})
