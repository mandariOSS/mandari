# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mitglieder der Organisation als Befehle (Issue #1590): alles, was die Seite eines Mitglieds ändert.

Gremien, Fachgebiete, Rollen, Einzelrechte, Zugang (deaktivieren, reaktivieren, entfernen, „Nur Lesen“ mit Löschung
nach 30 Tagen und deren Rücknahme), Eigentümerschaft, Verknüpfung mit der RIS-Person und Vereidigung. Die Fachregeln
stehen unverändert in den Diensten (``apps/work/organization/services.py``, ``auslauf.py``); die Befehle rufen sie
auf und geben ihre Hindernisse mit demselben Satz zurück (``_dienste.dienstfehler``).

Rechte wie auf der Seite: Sie zu öffnen braucht „Mitglieder ansehen“, jede Änderung „Mitglieder bearbeiten“
(Administratoren immer), Rollen vergeben zusätzlich „Rollen zuweisen“, Deaktivieren, Entfernen und „Nur Lesen“
zusätzlich „Mitglieder entfernen“. Was darüber hinaus gilt (keine Rechteausweitung, mindestens ein Administrator, nur
der Eigentümer überträgt die Eigentümerschaft), prüfen die Dienste mit der Mitgliedschaft des Befehls.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from apps.common.params import uuid_param
from hub.commands import HandlerResult

from ..organization import auslauf, selectors, services
from . import Kontext, befehl
from ._dienste import dienstfehler, nicht_gefunden, verweigert

GREMIEN: Final = "work.membership.assign_committees"
FACHGEBIETE: Final = "work.membership.assign_topics"
ROLLEN: Final = "work.membership.assign_roles"
EINZELRECHTE: Final = "work.membership.update_permissions"
DEAKTIVIEREN: Final = "work.membership.deactivate"
REAKTIVIEREN: Final = "work.membership.reactivate"
ENTFERNEN: Final = "work.membership.remove"
LOESCHUNG_PLANEN: Final = "work.membership.schedule_deletion"
LOESCHUNG_ZURUECK: Final = "work.membership.cancel_deletion"
EIGENTUEMER: Final = "work.organization.transfer_ownership"
RIS_VERKNUEPFEN: Final = "work.membership.link_person"
RIS_LOESEN: Final = "work.membership.unlink_person"
VORSCHLAEGE: Final = "work.membership.apply_committee_suggestions"
VEREIDIGUNG: Final = "work.membership.update_sworn_in"

#: Recht, die Seite eines Mitglieds zu öffnen; jede Änderung prüft dazu „Mitglieder bearbeiten“
SEITE: Final = "members.view"

UNBEKANNT: Final = "Das Mitglied ist nicht bekannt."
PERSON_UNBEKANNT: Final = "Die RIS-Person ist nicht bekannt."
#: Sätze der Seite bei fehlendem Recht (``MemberDetailView``)
KEIN_BEARBEITEN: Final = "Keine Berechtigung zum Bearbeiten von Mitgliedern."
KEINE_ROLLEN: Final = "Keine Berechtigung zum Zuweisen von Rollen."
KEIN_DEAKTIVIEREN: Final = "Keine Berechtigung zum Deaktivieren von Mitgliedern."
KEIN_ENTFERNEN: Final = "Keine Berechtigung zum Entfernen von Mitgliedern."


def _mitglied(kontext: Kontext, *, aktion: tuple[str, str] | None = None) -> Any:
    """
    Mitgliedschaft der Organisation, wenn die Person Mitglieder bearbeiten darf, sonst 403 mit dem Satz der Seite.

    ``aktion``: zusätzliches Recht der Handlung und der Satz, wenn es fehlt.
    """
    if not (kontext.darf("members.edit") or selectors.permission_checker(kontext.membership).is_admin()):
        raise verweigert(KEIN_BEARBEITEN)
    if aktion is not None and not kontext.darf(aktion[0]):
        raise verweigert(aktion[1])
    from apps.tenants.models import Membership

    return kontext.hole(Membership, kontext.inhalt["membership"], meldung=UNBEKANNT)


def _kennungen(kontext: Kontext, feld: str) -> list[str]:
    return [str(kennung) for kennung in kontext.inhalt.get(feld, [])]


