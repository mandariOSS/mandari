# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abrufe bei fremden Servern: geprüfte Adresse, begrenztes Lesen.

- Der geschützte Client verbindet nur mit der Adresse, die die Zielprüfung bestanden hat: Der Verbindungsaufbau löst
  den Namen selbst auf und prüft; ein Name, der nicht auflösbar ist oder (auch nur teilweise) ins interne Netz zeigt,
  bekommt keine Verbindung.
- Antworten werden gestreamt und höchstens bis zur Grenze des Aufrufers gelesen (robots.txt, Personenfotos); mehrfach
  kodierte Antworten weisen wir ab.
- Personenfotos gehen über den geschützten Client, schon bei der ersten Anfrage.
"""

from __future__ import annotations

import gzip
import socket
import time
import tracemalloc
from typing import Any

import httpcore
import httpx
import pytest
from mandari_oparl.robots import MAX_BYTES, Decision

from insight_core.models import OParlBody, OParlPerson, OParlSource
from insight_core.services import host_pacing, person_photos, redirects, robots, safe_fetch

OEFFENTLICH = "93.184.215.14"


def _aufloesung(monkeypatch: pytest.MonkeyPatch, *antworten: list[str]) -> list[str]:
    """``getaddrinfo`` liefert je Aufruf die nächste Antwort (die letzte bleibt); zurück kommen die gefragten Namen."""
    gefragt: list[str] = []
    folge = list(antworten)

    def getaddrinfo(host: str, *args: Any, **kwargs: Any) -> list[Any]:
        gefragt.append(host)
        adressen = folge.pop(0) if len(folge) > 1 else folge[0]
        if not adressen:
            raise socket.gaierror("nicht auflösbar")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (adresse, 0)) for adresse in adressen]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    return gefragt


def _verbindungen(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int]]:
    """Verbindungsversuche aufzeichnen, ohne dass eine echte Verbindung entsteht."""
    verbunden: list[tuple[str, int]] = []

    def connect_tcp(self: Any, host: str, port: int, **kwargs: Any) -> Any:
        verbunden.append((host, port))
        raise httpcore.ConnectError("Test: keine echte Verbindung")

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect_tcp)
    return verbunden


# --- Bindung an die geprüfte Adresse -------------------------------------------------------------------


def test_verbindung_geht_an_die_geprüfte_adresse(monkeypatch: pytest.MonkeyPatch) -> None:
    _aufloesung(monkeypatch, [OEFFENTLICH, "2606:2800:21f:cb07:6820:80da:af6b:8b2c"])
    verbunden = _verbindungen(monkeypatch)

    with safe_fetch.guarded_client() as client, pytest.raises(httpx.ConnectError):
        client.get("https://ris.example.org/datei.pdf")

    # Die geprüften Adressen der Reihe nach, IPv4 zuerst; nie der Name. Ist die erste nicht erreichbar, folgt die
    # nächste aus derselben Auflösung.
    assert verbunden == [(OEFFENTLICH, 443), ("2606:2800:21f:cb07:6820:80da:af6b:8b2c", 443)]


def test_verbindungsversuche_teilen_sich_die_zeitgrenze(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mehrere geprüfte Adressen verlängern den Verbindungsaufbau nicht über die Zeitgrenze des Aufrufers."""
    _aufloesung(monkeypatch, [OEFFENTLICH, "93.184.215.15", "93.184.215.16", "93.184.215.17"])
    grenzen: list[float] = []
    uhr = [1000.0]

    def connect_tcp(self: Any, host: str, port: int, timeout: float | None = None, **kwargs: Any) -> Any:
        assert timeout is not None
        grenzen.append(timeout)
        # Der Versuch schöpft seine Zeit aus, bevor er scheitert
        uhr[0] += timeout
        raise httpcore.ConnectTimeout("Test: keine echte Verbindung")

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect_tcp)
    monkeypatch.setattr(safe_fetch, "_now", lambda: uhr[0])

    grenze = httpx.Timeout(30.0, connect=8.0)
    with safe_fetch.guarded_client(timeout=grenze) as client, pytest.raises(httpx.ConnectTimeout):
        client.get("https://ris.example.org/datei.pdf")

    assert grenzen == [pytest.approx(2.0)] * 4
    assert sum(grenzen) == pytest.approx(8.0)

    # Eine einzige Adresse bekommt die ganze Zeit, wie bisher
    grenzen.clear()
    _aufloesung(monkeypatch, [OEFFENTLICH])
    grenze = httpx.Timeout(30.0, connect=8.0)
    with safe_fetch.guarded_client(timeout=grenze) as client, pytest.raises(httpx.ConnectTimeout):
        client.get("https://ris.example.org/datei.pdf")
    assert grenzen == [pytest.approx(8.0)]


