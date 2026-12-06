# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Absicht der Eingabe (Issue #940): Gremium und Art als Filter, Jahr und Stadtteil als Gewichtung, alles sichtbar und
einzeln abwählbar.

- ``erkennen`` ist eine reine Regel über die Daten der Kommune: Filter nur, wenn danach noch ein Suchwort bleibt;
  selbst gewählte Filter und abgewählte Erkennungen (``ohne``) haben Vorrang.
- ``build_context`` (Bürgerportal, ``absicht=True``) fragt den Suchdienst mit der Eingabe ohne die Wörter erkannter
  Filter, zeigt die Erkennung über der Liste und baut Adressen aus der Anfrage (Filter des Bürgerportals unverändert).
- Die Gewichtung ordnet nur um: Faktoren im ``function_score``, Zähler ohne Gewichtung.
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest
from django.http import QueryDict

from insight_core.services import search_absicht, search_ranking
from insight_core.services.search_absicht import Stadtteil, erkennen, stadtteile_aus
from insight_core.services.search_filters import SearchQuery
from insight_core.services.search_ranking import RelationBoost

HEUTE = date(2026, 12, 6)
GREMIEN = [
    ("Ausschuss für Planung, Bauen und Wohnen", "Bauausschuss"),
    ("Bezirksvertretung Hiltrup", "BV Hiltrup"),
    ("Rat der Stadt", ""),
]
STADTTEILE = [Stadtteil("Hiltrup", ("Bezirksvertretung Hiltrup",)), Stadtteil("Gievenbeck")]


def _erkennen(eingabe: str, **kwargs: Any) -> search_absicht.Absicht:
    return erkennen(eingabe, heute=HEUTE, gremien=GREMIEN, stadtteile=STADTTEILE, eigener_name="Münster", **kwargs)


def _arten(absicht: search_absicht.Absicht) -> dict[str, tuple[str, bool]]:
    return {e.art: (e.wert, e.filter) for e in absicht.erkannt}


# --- Erkennung -----------------------------------------------------------------------------------------------------


def test_art_wird_filter_und_das_wort_entfaellt() -> None:
    absicht = _erkennen("Anträge Radweg")

    assert _arten(absicht) == {"art": ("Antrag", True)}
    assert absicht.text() == "Radweg"


def test_gremium_ueber_kurzname_mit_vollem_namen_als_filter() -> None:
    absicht = _erkennen("Radweg Bauausschuss")

    assert _arten(absicht) == {"gremium": ("Ausschuss für Planung, Bauen und Wohnen", True)}
    assert absicht.text() == "Radweg"


def test_gremium_mit_mehreren_woertern_laengste_spanne() -> None:
    absicht = _erkennen("Spielplatz Bezirksvertretung Hiltrup")

    assert _arten(absicht)["gremium"] == ("Bezirksvertretung Hiltrup", True)
    # Die Wörter des Gremiums sind belegt: „Hiltrup“ zählt dort nicht noch einmal als Stadtteil
    assert "stadtteil" not in _arten(absicht)
    assert absicht.text() == "Spielplatz"


@pytest.mark.parametrize("eingabe", ["Antrag", "Bauausschuss", "die Anträge"])
def test_ohne_suchwort_kein_filter(eingabe: str) -> None:
    absicht = _erkennen(eingabe)

    assert absicht.filter == []
    assert absicht.text() == eingabe


def test_zuletzt_erkannter_filter_geht_zuerst_zurueck() -> None:
    absicht = _erkennen("Anträge im Bauausschuss")

    # Ohne Suchwort fällt erst die Art zurück; dann ist „Anträge“ das Suchwort im Gremium
    assert _arten(absicht) == {"gremium": ("Ausschuss für Planung, Bauen und Wohnen", True)}
    assert absicht.text() == "Anträge im"


def test_art_und_gremium_zusammen() -> None:
    absicht = _erkennen("Anfragen Bauausschuss Lärmschutz")

    assert _arten(absicht) == {
        "gremium": ("Ausschuss für Planung, Bauen und Wohnen", True),
        "art": ("Anfrage", True),
    }
    assert absicht.text() == "Lärmschutz"


@pytest.mark.parametrize(("eingabe", "jahr"), [("Radweg 2024", "2024"), ("2019 Haushalt", "2019")])
def test_jahr_ist_gewichtung_und_bleibt_suchwort(eingabe: str, jahr: str) -> None:
    absicht = _erkennen(eingabe)

    assert _arten(absicht) == {"jahr": (jahr, False)}
    assert absicht.text() == eingabe


