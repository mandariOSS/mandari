# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Geschäftsgang von Anträgen und Anfragen als Befehle (Issue #1769, Ablauf in ``services/geschaeftsgang_service.py``).

Wer steuert, hat das Recht „Anträge bearbeiten“ oder gehört zum federführenden Amt; Vertretungen im Umfang
„Arbeitsvorrat“ zählen mit und stehen im Prüfprotokoll. Alle anderen Ämter arbeiten nur an ihrer Station:

- ``session.application_station.request`` / ``cancel`` (steuern): Stellungnahme anfordern, gleichzeitig mit den offenen
  Stationen oder danach, und eine Anforderung zurückziehen.
- ``session.application_station.complete`` (Amt der Station, wenn es an der Reihe ist, oder steuern): interne
  Stellungnahme und, davon getrennt, der Satz für die Einreichenden.
- ``session.application_progress.report`` (steuern oder Amt an der Reihe): Zwischenstand mit Wartegrund; den
  voraussichtlichen Termin setzt nur, wer steuert. ``delete`` (steuern) nimmt eine Meldung zurück.
- ``session.application.answer`` (steuern): Antwort als Text oder Dokument mit Datum. Sie beendet die Bearbeitung.
- ``session.response_period.save`` / ``delete`` (Recht „Einstellungen verwalten“): Antwortfristen je Art und Gremium.

Federführendes Amt, einreichendes Gremium und Frist eines Antrags setzt ``session.application.process``
(``antraege.py``). Das Prüfprotokoll nennt Schritt, Amt und Datum, nie Fragen, Stellungnahmen oder Antworten.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Final

from django.db.models import QuerySet
from django.utils import timezone

from hub.commands import CommandError, HandlerResult

from .. import audit
from ..models import (
    SessionApplication,
    SessionApplicationProgress,
    SessionApplicationStation,
    SessionFile,
    SessionOrganization,
    SessionResponsePeriod,
    SessionTenant,
)
from ..rechte.rollen import ist_administration
from ..services import file_service, file_version_service, geschaeftsgang_service
from ..visibility import application_q
from . import Kontext, befehl
from .anlagen import _datei, _lesen, _pruefen

ANFORDERN: Final = "session.application_station.request"
ABGEBEN: Final = "session.application_station.complete"
ZURUECKZIEHEN: Final = "session.application_station.cancel"
ZWISCHENSTAND: Final = "session.application_progress.report"
ZWISCHENSTAND_LOESCHEN: Final = "session.application_progress.delete"
ANTWORTEN: Final = "session.application.answer"
FRIST_SPEICHERN: Final = "session.response_period.save"
FRIST_LOESCHEN: Final = "session.response_period.delete"
RUECKMELDUNG_SPEICHERN: Final = "session.processing_feedback.save"
ZAHLEN_VEROEFFENTLICHEN: Final = "session.processing_statistics.publish"

UNBEKANNT: Final = "Der Antrag ist nicht bekannt."
STATION_UNBEKANNT: Final = "Die Station ist nicht bekannt."
MELDUNG_UNBEKANNT: Final = "Der Zwischenstand ist nicht bekannt."
FRIST_UNBEKANNT: Final = "Die Antwortfrist ist nicht bekannt."
NUR_FEDERFUEHRUNG: Final = "Das können nur das federführende Amt und die Antragsbearbeitung."
NICHT_ZUSTAENDIG: Final = "Ihr Amt ist an diesem Antrag gerade nicht beteiligt."
ABGESCHLOSSEN: Final = "Die Bearbeitung ist abgeschlossen."
AMT_UNBEKANNT: Final = "Das gewählte Amt gibt es in diesem Mandanten nicht, oder es ist nicht aktiv."
AMT_FEDERFUEHREND: Final = "Das federführende Amt bearbeitet den Antrag schon und braucht keine eigene Station."
AMT_SCHON_ANGEFORDERT: Final = "Von diesem Amt ist schon eine Stellungnahme angefordert."
NICHT_DRAN: Final = "Die Station ist erledigt oder noch nicht an der Reihe."
STELLUNGNAHME_FEHLT: Final = "Bitte die Stellungnahme oder das Ergebnis für die Einreichenden eintragen."
MELDUNG_FEHLT: Final = "Bitte einen Zwischenstand, einen Wartegrund oder einen Termin angeben."
TERMIN_VERGANGEN: Final = "Der voraussichtliche Termin liegt in der Vergangenheit."
ANTWORT_FEHLT: Final = "Bitte die Antwort als Text eintragen oder ein Dokument hochladen."
ANTWORT_TAG: Final = "Das Datum der Antwort liegt zwischen dem Eingang des Antrags und heute."


