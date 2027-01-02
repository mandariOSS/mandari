# SPDX-License-Identifier: AGPL-3.0-or-later
"""
ZIP-Archiv als Datenstrom: Einträge gehen hinein, Bytes kommen heraus, nichts liegt dazwischen auf der Platte.

``zipfile`` schreibt in einen Ausgang, der nicht springen kann, von selbst mit Längen hinter dem Inhalt (Data
Descriptor). Kleine Inhalte sammelt der Strom vorab im Speicher und kennt so ihre Größe; das spart ihnen die
ZIP64-Kennzeichen, die ältere Programme stören.
"""

from __future__ import annotations

import zipfile
from collections.abc import Iterable, Iterator
from datetime import datetime
from typing import IO, Any, Final, cast

#: Bis zu dieser Größe wird ein Inhalt unbekannter Länge vor dem Schreiben im Speicher gesammelt
VORLAUF: Final = 4 * 1024 * 1024
#: Ab dieser Größe bekommt ein Eintrag ZIP64-Angaben (die Grenze ohne sie liegt bei 2 GiB)
GROSS: Final = 1024 * 1024 * 1024
#: Endungen, deren Inhalt schon komprimiert ist
KOMPRIMIERT: Final = frozenset(
    [
        "7z",
        "bz2",
        "docx",
        "gz",
        "heic",
        "jpeg",
        "jpg",
        "m4a",
        "mov",
        "mp3",
        "mp4",
        "odp",
        "ods",
        "odt",
        "ogg",
        "pdf",
        "png",
        "pptx",
        "webm",
        "webp",
        "woff2",
        "xlsx",
        "xz",
        "zip",
    ]
)


class _Ausgang:
    """Schreibziel für ``zipfile``: sammelt Bytes, bis sie abgeholt werden. Kein ``seek``: Der Strom geht nur vorwärts."""

    def __init__(self) -> None:
        self._teile: list[bytes] = []
        self._laenge = 0

    def write(self, daten: Any) -> int:
        stueck = bytes(daten)
        self._teile.append(stueck)
        self._laenge += len(stueck)
        return len(stueck)

    def tell(self) -> int:
        return self._laenge

    def flush(self) -> None:
        """Nichts zu tun: Die Bytes holt ``nehmen``."""

    def nehmen(self) -> bytes:
        daten = b"".join(self._teile)
        self._teile.clear()
        return daten


def _vorlauf(stuecke: Iterator[bytes]) -> tuple[list[bytes], bool]:
    """Stücke bis ``VORLAUF`` und ob der Inhalt damit vollständig ist."""
    gesammelt: list[bytes] = []
    laenge = 0
    for stueck in stuecke:
        gesammelt.append(stueck)
        laenge += len(stueck)
        if laenge > VORLAUF:
            return gesammelt, False
    return gesammelt, True


class Zipstrom:
    """Schreibt ein ZIP; jede Methode liefert die Bytes, die dabei entstehen."""

    def __init__(self, zeitpunkt: datetime) -> None:
        self._ausgang = _Ausgang()
        self._zip = zipfile.ZipFile(cast(IO[bytes], self._ausgang), "w", zipfile.ZIP_DEFLATED)
        self._zeit = zeitpunkt.timetuple()[:6]

    def eintrag(self, name: str, stuecke: Iterable[bytes], groesse: int | None = None) -> Iterator[bytes]:
        """Eine Datei anfügen. ``groesse``, wenn bekannt: entscheidet über ZIP64."""
        strom = iter(stuecke)
        vorab: list[bytes] = []
        if groesse is None:
            vorab, vollstaendig = _vorlauf(strom)
            if vollstaendig:
                groesse = sum(len(stueck) for stueck in vorab)
        angabe = zipfile.ZipInfo(name, date_time=cast(Any, self._zeit))
        endung = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        angabe.compress_type = zipfile.ZIP_STORED if endung in KOMPRIMIERT else zipfile.ZIP_DEFLATED
        # Lesbar für alle, wie eine gewöhnliche Datei; ohne Angabe legte ``unzip`` sie ohne Rechte an
        angabe.external_attr = 0o644 << 16
        with self._zip.open(angabe, "w", force_zip64=groesse is None or groesse >= GROSS) as ziel:
            for stueck in vorab:
                ziel.write(stueck)
            vorab.clear()
            for stueck in strom:
                ziel.write(stueck)
                if daten := self._ausgang.nehmen():
                    yield daten
        if daten := self._ausgang.nehmen():
            yield daten

    def ende(self) -> Iterator[bytes]:
        """Inhaltsverzeichnis des Archivs; danach ist es vollständig."""
        self._zip.close()
        if daten := self._ausgang.nehmen():
            yield daten
