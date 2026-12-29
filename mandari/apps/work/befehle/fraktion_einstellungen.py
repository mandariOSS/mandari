# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einstellungen › Fraktionssitzungen als Befehle (Issue #1590, Befehlsschicht #1588).

Die Seite (``apps/work/organization/views/team.py``, ``OrganizationFactionSettingsView``) liest nur das Formular
(``apps/work/organization/fraktion_einstellungen.py``, Abschnitt „Formular“); geprüft und geschrieben wird hier mit den
bestehenden Diensten aus ``apps/work/organization/services.py``. Deren Hindernisse kommen mit demselben Satz als 422
``unzulaessig`` (``_dienste.dienstfehler``). Recht ist überall „Fraktionssitzungen vollständig verwalten“; Reihen,
Ausnahmen, Ausfallregeln und Punkte der Standard-Tagesordnung anderer Organisationen sind 404.

- **Einstellungen:** ``work.organization.configure_faction_meetings``: einzelne Felder (``fields``, sofort speichern)
  oder das ganze Formular wie bisher.
- **Sitzungsreihen:** ``work.factionmeetingschedule.create``, ``.update``, ``.configure_automation``, ``.toggle``,
  ``.delete`` (dazu „Fraktionssitzungen löschen“ und der Name als Bestätigung) und ``.restore_date`` (gelöschten Termin
  wiederherstellen); Ausnahmezeiträume ``work.factionmeetingexception.create``/``.delete``, Ausfallregeln
  ``work.factionsuspensionrule.create``/``.delete``.
- **Standard-Tagesordnung:** ``work.factionstandardagendaitem.create``, ``.apply_suggestion``, ``.move``, ``.delete``;
  nichtöffentliche Punkte nur für Vereidigte.

Das Änderungsprotokoll schreiben für Reihen, Ausnahmen, Regeln und Standard-TOPs die Model-Signale von
``apps.work.faction.audit`` mit der Mitgliedschaft des Befehls; die Einstellungen der Organisation protokolliert der
Befehl selbst (nur die Namen der Felder).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from hub.commands import CommandError, HandlerResult

from ..organization import services
from . import Kontext, befehl
from ._dienste import dienstfehler, verweigert

EINSTELLEN: Final = "work.organization.configure_faction_meetings"
REIHE_ANLEGEN: Final = "work.factionmeetingschedule.create"
REIHE_AENDERN: Final = "work.factionmeetingschedule.update"
AUTOMATIK: Final = "work.factionmeetingschedule.configure_automation"
REIHE_UMSCHALTEN: Final = "work.factionmeetingschedule.toggle"
REIHE_LOESCHEN: Final = "work.factionmeetingschedule.delete"
TERMIN_WIEDERHERSTELLEN: Final = "work.factionmeetingschedule.restore_date"
AUSNAHME_ANLEGEN: Final = "work.factionmeetingexception.create"
AUSNAHME_LOESCHEN: Final = "work.factionmeetingexception.delete"
REGEL_ANLEGEN: Final = "work.factionsuspensionrule.create"
REGEL_LOESCHEN: Final = "work.factionsuspensionrule.delete"
STANDARD_ANLEGEN: Final = "work.factionstandardagendaitem.create"
STANDARD_VORSCHLAG: Final = "work.factionstandardagendaitem.apply_suggestion"
STANDARD_VERSCHIEBEN: Final = "work.factionstandardagendaitem.move"
STANDARD_LOESCHEN: Final = "work.factionstandardagendaitem.delete"


#: Recht der ganzen Seite
VERWALTEN: Final = "faction.manage"

#: Feste Meldungen (wie die der Dienste)
REIHE_UNBEKANNT: Final = "Sitzungsreihe nicht gefunden."
TERMIN_UNBEKANNT: Final = "Gelöschter Termin nicht gefunden."
AUSNAHME_UNBEKANNT: Final = "Ausnahme nicht gefunden."
REGEL_UNBEKANNT: Final = "Ausfallregel nicht gefunden."
GREMIUM_UNBEKANNT: Final = "Gremium nicht gefunden."
STANDARD_UNBEKANNT: Final = "Standard-TOP nicht gefunden."

