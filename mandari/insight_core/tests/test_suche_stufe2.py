# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Suche Stufe 2 (Issue #940): Facetten „Stand“ und „Gremium“, Zeitraum und Person aus der Eingabe.

- Die Facetten wirken nur mit dem Schalter ``INSIGHT_SEARCH_FACETTEN`` und der Abbildung 3 hinter ``papers``. Vorher
  verwirft die Suchseite einen Stand aus der Adresse, und der Gremienfilter bleibt ``match_phrase`` wie bisher.
- Zeitraum und Person erkennt die Absicht nur mit ``INSIGHT_SEARCH_ABSICHT_ERWEITERT``: der Zeitraum als Filter, die
  Person als Gewichtung, beide sichtbar und einzeln abwählbar.
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest
from django.http import QueryDict

from insight_core.services import search_absicht, search_ranking, search_service
from insight_core.services.search_absicht import erkennen
from insight_core.services.search_filters import PERIOD_CUSTOM, SearchQuery
from insight_core.services.search_page import build_context, gremium_facette, stand_options
from insight_core.services.search_ranking import RelationBoost
from insight_core.services.search_service import ElasticsearchService, _index_klausel
from insight_search.tests.fake_es import FakeElasticsearch

HEUTE = date(2026, 12, 6)
PERSONEN = ["Anna Beispiel", "Bernd"]


def _arten(absicht: search_absicht.Absicht) -> dict[str, tuple[str, bool]]:
    return {e.art: (e.wert, e.filter) for e in absicht.erkannt}


# --- Zeitraum ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("eingabe", "wert", "von", "bis"),
    [
        ("Radweg seit 2024", "seit 2024", "2024-01-01", None),
        ("Radweg ab März 2025", "ab März 2025", "2025-03-01", None),
        ("Radweg bis 2023", "bis 2023", None, "2023-12-31"),
        ("Radweg vor 2020", "vor 2020", None, "2019-12-31"),
        ("Radweg zwischen 2022 und 2024", "2022 bis 2024", "2022-01-01", "2024-12-31"),
        ("Radweg 2022 bis 2024", "2022 bis 2024", "2022-01-01", "2024-12-31"),
        ("Radweg 2022–2024", "2022 bis 2024", "2022-01-01", "2024-12-31"),
        ("Radweg im März 2025", "März 2025", "2025-03-01", "2025-03-31"),
        ("Radweg Februar 2024", "Februar 2024", "2024-02-01", "2024-02-29"),
        ("Radweg letztes Jahr", "2025", "2025-01-01", "2025-12-31"),
        ("Radweg letzten Monat", "November 2026", "2026-11-01", "2026-11-30"),
        ("Radweg in den letzten 3 Jahren", "letzte 3 Jahre", "2023-12-06", None),
        ("Radweg dieses Jahr", "seit Januar 2026", "2026-01-01", None),
    ],
)
def test_zeitraum_als_filter(eingabe: str, wert: str, von: str | None, bis: str | None) -> None:
    absicht = erkennen(eingabe, heute=HEUTE, erweitert=True)

    zeitraum = absicht.get("zeitraum")
    assert zeitraum is not None and zeitraum.filter
    assert (zeitraum.wert, zeitraum.von, zeitraum.bis) == (wert, von, bis)
    assert absicht.text() == "Radweg"


def test_zeitraum_nur_mit_schalter_sonst_jahr_als_gewichtung() -> None:
    assert _arten(erkennen("Radweg seit 2024", heute=HEUTE)) == {"jahr": ("2024", False)}


def test_zeitraum_ohne_suchwort_und_abgewaehlt_kein_filter() -> None:
    assert "zeitraum" not in _arten(erkennen("seit 2024", heute=HEUTE, erweitert=True))
    assert "zeitraum" not in _arten(erkennen("Radweg seit 2024", heute=HEUTE, erweitert=True, ohne=["zeitraum"]))
    assert "zeitraum" not in _arten(erkennen("Radweg seit 2024", heute=HEUTE, erweitert=True, zeitraum_gewaehlt=True))


