# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Qualität und Durchsatz der Einbettungsmodelle messen (Issue #1694, ADR ``docs/adr/20261203-vektorsuche.md``).

Vergleicht je Modell auf einem öffentlichen Datensatz (``daten.py``) zwei Sätze von Anfragen:

* **bedeutung:** ``mandari/insight_search/bewertung/semantisch.json``, Anfragen mit anderen Worten als der erwartete
  Vorgang (Titel umschrieben oder eine Stelle im Text der Texterkennung) – die Pflichtfälle der Vektorsuche.
* **woertlich:** aus dem Datensatz gezogen: Aktenzeichen und genaue Titel. Hier muss die Wortsuche vorn bleiben; die
  hybride Suche darf sie nicht verschlechtern.

Verfahren:

* **Wörter (v2):** wie die Suche im Betrieb: Abbildung des Index ``papers`` (``insight_search.indices``, deutsche
  Analyse, Synonyme), Abfrage v2 (``insight_core.services.search_ranking``: alle Wörter, Phrasen, Aktenzeichen) mit
  Mindestrelevanz (5 % des besten Werts) und unscharfem Rückfall unter drei Treffern; ohne Aktualitätsbonus.
* **Bedeutung:** Abschnitte wie im Betrieb (``insight_search.vektor.abschnitte``: Titel als eigener Abschnitt, der Text
  der Texterkennung vollständig in Abschnitten mit Kopfzeile), Kosinus exakt, je Vorgang der beste Abschnitt.
* **Hybrid:** Rangfusion (Reciprocal Rank Fusion, k = 60) aus beiden Listen, mit Gewichten der Bedeutung und einer
  Mindestähnlichkeit der Abschnitte als Varianten.
* **Binäre Quantisierung:** Bedeutung über die Vorzeichen-Bits (Hamming) mit Nachsortierung, gegen die exakte Suche
  (Recall@10), wie ein Index auf ``binary_quantize`` in pgvector.

Kennzahlen: Treffer@10 (ein erwarteter Vorgang unter den ersten zehn), MRR@10, Recall@10; Durchsatz (Einheiten je
Sekunde auf dieser Maschine), Token je Abschnitt, Speicher, Ähnlichkeiten (für die Schwelle im Betrieb).

    python scripts/vektorsuche_messung/qualitaet.py --datensatz datensatz.json --modell bge-m3 \\
        --es http://localhost:9200 --ausgabe qualitaet-bge-m3.json
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import random
import resource
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

WURZEL = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(WURZEL / "mandari"))

from insight_search.indices import index_configs  # noqa: E402
from insight_search.synonyms import get_elasticsearch_synonyms  # noqa: E402
from insight_search.vektor.abschnitte import einbettungstext, zerlege  # noqa: E402


def _ranking() -> Any:
    """``search_ranking`` ohne Django laden (das Paket ``insight_core.services`` lädt sonst die Einstellungen)."""
    pfad = WURZEL / "mandari" / "insight_core" / "services" / "search_ranking.py"
    spec = importlib.util.spec_from_file_location("search_ranking_messung", pfad)
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = modul
    spec.loader.exec_module(modul)
    return modul


#: Modelle: Name auf Hugging Face, Präfix für Anfragen und Dokumente bzw. Prompt-Name
MODELLE: dict[str, dict[str, Any]] = {
    "bge-m3": {"hf": "BAAI/bge-m3"},
    "qwen3-0.6b": {"hf": "Qwen/Qwen3-Embedding-0.6B", "anfrage_prompt": "query"},
    "e5-small": {"hf": "intfloat/multilingual-e5-small", "anfrage": "query: ", "dokument": "passage: "},
    "granite-278m": {"hf": "ibm-granite/granite-embedding-278m-multilingual"},
}
RRF_K = 60
TIEFE = 100
MINDESTRELEVANZ = 0.05
#: Varianten der Fusion: Gewicht der Bedeutung (Wörter 1,0) und Mindestähnlichkeit eines Abschnitts
GEWICHTE = (1.0, 0.7, 0.5)
SCHWELLEN = (0.0, 0.45, 0.5, 0.55)


@dataclass
class Einheit:
    vorgang: str
    art: str
    text: str


