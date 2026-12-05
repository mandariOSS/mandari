# SPDX-License-Identifier: AGPL-3.0-or-later
"""
pgvector (eigenes Image auf postgres:16-alpine) gegen dense_vector/kNN in Elasticsearch 8.19 messen (Issue #1694).

Lädt ``--anzahl`` Vektoren mit 1024 Dimensionen (bge-m3) in beide Systeme und misst je Variante Ladezeit, Bauzeit des
Index, Platz auf der Platte, Antwortzeit (p50/p95, warm) und Recall@10 gegen die exakte Suche, ohne und mit Filter
auf eine Kommune (10 % bzw. 1 % der Vektoren), wie ihn die Suche je Kommune und Sichtbarkeit braucht.

Varianten:

* **pg-halfvec:** ``halfvec(1024)`` (2 Byte je Dimension) mit HNSW ``halfvec_cosine_ops``.
* **pg-binaer:** dieselbe Tabelle, HNSW nur über ``binary_quantize(vektor)::bit(1024)`` (128 Byte je Vektor im Index),
  Vorauswahl nach Hamming-Abstand, Nachsortierung über den vollen Vektor.
* **es-int8:** ``dense_vector`` mit ``int8_hnsw`` (Standard in 8.19), Vektor nicht in ``_source``.
* **es-bbq:** ``dense_vector`` mit ``bbq_hnsw`` (binäre Quantisierung von Elasticsearch) und Nachsortierung.

Die Vektoren sind künstlich: Häufungen um 2.000 Themen mit gemeinsamer Vorzugsrichtung (Einbettungen sind
anisotrop). Für Antwortzeit, Platz und Bauzeit genügt das; den Recall misst ``qualitaet.py`` zusätzlich an echten
Einbettungen. Ergebnis als JSON (``--ausgabe``).

    python scripts/vektorsuche_messung/skalierung.py --anzahl 200000 \\
        --pg postgresql://postgres:messung@localhost:5432/postgres --es http://localhost:9200 --ausgabe skalierung.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import numpy as np

DIM = 1024
ANFRAGEN = 200
#: Kommunen: 0 hat 10 %, 1 hat 1 % der Vektoren, die übrigen teilen sich den Rest
KOMMUNEN = 40


def daten(anzahl: int, seed: int = 1694) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Vektoren (normiert, float32), Kommune je Vektor und Anfragen."""
    rng = np.random.default_rng(seed)
    richtung = rng.standard_normal(DIM).astype(np.float32)
    richtung /= np.linalg.norm(richtung)
    themen = rng.standard_normal((2000, DIM)).astype(np.float32)
    themen /= np.linalg.norm(themen, axis=1, keepdims=True)

    def ziehen(n: int) -> np.ndarray:
        thema = rng.integers(0, len(themen), n)
        zweites = rng.integers(0, len(themen), n)
        # Kosinus zufälliger Paare um 0,35, im selben Thema um 0,75 (wie Einbettungen deutscher Texte)
        rauschen = rng.standard_normal((n, DIM)).astype(np.float32) / np.sqrt(DIM)
        v = 0.935 * richtung + themen[thema] + 0.35 * themen[zweites] + 0.71 * rauschen
        return (v / np.linalg.norm(v, axis=1, keepdims=True)).astype(np.float32)

    vektoren = np.concatenate([ziehen(min(50_000, anzahl - i)) for i in range(0, anzahl, 50_000)])
    zufall = rng.random(anzahl)
    kommune = np.where(zufall < 0.10, 0, np.where(zufall < 0.11, 1, rng.integers(2, KOMMUNEN, anzahl)))
    return vektoren, kommune.astype(np.int32), ziehen(ANFRAGEN)


def exakt(vektoren: np.ndarray, kommune: np.ndarray, anfragen: np.ndarray, filter_: int | None) -> list[set[int]]:
    auswahl = np.arange(len(vektoren)) if filter_ is None else np.flatnonzero(kommune == filter_)
    teil = vektoren[auswahl]
    return [set(auswahl[np.argsort(-(teil @ a))[:10]].tolist()) for a in anfragen]


def auswerten(suche: Callable[[np.ndarray], list[int]], anfragen: np.ndarray, wahr: list[set[int]]) -> dict[str, float]:
    for a in anfragen[:20]:  # aufwärmen
        suche(a)
    dauern, recall = [], []
    for a, w in zip(anfragen, wahr, strict=True):
        beginn = time.perf_counter()
        ids = suche(a)
        dauern.append((time.perf_counter() - beginn) * 1000)
        recall.append(len(w.intersection(ids[:10])) / 10)
    dauern.sort()
    return {
        "p50_ms": round(statistics.median(dauern), 2),
        "p95_ms": round(dauern[int(len(dauern) * 0.95) - 1], 2),
        "recall_at_10": round(statistics.mean(recall), 3),
    }


