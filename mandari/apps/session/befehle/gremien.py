# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gremien als Befehle (Issue #1589, Befehlsschicht #1588): Besetzungen, aktiv oder deaktiviert, Wahlperioden.

Die Regeln stehen in ``services.membership_service`` und bleiben dort; hier liegen nur die Befehle, die sie aufrufen:

- **Besetzungen** (Recht „Gremien verwalten“): ``session.membership.create``, ``.update``, ``.end`` und
  ``.replace`` (Nachrücken: Ende am Vortag und neue Besetzung, zusammen oder gar nicht).
- **Gremium** (Recht „Gremien verwalten“): ``session.organization.set_active``; deaktiviert statt gelöscht.
- **Wahlperioden** (Recht „Einstellungen verwalten“): ``session.legislativeterm.create``, ``.update``, ``.delete``
  und ``.start`` (Periodenwechsel mit Übernahme oder Neubesetzung).

Ereignisse für die Drehscheibe (``ris.membership.changed``, ``ris.organization.changed``,
``ris.legislativeterm.changed``, ``ris.object.depublished``) entstehen wie bisher über ``hub_events.track`` in
derselben Transaktion. Das Prüfprotokoll schreiben die Signale der Modelle; ``@befehl`` nennt darin die Person.
Fachliche Regelverstöße kommen als 422 ``unzulaessig`` mit dem Satz, den die Oberfläche schon bisher zeigte.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Final

from django.utils import timezone

from hub.commands import CommandError, HandlerResult

from .. import hub_events
from ..models import SessionLegislativeTerm, SessionOrganization, SessionOrganizationMembership, SessionPerson
from ..services import membership_service
from . import Kontext, befehl

BESETZEN: Final = "session.membership.create"
BESETZUNG_AENDERN: Final = "session.membership.update"
BEENDEN: Final = "session.membership.end"
NACHRUECKEN: Final = "session.membership.replace"
AKTIV_SETZEN: Final = "session.organization.set_active"
PERIODE_ANLEGEN: Final = "session.legislativeterm.create"
PERIODE_AENDERN: Final = "session.legislativeterm.update"
PERIODE_LOESCHEN: Final = "session.legislativeterm.delete"
PERIODE_WECHSELN: Final = "session.legislativeterm.start"
GREMIEN: Final = "manage_organizations"
EINSTELLUNGEN: Final = "manage_settings"

GREMIUM_UNBEKANNT: Final = "Das Gremium ist nicht bekannt."
BESETZUNG_UNBEKANNT: Final = "Die Besetzung ist nicht bekannt."
PERIODE_UNBEKANNT: Final = "Die Wahlperiode ist nicht bekannt."
PERSON_FEHLT: Final = "Bitte eine Person auswählen."
VERTRETENE_FEHLT: Final = "Die vertretene Person wurde nicht gefunden."
NACHRUECKER_FEHLT: Final = "Bitte die nachrückende Person auswählen."
NACHRUECKER_GLEICH: Final = "Nachrücker/in darf nicht die ausscheidende Person sein."
FUNKTION_UNBEKANNT: Final = "Diese Funktion gibt es nicht."
ABBERUFUNG_OHNE_ENDE: Final = "Für die Abberufung bitte das Ende der Besetzung angeben."
PERIODE_VERKEHRT: Final = "Der Beginn der Wahlperiode liegt nach ihrem Ende."


# =============================================================================
# Besetzungen
# =============================================================================


