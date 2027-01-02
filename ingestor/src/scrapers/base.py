"""
Basis-Bausteine des Scraper-Frameworks.

- ScraperConfig: Konfiguration je Quelle aus OParlSource.sync_config["scraper"]
- CrawlWindow: Zeitfenster für den Sitzungskalender
- ScraperAdapter: Protokoll, das jeder Vendor-Adapter erfüllt
- external_id-Normalisierung (kanonische Detail-URLs)
- content_hash: Feld-Diffing über kanonisiertes JSON
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Protocol
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from mandari_oparl.pacing import at_least_minimum

# Volatile Felder, die NICHT in den Content-Hash eingehen (ändern sich bei
# jedem Crawl bzw. sind der Hash selbst).
VOLATILE_HASH_FIELDS = ("modified", "created", "mandari:contentHash")

CONTENT_HASH_FIELD = "mandari:contentHash"

#: So viele Tage voraus liest der Kalender: 14 Monate. Kommunen legen im Herbst den ganzen Sitzungskalender des
#: Folgejahrs an (Issue #2000); mit 210 Tagen fehlte im Dezember das zweite Halbjahr.
DAYS_AHEAD = 430


@dataclass
class CrawlWindow:
    """Zeitfenster für Listen-Crawls (Sitzungskalender)."""

    start: date
    end: date

    @classmethod
    def from_days(cls, days_back: int, days_ahead: int, today: date | None = None) -> CrawlWindow:
        today = today or date.today()
        return cls(start=today + timedelta(days=days_back), end=today + timedelta(days=days_ahead))

    def months(self) -> list[tuple[int, int]]:
        """Alle (Jahr, Monat)-Paare im Fenster, chronologisch."""
        result: list[tuple[int, int]] = []
        year, month = self.start.year, self.start.month
        while (year, month) <= (self.end.year, self.end.month):
            result.append((year, month))
            month += 1
            if month > 12:
                month = 1
                year += 1
        return result


@dataclass(frozen=True)
class BodySpec:
    """
    Eine Körperschaft innerhalb einer Instanz mit mehreren Körperschaften.

    SessionNet unterscheidet sie über den Mandantenparameter ``__cpanr``
    (eine Samtgemeinde führt sich und ihre Mitgliedsgemeinden oft in einer
    Instanz). ``name``/``short_name`` leer = Name aus der Mandantenauswahl.
    """

    cpanr: int
    name: str | None = None
    short_name: str | None = None


# "auto" = Körperschaften aus der Mandantenauswahl der Instanz ermitteln
BODIES_AUTO = "auto"


def _parse_bodies(raw: Any) -> list[BodySpec] | str | None:
    """Liest scraper.bodies: fehlt = eine Körperschaft, "auto" oder Liste mit cpanr."""
    if raw is None:
        return None
    if isinstance(raw, str):
        if raw.strip().lower() == BODIES_AUTO:
            return BODIES_AUTO
        raise ValueError("sync_config['scraper']['bodies'] muss \"auto\" oder eine Liste sein.")
    if not isinstance(raw, list) or not raw:
        raise ValueError("sync_config['scraper']['bodies'] muss eine nicht leere Liste sein.")
    specs: list[BodySpec] = []
    seen: set[int] = set()
    for index, entry in enumerate(raw, start=1):
        if not isinstance(entry, dict):
            raise ValueError(f"sync_config['scraper']['bodies'][{index}] ist kein Objekt.")
        try:
            cpanr = int(entry.get("cpanr"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise ValueError(f"sync_config['scraper']['bodies'][{index}]: cpanr fehlt oder ist keine Zahl.") from None
        if cpanr < 1:
            raise ValueError(f"sync_config['scraper']['bodies'][{index}]: cpanr muss größer als 0 sein.")
        if cpanr in seen:
            raise ValueError(f"sync_config['scraper']['bodies']: cpanr {cpanr} doppelt.")
        seen.add(cpanr)
        name = str(entry.get("name") or "").strip() or None
        short_name = str(entry.get("short_name") or "").strip() or None
        specs.append(BodySpec(cpanr=cpanr, name=name, short_name=short_name))
    return specs


@dataclass
class ScraperConfig:
    """
    Adapter-Konfiguration je Quelle, gelesen aus
    OParlSource.sync_config["scraper"] (JSONB, additiv — keine Migration).
    """

    base_url: str
    body_name: str = "Unbekannte Kommune"
    # "asp" | "php" — Seiten-Endung der SessionNet-Installation.
    # None = Auto-Detect aus base_url-Probe.
    variant: str | None = None
    # Abstand je Host in Sekunden; nie unter einer Sekunde (mandari_oparl.pacing.MIN_REQUEST_INTERVAL, Issue #1025)
    rate_limit_seconds: float = 2.0
    max_concurrent: int = 1
    # Kalender-Fenster inkrementeller Läufe: [heute-60d, heute+430d]
    calendar_window_days: tuple[int, int] = (-60, DAYS_AHEAD)
    # Fenster für Full-Crawls (Historie)
    full_window_days: tuple[int, int] = (-365, DAYS_AHEAD)
    # Obergrenze für Detailseiten-Fetches je Lauf (Politeness/Pilot);
    # None = unbegrenzt
    max_detail_pages: int | None = None
    # Gremien-Mitglieder (kp0040) nur im Full-Crawl abrufen
    members_on_full_only: bool = True
    adapter_schema_version: int = 1
    # Mehrere Körperschaften je Instanz (SessionNet: __cpanr). None = eine
    # Körperschaft je Basis-URL (bisheriges Verhalten), "auto" = aus der
    # Mandantenauswahl ermitteln, sonst feste Liste.
    bodies: list[BodySpec] | str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_sync_config(cls, sync_config: dict[str, Any] | None) -> ScraperConfig:
        raw = dict((sync_config or {}).get("scraper") or {})
        base_url = raw.get("base_url") or ""
        if not base_url:
            raise ValueError("sync_config['scraper']['base_url'] fehlt — ohne Basis-URL kein Crawl.")
        window = raw.get("calendar_window_days") or (-60, DAYS_AHEAD)
        full_window = raw.get("full_window_days") or (-365, DAYS_AHEAD)
        known = {
            "base_url",
            "body_name",
            "variant",
            "rate_limit_seconds",
            "max_concurrent",
            "calendar_window_days",
            "full_window_days",
            "max_detail_pages",
            "members_on_full_only",
            "adapter_schema_version",
            "bodies",
        }
        return cls(
            base_url=base_url if base_url.endswith("/") else base_url + "/",
            body_name=raw.get("body_name") or "Unbekannte Kommune",
            variant=raw.get("variant"),
            rate_limit_seconds=at_least_minimum(
                float(raw.get("rate_limit_seconds", 2.0)), "scraper.rate_limit_seconds"
            ),
            max_concurrent=int(raw.get("max_concurrent", 1)),
            calendar_window_days=(int(window[0]), int(window[1])),
            full_window_days=(int(full_window[0]), int(full_window[1])),
            max_detail_pages=(int(raw["max_detail_pages"]) if raw.get("max_detail_pages") else None),
            members_on_full_only=bool(raw.get("members_on_full_only", True)),
            adapter_schema_version=int(raw.get("adapter_schema_version", 1)),
            bodies=_parse_bodies(raw.get("bodies")),
            extra={k: v for k, v in raw.items() if k not in known},
        )


class ScraperAdapter(Protocol):
    """
    Protokoll für Vendor-Adapter.

    Ein Adapter liefert einen Strom synthetischer OParl-1.1-Dicts mit
    stabilen id-URLs (kanonische Detailseiten-URLs des Vendors). Die
    Reihenfolge der Entity-Typen muss FK-kompatibel sein:
    organization -> person -> membership -> paper -> meeting -> consultation.

    Eine Quelle kann mehrere Körperschaften (Bodies) liefern: ``resolve_bodies``
    nennt sie vor dem Crawl, ``iter_body_entities`` ordnet jede Seite einer
    davon zu.
    """

    vendor: str
    schema_version: int

    def build_body(self) -> dict[str, Any]:
        """Synthetisches OParl-Body-Dict der Quelle (erste Körperschaft)."""
        ...

    async def resolve_bodies(self) -> list[dict[str, Any]]:
        """Alle Körperschaften der Quelle als synthetische OParl-Body-Dicts."""
        ...

    def iter_entities(self, window: CrawlWindow, full: bool) -> AsyncIterator[tuple[str, list[dict[str, Any]]]]:
        """Yield (entity_type, Seite von OParl-Dicts) in FK-Reihenfolge."""
        ...

    def iter_body_entities(
        self, window: CrawlWindow, full: bool
    ) -> AsyncIterator[tuple[str, str, list[dict[str, Any]]]]:
        """Yield (Body-Kennung, entity_type, Seite) in FK-Reihenfolge je Körperschaft."""
        ...

    @property
    def stats(self) -> ScrapeStats:
        """Parse-Statistik des laufenden Crawls."""
        ...


@dataclass
class ScrapeStats:
    """
    Statistik eines Crawl-Laufs: Parse-Quote und Vollständigkeit (Issue #556).

    Aus dem Fehlen eines Objekts schließt der Läufer nur, wenn der Lauf dessen Liste vollständig gelesen
    hat (``mandari_oparl.abgleich``). Nicht lesbare Seiten (Fehler, Sperr- oder fremde Seite), ein
    erreichtes Detailseiten-Budget und unvollständige Listen hält der Adapter hier fest.
    """

    pages_fetched: int = 0
    detail_pages_attempted: int = 0
    detail_pages_parsed: int = 0
    parse_failures: int = 0
    entities_parsed: int = 0
    #: Seiten ohne verwertbare Antwort: Fehler, Sperr-, Prüf- oder fremde Seite, toter Verweis
    failed_pages: int = 0
    #: davon tote Verweise: Die Quelle beantwortet die Seite selbst mit 404/410
    gone_pages: int = 0
    #: Objekttypen, deren Liste dieser Lauf nicht vollständig gelesen hat, je mit dem ersten Grund
    incomplete: dict[str, str] = field(default_factory=dict)
    #: Objekte, die eine Liste nennt, deren Detailseite aber nicht lesbar war: Es gibt sie in der Quelle
    listed: dict[str, set[str]] = field(default_factory=dict)
    #: Sitzungen, deren Tagesordnung der Lauf gelesen hat (mindestens ein Punkt), mit den gelieferten
    #: Tagesordnungspunkten (Löschabgleich der Tagesordnung, Issue #863)
    agendas: dict[str, set[str]] = field(default_factory=dict)

    @property
    def parse_quota(self) -> float:
        """Anteil erfolgreich geparster Detailseiten (1.0 wenn keine)."""
        if self.detail_pages_attempted == 0:
            return 1.0
        return self.detail_pages_parsed / self.detail_pages_attempted

    @property
    def complete(self) -> bool:
        """
        Hat der Lauf gelesen, was die Quelle anbietet? Jede Liste ganz und keine Seite gestört.

        Gestört heißt: Netzfehler, Zeitüberschreitung, 4xx außer 404/410, 5xx, Sperr- oder fremde Seite.
        Ein toter Verweis (404/410) oder eine einzelne nicht auswertbare Detailseite (etwa eine Vorlage ohne
        Betreff) macht den Lauf nicht unvollständig, sonst rückte die Aktualität einer Quelle mit einem
        dauerhaft toten Verweis nie vor. Gehäuft fallen sie in der Parse-Quote auf: Bricht sie ein, meldet
        der Läufer einen Fehler, und der Lauf zählt nicht als vollständig. Eine nicht lesbare Liste (auch
        404) hält der Adapter in :attr:`incomplete` fest.
        """
        return not self.incomplete and self.failed_pages <= self.gone_pages

    def mark_incomplete(self, reason: str, *entity_types: str) -> None:
        """Die Listen dieser Objekttypen sind in diesem Lauf nicht vollständig gelesen (erster Grund zählt)."""
        for entity_type in entity_types:
            self.incomplete.setdefault(entity_type, reason)

    def mark_listed(self, entity_type: str, external_id: str) -> None:
        """Die Liste nennt das Objekt, seine Detailseite war nicht lesbar: Es fehlt nicht."""
        self.listed.setdefault(entity_type, set()).add(external_id)


# ---------------------------------------------------------------------------
# external_id-Normalisierung
# ---------------------------------------------------------------------------


def normalize_external_id(url: str, keep_params: tuple[str, ...]) -> str:
    """
    Normalisiert eine Detailseiten-URL zur kanonischen external_id:
    https erzwingen, Host lowercase, nur ID-tragende Query-Parameter,
    Parameter sortiert, kein Fragment.
    """
    parsed = urlparse(url)
    scheme = "https"
    netloc = parsed.netloc.lower()
    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    params = [(k, v) for k, v in pairs if k in keep_params]
    params.sort()
    return urlunparse((scheme, netloc, parsed.path, "", urlencode(params), ""))


# ---------------------------------------------------------------------------
# Content-Hash (Feld-Diffing)
# ---------------------------------------------------------------------------


def _strip_volatile(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _strip_volatile(v) for k, v in value.items() if k not in VOLATILE_HASH_FIELDS}
    if isinstance(value, list):
        return [_strip_volatile(v) for v in value]
    return value


def content_hash(entity: dict[str, Any]) -> str:
    """
    sha256 über das kanonisierte JSON (ohne volatile Felder).

    Der Hash landet als "mandari:contentHash" im synthetischen Dict und
    damit im raw_json der DB — der Runner upsertet nur bei Differenz.
    """
    canonical = json.dumps(_strip_volatile(entity), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def with_content_hash(entity: dict[str, Any]) -> dict[str, Any]:
    """Ergänzt das Dict um seinen Content-Hash (idempotent)."""
    entity[CONTENT_HASH_FIELD] = content_hash(entity)
    return entity