@pytest.mark.parametrize(
    "eingabe",
    ["Radweg seit 1850", "Radweg bis 2099", "Radweg zwischen 2024 und 2022", "Radweg 2024 bis 2022"],
)
def test_kein_zeitraum_ausserhalb_des_bereichs(eingabe: str) -> None:
    # Auch nicht teilweise: „bis 2022“ aus dem verworfenen Bereich „2024 bis 2022“ wäre ein falscher Filter
    assert erkennen(eingabe, heute=HEUTE, erweitert=True).get("zeitraum") is None


# --- Person --------------------------------------------------------------------------------------------------------


def test_person_ist_gewichtung_und_bleibt_suchwort() -> None:
    absicht = erkennen("Radweg Anna Beispiel", heute=HEUTE, erweitert=True, personen=PERSONEN)

    assert _arten(absicht) == {"person": ("Anna Beispiel", False)}
    assert absicht.text() == "Radweg Anna Beispiel"


def test_person_nur_mit_schalter_und_vollem_namen() -> None:
    assert erkennen("Radweg Anna Beispiel", heute=HEUTE, personen=PERSONEN).erkannt == []
    assert erkennen("Radweg Bernd", heute=HEUTE, erweitert=True, personen=PERSONEN).erkannt == []
    assert (
        erkennen("Radweg Anna Beispiel", heute=HEUTE, erweitert=True, personen=PERSONEN, ohne=["person"]).erkannt == []
    )


def test_person_gewichtet_ueber_die_phrasenfelder() -> None:
    innen = {"match": {"name": "radweg"}}
    boost = RelationBoost(person_names=("Anna Beispiel",), person_factor=1.5)

    (funktion,) = search_ranking.with_relation(innen, "papers", boost)["function_score"]["functions"]

    assert funktion["weight"] == 1.5
    phrasen = funktion["filter"]["bool"]["should"]
    assert {"match_phrase": {"name": {"query": "Anna Beispiel", "analyzer": "german_custom"}}} in phrasen
    assert not RelationBoost(person_names=("Anna Beispiel",))
    assert search_ranking.with_relation(innen, "persons", boost) == innen


# --- Anwenden auf der Suchseite ------------------------------------------------------------------------------------


