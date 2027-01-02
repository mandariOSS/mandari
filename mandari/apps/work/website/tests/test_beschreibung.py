# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bereiche, Operationen und Felder aus der Beschreibung (OpenAPI) und Formulare daraus (Issue #1961)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.work.website import beschreibung, formulare
from apps.work.website.verbindung import Feldfehler

from . import fake


@pytest.fixture
def b() -> beschreibung.Beschreibung:
    return beschreibung.auswerten(fake.beschreibung())


def _op(b: beschreibung.Beschreibung, bereich: str, aktion: str) -> beschreibung.Operation:
    operation = b.bereiche[bereich].op(aktion)
    assert operation is not None, f"{bereich}.{aktion} fehlt"
    return operation


def test_bereiche_und_aktionen(b: beschreibung.Beschreibung) -> None:
    assert list(b.bereiche) == ["posts", "events", "media", "categories", "settings"]
    posts = b.bereiche["posts"]
    assert posts.titel == "Beiträge"
    assert set(posts.operationen) == {"list", "create", "get", "update", "publish", "unpublish"}
    assert [op.aktion for op in posts.aktionen] == ["publish", "unpublish"]
    assert posts.sprachen and posts.status_filter and posts.schreibbar
    assert b.bereiche["media"].op("upload") is not None and _op(b, "media", "upload").multipart
    assert b.bereiche["settings"].op("read") is not None and b.bereiche["settings"].op("list") is None
    assert not b.bereiche["categories"].schreibbar


def test_stufen_und_werkzeuge(b: beschreibung.Beschreibung) -> None:
    assert _op(b, "posts", "create").stufe == "draft"
    assert _op(b, "posts", "publish").stufe == "publish"
    assert b.werkzeuge["posts_update_draft"].aktion == "update"
    assert b.werkzeuge["events_update"].bereich == "events"
    assert _op(b, "posts", "update").adresse(7) == "/posts/7"


def test_felder(b: beschreibung.Beschreibung) -> None:
    felder = {f.name: f for f in _op(b, "posts", "create").felder}
    assert felder["title"].art == "text" and felder["title"].pflicht and felder["title"].max_laenge == 200
    assert felder["title"].label == "Titel"
    assert felder["teaser"].art == "langtext"
    assert felder["content"].art == "html"
    assert (felder["categories"].art, felder["categories"].verweis) == ("verweise", "categories")
    assert (felder["image_id"].art, felder["image_id"].verweis) == ("verweis", "media")
    assert felder["image_id"].sofort and felder["image_id"].nullbar
    termin = {f.name: f for f in _op(b, "events", "create").felder}
    assert termin["kind"].art == "auswahl" and termin["kind"].auswahl == (
        "ratssitzung",
        "sprechstunde",
        "veranstaltung",
    )
    assert termin["start"].art == "datumzeit" and termin["all_day"].art == "wahr"
    hochladen = {f.name: f for f in _op(b, "media", "upload").felder}
    assert hochladen["file"].art == "datei"


def test_ohne_erweiterungen_aus_pfad_und_methode() -> None:
    dokument: dict[str, Any] = {
        "paths": {
            "/notes": {"get": {"responses": {"200": {"content": {"application/json": {"schema": {"type": "array"}}}}}}},
            "/notes/{id}/publish": {"post": {}},
        }
    }
    b = beschreibung.auswerten(dokument)
    assert _op(b, "notes", "list").stufe == "read"
    assert _op(b, "notes", "publish").stufe == "publish"


def test_sichtbare_bereiche_nach_stufen(b: beschreibung.Beschreibung) -> None:
    alle = [x.kennung for x in beschreibung.sichtbare_bereiche(b, {})]
    assert alle == ["posts", "events", "media", "categories", "settings"]
    nur = [x.kennung for x in beschreibung.sichtbare_bereiche(b, {"posts": "draft", "events": ""})]
    assert nur == ["posts"]


