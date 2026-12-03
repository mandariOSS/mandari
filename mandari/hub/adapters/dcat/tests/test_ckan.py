# SPDX-License-Identifier: AGPL-3.0-or-later
"""
CKAN-kompatible Lese-Endpunkte über den Katalog des Aggregators (Issue #104, ``hub.adapters.dcat.ckan``).

- dieselben Datensätze und Kennungen wie der Gesamtkatalog; Organisation ist die Kommune
- Titel, Beschreibung, Lizenz, Organisation und Ressourcen mit Adressen (Akzeptanzkriterium von #104)
- package_search mit q, fq (auch Zeitbereich wie beim Harvester von CKAN), rows/start, sort und Facetten
- Hülle und Fehler wie CKAN, GET und POST mit JSON, ausgeschaltet 404, keine Personendaten
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from django.db import connection
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext

from hub.adapters.dcat.tests.test_aggregator import SITE, welt  # noqa: F401 (welt: Fixture)
from insight_core.models import OParlBody, OParlSource

# Eine gelistete Kommune mit Lizenz und Bestand (Fixture aus dem Test des Gesamtkatalogs)
pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("welt")]

AKTION = "/data/ckan/api/3/action"
DL_BY = "http://dcat-ap.de/def/licenses/dl-by-de/2.0"


def _aufruf(aktion: str, status: int = 200, /, **angaben: Any) -> Any:
    antwort = Client().get(f"{AKTION}/{aktion}", angaben)
    assert antwort.status_code == status, (antwort.status_code, antwort.content[:500])
    assert antwort["Content-Type"] == "application/json; charset=utf-8"
    inhalt = json.loads(antwort.content)
    assert inhalt["help"] == f"{SITE}{AKTION}/help_show?name={aktion}"
    assert inhalt["success"] is (status == 200)
    return inhalt["result"] if status == 200 else inhalt["error"]


def _kommune() -> OParlBody:
    return OParlBody.objects.get(slug="musterstadt")


def _basis(body: OParlBody) -> str:
    return f"{SITE}/data/dcat/body/{body.pk}/catalog"


def test_package_list() -> None:
    assert _aufruf("package_list") == ["musterstadt-sitzungen", "musterstadt-vorlagen", "musterstadt-gremien"]
    assert _aufruf("package_list", limit=1, offset=1) == ["musterstadt-vorlagen"]


def test_package_show_mit_titel_lizenz_organisation_und_ressourcen() -> None:
    body = _kommune()
    paket = _aufruf("package_show", id="musterstadt-sitzungen")
    uri = f"{_basis(body)}#sitzungen"
    assert paket["id"] == str(uuid.uuid5(uuid.NAMESPACE_URL, uri))
    assert paket["title"] == "Sitzungen und Tagesordnungen – Stadt Musterstadt"
    assert paket["notes"].startswith("Sitzungen des Rats")
    assert (paket["license_id"], paket["license_url"]) == (DL_BY, DL_BY)
    assert paket["license_title"] == "Datenlizenz Deutschland – Namensnennung – Version 2.0"
    assert paket["organization"]["name"] == "musterstadt"
    assert paket["organization"]["title"] == "Stadt Musterstadt"
    assert paket["owner_org"] == str(body.pk)
    assert paket["maintainer"] == "Betreiber Muster" and paket["maintainer_email"] == "daten@betreiber.example"
    assert paket["author"] == "Stadt Musterstadt"
    assert paket["url"] == f"{SITE}/insight/k/musterstadt/"
    assert paket["metadata_modified"] == "2026-09-02T08:00:00.000000"
    assert {"key": "uri", "value": uri} in paket["extras"]
    api = f"{SITE}/oparl/v1/body/{body.pk}"
    adressen = {ressource["url"]: ressource for ressource in paket["resources"]}
    assert f"{api}/meetings" in adressen
    assert adressen[f"{api}/meetings"]["format"] == "JSON"
    assert adressen[f"{api}/meetings"]["mimetype"] == "application/json"
    assert adressen[f"{api}/meetings"]["package_id"] == paket["id"]
    kalender = f"{SITE}/insight/termine/kalender.ics?kommune={body.pk}"
    assert adressen[kalender]["format"] == "ICS"
    assert paket["num_resources"] == len(paket["resources"]) == 2
    assert {tag["name"] for tag in paket["tags"]} >= {"Ratsinformationen", "OParl", "Stadt Musterstadt"}
    # Kennung statt Name, dieselbe Antwort
    assert _aufruf("package_show", id=paket["id"]) == paket


def test_package_show_fehler() -> None:
    assert _aufruf("package_show", 404, id="gibt-es-nicht")["__type"] == "Not Found Error"
    fehler = _aufruf("package_show", 400)
    assert fehler["__type"] == "Validation Error" and "id" in fehler


def test_resource_show() -> None:
    paket = _aufruf("package_show", id="musterstadt-vorlagen")
    ressource = paket["resources"][0]
    assert _aufruf("resource_show", id=ressource["id"]) == ressource
    assert _aufruf("resource_show", 404, id=str(uuid.uuid4()))["__type"] == "Not Found Error"


def test_organization_list_und_show() -> None:
    body = _kommune()
    assert _aufruf("organization_list") == ["musterstadt"]
    (organisation,) = _aufruf("organization_list", all_fields="true")
    assert organisation["id"] == str(body.pk) and organisation["package_count"] == 3
    assert organisation["title"] == "Stadt Musterstadt" and organisation["is_organization"] is True
    gezeigt = _aufruf("organization_show", id="musterstadt", include_datasets="true")
    assert gezeigt["package_count"] == 3
    assert [paket["name"] for paket in gezeigt["packages"]][0] == "musterstadt-sitzungen"
    assert _aufruf("organization_show", id=str(body.pk))["name"] == "musterstadt"
    assert _aufruf("organization_show", 404, id="nirgendwo")["__type"] == "Not Found Error"


def test_kommune_ohne_lizenz_und_ohne_kurznamen() -> None:
    ohne = OParlBody.objects.create(
        external_id="https://ris3.example/oparl/body/1",
        source=OParlSource.objects.create(name="Ohne", url="https://ris3.example/oparl/system"),
        name="Gemeinde Ohnelizenz",
    )
    zweite = OParlBody.objects.create(
        external_id="https://ris2.example/oparl/body/1",
        source=OParlSource.objects.create(name="Beispieldorf", url="https://ris2.example/oparl/system"),
        name="Gemeinde Beispieldorf",
        license="https://creativecommons.org/licenses/by/4.0/",
    )
    namen = _aufruf("package_list")
    assert f"{zweite.pk}-vorlagen" in namen
    assert not any(name.startswith(str(ohne.pk)) for name in namen)
    assert set(_aufruf("organization_list")) == {"musterstadt", str(zweite.pk)}


def test_package_search() -> None:
    alle = _aufruf("package_search")
    assert alle["count"] == 3 and len(alle["results"]) == 3
    # Wörter: alle müssen vorkommen, Groß- und Kleinschreibung egal
    treffer = _aufruf("package_search", q="beschlüsse musterstadt")
    assert [paket["name"] for paket in treffer["results"]] == ["musterstadt-vorlagen"]
    assert _aufruf("package_search", q="Fahrradstraße")["count"] == 0
    # Filter wie im Harvester von CKAN (fq), auch mit Zeitbereich
    assert _aufruf("package_search", fq="organization:musterstadt")["count"] == 3
    assert [p["name"] for p in _aufruf("package_search", fq="res_format:ICS")["results"]] == ["musterstadt-sitzungen"]
    neu = _aufruf("package_search", fq="+metadata_modified:[2026-08-15T00:00:00Z TO *]")
    assert [paket["name"] for paket in neu["results"]] == ["musterstadt-sitzungen"]
    assert _aufruf("package_search", fq=f'license_id:"{DL_BY}" -tags:Fraktion')["count"] == 2
    # Sortierung, Blättern
    sortiert = _aufruf("package_search", sort="title_string asc", rows=2, start=1)
    assert sortiert["count"] == 3
    assert [paket["name"] for paket in sortiert["results"]] == ["musterstadt-sitzungen", "musterstadt-vorlagen"]
    # Facetten
    facetten = _aufruf("package_search", **{"facet.field": '["organization", "res_format"]'})
    assert facetten["facets"]["organization"] == {"musterstadt": 3}
    assert facetten["facets"]["res_format"] == {"JSON": 3, "ICS": 1}
    assert facetten["search_facets"]["organization"]["items"] == [
        {"name": "musterstadt", "display_name": "Stadt Musterstadt", "count": 3}
    ]


@pytest.mark.parametrize(
    "angaben",
    [
        {"fq": "unbekannt:x"},
        {"fq": "organization:musterstadt Freitext"},
        {"fq": "tags:[a TO b]"},
        {"fq": "metadata_modified:[gestern TO *]"},
        {"sort": "beliebt desc"},
        {"rows": "viele"},
        {"start": "-1"},
        {"facet.field": '["autor"]'},
    ],
)
def test_package_search_ungueltige_angaben(angaben: dict[str, str]) -> None:
    assert _aufruf("package_search", 400, **angaben)["__type"] == "Validation Error"


def test_post_mit_json_und_adresse_ohne_fassung() -> None:
    """``ckanapi`` schickt die Angaben als JSON im Rumpf; CKAN nimmt auch ``/api/action/…`` ohne Fassung an."""
    antwort = Client().post(
        "/data/ckan/api/action/package_search",
        data=json.dumps({"q": "Wahlperiode", "rows": 1}),
        content_type="application/json",
    )
    assert antwort.status_code == 200
    inhalt = json.loads(antwort.content)
    assert inhalt["success"] is True and inhalt["result"]["count"] == 1
    kaputt = Client().post(f"{AKTION}/package_list", data="{kein json", content_type="application/json")
    assert kaputt.status_code == 400 and json.loads(kaputt.content)["error"]["__type"] == "Bad Request"


def test_unbekannte_aktion_und_schreibende_methoden() -> None:
    fehler = _aufruf("package_create", 400)
    assert fehler["__type"] == "Bad Request" and "package_search" in fehler["message"]
    assert Client().delete(f"{AKTION}/package_list").status_code == 405
    optionen = Client().options(f"{AKTION}/package_list")
    assert optionen.status_code == 204 and optionen["Access-Control-Allow-Origin"] == "*"


def test_status_und_hilfe() -> None:
    status = _aufruf("status_show")
    assert status["ckan_version"].startswith("2.") and status["site_url"] == SITE
    assert "Kennung oder Name" in _aufruf("help_show", name="package_show")


def test_ausgeschaltet() -> None:
    with override_settings(DCAT_ENABLED=False):
        assert _aufruf("package_list", 404)["__type"] == "Not Found Error"


def test_keine_personendaten() -> None:
    for aktion, angaben in (("package_search", {"rows": 100}), ("organization_list", {"all_fields": "true"})):
        inhalt = Client().get(f"{AKTION}/{aktion}", angaben).content.decode("utf-8")
        for angabe in ("Erika", "Mustermann", "erika.mustermann", "Ratsmitglied", "max.ratsmitglied"):
            assert angabe not in inhalt, (aktion, angabe)


def test_etag_und_304() -> None:
    antwort = Client().get(f"{AKTION}/package_list")
    erneut = Client().get(f"{AKTION}/package_list", HTTP_IF_NONE_MATCH=antwort["ETag"])
    assert erneut.status_code == 304


def test_zwischenspeicher_spart_die_abfragen() -> None:
    with override_settings(DCAT_CACHE_SECONDS=300):
        _aufruf("package_list")
        with CaptureQueriesContext(connection) as abfragen:
            _aufruf("package_show", id="musterstadt-gremien")
        # Nur der Veröffentlichungsstand (Teil des Schlüssels), nicht der Bestand
        assert len(abfragen) <= 2, [q["sql"] for q in abfragen.captured_queries]


# =============================================================================
# Harvester von ckanext-harvest, Grenzen, Kleinigkeiten (Prüfung PR #1740)
# =============================================================================


def _zweite_kommune(name: str = "Stadt Halle (Saale)", slug: str = "halle") -> OParlBody:
    return OParlBody.objects.create(
        external_id=f"https://{slug}.example/oparl/body/1",
        source=OParlSource.objects.create(name=name, url=f"https://{slug}.example/oparl/system"),
        name=name,
        slug=slug,
        license="https://creativecommons.org/licenses/by/4.0/",
    )


def test_aufruffolge_des_harvesters() -> None:
    """``CKANHarvester``: ``rows=100&start=…&sort=id asc``, bis eine Seite leer ist; dazu Zeitfilter und ``OR``."""
    _zweite_kommune()
    erste = _aufruf("package_search", rows=100, start=0, sort="id asc")
    assert erste["count"] == 6
    kennungen = [paket["id"] for paket in erste["results"]]
    assert kennungen == sorted(kennungen)
    assert _aufruf("package_search", rows=100, start=100, sort="id asc")["results"] == []
    neu = _aufruf(
        "package_search",
        rows=100,
        start=0,
        sort="id asc",
        fq="organization:musterstadt metadata_modified:[2026-08-15T00:00:00.123456Z TO *]",
    )
    assert [paket["name"] for paket in neu["results"]] == ["musterstadt-sitzungen"]
    for fq in ("organization:musterstadt OR organization:halle", "(organization:musterstadt OR organization:halle)"):
        assert _aufruf("package_search", fq=fq, rows=100)["count"] == 6, fq
    assert _aufruf("package_search", fq="-organization:halle", rows=100)["count"] == 3
    assert (
        _aufruf("package_search", fq="+dataset_type:dataset +state:active capacity:public private:false")["count"] == 6
    )
    assert _aufruf("package_search", fq="state:deleted")["count"] == 0
    assert _aufruf("package_search", fq=f"owner_org:{_kommune().pk}")["count"] == 3


def test_feld_in_q_wirkt_wie_ein_filter() -> None:
    assert [p["name"] for p in _aufruf("package_search", q="tags:Wahlperiode")["results"]] == ["musterstadt-gremien"]
    # Kein bekanntes Feld: ein gewöhnliches Wort
    assert _aufruf("package_search", q="https://nirgendwo.example")["count"] == 0


def test_schlagworte_fuer_ckan_bereinigt() -> None:
    _zweite_kommune()
    paket = _aufruf("package_show", id="halle-vorlagen")
    namen = {tag["name"] for tag in paket["tags"]}
    assert "Stadt Halle Saale" in namen and "Stadt Halle (Saale)" not in namen
    assert paket["organization"]["title"] == "Stadt Halle (Saale)"


@pytest.mark.parametrize(
    ("angaben", "feld"),
    [
        ({"fq": "a" * 2001}, "fq"),
        ({"q": "wort " * 21}, "q"),
        ({"fq": " ".join(["-id:x"] * 21)}, "fq"),
        ({"facet.field": json.dumps([f"f{i}" for i in range(21)])}, "facet.field"),
        ({"fq": 'tags:"offen'}, "fq"),
        ({"fq": "organization:x OR"}, "fq"),
    ],
)
def test_grenzen_der_angaben(angaben: dict[str, str], feld: str) -> None:
    fehler = _aufruf("package_search", 400, **angaben)
    assert fehler["__type"] == "Validation Error" and feld in fehler


def test_grosser_oder_kaputter_rumpf() -> None:
    gross = Client().post(f"{AKTION}/package_search", data="{" + " " * 70_000 + "}", content_type="application/json")
    assert gross.status_code == 413 and json.loads(gross.content)["success"] is False
    tief = Client().post(f"{AKTION}/package_search", data="[" * 60_000, content_type="application/json")
    assert tief.status_code == 400 and json.loads(tief.content)["error"]["__type"] == "Bad Request"
    for wert in ("Infinity", "1e999", "2.5", "true"):
        antwort = Client().post(f"{AKTION}/package_search", data=f'{{"rows": {wert}}}', content_type="application/json")
        assert antwort.status_code == 400, wert
        assert json.loads(antwort.content)["error"]["__type"] == "Validation Error"


def test_facet_limit_minus_eins_heisst_alle() -> None:
    ergebnis = _aufruf("package_search", **{"facet.field": '["tags", "tags"]', "facet.limit": "-1"})
    assert len(ergebnis["facets"]["tags"]) > 10 and list(ergebnis["facets"]) == ["tags"]


def test_head_post_mit_etag_und_405() -> None:
    assert Client().head(f"{AKTION}/package_list").status_code == 200
    etag = Client().get(f"{AKTION}/package_list")["ETag"]
    post = Client().post(f"{AKTION}/package_list", data="{}", content_type="application/json", HTTP_IF_NONE_MATCH=etag)
    assert post.status_code == 200, "bedingt nur bei GET und HEAD"
    verboten = Client().put(f"{AKTION}/package_list")
    assert verboten.status_code == 405 and "GET" in verboten["Allow"]
    assert _aufruf("help_show", 404, name="package_create")["__type"] == "Not Found Error"


def test_organization_list_sortiert_und_geblaettert() -> None:
    _zweite_kommune(name="Gemeinde Altdorf", slug="altdorf")
    assert _aufruf("organization_list") == ["altdorf", "musterstadt"]
    assert _aufruf("organization_list", sort="title desc") == ["musterstadt", "altdorf"]
    assert _aufruf("organization_list", limit=1, offset=1) == ["musterstadt"]
    assert _aufruf("organization_list", 400, sort="beliebt asc")["__type"] == "Validation Error"


def test_nicht_gelistete_kommune_fehlt() -> None:
    OParlBody.objects.filter(slug="musterstadt").update(is_listed=False)
    assert _aufruf("package_list") == []
    assert _aufruf("organization_list") == []
    assert _aufruf("package_show", 404, id="musterstadt-sitzungen")["__type"] == "Not Found Error"