def test_zweite_aufloesung_ins_interne_netz_bekommt_keine_verbindung(monkeypatch: pytest.MonkeyPatch) -> None:
    """Die Prüfung vor der Anfrage sieht eine öffentliche Adresse, der Verbindungsaufbau danach eine interne."""
    _aufloesung(monkeypatch, [OEFFENTLICH], ["127.0.0.1"])
    verbunden = _verbindungen(monkeypatch)

    with safe_fetch.guarded_client() as client, pytest.raises(safe_fetch.BlockedDestinationError) as fehler:
        client.get("http://wechselhaft.example.org/geheim")

    assert verbunden == []
    assert str(fehler.value.request.url) == "http://wechselhaft.example.org/geheim"


def test_nicht_aufloesbarer_name_bekommt_keine_verbindung(monkeypatch: pytest.MonkeyPatch) -> None:
    _aufloesung(monkeypatch, [])
    verbunden = _verbindungen(monkeypatch)

    with safe_fetch.guarded_client() as client, pytest.raises(safe_fetch.BlockedDestinationError):
        client.get("http://unbekannt.example.org/")

    assert verbunden == []


def test_eigener_host_bleibt_ausgenommen(monkeypatch: pytest.MonkeyPatch, settings: Any) -> None:
    settings.SITE_URL = "https://mandari.example.org"
    gefragt = _aufloesung(monkeypatch, ["10.0.0.5"])
    verbunden = _verbindungen(monkeypatch)

    with safe_fetch.guarded_client() as client, pytest.raises(httpx.ConnectError):
        client.get("https://mandari.example.org/datei.pdf")

    # Ohne eigene Auflösung und ohne Bindung: Die Verbindung geht wie bisher an den Namen
    assert (gefragt, verbunden) == ([], [("mandari.example.org", 443)])


def test_eigener_transport_ersetzt_die_bindung() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b"ok"))

    with safe_fetch.guarded_client(transport=transport) as client:
        assert client.get(f"http://{OEFFENTLICH}/").content == b"ok"


# --- Begrenztes Lesen ----------------------------------------------------------------------------------


def _antwort(inhalt: bytes, **kopf: str) -> httpx.Response:
    client = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=inhalt, headers=kopf))
    )
    return client.send(client.build_request("GET", "https://ris.example.org/x"), stream=True)


def test_lesen_endet_an_der_grenze() -> None:
    assert redirects.read_limited(_antwort(b"a" * 1000), 1000) == b"a" * 1000
    with pytest.raises(redirects.ResponseTooLargeError):
        redirects.read_limited(_antwort(b"a" * 1001), 1000)
    assert redirects.read_limited(_antwort(b"a" * 5000), 1000, truncate=True) == b"a" * 1000


def test_gesamtfrist_gilt_auch_fuer_eine_troepfelnde_antwort(monkeypatch: pytest.MonkeyPatch) -> None:
    uhr = [100.0]
    geliefert = [0]

    class Troepfelnd(httpx.SyncByteStream):
        def __iter__(self) -> Any:
            # Ein Byte je neun Sekunden: unter jedem Lese-Timeout, aber weit über der Gesamtfrist
            for _ in range(2000):
                uhr[0] += 9.0
                geliefert[0] += 1
                yield b"a"

    monkeypatch.setattr(time, "monotonic", lambda: uhr[0])
    antwort = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=Troepfelnd()))
    ).send(httpx.Request("GET", "https://ris.example.org/x"), stream=True)

    with pytest.raises(httpx.ReadTimeout):
        redirects.read_limited(antwort, 1024 * 1024, deadline=uhr[0] + 60.0)

    # Abbruch kurz nach der Frist, nicht erst nach dem Ende der Antwort
    assert geliefert[0] <= 8