@pytest.fixture
def kommune(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    from insight_core.services import search_places

    monkeypatch.setattr(search_absicht, "daten_der_kommune", lambda body: ([], []))
    monkeypatch.setattr(search_absicht, "personen_der_kommune", lambda body: PERSONEN)
    monkeypatch.setattr(search_places, "detect_place", lambda body, query: None)
    return SimpleNamespace(pk="b1", slug="muenster", get_display_name=lambda: "Münster")


def test_anwenden_zeitraum_filtert_person_gewichtet(kommune: SimpleNamespace, settings: Any) -> None:
    settings.INSIGHT_SEARCH_ABSICHT_ERWEITERT = True
    params = SearchQuery.from_get(QueryDict("q=Radweg+Anna+Beispiel+seit+2024"), portal=True)

    anwendung = search_absicht.anwenden(params, kommune, HEUTE)  # type: ignore[arg-type]

    assert anwendung is not None and anwendung.filtert
    wirksam = anwendung.params
    assert wirksam.query == "Radweg Anna Beispiel"
    assert (wirksam.period, wirksam.date_from, wirksam.date_to) == (PERIOD_CUSTOM, "2024-01-01", "")
    assert anwendung.gewichtung == RelationBoost(
        person_names=("Anna Beispiel",), person_factor=search_absicht.PERSON_FAKTOR
    )
    basis = "?q=Radweg+Anna+Beispiel+seit+2024"
    assert anwendung.hinweise == [
        {"label": "Zeitraum: seit 2024", "url": f"{basis}&ohne=zeitraum", "aktion": "entfernen"},
        {"label": "Anna Beispiel zuerst", "url": f"{basis}&ohne=person", "aktion": "nicht vorziehen"},
    ]


def test_anwenden_ohne_schalter_wie_bisher(kommune: SimpleNamespace, settings: Any) -> None:
    settings.INSIGHT_SEARCH_ABSICHT_ERWEITERT = False
    params = SearchQuery.from_get(QueryDict("q=Radweg+Anna+Beispiel+seit+2024"), portal=True)

    anwendung = search_absicht.anwenden(params, kommune, HEUTE)  # type: ignore[arg-type]

    assert anwendung is not None and not anwendung.filtert
    assert [h["label"] for h in anwendung.hinweise] == ["Jahr 2024 zuerst"]


def test_neueste_zuerst_ohne_person(kommune: SimpleNamespace, settings: Any) -> None:
    settings.INSIGHT_SEARCH_ABSICHT_ERWEITERT = True
    params = SearchQuery.from_get(QueryDict("q=Radweg+Anna+Beispiel&sort=newest"), portal=True)

    assert search_absicht.anwenden(params, kommune, HEUTE) is None  # type: ignore[arg-type]


# --- Parameter -----------------------------------------------------------------------------------------------------


def test_stand_und_gremium_im_portal_nur_mit_facetten() -> None:
    adresse = QueryDict("q=Radweg&stand=vertagt&stand=unbekannt&stand=beschlossen&gremium=Rat")

    ohne = SearchQuery.from_get(adresse, portal=True)
    mit = SearchQuery.from_get(adresse, portal=True, facetten=True)

    assert ohne.stand == [] and ohne.committee == ""
    # Nur bekannte Stände, in der Reihenfolge der Facette
    assert mit.stand == ["beschlossen", "vertagt"] and mit.committee == "Rat"
    assert mit.has_filters and mit.index_names() == ["papers", "files"]
    assert mit.url() == "?q=Radweg&stand=beschlossen&stand=vertagt&gremium=Rat"
    assert mit.without_filters().stand == []


def test_stand_optionen_mit_zaehlern_und_gewaehltem() -> None:
    params = SearchQuery(query="Radweg", stand=["vertagt"])

    optionen = stand_options(params, {"beschlossen": 3, "offen": 0})

    assert [(o["value"], o["checked"]) for o in optionen] == [("beschlossen", False), ("vertagt", True)]
    beschlossen, vertagt = optionen
    assert beschlossen["url"] == "?q=Radweg&stand=beschlossen&stand=vertagt"
    assert vertagt["url"] == "?q=Radweg" and vertagt["count"] == "0"


def test_gremium_facette_haeufigste_zuerst_und_gewaehltes() -> None:
    zaehler = {"Rat der Stadt": 5, "Bauausschuss": 7}

    optionen = gremium_facette(SearchQuery(query="Radweg", committee="Schulausschuss"), zaehler)

    assert [o["label"] for o in optionen] == ["Alle Gremien", "Schulausschuss", "Bauausschuss", "Rat der Stadt"]
    assert optionen[1]["checked"] and not optionen[0]["checked"]
    assert optionen[0]["url"] == "?q=Radweg"
    assert gremium_facette(SearchQuery(query="Radweg"), {}) == []


# --- Suchseite -----------------------------------------------------------------------------------------------------


class _Dienst:
    """Suchdienst, der die Aufrufe festhält; ``facetten_aktiv`` wie der echte Dienst nach Schalter und Abbildung."""

    def __init__(self, *, aktiv: bool) -> None:
        self.aktiv = aktiv
        self.suchen: list[dict[str, Any]] = []
        self.facetten_aufrufe: list[dict[str, Any]] = []

    def facetten_aktiv(self) -> bool:
        return self.aktiv

    def facet_counts(self, query: str, **kwargs: Any) -> dict[str, Any]:
        return {"paper_types": {}, "periods": {}}

    def facetten(self, query: str, **kwargs: Any) -> dict[str, dict[str, int]]:
        self.facetten_aufrufe.append(kwargs)
        return {"stand": {"beschlossen": 4, "offen": 2}, "gremien": {"Rat der Stadt": 6}}

    def search_grouped(self, query: str, **kwargs: Any) -> dict[str, Any]:
        self.suchen.append(kwargs)
        gruppen = [{"kind": "person", "key": "p1", "person": {"id": "p1", "name": "Person"}, "others": []}]
        return {
            "groups": gruppen,
            "counts": {"vorgaenge": 0, "unterlagen": 0, "meetings": 0},
            "totals_by_index": {"persons": 1},
            "similar_spelling": False,
            "has_more": False,
        }


def _kontext(dienst: _Dienst, adresse: str, body: Any) -> dict[str, Any]:
    params = SearchQuery.from_get(QueryDict(adresse), portal=True, facetten=True)
    return build_context(dienst, params, body, None, HEUTE)


def test_suchseite_filtert_nach_stand_und_zeigt_facetten(kommune: SimpleNamespace) -> None:
    dienst = _Dienst(aktiv=True)

    kontext = _kontext(dienst, "q=Radweg&stand=beschlossen", kommune)

    (aufruf,) = dienst.suchen
    assert aufruf["stand"] == ["beschlossen"] and aufruf["kinds"] == {"paper"}
    assert aufruf["index_names"] == ["papers", "files"]
    (gezaehlt,) = dienst.facetten_aufrufe
    assert gezaehlt["stand"] == ["beschlossen"]
    assert [(o["value"], o["checked"]) for o in kontext["stand_options"]] == [("offen", False), ("beschlossen", True)]
    assert [o["label"] for o in kontext["gremium_facette"]] == ["Alle Gremien", "Rat der Stadt"]
    assert {"label": "Stand: Beschlossen", "url": "?q=Radweg"} in kontext["active_filters"]


def test_suchseite_ohne_abbildung_3_verwirft_den_stand(kommune: SimpleNamespace) -> None:
    dienst = _Dienst(aktiv=False)

    kontext = _kontext(dienst, "q=Radweg&stand=beschlossen", kommune)

    (aufruf,) = dienst.suchen
    assert "stand" not in aufruf and dienst.facetten_aufrufe == []
    assert kontext["stand_options"] == [] and kontext["gremium_facette"] == []


# --- Suchdienst ----------------------------------------------------------------------------------------------------


@pytest.fixture
def dienst(monkeypatch: pytest.MonkeyPatch) -> ElasticsearchService:
    monkeypatch.setattr(search_service, "_abbildung_stand", {})
    service = ElasticsearchService()
    service.client = FakeElasticsearch()  # type: ignore[assignment]
    return service


def _mit_abbildung(es: FakeElasticsearch, version: int, indizes: tuple[str, ...] = ("papers", "files")) -> None:
    for index in indizes:
        if version >= 3:
            es.indices.create(index=f"{index}_v3", mappings={"_meta": {"abbildung": 3}}, aliases={index: {}})
        else:
            es.indices.create(index=index, mappings={})


@pytest.mark.parametrize(("schalter", "version", "aktiv"), [(False, 3, False), (True, 2, False), (True, 3, True)])
def test_facetten_nur_mit_schalter_und_abbildung_3(
    dienst: ElasticsearchService, settings: Any, schalter: bool, version: int, aktiv: bool
) -> None:
    settings.INSIGHT_SEARCH_FACETTEN = schalter
    _mit_abbildung(dienst.client, version)  # type: ignore[arg-type]

    assert dienst.facetten_aktiv() is aktiv


def test_gremium_genau_ueber_keyword_erst_mit_abbildung_3(dienst: ElasticsearchService, settings: Any) -> None:
    settings.INSIGHT_SEARCH_FACETTEN = True
    _mit_abbildung(dienst.client, 2)  # type: ignore[arg-type]

    vorher = dienst._filter_clauses(None, "papers", organization_name="Rat")
    assert {"match_phrase": {"organization_names": "Rat"}} in vorher

    search_service._abbildung_stand.clear()
    dienst.client = FakeElasticsearch()  # type: ignore[assignment]
    _mit_abbildung(dienst.client, 3)  # type: ignore[arg-type]
    nachher = dienst._filter_clauses(None, "papers", organization_name="Rat")
    assert {"term": {"organization_names.keyword": "Rat"}} in nachher


def test_gremium_genau_je_index_nach_dessen_abbildung(dienst: ElasticsearchService, settings: Any) -> None:
    # Mitten im Umbau (je Index umstellbar): ``papers`` schon auf der Abbildung 3, ``meetings`` und ``files`` noch nicht
    settings.INSIGHT_SEARCH_FACETTEN = True
    _mit_abbildung(dienst.client, 3, ("papers",))  # type: ignore[arg-type]
    for index in ("meetings", "files"):
        dienst.client.indices.create(index=index, mappings={})
    # Den Stand trägt ``files`` noch nicht: keine Facetten (sonst fielen beim Filter nach Stand alle Dateien heraus),
    # der Gremiumfilter von ``papers`` bleibt trotzdem genau
    assert dienst.facetten_aktiv() is False

    assert {"term": {"organization_names.keyword": "Rat"}} in dienst._filter_clauses(
        None, "papers", organization_name="Rat"
    )
    for index in ("meetings", "files"):
        klauseln = dienst._filter_clauses(None, index, organization_name="Rat")
        assert {"match_phrase": {"organization_names": "Rat"}} in klauseln, index


def test_stand_filtert_vorgaenge_und_dokumente_sonst_nichts(dienst: ElasticsearchService) -> None:
    assert {"terms": {"stand": ["beschlossen"]}} in dienst._filter_clauses(None, "papers", stand=["beschlossen"])
    assert {"terms": {"stand": ["beschlossen"]}} in dienst._filter_clauses(None, "files", stand=["beschlossen"])
    assert {"match_none": {}} in dienst._filter_clauses(None, "meetings", stand=["beschlossen"])
    assert dienst._filter_clauses(None, "papers") == []


def test_index_klausel_auch_hinter_dem_alias() -> None:
    klausel = _index_klausel("papers")

    assert {"term": {"_index": "papers"}} in klausel["bool"]["should"]
    assert {"prefix": {"_index": "papers_v"}} in klausel["bool"]["should"]
    assert klausel["bool"]["minimum_should_match"] == 1


def test_vorlage_zeigt_stand_und_gremium(rf: Any) -> None:
    from django.template.loader import render_to_string

    params = SearchQuery.from_get(QueryDict("q=Radweg&stand=beschlossen"), portal=True, facetten=True)
    html = render_to_string(
        "partials/search_page.html",
        {
            "params": params,
            "query": params.query,
            "groups": [],
            "tabs": [],
            "stand_options": stand_options(params, {"beschlossen": 4, "kenntnis": 1}),
            "gremium_facette": gremium_facette(params, {"Rat der Stadt": 6}),
        },
        request=rf.get("/insight/suche/"),
    )

    assert 'name="stand"' in html and "Zur Kenntnis genommen" in html
    assert 'name="gremium"' in html and "Alle Gremien" in html and "Rat der Stadt" in html


@pytest.mark.django_db
def test_personen_mit_unvollstaendigen_namensbestandteilen_ueber_den_ganzen_namen() -> None:
    from django.core.cache import cache

    from insight_core.models import OParlBody, OParlPerson, OParlSource
    from insight_core.tests.amt import im_amt

    quelle = OParlSource.objects.create(name="Beispiel-RIS", url="https://ris.example/oparl/system")
    body = OParlBody.objects.create(external_id="https://ris.example/oparl/body/1", source=quelle, name="Beispielstadt")

    def person(nummer: int, **felder: Any) -> None:
        im_amt(OParlPerson.objects.create(external_id=f"https://ris.example/person/{nummer}", body=body, **felder))

    person(1, name="Anna Beispiel", family_name="Beispiel")  # Vorname fehlt
    person(2, name="Dr. Bernd Muster", given_name="Bernd", family_name="Muster")  # beide Teile: haben Vorrang
    person(3, name="Clara", given_name="Clara")  # nur ein Wort: zu unsicher
    person(4, name="Anna Maria Beispiel", given_name="Anna Maria")  # zwei Vornamen, Nachname fehlt
    person(5, name="Frau Dr. Clara Muster", given_name="Clara")  # Anrede und Titel zählen nicht
    person(6, name="Beispiel, Dora", family_name="Beispiel")  # „Nachname, Vorname“
    cache.clear()

    assert search_absicht.personen_der_kommune(body) == [
        "Anna Beispiel",
        "Anna Maria Beispiel",
        "Bernd Muster",
        "Clara Muster",
        "Dora Beispiel",
    ]


@pytest.mark.parametrize(
    ("name", "erwartet"),
    [
        ("Dr. Anna Beispiel", "Anna Beispiel"),
        ("Herr Prof. Dr.-Ing. Bernd Muster", "Bernd Muster"),
        ("Dipl.-Ing. Clara Phil", "Clara Phil"),
        ("Muster, Dora", "Dora Muster"),
        ("Frau", "Frau"),
    ],
)
def test_name_ohne_titel(name: str, erwartet: str) -> None:
    assert search_absicht.name_ohne_titel(name) == erwartet
