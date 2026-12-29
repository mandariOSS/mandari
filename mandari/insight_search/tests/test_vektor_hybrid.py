# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hybride Suche (Issue #1694): Treffer nach Bedeutung in der Rangfusion der gruppierten Suche."""

from __future__ import annotations

from typing import Any

import pytest
from django.core.cache import cache
from django.test import override_settings

from insight_ai.services.chat_tools import werkzeuge
from insight_core.models import Kommunenportal, OParlBody, OParlSource
from insight_core.services import search_presentation
from insight_core.tests.test_suche_treffer import _daten, _dienst
from insight_search.vektor import suche as vektorsuche
from insight_search.vektor.suche import Treffer


@pytest.fixture
def bedeutung(monkeypatch: pytest.MonkeyPatch, settings: Any) -> list[dict[str, Any]]:
    """Hybride Suche an, Treffer nach Bedeutung fest: V7 nur über einen Abschnitt seiner Anlage f9, V2 dazu."""
    aufrufe: list[dict[str, Any]] = []

    def finden(query: str, **angaben: Any) -> list[Treffer]:
        aufrufe.append({"query": query, **angaben})
        return [
            Treffer(kind="paper", key="V7", abstand=0.2, datei_id="f9", anfang=0, ende=80),
            Treffer(kind="paper", key="V2", abstand=0.3, datei_id="f3", anfang=0, ende=50),
        ]

    settings.SUCHE_HYBRID = "aktiv"
    monkeypatch.setattr(vektorsuche, "verfuegbar", lambda: True)
    monkeypatch.setattr(vektorsuche, "bedeutung", finden)
    monkeypatch.setattr(vektorsuche, "auszuege", lambda treffer: {"f9": "Schulwegsicherung mit Tempo 30"})
    return aufrufe


def _mit_anlage_f9() -> dict[str, list[dict[str, Any]]]:
    daten = _daten()
    daten["files"].append({"id": "f9", "paper_id": "V7", "name": "Begründung"})  # ohne Wort-Treffer
    return daten


def test_ohne_schalter_nur_woerter() -> None:
    dienst, _client = _dienst(_mit_anlage_f9())

    with override_settings(SUCHE_HYBRID="aus"):
        gruppen = dienst.search_grouped("witzleben", ranking="v2")["groups"]

    assert "V7" not in [g["key"] for g in gruppen]


@pytest.mark.django_db
def test_bedeutung_ergaenzt_und_hebt_an(bedeutung: list[dict[str, Any]]) -> None:
    dienst, _client = _dienst(_mit_anlage_f9())

    ergebnis = dienst.search_grouped("witzleben", ranking="v2", body_id="K1", date_from="2026-01-01")

    schluessel = [g["key"] for g in ergebnis["groups"]]
    # V2 (Wörter: Platz 3 bei Dateien, Bedeutung: Platz 2) bleibt hinter V1 (Vorgang und Dateien) und steigt; V7 kommt
    # nur über die Bedeutung dazu und steht vor der Niederschrift S1 (nur Platz 4 bei Dateien)
    assert schluessel == ["V1", "V2", "V7", "S1"]
    neu = next(g for g in ergebnis["groups"] if g["key"] == "V7")
    assert neu["file"]["id"] == "f9"
    assert neu["bedeutung_auszug"] == "Schulwegsicherung mit Tempo 30"
    assert neu["nach_bedeutung"] is True
    # Die Zahl der Wörter zählt V7 nicht: mindestens die gezeigten Vorgänge, „rund“
    assert ergebnis["counts"]["vorgaenge"] >= 3 and ergebnis["counts"]["approx"] is True
    assert bedeutung == [
        {
            "query": "witzleben",
            "body_ids": ["K1"],
            "arten": ["vorgang", "sitzung", "top", "datei"],
            "datum_von": "2026-01-01",
            "datum_bis": None,
        }
    ]


@pytest.mark.parametrize(
    "angaben",
    [
        {"sort": "newest"},
        {"organization_name": "Rat"},
        {"paper_type": ["Antrag"]},
        {"file_paper_filter": lambda ids: ids},
    ],
)
def test_filter_ohne_gegenstueck_in_den_abschnitten_nur_woerter(
    bedeutung: list[dict[str, Any]], angaben: dict[str, Any]
) -> None:
    dienst, _client = _dienst(_mit_anlage_f9())

    gruppen = dienst.search_grouped("witzleben", ranking="v2", **angaben)["groups"]

    assert bedeutung == []
    assert "V7" not in [g["key"] for g in gruppen]


