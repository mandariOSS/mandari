# SPDX-License-Identifier: AGPL-3.0-or-later
"""Seitenpanel eines Tagesordnungspunkts: Anzeige, Panel-Aktionen und Anhang-Download."""

import hashlib
import json
import logging

from django.core.exceptions import PermissionDenied
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.generic import TemplateView, View

from apps.common.feldverschluesselung import sortiert
from apps.common.mixins import WorkViewMixin
from apps.work.befehle import ausfuehren, protokoll, tagesordnung
from apps.work.files import attachment_response

from .. import agenda, sitzung
from .. import services as faction_services
from ..models import (
    FactionAgendaItem,
    FactionAgendaItemAttachment,
    FactionDecision,
)

logger = logging.getLogger(__name__)

from ..regeln import (
    GENEHMIGUNG_NUR_IN_SITZUNG,
    abstimmung_erfassbar,
)
from ..sitzungsarten import sitzung_oder_404
from ..visibility import can_view_item, can_view_item_with_parents, is_item_internal


def _visible_children(item, membership) -> list:
    """Unterpunkte, die das Mitglied sehen darf (NÖ-Unterpunkte öffentlicher TOPs nur für Vereidigte)."""
    from ..visibility import can_view_internal, visible_children

    return visible_children(item, include_internal=can_view_internal(membership))


def _visible_tasks(item, membership):
    """Aufgaben am TOP, soweit sichtbar (private Aufgaben anderer bleiben verborgen)."""

    return faction_services.visible_item_tasks(item, membership)


def _visible_motions(item, membership):
    """Verknüpfte Dokumente, soweit sichtbar (Motion.visible_to)."""

    return faction_services.visible_linked_motions(item, membership)


def _available_members(organization, item):
    """
    Wer eine Aufgabe aus dem TOP bekommen kann. Bei nichtöffentlichen TOPs (auch als Unterpunkt) nur, wer sie sehen
    darf, wie in der Sitzungsansicht; der Server lehnt alle anderen beim Anlegen ab.
    """
    if is_item_internal(item):
        return sitzung.personen_und_gruppen(organization, nur_vereidigte=True)[0]
    from apps.tenants.models import Membership

    # Namen sind verschlüsselt (#1696): sortiert wird nach dem Laden
    return sortiert(
        Membership.objects.filter(organization=organization, is_active=True).select_related("user"),
        "user__last_name",
        "user__first_name",
    )


def in_protokollphase(meeting) -> bool:
    """Während und nach der Sitzung, bis das Protokoll genehmigt ist."""
    return meeting.status in ("ongoing", "completed") and not meeting.protocol_approved


def darf_protokollieren(meeting, membership) -> bool:
    """Einträge und Abstimmung im Panel bearbeiten: Ersteller der Sitzung, ``faction.manage`` oder Protokollrecht."""
    return in_protokollphase(meeting) and (
        meeting.created_by == membership
        or membership.has_permission("faction.manage")
        or membership.has_permission("protocols.create")
        or membership.has_permission("protocols.edit")
    )


def darf_im_panel_bearbeiten(meeting, membership) -> bool:
    """Bietet das Panel der Person etwas zu ändern (Knopf „Bearbeiten“ der laufenden Sitzung, Issue #1773)?"""
    return agenda.editable_by(meeting, membership) or darf_protokollieren(meeting, membership)


