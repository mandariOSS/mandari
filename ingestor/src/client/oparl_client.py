"""
OParl HTTP Client - High-Performance Async Client

Features:
- Async HTTP with connection pooling
- Concurrent request handling with semaphore
- ETag and If-Modified-Since caching
- Exponential backoff retry
- Rate limiting
- Circuit breaker for resilience
- Prometheus metrics
"""

import asyncio
import contextlib
import json
import re
import time
from collections import deque
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

import httpx
from mandari_oparl.robots import KIND_API, RETRY_UNREACHABLE_SECONDS, Decision, RobotsOverride
from mandari_oparl.utils import parse_datetime
from rich.markup import escape

from src.circuit_breaker import CircuitBreaker, CircuitBreakerConfig, CircuitOpenError
from src.client import redirects
from src.client.filter_notes import FilterNotes
from src.client.host_pacing import host_pacer
from src.client.list_tally import ListCount, ListTally
from src.client.oparl_compat import (
    is_oparl_error,
    modified_since_dropped,
    oparl_error_message,
    problem_not_found,
    sdnet_empty_list,
)
from src.client.robots import robots_gate
from src.config import settings
from src.metrics import metrics
from src.redaction import MaskingConsole

console = MaskingConsole()

# Fehlerklassen für Sync-Log und Quellenstatus (Issue #123). Die Django-Seite
# kennt dieselben Werte (insight_core.models.OParlSource.ERROR_KIND_*).
ERROR_KIND_UA_BLOCKED = "ua_blocked"
ERROR_KIND_SERVER_ERROR_SERIES = "server_error_series"
# robots.txt des Hosts verbietet den Abruf (Scraper-Quellen seit Issue #116, OParl-Schnittstelle und
# Dateien nach RFC 9309, src/client/robots.py)
ERROR_KIND_ROBOTS_BLOCKED = "robots_blocked"

# Ergebnis der Prüfung, ob eine Quelle mit modified_since filtert (nach jedem Vollabgleich)
MODIFIED_SINCE_SUPPORTED = "supported"  # filtert: inkrementelle Läufe holen nur Geändertes
MODIFIED_SINCE_UNSUPPORTED = "unsupported"  # lehnt den Parameter ab (HTTP 400/401/403)
MODIFIED_SINCE_IGNORED = "ignored"  # nimmt ihn an, liefert aber ungefiltert
MODIFIED_SINCE_INCONCLUSIVE = "inconclusive"  # keine Aussage (Fehler, Sperre): Befund bleibt wie er ist

# Neutraler Client-Header für die einmalige Vergleichsanfrage nach einem 403.
# Absichtlich der nackte Bibliotheks-Default: Antwortet der Server darauf mit
# 2xx, filtert er gezielt auf unseren User-Agent — das ist der Befund, mehr nicht.
NEUTRAL_USER_AGENT = f"python-httpx/{httpx.__version__}"


def neutral_redirect_note(response: httpx.Response) -> str:
    """
    Hinweis, wenn die Vergleichsanfrage nur eine Weiterleitung (3xx) bekommt. Ihr folgen wir nicht, also bleibt
    offen, ob der neutrale Client am Ziel durchkäme: kein Befund ``ua_blocked``, nur Status und Ziel (ohne
    Query-String, darin stehen oft Sitzungskennungen).
    """
    location = response.headers.get("Location", "").strip().split("?", 1)[0][:200]
    return (
        f"neutraler Client wird weitergeleitet (HTTP {response.status_code} nach {location or 'unbekanntem Ziel'}), "
        "Sperre unklar"
    )


@dataclass
class FetchResult:
    """Result of a fetch operation."""

    url: str
    data: dict[str, Any] | None
    status_code: int
    from_cache: bool = False
    error: str | None = None
    fetch_time: float = 0.0
    # Fehlerklasse (ERROR_KIND_*), wenn der Fehler einer Sperre oder Störung zuzuordnen ist
    error_kind: str | None = None
    # Inhalt einer Antwort mit HTTP 404, wenn er JSON ist, etwa das Fehlerobjekt von SD.NET RIM (Issue #1034);
    # ``data`` bleibt bei 404 leer
    error_data: Any = None
    #: Der letzte Versuch endete in einer Zeitüberschreitung oder mit HTTP 504 (langsame Listen, Issue #1033)
    timed_out: bool = False
    #: Alle Versuche scheiterten an Zeitüberschreitung, Serverfehler (5xx) oder Verbindungsfehler: eine Störung der
    #: Quelle, kein Befund über die Seite selbst (Issue #1523)
    retries_exhausted: bool = False
    #: Der Schutzschalter des Hosts war offen, die Anfrage ging nicht an die Quelle (Issue #1523)
    circuit_open: bool = False
    #: HTTP 403, und die Vergleichsanfrage mit neutralem Client bekam ebenfalls eine Absage: keine Sperre unseres
    #: User-Agents, die Quelle verweigert den Zugriff allen (``HostHealth.forbidden_for_all``, Issue #1086)
    forbidden_for_all: bool = False
    #: Inhalt einer HTML-Seite (``OParlClient.fetch_page``, Issue #1431); bei JSON-Abrufen leer
    text: str | None = None


#: Grund im Vermerk einer Liste, die die Quelle nicht freigibt (HTTP 403 für alle Clients, Issue #1086)
FORBIDDEN_LIST_REASON = "nicht freigegeben: HTTP 403, auch für neutralen Client"
#: Fehlerantworten (HTTP 404) bis zu dieser Größe liest der Client als JSON, größere (HTML-Seiten) nicht
_ERROR_BODY_MAX_BYTES = 16 * 1024
#: Filter einer OParl-Liste (OParl 1.1, Abschnitt 2.5.5)
_LIST_FILTERS = frozenset({"created_since", "created_until", "modified_since", "modified_until"})
#: Rohes ``+`` vor der Zeitzone am Ende eines Zeitfilters (``encode_filter_offset``)
_RAW_OFFSET = re.compile(r"[+](?=[0-9]{2}(?::|%3A)?[0-9]{2}$)", re.IGNORECASE)


def _error_body(content: bytes) -> Any:
    """JSON einer Fehlerantwort, sonst ``None``."""
    if not content or len(content) > _ERROR_BODY_MAX_BYTES:
        return None
    try:
        return json.loads(content)
    except ValueError:
        return None


def _has_list_filter(url: str) -> bool:
    """Trägt die Adresse einen Filter der Liste (``modified_since`` und Verwandte)?"""
    return not _LIST_FILTERS.isdisjoint(parse_qs(urlparse(url).query))


def encode_filter_offset(url: str) -> str:
    """
    Das ``+`` der Zeitzone in den Zeitfiltern einer Folgeseite als ``%2B``, alles andere unverändert.

    Einzelne Fassungen von SessionNet (ITK Rheinland) nennen in ``links.next`` ``modified_since=…+00:00`` mit rohem
    ``+``. Im Query-Teil heißt das Leerzeichen: Wörtlich angefragt kann der Server den Zeitpunkt nicht lesen, lässt den
    Filter weg und liefert ab der nächsten Seite die ganze Liste.
    """
    head, mark, query = url.partition("?")
    if "+" not in query:
        return url
    parts = [
        _RAW_OFFSET.sub("%2B", part) if part.partition("=")[0] in _LIST_FILTERS else part for part in query.split("&")
    ]
    return head + mark + "&".join(parts)


def invalid_url(url: str) -> bool:
    """
    Lässt sich die Adresse nicht abrufen, weil sie keine ist (offene Klammer, Port ohne Zahl)? Eine Quelle nennt solche
    Adressen in Verweisen und Folgeseiten; das ist ein Fehler dieses Abrufs, kein Abbruch des Laufs (Issue #2076).
    """
    try:
        _ = urlparse(url).port
        httpx.URL(url)
    except (ValueError, httpx.InvalidURL):
        return True
    return False


def _is_list_page(data: Any) -> bool:
    """Ist die Antwort eine Seite einer OParl-Liste (``data`` als Liste, oder eine Liste ohne Hülle)?"""
    return isinstance(data, list) or (isinstance(data, dict) and isinstance(data.get("data"), list))


#: Änderungszeitpunkt der Gegenprobe zu einem abgelehnten Filter: davor liegt kein Objekt (``_filter_accepted``)
FILTER_CONTROL_SINCE = datetime(1990, 1, 1, tzinfo=UTC)

#: So lange wartet der Client höchstens auf eine Antwort, wenn ein Server die einfache Zeitgrenze überschreitet
#: (``_extend_timeout``)
READ_TIMEOUT_MAX = 180.0

#: Fehlertext einer Liste, deren Folgeseiten mit immer neuer Adresse dieselben Einträge liefern (Issue #1088)
REPEATED_PAGES_ERROR = "Folgeseiten liefern immer dieselben Einträge (Liste im Kreis)"


def unique_page_ids(items: list[Any]) -> tuple[str, ...]:
    """
    Kennungen, die genau einmal auf der Seite stehen, in ihrer Reihenfolge. Ein Platzhalter wie ``…/consultations/0``
    steht auf vielen Seiten und sagt nichts darüber, wo eine Seite in der Liste liegt (Fortsetzung eines Vollabgleichs,
    ``src/sync/fortsetzung.py``).
    """
    ids = [item["id"] for item in items if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]]
    counts: dict[str, int] = {}
    for item_id in ids:
        counts[item_id] = counts.get(item_id, 0) + 1
    return tuple(item_id for item_id in ids if counts[item_id] == 1)


class ListFetchError(Exception):
    """
    Eine Objektliste (oder eine ihrer Seiten) war nicht abrufbar.

    Früher brach fetch_list still ab und der Lauf galt als erfolgreich — die
    Lücke fiel niemandem auf. Jetzt trägt der Fehler die Liste, die Seite und
    die Fehlerklasse, damit der Orchestrator sie im Sync-Log nennt.
    """

    def __init__(
        self,
        list_url: str,
        page_url: str,
        result: FetchResult,
        last_page_url: str | None = None,
        last_page_ids: tuple[str, ...] = (),
    ) -> None:
        self.list_url = list_url
        self.page_url = page_url
        self.result = result
        self.error_kind = result.error_kind
        #: Zuletzt ganz gelesene Folgeseite dieser Liste in diesem Abruf (``None``: keine); dort setzt ein
        #: abgebrochener Vollabgleich fort (``src/sync/fortsetzung.py``), ebenso eine Zeitscheibe (Issue #1523)
        self.last_page_url = last_page_url
        #: Kennungen dieser Seite; der Fortsetzung zeigen sie, ob sich die Liste bis dahin verschoben hat
        self.last_page_ids = last_page_ids
        page = "" if page_url == list_url else f" (Seite {page_url})"
        super().__init__(f"Liste {list_url}{page} nicht abrufbar: {result.error}")

    @property
    def timed_out(self) -> bool:
        """Abbruch nach Zeitüberschreitung oder HTTP 504 (Issue #1033)."""
        return self.result.timed_out

    @property
    def interrupted(self) -> bool:
        """
        Abbruch durch eine Störung der Quelle, nicht durch die Liste selbst (Issue #1523): Zeitüberschreitung,
        Serverfehler oder Verbindungsfehler nach allen Versuchen, oder der Schutzschalter des Hosts war offen. Ein
        Vollabgleich setzt dann wie am Fensterende an der zuletzt gelesenen Seite fort, statt die Liste beim nächsten
        Mal wieder ganz zu lesen. Kein Abbruch: HTTP 4xx, Teilantwort, Liste im Kreis.
        """
        return self.result.retries_exhausted or self.result.circuit_open


