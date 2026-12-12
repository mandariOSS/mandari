# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fraktionssitzungen als Befehle (Issue #1590, Befehlsschicht #1588): Status, Angaben, Einladung, Protokoll, Teilnahme.

Die Views der Sitzung (``apps/work/faction/views/actions.py``) lesen nur das Formular; geprüft und geschrieben wird hier,
mit den bestehenden Diensten (``agenda``, ``deletion``, ``invitations``, ``vorbereiten``, ``zuruecknehmen``,
``ProtocolApprovalService``). Sitzungen, die das Mitglied nicht sehen darf (Art der Sitzung), sind 404. Das
Änderungsprotokoll schreiben die Model-Signale von ``apps.work.faction.audit`` mit der Mitgliedschaft des Befehls.

- **Status:** ``work.factionmeeting.start``, ``.end``, ``.undo_start`` (Recht „Fraktionssitzung starten/beenden“),
  ``.cancel`` und ``.change_status`` (Ersteller:in der Sitzung oder „vollständig verwalten“), ``.delete`` (Recht
  „Fraktionssitzungen löschen“, mit Datum oder Titel als Bestätigung).
- **Anlegen und Angaben:** ``work.factionmeeting.create`` (Recht „Fraktionssitzungen erstellen“, wie beim Planen von
  Hand über ``anlegen.neue_sitzung``), ``work.factionmeeting.update``: nur die genannten Felder ändern sich.
- **Einladung:** ``.invite``, ``.acknowledge_agenda_change``, ``.remind_open`` (Recht „Einladungen versenden“) und
  ``.release_invitations`` (Vorstand und Vorsitz).
- **Protokoll und Teilnahme:** ``.approve_protocol`` (Recht „Protokolle freigeben“), ``.confirm_attendance``
  (Vorstand und Vorsitz), dazu ``work.factionattendance.respond``, ``.check_in``, ``.check_out``,
  ``.change_participation`` und ``.add`` (Gäste in der laufenden Sitzung auch durch die Schriftführung).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Final, cast

from django.utils import timezone

from apps.common import local_time
from hub.commands import CommandError, HandlerResult

from . import Kontext, befehl

ANLEGEN: Final = "work.factionmeeting.create"
STARTEN: Final = "work.factionmeeting.start"
BEENDEN: Final = "work.factionmeeting.end"
START_ZURUECKNEHMEN: Final = "work.factionmeeting.undo_start"
ABSAGEN: Final = "work.factionmeeting.cancel"
STATUS_AENDERN: Final = "work.factionmeeting.change_status"
LOESCHEN: Final = "work.factionmeeting.delete"
AENDERN: Final = "work.factionmeeting.update"
EINLADEN: Final = "work.factionmeeting.invite"
AENDERUNG_UEBERNEHMEN: Final = "work.factionmeeting.acknowledge_agenda_change"
OFFENE_ERINNERN: Final = "work.factionmeeting.remind_open"
VERSAND_FREIGEBEN: Final = "work.factionmeeting.release_invitations"
PROTOKOLL_GENEHMIGEN: Final = "work.factionmeeting.approve_protocol"
TEILNAHMEN_BESTAETIGEN: Final = "work.factionmeeting.confirm_attendance"
ANTWORTEN: Final = "work.factionattendance.respond"
EINCHECKEN: Final = "work.factionattendance.check_in"
AUSCHECKEN: Final = "work.factionattendance.check_out"
TEILNAHMEART: Final = "work.factionattendance.change_participation"
TEILNAHME_HINZUFUEGEN: Final = "work.factionattendance.add"

#: Zugang zu einer Fraktionssitzung; was darüber hinaus gilt, prüft die Fachfunktion
ANSEHEN: Final = "faction.view_public"

