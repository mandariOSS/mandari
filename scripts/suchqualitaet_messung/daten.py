# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Öffentlichen Datensatz für die Messung der Suchqualität abrufen (Issue #940, ``manage.py suchqualitaet messen``).

Holt für die Kommunen des Bewertungssatzes (``mandari/insight_search/bewertung/anfragen.json``) eine Stichprobe über
die öffentliche OParl-Schnittstelle von mandari: zufällige Listenseiten der Vorgänge mit dem Text der Texterkennung
ihrer ersten Datei, Sitzungen im selben Anteil und alle Gremien. Daraus entstehen Dokumente in der Form der
Suchindizes (``insight_core.services.search_documents``), die ``messen.py`` in ein leeres Elasticsearch schreibt. Nur
öffentliche Daten, nur lesend, gedrosselt unter dem Ratenlimit der Schnittstelle (Abruf wie
``scripts/vektorsuche_messung/daten.py``).

    python scripts/suchqualitaet_messung/daten.py --seiten 10 --ziel datensatz.json
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import random
import sys
from pathlib import Path
from typing import Any

WURZEL = Path(__file__).resolve().parents[2]
#: Kurzname im Bewertungssatz → Kennung der Kommune bei mandari
KOMMUNEN = {
    "muenster": "3ae1b038-cf57-5305-a49b-83108c0d6b96",
    "koeln": "277544fa-c7eb-598a-b8fa-458b979ccbec",
    "darmstadt": "f105f260-3c05-5c93-b39a-09f5dcf01a7a",
}
#: Wie im Betrieb (``search_documents.PREVIEW_CHARS_PER_FILE``); Volltext je Datei hier gekürzt, damit der Datensatz
#: klein bleibt
VORSCHAU_ZEICHEN = 5000
TEXT_ZEICHEN = 200_000


def _abruf_klasse() -> Any:
    """Gedrosselter Abruf aus der Messung der Vektorsuche (eine Stelle für Ratenlimit und Wiederholung)."""
    pfad = WURZEL / "scripts" / "vektorsuche_messung" / "daten.py"
    spec = importlib.util.spec_from_file_location("vektor_daten", pfad)
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul.Abruf, modul.BASIS


def _kurz(url: str) -> str:
    return str(url).rstrip("/").rsplit("/", 1)[-1]


def _seiten(abruf: Any, url: str, anteil: float | None, zufall: random.Random) -> list[dict[str, Any]]:
    """Alle Einträge einer Liste oder ein zufälliger Anteil ihrer Seiten."""
    erste = abruf.json(url)
    gesamt = int(erste.get("pagination", {}).get("totalPages") or 1)
    if anteil is None:
        auswahl = list(range(1, gesamt + 1))
    else:
        auswahl = sorted(zufall.sample(range(1, gesamt + 1), max(1, min(gesamt, math.ceil(gesamt * anteil)))))
    eintraege: list[dict[str, Any]] = []
    for seite in auswahl:
        liste = erste if seite == 1 else abruf.json(f"{url}?page={seite}")
        eintraege += liste.get("data") or []
    return eintraege


def _organisation(daten: dict[str, Any], body_id: str) -> dict[str, Any]:
    return {
        "id": _kurz(daten["id"]),
        "type": "organization",
        "body_id": body_id,
        "name": daten.get("name") or "",
        "short_name": daten.get("shortName") or "",
        "organization_type": daten.get("organizationType") or "",
        "classification": daten.get("classification") or "",
    }


def _sitzung(daten: dict[str, Any], body_id: str, gremien: dict[str, str]) -> dict[str, Any]:
    ort = daten.get("location")
    ortname = (ort.get("description") or "") if isinstance(ort, dict) else ""
    return {
        "id": _kurz(daten["id"]),
        "type": "meeting",
        "body_id": body_id,
        "name": daten.get("name") or "",
        "organization_names": [gremien[o] for o in daten.get("organization") or [] if o in gremien],
        "location_name": ortname,
        "start": daten.get("start"),
        "end": daten.get("end"),
        "cancelled": bool(daten.get("cancelled")),
    }


