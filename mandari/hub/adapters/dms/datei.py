# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ablage als Datei mit Metadaten-XML (Issue #154): je Akte ein Unterordner im WebDAV-Zielordner, darin je Dokument die
Datei der übergebenen Fassung und eine XML mit ihren Angaben, dazu ``akte.xml`` mit den Angaben der Akte.

**Namen** hängen nur an Kennungen, nie an Titeln: Ordner ``<Kennung der Akte>``, Datei
``<Kennung>_v<Fassung>_<Name>``, Metadaten ``<Kennung>_v<Fassung>.xml``. Eine neue Fassung landet neben der alten,
eine erneute Zustellung überschreibt dieselben Dateien. Als Kennung im DMS meldet der Adapter den Pfad der Datei im
Zielordner.

**Metadaten** im eigenen, schlichten Format ``urn:mandari:ablage:1`` (Akte: Titel, Aktenzeichen, Aufbewahrung,
Aussonderung; Dokument: Name, Typ, Größe, SHA-256, Fassung, Dokumentart, Vertraulichkeit). Wer ein Standardformat
braucht, wählt xdomea.

Einstellungen der Anbindung: Adresse des WebDAV-Servers, ``ordner`` (Zielordner, muss es geben), ``benutzer`` und
``passwort``.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any, Final
from xml.etree.ElementTree import Element, SubElement, tostring

from ..models import Anbindung
from . import webdav
from .gemeinsam import Abgelegt, DmsAdapter, DmsQuittung, client

NAME: Final = "dms.datei"
NAMENSRAUM: Final = "urn:mandari:ablage:1"
XML: Final = "application/xml"
#: Angaben der Akte bzw. des Dokuments → Element in der Metadaten-XML
AKTE: Final = {
    "id": "kennung",
    "kind": "art",
    "title": "titel",
    "file_plan_mark": "aktenzeichen",
    "file_plan_title": "aktenplan",
    "retention_years": "aufbewahrung_jahre",
    "disposal": "aussonderung",
    "updated_at": "geaendert_am",
}
DOKUMENT: Final = {
    "file": "kennung",
    "version": "fassung",
    "name": "name",
    "mime_type": "typ",
    "size": "groesse",
    "sha256": "sha256",
    "kind": "dokumentart",
    "confidentiality": "vertraulichkeit",
    "retention_years": "aufbewahrung_jahre",
    "created_at": "angelegt_am",
    "updated_at": "geaendert_am",
}


class DateiAdapter(DmsAdapter):
    """Legt die Dokumente einer Übergabe als Dateien mit Metadaten-XML in einen WebDAV-Ordner."""

    name = NAME
    zielsystem = "datei"

    def ablegen(self, mandant: str, uebergabe: dict[str, Any], daten: dict[str, Any]) -> DmsQuittung:
        einstellungen = daten["einstellungen"]
        akte = uebergabe["record"]
        zielordner = webdav.adresse(daten["adresse"], str(einstellungen.get("ordner") or ""))
        abgelegt = []
        with client(daten) as http:
            ordner = webdav.ordner(http, zielordner, str(akte["id"]))
            webdav.ablegen(http, webdav.adresse(ordner, "akte.xml"), metadaten("akte", akte, AKTE), XML)
            for dokument in uebergabe["documents"]:
                stamm = f"{dokument['file']}_v{dokument['version']}"
                name = dateiname(stamm, str(dokument.get("name") or "dokument"))
                inhalt = self.inhalt(mandant, uebergabe, dokument)
                webdav.ablegen(http, webdav.adresse(ordner, name), inhalt, str(dokument.get("mime_type") or ""))
                xml = metadaten("dokument", dokument, DOKUMENT, akte=str(akte["id"]))
                webdav.ablegen(http, webdav.adresse(ordner, f"{stamm}.xml"), xml, XML)
                abgelegt.append(Abgelegt(datei=str(dokument["file"]), kennung=f"{akte['id']}/{name}"))
        return DmsQuittung(referenz=str(akte["id"]), dokumente=tuple(abgelegt))

    def verbindung_pruefen(self, anbindung: Anbindung) -> None:
        """Gibt es den Zielordner und darf der Benutzer ihn lesen?"""
        daten = anbindung.daten()
        with client(daten) as http:
            webdav.pruefen(
                http, webdav.adresse(daten["adresse"], str(daten["einstellungen"].get("ordner") or "")) + "/"
            )


def dateiname(stamm: str, name: str) -> str:
    """
    ``<Stamm>_<Name>`` als ein Abschnitt des Pfads, höchstens ``webdav.LAENGE`` Zeichen: ein langer Name wird vor seiner
    Endung gekürzt. So bleibt die Kennung im DMS gleich dem Namen, unter dem die Datei liegt.
    """
    rest = webdav.LAENGE - len(stamm) - 1
    sauber = webdav.UNERLAUBT.sub("_", name).strip(" .") or "_"
    if len(sauber) > rest:
        endung = PurePosixPath(sauber).suffix[:16]
        sauber = sauber[: rest - len(endung)] + endung
    return webdav.abschnitt(f"{stamm}_{sauber}")


def metadaten(art: str, angaben: Mapping[str, Any], felder: Mapping[str, str], **zusatz: str) -> bytes:
    """Metadaten-XML einer Akte oder eines Dokuments; leere Angaben entfallen."""
    wurzel = Element(f"{{{NAMENSRAUM}}}{art}")
    for schluessel, text in zusatz.items():
        SubElement(wurzel, f"{{{NAMENSRAUM}}}{schluessel}").text = text
    for schluessel, element in felder.items():
        wert = angaben.get(schluessel)
        if wert is not None and wert != "":
            SubElement(wurzel, f"{{{NAMENSRAUM}}}{element}").text = str(wert)
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + tostring(
        wurzel, encoding="unicode", default_namespace=NAMENSRAUM
    ).encode("utf-8")