SITZUNG_UNBEKANNT: Final = "Die Sitzung ist nicht bekannt."
TEILNAHME_UNBEKANNT: Final = "Keine Einladung gefunden"
KEIN_RECHT: Final = "Keine Berechtigung."
LAEUFT_NICHT: Final = "Die Sitzung läuft nicht."
START_NICHT_ZURUECK: Final = (
    "Der Start lässt sich nicht mehr zurücknehmen: Die Sitzung hat nicht begonnen, die Anwesenheit ist bestätigt, das "
    "Protokoll genehmigt oder verschickt, oder in ihr wurde ein anderes Protokoll genehmigt."
)
SCHON_ABGESAGT: Final = "Die Sitzung ist bereits abgesagt."
ABGESCHLOSSEN: Final = "Eine abgeschlossene Sitzung lässt sich nicht mehr absagen."
UHRZEIT_ENDE: Final = "Ungültige Uhrzeit für das Ende."
UHRZEIT_BEGINN: Final = "Ungültiger Tag oder ungültige Uhrzeit für den Beginn."
ENDE_VOR_BEGINN: Final = "Das Ende muss nach dem Beginn liegen."
VIDEOLINK_UNGUELTIG: Final = "Bitte einen gültigen Videolink angeben (https://…)."
NICHT_BEENDET: Final = "Das Protokoll lässt sich nicht genehmigen: Die Sitzung ist nicht beendet."
ERST_NACH_ENDE: Final = "Teilnahmen können erst nach Sitzungsende bestätigt werden."
SCHON_BESTAETIGT: Final = "Teilnahmen sind bereits bestätigt."
GAST_NAME_FEHLT: Final = "Bitte einen Namen für den Gast angeben."
MITGLIED_FEHLT: Final = "Bitte ein Mitglied auswählen."
SCHON_IN_LISTE: Final = "Das Mitglied ist bereits in der Teilnehmerliste."
MITGLIED_UNBEKANNT: Final = "Das Mitglied ist nicht bekannt."
FREIGABE_NICHT_MOEGLICH: Final = "Freigabe nicht möglich (bereits freigegeben oder versendet)."
#: Meldungen beim Anlegen, wie bisher im Dialog „Neue Sitzung“
DATUM_FEHLT: Final = "Datum ist erforderlich."
TITEL_FEHLT: Final = "Titel ist erforderlich."
DATUM_UNGUELTIG: Final = "Ungültiges Datum oder Uhrzeit."

#: Status, in denen die Sitzung vor dem Beginn steht (Starten möglich)
VOR_BEGINN: Final = ("planned", "invited")
#: Neue Teilnahmen vor der Sitzung sind eingeladen, sonst anwesend (Issue #1288)
VOR_DER_SITZUNG: Final = ("draft", "planned", "invited")


# =============================================================================
# Hilfen
# =============================================================================


def sitzung(kontext: Kontext, *, sperren: bool = False, feld: str = "meeting") -> Any:
    """Sitzung der Organisation, die das Mitglied sehen darf (Art der Sitzung), sonst 404."""
    from apps.work.faction.models import FactionMeeting
    from apps.work.faction.sitzungsarten import darf_sehen

    meeting = kontext.hole(
        FactionMeeting.objects.select_related("meeting_type"),
        kontext.inhalt[feld],
        meldung=SITZUNG_UNBEKANNT,
        sperren=sperren,
    )
    if not darf_sehen(kontext.membership, meeting):
        raise CommandError.of(404, "nicht-gefunden", SITZUNG_UNBEKANNT)
    return meeting


def verwehrt(meldung: str = KEIN_RECHT) -> CommandError:
    return CommandError.of(403, "keine-berechtigung", meldung)


def verwaltet(kontext: Kontext, meeting: Any) -> bool:
    """Ersteller:in der Sitzung oder „vollständig verwalten“ (Status- und Verwaltungsaktionen)."""
    return bool(meeting.created_by_id == kontext.membership.pk or kontext.darf("faction.manage"))


def _pruefe_zurueck(meeting: Any, status: str) -> None:
    """Zurück vor den Beginn nur, solange Anwesenheit und Protokoll nicht endgültig sind (wie „Start zurücknehmen“)."""
    zurueck = meeting.status in ("ongoing", "completed") and status in VOR_DER_SITZUNG
    if zurueck and (meeting.attendance_confirmed_at is not None or meeting.protocol_approved):
        raise CommandError.of(409, "nicht-zuruecknehmbar", START_NICHT_ZURUECK)


def _speichern(meeting: Any, *felder: str) -> None:
    """
    Nur die Felder der Aktion schreiben. Ein Speichern aller Spalten schriebe einen älteren Stand zurück und nähme eine
    Protokollgenehmigung, die inzwischen erteilt wurde, wieder weg (Issue #63: Die Genehmigung ist endgültig).
    """
    meeting.save(update_fields=[*felder, "updated_at"])


# =============================================================================
# Status
# =============================================================================