class FactionItemPanelView(WorkViewMixin, TemplateView):
    """GET: Render agenda item slide-over panel content."""

    template_name = "work/faction/_agenda_item_panel.html"
    permission_required = "faction.view_public"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        meeting = sitzung_oder_404(self.membership, self.organization, kwargs["meeting_id"])
        item = get_object_or_404(
            FactionAgendaItem.objects.select_related(
                "meeting", "parent", "approves_meeting", "related_agenda_item"
            ).prefetch_related(
                "protocol_entries__speaker__user",
                "protocol_entries__action_assignee__user",
                "protocol_entries__created_by__user",
                "attachments__uploaded_by__user",
                "tasks__assigned_to__user",
                "tasks__created_by__user",
                "related_motions",
                "children",
            ),
            id=kwargs["item_id"],
            meeting=meeting,
        )

        # NÖ strikt (Issue #64): Nicht-Vereidigte sehen von NÖ-TOPs nichts, auch nicht über das Panel (serverseitig)
        if not can_view_item(item, self.membership):
            raise PermissionDenied("Gesperrte Information")

        # Try to get decision (OneToOne, may not exist)
        try:
            decision = item.decision
        except FactionDecision.DoesNotExist:
            decision = None

        can_edit = agenda.editable_by(meeting, self.membership)

        is_protocol_phase = in_protokollphase(meeting)
        can_protocol = darf_protokollieren(meeting, self.membership)

        # Attendances for speaker select
        attendances = meeting.attendances.select_related("membership__user")

        # Available motions for linking
        from apps.work.motions.models import Motion

        available_motions = (
            Motion.visible_to(self.membership)
            .exclude(id__in=item.related_motions.values_list("id", flat=True))
            .order_by("-created_at")[:50]
        )

        linked_papers = item.related_papers.all().order_by("-date")

        # Abstimmung erfassen: auf dem Genehmigungs-TOP erst, wenn die Sitzung begonnen hat
        darf_abstimmung_erfassen = meeting.abstimmungen_erlaubt and (can_edit or can_protocol)
        erfassbar = abstimmung_erfassbar(item)

        context.update(
            {
                "item": item,
                "noe": is_item_internal(item),  # NÖ-TOP, auch als Unterpunkt: Sichtschutz (Issue #1201)
                "meeting": meeting,
                "decision": decision,
                "can_edit": can_edit,
                "is_protocol_phase": is_protocol_phase,
                "can_protocol": can_protocol,
                "can_record_decision": darf_abstimmung_erfassen and erfassbar,
                # Wer sonst erfassen dürfte, liest am Genehmigungs-TOP vor Sitzungsbeginn, ab wann es geht: Ohne den
                # Satz fehlte der Knopf ohne Erklärung
                "decision_hint": GENEHMIGUNG_NUR_IN_SITZUNG if darf_abstimmung_erfassen and not erfassbar else "",
                "attendances": attendances,
                # Einträge nach den Rechten am Protokoll (``protocols.view_*``), wie das PDF der Niederschrift
                "protocol_entries": sitzung.protokolleintraege(item, self.membership),
                "attachments": item.attachments.select_related("uploaded_by__user").order_by("-created_at"),
                "tasks": _visible_tasks(item, self.membership),
                "linked_motions": _visible_motions(item, self.membership),
                "linked_papers": linked_papers,
                "available_motions": available_motions,
                "available_members": _available_members(self.organization, item),
                "reference_links": item.reference_links or [],
                "visible_children": _visible_children(item, self.membership),
                "organization": self.organization,
                "org_slug": self.organization.slug,
                "membership": self.membership,
                # Konfiguration der Alpine-Komponente `agendaItemPanel` (frontend/alpine/agenda-item-panel.ts)
                "panel_config": {
                    "actionUrl": reverse(
                        "work:faction_item_panel_action",
                        kwargs={"org_slug": self.organization.slug, "meeting_id": meeting.id, "item_id": item.id},
                    ),
                },
            }
        )
        return context


class FactionAttachmentDownloadView(WorkViewMixin, View):
    """
    Anhang eines Fraktions-TOPs herunterladen.

    Anhänge gehen nicht über ``/media/`` hinaus (apps/work/files.py), sondern nur hier – mit
    derselben NÖ-Grenze wie das Panel (Issue #64): Nicht-Vereidigte erhalten von
    nicht-öffentlichen TOPs (auch als Unterpunkt) nichts.
    """

    permission_required = "faction.view_public"

    def get(self, request, *args, **kwargs):
        meeting = sitzung_oder_404(self.membership, self.organization, kwargs["meeting_id"])
        item = get_object_or_404(FactionAgendaItem, id=kwargs["item_id"], meeting=meeting)
        if not can_view_item_with_parents(item, self.membership):
            raise PermissionDenied("Gesperrte Information")
        attachment = get_object_or_404(FactionAgendaItemAttachment, id=kwargs["attachment_id"], agenda_item=item)
        # PDF eingebettet nur für die Vorschau in der Sitzungsansicht (Issue #874), sonst wie bisher als Download
        return attachment_response(attachment.file, attachment.filename, allow_pdf_inline="vorschau" in request.GET)


