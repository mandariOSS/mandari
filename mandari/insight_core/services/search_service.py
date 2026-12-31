# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Elasticsearch Service für Django.

Bietet Volltextsuche über Elasticsearch für alle OParl-Entitäten.

Suche Stufe 2 (Issue #940): Die Namen ``papers``, ``files`` … können Aliasse auf ``<index>_v3`` sein; Abfragen auf
``_index`` vergleichen deshalb Namen und Präfix (``_index_klausel``). Facetten für Stand und Gremium (``facetten``) und
der genaue Gremium-Filter gelten nur mit ``INSIGHT_SEARCH_FACETTEN`` und der Abbildung 3 hinter ``papers``
(``facetten_aktiv``): Vorher fehlen die Felder ``stand`` und ``organization_names.keyword``. Der Gremium-Filter fragt
die Abbildung je Zielindex (``meetings`` und ``files`` lassen sich einzeln umstellen).
"""

import logging
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from django.conf import settings
from django.utils.html import escape
from django.utils.safestring import SafeString, mark_safe
from elasticsearch import Elasticsearch
from elasticsearch.exceptions import ConnectionError as ElasticConnectionError
from elasticsearch.exceptions import ConnectionTimeout, NotFoundError

from . import search_ranking
from .search_presentation import clean_snippet
from .search_ranking import DATE_FIELD_BY_INDEX, RelationBoost

HIGHLIGHT_PRE = '<mark class="bg-yellow-200 dark:bg-yellow-800">'
HIGHLIGHT_POST = "</mark>"

logger = logging.getLogger(__name__)

# Index names (müssen mit apps/api/src/search/service.py übereinstimmen)
INDEX_MEETINGS = "meetings"
INDEX_PAPERS = "papers"
INDEX_PERSONS = "persons"
INDEX_ORGANIZATIONS = "organizations"
INDEX_FILES = "files"

ALL_INDEXES = [INDEX_MEETINGS, INDEX_PAPERS, INDEX_PERSONS, INDEX_ORGANIZATIONS, INDEX_FILES]

# Suchtiefe: So viele Treffer lassen sich über alle Seiten hinweg abrufen (bei 20 je Seite
# 50 Seiten). Für eine korrekt gemischte Seite p braucht jeder Index seine besten
# p·page_size Treffer; tiefer blättern wir nicht, weil der Aufwand mit der Seite wächst
# (Elasticsearch selbst erlaubt höchstens 10.000, index.max_result_window).
MAX_RESULT_DEPTH = 1000
#: So lange sucht ein Prozess nach einem Verbindungsfehler gleich in der Datenbank, ohne Elasticsearch zu fragen
AUSFALL_PAUSE_SEKUNDEN = 10.0

#: Unter so vielen genauen Treffern läuft in v2 die unscharfe Rückfallsuche (ähnliche Schreibweisen)
FUZZY_FALLBACK_BELOW = 3

#: Elasticsearch hebt höchstens 1.000.000 Zeichen je Feld hervor (index.highlight.max_analyzed_offset); mit
#: diesem Wert hört die Hervorhebung davor auf, statt die ganze Abfrage scheitern zu lassen
HIGHLIGHT_MAX_ANALYZED_OFFSET = 999_999

HIGHLIGHT = {
    "pre_tags": [HIGHLIGHT_PRE],
    "post_tags": [HIGHLIGHT_POST],
    "max_analyzed_offset": HIGHLIGHT_MAX_ANALYZED_OFFSET,
    "fields": {
        "name": {"number_of_fragments": 0},
        "text_content": {"fragment_size": 200, "number_of_fragments": 1},
        "reference": {"number_of_fragments": 0},
        # Ausschnitt für Vorgänge (Text ihrer Dokumente, gekürzt im Index)
        "file_contents_preview": {"fragment_size": 200, "number_of_fragments": 1},
    },
}

#: Rangfusion (Reciprocal Rank Fusion): Konstante und Gewicht je Index; Personen und Gremien nur im eigenen Typ
RRF_K = 60
RRF_WEIGHTS = {"papers": 1.0, "files": 0.9, "meetings": 0.6, "persons": 0.0, "organizations": 0.0}
#: Dateien je Seite tiefer abrufen, damit genug Vorgänge zusammenkommen (höchstens MAX_RESULT_DEPTH)
FILES_DEPTH_FACTOR = 5
#: Dokumente je Gruppe, deren Namen die Liste nennt
MAX_DOCS_PER_GROUP = 10
FILE_LABEL_FIELDS = ["id", "name", "file_name"]
#: Volltexte im Suchindex (je Datei bis zur Obergrenze der Texterkennung): nie aus ``_source`` laden; Ausschnitte
#: kommen nur über die Hervorhebung, sonst ``text_preview``
LARGE_TEXT_FIELDS: dict[str, list[str]] = {INDEX_PAPERS: ["file_contents_preview"], INDEX_FILES: ["text_content"]}
#: Gremien in der Facette (die häufigsten unter den Treffern)
GREMIEN_FACETTE = 25
#: So lange gilt die Abbildung hinter ``papers`` als bekannt (Sekunden); nach einer Umstellung wirkt sie danach
_ABBILDUNG_SEKUNDEN = 60.0
_abbildung_stand: dict[str, tuple[float, int]] = {}


def _index_klausel(index_name: str) -> dict[str, Any]:
    """Treffer aus diesem Index, auch wenn der Name ein Alias auf ``<index>_v3`` ist (Issue #940)."""
    return {
        "bool": {
            "should": [{"term": {"_index": index_name}}, {"prefix": {"_index": f"{index_name}_v"}}],
            "minimum_should_match": 1,
        }
    }


def abbildung_der_suche(client: Any, index: str = "papers") -> int:
    """Abbildung des Index hinter dem Namen ``index`` (``insight_search.indices``), eine Minute zwischengespeichert; 2
    im Zweifel (keine Antwort)."""
    from insight_search.indices import ABBILDUNG_ALT, belegung

    jetzt = time.monotonic()
    gemerkt = _abbildung_stand.get(index)
    if gemerkt is not None and jetzt - gemerkt[0] < _ABBILDUNG_SEKUNDEN:
        return gemerkt[1]
    try:
        eintrag = belegung(client, (index,))[index]
        abbildung = eintrag.abbildung if eintrag.physisch is not None else ABBILDUNG_ALT
    except Exception as e:  # ohne Antwort wie bisher
        logger.warning(f"Abbildung des Suchindex {index} nicht ermittelbar: {e}")
        abbildung = ABBILDUNG_ALT
    _abbildung_stand[index] = (jetzt, abbildung)
    return abbildung


#: Bis zu dieser Zahl ist ``cardinality`` praktisch genau; darüber zeigt die Seite „rund“
GROUP_COUNT_PRECISION = 3000
#: Gruppe eines Treffers: Vorgang, sonst Sitzung, sonst das Dokument selbst (``papers`` hat kein ``paper_id``)
GROUP_KEY_SCRIPT = (
    "if (doc.containsKey('paper_id') && doc['paper_id'].size() > 0) { emit(doc['paper_id'].value); }"
    " else if (doc.containsKey('meeting_id') && doc['meeting_id'].size() > 0)"
    " { emit('meeting:' + doc['meeting_id'].value); }"
    " else { emit(doc['id'].value); }"
)

SORT_RELEVANCE = "relevance"
SORT_NEWEST = "newest"
RANKING_VERSIONS = ("v1", "v2")


def marked_in_bestand(index_name: str, ids: Iterable[str]) -> set[str]:
    """
    Kennungen aus ``ids``, die die Trefferliste nicht nennen darf: Der Bestand führt sie als gelöscht oder
    zurückgenommen, oder er kennt sie nicht mehr (endgültig gelöscht). Bei Dateien auch die, die in der Quelle nicht
    mehr abrufbar sind oder deren Vorgang bzw. Sitzung zurückgenommen ist.

    Der Index verliert ein Dokument über die Signale der Modelle (``insight_core.signals``). Scheitert dieser Aufruf,
    weil der Suchdienst gerade nicht erreichbar ist, oder ist die automatische Indexierung aus, stünde ein
    zurückgenommener oder endgültig gelöschter Eintrag sonst weiter mit Titel und Ausschnitt in der Trefferliste. Die
    Treffer einer Seite werden deshalb gegen den Bestand geprüft: je Index eine Abfrage. Kennungen, die keine UUID
    sind, und Indizes ohne Modell des Bestands bleiben ungeprüft.
    """
    from django.db.models import BooleanField, Case, Q, Value, When

    from ..models import OParlFile, OParlMeeting, OParlOrganization, OParlPaper, OParlPerson, withdrawn_q

    model = {
        INDEX_PAPERS: OParlPaper,
        INDEX_MEETINGS: OParlMeeting,
        INDEX_PERSONS: OParlPerson,
        INDEX_ORGANIZATIONS: OParlOrganization,
        INDEX_FILES: OParlFile,
    }.get(index_name)
    kennungen: dict[str, uuid.UUID] = {}
    for doc_id in ids:
        try:
            kennungen[str(doc_id)] = uuid.UUID(str(doc_id))
        except ValueError:
            continue
    if model is None or not kennungen:
        return set()
    marked = Q(deleted=True)
    if index_name == INDEX_FILES:
        marked |= Q(source_missing_since__isnull=False) | withdrawn_q("paper") | withdrawn_q("meeting")
    # Eine Abfrage für beides: Welche Zeilen gibt es, und welche davon sind markiert?
    rows = (
        model.objects.filter(pk__in=set(kennungen.values()))
        .annotate(_marked=Case(When(marked, then=Value(True)), default=Value(False), output_field=BooleanField()))
        .values_list("pk", "_marked")
    )
    allowed = {pk for pk, is_marked in rows if not is_marked}
    if index_name == INDEX_PERSONS:
        # Nur Personen mit laufendem Amt (Issue #1560), auch wenn der Index noch andere führt
        from .personen_sichtbarkeit import oeffentliche_ids

        allowed &= oeffentliche_ids(allowed)
    return {doc_id for doc_id, pk in kennungen.items() if pk not in allowed}


def ranking_version(override: str | None = None) -> str:
    """Wirksame Abfrageversion: ``override`` (Messbefehl), sonst ``SEARCH_RANKING`` (Standard v2)."""
    version = (override or getattr(settings, "SEARCH_RANKING", "v2") or "v2").strip().lower()
    return version if version in RANKING_VERSIONS else "v2"


@dataclass
class RankedHits:
    """Ergebnis von Schritt 1: Rangfolge über die Indexe ohne Dokumentinhalte."""

    #: (Relevanz, Reihenfolge des Index, Index, Dokument-ID) in der Reihenfolge der Trefferliste
    entries: list[tuple[float, int, str, str]] = field(default_factory=list)
    queries: dict[str, dict[str, Any]] = field(default_factory=dict)
    total: int = 0
    #: Treffer stammen aus der unscharfen Rückfallsuche (Hinweis „ähnliche Schreibweisen“)
    similar_spelling: bool = False
    errors: int = 0
    #: Treffer je Index (``_id``, ``_score``, ggf. ``_source`` und ``sort``) in der Reihenfolge des Index
    hits_by_index: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    totals_by_index: dict[str, int] = field(default_factory=dict)
    #: Schwelle der Mindestrelevanz je Index (0 = keine)
    thresholds: dict[str, float] = field(default_factory=dict)
    #: Indexe, hinter deren Suchtiefe weitere Treffer liegen
    truncated: set[str] = field(default_factory=set)


#: Zählung je Tagesordnungspunkt für Unterlagen ohne Vorgang: verschiedene Punkte, dazu Unterlagen ohne Punkt
_JE_PUNKT: dict[str, Any] = {
    "punkte": {"cardinality": {"field": "agenda_item_id"}},
    "ohne_punkt": {"missing": {"field": "agenda_item_id"}},
}


def _datei_passt(source: Mapping[str, Any], erlaubt: set[str], arten: set[str]) -> bool:
    """Datei unter dem Filter „Art“: Vorgang zulässig oder, ohne Vorgang, abgeleitete Art gewählt."""
    if source.get("paper_id"):
        return str(source["paper_id"]) in erlaubt
    return bool(arten) and source.get("art") in arten


def _mit_vorgang_oder_art(
    es_query: dict[str, Any], arten: set[str], paper_type: str | list[str] | None = None
) -> dict[str, Any]:
    """Dateien unter dem Filter „Art“: mit Vorgang einer der Arten ``paper_type`` (Originalwerte; ``None``: jeder
    Vorgang) oder ohne Vorgang mit einer der abgeleiteten ``arten``. Dateien mit Vorgang, aber ohne ``paper_type`` im
    Index (vor dem Neuaufbau, Teildokumente des Ingestors) bleiben drin; ihren Vorgang prüft ``file_paper_filter``."""
    erlaubt: list[dict[str, Any]]
    if paper_type is None:
        erlaubt = [{"exists": {"field": "paper_id"}}]
    else:
        erlaubt = [
            {"terms": {"paper_type": [paper_type] if isinstance(paper_type, str) else list(paper_type)}},
            {
                "bool": {
                    "filter": [{"exists": {"field": "paper_id"}}],
                    "must_not": [{"exists": {"field": "paper_type"}}],
                }
            },
        ]
    if arten:
        erlaubt.append({"terms": {"art": sorted(arten)}})
    return {"bool": {"must": [es_query], "filter": [{"bool": {"should": erlaubt, "minimum_should_match": 1}}]}}


def _nur_ohne_vorgang(es_query: dict[str, Any]) -> dict[str, Any]:
    """Nur Unterlagen ohne Vorgang mit abgeleiteter Art."""
    return {
        "bool": {
            "must": [es_query],
            "filter": [{"exists": {"field": "art"}}],
            "must_not": [{"exists": {"field": "paper_id"}}],
        }
    }


def _zeitraeume(feld: str, today: str) -> dict[str, Any]:
    """Zeiträume des Filters: letzte 12 Monate, 2 Jahre, 5 Jahre, älter."""
    return {
        "filters": {
            "filters": {
                "12m": {"range": {feld: {"gte": f"{today}-12M"}}},
                "2y": {"range": {feld: {"gte": f"{today}-2y"}}},
                "5y": {"range": {feld: {"gte": f"{today}-5y"}}},
                "older": {"range": {feld: {"lt": f"{today}-5y"}}},
            }
        }
    }


def _je_punkt(bucket: Mapping[str, Any]) -> int:
    """Zahl je Tagesordnungspunkt: verschiedene Punkte plus Unterlagen ohne Punkt."""
    return int(bucket["punkte"]["value"]) + int(bucket["ohne_punkt"]["doc_count"])


def _je_art(aggregation: Mapping[str, Any]) -> dict[str, int]:
    """Arten ohne Vorgang aus einer ``terms``-Aggregation, gezählt je Tagesordnungspunkt (ohne Nullen)."""
    return {b["key"]: n for b in aggregation.get("buckets", []) if (n := _je_punkt(b))}


class ElasticsearchService:
    """Service für Elasticsearch-Integration in Django."""

    def facetten_aktiv(self) -> bool:
        """
        Facetten für Stand und Gremium (Suche Stufe 2): Schalter an und die Abbildung 3 hinter ``papers`` und ``files``.
        Beide tragen den Stand; stünde ``files`` noch auf der Abbildung 2, fielen beim Filter nach Stand alle Dateitreffer
        heraus (``terms`` braucht einen Feldwert), mitten im Umbau, der je Index umstellbar ist.
        """
        from insight_search.indices import ABBILDUNG_NEU

        if not getattr(settings, "INSIGHT_SEARCH_FACETTEN", False):
            return False
        return all(abbildung_der_suche(self.client, index) >= ABBILDUNG_NEU for index in ("papers", "files"))

    def _gremium_genau(self, index_name: str) -> bool:
        """
        Gremium genau über ``organization_names.keyword``: Schalter an und die Abbildung 3 im Zielindex, unabhängig vom
        Stand der übrigen Indizes (sonst ``match_phrase``).
        """
        from insight_search.indices import ABBILDUNG_NEU

        if not getattr(settings, "INSIGHT_SEARCH_FACETTEN", False):
            return False
        return abbildung_der_suche(self.client, index_name) >= ABBILDUNG_NEU

    #: Bis dahin (monotone Uhr) gilt Elasticsearch in diesem Prozess als ausgefallen, siehe ``_ausgefallen``
    _pause_bis = 0.0

    def __init__(self) -> None:
        """Initialisiert den Elasticsearch-Client."""
        self.client = Elasticsearch(settings.ELASTICSEARCH_URL)

    def _ausgefallen(self) -> bool:
        """
        War Elasticsearch eben nicht erreichbar? Dann sucht die Anwendung gleich in der Datenbank (Issue #2076).

        Ohne diese Pause fragte jede Suche der Reihe nach alle Indexe an und wartete bei einem hängenden Dienst je Index
        auf das Zeitlimit, bevor sie auf die Datenbank auswich.
        """
        return time.monotonic() < self._pause_bis

    def is_healthy(self) -> bool:
        """Prüft ob Elasticsearch verfügbar ist."""
        try:
            return self.client.ping()
        except Exception as e:
            logger.warning(f"Elasticsearch health check fehlgeschlagen: {e}")
            return False

    def search_all(
        self,
        query: str,
        body_id: str | None = None,
        page: int = 1,
        page_size: int = 20,
        index_names: list[str] | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        organization_name: str | None = None,
        paper_type: str | None = None,
        body_ids: list[str] | None = None,
        sort: str = SORT_RELEVANCE,
        ranking: str | None = None,
    ) -> dict[str, Any]:
        """
        Multi-Index-Suche über alle Entitäten.

        Args:
            query: Suchbegriff
            body_id: Filter nach Kommune (UUID als String)
            body_ids: Filter nach mehreren Kommunen (terms-Query, z.B. alle
                       Kommunen einer Work-Organisation); hat Vorrang vor body_id
            page: Seitennummer (1-indiziert)
            page_size: Ergebnisse pro Seite
            index_names: Zu durchsuchende Indexe (Standard: alle)
            date_from: Zeitraum-Filter ab (ISO-Datum, je nach Index auf
                       date/start/meeting_date angewendet)
            date_to: Zeitraum-Filter bis (ISO-Datum)
            organization_name: Gremium-Filter (exakter Name, wirkt auf
                       papers/meetings/files über organization_names)
            paper_type: Vorlagen-Art (nur papers-Index)
            sort: ``relevance`` (Standard; in v2 mit Aktualitätsbonus) oder ``newest`` (Datum absteigend,
                       in v2 nur über Treffer ab der Mindestrelevanz)
            ranking: Abfrageversion ``v1``/``v2``; Standard ``SEARCH_RANKING``

        Returns:
            Dict mit results, total, page, page_size, pages, similar_spelling

        Ablauf in zwei Schritten: Zuerst liefert jeder Index Kennung und Relevanz seiner besten
        ``page * page_size`` Treffer (ohne Dokumentinhalt); gemischt und nach Relevanz sortiert
        ergibt das die richtige Seite über alle Indexe. Danach werden nur die Dokumente dieser
        Seite samt Hervorhebung geladen. Vorher holte jeder Index fest ``2 * page_size``
        Treffer ab Position 0 – ab Seite 3 blieben Seiten leer, obwohl mehr Treffer gemeldet wurden.
        """
        page = max(1, int(page))
        start = (page - 1) * page_size
        depth = min(page * page_size, MAX_RESULT_DEPTH)

        ranked = self.rank_hits(
            query,
            body_id=body_id,
            index_names=index_names,
            depth=depth if start < depth else 0,
            date_from=date_from,
            date_to=date_to,
            organization_name=organization_name,
            paper_type=paper_type,
            body_ids=body_ids,
            sort=sort,
            ranking=ranking,
        )
        page_hits = ranked.entries[start : start + page_size]
        total_hits = ranked.total

        return {
            "results": self._load_page_documents(page_hits, ranked.queries),
            "total": total_hits,
            "page": page,
            "page_size": page_size,
            "pages": (min(total_hits, MAX_RESULT_DEPTH) + page_size - 1) // page_size if total_hits > 0 else 0,
            "similar_spelling": ranked.similar_spelling,
        }

    def rank_hits(
        self,
        query: str,
        *,
        body_id: str | None = None,
        index_names: list[str] | None = None,
        depth: int | Mapping[str, int] = MAX_RESULT_DEPTH,
        date_from: str | None = None,
        date_to: str | None = None,
        organization_name: str | None = None,
        paper_type: str | list[str] | None = None,
        body_ids: list[str] | None = None,
        sort: str = SORT_RELEVANCE,
        ranking: str | None = None,
        sources: Mapping[str, list[str]] | None = None,
        boost: RelationBoost | None = None,
        file_arten: set[str] | None = None,
        stand: list[str] | None = None,
    ) -> RankedHits:
        """Schritt 1: Rangfolge der besten ``depth`` Treffer je Index, gemischt; ohne Dokumentinhalte.

        ``stand`` (Suche Stufe 2): nur Vorgänge in diesem Stand und ihre Dokumente; andere Indexe tragen keinen.

        ``file_arten`` (Filter „Art“): Dateien nur mit Vorgang der Art ``paper_type`` oder ohne Vorgang mit einer dieser
        abgeleiteten Arten (``search_arten``), schon in der Abfrage, damit andere Dateien die Tiefe nicht verbrauchen.

        ``depth`` gilt für alle Indexe oder je Index; ``sources`` nennt je Index Felder, die schon dieser
        Schritt liefert (etwa ``paper_id`` der Dateien für die Gruppierung). ``boost`` gewichtet nach dem Bezug
        einer Organisation (Work, ``search_ranking.RelationBoost``), ohne die Treffermenge zu ändern. In v2 folgt bei weniger als ``FUZZY_FALLBACK_BELOW`` genauen Treffern die unscharfe Rückfallsuche.
        """
        if index_names is None:
            index_names = ALL_INDEXES
        version = ranking_version(ranking)
        name_part_is_rare = version == "v2" and bool(query) and self._name_part_is_rare(query, body_id, body_ids)

        def build(index_name: str, fuzzy: bool) -> dict[str, Any]:
            es_query = self._build_query(
                query,
                body_id,
                index_name,
                date_from=date_from,
                date_to=date_to,
                organization_name=organization_name,
                paper_type=paper_type,
                body_ids=body_ids,
                ranking=version,
                fuzzy=fuzzy,
                name_part_is_rare=name_part_is_rare,
                stand=stand,
            )
            if file_arten is not None and index_name == INDEX_FILES:
                return _mit_vorgang_oder_art(es_query, file_arten, paper_type)
            return es_query

        depths = depth if isinstance(depth, Mapping) else dict.fromkeys(index_names, depth)
        felder = sources or {}
        ranked = self._rank(index_names, build, False, depths, felder, sort, version, bool(query), boost)
        if version == "v2" and query and ranked.total < FUZZY_FALLBACK_BELOW and ranked.errors < len(index_names):
            unscharf = self._rank(index_names, build, True, depths, felder, sort, version, True, boost)
            if unscharf.total > ranked.total:
                unscharf.similar_spelling = True
                ranked = unscharf

        # Elasticsearch komplett nicht erreichbar → Fehler signalisieren, damit
        # Aufrufer (views/search.py) auf die Django-Datenbanksuche zurückfallen
        # können statt still leere Ergebnisse zu zeigen.
        if index_names and ranked.errors == len(index_names):
            raise RuntimeError("Elasticsearch nicht erreichbar (alle Indexe fehlgeschlagen)")
        return ranked

    def _rank(
        self,
        index_names: list[str],
        build: Callable[[str, bool], dict[str, Any]],
        fuzzy: bool,
        depths: Mapping[str, int],
        sources: Mapping[str, list[str]],
        sort: str,
        version: str,
        has_query: bool,
        boost: RelationBoost | None = None,
    ) -> RankedHits:
        """Treffer je Index und gemischte Rangfolge; ``queries`` und ``thresholds`` gelten ohne Bezug (``boost``)."""
        ranked = RankedHits()
        min_relevance = float(getattr(settings, "SEARCH_MIN_RELEVANCE", 0.05)) if version == "v2" and has_query else 0.0
        # (Datum fehlt?, -Datum, -Relevanz, Reihenfolge) für „Neueste“
        newest_keys: dict[tuple[str, str], tuple[int, float]] = {}

        for position, index_name in enumerate(index_names):
            if self._ausgefallen():
                ranked.errors = len(index_names)
                break
            try:
                # Prüfen ob Index existiert. Antwortet der Dienst nicht einmal darauf, ist er weg; an einer einzelnen
                # langsamen Suche (Zeitlimit weiter unten) liegt es dann nicht
                try:
                    vorhanden = self.client.indices.exists(index=index_name)
                except (ElasticConnectionError, ConnectionTimeout):
                    self._pause_bis = time.monotonic() + AUSFALL_PAUSE_SEKUNDEN
                    raise
                if not vorhanden:
                    continue
                es_query = build(index_name, fuzzy)
                ranked.queries[index_name] = es_query
                depth = depths.get(index_name, MAX_RESULT_DEPTH)
                hits, total, threshold = self._index_hits(
                    index_name, es_query, depth, sort, min_relevance, sources.get(index_name), boost
                )
                ranked.hits_by_index[index_name] = hits
                ranked.totals_by_index[index_name] = total
                ranked.thresholds[index_name] = threshold
                if total > len(hits) and len(hits) >= depth:
                    ranked.truncated.add(index_name)
                for hit in hits:
                    score = float(hit.get("_score") or 0)
                    ranked.entries.append((score, position, index_name, hit["_id"]))
                    if sort == SORT_NEWEST:
                        datum = (hit.get("sort") or [None])[0]
                        newest_keys[(index_name, hit["_id"])] = (
                            (0, -float(datum)) if isinstance(datum, int | float) else (1, 0.0)
                        )
                ranked.total += total
            except NotFoundError:
                pass
            except Exception as e:
                ranked.errors += 1
                logger.error(f"Unerwarteter Fehler bei Index '{index_name}': {e}")

        if sort == SORT_NEWEST:
            ranked.entries.sort(key=lambda e: (*newest_keys.get((e[2], e[3]), (1, 0.0)), -e[0], e[1]))
        else:
            # Nach Relevanz mischen (bei Gleichstand in der Reihenfolge der Indexe)
            ranked.entries.sort(key=lambda eintrag: (-eintrag[0], eintrag[1]))
        return ranked

    def _index_hits(
        self,
        index_name: str,
        es_query: dict[str, Any],
        depth: int,
        sort: str,
        min_relevance: float,
        source: list[str] | None = None,
        boost: RelationBoost | None = None,
    ) -> tuple[list[dict[str, Any]], int, float]:
        """Treffer (``_id``, ``_score``, bei „Neueste“ ``sort``) und Gesamtzahl eines Index.

        Mit Mindestrelevanz (v2) entfallen Treffer unter ``min_relevance`` × bestem Wert des Index; die
        Gesamtzahl zählt dann nur die übrigen.

        Mit Bezug (``boost``, Work) bestimmt die Abfrage ohne Bezug Schwelle und Treffermenge; die Faktoren ordnen
        danach nur um (``search_ranking.with_relation`` mit ``min_score``). So bleiben Treffer und Zahlen dieselben
        wie im Bürgerportal, auch wenn der beste Treffer einen Faktor bekommt.
        """
        date_field = DATE_FIELD_BY_INDEX.get(index_name)
        newest = sort == SORT_NEWEST and date_field is not None
        mit_bezug = search_ranking.has_relation(index_name, boost)
        hits: list[dict[str, Any]] = []
        total = 0
        threshold = 0.0
        if not newest or min_relevance > 0:
            # Bei „Neueste“ und mit Bezug genügt der beste Treffer, um die Schwelle der Mindestrelevanz zu bestimmen
            result = self.client.search(
                index=index_name,
                body={
                    "query": es_query,
                    "size": 1 if newest or mit_bezug else depth,
                    "from": 0,
                    "_source": source or False,
                },
            )
            hits = result["hits"]["hits"]
            total = int(result["hits"]["total"]["value"])
            if min_relevance > 0 and hits:
                threshold = float(result["hits"].get("max_score") or hits[0].get("_score") or 0) * min_relevance
        if mit_bezug:
            gewichtet: dict[str, Any] = {
                "query": search_ranking.with_relation(es_query, index_name, boost, min_score=threshold),
                "size": depth,
                "from": 0,
                "_source": source or False,
                "track_total_hits": True,
            }
            if newest:
                gewichtet["sort"] = [
                    {date_field: {"order": "desc", "missing": "_last", "unmapped_type": "date"}},
                    "_score",
                ]
                gewichtet["track_scores"] = True
            result = self.client.search(index=index_name, body=gewichtet)
            return result["hits"]["hits"], int(result["hits"]["total"]["value"]), threshold
        if newest:
            body: dict[str, Any] = {
                "query": es_query,
                "size": depth,
                "from": 0,
                "_source": source or False,
                "sort": [{date_field: {"order": "desc", "missing": "_last", "unmapped_type": "date"}}, "_score"],
                "track_scores": True,
            }
            if threshold > 0:
                body["min_score"] = threshold
            result = self.client.search(index=index_name, body=body)
            return result["hits"]["hits"], int(result["hits"]["total"]["value"]), threshold
        if threshold <= 0:
            return hits, total, threshold
        kept = [hit for hit in hits if float(hit.get("_score") or 0) >= threshold]
        if total > len(hits) and len(kept) == len(hits):
            # Hinter der Suchtiefe liegen weitere Treffer über der Schwelle: genau zählen
            total = int(self.client.count(index=index_name, query=es_query, min_score=threshold)["count"])
        else:
            total = len(kept)
        return kept, total, threshold

    def search_grouped(
        self,
        query: str,
        *,
        body_id: str | None = None,
        body_ids: list[str] | None = None,
        page: int = 1,
        page_size: int = 20,
        index_names: list[str] | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        organization_name: str | None = None,
        paper_type: str | list[str] | None = None,
        sort: str = SORT_RELEVANCE,
        ranking: str | None = None,
        file_paper_filter: Callable[[set[str]], set[str]] | None = None,
        weights: Mapping[str, float] | None = None,
        kinds: set[str] | None = None,
        boost: RelationBoost | None = None,
        hybrid: bool | None = None,
        file_arten: set[str] | None = None,
        stand: list[str] | None = None,
    ) -> dict[str, Any]:
        """Treffer nach Vorgang gruppiert (Konzept Insight-Suche, P0.5).

        ``file_paper_filter`` bekommt die Vorgänge der gefundenen Dateien und gibt die zulässigen zurück (Filter
        „Art“: Dateien tragen im Index keine Art, P0 filtert sie über ihren Vorgang nach). Dateien ohne
        zulässigen Vorgang entfallen dann, außer Unterlagen ohne Vorgang, deren abgeleitete Art (``art`` im Index,
        ``search_arten``) in ``file_arten`` steht: etwa Anfragen, die eine Quelle nur als Tagesordnungspunkt liefert.
        Die Zahl zählt die gebildeten Gruppen. ``weights`` überschreibt die
        Gewichte der Rangfusion (Index mit 0 wird nur gezählt), ``kinds`` behält nur Gruppen dieser Arten
        (``paper``, ``meeting``, ``file``, ``person``, ``organization``) – so zählt ein Aufruf für alle Reiter.
        ``boost`` gewichtet nach dem Bezug einer Organisation (Work); die Treffermenge bleibt dieselbe.
        ``hybrid`` mischt die Treffer nach Bedeutung dazu (Issue #1694); ``None`` folgt dem Schalter am Portal der
        Kommune bzw. ``SUCHE_HYBRID`` (``vektor.suche.aktiv``), ``True`` und ``False`` gehen ihnen vor: für Messungen
        (``suchqualitaet bedeutung``) und die Vorschau eines Portals, soweit pgvector eingerichtet ist. Filter ohne
        Gegenstück in den Abschnitten (Gremium, Art) und „Neueste“ bleiben bei Wörtern.

        Dateien mit Vorgang stehen unter ihm, auch wenn der Vorgang selbst nicht trifft; Unterlagen ohne
        Vorgang unter ihrer Sitzung. Die Reihenfolge entsteht per Rangfusion über die Indexe (Reciprocal Rank
        Fusion, ``RRF_K``): Je Index zählt der beste Platz der Gruppe, gewichtet nach Typ. Personen und
        Gremien erscheinen in „Alle“ nicht (nur gezählt in ``totals_by_index``), im eigenen Typ schon.
        „Neueste“ ordnet die Gruppen nach ihrem neuesten Treffer.

        Returns:
            Dict mit ``groups`` (Rohdaten je Gruppe für ``search_presentation.present_groups``), ``counts``
            (Vorgänge, Sitzungsunterlagen, Sitzungen; ``approx`` über der Genauigkeitsgrenze), ``page``,
            ``pages``, ``has_more``, ``similar_spelling`` und ``totals_by_index``.
        """
        indexes = list(index_names or ALL_INDEXES)
        page = max(1, int(page))
        want = page * page_size
        if weights is None:
            weights = dict.fromkeys(indexes, 1.0) if len(indexes) == 1 else RRF_WEIGHTS
        depths = {
            index: min(want * (FILES_DEPTH_FACTOR if index == INDEX_FILES else 1), MAX_RESULT_DEPTH)
            if weights.get(index, 0) > 0
            else 0
            for index in indexes
        }
        ranked = self.rank_hits(
            query,
            body_id=body_id,
            body_ids=body_ids,
            index_names=indexes,
            depth=depths,
            date_from=date_from,
            date_to=date_to,
            organization_name=organization_name,
            paper_type=paper_type,
            sort=sort,
            ranking=ranking,
            sources={INDEX_FILES: ["paper_id", "meeting_id", "art"]},
            boost=boost,
            file_arten=(file_arten or set()) if file_paper_filter is not None else None,
            stand=stand,
        )
        if file_paper_filter is not None and INDEX_FILES in ranked.hits_by_index:
            files = ranked.hits_by_index[INDEX_FILES]
            erlaubt = file_paper_filter({str((h.get("_source") or {}).get("paper_id")) for h in files} - {"None"})
            arten = file_arten or set()
            ranked.hits_by_index[INDEX_FILES] = [
                h for h in files if _datei_passt(h.get("_source") or {}, erlaubt, arten)
            ]
        mit_bedeutung = (
            hybrid is not False
            and bool(query)
            and sort == SORT_RELEVANCE
            and not (organization_name or paper_type or stand or file_paper_filter is not None)
        )
        if mit_bedeutung and hybrid is None:
            from insight_search.vektor import suche as vektorsuche

            mit_bedeutung = vektorsuche.aktiv(body_ids if body_ids is not None else ([body_id] if body_id else None))
        bedeutung = self._bedeutung(query, body_id, body_ids, weights, date_from, date_to) if mit_bedeutung else []
        groups = self._groups(ranked, indexes, weights, sort, bedeutung)
        if kinds is not None:
            groups = [group for group in groups if group["kind"] in kinds]
        page_groups = groups[(page - 1) * page_size : want]
        has_more = len(groups) > want or any(
            index in ranked.truncated and weights.get(index, 0) > 0 for index in indexes
        )
        if file_paper_filter is not None:
            counts = {
                "vorgaenge": sum(1 for g in groups if g["kind"] == "paper"),
                # Unterlagen ohne Vorgang mit passender abgeleiteter Art (unter ihrer Sitzung gruppiert)
                "unterlagen": sum(1 for g in groups if g["kind"] in ("meeting", "file")),
                "meetings": ranked.totals_by_index.get(INDEX_MEETINGS, 0),
                "persons": ranked.totals_by_index.get(INDEX_PERSONS, 0),
                "organizations": ranked.totals_by_index.get(INDEX_ORGANIZATIONS, 0),
                "approx": has_more,
            }
        else:
            counts = self._group_counts(ranked)
            nur_bedeutung = [g for g in groups if g.get("nur_bedeutung")]
            if nur_bedeutung:
                # Treffer nur nach Bedeutung zählt die Zahl der Wörter nicht mit: mindestens die gezeigten, „rund“
                vorgaenge = sum(1 for g in groups if g["kind"] == "paper")
                counts["vorgaenge"] = max(int(counts.get("vorgaenge") or 0), vorgaenge)
                counts["approx"] = True
        geladen = self._load_groups(page_groups, ranked.queries)
        if bedeutung:
            self._fundstellen(geladen, page_groups)
        return {
            "groups": geladen,
            "counts": counts,
            "page": page,
            "page_size": page_size,
            "pages": page + 1 if has_more else page,
            "has_more": has_more,
            "similar_spelling": ranked.similar_spelling,
            "totals_by_index": dict(ranked.totals_by_index),
        }

    def facet_counts(
        self,
        query: str,
        *,
        body_id: str | None = None,
        body_ids: list[str] | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        ranking: str | None = None,
        today: str = "now/d",
        organization_name: str | None = None,
        stand: list[str] | None = None,
    ) -> dict[str, Any]:
        """Zähler für die Filter „Art“ (Originalwerte von ``paper_type``) und „Zeitraum“.

        Jeder Filter zählt ohne sich selbst, damit die anderen Werte wählbar bleiben: „Art“ im gewählten Zeitraum,
        „Zeitraum“ ohne den gewählten Zeitraum (bis 0.15.0 im gewählten, sodass jeder andere Zeitraum 0 zeigte). Den
        Zeitraum gibt es auch je Art (``periods_by_type``), damit die Seite ihn mit der gewählten Art zählen kann, ohne
        ein zweites Mal zu fragen. Dazu die Unterlagen ohne Vorgang mit abgeleiteter Art (``search_arten``, etwa
        Anfragen, die eine Quelle nur als Tagesordnungspunkt liefert), gezählt je Tagesordnungspunkt:
        ``arten_ohne_vorgang`` im gewählten Zeitraum, ``perioden_ohne_vorgang`` je Zeitraum und Art.

        Mit derselben Mindestrelevanz wie die Liste und mit dem Gremium-Filter (``organization_name``, Work), wenn
        gesetzt. Ohne Bezug (Work): Er ordnet nur um und ändert keine Zahl. Zeitraum: letzte 12 Monate, 2 Jahre,
        5 Jahre, älter (``filters``-Aggregation auf ``date`` bzw. ``meeting_date``).
        """
        version = ranking_version(ranking)
        leer: dict[str, Any] = {
            "paper_types": {},
            "periods": {},
            "periods_by_type": {},
            "arten_ohne_vorgang": {},
            "perioden_ohne_vorgang": {},
        }
        bereich: dict[str, Any] = {
            "body_ids": body_ids,
            "ranking": version,
            "organization_name": organization_name,
            "stand": stand,
        }
        try:
            if not self.client.indices.exists(index=INDEX_PAPERS):
                return leer
            arten = {"art": {"terms": {"field": "paper_type", "size": 200}}}
            zeitraum = {"zeitraum": {**_zeitraeume("date", today), "aggs": arten}}
            vorgaenge = self._zaehlen(
                INDEX_PAPERS,
                lambda **datum: self._build_query(query, body_id, INDEX_PAPERS, **datum, **bereich),
                arten,
                zeitraum,
                version,
                query,
                date_from=date_from,
                date_to=date_to,
            )
        except Exception as e:  # ohne Zähler bleiben die Filter nutzbar
            logger.warning(f"Filterzähler nicht ermittelbar: {e}")
            return leer
        unterlagen: dict[str, Any] = {}
        try:
            if self.client.indices.exists(index=INDEX_FILES):
                art = {"art": {"terms": {"field": "art", "size": 20}, "aggs": _JE_PUNKT}}
                unterlagen = self._zaehlen(
                    INDEX_FILES,
                    lambda **datum: self._build_query(query, body_id, INDEX_FILES, **datum, **bereich),
                    art,
                    {"zeitraum": {**_zeitraeume("meeting_date", today), "aggs": art}},
                    version,
                    query,
                    date_from=date_from,
                    date_to=date_to,
                    einschraenken=_nur_ohne_vorgang,
                )
        except Exception as e:  # etwa ``art`` ohne Zuordnung als keyword: die Vorgänge zählen trotzdem
            logger.warning(f"Filterzähler der Unterlagen ohne Vorgang nicht ermittelbar: {e}")
        perioden = vorgaenge["zeitraum"]["buckets"]
        ohne_vorgang = unterlagen.get("zeitraum", {}).get("buckets", {})
        return {
            "paper_types": {b["key"]: int(b["doc_count"]) for b in vorgaenge["art"]["buckets"]},
            "periods": {k: int(v["doc_count"]) for k, v in perioden.items()},
            "periods_by_type": {
                k: {b["key"]: int(b["doc_count"]) for b in v["art"]["buckets"]} for k, v in perioden.items()
            },
            "arten_ohne_vorgang": _je_art(unterlagen.get("art", {})),
            "perioden_ohne_vorgang": {k: _je_art(v["art"]) for k, v in ohne_vorgang.items()},
        }

    def facetten(
        self,
        query: str,
        *,
        body_id: str | None = None,
        body_ids: list[str] | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        paper_type: str | list[str] | None = None,
        organization_name: str | None = None,
        stand: list[str] | None = None,
        ranking: str | None = None,
    ) -> dict[str, dict[str, int]]:
        """Zähler der Facetten „Stand“ und „Gremium“ (Suche Stufe 2, Issue #940): Vorgänge je Stand und je Gremium.

        Wie die übrigen Filter zählt jede Facette ohne sich selbst (Stand ohne den gewählten Stand, Gremium ohne das
        gewählte Gremium), mit allen anderen Filtern und derselben Mindestrelevanz wie die Liste. Ohne gewählten Stand
        und ohne Gremium in einer Abfrage. Gremien: die häufigsten ``GREMIEN_FACETTE``.
        """
        leer: dict[str, dict[str, int]] = {"stand": {}, "gremien": {}}
        version = ranking_version(ranking)
        je_stand = {"stand": {"terms": {"field": "stand", "size": 20}}}
        je_gremium = {"gremien": {"terms": {"field": "organization_names.keyword", "size": GREMIEN_FACETTE}}}

        def abfrage(*, mit_stand: bool, mit_gremium: bool) -> dict[str, Any]:
            return self._build_query(
                query,
                body_id,
                INDEX_PAPERS,
                date_from=date_from,
                date_to=date_to,
                organization_name=organization_name if mit_gremium else None,
                paper_type=paper_type,
                body_ids=body_ids,
                ranking=version,
                stand=stand if mit_stand else None,
            )

        try:
            if not self.client.indices.exists(index=INDEX_PAPERS):
                return leer
            if not stand and not organization_name:
                aggs = self._aggregieren(
                    INDEX_PAPERS, abfrage(mit_stand=True, mit_gremium=True), {**je_stand, **je_gremium}, version, query
                )
            else:
                aggs = {
                    **self._aggregieren(
                        INDEX_PAPERS, abfrage(mit_stand=False, mit_gremium=True), je_stand, version, query
                    ),
                    **self._aggregieren(
                        INDEX_PAPERS, abfrage(mit_stand=True, mit_gremium=False), je_gremium, version, query
                    ),
                }
        except Exception as e:  # ohne Zähler bleibt die Suche nutzbar, die Facetten entfallen
            logger.warning(f"Facetten nicht ermittelbar: {e}")
            return leer
        return {
            "stand": {str(b["key"]): int(b["doc_count"]) for b in aggs["stand"]["buckets"] if b["doc_count"]},
            "gremien": {str(b["key"]): int(b["doc_count"]) for b in aggs["gremien"]["buckets"] if b["doc_count"]},
        }

    def vorgaenge_im_ort(self, body_id: str, ort: str, *, limit: int = 50) -> dict[str, Any]:
        """Neueste Vorgänge mit ``ort`` im Feld ``orte`` (Abbildung 3, Ortsband über Flächen, Issue #940) und ihre
        Zahl. Ohne Antwort oder vor der Umstellung: keine (``total`` 0)."""
        leer: dict[str, Any] = {"total": 0, "hits": []}
        try:
            if not self.client.indices.exists(index=INDEX_PAPERS):
                return leer
            antwort = self.client.search(
                index=INDEX_PAPERS,
                body={
                    "query": {"bool": {"filter": [{"term": {"body_id": body_id}}, {"term": {"orte": ort}}]}},
                    "sort": [{"date": {"order": "desc", "missing": "_last"}}, {"_doc": "asc"}],
                    "size": limit,
                    "track_total_hits": True,
                    "_source": ["id", "name", "reference", "paper_type", "date"],
                },
            )
        except Exception as e:  # das Ortsband ist eine Zugabe
            logger.warning(f"Vorgänge im Stadtteil nicht ermittelbar: {e}")
            return leer
        treffer = antwort["hits"]
        hits = [
            {**(quelle := hit.get("_source") or {}), "id": quelle.get("id") or hit.get("_id")}
            for hit in treffer.get("hits") or []
        ]
        # Wie die Trefferliste: Was der Bestand als gelöscht oder zurückgenommen führt, nennt das Band nicht
        gesperrt = marked_in_bestand(INDEX_PAPERS, [str(h["id"]) for h in hits if h.get("id")])
        return {
            "total": max(0, int((treffer.get("total") or {}).get("value") or 0) - len(gesperrt)),
            "hits": [h for h in hits if str(h.get("id")) not in gesperrt],
        }

    def _zaehlen(
        self,
        index_name: str,
        abfrage: Callable[..., dict[str, Any]],
        im_zeitraum: dict[str, Any],
        je_zeitraum: dict[str, Any],
        version: str,
        query: str,
        *,
        date_from: str | None,
        date_to: str | None,
        einschraenken: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Aggregationen ``im_zeitraum`` mit dem gewählten Zeitraum, ``je_zeitraum`` ohne ihn; ohne gewählten Zeitraum
        in einer Abfrage. ``abfrage`` baut die Abfrage aus ``date_from``/``date_to``; ``einschraenken`` gilt nur für
        die Aggregation, die Mindestrelevanz kommt aus der Abfrage selbst (dieselbe Treffermenge wie die Liste)."""

        def zaehlen(es_query: dict[str, Any], aggs: dict[str, Any]) -> dict[str, Any]:
            gezaehlt = einschraenken(es_query) if einschraenken is not None else es_query
            return self._aggregieren(index_name, gezaehlt, aggs, version, query, probe=es_query)

        if not (date_from or date_to):
            return zaehlen(abfrage(), {**im_zeitraum, **je_zeitraum})
        gewaehlt = zaehlen(abfrage(date_from=date_from, date_to=date_to), im_zeitraum)
        return {**gewaehlt, **zaehlen(abfrage(), je_zeitraum)}

    def _aggregieren(
        self,
        index_name: str,
        es_query: dict[str, Any],
        aggs: dict[str, Any],
        version: str,
        query: str,
        *,
        probe: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Aggregationen mit derselben Mindestrelevanz wie die Liste (v2 mit Suchbegriff); ``probe`` ist die Abfrage,
        deren bester Treffer die Schwelle bestimmt (Standard: ``es_query``)."""
        relevanz = float(getattr(settings, "SEARCH_MIN_RELEVANCE", 0.05)) if version == "v2" and query else 0.0
        body: dict[str, Any] = {"query": es_query, "size": 0, "aggs": aggs}
        if relevanz > 0:
            antwort = self.client.search(
                index=index_name, body={"query": probe or es_query, "size": 1, "_source": False}
            )
            bester = float(antwort["hits"].get("max_score") or 0)
            if bester > 0:
                body["min_score"] = bester * relevanz
        return dict(self.client.search(index=index_name, body=body)["aggregations"])

    @staticmethod
    def _group_key(index_name: str, hit: Mapping[str, Any]) -> tuple[str, str]:
        source = hit.get("_source") or {}
        if index_name == INDEX_FILES:
            if source.get("paper_id"):
                return "paper", str(source["paper_id"])
            if source.get("meeting_id"):
                return "meeting", str(source["meeting_id"])
            return "file", str(hit["_id"])
        kind = {
            INDEX_PAPERS: "paper",
            INDEX_MEETINGS: "meeting",
            INDEX_PERSONS: "person",
            INDEX_ORGANIZATIONS: "organization",
        }
        return kind.get(index_name, index_name), str(hit["_id"])

    @staticmethod
    def _bedeutung(
        query: str,
        body_id: str | None,
        body_ids: list[str] | None,
        weights: Mapping[str, float],
        date_from: str | None,
        date_to: str | None,
    ) -> list[Any]:
        """Treffer nach Bedeutung (hybride Suche, Issue #1694); leer ohne pgvector oder Einbettungsdienst."""
        from insight_search.vektor import suche as vektorsuche

        if not vektorsuche.verfuegbar():
            return []
        # Eine leere Liste bleibt leer (etwa alle Kommunen pausiert): nie „alle Kommunen“
        kommunen = body_ids if body_ids is not None else ([body_id] if body_id else None)
        return vektorsuche.bedeutung(
            query,
            body_ids=kommunen,
            arten=vektorsuche.arten_fuer(weights),
            datum_von=date_from,
            datum_bis=date_to,
        )

    @staticmethod
    def _fundstellen(geladen: list[dict[str, Any]], page_groups: list[dict[str, Any]]) -> None:
        """
        Ausschnitt des passenden Abschnitts an Gruppen, die die Bedeutung gefunden hat (eine Abfrage je Seite für
        Dateien, eine für Tagesordnungspunkte). Ein Tagesordnungspunkt gibt seiner Sitzung den Ausschnitt
        („TOP 5: …“) und die Sprungmarke (``bedeutung_top``); betrifft er eine Eingabe aus der Einwohnerschaft oder
        einen Bauantrag, lässt das Bürgerportal die Hausnummer aus (``bedeutung_ortsschutz``, Issue #1269).
        """
        from insight_search.vektor import suche as vektorsuche

        from .ortsschutz import grund_nach_art

        treffer = {(g["kind"], g["key"]): g["bedeutung"] for g in page_groups if g.get("bedeutung") is not None}
        if not treffer:
            return
        auszuege = vektorsuche.auszuege(treffer.values())
        punkte = vektorsuche.tagesordnungspunkte(t.top_id for t in treffer.values() if t.top_id)
        for entry in geladen:
            gefunden = treffer.get((entry["kind"], entry["key"]))
            if gefunden is None:
                continue
            datei = entry.get("file") or {}
            if gefunden.datei_id and str(datei.get("id")) == gefunden.datei_id:
                entry["bedeutung_auszug"] = auszuege.get(gefunden.datei_id, "")
            punkt = punkte.get(gefunden.top_id or "")
            if punkt is not None:
                entry["bedeutung_auszug"] = vektorsuche.top_auszug(punkt)
                entry["bedeutung_top"] = gefunden.top_id
                entry["bedeutung_ortsschutz"] = any(
                    grund_nach_art(vorlage.get("paper_type"), vorlage.get("name")) for vorlage in punkt["papers"]
                ) or bool(grund_nach_art(None, punkt.get("name")))
            entry["nach_bedeutung"] = True

    def _groups(
        self,
        ranked: RankedHits,
        indexes: list[str],
        weights: Mapping[str, float],
        sort: str,
        bedeutung: list[Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Gruppen in Listenreihenfolge: Rangfusion bzw. neuester Treffer; Mitglieder je Index nach Rang.

        ``bedeutung`` (Treffer nach Bedeutung, hybride Suche) zählt in der Rangfusion wie ein weiterer Index mit dem
        Gewicht ``SUCHE_HYBRID_GEWICHT``; eine Gruppe, die nur die Bedeutung findet, bekommt die Datei des passenden
        Abschnitts als Fundstelle.
        """
        groups: dict[tuple[str, str], dict[str, Any]] = {}
        for index_name in indexes:
            weight = float(weights.get(index_name, 0.0))
            if weight <= 0:
                continue
            for rank, hit in enumerate(ranked.hits_by_index.get(index_name, []), start=1):
                kind, key = self._group_key(index_name, hit)
                group = groups.setdefault(
                    (kind, key), {"kind": kind, "key": key, "score": 0.0, "newest": None, "members": {}}
                )
                members = group["members"].setdefault(index_name, [])
                if not members:  # bester Platz dieses Index
                    group["score"] += weight / (RRF_K + rank)
                members.append(str(hit["_id"]))
                datum = (hit.get("sort") or [None])[0]
                if isinstance(datum, int | float) and (group["newest"] is None or datum > group["newest"]):
                    group["newest"] = float(datum)
        gewicht = float(getattr(settings, "SUCHE_HYBRID_GEWICHT", 1.0))
        for rank, treffer in enumerate(bedeutung or [], start=1):
            schluessel = (treffer.kind, treffer.key)
            neu = schluessel not in groups
            group = groups.setdefault(
                schluessel, {"kind": treffer.kind, "key": treffer.key, "score": 0.0, "newest": None, "members": {}}
            )
            group["score"] += gewicht / (RRF_K + rank)
            group["bedeutung"] = treffer
            group["nur_bedeutung"] = neu
            if treffer.datei_id and not group["members"].get(INDEX_FILES):
                group["members"][INDEX_FILES] = [treffer.datei_id]
        ordered = list(groups.values())
        if sort == SORT_NEWEST:
            ordered.sort(key=lambda g: (g["newest"] is None, -(g["newest"] or 0.0), -g["score"]))
        else:
            ordered.sort(key=lambda g: -g["score"])
        return ordered

    def _load_groups(
        self, page_groups: list[dict[str, Any]], queries: Mapping[str, dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Inhalte der Gruppen einer Seite: Vorgang bzw. Sitzung, bestes Dokument mit Ausschnitt, weitere Namen.

        Je Index höchstens zwei Abfragen; Vorgänge und Sitzungen werden auch geladen, wenn nur ihre Dokumente
        treffen (Filter auf die Kennungen, die Abfrage nur für die Hervorhebung).
        """
        wanted: dict[str, list[str]] = {index: [] for index in ALL_INDEXES}
        main_files: list[str] = []
        other_files: list[str] = []
        for group in page_groups:
            kind, key = group["kind"], group["key"]
            if kind == "paper":
                wanted[INDEX_PAPERS].append(key)
            elif kind == "meeting":
                wanted[INDEX_MEETINGS].append(key)
            elif kind == "person":
                wanted[INDEX_PERSONS].append(key)
            elif kind == "organization":
                wanted[INDEX_ORGANIZATIONS].append(key)
            files = group["members"].get(INDEX_FILES, [])
            if files:
                main_files.append(files[0])
                other_files += files[1:MAX_DOCS_PER_GROUP]

        docs: dict[tuple[str, str], dict[str, Any]] = {}
        excludes = {**LARGE_TEXT_FIELDS, INDEX_PAPERS: [*LARGE_TEXT_FIELDS[INDEX_PAPERS], "file_names"]}
        for index_name, ids in [*wanted.items(), (INDEX_FILES, main_files)]:
            if ids:
                docs.update(self._fetch(index_name, ids, queries.get(index_name), excludes.get(index_name, [])))
        if other_files:
            body = {"query": {"ids": {"values": other_files}}, "size": len(other_files), "_source": FILE_LABEL_FIELDS}
            try:
                hits = self.client.search(index=INDEX_FILES, body=body)["hits"]["hits"]
            except Exception as e:  # Namen weiterer Dokumente sind Beiwerk: ohne sie bleibt die Gruppe
                logger.warning(f"Weitere Dokumente nicht ladbar: {e}")
            else:
                docs.update(self._results(INDEX_FILES, hits))

        result: list[dict[str, Any]] = []
        for group in page_groups:
            kind, key = group["kind"], group["key"]
            files = group["members"].get(INDEX_FILES, [])
            entry: dict[str, Any] = {"kind": kind, "key": key}
            index_by_kind = {
                "paper": INDEX_PAPERS,
                "meeting": INDEX_MEETINGS,
                "person": INDEX_PERSONS,
                "organization": INDEX_ORGANIZATIONS,
            }
            if kind in index_by_kind:
                entry[kind] = docs.get((index_by_kind[kind], key))
            if kind == "meeting":
                entry["meeting_id"] = key
            entry["file"] = docs.get((INDEX_FILES, files[0])) if files else None
            entry["others"] = [
                docs[(INDEX_FILES, doc_id)] for doc_id in files[1:MAX_DOCS_PER_GROUP] if (INDEX_FILES, doc_id) in docs
            ]
            entry["more"] = max(0, len(files) - 1)
            # Auch eine Gruppe aus einem einzelnen Dokument (``kind`` „file“) entfällt ohne ihr Dokument
            if entry.get(kind) is None and entry["file"] is None:
                continue  # zwischen den Schritten gelöscht oder im Bestand markiert
            result.append(entry)
        return result

    def _fetch(
        self, index_name: str, ids: list[str], query: dict[str, Any] | None, excludes: list[str]
    ) -> dict[tuple[str, str], dict[str, Any]]:
        """Dokumente per Kennung, mit Hervorhebung aus ``query``; scheitert sie, ohne Hervorhebung."""
        es_query: dict[str, Any] = {"bool": {"filter": [{"ids": {"values": ids}}]}}
        if query is not None:
            es_query["bool"]["should"] = [query]
        body: dict[str, Any] = {"query": es_query, "size": len(ids), "_source": {"excludes": excludes}}
        if query is not None:
            body["highlight"] = HIGHLIGHT
        try:
            hits = self.client.search(index=index_name, body=body)["hits"]["hits"]
        except Exception as e:
            logger.warning(f"Hervorhebung im Index '{index_name}' fehlgeschlagen, lade ohne: {e}")
            body.pop("highlight", None)
            try:
                hits = self.client.search(index=index_name, body=body)["hits"]["hits"]
            except Exception as e2:
                logger.error(f"Unerwarteter Fehler beim Laden der Treffer aus Index '{index_name}': {e2}")
                return {}
        return self._results(index_name, hits)

    def _results(self, index_name: str, hits: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
        """Treffer als Ergebnisse, ohne die, die der Bestand als gelöscht oder zurückgenommen führt oder nicht kennt."""
        marked = marked_in_bestand(index_name, [hit["_id"] for hit in hits])
        return {(index_name, hit["_id"]): self._to_result(hit, index_name) for hit in hits if hit["_id"] not in marked}

    def _group_counts(self, ranked: RankedHits) -> dict[str, Any]:
        """Ehrliche Zahl: Vorgänge (Vorgang oder Datei mit Vorgang) und Sitzungsunterlagen ohne Vorgang.

        Eine Abfrage über ``papers`` und ``files`` mit der Mindestrelevanz je Index; gezählt wird ein
        Laufzeitfeld (Vorgang, sonst Sitzung, sonst die Datei) per ``cardinality``. Bis
        ``GROUP_COUNT_PRECISION`` ist die Zahl praktisch genau, darüber steht „rund“.
        """
        counts: dict[str, Any] = {
            "vorgaenge": 0,
            "unterlagen": 0,
            "meetings": ranked.totals_by_index.get(INDEX_MEETINGS, 0),
            "persons": ranked.totals_by_index.get(INDEX_PERSONS, 0),
            "organizations": ranked.totals_by_index.get(INDEX_ORGANIZATIONS, 0),
            "approx": False,
        }
        parts: list[dict[str, Any]] = []
        for index_name in (INDEX_PAPERS, INDEX_FILES):
            query = ranked.queries.get(index_name)
            if query is None:
                continue
            threshold = ranked.thresholds.get(index_name, 0.0)
            inner = {"function_score": {"query": query, "min_score": threshold}} if threshold > 0 else query
            parts.append({"bool": {"filter": [_index_klausel(index_name)], "must": [inner]}})
        if not parts:
            return counts
        cardinality = {"cardinality": {"field": "gruppe", "precision_threshold": GROUP_COUNT_PRECISION}}
        body = {
            "size": 0,
            "query": {"bool": {"should": parts, "minimum_should_match": 1}},
            "runtime_mappings": {"gruppe": {"type": "keyword", "script": {"source": GROUP_KEY_SCRIPT}}},
            "aggs": {
                "vorgaenge": {
                    "filter": {
                        "bool": {
                            "should": [_index_klausel(INDEX_PAPERS), {"exists": {"field": "paper_id"}}],
                            "minimum_should_match": 1,
                        }
                    },
                    "aggs": {"n": cardinality},
                },
                "unterlagen": {
                    "filter": {
                        "bool": {
                            "filter": [_index_klausel(INDEX_FILES)],
                            "must_not": [{"exists": {"field": "paper_id"}}],
                        }
                    },
                    "aggs": {"n": cardinality},
                },
            },
        }
        indexes = ",".join(index for index in (INDEX_PAPERS, INDEX_FILES) if index in ranked.queries)
        try:
            aggs = self.client.search(index=indexes, body=body)["aggregations"]
        except Exception as e:  # ohne Zahl bleibt die Liste nutzbar; sie zeigt dann die Trefferzahl je Typ
            logger.warning(f"Gruppenzahl nicht ermittelbar: {e}")
            counts["vorgaenge"] = ranked.totals_by_index.get(INDEX_PAPERS, 0)
            return counts
        counts["vorgaenge"] = int(aggs["vorgaenge"]["n"]["value"])
        counts["unterlagen"] = int(aggs["unterlagen"]["n"]["value"])
        counts["approx"] = max(counts["vorgaenge"], counts["unterlagen"]) > GROUP_COUNT_PRECISION
        return counts

    def _name_part_is_rare(self, query: str, body_id: str | None, body_ids: list[str] | None) -> bool:
        """Ist der Namensteil eines Straßenkompositums („witzleben“ in „Witzlebenstraße“) selten genug?

        Er gilt als eigene Lesart, wenn höchstens ``SEARCH_NAME_PART_MAX_DOCS`` Vorgänge und Dateien der
        Kommune ihn enthalten und mindestens die Hälfte davon eine Schreibweise der Straße.
        """
        queries = search_ranking.name_part_count_queries(search_ranking.parse(query))
        if queries is None or self._ausgefallen():
            return False
        bare, forms = queries
        filters = self._filter_clauses(body_id, "papers", body_ids=body_ids)

        def count(clause: dict[str, Any]) -> int:
            return int(
                self.client.count(
                    index="papers,files",
                    ignore_unavailable=True,
                    query={"bool": {"must": [clause], "filter": filters}},
                )["count"]
            )

        try:
            bare_count = count(bare)
            if bare_count == 0 or bare_count > int(getattr(settings, "SEARCH_NAME_PART_MAX_DOCS", 400)):
                return False
            return count(forms) * 2 >= bare_count
        except Exception as e:  # Zählen ist nur eine Verfeinerung: ohne Antwort ohne Namensteil suchen
            logger.warning(f"Seltenheit des Namensteils nicht prüfbar: {e}")
            return False

    def _load_page_documents(
        self, page_hits: list[tuple[float, int, str, str]], queries: dict[str, dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Schritt 2: Dokumente einer Seite mit Hervorhebung laden, in der Reihenfolge der Seite.

        Scheitert die Hervorhebung (etwa an einem Feld über der Analysegrenze), lädt der Index die Treffer
        ohne Hervorhebung, statt alle Dokumente der Seite zu verwerfen.
        """
        docs: dict[tuple[str, str], dict[str, Any]] = {}
        for index_name in dict.fromkeys(eintrag[2] for eintrag in page_hits):
            ids = [eintrag[3] for eintrag in page_hits if eintrag[2] == index_name]
            body: dict[str, Any] = {
                # Dieselbe Abfrage (für die Hervorhebung), eingeschränkt auf die Treffer der Seite
                "query": {"bool": {"must": [queries[index_name]], "filter": [{"ids": {"values": ids}}]}},
                "size": len(ids),
                # Ohne Volltexte wie ``_fetch``: Ausschnitte liefert die Hervorhebung
                "_source": {"excludes": LARGE_TEXT_FIELDS.get(index_name, [])},
                "highlight": HIGHLIGHT,
            }
            try:
                result = self.client.search(index=index_name, body=body)
            except Exception as e:
                logger.warning(f"Hervorhebung im Index '{index_name}' fehlgeschlagen, lade ohne: {e}")
                body.pop("highlight")
                try:
                    result = self.client.search(index=index_name, body=body)
                except Exception as e2:
                    logger.error(f"Unerwarteter Fehler beim Laden der Treffer aus Index '{index_name}': {e2}")
                    continue
            docs.update(self._results(index_name, result["hits"]["hits"]))

        results = []
        for score, _position, index_name, doc_id in page_hits:
            doc = docs.get((index_name, doc_id))
            if doc is not None:  # zwischen beiden Schritten gelöscht oder im Bestand markiert → auslassen
                doc["_rankingScore"] = score
                results.append(doc)
        return results

    @staticmethod
    def _to_result(hit: dict[str, Any], index_name: str) -> dict[str, Any]:
        """
        Treffer als Ergebnis-Dict (Quelle, Index, Typ, Hervorhebung in ``_formatted``). Volltexte
        (``LARGE_TEXT_FIELDS``) übernimmt es nie, auch nicht aus ``_source``; in ``_formatted`` stehen von ihnen nur
        Hervorhebungsfragmente (``fragment_size``), den kurzen Anfang einer Datei trägt ``text_preview``.
        """
        gross = {feld for felder in LARGE_TEXT_FIELDS.values() for feld in felder}
        doc: dict[str, Any] = {k: v for k, v in (hit.get("_source") or {}).items() if k not in gross}
        doc["_rankingScore"] = hit.get("_score", 0)
        doc["_index"] = index_name
        if "type" not in doc:
            doc["type"] = index_name.rstrip("s")

        # Highlighting in _formatted übersetzen (Kompatibilität)
        if "highlight" in hit:
            formatted = dict(doc)
            for field_name, fragments in hit["highlight"].items():
                if fragments:
                    formatted[field_name] = fragments[0]
                elif field_name not in gross:
                    formatted[field_name] = doc.get(field_name, "")
            doc["_formatted"] = formatted
        return doc

    # Datumsfeld je Index für Zeitraum-Filter
    DATE_FIELD_BY_INDEX = DATE_FIELD_BY_INDEX

    def _build_query(
        self,
        query: str,
        body_id: str | None,
        index_name: str,
        date_from: str | None = None,
        date_to: str | None = None,
        organization_name: str | None = None,
        paper_type: str | list[str] | None = None,
        body_ids: list[str] | None = None,
        *,
        ranking: str | None = None,
        fuzzy: bool = False,
        name_part_is_rare: bool = False,
        stand: list[str] | None = None,
    ) -> dict[str, Any]:
        """Baut die Elasticsearch-Query für einen Index (v1 wie bis 10/2026, v2 nach ``search_ranking``).

        Ohne Bezug einer Organisation: Den wendet ``_index_hits`` erst nach der Mindestrelevanz an (Work).
        """
        filter_clauses = self._filter_clauses(
            body_id,
            index_name,
            date_from=date_from,
            date_to=date_to,
            organization_name=organization_name,
            paper_type=paper_type,
            body_ids=body_ids,
            stand=stand,
        )
        if ranking_version(ranking) == "v1":
            must: list[dict[str, Any]] = []
            if query:
                must.append(
                    {
                        "multi_match": {
                            "query": query,
                            "fields": self._get_search_fields(index_name),
                            "type": "best_fields",
                            "fuzziness": "AUTO",
                        }
                    }
                )
            else:
                must.append({"match_all": {}})
            return {"bool": {"must": must, "filter": filter_clauses}}

        if not query:
            text: dict[str, Any] = {"match_all": {}}
        elif fuzzy:
            text = search_ranking.fuzzy_query(query, index_name)
        else:
            text = search_ranking.text_query(query, index_name, name_part_is_rare=name_part_is_rare)
        weight = float(getattr(settings, "SEARCH_RECENCY_WEIGHT", 1.0))
        return search_ranking.with_recency({"bool": {"must": [text], "filter": filter_clauses}}, index_name, weight)

    def _filter_clauses(
        self,
        body_id: str | None,
        index_name: str,
        *,
        date_from: str | None = None,
        date_to: str | None = None,
        organization_name: str | None = None,
        paper_type: str | list[str] | None = None,
        body_ids: list[str] | None = None,
        stand: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Filter einer Suche: Kommune(n), Zeitraum, Gremium, Art, Stand (Suche Stufe 2)."""
        filter_clauses: list[dict[str, Any]] = []
        # Kommune(n)-Filter: mehrere body_ids (terms) haben Vorrang vor
        # dem einzelnen body_id (term)
        if body_ids:
            filter_clauses.append({"terms": {"body_id": [str(b) for b in body_ids]}})
        elif body_id:
            filter_clauses.append({"term": {"body_id": body_id}})
        elif body_ids is not None:
            # Eine ausdrücklich leere Liste heißt: keine Kommune ist durchsuchbar (etwa alle pausiert). Ohne Filter
            # liefe die Suche sonst über alle Kommunen im Index.
            filter_clauses.append({"terms": {"body_id": []}})

        # Zeitraum-Filter (nur bei Indexen mit Datumsfeld)
        date_field = self.DATE_FIELD_BY_INDEX.get(index_name)
        if date_field and (date_from or date_to):
            range_clause: dict[str, str] = {}
            if date_from:
                range_clause["gte"] = date_from
            if date_to:
                range_clause["lte"] = date_to
            filter_clauses.append({"range": {date_field: range_clause}})

        # Gremium-Filter: organization_names ist ein analysiertes Textfeld, daher match_phrase statt term. Mit den
        # Facetten genau der Name wie in der Facette („Rat“ ohne „Rat der Stadt“), aber nur, wo der Zielindex die
        # Abbildung 3 hat: Erst dort gibt es ``organization_names.keyword``
        if organization_name and index_name in ("papers", "meetings", "files"):
            if self._gremium_genau(index_name):
                filter_clauses.append({"term": {"organization_names.keyword": organization_name}})
            else:
                filter_clauses.append({"match_phrase": {"organization_names": organization_name}})

        # Stand des Vorgangs: Vorgänge und ihre Dokumente; Sitzungen, Personen und Gremien tragen keinen
        if stand:
            if index_name in ("papers", "files"):
                filter_clauses.append({"terms": {"stand": list(stand)}})
            else:
                filter_clauses.append({"match_none": {}})

        if paper_type and index_name == "papers":
            if isinstance(paper_type, list):
                filter_clauses.append({"terms": {"paper_type": paper_type}})
            else:
                filter_clauses.append({"term": {"paper_type": paper_type}})
        return filter_clauses

    @staticmethod
    def _get_search_fields(index_name: str) -> list[str]:
        """Gibt die durchsuchbaren Felder für einen Index zurück."""
        fields_map = {
            "papers": [
                "name^3",
                "reference^2",
                "paper_type",
                "organization_names",
                "file_contents_preview",
                "file_names",
            ],
            "meetings": ["name^3", "organization_names^2", "location_name"],
            "persons": ["name^3", "given_name^2", "family_name^2", "title"],
            "organizations": ["name^3", "short_name^2", "organization_type", "classification"],
            "files": ["name^2", "file_name", "text_content", "paper_name", "paper_reference", "organization_names"],
        }
        return fields_map.get(index_name, ["name"])

    def search_papers(
        self,
        query: str,
        body_id: str | None = None,
        filters: dict[str, Any] | None = None,
        page: int = 1,
        page_size: int = 20,
        include_files: bool = True,
    ) -> dict[str, Any]:
        """Sucht in Papers und optional deren Dateien."""
        indexes = [INDEX_PAPERS]
        if include_files:
            indexes.append(INDEX_FILES)
        return self.search_all(query=query, body_id=body_id, page=page, page_size=page_size, index_names=indexes)

    def get_stats(self) -> dict[str, Any]:
        """Gibt Statistiken für alle Indexe zurück."""
        stats = {}
        for index_name in ALL_INDEXES:
            try:
                if not self.client.indices.exists(index=index_name):
                    stats[index_name] = {"numberOfDocuments": 0, "isIndexing": False}
                    continue
                count = self.client.count(index=index_name)
                stats[index_name] = {
                    "numberOfDocuments": count["count"],
                    "isIndexing": False,
                }
            except Exception as e:
                stats[index_name] = {"error": str(e)}
        return stats


# Singleton-Instanz
_search_service: ElasticsearchService | None = None


def get_search_service() -> ElasticsearchService:
    """Gibt die Singleton-Instanz des Search-Service zurück."""
    global _search_service
    if _search_service is None:
        _search_service = ElasticsearchService()
    return _search_service


def _safe_highlight(text: str | None) -> SafeString:
    """Sanitize highlighted text: escape HTML, restore only <mark> tags."""
    if not text:
        return SafeString("")
    # Replace highlight tags with placeholders
    text = str(text).replace(HIGHLIGHT_PRE, "\x00MARK_START\x00")
    text = text.replace(HIGHLIGHT_POST, "\x00MARK_END\x00")
    # Escape all remaining HTML
    text = escape(text)
    # Restore highlight tags
    text = text.replace("\x00MARK_START\x00", HIGHLIGHT_PRE)
    return mark_safe(text.replace("\x00MARK_END\x00", HIGHLIGHT_POST))  # nur <mark> bleibt HTML


def _text(value: Any, fallback: str = "") -> SafeString:
    """Rückfallwert (Name, Aktenzeichen …) aus der Quelle: immer maskiert."""
    return escape(str(value) if value not in (None, "") else fallback)


def format_search_result(hit: dict[str, Any]) -> dict[str, Any]:
    """
    Formatiert einen Elasticsearch-Treffer für die Template-Anzeige.

    Returns:
        Dict mit type, title, subtitle, url, highlight
    """
    result_type = hit.get("type", "unknown")

    # Highlighted Felder extrahieren (falls vorhanden)
    formatted = hit.get("_formatted", {})
    highlighted_name = _safe_highlight(formatted.get("name", hit.get("name")))
    # Ausschnitte vor der Maskierung säubern (Symbolschrift, Steuerzeichen, Silbentrennung)
    highlighted_text = _safe_highlight(clean_snippet(formatted.get("text_content", "")))

    # Titel und Vorschautexte sind immer SafeString: Hervorhebungen mit <mark>, alle Rückfallwerte
    # (Aktenzeichen, Namensteile, IDs) maskiert. Das Template gibt sie ohne |safe aus.
    if result_type == "paper":
        return {
            "type": "paper",
            "title": highlighted_name or _text(hit.get("name") or hit.get("reference"), "Vorgang"),
            "subtitle": hit.get("paper_type"),
            "url": f"/insight/vorgaenge/{hit.get('id')}/",
            "reference": hit.get("reference"),
            "highlight": highlighted_text if highlighted_text else None,
        }

    if result_type == "person":
        title = highlighted_name or (_text(hit.get("name")) if hit.get("name") else None)
        if not title:
            parts = []
            if hit.get("given_name"):
                parts.append(str(hit["given_name"]))
            if hit.get("family_name"):
                parts.append(str(hit["family_name"]))
            title = _text(" ".join(parts), "Person")
        return {
            "type": "person",
            "title": title,
            "subtitle": "Person",
            "url": f"/insight/personen/{hit.get('id')}/",
        }

    if result_type == "organization":
        return {
            "type": "organization",
            "title": highlighted_name or _text(hit.get("name"), "Gremium"),
            "subtitle": hit.get("organization_type"),
            "url": f"/insight/gremien/{hit.get('id')}/",
        }

    if result_type == "meeting":
        subtitle = None
        if hit.get("start"):
            try:
                from datetime import datetime

                dt = datetime.fromisoformat(hit["start"].replace("Z", "+00:00"))
                subtitle = dt.strftime("%d.%m.%Y")
            except (ValueError, AttributeError):
                pass
        return {
            "type": "meeting",
            "title": highlighted_name or _text(hit.get("name"), "Sitzung"),
            "subtitle": subtitle,
            "url": f"/insight/termine/{hit.get('id')}/",
        }

    if result_type == "file":
        # Build enriched subtitle: V/2025/1234 · Jugendhilfeausschuss · 12.03.2026
        subtitle_parts = []
        if hit.get("paper_reference"):
            subtitle_parts.append(hit["paper_reference"])
        elif hit.get("paper_name"):
            subtitle_parts.append(hit["paper_name"])
        org_names = hit.get("organization_names")
        if org_names and isinstance(org_names, list) and org_names[0]:
            subtitle_parts.append(org_names[0])
        if hit.get("meeting_date"):
            try:
                from datetime import datetime

                dt = datetime.fromisoformat(str(hit["meeting_date"]).replace("Z", "+00:00"))
                subtitle_parts.append(dt.strftime("%d.%m.%Y"))
            except (ValueError, AttributeError):
                pass
        return {
            "type": "file",
            "title": highlighted_name or _text(hit.get("name") or hit.get("file_name"), "Datei"),
            "subtitle": " \u00b7 ".join(subtitle_parts) if subtitle_parts else None,
            "url": f"/insight/vorgaenge/{hit.get('paper_id')}/",
            # Vorschau immer \u00fcber den eigenen Datei-Proxy, nie die Adresse aus der Quelle
            "access_url": _preview_url(hit.get("id")),
            "text_preview": highlighted_text or _text(clean_snippet(hit.get("text_preview"))),
            "paper_id": hit.get("paper_id"),
            "highlight": highlighted_text if highlighted_text else None,
        }

    return {
        "type": result_type,
        "title": _text(hit.get("id"), "Unbekannt"),
        "subtitle": None,
        "url": "#",
    }


def _preview_url(file_id: Any) -> str:
    """Vorschau-URL des Datei-Proxys für eine Datei-ID aus dem Index (leer bei ungültiger ID)."""
    import uuid

    try:
        return f"/insight/dokumente/{uuid.UUID(str(file_id))}/preview/"
    except ValueError:
        return ""