@befehl(STARTEN, recht="faction.start")
def starten(kontext: Kontext) -> HandlerResult:
    """Sitzung beginnen; der tatsächliche Beginn steht in der Sitzungsansicht („Läuft seit …“, Issue #874)."""
    meeting = sitzung(kontext, sperren=True)
    if meeting.status in VOR_BEGINN:
        meeting.status = "ongoing"
        meeting.started_at = timezone.now()
        _speichern(meeting, "status", "started_at")
    return kontext.quittung(meeting, status=meeting.status)


@befehl(BEENDEN, recht="faction.start")
def beenden(kontext: Kontext) -> HandlerResult:
    """
    Laufende Sitzung beenden. Unter der Sperre der Sitzung und mit dem Stand der Datenbank: Nach einem gleichzeitigen
    „Start zurücknehmen“ (Issue #1566) steht sie vor dem Beginn, dann gibt es nichts zu beenden.
    """
    meeting = sitzung(kontext, sperren=True)
    if meeting.status == "ongoing":
        meeting.status = "completed"
        meeting.end = timezone.now()
        _speichern(meeting, "status", "end")
    elif meeting.status != "completed":
        raise CommandError.of(409, "laeuft-nicht", LAEUFT_NICHT)
    return kontext.quittung(meeting, status=meeting.status)


@befehl(START_ZURUECKNEHMEN, recht="faction.start")
def start_zuruecknehmen(kontext: Kontext) -> HandlerResult:
    """Versehentlichen Start zurücknehmen: Die Sitzung steht wieder vor dem Beginn (``apps.work.faction.zuruecknehmen``)."""
    from apps.work.faction import zuruecknehmen

    meeting = sitzung(kontext)
    if not zuruecknehmen.zuruecknehmen(meeting):
        raise CommandError.of(409, "nicht-zuruecknehmbar", START_NICHT_ZURUECK)
    return kontext.quittung(meeting)


@befehl(ABSAGEN, recht=ANSEHEN)
def absagen(kontext: Kontext) -> HandlerResult:
    """Sitzung absagen; abgeschlossene oder schon abgesagte bleiben, wie sie sind."""
    meeting = sitzung(kontext, sperren=True)
    if not verwaltet(kontext, meeting):
        raise verwehrt()
    if meeting.status == "cancelled":
        raise CommandError.of(409, "schon-abgesagt", SCHON_ABGESAGT)
    if meeting.status == "completed":
        raise CommandError.of(409, "abgeschlossen", ABGESCHLOSSEN)
    meeting.status = "cancelled"
    _speichern(meeting, "status")
    return kontext.quittung(meeting, status="cancelled")


@befehl(STATUS_AENDERN, recht=ANSEHEN)
def status_aendern(kontext: Kontext) -> HandlerResult:
    """Status setzen; laufend und abgeschlossen verlangen zusätzlich „Fraktionssitzung starten/beenden“."""
    meeting = sitzung(kontext, sperren=True)
    if not verwaltet(kontext, meeting):
        raise verwehrt("Keine Berechtigung zum Ändern des Status.")
    status = kontext.inhalt.get("status")
    if not status:
        return kontext.quittung(meeting, status=meeting.status)
    if status in ("ongoing", "completed") and not kontext.darf("faction.start"):
        raise verwehrt("Keine Berechtigung zum Starten oder Beenden.")
    _pruefe_zurueck(meeting, status)
    if status == "ongoing" and meeting.status != "ongoing" and meeting.started_at is None:
        meeting.started_at = timezone.now()
    meeting.status = status
    _speichern(meeting, "status", "started_at")
    return kontext.quittung(meeting, status=status)


@befehl(LOESCHEN, recht=ANSEHEN)
def loeschen(kontext: Kontext) -> HandlerResult:
    """Sitzung endgültig löschen, nur mit „Fraktionssitzungen löschen“ und Datum oder Titel als Eingabe (Issue #897)."""
    from apps.work.faction import deletion

    meeting = sitzung(kontext, sperren=True)
    quittung = kontext.quittung(meeting)
    try:
        deletion.delete_meeting(
            meeting,
            kontext.membership,
            str(kontext.inhalt.get("confirmation", "")),
            reason=str(kontext.inhalt.get("reason", "")),
        )
    except deletion.DeletionNotAllowedError:
        raise verwehrt(deletion.NOT_ALLOWED) from None
    except deletion.DeletionNotConfirmedError:
        raise CommandError.rule(deletion.NOT_CONFIRMED_MEETING, "confirmation") from None
    except deletion.DeletionBlockedError:
        raise CommandError.of(409, "loeschen-gesperrt", deletion.BLOCKED) from None
    return quittung


