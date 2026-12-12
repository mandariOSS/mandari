# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anfragen, die eine Quelle nur als Tagesordnungspunkt liefert (ohne Vorlage), im Filter „Art“ der Suche.

Eine Kommune liefert Große und Kleine Anfragen seit 2020 nicht mehr als Vorlage, sondern als Tagesordnungspunkt ohne
Beratung mit der Anfrage als Anlage. Der Filter „Große Anfragen“ fand deshalb nur alte Vorlagen, und der Zeitraum
zählte im gewählten Zeitraum, sodass jeder andere 0 zeigte. Geprüft wird:

- ``search_arten`` leitet die Art aus dem Namen des Punkts bzw. der Datei ab, nur für Anfragen und nur in der Einzahl
  (der Sammelpunkt „Mitteilungen und Anfragen“ ist keine Anfrage).
- Der Suchindex trägt Art und Tagesordnungspunkt einer Datei ohne Vorgang, eine Datei mit Vorgang keine eigene Art.
- ``facet_counts`` zählt die Art im gewählten Zeitraum und den Zeitraum ohne ihn, dazu die Unterlagen ohne Vorgang je
  Tagesordnungspunkt.
- Die Suchseite nimmt die Unterlagen ohne Vorgang in den Filter „Art“ auf, zählt sie bei der Art derselben Klasse und im
  Zeitraum mit, und eine gewählte Art bleibt angehakt.
- Der Filter „Art“ wirkt bei Dateien schon in der Abfrage (vor der Tiefe); die Zähler der Unterlagen nehmen ihre
  Schwelle aus derselben Treffermenge wie die Liste.
- Das Abonnement baut die Unterlagen an einem umbenannten Tagesordnungspunkt neu, und der Vollbau ersetzt Dokumente
  derselben Version.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any

import pytest
from django.http import QueryDict

from insight_core.models import OParlAgendaItem, OParlBody, OParlFile, OParlMeeting, OParlPaper
from insight_core.services.search_arten import art_ohne_vorgang, klasse_der_art, klassen
from insight_core.services.search_documents import file_to_doc
from insight_core.services.search_filters import SearchQuery
from insight_core.services.search_page import build_context, raw_types
from insight_core.services.search_projection import context_file_ids
from insight_core.services.search_service import ElasticsearchService, _datei_passt
from insight_search import abonnement
from insight_search.tests.fake_es import FakeElasticsearch

# ---- Art aus dem Namen ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("namen", "art"),
    [
        (("Große Anfrage der Fraktion Grüne betreffend Radwege",), "Große Anfrage"),
        (("Grosse Anfrage zur Kita-Versorgung",), "Große Anfrage"),
        (("Kleine Anfrage: Baumschutz",), "Kleine Anfrage"),
        (("Anfrage der SPD-Fraktion zur Straßenreinigung",), "Anfrage"),
        (("Bürgeranfrage zur Buslinie 5",), "Einwohnerfrage"),
        (("2026_06_Anfrage_Radwege.pdf",), "Anfrage"),
        # Erster Name mit einer Art entscheidet: der Punkt vor der Datei
        (("Bebauungsplan Nord", "Große Anfrage.pdf"), "Große Anfrage"),
        ((None, "", "Kleine Anfrage 12.pdf"), "Kleine Anfrage"),
        # Keine Anfrage: Sammelpunkt in der Mehrzahl, Nachfrage, Antwort, Fragestunde
        (("Mitteilungen und Anfragen",), ""),
        (("Nachfrage zum Haushalt",), ""),
        (("Anfragebeantwortung",), ""),
        (("Einwohnerfragestunde",), ""),
        (("Bebauungsplan Nord", "anlage1.pdf"), ""),
    ],
)
def test_art_aus_dem_namen(namen: tuple[str | None, ...], art: str) -> None:
    assert art_ohne_vorgang(*namen) == art


