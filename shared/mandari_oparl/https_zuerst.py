# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abrufe bei Quellen gehen zuerst über HTTPS, auch wenn die Quelle eine http://-Adresse nennt (Issue #1950).

Manche Ratsinformationssysteme schreiben http://-Adressen in ihre Daten, obwohl derselbe Server HTTPS kann. Der
Transport beider Abrufwege (``mandari_oparl.ziel`` im Ingestor, ``insight_core.services.safe_fetch`` in der Anwendung)
schickt solche Anfragen deshalb zuerst an die https://-Adresse und merkt sich je Host, was herauskam:

- HTTPS antwortet: Der Host gilt bis zum Ende des Prozesses als HTTPS-fähig. Scheitert später eine Anfrage, ist das ein
  Abruffehler, kein Anlass für HTTP. Wer die Verbindung stört, erzwingt so keinen Klartext.
- HTTPS geht nicht (keine Verbindung, ungültiges Zertifikat, andere Antwort als über HTTP, Umleitung zurück auf
  dieselbe http://-Adresse): Der Host gilt :data:`NUR_HTTP_SEKUNDEN` lang als „nur HTTP“, danach fragt der nächste
  Abruf wieder zuerst über HTTPS.

Eine https://-Adresse wird nie zu http://. Unverändert bleiben Adressen mit eigenem Port, IP-Adressen und Namen ohne
Punkt (Dienste im internen Netz einer Installation) sowie andere Methoden als GET und HEAD.

Für den Aufrufer ändert sich nichts: Kennungen, Takt je Host und robots.txt richten sich weiter nach der Adresse, die
die Quelle nennt. Nur beim ersten Kontakt mit einem Host kann eine zweite Anfrage nötig sein.
"""

from __future__ import annotations

import ipaddress
import logging
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Final

import httpx

logger = logging.getLogger(__name__)

#: So lange gilt ein Host als „nur HTTP“, bevor ein Abruf HTTPS erneut versucht
NUR_HTTP_SEKUNDEN: Final = 24 * 3600.0
#: Höchstens so lange wartet der erste Versuch auf die Verbindung: Ein Server ohne HTTPS verwirft Pakete an Port 443
#: oft stumm, und die Zeitgrenze des Aufrufers (bis 60 s) wäre dafür zu lang
ERSTER_VERSUCH_SEKUNDEN: Final = 10.0
#: Überlastung und Drosselung sagen nichts darüber, ob der Host HTTPS kann: keine zweite Anfrage, nichts merken
_VORUEBERGEHEND: Final = frozenset({429, 503})


class Gedaechtnis:
    """Je Host: kann er HTTPS? ``None`` heißt: noch nicht bekannt. Gilt für alle Threads eines Prozesses."""

    def __init__(self, uhr: Callable[[], float] = time.monotonic) -> None:
        self._uhr = uhr
        self._sperre = threading.Lock()
        self._https: set[str] = set()
        self._nur_http: dict[str, float] = {}

    def kann_https(self, host: str) -> bool | None:
        with self._sperre:
            if host in self._https:
                return True
            bis = self._nur_http.get(host)
            if bis is None:
                return None
            if bis <= self._uhr():
                del self._nur_http[host]
                return None
            return False

    def merke(self, host: str, *, https: bool) -> None:
        with self._sperre:
            if https:
                self._https.add(host)
                self._nur_http.pop(host, None)
            elif host not in self._https:
                self._nur_http[host] = self._uhr() + NUR_HTTP_SEKUNDEN

    def leeren(self) -> None:
        """Alles vergessen (Tests)."""
        with self._sperre:
            self._https.clear()
            self._nur_http.clear()


#: Gemeinsames Gedächtnis aller Transporte des Prozesses
GEDAECHTNIS: Final = Gedaechtnis()


def _betrifft(request: httpx.Request) -> bool:
    url = request.url
    if url.scheme != "http" or url.port is not None or request.method not in ("GET", "HEAD"):
        return False
    if "." not in url.host.rstrip("."):
        return False
    try:
        ipaddress.ip_address(url.host)
    except ValueError:
        return True
    return False


def _host(request: httpx.Request) -> str:
    return request.url.host.lower().rstrip(".")


def _ueber_https(request: httpx.Request, *, erster_versuch: bool) -> httpx.Request:
    """Dieselbe Anfrage an die https://-Adresse; Kopfzeilen, Inhalt und Zeitgrenzen bleiben."""
    erweiterungen = dict(request.extensions)
    grenzen = erweiterungen.get("timeout")
    if erster_versuch and isinstance(grenzen, dict):
        verbinden = grenzen.get("connect")
        kurz = ERSTER_VERSUCH_SEKUNDEN if verbinden is None else min(verbinden, ERSTER_VERSUCH_SEKUNDEN)
        erweiterungen["timeout"] = {**grenzen, "connect": kurz}
    return httpx.Request(
        request.method,
        request.url.copy_with(scheme="https"),
        headers=request.headers,
        stream=request.stream,
        extensions=erweiterungen,
    )


def _kein_https(fehler: httpx.TransportError) -> bool:
    """
    Spricht der Fehler des ersten Versuchs dafür, dass der Host kein HTTPS kann? Ein gesperrtes oder nicht auflösbares
    Ziel (``BlockedDestinationError``) wäre über HTTP dasselbe und bleibt ein Fehler.
    """
    from mandari_oparl.ziel import BlockedDestinationError

    return isinstance(fehler, httpx.ConnectError | httpx.ConnectTimeout) and not isinstance(
        fehler, BlockedDestinationError
    )


def _zurueck_auf_http(request: httpx.Request, antwort: httpx.Response) -> bool:
    """Leitet der Server die https://-Adresse auf genau dieselbe http://-Adresse um?"""
    ziel = antwort.headers.get("location", "")
    return antwort.is_redirect and ziel.startswith("http://") and httpx.URL(ziel) == request.url


def _nur_http(request: httpx.Request, grund: str) -> None:
    GEDAECHTNIS.merke(_host(request), https=False)
    logger.warning("%s: kein HTTPS (%s), Abruf über HTTP", _host(request), grund)


def senden(request: httpx.Request, weiter: Callable[[httpx.Request], httpx.Response]) -> httpx.Response:
    """``request`` über ``weiter`` (den eigentlichen Transport) senden, zuerst über HTTPS."""
    kann = GEDAECHTNIS.kann_https(_host(request)) if _betrifft(request) else False
    if kann is False:
        return weiter(request)
    try:
        antwort = weiter(_ueber_https(request, erster_versuch=kann is None))
    except httpx.TransportError as fehler:
        if kann or not _kein_https(fehler):
            raise
        _nur_http(request, type(fehler).__name__)
        return weiter(request)
    if kann or antwort.status_code in _VORUEBERGEHEND:
        return antwort
    if antwort.status_code < 400 and not _zurueck_auf_http(request, antwort):
        GEDAECHTNIS.merke(_host(request), https=True)
        return antwort
    antwort.close()
    vergleich = weiter(request)
    _vergleichen(request, antwort, vergleich)
    return vergleich


async def senden_async(
    request: httpx.Request, weiter: Callable[[httpx.Request], Awaitable[httpx.Response]]
) -> httpx.Response:
    """Wie :func:`senden` für ``httpx.AsyncClient``."""
    kann = GEDAECHTNIS.kann_https(_host(request)) if _betrifft(request) else False
    if kann is False:
        return await weiter(request)
    try:
        antwort = await weiter(_ueber_https(request, erster_versuch=kann is None))
    except httpx.TransportError as fehler:
        if kann or not _kein_https(fehler):
            raise
        _nur_http(request, type(fehler).__name__)
        return await weiter(request)
    if kann or antwort.status_code in _VORUEBERGEHEND:
        return antwort
    if antwort.status_code < 400 and not _zurueck_auf_http(request, antwort):
        GEDAECHTNIS.merke(_host(request), https=True)
        return antwort
    await antwort.aclose()
    vergleich = await weiter(request)
    _vergleichen(request, antwort, vergleich)
    return vergleich


def _vergleichen(request: httpx.Request, https: httpx.Response, http: httpx.Response) -> None:
    """
    Erster Kontakt, über HTTPS ein Fehler: Liefert HTTP den Inhalt, bedient der Server über HTTPS etwas anderes. Scheitert
    beides, liegt es an der Adresse; dann bleibt der Host unbekannt, und der nächste Abruf entscheidet.
    """
    if _auf_https(http):
        GEDAECHTNIS.merke(_host(request), https=True)
    elif http.status_code < 400:
        _nur_http(request, f"HTTP-Status {https.status_code}")


def _auf_https(antwort: httpx.Response) -> bool:
    return antwort.is_redirect and antwort.headers.get("location", "").startswith("https://")