#: Schalter im Inhalt, die der Dienst als Formularfeld „on“ liest
_AUS_FORMULAR_EINGELADENE: Final = "include_invited"


def formular(inhalt: Mapping[str, Any], **zusatz: str) -> dict[str, str]:
    """
    Inhalt des Befehls als Formular, wie es die Dienste lesen: Schalter als ``on`` (aus: fehlt), Zahlen als Text.

    Listen (``fields``) gehören nicht ins Formular; ``zusatz`` ergänzt Felder unter dem Namen des Dienstes.
    """
    werte: dict[str, str] = {}
    for name, wert in inhalt.items():
        if isinstance(wert, bool):
            if wert:
                werte[name] = "on"
        elif isinstance(wert, (int, str)):
            werte[name] = str(wert)
    return {**werte, **zusatz}


def _reihe(kontext: Kontext, *, sperren: bool = False) -> Any:
    from apps.work.faction.models import FactionMeetingSchedule

    return kontext.hole(FactionMeetingSchedule, kontext.inhalt["schedule"], meldung=REIHE_UNBEKANNT, sperren=sperren)


def _standard_top(kontext: Kontext) -> Any:
    """Punkt der Standard-Tagesordnung; nichtöffentliche nur für Vereidigte, sonst 404 (NÖ strikt, Issue #64)."""
    from apps.work.faction.models import FactionStandardAgendaItem
    from apps.work.faction.visibility import can_view_internal

    item = kontext.hole(FactionStandardAgendaItem, kontext.inhalt["item"], meldung=STANDARD_UNBEKANNT)
    if item.visibility == "internal" and not can_view_internal(kontext.membership):
        raise CommandError.of(404, "nicht-gefunden", STANDARD_UNBEKANNT)
    return item


def _vereidigt(kontext: Kontext) -> bool:
    from apps.work.faction.visibility import can_view_internal

    return bool(can_view_internal(kontext.membership))


# =============================================================================
# Einstellungen
# =============================================================================


@befehl(EINSTELLEN, recht=VERWALTEN)
def einstellen(kontext: Kontext) -> HandlerResult:
    """Einstellungen der Fraktionssitzungen speichern: die genannten Felder oder das ganze Formular."""
    felder = kontext.inhalt.get("fields")
    organisation = kontext.organization
    # Fehlt ein Schalter zu Vorlagen aus dem RIS im ganzen Formular, bleibt die Einstellung; ein ausdrückliches Aus gilt
    aus = {name: "" for name in services.FACTION_RIS_SWITCHES if kontext.inhalt.get(name) is False}
    with dienstfehler():
        services.save_faction_settings(
            organisation,
            kontext.membership,
            formular(kontext.inhalt, **aus),
            fields=[str(feld) for feld in felder] if felder is not None else None,
        )
    gespeichert = (
        sorted({str(feld) for feld in felder}) if felder is not None else sorted(services.FACTION_SETTINGS_FIELDS)
    )
    kontext.protokoll("update", organisation, beschreibung="Einstellungen der Fraktionssitzungen", felder=gespeichert)
    return kontext.quittung(organisation)


# =============================================================================
# Sitzungsreihen
# =============================================================================


@befehl(REIHE_ANLEGEN, recht=VERWALTEN)
def reihe_anlegen(kontext: Kontext) -> HandlerResult:
    """Sitzungsreihe anlegen; die Termine erzeugt Work nach dem Festschreiben sofort."""
    form = formular(kontext.inhalt)
    with dienstfehler():
        reihe = services.add_schedule(
            kontext.organization,
            services.ScheduleInput(
                name=form.get("name", "").strip(),
                time=form.get("time", "").strip(),
                weekday_raw=form.get("weekday", "0"),
                duration_raw=form.get("duration_minutes", "120"),
                recurrence=form.get("recurrence", "weekly"),
                default_location=form.get("default_location", "").strip(),
                default_video_link=form.get("default_video_link", "").strip(),
                automation=services.schedule_automation_from_form(form),
            ),
        )
    return kontext.quittung(reihe)