def test_reiter_bestimmt_die_arten(bedeutung: list[dict[str, Any]]) -> None:
    dienst, _client = _dienst(_mit_anlage_f9())

    dienst.search_grouped("witzleben", ranking="v2", weights={"meetings": 1.0, "files": 0.9}, kinds={"meeting"})
    dienst.search_grouped("witzleben", ranking="v2", index_names=["persons"])

    assert [a["arten"] for a in bedeutung] == [["sitzung", "top", "datei"], []]


def test_auszug_der_bedeutung_als_ausschnitt(bedeutung: list[dict[str, Any]]) -> None:
    dienst, _client = _dienst(_mit_anlage_f9())
    gruppen = dienst.search_grouped("witzleben", ranking="v2")["groups"]
    neu = next(g for g in gruppen if g["key"] == "V7")

    eintrag = search_presentation._present_entry(neu, {}, "", search_presentation.insight_link)

    assert str(eintrag["snippet"]) == "Schulwegsicherung mit Tempo 30"


def test_hybrid_fuer_messungen_erzwingen(bedeutung: list[dict[str, Any]], settings: Any) -> None:
    settings.SUCHE_HYBRID = "aus"
    dienst, _client = _dienst(_mit_anlage_f9())

    ohne = [g["key"] for g in dienst.search_grouped("witzleben", ranking="v2")["groups"]]
    mit = [g["key"] for g in dienst.search_grouped("witzleben", ranking="v2", hybrid=True)["groups"]]
    abgeschaltet = dienst.search_grouped("witzleben", ranking="v2", hybrid=False)["groups"]

    assert "V7" not in ohne and "V7" in mit
    assert "V7" not in [g["key"] for g in abgeschaltet]


def test_leere_kommunenliste_bleibt_leer(bedeutung: list[dict[str, Any]]) -> None:
    """Alle Kommunen pausiert: keine Suche über alle Kommunen, auch nicht nach Bedeutung."""
    dienst, _client = _dienst(_mit_anlage_f9())

    dienst.search_grouped("witzleben", ranking="v2", body_ids=[])

    assert [a["body_ids"] for a in bedeutung] == [[]]


def test_bedeutung_ohne_kommunen_ohne_anfrage(monkeypatch: pytest.MonkeyPatch) -> None:
    from insight_search.vektor import einbettung

    monkeypatch.setattr(einbettung, "anfrage_vektor", lambda text: pytest.fail("kein Vektor ohne Kommunen"))

    assert vektorsuche.bedeutung("Radwege", body_ids=[], arten=["vorgang"]) == []


@pytest.mark.django_db
def test_gebuchtes_portal_schaltet_die_bedeutung_nur_fuer_seine_kommune_ein(
    bedeutung: list[dict[str, Any]], settings: Any
) -> None:
    """Ohne ``SUCHE_HYBRID`` zählt das freigeschaltete Portal der Kommune (Epic #2040)."""
    settings.SUCHE_HYBRID = "aus"
    quelle = OParlSource.objects.create(name="RIS", url="https://ris.example.org/system")
    gebucht, andere = (
        OParlBody.objects.create(external_id=f"https://ris.example.org/{n}", source=quelle, name=n, slug=n)
        for n in ("beispielstadt", "nachbarstadt")
    )
    portal = Kommunenportal.objects.create(body=gebucht, aktiv=True)
    cache.clear()
    dienst, _client = _dienst(_mit_anlage_f9())

    dienst.search_grouped("witzleben", ranking="v2", body_id=str(gebucht.pk))
    dienst.search_grouped("witzleben", ranking="v2", body_id=str(andere.pk))
    dienst.search_grouped("witzleben", ranking="v2", body_ids=[str(gebucht.pk), str(andere.pk)])
    dienst.search_grouped("witzleben", ranking="v2")

    assert [a["body_ids"] for a in bedeutung] == [[str(gebucht.pk)]]
    # „Ähnliche Vorgänge“ und die Werkzeuge des KI-Assistenten folgen derselben Regel
    assert vektorsuche.aktiv([gebucht.pk]) and not vektorsuche.aktiv([andere.pk]) and not vektorsuche.aktiv()
    assert {w["function"]["name"] for w in werkzeuge([gebucht.pk])} > {w["function"]["name"] for w in werkzeuge()}

    # Der Schalter des freigeschalteten Portals gilt in beide Richtungen, ohne ein solches der der Installation; die
    # Vorschau geht beidem vor
    for angaben, mit_aus, mit_aktiv in (
        ({"suche_bedeutung": True}, True, True),
        ({"suche_bedeutung": False}, False, False),
        ({"aktiv": False}, False, True),
        ({"aktiv": False, "suche_bedeutung": False}, False, True),
    ):
        Kommunenportal.objects.filter(pk=portal.pk).update(**{"aktiv": True, "suche_bedeutung": True, **angaben})
        cache.clear()
        stand = []
        for schalter in ("aus", "aktiv"):
            settings.SUCHE_HYBRID = schalter
            stand.append(vektorsuche.aktiv([gebucht.pk]))
            assert vektorsuche.aktiv([gebucht.pk], True) and not vektorsuche.aktiv([gebucht.pk], False)
            assert vektorsuche.aktiv([gebucht.pk, andere.pk]) is (schalter == "aktiv"), "über mehrere Kommunen"
        assert stand == [mit_aus, mit_aktiv], angaben