def test_klasse_der_art_auch_in_der_mehrzahl() -> None:
    assert klasse_der_art("Große Anfragen") == "Große Anfrage"
    assert klasse_der_art("Kleine Anfragen") == "Kleine Anfrage"
    assert klasse_der_art("Anfrage") == "Anfrage"
    assert klasse_der_art("Magistratsvorlage") == ""
    # Nur am Anfang: „Antwort auf die Große Anfrage“ ist eine Antwort
    assert klasse_der_art("Antwort auf die Große Anfrage") == ""
    assert klassen(["Große Anfragen", "Antrag", "Kleine Anfrage"]) == {"Große Anfrage", "Kleine Anfrage"}


# ---- Suchindex --------------------------------------------------------------------------------------------------


def _punkt_mit_dateien(body: OParlBody, name: str) -> tuple[OParlAgendaItem, OParlFile, OParlFile]:
    kennung = uuid.uuid4().hex[:8]
    sitzung = OParlMeeting.objects.create(
        external_id=f"https://ris.example/meeting/{kennung}",
        body=body,
        name="Stadtverordnetenversammlung",
        start=datetime(2026, 6, 18, 16, 0, tzinfo=UTC),
    )
    punkt = OParlAgendaItem.objects.create(
        external_id=f"https://ris.example/agendaitem/{kennung}", meeting=sitzung, number="12.3", name=name
    )
    anfrage, antwort = (
        OParlFile.objects.create(
            external_id=f"https://ris.example/file/{kennung}-{teil}",
            body=body,
            meeting=sitzung,
            agenda_item=punkt,
            name=teil,
            file_name=f"{teil}.pdf",
            mime_type="application/pdf",
            text_content=f"{teil}: Text",
            text_extraction_status="completed",
        )
        for teil in ("SV-2026-0815", "Antwort")
    )
    return punkt, anfrage, antwort


@pytest.mark.django_db
def test_suchindex_traegt_art_und_punkt_der_datei_ohne_vorgang(kommune: Callable[[str], OParlBody]) -> None:
    body = kommune("Anfragestadt")
    punkt, anfrage, antwort = _punkt_mit_dateien(body, "Große Anfrage der Fraktion X betreffend Radwege")

    for datei in (anfrage, antwort):
        doc = file_to_doc(OParlFile.objects.get(pk=datei.pk))
        assert doc["art"] == "Große Anfrage"
        assert doc["agenda_item_id"] == str(punkt.pk)
        assert doc["agenda_number"] == "12.3"
        assert doc["meeting_date"].startswith("2026-06-18")


@pytest.mark.django_db
def test_suchindex_ohne_art_bei_vorgang_und_bei_sammelpunkt(kommune: Callable[[str], OParlBody]) -> None:
    body = kommune("Anfragestadt")
    _punkt, sammel, _antwort = _punkt_mit_dateien(body, "Mitteilungen und Anfragen")
    assert file_to_doc(OParlFile.objects.get(pk=sammel.pk))["art"] is None

    vorgang = OParlPaper.objects.create(
        external_id=f"https://ris.example/paper/{uuid.uuid4()}", body=body, name="Anfrage", paper_type="Große Anfragen"
    )
    datei = OParlFile.objects.create(
        external_id=f"https://ris.example/file/{uuid.uuid4()}",
        body=body,
        paper=vorgang,
        name="Große Anfrage",
        file_name="anfrage.pdf",
        mime_type="application/pdf",
    )
    doc = file_to_doc(OParlFile.objects.get(pk=datei.pk))
    # Mit Vorgang gilt dessen Art (Filter über ``papers_of_types`` und ``paper_type`` im Index), keine eigene
    assert doc["art"] is None and doc["agenda_item_id"] is None
    assert doc["paper_type"] == "Große Anfragen"


@pytest.mark.django_db
def test_umbenannter_punkt_baut_seine_unterlagen_neu(kommune: Callable[[str], OParlBody]) -> None:
    body = kommune("Anfragestadt")
    punkt, anfrage, antwort = _punkt_mit_dateien(body, "Bericht der Verwaltung")

    assert "name" in abonnement._CONTEXT_FIELDS["AgendaItem"]
    assert sorted(context_file_ids("AgendaItem", [punkt.pk])) == sorted(
        [(anfrage.pk, punkt.pk), (antwort.pk, punkt.pk)]
    )


