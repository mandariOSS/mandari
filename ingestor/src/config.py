"""
Ingestor Configuration

Settings for the OParl synchronization service.
"""

from functools import lru_cache
from importlib import metadata

from mandari_oparl.crawler import user_agent as crawler_user_agent
from mandari_oparl.geheimnisse import laden as geheimnisse_laden
from mandari_oparl.pacing import DEFAULT_INTERVAL
from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _ingestor_version() -> str:
    """Paketversion für den User-Agent; ohne installiertes Paket (z. B. Quellbaum) ein fester Wert."""
    try:
        return metadata.version("mandari-ingestor")
    except metadata.PackageNotFoundError:
        return "0.1.0"


# Transparenter User-Agent (Produkt-Token/Version, Infoseite, Kontaktadresse), damit
# Betreiber uns identifizieren, auf der Infoseite unsere Regeln finden und uns gezielt
# drosseln, ausschließen oder ansprechen können (mandari_oparl.crawler). Dasselbe
# Produkt-Token wertet die robots.txt-Prüfung aus.
# Mindestens ein RIS filtert den Begriff „crawler“ im User-Agent und antwortet mit 403,
# obwohl derselbe Abruf mit neutralem Client durchgeht (Issue #123). Seit die Infoseite
# /ingestor/ statt /crawler/ heißt, enthält der Standard das Wort nicht mehr. Für Quellen
# mit anderen Wortfiltern gilt der User-Agent je Quelle (OParlSource.user_agent), z. B. ohne
# Infoseiten-Pfad; die Sperre meldet der Monitor als „User-Agent gesperrt“.
DEFAULT_USER_AGENT = crawler_user_agent(_ingestor_version())

# Passwörter und Schlüssel aus Dateien (NAME_FILE, Issue #1950), bevor Settings die Umgebung liest
geheimnisse_laden()


