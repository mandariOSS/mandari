# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gemeinsamer Teil der Befehle ``work.full_export.*`` und ``session.full_export.*`` (Issue #1795). Rechte und Texte gehören
den Fachmodulen.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from hub.commands import CommandError

from . import auftrag as auftraege
from . import openpgp
from .modell import Exportauftrag

LAEUFT_SCHON: Final = "Es läuft schon ein Gesamtexport. Bitte warten Sie, bis er fertig ist."
UNBEKANNT: Final = "Der Export ist nicht bekannt."
SCHON_GELOESCHT: Final = "Dieser Export ist schon gelöscht."
WIRD_ERSTELLT: Final = "Der Export wird gerade erstellt und lässt sich danach löschen."


def anlegen(modell: type[Exportauftrag], mandant: Any, inhalt: Mapping[str, Any], **angaben: Any) -> Exportauftrag:
    """Export anstoßen; läuft schon einer: 409 ``export-laeuft``, unbrauchbarer OpenPGP-Schlüssel: 422 am Feld."""
    try:
        return auftraege.anlegen(
            modell, mandant, schluessel=str(inhalt.get("openpgp_key", "") or "").strip(), **angaben
        )
    except auftraege.ExportLaeuftError:
        raise CommandError.of(409, "export-laeuft", LAEUFT_SCHON) from None
    except openpgp.OpenPGPError as fehler:
        raise CommandError.rule(fehler.meldung, "openpgp_key") from None


def loeschen(auftrag: Exportauftrag) -> None:
    """Paket vor Ablauf der Frist löschen; der Eintrag bleibt als Nachweis."""
    if auftrag.laeuft:
        raise CommandError.rule(WIRD_ERSTELLT)
    if auftrag.status in (Exportauftrag.Status.GELOESCHT, Exportauftrag.Status.ABGELAUFEN):
        raise CommandError.rule(SCHON_GELOESCHT)
    auftraege.loeschen(auftrag)
    auftrag.vermerken("full_export_delete")