def _text(v: np.ndarray) -> str:
    return "[" + ",".join(f"{x:.5f}" for x in v.tolist()) + "]"


# --- pgvector ------------------------------------------------------------------------------------


def pgvector(dsn: str, vektoren: np.ndarray, kommune: np.ndarray, anfragen: np.ndarray, wahr: dict) -> dict[str, Any]:
    import psycopg

    ergebnis: dict[str, Any] = {}
    with psycopg.connect(dsn, autocommit=True) as conn:
        cur = conn.cursor()
        cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
        cur.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        ergebnis["pgvector"] = cur.fetchone()[0]
        cur.execute("SELECT version()")
        ergebnis["postgres"] = cur.fetchone()[0]
        cur.execute("DROP TABLE IF EXISTS abschnitt")
        cur.execute(f"CREATE TABLE abschnitt (id bigint PRIMARY KEY, kommune int NOT NULL, vektor halfvec({DIM}))")
        beginn = time.perf_counter()
        with cur.copy("COPY abschnitt (id, kommune, vektor) FROM STDIN") as kopie:
            for i in range(len(vektoren)):
                kopie.write_row((i, int(kommune[i]), _text(vektoren[i])))
        ergebnis["laden_s"] = round(time.perf_counter() - beginn, 1)
        cur.execute("CREATE INDEX abschnitt_kommune ON abschnitt (kommune)")
        cur.execute("VACUUM ANALYZE abschnitt")
        cur.execute("SET maintenance_work_mem = '2GB'")
        cur.execute("SET max_parallel_maintenance_workers = 3")

        beginn = time.perf_counter()
        cur.execute(
            "CREATE INDEX abschnitt_hnsw ON abschnitt USING hnsw (vektor halfvec_cosine_ops) "
            "WITH (m = 16, ef_construction = 64)"
        )
        ergebnis["bau_halfvec_s"] = round(time.perf_counter() - beginn, 1)
        beginn = time.perf_counter()
        cur.execute(
            f"CREATE INDEX abschnitt_bq ON abschnitt USING hnsw ((binary_quantize(vektor)::bit({DIM})) bit_hamming_ops) "
            "WITH (m = 16, ef_construction = 64)"
        )
        ergebnis["bau_binaer_s"] = round(time.perf_counter() - beginn, 1)
        # Vorzeichen-Bits als gespeicherte Spalte im Heap (128 Byte, nicht in TOAST): exakte Hamming-Suche über die
        # Abschnitte einer Kommune ohne den vollen Vektor zu lesen
        beginn = time.perf_counter()
        cur.execute(
            f"ALTER TABLE abschnitt ADD COLUMN bits bit({DIM}) "
            f"GENERATED ALWAYS AS (binary_quantize(vektor)::bit({DIM})) STORED"
        )
        ergebnis["spalte_bits_s"] = round(time.perf_counter() - beginn, 1)
        cur.execute("CREATE INDEX IF NOT EXISTS abschnitt_kommune ON abschnitt (kommune)")
        beginn = time.perf_counter()
        cur.execute(
            "CREATE INDEX abschnitt_bits ON abschnitt USING hnsw (bits bit_hamming_ops) WITH (m = 16, ef_construction = 64)"
        )
        ergebnis["bau_bits_s"] = round(time.perf_counter() - beginn, 1)
        cur.execute("VACUUM ANALYZE abschnitt")
        cur.execute(
            "SELECT pg_relation_size('abschnitt'), pg_total_relation_size('abschnitt'), "
            "pg_relation_size('abschnitt_hnsw'), pg_relation_size('abschnitt_bq'), pg_relation_size('abschnitt_bits'), "
            "pg_indexes_size('abschnitt')"
        )
        tabelle, gesamt, hnsw, bq, bits, indizes = cur.fetchone()
        ergebnis["mb"] = {
            "tabelle_mit_toast": round((gesamt - indizes) / 2**20),
            "tabelle_heap": round(tabelle / 2**20),
            "index_halfvec": round(hnsw / 2**20),
            "index_binaer": round(bq / 2**20),
            "index_bits_spalte": round(bits / 2**20),
        }
        cur.execute("SET hnsw.iterative_scan = relaxed_order")

        def halfvec(ef: int, filter_: int | None) -> Callable[[np.ndarray], list[int]]:
            def suche(a: np.ndarray) -> list[int]:
                cur.execute(f"SET hnsw.ef_search = {ef}")
                wo = "" if filter_ is None else f"WHERE kommune = {filter_}"
                cur.execute(
                    f"SELECT id FROM (SELECT id, vektor <=> %s::halfvec AS d FROM abschnitt {wo} "
                    "ORDER BY vektor <=> %s::halfvec LIMIT 10) t ORDER BY d",
                    (_text(a), _text(a)),
                )
                return [r[0] for r in cur.fetchall()]

            return suche

        def binaer(kandidaten: int, filter_: int | None) -> Callable[[np.ndarray], list[int]]:
            def suche(a: np.ndarray) -> list[int]:
                cur.execute(f"SET hnsw.ef_search = {max(40, kandidaten)}")
                wo = "" if filter_ is None else f"WHERE kommune = {filter_}"
                cur.execute(
                    f"SELECT id FROM (SELECT id, vektor FROM abschnitt {wo} "
                    f"ORDER BY binary_quantize(vektor)::bit({DIM}) <~> binary_quantize(%s::halfvec) LIMIT {kandidaten}) t "
                    "ORDER BY vektor <=> %s::halfvec LIMIT 10",
                    (_text(a), _text(a)),
                )
                return [r[0] for r in cur.fetchall()]

            return suche

        def bits_hnsw(kandidaten: int, filter_: int | None, max_scan: int) -> Callable[[np.ndarray], list[int]]:
            def suche(a: np.ndarray) -> list[int]:
                cur.execute(f"SET hnsw.ef_search = {min(1000, max(40, kandidaten))}")
                cur.execute(f"SET hnsw.max_scan_tuples = {max_scan}")
                wo = "" if filter_ is None else f"WHERE kommune = {filter_}"
                cur.execute(
                    f"SELECT id FROM (SELECT id, vektor FROM abschnitt {wo} "
                    f"ORDER BY bits <~> binary_quantize(%s::halfvec)::bit({DIM}) LIMIT {kandidaten}) t "
                    "ORDER BY vektor <=> %s::halfvec LIMIT 10",
                    (_text(a), _text(a)),
                )
                return [r[0] for r in cur.fetchall()]

            return suche

        def bits_exakt(kandidaten: int, filter_: int | None) -> Callable[[np.ndarray], list[int]]:
            """Ohne HNSW: Hamming über alle Abschnitte der Kommune (Bitmap über den Kommunen-Index), dann nachsortieren."""

            def suche(a: np.ndarray) -> list[int]:
                cur.execute("SET enable_indexscan = off")
                wo = "" if filter_ is None else f"WHERE kommune = {filter_}"
                cur.execute(
                    f"SELECT id FROM (SELECT id, vektor FROM abschnitt {wo} "
                    f"ORDER BY bits <~> binary_quantize(%s::halfvec)::bit({DIM}) LIMIT {kandidaten}) t "
                    "ORDER BY vektor <=> %s::halfvec LIMIT 10",
                    (_text(a), _text(a)),
                )
                ids = [r[0] for r in cur.fetchall()]
                cur.execute("SET enable_indexscan = on")
                return ids

            return suche

        def ohne_index(filter_: int) -> Callable[[np.ndarray], list[int]]:
            def suche(a: np.ndarray) -> list[int]:
                cur.execute("SET enable_indexscan = off")
                cur.execute(
                    f"SELECT id FROM abschnitt WHERE kommune = {filter_} ORDER BY vektor <=> %s::halfvec LIMIT 10",
                    (_text(a),),
                )
                ids = [r[0] for r in cur.fetchall()]
                cur.execute("SET enable_indexscan = on")
                return ids

            return suche

        messungen: dict[str, Any] = {}
        for name, filter_ in (("alle", None), ("kommune_10pct", 0), ("kommune_1pct", 1)):
            w = wahr[name]
            messungen[f"halfvec_ef40_{name}"] = auswerten(halfvec(40, filter_), anfragen, w)
            messungen[f"halfvec_ef100_{name}"] = auswerten(halfvec(100, filter_), anfragen, w)
            messungen[f"binaer_100_{name}"] = auswerten(binaer(100, filter_), anfragen, w)
            messungen[f"binaer_200_{name}"] = auswerten(binaer(200, filter_), anfragen, w)
            messungen[f"bits_hnsw_400_{name}"] = auswerten(bits_hnsw(400, filter_, 20_000), anfragen, w)
            messungen[f"bits_hnsw_400_scan200k_{name}"] = auswerten(bits_hnsw(400, filter_, 200_000), anfragen, w)
            messungen[f"bits_exakt_400_{name}"] = auswerten(bits_exakt(400, filter_), anfragen, w)
        messungen["exakt_ohne_index_kommune_1pct"] = auswerten(ohne_index(1), anfragen, wahr["kommune_1pct"])
        ergebnis["suche"] = messungen
    return ergebnis