# =============================================================================
# Prüfungen
# =============================================================================


def sichtbare_antraege(kontext: Kontext) -> QuerySet[SessionApplication]:
    """Anträge, die es für die Person gibt: Mit „Anträge sehen“ nur im Geltungsbereich fehlen die übrigen (404)."""
    return SessionApplication.objects.filter(application_q(kontext.rechte))


class _Vorgang:
    """Gesperrter Antrag mit dem, was die handelnde Person daran darf."""

    def __init__(self, kontext: Kontext, kennung: Any) -> None:
        self.kontext = kontext
        self.antrag: SessionApplication = kontext.hole(
            sichtbare_antraege(kontext).select_related("tenant", "lead_department", "origin_organization"),
            kennung,
            meldung=UNBEKANNT,
            sperren=True,
        )
        self.aemter = geschaeftsgang_service.aemter(kontext.session_user) if kontext.session_user else {}
        self.steuert = geschaeftsgang_service.darf_steuern(self.antrag, kontext.rechte, self.aemter)

    def nur_steuernd(self) -> None:
        if not self.steuert:
            raise CommandError.of(403, "keine-berechtigung", NUR_FEDERFUEHRUNG)

    def nur_offen(self) -> None:
        if not self.antrag.is_open:
            raise CommandError.of(409, "abgeschlossen", ABGESCHLOSSEN)

    def vertretung(self, amt_id: Any = None) -> Any:
        """Person, in deren Vertretung gehandelt wird; wer selbst zuständig ist, handelt im eigenen Namen."""
        if geschaeftsgang_service.STEUERN in self.kontext.rechte or ist_administration(self.kontext.session_user):
            return None
        return self.aemter.get(amt_id if amt_id is not None else self.antrag.lead_department_id)

    def bearbeiten(self) -> None:
        """Der Antrag steht mit dem ersten Schritt auf „In Prüfung“."""
        if geschaeftsgang_service.in_bearbeitung(self.antrag, self.kontext.session_user):
            self.antrag.save(update_fields=["status", "received_at", "received_by", "updated_at"])

    def protokoll(self, schritt: str, **angaben: Any) -> None:
        self.kontext.protokoll("update", self.antrag, geschaeftsgang=schritt, **angaben)


def amt(kontext: Kontext, kennung: Any, feld: str) -> SessionOrganization:
    """Aktives Amt des Mandanten, sonst 422 am Feld."""
    gefunden = SessionOrganization.objects.filter(
        pk=kennung, tenant=kontext.tenant, organization_type="department", is_active=True
    ).first()
    if gefunden is None:
        raise CommandError.rule(AMT_UNBEKANNT, feld)
    return gefunden


def tag(wert: Any) -> date | None:
    return date.fromisoformat(str(wert)) if wert else None


def _station(kontext: Kontext) -> tuple[_Vorgang, SessionApplicationStation]:
    kennung = kontext.inhalt["station"]
    station: SessionApplicationStation = kontext.hole(
        SessionApplicationStation.objects.filter(application__in=sichtbare_antraege(kontext)),
        kennung,
        meldung=STATION_UNBEKANNT,
        application__tenant=kontext.tenant,
    )
    # Erst den Antrag sperren, dann die Station: dieselbe Reihenfolge wie beim Anfordern
    vorgang = _Vorgang(kontext, station.application_id)
    station = (
        SessionApplicationStation.objects.select_for_update(of=("self",))
        .select_related("department")
        .get(pk=station.pk)
    )
    return vorgang, station


