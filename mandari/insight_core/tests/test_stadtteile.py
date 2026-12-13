# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Stadtteile über Flächen (Issue #940, Suche Stufe 2, „Ortsband über Flächen“).

- Import: Ringe aus den Wegen einer Relation, Flächen aus der Overpass-Antwort, Befehl ``import_stadtteile``.
- Feld ``orte`` der Abbildung 3: Stadtteile aus den Orten eines Vorgangs, in der Schreibweise des Ortsteils.
- Ereignis ``ris.paper.located`` nur in Kommunen mit Flächen; das Abonnement baut damit nur den Vorgang, nur mit
  der Abbildung 3.
- Ortsband: Stadtteil aus der Anfrage, neueste Vorgänge aus dem Suchindex; nur mit Schalter und Abbildung 3.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import date
from io import StringIO
from types import SimpleNamespace
from typing import Any

import pytest
from django.core.management import call_command
from django.http import QueryDict
from django.template.loader import render_to_string

from apps.events.models import Event
from apps.events.tests.hilfen import nummeriert
from insight_core.models import OParlBody, OParlPaper, PaperLocation, Stadtteilflaeche
from insight_core.services import search_absicht, search_page, search_places, stadtteile
from insight_core.services.paper_locations import sync_paper_locations
from insight_core.services.search_absicht import Stadtteil
from insight_core.services.search_filters import SearchQuery
from insight_core.services.search_projection import iter_documents
from insight_core.services.search_ranking import RelationBoost, _relation_functions
from insight_core.services.search_zusatz import mit_flaechen
from insight_core.tests.conftest import CENTER_LAT, CENTER_LON
from insight_search import abonnement

HEUTE = date(2026, 12, 12)


@pytest.fixture(autouse=True)
def _ohne_zwischenspeicher() -> Iterator[None]:
    stadtteile.cache_leeren()
    yield
    stadtteile.cache_leeren()


def _quadrat(lat: float, lon: float, halb: float) -> list[tuple[float, float]]:
    """Geschlossener Ring (Länge, Breite) um einen Punkt."""
    return [
        (lon - halb, lat - halb),
        (lon + halb, lat - halb),
        (lon + halb, lat + halb),
        (lon - halb, lat + halb),
        (lon - halb, lat - halb),
    ]


def _geom(punkte: list[tuple[float, float]]) -> list[dict[str, float]]:
    return [{"lat": lat, "lon": lon} for lon, lat in punkte]


def _flaeche(
    body: OParlBody, name: str, halb: float = 0.01, *, lat: float = CENTER_LAT, lon: float = CENTER_LON
) -> Any:
    (felder,) = stadtteile.flaechen_aus_overpass(
        [
            {
                "type": "way",
                "id": abs(hash(name)) % 10**9,
                "tags": {"name": name},
                "geometry": _geom(_quadrat(lat, lon, halb)),
            }
        ]
    )
    return Stadtteilflaeche.objects.create(body=body, **felder)


def _vorgang(body: OParlBody, name: str, orte: list[tuple[float, float]], **felder: Any) -> OParlPaper:
    paper = OParlPaper.objects.create(
        external_id=f"https://ris.beispielstadt.example/oparl/papers/{uuid.uuid4()}",
        body=body,
        name=name,
        reference=f"V/{uuid.uuid4().hex[:6]}",
        paper_type="Vorlagen",
        date=felder.pop("datum", date(2026, 11, 1)),
        **felder,
    )
    for lat, lon in orte:
        PaperLocation.objects.create(paper=paper, body=body, name=name, latitude=lat, longitude=lon)
    return paper


# --- Import ----------------------------------------------------------------------------------------------------------


def test_ringe_aus_wegen_einer_relation() -> None:
    a, b, c, d = (0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)

    ringe = stadtteile.ringe_zusammensetzen([[a, b], [c, b], [c, d, a], [(5.0, 5.0), (6.0, 6.0)]])

    assert ringe == [[a, b, c, d, a]]  # der zweite Weg rückwärts angehängt, der lose Weg entfällt