@befehl(GREMIEN, recht=SEITE)
def gremien_zuordnen(kontext: Kontext) -> HandlerResult:
    """Gremien der verknüpften Kommune(n) zuordnen; die Liste ersetzt die bisherige."""
    mitglied = _mitglied(kontext)
    with dienstfehler(feld="committees"):
        services.update_member_committees(kontext.organization, mitglied, _kennungen(kontext, "committees"))
    kontext.protokoll("update", mitglied, gremien=mitglied.oparl_committees.count())
    return kontext.quittung(mitglied)


@befehl(FACHGEBIETE, recht=SEITE)
def fachgebiete_zuordnen(kontext: Kontext) -> HandlerResult:
    """Fachgebiete aus dem Themenkatalog zuordnen; die Liste ersetzt die bisherige."""
    mitglied = _mitglied(kontext)
    services.update_member_expertise(kontext.organization, mitglied, _kennungen(kontext, "topics"))
    kontext.protokoll("update", mitglied, fachgebiete=mitglied.expertise_topics.count())
    return kontext.quittung(mitglied)


@befehl(ROLLEN, recht=SEITE, nur_person=True, bestaetigung=True)
def rollen_zuordnen(kontext: Kontext) -> HandlerResult:
    """Rollen zuordnen (keine Rechteausweitung, mindestens ein Administrator); die Liste ersetzt die bisherige."""
    mitglied = _mitglied(kontext, aktion=("members.manage_roles", KEINE_ROLLEN))
    with dienstfehler(feld="roles"):
        services.update_member_roles(kontext.organization, mitglied, kontext.membership, _kennungen(kontext, "roles"))
    return kontext.quittung(mitglied)


@befehl(EINZELRECHTE, recht=SEITE, nur_person=True, bestaetigung=True)
def einzelrechte_aendern(kontext: Kontext) -> HandlerResult:
    """Zusätzliche und verweigerte Einzelrechte (nur Administratoren); beide Listen ersetzen die bisherigen."""
    mitglied = _mitglied(kontext)
    with dienstfehler():
        services.update_member_permissions(
            mitglied,
            kontext.membership,
            [str(code) for code in kontext.inhalt.get("individual_permissions", [])],
            [str(code) for code in kontext.inhalt.get("denied_permissions", [])],
        )
    return kontext.quittung(mitglied)


@befehl(DEAKTIVIEREN, recht=SEITE, nur_person=True)
def deaktivieren(kontext: Kontext) -> HandlerResult:
    """Mitglied deaktivieren; offene Einladungen der Person verfallen."""
    mitglied = _mitglied(kontext, aktion=("members.remove", KEIN_DEAKTIVIEREN))
    with dienstfehler():
        services.deactivate_member(kontext.organization, mitglied, kontext.person)
    return kontext.quittung(mitglied)


def rueckkehr_mit_verwaltungsrechten(inhalt: Mapping[str, Any], mandant: str) -> bool:
    """
    Kehrt mit dieser Mitgliedschaft jemand zurück, der die Organisation verwalten darf? Das ist so heikel, wie die Rolle
    neu zu vergeben.
    """
    kennung = uuid_param(str(inhalt.get("membership", "")))
    return kennung is not None and selectors.mitgliedschaft_verwaltet(mandant, pk=kennung)


@befehl(REAKTIVIEREN, recht=SEITE, nur_person=True, bestaetigung=rueckkehr_mit_verwaltungsrechten)
def reaktivieren(kontext: Kontext) -> HandlerResult:
    """Deaktivierte Mitgliedschaft wieder aktivieren und die Person per Mail informieren."""
    mitglied = _mitglied(kontext)
    with dienstfehler():
        mail = services.reactivate_member(kontext.organization, mitglied, kontext.membership)
    return kontext.quittung(mitglied, mail=bool(mail))


@befehl(ENTFERNEN, recht=SEITE, nur_person=True)
def entfernen(kontext: Kontext) -> HandlerResult:
    """Mitglied endgültig entfernen; Inhalte der Organisation bleiben, persönliche Daten entfallen."""
    mitglied = _mitglied(kontext, aktion=("members.remove", KEIN_ENTFERNEN))
    quittung = kontext.quittung(mitglied)
    with dienstfehler():
        services.remove_member(kontext.organization, mitglied, kontext.person)
    return quittung