@pytest.mark.parametrize("statuszeile", [b"HTTP/1.1 200 OK", b"HTTP/2.0 200 OK"])
def test_gesamtfrist_unterbricht_einen_blockierten_lesevorgang(statuszeile: bytes) -> None:
    """Der Server schickt nur die Rahmung der Antwort, Byte für Byte: Kein Stück kommt an, die Frist greift trotzdem."""
    import threading

    lauscher = socket.socket()
    lauscher.bind(("127.0.0.1", 0))
    lauscher.listen(1)
    fertig = threading.Event()

    def bedienen() -> None:
        verbindung, _ = lauscher.accept()
        try:
            verbindung.recv(4096)
            # Die Version in der Statuszeile schreibt der Server; sie darf die Grenze nicht abschalten
            verbindung.sendall(statuszeile + b"\r\nTransfer-Encoding: chunked\r\n\r\n")
            # Chunk-Größe als endlose Ziffernfolge: unter jedem Lese-Timeout, aber ohne je Daten zu liefern
            while not fertig.wait(0.2):
                verbindung.sendall(b"0")
        except OSError:
            pass
        finally:
            verbindung.close()

    faden = threading.Thread(target=bedienen, daemon=True)
    faden.start()
    try:
        with httpx.Client(timeout=httpx.Timeout(5.0)) as client:
            adresse = f"http://127.0.0.1:{lauscher.getsockname()[1]}/foto.jpg"
            antwort = client.send(client.build_request("GET", adresse), stream=True)
            beginn = time.monotonic()
            try:
                with pytest.raises(httpx.ReadTimeout):
                    redirects.read_limited(antwort, 1024 * 1024, deadline=time.monotonic() + 0.6)
            finally:
                antwort.close()
            # Abbruch zur Frist, nicht erst nach dem Lese-Timeout und nicht nie
            assert time.monotonic() - beginn < 3.0
            # Die Verbindung liest danach wieder mit ihren eigenen Zeitgrenzen (sie kann im Pool bleiben)
            assert "read" not in vars(antwort.extensions["network_stream"])
    finally:
        fertig.set()
        lauscher.close()
        faden.join(timeout=5)


def test_stark_komprimierte_antwort_wird_nicht_ganz_entpackt() -> None:
    gepackt = gzip.compress(bytes(200 * 1024 * 1024))
    assert len(gepackt) < 300 * 1024
    antwort = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, stream=httpx.ByteStream(gepackt), headers={"Content-Encoding": "gzip"})
        )
    ).send(httpx.Request("GET", "https://ris.example.org/x"), stream=True)

    tracemalloc.start()
    with pytest.raises(redirects.ResponseTooLargeError):
        redirects.read_limited(antwort, 1024 * 1024)
    _aktuell, spitze = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert spitze < 20 * 1024 * 1024


def _kodiert(inhalt: bytes, kodierung: str) -> httpx.Response:
    return httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, stream=httpx.ByteStream(inhalt), headers={"Content-Encoding": kodierung}
            )
        )
    ).send(httpx.Request("GET", "https://ris.example.org/x"), stream=True)


@pytest.mark.parametrize("kodierung", ["gzip, gzip", "br", "zstd"])
def test_mehrfach_und_fremd_kodierte_antworten_werden_abgewiesen(kodierung: str) -> None:
    with pytest.raises(httpx.DecodingError):
        redirects.read_limited(_kodiert(b"x", kodierung), 1000)


