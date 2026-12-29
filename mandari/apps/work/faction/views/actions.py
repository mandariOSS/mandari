# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zentraler HTMX-Aktions-Endpunkt einer Fraktionssitzung: Status, Tagesordnung, Protokoll, Anwesenheit.

Jede Änderung läuft als Befehl (``apps/work/befehle``, Issue #1590): Die View liest das Formular, ruft den Befehl auf
und antwortet wie bisher (Meldung, Teilbereich oder Umleitung). Rechte, Regeln und Schreiben liegen beim Befehl, den
auch die Schnittstelle anbietet.
"""

import contextlib
import logging
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

from django.contrib import messages
from django.http import Http404, HttpResponse
from django.http.response import HttpResponseRedirectBase
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.views.generic import View
from django_htmx.http import HttpResponseClientRedirect

from apps.common import local_time
from apps.common.mixins import WorkViewMixin
from apps.work.befehle import ausfuehren, protokoll, tagesordnung
from apps.work.befehle import fraktionssitzungen as fs
from apps.work.rahmen import fragment_neu
from hub.commands.problems import VALIDATION_KIND

from .. import agenda, deletion, sitzung
from ..models import (
    FactionAgendaItem,
    FactionAttendance,
    FactionMeeting,
)

logger = logging.getLogger(__name__)
from ..sitzungsarten import sitzung_oder_404
from ..visibility import can_view_item, is_item_internal
from ._helpers import (
    _get_meeting_context,
    _htmx_response,
    _render_partial,
)


class FactionActionView(WorkViewMixin, View):
    """Central HTMX action handler for all meeting interactions."""

    permission_required = "faction.view_public"

    def get(self, request, *args, **kwargs):
        """War die Anmeldung beim Absenden abgelaufen, führt die Anmeldung hierher: zurück zur Sitzung (Issue #1160)."""
        return redirect("work:faction_detail", org_slug=self.organization.slug, meeting_id=kwargs["meeting_id"])

    def post(self, request, *args, **kwargs):
        meeting = sitzung_oder_404(self.membership, self.organization, kwargs.get("meeting_id"))

        action = request.POST.get("action")

        handlers = {
            # Status
            "start": self._start,
            "end": self._end,
            "undo_start": self._undo_start,
            "cancel": self._cancel,
            "delete": self._delete,
            "delete_preview": self._delete_preview,
            "update_status": self._update_status,
            # Meeting
            "update": self._update_meeting,
            "set_rsvp": self._set_rsvp,
            "invite": self._invite,
            "keep_agenda": self._keep_agenda,
            "release_invitations": self._release_invitations,
            "remind_open": self._remind_open,
            "test_invitation": self._test_invitation,
            # Agenda
            "add_item": self._add_item,
            "edit_item": self._edit_item,
            "delete_item": self._delete_item,
            "delete_item_preview": self._delete_item_preview,
            "move_item": self._move_item,
            "ris_auswahl": self._ris_auswahl,
            "ris_uebernehmen": self._ris_uebernehmen,
            # Protocol
            "add_entry": self._add_entry,
            "edit_entry": self._edit_entry,
            "delete_entry": self._delete_entry,
            "record_decision": self._record_decision,
            "approve_protocol": self._approve_protocol,
            # Attendance
            "respond": self._respond,
            "check_in": self._check_in,
            "check_out": self._check_out,
            "add_attendee": self._add_attendee,
            "set_participation": self._set_participation,
            "confirm_attendance": self._confirm_attendance,
            # Proposals
            "propose": self._propose,
            "accept_proposal": self._accept_proposal,
            "reject_proposal": self._reject_proposal,
            # Tasks
            "create_task": self._create_task,
            # Partial refresh (z. B. nach Panel-Aktionen)
            "refresh_agenda": self._refresh_agenda_action,
        }

        handler = handlers.get(action)
        if handler:
            response = handler(request, meeting)
            # Umleitung nach einer HTMX-Aktion (Issue #895): htmx folgt einer 302 selbst und tauscht die ganze
            # Zielseite samt Rahmen in den Teilbereich (z. B. die Liste in die Seitenleiste nach dem Löschen).
            # HX-Redirect lässt stattdessen den Browser die Seite neu laden.
            is_redirect = isinstance(response, HttpResponseRedirectBase)
            if self.is_htmx and is_redirect and not isinstance(response, HttpResponseClientRedirect):
                return HttpResponseClientRedirect(response.url)
            return response

        if self.is_htmx:
            return HttpResponse(status=400)
        messages.error(request, "Ungültige Aktion.")
        return self._redirect_detail(meeting)

    # -- Render helpers ------------------------------------------------

    def _render_agenda(self, request, meeting):
        # Seite vor der Sitzung nach dem Muster (Issue #1071): ihre Tagesordnung statt der bisherigen
        if fragment_neu(request):
            # Nach der Sitzung (Issue #1071, Schritt 3): das Protokoll als Dokument
            from . import protokoll

            if protokoll.ist_nach_der_sitzung(meeting):
                return protokoll.dokument_html(self, request, meeting)
            from . import vorbereiten

            return vorbereiten.tagesordnung_html(self, request, meeting)
        try:
            ctx = _get_meeting_context(self, meeting)
            return _render_partial("work/faction/_agenda.html", ctx, request=request)
        except Exception:
            logger.exception("Fehler beim Rendern der Agenda für Meeting %s", meeting.id)
            raise

    def _render_attendance(self, request, meeting):
        try:
            ctx = _get_meeting_context(self, meeting)
            return _render_partial("work/faction/_attendance_list.html", ctx, request=request)
        except Exception:
            logger.exception("Fehler beim Rendern der Attendance-Liste für Meeting %s", meeting.id)
            raise

    def _refresh_agenda_action(self, request, meeting):
        """Agenda-Liste neu rendern (getriggert nach Panel-Aktionen, damit Badges aktuell bleiben)."""
        html = self._render_agenda(request, meeting)
        return _htmx_response(html)

    def _redirect_detail(self, meeting):
        url = reverse("work:faction_detail", kwargs={"org_slug": self.organization.slug, "meeting_id": meeting.id})
        # Zurück in die Ansicht, aus der die Aktion kam: die bisherige (Issue #874) oder die Tagesordnung nach dem
        # Versand (Issue #1160), nicht in die Sitzungs- bzw. Einladungsansicht
        ansicht = self._herkunftsansicht()
        return redirect(f"{url}?ansicht={ansicht}" if ansicht else url)

    def _herkunftsansicht(self) -> str:
        """Ansicht, aus der die Aktion kam (``bisher``, ``tagesordnung``, sonst leer): Formularfeld oder Seitenadresse."""
        if self.request.POST.get("ansicht") == "bisher":
            return "bisher"
        # Nur der Parameter der Herkunftsseite zählt; weitergeleitet wird immer auf die eigene Sitzungsseite
        herkunft = parse_qs(urlsplit(self.request.META.get("HTTP_REFERER") or "").query).get("ansicht", [])
        return next((ansicht for ansicht in ("bisher", "tagesordnung") if ansicht in herkunft), "")

    def _refresh_or_redirect(self, request, meeting, msg=None):
        """Return HX-Refresh for HTMX requests, redirect otherwise."""
        if msg:
            messages.success(request, msg)
        if self.is_htmx:
            resp = HttpResponse(status=200)
            resp["HX-Refresh"] = "true"
            return resp
        return self._redirect_detail(meeting)

    # -- Permission helpers ----------------------------------------------

    def _can_manage_agenda(self, meeting):
        """Ersteller der Sitzung oder faction.manage, nie nach genehmigtem Protokoll (``agenda.manages``)."""
        return agenda.manages(meeting, self.membership)

    def _can_manage_meeting(self, meeting):
        """Ersteller der Sitzung oder faction.manage — für Status-/Verwaltungsaktionen."""
        return meeting.created_by == self.membership or self.membership.has_permission("faction.manage")

    # -- Befehle ---------------------------------------------------------

    def _befehl(self, request, name, inhalt):
        """Befehl für diese Organisation; danach gilt der Stand der Datenbank (``meeting`` frisch lesen)."""
        return ausfuehren(request, name, inhalt)

    def _rejected(self, request, meeting, message, status):
        """Abgelehnt: HTMX mit Status und fester Meldung (Hinweis im Dialog), sonst Meldung und Detailseite."""
        if self.is_htmx:
            return HttpResponse(message, status=status, content_type="text/plain; charset=utf-8")
        messages.error(request, message)
        return self._redirect_detail(meeting)

    def _abgelehnt(self, request, meeting, ergebnis):
        """Abgelehnter Befehl wie bisher: fehlendes Recht 403 ohne Text, unbekannt 404, sonst der Satz mit 400."""
        status = _status(ergebnis)
        if status == 403:
            return HttpResponse(status=403)
        if status == 404:
            raise Http404(ergebnis.meldung)
        return self._rejected(request, meeting, ergebnis.meldung, 400)

    def _fehler(self, request, meeting, meldung, *, neu_laden=False):
        """Meldung zeigen und zurück zur Sitzung (``neu_laden``: HTMX lädt die Seite neu)."""
        messages.error(request, meldung)
        return self._refresh_or_redirect(request, meeting) if neu_laden else self._redirect_detail(meeting)

    def _agenda_oder_detail(self, request, meeting, meldung=None):
        """HTMX: die neue Tagesordnung; sonst Meldung und Detailseite."""
        meeting.refresh_from_db()
        # Laufende Sitzung (Issue #1773): Sie hat keine Tagesordnung zum Austauschen, die Sitzungsansicht lädt neu
        if self.is_htmx and not (fragment_neu(request) and sitzung.zeigt_sitzungsansicht(meeting, None)):
            return _htmx_response(self._render_agenda(request, meeting))
        if meldung:
            messages.success(request, meldung)
        return self._redirect_detail(meeting)

    def _anwesenheit_oder_detail(self, request, meeting):
        meeting.refresh_from_db()
        if self.is_htmx:
            return _htmx_response(self._render_attendance(request, meeting))
        return self._redirect_detail(meeting)

    # -- Status handlers -----------------------------------------------

    def _start(self, request, meeting):
        ergebnis = self._befehl(request, fs.STARTEN, {"meeting": str(meeting.pk)})
        if not ergebnis.ok:
            return self._fehler(request, meeting, _wenn_verwehrt(ergebnis, "Keine Berechtigung zum Starten."))
        return self._refresh_or_redirect(request, meeting, "Sitzung gestartet.")

    def _end(self, request, meeting):
        ergebnis = self._befehl(request, fs.BEENDEN, {"meeting": str(meeting.pk)})
        if not ergebnis.ok:
            if _status(ergebnis) == 403:
                return self._fehler(request, meeting, "Keine Berechtigung zum Beenden.")
            return self._fehler(request, meeting, ergebnis.meldung, neu_laden=True)
        return self._refresh_or_redirect(request, meeting, "Sitzung beendet.")

    def _undo_start(self, request, meeting):
        """Versehentlichen Start zurücknehmen: Die Sitzung steht wieder vor dem Beginn (:mod:`..zuruecknehmen`)."""
        ergebnis = self._befehl(request, fs.START_ZURUECKNEHMEN, {"meeting": str(meeting.pk)})
        if not ergebnis.ok:
            if _status(ergebnis) == 403:
                return self._fehler(request, meeting, "Keine Berechtigung, den Start zurückzunehmen.")
            return self._fehler(request, meeting, ergebnis.meldung, neu_laden=True)
        return self._refresh_or_redirect(
            request, meeting, "Start zurückgenommen. Die Sitzung steht wieder vor dem Beginn."
        )

    def _cancel(self, request, meeting):
        ergebnis = self._befehl(request, fs.ABSAGEN, {"meeting": str(meeting.pk)})
        if not ergebnis.ok:
            if _status(ergebnis) == 403:
                return self._fehler(request, meeting, "Keine Berechtigung zum Absagen.")
            # Abgeschlossene oder schon abgesagte Sitzungen bleiben, wie sie sind – ohne Erfolgsmeldung
            return self._fehler(request, meeting, ergebnis.meldung, neu_laden=True)
        return self._refresh_or_redirect(request, meeting, "Sitzung abgesagt.")

    def _delete(self, request, meeting):
        """Sitzung endgültig löschen – nur mit ``faction.delete`` und Datum oder Titel als Eingabe (Issue #897)."""
        title = meeting.title
        aus_reihe = bool(
            meeting.schedule_id and meeting.scheduled_date and meeting.scheduled_date >= timezone.localdate()
        )
        inhalt = {
            "meeting": str(meeting.pk),
            "confirmation": request.POST.get("confirmation", ""),
            "reason": request.POST.get("reason", ""),
        }
        ergebnis = self._befehl(request, fs.LOESCHEN, inhalt)
        if not ergebnis.ok:
            return self._rejected(request, meeting, ergebnis.meldung, 403 if _status(ergebnis) == 403 else 400)

        meldung = f"Sitzung „{title}“ wurde gelöscht."
        if aus_reihe:
            meldung += " Work legt den Termin nicht wieder an; die Reihe geht mit dem nächsten Termin weiter."
        messages.success(request, meldung)
        target = reverse("work:faction", kwargs={"org_slug": self.organization.slug})
        # HTMX folgte sonst der Umleitung und tauschte die Liste samt Rahmen in den Dialog (Issue #895)
        if self.is_htmx:
            return HttpResponseClientRedirect(target)
        return redirect(target)

    def _delete_preview(self, request, meeting):
        """Bestätigungsdialog zum Löschen mit den aktuellen Folgen (Issue #897); nur mit ``faction.delete``."""
        if not deletion.can_delete(self.membership):
            return HttpResponse(deletion.NOT_ALLOWED, status=403, content_type="text/plain; charset=utf-8")
        try:
            impact = deletion.impact_of(meeting)
        except deletion.DeletionBlockedError:
            return HttpResponse(deletion.BLOCKED, status=400, content_type="text/plain; charset=utf-8")
        context = {
            "meeting": meeting,
            "impact": impact,
            "phrases_json": deletion.phrases_json(deletion.meeting_phrases(meeting)),
            "can_cancel": self._can_manage_meeting(meeting) and meeting.status not in ("completed", "cancelled"),
            "organization": self.organization,
            "org_slug": self.organization.slug,
        }
        html = _render_partial("work/faction/partials/_delete_meeting_dialog.html", context, request=request)
        return _htmx_response(html)

    def _update_status(self, request, meeting):
        inhalt = {"meeting": str(meeting.pk)}
        if request.POST.get("status") in dict(FactionMeeting.STATUS_CHOICES):
            inhalt["status"] = request.POST["status"]
        ergebnis = self._befehl(request, fs.STATUS_AENDERN, inhalt)
        if not ergebnis.ok:
            return self._fehler(request, meeting, ergebnis.meldung)
        return self._refresh_or_redirect(request, meeting, "Status geändert.")

    # -- Meeting update ------------------------------------------------

    def _update_meeting(self, request, meeting):
        post = request.POST
        inhalt = {
            "meeting": str(meeting.pk),
            "description": post.get("description", ""),
            "location": post.get("location", ""),
            "video_link": post.get("video_link", ""),
        }
        if "title" in post:
            inhalt["title"] = post["title"]
        beginn = _datum_uhrzeit(post.get("start_date"), post.get("start_time", "18:00"))
        if beginn is not None:
            inhalt |= {"start_date": f"{beginn:%Y-%m-%d}", "start_time": f"{beginn:%H:%M}"}
        # Ende (Issue #1071): nur Formulare mit dem Feld ändern es; leer = ohne Ende, sonst am Tag des Beginns
        if "end_time" in post:
            inhalt["end_time"] = post.get("end_time", "").strip() or None
        if post.get("video_aus_link"):
            # Nebenspalte der neuen Seite (Issue #1071): ein Videolink macht die Sitzung online, wie bei der Anlage;
            # online ohne Link bleibt online, nur das Entfernen eines Links schaltet „online“ ab
            if post.get("video_link", "").strip():
                inhalt["is_virtual"] = True
            elif meeting.video_link:
                inhalt["is_virtual"] = False
        else:
            inhalt["is_virtual"] = post.get("is_virtual") == "on"
        # Zu- und Absagen je Sitzung (Issue #871); nur Formulare mit dem Feld ändern den Schalter
        if "rsvp_field" in post:
            inhalt["rsvp_enabled"] = post.get("rsvp_enabled") == "on"
        if post.get("status") in dict(FactionMeeting.STATUS_CHOICES):
            inhalt["status"] = post["status"]

        beginn_vorher = meeting.start
        ergebnis = self._befehl(request, fs.AENDERN, inhalt)
        if not ergebnis.ok:
            return self._fehler(request, meeting, _wenn_verwehrt(ergebnis, "Keine Berechtigung zum Bearbeiten."))
        meeting.refresh_from_db()
        response = self._refresh_or_redirect(request, meeting, "Änderungen gespeichert.")
        # Tag der Zeitumstellung (Issue #974): Hinweis, welche der doppelten Uhrzeiten gilt
        if meeting.start != beginn_vorher:
            hinweis = local_time.ambiguous_notice(meeting.start, label="Beginn")
            if hinweis:
                messages.warning(request, hinweis)
        return response

    def _set_rsvp(self, request, meeting):
        """Zu- und Absagen für diese Sitzung ein- oder ausschalten (Issue #871), wie das Feld im Bearbeiten-Dialog."""
        eingeschaltet = request.POST.get("rsvp_enabled") == "on"
        ergebnis = self._befehl(request, fs.AENDERN, {"meeting": str(meeting.pk), "rsvp_enabled": eingeschaltet})
        if not ergebnis.ok:
            if self.is_htmx:
                return HttpResponse(status=_status(ergebnis))
            return self._fehler(request, meeting, _wenn_verwehrt(ergebnis, "Keine Berechtigung zum Bearbeiten."))
        meldung = "Zu- und Absagen eingeschaltet." if eingeschaltet else "Zu- und Absagen ausgeschaltet."
        return self._refresh_or_redirect(request, meeting, meldung)

    def _keep_agenda(self, request, meeting):
        """
        „Ohne Aktualisierung übernehmen“ (Issue #1285): Änderungen der Tagesordnung nach dem Versand gelten ohne E-Mail
        als erledigt, bis zur nächsten Änderung. Wer einladen darf, entscheidet das wie über die Aktualisierung.
        """
        ergebnis = self._befehl(request, fs.AENDERUNG_UEBERNEHMEN, {"meeting": str(meeting.pk)})
        if not ergebnis.ok:
            return self._fehler(request, meeting, _wenn_verwehrt(ergebnis, "Keine Berechtigung."))
        if not _daten(ergebnis).get("uebernommen"):
            return self._refresh_or_redirect(request, meeting)
        return self._refresh_or_redirect(request, meeting, "Änderungen übernommen, ohne E-Mail an die Mitglieder.")

    def _invite(self, request, meeting):
        ergebnis = self._befehl(request, fs.EINLADEN, {"meeting": str(meeting.pk)})
        if not ergebnis.ok:
            return self._fehler(request, meeting, _wenn_verwehrt(ergebnis, "Keine Berechtigung zum Einladen."))
        daten = _daten(ergebnis)
        sent_count, nicht = daten.get("versendet"), daten.get("nicht", 0)
        if daten.get("im_hintergrund"):
            # Versand als Auftrag (Issue #529): Das Ergebnis je Person folgt im Versandergebnis
            was = "Die aktualisierte Einladung wird" if daten.get("aktualisierung") else "Die Einladungen werden"
            messages.success(request, f"{was} jetzt versendet. Das Ergebnis je Person steht gleich im Versandergebnis.")
        elif daten.get("aktualisierung"):
            # Aktualisierung/Nachladung nach TO-Änderungen: erneuter Versand mit erhöhter ICS-SEQUENCE
            if nicht:
                messages.warning(
                    request,
                    f"Aktualisierte Einladung an {sent_count} von {sent_count + nicht} Mitgliedern versendet, "
                    f"{nicht} nicht. Den Grund nennt das Versandergebnis.",
                )
            elif sent_count:
                messages.success(request, f"Aktualisierte Einladung an {sent_count} Mitglieder versendet.")
            else:
                messages.warning(request, "Aktualisierung versendet. Keine E-Mails versendet.")
        elif sent_count is None:
            messages.info(request, "Die Einladungen wurden gerade bereits versendet.")
        elif nicht:
            messages.warning(
                request,
                f"Einladungen an {sent_count} von {sent_count + nicht} Mitgliedern versendet, {nicht} nicht. "
                "Den Grund nennt das Versandergebnis.",
            )
        elif sent_count > 0:
            messages.success(request, f"Einladungen an {sent_count} Mitglieder versendet.")
        else:
            messages.warning(request, "Einladungsstatus aktualisiert. Keine E-Mails versendet.")
        return self._refresh_or_redirect(request, meeting)

    def _release_invitations(self, request, meeting):
        """
        Einladungsversand freigeben (Freigabe-Modus, Issue #62).

        Vorstand/Vorsitz — auch der stellv. Vorsitz ohne formale Delegation —
        dürfen freigeben; auditiert wird schlicht, WER es war.
        """
        ergebnis = self._befehl(request, fs.VERSAND_FREIGEBEN, {"meeting": str(meeting.pk)})
        if not ergebnis.ok and _status(ergebnis) == 403:
            messages.error(request, ergebnis.meldung)
            if self.is_htmx:
                return HttpResponse(status=403)
            return self._redirect_detail(meeting)
        if not ergebnis.ok:
            messages.warning(request, ergebnis.meldung)
            return self._refresh_or_redirect(request, meeting)
        if _daten(ergebnis).get("im_hintergrund"):
            # Versand als Auftrag (Issue #529): gestartet, nicht abgeschlossen; das Ergebnis je Person folgt
            msg = "Versand freigegeben — Versand gestartet. Das Ergebnis je Person steht gleich im Versandergebnis."
        elif _daten(ergebnis).get("versendet"):
            msg = "Versand freigegeben — Einladungen wurden versendet."
        else:
            msg = "Versand freigegeben — Einladungen gehen zum geplanten Zeitpunkt raus."
        return self._refresh_or_redirect(request, meeting, msg)

    # -- Agenda handlers -----------------------------------------------

    def _add_item(self, request, meeting):
        inhalt = {
            "meeting": str(meeting.pk),
            "title": request.POST.get("title", ""),
            "visibility": request.POST.get("visibility", "public"),
            "description": request.POST.get("description", ""),
        }
        if request.POST.get("parent_id", "").strip():
            inhalt["parent"] = request.POST["parent_id"].strip()
        ergebnis = self._befehl(request, tagesordnung.ANLEGEN, inhalt)
        if not ergebnis.ok:
            if _teil_unbekannt(ergebnis):
                return self._rejected(request, meeting, tagesordnung.TEIL_UNBEKANNT, 400)
            return self._abgelehnt(request, meeting, ergebnis)
        return self._agenda_oder_detail(request, meeting, f"TOP {_daten(ergebnis).get('number', '')} hinzugefügt.")

    def _edit_item(self, request, meeting):
        inhalt = {
            "item": request.POST.get("item_id") or "",
            "meeting": str(meeting.pk),
            "title": request.POST.get("title", ""),
            "description": request.POST.get("description", ""),
        }
        ergebnis = self._befehl(request, tagesordnung.AENDERN, inhalt)
        if not ergebnis.ok:
            return self._abgelehnt(request, meeting, ergebnis)
        return self._agenda_oder_detail(request, meeting, f"TOP {_daten(ergebnis).get('number', '')} aktualisiert.")

    def _deletable_item(self, request, meeting):
        """TOP zum Löschen (Dialog): (TOP, None) oder (None, Antwort bei fehlendem Recht)."""
        if not self._can_manage_agenda(meeting):
            return None, HttpResponse(status=403)
        item = deletion.deletable_item(meeting, request.POST.get("item_id"))
        # NÖ strikt (Issue #64): Nicht-Vereidigte können NÖ-TOPs nicht löschen
        if item and not can_view_item(item, self.membership):
            return None, HttpResponse(status=403)
        # Auch nicht über den übergeordneten TOP: Nichtöffentliche Unterpunkte verschwänden sonst mit
        if item and deletion.has_hidden_subitems(item, self.membership):
            return None, self._rejected(request, meeting, deletion.HIDDEN_SUBITEMS, 403)
        return item, None

    def _delete_item(self, request, meeting):
        inhalt = {
            "meeting": str(meeting.pk),
            "item": request.POST.get("item_id") or "",
            "confirmation": request.POST.get("confirmation", ""),
        }
        ergebnis = self._befehl(request, tagesordnung.LOESCHEN, inhalt)
        if not ergebnis.ok:
            # Verschwänden Unterpunkte mit, die das Mitglied nicht sehen darf: der Hinweis im Dialog
            if ergebnis.meldung == deletion.HIDDEN_SUBITEMS:
                return self._rejected(request, meeting, ergebnis.meldung, 403)
            return self._abgelehnt(request, meeting, ergebnis)
        return self._agenda_oder_detail(request, meeting, "TOP gelöscht.")

    def _delete_item_preview(self, request, meeting):
        """Bestätigungsdialog zum Löschen eines TOPs mit den Folgen (Issue #897)."""
        item, denied = self._deletable_item(request, meeting)
        if denied:
            return denied
        if item is None:
            return HttpResponse(status=404)
        try:
            impact = deletion.impact_of(item)
        except deletion.DeletionBlockedError:
            return HttpResponse(deletion.BLOCKED, status=400, content_type="text/plain; charset=utf-8")
        context = {
            "meeting": meeting,
            "item": item,
            # Nichtöffentlicher TOP: Titel im Dialog weichgezeichnet, bis Nichtöffentliches eingeblendet ist (Issue #1201)
            "noe": is_item_internal(item),
            "impact": impact,
            "phrases_json": deletion.phrases_json(deletion.item_phrases(item) if impact.has_content else []),
            "organization": self.organization,
            "org_slug": self.organization.slug,
        }
        html = _render_partial("work/faction/partials/_delete_item_dialog.html", context, request=request)
        return _htmx_response(html)

    def _move_item(self, request, meeting):
        """
        TOP verschieben: ``direction=to`` (Ziehen am Griff, Issue #1071) an die Stelle ``position`` (ab 0) auf der
        obersten Ebene oder mit ``parent_id`` als Unterpunkt (Issue #1285), auch in den anderen Teil (``teil``, Issue
        #1160); ``up``/``down`` unter den Geschwistern; ``in`` rückt unter den TOP darüber ein, ``out`` macht einen
        Unterpunkt zum eigenen TOP direkt hinter seinem bisherigen.
        """
        richtung = request.POST.get("direction")
        if richtung in ("to", "up", "down", "in", "out"):
            inhalt = {"meeting": str(meeting.pk), "item": request.POST.get("item_id") or "", "direction": richtung}
            if request.POST.get("parent_id", "").strip():
                inhalt["parent"] = request.POST["parent_id"].strip()
            if request.POST.get("teil") in ("public", "internal"):
                inhalt["part"] = request.POST["teil"]
            # Ohne gültige Stelle bleibt alles, wie es ist
            with contextlib.suppress(ValueError):
                inhalt["position"] = int(request.POST.get("position", ""))
            ergebnis = self._befehl(request, tagesordnung.VERSCHIEBEN, inhalt)
            # Ein unbekannter oder nicht verschiebbarer TOP ändert nichts
            if not ergebnis.ok and _status(ergebnis) != 404:
                return self._abgelehnt(request, meeting, ergebnis)
        if self.is_htmx:
            return self._agenda_oder_detail(request, meeting)
        return self._redirect_detail(meeting)

    # -- Vorlagen in die Tagesordnung importieren (Issues #1071, #1819) --------

    def _ris_erlaubt(self, meeting) -> bool:
        return self._can_manage_agenda(meeting) and meeting.status in agenda.PROPOSAL_OPEN_STATUSES

    def _ris_auswahl(self, request, meeting):
        """
        Inhalt des Dialogs „Vorlagen in die Tagesordnung importieren“: Suche, Filter (Sitzung oder Gremium, Stand) und
        Treffer. ``teil=bereich`` liefert nur Filter und Treffer, damit Suchfeld und Auswahl beim Filtern bleiben.
        """
        if not self._ris_erlaubt(meeting):
            return HttpResponse(status=403)
        from .. import ratssitzung

        context = {
            "meeting": meeting,
            "org_slug": self.organization.slug,
            "angebot": ratssitzung.angebot_aus_formular(meeting, self.membership, request.POST),
            "moeglich": ratssitzung.moeglich(meeting),
        }
        vorlage = "_vb_ris_bereich.html" if ratssitzung.nur_bereich(request.POST) else "_vb_ris_auswahl.html"
        return _htmx_response(_render_partial(f"work/faction/neu/{vorlage}", context, request=request))

    def _ris_uebernehmen(self, request, meeting):
        """Gewählte Punkte und Vorlagen als TOPs importieren; Antwort: die neue Tagesordnung."""
        import json

        from .. import ratssitzung

        inhalt = ratssitzung.befehl_aus_formular(meeting, request.POST)
        ergebnis = self._befehl(request, tagesordnung.RIS_UEBERNEHMEN, inhalt)
        if not ergebnis.ok:
            if _status(ergebnis) == 403:
                return HttpResponse(status=403)
            return self._rejected(request, meeting, ergebnis.meldung, 400)
        meldung = ratssitzung.import_meldung(_daten(ergebnis))
        zahl = _daten(ergebnis).get("angelegt", 0)
        if self.is_htmx:
            meeting.refresh_from_db()
            trigger = json.dumps({"show-toast": {"message": meldung, "type": "success" if zahl else "info"}})
            return _htmx_response(self._render_agenda(request, meeting), trigger=trigger)
        messages.success(request, meldung)
        return self._redirect_detail(meeting)

    # -- Offene erinnern und Testmail (Issue #1071) ---------------------------

    def _remind_open(self, request, meeting):
        """„Offene erinnern“: Erinnerung an alle Eingeladenen ohne Rückmeldung, mit Sperrfrist gegen Mehrfachklicks."""
        ergebnis = self._befehl(request, fs.OFFENE_ERINNERN, {"meeting": str(meeting.pk)})
        if not ergebnis.ok and _status(ergebnis) == 403:
            if self.is_htmx:
                return HttpResponse(status=403)
            return self._fehler(request, meeting, "Keine Berechtigung zum Erinnern.")
        if not ergebnis.ok:
            messages.warning(request, ergebnis.meldung)
            return self._refresh_or_redirect(request, meeting)
        if _daten(ergebnis).get("im_hintergrund"):
            # Versand als Auftrag (Issue #529): Das Ergebnis steht danach bei den Personen
            return self._refresh_or_redirect(
                request,
                meeting,
                "Die Erinnerung an alle ohne Rückmeldung wird jetzt verschickt. Das Ergebnis steht gleich bei den "
                "Personen.",
            )
        ok, nicht = _daten(ergebnis).get("versendet", 0), _daten(ergebnis).get("nicht", 0)
        if nicht:
            messages.warning(
                request,
                f"Erinnerung an {ok} von {ok + nicht} Mitgliedern ohne Rückmeldung verschickt, "
                f"{nicht} nicht. Die Gründe stehen bei den Personen.",
            )
            return self._refresh_or_redirect(request, meeting)
        zahl = "ein Mitglied" if ok == 1 else f"{ok} Mitglieder"
        return self._refresh_or_redirect(request, meeting, f"Erinnerung an {zahl} ohne Rückmeldung verschickt.")

    def _test_invitation(self, request, meeting):
        """Testmail der Einladung an die eigene Adresse (Dialog „Jetzt einladen“); Antwort: ein Satz."""
        from django.core.cache import cache
        from django.utils.html import escape

        from ..services import FactionMeetingEmailService, TestmailError

        if not self.membership.has_permission("faction.invite"):
            return HttpResponse(status=403)
        # Schutz gegen Mehrfachklicks: je Person und Sitzung höchstens eine Testmail in 30 Sekunden
        sperre = f"faction:testmail:{meeting.pk}:{self.membership.pk}"
        if not cache.add(sperre, "1", timeout=30):
            text, fehler = "Die Testmail ist gerade unterwegs. Bitte warten Sie einen Moment.", True
        else:
            try:
                text = FactionMeetingEmailService().send_test_invitation(meeting, self.membership)
                fehler = False
            except TestmailError as exc:
                text, fehler = str(exc), True
        if self.is_htmx:
            klasse = ' class="fehler"' if fehler else ""
            return HttpResponse(f'<span{klasse} data-testid="fs-testmail-ergebnis">{escape(text)}</span>')
        (messages.error if fehler else messages.success)(request, text)
        return self._redirect_detail(meeting)

    # -- Protocol handlers ---------------------------------------------

    def _add_entry(self, request, meeting):
        """
        Protokolleintrag erfassen. Endgültig genehmigte Protokolle (Issue #63): ausschließlich sichtbare Nachträge,
        Originale bleiben unangetastet.
        """
        post = request.POST
        inhalt = {"meeting": str(meeting.pk), "content": post.get("content", "")}
        for feld, name in (
            ("entry_type", "entry_type"),
            ("agenda_item", "agenda_item_id"),
            ("speaker", "speaker"),
            ("action_assignee", "action_assignee"),
            ("action_due_date", "action_due_date"),
        ):
            if post.get(name):
                inhalt[feld] = post[name]
        ergebnis = self._befehl(request, protokoll.ANLEGEN, inhalt)
        if not ergebnis.ok:
            if ergebnis.meldung == protokoll.INHALT_FEHLT:
                if self.is_htmx:
                    return HttpResponse(protokoll.INHALT_FEHLT, status=400)
                return self._redirect_detail(meeting)
            if _status(ergebnis) == 403 or "entry_type" in ergebnis.feldfehler:
                return HttpResponse(status=_status(ergebnis))
            if ergebnis.meldung == protokoll.NACHTRAG_NUR_GENEHMIGT:
                return HttpResponse(status=400)
            return self._abgelehnt(request, meeting, ergebnis)
        if _daten(ergebnis).get("entry_type") == "addendum":
            return self._refresh_or_redirect(request, meeting, "Nachtrag erfasst.")
        return self._agenda_oder_detail(request, meeting, "Protokolleintrag gespeichert.")

    def _edit_entry(self, request, meeting):
        entry_id = request.POST.get("entry_id")
        if not entry_id:
            return HttpResponse(status=400)
        inhalt = {"meeting": str(meeting.pk), "entry": entry_id, "content": request.POST.get("content", "")}
        for feld in ("entry_type", "speaker"):
            if request.POST.get(feld):
                inhalt[feld] = request.POST[feld]
        ergebnis = self._befehl(request, protokoll.AENDERN, inhalt)
        if not ergebnis.ok:
            status = _status(ergebnis)
            if status == 404:
                raise Http404(ergebnis.meldung)
            return HttpResponse(status=status)
        return self._agenda_oder_detail(request, meeting)

    def _delete_entry(self, request, meeting):
        entry_id = request.POST.get("entry_id")
        if entry_id:
            ergebnis = self._befehl(request, protokoll.LOESCHEN, {"meeting": str(meeting.pk), "entry": entry_id})
            if not ergebnis.ok and _status(ergebnis) == 403:
                return HttpResponse(status=403)
        return self._agenda_oder_detail(request, meeting)

    def _record_decision(self, request, meeting):
        inhalt = {
            "item": request.POST.get("agenda_item_id") or "",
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
        ergebnis = self._befehl(request, tagesordnung.ABSTIMMUNG_ERFASSEN, inhalt)
        if not ergebnis.ok:
            return self._abgelehnt(request, meeting, ergebnis)
        return self._agenda_oder_detail(request, meeting, "Abstimmung erfasst.")

    def _approve_protocol(self, request, meeting):
        ergebnis = self._befehl(request, fs.PROTOKOLL_GENEHMIGEN, {"meeting": str(meeting.pk)})
        if not ergebnis.ok:
            if _status(ergebnis) == 403:
                return self._fehler(request, meeting, "Keine Berechtigung zur Protokollgenehmigung.")
            return self._fehler(request, meeting, ergebnis.meldung, neu_laden=True)
        return self._refresh_or_redirect(request, meeting, "Protokoll genehmigt.")

    # -- Attendance handlers -------------------------------------------

    def _respond(self, request, meeting):
        """Zu- oder Absage; nach der finalen Bestätigung (Issue #67) und ohne Zu- und Absagen (Issue #871) gesperrt."""
        status = request.POST.get("status")
        if status not in ("confirmed", "declined", "tentative"):
            return self._redirect_detail(meeting)
        inhalt = {
            "meeting": str(meeting.pk),
            "status": status,
            "response_message": request.POST.get("response_message", ""),
        }
        ergebnis = self._befehl(request, fs.ANTWORTEN, inhalt)
        if not ergebnis.ok:
            if _status(ergebnis) == 404 and self.is_htmx:
                return HttpResponse('<p class="text-red-600 text-sm">Keine Einladung gefunden</p>')
            if _status(ergebnis) == 404:
                return self._redirect_detail(meeting)
            return HttpResponse(status=_status(ergebnis))
        if self.is_htmx and fragment_neu(request):
            # Seite vor der Sitzung (Issue #1071): Antwort und Stand stehen an mehreren Stellen, also neu laden
            return self._refresh_or_redirect(request, meeting)
        if self.is_htmx:
            meeting.refresh_from_db()
            ctx = _get_meeting_context(self, meeting)
            html = _render_partial("work/faction/_sidebar.html", ctx, request=request)
            return _htmx_response(html)
        return self._redirect_detail(meeting)

    def _teilnahme_inhalt(self, request, meeting):
        """Teilnahme über attendance_id (auch Gäste) oder member_id (bisheriger Weg)."""
        inhalt = {"meeting": str(meeting.pk)}
        if request.POST.get("attendance_id"):
            inhalt["attendance"] = request.POST["attendance_id"]
        elif request.POST.get("member_id"):
            inhalt["membership"] = request.POST["member_id"]
        art = request.POST.get("participation_type", "")
        if art in dict(FactionAttendance.PARTICIPATION_TYPE_CHOICES):
            inhalt["participation_type"] = art
        return inhalt

    def _teilnahme_befehl(self, request, meeting, name, inhalt):
        ergebnis = self._befehl(request, name, inhalt)
        if not ergebnis.ok and _status(ergebnis) == 403:
            return HttpResponse(status=403)
        return self._anwesenheit_oder_detail(request, meeting)

    def _check_in(self, request, meeting):
        return self._teilnahme_befehl(request, meeting, fs.EINCHECKEN, self._teilnahme_inhalt(request, meeting))

    def _check_out(self, request, meeting):
        inhalt = self._teilnahme_inhalt(request, meeting)
        inhalt.pop("participation_type", None)
        return self._teilnahme_befehl(request, meeting, fs.AUSCHECKEN, inhalt)

    def _set_participation(self, request, meeting):
        """Teilnahmeart je Person setzen: vor Ort/online (Issue #67)."""
        inhalt = self._teilnahme_inhalt(request, meeting)
        if "participation_type" not in inhalt:
            if not self.membership.has_permission("faction.manage"):
                return HttpResponse(status=403)
            return self._anwesenheit_oder_detail(request, meeting)
        return self._teilnahme_befehl(request, meeting, fs.TEILNAHMEART, inhalt)

    def _confirm_attendance(self, request, meeting):
        """
        Teilnahmen final bestätigen (Issue #67).

        Nach der Sitzung durch den Vorstand (Vorsitz/stellv. Vorsitz — der
        Stellvertreter ohne formale Delegation, dokumentiert wird nur, wer
        bestätigt hat). Danach sind Teilnahme-Änderungen gesperrt.
        """
        ergebnis = self._befehl(request, fs.TEILNAHMEN_BESTAETIGEN, {"meeting": str(meeting.pk)})
        if ergebnis.ok:
            return self._refresh_or_redirect(request, meeting, "Teilnahmen final bestätigt.")
        if ergebnis.meldung == fs.SCHON_BESTAETIGT:
            messages.warning(request, ergebnis.meldung)
            return self._refresh_or_redirect(request, meeting)
        messages.error(request, ergebnis.meldung)
        if self.is_htmx:
            return HttpResponse(status=403 if _status(ergebnis) == 403 else 400)
        return self._redirect_detail(meeting)

    def _add_attendee(self, request, meeting):
        post = request.POST
        inhalt = {"meeting": str(meeting.pk), "attendee_type": post.get("attendee_type", "")}
        if post.get("attendee_type") == "guest":
            inhalt["guest_name"] = post.get("guest_name", "")
        elif post.get("membership_id"):
            inhalt["membership"] = post["membership_id"]
        if post.get("status"):
            inhalt["status"] = post["status"]
        ergebnis = self._befehl(request, fs.TEILNAHME_HINZUFUEGEN, inhalt)
        if not ergebnis.ok:
            status = _status(ergebnis)
            if status in (403, 404):
                return self._abgelehnt(request, meeting, ergebnis)
            if ergebnis.meldung == fs.SCHON_IN_LISTE:
                from apps.tenants.models import Membership

                mitglied = Membership.objects.select_related("user").get(pk=inhalt["membership"])
                messages.warning(request, f"{mitglied.user.get_display_name()} ist bereits in der Teilnehmerliste.")
                return self._redirect_detail(meeting)
            return self._fehler(request, meeting, ergebnis.meldung)

        if self.is_htmx and fragment_neu(request):
            # Seite vor der Sitzung (Issue #1071): die Liste steht in der Einladung, also neu laden
            return self._refresh_or_redirect(request, meeting, "Teilnehmer hinzugefügt.")
        if self.is_htmx:
            return self._anwesenheit_oder_detail(request, meeting)
        return self._refresh_or_redirect(request, meeting, "Teilnehmer hinzugefügt.")

    # -- Proposal handlers ---------------------------------------------

    def _propose(self, request, meeting):
        title = request.POST.get("title", "").strip()
        inhalt = {
            "meeting": str(meeting.pk),
            "title": title,
            "description": request.POST.get("description", ""),
            "visibility": request.POST.get("visibility", "public"),
        }
        ergebnis = self._befehl(request, tagesordnung.VORSCHLAGEN, inhalt)
        if not ergebnis.ok:
            meldung = tagesordnung.TEIL_UNBEKANNT if _teil_unbekannt(ergebnis) else ergebnis.meldung
            return self._fehler(request, meeting, meldung)
        messages.success(request, f"Vorschlag '{title}' eingereicht.")
        return self._refresh_or_redirect(request, meeting)

    def _vorschlag_entscheiden(self, request, meeting, name, inhalt, ohne_recht, erfolg):
        """Vorschlag annehmen oder ablehnen; ``erfolg`` bekommt den Titel des TOPs."""
        ergebnis = self._befehl(request, name, inhalt)
        if not ergebnis.ok:
            status = _status(ergebnis)
            # Fehlt das Recht, steht es auf der Seite; nichtöffentliche Vorschläge sind für Nicht-Vereidigte gesperrt
            if status == 403 and ergebnis.meldung != tagesordnung.GESPERRT:
                return self._fehler(request, meeting, ohne_recht)
            return self._abgelehnt(request, meeting, ergebnis)
        titel = FactionAgendaItem.objects.filter(pk=inhalt["item"]).values_list("title", flat=True).first()
        messages.success(request, erfolg.format(titel=titel))
        return self._refresh_or_redirect(request, meeting)

    def _accept_proposal(self, request, meeting):
        inhalt = {
            "item": request.POST.get("item_id") or "",
            "meeting": str(meeting.pk),
            "number": request.POST.get("number", "").strip(),
        }
        # Wer aufnimmt, entscheidet über den Teil der Tagesordnung (Issue #1160)
        if request.POST.get("visibility") in ("public", "internal"):
            inhalt["visibility"] = request.POST["visibility"]
        return self._vorschlag_entscheiden(
            request,
            meeting,
            tagesordnung.ANNEHMEN,
            inhalt,
            "Keine Berechtigung zum Annehmen von Vorschlägen.",
            "Vorschlag '{titel}' angenommen.",
        )

    def _reject_proposal(self, request, meeting):
        inhalt = {
            "item": request.POST.get("item_id") or "",
            "meeting": str(meeting.pk),
            "reason": request.POST.get("reason", ""),
        }
        return self._vorschlag_entscheiden(
            request,
            meeting,
            tagesordnung.ABLEHNEN,
            inhalt,
            "Keine Berechtigung zum Ablehnen von Vorschlägen.",
            "Vorschlag '{titel}' abgelehnt.",
        )

    # -- Task handler --------------------------------------------------

    def _create_task(self, request, meeting):
        inhalt = {"meeting": str(meeting.pk), "entry": request.POST.get("entry_id") or ""}
        ergebnis = self._befehl(request, protokoll.AUFGABE_ANLEGEN, inhalt)
        if not ergebnis.ok:
            if ergebnis.meldung == protokoll.NUR_AUFGABEN:
                return self._fehler(request, meeting, ergebnis.meldung)
            if ergebnis.meldung == protokoll.SCHON_AUFGABE:
                messages.info(request, ergebnis.meldung)
                return self._redirect_detail(meeting)
            return self._abgelehnt(request, meeting, ergebnis)
        from apps.work.tasks.models import Task

        task_title = Task.objects.filter(pk=ergebnis.quittung.aggregate_id).values_list("title", flat=True).first()
        task_title = task_title or ""
        short_title = task_title[:50] + "..." if len(task_title) > 50 else task_title
        messages.success(request, f"Aufgabe '{short_title}' erstellt.")
        return self._redirect_detail(meeting)


def _status(ergebnis) -> int:
    """HTTP-Status eines abgelehnten Befehls für die Oberfläche: 403 und 404 bleiben, fachliche Ablehnungen 400."""
    status = ergebnis.problem.status if ergebnis.problem else 400
    return status if status in (403, 404) else 400


def _wenn_verwehrt(ergebnis, meldung: str) -> str:
    """Bei fehlendem Recht die bisherige Meldung der Seite, sonst der Satz des Befehls."""
    return meldung if _status(ergebnis) == 403 else ergebnis.meldung


def _teil_unbekannt(ergebnis) -> bool:
    """Der Vertrag kennt den Teil der Tagesordnung nicht (nicht: die Art der Sitzung hat keinen NÖ-Teil)."""
    return bool(ergebnis.problem and ergebnis.problem.kind == VALIDATION_KIND and "visibility" in ergebnis.feldfehler)


def _daten(ergebnis) -> dict:
    return dict(ergebnis.quittung.data) if ergebnis.quittung else {}


def _datum_uhrzeit(tag, uhrzeit):
    """Beginn aus Formularfeldern; ungültige Angaben lassen den Beginn unverändert (wie bisher)."""
    if not tag:
        return None
    try:
        return datetime.strptime(f"{tag} {uhrzeit}", "%Y-%m-%d %H:%M")
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# 4. Agenda Item Panel (Slide-Over)
# ---------------------------------------------------------------------------
