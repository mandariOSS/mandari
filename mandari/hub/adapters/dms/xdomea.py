# SPDX-License-Identifier: AGPL-3.0-or-later
"""
xdomea 4.0.0 als Weg in das DMS (Issue #154): je Übergabe eine Abgabe (``Abgabe.Abgabe.0401``) als ZIP-Paket in einem
WebDAV-Austauschordner, den das DMS einliest.

Das Paket entsteht mit ``xdomea_paket.abgabe_0401`` und heißt nach der Übergabe (``<ProzessID>_Abgabe.Abgabe.0401.zip``);
eine erneute Zustellung legt dasselbe Paket unter demselben Namen ab. Die Abgabe ist für mandari abgeschlossen, sobald
das Paket im Austauschordner liegt: Als Kennung im DMS meldet der Adapter die ``xdomeaUUID`` von Akte und Dokumenten,
unter der das DMS sie führt. Die Importbestätigung des DMS (``Abgabe.ImportBestaetigen.0402``) wertet mandari noch
nicht aus; ``Importbestaetigung`` steht im Paket, weil der Standard sie bei der Abgabe verlangt.

Einstellungen der Anbindung: Adresse des WebDAV-Servers, ``ordner`` (Austauschordner, muss es geben), ``benutzer``
und ``passwort``, ``empfaenger`` (Name der empfangenden Stelle im Nachrichtenkopf, sonst „DMS“).
"""

from __future__ import annotations

from typing import Any, Final

from ..models import Anbindung
from . import webdav, xdomea_paket
from .gemeinsam import Abgelegt, DmsAdapter, DmsQuittung, client

NAME: Final = "dms.xdomea"
ZIP: Final = "application/zip"


class XdomeaAdapter(DmsAdapter):
    """Liefert Übergaben als xdomea-Abgabe in einen WebDAV-Austauschordner."""

    name = NAME
    zielsystem = "xdomea"

    def ablegen(self, mandant: str, uebergabe: dict[str, Any], daten: dict[str, Any]) -> DmsQuittung:
        einstellungen = daten["einstellungen"]
        with client(daten) as http:
            inhalte = {
                str(dokument["file"]): self.inhalt(mandant, uebergabe, dokument) for dokument in uebergabe["documents"]
            }
            paket = xdomea_paket.abgabe_0401(uebergabe, inhalte, empfaenger=str(einstellungen.get("empfaenger") or ""))
            ziel = webdav.adresse(daten["adresse"], str(einstellungen.get("ordner") or ""), paket.name)
            webdav.ablegen(http, ziel, paket.inhalt, ZIP)
        return DmsQuittung(
            referenz=str(uebergabe["record"]["id"]),
            dokumente=tuple(Abgelegt(datei=datei, kennung=kennung) for datei, kennung in paket.kennungen.items()),
        )

    def verbindung_pruefen(self, anbindung: Anbindung) -> None:
        """Gibt es den Austauschordner und darf der Benutzer ihn lesen?"""
        daten = anbindung.daten()
        with client(daten) as http:
            webdav.pruefen(
                http, webdav.adresse(daten["adresse"], str(daten["einstellungen"].get("ordner") or "")) + "/"
            )