def test_flaechen_aus_overpass_mit_loch_und_ohne_unbrauchbare() -> None:
    aussen = _quadrat(CENTER_LAT, CENTER_LON, 0.02)
    loch = _quadrat(CENTER_LAT, CENTER_LON, 0.005)
    elemente = [
        {
            "type": "relation",
            "id": 11,
            "tags": {"name": "Gievenbeck", "admin_level": "10", "boundary": "administrative"},
            "members": [
                {"type": "way", "role": "outer", "geometry": _geom(aussen[:3])},
                {"type": "way", "role": "outer", "geometry": _geom(aussen[2:])},
                {"type": "way", "role": "inner", "geometry": _geom(loch)},
                {"type": "node", "role": "label", "lat": CENTER_LAT, "lon": CENTER_LON},
            ],
        },
        {"type": "way", "id": 12, "tags": {"name": "Kreuzviertel", "place": "quarter"}, "geometry": _geom(loch)},
        {"type": "way", "id": 13, "tags": {"name": "Beispielstadt"}, "geometry": _geom(aussen)},  # die Kommune selbst
        {"type": "way", "id": 14, "tags": {}, "geometry": _geom(aussen)},  # ohne Namen
        {
            "type": "relation",
            "id": 15,
            "tags": {"name": "Offen"},
            "members": [{"type": "way", "geometry": _geom(aussen[:3])}],
        },
    ]

    flaechen = {f["name"]: f for f in stadtteile.flaechen_aus_overpass(elemente, kommune="Beispielstadt")}

    assert set(flaechen) == {"Gievenbeck", "Kreuzviertel"}
    gievenbeck = flaechen["Gievenbeck"]
    assert (gievenbeck["osm_type"], gievenbeck["osm_id"], gievenbeck["admin_level"]) == ("relation", 11, 10)
    assert len(gievenbeck["geometry"]["coordinates"]) == 2  # Außenring und Loch
    assert gievenbeck["min_lat"] == pytest.approx(CENTER_LAT - 0.02)
    assert flaechen["Kreuzviertel"]["art"] == "quarter" and flaechen["Kreuzviertel"]["admin_level"] is None


@pytest.mark.django_db
def test_import_befehl_legt_an_aktualisiert_und_entfernt(geo_body: OParlBody, monkeypatch: pytest.MonkeyPatch) -> None:
    from insight_core.management.commands import import_stadtteile

    antworten: list[list[dict[str, Any]] | None] = []
    abfragen: list[str] = []

    def overpass(abfrage: str, timeout: int, log: Any = None, **optionen: Any) -> list[dict[str, Any]] | None:
        assert optionen == {"nur_vollstaendig": True}
        abfragen.append(abfrage)
        return antworten.pop(0)

    monkeypatch.setattr(import_stadtteile, "run_overpass", overpass)
    weg = {"type": "way", "tags": {"place": "suburb"}, "geometry": _geom(_quadrat(CENTER_LAT, CENTER_LON, 0.01))}
    antworten += [
        [{**weg, "id": 1, "tags": {"name": "Alt", "place": "suburb"}}, {**weg, "id": 2, "tags": {"name": "Mitte"}}],
        [{**weg, "id": 2, "tags": {"name": "Zentrum"}}, {**weg, "id": 3, "tags": {"name": "Neu"}}],
        [],
        [{**weg, "id": 4, "tags": {"name": "Probe"}}],
    ]
    ausgabe = StringIO()

    call_command("import_stadtteile", "--body", "beispielstadt", stdout=ausgabe)
    call_command("import_stadtteile", "--body", "beispielstadt", stdout=ausgabe)
    call_command("import_stadtteile", "--body", "beispielstadt", stdout=ausgabe)  # leere Antwort: Bestand bleibt
    call_command("import_stadtteile", "--body", "beispielstadt", "--probelauf", stdout=ausgabe)

    assert sorted(Stadtteilflaeche.objects.values_list("osm_id", "name")) == [(2, "Zentrum"), (3, "Neu")]
    assert "area(3600062591)" in abfragen[0] and 'admin_level"~"^(9|10)$"' in abfragen[0]
    assert abfragen[0].endswith("out body geom;")  # mit den Mitgliedern der Relationen
    assert "1 Flächen neu, 1 aktualisiert, 1 entfernt" in ausgabe.getvalue()
    assert "Bestand unverändert" in ausgabe.getvalue() and "Probelauf: 1 Flächen" in ausgabe.getvalue()


