# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Pflichtfälle der Bedeutungssuche gegen die echte Suche messen (Issue #1694), nur lesend.

Jede Anfrage aus ``semantisch.json`` (andere Worte als der erwartete Vorgang: Synonyme, Umschreibungen, eine Stelle im
Text der Texterkennung) läuft zweimal durch die gruppierte Suche des Bürgerportals (``search_grouped``, erste Seite):
nur Wörter und hybrid (Wörter und Bedeutung, Rangfusion). Gemessen wird der Platz des ersten erwarteten Vorgangs
(``erwartet``), bei Fällen der Art ``top`` der ersten erwarteten Sitzung (``erwartet_sitzung``; ein
Tagesordnungspunkt findet sich über seine Sitzung): Treffer@10 und MRR@10 je Verfahren, dazu je Anfrage beide Plätze. Ausgegeben werden Anfragen, Plätze und Aktenzeichen,
keine Inhalte. Vor dem Umschalten (``SUCHE_HYBRID=aktiv``) muss hybrid bei den Pflichtfällen deutlich vorn liegen und
darf beim wörtlichen Satz (``manage.py suchqualitaet messen``) nicht schlechter werden.
"""

from __future__ import annotations

import json
import statistics
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Final

SATZ: Final = Path(__file__).with_name("semantisch.json")
SEITE: Final = 10


@dataclass
class Fall:
    """
    Eine Anfrage mit dem Platz des ersten erwarteten Vorgangs bzw. der ersten erwarteten Sitzung je Verfahren
    (``None``: nicht auf der ersten Seite).
    """

    text: str
    art: str
    aktenzeichen: list[str]
    platz_woerter: int | None = None
    platz_hybrid: int | None = None


@dataclass
class Bericht:
    kommune: str
    hybrid_verfuegbar: bool
    faelle: list[Fall] = field(default_factory=list)

    def kennzahlen(self) -> dict[str, Any]:
        def treffer(plaetze: list[int | None]) -> float | None:
            return round(statistics.mean(1.0 if p else 0.0 for p in plaetze), 3) if plaetze else None

        def mrr(plaetze: list[int | None]) -> float | None:
            return round(statistics.mean(1.0 / p if p else 0.0 for p in plaetze), 3) if plaetze else None

        woerter = [f.platz_woerter for f in self.faelle]
        hybrid = [f.platz_hybrid for f in self.faelle]
        return {
            "kommune": self.kommune,
            "anfragen": len(self.faelle),
            "hybrid_verfuegbar": self.hybrid_verfuegbar,
            "woerter_treffer_at_10": treffer(woerter),
            "woerter_mrr_at_10": mrr(woerter),
            "hybrid_treffer_at_10": treffer(hybrid) if self.hybrid_verfuegbar else None,
            "hybrid_mrr_at_10": mrr(hybrid) if self.hybrid_verfuegbar else None,
        }

    def als_dict(self) -> dict[str, Any]:
        return {"kennzahlen": self.kennzahlen(), "faelle": [asdict(f) for f in self.faelle]}

    def als_text(self) -> str:
        zeilen = [f"{'Anfrage':<60} {'Wörter':>7} {'Hybrid':>7}"]
        for f in self.faelle:
            w = "-" if f.platz_woerter is None else str(f.platz_woerter)
            h = "-" if f.platz_hybrid is None else str(f.platz_hybrid)
            zeilen.append(f"{f.text[:60]:<60} {w:>7} {h:>7}")
        zeilen.append("Kennzahlen: " + json.dumps(self.kennzahlen(), ensure_ascii=False))
        return "\n".join(zeilen)


def lade(datei: Path = SATZ) -> dict[str, Any]:
    daten: dict[str, Any] = json.loads(datei.read_text(encoding="utf-8"))
    return daten


def _platz(gruppen: list[dict[str, Any]], erwartet: set[str], art: str = "paper") -> int | None:
    for platz, gruppe in enumerate(gruppen[:SEITE], start=1):
        if gruppe.get("kind") == art and str(gruppe.get("key")) in erwartet:
            return platz
    return None


def erwartet(anfrage: dict[str, Any]) -> tuple[str, set[str]]:
    """Gruppe (``paper`` oder ``meeting``) und Kennungen, die als Treffer zählen."""
    if anfrage.get("erwartet_sitzung"):
        return "meeting", {str(k) for k in anfrage["erwartet_sitzung"]}
    return "paper", {str(k) for k in anfrage["erwartet"]}


def messen(dienst: Any, satz: dict[str, Any], body_id: str, *, hybrid_verfuegbar: bool) -> Bericht:
    """Jede Anfrage nur mit Wörtern und, wenn verfügbar, hybrid; ``dienst`` ist der Suchdienst."""
    bericht = Bericht(kommune=str(satz.get("kommune") or ""), hybrid_verfuegbar=hybrid_verfuegbar)
    for anfrage in satz["anfragen"]:
        art, kennungen = erwartet(anfrage)
        fall = Fall(
            text=anfrage["text"], art=anfrage.get("art", ""), aktenzeichen=list(anfrage.get("aktenzeichen", []))
        )
        woerter = dienst.search_grouped(anfrage["text"], body_id=body_id, page_size=SEITE, ranking="v2", hybrid=False)
        fall.platz_woerter = _platz(woerter["groups"], kennungen, art)
        if hybrid_verfuegbar:
            hybrid = dienst.search_grouped(anfrage["text"], body_id=body_id, page_size=SEITE, ranking="v2", hybrid=True)
            fall.platz_hybrid = _platz(hybrid["groups"], kennungen, art)
        bericht.faelle.append(fall)
    return bericht