def test_gzip_und_deflate_werden_entpackt() -> None:
    import zlib

    text = b"User-agent: *\nDisallow: /intern\n" * 100
    assert redirects.read_limited(_kodiert(gzip.compress(text), "gzip"), 10_000) == text
    assert redirects.read_limited(_kodiert(zlib.compress(text), "deflate"), 10_000) == text
    assert redirects.read_limited(_kodiert(gzip.compress(text), "gzip"), 100, truncate=True) == text[:100]
    with pytest.raises(httpx.DecodingError):
        redirects.read_limited(_kodiert(b"kein gzip", "gzip"), 1000)


def test_deflate_ohne_zlib_huelle_wird_gelesen() -> None:
    """Manche Server senden unter „deflate“ den rohen Strom (RFC 1951); ``httpx`` las ihn, wir lesen ihn weiter."""
    import zlib

    text = b"Vorlage 2026/0815 " * 500
    packer = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    roh = packer.compress(text) + packer.flush()

    assert redirects.read_limited(_kodiert(roh, "deflate"), 20_000) == text
    assert b"".join(redirects.iter_decoded(_kodiert(roh, "deflate"))) == text
    assert b"".join(redirects.iter_decoded(_kodiert(zlib.compress(text), "deflate"))) == text
    with pytest.raises(redirects.ResponseTooLargeError):
        redirects.read_limited(_kodiert(roh, "deflate"), 100)


def _in_teilen(inhalt: bytes, kodierung: str, groesse: int) -> httpx.Response:
    """Antwort, deren Rumpf in Stücken von ``groesse`` Bytes aus dem Netz kommt."""

    class Strom(httpx.SyncByteStream):
        def __iter__(self) -> Any:
            for anfang in range(0, len(inhalt), groesse):
                yield inhalt[anfang : anfang + groesse]

    return httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, stream=Strom(), headers={"Content-Encoding": kodierung})
        )
    ).send(httpx.Request("GET", "https://ris.example.org/x"), stream=True)


def test_deflate_wird_auch_byteweise_erkannt() -> None:
    import zlib

    text = b"Niederschrift " * 200
    packer = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    roh = packer.compress(text) + packer.flush()

    assert b"".join(redirects.iter_decoded(_in_teilen(roh, "deflate", 1))) == text
    assert redirects.read_limited(_in_teilen(zlib.compress(text), "deflate", 1), 10_000) == text


class _Gezaehlt:
    """Entpacker, der nach zu vielen Aufrufen abbricht: Aus einer Endlosschleife wird ein gescheiterter Test."""

    def __init__(self, echter: Any) -> None:
        self._echter = echter
        self._aufrufe = 0

    def decompress(self, data: bytes, max_length: int) -> bytes:
        self._aufrufe += 1
        assert self._aufrufe <= 200, "das Entpacken endet nicht"
        return bytes(self._echter.decompress(data, max_length))

    @property
    def unconsumed_tail(self) -> bytes:
        return bytes(self._echter.unconsumed_tail)

    @property
    def eof(self) -> bool:
        return bool(self._echter.eof)


