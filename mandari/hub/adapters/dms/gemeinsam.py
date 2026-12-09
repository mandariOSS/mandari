# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gemeinsamer Teil der DMS-Adapter (Issue #154): Ereignis, Abfragen, Rückmeldung.

Je Übergabe (Ereignis ``session.record.transfer_requested`` mit ``transfer``, ``record`` und ``target``) genau eine
Zustellung (``idempotency_key``); jeder Adapter nimmt nur die Übergaben seines Zielsystems. ``transform`` liest die
Angaben der Übergabe (``session.record_transfer.export``); läuft sie nicht mehr (schon zurückgemeldet), ist nichts zu
tun. ``deliver`` liest die Anbindung erst, wenn der Versuch vermerkt ist (``anbindungen.lesen_zum_zustellen``).
``ablegen`` stellt zu und liest die Inhalte je Dokument erst dabei (``session.record_transfer.file``), damit keine
Dateien in der Warteschlange liegen.

Gelingt die Zustellung, meldet der Adapter die Kennungen im DMS (``session.record.confirm_transfer``); scheitert sie
dauerhaft, den festen Code (``session.record.reject``). Lehnt Session die Rückmeldung ab, bleibt die Zustellung im
Protokoll und das Log nennt nur die Art des Fehlers.

**Einstellungen der Anbindung** (``hub.adapters.anbindungen``): Adresse, ``benutzer`` und Zugang ``passwort`` (Basic
Auth), ``ordner`` (Zielordner), bei CMIS ``repository`` und ``oeffnen`` (Adressmuster „Im DMS öffnen“ mit ``{id}``),
bei xdomea ``empfaenger`` (Name der empfangenden Stelle im Nachrichtenkopf).
"""

from __future__ import annotations

import logging
from abc import abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Final

import httpx

from hub.abfragen import Datei, abfragen
from hub.commands import CommandError

from .. import anbindungen, verbindung
from ..ausgang import Nachricht, OutboundAdapter, Quittung, ZustellError

if TYPE_CHECKING:
    from apps.events.models import Event

logger = logging.getLogger(__name__)

EREIGNIS: Final = "session.record.transfer_requested"
EXPORT: Final = "session.record_transfer.export"
DATEI: Final = "session.record_transfer.file"
BESTAETIGT: Final = "session.record.confirm_transfer"
ABGELEHNT: Final = "session.record.reject"
LAEUFT: Final = "laeuft"


@dataclass(frozen=True)
class Abgelegt:
    """Ein Dokument im DMS: Kennung in mandari, Kennung im DMS und, falls bekannt, die Adresse „Im DMS öffnen“."""

    datei: str
    kennung: str
    adresse: str = ""


@dataclass(frozen=True)
class DmsQuittung(Quittung):
    """Quittung einer Übergabe: ``referenz`` ist die Kennung der Akte im DMS, dazu die Dokumente."""

    dokumente: tuple[Abgelegt, ...] = ()


class DmsAdapter(OutboundAdapter):
    """Basisklasse der DMS-Adapter; Unterklassen setzen ``name`` und ``zielsystem`` und schreiben ``ablegen``."""

    #: Zielsystem in den Einstellungen der Ablage (``cmis``, ``xdomea``, ``datei``); nicht ``ziel``, das ist der Haken
    #: des Rahmens für einen Bereich, den nur ein Mandant nutzen darf (bei einem DMS beliebig teilbar)
    zielsystem: ClassVar[str]
    types = (EREIGNIS,)
    batch = 10

    @property
    def akteur(self) -> str:
        return f"system:{self.abonnement}"

    def idempotency_key(self, event: Event) -> str:
        """Je Übergabe genau eine Zustellung, auch wenn das Ereignis nachgespielt wird."""
        return f"uebergabe:{event.payload.get('transfer') or event.aggregate_id}"

    def transform(self, event: Event) -> Nachricht | None:
        if event.payload.get("target") != self.zielsystem:
            return None
        kennung = str(event.payload.get("transfer") or event.aggregate_id)
        try:
            angaben = abfragen(EXPORT, {"transfer": kennung}, mandant=event.tenant_ref, akteur=self.akteur)
        except CommandError as fehler:
            if fehler.problem.status == 404:
                return None  # Übergabe oder Mandant gibt es nicht mehr
            raise
        if angaben.get("status") != LAEUFT:
            return None  # schon zurückgemeldet (etwa über die Schnittstelle)
        return Nachricht(mandant=event.tenant_ref, inhalt={"uebergabe": angaben})

    def deliver(self, nachricht: Nachricht) -> Quittung:
        # Die Anbindung erst hier lesen, nachdem der Rahmen den Versuch vermerkt hat, und unter der Sperre, die auch
        # ``anbindungen.speichern`` nimmt: So geht jeder Versuch an die Adresse, die beim Zustellen gilt, und
        # Zugangsdaten stehen nie in der Nachricht.
        daten = anbindungen.lesen_zum_zustellen(nachricht.mandant, self.name)
        if not daten:
            raise ZustellError("ausgeschaltet", dauerhaft=True)
        return self.ablegen(nachricht.mandant, nachricht.inhalt["uebergabe"], daten)

    @abstractmethod
    def ablegen(self, mandant: str, uebergabe: dict[str, Any], daten: dict[str, Any]) -> DmsQuittung:
        """Die Dokumente der Übergabe im DMS ablegen; wirft ``ZustellError`` mit festem Code."""

    def inhalt(self, mandant: str, uebergabe: dict[str, Any], dokument: dict[str, Any]) -> bytes:
        """Inhalt eines Dokuments der Übergabe; nicht mehr gespeichert: dauerhaft ``inhalt_fehlt``."""
        try:
            datei = abfragen(
                DATEI,
                {"transfer": uebergabe["transfer"], "file": dokument["file"]},
                mandant=mandant,
                akteur=self.akteur,
            )
        except CommandError as fehler:
            if fehler.problem.status in (404, 410):
                raise ZustellError("inhalt_fehlt", dauerhaft=True) from None
            raise
        if not isinstance(datei, Datei):
            raise ZustellError("inhalt_fehlt", dauerhaft=True)
        return datei.inhalt

    def zugestellt(self, event: Event, nachricht: Nachricht, quittung: Quittung) -> None:
        uebergabe = nachricht.inhalt["uebergabe"]["transfer"]
        dokumente = quittung.dokumente if isinstance(quittung, DmsQuittung) else ()
        inhalt: dict[str, Any] = {
            "transfer": uebergabe,
            "documents": [
                {"file": eintrag.datei, "id": eintrag.kennung, **({"url": eintrag.adresse} if eintrag.adresse else {})}
                for eintrag in dokumente
            ],
        }
        if quittung.referenz:
            inhalt["record_id"] = quittung.referenz
        self._melden(BESTAETIGT, event.tenant_ref, inhalt, f"{uebergabe}:bestaetigt")

    def abgelehnt(self, event: Event, fehler: ZustellError) -> None:
        uebergabe = str(event.payload.get("transfer") or event.aggregate_id)
        self._melden(
            ABGELEHNT, event.tenant_ref, {"transfer": uebergabe, "code": fehler.code}, f"{uebergabe}:abgelehnt"
        )

    def _melden(self, befehl: str, mandant: str, inhalt: dict[str, Any], schluessel: str) -> bool:
        try:
            self.rueckmelden(befehl, mandant, inhalt, schluessel)
        except CommandError as fehler:
            logger.warning("Rückmeldung %s an %s abgelehnt: %s", befehl, mandant, fehler.problem.kind)
            return False
        return True


def client(daten: dict[str, Any], **kwargs: Any) -> httpx.Client:
    """Client zur Adresse der Anbindung, mit Basic Auth, wenn ein Benutzer eingetragen ist."""
    benutzer = str(daten["einstellungen"].get("benutzer") or "")
    if benutzer:
        kwargs["auth"] = httpx.BasicAuth(benutzer, str(daten["zugang"].get("passwort") or ""))
    return verbindung.client(daten["adresse"], **kwargs)
