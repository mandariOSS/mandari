# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Tagesordnung als Befehle (Issue #1589, Befehlsschicht #1588), Recht „Sitzungen bearbeiten“:

- ``session.meeting.apply_agenda_template``: Tagesordnungsvorlage des Landesprofils übernehmen (Issue #757).
- ``session.agendaitem.create``, ``.update``, ``.withdraw``, ``.restore``, ``.delete``, ``.move`` und ``.reorder``:
  Tagesordnungspunkte anlegen, ändern, absetzen (dokumentiert statt gelöscht), Absetzung aufheben, löschen und
  umsortieren, mit Ö/NÖ-getrennter Neu-Nummerierung (``agenda_service``).

Dazu die Schnellerfassung der Anwesenheitsliste ``session.attendance.update`` (Recht „Anwesenheit verwalten“): Status,
Teilnahmeart, Ankunft, Abgang und Notiz. Eine Zu- oder Absage durch den Sitzungsdienst hält Zeitpunkt und Herkunft fest
und behandelt Grund und Vertretung wie die Rückmeldung zur Ladung (``invitation_response_service``).

Nichtöffentliche Sitzungen und Punkte gibt es nur mit dem NÖ-Recht (sonst 404). Nach der Genehmigung der Niederschrift
sind Tagesordnung und Anwesenheit gesperrt (``protocol_lock``, 409); nur die Rücknahme eines Punkts auf nichtöffentlich
bleibt möglich. Regeln der Öffentlichkeit und der Freigabe einer Vorlage (Issue #721) kommen als 422 ``unzulaessig``
mit dem Satz am Feld. Ereignisse für die Drehscheibe entstehen über ``hub_events.track`` in der Transaktion des
Befehls (Issue #533); das Prüfprotokoll schreiben die Signale von Tagesordnungspunkt und Anwesenheit.
"""

from __future__ import annotations

from datetime import time
from typing import Any, Final

from django.utils import timezone

from hub.commands import CommandError, HandlerResult

from .. import hub_events
from ..models import SessionAgendaItem, SessionAttendance, SessionMeeting, SessionPaper
from ..services import (
    agenda_service,
    agenda_template_service,
    participation_service,
    protocol_lock,
    vertraulichkeit,
)
from ..visibility import meeting_q
from . import Kontext, befehl

VORLAGE_UEBERNEHMEN: Final = "session.meeting.apply_agenda_template"
ANLEGEN: Final = "session.agendaitem.create"
AENDERN: Final = "session.agendaitem.update"
ABSETZEN: Final = "session.agendaitem.withdraw"
WIEDER_AUFNEHMEN: Final = "session.agendaitem.restore"
LOESCHEN: Final = "session.agendaitem.delete"
VERSCHIEBEN: Final = "session.agendaitem.move"
ORDNEN: Final = "session.agendaitem.reorder"
ANWESENHEIT: Final = "session.attendance.update"
RECHT: Final = "tagesordnung.bearbeiten"

SITZUNG_UNBEKANNT: Final = "Die Sitzung ist nicht bekannt."
TOP_UNBEKANNT: Final = "Der Tagesordnungspunkt ist nicht bekannt."
ANWESENHEIT_UNBEKANNT: Final = "Die Anwesenheit ist nicht bekannt."
VORLAGE_WAEHLEN: Final = "Bitte eine Tagesordnungsvorlage auswählen."
VORLAGE_UNBEKANNT: Final = "Die Vorlage ist nicht bekannt."
OBERPUNKT_UNBEKANNT: Final = "Der übergeordnete Tagesordnungspunkt ist nicht bekannt."
OBERPUNKT_MIT_UNTERPUNKTEN: Final = "Ein TOP mit Unterpunkten kann nicht selbst Unterpunkt sein."
#: Meldung, wenn in einer Präsenzsitzung jemand zugeschaltet werden soll (Issue #139)
NICHT_ZUGESCHALTET: Final = "Zugeschaltet teilnehmen lässt sich nur in hybriden oder digitalen Sitzungen."
GESPERRT: Final = "niederschrift-genehmigt"
#: Felder eines Tagesordnungspunkts im Vertrag (ohne Bezüge)
TOP_FELDER: Final = ("name", "is_public", "is_confidential", "requires_secrecy", "kind")


# =============================================================================
# Hilfen
# =============================================================================


def _sitzungen(kontext: Kontext) -> Any:
    """Sitzungen des Mandanten, nichtöffentliche nur mit dem NÖ-Sichtrecht (wie die Sitzungsansicht)."""
    return SessionMeeting.objects.filter(tenant=kontext.tenant).visible_to(kontext.rechte)


def _punkte(kontext: Kontext) -> Any:
    """
    TOPs des Mandanten; nichtöffentliche TOPs und TOPs nichtöffentlicher Sitzungen nur mit NÖ-Sichtrecht. Das
    Bearbeitungsrecht allein genügt nicht: Sonst ließe sich ein NÖ-TOP absetzen, löschen oder verschieben.
    """
    return (
        SessionAgendaItem.objects.filter(meeting__tenant=kontext.tenant)
        .visible_to(kontext.rechte)
        .select_related("meeting")
    )


def _sitzung(kontext: Kontext, *, sperren: bool = False) -> SessionMeeting:
    sitzung: SessionMeeting = kontext.hole(
        _sitzungen(kontext), kontext.inhalt["meeting"], meldung=SITZUNG_UNBEKANNT, sperren=sperren
    )
    return sitzung


def _punkt(kontext: Kontext) -> SessionAgendaItem:
    punkt: SessionAgendaItem = kontext.hole(
        _punkte(kontext),
        kontext.inhalt["agendaitem"],
        meldung=TOP_UNBEKANNT,
        sperren=True,
        meeting__tenant=kontext.tenant,
    )
    return punkt


def gesperrt(meeting_id: Any, meldung: str = protocol_lock.MESSAGE_AGENDA) -> None:
    """Genehmigte Niederschrift: 409 mit dem Satz der Sperre."""
    if protocol_lock.is_locked(meeting_id):
        raise CommandError.of(409, GESPERRT, meldung)


def _vorlage(kontext: Kontext, kennung: Any) -> SessionPaper | None:
    """Vorlage des Mandanten, nichtöffentliche nur mit dem NÖ-Sichtrecht für Vorlagen."""
    if not kennung:
        return None
    vorlage = SessionPaper.objects.filter(tenant=kontext.tenant, pk=kennung).visible_to(kontext.rechte).first()
    if vorlage is None:
        raise CommandError.rule(VORLAGE_UNBEKANNT, "paper")
    return vorlage


def _oberpunkt(kontext: Kontext, kennung: Any, sitzung: SessionMeeting, punkt: Any = None) -> SessionAgendaItem | None:
    """TOP derselben Sitzung ohne eigenen Oberpunkt (Unterpunkte gibt es nur eine Ebene tief)."""
    if not kennung:
        return None
    kandidaten = _punkte(kontext).filter(meeting=sitzung, parent__isnull=True)
    if punkt is not None:
        kandidaten = kandidaten.exclude(pk=punkt.pk)
    oberpunkt: SessionAgendaItem | None = kandidaten.filter(pk=kennung).first()
    if oberpunkt is None:
        raise CommandError.rule(OBERPUNKT_UNBEKANNT, "parent")
    return oberpunkt


def _regeln(punkt: SessionAgendaItem, *, vorlage_neu: bool) -> None:
    """Ö/NÖ-Regeln (``agenda_service.visibility_errors``) und Freigabe einer neu verknüpften Vorlage (Issue #721)."""
    fehler = list(agenda_service.visibility_errors(punkt).items())
    if vorlage_neu:
        sperre = agenda_service.scheduling_error(punkt.paper)
        if sperre:
            fehler.append(("paper", sperre))
    if fehler:
        raise CommandError.rules(fehler)


# =============================================================================
# Tagesordnungsvorlage
# =============================================================================


@befehl(VORLAGE_UEBERNEHMEN, recht=RECHT, im_bereich=True)
def vorlage_uebernehmen(kontext: Kontext) -> HandlerResult:
    """Punkte einer Tagesordnungsvorlage anhängen, z. B. „Konstituierende Sitzung (Niedersachsen)“."""
    sitzung = _sitzung(kontext, sperren=True)
    gesperrt(sitzung.pk)
    vorlagen = {vorlage.key: vorlage for vorlage in agenda_template_service.available(kontext.tenant)}
    vorlage = vorlagen.get(str(kontext.inhalt["template"]))
    if vorlage is None:
        raise CommandError.rule(VORLAGE_WAEHLEN, "template")
    sitzung.tenant = kontext.tenant
    try:
        # Das Format gehört zur Sitzung, nicht zur Tagesordnung
        ergebnis = agenda_template_service.apply(
            sitzung, vorlage, format_aendern="sitzung.bearbeiten" in kontext.rechte
        )
    except protocol_lock.ProtocolLockedError as exc:
        raise CommandError.of(409, GESPERRT, exc.user_message) from None
    kontext.protokoll(
        "update",
        sitzung,
        tagesordnungsvorlage=vorlage.label,
        tops=ergebnis.created,
        **({"format": "Präsenzsitzung"} if ergebnis.format_changed else {}),
    )
    return kontext.quittung(
        sitzung, angelegt=ergebnis.created, format_geaendert=ergebnis.format_changed, hinweis=ergebnis.warning
    )


# =============================================================================
# Tagesordnungspunkte
# =============================================================================


@befehl(ANLEGEN, recht=RECHT, im_bereich=True)
def anlegen(kontext: Kontext) -> HandlerResult:
    """TOP anlegen: vor den Ende-TOPs seines Teils, nach Versand der Ladung als Nachtrag."""
    inhalt = kontext.inhalt
    sitzung = _sitzung(kontext, sperren=True)
    gesperrt(sitzung.pk)
    punkt = SessionAgendaItem(meeting=sitzung, number="?")  # die Nummer vergibt renumber_agenda
    _werte(punkt, kontext)
    punkt.paper = _vorlage(kontext, inhalt.get("paper"))
    punkt.parent = _oberpunkt(kontext, inhalt.get("parent"), sitzung)
    if "is_confidential" not in inhalt:
        vertraulichkeit.ableiten(punkt)
    _regeln(punkt, vorlage_neu=punkt.paper is not None)
    # Drehscheibe (Issue #533): neuer TOP und die neue Reihenfolge der übrigen (schon das Einreihen rückt auf)
    with hub_events.track(kontext.tenant) as tracked:
        tracked.agenda(sitzung)
        # Vor den Ende-TOPs (z. B. „Verschiedenes“) einreihen, nicht dahinter
        punkt.order = agenda_service.insertion_order(sitzung, is_public=punkt.is_public, parent_id=punkt.parent_id)
        # Nachtrag: nach Versand der Ladung hinzugefügte TOPs kennzeichnen
        if sitzung.invitation_sent_at or sitzung.meeting_state == "invitation_sent":
            punkt.is_supplementary = True
        punkt.save()
        vertraulichkeit.gespeichert(punkt, vorher=False, von=kontext.session_user)
        agenda_service.renumber_agenda(sitzung)
    punkt.refresh_from_db(fields=["number"])
    return kontext.quittung(punkt, nummer=punkt.number)


@befehl(AENDERN, recht=RECHT, im_bereich=True)
def aendern(kontext: Kontext) -> HandlerResult:
    """TOP ändern; nur die genannten Felder. Nach genehmigter Niederschrift nur die Rücknahme auf nichtöffentlich."""
    inhalt = kontext.inhalt
    punkt = _punkt(kontext)
    sitzung = punkt.meeting
    vorher = {name: getattr(punkt, name) for name in TOP_FELDER}
    vorher_vorlage, vorher_oberpunkt = punkt.paper_id, punkt.parent_id
    _werte(punkt, kontext)
    if "paper" in inhalt:
        punkt.paper = _vorlage(kontext, inhalt["paper"])
    if "parent" in inhalt:
        punkt.parent = _oberpunkt(kontext, inhalt["parent"], sitzung, punkt)
    if "is_confidential" not in inhalt:
        vertraulichkeit.ableiten(punkt)
    geaendert = [name for name in TOP_FELDER if getattr(punkt, name) != vorher[name]]
    if punkt.paper_id != vorher_vorlage:
        geaendert.append("paper")
    if punkt.parent_id != vorher_oberpunkt:
        geaendert.append("parent")
    # Ein TOP mit Unterpunkten kann nicht selbst Unterpunkt sein
    if punkt.parent_id and punkt.sub_items.exists():
        raise CommandError.rule(OBERPUNKT_MIT_UNTERPUNKTEN, "parent")
    _regeln(punkt, vorlage_neu="paper" in geaendert)
    # Genehmigte Niederschrift: Nur die Rücknahme auf nichtöffentlich bleibt möglich, Nummer und Platz bleiben
    gesperrt_ = protocol_lock.is_locked(sitzung.pk)
    # Die Stufe „vertraulich“ (Issue #774) regelt nur, wer liest, und bleibt immer änderbar
    if gesperrt_ and not (set(geaendert) <= {"is_public", "is_confidential"} and not punkt.is_public):
        raise CommandError.of(409, GESPERRT, protocol_lock.MESSAGE_RETRACT_ONLY)
    # Drehscheibe (Issue #533): Änderung, Ö/NÖ-Wechsel samt Unterpunkten, neue Reihenfolge und Nummern
    with hub_events.track(kontext.tenant) as tracked:
        tracked.agenda(sitzung)
        # Wechsel Ö <-> NÖ: im Zielteil hinter den regulären TOPs einreihen, aber vor den Ende-TOPs („Verschiedenes“)
        if "is_public" in geaendert and not gesperrt_:
            punkt.order = agenda_service.insertion_order(sitzung, is_public=punkt.is_public, parent_id=punkt.parent_id)
        try:
            punkt.save()
            if "is_public" in geaendert:
                agenda_service.cascade_visibility(punkt)
            vertraulichkeit.gespeichert(punkt, vorher=vorher["is_confidential"], von=kontext.session_user)
            agenda_service.renumber_agenda(sitzung)
        except protocol_lock.ProtocolLockedError as exc:
            raise CommandError.of(409, GESPERRT, exc.user_message) from None
    return kontext.quittung(punkt, geaendert=sorted(geaendert))


def _werte(punkt: SessionAgendaItem, kontext: Kontext) -> None:
    """Genannte Felder an den TOP; der Betreff ohne Leerraum am Rand (nur Leerraum: 422 am Feld)."""
    werte: dict[str, Any] = {name: kontext.inhalt[name] for name in TOP_FELDER if name in kontext.inhalt}
    for name, wert in {**werte, **kontext.texte("name")}.items():
        setattr(punkt, name, wert)
    fehler = vertraulichkeit.stufe_uebernehmen(punkt, kontext.inhalt)
    if fehler:
        raise CommandError.rule(fehler, "is_public")


@befehl(ABSETZEN, recht=RECHT, im_bereich=True)
def absetzen(kontext: Kontext) -> HandlerResult:
    """TOP absetzen (dokumentiert statt gelöscht)."""
    punkt = _punkt(kontext)
    gesperrt(punkt.meeting_id)
    # Drehscheibe (Issue #533): Absetzen
    with hub_events.track(kontext.tenant) as tracked:
        tracked.agenda(punkt.meeting)
        punkt.is_withdrawn = True
        punkt.withdrawn_reason = str(kontext.inhalt.get("reason") or "").strip()
        punkt.save()  # Prüfprotokoll: Absetzung über das Signal
    return kontext.quittung(punkt, nummer=punkt.number)


@befehl(WIEDER_AUFNEHMEN, recht=RECHT, im_bereich=True)
def wieder_aufnehmen(kontext: Kontext) -> HandlerResult:
    """Absetzung aufheben; der Absetzungsgrund entfällt."""
    punkt = _punkt(kontext)
    gesperrt(punkt.meeting_id)
    with hub_events.track(kontext.tenant) as tracked:
        tracked.agenda(punkt.meeting)
        punkt.is_withdrawn = False
        punkt.withdrawn_reason = ""
        punkt.save()
    return kontext.quittung(punkt, nummer=punkt.number)


@befehl(LOESCHEN, recht=RECHT, im_bereich=True)
def loeschen(kontext: Kontext) -> HandlerResult:
    """TOP samt Unterpunkten löschen (für versehentlich angelegte Punkte; Absetzen bevorzugen)."""
    punkt = _punkt(kontext)
    gesperrt(punkt.meeting_id, protocol_lock.MESSAGE_DELETE_ITEM)
    sitzung = punkt.meeting
    quittung = kontext.quittung(punkt, nummer=punkt.number)
    # Drehscheibe (Issue #533): gelöschter TOP samt Unterpunkten, neue Nummerierung der übrigen
    with hub_events.track(kontext.tenant) as tracked:
        tracked.agenda(sitzung)
        punkt.delete()  # Prüfprotokoll: Löschung über das Signal (auch für Unterpunkte über CASCADE)
        agenda_service.renumber_agenda(sitzung)
    return quittung


@befehl(VERSCHIEBEN, recht=RECHT, im_bereich=True)
def verschieben(kontext: Kontext) -> HandlerResult:
    """TOP innerhalb seines Teils und seiner Ebene nach oben oder unten; am Rand bleibt alles, wie es ist."""
    punkt = _punkt(kontext)
    gesperrt(punkt.meeting_id)
    # Drehscheibe (Issue #533): neue Reihenfolge und Nummern
    with hub_events.track(kontext.tenant) as tracked:
        tracked.agenda(punkt.meeting)
        verschoben = agenda_service.move_item(punkt, kontext.inhalt["direction"])
    return kontext.quittung(punkt, verschoben=verschoben)


@befehl(ORDNEN, recht=RECHT, im_bereich=True)
def ordnen(kontext: Kontext) -> HandlerResult:
    """Neue Reihenfolge (Ziehen und Ablegen) übernehmen und neu nummerieren."""
    sitzung = _sitzung(kontext, sperren=True)
    gesperrt(sitzung.pk)
    # Drehscheibe (Issue #533): neue Reihenfolge und Nummern
    with hub_events.track(kontext.tenant) as tracked:
        tracked.agenda(sitzung)
        agenda_service.apply_order(sitzung, [str(kennung) for kennung in kontext.inhalt["order"]])
    return kontext.quittung(sitzung)


# =============================================================================
# Anwesenheit (Schnellerfassung)
# =============================================================================


@befehl(ANWESENHEIT, recht="manage_attendance", im_bereich=True)
def anwesenheit_erfassen(kontext: Kontext) -> HandlerResult:
    """
    Zeile der Anwesenheitsliste erfassen; nur die genannten Felder ändern sich.

    Zu- oder Absage durch den Sitzungsdienst: Zeitstempel und Herkunft der Rückmeldung (Issue #225). Eine Zusage nach
    einer Absage mit Vertretungswunsch behandelt Grund und Vertretung wie die Rückmeldung über den Link: Der Wunsch
    entfällt samt Grund, eine bereits angefragte Stellvertretung wird entlastet.
    """
    inhalt = kontext.inhalt
    # Erst die Sitzung sperren, dann die Zeile: Eine Zusage versendet sofort die Entwarnung an die Stellvertretung. Wechselte
    # die Sitzung währenddessen das Gremium, lehnte die Prüfung am Ende den Befehl ab, und die Mail wäre schon hinaus (#773).
    # no_key: Eine gleichzeitige Rückmeldung über den Link hält die Zeile und verweist mit ihrem Versand auf die Sitzung
    SessionMeeting.objects.select_for_update(of=("self",), no_key=True).filter(
        tenant=kontext.tenant,
        pk__in=SessionAttendance.objects.filter(pk=inhalt["attendance"], meeting__tenant=kontext.tenant).values(
            "meeting_id"
        ),
    ).first()
    zeile: SessionAttendance = kontext.hole(
        SessionAttendance.objects.filter(meeting_q(kontext.rechte, "meeting__")).select_related("meeting", "person"),
        inhalt["attendance"],
        meldung=ANWESENHEIT_UNBEKANNT,
        sperren=True,
        meeting__tenant=kontext.tenant,
    )
    gesperrt(zeile.meeting_id, protocol_lock.MESSAGE_ATTENDANCE)
    status_vorher = zeile.status
    if "status" in inhalt:
        zeile.status = inhalt["status"]
    modus = inhalt.get("participation_mode") or zeile.participation_mode
    if (
        modus == SessionAttendance.PARTICIPATION_REMOTE
        and modus != zeile.participation_mode
        and not participation_service.remote_allowed(zeile.meeting)
    ):
        raise CommandError.rule(NICHT_ZUGESCHALTET, "participation_mode")
    zeile.participation_mode = modus
    for name in ("arrival_time", "departure_time"):
        if name in inhalt:
            setattr(zeile, name, time.fromisoformat(inhalt[name]) if inhalt[name] else None)
    if "notes" in inhalt:
        zeile.notes = str(inhalt["notes"] or "").strip()
    rueckmeldung = zeile.status != status_vorher and zeile.status in ("confirmed", "declined")
    if rueckmeldung:
        zeile.responded_at = timezone.now()
        zeile.response_source = "staff"
    zusage = rueckmeldung and zeile.status == "confirmed"
    if zusage:
        zeile.substitute_requested = False
        zeile.set_response_reason_encrypted("")  # type: ignore[attr-defined]
    try:
        zeile.save()
    except protocol_lock.ProtocolLockedError as exc:
        raise CommandError.of(409, GESPERRT, exc.user_message) from None
    if zusage and zeile.substitutes_notified_at is not None:
        from ..services import invitation_response_service

        invitation_response_service.withdraw_substitution(zeile)
    return kontext.quittung(zeile, status=zeile.status)
