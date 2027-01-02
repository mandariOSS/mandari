# SPDX-License-Identifier: AGPL-3.0-or-later
"""Client der Website-API v2 (Issue #1961): Adressen, Schlüssel, Fehler, REST-Regeln und MCP."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from apps.work.website import verbindung
from apps.work.website.verbindung import WebsiteClient, WebsiteError

from . import fake


@pytest.mark.parametrize(
    ("eingabe", "domain", "api_url"),
    [
        ("fraktion.example", "fraktion.example", "https://fraktion.example/-/api/v2"),
        ("  https://Fraktion.Example/  ", "fraktion.example", "https://fraktion.example/-/api/v2"),
        ("https://fraktion.example/-/api/v2/", "fraktion.example", "https://fraktion.example/-/api/v2"),
        ("https://fraktion.example:8443", "fraktion.example:8443", "https://fraktion.example:8443/-/api/v2"),
        ("bürger.example", "xn--brger-kva.example", "https://xn--brger-kva.example/-/api/v2"),
    ],
)
def test_adresse_wird_zur_schnittstelle(eingabe: str, domain: str, api_url: str) -> None:
    assert verbindung.adresse_pruefen(eingabe) == (domain, api_url)


@pytest.mark.parametrize(
    ("eingabe", "code"),
    [
        ("", "adresse"),
        ("localhost", "adresse"),
        ("https://fraktion.example/?x=1", "adresse"),
        ("https://nutzer:pw@fraktion.example", "adresse"),
        ("https://fraktion.example/a/../b", "adresse"),
        ("ftp://fraktion.example", "adresse"),
        ("http://fraktion.example", "nur_https"),
        ("https://dienst.intern.example", "internes_netz"),
    ],
)
def test_unzulaessige_adressen(eingabe: str, code: str) -> None:
    with pytest.raises(WebsiteError) as fehler:
        verbindung.adresse_pruefen(eingabe)
    assert fehler.value.code == code


def test_http_nur_mit_schalter(settings: Any) -> None:
    settings.WEBSITE_HTTP_ERLAUBT = True
    assert verbindung.adresse_pruefen("http://fraktion.example")[1] == "http://fraktion.example/-/api/v2"


def test_schluessel_pruefen() -> None:
    assert verbindung.schluessel_pruefen(f"  {fake.SCHLUESSEL}\n") == fake.SCHLUESSEL
    for falsch in ("", "kurz", "vapi_mit leerzeichen 0123456789"):
        with pytest.raises(WebsiteError):
            verbindung.schluessel_pruefen(falsch)


def test_mcp_adresse_nur_gleiche_herkunft() -> None:
    api = "https://fraktion.example/-/api/v2"
    assert verbindung.mcp_adresse(api, "https://fraktion.example/-/mcp/") == "https://fraktion.example/-/mcp/"
    assert verbindung.mcp_adresse(api, "https://boese.example/mcp") == "https://fraktion.example/-/mcp/"
    assert verbindung.mcp_adresse(api, "https://fraktion.example/a/../mcp") == "https://fraktion.example/-/mcp/"
    assert verbindung.mcp_adresse(api, None) == "https://fraktion.example/-/mcp/"


def test_anfrage_setzt_schluessel_und_regeln(seite: fake.FakeWebsite) -> None:
    client = WebsiteClient(fake.API, fake.SCHLUESSEL)
    antwort = client.anfrage("POST", "/posts", daten={"title": "Neu"}, idempotency_key="k-1")
    assert antwort.status == 201
    anfrage = seite.anfragen[-1]
    assert anfrage.headers["Authorization"] == f"Bearer {fake.SCHLUESSEL}"
    assert anfrage.headers["Idempotency-Key"] == "k-1"
    assert anfrage.headers["Content-Type"] == "application/json"
    assert json.loads(anfrage.content) == {"title": "Neu"}
    # Wiederholung mit demselben Schlüssel: dieselbe Antwort, kein zweiter Eintrag
    zweite = client.anfrage("POST", "/posts", daten={"title": "Neu"}, idempotency_key="k-1")
    assert zweite.daten["id"] == antwort.daten["id"]
    assert len(seite.eintraege["posts"]) == 3


def test_etag_und_if_match(seite: fake.FakeWebsite) -> None:
    client = WebsiteClient(fake.API, fake.SCHLUESSEL)
    gelesen = client.anfrage("GET", "/posts/2")
    assert gelesen.etag == seite.eintrag("posts", 2)["etag"]
    client.anfrage("PATCH", "/posts/2", daten={"title": "Geändert"}, if_match=gelesen.etag)
    with pytest.raises(WebsiteError) as fehler:
        client.anfrage("PATCH", "/posts/2", daten={"title": "Nochmal"}, if_match=gelesen.etag)
    assert fehler.value.code == "konflikt"


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "anmeldung"),
        (403, "kein_recht"),
        (404, "nicht_gefunden"),
        (412, "konflikt"),
        (502, "nicht_erreichbar"),
        (500, "antwort"),
    ],
)
def test_fehler_werden_codes(monkeypatch: pytest.MonkeyPatch, status: int, code: str) -> None:
    monkeypatch.setattr(
        verbindung, "transport", lambda **_: httpx.MockTransport(lambda r: httpx.Response(status, json={"detail": "x"}))
    )
    with pytest.raises(WebsiteError) as fehler:
        WebsiteClient(fake.API, fake.SCHLUESSEL).anfrage("GET", "/posts")
    assert fehler.value.code == code


def test_feldfehler_und_fraktionsbezug(seite: fake.FakeWebsite) -> None:
    with pytest.raises(WebsiteError) as fehler:
        WebsiteClient(fake.API, fake.SCHLUESSEL).anfrage(
            "POST", "/posts", daten={"title": "Komm zu uns", "content": "Jetzt Mitglied werden!"}, idempotency_key="k-2"
        )
    assert fehler.value.code == "ungueltig"
    assert fehler.value.fraktionsbezug
    assert [(f.feld, f.code) for f in fehler.value.felder] == [("content", "fraktionsbezug")]


def test_ueberlastet_mit_wartezeit(monkeypatch: pytest.MonkeyPatch) -> None:
    antwort = httpx.Response(429, headers={"Retry-After": "30"}, json={})
    monkeypatch.setattr(verbindung, "transport", lambda **_: httpx.MockTransport(lambda r: antwort))
    with pytest.raises(WebsiteError) as fehler:
        WebsiteClient(fake.API, fake.SCHLUESSEL).anfrage("GET", "/posts")
    assert (fehler.value.code, fehler.value.retry_after) == ("ueberlastet", 30)


def test_keine_weiterleitung(monkeypatch: pytest.MonkeyPatch) -> None:
    antwort = httpx.Response(302, headers={"Location": "https://boese.example/"})
    monkeypatch.setattr(verbindung, "transport", lambda **_: httpx.MockTransport(lambda r: antwort))
    with pytest.raises(WebsiteError) as fehler:
        WebsiteClient(fake.API, fake.SCHLUESSEL).anfrage("GET", "/posts")
    assert fehler.value.code == "antwort"


def test_pfade_nur_unter_der_schnittstelle(seite: fake.FakeWebsite) -> None:
    client = WebsiteClient(fake.API, fake.SCHLUESSEL)
    for pfad in ("posts", "/posts/../me", "/posts?x=1", "//boese.example/x"):
        with pytest.raises(WebsiteError):
            client.anfrage("GET", pfad)
    assert seite.anfragen == []


def test_nicht_erreichbar(monkeypatch: pytest.MonkeyPatch) -> None:
    def kaputt(anfrage: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("weg", request=anfrage)

    monkeypatch.setattr(verbindung, "transport", lambda **_: httpx.MockTransport(kaputt))
    with pytest.raises(WebsiteError) as fehler:
        WebsiteClient(fake.API, fake.SCHLUESSEL).me()
    assert fehler.value.code == "nicht_erreichbar"


def test_demo_ohne_verbindungen(seite: fake.FakeWebsite, settings: Any) -> None:
    settings.DEMO_INSTANCE = True
    with pytest.raises(WebsiteError) as fehler:
        WebsiteClient(fake.API, fake.SCHLUESSEL).me()
    assert fehler.value.code == "demo"
    assert seite.anfragen == []


def test_me_und_beschreibung(seite: fake.FakeWebsite) -> None:
    client = WebsiteClient(fake.API, fake.SCHLUESSEL)
    assert client.me()["site"]["domain"] == fake.DOMAIN
    assert "/posts" in client.beschreibung()["paths"]


def test_keine_schnittstelle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        verbindung, "transport", lambda **_: httpx.MockTransport(lambda r: httpx.Response(200, text="<html>"))
    )
    with pytest.raises(WebsiteError) as fehler:
        WebsiteClient(fake.API, fake.SCHLUESSEL).me()
    assert fehler.value.code == "keine_schnittstelle"


def test_mcp_werkzeuge_und_aufruf(seite: fake.FakeWebsite) -> None:
    client = WebsiteClient(fake.API, fake.SCHLUESSEL, mcp_url=fake.MCP)
    namen = {w["name"] for w in client.mcp_werkzeuge()}
    assert {"posts_create_draft", "posts_publish", "events_update"} <= namen
    ergebnis = client.mcp_aufrufen("posts_get", {"id": 1})
    assert ergebnis["structuredContent"]["title"] == "Haushalt 2027: Unsere Anträge"
    methoden = [json.loads(a.content).get("method") for a in seite.anfragen if a.url.path.startswith("/-/mcp")]
    assert methoden[:3] == ["initialize", "notifications/initialized", "tools/list"]
    assert seite.anfragen[-1].headers["MCP-Protocol-Version"] == "2025-06-18"


def test_mcp_antwort_als_event_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    def antwort(anfrage: httpx.Request) -> httpx.Response:
        nachricht = json.loads(anfrage.content)
        if "id" not in nachricht:
            return httpx.Response(202)
        ergebnis = (
            {"protocolVersion": "2025-06-18"} if nachricht["method"] == "initialize" else {"tools": [{"name": "me"}]}
        )
        text = f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'id': nachricht['id'], 'result': ergebnis})}\n\n"
        return httpx.Response(200, text=text, headers={"Content-Type": "text/event-stream", "Mcp-Session-Id": "abc"})

    monkeypatch.setattr(verbindung, "transport", lambda **_: httpx.MockTransport(antwort))
    client = WebsiteClient(fake.API, fake.SCHLUESSEL, mcp_url=fake.MCP)
    assert client.mcp_werkzeuge() == [{"name": "me"}]


def test_event_stream_mit_mehreren_datenzeilen() -> None:
    # Ein Ereignis darf seine Daten auf mehrere Zeilen verteilen; getrennte Ereignisse bleiben getrennt
    text = 'event: message\ndata: {"jsonrpc":"2.0",\ndata: "id":1,"result":{}}\n\ndata: {"id":2}\n\n'
    assert WebsiteClient._ereignisse(text) == ['{"jsonrpc":"2.0",\n"id":1,"result":{}}', '{"id":2}']
    antwort = httpx.Response(200, text=text, headers={"Content-Type": "text/event-stream"})
    assert WebsiteClient._mcp_antwort(antwort, 1) == {"jsonrpc": "2.0", "id": 1, "result": {}}


def test_event_stream_behaelt_zeilentrenner_in_den_daten() -> None:
    # U+2028, U+2029 und U+0085 sind in JSON-Texten erlaubt und keine Zeilenenden des Event-Streams
    nutzlast = '{"jsonrpc":"2.0","id":1,"result":{"text":"a\u2028b\u2029c\x85d"}}'
    antwort = httpx.Response(200, text=f"data: {nutzlast}\r\n\r\n", headers={"Content-Type": "text/event-stream"})
    assert WebsiteClient._mcp_antwort(antwort, 1)["result"]["text"] == "a\u2028b\u2029c\x85d"


def test_feldfehler_in_unerwarteter_form(monkeypatch: pytest.MonkeyPatch) -> None:
    rumpf = {"errors": {"title": "fehlt"}, "detail": "Titel fehlt"}
    monkeypatch.setattr(
        verbindung, "transport", lambda **_: httpx.MockTransport(lambda r: httpx.Response(422, json=rumpf))
    )
    with pytest.raises(WebsiteError) as fehler:
        WebsiteClient(fake.API, fake.SCHLUESSEL).anfrage("PATCH", "/posts/1", daten={"title": ""}, if_match="e")
    assert fehler.value.code == "ungueltig"
    assert [f.text for f in fehler.value.felder] == ["Titel fehlt"]


@pytest.mark.parametrize(("feld", "wert"), [("scopes", 1), ("scopes", 0), ("languages", 1), ("languages", 0)])
def test_me_mit_falschen_listen(monkeypatch: pytest.MonkeyPatch, feld: str, wert: int) -> None:
    me = {"site": {"domain": fake.DOMAIN}, "scopes": [], "languages": ["de"], feld: wert}
    monkeypatch.setattr(
        verbindung, "transport", lambda **_: httpx.MockTransport(lambda r: httpx.Response(200, json=me))
    )
    with pytest.raises(WebsiteError) as fehler:
        WebsiteClient(fake.API, fake.SCHLUESSEL).me()
    assert fehler.value.code == "keine_schnittstelle"


def test_ohne_mcp(seite: fake.FakeWebsite) -> None:
    seite.ohne_mcp = True
    with pytest.raises(WebsiteError) as fehler:
        WebsiteClient(fake.API, fake.SCHLUESSEL, mcp_url=fake.MCP).mcp_werkzeuge()
    assert fehler.value.code == "kein_mcp"
    with pytest.raises(WebsiteError) as fehler:
        WebsiteClient(fake.API, fake.SCHLUESSEL).mcp_werkzeuge()
    assert fehler.value.code == "kein_mcp"
