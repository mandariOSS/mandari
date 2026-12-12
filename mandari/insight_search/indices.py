# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abbildung (Einstellungen und Felder) der Suchindizes, ihre Versionen und Namen.

Eine Quelle für ``manage.py setup_elasticsearch`` (Live-Index), den Schattenindex des Abonnements ``suchindex``
(``insight_search.abonnement``) und den Neuaufbau einer neuen Abbildung (``insight_search.umbau``,
``manage.py suchindex_umbau``).

**Versionen der Abbildung** (Issue #940):

- **2** ist die bewährte Abbildung. Bis zur Umstellung liegt sie in Indizes, die direkt ``papers``, ``files`` usw.
  heißen, ohne Alias.
- **3** (Suche Stufe 2) kommt dazu: Zeit, Stand des Vorgangs, Gremium (Kennung und Name als keyword), Ort bzw.
  Stadtteil als keyword für Facetten, Felder für Inhalte aus mandari Session (Quelle, Öffentlichkeit, Wahlperiode,
  Mandant, Dokumentart) und die Zerlegung der Komposita aus der eigenen Liste im Analyzer
  (``insight_search.komposita.zerlegungsregeln``). Ihre Indizes heißen ``<index>_v3``; gelesen und geschrieben wird
  über den Alias mit dem bisherigen Namen. Die Version steht in ``_meta.abbildung`` des Index.

Ein Index ohne ``_meta.abbildung`` hat die Abbildung 2. Welche Abbildung hinter einem Namen liegt, sagt ``belegung``;
danach richten sich die Dokumente, die das Abonnement schreibt (``search_projection.iter_documents``): Felder der
Abbildung 3 kommen nur in Indizes, die sie kennen, sonst legte Elasticsearch sie im alten Index selbst an.

**Nichtöffentliche Inhalte** gehören nie in diese Indizes. Das Feld ``oeffentlich`` ist für Inhalte aus Session
vorgesehen; das Abonnement schreibt ein Dokument mit ``oeffentlich: false`` nicht, sondern löscht es
(``abonnement._operationen``). Nichtöffentliches braucht einen getrennten, mandantenbezogenen Index mit eigenem
Schlüsselkonzept (Issue #1695).

Schattenindizes heißen ``schatten-<index>`` (``schatten-papers`` …) und haben die Abbildung 2. Kein Präfixmuster der
Live-Indizes (``papers*``) trifft sie, und die Suche fragt nur feste Namen ab.
"""

from __future__ import annotations

import copy
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

logger = logging.getLogger(__name__)

#: Die Suchindizes in fester Reihenfolge
INDEXES: Final = ("papers", "meetings", "persons", "organizations", "files")
#: Präfix der Schattenindizes
SHADOW_PREFIX: Final = "schatten-"

#: Versionen der Abbildung: 2 bewährt (ohne Alias), 3 Suche Stufe 2 (Issue #940)
ABBILDUNG_ALT: Final = 2
ABBILDUNG_NEU: Final = 3
ABBILDUNGEN: Final = (ABBILDUNG_ALT, ABBILDUNG_NEU)
_VERSIONIERT: Final = re.compile(r"^(?P<index>[a-z]+)_v(?P<version>\d+)$")

#: Felder, die erst die Abbildung 3 kennt, je Index
_NEU_GEMEINSAM: Final = frozenset({"quelle", "oeffentlich", "dokumentart", "mandant_id", "wahlperiode"})
NEUE_FELDER: Final[Mapping[str, frozenset[str]]] = {
    "papers": _NEU_GEMEINSAM | {"zeit", "stand", "gremium_ids", "orte"},
    "meetings": _NEU_GEMEINSAM | {"zeit", "gremium_ids", "orte"},
    "persons": _NEU_GEMEINSAM,
    "organizations": _NEU_GEMEINSAM | {"orte"},
    "files": _NEU_GEMEINSAM | {"zeit", "stand", "gremium_ids", "orte"},
}

#: Werte des Felds ``stand`` (Abbildung 3): Schlüssel des Ergebnis-Vokabulars (``insight_core.services.ergebnis``)
#: der letzten öffentlichen Beratung mit Ergebnis, ``sonstiges`` für ein Ergebnis außerhalb des Vokabulars, ``offen``
#: ohne Ergebnis
STAND_OFFEN: Final = "offen"
STAND_SONSTIGES: Final = "sonstiges"


def shadow_name(index: str) -> str:
    """Name des Schattenindex zu einem Live-Index (``papers`` → ``schatten-papers``)."""
    if index not in INDEXES:
        raise ValueError(f"Unbekannter Suchindex: {index}")
    return f"{SHADOW_PREFIX}{index}"


def physical_name(index: str, version: int) -> str:
    """Name des Index einer Abbildung (``papers``, 3 → ``papers_v3``)."""
    if index not in INDEXES:
        raise ValueError(f"Unbekannter Suchindex: {index}")
    if version not in ABBILDUNGEN:
        raise ValueError(f"Unbekannte Abbildung: {version}")
    return f"{index}_v{version}"


def parse_physical(name: str) -> tuple[str, int | None] | None:
    """(Index, Version) zu einem Namen: ``papers_v3`` → (``papers``, 3), ``papers`` → (``papers``, None)."""
    if name in INDEXES:
        return name, None
    treffer = _VERSIONIERT.match(name)
    if treffer is None or treffer.group("index") not in INDEXES:
        return None
    return treffer.group("index"), int(treffer.group("version"))


# --- Abbildung ------------------------------------------------------------------------------------------------------


def analysis_settings(synonym_list: list[str], version: int = ABBILDUNG_ALT) -> dict[str, Any]:
    """Analyse für deutsche Suche: Stammformen, Stoppwörter, Synonyme nur beim Suchen; ab 3 Komposita beim Indexieren
    (``german_index``)."""
    analysis: dict[str, Any] = {
        "analyzer": {
            "german_custom": {
                "type": "custom",
                "tokenizer": "standard",
                "filter": [
                    "lowercase",
                    "german_normalization",
                    "german_stop",
                    "german_stemmer",
                ],
            },
            "german_search": {
                "type": "custom",
                "tokenizer": "standard",
                "filter": [
                    "lowercase",
                    "german_normalization",
                    "german_stop",
                    "german_stemmer",
                ],
            },
        },
        "filter": {
            "german_stop": {
                "type": "stop",
                "stopwords": "_german_",
            },
            "german_stemmer": {
                "type": "stemmer",
                "language": "light_german",
            },
        },
    }

    if synonym_list:
        analysis["filter"]["german_synonyms"] = {
            "type": "synonym",
            "synonyms": synonym_list,
            "lenient": True,
        }
        # Synonyme in den Search-Analyzer einbauen (nicht im Index-Analyzer!)
        analysis["analyzer"]["german_search"]["filter"].insert(1, "german_synonyms")

    if version >= ABBILDUNG_NEU:
        from insight_search.komposita import zerlegungsregeln

        # Nur beim Indexieren, vor der Normalisierung (die Regeln stehen mit Umlauten): Teile der Komposita aus der
        # eigenen Liste an derselben Stelle. Eigener Analyzer ``german_index``: ``german_custom`` bleibt ohne Zerlegung,
        # denn die Suche gibt ihn ausdrücklich an (``search_ranking``) und suchte sonst bei „Straßenbeleuchtung“ auch
        # nach „Straße“ oder „Beleuchtung“
        analysis["filter"]["komposita_zerlegung"] = {
            "type": "synonym",
            "synonyms": list(zerlegungsregeln()),
            "lenient": True,
        }
        filter_ = list(analysis["analyzer"]["german_custom"]["filter"])
        filter_.insert(1, "komposita_zerlegung")
        analysis["analyzer"][INDEX_ANALYZER] = {**analysis["analyzer"]["german_custom"], "filter": filter_}

    return analysis


#: Analyzer der Abbildung 3 beim Indexieren: ``german_custom`` mit Zerlegung der Komposita
INDEX_ANALYZER: Final = "german_index"


def _mit_zerlegung(felder: dict[str, Any]) -> None:
    """Textfelder mit ``german_custom`` (auch Unterfelder) zerlegen beim Indexieren; gesucht wird wie bisher."""
    for feld in felder.values():
        if feld.get("analyzer") == "german_custom":
            feld["analyzer"] = INDEX_ANALYZER
            feld.setdefault("search_analyzer", "german_custom")
        if isinstance(feld.get("fields"), dict):
            _mit_zerlegung(feld["fields"])


def _text_de() -> dict[str, Any]:
    return {"type": "text", "analyzer": "german_custom", "search_analyzer": "german_search"}


_KEYWORD: Final = {"type": "keyword"}
_DATUM: Final = {"type": "date", "ignore_malformed": True}


def _neue_felder(index: str) -> dict[str, Any]:
    """Felder der Abbildung 3 je Index (``NEUE_FELDER``) und die Gremiennamen als keyword (Facette)."""
    felder: dict[str, Any] = {
        # ris (Ratsinformationssystem) oder später session (mandari Session)
        "quelle": dict(_KEYWORD),
        # Immer wahr: Nichtöffentliches schreibt das Abonnement nie in diese Indizes (siehe oben)
        "oeffentlich": {"type": "boolean"},
        # vorlage, sitzung, anlage, person, gremium; aus Session später auch tagesordnungspunkt, niederschrift
        "dokumentart": dict(_KEYWORD),
        # Mandant in mandari Session (Inhalte einer Organisation); leer für das RIS
        "mandant_id": dict(_KEYWORD),
        "wahlperiode": dict(_KEYWORD),
    }
    if "zeit" in NEUE_FELDER[index]:
        # Ein Datumsfeld für alle Indizes (Vorgang: Datum, Sitzung: Beginn, Datei: Sitzung bzw. Vorgang)
        felder["zeit"] = dict(_DATUM)
    for name in ("stand", "gremium_ids", "orte"):
        if name in NEUE_FELDER[index]:
            felder[name] = dict(_KEYWORD)
    return felder


def _mit_gremium_keyword(feld: dict[str, Any]) -> dict[str, Any]:
    return {**feld, "fields": {"keyword": {"type": "keyword", "ignore_above": 512}}}


def index_configs(synonym_list: list[str], version: int = ABBILDUNG_ALT) -> dict[str, dict[str, Any]]:
    """Einstellungen und Felder je Suchindex in der Abbildung ``version``."""
    if version not in ABBILDUNGEN:
        raise ValueError(f"Unbekannte Abbildung: {version}")
    analysis = analysis_settings(synonym_list, version)

    common_settings = {
        "number_of_shards": 1,
        "number_of_replicas": 0,
        "analysis": analysis,
    }

    configs: dict[str, dict[str, Any]] = {
        "papers": {
            "settings": common_settings,
            "mappings": {
                "properties": {
                    "id": {"type": "keyword"},
                    "type": {"type": "keyword"},
                    "body_id": {"type": "keyword"},
                    "name": {"type": "text", "analyzer": "german_custom", "search_analyzer": "german_search"},
                    "reference": {
                        "type": "text",
                        "analyzer": "standard",
                        "fields": {"keyword": {"type": "keyword"}},
                    },
                    "paper_type": {"type": "keyword"},
                    "date": {
                        "type": "date",
                        "format": "strict_date_optional_time||yyyy-MM-dd",
                        "ignore_malformed": True,
                    },
                    "oparl_created": {"type": "date", "ignore_malformed": True},
                    "oparl_modified": {"type": "date", "ignore_malformed": True},
                    "file_contents_preview": {
                        "type": "text",
                        "analyzer": "german_custom",
                        "search_analyzer": "german_search",
                    },
                    "file_names": {"type": "text"},
                    # Gremien der Beratungen — für Ausschuss-Filter
                    "organization_names": {
                        "type": "text",
                        "analyzer": "german_custom",
                        "search_analyzer": "german_search",
                    },
                }
            },
        },
        "meetings": {
            "settings": common_settings,
            "mappings": {
                "properties": {
                    "id": {"type": "keyword"},
                    "type": {"type": "keyword"},
                    "body_id": {"type": "keyword"},
                    "name": {"type": "text", "analyzer": "german_custom", "search_analyzer": "german_search"},
                    "organization_names": {
                        "type": "text",
                        "analyzer": "german_custom",
                        "search_analyzer": "german_search",
                    },
                    "location_name": {"type": "text"},
                    "start": {"type": "date", "ignore_malformed": True},
                    "end": {"type": "date", "ignore_malformed": True},
                    "cancelled": {"type": "boolean"},
                    "oparl_modified": {"type": "date", "ignore_malformed": True},
                }
            },
        },
        "persons": {
            "settings": common_settings,
            "mappings": {
                "properties": {
                    "id": {"type": "keyword"},
                    "type": {"type": "keyword"},
                    "body_id": {"type": "keyword"},
                    "name": {"type": "text", "analyzer": "german_custom", "search_analyzer": "german_search"},
                    "given_name": {"type": "text"},
                    "family_name": {"type": "text", "fields": {"keyword": {"type": "keyword"}}},
                    "title": {"type": "text"},
                    "oparl_modified": {"type": "date", "ignore_malformed": True},
                }
            },
        },
        "organizations": {
            "settings": common_settings,
            "mappings": {
                "properties": {
                    "id": {"type": "keyword"},
                    "type": {"type": "keyword"},
                    "body_id": {"type": "keyword"},
                    "name": {
                        "type": "text",
                        "analyzer": "german_custom",
                        "search_analyzer": "german_search",
                        "fields": {"keyword": {"type": "keyword"}},
                    },
                    "short_name": {"type": "text", "fields": {"keyword": {"type": "keyword"}}},
                    "organization_type": {"type": "keyword"},
                    "classification": {"type": "keyword"},
                    "oparl_modified": {"type": "date", "ignore_malformed": True},
                }
            },
        },
        "files": {
            "settings": common_settings,
            "mappings": {
                "properties": {
                    "id": {"type": "keyword"},
                    "type": {"type": "keyword"},
                    "body_id": {"type": "keyword"},
                    "name": {"type": "text", "analyzer": "german_custom", "search_analyzer": "german_search"},
                    "file_name": {"type": "text"},
                    "mime_type": {"type": "keyword"},
                    "access_url": {"type": "keyword", "index": False},
                    "text_content": {
                        "type": "text",
                        "analyzer": "german_custom",
                        "search_analyzer": "german_search",
                    },
                    "text_preview": {"type": "text", "index": False},
                    "paper_id": {"type": "keyword"},
                    "paper_name": {"type": "text", "analyzer": "german_custom", "search_analyzer": "german_search"},
                    "paper_reference": {"type": "text", "analyzer": "standard"},
                    # Art des Vorgangs (Originalwert) für den Filter „Art“ (Issue #1906)
                    "paper_type": {"type": "keyword"},
                    "meeting_id": {"type": "keyword"},
                    "organization_names": {
                        "type": "text",
                        "analyzer": "german_custom",
                        "search_analyzer": "german_search",
                    },
                    "meeting_name": {"type": "text"},
                    "meeting_date": {"type": "date", "ignore_malformed": True},
                    "agenda_number": {"type": "keyword"},
                    # Unterlage ohne Vorgang: Tagesordnungspunkt und abgeleitete Art (insight_core.services.search_arten)
                    "agenda_item_id": {"type": "keyword"},
                    "art": {"type": "keyword"},
                    "oparl_modified": {"type": "date", "ignore_malformed": True},
                }
            },
        },
    }
    if version >= ABBILDUNG_NEU:
        for index, config in configs.items():
            felder = config["mappings"]["properties"]
            felder.update(_neue_felder(index))
            if "organization_names" in felder:
                felder["organization_names"] = _mit_gremium_keyword(felder["organization_names"])
            _mit_zerlegung(felder)
            config["mappings"]["_meta"] = {"abbildung": version}
    return configs


def fields_of(index: str, version: int) -> frozenset[str]:
    """Felder (oberste Ebene) eines Index in der Abbildung ``version``."""
    alt = frozenset(index_configs([], ABBILDUNG_ALT)[index]["mappings"]["properties"])
    return alt | NEUE_FELDER[index] if version >= ABBILDUNG_NEU else alt


def synonyms() -> list[str]:
    """Synonymregeln für den Such-Analyzer."""
    from insight_search.synonyms import get_elasticsearch_synonyms

    return get_elasticsearch_synonyms()


# --- Welcher Index liegt hinter einem Namen ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Belegung:
    """Was hinter dem Namen eines Suchindex (``papers``) liegt."""

    index: str
    #: Index, der gelesen und geschrieben wird (``papers`` ohne Alias, ``papers_v3`` mit); ``None``: fehlt
    physisch: str | None
    alias: bool
    abbildung: int
    meta: Mapping[str, Any]


def _version(name: str, mappings: Mapping[str, Any]) -> int:
    wert: Any = (mappings.get("_meta") or {}).get("abbildung")
    try:
        return int(wert)
    except (TypeError, ValueError):
        teile = parse_physical(name)
        return teile[1] if teile is not None and teile[1] is not None else ABBILDUNG_ALT


def belegung(es: Any, indexes: tuple[str, ...] | list[str] = INDEXES) -> dict[str, Belegung]:
    """
    Je Name den Index dahinter und seine Abbildung (eine Abfrage). Ein fehlender Name hat die Abbildung, die
    ``setup_elasticsearch`` neu anlegen würde, und ``physisch=None``.
    """
    from django.conf import settings

    antwort: dict[str, Any] = dict(
        es.indices.get_mapping(index=",".join(indexes), ignore_unavailable=True, allow_no_indices=True)
    )
    ergebnis: dict[str, Belegung] = {}
    for name, eintrag in antwort.items():
        teile = parse_physical(name)
        if teile is None or teile[0] not in indexes:
            continue
        index = teile[0]
        mappings = dict((eintrag or {}).get("mappings") or {})
        if index in ergebnis:
            raise RuntimeError(f"Der Name {index} zeigt auf mehrere Indizes; Alias prüfen (manage.py suchindex_umbau)")
        ergebnis[index] = Belegung(
            index=index,
            physisch=name,
            alias=name != index,
            abbildung=_version(name, mappings),
            meta=dict(mappings.get("_meta") or {}),
        )
    neu = int(getattr(settings, "SEARCH_INDEX_ABBILDUNG", ABBILDUNG_ALT))
    for index in indexes:
        ergebnis.setdefault(index, Belegung(index=index, physisch=None, alias=False, abbildung=neu, meta={}))
    return ergebnis


def abbildungen(es: Any) -> dict[str, int]:
    """Abbildung je Suchindex (``belegung``), etwa für die Dokumente des Abonnements."""
    return {index: eintrag.abbildung for index, eintrag in belegung(es).items()}


def meta_setzen(es: Any, name: str, **werte: Any) -> dict[str, Any]:
    """
    Werte in ``_meta`` eines Index setzen, die übrigen behalten (Elasticsearch ersetzt ``_meta`` als Ganzes).
    ``None`` entfernt einen Wert.
    """
    antwort: dict[str, Any] = dict(es.indices.get_mapping(index=name))
    eintrag: Mapping[str, Any] = next(iter(antwort.values()), {})
    mappings = dict(eintrag.get("mappings") or {})
    meta = {**dict(mappings.get("_meta") or {}), **werte}
    meta = {schluessel: wert for schluessel, wert in meta.items() if wert is not None}
    es.indices.put_mapping(index=name, meta=meta)
    return meta


# --- Schattenindizes (Abonnement im Schattenbetrieb, Issue #526) ---------------------------------------------------


def ensure_shadow_indices(client: Any, indexes: tuple[str, ...] = INDEXES) -> list[str]:
    """Legt fehlende Schattenindizes mit der Abbildung der Live-Indizes an; gibt die angelegten zurück.

    Ohne diesen Schritt legte Elasticsearch einen Index beim ersten Schreiben selbst an, mit erratenen
    Feldtypen. Ein schon vorhandener Index (auch von einem parallelen Prozess angelegt) bleibt unverändert.
    """
    configs = index_configs(synonyms())
    angelegt: list[str] = []
    for index in indexes:
        name = shadow_name(index)
        if client.indices.exists(index=name):
            continue
        config = copy.deepcopy(configs[index])
        try:
            client.indices.create(index=name, settings=config["settings"], mappings=config["mappings"])
        except Exception as exc:
            if _already_exists(exc):
                continue
            raise
        logger.info("Schattenindex %s angelegt", name)
        angelegt.append(name)
    return angelegt


def _already_exists(exc: Exception) -> bool:
    fehler = getattr(exc, "error", "")
    return getattr(exc, "status_code", None) == 400 and "resource_already_exists" in str(fehler)
