# SPDX-License-Identifier: AGPL-3.0-or-later
"""
SAP S/4HANA als Finanzverfahren für Entschädigungen (Issue #593, ADR 20261209, Teil A5).

**Buchen:** Je Zahlungsauftrag (Ereignis ``session.payment.ordered``) ein Kreditorenbeleg über den synchronen
SOAP-Dienst „Journal Entry – Post“ (``JournalEntryCreateRequestConfirmation_In``, Kommunikationsszenario
SAP_COM_0002): je Postenart und Steuerart eine Aufwandszeile mit Sachkonto und Kostenstelle aus der Anbindung, dazu
die Kreditorzeile mit der Kreditornummer der Person. Die Referenz des Auftrags (``SG-2026-0004``) steht im
Referenzfeld des Belegs.

**Keine Doppelbuchung:** Vor jeder Buchung sucht der Adapter einen Kreditorposten mit dieser Referenz im Buchungskreis
(OData ``API_OPLACCTGDOCITEMCUBE_SRV``). Gibt es ihn schon (etwa nach einem Ausfall zwischen Buchung und Protokoll),
meldet er dessen Belegnummer, statt erneut zu buchen.

**Kreditor:** Vor der Buchung prüft er die Kreditornummer im Buchungskreis (OData ``API_BUSINESS_PARTNER``,
``A_SupplierCompany``). Unbekannt oder für Buchungen gesperrt: abgelehnt mit festem Code, die Posten sind in Session
wieder offen.

**Abgleich:** ``manage.py finanzverfahren_abgleich`` fragt täglich die übergebenen Aufträge ab und meldet ausgeglichene
Kreditorposten als ausgezahlt (Ausgleichsdatum).

**Einstellungen der Anbindung** (``hub.adapters.anbindungen``): ``buchungskreis``, ``belegart`` (Vorgabe ``KR``),
``sachkonto`` und ``kostenstelle`` (allgemein) sowie ``sachkonto.<postenart>`` und ``kostenstelle.<postenart>``,
``benutzer``; Zugang ``passwort`` (Basic Auth des Kommunikationsbenutzers). Pfade der Dienste mit Vorgaben für
SAP S/4HANA Cloud, für andere Installationen über ``pfad_buchung``, ``pfad_belege`` und ``pfad_kreditoren``.

Fehler als feste Codes, nie mit Antworttexten (sie können Namen und Beträge enthalten): ``sap_abgelehnt``,
``kreditor_unbekannt``, ``kreditor_gesperrt``, ``kontierung_fehlt``, ``antwort_unlesbar``, ``ausgeschaltet`` sowie die
Codes von ``hub.adapters.verbindung``.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import Iterable, Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import quote
from xml.etree.ElementTree import Element, SubElement, tostring

import httpx
from defusedxml import ElementTree as SicheresXml
from django.utils import timezone

from hub.abfragen import abfragen
from hub.commands import CommandError

from .. import verbindung
from ..ausgang import Nachricht, OutboundAdapter, Quittung, ZustellError
from ..models import Anbindung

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
#: Leere Belegnummer in der Antwort von SAP: nicht gebucht
KEIN_BELEG: Final = re.compile(r"^0*$")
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
        return f"auftrag:{event.payload.get('payment_order') or event.aggregate_id}"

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
        anbindung = self.anbindung(event.tenant_ref)
        daten = anbindung.daten() if anbindung is not None else None
        return Nachricht(mandant=event.tenant_ref, inhalt={"auftrag": auftrag, "anbindung": daten})

    def deliver(self, nachricht: Nachricht) -> Quittung:
        auftrag, daten = nachricht.inhalt["auftrag"], nachricht.inhalt["anbindung"]
        if not daten:
            raise ZustellError("ausgeschaltet", dauerhaft=True)
        einstellungen = daten["einstellungen"]
        buchungskreis = einstellungen.get("buchungskreis", "")
        with _client(daten) as http:
            vorhanden = _beleg_mit_referenz(http, daten, buchungskreis, auftrag["reference"])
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
            _beleg_mit_referenz(http, daten, buchungskreis, "")

    def abgleichen(self, anbindung: Anbindung) -> int:
        """Ausgeglichene Kreditorposten übergebener Aufträge als ausgezahlt melden; gibt die Zahl zurück."""
        offene = abfragen(OFFENE, {"limit": 1000}, mandant=anbindung.tenant_ref, akteur=self.akteur)["orders"]
        if not offene:
            return 0
        daten = anbindung.daten()
        buchungskreis = daten["einstellungen"].get("buchungskreis", "")
        je_referenz = {auftrag["reference"]: auftrag["payment_order"] for auftrag in offene}
        gemeldet = 0
        with _client(daten) as http:
            for teil in _teile(sorted(je_referenz), JE_ABFRAGE):
                for zeile in _kreditorposten(http, daten, buchungskreis, teil):
                    tag = _datum(zeile.get("ClearingDate"))
                    referenz = str(zeile.get("DocumentReferenceID") or "")
                    if not zeile.get("ClearingAccountingDocument") or tag is None or referenz not in je_referenz:
                        continue
                    auftrag = je_referenz.pop(referenz)
                    inhalt = {"payment_order": auftrag, "paid_on": tag.isoformat()}
                    if self._melden(AUSGEZAHLT, anbindung.tenant_ref, inhalt, f"{auftrag}:ausgezahlt"):
                        gemeldet += 1
        return gemeldet

    def _melden(self, befehl: str, mandant: str, inhalt: dict[str, Any], schluessel: str) -> bool:
        """
        Rückmeldung an Session. Lehnt Session sie ab (etwa weil der Stand nicht mehr passt), bleibt die Zustellung
        bestehen und der Fehler steht im Protokoll (Code, keine Inhalte).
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
    Belegnummer (``Buchungskreis/Jahr/Beleg``) aus der Bestätigung von SAP. Ohne Beleg (Fehler im Protokoll der
    Antwort) ``ZustellError("sap_abgelehnt", dauerhaft=True)``; die Meldungen von SAP bleiben draußen.
    """
    try:
        wurzel = SicheresXml.fromstring(antwort)
    except Exception:  # noqa: BLE001 – jede unlesbare Antwort ist derselbe Fehler (defusedxml, Syntax)
        raise ZustellError("antwort_unlesbar", dauerhaft=True) from None
    werte = {_lokal(element.tag): (element.text or "").strip() for element in wurzel.iter()}
    beleg = werte.get("AccountingDocument", "")
    if KEIN_BELEG.match(beleg):
        raise ZustellError("sap_abgelehnt", dauerhaft=True)
    return f"{werte.get('CompanyCode', '')}/{werte.get('FiscalYear', '')}/{beleg}"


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


def _odata(http: httpx.Client, adresse: str, filter_: str, felder: str, *, top: int) -> list[dict[str, Any]]:
    abfrage = f"$filter={quote(filter_)}&$select={felder}&$top={top}&$format=json"
    _, inhalt = verbindung.aufrufen(http, "GET", f"{adresse}?{abfrage}")
    try:
        return list(json.loads(inhalt)["d"]["results"])
    except (ValueError, KeyError, TypeError):
        raise ZustellError("antwort_unlesbar", dauerhaft=True) from None


def _kreditorposten(
    http: httpx.Client, daten: dict[str, Any], buchungskreis: str, referenzen: Iterable[str]
) -> list[dict[str, Any]]:
    """Kreditorposten im Buchungskreis mit einer der Referenzen (ohne Referenzen: irgendeiner, für die Prüfung)."""
    bedingungen = [f"CompanyCode eq {_text(buchungskreis)}", "FinancialAccountType eq 'K'"]
    liste = [f"DocumentReferenceID eq {_text(referenz)}" for referenz in referenzen]
    if liste:
        bedingungen.append("(" + " or ".join(liste) + ")")
    return _odata(
        http,
        _adresse(daten, "pfad_belege", PFAD_BELEGE) + "/A_OperationalAcctgDocItemCube",
        " and ".join(bedingungen),
        "CompanyCode,FiscalYear,AccountingDocument,DocumentReferenceID,ClearingAccountingDocument,ClearingDate",
        top=max(1, 5 * len(liste)),
    )


def _beleg_mit_referenz(http: httpx.Client, daten: dict[str, Any], buchungskreis: str, referenz: str) -> str:
    """Belegnummer eines schon gebuchten Kreditorpostens mit dieser Referenz, sonst leer."""
    zeilen = _kreditorposten(http, daten, buchungskreis, [referenz] if referenz else [])
    for zeile in zeilen:
        if referenz and zeile.get("DocumentReferenceID") == referenz and zeile.get("AccountingDocument"):
            return f"{zeile.get('CompanyCode', '')}/{zeile.get('FiscalYear', '')}/{zeile['AccountingDocument']}"
    return ""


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
        raise ZustellError("antwort_unlesbar", dauerhaft=True) from None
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