# =============================================================================
# Anlegen und Angaben
# =============================================================================


@befehl(ANLEGEN, recht="faction.create")
def anlegen(kontext: Kontext) -> HandlerResult:
    """
    Sitzung von Hand anlegen (Dialog „Neue Sitzung“) in der Standardart, mit Teilnehmenden, Genehmigungs-TOP und
    Standard-Tagesordnung wie bei jeder von Hand angelegten Sitzung (``anlegen.neue_sitzung``, Issues #872, #1231).
    Tag der Zeitumstellung (Issue #974): doppelte Stunde → erste Uhrzeit, fehlende Stunde → Ablehnung mit dem Satz.
    """
    from apps.work.faction import services as faction_services
    from apps.work.faction.anlegen import neue_sitzung
    from apps.work.faction.views._helpers import VIDEO_LINK_MAX_LENGTH, VIDEO_LINK_TOO_LONG

    inhalt = kontext.inhalt
    if not inhalt.get("start_date"):
        raise CommandError.rule(DATUM_FEHLT, "start_date")
    titel = str(inhalt["title"]).strip()
    if not titel:
        raise CommandError.rule(TITEL_FEHLT, "title")
    try:
        beginn = datetime.strptime(f"{inhalt['start_date']} {inhalt.get('start_time', '18:00')}", "%Y-%m-%d %H:%M")
    except ValueError:
        raise CommandError.rule(DATUM_UNGUELTIG, "start_time") from None
    try:
        beginn = local_time.aware(beginn)
    except local_time.NonexistentLocalTimeError as exc:
        raise CommandError.rule(str(exc), "start_time") from None
    # Videolink (Issue #872) gleich beim Planen, nur als http(s)-Adresse; ein Link macht die Sitzung online
    link = str(inhalt.get("video_link", "")).strip()
    if len(link) > VIDEO_LINK_MAX_LENGTH:
        raise CommandError.rule(VIDEO_LINK_TOO_LONG, "video_link")
    if link and not faction_services.safe_link_url(link):
        raise CommandError.rule(VIDEOLINK_UNGUELTIG, "video_link")
    meeting = neue_sitzung(
        kontext.organization,
        kontext.membership,
        title=titel,
        start=beginn,
        location=str(inhalt.get("location", "")).strip(),
        is_virtual=bool(inhalt.get("is_virtual")),
        video_link=link,
        description=str(inhalt.get("description", "")),
        status=inhalt.get("status", "planned"),
        rsvp_enabled=bool(inhalt.get("rsvp_enabled")),
        standard_agenda=inhalt.get("standard_agenda", True),
    )
    return kontext.quittung(meeting)


@befehl(AENDERN, recht=ANSEHEN)
def aendern(kontext: Kontext) -> HandlerResult:
    """
    Titel, Beschreibung, Beginn, Ende, Ort, online, Videolink, Zu- und Absagen und Status ändern; nur die genannten
    Felder ändern sich. Wer die Sitzung verwaltet, solange sie offen ist (``agenda.editable_by``).
    """
    from apps.work.faction import agenda
    from apps.work.faction import services as faction_services
    from apps.work.faction.views._helpers import VIDEO_LINK_MAX_LENGTH, VIDEO_LINK_TOO_LONG

    meeting = sitzung(kontext, sperren=True)
    if not agenda.editable_by(meeting, kontext.membership):
        raise verwehrt()
    inhalt = kontext.inhalt
    felder: list[str] = []
    for feld in ("title", "description", "location", "is_virtual", "rsvp_enabled"):
        if feld in inhalt:
            setattr(meeting, feld, inhalt[feld])
            felder.append(feld)
    if "start_date" in inhalt:
        meeting.start = _beginn(inhalt["start_date"], inhalt.get("start_time") or "18:00", meeting.start)
        felder.append("start")
    if "end_time" in inhalt:
        meeting.end = _ende(meeting, inhalt["end_time"])
        felder.append("end")
    if "video_link" in inhalt:
        link = str(inhalt["video_link"]).strip() if meeting.is_virtual else ""
        if len(link) > VIDEO_LINK_MAX_LENGTH:
            raise CommandError.rule(VIDEO_LINK_TOO_LONG, "video_link")
        # Nur http(s)-Adressen, wie beim Anlegen (Issue #872): kein javascript: oder data: im Link der Seite
        if link and not faction_services.safe_link_url(link):
            raise CommandError.rule(VIDEOLINK_UNGUELTIG, "video_link")
        meeting.video_link = link
        felder.append("video_link")
    # Starten und Beenden verlangen „starten/beenden“; ohne das Recht bleibt der Status, wie er ist
    status = inhalt.get("status")
    if status and (status not in ("ongoing", "completed") or kontext.darf("faction.start")):
        _pruefe_zurueck(meeting, status)
        meeting.status = status
        felder.append("status")
    if felder:
        _speichern(meeting, *felder)
    return kontext.quittung(meeting)


