# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungscockpit als Befehle (Issue #1589, Befehlsschicht #1588; Cockpit Issue #140). Recht: „Sitzungen ansehen“ und
„Sitzungen leiten“ (Sitzungsleitung, Protokollführung).

Ein Befehl je Handlung des Cockpits:

- Sitzung: ``session.meeting.open``, ``.close``, ``.interrupt`` und ``.resume``.
- Tagesordnungspunkt: ``session.agendaitem.call``, ``.call_next``, ``.end`` und ``.defer``; Abstimmung
  ``.open_vote``, ``.cancel_vote`` und ``.close_vote``.
- Anwesenheit: ``session.attendance.change`` (anwesend, kommt, geht, kommt zurück, abwesend) und Störungen
  Zugeschalteter ``session.attendance_disruption.report`` (ab jetzt) und ``.resolve`` (jetzt beendet).

Die Regeln stehen in ``services.cockpit_service`` und bleiben dort: Sperre auf der Sitzung, abgesagte Sitzung und
genehmigte Niederschrift, laufende Abstimmung, Sperren nach dem Landesprofil, Meldung an einen angebundenen
Protokolldienst und Hinweis an offene Ansichten nach dem Commit. Hier liegen nur die Befehle, die sie aufrufen. Ist die
Aktion im Stand der Sitzung nicht möglich, kommt 409 mit dem Satz des Cockpits. Die Quittung nennt die Meldung des
Cockpits (``meldung``, ``stufe``), wie sie die Seite als Hinweis zeigt: TOP-Nummer, Uhrzeit und bei Anwesenheit und
Störung den Namen der Person, nie Inhalte von Vorlagen oder der Niederschrift.

