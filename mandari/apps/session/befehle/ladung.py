# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ladung und Anwesenheit als Befehle (Issue #1589, Befehlsschicht #1588). Endgeräte mit Recht „Endgeräte verwalten“:

- **Geräte:** ``session.device.create`` sowie die Übergänge ``.issue`` (an eine Person ausgeben), ``.return``
  (zurücknehmen), ``.report_defect``, ``.repair`` (wieder in den Bestand) und ``.retire`` (endgültig ausmustern).
  Erlaubt sind nur: Bestand → ausgegeben → Bestand; Bestand oder ausgegeben → defekt → Bestand; alles außer
  ausgemustert → ausgemustert. Jeder Übergang steht in der Gerätehistorie und im Prüfprotokoll.
- **Zuschüsse:** ``session.device_grant.create``, ``.approve``, ``.pay`` und ``.cancel``. Mit Vier-Augen-Prinzip
  genehmigt nicht, wer den Zuschuss erfasst hat; der Wechsel gelingt nur aus dem gespeicherten Ausgangsstatus.

Nicht mögliche Übergänge ergeben 409 mit dem Satz, den die Seite zeigt.

**Anwesenheit** (Recht „Anwesenheit verwalten“): ``session.attendance.generate``, ``.add`` und ``.remove`` sowie
Störungsvermerke Zugeschalteter ``session.attendance_disruption.create``, ``.update``, ``.end`` und ``.delete``.
Nichtöffentliche Sitzungen nur mit dem NÖ-Recht; nach genehmigter Niederschrift ist die Anwesenheit gesperrt (409).