def test_werte_fuer_formular() -> None:
    feld = beschreibung.Feld(name="image_id", art="verweis", label="Titelbild", hilfe="", pflicht=False)
    assert beschreibung.werte_fuer_formular([feld], {"image": {"id": 5}}) == {"image_id": 5}
    assert beschreibung.titel_von({"name": " Anna "}) == "Anna"
    assert beschreibung.titel_von({"id": 3}) == "Eintrag 3"


def test_laden_zwischengespeichert(website: Any, seite: fake.FakeWebsite) -> None:
    beschreibung.laden(website)
    beschreibung.laden(website)
    pfade = [a.url.path for a in seite.anfragen]
    assert pfade.count("/-/api/v2/openapi.json") == 1
    beschreibung.vergessen(website)
    beschreibung.laden(website)
    assert [a.url.path for a in seite.anfragen].count("/-/api/v2/openapi.json") == 2


def test_beschreibung_je_verbindung(website: Any, seite: fake.FakeWebsite) -> None:
    # Ein später Abruf über die alte Verbindung füllt nur deren Eintrag; die neue Verbindung liest ihn nicht
    alt = beschreibung._cache_schluessel(website)
    website.connected_at = timezone.now() + timedelta(seconds=1)
    website.save()
    cache.set(alt, {"openapi": "3.1.0", "info": {"title": "Alte Verbindung"}, "paths": {}}, 60)
    assert beschreibung.laden(website).titel != "Alte Verbindung"


def test_text_mit_datum_am_anfang_bleibt_text() -> None:
    assert beschreibung.zeitpunkt("2026-12-17: Ratssitzung") == ""
    assert beschreibung.kurztext("2026-12-17: Ratssitzung") == "2026-12-17: Ratssitzung"
    assert beschreibung.zeitpunkt("2026-12-17T25:00") == "17.12.2026"


# -- Formulare -----------------------------------------------------------------------------------------------------


def _felder(b: beschreibung.Beschreibung, bereich: str, aktion: str) -> tuple[beschreibung.Feld, ...]:
    return _op(b, bereich, aktion).felder


def test_anlegen_schickt_nur_ausgefuelltes(b: beschreibung.Beschreibung) -> None:
    optionen = {"categories": [("haushalt", "Haushalt"), ("verkehr", "Verkehr")], "image_id": [("100", "Gruppenfoto")]}
    formular = formulare.WebsiteFormular(
        {"title": "Neu", "content": "<p>Hallo</p>", "categories": ["verkehr"], "image_id": "100"},
        felder=_felder(b, "posts", "create"),
        optionen=optionen,
    )
    assert formular.is_valid(), formular.errors
    assert formulare.nutzdaten(formular) == {
        "title": "Neu",
        "content": "<p>Hallo</p>",
        "categories": ["verkehr"],
        "image_id": 100,
    }
    assert formular.html_felder == ["content"]


def test_pflichtfelder_beim_anlegen(b: beschreibung.Beschreibung) -> None:
    formular = formulare.WebsiteFormular({"teaser": "x"}, felder=_felder(b, "posts", "create"))
    assert not formular.is_valid()
    assert "title" in formular.errors


def test_aendern_schickt_nur_geaendertes(b: beschreibung.Beschreibung) -> None:
    werte = {"title": "Alt", "teaser": "Bleibt", "content": "<p>x</p>", "categories": ["haushalt"], "image_id": 100}
    formular = formulare.WebsiteFormular(
        {"title": "Neu", "teaser": "Bleibt", "content": "<p>x</p>", "categories": ["haushalt"], "image_id": ""},
        felder=_felder(b, "posts", "update"),
        optionen={"categories": [("haushalt", "Haushalt")], "image_id": [("100", "Bild")]},
        aendern=True,
        werte=werte,
    )
    assert formular.is_valid(), formular.errors
    rumpf = formulare.nutzdaten(formular)
    # geleertes Bild wird null (die Website erlaubt null), Unverändertes fehlt
    assert rumpf == {"title": "Neu", "image_id": None}
    assert formulare.sofort_wirksam(formular, rumpf)


