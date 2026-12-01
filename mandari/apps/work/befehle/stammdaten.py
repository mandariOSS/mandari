# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Stammdaten der Organisation als Befehle (Issue #1590): Einstellungen › Allgemein.

- ``work.organization.update``: Name, Beschreibung, Farben und Logo. Das Logo geht als Anlage des Befehls mit (über die
  Schnittstelle als Teil ``attachment`` einer Anfrage mit ``multipart/form-data``); ``remove_logo`` entfernt es.
- ``work.organization.update_contact``: Kontaktdaten (E-Mail, Telefon, Website, Adresse).
- ``work.organization.assign_parties``: Parteizugehörigkeit; neue Parteien legt nur die Plattform an.
- ``work.organization.update_security``: Zwei-Faktor-Pflicht für alle Mitglieder (Anmeldesicherheit, Issue #1230).

Rechte wie auf der Seite: Sie zu öffnen braucht „Organisation ansehen“, jede Änderung „Organisationseinstellungen
bearbeiten“; fehlt es, kommt 403 mit dem Satz der Seite. Die Regeln stehen unverändert in den Diensten
(``apps/work/organization/services.py``); ihre Hindernisse kommen mit demselben Satz zurück. Die Spalten der Organisation
schreibt die Mandantenverwaltung (``apps.tenants.schreiben``).
"""

from __future__ import annotations

from typing import Any, Final

from hub.commands import HandlerResult

from ..organization import services
from . import Kontext, befehl, formulare
from ._dienste import dienstfehler, text, verweigert

ALLGEMEIN: Final = "work.organization.update"
KONTAKT: Final = "work.organization.update_contact"
PARTEIEN: Final = "work.organization.assign_parties"
SICHERHEIT: Final = "work.organization.update_security"

#: Recht, die Seite zu öffnen; jede Änderung prüft dazu „Organisationseinstellungen bearbeiten“
SEITE: Final = "organization.view"
BEARBEITEN: Final = "organization.edit"
#: Satz der Seite bei fehlendem Recht (``OrganizationSettingsView``)
KEIN_BEARBEITEN: Final = "Keine Berechtigung zum Bearbeiten."


def _darf_bearbeiten(kontext: Kontext) -> None:
    if not kontext.darf(BEARBEITEN):
        raise verweigert(KEIN_BEARBEITEN)


@befehl(ALLGEMEIN, recht=SEITE)
def allgemein(kontext: Kontext) -> HandlerResult:
    """Name, Beschreibung, Farben und Logo; fehlende oder ungültige Farben lassen die bisherigen stehen."""
    _darf_bearbeiten(kontext)
    organisation = kontext.organization
    inhalt = kontext.inhalt
    logo = formulare.dateien(kontext, "logo")
    with dienstfehler(feld="name"):
        services.update_general_settings(
            organisation,
            name=text(inhalt, "name", organisation.name),
            description=text(inhalt, "description", organisation.description),
            primary_color=text(inhalt, "primary_color"),
            secondary_color=text(inhalt, "secondary_color"),
            logo=logo[0] if logo else None,
            remove_logo=bool(inhalt.get("remove_logo", False)),
        )
    kontext.protokoll("update", organisation, bereich="allgemein", logo=bool(organisation.logo))
    return kontext.quittung(organisation)


@befehl(KONTAKT, recht=SEITE)
def kontakt(kontext: Kontext) -> HandlerResult:
    """Kontaktdaten; nur die genannten Felder ändern sich."""
    _darf_bearbeiten(kontext)
    organisation = kontext.organization
    inhalt = kontext.inhalt
    with dienstfehler():
        services.update_contact_settings(
            organisation,
            contact_email=text(inhalt, "contact_email", organisation.contact_email),
            contact_phone=text(inhalt, "contact_phone", organisation.contact_phone),
            website=text(inhalt, "website", organisation.website),
            address=text(inhalt, "address", organisation.address),
        )
    kontext.protokoll("update", organisation, bereich="kontakt")
    return kontext.quittung(organisation)


@befehl(PARTEIEN, recht=SEITE)
def parteien(kontext: Kontext) -> HandlerResult:
    """Parteizugehörigkeit ersetzen; die primäre Parteigruppe bleibt immer verknüpft."""
    _darf_bearbeiten(kontext)
    organisation = kontext.organization
    kennungen = [str(kennung) for kennung in kontext.inhalt.get("parties", [])]
    with dienstfehler(feld="new_party"):
        services.update_parties(organisation, kennungen, text(kontext.inhalt, "new_party"))
    anzahl: Any = organisation.parties.count()
    kontext.protokoll("update", organisation, bereich="parteien", parteien=anzahl)
    return kontext.quittung(organisation)


@befehl(SICHERHEIT, recht=SEITE, nur_person=True)
def sicherheit(kontext: Kontext) -> HandlerResult:
    """Zwei-Faktor-Pflicht für alle Mitglieder ein- oder ausschalten."""
    _darf_bearbeiten(kontext)
    organisation = kontext.organization
    pflicht = bool(kontext.inhalt["require_2fa"])
    services.update_two_factor_requirement(organisation, required=pflicht)
    kontext.protokoll("update", organisation, bereich="sicherheit", zwei_faktor_pflicht=pflicht)
    return kontext.quittung(organisation, require_2fa=pflicht)