class ListMissingError(Exception):
    """
    Die Quelle bietet die Liste nicht an (Issue #1025): Schon die erste Seite antwortet ohne Filter mit HTTP 404
    oder einem OParl-Fehlerobjekt. Bei Listen, die in OParl 1.1 optional sind, ist das „gibt es hier nicht“: Der
    Orchestrator vermerkt sie und fragt sie bis zum nächsten Vollabgleich, höchstens aber einen Tag lang, nicht mehr
    an. Bei Pflichtlisten ist HTTP 404 (``not_found``) eine Lücke im Abgleich; ein Fehlerobjekt gilt dort wie bisher
    als leere Liste, solange andere Listen der Kommune lesbar sind.

    ``forbidden``: Die Quelle gibt die Liste nicht frei (Issue #1086). Die erste Seite antwortet ohne Filter mit
    HTTP 403, und auch ein neutraler Client bekommt eine Absage (keine Sperre unseres User-Agents). Das gilt auch bei
    Pflichtlisten als „nicht vorhanden“, nicht als Lücke: Die Kommune gibt die Daten bewusst nicht heraus.
    """

    def __init__(self, list_url: str, reason: str, *, not_found: bool = False, forbidden: bool = False) -> None:
        self.list_url = list_url
        self.reason = reason
        #: HTTP 404 (sonst ein OParl-Fehlerobjekt oder ``forbidden``)
        self.not_found = not_found
        #: HTTP 403 für alle Clients: Liste nicht freigegeben
        self.forbidden = forbidden
        text = "gibt die Quelle nicht frei" if forbidden else "gibt es bei der Quelle nicht"
        super().__init__(f"Liste {list_url} {text} ({reason})")


#: Fehlertext einer Liste, die am Ende des Zeitfensters der Quelle offen blieb (``FetchWindowClosedError``)
WINDOW_CLOSED_ERROR = "Zeitfenster der Quelle abgelaufen"


class FetchWindowClosedError(ListFetchError):
    """
    Das Zeitfenster des Laufs ist abgelaufen: Ende des Abruffensters der Quelle (``sync_config["sync_window"]``, Issue
    #1186) oder des Fensters ihres Vollabgleichs (``full_sync_window``). Keine weitere Seite.
    """

    def __init__(
        self,
        list_url: str,
        page_url: str,
        last_page_url: str | None = None,
        last_page_ids: tuple[str, ...] = (),
    ) -> None:
        super().__init__(
            list_url,
            page_url,
            FetchResult(url=page_url, data=None, status_code=0, error=WINDOW_CLOSED_ERROR),
            last_page_url,
            last_page_ids,
        )