@befehl(REIHE_AENDERN, recht=VERWALTEN)
def reihe_aendern(kontext: Kontext) -> HandlerResult:
    """Angaben der Reihe ersetzen; die Quittung nennt, was sich an den kommenden Terminen ändert (nur Zahlen)."""
    from apps.work.faction import reihe as reihen

    reihe = _reihe(kontext)
    form = formular(kontext.inhalt, schedule_id=str(reihe.pk))
    form.pop(_AUS_FORMULAR_EINGELADENE, None)
    if kontext.inhalt.get(_AUS_FORMULAR_EINGELADENE):
        form[reihen.EINGELADENE_FELD] = "on"
    with dienstfehler():
        reihe, plan = services.update_schedule(kontext.organization, kontext.membership, form)
    return kontext.quittung(reihe, **plan.zahlen())


@befehl(AUTOMATIK, recht=VERWALTEN)
def automatik(kontext: Kontext) -> HandlerResult:
    """Zu- und Absagen und automatische Einladung der Reihe; data.updated: angepasste kommende Termine."""
    reihe = _reihe(kontext)
    with dienstfehler():
        reihe, angepasst = services.update_schedule_automation(
            kontext.organization, reihe.pk, services.schedule_automation_from_form(formular(kontext.inhalt))
        )
    return kontext.quittung(reihe, updated=angepasst)


@befehl(REIHE_UMSCHALTEN, recht=VERWALTEN)
def reihe_umschalten(kontext: Kontext) -> HandlerResult:
    """Reihe pausieren oder fortsetzen; data.active: der neue Stand."""
    reihe = _reihe(kontext)
    with dienstfehler():
        reihe = services.toggle_schedule(kontext.organization, reihe.pk)
    return kontext.quittung(reihe, active=bool(reihe.is_active))


@befehl(REIHE_LOESCHEN, recht=VERWALTEN)
def reihe_loeschen(kontext: Kontext) -> HandlerResult:
    """Reihe endgültig löschen (Sitzungen bleiben), nur mit „Fraktionssitzungen löschen“ und dem Namen (Issue #897)."""
    from apps.work.faction import deletion

    reihe = _reihe(kontext)
    if not deletion.can_delete(kontext.membership):
        raise verweigert(deletion.NOT_ALLOWED)
    quittung = kontext.quittung(reihe)
    with dienstfehler(feld="confirmation"):
        services.delete_schedule(
            kontext.organization,
            kontext.membership,
            {"schedule_id": str(reihe.pk), "confirmation": str(kontext.inhalt["confirmation"])},
        )
    return quittung


@befehl(TERMIN_WIEDERHERSTELLEN, recht=VERWALTEN)
def termin_wiederherstellen(kontext: Kontext) -> HandlerResult:
    """Ausnahme „Gelöscht“ entfernen und den Termin wieder anlegen; data: Datum und ob er wieder angelegt ist."""
    from apps.work.faction.models import FactionMeetingException

    ausnahme = kontext.hole(
        FactionMeetingException.objects.filter(exception_type="deleted"),
        kontext.inhalt["exception"],
        meldung=TERMIN_UNBEKANNT,
        schedule__organization=kontext.organization,
    )
    reihe = ausnahme.schedule
    with dienstfehler():
        datum, angelegt = services.restore_deleted_date(kontext.organization, {"exception_id": str(ausnahme.pk)})
    return kontext.quittung(reihe, date=datum.isoformat(), created=bool(angelegt))


# =============================================================================
# Ausnahmen und Ausfallregeln
# =============================================================================


@befehl(AUSNAHME_ANLEGEN, recht=VERWALTEN)
def ausnahme_anlegen(kontext: Kontext) -> HandlerResult:
    """Ausnahmezeitraum eintragen; data.cancelled: schon angelegte Termine, die entfallen."""
    from apps.work.faction.models import FactionMeetingException

    reihe = _reihe(kontext)
    form = formular(kontext.inhalt)
    with dienstfehler():
        entfallen = services.add_schedule_exception(
            kontext.organization,
            reihe.pk,
            original_date=form.get("original_date", "").strip(),
            end_date=form.get("end_date", "").strip(),
            reason=form.get("reason", "").strip(),
        )
    ausnahme = FactionMeetingException.objects.get(schedule=reihe, original_date=form["original_date"].strip())
    return kontext.quittung(ausnahme, cancelled=entfallen)