@pytest.mark.parametrize("eingabe", ["Radweg 2031", "Radweg 1850", "Radweg 20245", "Bebauungsplan 1990er"])
def test_keine_jahreszahl_ausserhalb_des_bereichs(eingabe: str) -> None:
    assert "jahr" not in _arten(_erkennen(eingabe))


def test_stadtteil_ist_gewichtung_und_bleibt_suchwort() -> None:
    absicht = _erkennen("Spielplatz Gievenbeck")

    assert _arten(absicht) == {"stadtteil": ("Gievenbeck", False)}
    assert absicht.text() == "Spielplatz Gievenbeck"


def test_name_der_kommune_ist_kein_stadtteil() -> None:
    stadtteile = [*STADTTEILE, Stadtteil("Münster")]

    absicht = erkennen("Radweg Münster", heute=HEUTE, stadtteile=stadtteile, eigener_name="Stadt Münster")

    assert absicht.erkannt == []


def test_abgewaehlt_und_selbst_gewaehlt_haben_vorrang() -> None:
    assert _arten(_erkennen("Anträge Radweg 2024", ohne=["art"])) == {"jahr": ("2024", False)}
    assert _arten(_erkennen("Anträge Radweg 2024", ohne=["jahr"])) == {"art": ("Antrag", True)}
    assert _erkennen("Anträge Radweg", art_gewaehlt=True).erkannt == []
    assert _erkennen("Radweg Bauausschuss", gremium_gewaehlt=True).erkannt == []
    assert _erkennen("Spielplatz Gievenbeck", mit_ort=False).erkannt == []


def test_woerter_ohne_eintrag_bleiben_unveraendert() -> None:
    absicht = _erkennen("Vorlage Bericht Schule")

    # „Vorlage“ und „Bericht“ stehen oft für jede Art von Vorgang: bewusst keine Erkennung
    assert absicht.erkannt == []
    assert absicht.text() == "Vorlage Bericht Schule"


def test_stadtteile_aus_ortsteilen_und_bezirksgremien() -> None:
    stadtteile = stadtteile_aus(
        ["Hiltrup", "Darmstadt", "Mitte"],
        [
            "Bezirksvertretung Hiltrup",
            "Ortsbeirat Darmstadt-Arheilgen",
            "Rat der Stadt",
            "Stadtbezirksrat  Mitte",
        ],
        "Wissenschaftsstadt Darmstadt",
    )

    je_name = {t.name: t.gremien for t in stadtteile}
    assert je_name == {
        "Hiltrup": ("Bezirksvertretung Hiltrup",),
        "Mitte": ("Stadtbezirksrat  Mitte",),
        "Darmstadt-Arheilgen": ("Ortsbeirat Darmstadt-Arheilgen",),
        "Arheilgen": ("Ortsbeirat Darmstadt-Arheilgen",),
    }


# --- Gewichtung ----------------------------------------------------------------------------------------------------


def test_gewichtung_nach_jahr_und_stadtteil_nur_als_faktor() -> None:
    boost = RelationBoost(
        year=2024,
        year_factor=1.5,
        place_names=("Hiltrup",),
        place_committees=("Bezirksvertretung Hiltrup",),
        place_factor=1.5,
    )
    innen = {"match": {"name": "radweg"}}

    abfrage = search_ranking.with_relation(innen, "papers", boost, min_score=0.2)

    score = abfrage["function_score"]
    # Die Schwelle gilt innen, ohne Faktoren: dieselbe Treffermenge wie ohne Gewichtung
    assert score["query"] == {"function_score": {"query": innen, "min_score": 0.2}}
    jahr, ort = score["functions"]
    assert jahr == {"filter": {"range": {"date": {"gte": "2024-01-01", "lt": "2025-01-01"}}}, "weight": 1.5}
    orte = ort["filter"]["bool"]["should"]
    assert {"match_phrase": {"name": {"query": "Hiltrup", "analyzer": "german_custom"}}} in orte
    assert {"match_phrase": {"organization_names": "Bezirksvertretung Hiltrup"}} in orte
    # Dateien über das Sitzungsdatum, Personen gar nicht
    dateien = search_ranking.with_relation(innen, "files", boost)["function_score"]["functions"]
    assert dateien[0]["filter"]["range"]["meeting_date"]["gte"] == "2024-01-01"
    assert search_ranking.with_relation(innen, "persons", boost) == innen


