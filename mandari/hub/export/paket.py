# SPDX-License-Identifier: AGPL-3.0-or-later
"""
BagIt-Paket (RFC 8493) als ZIP-Datenstrom.

Alles liegt in einem Ordner mit dem Namen des Pakets: ``bagit.txt``, ``bag-info.txt``, die Nutzdaten unter ``data/``,
ihre SHA-256-Prüfsummen in ``manifest-sha256.txt`` und die Prüfsummen der übrigen Dateien in
``tagmanifest-sha256.txt``. Die Prüfsummen entstehen beim Schreiben, deshalb stehen die Listen am Ende des Archivs; auf
die Reihenfolge kommt es beim Prüfen nicht an (``bagit.py --validate``).
"""

from __future__ import annotations

import hashlib
import posixpath
import re
import unicodedata
from collections.abc import Iterable, Iterator, Mapping
from datetime import datetime
from typing import Final

from .zipstrom import Zipstrom

BAGIT: Final = "BagIt-Version: 1.0\nTag-File-Character-Encoding: UTF-8\n"
NUTZDATEN: Final = "data"
#: Längster Dateiname im Paket (ohne Ordner), damit Windows ihn auch in einem tiefen Ordner entpackt
NAME_MAX: Final = 100
#: Namen, die Windows nicht als Datei anlegt
_RESERVIERT: Final = re.compile(r"(?i)^(con|prn|aux|nul|com\d|lpt\d)(\.|$)")
#: Zeichen, die in Dateinamen nicht überall erlaubt sind, dazu „%“ (BagIt müsste es kodieren)
_VERBOTEN: Final = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*%]')


def dateiname(name: str, ersatz: str = "datei") -> str:
    """Dateiname, der sich unter Windows, macOS und Linux gleich entpacken lässt; die Endung bleibt."""
    sauber = _VERBOTEN.sub("_", unicodedata.normalize("NFC", name)).strip(" .")
    sauber = re.sub(r"\s+", " ", sauber)
    if not sauber or _RESERVIERT.match(sauber):
        sauber = f"{ersatz}-{sauber}" if sauber else ersatz
    if len(sauber) > NAME_MAX:
        stamm, endung = posixpath.splitext(sauber)
        endung = endung[:12]
        sauber = stamm[: NAME_MAX - len(endung)].rstrip(" .") + endung
    return sauber


class Paket:
    """Ein BagIt-Paket im Entstehen; jede Methode liefert Bytes des ZIP-Archivs."""

    def __init__(self, ordner: str, zeitpunkt: datetime) -> None:
        self.ordner = dateiname(ordner, "mandari-export")
        self.zeitpunkt = zeitpunkt
        self.bytes_nutzdaten = 0
        self._zip = Zipstrom(zeitpunkt)
        self._nutzdaten: dict[str, str] = {}
        self._beschreibung: dict[str, str] = {}
        #: Schon vergebene Pfade ohne Groß- und Kleinschreibung: Windows und macOS unterscheiden sie nicht
        self._vergeben: set[str] = set()

    @property
    def dateien(self) -> int:
        """Zahl der Dateien unter ``data/``."""
        return len(self._nutzdaten)

    def freier_pfad(self, ordner: str, name: str) -> str:
        """Pfad unter ``data/``, der noch frei ist; gleiche Namen bekommen eine Nummer. Er gilt damit als vergeben."""
        sauber = dateiname(name)
        stamm, endung = posixpath.splitext(sauber)
        nummer = 1
        pfad = posixpath.join(ordner, sauber)
        while pfad.lower() in self._vergeben:
            nummer += 1
            pfad = posixpath.join(ordner, f"{stamm} ({nummer}){endung}")
        self._vergeben.add(pfad.lower())
        return pfad

    def nutzdatei(self, pfad: str, stuecke: Iterable[bytes], groesse: int | None = None) -> Iterator[bytes]:
        """Datei unter ``data/`` anfügen; ``pfad`` ist relativ dazu."""
        if pfad in self._nutzdaten:
            raise ValueError(f"{pfad} steht schon im Paket")
        self._vergeben.add(pfad.lower())
        yield from self._schreiben(f"{NUTZDATEN}/{pfad}", stuecke, groesse, self._nutzdaten, pfad)

    def beschreibung(self, name: str, inhalt: str | bytes) -> Iterator[bytes]:
        """Datei neben ``data/`` anfügen (LIESMICH und die Dateien von BagIt)."""
        daten = inhalt.encode("utf-8") if isinstance(inhalt, str) else inhalt
        yield from self._schreiben(name, (daten,), len(daten), self._beschreibung, name)

    def _schreiben(
        self, name: str, stuecke: Iterable[bytes], groesse: int | None, liste: dict[str, str], schluessel: str
    ) -> Iterator[bytes]:
        summe = hashlib.sha256()
        laenge = 0

        def mitlesen() -> Iterator[bytes]:
            nonlocal laenge
            for stueck in stuecke:
                summe.update(stueck)
                laenge += len(stueck)
                yield stueck

        yield from self._zip.eintrag(f"{self.ordner}/{name}", mitlesen(), groesse)
        liste[schluessel] = summe.hexdigest()
        if liste is self._nutzdaten:
            self.bytes_nutzdaten += laenge

    def abschluss(self, angaben: Mapping[str, str]) -> Iterator[bytes]:
        """Angaben zum Paket, Prüfsummen und das Ende des Archivs."""
        info = {
            **angaben,
            "Bagging-Date": self.zeitpunkt.date().isoformat(),
            "Payload-Oxum": f"{self.bytes_nutzdaten}.{self.dateien}",
        }
        yield from self.beschreibung("bagit.txt", BAGIT)
        yield from self.beschreibung("bag-info.txt", "".join(f"{k}: {_eine_zeile(v)}\n" for k, v in info.items()))
        yield from self.beschreibung(
            "manifest-sha256.txt", _summen({f"{NUTZDATEN}/{p}": s for p, s in self._nutzdaten.items()})
        )
        yield from self.beschreibung("tagmanifest-sha256.txt", _summen(self._beschreibung))
        yield from self._zip.ende()


def _eine_zeile(wert: str) -> str:
    return " ".join(wert.split())


def _summen(liste: Mapping[str, str]) -> str:
    return "".join(f"{summe}  {pfad}\n" for pfad, summe in sorted(liste.items()))