# =============================================================================
# Stationen
# =============================================================================


@befehl(ANFORDERN, recht=geschaeftsgang_service.SEHEN, im_bereich=True)
def anfordern(kontext: Kontext) -> HandlerResult:
    """Stellungnahme eines oder mehrerer Ämter anfordern; sie arbeiten gleichzeitig."""
    inhalt = kontext.inhalt
    vorgang = _Vorgang(kontext, inhalt["application"])
    vorgang.nur_steuernd()
    vorgang.nur_offen()
    antrag = vorgang.antrag
    aemter = [amt(kontext, kennung, "departments") for kennung in inhalt["departments"]]
    offen = list(antrag.stations.filter(status=SessionApplicationStation.REQUESTED))
    for eines in aemter:
        if eines.pk == antrag.lead_department_id:
            raise CommandError.rule(AMT_FEDERFUEHREND, "departments")
        if any(station.department_id == eines.pk for station in offen):
            raise CommandError.rule(AMT_SCHON_ANGEFORDERT, "departments")
    reihenfolgen = [station.order for station in offen]
    danach = bool(inhalt.get("after_open"))
    reihenfolge = max(reihenfolgen, default=0) + 1 if danach else min(reihenfolgen, default=1)
    frist = tag(inhalt.get("due_on"))
    if frist is not None and frist < timezone.localdate():
        raise CommandError.rule("Die Frist für die Stellungnahme liegt in der Vergangenheit.", "due_on")
    with audit.in_vertretung(vorgang.vertretung()):
        vorgang.bearbeiten()
        stationen = [
            SessionApplicationStation.objects.create(
                application=antrag,
                department=eines,
                order=reihenfolge,
                question=str(inhalt.get("question", "")).strip(),
                due_on=frist,
                requested_by=kontext.session_user,
            )
            for eines in aemter
        ]
        vorgang.protokoll("Stellungnahme angefordert", aemter=", ".join(eines.name for eines in aemter))
    begonnen = geschaeftsgang_service.naechste_starten(antrag)
    geschaeftsgang_service.stationen_mitteilen(antrag, begonnen, kontext.session_user)
    geschaeftsgang_service.melden(antrag, "station_requested")
    return kontext.quittung(antrag, stations=[str(station.pk) for station in stationen], status=antrag.status)


@befehl(ABGEBEN, recht=geschaeftsgang_service.SEHEN, im_bereich=True)
def abgeben(kontext: Kontext) -> HandlerResult:
    """Stellungnahme abgeben: intern für die Federführung, als Ergebnis für die Einreichenden."""
    vorgang, station = _station(kontext)
    if not vorgang.steuert and station.department_id not in vorgang.aemter:
        raise CommandError.of(403, "keine-berechtigung", f"Sie sind „{station.department.name}“ nicht zugeordnet.")
    if station.status != station.REQUESTED or (station.is_waiting and not vorgang.steuert):
        raise CommandError.of(409, "nicht-an-der-reihe", NICHT_DRAN)
    station.opinion = str(kontext.inhalt.get("opinion", "")).strip()
    station.result = str(kontext.inhalt.get("result", "")).strip()
    if not station.opinion and not station.result:
        raise CommandError.rule(STELLUNGNAHME_FEHLT, "opinion")
    station.status = station.GIVEN
    station.completed_at, station.completed_by = timezone.now(), kontext.session_user
    if station.started_at is None:
        station.started_at = station.completed_at
    station.save()
    with audit.in_vertretung(vorgang.vertretung(station.department_id)):
        vorgang.protokoll("Stellungnahme abgegeben", amt=station.department.name)
    antrag = vorgang.antrag
    begonnen = geschaeftsgang_service.naechste_starten(antrag)
    geschaeftsgang_service.stationen_mitteilen(antrag, begonnen, kontext.session_user)
    geschaeftsgang_service.stellungnahme_mitteilen(antrag, station, kontext.session_user)
    geschaeftsgang_service.melden(antrag, "station_completed")
    return kontext.quittung(station, application=str(antrag.pk), status=station.status)