def _beginn(tag: str, uhrzeit: str, bisher: datetime) -> datetime:
    """
    Beginn aus Tag und Uhrzeit. Tag der Zeitumstellung (Issue #974): doppelte Stunde → erste Uhrzeit, es sei denn, die
    Sitzung steht schon auf dieser Uhrzeit; fehlende Stunde → Ablehnung mit dem Satz für die Seite.
    """
    try:
        beginn = datetime.combine(date.fromisoformat(tag), datetime.strptime(uhrzeit, "%H:%M").time())
    except ValueError:
        raise CommandError.rule(UHRZEIT_BEGINN, "start_time") from None
    try:
        return cast(datetime, local_time.keep_stored(local_time.aware(beginn), bisher))
    except local_time.NonexistentLocalTimeError as exc:
        raise CommandError.rule(str(exc), "start_time") from None


def _ende(meeting: Any, uhrzeit: str | None) -> datetime | None:
    """Ende (Issue #1071) am Tag des Beginns; leer heißt ohne Ende."""
    if not uhrzeit:
        return None
    try:
        ende = datetime.strptime(f"{timezone.localtime(meeting.start):%Y-%m-%d} {uhrzeit}", "%Y-%m-%d %H:%M")
    except ValueError:
        raise CommandError.rule(UHRZEIT_ENDE, "end_time") from None
    try:
        ende_aware = local_time.aware(ende)
    except local_time.NonexistentLocalTimeError as exc:
        raise CommandError.rule(str(exc), "end_time") from None
    if ende_aware <= meeting.start:
        raise CommandError.rule(ENDE_VOR_BEGINN, "end_time")
    return ende_aware


# =============================================================================
# Einladung
# =============================================================================


@befehl(EINLADEN, recht="faction.invite")
def einladen(kontext: Kontext) -> HandlerResult:
    """
    Einladung versenden (Issue #62): beim ersten Mal genau einmal, auch wenn der Einladungslauf gleichzeitig versendet
    (Issue #871); danach als Aktualisierung mit erhöhter ICS-SEQUENCE. Die Quittung nennt versendete und nicht
    versendete Einladungen (``versendet`` ist ``null``, wenn gerade schon versendet wurde). Mit
    ``WORK_NOTIFICATION_SUBSCRIPTION=aktiv`` versendet das Abonnement ``benachrichtigung`` im Worker (Issue #529):
    ``im_hintergrund`` ist dann wahr, ``versendet`` ``null``; das Ergebnis steht danach je Person im Versandergebnis.
    """
    from apps.work.faction import services as faction_services
    from apps.work.faction.invitations import IM_HINTERGRUND, dispatch_invitations, dispatch_invitations_once

    meeting = sitzung(kontext)
    aktualisierung = bool(meeting.invitation_sent)
    if aktualisierung:
        meeting.invitation_sequence += 1
        meeting.invitation_updated_at = timezone.now()
        meeting.save(update_fields=["invitation_sequence", "invitation_updated_at"])
        versendet: int | None = dispatch_invitations(
            meeting, update=True, actor=kontext.membership, aus_der_anfrage=True
        )
    else:
        versendet = dispatch_invitations_once(meeting, actor=kontext.membership, aus_der_anfrage=True)
    if versendet == IM_HINTERGRUND:
        return kontext.quittung(meeting, aktualisierung=aktualisierung, versendet=None, nicht=0, im_hintergrund=True)
    nicht = faction_services.not_sent_invitation_count(meeting, update=aktualisierung)
    return kontext.quittung(meeting, aktualisierung=aktualisierung, versendet=versendet, nicht=nicht)