@befehl(BESETZEN, recht=GREMIEN)
def besetzen(kontext: Kontext) -> HandlerResult:
    """Person mit Funktion, Stimmrecht und Zeitraum in ein Gremium aufnehmen."""
    inhalt = kontext.inhalt
    gremium = kontext.hole(SessionOrganization, inhalt["organization"], meldung=GREMIUM_UNBEKANNT)
    person = _person(kontext, inhalt["person"], "person", PERSON_FEHLT)
    vertreten = (
        _person(kontext, inhalt["substitute_for"], "substitute_for", VERTRETENE_FEHLT)
        if inhalt.get("substitute_for")
        else None
    )
    beginn = _datum(inhalt.get("start_date")) or timezone.localdate()
    ende = _datum(inhalt.get("end_date"))
    rolle = _funktion(inhalt.get("role", "member"))
    fehler = membership_service.period_error(beginn, ende) or membership_service.overlap_error(
        gremium, person, beginn, ende
    )
    # Funktion nach Landesrecht (Issue #757): Altersgrenze, Sperrvermerk nach Abberufung
    fehler = fehler or " ".join(membership_service.role_problems(gremium, person, rolle, beginn))
    if fehler:
        raise CommandError.rule(fehler)
    with hub_events.track(kontext.tenant) as tracked:
        besetzung = SessionOrganizationMembership.objects.create(
            organization=gremium,
            person=person,
            role=rolle,
            has_voting_rights=membership_service.voting_rights(rolle, bool(inhalt.get("has_voting_rights", False))),
            substitute_for=vertreten,
            start_date=beginn,
            end_date=ende,
            # Wahlperiode aus dem Beginn ableiten (Issue #39); außerhalb jeder Periode keine
            legislative_term=membership_service.term_for(kontext.tenant, beginn),
        )
        tracked.membership(besetzung, created=True)
    return kontext.quittung(besetzung)


@befehl(BESETZUNG_AENDERN, recht=GREMIEN)
def besetzung_aendern(kontext: Kontext) -> HandlerResult:
    """Funktion, Stimmrecht, Vertretung oder Zeitraum ändern; nur die genannten Felder."""
    inhalt = kontext.inhalt
    besetzung = _besetzung(kontext)
    gremium = besetzung.organization
    beginn = _datum(inhalt["start_date"]) if inhalt.get("start_date") else besetzung.start_date
    ende = _datum(inhalt["end_date"]) if "end_date" in inhalt else besetzung.end_date
    fehler = membership_service.period_error(beginn, ende) or membership_service.overlap_error(
        gremium, besetzung.person, beginn, ende, exclude_pk=besetzung.pk
    )
    rolle = _funktion(inhalt.get("role", besetzung.role))
    if not fehler and (rolle != besetzung.role or beginn != besetzung.start_date):
        fehler = " ".join(
            membership_service.role_problems(gremium, besetzung.person, rolle, beginn, exclude_pk=besetzung.pk)
        )
    # Sperrvermerk der Abberufung (Issue #757, § 71 Abs. 8): nur am Vorsitz eines Ausschusses, mit Ende; ein
    # versehentlich gesetzter Vermerk lässt sich hier zurücknehmen
    abberufung = "recalled" in inhalt and _abberufung_moeglich(gremium, rolle)
    abberufen = bool(inhalt.get("recalled"))
    if not fehler and abberufung and abberufen and ende is None:
        fehler = ABBERUFUNG_OHNE_ENDE
    if fehler:
        raise CommandError.rule(fehler)
    if "substitute_for" in inhalt:
        kennung = inhalt["substitute_for"]
        besetzung.substitute_for = _person(kontext, kennung, "substitute_for", VERTRETENE_FEHLT) if kennung else None
    if abberufung:
        besetzung.end_reason = SessionOrganizationMembership.END_RECALLED if abberufen else ""
    besetzung.has_voting_rights = membership_service.voting_rights(
        rolle, bool(inhalt.get("has_voting_rights", besetzung.has_voting_rights))
    )
    besetzung.role = rolle
    if beginn != besetzung.start_date:
        # Wahlperiode folgt dem Beginn (Issue #39)
        besetzung.legislative_term = membership_service.term_for(kontext.tenant, beginn)
    besetzung.start_date = beginn
    besetzung.end_date = ende
    # Vertretung, Wahlperiode und Abberufung kennt das kanonische Modell nicht; gemeldet wird, was sich dort ändert
    with hub_events.track(kontext.tenant) as tracked:
        tracked.membership(besetzung)
        besetzung.save()
    return kontext.quittung(besetzung)