@befehl(ZURUECKZIEHEN, recht=geschaeftsgang_service.SEHEN, im_bereich=True)
def zurueckziehen(kontext: Kontext) -> HandlerResult:
    """Anforderung zurückziehen; die nächste Station ist dann an der Reihe."""
    vorgang, station = _station(kontext)
    vorgang.nur_steuernd()
    if station.status != station.REQUESTED:
        raise CommandError.of(409, "nicht-an-der-reihe", NICHT_DRAN)
    station.status = station.CANCELLED
    station.completed_at, station.completed_by = timezone.now(), kontext.session_user
    station.save()
    with audit.in_vertretung(vorgang.vertretung()):
        vorgang.protokoll("Anforderung zurückgezogen", amt=station.department.name)
    antrag = vorgang.antrag
    begonnen = geschaeftsgang_service.naechste_starten(antrag)
    geschaeftsgang_service.stationen_mitteilen(antrag, begonnen, kontext.session_user)
    geschaeftsgang_service.melden(antrag, "station_cancelled")
    return kontext.quittung(station, application=str(antrag.pk), status=station.status)


# =============================================================================
# Zwischenstand
# =============================================================================


@befehl(ZWISCHENSTAND, recht=geschaeftsgang_service.SEHEN, im_bereich=True)
def zwischenstand(kontext: Kontext) -> HandlerResult:
    """Zwischenstand für die Einreichenden melden und den voraussichtlichen Termin setzen."""
    inhalt = kontext.inhalt
    vorgang = _Vorgang(kontext, inhalt["application"])
    vorgang.nur_offen()
    antrag = vorgang.antrag
    absender, vertreten = _absender(vorgang)
    text = str(inhalt.get("message", "")).strip()
    grund = str(inhalt.get("waiting_reason", ""))
    termin_geaendert = "expected_on" in inhalt and tag(inhalt["expected_on"]) != antrag.expected_on
    if termin_geaendert:
        vorgang.nur_steuernd()
        termin_pruefen(tag(inhalt["expected_on"]))
    if not text and not grund and not termin_geaendert:
        raise CommandError.rule(MELDUNG_FEHLT, "message")
    daten: dict[str, Any] = {}
    with audit.in_vertretung(vertreten):
        geschaeftsgang_service.in_bearbeitung(antrag, kontext.session_user)
        if termin_geaendert:
            antrag.expected_on = tag(inhalt["expected_on"])
        antrag.save()
        if text or grund:
            geschaeftsgang_service.zwischenstand_beenden(antrag)
            meldung = SessionApplicationProgress.objects.create(
                application=antrag,
                department=absender,
                message=text,
                waiting_reason=grund,
                created_by=kontext.session_user,
            )
            daten["progress"] = str(meldung.pk)
            vorgang.protokoll(
                "Zwischenstand gemeldet",
                amt=absender.name if absender is not None else "",
                wartegrund=meldung.get_waiting_reason_display() if grund else "",
            )
    geschaeftsgang_service.melden(antrag, "progress_reported" if daten else "expected_changed")
    return kontext.quittung(antrag, status=antrag.status, **daten)


