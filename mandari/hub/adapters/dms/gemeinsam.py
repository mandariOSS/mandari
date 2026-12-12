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
dauerhaft, den festen Code (``session.record.reject``). Die Rückmeldung gehört zur Zustellung (``deliver``, nicht die
Haken danach): Scheitert sie vorübergehend (Session nicht erreichbar, Status ab 500), wird die ganze Zustellung
wiederholt (``rueckmeldung``) und legt dank der Marken nichts doppelt ab; erst mit der Rückmeldung ist sie
abgeschlossen. Lehnt Session die Rückmeldung fachlich ab (4xx, etwa schon über die Schnittstelle zurückgemeldet),
bleibt die Zustellung im Protokoll und das Log nennt nur die Art des Fehlers.

**Einstellungen der Anbindung** (``hub.adapters.anbindungen``): Adresse, ``benutzer`` und Zugang ``passwort`` (Basic
Auth), ``ordner`` (Zielordner), bei CMIS ``repository`` und ``oeffnen`` (Adressmuster „Im DMS öffnen“ mit ``{id}``),
bei xdomea ``empfaenger`` (Name der empfangenden Stelle im Nachrichtenkopf).
"""

from __future__ import annotations

import logging
from abc import abstractmethod
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Final

import httpx

from apps.events.registry import Delivery
from hub.abfragen import Datei, abfragen
from hub.commands import CommandError

from .. import anbindungen, verbindung
from ..ausgang import Nachricht, OutboundAdapter, Quittung, ZustellError
from ..models import Zustellstatus, Zustellung

if TYPE_CHECKING:
    from apps.events.models import Event

logger = logging.getLogger(__name__)

EREIGNIS: Final = "session.record.transfer_requested"
EXPORT: Final = "session.record_transfer.export"
DATEI: Final = "session.record_transfer.file"
BESTAETIGT: Final = "session.record.confirm_transfer"
ABGELEHNT: Final = "session.record.reject"
LAEUFT: Final = "laeuft"
#: Session hat die Rückmeldung schon (Stand passt nicht mehr) oder kennt die Übergabe nicht mehr: erledigt
ERLEDIGT: Final = (404, 409)

#: Zustellung des laufenden Batches: Eine lange Übergabe (bis 1.000 Dokumente) gibt je Dokument ein Lebenszeichen,
#: damit die Lease des Abonnements nicht abläuft und kein zweiter Worker dieselbe Übergabe gleichzeitig zustellt
_LAUF: ContextVar[Delivery | None] = ContextVar("dms_lauf", default=None)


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
    ungeklaert_meldung = (
        "Eine Übergabe an das DMS ist noch offen und wird wiederholt. Bis dahin lassen sich Repository und Zielordner "
        "nicht ändern, sonst lägen Dokumente doppelt im DMS. Adresse und Zugangsdaten lassen sich ändern; ausschalten "
        "geht, wenn die übrigen Angaben stehen bleiben."
    )

    def ablageort(self, adresse: str, einstellungen: Mapping[str, str]) -> str:
        """
        Repository und Zielordner: Dort sucht der Adapter, was schon abgelegt ist. Die Adresse zählt nicht: Sie zu
        korrigieren ist der übliche Ausweg, wenn Zustellungen scheitern (dann ist nichts abgelegt), und sie führt zum
        selben Repository.
        """
        if not adresse:
            return ""
        ordner = "/".join(teil for teil in str(einstellungen.get("ordner") or "").split("/") if teil.strip())
        return f"{einstellungen.get('repository') or ''}|{ordner}"

    def ungeklaert(self, mandant: str) -> bool:
        """
        Offen ist eine Zustellung, die läuft oder wiederholt wird, solange ihre Übergabe in Session noch läuft (eine
        über die Schnittstelle oder von Hand zurückgemeldete zählt nicht mehr).
        """
        offen = Zustellung.objects.filter(
            adapter=self.name, tenant_ref=mandant, status__in=(Zustellstatus.LAEUFT, Zustellstatus.WIEDERHOLEN)
        ).values_list("schluessel", flat=True)
        for schluessel in offen:
            try:
                angaben = abfragen(
                    EXPORT, {"transfer": schluessel.removeprefix("uebergabe:")}, mandant=mandant, akteur=self.akteur
                )
            except CommandError:
                continue
            if angaben.get("status") == LAEUFT:
                return True
        return False

    @property
    def akteur(self) -> str:
        return f"system:{self.abonnement}"

    def verarbeiten(self, ereignisse: list[Event], delivery: Delivery) -> None:
        marke = _LAUF.set(delivery)
        try:
            super().verarbeiten(ereignisse, delivery)
        finally:
            _LAUF.reset(marke)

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
        uebergabe = nachricht.inhalt["uebergabe"]
        kennung = str(uebergabe["transfer"])
        try:
            daten = anbindungen.lesen_zum_zustellen(nachricht.mandant, self.name)
            if not daten:
                raise ZustellError("ausgeschaltet", dauerhaft=True)
            quittung = self.ablegen(nachricht.mandant, uebergabe, daten)
        except ZustellError as fehler:
            if fehler.dauerhaft:
                inhalt = {"transfer": kennung, "code": fehler.code}
                self._melden(ABGELEHNT, nachricht.mandant, inhalt, f"{kennung}:abgelehnt")
            raise
        try:
            self._melden(BESTAETIGT, nachricht.mandant, bestaetigung(kennung, quittung), f"{kennung}:bestaetigt")
        except ZustellError as fehler:
            if fehler.dauerhaft:
                # Session nimmt die Bestätigung nicht an (etwa eine zu lange Kennung): nicht als zugestellt abschließen,
                # sondern ablehnen, damit die Dokumente wieder mandari führt
                inhalt = {"transfer": kennung, "code": fehler.code}
                self._melden(ABGELEHNT, nachricht.mandant, inhalt, f"{kennung}:abgelehnt")
            raise
        return quittung

    @abstractmethod
    def ablegen(self, mandant: str, uebergabe: dict[str, Any], daten: dict[str, Any]) -> DmsQuittung:
        """Die Dokumente der Übergabe im DMS ablegen; wirft ``ZustellError`` mit festem Code."""

    def inhalt(self, mandant: str, uebergabe: dict[str, Any], dokument: dict[str, Any]) -> bytes:
        """Inhalt eines Dokuments der Übergabe; nicht mehr gespeichert: dauerhaft ``inhalt_fehlt``."""
        lauf = _LAUF.get()
        if lauf is not None:
            lauf.alive()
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

    def _melden(self, befehl: str, mandant: str, inhalt: dict[str, Any], schluessel: str) -> None:
        """
        Rückmeldung an Session (derselbe Schlüssel ergibt bei Wiederholung dieselbe Quittung). Vorübergehend
        gescheitert: ``ZustellError("rueckmeldung")``, die Zustellung wird wiederholt. Schon erledigt (404, 409): nur
        Log. Sonst abgelehnt (etwa 422): dauerhaft ``rueckmeldung_ungueltig``.
        """
        try:
            self.rueckmelden(befehl, mandant, inhalt, schluessel)
        except CommandError as fehler:
            status = fehler.problem.status
            if status >= 500:
                raise ZustellError("rueckmeldung", antwortcode=status) from None
            logger.warning("Rückmeldung %s an %s abgelehnt: %s", befehl, mandant, fehler.problem.kind)
            if status not in ERLEDIGT:
                raise ZustellError("rueckmeldung_ungueltig", dauerhaft=True, antwortcode=status) from None
        except Exception as exc:  # noqa: BLE001 (Session nicht erreichbar, Datenbank weg: wiederholen)
            logger.warning("Rückmeldung %s an %s gescheitert: %s", befehl, mandant, type(exc).__name__)
            raise ZustellError("rueckmeldung") from None


def bestaetigung(uebergabe: str, quittung: Quittung) -> dict[str, Any]:
    """Inhalt von ``session.record.confirm_transfer`` aus der Quittung."""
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
    return inhalt


def client(daten: dict[str, Any], **kwargs: Any) -> httpx.Client:
    """Client zur Adresse der Anbindung, mit Basic Auth, wenn ein Benutzer eingetragen ist."""
    benutzer = str(daten["einstellungen"].get("benutzer") or "")
    if benutzer:
        kwargs["auth"] = httpx.BasicAuth(benutzer, str(daten["zugang"].get("passwort") or ""))
    return verbindung.client(daten["adresse"], **kwargs)