def test_vollbau_ersetzt_dokumente_derselben_version(monkeypatch: pytest.MonkeyPatch) -> None:
    es = FakeElasticsearch()
    tally = abonnement.Tally()
    abonnement.write(es, [abonnement.Operation("files", "d1", 5, {"id": "d1"})], tally)
    monkeypatch.setattr(
        abonnement, "iter_all_documents", lambda index, kommunen, **_: iter([{"id": "d1", "art": "Anfrage"}])
    )

    # Ein Vollbau mit derselben Folgenummer (keine Ereignisse seit dem letzten) schreibt trotzdem
    vollbau = abonnement.vollbau(es, "files", [], 5, shadow=False)

    assert vollbau.indexed == 1 and vollbau.stale == 0
    assert es.indizes["files"].docs["d1"].source["art"] == "Anfrage"
    # Ein Ereignis derselben Folgenummer (nachgespielt) verliert weiter
    abonnement.write(es, [abonnement.Operation("files", "d1", 5, {"id": "d1"})], tally)
    assert tally.stale == 1 and es.indizes["files"].docs["d1"].source["art"] == "Anfrage"


# ---- Filterzähler -----------------------------------------------------------------------------------------------


class _Zaehlindex:
    """Elasticsearch, das Abfragen festhält und feste Aggregationen liefert."""

    def __init__(self) -> None:
        self.abfragen: list[tuple[str, dict[str, Any]]] = []
        self.proben: list[tuple[str, dict[str, Any]]] = []
        self.indices = self

    def exists(self, index: str) -> bool:
        return True

    def search(self, index: str, body: dict[str, Any]) -> dict[str, Any]:
        if body.get("size") == 1:
            self.proben.append((index, body))
            return {"hits": {"max_score": 10.0, "hits": []}}
        self.abfragen.append((index, body))
        aggs: dict[str, Any] = {}
        if index == "papers":
            if "art" in body["aggs"]:
                aggs["art"] = {"buckets": [{"key": "Antrag", "doc_count": 7}]}
            if "zeitraum" in body["aggs"]:
                je = {"12m": {"Antrag": 7}, "2y": {"Antrag": 9}, "5y": {"Antrag": 20}, "older": {"Große Anfragen": 61}}
                aggs["zeitraum"] = {
                    "buckets": {
                        k: {
                            "doc_count": sum(v.values()),
                            "art": {"buckets": [{"key": a, "doc_count": n} for a, n in v.items()]},
                        }
                        for k, v in je.items()
                    }
                }
        else:
            art = {
                "buckets": [
                    {"key": "Große Anfrage", "doc_count": 9, "punkte": {"value": 4}, "ohne_punkt": {"doc_count": 1}},
                    {"key": "Anfrage", "doc_count": 0, "punkte": {"value": 0}, "ohne_punkt": {"doc_count": 0}},
                ]
            }
            if "art" in body["aggs"]:
                aggs["art"] = art
            if "zeitraum" in body["aggs"]:
                aggs["zeitraum"] = {"buckets": {k: {"doc_count": 9, "art": art} for k in ("12m", "2y", "5y")}}
                aggs["zeitraum"]["buckets"]["older"] = {"doc_count": 0, "art": {"buckets": []}}
        return {"aggregations": aggs}


def _dienst(index: _Zaehlindex) -> ElasticsearchService:
    dienst = ElasticsearchService.__new__(ElasticsearchService)
    dienst.client = index  # type: ignore[assignment]
    return dienst


