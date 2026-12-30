# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Daten und Datenschutz der Person als Befehle (Issue #1590): Profil › Daten & Datenschutz und die Auslauf-Seite.

- ``work.data_export.create``: Export der eigenen Daten (JSON oder PDF) anstoßen; während eines laufenden geht es nicht
  (409 ``export-laeuft`` mit dem Satz der Seite, die ihn als Hinweis zeigt). Auch im Auslauf „Nur Lesen, Löschung
  nach 30 Tagen“ (Issue #1237), dort ohne Rechte.
- ``work.data_export.delete``: eigenen Export samt Datei löschen.
- ``work.membership.leave``: die eigene Mitgliedschaft nach Prüfung des Passworts deaktivieren (bisher „Konto
  löschen“); Eigentümer übertragen vorher die Eigentümerschaft.

Jeder Befehl betrifft nur die eigene Mitgliedschaft; Exporte anderer sind 404. Recht wie auf der Seite („Start
ansehen“). Der Vertrag zum Austreten ist personenbezogen: Das Passwort steht nur als Hash mit Schlüssel der Installation
im Idempotenzspeicher.
"""

from __future__ import annotations

from typing import Final

from django.contrib.messages import constants as message_levels

from hub.commands import CommandError, HandlerResult

from ..organization import selectors, services
from ..organization.models import DataExport
from . import Kontext, befehl
from ._dienste import dienstfehler, nicht_gefunden

EXPORT: Final = "work.data_export.create"
EXPORT_LOESCHEN: Final = "work.data_export.delete"
AUSTRETEN: Final = "work.membership.leave"

#: Recht der Seite „Daten & Datenschutz“
RECHT: Final = "dashboard.view"

EXPORT_UNBEKANNT: Final = "Der Export ist nicht bekannt."
#: Art der Ablehnung, solange ein Export läuft (die Seite zeigt den Satz als Hinweis)
EXPORT_LAEUFT: Final = "export-laeuft"


@befehl(EXPORT, recht=RECHT, auslauf=True, nur_person=True, bestaetigung=True)
def export(kontext: Kontext) -> HandlerResult:
    """Export der eigenen Daten anstoßen; die Quittung nennt die Kennung des Exports. Läuft einer, 409."""
    try:
        neu = services.start_data_export(
            kontext.organization, kontext.membership, str(kontext.inhalt.get("format", "json"))
        )
    except services.ServiceError as fehler:
        if fehler.level == message_levels.INFO:
            raise CommandError.of(409, EXPORT_LAEUFT, str(fehler)) from None
        raise CommandError.rule(str(fehler)) from None
    return kontext.quittung(neu, format=neu.export_format)


@befehl(EXPORT_LOESCHEN, recht=RECHT, nur_person=True)
def export_loeschen(kontext: Kontext) -> HandlerResult:
    """Eigenen Export samt Datei löschen."""
    with nicht_gefunden(EXPORT_UNBEKANNT):
        eintrag: DataExport = selectors.get_export_or_404(
            kontext.organization, kontext.membership, kontext.inhalt["data_export"]
        )
    quittung = kontext.quittung(eintrag)
    services.delete_export(eintrag)
    return quittung


@befehl(AUSTRETEN, recht=RECHT)
def austreten(kontext: Kontext) -> HandlerResult:
    """Eigene Mitgliedschaft deaktivieren; offene Einladungen an die Person und von ihr verfallen."""
    mitgliedschaft = kontext.membership
    with dienstfehler(feld="password"):
        services.request_account_deletion(kontext.organization, mitgliedschaft, str(kontext.inhalt.get("password", "")))
    kontext.protokoll("update", mitgliedschaft, beschreibung="Eigene Mitgliedschaft", ausgetreten=True)
    return kontext.quittung(mitgliedschaft)
