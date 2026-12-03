# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Laufende Fraktionssitzung als Befehle (Issue #1590, Sitzungsansicht Issue #874).

Die Aktionen der Sitzungsansicht (``apps/work/faction/views/session.py``) lesen nur das Formular; Rechte der
Sitzungsansicht (Schriftführung, ``apps.work.faction.sitzung``), Regeln der Art der Sitzung (Issue #1240) und der
Sichtschutz für Nichtöffentliches (Issue #64) liegen hier, das Schreiben bei den bestehenden Diensten
(``sitzung``, ``tasks.services``, ``agenda``). Nichtöffentliche TOPs sind für Nicht-Vereidigte gesperrt (403).

- **Protokoll am TOP** (wer protokollieren darf, auch die Schriftführung): ``work.factionagendaitem.update_notes``
  (Notizen mit Erkennung gleichzeitiger Änderungen, aus dem Formular und aus dem Live-Mitschreiben mit dem Zustand des
  gemeinsamen Editors, :mod:`apps.work.faction.live`) und ``.assign_tasks`` (Aufgaben an Personen und Gruppen).
- **Aufgabe abhaken:** ``work.factionagendaitem.toggle_task`` (mit dem Recht des Aufgabenboards an der Aufgabe).
- **Anwesenheit und Rollen:** ``work.factionattendance.record`` (Status und Teilnahmeart, Mitglieder ohne
  Einladung) und ``work.factionmeeting.assign_roles`` (Sitzungsleitung und Schriftführung).
- **Tagesordnung während der Sitzung:** ``work.factionagendaitem.add_in_session`` (TOP ergänzen, Warnung bei gleichem
  Titel) und ``.move_in_session`` (nach oben, nach unten, in den anderen Teil).

Beschluss, Datei, RIS-Vorlage, eigenes Dokument und Gäste nutzen die Befehle der Tagesordnung und der Teilnahme
(``work.factionagendaitem.record_decision``, ``.link_paper``, ``.link_motion``,
``work.factionagendaitemattachment.create``, ``work.factionattendance.add``).
"""

from __future__ import annotations

import base64
import binascii
from datetime import date
from typing import Any, Final

from django.core.exceptions import PermissionDenied

from hub.commands import CommandError, HandlerResult, channel

from . import Kontext, befehl
from .fraktionssitzungen import ANSEHEN, sitzung, verwehrt

NOTIZEN: Final = "work.factionagendaitem.update_notes"
AUFGABEN: Final = "work.factionagendaitem.assign_tasks"
AUFGABE_UMSCHALTEN: Final = "work.factionagendaitem.toggle_task"
ANWESENHEIT: Final = "work.factionattendance.record"
ROLLEN: Final = "work.factionmeeting.assign_roles"
TOP_ERGAENZEN: Final = "work.factionagendaitem.add_in_session"
TOP_VERSCHIEBEN: Final = "work.factionagendaitem.move_in_session"

#: Feste Meldungen (nie mit Werten aus dem Inhalt)
NOTIZEN_KONFLIKT: Final = (
    "Die Notizen wurden inzwischen an anderer Stelle gespeichert. Beide Fassungen bleiben erhalten; bitte führen Sie "
    "sie zusammen."
)
ZUSTAND_UNGUELTIG: Final = "Der Zustand des Editors ist nicht lesbar."
ZUSTAND_NUR_LIVE: Final = (
    "Den Zustand des Editors speichert nur das Live-Mitschreiben in mandari, nicht eine Anwendung. Bitte nur die Notizen "
    "senden."
)
AUFGABE_FEHLT: Final = "Bitte beschreiben Sie die Aufgabe."
NIEMAND: Final = "Die Auswahl enthält niemanden, der die Aufgabe bekommen kann."
AUFGABE_GESPERRT: Final = "Keine Berechtigung für diese Aufgabe."
ANWESENHEIT_UNGUELTIG: Final = (
    "Die Teilnahme oder das Mitglied ist nicht bekannt, oder die Angabe ändert nichts an der Anwesenheit."
)
ROLLE_UNGUELTIG: Final = "Sitzungsleitung und Schriftführung können nur aktive Mitglieder der Organisation sein."
SITZUNG_LAEUFT_NICHT: Final = (
    "Die Sitzung läuft nicht mehr. TOPs ergänzen und verschieben Sie hier nur während der Sitzung."
)
#: Art des Problems, wenn es den Titel eines neuen TOPs schon gibt (Issue #1436)
TOP_DOPPELT: Final = "top-doppelt"


# =============================================================================
# Hilfen
# =============================================================================


def _top(kontext: Kontext, meeting: Any = None) -> Any:
    """
    Angenommener TOP einer Sitzung der Organisation (sonst 404); nichtöffentliche TOPs, auch als Unterpunkt, nur für
    Vereidigte (sonst 403, wie die Teile der Sitzungsansicht).
    """
    # Erst hier: Der Import registriert die Befehle der Tagesordnung, das bleibt in ``register()`` (feste Reihenfolge)
    from apps.work.faction import sitzung as live

    from .tagesordnung import GESPERRT, top

    item = top(kontext, meeting, proposal_status="active")
    if not live.darf_top_sehen(item, kontext.membership):
        raise verwehrt(GESPERRT)
    return item


def _laeuft(meeting: Any) -> None:
    """TOPs ergänzen und verschieben nur, solange die Sitzung läuft (409)."""
    if meeting.status != "ongoing":
        raise CommandError.of(409, "laeuft-nicht", SITZUNG_LAEUFT_NICHT)


def _protokollieren(kontext: Kontext, meeting: Any) -> None:
    """Wer protokollieren darf, auch die Schriftführung, während und nach der Sitzung (``sitzung.darf_protokollieren``)."""
    from apps.work.faction import sitzung as live

    if not live.darf_protokollieren(kontext.membership, meeting):
        raise verwehrt()


# =============================================================================
# Protokoll am TOP
# =============================================================================


@befehl(NOTIZEN, recht=ANSEHEN)
def notizen_speichern(kontext: Kontext) -> HandlerResult:
    """
    Notizen eines TOPs speichern, nur wenn niemand inzwischen gespeichert hat (``base``); sonst 409 mit dem aktuellen
    Stand. Gleicher Text ist nie ein Konflikt (``sitzung.notizen_speichern``). ``state``: Zustand des gemeinsamen
    Editors aus dem Live-Mitschreiben (base64), gespeichert mit den Notizen.
    """
    from apps.work.faction import sitzung as live

    zustand: bytes | None = None
    if (roh := kontext.inhalt.get("state")) is not None:
        # Der Zustand gehört dem gemeinsamen Editor: Von einer Anwendung angenommen, hielte er deren Text vor den
        # verbundenen Editoren verborgen (kein Neuaufbau) und überschriebe ihn beim nächsten Live-Speichern
        if channel.von_anwendung():
            raise CommandError.rule(ZUSTAND_NUR_LIVE, "state")
        try:
            zustand = base64.b64decode(str(roh), validate=True)
        except (ValueError, binascii.Error):
            raise CommandError.rule(ZUSTAND_UNGUELTIG, "state") from None
    item = _top(kontext)
    _protokollieren(kontext, item.meeting)
    ergebnis = live.notizen_speichern(
        item, kontext.inhalt["html"], basis=kontext.inhalt.get("base"), membership=kontext.membership, yjs=zustand
    )
    if not ergebnis.gespeichert:
        raise CommandError.of(409, "konflikt", NOTIZEN_KONFLIKT, stand=ergebnis.stand)
    return kontext.quittung(item, stand=ergebnis.stand)


@befehl(AUFGABEN, recht=ANSEHEN)
def aufgaben_vergeben(kontext: Kontext) -> HandlerResult:
    """
    Eine Aufgabe je Person zum TOP, Gruppen aufgelöst (``sitzung.aufgaben_anlegen`` über den Aufgabendienst). Bei
    nichtöffentlichen TOPs nur Vereidigte; ohne Auswahl die anlegende Person.
    """
    from apps.work.faction import sitzung as live
    from apps.work.faction.visibility import is_item_internal

    item = _top(kontext)
    _protokollieren(kontext, item.meeting)
    titel = str(kontext.inhalt["title"]).strip()
    if not titel:
        raise CommandError.rule(AUFGABE_FEHLT, "title")
    faellig = date.fromisoformat(kontext.inhalt["due_date"]) if kontext.inhalt.get("due_date") else None
    personen = [str(kennung) for kennung in kontext.inhalt.get("persons", [])]
    gruppen = [str(schluessel) for schluessel in kontext.inhalt.get("groups", [])]
    empfaenger = live.empfaenger_aufloesen(
        kontext.organization, personen, gruppen, nur_vereidigte=is_item_internal(item)
    )
    if not empfaenger and (personen or gruppen):
        raise CommandError.rule(NIEMAND, "persons")
    angelegt = live.aufgaben_anlegen(item, kontext.membership, titel=titel, faellig=faellig, empfaenger=empfaenger)
    return kontext.quittung(item, tasks=[str(task.pk) for task in angelegt])


@befehl(AUFGABE_UMSCHALTEN, recht=ANSEHEN)
def aufgabe_umschalten(kontext: Kontext) -> HandlerResult:
    """
    Aufgabe des TOPs abhaken oder wieder öffnen wie auf dem Aufgabenboard (``sitzung.aufgabe_umschalten``). Gehört sie
    nicht zum TOP oder darf das Mitglied sie nicht sehen oder ändern: 403.
    """
    from apps.work.faction import sitzung as live

    item = _top(kontext)
    try:
        task = live.aufgabe_umschalten(item, kontext.membership, kontext.inhalt["task"])
    except PermissionDenied:
        # Das Recht an der Aufgabe ist zwischen Prüfung und Sperre weggefallen (``tasks.services``)
        task = None
    if task is None:
        raise verwehrt(AUFGABE_GESPERRT)
    kontext.protokoll("status", task, beschreibung="Aufgabe", status=task.status)
    return kontext.quittung(task, item=str(item.pk), is_completed=task.is_completed)


# =============================================================================
# Anwesenheit und Rollen
# =============================================================================


@befehl(ANWESENHEIT, recht=ANSEHEN)
def anwesenheit_erfassen(kontext: Kontext) -> HandlerResult:
    """
    Status und Teilnahmeart einer Teilnahme setzen (``sitzung.anwesenheit_setzen``) oder ein Mitglied ohne Einladung
    aufnehmen (``sitzung.teilnahme_nachtragen``, Issue #1436, nur mit „vollständig verwalten“).
    """
    from apps.work.faction import sitzung as live

    meeting = sitzung(kontext)
    if not live.darf_anwesenheit_pflegen(kontext.membership, meeting):
        raise verwehrt()
    inhalt = kontext.inhalt
    status, art = str(inhalt.get("status", "")), str(inhalt.get("participation_type", ""))
    if inhalt.get("membership"):
        if not live.darf_teilnahme_nachtragen(kontext.membership, meeting):
            raise verwehrt()
        gesetzt = live.teilnahme_nachtragen(meeting, inhalt["membership"], status=status, art=art)
    else:
        gesetzt = bool(inhalt.get("attendance")) and live.anwesenheit_setzen(
            meeting, inhalt["attendance"], status=status, art=art
        )
    if not gesetzt:
        raise CommandError.rule(ANWESENHEIT_UNGUELTIG)
    return kontext.quittung(meeting)


@befehl(ROLLEN, recht=ANSEHEN)
def rollen_festlegen(kontext: Kontext) -> HandlerResult:
    """Sitzungsleitung und Schriftführung festlegen; ``null`` entfernt die Rolle (``sitzung.rollen_setzen``)."""
    from apps.work.faction import sitzung as live

    meeting = sitzung(kontext, sperren=True)
    if not live.darf_rollen_setzen(kontext.membership, meeting):
        raise verwehrt()
    werte = {
        schluessel: str(kontext.inhalt[feld] or "")
        for feld, schluessel in (("chair", "leitung"), ("minute_taker", "schriftfuehrung"))
        if feld in kontext.inhalt
    }
    if not live.rollen_setzen(meeting, werte):
        raise CommandError.rule(ROLLE_UNGUELTIG)
    return kontext.quittung(meeting)


# =============================================================================
# Tagesordnung während der Sitzung
# =============================================================================


@befehl(TOP_ERGAENZEN, recht=ANSEHEN)
def top_ergaenzen(kontext: Kontext) -> HandlerResult:
    """
    TOP in der laufenden Sitzung ergänzen (Issue #1166, ``sitzung.top_hinzufuegen``). Gleicher Titel wie ein TOP, den
    das Mitglied sieht (Issue #1436): 409, bis ``allow_duplicate`` gesetzt ist; die Meldung nennt nur Nummern.
    """
    from apps.work.faction import sitzung as live

    meeting = sitzung(kontext)
    _laeuft(meeting)
    if not live.darf_top_hinzufuegen(kontext.membership, meeting):
        raise verwehrt()
    inhalt = kontext.inhalt
    titel = str(inhalt["title"]).strip()
    if titel and not inhalt.get("allow_duplicate"):
        gleiche = live.gleichnamige_tops(meeting, kontext.membership, titel)
        if gleiche:
            raise CommandError.of(409, TOP_DOPPELT, live.doppelt_meldung(gleiche))
    try:
        neu = live.top_hinzufuegen(
            meeting,
            kontext.membership,
            titel=titel,
            teil=inhalt.get("visibility", "public"),
            eltern_id=str(inhalt.get("parent", "")),
            beschreibung=str(inhalt.get("description", "")),
        )
    except live.TopNeuError as abgelehnt:
        if abgelehnt.status == 403:
            raise verwehrt(abgelehnt.meldung) from None
        raise CommandError.rule(abgelehnt.meldung) from None
    return kontext.quittung(neu, number=neu.number)


@befehl(TOP_VERSCHIEBEN, recht=ANSEHEN)
def top_verschieben(kontext: Kontext) -> HandlerResult:
    """
    TOP in der laufenden Sitzung verschieben (Issue #1436, ``sitzung.top_verschieben``): nach oben, nach unten oder in
    den anderen Teil. Wurde die Sitzung inzwischen beendet oder ihr Protokoll genehmigt, bleibt alles (409).
    """
    from apps.work.faction import sitzung as live

    meeting = sitzung(kontext)
    _laeuft(meeting)
    if not live.darf_top_verschieben(kontext.membership, meeting):
        raise verwehrt()
    item = _top(kontext, meeting)
    try:
        live.top_verschieben(meeting, kontext.membership, item, kontext.inhalt["direction"])
    except live.TopVerschiebenError as abgelehnt:
        if abgelehnt.status == 403:
            raise verwehrt(abgelehnt.meldung) from None
        if abgelehnt.status == 409:
            raise CommandError.of(409, "nicht-mehr-aenderbar", abgelehnt.meldung) from None
        raise CommandError.rule(abgelehnt.meldung, "direction") from None
    item.refresh_from_db(fields=["number"])
    return kontext.quittung(item, number=item.number)