def test_filterzaehler_zeitraum_ohne_gewaehlten_zeitraum(settings: Any) -> None:
    settings.SEARCH_MIN_RELEVANCE = 0.05
    index = _Zaehlindex()

    facetten = _dienst(index).facet_counts("anfragen", body_id="b1", date_from="2025-12-12", ranking="v2")

    # Je Index: Art im gewählten Zeitraum, Zeitraum ohne ihn (vorher zählte auch er im gewählten)
    papiere = [body for name, body in index.abfragen if name == "papers"]
    assert [set(body["aggs"]) for body in papiere] == [{"art"}, {"zeitraum"}]
    assert "2025-12-12" in json.dumps(papiere[0]["query"]) and "2025-12-12" not in json.dumps(papiere[1]["query"])
    assert all("min_score" in body for _name, body in index.abfragen)
    # Unterlagen: nur ohne Vorgang und mit Art
    dateien = [body for name, body in index.abfragen if name == "files"]
    assert len(dateien) == 2
    for body in dateien:
        assert body["query"]["bool"]["must_not"] == [{"exists": {"field": "paper_id"}}]
        assert body["query"]["bool"]["filter"] == [{"exists": {"field": "art"}}]
    # Die Schwelle kommt aus allen Dateitreffern, wie in der Liste
    proben = [body for name, body in index.proben if name == "files"]
    assert len(proben) == 2 and all("must_not" not in json.dumps(body["query"]) for body in proben)

    assert facetten["paper_types"] == {"Antrag": 7}
    assert facetten["periods"] == {"12m": 7, "2y": 9, "5y": 20, "older": 61}
    assert facetten["periods_by_type"]["older"] == {"Große Anfragen": 61}
    # Je Tagesordnungspunkt: vier Punkte und eine Unterlage ohne Punkt; Arten ohne Treffer entfallen
    assert facetten["arten_ohne_vorgang"] == {"Große Anfrage": 5}
    assert facetten["perioden_ohne_vorgang"]["12m"] == {"Große Anfrage": 5}
    assert facetten["perioden_ohne_vorgang"]["older"] == {}


def test_filterzaehler_ohne_zeitraum_eine_abfrage_je_index(settings: Any) -> None:
    settings.SEARCH_MIN_RELEVANCE = 0.05
    index = _Zaehlindex()

    _dienst(index).facet_counts("anfragen", body_id="b1", ranking="v2")

    assert [(name, set(body["aggs"])) for name, body in index.abfragen] == [
        ("papers", {"art", "zeitraum"}),
        ("files", {"art", "zeitraum"}),
    ]


def test_filterzaehler_der_vorgaenge_bleiben_ohne_zuordnung_der_art(settings: Any) -> None:
    settings.SEARCH_MIN_RELEVANCE = 0.05
    index = _Zaehlindex()
    suche = index.search

    def ohne_art(index: str, body: dict[str, Any]) -> dict[str, Any]:
        if index == "files" and body.get("size") == 0:
            raise RuntimeError("illegal_argument_exception: Text fields are not optimised for terms aggregations")
        return suche(index=index, body=body)

    index.search = ohne_art  # type: ignore[method-assign]

    facetten = _dienst(index).facet_counts("anfragen", body_id="b1", ranking="v2")

    assert facetten["paper_types"] == {"Antrag": 7} and facetten["arten_ohne_vorgang"] == {}


