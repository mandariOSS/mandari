# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Öffentlichen Datensatz für die Messung der Vektorsuche abrufen (Issue #1694).

Holt Vorgänge einer Kommune über die öffentliche OParl-Schnittstelle von mandari und zu jedem Vorgang den Text der
Texterkennung seiner ersten Dateien (Objekt-Endpunkt ``/oparl/v1/file/<id>``). Nur öffentliche Daten, nur lesend,
gedrosselt unter dem Ratenlimit der Schnittstelle (120 Anfragen je Minute).

    python scripts/vektorsuche_messung/daten.py --kommune 3ae1b038-cf57-5305-a49b-83108c0d6b96 \\
        --seiten 8 --dateien 1 --ziel datensatz.json [--vorgaben mandari/insight_search/bewertung/semantisch.json]

``--vorgaben`` nimmt die erwarteten Vorgänge des Bewertungssatzes (Kennungen) zusätzlich auf, damit jede Anfrage
ihren Treffer im Datensatz hat.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path
from typing import Any

import httpx

BASIS = "https://oparl.mandari.de/oparl/v1"
KENNUNG = "mandari-vektormessung/1.0 (+https://github.com/mandariOSS/mandari)"
#: Abstand zwischen zwei Anfragen (Ratenlimit 120/min, mit Reserve)
ABSTAND = 0.7


class Abruf:
    """HTTP-Abruf mit Drossel und Wiederholung bei 429/5xx."""

    def __init__(self) -> None:
        self.client = httpx.Client(headers={"User-Agent": KENNUNG}, timeout=60, follow_redirects=True)
        self.zuletzt = 0.0
        self.anfragen = 0

    def json(self, url: str) -> dict[str, Any]:
        for versuch in range(6):
            warten = ABSTAND - (time.monotonic() - self.zuletzt)
            if warten > 0:
                time.sleep(warten)
            self.zuletzt = time.monotonic()
            self.anfragen += 1
            antwort = self.client.get(url)
            if antwort.status_code == 429 or antwort.status_code >= 500:
                time.sleep(float(antwort.headers.get("Retry-After") or 5 * (versuch + 1)))
                continue
            antwort.raise_for_status()
            return antwort.json()
        raise RuntimeError(f"Abruf gescheitert: {url}")


def _kurz(url: str) -> str:
    return url.rstrip("/").rsplit("/", 1)[-1]


def vorgang(abruf: Abruf, daten: dict[str, Any], dateien: int) -> dict[str, Any] | None:
    """Vorgang mit dem Text seiner ersten ``dateien`` Dateien (ohne erkannten Text: ``None``)."""
    kandidaten = [daten["mainFile"]] if daten.get("mainFile") else []
    kandidaten += list(daten.get("auxiliaryFile") or [])
    texte = []
    for datei in kandidaten[:dateien]:
        voll = abruf.json(datei["id"]) if isinstance(datei, dict) else abruf.json(datei)
        text = (voll.get("text") or "").strip()
        if len(text) >= 200:
            texte.append(
                {"id": _kurz(voll["id"]), "name": voll.get("name") or voll.get("fileName") or "", "text": text}
            )
    if not texte:
        return None
    return {
        "id": _kurz(daten["id"]),
        "reference": daten.get("reference") or "",
        "name": daten.get("name") or "",
        "paperType": daten.get("paperType") or "",
        "date": daten.get("date") or "",
        "files": texte,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--kommune", required=True, help="Kennung (UUID) der Kommune")
    parser.add_argument("--seiten", type=int, default=8, help="Zufällige Listenseiten (je 100 Vorgänge)")
    parser.add_argument("--dateien", type=int, default=1, help="Dateien je Vorgang")
    parser.add_argument("--hoechstens", type=int, default=0, help="Höchstens so viele Vorgänge (0 = alle)")
    parser.add_argument("--seed", type=int, default=1694)
    parser.add_argument("--vorgaben", type=Path, help="Bewertungssatz mit erwarteten Vorgängen (Kennungen)")
    parser.add_argument("--nur-titel", action="store_true", help="Nur Titel abrufen (ohne Dateitexte)")
    parser.add_argument("--ziel", type=Path, required=True)
    args = parser.parse_args()

    abruf = Abruf()
    erste = abruf.json(f"{BASIS}/body/{args.kommune}/papers")
    seiten = int(erste["pagination"]["totalPages"])
    zufall = random.Random(args.seed)
    auswahl = sorted(zufall.sample(range(1, seiten + 1), min(args.seiten, seiten)))
    roh: dict[str, dict[str, Any]] = {}
    for seite in auswahl:
        liste = erste if seite == 1 else abruf.json(f"{BASIS}/body/{args.kommune}/papers?page={seite}")
        for eintrag in liste["data"]:
            roh[_kurz(eintrag["id"])] = eintrag
    if args.vorgaben and args.vorgaben.is_file():
        satz = json.loads(args.vorgaben.read_text(encoding="utf-8"))
        for anfrage in satz.get("anfragen", []):
            for kennung in anfrage.get("erwartet", []):
                if kennung not in roh:
                    roh[kennung] = abruf.json(f"{BASIS}/paper/{kennung}")
    if args.nur_titel:
        titel = [
            {"id": k, "reference": v.get("reference") or "", "name": v.get("name") or "", "date": v.get("date") or ""}
            for k, v in roh.items()
        ]
        args.ziel.write_text(json.dumps(titel, ensure_ascii=False, indent=0), encoding="utf-8")
        print(f"{len(titel)} Titel, {abruf.anfragen} Anfragen", file=sys.stderr)
        return 0
    vorgaenge = []
    for nummer, daten in enumerate(roh.values(), start=1):
        if args.hoechstens and len(vorgaenge) >= args.hoechstens:
            break
        try:
            eintrag = vorgang(abruf, daten, args.dateien)
        except httpx.HTTPError as fehler:
            print(f"übersprungen: {_kurz(daten['id'])} ({type(fehler).__name__})", file=sys.stderr)
            continue
        if eintrag is not None:
            vorgaenge.append(eintrag)
        if nummer % 50 == 0:
            print(f"{nummer}/{len(roh)} Vorgänge, {len(vorgaenge)} mit Text", file=sys.stderr)
    args.ziel.write_text(json.dumps({"kommune": args.kommune, "vorgaenge": vorgaenge}, ensure_ascii=False))
    print(f"{len(vorgaenge)} Vorgänge mit Text, {abruf.anfragen} Anfragen", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