def test_ohne_faktor_keine_gewichtung() -> None:
    assert not RelationBoost(year=2024)
    assert not RelationBoost(place_names=("Hiltrup",))
    assert RelationBoost(year=2024, year_factor=1.5)


# --- Suchseite -----------------------------------------------------------------------------------------------------


class _Dienst:
    """Suchdienst, der die Aufrufe festhält (Gruppen ohne Vorgang, damit keine Datenbank nötig ist)."""

    def __init__(self, arten: dict[str, int] | None = None, treffer: bool = True) -> None:
        self.arten = {"Antrag der Fraktion": 3, "Vorlage": 5} if arten is None else arten
        self.treffer = treffer
        self.facetten: list[tuple[str, dict[str, Any]]] = []
        self.suchen: list[tuple[str, dict[str, Any]]] = []

    def facet_counts(self, query: str, **kwargs: Any) -> dict[str, Any]:
        self.facetten.append((query, kwargs))
        return {"paper_types": dict(self.arten), "periods": {}}

    def search_grouped(self, query: str, **kwargs: Any) -> dict[str, Any]:
        self.suchen.append((query, kwargs))
        gruppen = [{"kind": "person", "key": "p1", "person": {"id": "p1", "name": "Person"}, "others": []}]
        return {
            "groups": gruppen if self.treffer else [],
            "counts": {"vorgaenge": 0, "unterlagen": 0, "meetings": 0},
            "totals_by_index": {"persons": 1},
            "similar_spelling": False,
            "has_more": False,
        }


