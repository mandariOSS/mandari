# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Elasticsearch im Speicher für die Tests des Abonnements ``suchindex``, des Schattenbetriebs und des Umbaus.

Bildet nur, was der Code nutzt: Indizes anlegen, prüfen, löschen, klonen; Aliasse (atomar über ``update_aliases``,
auch ``remove_index``); Schreibsperre; Bulk mit externer Version (neuere Version gewinnt, sonst 409); Zählen,
``mget``, Suche nach ``body_id`` mit Scroll, Zufallsstichprobe und Aggregation; Abbildung samt ``_meta``, Einstellungen, Größe,
Platz und Heap.
"""

from __future__ import annotations

import copy
import fnmatch
import json
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Gespeichert:
    source: dict[str, Any]
    version: int


@dataclass
class Index:
    settings: dict[str, Any] = field(default_factory=dict)
    mappings: dict[str, Any] = field(default_factory=dict)
    docs: dict[str, Gespeichert] = field(default_factory=dict)
    aliases: set[str] = field(default_factory=set)
    schreibsperre: bool = False


class FakeError(Exception):
    """Fehler wie ``elasticsearch.ApiError``: mit ``status_code`` und ``error``."""

    def __init__(self, status_code: int, error: str) -> None:
        super().__init__(error)
        self.status_code = status_code
        self.error = error


def _ohne(quelle: dict[str, Any], weg: list[str] | None) -> dict[str, Any]:
    return {schluessel: wert for schluessel, wert in quelle.items() if schluessel not in (weg or [])}


class _Indices:
    def __init__(self, es: FakeElasticsearch) -> None:
        self.es = es

    def exists(self, *, index: str) -> bool:
        return all(self.es.aufloesen(name, streng=False) for name in index.split(","))

    def create(
        self,
        *,
        index: str,
        settings: dict[str, Any] | None = None,
        mappings: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        aliases: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if index in self.es.indizes or self.es.alias_ziele(index):
            raise FakeError(400, f"resource_already_exists_exception: {index}")
        body = body or {}
        neu = Index(
            settings=copy.deepcopy(settings or body.get("settings") or {}),
            mappings=copy.deepcopy(mappings or body.get("mappings") or {}),
        )
        for alias in {**(aliases or {}), **(body.get("aliases") or {})}:
            if alias in self.es.indizes:
                raise FakeError(400, f"invalid_alias_name_exception: {alias}")
            neu.aliases.add(alias)
        self.es.indizes[index] = neu
        return {"acknowledged": True}

    def delete(self, *, index: str, ignore: Any = None) -> dict[str, Any]:
        for name in index.split(","):
            if name not in self.es.indizes:
                if self.es.alias_ziele(name):
                    raise FakeError(400, f"illegal_argument_exception: {name} ist ein Alias")
                raise FakeError(404, f"index_not_found_exception: {name}")
            self.es.indizes.pop(name)
        return {"acknowledged": True}

    def get_mapping(
        self, *, index: str, ignore_unavailable: bool = False, allow_no_indices: bool = False
    ) -> dict[str, Any]:
        namen: list[str] = []
        for teil in index.split(","):
            gefunden = self.es.aufloesen(teil, streng=False)
            if not gefunden and not ignore_unavailable and "*" not in teil:
                raise FakeError(404, f"index_not_found_exception: {teil}")
            namen.extend(name for name in gefunden if name not in namen)
        return {name: {"mappings": copy.deepcopy(self.es.indizes[name].mappings)} for name in namen}

    def put_mapping(
        self,
        *,
        index: str,
        meta: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        properties: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        for name in self.es.aufloesen(index):
            mappings = self.es.indizes[name].mappings
            felder = (body or {}).get("properties") or properties or {}
            mappings.setdefault("properties", {}).update(copy.deepcopy(felder))
            neu_meta = meta if meta is not None else (body or {}).get("_meta")
            if neu_meta is not None:
                mappings["_meta"] = copy.deepcopy(neu_meta)
        return {"acknowledged": True}

    def put_settings(
        self, *, index: str, settings: dict[str, Any] | None = None, body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        werte = settings or body or {}
        for name in self.es.aufloesen(index):
            eintrag = self.es.indizes[name]
            innen = werte.get("index", werte)
            if "blocks" in innen:
                eintrag.schreibsperre = bool(innen["blocks"].get("write"))
            for schluessel, wert in innen.items():
                if schluessel != "blocks":
                    eintrag.settings[schluessel] = wert
        return {"acknowledged": True}

    def refresh(self, *, index: str) -> dict[str, Any]:
        self.es.aufloesen(index)
        return {"_shards": {"failed": 0}}

    def get_settings(self, *, index: str) -> dict[str, Any]:
        return {
            name: {"settings": {"index": copy.deepcopy(self.es.indizes[name].settings)}}
            for name in self.es.aufloesen(index)
        }

    def close(self, *, index: str) -> dict[str, Any]:
        self.es.geschlossen.extend(self.es.aufloesen(index))
        return {"acknowledged": True}

    def open(self, *, index: str) -> dict[str, Any]:
        self.es.aufloesen(index)
        return {"acknowledged": True}

    def clone(self, *, index: str, target: str, **_: Any) -> dict[str, Any]:
        quelle = self.es.indizes[index]
        if not quelle.schreibsperre:
            raise FakeError(400, "illegal_state_exception: index.blocks.write fehlt")
        if target in self.es.indizes:
            raise FakeError(400, f"resource_already_exists_exception: {target}")
        self.es.indizes[target] = Index(
            settings=copy.deepcopy(quelle.settings),
            mappings=copy.deepcopy(quelle.mappings),
            docs={kennung: Gespeichert(dict(doc.source), doc.version) for kennung, doc in quelle.docs.items()},
            schreibsperre=True,
        )
        return {"acknowledged": True}

    def update_aliases(self, *, actions: list[dict[str, Any]]) -> dict[str, Any]:
        """Atomar: Erst alles prüfen, dann ``remove_index`` vor den übrigen Aktionen (wie Elasticsearch)."""
        if self.es.fehler_aliase is not None:
            fehler, self.es.fehler_aliase = self.es.fehler_aliase, None
            raise fehler
        indizes = copy.deepcopy(self.es.indizes)
        for aktion in actions:
            art, werte = next(iter(aktion.items()))
            if art == "remove_index":
                if werte["index"] not in indizes:
                    raise FakeError(404, f"index_not_found_exception: {werte['index']}")
                indizes.pop(werte["index"])
        for aktion in actions:
            art, werte = next(iter(aktion.items()))
            if art == "add":
                if werte["index"] not in indizes or werte["alias"] in indizes:
                    raise FakeError(400, f"invalid_alias_name_exception: {werte['alias']}")
                indizes[werte["index"]].aliases.add(werte["alias"])
            elif art == "remove":
                if werte["alias"] not in indizes[werte["index"]].aliases:
                    raise FakeError(404, f"aliases_not_found_exception: {werte['alias']}")
                indizes[werte["index"]].aliases.discard(werte["alias"])
        self.es.indizes.clear()
        self.es.indizes.update(indizes)
        self.es.alias_aufrufe.append(actions)
        return {"acknowledged": True}

    def stats(self, *, index: str, metric: str) -> dict[str, Any]:
        namen = self.es.aufloesen(index)
        groesse = sum(len(json.dumps(doc.source)) for name in namen for doc in self.es.indizes[name].docs.values())
        anzahl = sum(len(self.es.indizes[name].docs) for name in namen)
        return {"_all": {"primaries": {"store": {"size_in_bytes": groesse}, "docs": {"count": anzahl}}}}


class _Nodes:
    def stats(self, *, metric: str) -> dict[str, Any]:
        return {
            "nodes": {
                "n1": {
                    "name": "es01",
                    "jvm": {"mem": {"heap_used_in_bytes": 512 * 1024 * 1024, "heap_max_in_bytes": 2**30}},
                    "fs": {"total": {"total_in_bytes": 100 * 2**30, "available_in_bytes": 60 * 2**30}},
                }
            }
        }


class _Cluster:
    def health(self, **_: Any) -> dict[str, Any]:
        return {"status": "green"}


class FakeElasticsearch:
    def __init__(self) -> None:
        self.indizes: dict[str, Index] = {}
        self.indices = _Indices(self)
        self.nodes = _Nodes()
        self.cluster = _Cluster()
        self.bulk_aufrufe = 0
        #: Kennung → Statuscode, den Bulk für dieses Dokument liefert (z. B. 400)
        self.ablehnen: dict[str, int] = {}
        #: Ausnahme, die der nächste Bulk-Aufruf wirft
        self.fehler: Exception | None = None
        #: Ausnahme, die der nächste Aufruf von ``update_aliases`` wirft
        self.fehler_aliase: Exception | None = None
        #: Aktionen jedes Aufrufs von ``update_aliases``
        self.alias_aufrufe: list[list[dict[str, Any]]] = []
        #: Indizes, die ``indices.close`` geschlossen hat (``setup_elasticsearch``)
        self.geschlossen: list[str] = []
        self._scrolls: dict[str, list[list[dict[str, Any]]]] = {}

    # --- Hilfen für Tests -------------------------------------------------------------------

    def anlegen(self, name: str, mappings: dict[str, Any] | None = None) -> Index:
        return self.indizes.setdefault(name, Index(mappings=mappings or {}))

    def ablegen(self, name: str, source: dict[str, Any], version: int = 1) -> None:
        ziel = self.alias_ziele(name)
        self.anlegen(ziel[0] if ziel else name).docs[str(source["id"])] = Gespeichert(source=source, version=version)

    def doc(self, name: str, kennung: Any) -> Gespeichert | None:
        namen = self.aufloesen(name, streng=False)
        index = self.indizes.get(namen[0]) if namen else None
        return index.docs.get(str(kennung)) if index else None

    def alias_ziele(self, alias: str) -> list[str]:
        return sorted(name for name, index in self.indizes.items() if alias in index.aliases)

    def aufloesen(self, ausdruck: str, *, streng: bool = True) -> list[str]:
        """Namen, Muster (``papers_v*``) oder Alias zu Indizes; ``streng``: ein fehlender Name ist ein Fehler."""
        namen: list[str] = []
        for teil in ausdruck.split(","):
            if "*" in teil:
                gefunden = sorted(name for name in self.indizes if fnmatch.fnmatch(name, teil))
            elif teil in self.indizes:
                gefunden = [teil]
            else:
                gefunden = self.alias_ziele(teil)
            if not gefunden and streng:
                raise FakeError(404, f"index_not_found_exception: {teil}")
            namen.extend(name for name in gefunden if name not in namen)
        return namen

    # --- API ------------------------------------------------------------------------------------

    def ping(self) -> bool:
        return True

    def info(self) -> dict[str, Any]:
        return {"version": {"number": "8.19.0"}}

    def bulk(self, *, operations: list[Any]) -> dict[str, Any]:
        self.bulk_aufrufe += 1
        if self.fehler is not None:
            fehler, self.fehler = self.fehler, None
            raise fehler
        items: list[dict[str, Any]] = []
        position = 0
        while position < len(operations):
            kopf = operations[position]
            position += 1
            aktion, meta = next(iter(kopf.items()))
            quelle = None
            if aktion == "index":
                quelle = operations[position]
                position += 1
                quelle = json.loads(quelle) if isinstance(quelle, str) else quelle
            items.append({aktion: self._eine(aktion, meta, quelle)})
        return {"errors": any(next(iter(i.values()))["status"] >= 300 for i in items), "items": items}

    def _eine(self, aktion: str, meta: dict[str, Any], quelle: dict[str, Any] | None) -> dict[str, Any]:
        kennung = meta["_id"]
        ziele = self.alias_ziele(meta["_index"])
        name = ziele[0] if ziele else meta["_index"]
        antwort: dict[str, Any] = {"_index": name, "_id": kennung}
        if kennung in self.ablehnen:
            antwort.update(status=self.ablehnen[kennung], error={"type": "mapper_parsing_exception", "reason": "x"})
            return antwort
        art = meta.get("version_type")
        assert art in ("external", "external_gte")
        version = int(meta["version"])
        index = self.indizes.setdefault(name, Index())  # wie Elasticsearch: legt fehlende Indizes selbst an
        if index.schreibsperre:
            antwort.update(status=403, error={"type": "cluster_block_exception", "reason": "index write (api)"})
            return antwort
        vorhanden = index.docs.get(kennung)
        # external: nur eine höhere Version schreibt; external_gte: auch dieselbe
        if vorhanden is not None and (
            vorhanden.version > version or (art == "external" and vorhanden.version == version)
        ):
            antwort.update(status=409, error={"type": "version_conflict_engine_exception"})
            return antwort
        if aktion == "delete":
            if vorhanden is None:
                antwort.update(status=404, result="not_found")
            else:
                del index.docs[kennung]
                antwort.update(status=200, result="deleted")
            return antwort
        assert quelle is not None
        index.docs[kennung] = Gespeichert(source=quelle, version=version)
        antwort.update(status=201 if vorhanden is None else 200)
        return antwort

    def count(
        self, *, index: str, allow_no_indices: bool = False, query: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        namen = self.aufloesen(index, streng=False)
        if not namen and not allow_no_indices and "*" not in index:
            raise KeyError(index)
        kommunen = None if query is None else set(query["terms"]["body_id"])
        return {
            "count": sum(
                1
                for name in namen
                for doc in self.indizes[name].docs.values()
                if kommunen is None or doc.source.get("body_id") in kommunen
            )
        }

    def mget(
        self, *, index: str, ids: list[str], source: bool = True, source_excludes: list[str] | None = None
    ) -> dict[str, Any]:
        docs = []
        for kennung in ids:
            gespeichert = self.doc(index, kennung)
            eintrag: dict[str, Any] = {"_id": kennung, "found": gespeichert is not None}
            if gespeichert is not None:
                eintrag["_version"] = gespeichert.version
                if source:
                    eintrag["_source"] = _ohne(gespeichert.source, source_excludes)
            docs.append(eintrag)
        return {"docs": docs}

    def search(self, *, index: str, size: int, **kwargs: Any) -> dict[str, Any]:
        namen = self.aufloesen(index)
        docs = [doc for name in namen for doc in self.indizes[name].docs.values()]
        if "aggs" in kwargs:
            anzahl: dict[str, int] = {}
            for doc in docs:
                anzahl[str(doc.source.get("body_id"))] = anzahl.get(str(doc.source.get("body_id")), 0) + 1
            buckets = [{"key": key, "doc_count": n} for key, n in sorted(anzahl.items())]
            return {"hits": {"hits": []}, "aggregations": {"kommunen": {"buckets": buckets}}}
        abfrage = kwargs.get("query") or {}
        if "function_score" in abfrage:
            # Zufallsstichprobe: hier die ersten ``size`` nach Kennung (fest, für die Tests reicht das)
            auswahl = sorted(docs, key=lambda doc: str(doc.source.get("id")))[:size]
            return {
                "hits": {
                    "hits": [
                        {
                            "_id": str(doc.source["id"]),
                            "_version": doc.version,
                            "_source": _ohne(doc.source, kwargs.get("source_excludes")),
                        }
                        for doc in auswahl
                    ]
                }
            }
        kommune = abfrage["term"]["body_id"]
        treffer = [{"_id": str(doc.source["id"])} for doc in docs if doc.source.get("body_id") == kommune]
        seiten = [treffer[start : start + size] for start in range(0, len(treffer), size)] or [[]]
        scroll_id = f"s{len(self._scrolls)}"
        self._scrolls[scroll_id] = seiten[1:]
        return {"_scroll_id": scroll_id, "hits": {"hits": seiten[0]}}

    def scroll(self, *, scroll_id: str, scroll: str) -> dict[str, Any]:
        seiten = self._scrolls[scroll_id]
        return {"_scroll_id": scroll_id, "hits": {"hits": seiten.pop(0) if seiten else []}}

    def clear_scroll(self, *, scroll_id: str) -> dict[str, Any]:
        self._scrolls.pop(scroll_id, None)
        return {"succeeded": True}