Nichtöffentliche Sitzungen und Punkte gibt es nur mit dem NÖ-Recht (sonst 404, wie die Seite).
"""

from __future__ import annotations

from typing import Any, Final

from hub.commands import CommandError, HandlerResult

from ..models import SessionAgendaItem, SessionAttendanceDisruption, SessionMeeting
from ..services import cockpit_service
from . import Kontext, befehl

EROEFFNEN: Final = "session.meeting.open"
SCHLIESSEN: Final = "session.meeting.close"
UNTERBRECHEN: Final = "session.meeting.interrupt"
FORTSETZEN: Final = "session.meeting.resume"
AUFRUFEN: Final = "session.agendaitem.call"
NAECHSTER: Final = "session.agendaitem.call_next"
BEENDEN: Final = "session.agendaitem.end"
VERTAGEN: Final = "session.agendaitem.defer"
ABSTIMMUNG_OEFFNEN: Final = "session.agendaitem.open_vote"
ABSTIMMUNG_ABBRECHEN: Final = "session.agendaitem.cancel_vote"
ABSTIMMUNG_SCHLIESSEN: Final = "session.agendaitem.close_vote"
ANWESENHEIT: Final = "session.attendance.change"
STOERUNG_BEGINN: Final = "session.attendance_disruption.report"
STOERUNG_ENDE: Final = "session.attendance_disruption.resolve"
RECHTE: Final = (cockpit_service.VIEW_PERMISSION, cockpit_service.CONTROL_PERMISSION)

#: Befehl je Aktion der Seite (Feld ``aktion`` im Formular des Cockpits)
AKTIONEN: Final[dict[str, str]] = {
    "sitzung_eroeffnen": EROEFFNEN,
    "sitzung_schliessen": SCHLIESSEN,
    "sitzung_unterbrechen": UNTERBRECHEN,
    "unterbrechung_beenden": FORTSETZEN,
    "top_aufrufen": AUFRUFEN,
    "naechster_top": NAECHSTER,
    "top_beenden": BEENDEN,
    "top_vertagen": VERTAGEN,
    "abstimmung_oeffnen": ABSTIMMUNG_OEFFNEN,
    "abstimmung_abbrechen": ABSTIMMUNG_ABBRECHEN,
    "abstimmung_schliessen": ABSTIMMUNG_SCHLIESSEN,
    "anwesenheit": ANWESENHEIT,
    "stoerung_beginn": STOERUNG_BEGINN,
    "stoerung_ende": STOERUNG_ENDE,
}
#: Anwesenheitswechsel: Code im Vertrag -> Code des Cockpits
WECHSEL: Final[dict[str, str]] = {
    "present": "anwesend",
    "arrive": "kommt",
    "leave": "geht",
    "return": "zurueck",
    "absent": "abwesend",
}

SITZUNG_UNBEKANNT: Final = "Die Sitzung ist nicht bekannt."
TOP_UNBEKANNT: Final = "Der Tagesordnungspunkt wurde nicht gefunden."
ANWESENHEIT_UNBEKANNT: Final = "Die Person steht nicht auf der Anwesenheitsliste."
STOERUNG_UNBEKANNT: Final = "Der Störungsvermerk wurde nicht gefunden."
NICHT_MOEGLICH: Final = "aktion-nicht-moeglich"


def _sitzung(kontext: Kontext) -> SessionMeeting:
    """Sitzung des Mandanten; nichtöffentliche nur mit dem NÖ-Recht (sonst 404)."""
    sitzungen = SessionMeeting.objects.filter(tenant=kontext.tenant).visible_to(kontext.rechte)
    sitzung: SessionMeeting = kontext.hole(sitzungen, kontext.inhalt["meeting"], meldung=SITZUNG_UNBEKANNT)
    return sitzung


def _ausfuehren(kontext: Kontext, aktion: str, sitzung: SessionMeeting, daten: dict[str, Any]) -> HandlerResult:
    """Aktion des Cockpits in der Transaktion des Befehls; abgewiesen: 409 mit dem Satz des Cockpits."""
    try:
        ergebnis = cockpit_service.perform(
            sitzung, aktion, daten, permissions=kontext.rechte, session_user=kontext.session_user
        )
    except cockpit_service.CockpitError as exc:
        raise CommandError.of(409, NICHT_MOEGLICH, exc.user_message) from None
    return kontext.quittung(sitzung, meldung=ergebnis.message, stufe=ergebnis.level)


def _benannt(fachfunktion: Any, aktion: str) -> Any:
    """Name und Beschreibung der Fachfunktion nach der Aktion des Cockpits (Protokoll, Fehlersuche)."""
    fachfunktion.__name__ = fachfunktion.__qualname__ = aktion
    fachfunktion.__doc__ = f"Aktion „{aktion}“ des Sitzungscockpits (``cockpit_service.ACTIONS``)."
    return fachfunktion


def _sitzungsaktion(aktion: str) -> Any:
    def fachfunktion(kontext: Kontext) -> HandlerResult:
        return _ausfuehren(kontext, aktion, _sitzung(kontext), {})

    return _benannt(fachfunktion, aktion)


def _top(kontext: Kontext, sitzung: SessionMeeting) -> SessionAgendaItem:
    """Sichtbarer TOP dieser Sitzung – nichtöffentliche nur mit dem NÖ-Recht."""
    punkte = SessionAgendaItem.objects.visible_to(kontext.rechte).filter(meeting=sitzung)
    punkt: SessionAgendaItem = kontext.hole(
        punkte, kontext.inhalt["agendaitem"], meldung=TOP_UNBEKANNT, meeting=sitzung
    )
    return punkt


def _topaktion(aktion: str, *felder: str) -> Any:
    def fachfunktion(kontext: Kontext) -> HandlerResult:
        sitzung = _sitzung(kontext)
        punkt = _top(kontext, sitzung)
        daten = {"item": str(punkt.pk), **{name: kontext.inhalt[name] for name in felder if name in kontext.inhalt}}
        return _ausfuehren(kontext, aktion, sitzung, daten)

    return _benannt(fachfunktion, aktion)


sitzung_eroeffnen = befehl(EROEFFNEN, recht=RECHTE, im_bereich=True)(_sitzungsaktion("sitzung_eroeffnen"))
sitzung_schliessen = befehl(SCHLIESSEN, recht=RECHTE, im_bereich=True)(_sitzungsaktion("sitzung_schliessen"))
sitzung_unterbrechen = befehl(UNTERBRECHEN, recht=RECHTE, im_bereich=True)(_sitzungsaktion("sitzung_unterbrechen"))
unterbrechung_beenden = befehl(FORTSETZEN, recht=RECHTE, im_bereich=True)(_sitzungsaktion("unterbrechung_beenden"))
naechster_top = befehl(NAECHSTER, recht=RECHTE, im_bereich=True)(_sitzungsaktion("naechster_top"))
top_aufrufen = befehl(AUFRUFEN, recht=RECHTE, im_bereich=True)(_topaktion("top_aufrufen"))
top_beenden = befehl(BEENDEN, recht=RECHTE, im_bereich=True)(_topaktion("top_beenden"))
top_vertagen = befehl(VERTAGEN, recht=RECHTE, im_bereich=True)(_topaktion("top_vertagen"))
abstimmung_oeffnen = befehl(ABSTIMMUNG_OEFFNEN, recht=RECHTE, im_bereich=True)(
    _topaktion("abstimmung_oeffnen", "voting_method", "is_election")
)
abstimmung_abbrechen = befehl(ABSTIMMUNG_ABBRECHEN, recht=RECHTE, im_bereich=True)(_topaktion("abstimmung_abbrechen"))
abstimmung_schliessen = befehl(ABSTIMMUNG_SCHLIESSEN, recht=RECHTE, im_bereich=True)(
    _topaktion("abstimmung_schliessen", "vote_result", "votes_yes", "votes_no", "votes_abstain")
)


def _zeile(kontext: Kontext, sitzung: SessionMeeting) -> Any:
    return kontext.hole(
        sitzung.attendances.select_related("person"),
        kontext.inhalt["attendance"],
        meldung=ANWESENHEIT_UNBEKANNT,
        meeting=sitzung,
    )


@befehl(ANWESENHEIT, recht=RECHTE, im_bereich=True)
def anwesenheit_wechseln(kontext: Kontext) -> HandlerResult:
    """Anwesenheitswechsel mit der Uhrzeit des Cockpits."""
    sitzung = _sitzung(kontext)
    zeile = _zeile(kontext, sitzung)
    daten = {"attendance": str(zeile.pk), "wechsel": WECHSEL[kontext.inhalt["change"]]}
    return _ausfuehren(kontext, "anwesenheit", sitzung, daten)


@befehl(STOERUNG_BEGINN, recht=RECHTE, im_bereich=True)
def stoerung_vermerken(kontext: Kontext) -> HandlerResult:
    """Störung einer zugeschalteten Person ab jetzt; bis zum Ende zählt sie nicht zur Beschlussfähigkeit."""
    sitzung = _sitzung(kontext)
    zeile = _zeile(kontext, sitzung)
    felder = ("cause", "responsibility", "note")
    daten = {"attendance": str(zeile.pk), **{name: kontext.inhalt[name] for name in felder if name in kontext.inhalt}}
    return _ausfuehren(kontext, "stoerung_beginn", sitzung, daten)


@befehl(STOERUNG_ENDE, recht=RECHTE, im_bereich=True)
def stoerung_beenden(kontext: Kontext) -> HandlerResult:
    """Störung jetzt beenden."""
    sitzung = _sitzung(kontext)
    stoerung = kontext.hole(
        SessionAttendanceDisruption.objects.filter(attendance__meeting=sitzung),
        kontext.inhalt["disruption"],
        meldung=STOERUNG_UNBEKANNT,
        attendance__meeting=sitzung,
    )
    return _ausfuehren(kontext, "stoerung_ende", sitzung, {"disruption": str(stoerung.pk)})