**Ladung** (Recht „Sitzungen bearbeiten“): ``session.invitation.send`` (Ladung oder Nachladung versenden),
``.remind`` (sofort erinnern, nach den Einstellungen des Mandanten) und ``.post_letters`` (Briefe eines Versands als
zur Post gegeben vermerken). Rückmeldungen des Sitzungsdienstes brauchen dazu „Anwesenheit verwalten“:
``session.invitation.acknowledge`` (Empfang vermerken) und ``.record_response`` (Zu- oder Absage eintragen, auf
Wunsch mit Vertretungsanfrage). Abgesagte oder begonnene Sitzungen ergeben 409 mit dem Satz der Seite. Was die
geladene Person selbst zurückmeldet, läuft auf jedem Weg über ``attendance.respond`` und ``invitation.acknowledge``
(``apps/session/commands.py``, Issue #541): im Portal, über die Schnittstelle und über den öffentlichen Rückmeldelink
ohne Anmeldung, dort mit dem signierten Token im Inhalt (``source: link``).
"""

from __future__ import annotations

from datetime import time
from decimal import Decimal
from typing import Any, Final

from django.utils import timezone

from apps.common.formatting import format_money, parse_money
from hub.commands import CommandError, HandlerResult

from ..ablage import uebergabe
from ..models import (
    SessionAttendance,
    SessionAttendanceDisruption,
    SessionDevice,
    SessionDeviceGrant,
    SessionDeviceLog,
    SessionInvitationDispatch,
    SessionMeeting,
    SessionPerson,
)
from ..services import (
    allowance_service,
    attendance_service,
    invitation_response_service,
    invitation_service,
    meeting_format_service,
    participation_service,
    protocol_lock,
    rsvp_reminders,
)
from . import Kontext, befehl

GERAET_ANLEGEN: Final = "session.device.create"
AUSGEBEN: Final = "session.device.issue"
ZURUECKNEHMEN: Final = "session.device.return"
DEFEKT: Final = "session.device.report_defect"
INSTANDSETZEN: Final = "session.device.repair"
AUSMUSTERN: Final = "session.device.retire"
ZUSCHUSS_ERFASSEN: Final = "session.device_grant.create"
ZUSCHUSS_GENEHMIGEN: Final = "session.device_grant.approve"
ZUSCHUSS_AUSZAHLEN: Final = "session.device_grant.pay"
ZUSCHUSS_STORNIEREN: Final = "session.device_grant.cancel"
RECHT: Final = "manage_devices"

#: Zuschuss je Person, wie auf der Seite
ZUSCHUSS_MIN: Final = Decimal("0.01")
ZUSCHUSS_MAX: Final = Decimal("99999.00")
GERAET_UNBEKANNT: Final = "Das Endgerät ist nicht bekannt."
ZUSCHUSS_UNBEKANNT: Final = "Der Zuschuss ist nicht bekannt."
BEZEICHNUNG_FEHLT: Final = "Bitte eine Gerätebezeichnung angeben."
AUSGABE_NICHT_MOEGLICH: Final = "Ausgabe nur für Geräte im Bestand und mit gewählter Person."
ZUSCHUSS_ANGABEN: Final = (
    f"Bitte Person und einen Betrag zwischen {format_money(ZUSCHUSS_MIN)} und {format_money(ZUSCHUSS_MAX)} mit "
    "höchstens zwei Nachkommastellen angeben."
)
VIER_AUGEN: Final = (
    "Genehmigen muss eine andere Person als die, die den Zuschuss erfasst oder das Empfängerkonto geändert hat."
)
INZWISCHEN_GEAENDERT: Final = "Der Zuschuss wurde inzwischen geändert. Bitte die Seite neu laden."


# =============================================================================
# Geräte
# =============================================================================


@befehl(GERAET_ANLEGEN, recht=RECHT)
def geraet_anlegen(kontext: Kontext) -> HandlerResult:
    """Endgerät in den Bestand aufnehmen."""
    inhalt = kontext.inhalt
    bezeichnung = str(inhalt.get("label", "")).strip()[:200]
    if not bezeichnung:
        raise CommandError.rule(BEZEICHNUNG_FEHLT, "label")
    geraet = SessionDevice.objects.create(
        tenant=kontext.tenant,
        label=bezeichnung,
        serial_number=str(inhalt.get("serial_number", "")).strip()[:100],
        inventory_number=str(inhalt.get("inventory_number", "")).strip()[:100],
        accessories=str(inhalt.get("accessories", "")).strip()[:300],
    )
    SessionDeviceLog.objects.create(device=geraet, action="created", created_by=kontext.session_user)
    kontext.protokoll("create", geraet, geraet=str(geraet))
    return kontext.quittung(geraet)


@befehl(AUSGEBEN, recht=RECHT)
def ausgeben(kontext: Kontext) -> HandlerResult:
    """Gerät aus dem Bestand an eine Person ausgeben (Übergabeprotokoll als PDF auf der Seite)."""
    geraet = _geraet(kontext)
    person = SessionPerson.objects.filter(tenant=kontext.tenant, pk=kontext.inhalt["person"]).first()
    if geraet.status != "in_stock" or person is None:
        raise CommandError.of(409, "uebergang-nicht-moeglich", AUSGABE_NICHT_MOEGLICH)
    geraet.status, geraet.issued_to, geraet.issued_at = "issued", person, timezone.now()
    return _uebergang(kontext, geraet, "issued", person)


@befehl(ZURUECKNEHMEN, recht=RECHT)
def zuruecknehmen(kontext: Kontext) -> HandlerResult:
    """Ausgegebenes Gerät zurück in den Bestand nehmen."""
    geraet = _geraet(kontext)
    if geraet.status != "issued":
        raise CommandError.of(409, "uebergang-nicht-moeglich", "Nur ausgegebene Geräte können zurückgenommen werden.")
    person = geraet.issued_to
    geraet.status, geraet.issued_to, geraet.issued_at = "in_stock", None, None
    return _uebergang(kontext, geraet, "returned", person)


@befehl(DEFEKT, recht=RECHT)
def defekt_melden(kontext: Kontext) -> HandlerResult:
    """Gerät im Bestand oder ausgegeben als defekt erfassen."""
    geraet = _geraet(kontext)
    if geraet.status not in ("in_stock", "issued"):
        raise CommandError.of(
            409,
            "uebergang-nicht-moeglich",
            "Als defekt erfassen lassen sich nur Geräte im Bestand und ausgegebene Geräte.",
        )
    person = geraet.issued_to
    geraet.status, geraet.issued_to, geraet.issued_at = "defect", None, None
    return _uebergang(kontext, geraet, "defect", person)


@befehl(INSTANDSETZEN, recht=RECHT)
def instandsetzen(kontext: Kontext) -> HandlerResult:
    """Defektes Gerät wieder einsatzbereit: zurück in den Bestand, danach wieder ausgebbar."""
    geraet = _geraet(kontext)
    if geraet.status != "defect":
        raise CommandError.of(
            409, "uebergang-nicht-moeglich", "Nur defekte Geräte können wieder in den Bestand übernommen werden."
        )
    geraet.status = "in_stock"
    vermerk = f"Wieder einsatzbereit, zurück im Bestand. {_vermerk(kontext)}".strip()
    return _uebergang(kontext, geraet, "note", None, vermerk=vermerk)


@befehl(AUSMUSTERN, recht=RECHT)
def ausmustern(kontext: Kontext) -> HandlerResult:
    """Gerät endgültig ausmustern."""
    geraet = _geraet(kontext)
    if geraet.status == "retired":
        raise CommandError.of(409, "uebergang-nicht-moeglich", f"{geraet.label} ist bereits ausgemustert.")
    person = geraet.issued_to
    geraet.status, geraet.issued_to, geraet.issued_at = "retired", None, None
    return _uebergang(kontext, geraet, "retired", person)


def _geraet(kontext: Kontext) -> Any:
    return kontext.hole(SessionDevice, kontext.inhalt["device"], meldung=GERAET_UNBEKANNT, sperren=True)


def _vermerk(kontext: Kontext) -> str:
    return str(kontext.inhalt.get("note", "")).strip()


def _uebergang(kontext: Kontext, geraet: Any, aktion: str, person: Any, *, vermerk: str | None = None) -> HandlerResult:
    """Gerät speichern, Historie und Prüfprotokoll schreiben."""
    vermerk = _vermerk(kontext) if vermerk is None else vermerk
    geraet.save()
    SessionDeviceLog.objects.create(
        device=geraet, action=aktion, person=person, note=vermerk, created_by=kontext.session_user
    )
    kontext.protokoll(
        "update",
        geraet,
        geraet=str(geraet),
        aktion=aktion,
        person=person.display_name if person else "",
        vermerk=vermerk[:300],
    )
    return kontext.quittung(geraet, status=geraet.status)


# =============================================================================
# Zuschüsse
# =============================================================================


@befehl(ZUSCHUSS_ERFASSEN, recht=RECHT)
def zuschuss_erfassen(kontext: Kontext) -> HandlerResult:
    """Zuschuss für eine Person erfassen; die Quittung meldet, ob es schon einen gibt (üblich: einmal je Periode)."""
    inhalt = kontext.inhalt
    person = SessionPerson.objects.filter(tenant=kontext.tenant, pk=inhalt["person"]).first()
    # Deutsche Schreibweise („1.000,50“), höchstens zwei Nachkommastellen, nichts wird gerundet
    betrag = parse_money(inhalt["amount"])
    if betrag is not None and not (ZUSCHUSS_MIN <= betrag <= ZUSCHUSS_MAX):
        betrag = None
    if person is None or betrag is None:
        raise CommandError.rule(ZUSCHUSS_ANGABEN, "amount" if person else "person")
    vorhanden = (
        SessionDeviceGrant.objects.filter(tenant=kontext.tenant, person=person).exclude(status="cancelled").exists()
    )
    zuschuss = SessionDeviceGrant.objects.create(
        tenant=kontext.tenant,
        person=person,
        amount=betrag,
        note=str(inhalt.get("note", "")).strip(),
        created_by=kontext.session_user,
    )
    kontext.protokoll("create", zuschuss, person=person.display_name, betrag=f"{betrag:.2f}")
    return kontext.quittung(zuschuss, bereits_zuschuss=vorhanden)


#: Aktion → (verlangter Status oder None, neuer Status, erlaubte gespeicherte Ausgangsstatus)
UEBERGAENGE: Final[dict[str, tuple[str | None, str, tuple[str, ...]]]] = {
    "approve": ("pending", "approved", ("pending",)),
    "pay": ("approved", "paid", ("approved",)),
    "cancel": (None, "cancelled", ("pending", "approved")),
}


@befehl(ZUSCHUSS_GENEHMIGEN, recht=RECHT)
def zuschuss_genehmigen(kontext: Kontext) -> HandlerResult:
    """Zuschuss genehmigen; mit Vier-Augen-Prinzip nicht durch die Person, die ihn erfasst hat."""
    return _zuschuss_wechsel(kontext, "approve")


@befehl(ZUSCHUSS_AUSZAHLEN, recht=RECHT)
def zuschuss_auszahlen(kontext: Kontext) -> HandlerResult:
    """Genehmigten Zuschuss als ausgezahlt markieren."""
    return _zuschuss_wechsel(kontext, "pay")


@befehl(ZUSCHUSS_STORNIEREN, recht=RECHT)
def zuschuss_stornieren(kontext: Kontext) -> HandlerResult:
    """Offenen oder genehmigten Zuschuss stornieren; ausgezahlte nicht."""
    return _zuschuss_wechsel(kontext, "cancel")


def _zuschuss_wechsel(kontext: Kontext, aktion: str) -> HandlerResult:
    zuschuss = kontext.hole(
        SessionDeviceGrant.objects.select_related("person"), kontext.inhalt["device_grant"], meldung=ZUSCHUSS_UNBEKANNT
    )
    verlangt, neu, erlaubt = UEBERGAENGE[aktion]
    if verlangt and zuschuss.status != verlangt:
        raise CommandError.of(
            409, "uebergang-nicht-moeglich", f"Aktion nicht möglich (Status: {zuschuss.get_status_display()})."
        )
    if zuschuss.status == "paid" and aktion == "cancel":
        raise CommandError.of(409, "uebergang-nicht-moeglich", "Ausgezahlte Zuschüsse können nicht storniert werden.")
    vier_augen = bool(kontext.tenant.four_eyes_allowances)
    if aktion == "approve" and vier_augen and zuschuss.created_by_id == kontext.session_user.pk:
        raise CommandError.of(403, "vier-augen-prinzip", VIER_AUGEN)
    # Der Wechsel gelingt nur aus dem gespeicherten Ausgangsstatus (ein UPDATE mit Bedingung): Hat inzwischen jemand
    # anderes entschieden, bleibt dessen Entscheidung stehen
    jetzt = timezone.now()
    felder: dict[str, Any] = {"status": neu, "updated_at": jetzt}
    aktuell = SessionDeviceGrant.objects.filter(pk=zuschuss.pk, tenant=kontext.tenant, status__in=erlaubt)
    if aktion == "approve":
        felder.update(approved_by=kontext.session_user, approved_at=jetzt)
        if vier_augen:
            aktuell = aktuell.exclude(created_by=kontext.session_user)
    elif aktion == "pay":
        felder["paid_at"] = jetzt
    if not aktuell.update(**felder):
        raise CommandError.of(409, "inzwischen-geaendert", INZWISCHEN_GEAENDERT)
    zuschuss.refresh_from_db()
    kontext.protokoll(
        "approve" if aktion == "approve" else "update",
        zuschuss,
        person=zuschuss.person.display_name,
        status=zuschuss.get_status_display(),
    )
    return kontext.quittung(zuschuss, status=zuschuss.status)


# =============================================================================
# Anwesenheit (Recht „Anwesenheit verwalten“)
# =============================================================================

LISTE_ERZEUGEN: Final = "session.attendance.generate"
ERGAENZEN: Final = "session.attendance.add"
ENTFERNEN: Final = "session.attendance.remove"
STOERUNG_VERMERKEN: Final = "session.attendance_disruption.create"
STOERUNG_AENDERN: Final = "session.attendance_disruption.update"
STOERUNG_BEENDEN: Final = "session.attendance_disruption.end"
STOERUNG_LOESCHEN: Final = "session.attendance_disruption.delete"
ANWESENHEIT: Final = "manage_attendance"

SITZUNG_UNBEKANNT: Final = "Die Sitzung ist nicht bekannt."
ANWESENHEIT_UNBEKANNT: Final = "Die Anwesenheit ist nicht bekannt."
STOERUNG_UNBEKANNT: Final = "Der Störungsvermerk ist nicht bekannt."
PERSON_UNBEKANNT: Final = "Bitte wählen Sie eine Person aus."
NUR_ZUGESCHALTETE: Final = "Störungen lassen sich nur für zugeschaltete Personen vermerken."
UHRZEIT_UNLESBAR: Final = "Die Uhrzeit ist nicht lesbar – bitte im Format HH:MM angeben. Es wurde nichts geändert."


@befehl(LISTE_ERZEUGEN, recht=ANWESENHEIT, im_bereich=True)
def liste_erzeugen(kontext: Kontext) -> HandlerResult:
    """Anwesenheitsliste aus der Besetzung zum Sitzungsdatum vorbefüllen; vorhandene Zeilen bleiben."""
    sitzung = _offene_sitzung(kontext)
    angelegt = attendance_service.generate_attendance(sitzung)
    besetzung = attendance_service.active_memberships(sitzung).exists()
    return HandlerResult(
        reference=str(sitzung.pk), aggregate_id=sitzung.pk, data={"angelegt": angelegt, "besetzung": besetzung}
    )


@befehl(ERGAENZEN, recht=ANWESENHEIT, im_bereich=True)
def ergaenzen(kontext: Kontext) -> HandlerResult:
    """Gast oder Verwaltung ergänzen: anwesend, ohne Stimmrecht; in digitalen Sitzungen zugeschaltet."""
    sitzung = _offene_sitzung(kontext)
    person = SessionPerson.objects.filter(pk=kontext.inhalt["person"], tenant=kontext.tenant, is_active=True).first()
    if person is None:
        raise CommandError.rule(PERSON_UNBEKANNT, "person")
    rollen = {wert for wert, _ in SessionAttendance._meta.get_field("role").choices or ()}
    rolle = str(kontext.inhalt.get("role", "guest"))
    if rolle not in rollen:
        raise CommandError.rule("Diese Funktion gibt es nicht.", "role")
    anwesenheit, neu = SessionAttendance.objects.get_or_create(
        meeting=sitzung,
        person=person,
        defaults={
            "status": "present",
            "role": rolle,
            # Manuell ergänzte Gäste und Verwaltung sind nicht stimmberechtigt
            "has_voting_rights": False,
            # Digitale Sitzung: zugeschaltet (Issue #139)
            "participation_mode": participation_service.default_mode(sitzung),
        },
    )
    return kontext.quittung(anwesenheit, neu=neu)


@befehl(ENTFERNEN, recht=ANWESENHEIT, im_bereich=True)
def entfernen(kontext: Kontext) -> HandlerResult:
    """Anwesenheitszeile entfernen; geprüftes oder überwiesenes Sitzungsgeld verhindert das (409)."""
    anwesenheit = _anwesenheit(kontext)
    quittung = kontext.quittung(anwesenheit)
    grund = allowance_service.remove_attendance(anwesenheit)
    if grund:
        raise CommandError.of(409, "sitzungsgeld-haengt-daran", grund)
    return quittung


@befehl(STOERUNG_VERMERKEN, recht=ANWESENHEIT, im_bereich=True)
def stoerung_vermerken(kontext: Kontext) -> HandlerResult:
    """
    Störung einer zugeschalteten Person vermerken: ohne Beginn „ab jetzt“, sonst mit Beginn und optional Ende. Bis
    zum Ende zählt die Person nicht zur Beschlussfähigkeit (Issue #139).
    """
    anwesenheit = _anwesenheit(kontext)
    if not anwesenheit.is_remote:
        raise CommandError.rule(NUR_ZUGESCHALTETE, "attendance")
    beginn = _uhrzeit(kontext.inhalt.get("started_at")) or participation_service.now()
    ende = _uhrzeit(kontext.inhalt.get("ended_at"))
    fehler = participation_service.period_error(anwesenheit.meeting, beginn, ende)
    if fehler:
        raise CommandError.rule(fehler, "ended_at")
    stoerung = SessionAttendanceDisruption.objects.create(
        attendance=anwesenheit,
        started_at=beginn,
        ended_at=ende,
        cause=_ursache(kontext.inhalt.get("cause"), SessionAttendanceDisruption.CAUSE_CONNECTION),
        note=str(kontext.inhalt.get("note") or "").strip()[:255],
    )
    return kontext.quittung(stoerung, beginn=beginn.strftime("%H:%M"), andauernd=ende is None)


@befehl(STOERUNG_AENDERN, recht=ANWESENHEIT, im_bereich=True)
def stoerung_aendern(kontext: Kontext) -> HandlerResult:
    """Beginn, Ende, Ursache oder Vermerk einer Störung korrigieren; ohne Ende dauert sie an."""
    return _stoerung_speichern(kontext, beenden=False)


@befehl(STOERUNG_BEENDEN, recht=ANWESENHEIT, im_bereich=True)
def stoerung_beenden(kontext: Kontext) -> HandlerResult:
    """Störung beenden, ohne Uhrzeit „jetzt“ (auch nach Mitternacht, die Uhr läuft)."""
    return _stoerung_speichern(kontext, beenden=True)


@befehl(STOERUNG_LOESCHEN, recht=ANWESENHEIT, im_bereich=True)
def stoerung_loeschen(kontext: Kontext) -> HandlerResult:
    """Störungsvermerk entfernen."""
    stoerung = _stoerung(kontext)
    quittung = kontext.quittung(stoerung)
    stoerung.delete()
    return quittung


def _sichtbare_sitzungen(kontext: Kontext) -> Any:
    """Sitzungen des Mandanten, nichtöffentliche nur mit dem NÖ-Recht (zentrale Prüfung, #773)."""
    return SessionMeeting.objects.filter(tenant=kontext.tenant).visible_to(kontext.rechte)


def _offene_sitzung(kontext: Kontext) -> Any:
    sitzung = kontext.hole(_sichtbare_sitzungen(kontext), kontext.inhalt["meeting"], meldung=SITZUNG_UNBEKANNT)
    _nicht_gesperrt(sitzung)
    return sitzung


def _anwesenheit(kontext: Kontext) -> Any:
    anwesenheit = kontext.hole(
        SessionAttendance.objects.filter(meeting__in=_sichtbare_sitzungen(kontext)).select_related("meeting", "person"),
        kontext.inhalt["attendance"],
        meldung=ANWESENHEIT_UNBEKANNT,
        meeting__tenant=kontext.tenant,
    )
    _nicht_gesperrt(anwesenheit.meeting)
    return anwesenheit


def _nicht_gesperrt(sitzung: Any) -> None:
    """Genehmigte Niederschrift: Die Anwesenheit ist gesperrt (409)."""
    if protocol_lock.is_locked(sitzung.pk):
        raise CommandError.of(409, "niederschrift-genehmigt", protocol_lock.MESSAGE_ATTENDANCE)


def _uhrzeit(wert: Any) -> time | None:
    """Uhrzeit HH:MM aus dem Inhalt; leer: ``None``; nicht lesbar: 422 (nichts ändert sich)."""
    text = str(wert or "").strip()
    if not text:
        return None
    try:
        stunde, minute = (int(teil) for teil in text.split(":"))
        return time(stunde, minute)
    except ValueError:
        raise CommandError.rule(UHRZEIT_UNLESBAR) from None


def _ursache(wert: Any, vorgabe: str) -> str:
    ursachen = {code for code, _ in SessionAttendanceDisruption.CAUSE_CHOICES}
    return str(wert) if wert in ursachen else vorgabe


def _stoerung(kontext: Kontext) -> Any:
    stoerung = kontext.hole(
        SessionAttendanceDisruption.objects.filter(
            attendance__meeting__in=_sichtbare_sitzungen(kontext)
        ).select_related("attendance__meeting", "attendance__person"),
        kontext.inhalt["disruption"],
        meldung=STOERUNG_UNBEKANNT,
        attendance__meeting__tenant=kontext.tenant,
    )
    _nicht_gesperrt(stoerung.attendance.meeting)
    return stoerung


def _stoerung_speichern(kontext: Kontext, *, beenden: bool) -> HandlerResult:
    stoerung = _stoerung(kontext)
    sitzung = stoerung.attendance.meeting
    inhalt = kontext.inhalt
    beginn = stoerung.started_at if beenden else (_uhrzeit(inhalt.get("started_at")) or stoerung.started_at)
    ende = _uhrzeit(inhalt.get("ended_at"))
    # „Jetzt beenden“ nach Mitternacht ist echt (laufende Uhr), auch ohne eingetragenes Sitzungsende
    live = beenden and ende is None
    if live:
        ende = participation_service.now()
    fehler = participation_service.period_error(sitzung, beginn, ende, live=live)
    if fehler:
        raise CommandError.rule(fehler, "ended_at")
    stoerung.started_at, stoerung.ended_at = beginn, ende
    if not beenden:
        stoerung.cause = _ursache(inhalt.get("cause"), stoerung.cause)
        stoerung.note = str(inhalt.get("note") or "").strip()[:255]
    stoerung.save()
    return kontext.quittung(stoerung, ende=ende.strftime("%H:%M") if ende else None)


# =============================================================================
# Ladung: Versand, Erinnerung, Rückmeldungen und Briefe (Recht „Sitzungen bearbeiten“)
# =============================================================================

VERSENDEN: Final = "session.invitation.send"
ERINNERN: Final = "session.invitation.remind"
EMPFANG_VERMERKEN: Final = "session.invitation.acknowledge"
RUECKMELDUNG_EINTRAGEN: Final = "session.invitation.record_response"
BRIEFE_VERSANDT: Final = "session.invitation.post_letters"
#: Rückmeldungen im Namen einer Person nur mit „Anwesenheit verwalten“ (wie der Serienbrief mit den Rückmeldelinks)
EINTRAGEN: Final = ("sitzung.laden", ANWESENHEIT)
#: Herkunft von Einträgen des Sitzungsdienstes (Empfang und Rückmeldung)
SITZUNGSDIENST: Final = "staff"

VERSAND_UNBEKANNT: Final = "Der Versand ist nicht bekannt."
NICHT_GELADEN: Final = "Die Person ist zu dieser Sitzung nicht geladen."
FORMAT_UNZULAESSIG: Final = "Das Sitzungsformat ist nach dem Landesprofil nicht zulässig – bitte die Sitzung anpassen."
KEIN_EMPFAENGER: Final = (
    "Kein zustellbarer Empfänger (E-Mail-Adresse oder Zustellweg Brief) in der Gremienbesetzung "
    "— Versand nicht möglich."
)
ERINNERUNG_GESCHLOSSEN: Final = "Die Sitzung hat bereits begonnen oder ist abgesagt – keine Erinnerung möglich."
ERINNERUNG_AUS: Final = "Erinnerungen zu Ladungen sind in den Einstellungen abgeschaltet."
EINTRAG_GESCHLOSSEN: Final = "Die Sitzung hat begonnen oder ist abgesagt – bitte die Anwesenheitsliste nutzen."
ZUSAGE_MIT_ABSAGEANGABEN: Final = "Eine Zusage kann keine Vertretung und keinen Grund enthalten."


@befehl(VERSENDEN, recht="sitzung.laden", im_bereich=True)
def versenden(kontext: Kontext) -> HandlerResult:
    """
    Ladung oder Nachladung an die Besetzung versenden: Mails mit Tagesordnung und Rückmeldelink, Briefe für den
    Serienbrief, Versandnachweis; die Erstladung schreibt den Stand der Sitzung fort (``invitation_service``).
    """
    sitzung = _sitzung(kontext)
    art = str(kontext.inhalt.get("dispatch_type", "invitation"))
    # Abgesagte Sitzung, Nachladung ohne Erstladung oder ohne Nachtrags-TOPs
    sperre = invitation_service.dispatch_blocker(sitzung, art)
    if sperre:
        raise CommandError.of(409, "versand-nicht-moeglich", sperre)
    # Sitzungsformat (Issue #138): keine Ladung zu einem Format, das das Landesprofil nicht (mehr) zulässt
    pruefung = meeting_format_service.check_meeting(sitzung)
    if not pruefung.ok:
        raise CommandError.rule(" ".join((FORMAT_UNZULAESSIG, *pruefung.errors)))
    if all(empfaenger["missing_email"] for empfaenger in invitation_service.get_recipients(sitzung)):
        raise CommandError.of(409, "kein-empfaenger", KEIN_EMPFAENGER)
    try:
        versand = invitation_service.send_invitations(
            sitzung,
            sent_by=kontext.session_user,
            dispatch_type=art,
            subject=str(kontext.inhalt.get("subject", "")),
            message=str(kontext.inhalt.get("message", "")),
        )
    except invitation_service.InvitationError as fehler:
        raise CommandError.of(409, "versand-nicht-moeglich", fehler.user_message) from None
    stand = list(versand.recipients.values_list("status", flat=True))
    # Ablage (Issue #154): Einladung und Sitzungsunterlagen an das DMS, wenn mit der Ladung abgeschlossen. Hat die
    # Ladung niemanden erreicht, ist nichts abgeschlossen (wie beim Stand der Sitzung in ``invitation_service``).
    if stand.count("sent") or stand.count("letter_pending"):
        uebergabe.ladung_versandt(sitzung, art, von=kontext.session_user)
    return kontext.quittung(
        versand,
        versandart=art,
        versandt=stand.count("sent"),
        fehlgeschlagen=stand.count("failed"),
        briefe=stand.count("letter_pending"),
    )


@befehl(ERINNERN, recht="sitzung.laden", im_bereich=True)
def erinnern(kontext: Kontext) -> HandlerResult:
    """Sofort an die Ladung erinnern, nach Anlass und Empfängerkreis aus den Einstellungen (Issue #619)."""
    sitzung = _sitzung(kontext)
    if not invitation_response_service.is_open_for_responses(sitzung):
        raise CommandError.of(409, "rueckmeldung-geschlossen", ERINNERUNG_GESCHLOSSEN)
    if not rsvp_reminders.enabled(kontext.tenant):
        raise CommandError.of(409, "erinnerung-abgeschaltet", ERINNERUNG_AUS)
    versandt, fehlgeschlagen = rsvp_reminders.send_now(sitzung)
    return kontext.quittung(sitzung, versandt=versandt, fehlgeschlagen=fehlgeschlagen)


@befehl(EMPFANG_VERMERKEN, recht=EINTRAGEN, im_bereich=True)
def empfang_vermerken(kontext: Kontext) -> HandlerResult:
    """Empfang für eine geladene Person vermerken: alle zugestellten, offenen Versände der Sitzung an sie."""
    sitzung, person = _geladen(kontext)
    anzahl = invitation_response_service.acknowledge_meeting(person, sitzung, via=SITZUNGSDIENST)
    return kontext.quittung(sitzung, person=str(person.pk), bestaetigt=anzahl)


@befehl(RUECKMELDUNG_EINTRAGEN, recht=EINTRAGEN, im_bereich=True)
def rueckmeldung_eintragen(kontext: Kontext) -> HandlerResult:
    """Zu- oder Absage für eine geladene Person eintragen; mit Vertretungswunsch geht die Anfrage hinaus."""
    sitzung, person = _geladen(kontext)
    zusage = kontext.inhalt["response"] == "confirmed"
    grund = str(kontext.inhalt.get("reason") or "")
    vertretung = bool(kontext.inhalt.get("substitute_requested"))
    if zusage and (vertretung or grund.strip()):
        raise CommandError.rule(ZUSAGE_MIT_ABSAGEANGABEN, "substitute_requested" if vertretung else "reason")
    # Wie auf allen Wegen der Rückmeldung (Issue #541): Bricht die Vertretungsanfrage unerwartet ab, bleibt die Absage
    ergebnis = invitation_response_service.record_response(
        sitzung,
        person,
        decision="confirm" if zusage else "decline",
        source=SITZUNGSDIENST,
        reason=grund,
        substitute_requested=vertretung,
        isolate_substitution=True,
    )
    return kontext.quittung(
        ergebnis.attendance,
        status=ergebnis.attendance.status,
        **invitation_response_service.substitution_receipt(ergebnis),
    )


@befehl(BRIEFE_VERSANDT, recht="sitzung.laden", im_bereich=True)
def briefe_versandt(kontext: Kontext) -> HandlerResult:
    """Vorbereitete Briefe eines Versands als zur Post gegeben vermerken (Zeitpunkt für den Ladungsnachweis)."""
    versand = kontext.hole(
        SessionInvitationDispatch.objects.filter(meeting__in=_sichtbare_sitzungen(kontext)).select_related(
            "meeting__tenant"
        ),
        kontext.inhalt["dispatch"],
        meldung=VERSAND_UNBEKANNT,
        meeting__tenant=kontext.tenant,
    )
    anzahl = invitation_response_service.mark_letters_sent(versand)
    return kontext.quittung(versand, briefe=anzahl)


def _sitzung(kontext: Kontext) -> Any:
    """
    Gesperrte Sitzung für Befehle, die sofort Mails versenden: Wechselte sie währenddessen das Gremium, lehnte die
    Prüfung am Ende den Befehl ab, und zu den versandten Mails fehlte der Nachweis (Issue #773).
    """
    return kontext.hole(
        _sichtbare_sitzungen(kontext).select_related("organization", "tenant"),
        kontext.inhalt["meeting"],
        meldung=SITZUNG_UNBEKANNT,
        sperren=True,
    )


def _geladen(kontext: Kontext) -> tuple[Any, Any]:
    """Sitzung und geladene Person für einen Eintrag des Sitzungsdienstes; nur solange Rückmeldungen offen sind."""
    sitzung = _sitzung(kontext)
    person = kontext.hole(
        SessionPerson.objects.filter(invitation_receipts__dispatch__meeting=sitzung).distinct(),
        kontext.inhalt["person"],
        meldung=NICHT_GELADEN,
    )
    if not invitation_response_service.is_open_for_responses(sitzung):
        raise CommandError.of(409, "rueckmeldung-geschlossen", EINTRAG_GESCHLOSSEN)
    return sitzung, person