@befehl(BEENDEN, recht=GREMIEN)
def beenden(kontext: Kontext) -> HandlerResult:
    """Besetzung beenden (Ausscheiden); das Ende ist der letzte Tag, ohne Angabe heute."""
    inhalt = kontext.inhalt
    besetzung = _besetzung(kontext)
    ende = _datum(inhalt.get("end_date")) or timezone.localdate()
    fehler = membership_service.period_error(besetzung.start_date, ende)
    if fehler:
        raise CommandError.rule(fehler, "end_date")
    besetzung.end_date = ende
    # Abberufung eines Ausschussvorsitzes (Issue #757, § 71 Abs. 8 NKomVG): Sperrvermerk für eine erneute Benennung.
    # Ein späteres Verschieben des Endes ohne Vermerk hebt ihn nicht auf; zurücknehmen lässt er sich beim Ändern.
    abberufen = bool(inhalt.get("recalled")) and _abberufung_moeglich(besetzung.organization, besetzung.role)
    if abberufen:
        besetzung.end_reason = SessionOrganizationMembership.END_RECALLED
    with hub_events.track(kontext.tenant) as tracked:
        tracked.membership(besetzung)
        besetzung.save()
    return kontext.quittung(besetzung, abberufen=abberufen)


@befehl(NACHRUECKEN, recht=GREMIEN)
def nachruecken(kontext: Kontext) -> HandlerResult:
    """
    Nachrücken: Die ausscheidende Person ist bis zum Vortag Mitglied, die nachrückende ab dem Wechsel.

    So hat das Gremium an keinem Tag einen Sitz doppelt (Ladung, Anwesenheit, Beschlussfähigkeit). Ist das Ausscheiden
    zum Vortag schon erfasst, bleibt es unverändert, und die nachrückende Person erhält kein Ende; sonst übernimmt sie
    ein geplantes Ende (etwa das der Wahlperiode). Die Quittung nennt die neue Besetzung.
    """
    inhalt = kontext.inhalt
    besetzung = _besetzung(kontext)
    gremium = besetzung.organization
    nachfolger = _person(kontext, inhalt["successor"], "successor", NACHRUECKER_FEHLT)
    if nachfolger.pk == besetzung.person_id:
        raise CommandError.rule(NACHRUECKER_GLEICH, "successor")
    wechsel = _datum(inhalt.get("change_date")) or timezone.localdate()
    letzter_tag = wechsel - timedelta(days=1)
    if besetzung.start_date is not None and letzter_tag < besetzung.start_date:
        raise CommandError.rule(
            f"Der Wechsel muss nach dem Beginn der Mitgliedschaft ({besetzung.start_date:%d.%m.%Y}) liegen.",
            "change_date",
        )
    if besetzung.end_date is not None and besetzung.end_date < letzter_tag:
        raise CommandError.rule(
            f"Die Mitgliedschaft endete bereits am {besetzung.end_date:%d.%m.%Y}; bitte die Person direkt aufnehmen.",
            "change_date",
        )
    schon_beendet = besetzung.end_date == letzter_tag
    ende = None if schon_beendet else besetzung.end_date
    fehler = membership_service.period_error(wechsel, ende) or membership_service.overlap_error(
        gremium, nachfolger, wechsel, ende
    )
    if fehler:
        raise CommandError.rule(fehler)
    # Ende der bisherigen und die neue Besetzung in der Transaktion des Befehls
    with hub_events.track(kontext.tenant) as tracked:
        tracked.memberships(gremium)
        if not schon_beendet:
            besetzung.end_date = letzter_tag
            besetzung.save()
        neu = SessionOrganizationMembership.objects.create(
            organization=gremium,
            person=nachfolger,
            role=besetzung.role,
            has_voting_rights=besetzung.has_voting_rights,
            start_date=wechsel,
            end_date=ende,
            # Wahlperiode aus dem Stichtag ableiten (Issue #39)
            legislative_term=membership_service.term_for(kontext.tenant, wechsel),
        )
    return kontext.quittung(neu, bisherige=str(besetzung.pk), letzter_tag=letzter_tag.isoformat())


# =============================================================================
# Gremium
# =============================================================================