# --- Elasticsearch ---------------------------------------------------------------------------------


def elasticsearch(url: str, vektoren: np.ndarray, kommune: np.ndarray, anfragen: np.ndarray, wahr: dict) -> dict:
    from elasticsearch import Elasticsearch, helpers

    es = Elasticsearch(url, request_timeout=600)
    ergebnis: dict[str, Any] = {"version": es.info()["version"]["number"]}
    for art in ("int8_hnsw", "bbq_hnsw"):
        index = f"messung-{art.replace('_', '-')}"
        es.options(ignore_status=404).indices.delete(index=index)
        es.indices.create(
            index=index,
            settings={"number_of_shards": 1, "number_of_replicas": 0, "refresh_interval": "-1"},
            mappings={
                "_source": {"excludes": ["vektor"]},
                "properties": {
                    "kommune": {"type": "integer"},
                    "vektor": {
                        "type": "dense_vector",
                        "dims": DIM,
                        "similarity": "cosine",
                        "index_options": {"type": art, "m": 16, "ef_construction": 100},
                    },
                },
            },
        )

        def aktionen() -> Iterator[dict[str, Any]]:
            for i in range(len(vektoren)):
                yield {
                    "_index": index,
                    "_id": str(i),
                    "kommune": int(kommune[i]),
                    "vektor": [round(x, 5) for x in vektoren[i].tolist()],
                }

        beginn = time.perf_counter()
        for ok, _ in helpers.parallel_bulk(es, aktionen(), thread_count=4, chunk_size=500, raise_on_error=True):
            assert ok
        es.indices.refresh(index=index)
        laden = time.perf_counter() - beginn
        beginn = time.perf_counter()
        es.indices.forcemerge(index=index, max_num_segments=1, wait_for_completion=True)
        zusammenfuehren = time.perf_counter() - beginn
        stats = es.indices.stats(index=index, metric="store")["indices"][index]["primaries"]["store"]
        segmente = es.cat.segments(index=index, format="json")
        eintrag: dict[str, Any] = {
            "laden_und_index_s": round(laden, 1),
            "zusammenfuehren_s": round(zusammenfuehren, 1),
            "mb_platte": round(int(stats["size_in_bytes"]) / 2**20),
            "segmente": len(segmente),
        }

        def suche_mit(kandidaten: int, filter_: int | None) -> Callable[[np.ndarray], list[int]]:
            def suche(a: np.ndarray) -> list[int]:
                knn: dict[str, Any] = {
                    "field": "vektor",
                    "query_vector": a.tolist(),
                    "k": 10,
                    "num_candidates": kandidaten,
                }
                if filter_ is not None:
                    knn["filter"] = {"term": {"kommune": filter_}}
                antwort = es.search(index=index, knn=knn, size=10, source=False)
                return [int(h["_id"]) for h in antwort["hits"]["hits"]]

            return suche

        messungen: dict[str, Any] = {}
        for name, filter_ in (("alle", None), ("kommune_10pct", 0), ("kommune_1pct", 1)):
            for kandidaten in (100, 200):
                messungen[f"kandidaten_{kandidaten}_{name}"] = auswerten(
                    suche_mit(kandidaten, filter_), anfragen, wahr[name]
                )
        eintrag["suche"] = messungen
        ergebnis[art] = eintrag
        es.indices.delete(index=index)
    return ergebnis


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--anzahl", type=int, default=200_000)
    parser.add_argument("--pg", default="")
    parser.add_argument("--es", default="")
    parser.add_argument("--ausgabe", type=Path, required=True)
    args = parser.parse_args()

    vektoren, kommune, anfragen = daten(args.anzahl)
    wahr = {
        "alle": exakt(vektoren, kommune, anfragen, None),
        "kommune_10pct": exakt(vektoren, kommune, anfragen, 0),
        "kommune_1pct": exakt(vektoren, kommune, anfragen, 1),
    }
    nachbar = np.sort(vektoren[:2000] @ vektoren[:2000].T, axis=1)[:, -2]
    ergebnis: dict[str, Any] = {
        "anzahl": args.anzahl,
        "dimensionen": DIM,
        "aehnlichkeit_naechster_nachbar_median": round(float(np.median(nachbar)), 3),
        "aehnlichkeit_zufaelliges_paar_median": round(float(np.median(vektoren[:2000] @ vektoren[2000:4000].T)), 3),
    }
    if args.pg:
        ergebnis["pgvector"] = pgvector(args.pg, vektoren, kommune, anfragen, wahr)
        print(json.dumps(ergebnis["pgvector"], ensure_ascii=False), flush=True)
    if args.es:
        ergebnis["elasticsearch"] = elasticsearch(args.es, vektoren, kommune, anfragen, wahr)
        print(json.dumps(ergebnis["elasticsearch"], ensure_ascii=False), flush=True)
    args.ausgabe.write_text(json.dumps(ergebnis, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