@befehl(AENDERUNG_UEBERNEHMEN, recht="faction.invite")
def aenderung_uebernehmen(kontext: Kontext) -> HandlerResult:
    """
    „Ohne Aktualisierung übernehmen“ (Issue #1285): Änderungen der Tagesordnung nach dem Versand gelten ohne E-Mail als
    erledigt, bis zur nächsten Änderung. Vor dem Versand oder nach dem Beginn ändert sich nichts (``uebernommen``).
    """
    meeting = sitzung(kontext, sperren=True)
    if not meeting.invitation_sent or meeting.status not in VOR_BEGINN:
        return kontext.quittung(meeting, uebernommen=False)
    meeting.agenda_change_acknowledged_at = timezone.now()
    meeting.save(update_fields=["agenda_change_acknowledged_at"])
    return kontext.quittung(meeting, uebernommen=True)


@befehl(OFFENE_ERINNERN, recht="faction.invite")
def offene_erinnern(kontext: Kontext) -> HandlerResult:
    """
    Erinnerung an alle Eingeladenen ohne Rückmeldung, höchstens einmal je Sperrfrist (``vorbereiten.offene_erinnern``).
    Mit ``WORK_NOTIFICATION_SUBSCRIPTION=aktiv`` versendet das Abonnement ``benachrichtigung`` im Worker (Issue #529):
    ``im_hintergrund`` ist dann wahr, ``versendet`` und ``nicht`` sind ``null``.
    """
    from apps.work.faction import vorbereiten

    meeting = sitzung(kontext)
    try:
        ergebnis = vorbereiten.offene_erinnern(meeting, actor=kontext.membership)
    except vorbereiten.ErinnernNichtMoeglichError as exc:
        raise CommandError.of(409, "erinnern-nicht-moeglich", str(exc)) from None
    if ergebnis is None:
        return kontext.quittung(meeting, versendet=None, nicht=None, im_hintergrund=True)
    ok, nicht = ergebnis
    return kontext.quittung(meeting, versendet=ok, nicht=nicht)


@befehl(VERSAND_FREIGEBEN, recht=ANSEHEN)
def versand_freigeben(kontext: Kontext) -> HandlerResult:
    """
    Einladungsversand freigeben (Freigabe-Modus, Issue #62): Vorstand und Vorsitz, auch der stellvertretende Vorsitz
    ohne formale Delegation. Die Quittung sagt, ob die Einladungen schon versendet sind. Mit
    ``WORK_NOTIFICATION_SUBSCRIPTION=aktiv`` versendet das Abonnement ``benachrichtigung`` im Worker (Issue #529):
    ``im_hintergrund`` ist dann wahr und ``versendet`` falsch, der Versand ist gestartet; das Ergebnis steht danach je
    Person im Versandergebnis.
    """
    from apps.work.faction.invitations import FREIGEGEBEN_IM_HINTERGRUND, can_release_invitations, release_invitations

    if not can_release_invitations(kontext.membership):
        raise verwehrt("Keine Berechtigung zur Freigabe des Einladungsversands.")
    meeting = sitzung(kontext)
    ergebnis = release_invitations(meeting, kontext.membership)
    if ergebnis is None:
        raise CommandError.of(409, "freigabe-nicht-moeglich", FREIGABE_NICHT_MOEGLICH)
    meeting.refresh_from_db()
    if ergebnis == FREIGEGEBEN_IM_HINTERGRUND:
        return kontext.quittung(meeting, versendet=False, im_hintergrund=True)
    return kontext.quittung(meeting, versendet=bool(meeting.invitation_sent))


# =============================================================================
# Protokoll und Teilnahmen bestätigen
# =============================================================================