def _absender(vorgang: _Vorgang) -> tuple[SessionOrganization | None, Any]:
    """
    Amt, das den Zwischenstand meldet, und die vertretene Person: das eigene Amt an der Reihe, sonst das federführende
    (oder keines, wenn die Antragsbearbeitung ohne Federführung meldet).
    """
    antrag = vorgang.antrag
    for station in antrag.stations.filter(status=SessionApplicationStation.REQUESTED).select_related("department"):
        if station.is_active and station.department_id in vorgang.aemter:
            return station.department, vorgang.vertretung(station.department_id)
    if not vorgang.steuert:
        raise CommandError.of(403, "keine-berechtigung", NICHT_ZUSTAENDIG)
    return antrag.lead_department, vorgang.vertretung()


def termin_pruefen(termin: date | None) -> None:
    if termin is not None and termin < timezone.localdate():
        raise CommandError.rule(TERMIN_VERGANGEN, "expected_on")


@befehl(ZWISCHENSTAND_LOESCHEN, recht=geschaeftsgang_service.SEHEN, im_bereich=True)
def zwischenstand_loeschen(kontext: Kontext) -> HandlerResult:
    """Eine Meldung zurücknehmen; war es die geltende, gilt wieder die davor."""
    meldung: SessionApplicationProgress = kontext.hole(
        SessionApplicationProgress.objects.filter(application__in=sichtbare_antraege(kontext)),
        kontext.inhalt["progress"],
        meldung=MELDUNG_UNBEKANNT,
        application__tenant=kontext.tenant,
    )
    vorgang = _Vorgang(kontext, meldung.application_id)
    vorgang.nur_steuernd()
    antrag = vorgang.antrag
    davor = antrag.progress.filter(created_at__lt=meldung.created_at).first()
    if davor is not None:
        davor.ended_at = meldung.ended_at
        davor.save(update_fields=["ended_at"])
    quittung = kontext.quittung(meldung, application=str(antrag.pk))
    with audit.in_vertretung(vorgang.vertretung()):
        vorgang.protokoll("Zwischenstand gelöscht")
    meldung.delete()
    geschaeftsgang_service.melden(antrag, "progress_reported")
    return quittung


# =============================================================================
# Antwort
# =============================================================================


@befehl(ANTWORTEN, recht=geschaeftsgang_service.SEHEN, im_bereich=True)
def antworten(kontext: Kontext) -> HandlerResult:
    """Antwort erteilen oder berichtigen; offene Anforderungen und der Zwischenstand enden damit."""
    inhalt = kontext.inhalt
    vorgang = _Vorgang(kontext, inhalt["application"])
    vorgang.nur_steuernd()
    antrag = vorgang.antrag
    if not antrag.is_open and antrag.status != SessionApplication.ANSWERED:
        raise CommandError.of(409, "abgeschlossen", ABGESCHLOSSEN)
    if "text" in inhalt:
        antrag.answer_text = str(inhalt["text"]).strip()
    dokument = _antwort_dokument(kontext, antrag) if "upload" in inhalt else antrag.answer_file
    if not antrag.answer_text and dokument is None:
        raise CommandError.rule(ANTWORT_FEHLT, "text")
    am = tag(inhalt.get("answered_on")) or antrag.completed_on or timezone.localdate()
    if not timezone.localtime(antrag.submitted_at).date() <= am <= timezone.localdate():
        raise CommandError.rule(ANTWORT_TAG, "answered_on")
    geschaeftsgang_service.in_bearbeitung(antrag, kontext.session_user)
    antrag.answer_file, antrag.completed_on, antrag.status = dokument, am, SessionApplication.ANSWERED
    with audit.in_vertretung(vorgang.vertretung()):
        antrag.save()
        vorgang.protokoll("Antwort erteilt", am=am.isoformat(), dokument=dokument is not None)
    geschaeftsgang_service.melden(antrag, "answered")
    return kontext.quittung(antrag, status=antrag.status, answered_on=am.isoformat())


