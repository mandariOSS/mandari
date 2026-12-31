# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Beratungsfolge als Befehle (Issue #34, Befehlsschicht #1589): Stationen anlegen, ändern, entfernen, verschieben,
terminieren und weiterleiten.

- Stationen planen (``create``, ``update``, ``delete``, ``move``) braucht „Vorlagen bearbeiten“, schon im Entwurf;
  ein Ergebnis von Hand (Station ohne TOP) nur an einer freigegebenen Vorlage, geprüft am gesperrten Stand.
- Terminieren und Weiterleiten legen einen TOP auf der Zielsitzung an und brauchen „Sitzungen bearbeiten“; nur für
  freigegebene Vorlagen (Issue #721), nicht in Sitzungen mit genehmigter Niederschrift. Der TOP übernimmt die
  gespeicherte Sichtbarkeit der Vorlage und gilt nach versandter Ladung als Nachtrag (Issue #26).
- „Vertagt“ schließt eine Station nicht ab (Issue #592): Weiterleiten geht erst mit einem Ergebnis. Terminieren legt
  hinter ihr eine neue Station desselben Gremiums mit einem TOP auf einer anderen Sitzung an; die vertagte Station bleibt
  mit ihrem TOP unverändert (Niederschrift der Sitzung, auch nach der Genehmigung).

Stationen gibt es nur, soweit Vorlage, Zielsitzung und TOP für die Person sichtbar sind (sonst 404). Ereignisse
für die Drehscheibe (Issues #533, #534) entstehen über ``hub_events.track`` im selben Commit; das Prüfprotokoll
schreiben die Signale der Stationen und TOPs.
"""

from __future__ import annotations

from typing import Any, Final

from django.db.models import F

from hub.commands import CommandError, HandlerResult

from .. import hub_events
from ..models import SessionAgendaItem, SessionConsultation, SessionMeeting, SessionOrganization, SessionPaper
from ..services import agenda_service, protocol_lock
from ..visibility import agenda_item_q, meeting_q, meeting_visible, optional, paper_q, paper_visible
from . import Kontext, befehl

ANLEGEN: Final = "session.consultation.create"
AENDERN: Final = "session.consultation.update"
LOESCHEN: Final = "session.consultation.delete"
VERSCHIEBEN: Final = "session.consultation.move"
TERMINIEREN: Final = "session.consultation.schedule"
WEITERLEITEN: Final = "session.consultation.forward"
PLANEN: Final = "edit_papers"
TAGESORDNUNG: Final = "edit_meetings"

UNBEKANNT: Final = "Die Beratungsstation ist nicht bekannt."
VORLAGE_UNBEKANNT: Final = "Die Vorlage ist nicht bekannt."
GREMIUM_FEHLT: Final = "Bitte ein Gremium für die Beratungsstation wählen."
SITZUNG_UNBEKANNT: Final = "Die gewählte Sitzung wurde nicht gefunden."
SITZUNG_FREMD: Final = "Die gewählte Sitzung gehört nicht zum Gremium dieser Station."
SITZUNG_FEST: Final = (
    "Die Zielsitzung kann nicht geändert werden, solange die Station einen Tagesordnungspunkt hat. "
    "Bitte zuerst den TOP entfernen."
)
#: Die Station wurde zwischen Laden und Speichern terminiert, von ihrem TOP gelöst oder entfernt
STATION_GEAENDERT: Final = "Die Beratungsstation hat sich inzwischen geändert. Bitte laden Sie die Seite neu."
VORLAGE_GEAENDERT: Final = "Die Vorlage hat sich inzwischen geändert. Bitte laden Sie die Seite neu."
SCHON_TERMINIERT: Final = "Diese Station hat bereits einen Tagesordnungspunkt."
ZIELSITZUNG_FEHLT: Final = "Bitte zuerst eine Zielsitzung für die Station wählen."
ZIELSITZUNG_VERBORGEN: Final = "Die Zielsitzung dieser Station ist nicht verfügbar."
OHNE_ERGEBNIS: Final = "Weiterleitung erst möglich, wenn das Ergebnis dieser Station vorliegt."
#: Vertagte Station neu terminieren (Issue #592): Sie braucht eine andere Sitzung des Gremiums
NEUE_SITZUNG_FEHLT: Final = "Die Beratung wurde vertagt. Bitte die Sitzung wählen, in der sie erneut beraten wird."
GLEICHE_SITZUNG: Final = "Die Beratung wurde in dieser Sitzung vertagt. Bitte eine andere Sitzung wählen."
SCHON_ERNEUT: Final = "Die vertagte Beratung ist bereits erneut terminiert."
LETZTE_STATION: Final = "Dies ist die letzte Station der Beratungsfolge."

#: Arten von Absagen, die nur einen Hinweis geben (die Oberfläche zeigt sie als Hinweis bzw. Warnung)
HINWEIS: Final = frozenset({"schon-terminiert", "letzte-station"})
WARNUNG: Final = frozenset({"zielsitzung-fehlt"})


@befehl(ANLEGEN, recht=PLANEN, im_bereich=True)
def anlegen(kontext: Kontext) -> HandlerResult:
    """Station am Ende der Beratungsfolge anlegen; Entscheidungs-Stationen sind standardmäßig entscheidend (OParl)."""
    inhalt = kontext.inhalt
    paper = kontext.hole(
        SessionPaper.objects.filter(paper_q(kontext.rechte)), inhalt["paper"], meldung=VORLAGE_UNBEKANNT
    )
    organization = SessionOrganization.objects.filter(pk=inhalt["organization"], tenant=kontext.tenant).first()
    if organization is None:
        raise CommandError.rule(GREMIUM_FEHLT, "organization")
    role = inhalt.get("role", "preliminary")
    meeting = _sitzung(kontext, inhalt.get("meeting"), organization)
    letzte = paper.consultations.order_by("-order").values_list("order", flat=True).first() or 0
    # Drehscheibe (Issue #534): neue Station der Beratungsfolge
    with hub_events.track(kontext.tenant) as tracked:
        tracked.paper(paper)
        station = SessionConsultation.objects.create(
            paper=paper,
            organization=organization,
            meeting=meeting,
            role=role,
            authoritative=bool(inhalt.get("authoritative")) or role == "decision",
            order=letzte + 1,
        )
    return kontext.quittung(station, order=station.order)


@befehl(AENDERN, recht=PLANEN, im_bereich=True)
def aendern(kontext: Kontext) -> HandlerResult:
    """
    Rolle, Zielsitzung, Entscheidungsbefugnis und Ergebnis (nur Stationen ohne TOP) ändern; nur die genannten Felder.

    ``expected_agenda_item`` nennt den TOP, wie der Aufrufer die Station gelesen hat: Weicht der gespeicherte Stand ab,
    galten Zielsitzung und Ergebnis einem anderen Stand (409).
    """
    inhalt = kontext.inhalt
    station = _station(kontext, inhalt["consultation"])
    geladen = station.agenda_item_id
    if "expected_agenda_item" in inhalt and str(inhalt["expected_agenda_item"] or "") != str(geladen or ""):
        raise CommandError.of(409, "station-geaendert", STATION_GEAENDERT)
    paper = station.paper
    if "role" in inhalt:
        station.role = inhalt["role"]
    if "meeting" in inhalt:
        if station.agenda_item_id and str(station.meeting_id or "") != str(inhalt["meeting"] or ""):
            raise CommandError.rule(SITZUNG_FEST, "meeting")
        station.meeting = _sitzung(kontext, inhalt["meeting"], station.organization)
    if "authoritative" in inhalt:
        station.authoritative = bool(inhalt["authoritative"])
    if not geladen:
        # Station ohne TOP: erst die Vorlage sperren und frisch lesen, dann die Station – dieselbe Reihenfolge wie beim
        # Terminieren, sonst warten zwei Befehle an derselben Station aufeinander. Eine Station mit TOP braucht die
        # Vorlage hier nicht: Ihr Ergebnis schreibt der TOP, und dessen Weg sperrt erst die Station, dann die Vorlage.
        paper.refresh_from_db(
            from_queryset=SessionPaper.objects.select_for_update(of=("self",)).select_related("tenant")
        )
    # Ergebnis und TOP-Verweis am gespeicherten Stand der Station: Hat ein zweiter Befehl das Ergebnis inzwischen
    # zurückgenommen, zählt das, nicht der beim Laden gelesene Stand
    gespeichert = (
        SessionConsultation.objects.select_for_update(of=("self",))
        .filter(pk=station.pk)
        .values("result", "agenda_item_id")
        .first()
    )
    if gespeichert is None or gespeichert["agenda_item_id"] != geladen:
        # Mit einem inzwischen angelegten TOP zeigte die Station sonst auf eine andere Sitzung als ihr TOP
        raise CommandError.of(409, "station-geaendert", STATION_GEAENDERT)
    station.result = str(gespeichert["result"])
    ergebnis = inhalt.get("result")
    neu = ergebnis is not None and not geladen and ergebnis != station.result
    if neu and ergebnis != "pending":
        # Ein Ergebnis setzt eine freigegebene Vorlage voraus: „Angenommen“ an der entscheidenden Station kennzeichnet
        # die beschlossene Fassung, unveränderlich und nur einmal je Vorlage. „Ausstehend“ nimmt ein Ergebnis zurück.
        blocker = agenda_service.manual_result_error(paper)
        if blocker:
            raise CommandError.of(409, "nicht-freigegeben", blocker)
    if neu:
        station.result = str(ergebnis)
    # Drehscheibe (Issue #534): Rolle, Zielsitzung, Entscheidungsbefugnis, Ergebnis
    with hub_events.track(kontext.tenant) as tracked:
        tracked.paper(paper)
        station.save()
    return kontext.quittung(station, order=station.order)


@befehl(LOESCHEN, recht=PLANEN, im_bereich=True)
def loeschen(kontext: Kontext) -> HandlerResult:
    """Station entfernen (ein schon angelegter TOP bleibt) und die Lücke in der Reihenfolge schließen."""
    station = _station(kontext, kontext.inhalt["consultation"], sperren=True)
    paper = station.paper
    quittung = kontext.quittung(station, order=station.order)
    # Drehscheibe (Issue #534): entfernte Station, neue Reihenfolge der übrigen
    with hub_events.track(kontext.tenant) as tracked:
        tracked.paper(paper)
        station.delete()
        for index, rest in enumerate(paper.consultations.order_by("order", "created_at"), start=1):
            if rest.order != index:
                rest.order = index
                rest.save(update_fields=["order", "updated_at"])
    return quittung


@befehl(VERSCHIEBEN, recht=PLANEN, im_bereich=True)
def verschieben(kontext: Kontext) -> HandlerResult:
    """Station mit der davor bzw. danach tauschen; am Anfang bzw. Ende bleibt alles, wie es ist."""
    station = _station(kontext, kontext.inhalt["consultation"], sperren=True)
    paper = station.paper
    stationen = list(paper.consultations.order_by("order", "created_at"))
    index = [s.pk for s in stationen].index(station.pk)
    ziel = index - 1 if kontext.inhalt["direction"] == "up" else index + 1
    if ziel < 0 or ziel >= len(stationen):
        return kontext.quittung(station, order=station.order, moved=False)
    andere = stationen[ziel]
    # Drehscheibe (Issue #534): neue Reihenfolge der beiden Stationen
    with hub_events.track(kontext.tenant) as tracked:
        tracked.paper(paper)
        station.order, andere.order = andere.order, station.order
        station.save(update_fields=["order", "updated_at"])
        andere.save(update_fields=["order", "updated_at"])
    return kontext.quittung(station, order=station.order, moved=True)


@befehl(TERMINIEREN, recht="vorlage.terminieren", im_bereich=True)
def terminieren(kontext: Kontext) -> HandlerResult:
    """Station terminieren: TOP auf der Zielsitzung anlegen; ohne Zielsitzung die aus ``meeting``."""
    station = _station(kontext, kontext.inhalt["consultation"])
    return _terminieren(kontext, station, kontext.inhalt.get("meeting"))


@befehl(WEITERLEITEN, recht="vorlage.terminieren", im_bereich=True)
def weiterleiten(kontext: Kontext) -> HandlerResult:
    """Nach dem Ergebnis dieser Station die nächste terminieren; sie braucht eine Zielsitzung."""
    station = _station(kontext, kontext.inhalt["consultation"])
    if not station.is_done:
        raise CommandError.of(409, "ohne-ergebnis", OHNE_ERGEBNIS)
    naechste = (
        station.paper.consultations.filter(order__gt=station.order)
        .select_related("paper", "organization", "meeting")
        .order_by("order", "created_at")
        .first()
    )
    if naechste is None:
        raise CommandError.of(409, "letzte-station", LETZTE_STATION)
    if naechste.agenda_item_id:
        raise CommandError.of(
            409,
            "schon-terminiert",
            f"Station {naechste.order} ({naechste.organization.name}) ist bereits terminiert.",
        )
    if naechste.meeting_id is None:
        raise CommandError.of(
            409,
            "zielsitzung-fehlt",
            f"Bitte zuerst eine Zielsitzung für Station {naechste.order} ({naechste.organization.name}) wählen.",
        )
    return _terminieren(kontext, naechste, None)


def _terminieren(kontext: Kontext, station: SessionConsultation, kennung: Any) -> HandlerResult:
    """
    TOP auf der Zielsitzung anlegen und verknüpfen – nur für freigegebene Vorlagen.

    TOP, Verknüpfung und Status in einem Commit: Nachgelagerte Empfänger (Rückmeldung an die einreichende Fraktion,
    Issue #316) sehen nie einen TOP ohne seine Beratungsstation.
    """
    paper = station.paper
    # Erst die Vorlage sperren, dann den Stand der Station frisch lesen: So laufen alle Terminierungen und Änderungen
    # einer Vorlage nacheinander (``aendern`` sperrt ebenfalls zuerst die Vorlage), zwei gleichzeitige Aufrufe legen
    # keine zwei TOPs an, und die Station selbst bleibt ungesperrt. Ihr Ergebnisweg über den TOP sperrt erst die
    # Station, dann die Vorlage; eine Stationssperre hier könnte mit ihm aufeinander warten (Deadlock).
    list(SessionPaper.objects.select_for_update(of=("self",)).filter(pk=paper.pk).values_list("pk"))
    station.refresh_from_db(fields=["agenda_item", "result", "meeting", "order", "role", "authoritative"])
    # Vertagt (Issue #592): Die vertagte Station bleibt mit ihrem TOP stehen, wie sie in der Niederschrift ihrer Sitzung
    # steht (auch nach der Genehmigung unverändert). Die erneute Beratung wird eine neue Station desselben Gremiums
    # direkt dahinter, mit einem TOP auf einer anderen Sitzung.
    vertagt: SessionConsultation | None = station if station.is_deferred else None
    if station.agenda_item_id and vertagt is None:
        raise CommandError.of(409, "schon-terminiert", SCHON_TERMINIERT)
    if vertagt is not None and vertagt.hat_folgestation():
        raise CommandError.of(409, "schon-terminiert", SCHON_ERNEUT)
    # Nur freigegebene Vorlagen kommen auf die Tagesordnung (Issue #721)
    blocker = agenda_service.scheduling_error(paper)
    if blocker:
        raise CommandError.of(409, "nicht-freigegeben", blocker)
    if vertagt is not None:
        if not kennung:
            raise CommandError.rule(NEUE_SITZUNG_FEHLT, "meeting")
        neue_sitzung = _sitzung(kontext, kennung, vertagt.organization)
        assert neue_sitzung is not None
        if vertagt.agenda_item is not None and neue_sitzung.pk == vertagt.agenda_item.meeting_id:
            raise CommandError.rule(GLEICHE_SITZUNG, "meeting")
        station = SessionConsultation(
            paper=paper,
            organization=vertagt.organization,
            meeting=neue_sitzung,
            role=vertagt.role,
            authoritative=vertagt.authoritative,
            order=vertagt.order + 1,
        )
    meeting = station.meeting
    if meeting is not None and not meeting_visible(kontext.rechte, meeting):
        # Auch beim Weiterleiten: TOPs in nichtöffentlichen Sitzungen nur mit NÖ-Sichtrecht
        raise CommandError.of(409, "sitzung-verborgen", ZIELSITZUNG_VERBORGEN)
    if meeting is None:
        if not kennung:
            raise CommandError.rule(ZIELSITZUNG_FEHLT, "meeting")
        meeting = _sitzung(kontext, kennung, station.organization)
        station.meeting = meeting
    assert meeting is not None
    if protocol_lock.is_locked(meeting.pk):
        # Genehmigte Niederschrift: keine neuen TOPs
        raise CommandError.of(409, "niederschrift-genehmigt", protocol_lock.MESSAGE_AGENDA)
    # Drehscheibe (Issues #533, #534): neuer TOP auf der Zielsitzung, die neue Nummerierung, die terminierte Station
    # und der Stand der Vorlage
    with hub_events.track(kontext.tenant) as tracked:
        # Vorlage sperren und frisch lesen: Status und Ö/NÖ können sich seit dem Laden geändert haben. Der TOP übernimmt
        # die gespeicherte Sichtbarkeit, eine inzwischen zurückgezogene oder für diese Person nicht mehr sichtbare
        # Vorlage wird nicht terminiert, und gespeichert wird nur der Status – nie der früher gelesene Stand der übrigen
        # Felder (eine Ö→NÖ-Entscheidung bliebe sonst nicht bestehen).
        paper.refresh_from_db(
            from_queryset=SessionPaper.objects.select_for_update(of=("self",)).select_related("tenant")
        )
        blocker = agenda_service.scheduling_error(paper)
        if blocker:
            raise CommandError.of(409, "nicht-freigegeben", blocker)
        if not paper_visible(kontext.rechte, paper):
            raise CommandError.of(409, "vorlage-geaendert", VORLAGE_GEAENDERT)
        tracked.paper(paper)
        tracked.agenda(meeting)
        if vertagt is not None:
            # Platz für die neue Station direkt hinter der vertagten; die folgenden rücken nach
            paper.consultations.filter(order__gt=vertagt.order).update(order=F("order") + 1)
        item = SessionAgendaItem.objects.create(
            meeting=meeting,
            number="?",  # wird durch renumber_agenda gesetzt
            # Vor der Nummernvergabe nur der Titel; die Nummer zieht SessionPaper.save nach
            name=agenda_service.paper_item_name(paper),
            order=agenda_service.insertion_order(meeting, is_public=paper.is_public),  # vor den Ende-TOPs
            is_public=paper.is_public,
            is_supplementary=bool(meeting.invitation_sent_at or meeting.meeting_state == "invitation_sent"),
            paper=paper,
        )
        agenda_service.renumber_agenda(meeting)
        station.agenda_item = item
        station.save()
        # Vorlage gilt mit der ersten Terminierung als „Terminiert“
        if paper.status == "approved":
            paper.status = "scheduled"
            paper.save(update_fields=["status", "updated_at"])
    return kontext.quittung(station, agenda_item=str(item.pk), meeting=str(meeting.pk))


def _station(kontext: Kontext, kennung: Any, *, sperren: bool = False) -> SessionConsultation:
    """Station laden: Vorlage, Zielsitzung und TOP nach der Ö/NÖ-Regel, sonst 404."""
    rechte = kontext.rechte
    sichtbar = (
        SessionConsultation.objects.select_related("paper", "organization", "meeting", "agenda_item")
        .filter(paper_q(rechte, "paper__"))
        .filter(optional(meeting_q(rechte, "meeting__"), "meeting"))
        .filter(optional(agenda_item_q(rechte, "agenda_item__"), "agenda_item"))
    )
    station: SessionConsultation = kontext.hole(
        sichtbar, kennung, meldung=UNBEKANNT, sperren=sperren, paper__tenant=kontext.tenant
    )
    return station


def _sitzung(kontext: Kontext, kennung: Any, organization: SessionOrganization) -> SessionMeeting | None:
    """Zielsitzung: im Mandanten, für die Person sichtbar und eine Sitzung des Gremiums (auch gemeinsame, Issue #317)."""
    if not kennung:
        return None
    meeting = SessionMeeting.objects.filter(pk=kennung, tenant=kontext.tenant).visible_to(kontext.rechte).first()
    if meeting is None:
        raise CommandError.rule(SITZUNG_UNBEKANNT, "meeting")
    if organization.id not in meeting.participating_organization_ids:
        raise CommandError.rule(SITZUNG_FREMD, "meeting")
    return meeting
