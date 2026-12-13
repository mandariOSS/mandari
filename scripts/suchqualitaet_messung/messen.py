# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Suchqualität auf einem öffentlichen Datensatz messen, vorher gegen nachher (Issue #940).

Dieselbe Messung wie ``manage.py suchqualitaet messen`` (``insight_search.bewertung``: Z1, Z2, Z4, Z8, Z13 und die
Trefferzahl je Anfrage), aber gegen ein leeres Elasticsearch mit dem Datensatz aus ``daten.py`` statt gegen den
Betrieb. Der Code der Suche kommt aus dem Arbeitsverzeichnis: Aufgerufen aus ``<checkout>/mandari`` misst das Skript
den Stand dieses Checkouts. So laufen ``dev`` und ein Zweig nacheinander gegen denselben Index.

    cd mandari
    python ../scripts/suchqualitaet_messung/messen.py indexieren --datensatz datensatz.json [--komposita k.json]
    python ../scripts/suchqualitaet_messung/messen.py messen --datensatz datensatz.json --ausgabe nachher.json \\
        [--anfragen anfragen.json] [--abbildung 3] [--komposita k.json] [--setze search_ranking.PRAEFIX_BOOST=0.4]
    python ../scripts/suchqualitaet_messung/messen.py vergleich vorher.json nachher.json

Ohne Datenbank: Die Prüfung der Treffer gegen den Bestand (``search_service.marked_in_bestand``) entfällt, die
gruppierte Liste (Z5–Z7) auch, weil sie Angaben aus der Datenbank braucht.

**Abbildungen** (Suche Stufe 2): Kennt der Checkout Versionen der Abbildung (``indices.ABBILDUNGEN``), schreibt
``indexieren`` den Datensatz in ``<index>_v2`` und ``<index>_v3``; ``messen --abbildung N`` legt die Namen vorher per
Alias auf ``<index>_vN``. So misst derselbe Code beide Abbildungen und der alte Code die alte.

**Komposita** (``--komposita``): ``indexieren`` sucht im Datensatz Vorgänge, deren Titel ein Kompositum der Liste
enthält, und schreibt je eigenständigem Teil eine Anfrage („Satzung“ zu „Haushaltssatzung“) mit diesen Vorgängen in
die Datei. ``messen`` zählt, wie viele davon die Anfrage findet (``komposita_gefunden_prozent``).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

#: Kennzahlen für den Vergleich: Name, besser ist größer?
KENNZAHLEN = (
    ("komposita_gefunden_prozent", True),
    ("z1_aktualitaet_top10_prozent", True),
    ("z2_platz_neuester_median", False),
    ("z2_neuester_nicht_gefunden", False),
    ("z4_rauschen_top20_prozent", False),
    ("z8_leere_seiten", False),
    ("z13_p95_ms", False),
)


def _django(es_url: str) -> None:
    sys.path.insert(0, str(Path.cwd()))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "mandari.settings_test")
    os.environ["ELASTICSEARCH_URL"] = es_url
    import django

    django.setup()


INDIZES = ("papers", "files", "meetings", "organizations")
#: Höchstens so viele Anfragen der Komposita-Kennzahl (die mit den meisten Vorgängen)
KOMPOSITA_ANFRAGEN = 80