def test_artfilter_wirkt_bei_dateien_schon_in_der_abfrage(monkeypatch: pytest.MonkeyPatch) -> None:
    dienst = ElasticsearchService.__new__(ElasticsearchService)
    gebaut: dict[str, dict[str, Any]] = {}

    class AbbruchError(Exception):
        pass

    def rangfolge(index_names: list[str], build: Callable[[str, bool], dict[str, Any]], *_: Any) -> Any:
        gebaut.update({name: build(name, False) for name in index_names})
        raise AbbruchError

    monkeypatch.setattr(dienst, "_rank", rangfolge)
    monkeypatch.setattr(dienst, "_name_part_is_rare", lambda *_args: False)

    ohne_art_im_index = {
        "bool": {"filter": [{"exists": {"field": "paper_id"}}], "must_not": [{"exists": {"field": "paper_type"}}]}
    }
    with pytest.raises(AbbruchError):
        dienst.rank_hits(
            "anfragen",
            index_names=["papers", "files"],
            ranking="v2",
            paper_type=["Große Anfragen"],
            file_arten={"Große Anfrage"},
        )
    # Dateien zu Vorgängen anderer Art und Unterlagen anderer Art entfallen schon in der Abfrage
    assert gebaut["files"]["bool"]["filter"][0]["bool"]["should"] == [
        {"terms": {"paper_type": ["Große Anfragen"]}},
        ohne_art_im_index,
        {"terms": {"art": ["Große Anfrage"]}},
    ]
    # Die Vorgänge selbst filtert ``paper_type`` wie bisher, ohne die Bedingung der Dateien
    assert '{"terms": {"art"' not in json.dumps(gebaut["papers"], ensure_ascii=False)

    with pytest.raises(AbbruchError):
        dienst.rank_hits("anfragen", index_names=["files"], ranking="v2", paper_type=["Antrag"], file_arten=set())
    assert gebaut["files"]["bool"]["filter"][0]["bool"]["should"] == [
        {"terms": {"paper_type": ["Antrag"]}},
        ohne_art_im_index,
    ]

    # Ohne Art der Vorgänge (nur aus Work denkbar): jede Datei mit Vorgang
    with pytest.raises(AbbruchError):
        dienst.rank_hits("anfragen", index_names=["files"], ranking="v2", file_arten=set())
    assert gebaut["files"]["bool"]["filter"][0]["bool"]["should"] == [{"exists": {"field": "paper_id"}}]


def test_datei_ohne_vorgang_passt_nur_mit_gewaehlter_art() -> None:
    assert _datei_passt({"paper_id": "p1"}, {"p1"}, set())
    assert not _datei_passt({"paper_id": "p2"}, {"p1"}, {"Große Anfrage"})
    assert _datei_passt({"meeting_id": "m1", "art": "Große Anfrage"}, set(), {"Große Anfrage"})
    assert not _datei_passt({"meeting_id": "m1", "art": "Anfrage"}, set(), {"Große Anfrage"})
    assert not _datei_passt({"meeting_id": "m1"}, set(), {"Große Anfrage"})
    assert not _datei_passt({"meeting_id": "m1", "art": "Große Anfrage"}, set(), set())


# ---- Suchseite --------------------------------------------------------------------------------------------------


class _Suchdienst:
    """Suchdienst mit den Zählern einer Kommune, die Große Anfragen seit Jahren nur als Tagesordnungspunkt liefert."""

    def __init__(self, paper_types: dict[str, int], abgeleitet: bool = True) -> None:
        self.paper_types = paper_types
        self.abgeleitet = abgeleitet
        self.suchen: list[dict[str, Any]] = []

    def facet_counts(self, query: str, **_: Any) -> dict[str, Any]:
        if not self.abgeleitet:
            return {"paper_types": self.paper_types, "periods": {}, "periods_by_type": {}}
        return {
            "paper_types": self.paper_types,
            "periods": {"12m": 7, "2y": 9, "5y": 20, "older": 213},
            "periods_by_type": {
                "12m": {"Antrag": 7},
                "2y": {"Antrag": 9},
                "5y": {"Antrag": 20},
                "older": {"Antrag": 152, "Große Anfragen": 61},
            },
            "arten_ohne_vorgang": {"Große Anfrage": 5},
            "perioden_ohne_vorgang": {
                "12m": {"Große Anfrage": 5},
                "2y": {"Große Anfrage": 11},
                "5y": {"Große Anfrage": 30},
                "older": {},
            },
        }

    def search_grouped(self, query: str, **kwargs: Any) -> dict[str, Any]:
        self.suchen.append(kwargs)
        return {
            "groups": [],
            "counts": {"vorgaenge": 0, "unterlagen": 0, "meetings": 0},
            "totals_by_index": {},
            "similar_spelling": False,
            "has_more": False,
        }


def _kontext(dienst: _Suchdienst, abfrage: str) -> dict[str, Any]:
    params = SearchQuery.from_get(QueryDict(abfrage), portal=True)
    return build_context(dienst, params, None, ["b1"], date(2026, 12, 12))


