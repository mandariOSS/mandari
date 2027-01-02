# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fragen in der Suche und die Adresse der Suche je Kommune (Issue #2022).

„Wann wird der Radweg an der Hammer Straße gebaut?“ verlangte jedes Wort und fand nur lange Dokumente. Jetzt zählen die
Suchwörter, „gebaut“ ordnet nur; jede andere Eingabe bleibt unverändert. ``/insight/k/<slug>/suche/?q=…`` zeigt die
Suche einer Kommune ohne Sitzung (bisher Weiterleitung ohne Suchbegriff).
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any
from unittest.mock import patch

import pytest
from django.conf import settings
from django.contrib.sessions.models import Session
from django.http import HttpResponse
from django.test import Client, RequestFactory
from django.urls import reverse

from insight_core import portal
from insight_core.models import OParlBody, OParlPaper, OParlSource
from insight_core.services import search_frage, search_ranking
from insight_core.services.search_absicht import erkennen
from insight_core.services.search_filters import SearchQuery
from insight_core.services.search_page import ohne_leere_zaehler
from insight_core.views import search as suchseite

# --- Zerlegen ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("eingabe", "kern", "dazu"),
    [
        ("Wann wird der Radweg an der Hammer Straße gebaut?", "Radweg Hammer Straße", ("gebaut",)),
        ("Werden die Kita-Gebühren teurer?", "Kita-Gebühren", ("teurer",)),
        ("Was passiert mit dem Preußenstadion", "Preußenstadion", ()),
        ("Wird die Grundschule Gievenbeck erweitert", "Grundschule Gievenbeck", ("erweitert",)),
        ("Verpackungssteuer?!", None, ()),
        ("Radweg wird gebaut?!", "Radweg", ("gebaut",)),
        ("„Radweg wird gebaut?“", "Radweg", ("gebaut",)),
        ("Kommt die Verpackungssteuer?", "Verpackungssteuer", ()),
        ("Welche Spielplätze gibt es in Hiltrup?", "Spielplätze Hiltrup", ()),
    ],
)
def test_frage_wird_zu_suchwoertern(eingabe: str, kern: str | None, dazu: tuple[str, ...]) -> None:
    frage = search_frage.zerlegen(eingabe)

    if kern is None:
        assert frage is None, "ein einzelnes Wort ist keine Frage"
    else:
        assert frage == search_frage.Frage(kern, dazu)


@pytest.mark.parametrize(
    "eingabe",
    [
        "Radweg Hammer Straße",
        "Radweg gebaut",
        "neue Kita Gievenbeck",
        "Haushalt für 2025 und 2026",
        "V/0624/2026",
        "Was wird gebaut?",  # kein Suchwort übrig: wörtlich suchen
        "",
        "?",
    ],
)
def test_andere_eingaben_bleiben(eingabe: str) -> None:
    assert search_frage.zerlegen(eingabe) is None


def test_rangfolge_verlangt_nur_die_suchwoerter() -> None:
    frage = search_ranking.parse("Wann wird der Radweg an der Hammer Straße gebaut?")
    stichwort = search_ranking.parse("Radweg Hammer Straße")

    assert frage.alternatives == stichwort.alternatives, "dieselben Pflichtwörter wie beim Stichwort"
    assert frage.original == stichwort.original
    assert frage.optional_suffixes == [*stichwort.optional_suffixes, "gebaut"]


@pytest.mark.parametrize(
    ("eingabe", "rest", "erwartet"),
    [
        ("Anträge werden zum Radweg beschlossen", "werden zum Radweg beschlossen", "werden zum Radweg beschlossen ."),
        ("Anträge werden Straße saniert", "werden Straße saniert", "werden Straße saniert ."),
        ("Anträge Radweg", "Radweg", "Radweg"),
        ("Welche Anträge Radweg?", "Radweg?", "Radweg?"),
        ("Welche Anträge gibt es zum Radweg?", "Welche gibt es zum Radweg?", "Welche gibt es zum Radweg?"),
        ("Radweg Hiltrup gebaut im letzten Jahr?", "Radweg Hiltrup gebaut", "Radweg Hiltrup gebaut ?"),
    ],
)
def test_erkannte_filter_aendern_nicht_ob_es_eine_frage_ist(eingabe: str, rest: str, erwartet: str) -> None:
    wirksam = search_frage.rest_wie_eingabe(rest, eingabe)

    assert wirksam == erwartet
    if len(rest.split()) > 1:
        assert (search_frage.zerlegen(wirksam) is None) == (search_frage.zerlegen(eingabe) is None)