@befehl(LOESCHUNG_PLANEN, recht=SEITE, nur_person=True)
def loeschung_planen(kontext: Kontext) -> HandlerResult:
    """„Nur Lesen, Löschung nach 30 Tagen“ (Issue #1237) und Mail an die Person."""
    mitglied = _mitglied(kontext, aktion=("members.remove", KEIN_ENTFERNEN))
    with dienstfehler():
        mail = auslauf.schedule_member_deletion(kontext.organization, mitglied, kontext.person)
    loeschung = mitglied.deletion_scheduled_at
    return kontext.quittung(
        mitglied, mail=bool(mail), deletion_scheduled_at=loeschung.isoformat() if loeschung else None
    )


@befehl(LOESCHUNG_ZURUECK, recht=SEITE, nur_person=True)
def loeschung_zuruecknehmen(kontext: Kontext) -> HandlerResult:
    """Geplante Löschung zurücknehmen; die Mitgliedschaft bleibt deaktiviert."""
    mitglied = _mitglied(kontext, aktion=("members.remove", KEIN_ENTFERNEN))
    with dienstfehler():
        auslauf.cancel_member_deletion(kontext.organization, mitglied, kontext.person)
    return kontext.quittung(mitglied)


@befehl(EIGENTUEMER, recht=SEITE, nur_person=True, bestaetigung=True)
def eigentuemer_uebertragen(kontext: Kontext) -> HandlerResult:
    """Eigentümerschaft auf ein aktives Mitglied übertragen (nur durch den Eigentümer)."""
    mitglied = _mitglied(kontext)
    with dienstfehler():
        services.transfer_ownership(kontext.organization, mitglied, kontext.person)
    kontext.protokoll("update", mitglied, eigentuemer=True)
    return kontext.quittung(mitglied)


@befehl(RIS_VERKNUEPFEN, recht=SEITE)
def ris_person_verknuepfen(kontext: Kontext) -> HandlerResult:
    """Mitglied mit einer RIS-Person der verknüpften Kommune(n) verbinden."""
    mitglied = _mitglied(kontext)
    with dienstfehler(feld="person"), nicht_gefunden(PERSON_UNBEKANNT):
        # Ohne Person meldet der Dienst den Satz der Seite („ungültige Person“)
        services.link_oparl_person(kontext.organization, mitglied, kontext.inhalt.get("person"))
    kontext.protokoll("update", mitglied, ris_person=str(mitglied.oparl_person_id))
    return kontext.quittung(mitglied, person=str(mitglied.oparl_person_id))


@befehl(RIS_LOESEN, recht=SEITE)
def ris_person_loesen(kontext: Kontext) -> HandlerResult:
    """Verknüpfung mit der RIS-Person entfernen."""
    mitglied = _mitglied(kontext)
    services.unlink_oparl_person(mitglied)
    kontext.protokoll("update", mitglied, ris_person=None)
    return kontext.quittung(mitglied)


@befehl(VORSCHLAEGE, recht=SEITE)
def gremien_vorschlaege_uebernehmen(kontext: Kontext) -> HandlerResult:
    """Gremien aus den aktiven RIS-Mitgliedschaften der verknüpften Person übernehmen."""
    mitglied = _mitglied(kontext)
    with dienstfehler():
        anzahl = services.apply_committee_suggestions(kontext.organization, mitglied)
    kontext.protokoll("update", mitglied, gremien=anzahl)
    return kontext.quittung(mitglied, committees=anzahl)


@befehl(VEREIDIGUNG, recht=SEITE)
def vereidigung_aendern(kontext: Kontext) -> HandlerResult:
    """Vereidigung vermerken oder entfernen (die eigene nur durch Administratoren)."""
    mitglied = _mitglied(kontext)
    vereidigt = bool(kontext.inhalt["is_sworn_in"])
    with dienstfehler():
        services.update_sworn_in(mitglied, kontext.membership, vereidigt)
    return kontext.quittung(mitglied, is_sworn_in=vereidigt)
