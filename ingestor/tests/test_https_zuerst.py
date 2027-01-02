# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abrufe gehen zuerst über HTTPS (``mandari_oparl.https_zuerst``, Issue #1950): Eine Quelle, die HTTPS kann, fällt nie auf
HTTP zurück; eine ohne HTTPS bleibt erreichbar und gilt einen Tag lang als „nur HTTP“.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator

import httpx
import pytest
from mandari_oparl import https_zuerst, ziel

ADRESSE = "http://rat.example.de/datei/1.pdf"


class Server:
    """Antwortet je Schema mit einem Status, einer Umleitung (``str``) oder einem Fehler und zählt mit."""

    def __init__(self, https: int | str | type[Exception], http: int | str | type[Exception] = 200) -> None:
        self.antworten = {"https": https, "http": http}
        self.anfragen: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.anfragen.append(request)
        antwort = self.antworten[request.url.scheme]
        if isinstance(antwort, str):
            return httpx.Response(302, headers={"location": antwort})
        if isinstance(antwort, int):
            return httpx.Response(antwort)
        raise antwort("Fehler", request=request)

    @property
    def schemata(self) -> list[str]:
        return [anfrage.url.scheme for anfrage in self.anfragen]


@pytest.fixture(autouse=True)
def gedaechtnis(monkeypatch: pytest.MonkeyPatch) -> Iterator[https_zuerst.Gedaechtnis]:
    neu = https_zuerst.Gedaechtnis()
    monkeypatch.setattr(https_zuerst, "GEDAECHTNIS", neu)
    yield neu


def _synchron(request: httpx.Request, server: Server) -> httpx.Response:
    return https_zuerst.senden(request, server)


def _asynchron(request: httpx.Request, server: Server) -> httpx.Response:
    async def weiter(anfrage: httpx.Request) -> httpx.Response:
        return server(anfrage)

    return asyncio.run(https_zuerst.senden_async(request, weiter))


@pytest.fixture(params=[_synchron, _asynchron], ids=["synchron", "asynchron"])
def senden(request: pytest.FixtureRequest) -> Callable[[Server, str], httpx.Response]:
    return lambda server, adresse=ADRESSE, methode="GET": request.param(httpx.Request(methode, adresse), server)


def test_https_antwortet_und_bleibt(senden: Callable[..., httpx.Response]) -> None:
    server = Server(200)

    assert senden(server).status_code == 200
    assert senden(server).status_code == 200

    assert server.schemata == ["https", "https"]
    assert str(server.anfragen[0].url) == "https://rat.example.de/datei/1.pdf"


@pytest.mark.parametrize("fehler", [httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout])
def test_wer_https_kann_faellt_nie_auf_http_zurueck(
    senden: Callable[..., httpx.Response], fehler: type[Exception]
) -> None:
    server = Server(200)
    senden(server)
    server.antworten["https"] = fehler

    with pytest.raises(fehler):
        senden(server)

    assert "http" not in server.schemata


@pytest.mark.parametrize("fehler", [httpx.ConnectError, httpx.ConnectTimeout])
def test_ohne_https_geht_der_abruf_ueber_http(senden: Callable[..., httpx.Response], fehler: type[Exception]) -> None:
    server = Server(fehler)

    assert senden(server).status_code == 200
    assert senden(server).status_code == 200

    # Nur der erste Kontakt braucht zwei Anfragen
    assert server.schemata == ["https", "http", "http"]


def test_nach_einem_tag_wird_https_wieder_versucht(monkeypatch: pytest.MonkeyPatch) -> None:
    uhr = [0.0]
    monkeypatch.setattr(https_zuerst, "GEDAECHTNIS", https_zuerst.Gedaechtnis(lambda: uhr[0]))
    server = Server(httpx.ConnectError)
    _synchron(httpx.Request("GET", ADRESSE), server)
    server.antworten["https"] = 200

    uhr[0] = https_zuerst.NUR_HTTP_SEKUNDEN - 1
    _synchron(httpx.Request("GET", ADRESSE), server)
    uhr[0] = https_zuerst.NUR_HTTP_SEKUNDEN + 1
    _synchron(httpx.Request("GET", ADRESSE), server)

    assert server.schemata == ["https", "http", "http", "https"]