def indexieren(args: argparse.Namespace) -> None:
    """Indizes mit der Abbildung des Checkouts neu anlegen (je Version, mit Alias) und den Datensatz schreiben."""
    sys.path.insert(0, str(Path.cwd()))
    from elasticsearch import Elasticsearch, helpers
    from insight_search import indices

    client = Elasticsearch(args.es)
    datensatz = json.loads(Path(args.datensatz).read_text(encoding="utf-8"))
    versionen: tuple[int | None, ...] = tuple(getattr(indices, "ABBILDUNGEN", ())) or (None,)
    for version in versionen:
        configs = indices.index_configs(indices.synonyms(), *([version] if version else []))
        for index, config in configs.items():
            name = f"{index}_v{version}" if version else index
            client.indices.delete(index=name, ignore_unavailable=True)
            client.indices.create(index=name, settings=config["settings"], mappings=config["mappings"])
        aktionen = (
            {"_index": f"{index}_v{version}" if version else index, "_id": dok["id"], "_source": dok}
            for teil in datensatz["kommunen"].values()
            for index in INDIZES
            for dok in teil.get(index, [])
        )
        erfolg, fehler = helpers.bulk(client, aktionen, chunk_size=200, raise_on_error=False)
        client.indices.refresh(index=",".join(f"{i}_v{version}" if version else i for i in INDIZES))
        print(f"Abbildung {version or '-'}: {erfolg} Dokumente geschrieben, {len(fehler)} Fehler", file=sys.stderr)
        if fehler:
            # Sonst mäßen die Abbildungen verschiedene Bestände, und fehlende Dokumente erschienen als Unterschied der
            # Suchqualität: abbrechen, bevor Aliasse gesetzt und Messungen gestartet werden
            for eintrag in fehler[:5]:
                info = next(iter(eintrag.values()), {})
                art = info.get("error", {}).get("type") if isinstance(info.get("error"), dict) else info.get("error")
                print(f"  abgelehnt: {info.get('_index')}/{info.get('_id')} ({art})", file=sys.stderr)
            raise SystemExit(
                f"Abbildung {version or '-'}: {len(fehler)} Dokumente nicht geschrieben; Messung abgebrochen"
            )
    if versionen != (None,):
        _alias(client, max(v for v in versionen if v))
    if args.komposita:
        anfragen = _komposita_anfragen(datensatz)
        Path(args.komposita).write_text(json.dumps(anfragen, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{len(anfragen)} Komposita-Anfragen", file=sys.stderr)


def _alias(client: Any, version: int) -> None:
    """Die Namen (``papers`` …) per Alias auf ``<index>_v<version>`` legen, in einem Aufruf."""
    aktionen: list[dict[str, Any]] = []
    for index in INDIZES:
        if client.indices.exists_alias(name=index):
            for name in client.indices.get_alias(name=index):
                aktionen.append({"remove": {"index": name, "alias": index}})
        aktionen.append({"add": {"index": f"{index}_v{version}", "alias": index}})
    client.indices.update_aliases(actions=aktionen)


def _komposita_anfragen(datensatz: dict[str, Any]) -> list[dict[str, Any]]:
    """Je Kommune und eigenständigem Teil eines Kompositums die Vorgänge, deren Titel das Kompositum enthält, aber
    den Teil nicht als eigenes Wort."""
    import re

    from insight_search.komposita import KOMPOSITA, falte, flexionsformen, index_teile

    anfragen: dict[tuple[str, str], set[str]] = {}
    for kurz, teil in datensatz["kommunen"].items():
        for dok in teil.get("papers", []):
            woerter = {falte(w) for w in re.split(r"[^\wäöüß]+", str(dok.get("name") or "").lower()) if w}
            for k in KOMPOSITA:
                formen = {falte(f) for f in flexionsformen(k)}
                if not woerter & formen:
                    continue
                for bestandteil in index_teile(k):
                    if falte(bestandteil) not in woerter:
                        anfragen.setdefault((kurz, bestandteil), set()).add(str(dok["id"]))
    auswahl = sorted(anfragen.items(), key=lambda e: (-len(e[1]), e[0]))[:KOMPOSITA_ANFRAGEN]
    return [{"kommune": kurz, "text": text, "ids": sorted(ids)} for (kurz, text), ids in auswahl]


class _OhneGruppen:
    """Suchdienst ohne gruppierte Liste (``search_grouped`` lädt Angaben aus der Datenbank)."""

    def __init__(self, dienst: Any) -> None:
        self.client = dienst.client
        self.search_all = dienst.search_all
        self.rank_hits = dienst.rank_hits


def _setze(zuweisungen: list[str]) -> None:
    """``modul.NAME=wert`` (Modul unter ``insight_core.services``) für Varianten einer Messung."""
    import importlib

    for zuweisung in zuweisungen:
        ziel, wert = zuweisung.split("=", 1)
        modul_name, name = ziel.rsplit(".", 1)
        modul = importlib.import_module(f"insight_core.services.{modul_name}")
        alt = getattr(modul, name)
        neu: Any = wert.lower() in ("1", "true", "an", "ja") if isinstance(alt, bool) else type(alt)(wert)
        setattr(modul, name, neu)


def messen(args: argparse.Namespace) -> None:
    _django(args.es)
    from insight_core.services import search_service
    from insight_search import bewertung

    _setze(args.setze or [])
    search_service.marked_in_bestand = lambda *_a, **_k: set()  # type: ignore[assignment]
    datensatz = json.loads(Path(args.datensatz).read_text(encoding="utf-8"))
    kommunen = {kurz: teil["body_id"] for kurz, teil in datensatz["kommunen"].items()}
    datei = Path(args.anfragen) if args.anfragen else bewertung.ANFRAGEN_DATEI
    anfragen = bewertung.lade_anfragen(datei)
    roh = search_service.get_search_service()
    if args.abbildung:
        _alias(roh.client, args.abbildung)
    dienst = _OhneGruppen(roh)
    bericht = bewertung.messen(dienst, anfragen, kommunen, "v2")
    daten = bericht.als_dict()
    daten["setze"] = args.setze or []
    daten["abbildung"] = args.abbildung
    if args.komposita:
        gefunden, gesamt = _komposita_messen(dienst, Path(args.komposita), kommunen)
        daten["kennzahlen"]["komposita_gefunden_prozent"] = round(100 * gefunden / gesamt, 1) if gesamt else None
        print(f"Komposita: {gefunden} von {gesamt} Vorgängen gefunden", file=sys.stderr)
    Path(args.ausgabe).write_text(json.dumps(daten, ensure_ascii=False, indent=1), encoding="utf-8")
    print(bewertung.als_text([bericht]))


def _komposita_messen(dienst: Any, datei: Path, kommunen: dict[str, str]) -> tuple[int, int]:
    """Wie viele der Vorgänge mit Kompositum im Titel findet die Anfrage mit seinem Teil (ganze Liste, Vorgänge)?"""
    gefunden = gesamt = 0
    for anfrage in json.loads(datei.read_text(encoding="utf-8")):
        ranked = dienst.rank_hits(
            anfrage["text"], body_id=kommunen[anfrage["kommune"]], index_names=["papers"], ranking="v2"
        )
        treffer = {str(eintrag[3]) for eintrag in ranked.entries}
        gesamt += len(anfrage["ids"])
        gefunden += sum(1 for kennung in anfrage["ids"] if kennung in treffer)
    return gefunden, gesamt


def _wert(wert: Any) -> str:
    return "–" if wert is None else str(wert)


def vergleich(args: argparse.Namespace) -> None:
    """Kennzahlen und Anfragen mit geänderter Trefferzahl oder geändertem Rauschen als Markdown."""
    berichte = [json.loads(Path(p).read_text(encoding="utf-8")) for p in args.berichte]
    namen = [Path(p).stem for p in args.berichte]
    zeilen = ["| Kennzahl | " + " | ".join(namen) + " |", "|---|" + "---:|" * len(namen)]
    for name, _groesser in KENNZAHLEN:
        zeilen.append(f"| {name} | " + " | ".join(_wert(b["kennzahlen"].get(name)) for b in berichte) + " |")
    zeilen += ["", "| Kommune | Anfrage | " + " | ".join(f"{n}: Treffer, Z4" for n in namen) + " |"]
    zeilen.append("|---|---|" + "---:|" * len(namen))
    je_anfrage = [{(m["kommune"], m["text"]): m for m in b["messwerte"]} for b in berichte]
    for schluessel, erster in je_anfrage[0].items():
        werte = [j.get(schluessel) for j in je_anfrage]
        zellen = [f"{m['treffer']}, {m['top20_rauschen']}/{m['top20']}" if m else "–" for m in werte]
        if args.alle or len(set(zellen)) > 1:
            zeilen.append(f"| {erster['kommune']} | {erster['text']} | " + " | ".join(zellen) + " |")
    print("\n".join(zeilen))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    unter = parser.add_subparsers(dest="aktion", required=True)
    ix = unter.add_parser("indexieren")
    ix.add_argument("--datensatz", required=True)
    ix.add_argument("--es", default="http://localhost:9200")
    ix.add_argument("--komposita", default="", help="Datei für die Anfragen der Komposita-Kennzahl")
    me = unter.add_parser("messen")
    me.add_argument("--datensatz", required=True)
    me.add_argument("--anfragen", default="")
    me.add_argument("--ausgabe", required=True)
    me.add_argument("--es", default="http://localhost:9200")
    me.add_argument("--setze", action="append", help="modul.NAME=wert (unter insight_core.services), mehrfach")
    me.add_argument("--abbildung", type=int, default=0, help="Namen vorher auf <index>_vN legen (Alias)")
    me.add_argument("--komposita", default="", help="Anfragen der Komposita-Kennzahl (aus indexieren)")
    ve = unter.add_parser("vergleich")
    ve.add_argument("berichte", nargs="+")
    ve.add_argument("--alle", action="store_true", help="Alle Anfragen, nicht nur geänderte")
    args = parser.parse_args()
    {"indexieren": indexieren, "messen": messen, "vergleich": vergleich}[args.aktion](args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