@befehl(PROTOKOLL_GENEHMIGEN, recht="protocols.approve")
def protokoll_genehmigen(kontext: Kontext) -> HandlerResult:
    """
    Protokoll einer beendeten Sitzung genehmigen; setzt neben dem Schalter auch den Status „genehmigt“ (die
    öffentlichen Ansichten filtern auf den Status). Schon genehmigt: nichts zu tun.
    """
    from apps.work.faction.models import FactionMeeting
    from apps.work.faction.services import ProtocolApprovalService

    meeting = sitzung(kontext)
    if meeting.status == "completed" and not meeting.protocol_approved:
        genehmigt = cast(Any, ProtocolApprovalService).approve_protocol(
            meeting, approved_in_meeting=None, approved_by=kontext.membership
        )
        # Abgelehnt, ohne dass jemand anderes genehmigt hat: Die Sitzung steht inzwischen vor dem Beginn
        if not genehmigt and not FactionMeeting.objects.filter(pk=meeting.pk, protocol_approved=True).exists():
            raise CommandError.of(409, "nicht-beendet", NICHT_BEENDET)
    return kontext.quittung(meeting)


@befehl(TEILNAHMEN_BESTAETIGEN, recht=ANSEHEN)
def teilnahmen_bestaetigen(kontext: Kontext) -> HandlerResult:
    """
    Teilnahmen final bestätigen (Issue #67), nach der Sitzung durch Vorstand oder Vorsitz. Setzt Zeitpunkt und
    Bestätigende an Sitzung und allen Teilnahmen; danach sind Änderungen der Teilnahme gesperrt. Unter der Sperre der
    Sitzung: Ein gleichzeitiges „Start zurücknehmen“ (Issue #1566) hinterlässt keine bestätigte Sitzung vor dem Beginn.
    """
    from apps.work.faction.invitations import can_confirm_attendance

    if not can_confirm_attendance(kontext.membership):
        raise verwehrt("Nur Vorstand/Vorsitz können Teilnahmen bestätigen.")
    meeting = sitzung(kontext, sperren=True)
    if meeting.status != "completed":
        raise CommandError.of(409, "nicht-beendet", ERST_NACH_ENDE)
    if meeting.attendance_confirmed_at is not None:
        raise CommandError.of(409, "schon-bestaetigt", SCHON_BESTAETIGT)
    jetzt = timezone.now()
    for teilnahme in meeting.attendances.all():
        teilnahme.confirmed_final_at = jetzt
        teilnahme.confirmed_final_by = kontext.membership
        teilnahme.save(update_fields=["confirmed_final_at", "confirmed_final_by", "updated_at"])
    meeting.attendance_confirmed_at = jetzt
    meeting.attendance_confirmed_by = kontext.membership
    meeting.save(update_fields=["attendance_confirmed_at", "attendance_confirmed_by", "updated_at"])
    return kontext.quittung(meeting)


# =============================================================================
# Teilnahme
# =============================================================================


def _offen(meeting: Any) -> None:
    """Nach der finalen Bestätigung (Issue #67) sind Änderungen der Teilnahme gesperrt."""
    if meeting.attendance_confirmed_at is not None:
        raise verwehrt("Die Teilnahmen sind bereits bestätigt.")


def _teilnahme(kontext: Kontext, meeting: Any) -> Any:
    """Teilnahme über ``attendance`` (auch Gäste) oder ``membership`` (bisheriger Weg); keine Angabe: ``None``."""
    inhalt = kontext.inhalt
    if inhalt.get("attendance"):
        return meeting.attendances.select_for_update(of=("self",)).filter(pk=inhalt["attendance"]).first()
    if inhalt.get("membership"):
        return meeting.attendances.select_for_update(of=("self",)).filter(membership_id=inhalt["membership"]).first()
    return None


@befehl(ANTWORTEN, recht=ANSEHEN)
def antworten(kontext: Kontext) -> HandlerResult:
    """Zu- oder Absage zur eigenen Einladung, nur mit eingeschalteten Zu- und Absagen (Issue #871) und vor der Bestätigung."""
    # Unter der Sperre der Sitzung: Eine gleichzeitige Bestätigung der Teilnahmen ist endgültig (Issue #67)
    meeting = sitzung(kontext, sperren=True)
    if meeting.attendance_confirmed_at is not None or not meeting.rsvp_enabled:
        raise verwehrt()
    teilnahme = meeting.attendances.select_for_update(of=("self",)).filter(membership=kontext.membership).first()
    if teilnahme is None:
        raise CommandError.of(404, "nicht-gefunden", TEILNAHME_UNBEKANNT)
    teilnahme.status = kontext.inhalt["status"]
    teilnahme.response_message = str(kontext.inhalt.get("response_message", ""))
    teilnahme.responded_at = timezone.now()
    teilnahme.save()
    return kontext.quittung(teilnahme, status=teilnahme.status)


