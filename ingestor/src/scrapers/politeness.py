"""
Höflicher HTML-Fetcher für Scraper-Adapter.

- Drossel je Host über alle Quellen und Prozesse (konfigurierbar je Quelle, Default 1 Request / 2 s)
- max_concurrent=1 je Quelle (Serialisierung über Lock); dazu wie im OParl-Abgleich höchstens
  ``settings.host_max_concurrent`` offene Anfragen je Host und Prozess, auch am Ziel einer Weiterleitung
  (``host_pacer.limit``, der Platz zieht mit, Issue #1036)
- robots.txt-Respekt nach RFC 9309 mit Platzhaltern (src/client/robots.py, 24-h-Cache je Host), auch für das
  Ziel jeder Weiterleitung, die zudem im Takt läuft (src/client/redirects.py)
- Transparenter User-Agent (settings.user_agent, je Quelle überschreibbar)
- Ende des Abruffensters der Quelle (``sync_config["sync_window"]``, Issue #1186): danach keine Anfrage mehr
  (``CrawlWindowClosedError``)
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import httpx
from mandari_oparl.robots import KIND_API, Decision, RobotsOverride
from rich.markup import escape

from src.client import redirects
from src.client.host_pacing import HostSlot, host_pacer
from src.client.robots import robots_gate
from src.config import settings
from src.metrics import metrics
from src.redaction import MaskingConsole

console = MaskingConsole()

#: Höchstens so viele entpackte Bytes einer Seite kommen in den Speicher; Seiten der Ratsinformationssysteme liegen
#: weit darunter. Eine größere Antwort gilt als nicht abrufbar.
MAX_PAGE_BYTES = 16 * 1024 * 1024
#: Gesamtfrist für den Abruf einer Seite samt Weiterleitungen (Zeit im Netz); das Zeitlimit des Clients gilt nur je
#: Lesevorgang
PAGE_DEADLINE = 180.0


class RobotsDisallowedError(Exception):
    """robots.txt verbietet den Abruf des Pfads für unseren User-Agent."""


class RobotsUnreachableError(Exception):
    """robots.txt des Hosts nicht erreichbar (5xx, 408, 429, Netzfehler): Abruf zurückgestellt, keine Sperre."""


class CrawlWindowClosedError(Exception):
    """Abruffenster der Quelle abgelaufen (``sync_config["sync_window"]``, Issue #1186): keine weitere Seite."""


class PoliteFetcher:
    """
    Async-HTML-Fetcher mit Politeness-Garantien.

    Bewusst getrennt vom OParlClient (JSON-orientiert): liefert Roh-HTML,
    erzwingt strengere Defaults und prüft robots.txt vor jedem Request.
    """

    def __init__(
        self,
        rate_limit_seconds: float = 2.0,
        timeout: float = 30.0,
        max_retries: int = 3,
        user_agent: str | None = None,
        source_name: str = "scraper",
        respect_robots: bool = True,
        robots_override: RobotsOverride | None = None,
        fetch_deadline: datetime | None = None,
    ) -> None:
        self.rate_limit_seconds = max(0.0, rate_limit_seconds)
        self.timeout = timeout
        self.max_retries = max_retries
        self.user_agent = user_agent or settings.user_agent
        self.source_name = source_name
        self.respect_robots = respect_robots
        self.robots_override = robots_override
        #: Ende des Abruffensters der Quelle (UTC, Issue #1186): danach wirft ``fetch_text`` ohne Anfrage
        self.fetch_deadline = fetch_deadline

        self._client: httpx.AsyncClient | None = None
        self._lock = asyncio.Lock()  # max_concurrent=1: serialisiert alle Requests
        self.pages_fetched = 0
        #: HTTP-Status der letzten Antwort von :meth:`fetch_text` (``None``: keine Antwort, etwa Netzfehler).
        #: Unterscheidet „die Quelle sagt, die Seite gibt es nicht“ (404/410) von einer Störung (Issue #556).
        self.last_status: int | None = None
        #: Rohbytes der letzten Antwort mit Status 200 (``None`` sonst): Adapter, deren Quellen einen falschen
        #: Zeichensatz deklarieren, dekodieren selbst (ALLRIS 3: ISO-8859-1 deklariert, Windows-1252 geschrieben)
        self.last_content: bytes | None = None
        #: Adresse der letzten Antwort nach Weiterleitungen (``None``: keine Antwort), etwa die Anmeldeseite einer
        #: Quelle, die nicht öffentliche Seiten dorthin umleitet
        self.last_url: str | None = None

    async def __aenter__(self) -> PoliteFetcher:
        # Weiterleitungen folgen wir selbst, im Takt und nach der robots.txt des Ziels (src/client/redirects.py)
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self.timeout),
            headers={"User-Agent": self.user_agent},
            follow_redirects=False,
            # Nur geprüfte Adressen: Folgeseiten und Verweise stehen in den Seiten der Quelle
            transport=redirects.pinned_transport(),
        )
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    # ------------------------------------------------------------------
    # robots.txt
    # ------------------------------------------------------------------

    async def _pace(self, url: str) -> None:
        await host_pacer.wait(url, self.rate_limit_seconds)

    def _before_redirect(self, slot: HostSlot) -> Callable[[str], Awaitable[None]]:
        """
        Vor einer Weiterleitung: Platz in der Grenze je Host zum Ziel umziehen (Issue #1036), robots.txt des Ziels
        prüfen, dann im Takt (Issue #1027).
        """

        async def before_redirect(url: str) -> None:
            await slot.move_to(url)
            decision = await self.decide(url)
            if not decision.allowed:
                raise redirects.RedirectRefusedError(url, decision)
            await self._pace(url)

        return before_redirect

    async def decide(self, url: str, kind: str = KIND_API) -> Decision:
        """robots.txt-Entscheidung für die URL mit unserem User-Agent (RFC 9309)."""
        if not self.respect_robots:
            return Decision(allowed=True, state="disabled")
        return await robots_gate.decide(
            self._client, url, user_agent=self.user_agent, kind=kind, override=self.robots_override, pace=self._pace
        )

    async def is_allowed(self, url: str, kind: str = KIND_API) -> bool:
        """Prüft, ob robots.txt den Abruf der URL für unseren User-Agent erlaubt (RFC 9309)."""
        return (await self.decide(url, kind)).allowed

    def _check_deadline(self, url: str) -> None:
        """Nach dem Ende des Abruffensters geht keine Anfrage mehr an die Quelle (Issue #1186)."""
        if self.fetch_deadline is not None and datetime.now(UTC) >= self.fetch_deadline:
            raise CrawlWindowClosedError(url)

    # ------------------------------------------------------------------
    # Fetch
    # ------------------------------------------------------------------

    async def fetch_text(self, url: str) -> str | None:
        """
        Holt eine Seite als Text (None bei nicht behebbarem Fehler).

        Wirft RobotsDisallowedError, wenn robots.txt den Pfad verbietet, und RobotsUnreachableError, wenn
        die robots.txt nicht erreichbar ist (dann später erneut versuchen, keine Sperre). Nach dem Ende des
        Abruffensters der Quelle wirft sie ``CrawlWindowClosedError``, ohne anzufragen, auch vor einem neuen Versuch.
        """
        if not self._client:
            raise RuntimeError("PoliteFetcher nicht initialisiert — 'async with' verwenden.")

        self._check_deadline(url)
        decision = await self.decide(url)
        if decision.unreachable:
            raise RobotsUnreachableError(f"{url}: {decision.reason}")
        if not decision.allowed:
            raise RobotsDisallowedError(url)

        last_error: str | None = None
        self.last_status = None
        self.last_content = None
        self.last_url = None

        for attempt in range(self.max_retries):
            async with self._lock, host_pacer.limit(url, self.rate_limit_seconds) as slot:
                # Drossel je Host über alle Quellen und Prozesse (src/client/host_pacing.py); je Host höchstens
                # host_max_concurrent offene Anfragen im Prozess, der Platz zieht bei Weiterleitungen mit
                await self._pace(url)
                # Nach dem Warten auf Platz und Takt: Ist das Abruffenster inzwischen zu, geht nichts mehr raus
                self._check_deadline(url)

                try:
                    # Gestreamt und mit Obergrenze gelesen (redirects.read_limited): Die Seite eines fremden Servers
                    # belegt nur begrenzt Speicher, auch komprimiert. Nur gzip anbieten, das entpacken wir selbst
                    deadline = redirects.Deadline(PAGE_DEADLINE)
                    response = await redirects.send(
                        self._client,
                        self._client.build_request("GET", url, headers={"Accept-Encoding": "gzip"}),
                        before_redirect=self._before_redirect(slot),
                        stream=True,
                        deadline=deadline,
                    )
                    body = await redirects.read_limited(response, MAX_PAGE_BYTES + 1, deadline=deadline)
                except redirects.RedirectRefusedError as refused:
                    # Ziel einer Weiterleitung gesperrt bzw. seine robots.txt nicht erreichbar: wie beim Ziel selbst
                    if refused.decision.unreachable:
                        raise RobotsUnreachableError(f"{refused.url}: {refused.decision.reason}") from None
                    raise RobotsDisallowedError(refused.url) from None
                except httpx.HTTPError as e:
                    last_error = str(e)
                    self.last_status = None
                    metrics.record_http_error(self.source_name, "request_error")
                    continue

            self.pages_fetched += 1
            metrics.record_scraper_page(self.source_name)
            self.last_status = response.status_code
            self.last_url = str(response.url)

            if response.status_code == 200:
                if len(body) > MAX_PAGE_BYTES:
                    console.print(f"[red]Scraper: Seite über der Größengrenze, nicht ausgewertet: {escape(url)}[/red]")
                    return None
                self.last_content = body
                # Zeichensatz laut Antwort, sonst UTF-8; nicht darstellbare Bytes ersetzt (wie ``Response.text``)
                return body.decode(response.encoding or "utf-8", errors="replace")
            if response.status_code in (404, 410):
                return None
            if response.status_code >= 500:
                last_error = f"HTTP {response.status_code}"
                metrics.record_http_error(self.source_name, f"http_{response.status_code}")
                await asyncio.sleep(2.0 * (attempt + 1))
                continue
            # 4xx (außer 404/410): nicht wiederholen
            console.print(f"[yellow]Scraper: HTTP {response.status_code} für {escape(url)}[/yellow]")
            return None

        # Fehlertext und Adresse stammen vom fremden Server (etwa ein Kopfzeilenwert): nie als Markup auswerten
        console.print(f"[red]Scraper: Abruf fehlgeschlagen ({escape(str(last_error))}): {escape(url)}[/red]")
        return None
