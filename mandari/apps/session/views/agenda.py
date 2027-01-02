# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Tagesordnungs-Verwaltung für das Session RIS (Issue #26).

Vollständiges TOP-Management: Anlegen, Bearbeiten, Absetzen (dokumentiert
statt gelöscht), Löschen, Umsortieren (Drag-and-drop + Auf/Ab) mit
automatischer Ö/NÖ-getrennter Neu-Nummerierung, Unterpunkten (5.1, 5.2)
und Nachtrags-Kennzeichnung nach Ladungsversand. Als Vorlage eines TOP sind nur freigegebene Vorlagen
wählbar (Issue #721).

Jede Änderung ist ein Befehl aus ``apps.session.befehle.tagesordnung`` (Issue #1589), derselbe wie über die gemeinsame
Schnittstelle; die Views lesen nur das Formular. Nach der Genehmigung der Niederschrift sind Tagesordnung und
Anwesenheit gesperrt (``protocol_lock``): Der Befehl lehnt ab (409), die View meldet das auf der Sitzungsseite.
"""

from typing import Any

from django.contrib import messages
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views import View
from django.views.generic import (
    CreateView,
    UpdateView,
)

from apps.common.params import uuid_param
from hub.commands.problems import VALIDATION_KIND

from ..befehle import ausfuehren
from ..befehle import tagesordnung as befehle
from ..models import (
    SessionAgendaItem,
    SessionAttendance,
    SessionMeeting,
    SessionPaper,
)
from ..permissions import AM_OBJEKT, SessionViewMixin
from ..services import (
    agenda_service,
    agenda_template_service,
    participation_service,
    protocol_lock,
    vertraulichkeit,
)
from ..visibility import meeting_q
from .attendance import SessionAttendanceForm
from .stufe import StufeFormMixin, neu_vertraulich

# =============================================================================
# HELPERS
# =============================================================================


def _meetings(view):
    """Sitzungen des Mandanten, nichtöffentliche nur mit dem NÖ-Sichtrecht (wie die Sitzungsansicht)."""
    return SessionMeeting.objects.filter(tenant=view.session_tenant).visible_to(view.session_permissions)


def _items(view):
    """TOPs des Mandanten; nichtöffentliche TOPs und TOPs nichtöffentlicher Sitzungen nur mit NÖ-Sichtrecht.

    Das Bearbeitungsrecht allein genügt nicht: Sonst ließen sich Betreff und Vorlage eines NÖ-TOPs
    über die Bearbeitungsseite lesen bzw. der TOP absetzen, löschen oder verschieben.
    """
    return (
        SessionAgendaItem.objects.filter(meeting__tenant=view.session_tenant)
        .visible_to(view.session_permissions)
        .select_related("meeting")
    )


def _papers(view, current_id=None):
    """
    Auswahl „Vorlage“: nur freigegebene Vorlagen (Issue #721), nichtöffentliche nur mit dem NÖ-Sichtrecht für
    Vorlagen. ``current_id``: bereits verknüpfte Vorlage bleibt wählbar (Bestand vor der Prüfung).
    """
    released = Q(status__in=agenda_service.RELEASED_PAPER_STATUSES)
    if current_id is not None:
        released |= Q(pk=current_id)
    return SessionPaper.objects.filter(released, tenant=view.session_tenant).visible_to(view.session_permissions)


def _get_meeting(view, meeting_id):
    return view.bezug(get_object_or_404(_meetings(view), pk=meeting_id))


def _get_item(view, item_id):
    return view.bezug(get_object_or_404(_items(view), pk=item_id))


def _meeting_redirect(view, meeting):
    return redirect(
        "session:meeting_detail",
        tenant_slug=view.session_tenant.slug,
        meeting_id=meeting.id,
    )


def _abgelehnt(view, ergebnis, meeting_id):
    """
    Befehl abgelehnt (etwa genehmigte Niederschrift): Hinweis auf der Sitzungsseite statt Änderung. Per HTMX lädt die
    Seite neu, damit der Hinweis erscheint.
    """
    messages.error(view.request, ergebnis.meldung)
    if view.is_htmx:
        return HttpResponse(status=204, headers={"HX-Refresh": "true"})
    return redirect("session:meeting_detail", tenant_slug=view.session_tenant.slug, meeting_id=meeting_id)


def _kennung(objekt) -> str | None:
    return str(objekt.pk) if objekt is not None else None


def _top_inhalt(form) -> dict[str, Any]:
    """TOP-Formular in der Form des Vertrags (``session.agendaitem.create`` bzw. ``.update``)."""
    daten = form.cleaned_data
    return {
        "name": str(daten.get("name") or "").strip(),
        "is_public": bool(daten.get("is_public")),
        "paper": _kennung(daten.get("paper")),
        "parent": _kennung(daten.get("parent")),
        "requires_secrecy": bool(daten.get("requires_secrecy")),
        "kind": daten.get("kind") or "",
        # Stufe „vertraulich“ (Issue #774) nur bei einer Änderung: Sonst folgt der TOP seiner Vorlage und dem Oberpunkt
        **({"is_confidential": bool(daten["is_confidential"])} if "is_confidential" in form.changed_data else {}),
    }


def _nach_dem_speichern(view, form, item):
    """Zur Sitzung; gerade vertraulich gestellt: zuerst zur Frage, wer den TOP sehen darf (Issue #774)."""
    if neu_vertraulich(form):
        return reverse("session:agenda_item_confidential", args=[view.session_tenant.slug, item.pk])
    if item.is_confidential and "is_confidential" not in form.changed_data and not form.initial.get("is_confidential"):
        messages.info(view.request, vertraulichkeit.TOP_FOLGT)
    return reverse("session:meeting_detail", args=[view.session_tenant.slug, item.meeting_id])


class AgendaTemplateApplyView(SessionViewMixin, View):
    """Tagesordnungsvorlage übernehmen (Issue #757), z. B. „Konstituierende Sitzung (Niedersachsen)“."""

    permission_required = "tagesordnung.bearbeiten"
    im_bereich = AM_OBJEKT
    http_method_names = ["post"]

    def post(self, request, tenant_slug, meeting_id):
        meeting = _get_meeting(self, meeting_id)
        schluessel = str(request.POST.get("vorlage") or "")
        ergebnis = ausfuehren(
            request, befehle.VORLAGE_UEBERNEHMEN, {"meeting": str(meeting.pk), "template": schluessel}
        )
        if ergebnis.problem is not None and ergebnis.problem.status == 409:
            return _abgelehnt(self, ergebnis, meeting.pk)
        if ergebnis.quittung is None:
            # Kein Schlüssel einer Vorlage (Vertrag): dieselbe Bitte wie bei einer unbekannten Vorlage
            ungueltig = ergebnis.problem is not None and ergebnis.problem.kind == VALIDATION_KIND
            messages.error(request, befehle.VORLAGE_WAEHLEN if ungueltig else ergebnis.meldung)
            return _meeting_redirect(self, meeting)
        vorlage = {v.key: v for v in agenda_template_service.available(self.session_tenant)}[schluessel]
        daten = ergebnis.quittung.data
        messages.success(request, f"{daten['angelegt']} Tagesordnungspunkte aus „{vorlage.label}“ übernommen.")
        if daten.get("format_geaendert"):
            messages.info(request, f"Die Sitzung ist jetzt als Präsenzsitzung angesetzt. {vorlage.hint}".strip())
        if daten.get("hinweis"):
            messages.warning(request, daten["hinweis"])
        return _meeting_redirect(self, meeting)


# =============================================================================
# AGENDA ITEMS
# =============================================================================


class AgendaItemCreateView(StufeFormMixin, SessionViewMixin, CreateView):
    """Create a new agenda item via HTMX (mit Merkmal „geheimhaltungspflichtig“, Issue #754)."""

    model = SessionAgendaItem
    template_name = "session/neu/_formular_top_anlegen.html"
    fields = ["name", "is_public", "is_confidential", "paper", "parent", "requires_secrecy", "kind"]
    permission_required = "tagesordnung.bearbeiten"
    im_bereich = AM_OBJEKT

    def get_form(self, form_class=None):
        # Sitzung des Mandanten mit Sichtrecht – schon für das Formular, nicht erst beim Speichern
        meeting = _get_meeting(self, self.kwargs["meeting_id"])
        form = super().get_form(form_class)
        form.fields["paper"].queryset = _papers(self)
        form.fields["parent"].queryset = _items(self).filter(meeting=meeting, parent__isnull=True).order_by("order")
        return form

    def form_valid(self, form):
        meeting = _get_meeting(self, self.kwargs["meeting_id"])
        # Einreihen vor den Ende-TOPs, Nachtrag nach Versand der Ladung und Nummern übernimmt der Befehl
        ergebnis = ausfuehren(self.request, befehle.ANLEGEN, {"meeting": str(meeting.pk), **_top_inhalt(form)})
        if ergebnis.problem is not None and ergebnis.problem.status == 409:
            return _abgelehnt(self, ergebnis, meeting.pk)
        if ergebnis.quittung is None:
            ergebnis.in_formular(form, regeln_am_feld=True)
            return self.form_invalid(form)
        self.object = SessionAgendaItem.objects.get(pk=ergebnis.quittung.reference)
        ziel = _nach_dem_speichern(self, form, self.object)
        if self.is_htmx:
            weiter = {"HX-Redirect": ziel} if neu_vertraulich(form) else {"HX-Refresh": "true"}
            return HttpResponse(status=204, headers={"HX-Trigger": "agendaItemCreated", **weiter})
        return redirect(ziel)


class AgendaItemUpdateView(StufeFormMixin, SessionViewMixin, UpdateView):
    """TOP bearbeiten (Betreff, Ö/NÖ, Vorlagenzuordnung, Unterpunkt-Zuordnung, Geheimhaltungspflicht #754)."""

    model = SessionAgendaItem
    template_name = "session/neu/top_formular.html"
    fields = ["name", "is_public", "is_confidential", "paper", "parent", "requires_secrecy", "kind"]
    pk_url_kwarg = "item_id"
    permission_required = "tagesordnung.bearbeiten"
    im_bereich = AM_OBJEKT

    def get_queryset(self):
        return _items(self)

    def get(self, request, *args, **kwargs):
        response = super().get(request, *args, **kwargs)
        item = self.object
        # Lesezugriff auf einen nichtöffentlichen TOP protokollieren (Issue #221): nur Objekt, nie Inhalt
        if not item.is_public or not item.meeting.is_public:
            from .. import audit

            audit.log_read(
                request,
                item,
                tenant=self.session_tenant,
                user=self.session_user,
                changes={"umfang": "nichtöffentlicher Tagesordnungspunkt"},
            )
        return response

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Genehmigte Niederschrift: nur noch Rücknahme auf nichtöffentlich (protocol_lock.is_retraction)
        context["protocol_locked"] = protocol_lock.is_locked(self.object.meeting_id)
        return context

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        form.fields["paper"].queryset = _papers(self, current_id=self.object.paper_id)
        form.fields["parent"].queryset = (
            _items(self)
            .filter(meeting=self.object.meeting, parent__isnull=True)
            .exclude(pk=self.object.pk)
            .order_by("order")
        )
        return form

    def form_valid(self, form):
        # Ö/NÖ-Regeln, Freigabe der Vorlage, Sperre nach der Genehmigung und Nummern prüft bzw. vergibt der Befehl
        ergebnis = ausfuehren(self.request, befehle.AENDERN, {"agendaitem": str(self.object.pk), **_top_inhalt(form)})
        if ergebnis.problem is not None and ergebnis.problem.status == 409:
            # Genehmigte Niederschrift: nur die Rücknahme auf nichtöffentlich bleibt möglich
            messages.error(self.request, ergebnis.meldung)
            return redirect(self.get_success_url())
        if not ergebnis.ok:
            ergebnis.in_formular(form, regeln_am_feld=True)
            return self.form_invalid(form)
        self.object.refresh_from_db()
        messages.success(self.request, f"TOP „{self.object.name}“ wurde aktualisiert.")
        return redirect(_nach_dem_speichern(self, form, self.object))

    def get_success_url(self):
        return reverse(
            "session:meeting_detail",
            kwargs={
                "tenant_slug": self.session_tenant.slug,
                "meeting_id": self.object.meeting_id,
            },
        )


class AgendaItemWithdrawView(SessionViewMixin, View):
    """TOP absetzen (dokumentiert statt gelöscht) bzw. Absetzung aufheben."""

    permission_required = "tagesordnung.bearbeiten"
    im_bereich = AM_OBJEKT
    http_method_names = ["post"]

    def post(self, request, tenant_slug, item_id):
        item = _get_item(self, item_id)
        if request.POST.get("restore") == "1":
            ergebnis = ausfuehren(request, befehle.WIEDER_AUFNEHMEN, {"agendaitem": str(item.pk)})
            text = f"Absetzung von TOP {item.number} wurde aufgehoben."
        else:
            inhalt = {"agendaitem": str(item.pk), "reason": request.POST.get("reason", "").strip()}
            ergebnis = ausfuehren(request, befehle.ABSETZEN, inhalt)
            text = f"TOP {item.number} „{item.name}“ wurde abgesetzt."
        if not ergebnis.ok:
            return _abgelehnt(self, ergebnis, item.meeting_id)
        messages.success(request, text)
        return _meeting_redirect(self, item.meeting)


class AgendaItemDeleteView(SessionViewMixin, View):
    """TOP löschen (für versehentlich angelegte Punkte; Absetzen bevorzugen)."""

    permission_required = "tagesordnung.bearbeiten"
    im_bereich = AM_OBJEKT
    http_method_names = ["post"]

    def post(self, request, tenant_slug, item_id):
        item = _get_item(self, item_id)
        meeting = item.meeting
        name = f"TOP {item.number} „{item.name}“"
        # Gelöscht samt Unterpunkten, neue Nummerierung der übrigen (Befehl)
        ergebnis = ausfuehren(request, befehle.LOESCHEN, {"agendaitem": str(item.pk)})
        if not ergebnis.ok:
            return _abgelehnt(self, ergebnis, meeting.pk)
        messages.success(request, f"{name} wurde gelöscht.")
        return _meeting_redirect(self, meeting)


class AgendaItemMoveView(SessionViewMixin, View):
    """TOP per Auf-/Ab-Schaltfläche innerhalb seines Teils verschieben."""

    permission_required = "tagesordnung.bearbeiten"
    im_bereich = AM_OBJEKT
    http_method_names = ["post"]

    def post(self, request, tenant_slug, item_id):
        item = _get_item(self, item_id)
        direction = request.POST.get("direction")
        if direction not in ("up", "down"):
            messages.error(request, "Ungültige Richtung.")
            return _meeting_redirect(self, item.meeting)
        ergebnis = ausfuehren(request, befehle.VERSCHIEBEN, {"agendaitem": str(item.pk), "direction": direction})
        if not ergebnis.ok:
            return _abgelehnt(self, ergebnis, item.meeting_id)
        return _meeting_redirect(self, item.meeting)


class AgendaReorderView(SessionViewMixin, View):
    """Drag-and-drop-Reihenfolge übernehmen (Liste von TOP-IDs)."""

    permission_required = "tagesordnung.bearbeiten"
    im_bereich = AM_OBJEKT
    http_method_names = ["post"]

    def post(self, request, tenant_slug, meeting_id):
        meeting = _get_meeting(self, meeting_id)
        raw = request.POST.get("order", "")
        # Unbekannte Kennungen zählen nicht (wie bisher); im Vertrag stehen nur gültige
        ordered_ids = [str(kennung) for kennung in (uuid_param(part.strip()) for part in raw.split(",")) if kennung]
        ergebnis = ausfuehren(request, befehle.ORDNEN, {"meeting": str(meeting.pk), "order": ordered_ids})
        per_skript = self.is_htmx or request.headers.get("X-Requested-With") == "XMLHttpRequest"
        if not ergebnis.ok:
            messages.error(request, ergebnis.meldung)
            if per_skript:
                status = ergebnis.problem.status if ergebnis.problem is not None else 409
                return JsonResponse({"ok": False, "message": ergebnis.meldung}, status=status)
            return _meeting_redirect(self, meeting)
        if per_skript:
            return JsonResponse({"ok": True})
        return _meeting_redirect(self, meeting)


class _AttendanceRowForm(SessionAttendanceForm):
    """Liest die Zeile; ob zugeschaltet werden darf, prüft der Befehl ``session.attendance.update``."""

    def clean_participation_mode(self) -> str:
        return str(self.cleaned_data.get("participation_mode") or self.instance.participation_mode)


class AttendanceUpdateView(SessionViewMixin, UpdateView):
    """Anwesenheitszeile speichern (Schnellerfassung per HTMX, nur POST)."""

    model = SessionAttendance
    template_name = "session/neu/_anwesenheit_zeile.html"
    context_object_name = "attendance"  # auch bei ungültiger Eingabe rendert die Zeile
    # Teilnahmeart (Issue #139): nur in hybriden und digitalen Sitzungen zugeschaltet
    form_class = _AttendanceRowForm
    pk_url_kwarg = "attendance_id"
    permission_required = "manage_attendance"
    im_bereich = AM_OBJEKT
    http_method_names = ["post"]

    def get_queryset(self):
        # Anwesenheit nichtöffentlicher Sitzungen nur mit NÖ-Sichtrecht (wie das Anlegen)
        return SessionAttendance.objects.filter(
            meeting_q(self.session_permissions, "meeting__"), meeting__tenant=self.session_tenant
        )

    def _row_context(self, attendance, form=None):
        """Zeile mit Teilnahmeart-Auswahl und Vermerk (Zuschaltung, Störungen) wie in der Sitzungsansicht."""
        # Spalte „Teilnahme“ wie in der Tabelle, aus der die Zeile kommt (dort kann sie auch in einer
        # Präsenzsitzung stehen, solange jemand zugeschaltet erfasst ist) – sonst verrutscht die Zeile
        mode_column = (
            participation_service.remote_allowed(attendance.meeting) or self.request.POST.get("mode_column") == "1"
        )
        attendance.participation_note = participation_service.participation_note(attendance, show_mode=mode_column)
        return {
            "attendance": attendance,
            "form": form,
            "tenant_slug": self.session_tenant.slug,
            "mode_column": mode_column,
        }

    def form_invalid(self, form):
        return self.render_to_response(self._row_context(self.object, form))

    def form_valid(self, form):
        daten = form.cleaned_data
        inhalt = {
            "attendance": str(self.object.pk),
            "status": daten["status"],
            "participation_mode": daten.get("participation_mode") or self.object.participation_mode,
            "arrival_time": daten["arrival_time"].strftime("%H:%M") if daten.get("arrival_time") else None,
            "departure_time": daten["departure_time"].strftime("%H:%M") if daten.get("departure_time") else None,
            "notes": str(daten.get("notes") or ""),
        }
        # Zu-/Absage durch den Sitzungsdienst: Zeitstempel, Herkunft, Grund und Vertretung (Issue #225) im Befehl
        ergebnis = ausfuehren(self.request, befehle.ANWESENHEIT, inhalt)
        if ergebnis.problem is not None and ergebnis.problem.status == 409:
            return _abgelehnt(self, ergebnis, self.object.meeting_id)
        if not ergebnis.ok:
            self.object.refresh_from_db()
            ergebnis.in_formular(form, regeln_am_feld=True)
            return self.form_invalid(form)
        self.object = SessionAttendance.objects.select_related("meeting", "person").get(pk=self.object.pk)

        if self.is_htmx:
            return self.render_to_response(self._row_context(self.object))
        return redirect(
            "session:meeting_detail",
            tenant_slug=self.session_tenant.slug,
            meeting_id=self.object.meeting_id,
        )
