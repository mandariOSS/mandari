# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Kontoauszug im Format camt.053 lesen (Issue #593): Buchungen zu unseren SEPA-Dateien, sonst nichts.

Ein Kontoauszug der Kommune enthält viele fremde Zahlungen mit Namen und Bankverbindungen. Gelesen werden deshalb nur
Buchungen, die eine Kennung aus einer Datei von mandari tragen (``SG-2026-0004-0001``) oder, bei einer Buchung in einer
Summe, ihre Referenz (``SG-2026-0004``); alles andere wird nur gezählt. Die Datei wird nicht gespeichert.

- **Formate:** camt.053 (Kontoauszug) und camt.054 (Einzelumsätze zu Sammelbuchungen), alle Fassungen; einzeln oder
  mehrere in einer ZIP-Datei, wie Banken sie liefern. camt.052 (Umsätze des laufenden Tages) wird abgelehnt: Diese
  Buchungen sind noch nicht endgültig.
- **Konto:** Nur Auszüge des Auftraggeberkontos zählen.
- **Rückläufer** sind Gutschriften mit unserer Kennung; der Rückgabegrund der Bank wird auf die Gründe in mandari
  abgebildet (:data:`GRUENDE`).
"""

from __future__ import annotations

import io
import lzma
import re
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from defusedxml import DefusedXmlException, ElementTree

from .allowance_service import normalize_account_code
from .ueberweisung_service import KENNUNG, REFERENZ, Buchung

MAX_BYTES: Final = 10 * 1024 * 1024
MAX_ENTPACKT: Final = 50 * 1024 * 1024
MAX_DATEIEN: Final = 200
#: Höchstzahl der Buchungen je Übernahme (``maxItems`` im Vertrag ``session.payment.import_statement``)
MAX_BUCHUNGEN: Final = 10000

#: Referenz einer Datei im freien Text, nicht der Anfang einer Ende-zu-Ende-Kennung
_REFERENZ_IM_TEXT: Final = re.compile(REFERENZ.pattern + r"(?![-0-9])")

#: Rückgabegründe im SEPA-Verfahren (ISO 20022, ExternalReturnReason1Code) → Gründe in mandari
GRUENDE: Final = {
    "AC01": "konto_ungueltig",
    "AC03": "konto_ungueltig",
    "RC01": "konto_ungueltig",
    "AC04": "konto_aufgeloest",
    "AC07": "konto_aufgeloest",
    "AC06": "konto_gesperrt",
    "AG01": "konto_gesperrt",
    "MD07": "empfaenger_verstorben",
}
SONSTIGER: Final = "sonstiger_grund"

ZU_GROSS: Final = "Die Datei ist zu groß (höchstens 10 MB, entpackt 50 MB)."
NICHT_LESBAR: Final = (
    "Die Datei ist kein lesbarer Kontoauszug. Erwartet wird camt.053 (XML oder ZIP) aus dem Online-Banking."
)
TAGESUMSAETZE: Final = (
    "Das sind Umsätze des laufenden Tages (camt.052). Bitte den Kontoauszug (camt.053) wählen; erst er ist endgültig."
)
ANDERES_KONTO: Final = (
    "Der Kontoauszug gehört nicht zum Auftraggeberkonto der Sitzungsgelder. Es wurde nichts übernommen."
)
ZU_VIELE: Final = "Der Kontoauszug enthält zu viele Buchungen zu Sitzungsgeldern. Bitte einen kürzeren Zeitraum wählen."


#: Beschädigt, mit Kennwort geschützt oder mit einem unbekannten Verfahren gepackt
_ZIP_FEHLER: Final = (
    zipfile.BadZipFile,
    zlib.error,
    lzma.LZMAError,
    EOFError,
    KeyError,
    NotImplementedError,
    OSError,
    RuntimeError,
    ValueError,
)

#: Mehr Stellen vor dem Komma hat keine Überweisung aus mandari (Vertrag ``session.payment.import_statement``)
_BETRAG_GRENZE: Final = Decimal(10) ** 10


class KontoauszugError(Exception):
    """Datei nicht verwendbar; die Meldung ist für die Kasse formuliert."""


@dataclass
class Kontoauszug:
    """Buchungen zu unseren Dateien und die Zahl der übrigen."""

    buchungen: list[Buchung] = field(default_factory=list)
    andere: int = 0


def lesen(inhalt: bytes, *, konto: str) -> Kontoauszug:
    """Buchungen zu unseren Überweisungen aus einem Kontoauszug des Kontos ``konto`` (IBAN)."""
    auszug = Kontoauszug()
    eigene = 0
    for xml in _dateien(inhalt):
        for bericht in _berichte(xml):
            if normalize_account_code(_text(bericht, "Acct/Id/IBAN")) != normalize_account_code(konto):
                continue
            eigene += 1
            for umsatz in bericht.findall("Ntry"):
                buchungen = list(_buchungen(umsatz))
                auszug.buchungen += buchungen
                auszug.andere += not buchungen
    if not eigene:
        raise KontoauszugError(ANDERES_KONTO)
    if len(auszug.buchungen) > MAX_BUCHUNGEN:
        raise KontoauszugError(ZU_VIELE)
    return auszug


def _dateien(inhalt: bytes) -> Iterator[bytes]:
    """Die XML-Dateien: der Inhalt selbst oder alle XML-Dateien einer ZIP-Datei."""
    if len(inhalt) > MAX_BYTES:
        raise KontoauszugError(ZU_GROSS)
    if not inhalt.startswith(b"PK"):
        yield inhalt
        return
    try:
        with zipfile.ZipFile(io.BytesIO(inhalt)) as archiv:
            eintraege = [e for e in archiv.infolist() if e.filename.lower().endswith(".xml")]
            if len(eintraege) > MAX_DATEIEN or sum(e.file_size for e in eintraege) > MAX_ENTPACKT:
                raise KontoauszugError(ZU_GROSS)
            if not eintraege:
                raise KontoauszugError(NICHT_LESBAR)
            for eintrag in eintraege:
                yield archiv.read(eintrag)
    except _ZIP_FEHLER:
        raise KontoauszugError(NICHT_LESBAR) from None


def _berichte(xml: bytes) -> list[Any]:
    """Auszüge (``Stmt``) bzw. Einzelumsätze (``Ntfctn``) einer Datei, ohne Namensräume (sie nennen nur die Fassung)."""
    try:
        wurzel = ElementTree.fromstring(xml)
    except (ElementTree.ParseError, DefusedXmlException, ValueError, LookupError):
        raise KontoauszugError(NICHT_LESBAR) from None
    for element in wurzel.iter():
        if isinstance(element.tag, str):
            element.tag = element.tag.rsplit("}", 1)[-1]
    if wurzel.find("BkToCstmrAcctRpt") is not None:
        raise KontoauszugError(TAGESUMSAETZE)
    berichte = [*wurzel.findall("BkToCstmrStmt/Stmt"), *wurzel.findall("BkToCstmrDbtCdtNtfctn/Ntfctn")]
    if not berichte:
        raise KontoauszugError(NICHT_LESBAR)
    return berichte


def _text(element: Any, *pfade: str) -> str:
    """Erster nicht leerer Text zu einem der Pfade."""
    for pfad in pfade:
        if wert := (element.findtext(pfad) or "").strip():
            return str(wert)
    return ""


def _betrag(element: Any, *pfade: str) -> Decimal | None:
    try:
        betrag = Decimal(_text(element, *pfade))
    except InvalidOperation:
        return None
    if not betrag.is_finite() or abs(betrag) >= _BETRAG_GRENZE:
        return None
    return abs(betrag).quantize(Decimal("0.01"))


def _tag(umsatz: Any) -> date | None:
    try:
        return date.fromisoformat(_text(umsatz, "BookgDt/Dt", "BookgDt/DtTm", "ValDt/Dt", "ValDt/DtTm")[:10])
    except ValueError:
        return None


def _buchungen(umsatz: Any) -> Iterator[Buchung]:
    """
    Buchungen eines Umsatzes (``Ntry``) zu unseren Dateien: je Einzelumsatz mit Kennung eine, sonst die Sammelbuchung.
    Nicht endgültig gebuchte Umsätze und die Umkehr einer Gutschrift (``RvslInd`` bei einer Belastung) zählen nicht.
    """
    eingang = _text(umsatz, "CdtDbtInd") == "CRDT"
    umkehr = _text(umsatz, "RvslInd").lower() in ("true", "1")
    tag = _tag(umsatz)
    if _text(umsatz, "Sts/Cd", "Sts") != "BOOK" or tag is None or (umkehr and not eingang):
        return
    einzeln = umsatz.findall("NtryDtls/TxDtls")
    gefunden = False
    for umsatzdetail in einzeln:
        kennung = _kennung(umsatzdetail, eingang)
        pfade = ("Amt", "AmtDtls/TxAmt/Amt", "AmtDtls/InstdAmt/Amt")
        betrag = _betrag(umsatzdetail, *pfade) or (_betrag(umsatz, "Amt") if len(einzeln) == 1 else None)
        if kennung and betrag is not None:
            gefunden = True
            yield Buchung(tag=tag, betrag=betrag, eingang=eingang, kennung=kennung, code=_code(umsatzdetail, eingang))
    if gefunden:
        return
    referenz, betrag = _referenz(umsatz), _betrag(umsatz, "Amt")
    if referenz and betrag is not None:
        code = _code(einzeln[0], eingang) if einzeln else (SONSTIGER if eingang else "")
        yield Buchung(tag=tag, betrag=betrag, eingang=eingang, referenz=referenz, code=code)


def _kennung(umsatzdetail: Any, eingang: bool) -> str:
    """Ende-zu-Ende-Kennung; bei einer Rückgabe notfalls aus dem Verwendungszweck, wo manche Banken sie nennen."""
    kennung = _text(umsatzdetail, "Refs/EndToEndId")
    if KENNUNG.fullmatch(kennung):
        return kennung
    if eingang:
        texte = [e.text or "" for e in (*umsatzdetail.findall("RmtInf/Ustrd"), *umsatzdetail.findall("AddtlTxInf"))]
        if treffer := KENNUNG.search(" ".join(texte)):
            return treffer[0]
    return ""


def _referenz(umsatz: Any) -> str:
    """Referenz der Datei bei einer Buchung in einer Summe (Kennung des Auftrags oder der Nachricht)."""
    for pfad in (
        "NtryDtls/Btch/PmtInfId",
        "NtryDtls/Btch/MsgId",
        "NtryDtls/TxDtls/Refs/PmtInfId",
        "NtryDtls/TxDtls/Refs/MsgId",
    ):
        for element in umsatz.findall(pfad):
            if REFERENZ.fullmatch((element.text or "").strip()):
                return str(element.text).strip()
    treffer = _REFERENZ_IM_TEXT.search(_text(umsatz, "AddtlNtryInf"))
    return treffer[0] if treffer else ""


def _code(umsatzdetail: Any, eingang: bool) -> str:
    """Grund eines Rückläufers; leer bei einer Belastung."""
    return GRUENDE.get(_text(umsatzdetail, "RtrInf/Rsn/Cd").upper(), SONSTIGER) if eingang else ""