def test_anderer_inhalt_ueber_https_heisst_nur_http(
    senden: Callable[..., httpx.Response], gedaechtnis: https_zuerst.Gedaechtnis
) -> None:
    """Der Webserver antwortet über HTTPS mit einer anderen Seite (404), über HTTP mit der Datei."""
    server = Server(404)

    assert senden(server).status_code == 200
    assert gedaechtnis.kann_https("rat.example.de") is False


def test_scheitert_beides_bleibt_der_host_unbekannt(
    senden: Callable[..., httpx.Response], gedaechtnis: https_zuerst.Gedaechtnis
) -> None:
    assert senden(Server(404, 404)).status_code == 404
    assert gedaechtnis.kann_https("rat.example.de") is None


@pytest.mark.parametrize("status", [429, 503])
def test_ueberlastung_loest_keine_zweite_anfrage_aus(
    senden: Callable[..., httpx.Response], gedaechtnis: https_zuerst.Gedaechtnis, status: int
) -> None:
    server = Server(status)

    assert senden(server).status_code == status
    assert server.schemata == ["https"]
    assert gedaechtnis.kann_https("rat.example.de") is None


def test_umleitung_zurueck_auf_http_laeuft_nicht_im_kreis(senden: Callable[..., httpx.Response]) -> None:
    server = Server(ADRESSE)

    assert senden(server).status_code == 200
    assert server.schemata == ["https", "http"]


@pytest.mark.parametrize(
    "adresse",
    [
        "https://rat.example.de/a",
        "http://rat.example.de:8080/a",
        "http://192.0.2.7/a",
        "http://[2001:db8::7]/a",
        "http://mandari/a",
    ],
)
def test_unveraendert_bleiben(senden: Callable[..., httpx.Response], adresse: str) -> None:
    server = Server(200)

    senden(server, adresse)

    assert [str(anfrage.url) for anfrage in server.anfragen] == [adresse]


def test_nur_lesende_anfragen(senden: Callable[..., httpx.Response]) -> None:
    server = Server(200)

    senden(server, ADRESSE, "POST")

    assert server.schemata == ["http"]


@pytest.mark.parametrize("sperre", [ziel.BlockedDestinationError, ziel.UnresolvableHostError])
def test_gesperrtes_ziel_wird_nicht_ueber_http_versucht(
    senden: Callable[..., httpx.Response], sperre: type[Exception]
) -> None:
    server = Server(sperre)

    with pytest.raises(sperre):
        senden(server)

    assert server.schemata == ["https"]


def test_erster_versuch_wartet_hoechstens_kurz_auf_die_verbindung() -> None:
    server = Server(200)
    grenzen = {"connect": 60.0, "read": 60.0, "write": None, "pool": None}
    for _ in range(2):
        _synchron(httpx.Request("GET", ADRESSE, extensions={"timeout": dict(grenzen)}), server)

    erste, zweite = (anfrage.extensions["timeout"] for anfrage in server.anfragen)
    assert erste == {**grenzen, "connect": https_zuerst.ERSTER_VERSUCH_SEKUNDEN}
    assert zweite == grenzen


def test_transport_des_ingestors_nutzt_https_zuerst(monkeypatch: pytest.MonkeyPatch) -> None:
    server = Server(200)

    async def echt(selbst: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        return server(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", echt)

    async def abruf() -> httpx.Response:
        async with httpx.AsyncClient(transport=ziel.PinnedAsyncTransport()) as client:
            return await client.get(ADRESSE)

    antwort = asyncio.run(abruf())

    assert server.schemata == ["https"]
    # Für den Aufrufer bleibt es die Adresse der Quelle (Kennungen, Zwischenspeicher)
    assert str(antwort.url) == ADRESSE
