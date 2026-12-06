# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bewertungssatz der Bedeutungssuche und ``suchqualitaet bedeutung`` (Issue #1694)."""

from __future__ import annotations

import uuid
from typing import Any

from insight_search.bewertung import bedeutung


def test_bewertungssatz_ist_vollstaendig() -> None:
    satz = bedeutung.lade()

    assert satz["kommune"] == "muenster"
    texte = [a["text"] for a in satz["anfragen"]]
    assert len(texte) == len(set(texte)) >= 50
    # Pflichtfall aus dem Issue: ähnliche Wörter statt der Wörter des Titels
    assert "Radwege an Schulen" in texte
    for anfrage in satz["anfragen"]:
        assert anfrage["art"] in ("titel", "text", "top")
        if anfrage["art"] == "top":
            # Tagesordnungspunkt ohne Vorlage: Es zählt die Sitzung
            assert anfrage["erwartet"] == [] and anfrage["aktenzeichen"] == []
            assert anfrage["erwartet_sitzung"]
            for kennung in anfrage["erwartet_sitzung"]:
                uuid.UUID(kennung)
            continue
        assert anfrage["erwartet"] and len(anfrage["erwartet"]) == len(anfrage["aktenzeichen"])
        for kennung in anfrage["erwartet"]:
            uuid.UUID(kennung)
    assert sum(1 for a in satz["anfragen"] if a["art"] == "text") >= 10
    assert sum(1 for a in satz["anfragen"] if a["art"] == "top") >= 10


class _Dienst:
    def __init__(self) -> None:
        self.aufrufe: list[dict[str, Any]] = []

    def search_grouped(self, text: str, **angaben: Any) -> dict[str, Any]:
        self.aufrufe.append({"text": text, **angaben})
        if angaben["hybrid"]:
            return {"groups": [{"kind": "paper", "key": "X"}, {"kind": "paper", "key": "B"}]}
        return {"groups": [{"kind": "meeting", "key": "B"}, {"kind": "paper", "key": "A"}]}


def test_woerter_gegen_hybrid() -> None:
    satz = {
        "kommune": "muenster",
        "anfragen": [
            {"text": "Radwege an Schulen", "art": "titel", "erwartet": ["B"], "aktenzeichen": ["V/1"]},
            {"text": "Witzlebenstraße", "art": "titel", "erwartet": ["A"], "aktenzeichen": ["V/2"]},
        ],
    }
    dienst = _Dienst()

    bericht = bedeutung.messen(dienst, satz, "K1", hybrid_verfuegbar=True)

    assert [(f.platz_woerter, f.platz_hybrid) for f in bericht.faelle] == [(None, 2), (2, None)]
    kennzahlen = bericht.kennzahlen()
    assert kennzahlen["woerter_treffer_at_10"] == 0.5 and kennzahlen["woerter_mrr_at_10"] == 0.25
    assert kennzahlen["hybrid_treffer_at_10"] == 0.5 and kennzahlen["hybrid_mrr_at_10"] == 0.25
    assert {a["hybrid"] for a in dienst.aufrufe} == {False, True}
    assert all(a["body_id"] == "K1" and a["ranking"] == "v2" for a in dienst.aufrufe)
    assert "Radwege an Schulen" in bericht.als_text()


def test_tagesordnungspunkt_zaehlt_ueber_seine_sitzung() -> None:
    satz = {
        "kommune": "muenster",
        "anfragen": [{"text": "q", "art": "top", "erwartet": [], "erwartet_sitzung": ["B"], "aktenzeichen": []}],
    }

    bericht = bedeutung.messen(_Dienst(), satz, "K1", hybrid_verfuegbar=True)

    # Wörter: Sitzung B auf Platz 1; hybrid nur Vorgänge, auch einer mit derselben Kennung zählt nicht
    assert [(f.platz_woerter, f.platz_hybrid) for f in bericht.faelle] == [(1, None)]


def test_ohne_pgvector_nur_woerter() -> None:
    satz = {"kommune": "muenster", "anfragen": [{"text": "q", "erwartet": ["A"], "aktenzeichen": ["V/2"]}]}
    dienst = _Dienst()

    bericht = bedeutung.messen(dienst, satz, "K1", hybrid_verfuegbar=False)

    assert [a["hybrid"] for a in dienst.aufrufe] == [False]
    assert bericht.kennzahlen()["hybrid_treffer_at_10"] is None