def test_abgezogener_filter_laesst_pflichtwoerter_und_reihenfolge(monkeypatch: pytest.MonkeyPatch) -> None:
    rest = "werden Straße saniert"
    wirksam = search_frage.rest_wie_eingabe(rest, f"Anträge {rest}")
    genau, unscharf = search_ranking.parse(wirksam), search_ranking.fuzzy_query(wirksam, "papers")

    assert genau.alternatives[0].text == "werden saniert", "„Straße“ bleibt ein freistehendes Grundwort ohne Pflicht"
    assert genau.optional_suffixes == ["straße"]
    # Genau wie ohne die Zerlegung von Fragen
    monkeypatch.setattr(search_frage, "zerlegen", lambda eingabe: None)
    assert genau == search_ranking.parse(rest)
    assert unscharf == search_ranking.fuzzy_query(rest, "papers")


def test_unscharfe_suche_ohne_fragewoerter() -> None:
    abfrage = json.dumps(search_ranking.fuzzy_query("Kommt die Verpackungssteuer?", "papers"), ensure_ascii=False)

    assert '"verpackungssteuer"' in abfrage
    assert "kommt" not in abfrage


def test_unscharfe_suche_nach_dem_stand_behaelt_den_bonus() -> None:
    """„Beschlossen“ ist auch bei Tippfehlern keine Pflicht, hebt aber die passenden Treffer (wie in der genauen Suche)."""
    frage = "Wurde die Verpackungsteuer beschlossen?"
    genau = search_ranking.text_query(frage, "papers")["bool"]["should"]
    unscharf = search_ranking.fuzzy_query(frage, "papers")["bool"]

    pflicht = unscharf["must"][0]["dis_max"]["queries"][0]["multi_match"]
    assert pflicht["query"] == "verpackungsteuer"
    assert unscharf["should"] == [genau[-1]] and genau[-1]["multi_match"]["query"] == "beschlossen"


def test_gremium_allein_in_einer_frage_bleibt_wortsuche() -> None:
    absicht = erkennen(
        "Was macht der Bauausschuss?", heute=date(2026, 12, 28), gremien=[("Bauausschuss", "")], stadtteile=[]
    )

    assert absicht.filter == [], "ohne weiteres Suchwort kein Filter auf das Gremium"


@pytest.mark.parametrize(
    ("zaehler", "treffer", "erwartet"),
    [
        ({"12m": 0, "older": 0}, 18, {}),
        ({"12m": 0, "older": 3}, 18, {"12m": 0, "older": 3}),
        ({"12m": 0, "older": 0}, 0, {"12m": 0, "older": 0}),
    ],
)
def test_keine_nullen_wenn_nur_dokumente_treffen(
    zaehler: dict[str, int], treffer: int, erwartet: dict[str, int]
) -> None:
    assert ohne_leere_zaehler(zaehler, treffer) == erwartet


# --- Adresse je Kommune -------------------------------------------------------------------------------


class _Suchdienst:
    """Suchdienst ohne Elasticsearch: merkt sich den Bereich der Suche, keine Treffer."""

    client = None
    facetten_aktiv = False

    def __init__(self) -> None:
        self.bereiche: list[dict[str, Any]] = []

    def facet_counts(self, query: str, **_filter: Any) -> dict[str, Any]:
        return {"paper_types": {}, "periods": {}}

    def search_grouped(self, query: str, **filter: Any) -> dict[str, Any]:
        self.bereiche.append({"query": query, "body_id": filter["body_id"], "body_ids": filter["body_ids"]})
        return {"groups": [], "counts": {}, "totals_by_index": {}, "similar_spelling": False, "has_more": False}


def _kommune(nummer: int, name: str, slug: str, **felder: Any) -> OParlBody:
    source = OParlSource.objects.create(name=f"RIS {name}", url=f"https://ris{nummer}.example.org/system")
    return OParlBody.objects.create(
        external_id=f"https://ris{nummer}.example.org/body/1", source=source, name=name, slug=slug, **felder
    )


@pytest.fixture
def nord(db: Any) -> OParlBody:
    _kommune(2, "Süd", "sued")
    return _kommune(1, "Musterstadt-Nord", "nord")