@befehl(AUSNAHME_LOESCHEN, recht=VERWALTEN)
def ausnahme_loeschen(kontext: Kontext) -> HandlerResult:
    """Ausnahme entfernen; schon entfallene Termine bleiben abgesagt."""
    from apps.work.faction.models import FactionMeetingException

    ausnahme = kontext.hole(
        FactionMeetingException,
        kontext.inhalt["exception"],
        meldung=AUSNAHME_UNBEKANNT,
        schedule__organization=kontext.organization,
    )
    quittung = kontext.quittung(ausnahme)
    services.delete_schedule_exception(kontext.organization, ausnahme.pk)
    return quittung


@befehl(REGEL_ANLEGEN, recht=VERWALTEN)
def regel_anlegen(kontext: Kontext) -> HandlerResult:
    """Ausfallregel anlegen (Gremium aus den Kommunen der Organisation); data.cancelled: entfallene Termine."""
    from apps.work.faction.models import FactionSuspensionRule
    from apps.work.organization import selectors

    reihe = _reihe(kontext)
    gremium = selectors.find_ris_organization(kontext.organization, kontext.inhalt["ris_organization"])
    if gremium is None:
        raise CommandError.of(404, "nicht-gefunden", GREMIUM_UNBEKANNT)
    with dienstfehler():
        _name, entfallen = services.add_suspension_rule(kontext.organization, reihe.pk, gremium.pk)
    regel = FactionSuspensionRule.objects.get(schedule=reihe, ris_organization=gremium)
    return kontext.quittung(regel, cancelled=entfallen)


@befehl(REGEL_LOESCHEN, recht=VERWALTEN)
def regel_loeschen(kontext: Kontext) -> HandlerResult:
    """Ausfallregel entfernen."""
    from apps.work.faction.models import FactionSuspensionRule

    regel = kontext.hole(
        FactionSuspensionRule,
        kontext.inhalt["rule"],
        meldung=REGEL_UNBEKANNT,
        schedule__organization=kontext.organization,
    )
    quittung = kontext.quittung(regel)
    services.delete_suspension_rule(kontext.organization, regel.pk)
    return quittung


# =============================================================================
# Standard-Tagesordnung (Issue #872)
# =============================================================================


@befehl(STANDARD_ANLEGEN, recht=VERWALTEN)
def standard_anlegen(kontext: Kontext) -> HandlerResult:
    """Punkt am Ende seines Teils der Standard-Tagesordnung anlegen."""
    from apps.work.faction.models import FactionStandardAgendaItem

    with dienstfehler():
        services.add_standard_agenda_item(
            kontext.organization, formular(kontext.inhalt), may_view_internal=_vereidigt(kontext)
        )
    item = FactionStandardAgendaItem.objects.filter(organization=kontext.organization).latest("created_at")
    return kontext.quittung(item)


@befehl(STANDARD_VORSCHLAG, recht=VERWALTEN)
def standard_vorschlag(kontext: Kontext) -> HandlerResult:
    """Übliche Grundstruktur übernehmen, solange die Standard-Tagesordnung leer ist; data.count: Zahl der Punkte."""
    with dienstfehler():
        anzahl = services.add_standard_agenda_suggestion(kontext.organization)
    return kontext.quittung(kontext.organization, count=anzahl)


@befehl(STANDARD_VERSCHIEBEN, recht=VERWALTEN)
def standard_verschieben(kontext: Kontext) -> HandlerResult:
    """Punkt in seinem Teil um eine Position nach oben oder unten verschieben."""
    item = _standard_top(kontext)
    with dienstfehler(feld="direction"):
        services.move_standard_agenda_item(
            kontext.organization,
            {"item_id": str(item.pk), "direction": str(kontext.inhalt["direction"])},
            may_view_internal=_vereidigt(kontext),
        )
    return kontext.quittung(item)


@befehl(STANDARD_LOESCHEN, recht=VERWALTEN)
def standard_loeschen(kontext: Kontext) -> HandlerResult:
    """Punkt entfernen; TOPs bestehender Sitzungen bleiben."""
    item = _standard_top(kontext)
    quittung = kontext.quittung(item)
    with dienstfehler():
        services.delete_standard_agenda_item(
            kontext.organization, {"item_id": str(item.pk)}, may_view_internal=_vereidigt(kontext)
        )
    return quittung