# --- Feld „orte“ -----------------------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_stadtteile_der_vorgaenge_aus_sichtbaren_orten(geo_body: OParlBody) -> None:
    _flaeche(geo_body, "Gievenbeck")
    _flaeche(geo_body, "Hiltrup", lat=CENTER_LAT + 0.1)
    drin = _vorgang(geo_body, "Spielplatz", [(CENTER_LAT, CENTER_LON), (CENTER_LAT + 0.1, CENTER_LON)])
    draussen = _vorgang(geo_body, "Radweg", [(CENTER_LAT + 0.05, CENTER_LON)])
    versteckt = _vorgang(geo_body, "Privat", [(CENTER_LAT, CENTER_LON)])
    PaperLocation.objects.filter(paper=versteckt).update(status=PaperLocation.STATUS_HIDDEN)
    sammel = _vorgang(geo_body, "Bericht", [(CENTER_LAT + i * 1e-4, CENTER_LON) for i in range(stadtteile.SAMMEL_ORTE)])
    fremd = SimpleNamespace(pk=uuid.uuid4(), body_id=uuid.uuid4())

    ergebnis = stadtteile.stadtteile_der_vorgaenge(
        (p.pk, p.body_id) for p in (drin, draussen, versteckt, sammel, fremd)
    )

    assert ergebnis[drin.pk] == ["Gievenbeck", "Hiltrup"]
    assert ergebnis[draussen.pk] == [] and ergebnis[versteckt.pk] == [] and ergebnis[sammel.pk] == []
    assert ergebnis[fremd.pk] == []


def test_orte_aus_flaechen_in_der_schreibweise_des_ortsteils() -> None:
    eigene = [Stadtteil("Hiltrup"), Stadtteil("Kinderhaus")]

    assert mit_flaechen(["Hiltrup"], ["HILTRUP", "Gievenbeck"], eigene) == ["Gievenbeck", "Hiltrup"]
    assert mit_flaechen(["Kinderhaus"], [], eigene) == ["Kinderhaus"]


@pytest.mark.django_db
def test_feld_orte_nur_in_abbildung_3(geo_body: OParlBody, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search_absicht, "daten_der_kommune", lambda body: ([], [Stadtteil("Gievenbeck")]))
    _flaeche(geo_body, "GIEVENBECK")
    vorgang = _vorgang(geo_body, "Neue Bänke", [(CENTER_LAT, CENTER_LON)])

    neu = dict(iter_documents("papers", [vorgang.pk], abbildung=3))[vorgang.pk]
    alt = dict(iter_documents("papers", [vorgang.pk]))[vorgang.pk]

    assert neu is not None and neu["orte"] == ["Gievenbeck"]
    assert alt is not None and "orte" not in alt


# --- Ereignis und Abonnement -----------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_ereignis_nur_in_kommunen_mit_flaechen(geo_body: OParlBody, settings: Any) -> None:
    settings.INGESTOR_EVENTS_ENABLED = True
    ohne = _vorgang(geo_body, "Radweg", [])
    ohne.locations = [{"lat": CENTER_LAT, "lon": CENTER_LON, "name": "Weg", "source": "street_match"}]
    ohne.save(update_fields=["locations"])

    sync_paper_locations(ohne)
    assert not Event.objects.filter(type="ris.paper.located").exists()

    _flaeche(geo_body, "Gievenbeck")
    stadtteile.cache_leeren()
    mit = _vorgang(geo_body, "Spielplatz", [])
    mit.locations = [{"lat": CENTER_LAT, "lon": CENTER_LON, "name": "Platz", "source": "street_match"}]
    mit.save(update_fields=["locations"])

    assert sync_paper_locations(mit).changed
    assert not sync_paper_locations(mit).changed  # unverändert: kein weiteres Ereignis

    (ereignis,) = Event.objects.filter(type="ris.paper.located")
    assert ereignis.aggregate_id == mit.pk and ereignis.visibility == "intern"
    assert ereignis.payload == {"paper": str(mit.pk)}


@pytest.mark.django_db
def test_abonnement_baut_nur_den_vorgang_und_nur_mit_abbildung_3(geo_body: OParlBody) -> None:
    vorgang = _vorgang(geo_body, "Spielplatz", [])
    ereignis = nummeriert(
        type="ris.paper.located",
        aggregate_type="Paper",
        aggregate_id=vorgang.pk,
        tenant_ref=f"source:{uuid.uuid4()}",
        body_id=geo_body.pk,
        visibility="intern",
        payload={"paper": str(vorgang.pk)},
    )

    mit, _ = abonnement.affected([ereignis], None, stand=True)
    ohne, _ = abonnement.affected([ereignis], None, stand=False)

    assert mit == {abonnement.Target("papers", vorgang.pk): ereignis.seq}
    assert ohne == {}


