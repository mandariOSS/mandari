# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Digitale Abstimmung und Umlaufbeschlüsse (Issue #41).

- Einzelstimmen-Erfassung je TOP für die Protokollführung
  (offen/namentlich/geheim, Befangenheit nach Gemeindeordnung); Stimmen nur von
  stimmberechtigten Anwesenden, Beratende und Gäste ausgewiesen (Issue #318)
- nach Genehmigung der Niederschrift schreibgeschützt (Issue #318)
- Sperre in der Sitzung (Issue #754): Ist eine geheime Wahl oder Abstimmung bzw. die Beratung einer
  geheimhaltungspflichtigen Angelegenheit nach dem Landesprofil unzulässig, sobald jemand zugeschaltet
  teilnimmt, nennt die Erfassung Grund und Norm und bietet nur die Vertagung an
- Umlaufbeschlüsse: Anlage, Rücklauf-Erfassung, Ergebnisfeststellung

Geschrieben wird nur über Befehle (``apps/session/befehle/abstimmungen.py``, Issue #1589): Die Views lesen das
Formular und rufen den Befehl auf, den auch die Schnittstelle anbietet. Rechte, Sperren, Prüfung, Prüfprotokoll und
Ereignisse liegen beim Befehl.
"""

import contextlib

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from apps.common.formatting import parse_iso_date
from apps.common.params import uuid_param

from ..befehle import abstimmungen, ausfuehren
from ..models import (
    SessionAgendaItem,
    SessionCircularResolution,
    SessionCircularVote,
    SessionOrganization,
    SessionPaper,
    SessionPerson,
    SessionVote,
)
from ..permissions import SessionViewMixin
from ..rahmen import neues_design
from ..services import attendance_service, participation_service, voting_service
from ..visibility import meeting_q, paper_visible
from .nexturl import safe_next_url

#: Formularfelder der Einzelstimmen (``vote_<Person>``) und der ausdrücklich entfernten Stimmen
VOTE_FIELD = "vote_"
REMOVE_FIELD = "remove_vote_"


def _circulars(view):
    """
    Umlaufbeschlüsse des Mandanten; nichtöffentliche nur mit dem NÖ-Sichtrecht für Sitzungen –
    für Liste, Detail, Rücklauf und Abschluss gleichermaßen.
    """
    return SessionCircularResolution.objects.filter(meeting_q(view.session_permissions), tenant=view.session_tenant)


def _papers_for_circulars(view):
    """Auswahl „Vorlage“ eines Umlaufs: freigegebene Vorlagen, nichtöffentliche nur mit NÖ-Recht."""
    return SessionPaper.objects.filter(tenant=view.session_tenant, status="approved").visible_to(
        view.session_permissions
    )


def _get_item(view, item_id):
    # Niederschrift mitladen: ihr Status entscheidet über die Sperre (Issue #318)
    qs = SessionAgendaItem.objects.filter(meeting__tenant=view.session_tenant).select_related(
        "meeting__organization", "meeting__tenant", "meeting__protocol"
    )
    if not view.has_permission("view_non_public_meetings"):
        qs = qs.filter(is_public=True, meeting__is_public=True)
    return get_object_or_404(qs, pk=item_id)


class VotingCaptureView(SessionViewMixin, TemplateView):
    """
    Abstimmung zu einem TOP erfassen: Abstimmungsart + Einzelstimmen aus
    der Anwesenheitsliste (Schnellerfassung für die Protokollführung).
    """

    template_name = "session/voting/capture.html"
    permission_required = "edit_protocols"

    def get_template_names(self):
        # Neues Erscheinungsbild je Mandant (Issue #944); die bisherige Seite bleibt unverändert
        return ["session/neu/abstimmung.html"] if neues_design(self.session_tenant) else [self.template_name]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        item = _get_item(self, self.kwargs["item_id"])
        # Stimmrecht (Issue #318): Stimmberechtigte Anwesende stimmen ab, Beratende und Gäste werden
        # nur ausgewiesen; eine frühere Stimme ohne Stimmrecht entfernt das nächste Speichern.
        # Teilnahmeart (Issue #139): gestörte Zugeschaltete und vom Landesprofil Ausgeschlossene stimmen nicht ab –
        # bei einer abgeschlossenen Abstimmung gestört zu ihrem Zeitpunkt, sonst andauernd (Issue #1045)
        moment = participation_service.vote_time(item)
        assessed = voting_service.eligibility(item.meeting, item, at=moment)
        loaded = list(item.votes.select_related("person"))
        votes = {v.person_id: v.vote for v in loaded}
        protocol = getattr(item.meeting, "protocol", None)
        not_voting = assessed.unreachable + assessed.remote_excluded
        for attendance in assessed.voting + assessed.advisory + assessed.others + not_voting:
            attendance.current_vote = votes.get(attendance.person_id, "")
        # Bei der Abstimmung gestört, aber vor Beginn der Störung im Abstimmungsfenster abgestimmt: Die Stimme gilt.
        # Sie steht mit Hinweis da und lässt sich nur ausdrücklich entfernen; neue und geänderte Stimmen dieser
        # Personen lehnt capture_votes weiter ab (Issue #1045)
        by_person = {v.person_id: v for v in loaded}
        kept = voting_service.kept_votes(item, assessed, by_person)
        # Stimmen, die nach der gemeinsamen Regel mit dem Cockpit nicht zählen: Das Speichern entfernt sie
        # (versteckte Leerfelder), das Schließen im Cockpit hat sie bereits entfernt (Issue #1059)
        uncounted = {v.person_id for v in voting_service.uncounted_votes(item, assessed, by_person)}
        labels = dict(SessionVote.VOTE_CHOICES)
        for attendance in assessed.unreachable:
            attendance.vote_kept = attendance.person_id in kept
            attendance.current_vote_label = labels.get(attendance.current_vote, "")
        # Hinweise für die Auswahl im Formular: geheime Abstimmung bzw. (offene) Wahl
        secret_rule = participation_service.remote_vote_rule(
            item.meeting, item, voting_method="secret", attendances=assessed.attendances
        )
        election_rule = participation_service.remote_vote_rule(
            item.meeting, item, voting_method="open", is_election=True, attendances=assessed.attendances
        )
        # Gesperrt nach dem gespeicherten Stand (Issue #754): Grund, Norm und Vertagung statt Erfassung
        barred = assessed.remote_rule if assessed.remote_rule is not None and assessed.remote_rule.barred else None
        context.update(
            {
                "item": item,
                "meeting": item.meeting,
                "attendances": assessed.voting,
                "advisory": assessed.advisory,
                "standby": assessed.standby,
                "unreachable": assessed.unreachable,
                "remote_excluded": assessed.remote_excluded,
                "remote_rule": assessed.remote_rule,
                "barred_rule": barred,
                "secret_hint": secret_rule.message if secret_rule and not barred else "",
                "election_hint": election_rule.message if election_rule and not barred else "",
                # Beschlussfähigkeit zum selben Zeitpunkt wie die Stimmliste (Issue #1045)
                "item_quorum": attendance_service.quorum_status(
                    item.meeting, item, attendances=assessed.attendances, substitutes=assessed.substitutes, at=moment
                ),
                "stray_votes": [
                    a for a in assessed.advisory + assessed.others + not_voting if a.person_id in uncounted
                ],
                # Getrennt erklärt: Gestörte ohne behaltene Stimme und alle übrigen (ohne Stimmrecht, abwesend, …)
                "stray_disrupted": [a for a in assessed.unreachable if a.person_id in uncounted],
                "stray_other": [
                    a
                    for a in assessed.advisory + assessed.others + assessed.remote_excluded
                    if a.person_id in uncounted
                ],
                # Beurteilt zum Zeitpunkt der Abstimmung statt live: „bei der Abstimmung gestört“ statt „dauert an“
                "assessed_at_vote": moment is not None,
                "attendance_complete": assessed.complete,
                "locked": protocol is not None and protocol.is_locked,
                "method_choices": SessionAgendaItem.VOTING_METHOD_CHOICES,
                "vote_choices": SessionVote.VOTE_CHOICES,
                "result_choices": SessionAgendaItem._meta.get_field("vote_result").choices,
                "tally": voting_service.tally(item, loaded),
            }
        )
        return context

    def post(self, request, tenant_slug, item_id):
        # Sichtbarkeit (404) und Nummer für die Meldungen; erfasst wird im Befehl unter der Sperre der Sitzung
        item = _get_item(self, item_id)
        back = redirect("session:voting_capture", tenant_slug=self.session_tenant.slug, item_id=item.id)
        ergebnis = ausfuehren(request, abstimmungen.ABSTIMMEN, _abstimmung(request.POST, item.pk))
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return back
        daten = ergebnis.quittung.data
        if daten.get("ausgang") == abstimmungen.SCHON_VERTAGT:
            messages.info(request, f"TOP {item.number} ist bereits vertagt.")
            return back
        if daten.get("ausgang") == abstimmungen.VERTAGT:
            messages.success(request, f"TOP {item.number} wurde vertagt. Bitte in einer Präsenzsitzung behandeln.")
        else:
            for hinweis in daten.get("hinweise", ()):
                messages.warning(request, hinweis)
            messages.success(
                request,
                f"Abstimmung zu TOP {item.number} erfasst "
                f"(Ja {daten['ja']} / Nein {daten['nein']} / Enthaltung {daten['enthaltung']}).",
            )
        next_url = safe_next_url(request, self.session_tenant.slug)
        return redirect(next_url) if next_url else back


def _abstimmung(data, item_id):
    """
    Formular der Abstimmungserfassung als Inhalt des Befehls.

    Art, Wahl, Ergebnis und Summen nur, wenn die Person sie gegenüber dem Stand beim Laden geändert hat; sonst gilt
    der gespeicherte Stand, etwa ein inzwischen im Sitzungscockpit festgestelltes Ergebnis (Issue #140). „Vertagen“
    aus dem Hinweis zur Sperre setzt das Ergebnis „Vertagt“ (Issue #754).
    """
    inhalt = {"agenda_item": str(item_id)}
    for name in ("voting_method", "vote_result"):
        if _geaendert(data, name):
            inhalt[name] = data.get(name)
    if data.get("vertagen"):
        inhalt["vote_result"] = "deferred"
    geladen = f"{voting_service.LOADED_PREFIX}is_election"
    if geladen not in data or bool(data.get("is_election")) != bool(data.get(geladen)):
        inhalt["is_election"] = bool(data.get("is_election"))
    for name in voting_service.COUNT_FIELDS:
        if _geaendert(data, name):
            with contextlib.suppress(TypeError, ValueError):
                inhalt[name] = max(0, min(9999, int(data.get(name))))
    stimmen = []
    for key in data:
        person = uuid_param(key.removeprefix(VOTE_FIELD)) if key.startswith(VOTE_FIELD) else None
        if person is not None:
            stimmen.append({"person": person, "vote": data.get(key, "")})
    if stimmen:
        inhalt["votes"] = stimmen
    entfernen = [uuid_param(key.removeprefix(REMOVE_FIELD)) for key in data if key.startswith(REMOVE_FIELD)]
    if any(entfernen):
        inhalt["remove_votes"] = sorted({person for person in entfernen if person})
    return inhalt


def _geaendert(data, name):
    """Feld im Formular und gegenüber dem Stand beim Laden geändert (wie ``voting_service.form_value``)."""
    geladen = f"{voting_service.LOADED_PREFIX}{name}"
    return name in data and not (geladen in data and data.get(name) == data.get(geladen))


class CircularListView(SessionViewMixin, TemplateView):
    """Liste der Umlaufbeschlüsse."""

    template_name = "session/voting/circular_list.html"
    permission_required = "view_meetings"

    def get_template_names(self):
        # Neues Erscheinungsbild je Mandant (Issue #944); die bisherige Seite bleibt unverändert
        return ["session/neu/umlaufbeschluesse.html"] if neues_design(self.session_tenant) else [self.template_name]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        qs = _circulars(self).select_related("organization")
        context.update(
            {
                "circulars": qs[:200],
                "can_manage": self.has_permission("edit_meetings"),
                "organizations": SessionOrganization.objects.filter(tenant=self.session_tenant, is_active=True)
                .exclude(organization_type="department")
                .order_by("name"),
                "papers": _papers_for_circulars(self).order_by("-created_at")[:100],
                "today": timezone.localdate(),
            }
        )
        return context


class CircularCreateView(SessionViewMixin, View):
    """Umlaufbeschluss anlegen (startet den Umlauf)."""

    permission_required = "edit_meetings"
    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        post = request.POST
        inhalt = {
            "title": post.get("title", "").strip()[:500],
            "resolution_text": post.get("resolution_text", "").strip(),
            # Ein nicht angehaktes Häkchen wird nicht übertragen: fehlt das Feld, ist der Umlauf nichtöffentlich
            "is_public": post.get("is_public") == "1",
        }
        if organization := uuid_param(post.get("organization")):
            inhalt["organization"] = organization
        if deadline := parse_iso_date(post.get("deadline", "")):
            inhalt["deadline"] = deadline.isoformat()
        if paper_raw := post.get("paper", "").strip():
            paper = uuid_param(paper_raw)
            if paper is None:
                messages.error(request, abstimmungen.VORLAGE_UNBEKANNT)
                return redirect("session:circulars", tenant_slug=tenant_slug)
            inhalt["paper"] = paper
        ergebnis = ausfuehren(request, abstimmungen.UMLAUF_STARTEN, inhalt)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return redirect("session:circulars", tenant_slug=tenant_slug)
        messages.success(request, f"Umlaufbeschluss {ergebnis.quittung.data['umlauf_nummer']} wurde gestartet.")
        return redirect("session:circular_detail", tenant_slug=tenant_slug, circular_id=ergebnis.quittung.reference)


class CircularDetailView(SessionViewMixin, TemplateView):
    """Umlaufbeschluss: Rückläufe erfassen, Ergebnis feststellen."""

    template_name = "session/voting/circular_detail.html"
    permission_required = "view_meetings"

    def get_template_names(self):
        # Neues Erscheinungsbild je Mandant (Issue #944); die bisherige Seite bleibt unverändert
        return ["session/neu/umlaufbeschluss.html"] if neues_design(self.session_tenant) else [self.template_name]

    def _get_circular(self):
        qs = _circulars(self).select_related("organization", "paper", "created_by__user")
        return get_object_or_404(qs, pk=self.kwargs["circular_id"])

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        circular = self._get_circular()
        tally = voting_service.circular_tally(circular)
        votes = {v.person_id: v for v in circular.votes.select_related("person")}
        members = list(voting_service.voting_members(circular))
        for membership in members:
            membership.vote = votes.get(membership.person_id)
        context.update(
            {
                "circular": circular,
                # Bezugsvorlage nur, wenn die Person sie sehen darf
                "paper_visible": circular.paper is not None and paper_visible(self.session_permissions, circular.paper),
                "tally": tally,
                "members": members,
                "can_manage": self.has_permission("edit_meetings"),
                "vote_choices": SessionCircularVote.VOTE_CHOICES,
                "today": timezone.localdate(),
            }
        )
        return context


class CircularVoteView(SessionViewMixin, View):
    """Rücklauf eines Mitglieds erfassen bzw. korrigieren."""

    permission_required = "edit_meetings"
    http_method_names = ["post"]

    def post(self, request, tenant_slug, circular_id):
        circular = get_object_or_404(_circulars(self), pk=circular_id)
        inhalt = {"circular": str(circular.pk)}
        if person := uuid_param(request.POST.get("person")):
            inhalt["person"] = person
        if vote := request.POST.get("vote", ""):
            inhalt["vote"] = vote
        if received_at := parse_iso_date(request.POST.get("received_at", "")):
            inhalt["received_at"] = received_at.isoformat()
        ergebnis = ausfuehren(request, abstimmungen.RUECKLAUF, inhalt)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
        else:
            person = SessionPerson.objects.get(pk=ergebnis.quittung.data["person"])
            messages.success(request, f"Rücklauf von {person.display_name} erfasst.")
        return redirect("session:circular_detail", tenant_slug=tenant_slug, circular_id=circular.id)


class CircularCloseView(SessionViewMixin, View):
    """Umlauf abschließen: Ergebnis feststellen oder abbrechen."""

    permission_required = "edit_meetings"
    http_method_names = ["post"]

    def post(self, request, tenant_slug, circular_id):
        circular = get_object_or_404(_circulars(self), pk=circular_id)
        inhalt = {
            "circular": str(circular.pk),
            "result": request.POST.get("result", ""),
            "result_note": request.POST.get("result_note", "").strip(),
        }
        ergebnis = ausfuehren(request, abstimmungen.UMLAUF_ABSCHLIESSEN, inhalt)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
        else:
            daten = ergebnis.quittung.data
            status = dict(SessionCircularResolution.STATUS_CHOICES).get(daten["ergebnis"], daten["ergebnis"])
            messages.success(
                request,
                f"Umlaufbeschluss {circular.reference}: {status} "
                f"(Ja {daten['ja']} / Nein {daten['nein']} / Enthaltung {daten['enthaltung']}).",
            )
        return redirect("session:circular_detail", tenant_slug=tenant_slug, circular_id=circular.id)