def _suche(client: Client, adresse: str, **kopf: str) -> tuple[HttpResponse, _Suchdienst]:
    dienst = _Suchdienst()
    with patch("insight_core.services.search_service.get_search_service", return_value=dienst):
        return client.get(adresse, headers=kopf), dienst  # type: ignore[return-value]


def test_suche_je_kommune_ohne_sitzung(nord: OParlBody) -> None:
    client = Client()
    sitzungen = Session.objects.count()  # Zeilen anderer Tests desselben Durchgangs können noch liegen
    antwort, dienst = _suche(client, "/insight/k/nord/suche/?q=Wann+wird+der+Radweg+gebaut%3F")
    html = antwort.content.decode()

    assert antwort.status_code == 200, "keine Weiterleitung, die den Suchbegriff verliert"
    assert dienst.bereiche[0]["body_id"] == str(nord.pk)
    assert "Gesucht nach „Radweg“" in html
    assert re.search(r'<meta name="robots" content="noindex', html)
    assert 'action="/insight/k/nord/suche/"' in html, "weitere Suchen bleiben in der Kommune"
    assert 'href="http://testserver/insight/k/nord/suche/?q=Wann+wird+der+Radweg+gebaut%3F"' in html
    assert settings.SESSION_COOKIE_NAME not in client.cookies, "schreibt nichts in die Sitzung"
    assert Session.objects.count() == sitzungen


def test_austausch_bleibt_in_der_kommune(nord: OParlBody) -> None:
    antwort, dienst = _suche(Client(), "/insight/k/nord/suche/?q=Radweg", **{"HX-Request": "true"})
    html = antwort.content.decode()

    assert dienst.bereiche[0]["body_id"] == str(nord.pk)
    assert 'hx-get="/insight/k/nord/suche/"' in html
    assert 'hx-get="/insight/suche/"' not in html
    assert "Gesucht nach" not in html, "keine Frage, kein Hinweis"


def test_link_der_gemeinsamen_suche_traegt_die_kommune(nord: OParlBody) -> None:
    client = Client()
    client.get(reverse("insight_core:insight:set_body", args=[nord.pk]))
    antwort, _dienst = _suche(client, "/insight/suche/?q=Radweg&period=12m")

    assert 'href="http://testserver/insight/k/nord/suche/?q=Radweg&amp;period=12m"' in antwort.content.decode()


def test_unbekannte_kommune_404(nord: OParlBody) -> None:
    assert Client().get("/insight/k/gibt-es-nicht/suche/?q=Radweg").status_code == 404


def test_suche_steht_nicht_in_der_sitemap(nord: OParlBody) -> None:
    assert "/suche/" not in Client().get("/sitemap-insight-nord.xml").content.decode()


def test_ersatzsuche_ohne_elasticsearch_bleibt_in_der_kommune(nord: OParlBody) -> None:
    sued = OParlBody.objects.get(slug="sued")
    for body in (nord, sued):
        OParlPaper.objects.create(external_id=f"{body.external_id}/paper/1", body=body, name=f"Radweg {body.slug}")
    client = Client()
    client.get(reverse("insight_core:insight:set_body", args=[sued.pk]))  # andere Kommune in der Sitzung
    with patch("insight_core.services.search_service.get_search_service", side_effect=ConnectionError):
        seite = client.get("/insight/k/nord/suche/?q=Radweg").content.decode()
        ersatz = "/insight/k/nord/suche/partials/results/?q=Radweg"
        treffer = client.get(ersatz).content.decode()

    assert f'hx-get="{ersatz}"' in seite
    assert "Radweg nord" in treffer
    assert "Radweg sued" not in treffer


def test_link_nur_wenn_die_adresse_den_bereich_festlegt(nord: OParlBody) -> None:
    alle, _dienst = _suche(Client(), "/insight/suche/?q=Radweg")
    assert "Link zu dieser Suche kopieren" not in alle.content.decode(), (
        "alle Kommunen: hängt an der Auswahl des Lesers"
    )

    # Einstieg über den Slug eines Session-Mandanten, die Kommune selbst hat keinen
    nord.slug = None
    anfrage = RequestFactory().get("/insight/k/ost/suche/?q=Radweg")
    portal.betrachten(anfrage, nord, "ost")
    assert suchseite._link_zur_suche(anfrage, SearchQuery(query="Radweg"), nord).endswith(
        "/insight/k/ost/suche/?q=Radweg"
    )