def test_gewaehlte_art_umfasst_anfragen_ohne_vorgang() -> None:
    # Im Zeitraum gibt es keine Vorlage „Große Anfragen“, nur Tagesordnungspunkte
    dienst = _Suchdienst({"Antrag": 7})

    kontext = _kontext(dienst, "q=anfragen&period=12m&paper_type=Gro%C3%9Fe+Anfragen")

    arten = {o["value"]: o for o in kontext["art_options"]}
    # Gezählt bei der gewählten Art derselben Klasse, die angehakt bleibt
    assert arten["Große Anfragen"]["count"] == "5" and arten["Große Anfragen"]["checked"]
    assert "Große Anfrage" not in arten
    zeitraum = {o["value"]: o["count"] for o in kontext["period_options"]}
    assert zeitraum == {"": None, "12m": "5", "2y": "11", "5y": "30", "older": "61"}

    suche = dienst.suchen[0]
    assert suche["file_arten"] == {"Große Anfrage"}
    assert suche["kinds"] == {"paper", "meeting", "file"}
    # Sitzungen selbst tragen keine Art: nur gezählt
    assert suche["weights"]["meetings"] == 0.0 and suche["weights"]["papers"] == 1.0
    assert suche["paper_type"] == ["∅"]


def test_art_ohne_vorgang_erscheint_unter_der_art_der_vorgaenge() -> None:
    dienst = _Suchdienst({"Antrag": 7, "Große Anfragen": 2})

    kontext = _kontext(dienst, "q=anfragen")

    arten = {o["value"]: o["count"] for o in kontext["art_options"]}
    assert arten == {"Antrag": "7", "Große Anfragen": "7"}
    # Ohne Art zählt der Zeitraum nur die Vorgänge, wie bisher
    zeitraum = {o["value"]: o["count"] for o in kontext["period_options"]}
    assert zeitraum["12m"] == "7" and zeitraum["older"] == "213"
    suche = dienst.suchen[0]
    assert suche["file_arten"] is None and suche["kinds"] is None


@pytest.mark.parametrize("abgeleitet", [True, False])
def test_gewaehlte_bezeichnung_fasst_die_klasse_zusammen(abgeleitet: bool) -> None:
    # Gewählt ist die Einzahl der Unterlagen, im Zeitraum stehen auch Vorlagen „Große Anfragen“: eine Option
    dienst = _Suchdienst({"Antrag": 7, "Große Anfragen": 2}, abgeleitet=abgeleitet)

    kontext = _kontext(dienst, "q=anfragen&paper_type=Gro%C3%9Fe+Anfrage")

    arten = {o["value"]: o for o in kontext["art_options"]}
    assert "Große Anfragen" not in arten
    assert arten["Große Anfrage"]["checked"] and arten["Große Anfrage"]["count"] == ("7" if abgeleitet else "2")
    assert dienst.suchen[0]["paper_type"] == ["Große Anfragen"]


def test_andere_art_laesst_unterlagen_ohne_vorgang_draussen() -> None:
    dienst = _Suchdienst({"Antrag": 7})

    kontext = _kontext(dienst, "q=anfragen&paper_type=Antrag")

    suche = dienst.suchen[0]
    assert suche["kinds"] == {"paper"} and not suche["file_arten"]
    assert suche["weights"]["meetings"] == 0.6
    zeitraum = {o["value"]: o["count"] for o in kontext["period_options"]}
    assert zeitraum == {"": None, "12m": "7", "2y": "9", "5y": "20", "older": "152"}


def test_originalwerte_derselben_klasse() -> None:
    params = SearchQuery.from_get(QueryDict("q=x&paper_type=Gro%C3%9Fe+Anfrage"), portal=True)

    assert raw_types(params, {"Große Anfragen": ["Große Anfragen"], "Antrag": ["Antrag"]}) == ["Große Anfragen"]
    assert raw_types(params, {"Antrag": ["Antrag"]}) == ["∅"]