@pytest.fixture
def kommune(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    from insight_core.services import search_places

    monkeypatch.setattr(search_absicht, "daten_der_kommune", lambda body: (GREMIEN, STADTTEILE))
    monkeypatch.setattr(search_places, "detect_place", lambda body, query: None)
    return SimpleNamespace(pk="b1", slug="muenster", get_display_name=lambda: "Münster")


def _kontext(dienst: _Dienst, adresse: str, body: Any, **kwargs: Any) -> dict[str, Any]:
    from insight_core.services.search_page import build_context

    params = SearchQuery.from_get(QueryDict(adresse), portal=True)
    return build_context(dienst, params, body, None, HEUTE, absicht=kwargs.pop("absicht", True), **kwargs)


def test_suchseite_filtert_erkannte_art_und_zeigt_sie(kommune: SimpleNamespace) -> None:
    dienst = _Dienst()

    kontext = _kontext(dienst, "q=Anträge+Radweg", kommune)

    ((frage, facetten),) = dienst.facetten
    ((suche, aufruf),) = dienst.suchen
    assert frage == suche == "Radweg"
    assert aufruf["paper_type"] == ["Antrag der Fraktion"] and aufruf["kinds"] == {"paper"}
    assert "boost" not in facetten and "boost" not in aufruf
    assert kontext["erkannt"] == [
        {"label": "Art: Antrag", "url": "?q=Antr%C3%A4ge+Radweg&ohne=art", "aktion": "entfernen"}
    ]
    antrag = next(o for o in kontext["art_options"] if o["value"] == "Antrag")
    assert antrag["checked"] and antrag["url"] == "?q=Antr%C3%A4ge+Radweg&ohne=art"
    # Gewählte Filter des Bürgerportals bleiben, wie sie sind; die Adressen tragen die Eingabe
    assert kontext["active_filters"] == []
    assert kontext["next_url"] == "?q=Antr%C3%A4ge+Radweg&page=2"


def test_abgewaehlte_art_sucht_mit_dem_wort(kommune: SimpleNamespace) -> None:
    dienst = _Dienst()

    kontext = _kontext(dienst, "q=Anträge+Radweg&ohne=art", kommune)

    ((suche, aufruf),) = dienst.suchen
    assert suche == "Anträge Radweg" and aufruf["paper_type"] is None
    assert kontext["erkannt"] == []


def test_art_ohne_vorgaenge_dieser_art_filtert_nicht(kommune: SimpleNamespace) -> None:
    dienst = _Dienst(arten={"Vorlage": 5})

    kontext = _kontext(dienst, "q=Niederschrift+Radweg", kommune)

    # Erste Zählung ohne das Wort; die Art kommt nicht vor, also sucht das Wort wieder mit
    assert [frage for frage, _k in dienst.facetten] == ["Radweg", "Niederschrift Radweg"]
    ((suche, aufruf),) = dienst.suchen
    assert suche == "Niederschrift Radweg" and aufruf["paper_type"] is None
    assert kontext["erkannt"] == []


def test_gremium_als_filter_jahr_und_stadtteil_als_gewichtung(kommune: SimpleNamespace) -> None:
    dienst = _Dienst()

    kontext = _kontext(dienst, "q=Spielplatz+Hiltrup+2024+Bauausschuss", kommune)

    ((frage, facetten),) = dienst.facetten
    ((suche, aufruf),) = dienst.suchen
    assert frage == suche == "Spielplatz Hiltrup 2024"
    assert facetten["organization_name"] == aufruf["organization_name"] == "Ausschuss für Planung, Bauen und Wohnen"
    assert aufruf["boost"] == RelationBoost(
        year=2024,
        year_factor=search_absicht.JAHR_FAKTOR,
        place_names=("Hiltrup",),
        place_committees=("Bezirksvertretung Hiltrup",),
        place_factor=search_absicht.ORT_FAKTOR,
    )
    assert "boost" not in facetten
    basis = "?q=Spielplatz+Hiltrup+2024+Bauausschuss"
    assert kontext["erkannt"] == [
        {
            "label": "Gremium: Ausschuss für Planung, Bauen und Wohnen",
            "url": f"{basis}&ohne=gremium",
            "aktion": "entfernen",
        },
        {"label": "Jahr 2024 zuerst", "url": f"{basis}&ohne=jahr", "aktion": "nicht vorziehen"},
        {"label": "Stadtteil Hiltrup zuerst", "url": f"{basis}&ort=aus", "aktion": "nicht vorziehen"},
    ]


def test_ohne_treffer_fuehrt_ohne_erkannte_filter_weiter(kommune: SimpleNamespace) -> None:
    dienst = _Dienst(treffer=False)

    kontext = _kontext(dienst, "q=Anträge+Radweg", kommune)

    (_s, aufruf), (ohne, _o) = dienst.suchen
    assert aufruf["paper_type"] == ["Antrag der Fraktion"]
    assert ohne == "Anträge Radweg"
    assert kontext["without_filters_url"] == "?q=Antr%C3%A4ge+Radweg&ohne=gremium&ohne=art"


def test_ohne_schalter_und_bei_vorlagennummern_keine_erkennung(kommune: SimpleNamespace) -> None:
    dienst = _Dienst()

    kontext = _kontext(dienst, "q=Anträge+Radweg", kommune, absicht=False)

    assert dienst.suchen[0][0] == "Anträge Radweg" and kontext["erkannt"] == []
    params = SearchQuery.from_get(QueryDict("q=A/0123/2024"), portal=True)
    assert search_absicht.anwenden(params, kommune, HEUTE) is None  # type: ignore[arg-type]


def test_suche_ueber_alle_kommunen_ohne_erkennung(kommune: SimpleNamespace) -> None:
    dienst = _Dienst()

    kontext = _kontext(dienst, "q=Anträge+Radweg", None)

    assert dienst.suchen[0][0] == "Anträge Radweg" and kontext["erkannt"] == []


def test_parameter_ohne_lesen_und_schreiben() -> None:
    params = SearchQuery.from_get(QueryDict("q=x&ohne=art&ohne=jahr&ohne=unbekannt"), portal=True)

    assert params.ohne == ["art", "jahr"]
    assert params.url() == "?q=x&ohne=art&ohne=jahr"
    assert not params.has_filters


@pytest.mark.django_db
def test_vorlage_zeigt_die_erkennung(rf: Any) -> None:
    from django.template.loader import render_to_string

    params = SearchQuery.from_get(QueryDict("q=Anträge+Radweg"), portal=True)
    html = render_to_string(
        "partials/search_page.html",
        {
            "params": params,
            "query": params.query,
            "groups": [],
            "tabs": [],
            "erkannt": [{"label": "Art: Antrag", "url": "?q=x&ohne=art", "aktion": "entfernen"}],
        },
        request=rf.get("/insight/suche/"),
    )

    assert 'data-testid="suche-erkannt"' in html
    assert "Aus Ihrer Eingabe erkannt:" in html
    assert 'aria-label="Art: Antrag: entfernen"' in html and 'href="?q=x&amp;ohne=art"' in html
