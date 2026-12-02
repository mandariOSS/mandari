# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Verwaltung in einer anderen mandari-Installation (Issue #542).

Arbeitet die Verwaltung mit mandari Session in einer anderen Installation, verbindet sich die Fraktion mit Adresse der
Installation und Einreichungs-Token (``AdministrationConnection`` in der Betriebsart ``entfernt``). Work sendet dann
dieselben Befehle wie im selben Prozess, nur mit dem ``HttpClient`` an den Weg zwischen Installationen
(``/api/v1/befehle/``, ``apps/session/api/verbund.py`` der Gegenstelle), und liest den Rückmeldestand mit demselben
Token über die Session-API v1.

- ``pruefen``: Verbindung prüfen (``GET /api/v1/befehle/``): Mandant, Name, erlaubte Befehle und die Adresse des
  Rückmeldestands. Gespeichert wird nur, was hier geprüft wurde; von der Adresse des Rückmeldestands nur der Pfad, an
  die eingetragene Adresse gehängt (eine Installation hinter einem Proxy nennt sonst womöglich ihren inneren Namen).
- ``client``: ``HttpClient`` für Befehle mit dem Token der Verbindung.
- ``rueckmeldung_holen``: Rückmeldestand eines Antrags.

**Schutz** bei jedem Aufruf: nur ``https`` (``http`` nur mit ``VERWALTUNG_HTTP_ERLAUBT``, für Entwicklung und Tests),
keine Adressen im eigenen oder einem internen Netz (``insight_core.services.safe_fetch``, streng: Name auflösen,
prüfen und nur mit der geprüften Adresse verbinden), keine Weiterleitungen, Verbindungsaufbau höchstens 5 s und jeder
Aufruf insgesamt höchstens ``GESAMTFRIST`` Sekunden, Antworten höchstens ``MAX_ANTWORT`` Bytes, auch entpackt
(``insight_core.services.redirects.read_limited``: nur gzip und deflate, nie mehrfach kodiert). Die Adresse des
Rückmeldestands muss zur Adresse der Installation gehören. In der Demo-Instanz (``DEMO_INSTANCE``) sind Verbindungen zu
anderen Installationen abgeschaltet.