def _vorgang(abruf: Any, daten: dict[str, Any], body_id: str, gremien: dict[str, str]) -> list[dict[str, Any]]:
    """Vorgang und seine erste Datei mit Text (Dokumente der Indizes ``papers`` und ``files``)."""
    kandidaten = [daten["mainFile"]] if daten.get("mainFile") else []
    kandidaten += list(daten.get("auxiliaryFile") or [])
    namen: list[str] = []
    for beratung in daten.get("consultation") or []:
        refs = (beratung.get("organization") or []) if isinstance(beratung, dict) else []
        namen += [gremien[r] for r in ([refs] if isinstance(refs, str) else refs) if r in gremien]
    paper_id = _kurz(daten["id"])
    dateien: list[dict[str, Any]] = []
    for datei in kandidaten[:3]:
        voll = abruf.json(datei["id"] if isinstance(datei, dict) else datei)
        text = (voll.get("text") or "").strip()
        if len(text) < 200:
            continue
        dateien.append(
            {
                "id": _kurz(voll["id"]),
                "type": "file",
                "body_id": body_id,
                "name": voll.get("name") or "",
                "file_name": voll.get("fileName") or "",
                "mime_type": voll.get("mimeType") or "",
                "text_content": text[:TEXT_ZEICHEN],
                "text_preview": text[:500],
                "paper_id": paper_id,
                "paper_name": daten.get("name") or "",
                "paper_reference": daten.get("reference") or "",
                "organization_names": sorted(set(namen)),
            }
        )
        break
    vorgang = {
        "id": paper_id,
        "type": "paper",
        "body_id": body_id,
        "name": daten.get("name") or "",
        "reference": daten.get("reference") or "",
        "paper_type": daten.get("paperType") or "",
        "date": daten.get("date"),
        "file_contents_preview": "\n\n".join(d["text_content"][:VORSCHAU_ZEICHEN] for d in dateien),
        "file_names": [d["file_name"] for d in dateien if d["file_name"]],
        "organization_names": sorted(set(namen)),
    }
    return [vorgang, *dateien]


def kommune(abruf: Any, basis: str, body_id: str, seiten: int, zufall: random.Random) -> dict[str, list[dict]]:
    """Stichprobe einer Kommune: ``seiten`` Listenseiten Vorgänge, Sitzungen im selben Anteil, alle Gremien."""
    body = abruf.json(f"{basis}/body/{body_id}")
    gremien_roh = _seiten(abruf, body["organization"], None, zufall)
    gremien = {g["id"]: g.get("name") or "" for g in gremien_roh}
    erste = abruf.json(body["paper"])
    anteil = min(1.0, seiten / max(1, int(erste["pagination"]["totalPages"])))
    vorgaenge_roh = _seiten(abruf, body["paper"], anteil, zufall)
    sitzungen_roh = _seiten(abruf, body["meeting"], anteil, zufall)
    dokumente: dict[str, list[dict[str, Any]]] = {
        "organizations": [_organisation(g, body_id) for g in gremien_roh],
        "meetings": [_sitzung(s, body_id, gremien) for s in sitzungen_roh],
        "papers": [],
        "files": [],
    }
    for nummer, daten in enumerate(vorgaenge_roh, start=1):
        try:
            vorgang, *dateien = _vorgang(abruf, daten, body_id, gremien)
        except Exception as fehler:  # einzelne Vorgänge dürfen fehlen
            print(f"übersprungen: {_kurz(daten['id'])} ({type(fehler).__name__})", file=sys.stderr)
            continue
        dokumente["papers"].append(vorgang)
        dokumente["files"] += dateien
        if nummer % 100 == 0:
            print(f"{nummer}/{len(vorgaenge_roh)} Vorgänge", file=sys.stderr)
    return dokumente


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seiten", type=int, default=10, help="Zufällige Listenseiten Vorgänge je Kommune (je 100)")
    parser.add_argument("--kommune", action="append", choices=sorted(KOMMUNEN), help="Nur diese (mehrfach)")
    parser.add_argument("--seed", type=int, default=940)
    parser.add_argument("--ziel", type=Path, required=True)
    args = parser.parse_args()

    abruf_klasse, basis = _abruf_klasse()
    abruf = abruf_klasse()
    zufall = random.Random(args.seed)
    datensatz: dict[str, Any] = {"seiten": args.seiten, "seed": args.seed, "kommunen": {}}
    for kurz in args.kommune or sorted(KOMMUNEN):
        body_id = KOMMUNEN[kurz]
        print(f"== {kurz}", file=sys.stderr)
        datensatz["kommunen"][kurz] = {"body_id": body_id, **kommune(abruf, basis, body_id, args.seiten, zufall)}
    args.ziel.write_text(json.dumps(datensatz, ensure_ascii=False), encoding="utf-8")
    zahlen = {k: {i: len(d) for i, d in v.items() if isinstance(d, list)} for k, v in datensatz["kommunen"].items()}
    print(f"{abruf.anfragen} Anfragen: {json.dumps(zahlen)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