def test_arten_fuer_reiter() -> None:
    assert vektorsuche.arten_fuer({"papers": 1.0, "files": 0.9, "meetings": 0.6}) == [
        "vorgang",
        "sitzung",
        "top",
        "datei",
    ]
    assert vektorsuche.arten_fuer({"persons": 1.0}) == []


def test_tagesordnungspunkt_findet_seine_sitzung_mit_sprungmarke(
    monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    """
    Ein Tagesordnungspunkt zählt für seine Sitzung: Sie zeigt den Punkt als Ausschnitt und springt zu ihm. Betrifft er
    eine Eingabe aus der Einwohnerschaft, lässt das Bürgerportal die Hausnummer aus (Issue #1269), Work nicht.
    """
    daten = _mit_anlage_f9()
    daten["meetings"].append({"id": "S2", "name": "Bezirksvertretung Mitte", "start": "2026-03-04T17:00:00+01:00"})
    settings.SUCHE_HYBRID = "aktiv"
    monkeypatch.setattr(vektorsuche, "verfuegbar", lambda: True)
    monkeypatch.setattr(
        vektorsuche,
        "bedeutung",
        lambda query, **angaben: [Treffer("meeting", "S2", 0.2, None, 0, 0, top_id="T5")],
    )
    monkeypatch.setattr(vektorsuche, "auszuege", lambda treffer: {})
    gefragt: list[list[str]] = []

    def punkte(kennungen: Any) -> dict[str, Any]:
        gefragt.append(list(kennungen))
        return {"T5": {"number": "5", "name": "Einwohnerantrag: Parkverbot am Musterweg 12", "papers": []}}

    monkeypatch.setattr(vektorsuche, "tagesordnungspunkte", punkte)
    dienst, _client = _dienst(daten)

    gruppen = dienst.search_grouped("witzleben", ranking="v2")["groups"]

    sitzung = next(g for g in gruppen if g["key"] == "S2")
    assert gefragt == [["T5"]]
    assert sitzung["kind"] == "meeting" and sitzung["nach_bedeutung"] is True
    assert sitzung["bedeutung_auszug"] == "TOP 5: Einwohnerantrag: Parkverbot am Musterweg 12"
    assert sitzung["bedeutung_top"] == "T5" and sitzung["bedeutung_ortsschutz"] is True
    work = search_presentation._present_entry(sitzung, {}, "", lambda art, pk: f"/work/x/{art}/{pk}/")
    assert work["url"] == "/work/x/sitzung/S2/#top-T5"
    assert str(work["snippet"]) == "TOP 5: Einwohnerantrag: Parkverbot am Musterweg 12"
    portal = search_presentation._present_entry(sitzung, {}, "", search_presentation.insight_link)
    search_presentation._ohne_hausnummer(sitzung, portal)
    assert portal["url"] == "/insight/termine/S2/#top-T5"
    assert "12" not in str(portal["snippet"]) and "Musterweg [Hausnummer ausgelassen]" in str(portal["snippet"])


def test_treffer_eines_tagesordnungspunkts_gehoert_zur_sitzung() -> None:
    import uuid

    from insight_search.vektor import speicher

    sitzung, vorgang, punkt = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    fund = speicher.Fund(1, "top", punkt, vorgang, sitzung, 0, 0, 0.2)

    assert vektorsuche._gruppe(fund) == ("meeting", str(sitzung))
