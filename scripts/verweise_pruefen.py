#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Wertet den Bericht der Link-Prüfung aus (Job „Verweise“ in ``.github/workflows/pr-check.yml``, Issue #690).

    python3 scripts/verweise_pruefen.py verweise.json

lychee nimmt Serverfehler und Zeitüberschreitungen hin (``lychee.toml``), nicht aber einen Server, der gar keine
Verbindung annimmt. Am 31.12.2026 war oparl.org so ausgefallen, und jeder Pull Request mit einer Änderung am CHANGELOG
war rot. Hier gilt deshalb: Verweise, die nachweislich ins Leere führen (404, unbekannter Host, ungültiges Zertifikat,
fehlende Datei), sind Fehler. Nimmt der Server gerade keine Verbindung an, gibt es nur eine Warnung.

Nur Standardbibliothek.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

#: Meldungen von lychee für einen Server, der nicht antwortet (lychee-lib/src/utils/reqwest.rs). Alles andere zählt als
#: Fehler, auch neue Meldungen einer späteren Version.
AUSFALL = re.compile(
    r"connection (?:refused|reset|failed|broken|closed)|network unreachable|no route to host|timed out"
    r"|dns temporarily unavailable",
    re.IGNORECASE,
)
#: Zweites Vorkommen derselben Adresse: lychee nennt den Grund nur beim ersten
WIEDERHOLT = re.compile(r"\(cached\)", re.IGNORECASE)


def auswerten(bericht: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Fehler und Warnungen als Zeilen „Datei:Zeile: Adresse – Grund“."""
    funde = [
        (datei, eintrag["url"], eintrag["status"], (eintrag.get("span") or {}).get("line", 0))
        for datei, eintraege in bericht["error_map"].items()
        for eintrag in eintraege
    ]

    def grund(status: dict[str, Any]) -> str:
        return str(status.get("details") or status["text"])

    ausgefallen = {url for _, url, status, _ in funde if "code" not in status and AUSFALL.search(grund(status))}
    fehler, warnungen = [], []
    for datei, url, status, zeile in sorted(funde, key=lambda fund: (fund[0], fund[3], fund[1])):
        nur_ausfall = url in ausgefallen and (AUSFALL.search(grund(status)) or WIEDERHOLT.search(status["text"]))
        (warnungen if nur_ausfall else fehler).append(f"{datei}:{zeile}: {url} – {grund(status)}")
    return fehler, warnungen


def main(argumente: list[str]) -> int:
    if len(argumente) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    bericht = json.loads(Path(argumente[0]).read_text(encoding="utf-8"))
    if not bericht["total"]:
        print("::error::Keine Verweise gefunden: Stimmen die Dateien im Aufruf von lychee?")
        return 1
    fehler, warnungen = auswerten(bericht)
    for zeile in warnungen:
        print(f"::warning::Server antwortet nicht: {zeile}")
    for zeile in fehler:
        print(f"::error::{zeile}")
    print(f"{bericht['total']} Verweise: {len(fehler)} ins Leere, {len(warnungen)} ohne Antwort des Servers")
    return 1 if fehler else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