def _antwort_dokument(kontext: Kontext, antrag: SessionApplication) -> SessionFile:
    """Dokument der Antwort ablegen; ein bisheriges bekommt eine neue Fassung (Issue #226)."""
    datei = _datei(kontext)
    _pruefen(datei)
    name = str(datei.name or "")
    mime_type = file_service.mime_type_for_name(name)
    text = file_service.extract_text(_lesen(datei), mime_type, name)
    dokument: SessionFile | None = antrag.answer_file
    if dokument is not None:
        file_version_service.replace_content(
            dokument, datei, user=kontext.session_user, mime_type=mime_type, text_content=text
        )
        return dokument
    dokument = SessionFile(
        tenant=kontext.tenant,
        application=antrag,
        is_public=False,
        created_by=kontext.session_user,
        name=name,
        mime_type=mime_type,
        size=datei.size or 0,
        text_content=text,
    )
    file_version_service.attach_upload(dokument, datei, user=kontext.session_user)
    return dokument


# =============================================================================
# Antwortfristen
# =============================================================================


@befehl(FRIST_SPEICHERN, recht="manage_settings")
def frist_speichern(kontext: Kontext) -> HandlerResult:
    """Antwortfrist für Art und Gremium; dieselbe Kombination wird ersetzt. Bestehende Fristen bleiben, wie sie sind."""
    inhalt = kontext.inhalt
    schluessel = {
        "tenant": kontext.tenant,
        "application_type": inhalt.get("application_type", ""),
        "organization_type": inhalt.get("organization_type", ""),
    }
    regel, neu = SessionResponsePeriod.objects.update_or_create(
        **schluessel,
        defaults={
            "amount": inhalt["amount"],
            "unit": inhalt["unit"],
            "source": str(inhalt.get("source", "")).strip(),
        },
    )
    kontext.protokoll("create" if neu else "update", regel, antwortfrist=str(regel))
    return kontext.quittung(regel, angelegt=neu)


@befehl(FRIST_LOESCHEN, recht="manage_settings")
def frist_loeschen(kontext: Kontext) -> HandlerResult:
    """Antwortfrist löschen; Fristen laufender Anträge bleiben stehen."""
    regel = kontext.hole(SessionResponsePeriod, kontext.inhalt["period"], meldung=FRIST_UNBEKANNT, sperren=True)
    quittung = kontext.quittung(regel)
    kontext.protokoll("delete", regel, antwortfrist=str(regel))
    regel.delete()
    return quittung


@befehl(RUECKMELDUNG_SPEICHERN, recht="manage_settings")
def rueckmeldung_speichern(kontext: Kontext) -> HandlerResult:
    """Festlegen, was Einreichende vor der Antwort von der Bearbeitung sehen; gilt sofort, auch für laufende Anträge."""
    tenant = SessionTenant.objects.select_for_update().get(pk=kontext.tenant.pk)
    alt, neu = tenant.processing_feedback, kontext.inhalt["scope"]
    if alt != neu:
        tenant.processing_feedback = neu
        tenant.save(update_fields=["processing_feedback", "updated_at"])
        kontext.protokoll("update", tenant, rueckmeldung_bearbeitung={"alt": alt, "neu": neu})
    return kontext.quittung(tenant, geaendert=alt != neu)


@befehl(ZAHLEN_VEROEFFENTLICHEN, recht="einstellung.veroeffentlichung_verwalten")
def zahlen_veroeffentlichen(kontext: Kontext) -> HandlerResult:
    """Kennzahlen zu Anträgen und Anfragen im Bürgerportal zeigen oder zurücknehmen; gilt sofort."""
    tenant = SessionTenant.objects.select_for_update().get(pk=kontext.tenant.pk)
    alt, neu = tenant.processing_statistics_publish, bool(kontext.inhalt["publish"])
    if alt != neu:
        tenant.processing_statistics_publish = neu
        tenant.save(update_fields=["processing_statistics_publish", "updated_at"])
        kontext.protokoll("publish" if neu else "update", tenant, antragszahlen_im_portal={"alt": alt, "neu": neu})
    return kontext.quittung(tenant, geaendert=alt != neu)
