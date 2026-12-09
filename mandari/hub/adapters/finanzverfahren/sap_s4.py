# SPDX-License-Identifier: AGPL-3.0-or-later
"""
SAP S/4HANA als Finanzverfahren für Entschädigungen (Issue #593, ADR 20261209, Teil A5).

**Buchen:** Je Zahlungsauftrag (Ereignis ``session.payment.ordered``) ein Kreditorenbeleg über den synchronen
SOAP-Dienst „Journal Entry – Post“ (``JournalEntryCreateRequestConfirmation_In``, Kommunikationsszenario
SAP_COM_0002): je Postenart und Steuerart eine Aufwandszeile mit Sachkonto und Kostenstelle aus der Anbindung, dazu
die Kreditorzeile mit der Kreditornummer der Person. Die Referenz des Auftrags (``SG-2026-0004``) steht im
Referenzfeld des Belegs.

**Keine Doppelbuchung:** Vor jeder Buchung sucht der Adapter einen Kreditorposten mit dieser Referenz im Buchungskreis
(OData ``API_OPLACCTGDOCITEMCUBE_SRV``, alle Seiten der Treffer). Gibt es ihn schon (etwa nach einem Ausfall zwischen
Buchung und Protokoll), meldet er dessen Belegnummer, statt erneut zu buchen. Als eigener Beleg zählt nur ein
Kreditorposten mit derselben Referenz, demselben Kreditor und demselben Betrag; beim Abgleich übergebener Aufträge
zählt die gemeldete Belegnummer.

**Kreditor:** Vor der Buchung prüft er die Kreditornummer im Buchungskreis (OData ``API_BUSINESS_PARTNER``,
``A_SupplierCompany``). Unbekannt oder für Buchungen gesperrt: abgelehnt mit festem Code, die Posten sind in Session
wieder offen.

**Abgleich:** ``manage.py finanzverfahren_abgleich`` fragt täglich alle offenen Aufträge seitenweise ab und meldet
ausgeglichene Kreditorposten als ausgezahlt (Ausgleichsdatum). Er holt auch Rückmeldungen nach, die nach der Zustellung
nicht ankamen (Auftrag noch „angeordnet“): aus dem Zustellprotokoll (gebucht mit Belegnummer oder abgelehnt mit Code)
oder, wenn SAP einen Beleg mit der Referenz kennt, als gebucht. Gebucht wird dabei nie.

**Unklarer Ausgang:** Ist die Antwort auf eine Buchung nicht lesbar oder fehlen darin Beleg und Fehlermeldung, kann
der Beleg trotzdem entstanden sein. Dann wiederholt der Rahmen die Zustellung (``antwort_unlesbar`` ist nie
dauerhaft); der nächste Versuch findet einen entstandenen Beleg über die Referenz. Die Posten bleiben so lange
gebunden; nur eine eindeutige Ablehnung (Protokoll von SAP mit Schweregrad Fehler, kein Beleg) gibt sie frei. Auch eine
Änderung der Anbindung macht daraus keine Ablehnung: Ist sie nach einem ersten Versuch ausgeschaltet, wartet der
Auftrag, bis sie wieder eingeschaltet ist. System und Buchungskreis lassen sich weder ändern noch leeren, solange ein
Auftrag ungeklärt oder gebucht und noch nicht ausgezahlt ist (``ungeklaert``); der Abgleich liest nur das aktuelle
Ziel.

**Ein Ziel je Mandant:** Die Referenzen zählt jeder Mandant für sich. Deshalb gehört ein Buchungskreis eines Systems
nur einem Mandanten, auch wenn dessen Anbindung ausgeschaltet ist oder er seitdem gewechselt hat (``ziel``, geprüft
in ``hub.adapters.anbindungen.speichern``); sonst hielte der Adapter einen fremden Beleg mit gleicher Referenz für den
eigenen. Die Prüfung von Kreditor und Betrag beim Wiederfinden sichert zusätzlich ab.

**Einstellungen der Anbindung** (``hub.adapters.anbindungen``): ``buchungskreis``, ``belegart`` (Vorgabe ``KR``),
``sachkonto`` und ``kostenstelle`` (allgemein) sowie ``sachkonto.<postenart>`` und ``kostenstelle.<postenart>``,
``benutzer`` (Kommunikationsbenutzer, auch Erfasser des Belegs); Zugang ``passwort`` (Basic Auth). Pfade der Dienste mit Vorgaben für
SAP S/4HANA Cloud, für andere Installationen über ``pfad_buchung``, ``pfad_belege`` und ``pfad_kreditoren``.

Fehler als feste Codes, nie mit Antworttexten (sie können Namen und Beträge enthalten): ``sap_abgelehnt``,
``kreditor_unbekannt``, ``kreditor_gesperrt``, ``kontierung_fehlt``, ``ausgeschaltet``; zum Wiederholen
``antwort_unlesbar`` und ``zu_viele_treffer``; dazu die Codes von ``hub.adapters.verbindung``.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from itertools import chain
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import quote, urljoin, urlsplit
from xml.etree.ElementTree import Element, SubElement, tostring

import httpx
from defusedxml import ElementTree as SicheresXml
from django.utils import timezone

from hub.abfragen import abfragen
from hub.commands import CommandError

from .. import anbindungen, verbindung
from ..ausgang import Nachricht, OutboundAdapter, Quittung, ZustellError
from ..models import Anbindung, Zustellstatus, Zustellung

if TYPE_CHECKING:
    from apps.events.models import Event

logger = logging.getLogger(__name__)

NAME: Final = "finanzverfahren.sap_s4"
EXPORT: Final = "session.payment_order.export"
OFFENE: Final = "session.payment_order.open"
GEBUCHT: Final = "session.payment_order.confirm_transfer"
AUSGEZAHLT: Final = "session.payment_order.confirm_payment"
ABGELEHNT: Final = "session.payment_order.reject"

PFAD_BUCHUNG: Final = "/sap/bc/srt/scs_ext/sap/journalentrycreaterequestconfi"
PFAD_BELEGE: Final = "/sap/opu/odata/sap/API_OPLACCTGDOCITEMCUBE_SRV"
PFAD_KREDITOREN: Final = "/sap/opu/odata/sap/API_BUSINESS_PARTNER"
SOAP: Final = "http://schemas.xmlsoap.org/soap/envelope/"
SFIN: Final = "http://sap.com/xi/SAPSCORE/SFIN"
#: Referenzen je Abfrage beim Abgleich (Länge der Adresse bleibt klein)
JE_ABFRAGE: Final = 20
#: Aufträge je Seite der Abfrage ``session.payment_order.open``
SEITE: Final = 500
#: Kreditorposten je Abfrage in SAP (``$top``, weitere Seiten über ``$skip``)
POSTEN_SEITE: Final = 100
#: Höchstens so viele Seiten je Suche; mehr Treffer sind kein normaler Bestand (abgebrochen, zum Wiederholen)
POSTEN_SEITEN: Final = 50
#: Leere Belegnummer in der Antwort von SAP: nicht gebucht
KEIN_BELEG: Final = re.compile(r"^0*$")
#: Schweregrad im Protokoll der Antwort ab dem SAP die Buchung abgelehnt hat (3 Fehler, 4 Abbruch)
FEHLER_SCHWERE: Final = 3
ODATA_DATUM: Final = re.compile(r"^/Date\((-?\d+)(?:[+-]\d+)?\)/$")
#: Bezeichnung je Postenart im Belegtext (Session kennt die Arten; der Adapter nur ihre Codes)
ARTEN: Final = {
    "sitzungsgeld": "Sitzungsgeld",
    "wegepauschale": "Wegepauschale",
    "fahrtkosten_km": "Fahrtkosten Kfz",
    "fahrtkosten_beleg": "Fahrtkosten ÖPNV",
    "verdienstausfall_regel": "Verdienstausfall",
    "verdienstausfall_nachweis": "Verdienstausfall",
    "verdienstausfall_selbststaendig": "Verdienstausfall",
    "arbeitgeber_erstattung": "Erstattung Arbeitgeber",
    "haushaltsfuehrung": "Haushaltsführung",
    "betreuung": "Betreuung",
    "auslage": "Auslage",
}


@dataclass
class Abgleich:
    """Ergebnis von ``SapS4Adapter.abgleichen``: von Session angenommene und gescheiterte Rückmeldungen."""

    gemeldet: int = 0
    gescheitert: int = 0

    def zaehlen(self, angenommen: bool) -> bool:
        if angenommen:
            self.gemeldet += 1
        else:
            self.gescheitert += 1
        return angenommen


class SapS4Adapter(OutboundAdapter):
    """Bucht Zahlungsaufträge aus Session als Kreditorenbelege in SAP S/4HANA."""

    name = NAME
    types = ("session.payment.ordered",)
    batch = 20

    @property
    def akteur(self) -> str:
        return f"system:{self.abonnement}"

    def idempotency_key(self, event: Event) -> str:
        """Je Zahlungsauftrag genau eine Buchung, auch wenn das Ereignis nachgespielt wird."""
        return _schluessel(str(event.payload.get("payment_order") or event.aggregate_id))

    def ziel(self, adresse: str, einstellungen: Mapping[str, str]) -> str:
        """System (Rechner, Anschluss, Pfad) und Buchungskreis; leer, solange eins davon fehlt."""
        teile = urlsplit(adresse)
        rechner = (teile.hostname or "").lower()
        buchungskreis = str(einstellungen.get("buchungskreis") or "").strip().upper()
        if not rechner or not buchungskreis:
            return ""
        anschluss = teile.port or (443 if teile.scheme == "https" else 80)
        return f"{rechner}:{anschluss}{teile.path.rstrip('/')}|{buchungskreis}"

    def transform(self, event: Event) -> Nachricht | None:
        kennung = str(event.payload.get("payment_order") or event.aggregate_id)
        try:
            auftrag = abfragen(EXPORT, {"payment_order": kennung}, mandant=event.tenant_ref, akteur=self.akteur)
        except CommandError as fehler:
            if fehler.problem.status == 404:
                return None  # Auftrag oder Mandant gibt es nicht mehr
            raise
        if auftrag.get("status") != "angeordnet":
            return None  # schon gebucht oder abgeschlossen (etwa über die Schnittstelle zurückgemeldet)
        return Nachricht(mandant=event.tenant_ref, inhalt={"auftrag": auftrag})

    def deliver(self, nachricht: Nachricht) -> Quittung:
        auftrag = nachricht.inhalt["auftrag"]
        # Erst jetzt lesen (der Versuch steht im Protokoll), unter der Sperre der Anbindung: siehe ``ungeklaert``
        daten = anbindungen.lesen_zum_zustellen(nachricht.mandant, NAME)
        if not daten:
            # Vor dem ersten Versuch ausgeschaltet: nichts gesendet, die Posten sind frei. Lief schon ein Versuch, kann
            # der Beleg entstanden sein: warten, bis die Anbindung wieder an ist (der nächste Versuch findet ihn)
            raise ZustellError("ausgeschaltet", dauerhaft=not _schon_versucht(nachricht.schluessel))
        einstellungen = daten["einstellungen"]
        buchungskreis = einstellungen.get("buchungskreis", "")
        with _client(daten) as http:
            vorhanden = _beleg_zum_auftrag(http, daten, buchungskreis, auftrag)
            if vorhanden:
                return Quittung(referenz=vorhanden)
            _kreditor_pruefen(http, daten, buchungskreis, auftrag["creditor"])
            anfrage = buchung(auftrag, einstellungen, heute=timezone.localdate())
            antwort, inhalt = verbindung.aufrufen(
                http,
                "POST",
                _adresse(daten, "pfad_buchung", PFAD_BUCHUNG),
                content=anfrage,
                headers={"Content-Type": "text/xml; charset=utf-8"},
            )
        return Quittung(referenz=belegnummer(inhalt), antwortcode=antwort.status_code)

    def zugestellt(self, event: Event, nachricht: Nachricht, quittung: Quittung) -> None:
        auftrag = nachricht.inhalt["auftrag"]["payment_order"]
        self._melden(
            GEBUCHT, event.tenant_ref, {"payment_order": auftrag, "document": quittung.referenz}, f"{auftrag}:gebucht"
        )

    def abgelehnt(self, event: Event, fehler: ZustellError) -> None:
        auftrag = str(event.payload.get("payment_order") or event.aggregate_id)
        self._melden(
            ABGELEHNT, event.tenant_ref, {"payment_order": auftrag, "code": fehler.code}, f"{auftrag}:abgelehnt"
        )

    def verbindung_pruefen(self, anbindung: Anbindung) -> None:
        """Anmeldung und Lesezugriff auf die Belegposten des Buchungskreises, ohne zu buchen."""
        daten = anbindung.daten()
        buchungskreis = daten["einstellungen"].get("buchungskreis", "")
        with _client(daten) as http:
            _kreditorposten(http, daten, buchungskreis, [])

    def ungeklaert(self, mandant: str) -> bool:
        """
        Offen ist ein Auftrag, der in Session noch „angeordnet“ ist und dessen Zustellung läuft, wiederholt wird oder
        schon zugestellt ist, während die Rückmeldung an Session noch aussteht (der Beleg kann im bisherigen Ziel
        entstanden sein), und einer, der gebucht, aber noch nicht ausgezahlt ist (der Abgleich liest nur das aktuelle
        Ziel). Hat ihn jemand mit Recht inzwischen als abgelehnt oder ausgezahlt gemeldet (nach Prüfung in SAP), zählt
        er nicht mehr.
        """
        versucht = set(
            Zustellung.objects.filter(
                adapter=NAME,
                tenant_ref=mandant,
                status__in=(Zustellstatus.LAEUFT, Zustellstatus.WIEDERHOLEN, Zustellstatus.ZUGESTELLT),
            ).values_list("schluessel", flat=True)
        )
        return any(
            auftrag.get("status") == "uebergeben" or _schluessel(auftrag["payment_order"]) in versucht
            for auftraege in self._offene(mandant)
            for auftrag in auftraege
        )

    def abgleichen(self, anbindung: Anbindung) -> Abgleich:
        """
        Offene Aufträge des Mandanten seitenweise abgleichen: ausstehende Rückmeldungen nachholen, ausgeglichene
        Kreditorposten als ausgezahlt melden. Zählt angenommene und gescheiterte Rückmeldungen; eine gescheiterte hält
        die übrigen nicht auf.
        """
        mandant = anbindung.tenant_ref
        stand = Abgleich()
        seiten = self._offene(mandant)
        erste = next(seiten)
        if not erste:
            return stand
        daten = anbindung.daten()
        buchungskreis = daten["einstellungen"].get("buchungskreis", "")
        with _client(daten) as http:
            for auftraege in chain([erste], seiten):
                self._seite_abgleichen(http, daten, buchungskreis, mandant, auftraege, stand)
        return stand

    def _offene(self, mandant: str) -> Iterator[list[dict[str, Any]]]:
        """Offene Aufträge (``session.payment_order.open``) Seite für Seite; die erste auch leer."""
        seite = abfragen(OFFENE, {"limit": SEITE}, mandant=mandant, akteur=self.akteur)
        while True:
            yield list(seite["orders"])
            weiter = seite.get("next")
            if not weiter:
                return
            seite = abfragen(OFFENE, {"limit": SEITE, "after": weiter}, mandant=mandant, akteur=self.akteur)

    def _seite_abgleichen(
        self,
        http: httpx.Client,
        daten: dict[str, Any],
        buchungskreis: str,
        mandant: str,
        auftraege: list[dict[str, Any]],
        stand: Abgleich,
    ) -> None:
        offen = {auftrag["reference"]: dict(auftrag) for auftrag in auftraege}
        angeordnet = {
            _schluessel(auftrag["payment_order"]): auftrag
            for auftrag in offen.values()
            if auftrag.get("status") == "angeordnet"
        }
        # Ergebnis der Zustellung steht im Protokoll, die Rückmeldung an Session kam nicht an: nachholen, ohne SAP
        for protokoll in Zustellung.objects.filter(adapter=NAME, schluessel__in=list(angeordnet)).exclude(
            status__in=(Zustellstatus.LAEUFT, Zustellstatus.WIEDERHOLEN, Zustellstatus.PROBE)
        ):
            auftrag = angeordnet[protokoll.schluessel]
            kennung = auftrag["payment_order"]
            if protokoll.status == Zustellstatus.ABGELEHNT:
                offen.pop(auftrag["reference"])
                inhalt = {"payment_order": kennung, "code": protokoll.code}
                stand.zaehlen(self._melden(ABGELEHNT, mandant, inhalt, f"{kennung}:abgelehnt"))
            elif protokoll.referenz:
                inhalt = {"payment_order": kennung, "document": protokoll.referenz}
                if stand.zaehlen(self._melden(GEBUCHT, mandant, inhalt, f"{kennung}:gebucht")):
                    auftrag |= {"status": "uebergeben", "document": protokoll.referenz}
        # Belege in SAP: gebucht (falls noch angeordnet) und ausgeglichen (ausgezahlt)
        for teil in _teile(sorted(offen), JE_ABFRAGE):
            for zeile in _kreditorposten(http, daten, buchungskreis, teil):
                referenz = str(zeile.get("DocumentReferenceID") or "")
                if referenz not in offen or not zeile.get("AccountingDocument"):
                    continue
                auftrag = offen[referenz]
                kennung = auftrag["payment_order"]
                beleg = _beleg(zeile)
                if auftrag.get("status") == "angeordnet":
                    # Ohne Protokoll: nur ein Beleg mit Kreditor und Betrag dieses Auftrags gilt als seine Buchung
                    inhalt_auftrag = self._inhalt(mandant, kennung)
                    if inhalt_auftrag is None or not _gehoert_zu(zeile, inhalt_auftrag):
                        continue
                    inhalt = {"payment_order": kennung, "document": beleg}
                    if not stand.zaehlen(self._melden(GEBUCHT, mandant, inhalt, f"{kennung}:gebucht")):
                        continue
                    auftrag |= {"status": "uebergeben", "document": beleg}
                elif beleg != auftrag.get("document"):
                    continue  # anderer Beleg mit derselben Referenz
                tag = _datum(zeile.get("ClearingDate"))
                if not zeile.get("ClearingAccountingDocument") or tag is None:
                    continue
                offen.pop(referenz)
                inhalt = {"payment_order": kennung, "paid_on": tag.isoformat()}
                stand.zaehlen(self._melden(AUSGEZAHLT, mandant, inhalt, f"{kennung}:ausgezahlt"))

    def _inhalt(self, mandant: str, kennung: str) -> dict[str, Any] | None:
        """Inhalt eines noch angeordneten Auftrags (Kreditor, Betrag); ``None``, wenn Session ihn nicht liefert."""
        try:
            inhalt = abfragen(EXPORT, {"payment_order": kennung}, mandant=mandant, akteur=self.akteur)
        except CommandError as fehler:
            logger.warning("Auftrag für den Abgleich nicht lesbar: %s", fehler.problem.kind)
            return None
        return inhalt if inhalt.get("status") == "angeordnet" else None

    def _melden(self, befehl: str, mandant: str, inhalt: dict[str, Any], schluessel: str) -> bool:
        """
        Rückmeldung an Session. Lehnt Session sie ab oder scheitert sie (etwa an der Datenbank), bleibt die Zustellung
        bestehen und der Fehler steht im Protokoll (Code, keine Inhalte); der Auftrag bleibt dann offen, und der
        nächste Abgleich holt die Rückmeldung nach (gleicher Schlüssel, also höchstens einmal wirksam).
        """
        try:
            self.rueckmelden(befehl, mandant, inhalt, schluessel)
        except CommandError as fehler:
            logger.warning("Rückmeldung %s an %s abgelehnt: %s", befehl, mandant, fehler.problem.kind)
            return False
        return True


# =============================================================================
# Nachrichten an SAP
# =============================================================================


def buchung(auftrag: dict[str, Any], einstellungen: dict[str, str], *, heute: date) -> bytes:
    """SOAP-Nachricht „Journal Entry – Post“ für einen Zahlungsauftrag; ``ZustellError`` bei fehlender Kontierung."""
    jetzt = datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    umschlag = Element(f"{{{SOAP}}}Envelope")
    SubElement(umschlag, f"{{{SOAP}}}Header")
    koerper = SubElement(umschlag, f"{{{SOAP}}}Body")
    sammel = SubElement(koerper, f"{{{SFIN}}}JournalEntryBulkCreateRequest")
    _kopf(sammel, jetzt)
    anfrage = SubElement(sammel, "JournalEntryCreateRequest")
    _kopf(anfrage, jetzt)
    beleg = SubElement(anfrage, "JournalEntry")
    zeitraum = date.fromisoformat(auftrag["period_start"])
    for feld, wert in (
        ("OriginalReferenceDocumentType", "BKPFF"),
        ("BusinessTransactionType", "RFBU"),
        ("AccountingDocumentType", einstellungen.get("belegart") or "KR"),
        ("DocumentReferenceID", auftrag["reference"]),
        ("DocumentHeaderText", f"Entschädigung {zeitraum:%m/%Y}"),
        ("CreatedByUser", einstellungen.get("benutzer", "")),
        ("CompanyCode", einstellungen.get("buchungskreis", "")),
        ("DocumentDate", heute.isoformat()),
        ("PostingDate", heute.isoformat()),
    ):
        SubElement(beleg, feld).text = wert
    summe = Decimal("0.00")
    nummer = 0
    for position in auftrag["positions"]:
        art = position["kind"]
        sachkonto = einstellungen.get(f"sachkonto.{art}") or einstellungen.get("sachkonto")
        if not sachkonto:
            raise ZustellError("kontierung_fehlt", dauerhaft=True)
        betrag = Decimal(position["amount"])
        summe += betrag
        nummer += 1
        zeile = SubElement(beleg, "Item")
        SubElement(zeile, "ReferenceDocumentItem").text = str(nummer)
        SubElement(zeile, "GLAccount").text = sachkonto
        SubElement(zeile, "AmountInTransactionCurrency", {"currencyCode": auftrag["currency"]}).text = f"{betrag:.2f}"
        SubElement(zeile, "DebitCreditCode").text = "S"
        SubElement(zeile, "DocumentItemText").text = f"{ARTEN.get(art, art)} {auftrag['reference']}"[:50]
        kostenstelle = einstellungen.get(f"kostenstelle.{art}") or einstellungen.get("kostenstelle")
        if kostenstelle:
            SubElement(SubElement(zeile, "AccountAssignment"), "CostCenter").text = kostenstelle
    kreditor = SubElement(beleg, "CreditorItem")
    SubElement(kreditor, "ReferenceDocumentItem").text = str(nummer + 1)
    SubElement(kreditor, "Creditor").text = auftrag["creditor"]
    SubElement(kreditor, "AmountInTransactionCurrency", {"currencyCode": auftrag["currency"]}).text = f"{-summe:.2f}"
    SubElement(kreditor, "DebitCreditCode").text = "H"
    SubElement(kreditor, "DocumentItemText").text = f"Entschädigung {auftrag['reference']}"
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + tostring(umschlag, encoding="unicode").encode("utf-8")


def _kopf(eltern: Element, jetzt: str) -> None:
    kopf = SubElement(eltern, "MessageHeader")
    SubElement(kopf, "ID").text = uuid.uuid4().hex
    SubElement(kopf, "CreationDateTime").text = jetzt


def belegnummer(antwort: bytes) -> str:
    """
    Belegnummer (``Buchungskreis/Jahr/Beleg``) aus der Bestätigung von SAP. Ohne Beleg und mit Fehler im Protokoll
    der Antwort (Schweregrad ab 3) ``ZustellError("sap_abgelehnt", dauerhaft=True)``; die Meldungen von SAP bleiben
    draußen. Alles andere (unlesbar, ohne Beleg und ohne Fehler) ist ein unklarer Ausgang, weil der Beleg entstanden
    sein kann: ``antwort_unlesbar`` zum Wiederholen.
    """
    try:
        wurzel = SicheresXml.fromstring(antwort)
    except Exception:  # noqa: BLE001 – jede unlesbare Antwort ist derselbe Fehler (defusedxml, Syntax)
        raise ZustellError("antwort_unlesbar") from None
    werte = {_lokal(element.tag): (element.text or "").strip() for element in wurzel.iter()}
    beleg = werte.get("AccountingDocument", "")
    if beleg and not KEIN_BELEG.match(beleg):
        return f"{werte.get('CompanyCode', '')}/{werte.get('FiscalYear', '')}/{beleg}"
    schwere = werte.get("MaximumLogItemSeverityCode", "")
    if schwere.isdigit() and int(schwere) >= FEHLER_SCHWERE:
        raise ZustellError("sap_abgelehnt", dauerhaft=True)
    raise ZustellError("antwort_unlesbar")


def _lokal(tag: Any) -> str:
    return str(tag).rsplit("}", 1)[-1]


# =============================================================================
# Lesen in SAP (OData)
# =============================================================================


def _client(daten: dict[str, Any]) -> httpx.Client:
    einstellungen, zugang = daten["einstellungen"], daten["zugang"]
    return verbindung.client(
        daten["adresse"],
        auth=httpx.BasicAuth(einstellungen.get("benutzer", ""), zugang.get("passwort", "")),
        headers={"Accept": "application/json"},
    )


def _adresse(daten: dict[str, Any], schluessel: str, vorgabe: str) -> str:
    pfad = str(daten["einstellungen"].get(schluessel) or vorgabe)
    return f"{daten['adresse']}/{pfad.lstrip('/')}"


def _text(wert: str) -> str:
    """Wert in einem OData-Filter (einfache Anführungszeichen verdoppelt)."""
    return "'" + wert.replace("'", "''") + "'"


def _abfrage(adresse: str, filter_: str, felder: str, *, top: int, skip: int = 0, ordnung: str = "") -> str:
    abfrage = f"$filter={quote(filter_)}&$select={felder}&$top={top}&$format=json"
    if ordnung:
        abfrage += f"&$orderby={quote(ordnung)}"
    if skip:
        abfrage += f"&$skip={skip}"
    return f"{adresse}?{abfrage}"


def _odata(http: httpx.Client, anfrage: str) -> tuple[list[dict[str, Any]], str]:
    """Treffer einer Seite und die Fortsetzung, die SAP anbietet (``__next``, sonst leer)."""
    _, inhalt = verbindung.aufrufen(http, "GET", anfrage)
    try:
        seite = json.loads(inhalt)["d"]
        return list(seite["results"]), str(seite.get("__next") or "")
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ZustellError("antwort_unlesbar") from None


def _fortsetzung(anfrage: str, weiter: str) -> str:
    """
    Fortsetzungslink von SAP, aufgelöst gegen die Anfrage. Nur zu demselben Dienst (Schema, Rechner, Anschluss,
    Pfad), damit keine Adresse aus der Antwort angefragt wird; sonst ``ZustellError`` zum Wiederholen.
    """
    ziel = urljoin(anfrage, weiter)
    vorher, nachher = urlsplit(anfrage), urlsplit(ziel)
    if (nachher.scheme, nachher.netloc, nachher.path) != (vorher.scheme, vorher.netloc, vorher.path):
        raise ZustellError("antwort_unlesbar")
    return ziel


def _kreditorposten(
    http: httpx.Client, daten: dict[str, Any], buchungskreis: str, referenzen: Iterable[str]
) -> list[dict[str, Any]]:
    """
    Alle Kreditorposten im Buchungskreis mit einer der Referenzen, Seite für Seite (ohne Referenzen: irgendeiner, für
    die Prüfung der Verbindung). Wer daraus schließt, dass es keinen Beleg gibt, braucht alle Treffer, auch wenn fremde
    Belege dieselbe Referenz tragen; bei mehr als ``POSTEN_SEITEN`` Seiten ``ZustellError`` zum Wiederholen.

    Bietet SAP eine Fortsetzung an (``__next``, Seitengröße des Servers), folgt die Suche ihr: Der Server setzt nach
    dem zuletzt gelieferten Posten fort, auch wenn sich der Bestand dazwischen ändert. Nur eine volle Seite ohne
    Fortsetzung setzt die Suche selbst mit ``$skip`` fort; Kreditorposten werden in der Finanzbuchhaltung nicht
    gelöscht (nur durch einen neuen Beleg storniert), neue sortieren sich hinten ein.
    """
    bedingungen = [f"CompanyCode eq {_text(buchungskreis)}", "FinancialAccountType eq 'K'"]
    liste = [f"DocumentReferenceID eq {_text(referenz)}" for referenz in referenzen]
    if liste:
        bedingungen.append("(" + " or ".join(liste) + ")")
    adresse = _adresse(daten, "pfad_belege", PFAD_BELEGE) + "/A_OperationalAcctgDocItemCube"
    felder = (
        "CompanyCode,FiscalYear,AccountingDocument,DocumentReferenceID,Supplier,AmountInTransactionCurrency,"
        "ClearingAccountingDocument,ClearingDate"
    )
    filter_ = " and ".join(bedingungen)
    if not liste:
        return _odata(http, _abfrage(adresse, filter_, felder, top=1))[0]
    ordnung = "FiscalYear,AccountingDocument"
    anfrage = _abfrage(adresse, filter_, felder, top=POSTEN_SEITE, ordnung=ordnung)
    zeilen: list[dict[str, Any]] = []
    for _ in range(POSTEN_SEITEN):
        treffer, weiter = _odata(http, anfrage)
        zeilen.extend(treffer)
        if weiter:
            anfrage = _fortsetzung(anfrage, weiter)
        elif len(treffer) < POSTEN_SEITE:
            return zeilen
        else:
            anfrage = _abfrage(adresse, filter_, felder, top=POSTEN_SEITE, skip=len(zeilen), ordnung=ordnung)
    raise ZustellError("zu_viele_treffer")


def _beleg_zum_auftrag(http: httpx.Client, daten: dict[str, Any], buchungskreis: str, auftrag: dict[str, Any]) -> str:
    """Belegnummer eines schon gebuchten Kreditorpostens zu diesem Auftrag, sonst leer."""
    for zeile in _kreditorposten(http, daten, buchungskreis, [auftrag["reference"]]):
        if _gehoert_zu(zeile, auftrag):
            return _beleg(zeile)
    return ""


def _gehoert_zu(zeile: dict[str, Any], auftrag: dict[str, Any]) -> bool:
    """
    Kreditorposten zum Auftrag: gleiche Referenz, gleicher Kreditor (ohne führende Nullen) und gleicher Betrag. Ein
    Beleg mit derselben Referenz aus einem anderen Zusammenhang zählt nicht.
    """
    if not zeile.get("AccountingDocument") or zeile.get("DocumentReferenceID") != auftrag["reference"]:
        return False
    if str(zeile.get("Supplier") or "").lstrip("0") != str(auftrag["creditor"]).lstrip("0"):
        return False
    try:
        return abs(Decimal(str(zeile.get("AmountInTransactionCurrency")))) == Decimal(str(auftrag["amount"]))
    except (InvalidOperation, ValueError):
        return False


def _beleg(zeile: dict[str, Any]) -> str:
    """Belegnummer ``Buchungskreis/Jahr/Beleg`` aus einem Kreditorposten (wie in der Bestätigung der Buchung)."""
    return f"{zeile.get('CompanyCode', '')}/{zeile.get('FiscalYear', '')}/{zeile.get('AccountingDocument', '')}"


def _schluessel(auftrag: str) -> str:
    """Schlüssel der Zustellung je Zahlungsauftrag (``idempotency_key``, Suche im Zustellprotokoll)."""
    return f"auftrag:{auftrag}"


def _schon_versucht(schluessel: str) -> bool:
    """Lief vor diesem Versuch (der Rahmen hat ihn schon gezählt) schon einer für diese Zustellung?"""
    return Zustellung.objects.filter(adapter=NAME, schluessel=schluessel, versuche__gt=1).exists()


def _kreditor_pruefen(http: httpx.Client, daten: dict[str, Any], buchungskreis: str, kreditor: str) -> None:
    """Kreditornummer im Buchungskreis vorhanden und nicht für Buchungen gesperrt; sonst dauerhaft abgelehnt."""
    adresse = (
        _adresse(daten, "pfad_kreditoren", PFAD_KREDITOREN)
        + f"/A_SupplierCompany(Supplier={quote(_text(kreditor))},CompanyCode={quote(_text(buchungskreis))})"
        + "?$format=json"
    )
    try:
        _, inhalt = verbindung.aufrufen(http, "GET", adresse)
    except ZustellError as fehler:
        if fehler.antwortcode == 404:
            raise ZustellError("kreditor_unbekannt", dauerhaft=True, antwortcode=404) from None
        raise
    try:
        eintrag = json.loads(inhalt)["d"]
    except (ValueError, KeyError, TypeError):
        raise ZustellError("antwort_unlesbar") from None
    if eintrag.get("SupplierIsBlockedForPosting") is True:
        raise ZustellError("kreditor_gesperrt", dauerhaft=True)


def _datum(wert: Any) -> date | None:
    """Datum aus OData v2 (``/Date(1765756800000)/``) oder ISO 8601."""
    text = str(wert or "")
    treffer = ODATA_DATUM.match(text)
    if treffer:
        return datetime.fromtimestamp(int(treffer.group(1)) / 1000, tz=UTC).date()
    try:
        return date.fromisoformat(text[:10]) if text else None
    except ValueError:
        return None


def _teile(werte: list[str], groesse: int) -> Iterator[list[str]]:
    for anfang in range(0, len(werte), groesse):
        yield werte[anfang : anfang + groesse]
