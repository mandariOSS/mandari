# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abstimmung und Umlaufbeschlüsse als Befehle (Issue #1589, Befehlsschicht #1588).

Die Regeln stehen in ``services.voting_service`` und ``services.participation_service`` und bleiben dort; hier liegen
die Befehle, die sie aufrufen:

- **Abstimmung** (Recht „Niederschriften bearbeiten“): ``session.voting.record`` erfasst Art, Wahl, Ergebnis, Summen
  und Einzelstimmen eines TOP. Nur genannte Angaben ändern sich: Die Seite schickt nur, was die Person gegenüber dem
  Stand beim Laden geändert hat, sonst gilt der Stand, den etwa das Sitzungscockpit inzwischen gesetzt hat (Issue
  #140). Ist der Vorgang nach dem Landesprofil in dieser Sitzung unzulässig, bleibt nur die Vertagung (Issue #754).
- **Umlaufbeschlüsse** (Recht „Sitzungen bearbeiten“): ``session.circular_resolution.create``, ``.close`` und
  ``session.circular_vote.record`` (Rücklauf erfassen oder korrigieren).

Abstimmung und Vertagung melden ihre Ereignisse (``ris.voting.recorded``, ``ris.resolution.adopted``,
``ris.agendaitem.changed``) wie bisher über ``hub_events.track`` in derselben Transaktion. Fachliche Regelverstöße
kommen als 422 ``unzulaessig`` mit dem Satz, den die Oberfläche schon bisher zeigte. Nichtöffentliche TOPs und
Umläufe gibt es nur mit dem Recht, nichtöffentliche Sitzungen zu sehen; sonst 404.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any, Final

from django.utils import timezone

from hub.commands import CommandError, HandlerResult

from .. import hub_events
from ..ablage import uebergabe
from ..models import (
    SessionAgendaItem,
    SessionCircularResolution,
    SessionCircularVote,
    SessionOrganization,
    SessionPaper,
    SessionVote,
)
from ..services import cockpit_service, participation_service, protocol_lock, voting_service
from ..visibility import circular_q
from . import Kontext, befehl

ABSTIMMEN: Final = "session.voting.record"
UMLAUF_STARTEN: Final = "session.circular_resolution.create"
RUECKLAUF: Final = "session.circular_vote.record"
UMLAUF_ABSCHLIESSEN: Final = "session.circular_resolution.close"
NIEDERSCHRIFT: Final = "edit_protocols"
SITZUNGEN: Final = "edit_meetings"

TOP_UNBEKANNT: Final = "Der Tagesordnungspunkt ist nicht bekannt."
UMLAUF_UNBEKANNT: Final = "Der Umlaufbeschluss ist nicht bekannt."
UMLAUF_ANGABEN: Final = "Bitte Gremium, Betreff, Beschlussvorschlag und Rückmeldefrist angeben."
VORLAGE_UNBEKANNT: Final = "Die gewählte Vorlage wurde nicht gefunden."
VORLAGE_NICHTOEFFENTLICH: Final = "Ein Umlauf zu einer nichtöffentlichen Vorlage muss selbst nichtöffentlich sein."
VORLAGE_VERTRAULICH: Final = (
    "Zu einer vertraulichen Vorlage gibt es kein Umlaufverfahren: Dessen Beschlusstext sehen alle mit Recht auf "
    "nichtöffentliche Sitzungen."
)
RUECKLAUF_ANGABEN: Final = "Bitte Person und Stimme angeben."
ABGESCHLOSSEN: Final = "Der Umlauf ist bereits abgeschlossen."
GESPERRT: Final = "niederschrift-genehmigt"

#: Ausgang einer Abstimmung in der Quittung
ERFASST: Final = "erfasst"
VERTAGT: Final = "vertagt"
SCHON_VERTAGT: Final = "schon_vertagt"


# =============================================================================
# Abstimmung
# =============================================================================


@befehl(ABSTIMMEN, recht=NIEDERSCHRIFT, im_bereich=True)
def abstimmen(kontext: Kontext) -> HandlerResult:
    """
    Abstimmung zu einem TOP erfassen; alles oder nichts.

    Unter der Sperre der Sitzung wie jede Aktion des Sitzungscockpits (Issue #140): Erfassung und Cockpit schreiben
    nacheinander, der TOP wird erst unter der Sperre geladen.
    """
    kennung = kontext.inhalt["agenda_item"]
    top = _top(kontext, kennung)
    with hub_events.track(kontext.tenant) as tracked:
        cockpit_service.lock_meeting(top.meeting_id)
        tracked.agenda(top.meeting)
        return _erfassen(kontext, _top(kontext, kennung))


def _top(kontext: Kontext, kennung: Any) -> SessionAgendaItem:
    """TOP des Mandanten, den die Person sehen darf, mit Sitzung und Niederschrift (ihr Status sperrt, Issue #318)."""
    sichtbar = SessionAgendaItem.objects.visible_to(kontext.rechte).select_related(
        "meeting__organization", "meeting__tenant", "meeting__protocol"
    )
    top: SessionAgendaItem = kontext.hole(sichtbar, kennung, meldung=TOP_UNBEKANNT, meeting__tenant=kontext.tenant)
    return top


def _erfassen(kontext: Kontext, item: SessionAgendaItem) -> HandlerResult:
    inhalt = kontext.inhalt
    # Gespeichertes Ergebnis vor dem Inhalt: Vertagen nur ohne festgestelltes Ergebnis (wie im Cockpit)
    stored_result = item.vote_result
    item.voting_method = inhalt.get("voting_method", item.voting_method)
    # Wahl (Issue #139): Das Landesprofil kann Zugeschaltete ausschließen
    item.is_election = bool(inhalt.get("is_election", item.is_election))
    item.vote_result = inhalt.get("vote_result", item.vote_result)

    assessed = voting_service.eligibility(item.meeting, item, at=participation_service.vote_time(item))
    sperre = assessed.remote_rule
    if sperre is not None and sperre.barred:
        # In dieser Sitzung unzulässig (Issue #754): weder Summen noch Stimmen, nur die Vertagung
        if item.vote_result != "deferred":
            raise CommandError.rule(sperre.message, "vote_result")
        if stored_result == "deferred":
            return kontext.quittung(item, ausgang=SCHON_VERTAGT, ergebnis=stored_result)
        if stored_result != "pending":
            label = dict(SessionAgendaItem._meta.get_field("vote_result").choices or []).get(
                stored_result, stored_result
            )
            raise CommandError.rule(
                f"Für TOP {item.number} ist bereits ein Ergebnis festgestellt ({label}) – vertagen lässt sich "
                "nur ein TOP ohne Ergebnis.",
                "vote_result",
            )
        return _vertagen(kontext, item)

    gewuenscht = {_kennung(stimme["person"]): stimme["vote"] for stimme in inhalt.get("votes", ())}
    votes_by_person: dict[Any, str] = {}
    if gewuenscht:
        for attendance in item.meeting.attendances.select_related("person"):
            if str(attendance.person_id) in gewuenscht:
                votes_by_person[attendance.person] = gewuenscht[str(attendance.person_id)]
    # Gültige Stimmen gestörter Personen nur ausdrücklich entfernen, unverändert nicht neu schreiben (Issue #1045)
    remove = {_kennung(kennung) for kennung in inhalt.get("remove_votes", ())}
    voting_service.guard_kept_votes(item, assessed, votes_by_person, remove=remove)
    if item.voting_method == "secret":
        # Geheime Abstimmung: kein Stimmverhalten je Person, auch wenn der Inhalt die gespeicherten Stimmen nicht nennt
        # (die Seite schickt sie immer mit, eine Anwendung nicht unbedingt); Vermerke wie „befangen“ bleiben
        for gespeichert in item.votes.select_related("person"):
            if gespeichert.vote in SessionVote.COUNTED_VOTES:
                votes_by_person.setdefault(gespeichert.person, "")
    hinweise: list[str] = []
    if item.voting_method not in voting_service.INDIVIDUAL_METHODS:
        # Geheim und „Nur Summen“: Summen von Hand, keine Einzelstimmen, höchstens so viele wie stimmberechtigt
        # anwesend, abzüglich der Befangenen nach dieser Erfassung. Ohne Angabe bleibt der gespeicherte Wert.
        counts = {field: int(inhalt.get(field, getattr(item, field))) for field in voting_service.COUNT_FIELDS}
        final = {v.person_id: v.vote for v in item.votes.all()}
        final.update({person.pk: value for person, value in votes_by_person.items()})
        excluded = sum(1 for pk, value in final.items() if value == "excluded" and pk in assessed.voting_person_ids)
        check = voting_service.check_counts(
            item,
            counts["votes_yes"],
            counts["votes_no"],
            counts["votes_abstain"],
            assessed=assessed,
            excluded=excluded,
        )
        if check.hard:
            raise CommandError.rule(check.message, "votes_yes")
        if check.exceeded:
            hinweise.append(check.message)
        for field, value in counts.items():
            setattr(item, field, value)

    # Sperre und Stimmrecht (Issue #318): alles oder nichts. Nur die Felder der Erfassung speichern, Zeiten und
    # Abstimmungszeitpunkte gehören dem Cockpit (Issue #140)
    try:
        item.save(update_fields=voting_service.CAPTURE_FIELDS)
        tally = voting_service.capture_votes(item, votes_by_person, recorded_by=kontext.session_user, assessed=assessed)
    except voting_service.VotingRightsError as exc:
        raise CommandError.rule(exc.user_message, "votes") from None
    except protocol_lock.ProtocolLockedError as exc:
        raise CommandError.of(409, GESPERRT, exc.user_message) from None
    # Ergebnisregel des Landesprofils (Issue #757) nach den Summen, auch aus Einzelstimmen
    problem = voting_service.result_rule_problem(item)
    if problem:
        raise CommandError.rule(problem, "vote_result")

    # Eintrag „Stimmabgabe erfasst“ mit den einzelnen Stimmänderungen (Issue #221)
    kontext.protokoll(
        "vote",
        item,
        abstimmung=item.get_voting_method_display(),
        wahl=item.is_election,
        ergebnis=item.get_vote_result_display(),
        ja=item.votes_yes,
        nein=item.votes_no,
        enthaltung=item.votes_abstain,
        befangen=[p.display_name for p in tally["excluded"]],
        stimmen=tally["changed"],
    )
    if item.vote_result != stored_result:
        # Ablage (Issue #154): Beschlussauszug und Anlagen der Vorlage gehen an das DMS, wenn so eingestellt
        uebergabe.beschlossen(item, von=kontext.session_user)
    # Offene Cockpit-Ansichten holen den neuen Stand nach dem Commit ab (Signal des TOP, Issue #140)
    return kontext.quittung(
        item,
        ausgang=ERFASST,
        ergebnis=item.vote_result,
        ja=item.votes_yes,
        nein=item.votes_no,
        enthaltung=item.votes_abstain,
        hinweise=hinweise,
    )


def _kennung(wert: Any) -> str:
    """Kennung in der Schreibweise der Datenbank (der Vertrag lässt auch Großbuchstaben zu)."""
    return str(uuid.UUID(str(wert)))


def _vertagen(kontext: Kontext, item: SessionAgendaItem) -> HandlerResult:
    """TOP vertagen statt abstimmen (Issue #754): Art, Wahl und Ergebnis speichern, keine Summen oder Stimmen."""
    try:
        item.save(update_fields=["voting_method", "is_election", "vote_result", "updated_at"])
    except protocol_lock.ProtocolLockedError as exc:
        raise CommandError.of(409, GESPERRT, exc.user_message) from None
    kontext.protokoll(
        "vote",
        item,
        abstimmung=item.get_voting_method_display(),
        wahl=item.is_election,
        ergebnis=item.get_vote_result_display(),
    )
    return kontext.quittung(item, ausgang=VERTAGT, ergebnis=item.vote_result)


# =============================================================================
# Umlaufbeschlüsse
# =============================================================================


def _umlaeufe(kontext: Kontext) -> Any:
    """Umläufe des Mandanten; nichtöffentliche nur mit dem NÖ-Sichtrecht für Sitzungen."""
    return SessionCircularResolution.objects.filter(circular_q(kontext.rechte), tenant=kontext.tenant)


def _umlauf(kontext: Kontext) -> SessionCircularResolution:
    umlauf: SessionCircularResolution = kontext.hole(
        _umlaeufe(kontext).select_related("organization"),
        kontext.inhalt["circular"],
        meldung=UMLAUF_UNBEKANNT,
        sperren=True,
    )
    return umlauf


@befehl(UMLAUF_STARTEN, recht="umlauf.anlegen", im_bereich=True)
def umlauf_starten(kontext: Kontext) -> HandlerResult:
    """Umlaufbeschluss anlegen und mit Umlauf-Nummer starten."""
    inhalt = kontext.inhalt
    gremium = (
        SessionOrganization.objects.filter(tenant=kontext.tenant, is_active=True, pk=inhalt["organization"])
        .exclude(organization_type="department")
        .first()
        if inhalt.get("organization")
        else None
    )
    title = str(inhalt.get("title", "")).strip()
    resolution_text = str(inhalt.get("resolution_text", "")).strip()
    deadline = date.fromisoformat(inhalt["deadline"]) if inhalt.get("deadline") else None
    if gremium is None or not title or not resolution_text or deadline is None:
        raise CommandError.rule(UMLAUF_ANGABEN)

    paper = None
    if inhalt.get("paper"):
        paper = (
            SessionPaper.objects.filter(tenant=kontext.tenant, pk=inhalt["paper"]).visible_to(kontext.rechte).first()
        )
        if paper is None:
            raise CommandError.rule(VORLAGE_UNBEKANNT, "paper")
    is_public = bool(inhalt.get("is_public", False))
    # Die Nummer der Vorlage stünde sonst für alle mit Sitzungsrecht am öffentlichen Umlauf
    if is_public and paper is not None and not paper.is_public:
        raise CommandError.rule(VORLAGE_NICHTOEFFENTLICH, "is_public")
    # Den Beschlusstext des Umlaufs sehen alle mit Recht auf nichtöffentliche Sitzungen (Issue #774)
    if paper is not None and paper.is_confidential:
        raise CommandError.rule(VORLAGE_VERTRAULICH, "paper")

    umlauf = SessionCircularResolution.objects.create(
        tenant=kontext.tenant,
        organization=gremium,
        title=title,
        resolution_text=resolution_text,
        paper=paper,
        deadline=deadline,
        is_public=is_public,
        created_by=kontext.session_user,
    )
    voting_service.assign_circular_number(umlauf)
    kontext.protokoll("create", umlauf, umlauf=umlauf.reference, gremium=gremium.name, frist=deadline.isoformat())
    return kontext.quittung(umlauf, umlauf_nummer=umlauf.reference)


@befehl(RUECKLAUF, recht="umlauf.stimmen_erfassen", im_bereich=True)
def ruecklauf_erfassen(kontext: Kontext) -> HandlerResult:
    """Rücklauf eines stimmberechtigten Mitglieds erfassen oder korrigieren; nur bei einem offenen Umlauf."""
    inhalt = kontext.inhalt
    umlauf = _umlauf(kontext)
    if umlauf.status != "open":
        raise CommandError.of(409, "umlauf-abgeschlossen", ABGESCHLOSSEN)
    besetzung = (
        voting_service.voting_members(umlauf).filter(person_id=inhalt["person"]).first()
        if inhalt.get("person")
        else None
    )
    stimme = inhalt.get("vote")
    if besetzung is None or not stimme:
        raise CommandError.rule(RUECKLAUF_ANGABEN, "person" if besetzung is None else "vote")
    eingang = date.fromisoformat(inhalt["received_at"]) if inhalt.get("received_at") else timezone.localdate()

    vorher = (
        SessionCircularVote.objects.filter(circular=umlauf, person=besetzung.person)
        .values_list("vote", flat=True)
        .first()
    )
    ruecklauf, _ = SessionCircularVote.objects.update_or_create(
        circular=umlauf,
        person=besetzung.person,
        defaults={"vote": stimme, "received_at": eingang, "recorded_by": kontext.session_user},
    )
    labels = dict(SessionCircularVote.VOTE_CHOICES)
    # Eintrag „Stimmabgabe erfasst“ je Rücklauf, mit vorheriger Stimme (Issue #221)
    kontext.protokoll(
        "vote",
        umlauf,
        umlauf=umlauf.reference,
        ruecklauf=besetzung.person.display_name,
        stimme=labels[stimme],
        vorher=labels.get(vorher, vorher) if vorher else None,
    )
    return kontext.quittung(ruecklauf, umlauf=str(umlauf.pk), person=str(besetzung.person_id))


@befehl(UMLAUF_ABSCHLIESSEN, recht="umlauf.feststellen", im_bereich=True)
def umlauf_abschliessen(kontext: Kontext) -> HandlerResult:
    """Ergebnis eines offenen Umlaufs feststellen oder den Umlauf abbrechen."""
    umlauf = _umlauf(kontext)
    if umlauf.status != "open":
        raise CommandError.of(409, "umlauf-abgeschlossen", ABGESCHLOSSEN)
    tally = voting_service.circular_tally(umlauf)
    umlauf.status = kontext.inhalt["result"]
    umlauf.result_note = str(kontext.inhalt.get("result_note", "")).strip()
    umlauf.decided_at = timezone.now()
    umlauf.save()
    kontext.protokoll(
        "vote_result",
        umlauf,
        umlauf=umlauf.reference,
        ergebnis=umlauf.get_status_display(),
        ja=tally["yes"],
        nein=tally["no"],
        enthaltung=tally["abstain"],
        ruecklaeufe=f"{tally['responded']}/{tally['total_members']}",
    )
    return kontext.quittung(
        umlauf, ergebnis=umlauf.status, ja=tally["yes"], nein=tally["no"], enthaltung=tally["abstain"]
    )
