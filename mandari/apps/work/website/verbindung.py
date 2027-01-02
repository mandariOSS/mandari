# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Client für die Schnittstelle einer Website (REST und MCP, Issue #1961).

Die Website spricht die Website-API v2: REST unter ``https://<domain>/-/api/v2`` (Anmeldung ``Authorization: Bearer``),
Beschreibung unter ``…/openapi.json``, MCP-Server (Streamable HTTP, JSON-RPC) unter ``https://<domain>/-/mcp/``.

**Schutz** wie bei Verbindungen zu anderen mandari-Installationen (``apps.work.motions.verwaltung_entfernt``): nur
``https`` (``http`` nur mit ``WEBSITE_HTTP_ERLAUBT`` für Entwicklung und Tests), keine Adressen im eigenen oder einem
internen Netz (Name auflösen, prüfen und nur mit der geprüften Adresse verbinden), keine Weiterleitungen, jeder Aufruf
mit Gesamtfrist und begrenzter Antwort, jede Anfrage nur an Pfade unter der eingetragenen Schnittstelle bzw. an den
MCP-Server derselben Herkunft. In der Demo-Instanz (``DEMO_INSTANCE``) gibt es keine Verbindungen.

**Regeln der Schnittstelle:** ``Idempotency-Key`` bei jedem ``POST`` (der Aufrufer bildet ihn stabil je Vorgang),
``If-Match`` mit dem ``ETag`` bei Änderungen und Aktionen (nie ``*``), Fehler als ``application/problem+json``.

Fehler sind ``WebsiteError`` mit festem Code und festem Satz. Nur Feldfehler (400/422) tragen die Meldungen der
Website je Feld, gekürzt und ohne Steuerzeichen: Sie gehören an die Felder des Formulars. Inhalte, Schlüssel und
Antworten erscheinen nie in Logs.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Final
from urllib.parse import urlsplit

import httpx
from django.conf import settings

from apps.work.motions import verwaltung_entfernt

#: Pfad der Schnittstelle, wenn nur die Domain angegeben ist (Website-API v2)
STANDARD_API_PFAD: Final = "/-/api/v2"
#: Pfad des MCP-Servers, wenn ``GET /me`` keinen derselben Herkunft nennt
STANDARD_MCP_PFAD: Final = "/-/mcp/"
TIMEOUT: Final = httpx.Timeout(15.0, connect=5.0)
#: Längste Dauer eines Aufrufs (Senden bis gelesene Antwort); Hochladen von Dateien darf länger dauern
GESAMTFRIST: Final = 20.0
GESAMTFRIST_DATEI: Final = 90.0
#: Größte Antwort (Beschreibung der Schnittstelle, Listen mit 100 Einträgen, Werkzeuglisten des MCP-Servers)
MAX_ANTWORT: Final = 4 * 1024 * 1024
#: Größte Datei zum Hochladen (Bilder und PDF; die Website prüft selbst noch einmal)
MAX_DATEI: Final = 20 * 1024 * 1024
MAX_ADRESSE: Final = 300
#: Längste Meldung der Website, die ein Feld zeigt
MAX_MELDUNG: Final = 500
MAX_FELDFEHLER: Final = 50
#: Längste Wartezeit der Website, die übernommen wird
MAX_WARTEN: Final = 3600
USER_AGENT: Final = "mandari-work (Website)"
#: Fassung des MCP-Protokolls mit Handshake, die mandari anbietet
MCP_VERSION: Final = "2025-06-18"
#: Schnittstellenschlüssel: druckbar, ohne Leerzeichen (``vapi_…`` bei der Website-API v2)
SCHLUESSEL: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.~+/=-]{15,299}")
#: Codes der Website für Inhalte, die nicht zur Fraktion passen (Partei, Beitritt, Spenden)
FRAKTIONSBEZUG: Final = frozenset({"fraktionsbezug", "party_address", "join_or_donation"})
_STEUERZEICHEN: Final = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