def einheiten(datensatz: dict[str, Any]) -> list[Einheit]:
    """Titel je Vorgang und Abschnitte der Dateien mit Kopfzeile (wie im Betrieb)."""
    ergebnis: list[Einheit] = []
    for vorgang in datensatz["vorgaenge"]:
        kopf = f"{vorgang['paperType']} {vorgang['reference']}: {vorgang['name']}".strip()
        ergebnis.append(Einheit(vorgang["id"], "titel", kopf))
        for datei in vorgang["files"]:
            for abschnitt in zerlege(datei["text"]):
                ergebnis.append(Einheit(vorgang["id"], "abschnitt", einbettungstext(kopf, abschnitt.text)))
    return ergebnis


def woertliche_anfragen(datensatz: dict[str, Any], anzahl: int = 25) -> list[dict[str, Any]]:
    """Aktenzeichen und genaue Titel zufälliger Vorgänge (fester Zufallsstart)."""
    zufall = random.Random(1694)
    mit_nummer = [v for v in datensatz["vorgaenge"] if v["reference"]]
    mit_titel = [v for v in datensatz["vorgaenge"] if 20 <= len(v["name"]) <= 90]
    anfragen = [
        {"art": "aktenzeichen", "text": v["reference"], "erwartet": [v["id"]]}
        for v in zufall.sample(mit_nummer, min(anzahl, len(mit_nummer)))
    ]
    anfragen += [
        {"art": "titel_genau", "text": v["name"], "erwartet": [v["id"]]}
        for v in zufall.sample(mit_titel, min(anzahl, len(mit_titel)))
    ]
    return anfragen


def rangliste_je_vorgang(einheiten_: list[Einheit], werte: np.ndarray, schwelle: float = 0.0) -> list[str]:
    """Vorgänge nach ihrem besten Abschnitt, absteigend; Abschnitte unter ``schwelle`` zählen nicht."""
    reihenfolge = np.argsort(-werte)
    gesehen: dict[str, None] = {}
    for index in reihenfolge:
        if werte[int(index)] < schwelle:
            break
        gesehen.setdefault(einheiten_[int(index)].vorgang, None)
        if len(gesehen) >= TIEFE:
            break
    return list(gesehen)


def rrf(woerter: list[str], bedeutung: list[str], gewicht: float) -> list[str]:
    punkte: dict[str, float] = {}
    for liste, faktor in ((woerter, 1.0), (bedeutung, gewicht)):
        for platz, kennung in enumerate(liste, start=1):
            punkte[kennung] = punkte.get(kennung, 0.0) + faktor / (RRF_K + platz)
    return sorted(punkte, key=lambda k: -punkte[k])


def kennzahlen(ranglisten: list[list[str]], anfragen: list[dict[str, Any]], plaetze: bool = False) -> dict[str, Any]:
    treffer, mrr, recall, liste_plaetze = [], [], [], []
    for liste, anfrage in zip(ranglisten, anfragen, strict=True):
        erwartet = set(anfrage["erwartet"])
        oben = liste[:10]
        platz = next((i for i, k in enumerate(liste, start=1) if k in erwartet), None)
        liste_plaetze.append(platz)
        treffer.append(1.0 if platz is not None and platz <= 10 else 0.0)
        mrr.append(1.0 / platz if platz is not None and platz <= 10 else 0.0)
        recall.append(len(erwartet.intersection(oben)) / min(len(erwartet), 10))
    ergebnis: dict[str, Any] = {
        "treffer_at_10": round(statistics.mean(treffer), 3),
        "mrr_at_10": round(statistics.mean(mrr), 3),
        "recall_at_10": round(statistics.mean(recall), 3),
    }
    if plaetze:
        ergebnis["plaetze"] = liste_plaetze
    return ergebnis


# --- Wörter wie im Betrieb (Abfrage v2) ------------------------------------------------------------