@befehl(AKTIV_SETZEN, recht=GREMIEN)
def aktiv_setzen(kontext: Kontext) -> HandlerResult:
    """Gremium deaktivieren (statt löschen, die Historie bleibt) oder wieder aktivieren."""
    gremium = kontext.hole(SessionOrganization, kontext.inhalt["organization"], meldung=GREMIUM_UNBEKANNT, sperren=True)
    aktiv = bool(kontext.inhalt["active"])
    if gremium.is_active != aktiv:
        gremium.is_active = aktiv
        # Aktiv kennt das kanonische Modell nicht; gemeldet wird nur, was sich dort ändert
        with hub_events.track(kontext.tenant) as tracked:
            tracked.organization(gremium)
            gremium.save()
    return kontext.quittung(gremium, aktiv=aktiv)


# =============================================================================
# Wahlperioden
# =============================================================================


@befehl(PERIODE_ANLEGEN, recht=EINSTELLUNGEN)
def periode_anlegen(kontext: Kontext) -> HandlerResult:
    """Wahlperiode anlegen; Perioden überschneiden sich nie."""
    inhalt = kontext.inhalt
    name = kontext.texte("name")["name"]
    beginn, ende = _datum(inhalt.get("start_date")), _datum(inhalt.get("end_date"))
    _periode_pruefen(kontext, beginn, ende)
    with hub_events.track(kontext.tenant) as tracked:
        periode = SessionLegislativeTerm.objects.create(
            tenant=kontext.tenant, name=name, number=inhalt.get("number"), start_date=beginn, end_date=ende
        )
        tracked.legislative_term(periode, created=True)
    return kontext.quittung(periode)


@befehl(PERIODE_AENDERN, recht=EINSTELLUNGEN)
def periode_aendern(kontext: Kontext) -> HandlerResult:
    """Name, Nummer oder Zeitraum ändern; nur die genannten Felder, ``null`` leert sie."""
    inhalt = kontext.inhalt
    periode = _periode(kontext)
    beginn = _datum(inhalt["start_date"]) if "start_date" in inhalt else periode.start_date
    ende = _datum(inhalt["end_date"]) if "end_date" in inhalt else periode.end_date
    _periode_pruefen(kontext, beginn, ende, ausser=periode.pk)
    if "name" in inhalt:
        periode.name = kontext.texte("name")["name"]
    if "number" in inhalt:
        periode.number = inhalt["number"]
    periode.start_date, periode.end_date = beginn, ende
    with hub_events.track(kontext.tenant) as tracked:
        tracked.legislative_term(periode)
        periode.save()
    return kontext.quittung(periode)


@befehl(PERIODE_LOESCHEN, recht=EINSTELLUNGEN)
def periode_loeschen(kontext: Kontext) -> HandlerResult:
    """Wahlperiode löschen, nur ohne zugeordnete Sitzungen und Besetzungen (sonst 409)."""
    periode = _periode(kontext)
    if periode.meetings.exists() or periode.memberships.exists():
        raise CommandError.of(
            409,
            "wahlperiode-in-gebrauch",
            f"Wahlperiode „{periode.name}“ kann nicht gelöscht werden — es sind Sitzungen oder Besetzungen zugeordnet.",
        )
    quittung = kontext.quittung(periode)
    # Drehscheibe (Issue #860): ris.object.depublished (quelle_geloescht)
    with hub_events.track(kontext.tenant) as tracked:
        tracked.legislative_term(periode)
        periode.delete()
    return quittung


