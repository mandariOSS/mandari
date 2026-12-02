# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Reihenfolge der Dokumente einer Vorlage, überall dieselbe (Issue #1677): Sitzungsvorbereitung, Vorgangsseiten in
Work und im Bürgerportal, Vorgangslisten, Fraktionssitzung und Tagesordnungspunkte der Sitzungsseiten.

1. **Hauptdokument** (Antrag, Beschluss-, Berichts- oder Mitteilungsvorlage): das OParl ``mainFile`` der Vorlage.
   Nennt die Quelle keines (oder fehlt es unter den Dateien), stehen Dokumente vorn, deren Name nicht nach Anlage
   aussieht.
2. **Anlagen nacheinander:** nach der Nummer im Namen („Anlage 1“, „Anlage 2“, …, „Anlage 10“), dann in der
   Reihenfolge der Quelle (``auxiliaryFile``), zuletzt nach Namen in natürlicher Reihenfolge (Zahlen als Zahlen).

Die Funktionen fragen nie selbst nach: Sind die Rohdaten der Vorlage nicht geladen (``defer``), gilt die Reihenfolge
ohne Angaben der Quelle, statt sie je Vorlage nachzuladen.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from typing import Any

#: „Anlage“, „Anhang“, „Beilage“ als eigenes Wort, nicht in „Kläranlage“ oder „PV-Anlage“
_WORT = r"(?<![^\W\d_])(?<!-)(?:anlage|anhang|beilage)n?"
#: Name beginnt mit der Bezeichnung, auch hinter einer Vorlagennummer („Anlage zur Vorlage“, „V_0444_2026_Anlage_1“,
#: „2. Anhang“), nicht „Antrag auf Anlage eines Spielplatzes“ oder „Beschlussvorlage mit Anlagen“
_ANLAGE_ANFANG = re.compile(r"^[\W_]*(?:[^\W\d_]{0,4}[\W_]*\d+(?:[\W_]+\d+)*[\W_]+)?" + _WORT, re.IGNORECASE)
#: Nummer einer Anlage: „Anlage 1“, „Anlage_2_Lageplan“, „Anhang Nr. 3“, „Anlagen 4-6“ (erste Zahl), „Lageplan
#: (Anlage 2)“; höchstens dreistellig, damit „Anlage_2023-05-12“ keine Nummer 2023 bekommt
_ANLAGE_NUMMER = re.compile(_WORT + r"[\s_.:\-–]*(?:nr\.?[\s_]*)?(\d{1,3})(?!\d)", re.IGNORECASE)
_ZAHLEN = re.compile(r"(\d+)")


def kennung(wert: Any) -> str:
    """Kennung einer Datei in den Rohdaten einer Vorlage: Objekt mit ``id`` oder die Adresse selbst."""
    if isinstance(wert, dict):
        return str(wert.get("id") or "")
    return wert if isinstance(wert, str) else ""


def quellreihenfolge(vorlage: Any) -> tuple[str, list[str]]:
    """Kennung des Hauptdokuments und der Anlagen laut Quelle (``mainFile``, ``auxiliaryFile``), sonst leer."""
    if vorlage is None:
        return "", []
    zurueckgestellt = getattr(vorlage, "get_deferred_fields", None)
    if zurueckgestellt is not None and "raw_json" in zurueckgestellt():
        return "", []
    roh = getattr(vorlage, "raw_json", None)
    if not isinstance(roh, dict):
        return "", []
    anlagen = roh.get("auxiliaryFile")
    return kennung(roh.get("mainFile")), [kennung(a) for a in anlagen] if isinstance(anlagen, list) else []


def _namen(datei: Any) -> tuple[str, str]:
    return str(getattr(datei, "name", "") or ""), str(getattr(datei, "file_name", "") or "")


def ist_anlage(datei: Any) -> bool:
    """Sieht der Name (oder Dateiname) nach Anlage aus: beginnt mit „Anlage“ o. Ä. oder nennt eine Anlagennummer?"""
    return any(_ANLAGE_ANFANG.search(name) or _ANLAGE_NUMMER.search(name) for name in _namen(datei) if name)


def anlagennummer(datei: Any) -> float:
    """Nummer der Anlage aus dem Namen, ersatzweise aus dem Dateinamen; ohne Nummer unendlich (ans Ende)."""
    for name in _namen(datei):
        treffer = _ANLAGE_NUMMER.search(name) if name else None
        if treffer:
            return int(treffer.group(1))
    return math.inf


def natuerlich(text: str) -> tuple[tuple[int, int | str], ...]:
    """Natürliche Sortierung ohne Groß- und Kleinschreibung: „Anlage 2“ vor „Anlage 10“."""
    return tuple(
        (0, int(teil)) if index % 2 else (1, teil.casefold()) for index, teil in enumerate(_ZAHLEN.split(text)) if teil
    )


def ordnen[T](dateien: Iterable[T], vorlage: Any = None) -> list[T]:
    """
    Dateien einer Vorlage (oder eines Tagesordnungspunkts ohne Vorlage) in der Reihenfolge Hauptdokument, Anlagen.

    ``vorlage`` liefert Hauptdokument und Reihenfolge der Quelle; ohne sie zählen nur die Namen. Gleichrangige
    Dateien behalten ihre Reihenfolge.
    """
    liste = list(dateien)
    haupt, anlagen = quellreihenfolge(vorlage)
    if haupt and not any(getattr(datei, "external_id", None) == haupt for datei in liste):
        haupt = ""
    rang_in_quelle = {wert: nummer for nummer, wert in enumerate(anlagen) if wert}

    def schluessel(datei: Any) -> tuple[int, float, float, tuple[tuple[int, int | str], ...]]:
        extern = getattr(datei, "external_id", None) or ""
        # Hauptdokument laut Quelle, sonst jedes Dokument, das nicht nach Anlage aussieht
        vorn = (extern != haupt) if haupt else ist_anlage(datei)
        name, dateiname = _namen(datei)
        return (
            int(vorn),
            anlagennummer(datei),
            rang_in_quelle.get(extern, math.inf),
            natuerlich(name or dateiname),
        )

    liste.sort(key=schluessel)
    return liste