def woerter(es_url: str, datensatz: dict[str, Any], saetze: dict[str, list[dict[str, Any]]]) -> dict[str, list]:
    from elasticsearch import Elasticsearch, helpers

    ranking = _ranking()
    es = Elasticsearch(es_url, request_timeout=120)
    index = "messung-papers"
    es.options(ignore_status=404).indices.delete(index=index)
    config = index_configs(get_elasticsearch_synonyms())["papers"]
    es.indices.create(index=index, settings=config["settings"], mappings=config["mappings"])
    helpers.bulk(
        es,
        (
            {
                "_index": index,
                "_id": v["id"],
                "id": v["id"],
                "name": v["name"],
                "reference": v["reference"],
                "paper_type": v["paperType"],
                "date": v["date"] or None,
                # Im Betrieb steht hier eine Vorschau, der volle Text im Index files; hier beides in einem Feld
                "file_contents_preview": "\n\n".join(d["text"] for d in v["files"]),
                "file_names": [d["name"] for d in v["files"]],
            }
            for v in datensatz["vorgaenge"]
        ),
    )
    es.indices.refresh(index=index)

    def suchen(query: dict[str, Any]) -> list[dict[str, Any]]:
        antwort = es.search(index=index, query=query, size=TIEFE, source=False)
        hits = antwort["hits"]["hits"]
        if not hits:
            return []
        schwelle = float(antwort["hits"]["max_score"] or 0) * MINDESTRELEVANZ
        return [h for h in hits if float(h["_score"] or 0) >= schwelle]

    ergebnis: dict[str, list] = {}
    for name, anfragen in saetze.items():
        listen = []
        for anfrage in anfragen:
            hits = suchen(ranking.text_query(anfrage["text"], "papers"))
            if len(hits) < 3:
                unscharf = suchen(ranking.fuzzy_query(anfrage["text"], "papers"))
                hits = unscharf if len(unscharf) > len(hits) else hits
            listen.append([h["_id"] for h in hits])
        ergebnis[name] = listen
    return ergebnis


# --- Bedeutung -------------------------------------------------------------------------------------


def lade_modell(name: str) -> tuple[Any, dict[str, Any]]:
    import torch
    from sentence_transformers import SentenceTransformer

    torch.set_num_threads(int(os.environ.get("MESSUNG_THREADS", os.cpu_count() or 4)))
    angaben = MODELLE[name]
    modell = SentenceTransformer(angaben["hf"], device="cpu", trust_remote_code=False)
    modell.max_seq_length = 512
    return modell, angaben


def einbetten(modell: Any, angaben: dict[str, Any], texte: list[str], *, anfrage: bool) -> np.ndarray:
    praefix = angaben.get("anfrage" if anfrage else "dokument", "")
    texte = [praefix + t for t in texte]
    optionen: dict[str, Any] = {"batch_size": 16, "normalize_embeddings": True, "convert_to_numpy": True}
    if anfrage and angaben.get("anfrage_prompt"):
        optionen["prompt_name"] = angaben["anfrage_prompt"]
    return np.asarray(modell.encode(texte, **optionen), dtype=np.float32)


def binaer_recall(dokumente: np.ndarray, anfragen: np.ndarray, kandidaten: int) -> float:
    """Recall@10 der Suche über Vorzeichen-Bits (Hamming) mit Nachsortierung gegen die exakte Suche."""
    bits_d = np.packbits(dokumente > 0, axis=1)
    bits_a = np.packbits(anfragen > 0, axis=1)
    tabelle = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint16)
    werte = []
    for nummer in range(anfragen.shape[0]):
        exakt = set(np.argsort(-(dokumente @ anfragen[nummer]))[:10].tolist())
        abstand = tabelle[np.bitwise_xor(bits_d, bits_a[nummer])].sum(axis=1)
        vorauswahl = np.argsort(abstand, kind="stable")[:kandidaten]
        nach = vorauswahl[np.argsort(-(dokumente[vorauswahl] @ anfragen[nummer]))][:10]
        werte.append(len(exakt.intersection(nach.tolist())) / 10)
    return round(statistics.mean(werte), 3)


def aehnlichkeiten(
    einheiten_: list[Einheit], werte: np.ndarray, anfragen: list[dict[str, Any]]
) -> dict[str, float | None]:
    """Median der besten Ähnlichkeit je Anfrage und der Ähnlichkeit des erwarteten Vorgangs (für die Schwelle)."""
    beste, erwartete, zehnte = [], [], []
    for nummer, anfrage in enumerate(anfragen):
        zeile = werte[nummer]
        sortiert = np.sort(zeile)[::-1]
        beste.append(float(sortiert[0]))
        zehnte.append(float(sortiert[min(9, len(sortiert) - 1)]))
        maske = np.array([e.vorgang in set(anfrage["erwartet"]) for e in einheiten_])
        if maske.any():
            erwartete.append(float(zeile[maske].max()))
    return {
        "beste_median": round(statistics.median(beste), 3),
        "zehnte_median": round(statistics.median(zehnte), 3),
        "erwarteter_median": round(statistics.median(erwartete), 3) if erwartete else None,
        "erwarteter_p10": round(float(np.percentile(erwartete, 10)), 3) if erwartete else None,
    }