class FactionItemPanelActionView(WorkViewMixin, View):
    """Central POST handler for agenda item panel actions."""

    permission_required = "faction.view_public"

    def post(self, request, *args, **kwargs):
        meeting = sitzung_oder_404(self.membership, self.organization, kwargs["meeting_id"])
        item = get_object_or_404(FactionAgendaItem, id=kwargs["item_id"], meeting=meeting)

        # NÖ strikt (Issue #64): keine Aktionen auf NÖ-TOPs für Nicht-Vereidigte
        if not can_view_item(item, self.membership):
            return HttpResponse(status=403)

        action = request.POST.get("action")
        can_edit = agenda.editable_by(meeting, self.membership)

        handlers = {
            "update": self._update,
            "add_entry": self._add_entry,
            "edit_entry": self._edit_entry,
            "delete_entry": self._delete_entry,
            "record_decision": self._record_decision,
            "clear_decision": self._clear_decision,
            "upload_attachment": self._upload_attachment,
            "delete_attachment": self._delete_attachment,
            "link_motion": self._link_motion,
            "unlink_motion": self._unlink_motion,
            "link_paper": self._link_paper,
            "unlink_paper": self._unlink_paper,
            "search_papers": self._search_papers,
            "create_task": self._create_task,
            "add_link": self._add_link,
            "remove_link": self._remove_link,
        }

        handler = handlers.get(action)
        if not handler:
            return HttpResponse(status=400)

        return handler(request, meeting, item, can_edit)

    def _render_panel(self, request, meeting, item):
        """Re-render the full panel."""
        view = FactionItemPanelView()
        view.request = request
        view.organization = self.organization
        view.membership = self.membership
        view.kwargs = {"meeting_id": meeting.id, "item_id": item.id}
        context = view.get_context_data(meeting_id=meeting.id, item_id=item.id)
        return render_to_string("work/faction/_agenda_item_panel.html", context, request=request)

    def _success_response(self, html, message=None):
        """Build response with optional toast trigger."""
        response = HttpResponse(html)
        triggers = {"agenda-refresh": True}
        if message:
            triggers["show-toast"] = {"message": message, "type": "success"}
        response["HX-Trigger"] = json.dumps(triggers)
        return response

    def _panel_response(self, request, meeting, item, message=None):
        """Re-render the full panel and return."""
        # Reload item to get fresh data
        item = FactionAgendaItem.objects.get(id=item.id)
        html = self._render_panel(request, meeting, item)
        return self._success_response(html, message)

    def _none_response(self, message=None):
        """Return empty response for hx-swap=none (auto-save)."""
        response = HttpResponse(status=204)
        triggers = {"agenda-refresh": True}
        if message:
            triggers["panel-autosaved"] = True
        response["HX-Trigger"] = json.dumps(triggers)
        return response

    # -- Befehle -----------------------------------------------------------

    def _befehl(self, request, meeting, item, name, inhalt, meldung, *, anlagen=None):
        """Befehl ausführen; Erfolg: das Panel neu (mit Hinweis), Ablehnung: Status und Satz wie bisher."""
        ergebnis = ausfuehren(request, name, inhalt, anlagen=anlagen)
        if not ergebnis.ok:
            return _abgelehnt(ergebnis)
        return self._panel_response(request, meeting, item, meldung)

    # -- Action handlers ---------------------------------------------------

    def _update(self, request, meeting, item, can_edit):
        """Auto-save: title, description, visibility."""
        # Im Panel nur, solange die Sitzung offen ist (wie die Bearbeitungsfelder des Panels)
        if not can_edit:
            return HttpResponse(status=403)
        inhalt = {"item": str(item.pk), "meeting": str(meeting.pk)}
        if request.POST.get("title", "").strip():
            inhalt["title"] = request.POST["title"]
        # Kopf (Titel, Sichtbarkeit) und Beschreibung speichern getrennt (zwei Formulare im Panel): Fehlt das Feld,
        # bleibt die Beschreibung, sonst löschte jedes Speichern des Titels sie (#854)
        if "description" in request.POST:
            inhalt["description"] = request.POST["description"]
        if request.POST.get("visibility") in ("public", "internal"):
            inhalt["visibility"] = request.POST["visibility"]
        ergebnis = ausfuehren(request, tagesordnung.AENDERN, inhalt)
        if not ergebnis.ok:
            return _abgelehnt(ergebnis)
        return self._none_response(message="Gespeichert")

    def _add_entry(self, request, meeting, item, can_edit):
        """Add protocol entry."""
        entry_type = request.POST.get("entry_type", "note")
        inhalt = {
            "meeting": str(meeting.pk),
            "agenda_item": str(item.pk),
            "entry_type": entry_type,
            "content": request.POST.get("content", ""),
        }
        # Sprechende Person nur bei Wortbeiträgen, Zuständige und Frist nur bei Aufgaben
        felder = {"speech": ("speaker",), "action": ("action_assignee", "action_due_date")}.get(entry_type, ())
        for feld in felder:
            if request.POST.get(feld):
                inhalt[feld] = request.POST[feld]
        return self._befehl(request, meeting, item, protokoll.ANLEGEN, inhalt, "Protokolleintrag hinzugefügt")

    def _edit_entry(self, request, meeting, item, can_edit):
        """Edit protocol entry."""
        entry_id = request.POST.get("entry_id")
        if not entry_id:
            return HttpResponse(status=400)
        # Nur Einträge dieses TOPs – dessen NÖ-Prüfung ist bereits erfolgt
        inhalt = {
            "meeting": str(meeting.pk),
            "entry": entry_id,
            "agenda_item": str(item.pk),
            "content": request.POST.get("content", ""),
        }
        for feld in ("entry_type", "speaker"):
            if request.POST.get(feld):
                inhalt[feld] = request.POST[feld]
        ergebnis = ausfuehren(request, protokoll.AENDERN, inhalt)
        if not ergebnis.ok and ergebnis.meldung == protokoll.INHALT_FEHLT:
            return HttpResponse(status=400)
        if not ergebnis.ok:
            return _abgelehnt(ergebnis)
        return self._panel_response(request, meeting, item, "Eintrag aktualisiert")

    def _delete_entry(self, request, meeting, item, can_edit):
        """Delete protocol entry."""
        entry_id = request.POST.get("entry_id")
        if entry_id:
            inhalt = {"meeting": str(meeting.pk), "entry": entry_id, "agenda_item": str(item.pk)}
            ergebnis = ausfuehren(request, protokoll.LOESCHEN, inhalt)
            if not ergebnis.ok and _status(ergebnis) == 403:
                return HttpResponse(status=403)
        return self._panel_response(request, meeting, item, "Eintrag gelöscht")

    def _record_decision(self, request, meeting, item, can_edit):
        """Record or update a decision/vote."""
        inhalt = {
            "item": str(item.pk),
            "meeting": str(meeting.pk),
            "result": request.POST.get("result", "accepted"),
            "decision_text": request.POST.get("decision_text", ""),
            "notes": request.POST.get("notes", ""),
        }
        try:
            for feld in ("votes_yes", "votes_no", "votes_abstain"):
                inhalt[feld] = int(request.POST.get(feld, 0))
        except ValueError:
            return HttpResponse("Ungültige Stimmzahlen.", status=400)
        return self._befehl(request, meeting, item, tagesordnung.ABSTIMMUNG_ERFASSEN, inhalt, "Abstimmung erfasst")

    def _clear_decision(self, request, meeting, item, can_edit):
        """Remove decision from agenda item."""
        inhalt = {"item": str(item.pk)}
        return self._befehl(request, meeting, item, tagesordnung.ABSTIMMUNG_ENTFERNEN, inhalt, "Abstimmung entfernt")

    def _upload_attachment(self, request, meeting, item, can_edit):
        """Upload file attachment: die Datei geht als Anlage des Befehls mit (Name, Größe und SHA-256 im Inhalt)."""
        uploaded_file = request.FILES.get("file")
        inhalt = {"item": str(item.pk)}
        anlagen = {}
        if uploaded_file is not None:
            pruefsumme = hashlib.sha256()
            for teil in uploaded_file.chunks():
                pruefsumme.update(teil)
            uploaded_file.seek(0)
            inhalt["file"] = {"name": uploaded_file.name, "size": uploaded_file.size, "sha256": pruefsumme.hexdigest()}
            anlagen[pruefsumme.hexdigest()] = uploaded_file
        ergebnis = ausfuehren(request, tagesordnung.ANHANG_HOCHLADEN, inhalt, anlagen=anlagen)
        if not ergebnis.ok:
            return _abgelehnt(ergebnis)
        return self._panel_response(request, meeting, item, f'"{uploaded_file.name}" hochgeladen')

    def _delete_attachment(self, request, meeting, item, can_edit):
        """Delete file attachment."""
        attachment_id = request.POST.get("attachment_id")
        if attachment_id:
            ergebnis = ausfuehren(
                request, tagesordnung.ANHANG_LOESCHEN, {"item": str(item.pk), "attachment": attachment_id}
            )
            if not ergebnis.ok:
                return _abgelehnt(ergebnis)
        elif not can_edit:
            return HttpResponse(status=403)
        return self._panel_response(request, meeting, item, "Anhang entfernt")

    def _link_motion(self, request, meeting, item, can_edit):
        """Link a motion to this agenda item."""
        motion_id = request.POST.get("motion_id")
        if not motion_id:
            return HttpResponse(status=403 if not can_edit else 400)
        inhalt = {"item": str(item.pk), "motion": motion_id}
        ergebnis = ausfuehren(request, tagesordnung.ANTRAG_VERKNUEPFEN, inhalt)
        if not ergebnis.ok:
            return _abgelehnt(ergebnis)
        from apps.work.motions.models import Motion

        titel = Motion.objects.filter(pk=motion_id).values_list("title", flat=True).first() or ""
        return self._panel_response(request, meeting, item, f'Antrag "{titel[:50]}" verknüpft')

    def _verknuepfung_loesen(self, request, meeting, item, can_edit, name, feld, wert):
        if wert:
            ergebnis = ausfuehren(request, name, {"item": str(item.pk), feld: wert})
            if not ergebnis.ok:
                return _abgelehnt(ergebnis)
        elif not can_edit:
            return HttpResponse(status=403)
        return self._panel_response(request, meeting, item, "Verknüpfung gelöst")

    def _unlink_motion(self, request, meeting, item, can_edit):
        """Unlink a motion from this agenda item."""
        motion_id = request.POST.get("motion_id")
        return self._verknuepfung_loesen(
            request, meeting, item, can_edit, tagesordnung.ANTRAG_LOESEN, "motion", motion_id
        )

    def _link_paper(self, request, meeting, item, can_edit):
        """Link an OParl paper (RIS-Vorlage) to this agenda item."""
        paper_id = request.POST.get("paper_id")
        if paper_id:
            ergebnis = ausfuehren(request, tagesordnung.VORLAGE_VERKNUEPFEN, {"item": str(item.pk), "paper": paper_id})
            if not ergebnis.ok:
                return _abgelehnt(ergebnis)
        elif not can_edit:
            return HttpResponse(status=403)
        return self._panel_response(request, meeting, item, "RIS-Vorlage verknüpft")

    def _unlink_paper(self, request, meeting, item, can_edit):
        """Unlink an OParl paper from this agenda item."""
        paper_id = request.POST.get("paper_id")
        return self._verknuepfung_loesen(
            request, meeting, item, can_edit, tagesordnung.VORLAGE_LOESEN, "paper", paper_id
        )

    def _search_papers(self, request, meeting, item, can_edit):
        """Search OParl papers for linking — returns JSON results."""
        query = request.POST.get("q", "").strip()
        if not query or len(query) < 2:
            return JsonResponse({"results": []})

        from hub.ris import selectors as ris

        bodies = self.organization.get_all_bodies()
        if not bodies.exists():
            return JsonResponse({"results": []})

        papers = ris.search_papers(bodies, query, without=item.related_papers.values_list("id", flat=True))[:15]

        results = [
            {
                "id": str(p.id),
                "name": p.name,
                "reference": p.reference or "",
                "paper_type": p.paper_type or "",
                "date": p.date.strftime("%d.%m.%Y") if p.date else "",
            }
            for p in papers
        ]

        return JsonResponse({"results": results})

    def _create_task(self, request, meeting, item, can_edit):
        """Create a task linked to this agenda item."""
        inhalt = {"item": str(item.pk), "title": request.POST.get("title", "")}
        for feld in ("assigned_to", "due_date"):
            if request.POST.get(feld):
                inhalt[feld] = request.POST[feld]
        ergebnis = ausfuehren(request, tagesordnung.AUFGABE_ANLEGEN, inhalt)
        if not ergebnis.ok:
            return _abgelehnt(ergebnis)
        titel = inhalt["title"].strip()
        return self._panel_response(request, meeting, item, f'Aufgabe "{titel[:50]}" erstellt')

    def _add_link(self, request, meeting, item, can_edit):
        """Add reference link."""
        inhalt = {
            "item": str(item.pk),
            "label": request.POST.get("link_label", ""),
            "url": request.POST.get("link_url", ""),
        }
        return self._befehl(request, meeting, item, tagesordnung.LINK_HINZUFUEGEN, inhalt, "Link hinzugefügt")

    def _remove_link(self, request, meeting, item, can_edit):
        """Remove reference link by index."""
        try:
            index = int(request.POST.get("link_index", -1))
        except ValueError:
            return HttpResponse(status=403 if not can_edit else 400)
        if index < 0:
            # Keine Stelle: nichts zu entfernen
            if not can_edit:
                return HttpResponse(status=403)
            return self._panel_response(request, meeting, item, "Link entfernt")
        inhalt = {"item": str(item.pk), "index": index}
        return self._befehl(request, meeting, item, tagesordnung.LINK_ENTFERNEN, inhalt, "Link entfernt")