def test_datum_in_ortszeit(b: beschreibung.Beschreibung) -> None:
    werte = {"title": "Ratssitzung", "start": "2026-12-17T16:00:00+00:00", "kind": "ratssitzung", "all_day": False}
    formular = formulare.WebsiteFormular(felder=_felder(b, "events", "update"), aendern=True, werte=werte)
    assert formular.initial["start"] == datetime(2026, 12, 17, 17, 0)
    gebunden = formulare.WebsiteFormular(
        {"title": "Ratssitzung", "start": "2026-12-17T18:30", "kind": "ratssitzung"},
        felder=_felder(b, "events", "update"),
        aendern=True,
        werte=werte,
    )
    assert gebunden.is_valid(), gebunden.errors
    rumpf = formulare.nutzdaten(gebunden)
    assert rumpf["start"] == timezone.make_aware(datetime(2026, 12, 17, 18, 30)).isoformat(timespec="minutes")
    assert set(rumpf) == {"start"}


def test_feldfehler_der_website(b: beschreibung.Beschreibung) -> None:
    formular = formulare.WebsiteFormular({"title": "x"}, felder=_felder(b, "posts", "create"))
    assert formular.is_valid()
    formulare.fehler_uebernehmen(
        formular, [Feldfehler("content", "Aufrufe zum Beitritt sind nicht erlaubt."), Feldfehler("", "Allgemein.")]
    )
    assert formular.errors["content"] == ["Aufrufe zum Beitritt sind nicht erlaubt."]
    assert formular.non_field_errors() == ["Allgemein."]


def test_optionen_fuer_verweise(b: beschreibung.Beschreibung) -> None:
    felder = {f.name: f for f in _felder(b, "posts", "create")}
    seite = fake.FakeWebsite()
    medien = list(seite.eintraege["media"].values())
    assert formulare.optionen_aus(medien, felder["image_id"]) == [("100", "Gruppenfoto")]
    assert formulare.optionen_aus(seite.kategorien, felder["categories"]) == [
        ("haushalt", "Haushalt"),
        ("verkehr", "Verkehr"),
    ]


@pytest.mark.parametrize(
    ("text", "label", "erwartet"),
    [
        ("id aus POST /media (Bild). Wirkt sofort.", "Titelbild", "Wirkt sofort."),
        ("Slugs aus GET /categories", "Kategorien", ""),
        ("Titel des Beitrags", "Titel", ""),
        ("Beginn (ISO 8601, ohne Zeitzone gilt Europe/Berlin)", "Beginn", ""),
        ("Ort, z. B. „Rathaus, Festsaal“", "Ort", "Ort, z. B. „Rathaus, Festsaal“"),
        ("IDs der Personen (``GET /people``), die teilnehmen.", "Personen", ""),
        (
            "Worum es geht: Ablauf und Gäste. HTML; erlaubt ist, was der Editor erlaubt",
            "Beschreibung",
            "Worum es geht: Ablauf und Gäste.",
        ),
    ],
)
def test_hilfe_ohne_technik(text: str, label: str, erwartet: str) -> None:
    assert beschreibung._hilfe(text, label) == erwartet


def test_nur_ausfuehrbare_operationen() -> None:
    # Ändern mit PUT und lesende Unterseiten eines Eintrags bieten die Seiten nicht an; die Werkzeuge bleiben eingestuft
    dokument = fake.beschreibung()
    dokument["paths"]["/posts/{id}/preview"] = {
        "get": fake._op("posts", "read", "posts_preview", "Vorschau", parameter=("id",))
    }
    dokument["paths"]["/settings/{id}"] = {
        "put": fake._op("settings", "draft", "settings_put", "Ersetzen", parameter=("id",))
    }
    b = beschreibung.auswerten(dokument)
    assert "preview" not in b.bereiche["posts"].operationen
    assert b.bereiche["settings"].op("update") is None
    assert b.werkzeuge["posts_preview"].methode == "GET" and b.werkzeuge["settings_put"].aktion == "update"
    assert [op.aktion for op in b.bereiche["posts"].aktionen] == ["publish", "unpublish"]