# --- Ortsband --------------------------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_stadtteil_in_der_anfrage(geo_body: OParlBody) -> None:
    for name in ("Gievenbeck", "Hiltrup", "Hiltrup-Ost", "Mitte"):
        _flaeche(geo_body, name)

    def erkannt(anfrage: str) -> list[str]:
        return [f.name for f in stadtteile.erkenne_stadtteil(geo_body.pk, anfrage)]

    assert erkannt("Spielplatz Gievenbeck") == ["Gievenbeck"]
    assert erkannt("radweg hiltrup ost") == ["Hiltrup-Ost"]  # der längere Name schließt den kürzeren aus
    assert erkannt("Bauen in Mitte") == []  # Allgemeinwort
    assert erkannt("Gievenbeck oder Hiltrup") == []  # nicht eindeutig
    assert erkannt("Gievenbecker Straße") == []  # nur ganze Wörter


class _Suchdienst:
    """Suchdienst mit Vorgängen je Stadtteil (Feld ``orte``) und den Aufrufen der Suchseite."""

    def __init__(self, treffer: list[dict[str, Any]]) -> None:
        self.treffer = treffer
        self.orte: list[tuple[str, str]] = []
        self.client = object()
        self.suchen: list[dict[str, Any]] = []

    def vorgaenge_im_ort(self, body_id: str, ort: str, *, limit: int = 50) -> dict[str, Any]:
        self.orte.append((body_id, ort))
        return {"total": len(self.treffer) + 7, "hits": self.treffer}

    def facet_counts(self, query: str, **kwargs: Any) -> dict[str, Any]:
        return {"paper_types": {}, "periods": {}}

    def search_grouped(self, query: str, **kwargs: Any) -> dict[str, Any]:
        self.suchen.append(kwargs)
        return {
            "groups": [],
            "counts": {"vorgaenge": 0, "unterlagen": 0, "meetings": 0},
            "totals_by_index": {},
            "similar_spelling": False,
            "has_more": False,
        }


@pytest.fixture
def gievenbeck(geo_body: OParlBody, monkeypatch: pytest.MonkeyPatch) -> _Suchdienst:
    monkeypatch.setattr(search_absicht, "daten_der_kommune", lambda body: ([], [Stadtteil("Gievenbeck")]))
    _flaeche(geo_body, "Gievenbeck")
    nennt = _vorgang(geo_body, "Spielplatz in Gievenbeck", [], datum=date(2026, 11, 3))
    liegt = _vorgang(geo_body, "Neue Bänke", [(CENTER_LAT, CENTER_LON)], datum=date(2026, 11, 2))
    bezirk = _vorgang(geo_body, "Haushalt der Bezirksvertretung", [], datum=date(2026, 11, 1))
    treffer = [
        {"id": str(p.pk), "name": p.name, "reference": p.reference, "paper_type": p.paper_type, "date": str(p.date)}
        for p in (nennt, liegt, bezirk)
    ]
    return _Suchdienst(treffer)


@pytest.mark.django_db
def test_ortsband_ueber_flaechen(geo_body: OParlBody, gievenbeck: _Suchdienst, settings: Any) -> None:
    settings.INSIGHT_SEARCH_ORTSBAND_FLAECHEN = True
    gebiet = search_places.detect_area(geo_body, "Spielplatz Gievenbeck")
    assert gebiet is not None and gebiet.name == "Gievenbeck"

    band = search_places.area_band(geo_body, gebiet, gievenbeck)

    assert band is not None and band["art"] == "stadtteil" and band["total"] == 10
    assert gievenbeck.orte == [(str(geo_body.pk), "Gievenbeck")]
    assert [(r["title"], r["grund"], r["date"]) for r in band["rows"]] == [
        ("Spielplatz in Gievenbeck", "nennt den Stadtteil", "03.11.2026"),
        ("Neue Bänke", "Ort im Stadtteil", "02.11.2026"),
        ("Haushalt der Bezirksvertretung", "im Bezirk beraten", "01.11.2026"),
    ]
    karte = band["map_data"]
    assert karte["area"]["type"] == "MultiPolygon" and karte["points"] == [[CENTER_LAT, CENTER_LON]]
    assert band["abo_url"] == "" and "radius=2000" in band["map_url"]  # Ecken der Fläche rund 1,3 km entfernt

    html = render_to_string("partials/search_ortsband.html", {"band": band, "word_only_url": "?q=x&ort=0"})
    assert "Als Stadtteil erkannt" in html and "Ort im Stadtteil" in html and "Insgesamt 10." in html
    assert "Umkreis" not in html and "benachrichtigen" not in html


