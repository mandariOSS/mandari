# SPDX-License-Identifier: AGPL-3.0-or-later
"""Testhilfe: einen Gesamtexport erzeugen, auspacken und nach RFC 8493 prüfen (Issue #1795)."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile
from typing import Any

from django.utils import timezone

from hub.export.lauf import Lauf


class Export:
    """Entpackter Export mit seinen Hilfen zum Nachsehen."""

    def __init__(self, mandant: Any, **angaben: Any) -> None:
        self.lauf = Lauf(mandant, timezone.now(), mandant.name, **angaben)
        self.archiv = zipfile.ZipFile(io.BytesIO(b"".join(self.lauf.paketdaten())))
        self.ordner = self.archiv.namelist()[0].split("/")[0]

    def lesen(self, pfad: str) -> bytes:
        return self.archiv.read(f"{self.ordner}/{pfad}")

    def json(self, pfad: str) -> Any:
        return json.loads(self.lesen(pfad))

    def tabelle(self, name: str) -> list[dict[str, str]]:
        text = self.lesen(f"data/tabellen/{name}.csv").decode("utf-8-sig")
        return list(csv.DictReader(io.StringIO(text), delimiter=";"))

    def im_ordner(self, ordner: str) -> list[str]:
        return sorted(pfad for pfad in self.dateien if pfad.startswith(f"data/{ordner}/"))

    @property
    def dateien(self) -> set[str]:
        return {name.removeprefix(f"{self.ordner}/") for name in self.archiv.namelist()}


def pruefe_paket(export: Export) -> None:
    """Prüfung nach RFC 8493: Prüfsummen, Vollständigkeit in beide Richtungen, Payload-Oxum."""
    assert export.lesen("bagit.txt") == b"BagIt-Version: 1.0\nTag-File-Character-Encoding: UTF-8\n"
    listen: dict[str, dict[str, str]] = {}
    for liste in ("manifest-sha256.txt", "tagmanifest-sha256.txt"):
        zeilen = (zeile.split("  ", 1) for zeile in export.lesen(liste).decode("utf-8").splitlines())
        listen[liste] = {pfad: summe for summe, pfad in zeilen}
        for pfad, summe in listen[liste].items():
            assert hashlib.sha256(export.lesen(pfad)).hexdigest() == summe, pfad
    nutzdaten = {pfad for pfad in export.dateien if pfad.startswith("data/")}
    assert set(listen["manifest-sha256.txt"]) == nutzdaten
    assert set(listen["tagmanifest-sha256.txt"]) == export.dateien - nutzdaten - {"tagmanifest-sha256.txt"}
    info = dict(zeile.split(": ", 1) for zeile in export.lesen("bag-info.txt").decode("utf-8").splitlines())
    assert info["Payload-Oxum"] == f"{sum(len(export.lesen(p)) for p in nutzdaten)}.{len(nutzdaten)}"