@dataclass
class HostHealth:
    """
    Befund je Host: User-Agent-Sperre und 5xx-Serie (Issue #123).

    Wird vom Client während eines Laufs gepflegt; der Orchestrator liest ihn am
    Ende aus und schreibt Fehlerklasse und Statistik in Sync-Log und Quellenstatus.
    """

    host: str
    forbidden_count: int = 0
    ua_probe_status: int | None = None  # Status der Vergleichsanfrage (0 = Verbindungsfehler)
    ua_blocked_at: datetime | None = None
    consecutive_server_errors: int = 0
    server_error_total: int = 0
    server_error_series_started_at: datetime | None = None
    last_server_error_at: datetime | None = None
    last_status_codes: deque[int] = field(default_factory=lambda: deque(maxlen=10))
    failed_lists: list[str] = field(default_factory=list)
    # robots.txt: gesperrte Anfragen, entscheidende Regel und erfolgreiche Anfragen an den Host
    robots_blocked_count: int = 0
    robots_reason: str = ""
    ok_requests: int = 0
    # robots.txt nicht erreichbar (5xx, 408, 429, Netzfehler): zurückgestellte Anfragen, letzter Status
    robots_unreachable_count: int = 0
    robots_unreachable_status: int | None = None

    @property
    def robots_blocked(self) -> bool:
        """Die robots.txt sperrt den Host für uns ganz: gesperrte Anfragen, keine einzige erfolgreiche."""
        return self.robots_blocked_count > 0 and self.ok_requests == 0

    @property
    def robots_unreachable(self) -> bool:
        """
        Die robots.txt des Hosts war nicht erreichbar und keine Anfrage kam durch. Das ist eine Störung des
        Hosts, keine Sperre: Befund wie eine 5xx-Serie (kurze Schonung), nicht ``robots_blocked``.
        """
        return self.robots_unreachable_count > 0 and self.ok_requests == 0

    @property
    def server_error_series(self) -> bool:
        return self.consecutive_server_errors >= max(1, settings.oparl_server_error_series_threshold)

    @property
    def forbidden_for_all(self) -> bool:
        """
        Verweigert der Host den Zugriff allen (Issue #1086)? Die Vergleichsanfrage nach einem 403 bekam ebenfalls eine
        Absage (HTTP 4xx außer 408 und 429). Nicht bei einer Sperre unseres User-Agents und nicht, wenn es keine
        Vergleichsanfrage gab (abgeschaltet) oder sie ohne Antwort blieb, weitergeleitet, gedrosselt oder mit einem
        Serverfehler beantwortet wurde: Dann ist offen, ob ein anderer Client durchkäme.
        """
        status = self.ua_probe_status
        return self.ua_blocked_at is None and status is not None and 400 <= status < 500 and status not in (408, 429)

    @property
    def error_kind(self) -> str | None:
        if self.ua_blocked_at is not None:
            return ERROR_KIND_UA_BLOCKED
        if self.robots_blocked:
            return ERROR_KIND_ROBOTS_BLOCKED
        if self.server_error_series or self.robots_unreachable:
            return ERROR_KIND_SERVER_ERROR_SERIES
        return None

    def note_failed_list(self, list_url: str) -> None:
        # Gedeckelt: Der Text landet in last_error und im Sync-Log
        if list_url not in self.failed_lists and len(self.failed_lists) < 20:
            self.failed_lists.append(list_url)

    def describe(self) -> str:
        """Lesbare Zusammenfassung für Sync-Log, Quellenstatus und Konsole."""
        kind = self.error_kind
        if kind == ERROR_KIND_UA_BLOCKED:
            assert self.ua_blocked_at is not None
            text = (
                f"User-Agent gesperrt: {self.host} antwortet auf unseren User-Agent mit HTTP 403, "
                f"ein neutraler Client erhält HTTP {self.ua_probe_status} "
                f"(erkannt {self.ua_blocked_at:%d.%m.%Y %H:%M} UTC)"
            )
        elif kind == ERROR_KIND_ROBOTS_BLOCKED:
            text = (
                f"robots.txt sperrt: {self.host} untersagt unseren Abruf ({self.robots_reason}); "
                f"{self.robots_blocked_count} Anfrage(n) nicht gestellt. Ausnahme nur mit Freigabe "
                f"(sync_config robots_override)"
            )
        elif kind == ERROR_KIND_SERVER_ERROR_SERIES and not self.server_error_series:
            # Nur die robots.txt war nicht erreichbar: Störung, keine Sperre
            status = self.robots_unreachable_status
            cause = f"HTTP {status}" if status else "Netzfehler"
            text = (
                f"Störung: robots.txt von {self.host} nicht erreichbar ({cause}); "
                f"{self.robots_unreachable_count} Anfrage(n) zurückgestellt, neuer Versuch frühestens nach "
                f"{RETRY_UNREACHABLE_SECONDS // 60} Minuten"
            )
        elif kind == ERROR_KIND_SERVER_ERROR_SERIES:
            codes = ", ".join(str(code) for code in self.last_status_codes)
            started = self.server_error_series_started_at
            last = self.last_server_error_at
            span = ""
            if started and last:
                minutes = max(0, int((last - started).total_seconds() // 60))
                span = f" zwischen {started:%H:%M} und {last:%H:%M} UTC ({minutes} min)"
            text = (
                f"5xx-Serie: {self.host} lieferte {self.consecutive_server_errors} Serverfehler in Folge"
                f"{span}, insgesamt {self.server_error_total} in diesem Lauf; letzte Statuscodes: {codes}"
            )
        else:
            return ""
        if self.failed_lists:
            text += "; betroffene Listen: " + ", ".join(self.failed_lists)
        return text

    def as_dict(self) -> dict[str, Any]:
        return {
            "host": self.host,
            "error_kind": self.error_kind,
            "forbidden_count": self.forbidden_count,
            "ua_probe_status": self.ua_probe_status,
            "ua_blocked_at": self.ua_blocked_at.isoformat() if self.ua_blocked_at else None,
            "consecutive_server_errors": self.consecutive_server_errors,
            "server_error_total": self.server_error_total,
            "server_error_series_started_at": (
                self.server_error_series_started_at.isoformat() if self.server_error_series_started_at else None
            ),
            "last_server_error_at": self.last_server_error_at.isoformat() if self.last_server_error_at else None,
            "last_status_codes": list(self.last_status_codes),
            "failed_lists": list(self.failed_lists),
            "robots_blocked_count": self.robots_blocked_count,
            "robots_reason": self.robots_reason,
            "robots_unreachable_count": self.robots_unreachable_count,
        }


@dataclass
class SyncStats:
    """Statistics for sync operation."""

    http_requests: int = 0
    cache_hits: int = 0
    objects_processed: int = 0
    pages_fetched: int = 0
    errors: int = 0
    http_time: float = 0.0
    start_time: float = field(default_factory=time.time)

    def __str__(self) -> str:
        elapsed = time.time() - self.start_time
        return (
            f"HTTP Requests: {self.http_requests} | "
            f"Cache Hits: {self.cache_hits} | "
            f"Objects: {self.objects_processed} | "
            f"Pages: {self.pages_fetched} | "
            f"Errors: {self.errors} | "
            f"HTTP Time: {self.http_time:.1f}s | "
            f"Total: {elapsed:.1f}s | "
            f"Speed: {self.objects_processed / max(elapsed, 0.1):.1f} obj/s"
        )


class OParlClient:
    """
    High-performance async HTTP client for OParl APIs.

    Features:
    - Connection pooling via httpx.AsyncClient
    - Concurrent requests with semaphore control
    - ETag caching for bandwidth efficiency
    - If-Modified-Since header support
    - Exponential backoff retry logic
    - Rate limiting between requests
    - Circuit breaker for resilience
    - Prometheus metrics collection
    """

    def __init__(
        self,
        max_concurrent: int = 10,
        timeout: int | None = None,
        wait_time: float | None = None,
        source_name: str | None = None,
        user_agent: str | None = None,
        list_params: Mapping[str, str] | None = None,
        carry_modified_since: bool = False,
        request_interval: float | None = None,
        robots_override: RobotsOverride | None = None,
        fetch_deadline: datetime | None = None,
        filter_notes: FilterNotes | None = None,
        tombstone_delay: timedelta | None = None,
    ) -> None:
        self.max_concurrent = max_concurrent
        # Reifezeit für Löschmarken (sync_config["loeschmarken_reife_stunden"]): jüngere gibt fetch_list nicht weiter
        self.tombstone_delay = tombstone_delay
        #: Kennungen der zurückgehaltenen Löschmarken dieses Clients
        self.held_tombstones: set[str] = set()
        # Vermerke „filtert nicht“ der Quelle, je Liste und für Server, deren Filter sie ganz ignoriert (Issue #1041).
        # Gehören der Quelle dieses Clients; der Orchestrator lädt sie aus ihrer sync_config und speichert sie dort.
        self.filter_notes = filter_notes if filter_notes is not None else FilterNotes()
        # Ende des Zeitfensters des Laufs (UTC; Abruffenster der Quelle oder Fenster ihres Vollabgleichs): danach holt
        # fetch_list keine Seite mehr und die Prüfung des Filters unterbleibt (``deadline_passed``)
        self.fetch_deadline = fetch_deadline
        self.timeout = timeout or settings.oparl_request_timeout
        #: Längere Zeitgrenze je Host, solange er sie braucht (``_extend_timeout``)
        self._read_timeouts: dict[str, float] = {}
        # Wartezeit je Abrufplatz vor jeder Anfrage (OPARL_WAIT_TIME); bei max_concurrent Plätzen bis zu
        # max_concurrent / wait_time Anfragen je Sekunde
        self.wait_time = settings.oparl_wait_time if wait_time is None else wait_time
        # Mindestabstand zwischen dem Beginn zweier Anfragen an denselben Host, über alle Abrufplätze, Quellen
        # und Prozesse hinweg (sync_config["request_interval"], src/client/source_options.py); ohne Wert gilt
        # der Standard (INGESTOR_REQUEST_INTERVAL, eine Anfrage je Sekunde). Ersetzt wait_time.
        self.request_interval = request_interval
        # Parameter für die erste Seite jeder Liste, z. B. {"size": "100"} (sync_config["list_params"])
        self.list_params: dict[str, str] = dict(list_params or {})
        # Quelle filtert mit modified_since, verliert den Parameter aber in links.next (ALLRIS)
        self.carry_modified_since = carry_modified_since
        self.max_retries = settings.oparl_max_retries
        self.retry_backoff = settings.oparl_retry_backoff
        # Höchstens so viele entpackte Bytes je Antwort (``_do_fetch``)
        self.max_response_bytes = settings.oparl_max_response_mb * 1024 * 1024
        self.source_name = source_name or "unknown"
        # Je Quelle überschreibbar (OParlSource.user_agent); leer = Standard
        self.user_agent = (user_agent or "").strip() or settings.user_agent
        # Ausnahme der Quelle von der robots.txt (sync_config["robots_override"], nur mit Vermerk)
        self.robots_override = robots_override

        # Sperr- und Störungsbefund je Host (Issue #123), lebt so lange wie der Client
        self.host_health: dict[str, HostHealth] = {}
        # Listen (Adresse wie an fetch_list übergeben), deren gefilterte erste Seite SD.NET RIM mit „keine Treffer“
        # beantwortet hat (HTTP 404, Code 802, Issue #1034); ob es die Liste gibt, sagt das nicht. Leere Listen von
        # SessionNet stehen nicht hier: Ihre Gegenprobe (``_filter_accepted``) weist die Liste nach
        self.filtered_empty_lists: set[str] = set()
        # Listen (Adresse wie an fetch_list übergeben), die an ``max_pages`` endeten, obwohl die Quelle eine weitere
        # Seite nannte; Wert ist die nicht mehr angefragte Folgeseite (Issue #869). Ohne Eintrag war die Liste ganz.
        self.page_limit_lists: dict[str, str] = {}
        # Zählung der Listen, die dieser Client ganz und ohne Filter gelesen hat (Adresse wie an fetch_list übergeben)
        self.list_counts: dict[str, ListCount] = {}

        # Hosts, die jede Anfrage per http:// auf dieselbe Adresse per https:// umleiten (Issue #1431): ALLRIS 4 nennt
        # Kennungen und Folgeseiten mit http://, der Server leitet jede auf https:// um. Nach der ersten solchen
        # Weiterleitung fragt der Client den Host gleich per https:// an, statt jede Anfrage doppelt zu stellen.
        self.https_hosts: set[str] = set()

        # Caching
        self.etag_cache: dict[str, str] = {}
        self.modified_cache: dict[str, str] = {}

        # Concurrency control
        self._semaphore: asyncio.Semaphore | None = None
        self._client: httpx.AsyncClient | None = None

        # Circuit breaker per source host
        # Only count HTTP errors as failures, not local errors (encoding, etc.)
        self._circuit_breakers: dict[str, CircuitBreaker] = {}
        self._circuit_breaker_config = CircuitBreakerConfig(
            failure_threshold=settings.circuit_breaker_failure_threshold,
            recovery_timeout=settings.circuit_breaker_recovery_timeout,
            success_threshold=settings.circuit_breaker_success_threshold,
            failure_exceptions=(
                httpx.HTTPStatusError,
                httpx.RequestError,
                httpx.TimeoutException,
                ConnectionError,
                TimeoutError,
            ),
        )

        # Statistics
        self.stats = SyncStats()

    async def __aenter__(self) -> "OParlClient":
        """Async context manager entry."""
        self._semaphore = asyncio.Semaphore(self.max_concurrent)
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self.timeout),
            # Nur geprüfte Adressen: Listen-, Folge- und Objektadressen stehen in den Antworten der Quelle
            transport=redirects.pinned_transport(
                limits=httpx.Limits(
                    max_connections=self.max_concurrent * 2,
                    max_keepalive_connections=self.max_concurrent,
                ),
            ),
            headers={
                "Accept": "application/json",
                "User-Agent": self.user_agent,
            },
            # Weiterleitungen folgen wir selbst, im Takt und nach der robots.txt des Ziels (src/client/redirects.py)
            follow_redirects=False,
        )
        self.stats = SyncStats()
        self._circuit_breakers = {}
        self.host_health = {}
        return self

    @property
    def effective_interval(self) -> float:
        """Abstand je Host: ``request_interval`` der Quelle, sonst der Standard des Ingestors."""
        return settings.request_interval if self.request_interval is None else self.request_interval

    async def _throttle(self, url: str, skip_wait: bool = False) -> None:
        """
        Vor einer Anfrage an den Host von ``url`` warten (Drossel je Host, src/client/host_pacing.py).

        Jede Anfrage beginnt frühestens ``effective_interval`` Sekunden nach der vorigen an denselben Host,
        gleich ob sie aus diesem Client, einer anderen Quelle auf dem Host oder einem anderen Prozess kommt.
        Das gilt auch für Anfragen mit ``skip_wait``. Nur mit Abstand 0 (Drossel aus) wartet wie früher jeder
        Abrufplatz ``wait_time`` Sekunden.
        """
        interval = self.effective_interval
        if interval > 0:
            await host_pacer.wait(url, interval)
            return
        if self.request_interval is None and not skip_wait and self.wait_time > 0:
            await asyncio.sleep(self.wait_time)

    # ------------------------------------------------------------------
    # Sperr- und Störungserkennung (Issue #123)
    # ------------------------------------------------------------------

    def _health(self, url: str) -> HostHealth:
        host = urlparse(url).netloc
        if host not in self.host_health:
            self.host_health[host] = HostHealth(host=host)
        return self.host_health[host]

    def host_findings(self) -> list[HostHealth]:
        """Hosts mit Sperr- oder Störungsbefund (User-Agent gesperrt zuerst)."""
        findings = [h for h in self.host_health.values() if h.error_kind]
        findings.sort(key=lambda h: (h.error_kind != ERROR_KIND_UA_BLOCKED, h.host))
        return findings

    @property
    def error_kind(self) -> str | None:
        """Schwerwiegendste Fehlerklasse dieses Laufs (None = kein Befund)."""
        findings = self.host_findings()
        return findings[0].error_kind if findings else None

    def _note_server_error(self, url: str, status_code: int) -> None:
        health = self._health(url)
        now = datetime.now(UTC)
        if health.consecutive_server_errors == 0:
            health.server_error_series_started_at = now
        health.consecutive_server_errors += 1
        health.server_error_total += 1
        health.last_server_error_at = now
        health.last_status_codes.append(status_code)
        if health.consecutive_server_errors == max(1, settings.oparl_server_error_series_threshold):
            metrics.record_http_error(self.source_name, ERROR_KIND_SERVER_ERROR_SERIES)
            console.print(
                f"[red]{health.host}: {health.consecutive_server_errors} Serverfehler in Folge — "
                f"Quelle gilt als gestört (5xx-Serie)[/red]"
            )

    def _note_success(self, url: str) -> None:
        self._health(url).ok_requests += 1
        # Eine erfolgreiche Antwort beendet die Serie, die Gesamtzahl bleibt für die Statistik
        health = self.host_health.get(urlparse(url).netloc)
        if health is not None:
            health.consecutive_server_errors = 0

    async def _diagnose_forbidden(self, url: str) -> tuple[str | None, str]:
        """
        Einmalige Vergleichsanfrage nach HTTP 403 (je Host und Client-Instanz).

        Nur Diagnose: Bekommt ein neutraler Client-Header eine erfolgreiche Antwort (2xx), filtert
        der Server gezielt auf unseren User-Agent (Fehlerklasse ua_blocked). Der
        Regelbetrieb läuft weiter mit unserem User-Agent — keine Umgehung.

        ``url`` ist die Adresse, die mit 403 geantwortet hat (nach Weiterleitungen). Die Vergleichsanfrage folgt
        keiner Weiterleitung: Es bleibt bei genau einer Anfrage mit der neutralen Kennung (Issue #1027). Eine
        Weiterleitung (3xx) ist deshalb kein Befund, sondern unklar (:func:`neutral_redirect_note`), ebenso jede
        andere Antwort außer 2xx und eine Vergleichsanfrage ohne Antwort (Issue #1036).

        Die Vergleichsanfrage zählt wie jede Anfrage im Takt und in der Grenze gleichzeitiger Anfragen je Host.
        """
        assert self._client is not None
        health = self._health(url)
        health.forbidden_count += 1
        if health.ua_blocked_at is not None:
            return ERROR_KIND_UA_BLOCKED, "User-Agent gesperrt"
        if health.ua_probe_status is not None:
            if health.ua_probe_status == 0:
                return None, "Zugriff verweigert; Vergleichsanfrage ohne Antwort, Sperre unklar"
            if 300 <= health.ua_probe_status < 400:
                return None, "Zugriff verweigert; neutraler Client wurde weitergeleitet, Sperre unklar"
            return None, "Zugriff verweigert, auch für neutralen Client"
        if not settings.oparl_ua_probe_enabled:
            return None, "Zugriff verweigert"

        health.ua_probe_status = 0
        try:
            async with host_pacer.limit(url, self.effective_interval):
                await self._throttle(url)
                start = time.time()
                request = self._client.build_request(
                    "GET", url, headers={"User-Agent": NEUTRAL_USER_AGENT, "Accept": "application/json"}
                )
                # Nur Status und Kopfzeilen zählen: Den Rumpf der Antwort lesen wir gar nicht erst
                response = await self._client.send(request, stream=True, follow_redirects=False)
                await response.aclose()
        except httpx.HTTPError as exc:
            return None, f"Zugriff verweigert; Vergleichsanfrage fehlgeschlagen ({type(exc).__name__}), Sperre unklar"
        self.stats.http_requests += 1
        metrics.record_http_request(self.source_name, response.status_code, time.time() - start)
        health.ua_probe_status = response.status_code

        if response.is_success:
            health.ua_blocked_at = datetime.now(UTC)
            metrics.record_http_error(self.source_name, ERROR_KIND_UA_BLOCKED)
            console.print(
                f"[red]{health.host}: HTTP 403 für unseren User-Agent, neutraler Client erhält "
                f"HTTP {response.status_code} — User-Agent gesperrt[/red]"
            )
            return ERROR_KIND_UA_BLOCKED, f"User-Agent gesperrt: neutraler Client erhält HTTP {response.status_code}"
        if 300 <= response.status_code < 400:
            note = neutral_redirect_note(response)
            console.print(f"[yellow]{health.host}: HTTP 403 für unseren User-Agent, {escape(note)}[/yellow]")
            return None, f"Zugriff verweigert; {note}"
        return None, f"Zugriff verweigert, auch für neutralen Client (HTTP {response.status_code})"

    async def _robots_blocked(self, url: str, *, quiet: bool = False) -> FetchResult | None:
        """
        robots.txt des Hosts prüfen (RFC 9309, Art ``api``). Erlaubt: ``None``. Gesperrt: Ergebnis ohne Anfrage
        an die Quelle mit Fehlerklasse ``robots_blocked``. Nicht erreichbar (5xx, 408, 429, Netzfehler): Ergebnis
        ohne Anfrage, gewertet als Störung (``server_error_series``), nicht als Sperre. Mit ``quiet`` (optionaler
        Abruf, ``fetch_optional``) nur das Ergebnis, ohne Befund am Host.
        """
        assert self._client is not None
        decision = await robots_gate.decide(
            self._client,
            url,
            user_agent=self.user_agent,
            kind=KIND_API,
            override=self.robots_override,
            pace=self._pace_robots,
        )
        if decision.allowed:
            return None
        if quiet:
            return FetchResult(url=url, data=None, status_code=0, error=decision.reason)
        return self._robots_refusal(url, url, decision)

    def _robots_refusal(self, url: str, target: str, decision: Decision) -> FetchResult:
        """
        Befund und Ergebnis, wenn die robots.txt einen Abruf verhindert: ``target`` ist die gesperrte Adresse (Befund
        für ihren Host), ``url`` die angefragte; sie unterscheiden sich, wenn ``target`` Ziel einer Weiterleitung ist.
        """
        health = self._health(target)
        redirect = "" if target == url else f" (Ziel einer Weiterleitung: {target})"
        if decision.unreachable:
            health.robots_unreachable_count += 1
            health.robots_unreachable_status = decision.status_code
            self.stats.errors += 1
            metrics.record_http_error(self.source_name, "robots_unreachable")
            if health.robots_unreachable_count == 1:
                console.print(f"[yellow]{health.host}: {decision.reason}{redirect}[/yellow]")
            return FetchResult(
                url=url,
                data=None,
                status_code=0,
                error=decision.reason + redirect,
                error_kind=ERROR_KIND_SERVER_ERROR_SERIES,
            )
        health.robots_blocked_count += 1
        health.robots_reason = decision.reason
        self.stats.errors += 1
        metrics.record_http_error(self.source_name, ERROR_KIND_ROBOTS_BLOCKED)
        if health.robots_blocked_count == 1:
            console.print(f"[red]{health.host}: {decision.reason} — kein Abruf{redirect}[/red]")
        return FetchResult(
            url=url, data=None, status_code=0, error=decision.reason + redirect, error_kind=ERROR_KIND_ROBOTS_BLOCKED
        )

    async def _pace_robots(self, url: str) -> None:
        """Abruf der robots.txt zählt wie jede Anfrage an die Quelle."""
        await self._throttle(url)

    def _get_circuit_breaker(self, url: str) -> CircuitBreaker:
        """Get or create circuit breaker for URL's host."""
        if not settings.circuit_breaker_enabled:
            # Return a no-op breaker that never opens
            return CircuitBreaker(
                name="disabled",
                config=CircuitBreakerConfig(failure_threshold=999999),
            )

        host = urlparse(url).netloc
        if host not in self._circuit_breakers:
            self._circuit_breakers[host] = CircuitBreaker(
                name=host,
                config=self._circuit_breaker_config,
            )
        return self._circuit_breakers[host]

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        """Async context manager exit."""
        if self._client:
            await self._client.aclose()
            self._client = None

    async def fetch(
        self,
        url: str,
        use_cache: bool = True,
        skip_wait: bool = False,
    ) -> FetchResult:
        """
        Fetch a single URL with caching and retry.

        Args:
            url: The URL to fetch
            use_cache: Whether to use ETag/If-Modified-Since
            skip_wait: Skip rate limiting wait

        Returns:
            FetchResult with data or error
        """
        if not self._client or not self._semaphore:
            raise RuntimeError("Client not initialized. Use 'async with' context manager.")

        async with self._semaphore:
            return await self._fetch_with_retry(url, use_cache, skip_wait)

    async def fetch_page(self, url: str) -> FetchResult:
        """
        HTML-Seite der Quelle abrufen (Detailseiten für die Ergänzung, Issue #1431): gleicher Takt je Host, gleiche
        Kennung, robots.txt (Art ``api``) und Ausnahme der Quelle wie beim OParl-Abruf. Der Inhalt steht in
        ``FetchResult.text``, ``data`` bleibt leer.
        """
        if not self._client or not self._semaphore:
            raise RuntimeError("Client not initialized. Use 'async with' context manager.")

        async with self._semaphore:
            return await self._fetch_with_retry(url, False, False, as_text=True)

    async def fetch_optional(self, url: str) -> FetchResult:
        """
        Eine optionale Adresse einmal abrufen, ohne Befund am Host (Wahlperiodenliste, Issue #1453): kein
        Schutzschalter, keine Serie von Serverfehlern, keine Vergleichsanfrage bei HTTP 403, keine Wiederholung. Takt
        je Host, Kennung und robots.txt gelten wie beim übrigen Abruf. Antwortet die Quelle mit einem JSON-Array statt
        einer Liste, steht das Array in ``data``.
        """
        if not self._client or not self._semaphore:
            raise RuntimeError("Client not initialized. Use 'async with' context manager.")

        if invalid_url(url):
            return FetchResult(url=url, data=None, status_code=0, error="Unzulässige Adresse")
        url = self.https_upgrade(url)
        blocked = await self._robots_blocked(url, quiet=True)
        if blocked is not None:
            return blocked
        async with self._semaphore:
            try:
                return await self._do_fetch(url, False, False, quiet=True)
            except httpx.HTTPStatusError as error:
                status = error.response.status_code
                return FetchResult(url=url, data=None, status_code=status, error=f"HTTP {status}")
            except (httpx.RequestError, httpx.TimeoutException, ValueError) as error:
                # ValueError: Antwort ohne gültiges JSON
                timed_out = isinstance(error, httpx.TimeoutException)
                return FetchResult(url=url, data=None, status_code=0, error=type(error).__name__, timed_out=timed_out)

    def https_upgrade(self, url: str) -> str:
        """Adresse per https://, wenn der Host jede http://-Anfrage dorthin umleitet (``https_hosts``)."""
        if url.startswith("http://"):
            parts = urlparse(url)
            if parts.netloc.lower() in self.https_hosts:
                return parts._replace(scheme="https").geturl()
        return url

    def _note_https_redirect(self, requested: str, final: str) -> None:
        """Merkt den Host, wenn eine Kette nur das Schema von http:// auf https:// geändert hat (``https_hosts``)."""
        before, after = urlparse(requested), urlparse(final)
        if (
            before.scheme == "http"
            and after.scheme == "https"
            and before.netloc.lower() == after.netloc.lower()
            and before.path == after.path
            and before.query == after.query
        ):
            host = before.netloc.lower()
            if host not in self.https_hosts:
                self.https_hosts.add(host)
                console.print(
                    f"[dim]{host}: leitet http:// auf https:// um, Anfragen ab jetzt gleich per https://[/dim]"
                )

    async def _fetch_with_retry(
        self,
        url: str,
        use_cache: bool,
        skip_wait: bool,
        as_text: bool = False,
    ) -> FetchResult:
        """Fetch with exponential backoff retry and circuit breaker."""
        if invalid_url(url):
            self.stats.errors += 1
            return FetchResult(url=url, data=None, status_code=0, error="Unzulässige Adresse")
        url = self.https_upgrade(url)
        # Nur bei Seitenabrufen weitergeben: Tests ersetzen ``_do_fetch`` durch Funktionen mit drei Parametern
        page_mode: dict[str, bool] = {"as_text": True} if as_text else {}
        blocked = await self._robots_blocked(url)
        if blocked is not None:
            return blocked
        last_error: str | None = None
        timed_out = False
        circuit_breaker = self._get_circuit_breaker(url)
        # Höchstens einmal je Abruf auf „halb offen“ warten (Issue #1523)
        waited_for_breaker = False

        # Check if circuit is open
        try:
            # Try to execute through circuit breaker
            attempt = 0
            while attempt < self.max_retries:
                attempt += 1
                try:
                    return await circuit_breaker.call(self._do_fetch, url, use_cache, skip_wait, **page_mode)

                except CircuitOpenError as e:
                    # Offener Schutzschalter: Eine einzelne hängende Seite riss sonst alle parallel laufenden Listen
                    # des Hosts mit, die sofort mit „Circuit breaker open“ abbrachen (Issue #1523). Einmal bis
                    # „halb offen“ warten; kommt die Anfrage dann wieder nicht durch, wie bisher sofort aufgeben
                    pause = None if waited_for_breaker else self._half_open_wait(e.remaining_seconds)
                    if pause is not None:
                        waited_for_breaker = True
                        attempt -= 1  # Warten ist kein Fehlversuch
                        console.print(
                            f"[dim]{urlparse(url).netloc}: Schutzschalter offen, warte {pause:.0f} s auf den "
                            f"nächsten Versuch[/dim]"
                        )
                        await asyncio.sleep(pause)
                        continue
                    self.stats.errors += 1
                    metrics.record_http_error(self.source_name, "circuit_open")
                    return FetchResult(
                        url=url,
                        data=None,
                        status_code=0,
                        error=f"Circuit breaker open: {e}",
                        circuit_open=True,
                    )

                except httpx.HTTPStatusError as e:
                    status_code = e.response.status_code
                    if status_code == 404:
                        return FetchResult(url=url, data=None, status_code=404, error="Not found")
                    if status_code >= 500:
                        last_error = f"HTTP {status_code}"
                        timed_out = status_code == 504  # Gateway: Server hat nicht rechtzeitig geantwortet
                        metrics.record_http_error(self.source_name, f"http_{status_code}")
                        self._note_server_error(url, status_code)
                    elif status_code == 403:
                        # Die Adresse, die 403 geliefert hat (nach Weiterleitungen), nicht die angefragte
                        forbidden_url = str(e.response.request.url)
                        kind, detail = await self._diagnose_forbidden(forbidden_url)
                        self.stats.errors += 1
                        return FetchResult(
                            url=url,
                            data=None,
                            status_code=403,
                            error=f"HTTP 403 ({detail})",
                            error_kind=kind,
                            forbidden_for_all=kind is None and self._health(forbidden_url).forbidden_for_all,
                        )
                    else:
                        return FetchResult(
                            url=url,
                            data=None,
                            status_code=status_code,
                            error=f"HTTP {status_code}",
                        )

                except (httpx.RequestError, httpx.TimeoutException) as e:
                    last_error = str(e)
                    timed_out = isinstance(e, httpx.TimeoutException)
                    if isinstance(e, httpx.ReadTimeout):
                        self._extend_timeout(url)
                    error_type = "timeout" if timed_out else "request_error"
                    metrics.record_http_error(self.source_name, error_type)

                # Exponential backoff
                if attempt < self.max_retries:
                    wait = self.retry_backoff ** (attempt - 1)
                    await asyncio.sleep(wait)

        except Exception as e:
            last_error = str(e)
            timed_out = False
            unexpected = True
            metrics.record_http_error(self.source_name, "unknown")
        else:
            unexpected = False

        self.stats.errors += 1
        self._read_timeouts.pop(urlparse(url).netloc, None)
        health = self.host_health.get(urlparse(url).netloc)
        series = health is not None and health.server_error_series
        return FetchResult(
            url=url,
            data=None,
            status_code=0,
            error=f"Max retries exceeded: {last_error}",
            error_kind=ERROR_KIND_SERVER_ERROR_SERIES if series else None,
            timed_out=timed_out,
            retries_exhausted=not unexpected,
        )

    def _read_timeout(self, url: str) -> float:
        """Zeitgrenze der nächsten Anfrage an den Host; eine verlängerte endet spätestens mit dem Zeitfenster."""
        seconds = self._read_timeouts.get(urlparse(url).netloc, self.timeout)
        if self.fetch_deadline is not None:
            left = (self.fetch_deadline - datetime.now(UTC)).total_seconds()
            seconds = max(self.timeout, min(seconds, left))
        return seconds

    def _extend_timeout(self, url: str) -> None:
        """
        Nach einer Zeitüberschreitung länger warten: doppelt so lange, höchstens ``READ_TIMEOUT_MAX``.

        SD.NET RIM rechnet an einer Seite der Sitzungsliste bis zu 82 Sekunden (Merzenich, 26.12.2026). Drei Versuche
        mit derselben Grenze lassen den Server dreimal umsonst rechnen, und der Vollabgleich kommt nie über die Seite
        hinaus. Antwortet der Host in der längeren Zeit, gilt sie bis zum Ende des Laufs; antwortet er auch dann
        nicht, beginnt die nächste Adresse wieder mit der einfachen (``_fetch_with_retry``).
        """
        host = urlparse(url).netloc
        current = self._read_timeouts.get(host, self.timeout)
        self._read_timeouts[host] = max(current, min(current * 2, READ_TIMEOUT_MAX))

    def _half_open_wait(self, remaining: float) -> float | None:
        """
        Wie lange ein Abruf bei offenem Schutzschalter auf „halb offen“ wartet (Issue #1523), oder ``None``: sofort
        aufgeben. Nur, wenn der Schalter bald wieder halb öffnet (``circuit_breaker_half_open_wait``, 0 schaltet das
        Warten ab) und das Zeitfenster des Laufs (``fetch_deadline``) danach noch offen ist.
        """
        limit = settings.circuit_breaker_half_open_wait
        if limit <= 0 or remaining > limit:
            return None
        pause = max(0.0, remaining) + 0.5
        if self.fetch_deadline is not None and datetime.now(UTC) + timedelta(seconds=pause) >= self.fetch_deadline:
            return None
        return pause

    async def _do_fetch(
        self,
        url: str,
        use_cache: bool,
        skip_wait: bool,
        as_text: bool = False,
        *,
        quiet: bool = False,
    ) -> FetchResult:
        """
        Perform the actual HTTP fetch with metrics (``as_text``: HTML-Seite statt JSON, ``fetch_page``). Mit ``quiet``
        bleibt eine von der robots.txt verweigerte Weiterleitung ohne Befund am Host (``fetch_optional``).
        """
        assert self._client is not None

        headers: dict[str, str] = {"Accept": "text/html,application/xhtml+xml"} if as_text else {}
        # Nur Verfahren, die ``redirects.read_limited`` begrenzt entpackt
        headers["Accept-Encoding"] = "gzip, deflate"

        # Add caching headers
        if use_cache:
            if settings.oparl_etag_cache_enabled and url in self.etag_cache:
                headers["If-None-Match"] = self.etag_cache[url]
            if settings.oparl_modified_since_enabled and url in self.modified_cache:
                headers["If-Modified-Since"] = self.modified_cache[url]

        # Drossel je Host (request_interval der Quelle bzw. Standard), über alle Prozesse; je Host laufen in
        # diesem Prozess höchstens host_max_concurrent Anfragen, damit der reservierte Takt kurz bleibt
        async with host_pacer.limit(url, self.effective_interval) as slot:
            await self._throttle(url, skip_wait)

            start = time.time()
            # Weiterleitungen: vor jeder die robots.txt des Ziels prüfen und einen Zeitpunkt reservieren, der Platz
            # in der Grenze je Host zieht mit zum Ziel-Host (#1027)
            try:
                response = await redirects.send(
                    self._client,
                    self._client.build_request(
                        "GET", url, headers=headers, timeout=httpx.Timeout(self.timeout, read=self._read_timeout(url))
                    ),
                    before_redirect=redirects.check_and_pace(
                        self._client,
                        user_agent=self.user_agent,
                        kind=KIND_API,
                        override=self.robots_override,
                        pace=self._pace_robots,
                        slot=slot,
                    ),
                    stream=True,
                )
            except redirects.RedirectRefusedError as refused:
                if quiet:
                    return FetchResult(url=url, data=None, status_code=0, error=refused.decision.reason)
                return self._robots_refusal(url, refused.url, refused.decision)
            # Gestreamt und begrenzt entpackt gelesen: Die Antwort der Quelle kommt nie ganz ungeprüft in den Speicher
            content = await redirects.read_limited(response, self.max_response_bytes + 1)
            fetch_time = time.time() - start
        if len(content) > self.max_response_bytes:
            raise httpx.DecodingError(f"Antwort größer als {self.max_response_bytes // (1024 * 1024)} MiB")
        with contextlib.suppress(RuntimeError):  # Antwort ohne Anfrage (Testattrappen)
            self._note_https_redirect(url, str(response.request.url))

        self.stats.http_requests += 1
        self.stats.http_time += fetch_time

        # Record metrics
        from_cache = response.status_code == 304
        metrics.record_http_request(
            source=self.source_name,
            status=response.status_code,
            duration=fetch_time,
            from_cache=from_cache,
        )

        if response.status_code < 500:
            self._note_success(url)

        # „Gibt es nicht“ ist die Antwort eines erreichbaren Servers, kein Fehlversuch: ohne Ausnahme, damit der
        # Schutzschalter je Host fehlende Listen nicht als Störung zählt und nach fünf davon alle Anfragen
        # abweist (Issue #1025)
        if response.status_code == 404:
            return FetchResult(
                url=url,
                data=None,
                status_code=404,
                error="Not found",
                fetch_time=fetch_time,
                error_data=_error_body(content),
            )

        # Not modified - cache hit
        if response.status_code == 304:
            self.stats.cache_hits += 1
            return FetchResult(
                url=url,
                data=None,
                status_code=304,
                from_cache=True,
                fetch_time=fetch_time,
            )

        response.raise_for_status()

        # Update cache
        if "ETag" in response.headers:
            self.etag_cache[url] = response.headers["ETag"]
        if "Last-Modified" in response.headers:
            self.modified_cache[url] = response.headers["Last-Modified"]

        if as_text:
            return FetchResult(
                url=url,
                data=None,
                status_code=response.status_code,
                fetch_time=fetch_time,
                text=content.decode(response.encoding or "utf-8", errors="replace"),
            )

        return FetchResult(
            url=url,
            data=json.loads(content),
            status_code=response.status_code,
            fetch_time=fetch_time,
        )

    def filters_list(self, url: str) -> bool:
        """
        Filtert die Quelle diese Liste mit ``modified_since``? Nein, wenn die Liste als „filtert nicht“ vermerkt ist
        (Filter abgelehnt, nur gefiltert nicht gefunden) oder die Quelle den Filter auf ihrem Server ganz ignoriert
        (außer mit ``carry_modified_since``; ``filter_notes``, Issue #1041), auch wenn die tägliche Prüfung des
        Vermerks fällig ist. Nur dann lohnt das Nachholen einer langsamen Liste in Zeitscheiben (Issue #1033).
        """
        host = urlparse(self._with_list_params(url, self.list_params)).netloc
        return not self.filter_notes.unfiltered(url, host, carry=self.carry_modified_since)

    def filter_proven(self, url: str) -> bool:
        """
        Filtert die Quelle diese Liste nachweislich mit ``modified_since``? Nur, wenn die letzte Prüfung nach einem
        Vollabgleich für ihren Server „filtert“ ergab (``sync_config["modified_since_check"]``) und kein Vermerk
        „filtert nicht“ für Liste oder Server besteht. Dann bricht der Änderungsabgleich die Liste nicht nach Seiten
        ohne Änderung ab: Jede Seite ist schon gefiltert (Issue #1523).
        """
        host = urlparse(self._with_list_params(url, self.list_params)).netloc
        return self.filter_notes.proven(url, host, carry=self.carry_modified_since)

    def deadline_passed(self) -> bool:
        """Ist das Zeitfenster des Laufs abgelaufen (``fetch_deadline``)? Dann geht keine Seite mehr an die Quelle."""
        return self.fetch_deadline is not None and datetime.now(UTC) >= self.fetch_deadline

    async def fetch_list(
        self,
        url: str,
        modified_since: datetime | None = None,
        max_pages: int | None = None,
        *,
        report_missing: bool = False,
        next_page: str | None = None,
        modified_until: datetime | None = None,
        strict_filter: bool = False,
    ) -> AsyncIterator[list[dict[str, Any]]]:
        """
        Fetch a paginated OParl list.

        Yields pages of items as they are fetched.

        Args:
            url: The list URL
            modified_since: Append as ?modified_since= query parameter (OParl 2.5.5).
                           Most servers (5/6 tested) support this correctly.
                           The orchestrator handles capability detection and fallback.
            max_pages: Höchstzahl der Seiten (mit der ersten, auch wenn sie über ``next_page`` schon vorliegt). Nennt
                die letzte gelesene Seite noch eine Folgeseite, steht diese in ``page_limit_lists``.
            report_missing: Antwortet die erste Seite ohne Filter mit HTTP 404 oder einem OParl-Fehlerobjekt,
                ``ListMissingError`` werfen (Liste gibt es nicht) statt ``ListFetchError`` bzw. einer leeren
                Liste (Issue #1025). Ebenso bei HTTP 403 für alle Clients (``forbidden``: nicht freigegeben,
                Issue #1086); ist nur unser User-Agent gesperrt, bleibt es ``ListFetchError``.
            next_page: Die erste Seite liegt dem Aufrufer schon vor (Erkennung einer Kommunenliste, Issue #869):
                Abruf ab dieser Folgeseite (``links.next`` der ersten Seite), ohne die erste Seite noch einmal
                anzufragen. Es gelten die Regeln für Folgeseiten (Fehler und Teilantwort brechen mit
                ``ListFetchError`` ab); ``url`` bleibt die Adresse der Liste, ``modified_since`` gilt nicht. Ist
                ``next_page`` die Adresse der Liste selbst (Liste im Kreis), bricht sie ohne Anfrage ab.
            modified_until: Obergrenze ``modified_until`` (OParl 1.1, Abschnitt 2.5.5), nur mit ``strict_filter``.
            strict_filter: Zeitscheibe (Issue #1033): Die Filter ``modified_since`` und ``modified_until`` stehen auf
                jeder Seite, auch wenn ``links.next`` sie verliert, und die Liste wird nie ohne Filter angefragt.
                Kein Rückfall bei HTTP 400/401/403 oder 404 (Fehler bzw. ``ListMissingError``), kein Befund „filtert
                nicht“ für den Host; ob die Quelle den Filter beachtet, prüft der Aufrufer an den Objekten. Ein
                OParl-Fehlerobjekt auf der ersten Seite ist ``ListMissingError`` (mit ``report_missing``) oder
                ``ListFetchError``, nie eine leere Scheibe.

        Beantwortet SD.NET RIM die gefilterte erste Seite mit HTTP 404 und Code 802, ist die Liste leer und
        vollständig (Issue #1034, ``filtered_empty_lists``). Leer und vollständig ist sie auch bei HTTP 401 und 404 von
        SessionNet auf den Filter, wenn eine Gegenprobe mit einem alten Zeitpunkt Einträge liefert
        (``_filter_accepted``); die Liste gibt es dann nachweislich.

        Eine ganz und ohne Filter gelesene Liste steht mit ihrer Zählung in ``list_counts``.

        Eine Liste im Kreis bricht mit ``ListFetchError`` ab: ``links.next`` verweist auf eine schon gelesene Seite
        (Issue #869), oder zwei Seiten in Folge bringen keine Kennung, die nicht schon auf ihrer vorigen Seite stand,
        und die Quelle nennt noch eine Folgeseite (Issue #1088; mit ``next_page`` zählt die vorliegende erste Seite
        nicht mit). Nennt die Liste ihre Objekte je Verwendung, gilt eine höhere Grenze (``ListTally``).

        Yields:
            Lists of items from each page
        """
        if strict_filter and modified_since is None and modified_until is None:
            raise ValueError("Zeitscheibe ohne Grenzen: die Liste würde ohne Filter angefragt")
        requested_url = url
        self.filtered_empty_lists.discard(requested_url)
        self.page_limit_lists.pop(requested_url, None)
        self.list_counts.pop(requested_url, None)
        tally = ListTally()
        url = self._with_list_params(url, self.list_params)
        current_url: str | None = url
        pages_fetched = 0
        # Gelesene Seiten: Verweist links.next auf eine davon, liefe die Liste im Kreis (Issue #869)
        read_pages: set[str] = set()
        # Zuletzt ganz gelesene Seite (Fortsetzung eines am Fensterende abgebrochenen Vollabgleichs)
        last_page_url: str | None = None
        last_page_ids: tuple[str, ...] = ()
        tried_modified_since = False
        # Erste Seite nach „gibt es nicht“ auf die gefilterte Anfrage noch einmal ohne Filter angefragt
        retried_unfiltered = False

        # modified_since als Parameter der ersten Seite. Ist die Liste als „filtert nicht“ vermerkt (oder ignoriert die
        # Quelle den Filter auf diesem Server ganz), gleich ohne Filter: spart je Lauf die abgelehnte Anfrage. Die
        # Vermerke gelten nur für die Quelle dieses Clients (``filter_notes``, Issue #1041); einmal am Tag fragt der
        # Lauf eine vermerkte Liste wieder mit Filter an (``FilterNotes.skip_filter``).
        host = urlparse(url).netloc
        notes = self.filter_notes
        if next_page is not None:
            # Erste Seite liegt schon vor (Issue #869): weiter mit ihrer Folgeseite, wie die Quelle sie nennt
            next_page = encode_filter_offset(next_page)
            current_url = next_page
            pages_fetched = 1
            read_pages.update({requested_url, url})
            if next_page in read_pages:
                # Die erste Seite verweist auf sich selbst: gar nicht erst anfragen, sonst kämen ihre Objekte doppelt
                console.print(f"[red]Liste {url} läuft im Kreis: die erste Seite verweist auf sich selbst[/red]")
                self._health(next_page).note_failed_list(url)
                raise ListFetchError(url, next_page, self._loop_result(next_page))
        elif strict_filter:
            # Zeitscheibe (Issue #1033): immer mit Filter, unabhängig vom Befund des Hosts
            current_url = self._append_filters(url, modified_since, modified_until)
        # Mit carry_modified_since gilt der Server als filterfähig, auch wenn die Quelle ihn als „ignoriert den Filter“
        # vermerkt hat; Vermerke je Liste gelten auch dann
        elif (
            modified_since
            and current_url
            and not notes.skip_filter(requested_url, host, carry=self.carry_modified_since)
        ):
            current_url = self._append_modified_since(current_url, modified_since)
            tried_modified_since = True
            if requested_url in notes.lists:
                console.print(f"[dim]{url}: Liste ohne Filter vermerkt, tägliche Prüfung mit modified_since[/dim]")

        while current_url:
            if self.deadline_passed():
                console.print(f"[yellow]{url}: {WINDOW_CLOSED_ERROR}, Liste bleibt offen[/yellow]")
                raise FetchWindowClosedError(url, current_url, last_page_url, last_page_ids)
            result = await self.fetch(current_url, use_cache=False)

            # Rückfall: Manche Listen lehnen modified_since ab (Stadt Münster: HTTP 401 bei organization und
            # agendaitem; Stadt Hamm und Bezirksregierung Köln: HTTP 400 bei location). Dann diese eine Liste ohne
            # Filter, vermerkt für diese Liste dieser Quelle (Issue #1041); die übrigen Listen bleiben gefiltert. Die
            # Prüfung am Bestand und der Abbruch nach Seiten ohne Änderung halten den Mehraufwand klein.
            if (
                tried_modified_since
                and not strict_filter
                and pages_fetched == 0
                and result.status_code in (400, 401, 403)
                and result.error_kind != ERROR_KIND_UA_BLOCKED  # Sperre, kein Capability-Problem
            ):
                if self._maybe_no_hits(result) and await self._filter_accepted(url):
                    # SessionNet (Köln, Münster): HTTP 401 heißt „keine Treffer“. Leere, vollständige Liste. Die
                    # Gegenprobe hat Einträge geliefert, es gibt sie also: kein Eintrag in ``filtered_empty_lists``
                    console.print(f"[dim]{url}: keine Treffer für den Filter (SessionNet: HTTP 401)[/dim]")
                    if notes.clear_list(requested_url):
                        console.print(f"[green]{url}: Liste filtert mit modified_since, Vermerk gelöscht[/green]")
                    break
                if self.deadline_passed():
                    # Fenster während der Gegenprobe abgelaufen: kein Befund über den Filter
                    raise FetchWindowClosedError(url, current_url, last_page_url, last_page_ids)
                console.print(
                    f"[yellow]{url}: modified_since abgelehnt (HTTP {result.status_code}) — diese Liste ohne Filter, "
                    f"vermerkt bis zur Prüfung in einem Tag[/yellow]"
                )
                metrics.record_http_error(self.source_name, "modified_since_unsupported")
                notes.note_list(requested_url, f"HTTP {result.status_code}")
                tried_modified_since = False
                current_url = url
                continue

            # SD.NET RIM beantwortet eine gefilterte Liste ohne Treffer mit HTTP 404 und Fehlerobjekt (Code 802)
            # statt einer leeren Liste (Hamm, Bezirksregierung Köln; Issue #1034). Das ist eine leere, vollständige
            # Liste: kein Fehler, keine fehlende Liste, keine Nachfrage ohne Filter. Nur auf der ersten Seite und
            # nur mit Filter in der Adresse; ohne Filter und auf Folgeseiten bleibt 404, was es war.
            if (
                pages_fetched == 0
                and result.status_code == 404
                and _has_list_filter(current_url)
                and sdnet_empty_list(result.error_data)
            ):
                console.print(f"[dim]{url}: keine Treffer für den Filter (SD.NET RIM: HTTP 404, Code 802)[/dim]")
                self.filtered_empty_lists.add(requested_url)
                self.stats.pages_fetched += 1
                if tried_modified_since and notes.clear_list(requested_url):
                    # Die Quelle wertet den Filter dieser Liste aus: Vermerk „filtert nicht“ endet
                    console.print(f"[green]{url}: Liste filtert wieder mit modified_since, Vermerk gelöscht[/green]")
                break

            # „Liste gibt es nicht“ (HTTP 404 oder Fehlerobjekt auf der ersten Seite, Issue #1025). Auf die
            # gefilterte Anfrage beweist das nichts: Eine Quelle kann die Liste nur mit modified_since ablehnen und
            # ohne Filter liefern. Dann einmal ohne Filter nachfragen.
            first_page_missing = pages_fetched == 0 and (
                result.status_code == 404 or (not result.error and is_oparl_error(result.data))
            )
            if first_page_missing and tried_modified_since and not strict_filter:
                if self._maybe_no_hits(result) and await self._filter_accepted(url):
                    # Andere Fassung von SessionNet (ITK Rheinland): HTTP 404 heißt „keine Treffer“, wie sonst 401
                    console.print(f"[dim]{url}: keine Treffer für den Filter (SessionNet: HTTP 404)[/dim]")
                    if notes.clear_list(requested_url):
                        console.print(f"[green]{url}: Liste filtert mit modified_since, Vermerk gelöscht[/green]")
                    break
                if self.deadline_passed():
                    # Fenster während der Gegenprobe abgelaufen: kein Befund über den Filter
                    raise FetchWindowClosedError(url, current_url, last_page_url, last_page_ids)
                answer = "HTTP 404" if result.status_code == 404 else "Fehlerobjekt"
                console.print(f"[yellow]{url}: Antwort auf modified_since ({answer}) — Liste ohne Filter[/yellow]")
                notes.note_list(requested_url, f"{answer} nur mit Filter")
                retried_unfiltered = True
                tried_modified_since = False
                current_url = url
                continue
            if first_page_missing and retried_unfiltered:
                # Auch ohne Filter nicht da: Über den Filter sagte die erste Antwort nichts. Kommt die Liste
                # wieder, läuft sie wie die übrigen mit Filter statt mit Vermerk „filtert nicht“
                notes.clear_list(requested_url)
            if first_page_missing and report_missing:
                reason = "HTTP 404" if result.status_code == 404 else oparl_error_message(result.data)
                console.print(f"[dim]{url}: Liste gibt es bei der Quelle nicht ({reason})[/dim]")
                raise ListMissingError(url, reason, not_found=result.status_code == 404)

            # Nicht freigegeben (Issue #1086): Die erste Seite antwortet auch ohne Filter mit HTTP 403, und der
            # neutrale Client bekam ebenfalls eine Absage, etwa bei den Personen der Stadt Bochum (SD.NET RIM). Über
            # den Filter sagt das nichts: Ein Vermerk „filtert nicht“ aus der Anfrage mit Filter oder aus einem
            # früheren Lauf endet. Gibt die Quelle die Liste frei, läuft sie wie die übrigen mit Filter.
            if pages_fetched == 0 and not tried_modified_since and not strict_filter and result.forbidden_for_all:
                notes.clear_list(requested_url)
                if report_missing:
                    console.print(f"[dim]{url}: Liste gibt die Quelle nicht frei ({FORBIDDEN_LIST_REASON})[/dim]")
                    raise ListMissingError(url, FORBIDDEN_LIST_REASON, forbidden=True)

            if result.error:
                # Keine stille Lücke (Issue #123): der Aufrufer erfährt, welche
                # Liste ab welcher Seite fehlt, und nennt sie im Sync-Log.
                console.print(f"[red]Error fetching {current_url}: {result.error}[/red]")
                self._health(current_url).note_failed_list(url)
                # Mit der zuletzt ganz gelesenen Seite: Ein Vollabgleich setzt nach einer Störung dort fort (#1523)
                raise ListFetchError(url, current_url, result, last_page_url, last_page_ids)

            # Eine Folgeseite ohne Liste (leer, Fehlerobjekt, anderes JSON) ist eine Teilantwort (Issue #556):
            # Die Liste bricht mittendrin ab. Auf der ersten Seite heißt ein Fehlerobjekt dagegen „diese Liste
            # gibt es hier nicht“ (OParl 1.0).
            if pages_fetched > 0 and not _is_list_page(result.data):
                reason = oparl_error_message(result.data) if is_oparl_error(result.data) else "keine Liste"
                console.print(f"[red]Liste {url} bricht ab ({reason}): {current_url}[/red]")
                self._health(current_url).note_failed_list(url)
                partial = FetchResult(
                    url=current_url,
                    data=None,
                    status_code=result.status_code,
                    error=f"Folgeseite ohne Liste ({reason})",
                )
                raise ListFetchError(url, current_url, partial)

            if result.data is None:
                break

            # OParl 1.0 (more! rubin) liefert Fehlerobjekte mit HTTP 200,
            # z. B. "Requested class doesn't exist." für unbekannte Pfade.
            # Ohne diese Prüfung würde das Fehlerobjekt als Einzelobjekt
            # durch _extract_items laufen (Issue #122).
            if is_oparl_error(result.data):
                console.print(f"[red]OParl-Fehlerobjekt von {current_url}: {oparl_error_message(result.data)}[/red]")
                if strict_filter:
                    # Zeitscheibe (Issue #1033): Ein Fehlerobjekt statt der Liste ist keine leere Scheibe, sonst rückte
                    # der Fortschritt über ihre Objekte hinweg. Leere Treffer von SD.NET RIM (404, 802) gelten oben.
                    self._health(current_url).note_failed_list(url)
                    failed = FetchResult(
                        url=current_url,
                        data=None,
                        status_code=result.status_code,
                        error=f"Fehlerobjekt statt Liste ({oparl_error_message(result.data)})",
                    )
                    raise ListFetchError(url, current_url, failed)
                break

            # Server, die modified_since stillschweigend ignorieren (OParl 1.0, more! rubin): der Parameter fehlt in
            # self/next. Die Seite ist dann bereits die ungefilterte Liste — weiterlaufen, aber den Server für diese
            # Quelle vermerken, damit ihre übrigen Listen den toten Parameter nicht mehr senden (Issue #1041).
            # Behält die Quelle den Filter, endet ein fälliger Vermerk dieser Liste: Sie filtert wieder.
            if tried_modified_since and not strict_filter and pages_fetched == 0:
                if (
                    not self.carry_modified_since
                    and isinstance(result.data, dict)
                    and modified_since_dropped(result.data.get("links"))
                ):
                    console.print(
                        f"[yellow]{url}: Server ignoriert modified_since (Filter fehlt in den Listen-Links) "
                        f"— Client-seitiger Abgleich, vermerkt für diese Quelle[/yellow]"
                    )
                    notes.note_host(host, "Filter fehlt in den Listen-Links")
                    tried_modified_since = False
                elif notes.clear_list(requested_url):
                    console.print(f"[green]{url}: Liste filtert wieder mit modified_since, Vermerk gelöscht[/green]")

            self.stats.pages_fetched += 1
            pages_fetched += 1
            page_url = current_url
            read_pages.add(page_url)

            # Extract items - handle multiple OParl response formats
            items = self._extract_items(result.data)

            tally.add(items, result.data.get("pagination") if isinstance(result.data, dict) else None)

            settled = self._without_fresh_tombstones(items)
            if settled:
                self.stats.objects_processed += len(settled)
                yield settled
            # Fortsetzungsseite ist nur eine Folgeseite: Die erste Seite (mit ``list_params`` und Filtern) fragt ein
            # neuer Lauf ohnehin an, als Fortsetzung liefe sie im Kreis (``read_pages``)
            if next_page is not None or pages_fetched > 1:
                last_page_url = page_url
                last_page_ids = unique_page_ids(items)

            # Get next page URL (server preserves filter params in links.next)
            if isinstance(result.data, dict):
                links = result.data.get("links", {})
                current_url = links.get("next") if isinstance(links, dict) else None
                if current_url:
                    current_url = encode_filter_offset(str(current_url))
                if current_url and strict_filter:
                    # Zeitscheibe: Folgeseiten nie ohne Filter, fehlende Filter wieder anhängen (Issue #1033)
                    current_url = self._append_filters(current_url, modified_since, modified_until, keep=True)
                # Quelle filtert, verliert den Filter aber in links.next: wieder anhängen (ALLRIS)
                elif (
                    current_url
                    and tried_modified_since
                    and modified_since is not None
                    and self.carry_modified_since
                    and "modified_since" not in parse_qs(urlparse(current_url).query)
                ):
                    current_url = self._append_modified_since(current_url, modified_since)
            else:
                current_url = None

            # Check if we've reached max pages
            if max_pages and pages_fetched >= max_pages:
                if current_url:
                    # Nicht still (Issue #869): Der Aufrufer erfährt, ab welcher Seite die Liste ungelesen bleibt
                    self.page_limit_lists[requested_url] = str(current_url)
                break

            # Verweist links.next auf eine schon gelesene Seite, endete die Liste nie (Issue #869): Abbruch wie bei
            # einer Teilantwort, statt den Zyklus aller Quellen anzuhalten
            if current_url and current_url in read_pages:
                console.print(f"[red]Liste {url} läuft im Kreis: {page_url} verweist auf {current_url}[/red]")
                self._health(page_url).note_failed_list(url)
                raise ListFetchError(url, current_url, self._loop_result(current_url, result.status_code))

            # Immer neue Adressen, aber dieselben Einträge (OWL-IT, Issue #1088): Zwei Seiten in Folge ohne neue
            # Kennung gegenüber ihrer vorigen Seite, und die Quelle nennt noch eine weitere. Objektlisten haben keine
            # Seitengrenze, sie liefen sonst endlos im Takt des Hosts.
            if current_url and tally.circular:
                console.print(
                    f"[red]Liste {url} läuft im Kreis: Folgeseiten liefern immer dieselben Einträge ({page_url})[/red]"
                )
                self._health(page_url).note_failed_list(url)
                raise ListFetchError(
                    url, current_url, self._loop_result(current_url, result.status_code, error=REPEATED_PAGES_ERROR)
                )

        # Ganz gelesen, ohne Filter und ab der ersten Seite: Zählung für den Datenabgleich festhalten
        filtered = modified_since or modified_until or _has_list_filter(url) or _LIST_FILTERS & self.list_params.keys()
        whole = not filtered and next_page is None
        if whole and pages_fetched and requested_url not in self.page_limit_lists:
            self.list_counts[requested_url] = tally.count()

    def _without_fresh_tombstones(self, items: list[Any]) -> list[Any]:
        """
        Einträge ohne Löschmarken, die jünger als die Reifezeit der Quelle sind (``tombstone_delay``).

        ALLRIS 4 (Bonn, Osnabrück) meldet alle zwei Stunden einzelne Objekte als gelöscht und nimmt das im nächsten
        Durchlauf still zurück: mit dem alten ``modified``, also in keiner Änderungsliste. Sofort übernommen, fehlte
        jedes davon bis zum nächsten Vollabgleich (Bonn im Dezember 2026: 15.948 TOPs, 13.411 Dateien). Eine echte
        Löschung behält ihren Zeitpunkt; das Änderungsfenster reicht über die Reifezeit zurück
        (``SourceFetchOptions.modified_since_margin``), ein späterer Lauf übernimmt sie also. Ohne lesbaren Zeitpunkt
        oder mit einem Zeitpunkt weit in der Zukunft gilt die Löschmarke sofort.
        """
        settled = []
        for item in items:
            if self.fresh_tombstone(item):
                self.held_tombstones.add(str(item.get("id") or ""))
            else:
                settled.append(item)
        return settled

    def fresh_tombstone(self, item: Any) -> bool:
        """Löschmarke, die nach der Reifezeit der Quelle noch nicht gilt (``_without_fresh_tombstones``)?"""
        if self.tombstone_delay is None or not isinstance(item, dict) or item.get("deleted") is not True:
            return False
        stated = item.get("modified")
        modified = parse_datetime(stated) if isinstance(stated, str) else None
        if modified is None:
            return False
        if modified.tzinfo is None:
            modified = modified.replace(tzinfo=UTC)
        now = datetime.now(UTC)
        return now - self.tombstone_delay < modified < now + timedelta(days=1)

    @staticmethod
    def _maybe_no_hits(result: FetchResult) -> bool:
        """
        Kann diese Antwort auf eine gefilterte Liste „keine Treffer“ heißen (SessionNet: HTTP 401, oder HTTP 404 mit
        Problem Details)? Ob sie es heißt, klärt ``_filter_accepted``. Andere 404 bleiben ohne Gegenprobe, sonst
        kostete jede fehlende Liste eine Anfrage mehr.
        """
        return result.status_code == 401 or (result.status_code == 404 and problem_not_found(result.error_data))

    async def _filter_accepted(self, url: str) -> bool:
        """
        Gegenprobe zu HTTP 401 oder 404 auf ``modified_since``: Liefert dieselbe Liste mit einem Zeitpunkt vor allen
        Objekten Einträge, wertet die Quelle den Filter aus, und die Antwort hieß „keine Treffer“.

        SessionNet-OParl (Köln, Münster) beantwortet jede leere Trefferliste mit HTTP 401 („Unauthorized“), eine andere
        Fassung (ITK Rheinland: Neuss, Düsseldorf, Mönchengladbach, Grevenbroich, Rhein-Kreis Neuss) mit HTTP 404. Als
        abgelehnter Filter gewertet läse jeder Lauf ohne Änderungen die ganze Liste: in Köln fast jede Nacht 43.650
        Vorlagen, sodass das Abruffenster für den Vollabgleich nie reichte. Eine Anfrage je leerer Liste.
        """
        if self.deadline_passed():
            return False
        control = await self.fetch(self._append_modified_since(url, FILTER_CONTROL_SINCE), use_cache=False)
        data = control.data
        if control.error or is_oparl_error(data) or not _is_list_page(data):
            return False
        if isinstance(data, dict) and not self.carry_modified_since and modified_since_dropped(data.get("links")):
            return False
        return bool(self._extract_items(data))

    @staticmethod
    def _loop_result(page_url: str, status_code: int = 0, *, error: str | None = None) -> FetchResult:
        """
        Abbruch einer Liste, die im Kreis läuft: ``links.next`` verweist auf eine schon gelesene Seite (Issue #869),
        oder ein eigener Fehlertext ``error`` (Folgeseiten mit immer denselben Einträgen, Issue #1088).
        """
        return FetchResult(
            url=page_url,
            data=None,
            status_code=status_code,
            error=error or "Folgeseite verweist auf eine schon gelesene Seite",
        )

    async def probe_modified_since(self, list_url: str, since: datetime) -> str:
        """
        Prüft mit einer Anfrage, ob die Quelle eine Liste mit ``modified_since`` filtert.

        Unabhängig vom bisherigen Befund des Hosts (der Parameter wird immer gesendet). Ergebnis:
        ``supported`` (auch, wenn SD.NET RIM oder SessionNet „keine Treffer“ melden), ``unsupported`` (HTTP
        400/401/403), ``ignored`` (Filter fehlt in den Listen-Links oder die erste Seite enthält Objekte, die vor
        ``since`` zuletzt geändert wurden) oder ``inconclusive``.
        """
        if self.deadline_passed():
            return MODIFIED_SINCE_INCONCLUSIVE  # Zeitfenster der Quelle abgelaufen: keine Anfrage mehr
        url = self._append_modified_since(self._with_list_params(list_url, self.list_params), since)
        result = await self.fetch(url, use_cache=False)
        if result.error_kind is not None:
            return MODIFIED_SINCE_INCONCLUSIVE  # Sperre oder Störung, kein Befund zum Filter
        if result.status_code == 404 and sdnet_empty_list(result.error_data):
            return MODIFIED_SINCE_SUPPORTED  # leere Liste nach dem Filter: Die Quelle wertet ihn aus
        if self._maybe_no_hits(result) and await self._filter_accepted(
            self._with_list_params(list_url, self.list_params)
        ):
            return MODIFIED_SINCE_SUPPORTED  # SessionNet: HTTP 401 oder 404 heißt „keine Treffer“
        if result.status_code in (400, 401, 403):
            return MODIFIED_SINCE_UNSUPPORTED
        data = result.data
        if result.error or not isinstance(data, dict) or is_oparl_error(data):
            return MODIFIED_SINCE_INCONCLUSIVE
        if not self.carry_modified_since and modified_since_dropped(data.get("links")):
            return MODIFIED_SINCE_IGNORED
        cutoff = since - timedelta(minutes=1)  # Rundung der Quelle auf Sekunden oder Minuten
        for item in self._extract_items(data):
            modified = parse_datetime(item.get("modified")) if isinstance(item, dict) else None
            if modified is None:
                continue
            if modified.tzinfo is None:
                modified = modified.replace(tzinfo=UTC)
            if modified < cutoff:
                return MODIFIED_SINCE_IGNORED
        return MODIFIED_SINCE_SUPPORTED

    async def fetch_list_all(
        self,
        url: str,
        modified_since: datetime | None = None,
        max_pages: int | None = None,
    ) -> list[dict[str, Any]]:
        """
        Fetch all items from a paginated list.

        Args:
            url: The list URL
            modified_since: Only fetch items modified after this date (for filtering)
            max_pages: Maximum number of pages to fetch

        Returns:
            All items from all pages
        """
        all_items: list[dict[str, Any]] = []
        async for page in self.fetch_list(url, modified_since, max_pages):
            all_items.extend(page)
        return all_items

    @staticmethod
    def _with_list_params(url: str, list_params: Mapping[str, str]) -> str:
        """Listenparameter der Quelle ergänzen; vorhandene Parameter der URL bleiben unverändert."""
        if not list_params:
            return url
        parsed = urlparse(url)
        params = parse_qs(parsed.query, keep_blank_values=True)
        added = False
        for key, value in list_params.items():
            if key not in params:
                params[key] = [value]
                added = True
        if not added:
            return url
        return urlunparse(parsed._replace(query=urlencode(params, doseq=True)))

    @staticmethod
    def _append_modified_since(url: str, modified_since: datetime) -> str:
        """Append modified_since as OParl query parameter to URL."""
        parsed = urlparse(url)
        params = parse_qs(parsed.query)
        # OParl-Spec 2.5.5 verlangt das Format yyyy-mm-ddThh:mm:ss±hh:mm —
        # der Zeitzonen-Offset ist Pflicht. Naive datetimes als UTC auszeichnen,
        # sonst ist der Wert spec-widrig und Server dürfen ihn ablehnen.
        if modified_since.tzinfo is None:
            modified_since = modified_since.replace(tzinfo=UTC)
        params["modified_since"] = [modified_since.isoformat(timespec="seconds")]
        new_query = urlencode(params, doseq=True)
        return urlunparse(parsed._replace(query=new_query))

    @staticmethod
    def _append_filters(
        url: str, modified_since: datetime | None, modified_until: datetime | None, *, keep: bool = False
    ) -> str:
        """
        ``modified_since`` und ``modified_until`` einer Zeitscheibe an die Adresse hängen (Issue #1033), im Format von
        ``_append_modified_since``. ``keep``: nur fehlende Filter ergänzen (Folgeseiten aus ``links.next`` behalten
        die Werte der Quelle).
        """
        parsed = urlparse(url)
        params = parse_qs(parsed.query, keep_blank_values=True)
        changed = False
        for name, stamp in (("modified_since", modified_since), ("modified_until", modified_until)):
            if stamp is None or (keep and params.get(name)):
                continue
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=UTC)
            params[name] = [stamp.isoformat(timespec="seconds")]
            changed = True
        if not changed:
            return url
        return urlunparse(parsed._replace(query=urlencode(params, doseq=True)))

    @staticmethod
    def _extract_items(data: dict[str, Any] | list | Any) -> list[dict[str, Any]]:
        """
        Extract items from various OParl response formats.

        Handles:
        - Standard: {"data": [...], "links": {...}} (Köln, Münster, Bonn, Aachen)
        - Single object: {"type": "...Body", ...} (ITK Rheinland direct body)
        - Array without wrapper: [{...}, {...}] (some endpoints)
        """
        # Standard OParl list with data[] wrapper
        if isinstance(data, dict):
            items = data.get("data", [])
            if items:
                return items

            # Single object without data[] wrapper (ITK Rheinland pattern);
            # OParl-Fehlerobjekte (HTTP 200, type .../Error) sind keine Items.
            if data.get("type") and not is_oparl_error(data):
                return [data]

        # Array without data wrapper
        if isinstance(data, list):
            return data

        return []

    async def fetch_system(self, url: str) -> dict[str, Any] | None:
        """
        Fetch the OParl system object (entry point).

        Args:
            url: The system URL

        Returns:
            System data or None
        """
        result = await self.fetch(url, use_cache=False, skip_wait=True)
        return result.data