@pytest.mark.django_db
def test_ortsband_fragt_in_der_schreibweise_des_index(
    geo_body: OParlBody, monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    """Fläche „Hiltrup-Ost“, Ortsteil „Hiltrup Ost“: Der Index führt den Ortsteil (``mit_flaechen``), das Band auch."""
    settings.INSIGHT_SEARCH_ORTSBAND_FLAECHEN = True
    monkeypatch.setattr(search_absicht, "daten_der_kommune", lambda body: ([], [Stadtteil("Hiltrup Ost")]))
    _flaeche(geo_body, "Hiltrup-Ost")
    gebiet = search_places.detect_area(geo_body, "Spielplatz Hiltrup-Ost")
    assert gebiet is not None and gebiet.name == "Hiltrup-Ost"
    dienst = _Suchdienst([])
    search_places.area_band(geo_body, gebiet, dienst)
    assert dienst.orte == [(str(geo_body.pk), "Hiltrup Ost")]


@pytest.mark.django_db
def test_vorgaenge_im_ort_ohne_geloeschte(geo_body: OParlBody) -> None:
    """Scheiterte das Löschen im Index, nennt das Band den gelöschten Vorgang trotzdem nicht (wie die Trefferliste)."""
    from insight_core.services.search_service import ElasticsearchService

    bleibt = _vorgang(geo_body, "Neue Bänke", [])
    weg = _vorgang(geo_body, "Alter Titel", [], deleted=True)
    antwort = {
        "hits": {
            "total": {"value": 2},
            "hits": [{"_id": str(p.pk), "_source": {"id": str(p.pk), "name": p.name}} for p in (bleibt, weg)],
        }
    }
    dienst = object.__new__(ElasticsearchService)
    dienst.client = SimpleNamespace(  # type: ignore[assignment]
        indices=SimpleNamespace(exists=lambda **_: True), search=lambda **_: antwort
    )
    ergebnis = dienst.vorgaenge_im_ort(str(geo_body.pk), "Gievenbeck")
    assert ergebnis["total"] == 1 and [h["id"] for h in ergebnis["hits"]] == [str(bleibt.pk)]


@pytest.mark.django_db
def test_ortsband_ueber_flaechen_aus_ohne_schalter(geo_body: OParlBody, gievenbeck: _Suchdienst) -> None:
    assert search_places.detect_area(geo_body, "Spielplatz Gievenbeck") is None


def _kontext(dienst: _Suchdienst, body: OParlBody, adresse: str = "q=Spielplatz Gievenbeck") -> dict[str, Any]:
    params = SearchQuery.from_get(QueryDict(adresse), portal=True, facetten=True)
    return search_page.build_context(dienst, params, body, None, HEUTE, absicht=True)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("schalter", "abbildung_3", "band"), [(True, True, True), (True, False, False), (False, True, False)]
)
def test_suchseite_zeigt_stadtteil_nur_mit_schalter_und_abbildung_3(
    geo_body: OParlBody,
    gievenbeck: _Suchdienst,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    schalter: bool,
    abbildung_3: bool,
    band: bool,
) -> None:
    settings.INSIGHT_SEARCH_ORTSBAND_FLAECHEN = schalter
    monkeypatch.setattr(search_page, "abbildung_neu", lambda service: abbildung_3)

    kontext = _kontext(gievenbeck, geo_body)

    assert (kontext["place_band"] is not None) is band
    assert kontext["place_name"] == ("Gievenbeck" if band else "")
    (aufruf,) = gievenbeck.suchen
    gewichtung = aufruf.get("boost")
    assert gewichtung is not None and gewichtung.place_orte is band


def test_gewichtung_ueber_das_feld_orte_nur_fuer_vorgaenge() -> None:
    boost = RelationBoost(place_names=("Gievenbeck",), place_factor=1.5, place_orte=True)
    ohne = RelationBoost(place_names=("Gievenbeck",), place_factor=1.5)

    def klauseln(index: str, b: RelationBoost) -> list[Any]:
        return [k for f in _relation_functions(index, b) for k in f["filter"]["bool"]["should"]]

    assert {"term": {"orte": "Gievenbeck"}} in klauseln("papers", boost)
    assert {"term": {"orte": "Gievenbeck"}} not in klauseln("files", boost)
    assert {"term": {"orte": "Gievenbeck"}} not in klauseln("papers", ohne)