Fehler sind ``VerwaltungError`` mit festem Code und festem Satz, nie mit Inhalten der Gegenstelle; ``retry_after``
nennt eine Wartezeit der Gegenstelle (``Retry-After``).
"""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Final
from urllib.parse import urlsplit

import httpx
from django.conf import settings

from hub.commands import HttpClient

#: Pfad des Wegs zwischen Installationen bei der Gegenstelle
PFAD_BEFEHLE: Final = "/api/v1/befehle/"
TIMEOUT: Final = httpx.Timeout(10.0, connect=5.0)
#: Längste Dauer eines Aufrufs, vom Senden bis zur gelesenen Antwort (auch bei einer tröpfelnden Gegenstelle)
GESAMTFRIST: Final = 15.0
#: Größte Antwort, die gelesen wird (Quittung, Verbindung, Rückmeldestand)
MAX_ANTWORT: Final = 1024 * 1024
MAX_ADRESSE: Final = 300
#: Länge der gespeicherten Adresse des Rückmeldestands (``AdministrationConnection.remote_feedback_url``)
MAX_RUECKMELDEADRESSE: Final = 500
USER_AGENT: Final = "mandari-work (Einreichung)"
#: Längste Wartezeit der Gegenstelle, die übernommen wird (ein Tag)
MAX_WARTEN: Final = 24 * 60 * 60
TOKEN_LAENGE: Final = 64

MANDANT: Final = re.compile(r"session:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

#: Feste Meldungen je Code (nie mit Inhalten der Gegenstelle)
MELDUNGEN: Final[dict[str, str]] = {
    "adresse": "Bitte die vollständige Adresse der Installation angeben, z. B. https://ris.stadt.example.",
    "nur_https": "Die Installation der Verwaltung muss über https erreichbar sein.",
    "internes_netz": "Die Adresse zeigt in ein internes Netz. Solche Ziele sind nicht zulässig.",
    "token": "Der Token muss aus 64 Zeichen bestehen. Bitte den kompletten Token einfügen.",
    "anmeldung": "Die Verwaltung hat den Token abgelehnt (unbekannt, zurückgezogen oder abgelaufen).",
    "kein_recht": "Der Token erlaubt keine Antragseinreichung oder gilt nicht von dieser Installation aus.",
    "ueberlastet": "Die Installation der Verwaltung ist ausgelastet. Bitte später erneut versuchen.",
    "nicht_erreichbar": "Die Installation der Verwaltung ist nicht erreichbar. Bitte später erneut versuchen.",
    "antwort": "Die Installation der Verwaltung hat unerwartet geantwortet.",
    "nicht_gefunden": "Die Verwaltung kennt diese Einreichung nicht (mehr).",
    "demo": "In der Demo sind Verbindungen zu anderen Installationen abgeschaltet.",
}
#: Codes, bei denen Wiederholen nichts ändert, bis jemand die Verbindung neu einrichtet
DAUERHAFT: Final = frozenset({"anmeldung", "kein_recht"})


class VerwaltungError(Exception):
    """Aufruf bei der anderen Installation gescheitert; ``code`` aus ``MELDUNGEN``."""

    def __init__(self, code: str, *, retry_after: int | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.retry_after = retry_after

    @property
    def meldung(self) -> str:
        return MELDUNGEN.get(self.code, MELDUNGEN["antwort"])


@dataclass(frozen=True)
class Gegenstelle:
    """Was ``GET /api/v1/befehle/`` über die Verbindung sagt (geprüft)."""

    adresse: str
    mandant: str
    name: str
    kurzname: str
    rueckmeldung: str
    befehle: tuple[str, ...]


def abgeschaltet() -> bool:
    """In der Demo-Instanz gibt es keine Verbindungen zu anderen Installationen."""
    return bool(getattr(settings, "DEMO_INSTANCE", False))


def _http_erlaubt() -> bool:
    return bool(getattr(settings, "VERWALTUNG_HTTP_ERLAUBT", False))


def adresse_pruefen(roh: str) -> str:
    """Adresse der Installation (``https://host[:port][/pfad]``, ohne Schrägstrich am Ende) oder ``VerwaltungError``."""
    from insight_core.services import safe_fetch

    adresse = (roh or "").strip().rstrip("/")
    teile = urlsplit(adresse)
    if (
        not teile.hostname
        or teile.scheme not in ("http", "https")
        or teile.query
        or teile.fragment
        or teile.username
        or teile.password
        or len(adresse) > MAX_ADRESSE
    ):
        raise VerwaltungError("adresse")
    if teile.scheme != "https" and not _http_erlaubt():
        raise VerwaltungError("nur_https")
    try:
        port = teile.port
    except ValueError:
        raise VerwaltungError("adresse") from None
    try:
        safe_fetch.check_url_strict(adresse)
    except safe_fetch.BlockedDestinationError:
        raise VerwaltungError("internes_netz") from None
    # Eine Schreibweise je Installation: Host klein, ohne Standardport (Vergleich der Verbindung mit Einreichungen)
    host = teile.hostname.lower()
    host = f"[{host}]" if ":" in host else host
    standard = 443 if teile.scheme == "https" else 80
    netloc = host if port in (None, standard) else f"{host}:{port}"
    return f"{teile.scheme}://{netloc}{teile.path}"


class _Begrenzt(httpx.BaseTransport):
    """
    Liest jede Antwort höchstens ``MAX_ANTWORT`` Bytes weit, entpackt mitgezählt, und höchstens ``GESAMTFRIST``
    Sekunden lang; darüber bricht der Aufruf mit einem Fehler von httpx ab. Die Antwort geht entpackt weiter.
    """

    def __init__(self, innen: httpx.BaseTransport) -> None:
        self.innen = innen

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        from insight_core.services import redirects

        frist = time.monotonic() + GESAMTFRIST
        # Nur Kodierungen, die ``read_limited`` begrenzt entpackt
        request.headers["Accept-Encoding"] = redirects.ACCEPT_ENCODING
        antwort = self.innen.handle_request(request)
        antwort.request = request
        try:
            inhalt = redirects.read_limited(antwort, MAX_ANTWORT, deadline=frist)
        finally:
            antwort.close()
        kopf = [
            (name, wert)
            for name, wert in antwort.headers.multi_items()
            if name.lower() not in {"content-encoding", "content-length", "transfer-encoding"}
        ]
        return httpx.Response(antwort.status_code, headers=kopf, content=inhalt, request=request)

    def close(self) -> None:
        self.innen.close()


def transport() -> httpx.BaseTransport:
    """Transport für alle Aufrufe: streng geprüfte Ziele, begrenzte Antworten. Tests ersetzen diese Funktion."""
    from insight_core.services import safe_fetch

    return _Begrenzt(safe_fetch.StrictPinnedTransport())


def _zieladresse(adresse: str, url: str) -> str:
    """``url`` nur, wenn sie zur Installation unter ``adresse`` gehört (Schema, Host, Port, Pfad darunter)."""
    basis, ziel = urlsplit(adresse), urlsplit(url)
    if (ziel.scheme, ziel.netloc) != (basis.scheme, basis.netloc) or not ziel.path.startswith(basis.path or "/"):
        raise VerwaltungError("antwort")
    return url


def _abruf(adresse: str, url: str, token: str) -> tuple[int, Any, httpx.Headers]:
    """``GET url`` mit Token; (Status, JSON oder ``None``, Header). Netzfehler und Sperren als ``VerwaltungError``."""
    if abgeschaltet():
        raise VerwaltungError("demo")
    adresse_pruefen(adresse)
    kopf = {"Authorization": f"Bearer {token}", "Accept": "application/json", "User-Agent": USER_AGENT}
    try:
        with httpx.Client(transport=transport(), timeout=TIMEOUT, follow_redirects=False) as http:
            antwort = http.get(_zieladresse(adresse, url), headers=kopf)
    except httpx.HTTPError:
        raise VerwaltungError("nicht_erreichbar") from None
    try:
        daten = antwort.json()
    except ValueError:
        daten = None
    return antwort.status_code, daten, antwort.headers


def _fehler(status: int, kopf: httpx.Headers) -> VerwaltungError:
    if status == 401:
        return VerwaltungError("anmeldung")
    if status == 403:
        return VerwaltungError("kein_recht")
    if status == 404:
        return VerwaltungError("nicht_gefunden")
    if status in (429, 503):
        return VerwaltungError("ueberlastet", retry_after=warten(kopf.get("Retry-After")))
    if status >= 500:
        return VerwaltungError("nicht_erreichbar")
    return VerwaltungError("antwort")


def warten(wert: str | None) -> int | None:
    """Sekunden aus ``Retry-After`` (Zahl oder Datum), höchstens ``MAX_WARTEN``; ``None`` ohne gültige Angabe."""
    if not wert:
        return None
    wert = wert.strip()
    if wert.isdigit():
        return min(int(wert), MAX_WARTEN)
    try:
        zeitpunkt = parsedate_to_datetime(wert)
    except (TypeError, ValueError):
        return None
    if zeitpunkt.tzinfo is None:
        zeitpunkt = zeitpunkt.replace(tzinfo=UTC)
    return max(0, min(int((zeitpunkt - datetime.now(UTC)).total_seconds()), MAX_WARTEN))


def pruefen(adresse: str, token: str) -> Gegenstelle:
    """Verbindung mit Adresse und Token prüfen (siehe Moduldokumentation)."""
    if abgeschaltet():
        raise VerwaltungError("demo")
    adresse = adresse_pruefen(adresse)
    token = (token or "").strip()
    if len(token) != TOKEN_LAENGE:
        raise VerwaltungError("token")
    status, daten, kopf = _abruf(adresse, f"{adresse}{PFAD_BEFEHLE}", token)
    if status != 200:
        raise _fehler(status, kopf)
    if not isinstance(daten, Mapping):
        raise VerwaltungError("antwort")
    mandant, name, kurzname = daten.get("mandant"), daten.get("name"), daten.get("kurzname")
    rueckmeldung, befehle = daten.get("rueckmeldung"), daten.get("befehle")
    if (
        not isinstance(mandant, str)
        or not MANDANT.fullmatch(mandant)
        or not isinstance(name, str)
        or not name.strip()
        or len(name) > 200
        or not isinstance(kurzname, str)
        or not isinstance(rueckmeldung, str)
        or "{id}" not in rueckmeldung
        or len(rueckmeldung) > 2000
        or not isinstance(befehle, list)
        or "submission.submit" not in befehle
    ):
        raise VerwaltungError("antwort")
    return Gegenstelle(
        adresse=adresse,
        mandant=mandant,
        name=name.strip(),
        kurzname=kurzname,
        rueckmeldung=_rueckmeldeadresse(adresse, rueckmeldung),
        befehle=tuple(str(befehl) for befehl in befehle),
    )


def _rueckmeldeadresse(adresse: str, angabe: str) -> str:
    """Pfad der Angabe an Schema und Host der eingetragenen Adresse; ohne ``{id}`` im Pfad ``VerwaltungError``."""
    teile, basis = urlsplit(angabe), urlsplit(adresse)
    if not teile.path.startswith("/") or "{id}" not in teile.path or teile.query or teile.fragment:
        raise VerwaltungError("antwort")
    url = f"{basis.scheme}://{basis.netloc}{teile.path}"
    # Unter derselben Installation (auch mit Pfad) und so lang, wie die Verbindung es speichert
    if len(url) > MAX_RUECKMELDEADRESSE:
        raise VerwaltungError("antwort")
    return _zieladresse(adresse, url)


def client(connection: Any) -> HttpClient:
    """``HttpClient`` für Befehle an die Verwaltung der Verbindung (Betriebsart ``entfernt``)."""
    if abgeschaltet():
        raise VerwaltungError("demo")
    adresse = adresse_pruefen(connection.remote_url)
    return HttpClient(
        f"{adresse}{PFAD_BEFEHLE}",
        connection.get_remote_token(),
        timeout=TIMEOUT.read or 10.0,
        transport=transport(),
    )


def rueckmeldung_holen(connection: Any, antrag: Any) -> dict[str, Any]:
    """Rückmeldestand eines Antrags (Form der Session-API v1); ``VerwaltungError``, wenn er nicht abrufbar ist."""
    kennung = str(uuid.UUID(str(antrag)))
    url = connection.remote_feedback_url.replace("{id}", kennung)
    status, daten, kopf = _abruf(connection.remote_url, url, connection.get_remote_token())
    if status != 200:
        raise _fehler(status, kopf)
    if (
        not isinstance(daten, dict)
        or str(daten.get("id")) != kennung
        or not isinstance(daten.get("status"), str)
        or not isinstance(daten.get("stations"), list)
    ):
        raise VerwaltungError("antwort")
    return daten