def _status(ergebnis) -> int:
    """HTTP-Status eines abgelehnten Befehls für das Panel: 403 und 404 bleiben, fachliche Ablehnungen 400."""
    status = ergebnis.problem.status if ergebnis.problem else 400
    return status if status in (403, 404) else 400


def _abgelehnt(ergebnis) -> HttpResponse:
    """Wie bisher: fehlendes Recht und Unbekanntes ohne Text, fachliche Ablehnungen mit dem Satz (Hinweis im Panel)."""
    status = _status(ergebnis)
    if status in (403, 404):
        return HttpResponse(status=status)
    return HttpResponse(ergebnis.meldung, status=400, content_type="text/plain; charset=utf-8")


#: Höchstlänge eines TOP-Titels (wie ``FactionAgendaItem.title``)
TITEL_LAENGE = FactionAgendaItem._meta.get_field("title").max_length or 500


class FactionItemFieldsView(WorkViewMixin, View):
    """
    Titel und Beschreibung eines TOPs sofort speichern (Issue #1071, Seite vor der Sitzung: „Work speichert sofort“).

    JSON wie beim Speicherdienst der Vorbereitung (``frontend/js/speichern.ts``): ``{"title": …, "description": …}``,
    jedes Feld optional; Antwort ``{"ok": true, "title": …}``. Rechte wie die Aktualisierung im Panel: Ersteller der
    Sitzung oder ``faction.manage``, solange die Sitzung offen ist; nichtöffentliche TOPs nur für Vereidigte; der
    Genehmigungs-TOP behält seinen Titel. Fehler als ``{"error": "<Satz>"}``.
    """

    permission_required = "faction.view_public"
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        meeting = sitzung_oder_404(self.membership, self.organization, kwargs["meeting_id"])
        item = get_object_or_404(FactionAgendaItem, id=kwargs["item_id"], meeting=meeting)
        if not can_view_item(item, self.membership):
            return JsonResponse({"error": "Gesperrte Information"}, status=403)
        # Wie im Panel nur, solange die Sitzung offen ist; der Genehmigungs-TOP behält seinen Titel
        if not agenda.editable_by(meeting, self.membership) or item.is_approval_item:
            return JsonResponse({"error": "Keine Berechtigung zum Bearbeiten"}, status=403)
        try:
            daten = json.loads(request.body or b"{}")
        except (ValueError, UnicodeDecodeError):
            return JsonResponse({"error": "Ungültige Eingabe"}, status=400)
        if not isinstance(daten, dict):
            return JsonResponse({"error": "Ungültige Eingabe"}, status=400)
        inhalt = {"item": str(item.pk)}
        for feld in ("title", "description"):
            if feld in daten:
                inhalt[feld] = str(daten.get(feld) or "")
        if len(inhalt) > 1:
            ergebnis = ausfuehren(request, tagesordnung.AENDERN, inhalt)
            if not ergebnis.ok:
                return JsonResponse({"error": _felder_meldung(ergebnis)}, status=_status(ergebnis))
            item.refresh_from_db()
        return JsonResponse({"ok": True, "title": item.title, "number": item.number})


def _felder_meldung(ergebnis) -> str:
    """Meldungen des sofortigen Speicherns, wie bisher für den Titel."""
    if ergebnis.meldung == tagesordnung.TITEL_FEHLT:
        return "Der Titel darf nicht leer sein."
    if "title" in ergebnis.feldfehler:
        return f"Der Titel darf höchstens {TITEL_LAENGE} Zeichen lang sein."
    return ergebnis.meldung
