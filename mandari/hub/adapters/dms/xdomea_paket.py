# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Nachrichten nach xdomea 4.0.0 aus den Angaben einer Übergabe (Issue #154). Reine Funktionen ohne Netz und Datenbank.

**Nachrichten:** je Nachrichtentyp eine Funktion auf gemeinsamen Bausteinen für Kopf, Akte und Dokument:

- ``abgabe_0401``: Abgabe an das DMS (``Abgabe.Abgabe.0401``), für den Adapter ``dms.xdomea``.
- ``aussonderung_0503``: Aussonderung an das zuständige Archiv (``Aussonderung.Aussonderung.0503``), als Paket zum
  Herunterladen an der Akte.

Eine weitere Nachricht (etwa ``FVDaten.SGOAblegen.0605``) oder Fassung (xdomea 5.0.0) kommt als eigene Funktion dazu
und nutzt dieselben Bausteine; ``Fassung`` hält Namensraum und Version des Standards.

**Paket:** ZIP mit der Nachricht (``<ProzessID>_<Nachricht>.xml``) und je Dokument der Datei unter ihrem Namen im
Paket (``<UUID>_<Name>``). Kennungen sind stabil: Die Akte trägt als ``xdomeaUUID`` ihre Kennung in mandari, jedes
Dokument seine; der Dateiname im Paket hängt an Dokument und Fassung. Dieselbe Übergabe ergibt so dasselbe Paket, auch
wenn der Adapter es nach einem Ausfall erneut ablegt.