@befehl(EINCHECKEN, recht="faction.manage")
def einchecken(kontext: Kontext) -> HandlerResult:
    """Anwesend eintragen, optional mit Teilnahmeart (Issue #67); ohne passende Teilnahme ändert sich nichts."""
    meeting = sitzung(kontext)
    _offen(meeting)
    teilnahme = _teilnahme(kontext, meeting)
    if teilnahme is None:
        return kontext.quittung(meeting)
    teilnahme.status = "present"
    teilnahme.checked_in_at = timezone.now()
    if kontext.inhalt.get("participation_type"):
        teilnahme.participation_type = kontext.inhalt["participation_type"]
    teilnahme.save()
    return kontext.quittung(teilnahme, status="present")


@befehl(AUSCHECKEN, recht="faction.manage")
def auschecken(kontext: Kontext) -> HandlerResult:
    """Gehen eintragen; ohne passende Teilnahme ändert sich nichts."""
    meeting = sitzung(kontext)
    _offen(meeting)
    teilnahme = _teilnahme(kontext, meeting)
    if teilnahme is None:
        return kontext.quittung(meeting)
    teilnahme.checked_out_at = timezone.now()
    teilnahme.save()
    return kontext.quittung(teilnahme)


@befehl(TEILNAHMEART, recht="faction.manage")
def teilnahmeart(kontext: Kontext) -> HandlerResult:
    """Teilnahmeart je Person: vor Ort oder online (Issue #67); ohne passende Teilnahme ändert sich nichts."""
    meeting = sitzung(kontext)
    _offen(meeting)
    teilnahme = _teilnahme(kontext, meeting)
    if teilnahme is None or not kontext.inhalt.get("participation_type"):
        return kontext.quittung(meeting)
    teilnahme.participation_type = kontext.inhalt["participation_type"]
    teilnahme.save(update_fields=["participation_type", "updated_at"])
    return kontext.quittung(teilnahme)


@befehl(TEILNAHME_HINZUFUEGEN, recht=ANSEHEN)
def teilnahme_hinzufuegen(kontext: Kontext) -> HandlerResult:
    """
    Gast oder Mitglied in die Teilnehmerliste aufnehmen. Vor der Sitzung eingeladen, nicht anwesend (Issue #1288);
    ist schon eingeladen, schickt der Einladungslauf Mitgliedern ihre Einladung. Während und nach der Sitzung anwesend.
    Mit „vollständig verwalten“; Gäste in der laufenden Sitzung trägt auch die Schriftführung ein, die dort die
    Anwesenheit pflegt (``sitzung.darf_anwesenheit_pflegen``, Sitzungsansicht Issue #874).
    """
    from apps.tenants.models import Membership
    from apps.work.faction import sitzung as live
    from apps.work.faction.models import FactionAttendance

    meeting = sitzung(kontext, sperren=True)
    inhalt = kontext.inhalt
    gast = inhalt["attendee_type"] == "guest"
    if not (kontext.darf("faction.manage") or (gast and live.darf_anwesenheit_pflegen(kontext.membership, meeting))):
        raise verwehrt()
    _offen(meeting)
    status = inhalt.get("status") or ("invited" if meeting.status in VOR_DER_SITZUNG else "present")
    werte: dict[str, Any] = {"meeting": meeting, "status": status}
    if gast:
        name = str(inhalt.get("guest_name", "")).strip()
        if not name:
            raise CommandError.rule(GAST_NAME_FEHLT, "guest_name")
        werte |= {"is_guest": True, "guest_name": name[:200]}  # Höchstlänge wie bisher die Spalte
    else:
        if not inhalt.get("membership"):
            raise CommandError.rule(MITGLIED_FEHLT, "membership")
        mitglied = kontext.hole(Membership, inhalt["membership"], meldung=MITGLIED_UNBEKANNT)
        if FactionAttendance.objects.filter(meeting=meeting, membership=mitglied).exists():
            raise CommandError.of(409, "schon-in-liste", SCHON_IN_LISTE)
        werte |= {"is_guest": False, "membership": mitglied}
    if status == "present":
        werte["checked_in_at"] = timezone.now()
    teilnahme = FactionAttendance.objects.create(**werte)
    return kontext.quittung(teilnahme, status=status)
