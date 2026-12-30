# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rollen der Organisation als Befehle (Issue #1590): anlegen, ändern, löschen, auf den Standard zurücksetzen und
fehlende Standardrollen ergänzen. Recht „Rollen verwalten“.

Dieselben Schutzregeln wie bisher, jetzt auch für Anwendungen (``apps/work/organization/services.py``): Administrator-
Rollen legen nur Administratoren an und ändern nur sie, die eigene Rolle ändern nur Administratoren, niemand gibt einer
Rolle Rechte, die er selbst nicht hat, mindestens ein Administrator bleibt, Systemrollen und zugewiesene Rollen werden
nicht gelöscht. Maßgeblich ist die Mitgliedschaft des Befehls. Die Rolle selbst legt die Mandantenverwaltung an
(``apps.tenants.schreiben``); jede Änderung steht im Änderungsprotokoll der Organisation.
"""

from __future__ import annotations

from typing import Any, Final

from hub.commands import CommandError, HandlerResult

from ..organization import selectors, services
from . import Kontext, befehl
from ._dienste import dienstfehler

ANLEGEN: Final = "work.role.create"
AENDERN: Final = "work.role.update"
LOESCHEN: Final = "work.role.delete"
ZURUECKSETZEN: Final = "work.role.reset_to_default"
STANDARD_ERGAENZEN: Final = "work.role.restore_defaults"
RECHT: Final = "organization.manage_roles"

UNBEKANNT: Final = "Die Rolle ist nicht bekannt."
#: Werte einer neuen Rolle ohne Angabe (wie im Formular)
FARBE: Final = "#6b7280"
PRIORITAET: Final = 50


def _rolle(kontext: Kontext) -> Any:
    from apps.tenants.models import Role

    return kontext.hole(Role, kontext.inhalt["role"], meldung=UNBEKANNT, sperren=True)


def _eingabe(kontext: Kontext, rolle: Any = None) -> services.RoleInput:
    """Felder des Inhalts als Eingabe des Dienstes; beim Ändern bleibt, was der Inhalt nicht nennt."""
    inhalt = kontext.inhalt
    if rolle is None:
        bisher: dict[str, Any] = {
            "name": "",
            "description": "",
            "color": FARBE,
            "priority": PRIORITAET,
            "is_admin": False,
            "require_2fa": False,
            "permissions": [],
        }
    else:
        bisher = {
            "name": rolle.name,
            "description": rolle.description,
            "color": rolle.color,
            "priority": rolle.priority,
            "is_admin": rolle.is_admin,
            "require_2fa": rolle.require_2fa,
            "permissions": sorted(selectors.role_permission_codes(rolle)),
        }
    werte = {feld: inhalt.get(feld, wert) for feld, wert in bisher.items()}
    return services.RoleInput(
        name=str(werte["name"]).strip(),
        description=str(werte["description"]).strip(),
        color=str(werte["color"]).strip(),
        priority_raw=str(werte["priority"]),
        is_admin=bool(werte["is_admin"]),
        require_2fa=bool(werte["require_2fa"]),
        permission_codes=[str(code) for code in werte["permissions"]],
    )


@befehl(ANLEGEN, recht=RECHT, nur_person=True, bestaetigung=True)
def anlegen(kontext: Kontext) -> HandlerResult:
    """Rolle mit Rechten anlegen (Name je Organisation eindeutig)."""
    with dienstfehler(feld="name"):
        rolle = services.create_role(kontext.organization, _eingabe(kontext), kontext.membership)
    return kontext.quittung(rolle)


@befehl(AENDERN, recht=RECHT, nur_person=True, bestaetigung=True)
def aendern(kontext: Kontext) -> HandlerResult:
    """Rolle ändern; nur die genannten Felder, ``permissions`` ersetzt die Rechte ganz."""
    rolle = _rolle(kontext)
    with dienstfehler():
        services.update_role(kontext.organization, rolle, _eingabe(kontext, rolle), kontext.membership)
    return kontext.quittung(rolle)


@befehl(LOESCHEN, recht=RECHT, nur_person=True, bestaetigung=True)
def loeschen(kontext: Kontext) -> HandlerResult:
    """Rolle löschen: keine Systemrolle und keine, die noch zugewiesen ist."""
    rolle = _rolle(kontext)
    quittung = kontext.quittung(rolle)
    with dienstfehler():
        services.delete_role(rolle)
    return quittung


@befehl(ZURUECKSETZEN, recht=RECHT, nur_person=True, bestaetigung=True)
def zuruecksetzen(kontext: Kontext) -> HandlerResult:
    """Standardrolle auf ihre Definition zurücksetzen (Rechte-Invariante wie beim Ändern)."""
    rolle = _rolle(kontext)
    with dienstfehler():
        zurueckgesetzt = services.reset_role(rolle, kontext.membership)
    if not zurueckgesetzt:
        raise CommandError.rule(f"Für '{rolle.name}' existiert keine Standard-Definition.")
    return kontext.quittung(rolle)


@befehl(STANDARD_ERGAENZEN, recht=RECHT, nur_person=True, bestaetigung=True)
def standardrollen_ergaenzen(kontext: Kontext) -> HandlerResult:
    """Fehlende Standardrollen anlegen; bestehende, auch angepasste, bleiben unverändert."""
    angelegt = services.restore_default_roles(kontext.organization)
    return kontext.quittung(kontext.organization, roles=[str(rolle.pk) for rolle in angelegt])