#: Feste Meldungen je Code (nie mit Inhalten der Website, außer Feldfehlern)
MELDUNGEN: Final[dict[str, str]] = {
    "adresse": "Bitte die Domain der Website angeben, z. B. fraktion.example oder https://fraktion.example.",
    "nur_https": "Die Website muss über https erreichbar sein.",
    "internes_netz": "Die Adresse zeigt in ein internes Netz. Solche Ziele sind nicht zulässig.",
    "schluessel": "Bitte den vollständigen Schnittstellenschlüssel aus der Verwaltung der Website einfügen.",
    "anmeldung": "Die Website hat den Schlüssel abgelehnt (unbekannt, widerrufen oder abgelaufen).",
    "fremde_website": "Der Schlüssel gehört zu einer anderen Website als der angegebenen Domain.",
    "keine_schnittstelle": "Unter dieser Adresse antwortet keine kompatible Website-Schnittstelle (Website-API v2).",
    "kein_recht": "Der Schlüssel erlaubt diese Aktion auf der Website nicht.",
    "nicht_gefunden": "Diesen Eintrag gibt es auf der Website nicht (mehr).",
    "konflikt": (
        "Der Eintrag wurde inzwischen auf der Website geändert. Die Seite zeigt jetzt den aktuellen Stand; "
        "bitte die Änderung erneut vornehmen."
    ),
    "ungueltig": "Die Website hat die Angaben nicht angenommen. Bitte die markierten Felder prüfen.",
    "ueberlastet": "Die Website nimmt gerade keine weiteren Anfragen an. Bitte in einer Minute erneut versuchen.",
    "nicht_erreichbar": "Die Website ist gerade nicht erreichbar. Bitte später erneut versuchen.",
    "antwort": "Die Website hat unerwartet geantwortet.",
    "zu_gross": "Die Datei ist zu groß (höchstens 20 MB).",
    "kein_mcp": "Die Website bietet keinen MCP-Server an; der KI-Assistent steht deshalb nicht zur Verfügung.",
    "demo": "In der Demo sind Verbindungen zu Websites abgeschaltet.",
}


@dataclass(frozen=True)
class Feldfehler:
    """Fehler zu einem Feld (``errors[]`` der Problem-Antwort); ``feld`` leer: ganzer Eintrag."""

    feld: str
    text: str
    code: str = ""


