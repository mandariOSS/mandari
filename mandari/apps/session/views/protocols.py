# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Niederschrift-Workflow für das Session RIS (Issue #31).

Views für:
- Protokoll-Ansicht je Sitzung (Status, TOP-Struktur, Teilnehmerverzeichnis, Berichtigungen)
- Anlegen + Bearbeiten (allgemeiner Teil Ö/NÖ, TOP-weise Protokolltexte und
  Beschlussergebnisse, Unterschriften-Block)
- Workflow-Aktionen: zur Prüfung geben -> genehmigen (mit Genehmigungsvermerk und TOP der
  Folgesitzung) / zurückweisen -> veröffentlichen (öffentliche Fassung über OParl und im
  Bürgerportal) -> Veröffentlichung zurücknehmen; je Mandant ohne Genehmigungsschritt
- Berichtigung nach der Genehmigung (Issue #318)
- Niederschrift-PDF (Ö-Fassung und interne NÖ-Fassung)

Geschrieben wird nur über Befehle (``apps/session/befehle/niederschriften.py``, Issue #1589): Die Views lesen das
Formular und rufen den Befehl auf, den auch die Schnittstelle anbietet. Rechte, Sperren, Vier-Augen-Prinzip, Prüfung,
Prüfprotokoll und Ereignisse liegen beim Befehl.
"""

from typing import Any
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views import View
from django.views.generic import TemplateView

from apps.common.params import uuid_param

from .. import audit
from ..befehle import ausfuehren, niederschriften
from ..models import (
    SessionAgendaItem,
    SessionMeeting,
    SessionProtocolCorrection,
    SessionTextBlock,
    SessionUser,
    SessionVote,
)
from ..permissions import AM_OBJEKT, SessionViewMixin
from ..protokolldienst import vorschlaege as protokolldienst_vorschlaege
from ..services import (
    agenda_service,
    four_eyes_service,
    participation_service,
    protocol_correction_service,
    protocol_service,
    voting_service,
)
from .dokumentvorlagen import dokument, will_word

#: Formularfelder: Protokolltext je TOP (``protocol_note_<TOP>``) und Einzelstimmen einer Berichtigung
NOTE_FIELD = "protocol_note_"
VOTE_FIELD = protocol_correction_service.VOTE_PREFIX
#: Farbe des Status-Badges
STATUS_TONES = {"draft": "gray", "review": "amber", "approved": "blue", "published": "green"}


def _get_meeting(view, meeting_id):
    qs = SessionMeeting.objects.filter(tenant=view.session_tenant).select_related("organization", "tenant")
    qs = qs.visible_to(view.session_permissions)
    return view.bezug(get_object_or_404(qs, pk=meeting_id))


def _protocol_redirect(view, meeting):
    return redirect(
        "session:meeting_protocol",
        tenant_slug=view.session_tenant.slug,
        meeting_id=meeting.id,
    )


def _tagesordnung(view: Any, meeting: SessionMeeting, *, can_view_np: bool) -> dict[str, Any]:
    """
    Tagesordnung für die Niederschrift; nichtöffentliche Protokolltexte nur an TOPs, deren Nichtöffentliches die Person
    sieht (``noe_text``), beim vertraulichen TOP also nur für den benannten Kreis (Issue #774).
    """
    agenda = agenda_service.grouped_agenda(
        meeting, include_non_public=can_view_np, kreis=view.session_permissions.kreis
    )
    for item in agenda["public"] + agenda["non_public"]:
        for entry in [item, *item.children_list]:
            entry.noe_text = not entry.verdeckt and (can_view_np or entry.is_confidential)
            entry.protocol_note_np = entry.get_protocol_note_decrypted() if entry.noe_text else ""
    return agenda


class ProtocolDetailView(SessionViewMixin, TemplateView):
    """Protokoll-Ansicht: Status, Workflow-Aktionen, TOP-Struktur, Teilnehmer, Berichtigungen."""

    template_name = "session/neu/niederschrift.html"
    permission_required = "view_protocols"
    im_bereich = AM_OBJEKT

    def get_context_data(self, **kwargs):
        meeting = _get_meeting(self, self.kwargs["meeting_id"])
        context = super().get_context_data(**kwargs)
        protocol = getattr(meeting, "protocol", None)

        can_view_np = self.session_permissions.sieht_noe_niederschrift(meeting)
        agenda = _tagesordnung(self, meeting, can_view_np=can_view_np)

        can_approve = self.has_permission("niederschrift.genehmigen")
        can_publish = self.has_permission("niederschrift.veroeffentlichen")
        direct_mode = self.session_tenant.protocol_direct_publication
        corrections = (
            protocol_correction_service.internal_rows(
                protocol, zugriff=self.session_permissions, actor=self.session_user
            )
            if protocol
            else []
        )
        context.update(
            {
                "meeting": meeting,
                "protocol": protocol,
                "agenda_public": agenda["public"],
                "agenda_non_public": agenda["non_public"],
                "participants": protocol_service.participant_directory(meeting),
                "content_np": (protocol.get_content_decrypted() or "") if protocol and can_view_np else "",
                "can_view_np": can_view_np,
                "can_create": self.has_permission("create_protocols"),
                "can_edit": self.has_permission("edit_protocols"),
                "can_approve": can_approve,
                "can_publish": can_publish,
                "locked": bool(protocol and protocol.is_locked),
                "status_tone": STATUS_TONES.get(protocol.status, "gray") if protocol else "gray",
                "direct_mode": direct_mode,
                "corrections": corrections,
                "can_correct": bool(
                    protocol and protocol.is_locked and self.has_permission("niederschrift.berichtigen")
                ),
                # Vorschläge eines angebundenen Protokolldienstes (docs/PROTOKOLLDIENST.md)
                "vorschlaege": protokolldienst_vorschlaege.offene(meeting, zugriff=self.session_permissions),
                "vorschlaege_editierbar": self.has_permission("edit_protocols")
                and (protocol is None or protocol.status in protokolldienst_vorschlaege.EDITABLE),
            }
        )
        # Genehmigungsvermerk: TOP „Genehmigung der Niederschrift“ bzw. Folgesitzung des Gremiums
        if protocol and protocol.status == "review" and (can_approve or can_publish and direct_mode):
            context["approval_items"] = protocol_service.approval_candidates(
                meeting, permissions=self.session_permissions
            )
            # Folgesitzungen des Gremiums – nichtöffentliche nur mit NÖ-Sichtrecht (wie approval_candidates)
            context["approval_meetings"] = (
                SessionMeeting.objects.filter(
                    tenant=self.session_tenant,
                    organization=meeting.organization,
                    start__gt=meeting.start,
                )
                .visible_to(self.session_permissions)
                .order_by("start")[:20]
            )
            # Vier-Augen-Prinzip und Vertretung (Issue #222): Hinweis statt wirkungslosem Knopf
            context["freigabe"] = four_eyes_service.evaluate(
                four_eyes_service.PROCESS_PROTOCOL,
                protocol,
                self.session_user,
                recht="niederschrift.veroeffentlichen" if direct_mode else None,
            )
        # Lesezugriff auf nichtöffentliche Niederschriftteile protokollieren (Issue #221)
        np_corrections = any(not row["correction"].is_public for row in corrections)
        if agenda["non_public"] or (can_view_np and (not meeting.is_public or context["content_np"] or np_corrections)):
            audit.log_read(
                self.request,
                protocol or meeting,
                tenant=self.session_tenant,
                user=self.session_user,
                changes={"umfang": "Niederschrift, nichtöffentlicher Teil"},
            )
        return context


class ProtocolCreateView(SessionViewMixin, View):
    """Protokoll zu einer Sitzung anlegen (vorbefüllt aus den Sitzungsdaten)."""

    permission_required = "create_protocols"
    im_bereich = AM_OBJEKT
    http_method_names = ["post"]

    def post(self, request, tenant_slug, meeting_id):
        meeting = _get_meeting(self, meeting_id)
        ergebnis = ausfuehren(request, niederschriften.ANLEGEN, {"meeting": str(meeting.pk)})
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
        elif ergebnis.quittung.data.get("angelegt"):
            messages.success(request, "Protokoll wurde angelegt.")
        else:
            messages.info(request, "Für diese Sitzung existiert bereits ein Protokoll.")
        return _protocol_redirect(self, meeting)


class ProtocolEditView(SessionViewMixin, TemplateView):
    """
    Protokoll bearbeiten: allgemeiner Teil (Ö/NÖ), Unterschriften-Block und
    TOP-weise Protokolltexte + Beschlussergebnisse.
    """

    template_name = "session/neu/niederschrift_bearbeiten.html"
    permission_required = "edit_protocols"
    im_bereich = AM_OBJEKT

    def _load(self):
        meeting = _get_meeting(self, self.kwargs["meeting_id"])
        protocol = getattr(meeting, "protocol", None)
        return meeting, protocol

    def get(self, request, *args, **kwargs):
        meeting, protocol = self._load()
        if protocol is None:
            messages.error(request, "Für diese Sitzung existiert noch kein Protokoll.")
            return _protocol_redirect(self, meeting)
        if protocol.status not in ("draft", "review"):
            messages.error(
                request,
                "Genehmigte/veröffentlichte Niederschriften sind nicht mehr bearbeitbar. "
                "Korrekturen laufen über eine Berichtigung.",
            )
            return _protocol_redirect(self, meeting)
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        meeting, protocol = self._load()
        context = super().get_context_data(**kwargs)
        can_view_np = self.session_permissions.sieht_noe_niederschrift(meeting)
        agenda = _tagesordnung(self, meeting, can_view_np=can_view_np)
        context.update(
            {
                "meeting": meeting,
                "protocol": protocol,
                "agenda_public": agenda["public"],
                "agenda_non_public": agenda["non_public"],
                "content_np": (protocol.get_content_decrypted() or "") if can_view_np else "",
                "can_view_np": can_view_np,
                "vote_choices": SessionAgendaItem._meta.get_field("vote_result").choices,
                # Textbausteine für die Protokollführung (Issue #85)
                "text_blocks": SessionTextBlock.objects.filter(
                    tenant=self.session_tenant,
                    is_active=True,
                    category__in=["protocol", "general"],
                ),
            }
        )
        return context

    def post(self, request, *args, **kwargs):
        meeting = _get_meeting(self, self.kwargs["meeting_id"])
        ergebnis = ausfuehren(request, niederschriften.BEARBEITEN, _niederschrift(request.POST, meeting.pk))
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return _protocol_redirect(self, meeting)
        for meldung in ergebnis.quittung.data.get("meldungen", ()):
            (messages.error if meldung["stufe"] == "fehler" else messages.warning)(request, meldung["text"])
        messages.success(request, "Protokoll wurde gespeichert.")
        if request.POST.get("continue") == "1":
            return redirect(
                "session:meeting_protocol_edit",
                tenant_slug=self.session_tenant.slug,
                meeting_id=meeting.id,
            )
        return _protocol_redirect(self, meeting)


def _niederschrift(data, meeting_id):
    """
    Formular der Niederschrift als Inhalt des Befehls.

    Allgemeiner Teil und Unterschriften immer; je TOP nur, wenn sein Protokolltext im Formular steht. Ergebnis und
    Summen nur, wenn die Person sie gegenüber dem Stand beim Laden geändert hat: Die Niederschrift wird oft parallel
    zur Sitzung geschrieben, ein inzwischen im Cockpit festgestelltes Ergebnis bleibt (Issue #140). Nichtöffentliche
    Texte stehen nur für Berechtigte im Formular.
    """
    inhalt = {
        "meeting": str(meeting_id),
        "content": data.get("content", ""),
        "chair_name": data.get("chair_name", "").strip()[:255],
        "recorder_name": data.get("recorder_name", "").strip()[:255],
    }
    if "content_np" in data:
        inhalt["content_np"] = data.get("content_np", "")
    items = []
    for key in data:
        item_id = uuid_param(key.removeprefix(NOTE_FIELD)) if key.startswith(NOTE_FIELD) else None
        if item_id is None:
            continue
        top = {"agenda_item": item_id, "protocol_note": data.get(key, "")}
        for name in ("resolution_text", "protocol_note_np"):
            if f"{name}_{item_id}" in data:
                top[name] = data.get(f"{name}_{item_id}", "")
        if voting_service.form_changed(data, f"vote_result_{item_id}"):
            top["vote_result"] = data.get(f"vote_result_{item_id}")
        for name in voting_service.COUNT_FIELDS:
            if voting_service.form_changed(data, f"{name}_{item_id}"):
                raw = str(data.get(f"{name}_{item_id}") or "").strip()
                if raw.isascii() and raw.isdigit():  # „²“ ist für isdigit() eine Ziffer, für int() nicht
                    top[name] = min(int(raw), 9999)
        items.append(top)
    if items:
        inhalt["items"] = items
    return inhalt


class ProtocolWorkflowView(SessionViewMixin, View):
    """
    Workflow-Aktionen: submit (Entwurf -> Prüfung), reject (Prüfung -> Entwurf),
    approve (Prüfung -> genehmigt, mit Genehmigungsvermerk/Folgesitzung),
    publish (genehmigt -> veröffentlicht; ohne Genehmigungsschritt aus der Prüfung),
    unpublish (veröffentlicht -> genehmigt, Rücknahme aus OParl und Bürgerportal).
    """

    http_method_names = ["post"]
    im_bereich = AM_OBJEKT

    # Aktion -> benötigte Berechtigung
    ACTION_PERMS = {
        "submit": "niederschrift.bearbeiten",
        "reject": "niederschrift.genehmigen",
        "approve": "niederschrift.genehmigen",
        "publish": "niederschrift.veroeffentlichen",
        "unpublish": "niederschrift.veroeffentlichen",
    }

    def check_view_permissions(self):
        action = self.kwargs.get("action")
        permission = self.ACTION_PERMS.get(action)
        if permission is None:
            raise PermissionDenied("Unbekannte Aktion")
        self.permission_required = permission
        self.check_permissions()

    def post(self, request, tenant_slug, meeting_id, action):
        meeting = _get_meeting(self, meeting_id)
        inhalt = {"meeting": str(meeting.pk)}
        if action == "reject":
            inhalt["comment"] = request.POST.get("comment", "").strip()
        elif action == "approve":
            if approval_item := uuid_param(request.POST.get("approval_item")):
                inhalt["approval_item"] = approval_item
            if approval_meeting := uuid_param(request.POST.get("approval_meeting")):
                inhalt["approval_meeting"] = approval_meeting
            inhalt["approval_note"] = request.POST.get("approval_note", "").strip()
        ergebnis = ausfuehren(request, niederschriften.SCHRITTE[action], inhalt)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return _protocol_redirect(self, meeting)
        daten = ergebnis.quittung.data
        vertreten = (
            # mandant: Kennung aus der Quittung des Befehls
            SessionUser.objects.select_related("user").filter(pk=daten["vertreten"]).first()
            if daten.get("vertreten")
            else None
        )
        meldung = protocol_service.step_message(
            action, vertreten=vertreten, oeffentliche_fassung=bool(daten.get("oeffentliche_fassung"))
        )
        messages.success(request, meldung)
        return _protocol_redirect(self, meeting)


class ProtocolCorrectionView(SessionViewMixin, TemplateView):
    """
    Berichtigung einer genehmigten Niederschrift (Issue #318): Formular je Gegenstand
    (``?top=<id>``, ``?teil=allgemein`` oder ``?teil=allgemein-noe``) und Antrag.
    """

    template_name = "session/neu/niederschrift_berichtigen.html"
    permission_required = "niederschrift.berichtigen"
    im_bereich = AM_OBJEKT

    TARGETS = {
        "allgemein": SessionProtocolCorrection.TARGET_GENERAL,
        "allgemein-noe": SessionProtocolCorrection.TARGET_GENERAL_NP,
    }

    def _load(self):
        meeting = _get_meeting(self, self.kwargs["meeting_id"])
        protocol = getattr(meeting, "protocol", None)
        if protocol is None or not protocol.is_locked:
            return meeting, protocol, None, None
        params = self.request.POST if self.request.method == "POST" else self.request.GET
        can_view_np = self.session_permissions.sieht_noe_niederschrift(meeting)
        item = None
        target = self.TARGETS.get(params.get("teil", ""), "")
        if params.get("top"):
            target = SessionProtocolCorrection.TARGET_ITEM
            qs = meeting.agenda_items.select_related("meeting", "parent")
            try:
                item = qs.filter(pk=params.get("top")).first()
            except (ValueError, ValidationError):
                item = None
            if item is not None and not item.is_public and not self.session_permissions.sieht_noe_top(item):
                item = None
            if item is None:
                return meeting, protocol, None, None
        if not target or (target == SessionProtocolCorrection.TARGET_GENERAL_NP and not can_view_np):
            return meeting, protocol, None, None
        return meeting, protocol, target, item

    def _form_url(self, meeting, top):
        query = {"top": top} if top else {"teil": self.request.POST.get("teil", "")}
        path = reverse(
            "session:meeting_protocol_correction",
            kwargs={"tenant_slug": self.session_tenant.slug, "meeting_id": meeting.id},
        )
        return f"{path}?{urlencode(query)}"

    def get(self, request, *args, **kwargs):
        meeting, protocol, target, _item = self._load()
        if target is None:
            messages.error(request, "Berichtigungen gibt es nur für genehmigte Niederschriften und ihre Teile.")
            return _protocol_redirect(self, meeting)
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        meeting, protocol, target, item = self._load()
        context = super().get_context_data(**kwargs)
        can_view_np = (
            self.session_permissions.sieht_noe_top(item)
            if item is not None
            else self.session_permissions.sieht_noe_niederschrift(meeting)
        )
        specs = protocol_correction_service.field_specs(target, item, can_view_np=can_view_np)
        source = item if item is not None else protocol
        values = protocol_correction_service.current_values(source, specs)
        voters = []
        if item is not None and item.voting_method in protocol_correction_service.INDIVIDUAL_METHODS:
            votes = protocol_correction_service.current_votes(item)
            # Wie die Prüfung beim Berichtigen: Störungen zum Zeitpunkt der Abstimmung (Issue #1045)
            moment = participation_service.vote_time(item)
            assessed = voting_service.eligibility(meeting, item, at=moment)
            for attendance in assessed.voting:
                attendance.current_vote = votes.get(str(attendance.person_id), "")
                voters.append(attendance)
            # Bei der Abstimmung gestört, vorher abgestimmt: Die Stimme gilt und lässt sich nur entfernen, nicht ändern
            kept = voting_service.kept_votes(item, assessed, {v.person_id: v for v in item.votes.all()})
            for attendance in assessed.unreachable:
                if attendance.person_id in kept:
                    attendance.current_vote = votes.get(str(attendance.person_id), "")
                    attendance.vote_kept = True
                    voters.append(attendance)
        public_scope = (
            protocol_correction_service.item_is_public(item)
            if item is not None
            else target == SessionProtocolCorrection.TARGET_GENERAL and meeting.is_public
        )
        context.update(
            {
                "meeting": meeting,
                "protocol": protocol,
                "target": target,
                "item": item,
                "fields": [{"spec": spec, "value": values[spec.name]} for spec in specs],
                "voters": voters,
                "vote_choices": SessionVote.VOTE_CHOICES,
                "result_choices": SessionAgendaItem._meta.get_field("vote_result").choices,
                "public_scope": public_scope,
                "four_eyes": four_eyes_service.required(self.session_tenant, four_eyes_service.PROCESS_CORRECTION),
                "teil": self.request.GET.get("teil", ""),
            }
        )
        if any(spec.encrypted for spec in specs) or not public_scope:
            audit.log_read(
                self.request,
                protocol,
                tenant=self.session_tenant,
                user=self.session_user,
                changes={"umfang": "Niederschrift, Berichtigung nichtöffentlicher Teile"},
            )
        return context

    def post(self, request, *args, **kwargs):
        meeting = _get_meeting(self, self.kwargs["meeting_id"])
        post = request.POST
        inhalt = {"meeting": str(meeting.pk), "reason": post.get("reason", "")}
        if post.get("top"):
            inhalt["target"] = SessionProtocolCorrection.TARGET_ITEM
            if item_id := uuid_param(post.get("top")):
                inhalt["agenda_item"] = item_id
        elif target := self.TARGETS.get(post.get("teil", "")):
            inhalt["target"] = target
        else:
            messages.error(request, niederschriften.KEIN_GEGENSTAND)
            return _protocol_redirect(self, meeting)
        werte = {
            feld: _berichtigungswert(feld, post.get(name))
            for feld, name in niederschriften.BERICHTIGUNGSFELDER.items()
            if name in post
        }
        if werte:
            inhalt["values"] = werte
        stimmen = [
            {"person": person, "vote": post.get(key, "")}
            for key in post
            if key.startswith(VOTE_FIELD) and (person := uuid_param(key.removeprefix(VOTE_FIELD)))
        ]
        if stimmen:
            inhalt["votes"] = stimmen
        ergebnis = ausfuehren(request, niederschriften.BERICHTIGEN, inhalt)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            if ergebnis.problem is not None and ergebnis.problem.kind == niederschriften.OHNE_GEGENSTAND:
                return _protocol_redirect(self, meeting)
            return redirect(self._form_url(meeting, post.get("top")))
        for warning in ergebnis.quittung.data.get("hinweise", ()):
            messages.warning(request, warning)
        if ergebnis.quittung.data.get("wirksam"):
            messages.success(request, "Die Berichtigung ist wirksam und in der Niederschrift vermerkt.")
        else:
            messages.success(
                request,
                "Die Berichtigung ist beantragt. Wirksam wird sie, sobald eine zweite Person sie bestätigt "
                "(Vier-Augen-Prinzip).",
            )
        return _protocol_redirect(self, meeting)


class ProtocolCorrectionDecisionView(SessionViewMixin, View):
    """Beantragte Berichtigung bestätigen oder ablehnen (Vier-Augen-Prinzip, Issue #318)."""

    permission_required = "niederschrift.berichtigen"
    im_bereich = AM_OBJEKT
    http_method_names = ["post"]

    #: Entscheidung aus der Adresse -> Befehl und Meldung
    DECISIONS = {
        "confirm": (niederschriften.BERICHTIGUNG_BESTAETIGEN, "Die Berichtigung ist bestätigt und wirksam."),
        "reject": (niederschriften.BERICHTIGUNG_ABLEHNEN, "Die Berichtigung wurde abgelehnt."),
    }

    def post(self, request, tenant_slug, meeting_id, correction_id, decision):
        meeting = _get_meeting(self, meeting_id)
        qs = SessionProtocolCorrection.objects.select_related("agenda_item__parent", "protocol__meeting")
        correction = get_object_or_404(qs, pk=correction_id, protocol__meeting=meeting)
        # Nichtöffentliche Berichtigungen nur, wer das Nichtöffentliche ihres Gegenstands sieht (zentrale Prüfung, #773)
        if not protocol_correction_service.visible_to(correction, correction.protocol, self.session_permissions):
            raise Http404
        if decision not in self.DECISIONS:
            raise PermissionDenied("Unbekannte Aktion")
        name, erfolg = self.DECISIONS[decision]
        inhalt = {"meeting": str(meeting.pk), "correction": str(correction.pk)}
        if decision == "reject":
            inhalt["note"] = request.POST.get("note", "")
        ergebnis = ausfuehren(request, name, inhalt)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
        else:
            messages.success(request, erfolg)
        return _protocol_redirect(self, meeting)


def _berichtigungswert(feld, raw):
    """Wert einer Berichtigung in der Form des Vertrags: Stimmenzahlen als Zahl, sonst Text wie eingegeben."""
    if feld in voting_service.COUNT_FIELDS:
        text = str(raw or "").strip()
        return int(text) if text.isascii() and text.isdigit() else text
    return str(raw if raw is not None else "")


class ProtocolPdfView(SessionViewMixin, TemplateView):
    """
    Niederschrift als PDF, mit ``?format=word`` als Word-Datei (Issue #1902).

    - Ö-Fassung (Standard): nur öffentliche Inhalte, für view_protocols
    - Interne NÖ-Fassung (?fassung=intern): zusätzlich view_non_public_meetings
    """

    permission_required = "view_protocols"
    im_bereich = AM_OBJEKT

    def get(self, request, *args, **kwargs):
        meeting = _get_meeting(self, self.kwargs["meeting_id"])
        protocol = getattr(meeting, "protocol", None)
        if protocol is None:
            messages.error(request, "Für diese Sitzung existiert noch kein Protokoll.")
            return _protocol_redirect(self, meeting)

        internal = request.GET.get("fassung") == "intern"
        if internal and not self.session_permissions.sieht_noe_niederschrift(meeting):
            raise PermissionDenied("Fehlende Berechtigung für die interne Fassung")

        word = will_word(request)
        erzeugen = protocol_service.build_protocol_docx if word else protocol_service.build_protocol_pdf
        daten = erzeugen(protocol, internal=internal, permissions=self.session_permissions)
        if internal:
            # Interne Fassung enthält den nichtöffentlichen Teil (Issue #221)
            audit.log_read(
                request,
                protocol,
                tenant=self.session_tenant,
                user=self.session_user,
                action="download",
                changes={"dokument": f"Niederschrift, interne Fassung ({'Word' if word else 'PDF'})"},
            )
        return dokument(daten, "niederschrift-intern" if internal else "niederschrift", word=word)