def zaehle_token(modell: Any, texte: list[str]) -> float:
    tokenizer = modell.tokenizer
    return round(statistics.mean(len(tokenizer(t)["input_ids"]) for t in texte[:500]), 1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--datensatz", type=Path, required=True)
    parser.add_argument(
        "--anfragen", type=Path, default=WURZEL / "mandari" / "insight_search" / "bewertung" / "semantisch.json"
    )
    parser.add_argument("--modell", choices=sorted(MODELLE), action="append", default=[])
    parser.add_argument("--es", default="", help="Elasticsearch für die Wörter (leer: ohne Wörter und Hybrid)")
    parser.add_argument("--ausgabe", type=Path, required=True)
    args = parser.parse_args()

    datensatz = json.loads(args.datensatz.read_text(encoding="utf-8"))
    vorhanden = {v["id"] for v in datensatz["vorgaenge"]}
    satz = json.loads(args.anfragen.read_text(encoding="utf-8"))
    bedeutung_satz = [a for a in satz["anfragen"] if vorhanden.intersection(a["erwartet"])]
    for anfrage in bedeutung_satz:
        anfrage["erwartet"] = [k for k in anfrage["erwartet"] if k in vorhanden]
    saetze = {"bedeutung": bedeutung_satz, "woertlich": woertliche_anfragen(datensatz)}
    alle = einheiten(datensatz)
    ergebnis: dict[str, Any] = {
        "vorgaenge": len(datensatz["vorgaenge"]),
        "abschnitte": sum(1 for e in alle if e.art == "abschnitt"),
        "zeichen_text": sum(len(d["text"]) for v in datensatz["vorgaenge"] for d in v["files"]),
        "anfragen": {name: len(liste) for name, liste in saetze.items()},
        "anfragen_ohne_treffer_im_datensatz": len(satz["anfragen"]) - len(bedeutung_satz),
        "cpu": os.cpu_count(),
        "woerter_v2": {},
        "modelle": {},
    }
    wort_listen: dict[str, list] = {}
    if args.es:
        wort_listen = woerter(args.es, datensatz, saetze)
        for name, listen in wort_listen.items():
            ergebnis["woerter_v2"][name] = kennzahlen(listen, saetze[name], plaetze=True)

    for name in args.modell:
        beginn = time.perf_counter()
        modell, angaben = lade_modell(name)
        ladezeit = time.perf_counter() - beginn
        beginn = time.perf_counter()
        dokumente = einbetten(modell, angaben, [e.text for e in alle], anfrage=False)
        dauer = time.perf_counter() - beginn
        eintrag: dict[str, Any] = {
            "modell": MODELLE[name]["hf"],
            "dimensionen": int(dokumente.shape[1]),
            "ladezeit_s": round(ladezeit, 1),
            "rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024),
            "einheiten": len(alle),
            "einheiten_je_s": round(len(alle) / dauer, 2),
            "token_je_abschnitt": zaehle_token(modell, [e.text for e in alle if e.art == "abschnitt"]),
        }
        for satzname, anfragen in saetze.items():
            beginn = time.perf_counter()
            fragen = einbetten(modell, angaben, [a["text"] for a in anfragen], anfrage=True)
            eintrag.setdefault("ms_je_anfrage", round((time.perf_counter() - beginn) * 1000 / len(anfragen), 1))
            werte = fragen @ dokumente.T
            teil: dict[str, Any] = {
                "bedeutung": kennzahlen(
                    [rangliste_je_vorgang(alle, werte[i]) for i in range(len(anfragen))], anfragen, plaetze=True
                ),
                "aehnlichkeit": aehnlichkeiten(alle, werte, anfragen),
            }
            if satzname == "bedeutung":
                teil["binaer_recall_at_10"] = {str(k): binaer_recall(dokumente, fragen, k) for k in (100, 200, 400)}
            if wort_listen:
                for schwelle in SCHWELLEN:
                    sinn = [rangliste_je_vorgang(alle, werte[i], schwelle) for i in range(len(anfragen))]
                    for gewicht in GEWICHTE:
                        teil[f"hybrid_g{gewicht}_s{schwelle}"] = kennzahlen(
                            [rrf(w, b, gewicht) for w, b in zip(wort_listen[satzname], sinn, strict=True)], anfragen
                        )
            eintrag[satzname] = teil
        ergebnis["modelle"][name] = eintrag
        print(json.dumps({name: {k: v for k, v in eintrag.items() if k not in saetze}}, ensure_ascii=False))
        del modell
    ergebnis["anfragen_text"] = {name: [a["text"] for a in liste] for name, liste in saetze.items()}
    args.ausgabe.write_text(json.dumps(ergebnis, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