class WebsiteError(Exception):
    """Aufruf bei der Website gescheitert; ``code`` aus ``MELDUNGEN``."""

    def __init__(
        self,
        code: str,
        *,
        status: int | None = None,
        felder: Sequence[Feldfehler] = (),
        art: str = "",
        retry_after: int | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.status = status
        self.felder = tuple(felder)
        self.art = art
        self.retry_after = retry_after

    @property
    def meldung(self) -> str:
        return MELDUNGEN.get(self.code, MELDUNGEN["antwort"])

    @property
    def fraktionsbezug(self) -> bool:
        """Die Website lehnt Inhalte ab, die nicht zur Fraktion passen (Partei, Beitritt, Spenden)."""
        return self.art in FRAKTIONSBEZUG or any(f.code in FRAKTIONSBEZUG for f in self.felder)


@dataclass
class Antwort:
    """Antwort der Website: Status, JSON (oder ``None``) und ``ETag``."""

    status: int
    daten: Any
    etag: str = ""
    kopf: Mapping[str, str] = field(default_factory=dict)


def abgeschaltet() -> bool:
    """In der Demo-Instanz gibt es keine Verbindungen zu Websites."""
    return bool(getattr(settings, "DEMO_INSTANCE", False))


def _http_erlaubt() -> bool:
    return bool(getattr(settings, "WEBSITE_HTTP_ERLAUBT", False))


def _host(teile: Any) -> str:
    """Host klein und als ASCII (IDN), ohne Standardport; ``WebsiteError("adresse")`` bei Unsinn."""
    try:
        host = (teile.hostname or "").encode("idna").decode("ascii").lower()
        port = teile.port
    except (UnicodeError, ValueError):
        raise WebsiteError("adresse") from None
    if not host or "." not in host.strip(".") or host.startswith("[") or ":" in host:
        raise WebsiteError("adresse")
    standard = 443 if teile.scheme == "https" else 80
    return host if port in (None, standard) else f"{host}:{port}"


def adresse_pruefen(roh: str) -> tuple[str, str]:
    """
    Domain bzw. Adresse der Website prüfen: ``(domain, api_url)``. Angenommen werden ``fraktion.example``,
    ``https://fraktion.example`` und die volle Adresse der Schnittstelle (``https://fraktion.example/-/api/v2``); ohne
    Pfad gilt ``STANDARD_API_PFAD``. Sonst ``WebsiteError``.
    """
    from insight_core.services import safe_fetch

    adresse = (roh or "").strip()
    if adresse and "://" not in adresse:
        adresse = f"https://{adresse}"
    try:
        teile = urlsplit(adresse)
    except ValueError:
        raise WebsiteError("adresse") from None
    if (
        not teile.hostname
        or teile.scheme not in ("http", "https")
        or teile.query
        or teile.fragment
        or teile.username
        or teile.password
        or len(adresse) > MAX_ADRESSE
        or not verwaltung_entfernt._pfad_ohne_sprung(teile.path)
    ):
        raise WebsiteError("adresse")
    if teile.scheme != "https" and not _http_erlaubt():
        raise WebsiteError("nur_https")
    domain = _host(teile)
    pfad = teile.path.rstrip("/") or STANDARD_API_PFAD
    api_url = f"{teile.scheme}://{domain}{pfad}"
    try:
        safe_fetch.check_url_strict(api_url)
    except safe_fetch.BlockedDestinationError:
        raise WebsiteError("internes_netz") from None
    return domain, api_url


def schluessel_pruefen(roh: str) -> str:
    """Schnittstellenschlüssel ohne Leerraum am Rand; ``WebsiteError("schluessel")``, wenn er nicht passt."""
    schluessel = (roh or "").strip()
    if not SCHLUESSEL.fullmatch(schluessel):
        raise WebsiteError("schluessel")
    return schluessel


def _herkunft(url: str) -> tuple[str, str]:
    teile = urlsplit(url)
    return teile.scheme, teile.netloc.lower()


def mcp_adresse(api_url: str, angebot: object = "") -> str:
    """
    Adresse des MCP-Servers: die von ``GET /me`` genannte, wenn sie dieselbe Herkunft hat wie die Schnittstelle (Schema,
    Host, Port) und keinen Sprung im Pfad enthält, sonst ``STANDARD_MCP_PFAD`` derselben Herkunft.
    """
    schema, netloc = _herkunft(api_url)
    if isinstance(angebot, str) and angebot:
        try:
            teile = urlsplit(angebot)
        except ValueError:
            teile = None
        if (
            teile is not None
            and (teile.scheme, teile.netloc.lower()) == (schema, netloc)
            and not teile.query
            and not teile.fragment
            and verwaltung_entfernt._pfad_ohne_sprung(teile.path)
            and len(angebot) <= MAX_ADRESSE
        ):
            return f"{schema}://{netloc}{teile.path or '/'}"
    return f"{schema}://{netloc}{STANDARD_MCP_PFAD}"


def transport(*, gesamtfrist: float = GESAMTFRIST) -> httpx.BaseTransport:
    """Geprüfter, begrenzter Transport (je Aufruf neu); Tests ersetzen diese Funktion durch einen ohne Netz."""
    return verwaltung_entfernt.transport(max_antwort=MAX_ANTWORT, gesamtfrist=gesamtfrist)


def _kuerzen(text: object, laenge: int = MAX_MELDUNG) -> str:
    return _STEUERZEICHEN.sub("", str(text or ""))[:laenge].strip()


def _warten(kopf: Mapping[str, str]) -> int | None:
    """``Retry-After`` als Sekunden (Zahl oder HTTP-Datum), begrenzt auf ``MAX_WARTEN``."""
    wert = (kopf.get("Retry-After") or "").strip()
    if not wert:
        return None
    if wert.isdigit():
        return min(int(wert), MAX_WARTEN)
    try:
        zeitpunkt = parsedate_to_datetime(wert)
    except (TypeError, ValueError):
        return None
    if zeitpunkt.tzinfo is None:
        zeitpunkt = zeitpunkt.replace(tzinfo=UTC)
    return max(0, min(int((zeitpunkt - datetime.now(UTC)).total_seconds()), MAX_WARTEN))


def _problem(antwort: httpx.Response) -> tuple[str, list[Feldfehler]]:
    """Art (Anker von ``type``) und Feldfehler einer Problem-Antwort (RFC 9457); Unlesbares wird leer."""
    try:
        daten = antwort.json()
    except ValueError:
        return "", []
    if not isinstance(daten, dict):
        return "", []
    art = str(daten.get("type") or "").rsplit("#", 1)[-1].rsplit("/", 1)[-1][:60]
    felder: list[Feldfehler] = []
    fehlerliste = daten.get("errors")
    for fehler in (fehlerliste if isinstance(fehlerliste, list) else [])[:MAX_FELDFEHLER]:
        if isinstance(fehler, dict):
            felder.append(
                Feldfehler(
                    feld=_kuerzen(fehler.get("field"), 200),
                    text=_kuerzen(fehler.get("detail")),
                    code=_kuerzen(fehler.get("code"), 60),
                )
            )
    if not felder and daten.get("detail"):
        felder.append(Feldfehler(feld="", text=_kuerzen(daten.get("detail")), code=art))
    return art, felder


def _fehler_fuer(antwort: httpx.Response) -> WebsiteError:
    status = antwort.status_code
    if status == 401:
        return WebsiteError("anmeldung", status=status)
    if status == 403:
        return WebsiteError("kein_recht", status=status)
    if status == 404:
        return WebsiteError("nicht_gefunden", status=status)
    if status in (409, 412):
        return WebsiteError("konflikt", status=status)
    if status in (400, 413, 415, 422):
        art, felder = _problem(antwort)
        return WebsiteError("zu_gross" if status == 413 else "ungueltig", status=status, felder=felder, art=art)
    if status == 429:
        return WebsiteError("ueberlastet", status=status, retry_after=_warten(antwort.headers))
    if status in (502, 503, 504):
        return WebsiteError("nicht_erreichbar", status=status, retry_after=_warten(antwort.headers))
    return WebsiteError("antwort", status=status)


class WebsiteClient:
    """Aufrufe an eine Website mit ihrem Schlüssel (REST und MCP)."""

    def __init__(self, api_url: str, schluessel: str, *, mcp_url: str = "") -> None:
        self.api_url = api_url.rstrip("/")
        self.schluessel = schluessel
        self.mcp_url = mcp_url
        self._mcp_kennung = itertools.count(1)
        self._mcp_sitzung = ""
        self._mcp_version = ""

    @classmethod
    def fuer(cls, website: Any) -> WebsiteClient:
        """Client für eine verbundene Website (``models.Website``)."""
        return cls(str(website.api_url), website.get_key(), mcp_url=str(website.mcp_url or ""))

    # -- REST -----------------------------------------------------------------------------------------------------

    def _ziel(self, pfad: str) -> str:
        """Adresse unter der Schnittstelle; Pfade mit Sprung, Abfrage oder fremder Herkunft gibt es nicht."""
        if (
            not pfad.startswith("/")
            or "//" in pfad
            or "?" in pfad
            or "#" in pfad
            or not verwaltung_entfernt._pfad_ohne_sprung(pfad)
        ):
            raise WebsiteError("antwort")
        return f"{self.api_url}{pfad}"

    def _kopf(self, *, json_rumpf: bool = False) -> dict[str, str]:
        kopf = {
            "Authorization": f"Bearer {self.schluessel}",
            "Accept": "application/json, application/problem+json",
            "User-Agent": USER_AGENT,
        }
        if json_rumpf:
            kopf["Content-Type"] = "application/json"
        return kopf

    def _senden(self, methode: str, url: str, *, gesamtfrist: float = GESAMTFRIST, **angaben: Any) -> httpx.Response:
        if abgeschaltet():
            raise WebsiteError("demo")
        # Jede Anfrage noch einmal gegen die Regeln der Adresse (Name kann inzwischen intern auflösen)
        adresse_pruefen(self.api_url)
        try:
            with httpx.Client(transport=transport(gesamtfrist=gesamtfrist), timeout=TIMEOUT) as http:
                return http.request(methode, url, follow_redirects=False, **angaben)
        except httpx.HTTPError:
            raise WebsiteError("nicht_erreichbar") from None
        except Exception as exc:  # Größe überschritten, Frist abgelaufen, gesperrtes Ziel
            from insight_core.services import safe_fetch

            if isinstance(exc, safe_fetch.BlockedDestinationError):
                raise WebsiteError("internes_netz") from None
            if isinstance(exc, safe_fetch.TooLargeError | safe_fetch.DeadlineExceededError):
                raise WebsiteError("antwort") from None
            raise

    def anfrage(
        self,
        methode: str,
        pfad: str,
        *,
        params: Mapping[str, Any] | None = None,
        daten: Any = None,
        if_match: str = "",
        idempotency_key: str = "",
        dateien: Mapping[str, tuple[str, bytes, str]] | None = None,
        formular: Mapping[str, str] | None = None,
    ) -> Antwort:
        """
        Eine Anfrage an die Schnittstelle. ``daten`` geht als JSON, ``dateien`` und ``formular`` als
        ``multipart/form-data``. 2xx ergibt ``Antwort``, alles andere ``WebsiteError``.
        """
        methode = methode.upper()
        url = self._ziel(pfad)
        kopf = self._kopf(json_rumpf=daten is not None and not dateien)
        if if_match:
            kopf["If-Match"] = if_match
        if idempotency_key:
            kopf["Idempotency-Key"] = idempotency_key
        abfrage = {k: v for k, v in (params or {}).items() if v not in (None, "")}
        angaben: dict[str, Any] = {"params": abfrage, "headers": kopf}
        if dateien:
            angaben.update(files=dict(dateien), data=dict(formular or {}))
        elif daten is not None:
            angaben["content"] = json.dumps(daten, ensure_ascii=False).encode("utf-8")
        antwort = self._senden(methode, url, gesamtfrist=GESAMTFRIST_DATEI if dateien else GESAMTFRIST, **angaben)
        if not 200 <= antwort.status_code < 300:
            raise _fehler_fuer(antwort)
        inhalt_json: Any = None
        if antwort.content:
            try:
                inhalt_json = antwort.json()
            except ValueError:
                raise WebsiteError("antwort", status=antwort.status_code) from None
        etag = antwort.headers.get("ETag", "")
        if not etag and isinstance(inhalt_json, dict) and isinstance(inhalt_json.get("etag"), str):
            etag = inhalt_json["etag"]
        return Antwort(status=antwort.status_code, daten=inhalt_json, etag=etag, kopf=dict(antwort.headers))

    def me(self) -> dict[str, Any]:
        """``GET /me``: Schlüssel, Website, Sprachen, wirksame Stufen; ``keine_schnittstelle``, wenn die Form fehlt."""
        try:
            daten = self.anfrage("GET", "/me").daten
        except WebsiteError as fehler:
            if fehler.code in ("nicht_gefunden", "antwort"):
                raise WebsiteError("keine_schnittstelle") from None
            raise
        if (
            not isinstance(daten, dict)
            or not isinstance(daten.get("site"), dict)
            or not isinstance(daten.get("scopes"), list)
            or not isinstance(daten.get("languages", []), list)
        ):
            raise WebsiteError("keine_schnittstelle")
        return daten

    def beschreibung(self) -> dict[str, Any]:
        """Beschreibung der Schnittstelle (``GET /openapi.json``, OpenAPI 3.1)."""
        daten = self.anfrage("GET", "/openapi.json").daten
        if not isinstance(daten, dict) or not isinstance(daten.get("paths"), dict):
            raise WebsiteError("keine_schnittstelle")
        return daten

    # -- MCP ------------------------------------------------------------------------------------------------------

    def _mcp_ziel(self) -> str:
        if not self.mcp_url:
            raise WebsiteError("kein_mcp")
        if _herkunft(self.mcp_url) != _herkunft(self.api_url):
            raise WebsiteError("antwort")
        return self.mcp_url

    def _mcp_senden(self, nachricht: dict[str, Any]) -> httpx.Response:
        kopf = self._kopf(json_rumpf=True)
        kopf["Accept"] = "application/json, text/event-stream"
        if self._mcp_version:
            kopf["MCP-Protocol-Version"] = self._mcp_version
        if self._mcp_sitzung:
            kopf["Mcp-Session-Id"] = self._mcp_sitzung
        inhalt = json.dumps(nachricht, ensure_ascii=False).encode("utf-8")
        antwort = self._senden("POST", self._mcp_ziel(), headers=kopf, content=inhalt)
        if antwort.status_code == 404 and not self._mcp_version:
            raise WebsiteError("kein_mcp", status=404)
        if not 200 <= antwort.status_code < 300:
            raise _fehler_fuer(antwort)
        return antwort

    @staticmethod
    def _ereignisse(text: str) -> list[str]:
        """
        Nutzlasten eines Event-Streams: je Ereignis die ``data``-Zeilen, mit Zeilenumbruch verbunden. Ein Ereignis endet
        an einer Leerzeile; ein Leerzeichen nach ``data:`` gehört nicht zum Wert.
        """
        nutzlasten: list[str] = []
        daten: list[str] = []
        # Zeilenenden sind nur CR, LF und CRLF; U+2028 und Ähnliches gehören zu den Daten
        for zeile in [*re.split(r"\r\n|\r|\n", text), ""]:
            if not zeile:
                if daten:
                    nutzlasten.append("\n".join(daten))
                daten = []
            elif zeile == "data" or zeile.startswith("data:"):
                wert = zeile[5:]
                daten.append(wert[1:] if wert.startswith(" ") else wert)
        return nutzlasten

    @classmethod
    def _mcp_antwort(cls, antwort: httpx.Response, kennung: int) -> dict[str, Any]:
        """JSON-RPC-Antwort mit ``kennung`` (JSON oder ein Ereignis eines Event-Streams)."""
        nachrichten: list[Any] = []
        if antwort.headers.get("Content-Type", "").startswith("text/event-stream"):
            for nutzlast in cls._ereignisse(antwort.text):
                try:
                    nachrichten.append(json.loads(nutzlast))
                except ValueError:
                    continue
        else:
            try:
                nachrichten.append(antwort.json())
            except ValueError:
                raise WebsiteError("antwort") from None
        for nachricht in nachrichten:
            if isinstance(nachricht, dict) and nachricht.get("id") == kennung:
                return nachricht
        raise WebsiteError("antwort")

    def _mcp(self, methode: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        kennung = next(self._mcp_kennung)
        nachricht = {"jsonrpc": "2.0", "id": kennung, "method": methode, "params": params or {}}
        antwort = self._mcp_antwort(self._mcp_senden(nachricht), kennung)
        ergebnis = antwort.get("result")
        if "error" in antwort or not isinstance(ergebnis, dict):
            raise WebsiteError("antwort")
        return ergebnis

    def mcp_oeffnen(self) -> None:
        """Handshake (``initialize``, ``notifications/initialized``); merkt Version und Sitzung, wenn es eine gibt."""
        kennung = next(self._mcp_kennung)
        nachricht = {
            "jsonrpc": "2.0",
            "id": kennung,
            "method": "initialize",
            "params": {
                "protocolVersion": MCP_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "mandari-work", "version": "1"},
            },
        }
        antwort = self._mcp_senden(nachricht)
        ergebnis = self._mcp_antwort(antwort, kennung).get("result")
        if not isinstance(ergebnis, dict):
            raise WebsiteError("kein_mcp")
        version = ergebnis.get("protocolVersion")
        self._mcp_version = version if isinstance(version, str) and len(version) <= 20 else MCP_VERSION
        sitzung = antwort.headers.get("Mcp-Session-Id", "")
        self._mcp_sitzung = sitzung if re.fullmatch(r"[\x21-\x7e]{1,200}", sitzung or "") else ""
        # Zustandslose Server brauchen die Meldung nicht; ein Fehler hier stört die Werkzeuge nicht
        with contextlib.suppress(WebsiteError):
            self._mcp_senden({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def mcp_werkzeuge(self) -> list[dict[str, Any]]:
        """Werkzeuge des MCP-Servers (``tools/list``, alle Seiten); nur die, die der Schlüssel nutzen darf."""
        if not self._mcp_version:
            self.mcp_oeffnen()
        werkzeuge: list[dict[str, Any]] = []
        cursor: str | None = None
        for _seite in range(10):
            ergebnis = self._mcp("tools/list", {"cursor": cursor} if cursor else {})
            werkzeuge.extend(w for w in ergebnis.get("tools") or [] if isinstance(w, dict))
            cursor = ergebnis.get("nextCursor") if isinstance(ergebnis.get("nextCursor"), str) else None
            if not cursor:
                break
        return werkzeuge

    def mcp_aufrufen(self, name: str, argumente: Mapping[str, Any]) -> dict[str, Any]:
        """
        Ein Werkzeug aufrufen (``tools/call``); Ergebnis mit ``content``, ``structuredContent`` und ``isError``. Ein
        Fehler der Ausführung kommt als ``isError`` zurück (für das Modell), kein ``WebsiteError``.
        """
        if not self._mcp_version:
            self.mcp_oeffnen()
        return self._mcp("tools/call", {"name": name, "arguments": dict(argumente)})
