# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ablage in einem WebDAV-Ordner (RFC 4918) für die Adapter ``dms.xdomea`` und ``dms.datei`` (Issue #154).

Nur die Methoden, die ein Austauschordner braucht: ``PROPFIND`` (Tiefe 0) zum Prüfen, ``MKCOL`` für den Unterordner
einer Akte (ein schon vorhandener ist kein Fehler; den Zielordner selbst legt die Verwaltung an) und ``PUT`` für
Dateien. Ein ``PUT`` auf denselben Namen überschreibt; so
ist eine erneute Zustellung derselben Übergabe unschädlich. Pfade werden je Abschnitt kodiert, ``..`` und leere
Abschnitte fallen weg, damit kein Name aus mandari den Zielordner verlässt.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Final
from urllib.parse import quote

import httpx

from .. import verbindung
from ..ausgang import ZustellError

#: Ordner gibt es schon (RFC 4918, 9.3.1)
VORHANDEN: Final = 405
UNERLAUBT: Final = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
#: Längster Abschnitt eines Pfads (Zeichen)
LAENGE: Final = 150
PROPFIND: Final = (
    b'<?xml version="1.0" encoding="utf-8"?><propfind xmlns="DAV:"><prop><resourcetype/></prop></propfind>'
)


def abschnitt(name: str) -> str:
    """Ein Abschnitt eines Pfads: ohne Trenner und Steuerzeichen, nie ``.`` oder ``..``."""
    sauber = UNERLAUBT.sub("_", name).strip(" .")
    return sauber[:LAENGE] or "_"


def adresse(basis: str, *teile: str) -> str:
    """Adresse unter ``basis`` aus Abschnitten (jeder kodiert); ein Zielordner aus der Anbindung darf ``/`` enthalten."""
    pfad = [quote(abschnitt(teil), safe="") for teil in _abschnitte(teile)]
    return "/".join([basis.rstrip("/"), *pfad])


def _abschnitte(teile: Iterable[str]) -> list[str]:
    ergebnis: list[str] = []
    for teil in teile:
        ergebnis += [stueck for stueck in str(teil).split("/") if stueck.strip(" .")]
    return ergebnis


def pruefen(http: httpx.Client, ziel: str) -> None:
    """Gibt es den Ordner und darf der Benutzer ihn lesen?"""
    verbindung.aufrufen(http, "PROPFIND", ziel, content=PROPFIND, headers={"Depth": "0", "Content-Type": "text/xml"})


def ordner(http: httpx.Client, eltern: str, name: str) -> str:
    """Unterordner ``name`` im vorhandenen Ordner ``eltern`` anlegen (vorhanden ist kein Fehler); liefert die Adresse."""
    ziel = adresse(eltern, name)
    try:
        verbindung.aufrufen(http, "MKCOL", ziel + "/")
    except ZustellError as fehler:
        if fehler.antwortcode != VORHANDEN:
            raise
    return ziel


def ablegen(http: httpx.Client, ziel: str, inhalt: bytes, typ: str) -> None:
    verbindung.aufrufen(http, "PUT", ziel, content=inhalt, headers={"Content-Type": typ or "application/octet-stream"})