class Settings(BaseSettings):
    """Ingestor settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",  # Ignore extra env vars from Django's .env
    )

    # Database (will be converted to asyncpg in __init__)
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/mandari"

    def model_post_init(self, __context: object) -> None:
        """Convert database URL to use asyncpg driver for async operations."""
        # Ensure we use asyncpg for async SQLAlchemy
        if self.database_url.startswith("postgresql://"):
            object.__setattr__(
                self, "database_url", self.database_url.replace("postgresql://", "postgresql+asyncpg://", 1)
            )
        elif self.database_url.startswith("postgres://"):
            object.__setattr__(
                self, "database_url", self.database_url.replace("postgres://", "postgresql+asyncpg://", 1)
            )

    # Redis
    redis_url: str = "redis://localhost:6379"

    # Search
    elasticsearch_url: str = "http://localhost:9200"

    # OParl Sync Settings
    oparl_request_timeout: int = 60  # Sekunden pro HTTP-Request (zuvor 300)
    oparl_max_retries: int = 3  # Wiederholungsversuche bei Fehlern (zuvor 5)
    oparl_retry_backoff: float = 2.0
    # Höchstens so viele entpackte MiB liest der Client je Antwort einer Quelle (OParl-JSON, HTML-Seiten): gestreamt
    # und begrenzt entpackt (src/client/redirects.py:read_limited). Ohne Grenze ergäbe eine kleine gepackte Antwort
    # Hunderte Megabyte im gemeinsamen Prozess. Eine größere Antwort gilt als Abruffehler.
    oparl_max_response_mb: int = Field(
        default=64,
        ge=1,
        validation_alias=AliasChoices("INGESTOR_OPARL_MAX_RESPONSE_MB", "oparl_max_response_mb"),
    )
    # Wartezeit je Abrufplatz; gilt nur noch mit abgeschalteter Drossel (INGESTOR_REQUEST_INTERVAL=0)
    oparl_wait_time: float = 0.05
    # Drossel je Host über alle Quellen und Prozesse (src/client/host_pacing.py): Mindestabstand in Sekunden
    # zwischen zwei Anfragen an denselben Host. Standard eine Anfrage je Sekunde; je Quelle über
    # sync_config["request_interval"] nur langsamer (Werte unter einer Sekunde werden angehoben, Issue #1025).
    # 0 schaltet die Drossel ab (nur für Tests und Notfälle).
    request_interval: float = Field(
        default=DEFAULT_INTERVAL,
        validation_alias=AliasChoices("INGESTOR_REQUEST_INTERVAL", "request_interval"),
    )
    # Datei-Downloads gehen nur an öffentliche Adressen (mandari_oparl.ziel): Die Adressen nennt die Quelle, und
    # eine Antwort aus dem internen Netz landete als Text im öffentlichen Bestand. Private Netze nur mit diesem
    # Schalter (Selbstbetrieb im Intranet, derselbe wie in der Anwendung); Loopback und Link-Local nie.
    fetch_allow_private_networks: bool = Field(
        default=False,
        validation_alias=AliasChoices("INSIGHT_FETCH_ALLOW_PRIVATE_NETWORKS", "fetch_allow_private_networks"),
    )
    # Hostnamen, die von der Prüfung ausgenommen sind (kommagetrennt), etwa der eigene Dienst im internen Netz,
    # wenn der Ingestor veröffentlichte Dateien von mandari Session unter einem internen Namen abruft.
    fetch_internal_hosts: str = Field(
        default="",
        validation_alias=AliasChoices("INGESTOR_FETCH_INTERNAL_HOSTS", "fetch_internal_hosts"),
    )
    # Höchstens so viele laufende Anfragen je Host in einem Prozess (Reservierung des Takts und Anfrage
    # zusammen). Hält den reservierten Takt kurz: Ohne Grenze reservierte jeder Abrufplatz einen eigenen
    # Zeitpunkt, der Horizont je Host lag bei 20 Plätzen 20 s voraus, und die Vorschau fand keinen freien
    # Zeitpunkt mehr. 0 = keine Grenze.
    host_max_concurrent: int = Field(
        default=2,
        validation_alias=AliasChoices("INGESTOR_HOST_MAX_CONCURRENT", "host_max_concurrent"),
    )
    # Änderungsfenster inkrementeller Läufe (Issue #1025): modified_since ist der Beginn des letzten vollständig
    # erfolgreichen Abgleichs der Kommune abzüglich dieses Sicherheitsabstands in Minuten. Er fängt abweichende
    # Uhren und Zeitzonenfehler der Quelle sowie spät sichtbare Änderungen ab. Je Quelle abweichend über
    # sync_config["modified_since_margin_minutes"]. Ohne vollständigen Abgleich gilt das Fenster von sieben Tagen.
    modified_since_margin_minutes: int = Field(
        default=120,
        validation_alias=AliasChoices("INGESTOR_MODIFIED_SINCE_MARGIN_MINUTES", "modified_since_margin_minutes"),
    )
    oparl_etag_cache_enabled: bool = True
    oparl_modified_since_enabled: bool = True
    oparl_max_concurrent: int = 20  # Concurrent HTTP requests

    # Parallel Processing
    max_workers: int = 8  # Increased from 4
    # Max bodies of one source synced concurrently. Bounds peak memory:
    # each in-flight body sync holds pages, caches and extraction buffers.
    # Env-overridable (SYNC_BODY_CONCURRENCY).
    sync_body_concurrency: int = 2
    # Max sources synced concurrently in sync_all (CLI ``sync --all``).
    # Together with sync_body_concurrency and sync_entity_concurrency this bounds the
    # peak parallelism (sources x bodies x entity types) and therefore
    # the memory budget of a sync cycle (Issue #22).
    # Env-overridable (SYNC_SOURCE_CONCURRENCY).
    sync_source_concurrency: int = 2
    # Takt je Quelle im Daemon (Issue #1026): höchstens so viele Quellen laufen gleichzeitig, je Quelle höchstens
    # ein Lauf. Vollabgleiche belegen höchstens alle Plätze bis auf einen, damit Änderungsabgleiche anderer Quellen
    # nie warten müssen. Der Takt je Server (request_interval, host_max_concurrent) gilt unabhängig davon.
    sync_pool_size: int = Field(
        default=4,
        validation_alias=AliasChoices("INGESTOR_SYNC_POOL_SIZE", "sync_pool_size"),
    )
    # Gesamtfrist je Lauf im Daemon, in Minuten (0: keine): Danach endet der Lauf, zählt als Fehlversuch der Quelle
    # und gibt seinen Platz im Pool zurück. Ohne sie hält eine Quelle, die endlos neue Seiten liefert oder tropfend
    # antwortet, ihren Platz beliebig lange. Großzügig gewählt: Ein abgebrochener Änderungsabgleich rückt sein
    # Änderungsfenster nicht vor; nur die Texterkennung behält, was sie geschafft hat.
    sync_run_deadline_minutes: int = Field(
        default=180,
        ge=0,
        validation_alias=AliasChoices("INGESTOR_SYNC_RUN_DEADLINE_MINUTES", "sync_run_deadline_minutes"),
    )
    # Dasselbe für Vollabgleiche; Fenster und Zeitscheiben der Quelle beenden sie meist früher
    sync_full_deadline_minutes: int = Field(
        default=24 * 60,
        ge=0,
        validation_alias=AliasChoices("INGESTOR_SYNC_FULL_DEADLINE_MINUTES", "sync_full_deadline_minutes"),
    )
    # Module der Installation, die einen eigenen Abholweg anmelden (Kommaliste, ``src/sync/abholwege.py``)
    ingestor_modules: str = Field(
        default="",
        validation_alias=AliasChoices("INGESTOR_MODULES", "ingestor_modules"),
    )
    # Datenabgleich mit der Schnittstelle der Kommune (Issue #1525, ``src/sync/datenabgleich.py``): nach einem
    # erfolgreichen Lauf höchstens einmal täglich je Quelle ``totalElements`` der Hauptlisten gegen den Bestand.
    # ``false`` schaltet ihn im Daemon ab (der Befehl ``datenabgleich`` bleibt)
    datenabgleich_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("INGESTOR_DATENABGLEICH", "datenabgleich_enabled"),
    )
    # Max entity-type syncs running concurrently within one body
    # (organizations/persons, meetings/papers, locations/agenda items/
    # files/consultations). Env-overridable (SYNC_ENTITY_CONCURRENCY).
    sync_entity_concurrency: int = 2

    # File Storage
    file_storage_path: str = "./data/files"
    download_files: bool = True

    # Scheduler Settings
    sync_interval_minutes: int = 10  # Incremental sync every 10 minutes
    full_sync_interval_hours: int = 24  # Full sync once a day
    sync_enabled: bool = True

    # Metrics Settings
    metrics_enabled: bool = True  # Enable Prometheus metrics
    metrics_port: int = 9090  # Port for metrics HTTP server

    # Circuit Breaker Settings
    circuit_breaker_enabled: bool = True  # Enable circuit breakers
    circuit_breaker_failure_threshold: int = 5  # Failures before opening
    circuit_breaker_recovery_timeout: float = 60.0  # Seconds to wait
    circuit_breaker_success_threshold: int = 2  # Successes to close
    # Abrufe warten bei offenem Schutzschalter einmal bis „halb offen“, wenn das höchstens so viele Sekunden dauert;
    # sonst brächen parallel laufende Listen desselben Hosts sofort ab (Issue #1523). 0 schaltet das Warten ab
    circuit_breaker_half_open_wait: float = 90.0

    # Text Extraction
    text_extraction_enabled: bool = True
    text_extraction_max_size_mb: int = 50
    text_extraction_concurrency: int = 4
    text_extraction_timeout: float = 120.0
    text_extraction_batch_size: int = 500
    # Texterkennung mit Grenzen (Issue #817): Rendern und Tesseract je Seite als Unterprozess mit Speicher- und
    # Zeitgrenze, Auflösung je Seitengröße gedeckelt, Zeitbudget je Datei (danach gilt der bis dahin erkannte Text)
    ocr_dpi: int = 200
    ocr_max_megapixels: float = 8.0
    ocr_memory_limit_mb: int = 1024
    ocr_page_timeout: float = 120.0
    ocr_file_budget_seconds: float = 1200.0
    ocr_max_pages: int = 100
    # Die Textebene (pypdf) eines PDFs liest ein eigener Prozess mit Grenze des Adressraums in MB (0 = ohne) und
    # Zeitgrenze in Sekunden, nie der Ingestor selbst (wie die erste Stufe der Anwendung, Issue #1107). Darüber geht
    # die Datei an die Erkennung aus dem Bild. Höchstens TEXT_LAYER_CONCURRENCY solche Prozesse laufen zugleich, über
    # alle Quellen und Plätze: Anzahl × Grenze plus Grundbedarf (rund 200 MB) unter dem Speicherlimit des Containers
    # halten (Compose: INGESTOR_TEXT_LAYER_*, DEPLOYMENT.md).
    text_layer_memory_limit_mb: int = 384
    text_layer_timeout: float = 120.0
    text_layer_concurrency: int = 2
    # Dateien in "processing", deren Bearbeitung länger zurückliegt, gelten als abgebrochen (Worker beendet):
    # zurück nach "pending", nach TEXT_EXTRACTION_MAX_ATTEMPTS abgebrochenen Versuchen "failed" (Speichergrenze)
    text_extraction_stale_minutes: int = 60
    text_extraction_max_attempts: int = 3
    # Wer den Text erkennt (Issue #530): "ingestor" = dieser OCR-Worker (Standard), "worker" = Aufträge
    # file.extract_text der Anwendung (Warteschlange ocr); dann ruht die Texterkennung hier. Gleiche Variable
    # in Anwendung und Ingestor setzen, sonst arbeiten beide oder keiner.
    text_extraction_runner: str = "ingestor"

    # Dokumentablage (Issue #788): Dateien, die der Ingestor für den Text ohnehin lädt, legt er gleich in
    # der Ablage nach SHA-256 der Anwendung ab (gleiches Volume, OPARL_FILES_ROOT). Leer = nicht ablegen.
    # Nur gelistete Kommunen, nur mit FILE_STORE_LAYOUT=sha256, nie unter FILE_CACHE_MIN_FREE_GB freiem Platz.
    oparl_files_root: str = ""
    file_store_layout: str = "sha256"
    file_cache_min_free_gb: int = 15

    # Mistral-kompatible Texterkennung (optional): nur mit Schlüssel UND Basis-URL (MISTRAL_BASE_URL), deren
    # Host in der Positivliste KI_ERLAUBTE_HOSTS steht (kommagetrennt, leer = nichts erlaubt,
    # shared/mandari_dokumente/ki_hosts.py, Issue #950). Sonst lokal per Tesseract; Tesseract bleibt Rückfall.
    mistral_api_key: str = ""
    mistral_base_url: str = ""
    ki_erlaubte_hosts: str = ""
    mistral_ocr_model: str = "pixtral-12b-2409"
    mistral_ocr_rate_limit: int = 60  # Anfragen je Minute und Prozess (wie in der Anwendung)

    # Elasticsearch Indexing
    elasticsearch_indexing_enabled: bool = True
    elasticsearch_batch_size: int = 500
    # Suchindex als Abonnement der Anwendung (Issue #527, DEPLOYMENT.md „Suchindex als Abonnement“): Mit "aktiv"
    # schreibt nur noch das Abonnement suchindex den Index, der Ingestor schreibt dann nicht mehr, gleich was
    # ELASTICSEARCH_INDEXING_ENABLED sagt. Derselbe Schalter wie in der Anwendung (aus, schatten, aktiv).
    search_index_subscription: str = "aus"

    # Ereignistechnik (docs/adr/20260929-ereignistechnik-postgres.md): Der Ingestor meldet Änderungen am
    # RIS-Bestand als ris.*-Ereignisse im Journal (events_event), in derselben Transaktion wie die
    # Datenänderung. Standard aus; der Betrieb schaltet das Schreiben gezielt ein, sobald die
    # Django-Migration der Ereignistechnik eingespielt ist und der Sequenzierer läuft
    # (Env INGESTOR_EVENTS_ENABLED). Eingeschaltet kostet jeder Upsert eine zusätzliche Abfrage
    # (bisheriger Stand, mit Zeilensperre) und bei echter Änderung ein INSERT ins Journal.
    # Der Schalter gilt für alle Quellen; eine einzelne nimmt sync_config["events_enabled"] = false
    # aus (src/storage/database.py, SYNC_CONFIG_EVENTS_KEY).
    events_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("INGESTOR_EVENTS_ENABLED", "events_enabled"),
    )

    # User-Agent für OParl-Client und Scraper (siehe DEFAULT_USER_AGENT).
    # Env INGESTOR_USER_AGENT; SCRAPER_USER_AGENT bleibt als älterer Name gültig.
    user_agent: str = Field(
        default=DEFAULT_USER_AGENT,
        validation_alias=AliasChoices("INGESTOR_USER_AGENT", "SCRAPER_USER_AGENT", "user_agent"),
    )

    # Sperr- und Störungserkennung je Host (Issue #123): Auf HTTP 403 folgt genau
    # eine Vergleichsanfrage mit neutralem Client-Header — nur zur Diagnose, der
    # Regelbetrieb läuft weiter mit unserem User-Agent. Ab N aufeinanderfolgenden
    # 5xx-Antworten je Host gilt die Quelle als gestört (Fehlerklasse
    # server_error_series) und wird geschont.
    oparl_ua_probe_enabled: bool = True
    oparl_server_error_series_threshold: int = 5

    # Scraper (Nicht-OParl-Quellen, siehe src/scrapers/ und docs/SCRAPER_SOURCES.md).
    # Log-Warnung + Fehler-Eintrag, wenn die Parse-Quote eines Laufs
    # (erfolgreich geparste Detailseiten / abgerufene Detailseiten)
    # unter diesen Wert fällt (Parser-Bruch-Erkennung).
    scraper_parse_quota_warn: float = 0.8
    # Objekte werden erst nach N aufeinanderfolgenden Full-Crawls ohne
    # Sichtung als geloescht markiert (Tombstone, nie physisch).
    scraper_tombstone_full_crawls: int = 3
    # Bremse (Issue #556, wie FILE_RECONCILE_MAX_MISSING beim Datei-Löschabgleich): Fehlen in einem
    # vollständigen Full-Crawl mehr Objekte eines Typs, zählt der Lauf für diesen Typ keines davon.
    scraper_tombstone_max_missing: int = 10


def elasticsearch_writes_enabled(current: Settings) -> bool:
    """Schreibt der Ingestor den Suchindex? Nicht ausgeschaltet und nicht, wenn ihn das Abonnement schreibt (#527)."""
    return current.elasticsearch_indexing_enabled and current.search_index_subscription.strip().lower() != "aktiv"


@lru_cache
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()


settings = get_settings()