@befehl(PERIODE_WECHSELN, recht=EINSTELLUNGEN)
def periode_wechseln(kontext: Kontext) -> HandlerResult:
    """
    Neue Wahlperiode beginnen (Issue #39): laufende Besetzungen enden am Vortag und werden übernommen (``carry``)
    oder nur beendet (``fresh``); ganz oder gar nicht. Die Quittung nennt die Zahlen für die Meldung.
    """
    inhalt = kontext.inhalt
    name = kontext.texte("name")["name"]
    beginn = _datum(inhalt["start_date"])
    if beginn is None:
        # Der Vertrag verlangt den Beginn; leer heißt: kein Datum
        raise CommandError.rule("Bitte Name und Beginn der neuen Wahlperiode angeben.", "start_date")
    ende = _datum(inhalt.get("end_date"))
    if ende is not None and beginn > ende:
        raise CommandError.rule(PERIODE_VERKEHRT, "end_date")
    modus = inhalt.get("mode", membership_service.MODE_CARRY)
    fehler = membership_service.term_change_error(kontext.tenant, beginn, ende)
    if fehler:
        raise CommandError.rule(fehler, "start_date")
    wechsel = membership_service.change_term(
        kontext.tenant, name=name, number=inhalt.get("number"), start_date=beginn, end_date=ende, mode=modus
    )
    alt, neu = wechsel.old_term, wechsel.new_term
    kontext.protokoll(
        "update",
        neu,
        periodenwechsel={
            "alte_periode": alt.name if alt else None,
            "neue_periode": neu.name,
            "modus": "Besetzungen übernommen" if modus == membership_service.MODE_CARRY else "Neu besetzen",
            "beendete_besetzungen": wechsel.ended,
            "uebernommene_besetzungen": wechsel.carried,
            "bereits_neue_besetzungen": wechsel.already_new,
        },
    )
    return kontext.quittung(neu, beendet=wechsel.ended, uebernommen=wechsel.carried, modus=modus)


# =============================================================================
# Hilfen
# =============================================================================


def _datum(wert: Any) -> date | None:
    """Datum aus dem Inhalt (Format im Vertrag geprüft); fehlt es oder ist es ``null``: ``None``."""
    if not wert:
        return None
    try:
        return date.fromisoformat(str(wert))
    except ValueError:
        raise CommandError.invalid("Bitte die Angaben prüfen.", {"date": "ist kein gültiges Datum"}) from None


def _person(kontext: Kontext, kennung: Any, feld: str, meldung: str) -> SessionPerson:
    """Person dieses Mandanten; fremd oder unbekannt: 422 mit der Meldung der Oberfläche."""
    person = SessionPerson.objects.filter(pk=kennung, tenant=kontext.tenant).first()
    if person is None:
        raise CommandError.rule(meldung, feld)
    return person


def _besetzung(kontext: Kontext) -> Any:
    """Besetzung eines Gremiums dieses Mandanten, gesperrt bis zum Ende des Befehls; sonst 404."""
    besetzung = (
        SessionOrganizationMembership.objects.select_for_update(of=("self",))
        .select_related("organization", "person")
        .filter(pk=kontext.inhalt["membership"], organization__tenant=kontext.tenant)
        .first()
    )
    if besetzung is None:
        raise CommandError.of(404, "nicht-gefunden", BESETZUNG_UNBEKANNT)
    return besetzung


def _periode(kontext: Kontext) -> Any:
    return kontext.hole(
        SessionLegislativeTerm, kontext.inhalt["legislativeterm"], meldung=PERIODE_UNBEKANNT, sperren=True
    )


def _funktion(code: str) -> str:
    """Funktion aus den Funktionen des Modells, sonst 422."""
    erlaubt = {wert for wert, _ in SessionOrganizationMembership._meta.get_field("role").choices or ()}
    if code not in erlaubt:
        raise CommandError.rule(FUNKTION_UNBEKANNT, "role")
    return code


def _abberufung_moeglich(gremium: Any, rolle: str) -> bool:
    """Abberufung mit Sperrvermerk gibt es nur für den Vorsitz eines Ausschusses (§ 71 Abs. 8 NKomVG)."""
    return rolle == "chair" and gremium.organization_type == "committee"


def _periode_pruefen(kontext: Kontext, beginn: date | None, ende: date | None, *, ausser: Any = None) -> None:
    """
    Beginn nicht nach dem Ende, keine Überschneidung mit einer anderen Periode: Sonst ist die aktuelle Periode bzw. die
    Periode eines Datums (Sitzungen, Besetzungen, Platzhalter {wp}) nicht eindeutig.
    """
    if beginn and ende and beginn > ende:
        raise CommandError.rule(PERIODE_VERKEHRT, "end_date")
    konflikt = membership_service.term_overlap(kontext.tenant, beginn, ende, exclude_pk=ausser)
    if konflikt is not None and (beginn or ende):
        raise CommandError.rule(f"Der Zeitraum überschneidet sich mit der Wahlperiode „{konflikt.name}“.", "start_date")