**Abbildung:** Aktenzeichen → ``Kennzeichen`` und ``Aktenplaneinheit``, Aufbewahrungsfrist → ``Aufbewahrungsdauer``,
Aussonderung → ``Aussonderungsart`` (archivieren A, bewerten B, vernichten V), Dateityp → Codeliste Dateiformat 1.0,
nichtöffentliche Dokumente → Bemerkung „nichtöffentlich“ (eine Geheimhaltung im Sinne der VSA ist das nicht).
"""

from __future__ import annotations

import io
import re
import uuid
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final
from xml.etree.ElementTree import Element, SubElement, register_namespace, tostring


@dataclass(frozen=True)
class Fassung:
    """Fassung des Standards: Namensraum der Nachrichten, Version und Version der Codeliste der Nachrichtentypen."""

    version: str
    namensraum: str
    nachrichtentypen: str


XDOMEA_4: Final = Fassung(version="4.0.0", namensraum="urn:xoev-de:xdomea:schema:4.0.0", nachrichtentypen="3.0")
PRODUKT: Final = "mandari"
HERSTELLER: Final = "mandari"
#: Namensraum für stabile Kennungen (Dateinamen und Nachrichten), aus der Kennung in mandari abgeleitet
NAMENSRAUM_KENNUNG: Final = uuid.UUID("6a3c1e0b-7f0e-4a59-9d8c-2f1b5c6d7e80")
#: Dateityp (Endung) → Code der Codeliste Dateiformat 1.0; unbekannt: ``100`` (Sonstiges)
DATEIFORMATE: Final = {
    "bmp": "001",
    "csv": "002",
    "doc": "003",
    "eml": "006",
    "htm": "007",
    "html": "008",
    "jpeg": "010",
    "jpg": "011",
    "msg": "012",
    "odp": "013",
    "ods": "014",
    "odt": "015",
    "pdf": "018",
    "png": "019",
    "ppt": "020",
    "rtf": "022",
    "tif": "023",
    "tiff": "024",
    "xls": "028",
    "xml": "030",
    "docx": "035",
    "xlsx": "036",
    "pptx": "037",
    "txt": "045",
}
SONSTIGES_FORMAT: Final = "100"
#: Aussonderung im Aktenplan → Code der Codeliste Aussonderungsart 1.0
AUSSONDERUNGSARTEN: Final = {"archivieren": "A", "bewerten": "B", "vernichten": "V"}
#: Medium: elektronisch
ELEKTRONISCH: Final = "001"
UNERLAUBT: Final = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


@dataclass(frozen=True)
class Paket:
    """Fertiges Paket: Dateiname, Inhalt (ZIP) und die Kennung je Dokument (``file`` → ``xdomeaUUID``)."""

    name: str
    inhalt: bytes
    kennungen: Mapping[str, str]


# =============================================================================
# Nachrichten
# =============================================================================


def abgabe_0401(
    uebergabe: Mapping[str, Any],
    inhalte: Mapping[str, bytes],
    *,
    empfaenger: str = "",
    fassung: Fassung = XDOMEA_4,
) -> Paket:
    """
    Abgabe einer Akte mit den Dokumenten der Übergabe an das DMS. ``uebergabe`` wie aus der Abfrage
    ``session.record_transfer.export``, ``inhalte`` je Dokument (``file``) die Datei. Prozess ist die Übergabe.
    """
    prozess = str(uebergabe["transfer"])
    dokumente = list(uebergabe["documents"])
    wurzel = _wurzel("Abgabe.Abgabe.0401", fassung)
    _kopf(
        wurzel,
        fassung,
        code="0401",
        prozess=prozess,
        zeitpunkt=str(uebergabe["created_at"]),
        absender=str(uebergabe["tenant"]["name"]),
        empfaenger=empfaenger,
    )
    for name, wert in (
        ("Importbestaetigung", "1"),
        ("Empfangsbestaetigung", "0"),
        ("LfdNrNachrichtProTyp", "1"),
        ("GesamtanzahlNachrichtenProTyp", "1"),
    ):
        _feld(wurzel, fassung, name, wert)
    objekt = _el(wurzel, fassung, "Schriftgutobjekt")
    akte = _el(objekt, fassung, "Akte")
    _akte(akte, fassung, uebergabe["record"], dokumente, kontextobjekt=None)
    return _paket(prozess, "Abgabe.Abgabe.0401", wurzel, dokumente, inhalte)


def aussonderung_0503(
    kopf: Mapping[str, Any],
    dokumente: Sequence[tuple[Mapping[str, Any], bytes]],
    *,
    prozess: str,
    zeitpunkt: datetime,
    empfaenger: str = "",
    fassung: Fassung = XDOMEA_4,
) -> Paket:
    """
    Aussonderung einer Akte an das Archiv mit allen Dokumenten (``kopf`` mit ``tenant`` und ``record``, ``dokumente``
    als Angaben mit Inhalt). Die Akte ist Gegenstand der Aussonderung, kein Kontextobjekt.
    """
    angaben = [eintrag for eintrag, _ in dokumente]
    inhalte = {str(eintrag["file"]): inhalt for eintrag, inhalt in dokumente}
    wurzel = _wurzel("Aussonderung.Aussonderung.0503", fassung)
    _kopf(
        wurzel,
        fassung,
        code="0503",
        prozess=prozess,
        zeitpunkt=zeitpunkt.isoformat(),
        absender=str(kopf["tenant"]["name"]),
        empfaenger=empfaenger,
    )
    for name, wert in (
        ("Importbestaetigung", "1"),
        ("RueckmeldungArchivkennung", "0"),
        ("Empfangsbestaetigung", "0"),
        ("LfdNrNachrichtProTyp", "1"),
        ("GesamtanzahlNachrichtenProTyp", "1"),
    ):
        _feld(wurzel, fassung, name, wert)
    objekt = _el(wurzel, fassung, "Schriftgutobjekt")
    akte = _el(objekt, fassung, "Akte")
    _akte(akte, fassung, kopf["record"], angaben, kontextobjekt=False)
    return _paket(prozess, "Aussonderung.Aussonderung.0503", wurzel, angaben, inhalte)


# =============================================================================
# Bausteine
# =============================================================================


def _el(eltern: Element, fassung: Fassung, name: str) -> Element:
    return SubElement(eltern, f"{{{fassung.namensraum}}}{name}")


def _feld(eltern: Element, fassung: Fassung, name: str, wert: Any) -> Element | None:
    """Element mit Text; leere Werte entfallen (alle optionalen Felder sind in xdomea weglassbar)."""
    if wert is None or wert == "":
        return None
    element = _el(eltern, fassung, name)
    element.text = str(wert)
    return element


def _code(eltern: Element, fassung: Fassung, name: str, code: str, **attribute: str) -> Element:
    """Codeelement nach XÖV: Attribute der Codeliste, darin ``code`` ohne Namensraum."""
    element = _el(eltern, fassung, name)
    for schluessel, wert in attribute.items():
        element.set(schluessel, wert)
    SubElement(element, "code").text = code
    return element


def _wurzel(nachricht: str, fassung: Fassung) -> Element:
    register_namespace("xdomea", fassung.namensraum)
    wurzel = Element(f"{{{fassung.namensraum}}}{nachricht}")
    wurzel.set("produkt", PRODUKT)
    wurzel.set("produkthersteller", HERSTELLER)
    wurzel.set("standard", "xdomea")
    wurzel.set("version", fassung.version)
    return wurzel


def _kopf(
    wurzel: Element,
    fassung: Fassung,
    *,
    code: str,
    prozess: str,
    zeitpunkt: str,
    absender: str,
    empfaenger: str,
) -> None:
    kopf = _el(wurzel, fassung, "nachrichtenkopf")
    nachricht = _el(kopf, fassung, "identifikation.nachricht")
    SubElement(nachricht, "nachrichtenUUID").text = str(uuid.uuid5(NAMENSRAUM_KENNUNG, f"{prozess}:{code}"))
    typ = SubElement(nachricht, "nachrichtentyp")
    typ.set("listURI", "urn:xoev-de:xdomea:codeliste:nachrichtentyp")
    typ.set("listVersionID", fassung.nachrichtentypen)
    SubElement(typ, "code").text = code
    SubElement(nachricht, "erstellungszeitpunkt").text = _zeitpunkt(zeitpunkt)
    _kontakt(_el(kopf, fassung, "leser"), fassung, empfaenger or "DMS")
    _kontakt(_el(kopf, fassung, "autor"), fassung, absender)
    _feld(kopf, fassung, "ProzessID", prozess)


def _kontakt(kontakt: Element, fassung: Fassung, name: str) -> None:
    institution = _el(kontakt, fassung, "NameInstitution")
    _feld(institution, fassung, "Name", name[:255])


def _zeitpunkt(wert: str) -> str:
    """Zeitpunkt als ``xs:dateTime`` ohne Sekundenbruchteile."""
    return datetime.fromisoformat(wert).replace(microsecond=0).isoformat()


def _akte(
    akte: Element,
    fassung: Fassung,
    angaben: Mapping[str, Any],
    dokumente: Iterable[Mapping[str, Any]],
    *,
    kontextobjekt: bool | None,
) -> None:
    identifikation = _el(akte, fassung, "Identifikation")
    _feld(identifikation, fassung, "xdomeaUUID", angaben["id"])
    if kontextobjekt is not None:
        _feld(akte, fassung, "Kontextobjekt", "1" if kontextobjekt else "0")
    metadaten = _el(akte, fassung, "AllgemeineMetadaten")
    _feld(metadaten, fassung, "Betreff", angaben.get("title") or "")
    _feld(metadaten, fassung, "Kennzeichen", angaben.get("file_plan_mark") or "")
    _code(
        metadaten,
        fassung,
        "Medium",
        ELEKTRONISCH,
        listURI="urn:xoev-de:xdomea:codeliste:medium",
        listVersionID="1.0",
    )
    if angaben.get("file_plan_mark"):
        einheit = _el(metadaten, fassung, "Aktenplaneinheit")
        _feld(einheit, fassung, "Kennzeichen", angaben["file_plan_mark"])
        _feld(einheit, fassung, "Inhaltsangabe", angaben.get("file_plan_title") or "")
    _feld(metadaten, fassung, "ZeitpunktLetzteAenderung", _zeitpunkt(str(angaben["updated_at"])))
    _aussonderung(akte, fassung, angaben)
    inhalt = _el(akte, fassung, "Akteninhalt")
    for nummer, dokument in enumerate(dokumente, start=1):
        _dokument(_el(inhalt, fassung, "DokumentOderDokumentMitSchriftstueck"), fassung, dokument, nummer)


def _aussonderung(eltern: Element, fassung: Fassung, angaben: Mapping[str, Any]) -> None:
    jahre, art = angaben.get("retention_years"), AUSSONDERUNGSARTEN.get(str(angaben.get("disposal") or ""))
    if jahre is None and art is None:
        return
    metadaten = _el(eltern, fassung, "Aussonderungsmetadaten")
    if jahre is not None:
        _feld(_el(metadaten, fassung, "Aufbewahrungsdauer"), fassung, "AnzahlJahre", int(jahre))
    if art is not None:
        _code(
            _el(metadaten, fassung, "Aussonderungsart"),
            fassung,
            "Aussonderungsart",
            art,
            listURI="urn:xoev-de:xdomea:codeliste:aussonderungsart",
            listVersionID="1.0",
        )


def _dokument(huelle: Element, fassung: Fassung, angaben: Mapping[str, Any], nummer: int) -> None:
    dokument = _el(huelle, fassung, "Dokument")
    identifikation = _el(dokument, fassung, "Identifikation")
    _feld(identifikation, fassung, "xdomeaUUID", angaben["file"])
    _feld(identifikation, fassung, "NummerImUebergeordnetenContainer", nummer)
    metadaten = _el(dokument, fassung, "AllgemeineMetadaten")
    _feld(metadaten, fassung, "Betreff", angaben.get("name") or "")
    if angaben.get("confidentiality") == "nichtoeffentlich":
        _feld(metadaten, fassung, "Bemerkung", "nichtöffentlich")
    _code(
        metadaten,
        fassung,
        "Medium",
        ELEKTRONISCH,
        listURI="urn:xoev-de:xdomea:codeliste:medium",
        listVersionID="1.0",
    )
    _feld(metadaten, fassung, "ZeitpunktLetzteAenderung", _zeitpunkt(str(angaben["updated_at"])))
    _feld(dokument, fassung, "Typ", angaben.get("kind") or "")
    version = _el(dokument, fassung, "Version")
    _feld(version, fassung, "Nummer", angaben["version"])
    format_ = _el(version, fassung, "Format")
    endung = _endung(str(angaben.get("name") or ""))
    code = DATEIFORMATE.get(endung, SONSTIGES_FORMAT)
    _code(
        format_,
        fassung,
        "Name",
        code,
        listURI="urn:xoev-de:xdomea:codeliste:dateiformat",
        listVersionID="1.0",
    )
    if code == SONSTIGES_FORMAT:
        _feld(format_, fassung, "SonstigerName", endung or str(angaben.get("mime_type") or ""))
    # Pflichtfeld; die Version des Dateiformats (etwa PDF 1.7) kennt mandari nicht
    _el(format_, fassung, "Version")
    primaer = _el(format_, fassung, "Primaerdokument")
    _feld(primaer, fassung, "Dateiname", dateiname(angaben))
    _feld(primaer, fassung, "DateinameOriginal", angaben.get("name") or "")
    _feld(primaer, fassung, "DatumUhrzeit", _zeitpunkt(str(angaben["created_at"])))
    if angaben.get("sha256"):
        hash_ = _el(primaer, fassung, "Hash")
        _feld(hash_, fassung, "Wert", angaben["sha256"])
        _feld(hash_, fassung, "SonstigerAlgorithmus", "SHA-256")


def _endung(name: str) -> str:
    _, punkt, endung = name.rpartition(".")
    return endung.lower() if punkt else ""


def dateiname(angaben: Mapping[str, Any]) -> str:
    """Name der Datei im Paket: eigene UUID (aus Dokument und Fassung) und der bereinigte Name."""
    kennung = uuid.uuid5(NAMENSRAUM_KENNUNG, f"{angaben['file']}:{angaben['version']}")
    name = UNERLAUBT.sub("_", str(angaben.get("name") or "")).strip(" .")[:120]
    return f"{kennung}_{name}" if name else str(kennung)


def _paket(
    prozess: str,
    nachricht: str,
    wurzel: Element,
    dokumente: Sequence[Mapping[str, Any]],
    inhalte: Mapping[str, bytes],
) -> Paket:
    xml = b'<?xml version="1.0" encoding="UTF-8"?>\n' + tostring(wurzel, encoding="unicode").encode("utf-8")
    puffer = io.BytesIO()
    with zipfile.ZipFile(puffer, "w", compression=zipfile.ZIP_DEFLATED) as archiv:
        archiv.writestr(_eintrag(f"{prozess}_{nachricht}.xml"), xml)
        for dokument in dokumente:
            archiv.writestr(_eintrag(dateiname(dokument)), inhalte[str(dokument["file"])])
    return Paket(
        name=f"{prozess}_{nachricht}.zip",
        inhalt=puffer.getvalue(),
        kennungen={str(dokument["file"]): str(dokument["file"]) for dokument in dokumente},
    )


def _eintrag(name: str) -> zipfile.ZipInfo:
    """Eintrag mit festem Zeitstempel: Dasselbe Paket ist byte-gleich, wenn es erneut entsteht."""
    eintrag = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    eintrag.compress_type = zipfile.ZIP_DEFLATED
    return eintrag