@pytest.mark.parametrize(
    "anhang",
    [b"!", b"\x00" * 512, gzip.compress(b"zweites Glied")],
    ids=["ein Byte", "Füllbytes", "weiteres gzip-Glied"],
)
def test_daten_hinter_dem_ende_des_gepackten_stroms_beenden_das_lesen(
    anhang: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Sendet ein Server nach dem Ende des gzip-Stroms noch etwas, endet das Lesen mit dem Inhalt des Stroms.

    Nach einem vollen Stück blieb der Anhang sonst für immer als unverbrauchte Eingabe stehen: Die Schleife lief
    ohne Ausgabe weiter und endete nie.
    """
    echter_entpacker = redirects._decoder
    monkeypatch.setattr(redirects, "_decoder", lambda response: _Gezaehlt(echter_entpacker(response)))
    inhalt = b"x" * 3000
    gepackt = gzip.compress(inhalt) + anhang

    assert b"".join(redirects.iter_decoded(_kodiert(gepackt, "gzip"), max_chunk=1000)) == inhalt
    assert b"".join(redirects.iter_decoded(_in_teilen(gepackt, "gzip", 7), max_chunk=1000)) == inhalt
    assert redirects.read_limited(_kodiert(gepackt, "gzip"), 10_000) == inhalt
    assert redirects.read_limited(_in_teilen(gepackt, "gzip", 7), 10_000) == inhalt


def _danach_fehler(gepackt: bytes, kodierung: str) -> httpx.Response:
    """Antwort, deren Rumpf nach dem gepackten Inhalt nicht weiter gelesen werden darf."""

    class Strom(httpx.SyncByteStream):
        def __iter__(self) -> Any:
            yield gepackt
            raise AssertionError("nach dem Ende des gepackten Stroms wurde weitergelesen")

    return httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, stream=Strom(), headers={"Content-Encoding": kodierung})
        )
    ).send(httpx.Request("GET", "https://ris.example.org/x"), stream=True)


def test_nach_dem_ende_des_gepackten_stroms_wird_nichts_mehr_gelesen() -> None:
    """Füllstücke hinter einem kleinen gepackten Inhalt ergäben keine Ausgabe und zählten nie gegen die Grenze."""
    import zlib

    inhalt = b"Tagesordnung"
    packer = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    roh = packer.compress(inhalt) + packer.flush()

    for gepackt, kodierung in ((gzip.compress(inhalt), "gzip"), (zlib.compress(inhalt), "deflate"), (roh, "deflate")):
        assert redirects.read_limited(_danach_fehler(gepackt, kodierung), 1000) == inhalt
        assert b"".join(redirects.iter_decoded(_danach_fehler(gepackt, kodierung))) == inhalt


def test_robots_txt_wird_nur_bis_zur_grenze_gelesen(monkeypatch: pytest.MonkeyPatch, echte_robots: Any) -> None:
    gross = b"User-agent: *\nDisallow: /intern\n" + b"# Kommentar\n" * 500_000
    assert len(gross) > 4 * MAX_BYTES
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=gross))
    monkeypatch.setattr(safe_fetch, "guarded_client", lambda **kwargs: httpx.Client(transport=transport, **kwargs))
    monkeypatch.setattr("insight_core.services.host_pacing.wait", lambda *a, **k: True)

    status, body = robots._fetch("https://ris.example.org/datei.pdf", robots.USER_AGENT)

    assert status == 200
    assert len(body) == MAX_BYTES and body.startswith(b"User-agent: *")


# --- Personenfotos -------------------------------------------------------------------------------------


def test_fotoabruf_nutzt_den_geschuetzten_client() -> None:
    with person_photos._client() as client:
        assert isinstance(client._transport, safe_fetch.PinnedTransport)
        assert client.event_hooks["request"] == [safe_fetch._check_request]


@pytest.mark.django_db
def test_zu_grosses_foto_wird_nicht_ganz_gelesen(monkeypatch: pytest.MonkeyPatch) -> None:
    source = OParlSource.objects.create(name="Foto-RIS", url="https://ris.foto.example/oparl/system")
    body = OParlBody.objects.create(
        external_id="https://ris.foto.example/oparl/body/1", source=source, name="Fotostadt"
    )
    person = OParlPerson.objects.create(
        external_id="https://ris.foto.example/oparl/person/1",
        body=body,
        name="Anna Foto",
        raw_json={"image": "https://ris.foto.example/fotos/anna.jpg"},
    )
    gross = bytes(person_photos.MAX_BYTES + 1)
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, content=gross, headers={"Content-Type": "image/jpeg"})
    )
    monkeypatch.setattr(robots, "check", lambda *a, **k: Decision(True, "parsed"))
    monkeypatch.setattr(host_pacing, "wait", lambda *a, **k: True)

    with httpx.Client(transport=transport) as client:
        ergebnis = person_photos.fetch_person_photo(person, client=client)

    person.refresh_from_db()
    assert ergebnis == "error"
    assert person.photo_error == "Leere oder zu große Datei"
