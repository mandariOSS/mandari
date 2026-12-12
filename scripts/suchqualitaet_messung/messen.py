# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Suchqualität auf einem öffentlichen Datensatz messen, vorher gegen nachher (Issue #940).

Dieselbe Messung wie ``manage.py suchqualitaet messen`` (``insight_search.bewertung``: Z1, Z2, Z4, Z8, Z13 und die
Trefferzahl je Anfrage), aber gegen ein leeres Elasticsearch mit dem Datensatz aus ``daten.py`` statt gegen den
Betrieb. Der Code der Suche kommt aus dem Arbeitsverzeichnis: Aufgerufen aus ``<checkout>/mandari`` misst das Skript
den Stand dieses Checkouts. So laufen ``dev`` und ein Zweig nacheinander gegen denselben Index.

    cd mandari
    python ../scripts/suchqualitaet_messung/messen.py indexieren --datensatz datensatz.json
    python ../scripts/suchqualitaet_messung/messen.py messen --datensatz datensatz.json --ausgabe nachher.json \\
        [--anfragen anfragen.json] [--setze search_ranking.PRAEFIX_BOOST=0.4]
    python ../scripts/suchqualitaet_messung/messen.py vergleich vorher.json nachher.json

Ohne Datenbank: Die Prüfung der Treffer gegen den Bestand (``search_service.marked_in_bestand``) entfällt, die
gruppierte Liste (Z5–Z7) auch, weil sie Angaben aus der Datenbank braucht.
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


def indexieren(args: argparse.Namespace) -> None:
    """Indizes mit der Abbildung des Checkouts neu anlegen und den Datensatz schreiben."""
    sys.path.insert(0, str(Path.cwd()))
    from elasticsearch import Elasticsearch, helpers
    from insight_search.indices import index_configs, synonyms

    client = Elasticsearch(args.es)
    datensatz = json.loads(Path(args.datensatz).read_text(encoding="utf-8"))
    for index, config in index_configs(synonyms()).items():
        client.indices.delete(index=index, ignore_unavailable=True)
        client.indices.create(index=index, settings=config["settings"], mappings=config["mappings"])
    aktionen = (
        {"_index": index, "_id": dok["id"], "_source": dok}
        for teil in datensatz["kommunen"].values()
        for index in ("papers", "files", "meetings", "organizations")
        for dok in teil.get(index, [])
    )
    erfolg, fehler = helpers.bulk(client, aktionen, chunk_size=200, raise_on_error=False)
    client.indices.refresh(index="papers,files,meetings,organizations")
    print(f"{erfolg} Dokumente geschrieben, {len(fehler)} Fehler", file=sys.stderr)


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
    dienst = _OhneGruppen(search_service.get_search_service())
    bericht = bewertung.messen(dienst, anfragen, kommunen, "v2")
    daten = bericht.als_dict()
    daten["setze"] = args.setze or []
    Path(args.ausgabe).write_text(json.dumps(daten, ensure_ascii=False, indent=1), encoding="utf-8")
    print(bewertung.als_text([bericht]))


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
    me = unter.add_parser("messen")
    me.add_argument("--datensatz", required=True)
    me.add_argument("--anfragen", default="")
    me.add_argument("--ausgabe", required=True)
    me.add_argument("--es", default="http://localhost:9200")
    me.add_argument("--setze", action="append", help="modul.NAME=wert (unter insight_core.services), mehrfach")
    ve = unter.add_parser("vergleich")
    ve.add_argument("berichte", nargs="+")
    ve.add_argument("--alle", action="store_true", help="Alle Anfragen, nicht nur geänderte")
    args = parser.parse_args()
    {"indexieren": indexieren, "messen": messen, "vergleich": vergleich}[args.aktion](args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
