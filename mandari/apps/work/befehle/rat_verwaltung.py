# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rat und Verwaltung als Befehle (Issue #1590): Koalition, Ratsfraktionen und Verwaltungskontakte.

- ``work.organization.rename_coalition``: Name der Koalition (etwa „Ampel“).
- ``work.administration_contact.create``, ``.delete``: Kontakte in der Verwaltung, an die Anträge ohne mandari Session
  per E-Mail gehen.
- ``work.council_party.create``, ``.update``, ``.delete``: Ratsfraktionen samt Koalitionszugehörigkeit; der Kurzname
  ist je Organisation eindeutig.

Recht in der Organisation wie auf den Seiten: „Organisationseinstellungen bearbeiten“. Die Regeln stehen unverändert in
den Diensten (``apps/work/organization/services.py``); ihre Hindernisse kommen mit demselben Satz zurück. Kontakte und
Ratsfraktionen schreibt die Mandantenverwaltung (``apps.tenants.schreiben``). Das Änderungsprotokoll nennt nur Objekt
und Kennzeichen, keine Adressen oder Namen von Ansprechpersonen.
"""

from __future__ import annotations

from typing import Any, Final

from hub.commands import HandlerResult

from ..organization import services
from . import Kontext, befehl
from ._dienste import dienstfehler, text

KOALITION: Final = "work.organization.rename_coalition"
KONTAKT_ANLEGEN: Final = "work.administration_contact.create"
KONTAKT_LOESCHEN: Final = "work.administration_contact.delete"
FRAKTION_ANLEGEN: Final = "work.council_party.create"
FRAKTION_AENDERN: Final = "work.council_party.update"
FRAKTION_LOESCHEN: Final = "work.council_party.delete"
RECHT: Final = "organization.edit"

KONTAKT_UNBEKANNT: Final = "Der Kontakt ist nicht bekannt."
FRAKTION_UNBEKANNT: Final = "Die Ratsfraktion ist nicht bekannt."
#: Farbe einer neuen Ratsfraktion ohne Angabe (wie auf der Seite)
FARBE: Final = "#6b7280"


def _fraktion(kontext: Kontext) -> Any:
    from apps.tenants.models import CouncilParty

    return kontext.hole(CouncilParty, kontext.inhalt["council_party"], meldung=FRAKTION_UNBEKANNT, sperren=True)


def _fraktion_angaben(kontext: Kontext, bisher: Any = None) -> services.PartyInput:
    """Angaben einer Ratsfraktion; beim Ändern bleiben nicht genannte Felder, wie sie sind."""
    inhalt = kontext.inhalt

    def wert(feld: str, vorgabe: Any) -> Any:
        return inhalt.get(feld, getattr(bisher, feld, vorgabe))

    return services.PartyInput(
        name=text(inhalt, "name", getattr(bisher, "name", "")),
        short_name=text(inhalt, "short_name", getattr(bisher, "short_name", "")),
        email=text(inhalt, "email", getattr(bisher, "email", "")),
        contact_name=text(inhalt, "contact_name", getattr(bisher, "contact_name", "")),
        contact_phone=text(inhalt, "contact_phone", getattr(bisher, "contact_phone", "")),
        color=text(inhalt, "color", getattr(bisher, "color", FARBE)),
        is_coalition_member=bool(wert("is_coalition_member", False)),
        coalition_order=int(wert("coalition_order", 0)),
        is_active=bool(wert("is_active", True)),
    )


@befehl(KOALITION, recht=RECHT)
def koalition(kontext: Kontext) -> HandlerResult:
    """Name der Koalition; ein leerer Name entfernt ihn."""
    organisation = kontext.organization
    services.update_coalition_name(organisation, text(kontext.inhalt, "coalition_name"))
    kontext.protokoll("update", organisation, bereich="koalition")
    return kontext.quittung(organisation)


@befehl(KONTAKT_ANLEGEN, recht=RECHT)
def kontakt_anlegen(kontext: Kontext) -> HandlerResult:
    """Kontakt in der Verwaltung anlegen; Bezeichnung und E-Mail sind nötig."""
    with dienstfehler():
        kontakt = services.add_admin_contact(
            kontext.organization, text(kontext.inhalt, "label"), text(kontext.inhalt, "email")
        )
    kontext.protokoll("create", kontakt, beschreibung="Verwaltungskontakt")
    return kontext.quittung(kontakt)


@befehl(KONTAKT_LOESCHEN, recht=RECHT)
def kontakt_loeschen(kontext: Kontext) -> HandlerResult:
    """Kontakt in der Verwaltung entfernen."""
    from apps.tenants.models import AdministrationContact

    kontakt = kontext.hole(AdministrationContact, kontext.inhalt["administration_contact"], meldung=KONTAKT_UNBEKANNT)
    quittung = kontext.quittung(kontakt)
    kontext.protokoll("delete", kontakt, beschreibung="Verwaltungskontakt")
    services.delete_admin_contact(kontext.organization, kontakt.pk)
    return quittung


@befehl(FRAKTION_ANLEGEN, recht=RECHT)
def fraktion_anlegen(kontext: Kontext) -> HandlerResult:
    """Ratsfraktion anlegen; Name und Kurzname sind nötig, der Kurzname je Organisation eindeutig."""
    with dienstfehler():
        fraktion = services.add_party(kontext.organization, _fraktion_angaben(kontext))
    kontext.protokoll("create", fraktion, koalition=fraktion.is_coalition_member)
    return kontext.quittung(fraktion)


@befehl(FRAKTION_AENDERN, recht=RECHT)
def fraktion_aendern(kontext: Kontext) -> HandlerResult:
    """Ratsfraktion ändern; nur die genannten Felder."""
    fraktion = _fraktion(kontext)
    with dienstfehler():
        services.update_party(kontext.organization, fraktion, _fraktion_angaben(kontext, fraktion))
    kontext.protokoll("update", fraktion, koalition=fraktion.is_coalition_member, aktiv=fraktion.is_active)
    return kontext.quittung(fraktion)


@befehl(FRAKTION_LOESCHEN, recht=RECHT)
def fraktion_loeschen(kontext: Kontext) -> HandlerResult:
    """Ratsfraktion löschen."""
    fraktion = _fraktion(kontext)
    quittung = kontext.quittung(fraktion)
    kontext.protokoll("delete", fraktion)
    services.delete_party(fraktion)
    return quittung
