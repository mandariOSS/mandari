"""
Mandari Ingestor - CLI Entry Point

Command-line interface for OParl data synchronization.

Neue Quellen legt ``manage.py add_oparl_source`` in der Anwendung an, inaktiv (Issue #555); der Ingestor gleicht nur
registrierte Quellen ab.

Usage:
    # Run incremental sync
    uv run python -m src.main sync --source https://example.oparl.org/oparl/v1

    # Run full sync
    uv run python -m src.main sync --source https://example.oparl.org/oparl/v1 --full

    # Show status
    uv run python -m src.main status
"""

import asyncio
import sys

# Fix Windows console encoding - prevents UnicodeEncodeError with charmap codec
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import json
import shlex
from datetime import UTC
from os.path import commonprefix
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import typer
from mandari_oparl.pacing import host_of
from rich.panel import Panel
from rich.table import Table

from src.config import settings
from src.redaction import MaskingConsole, mask_credentials
from src.sync.orchestrator import SyncOrchestrator

app = typer.Typer(
    name="mandari-ingestor",
    help="OParl data synchronization service for Mandari",
    add_completion=False,
)
console = MaskingConsole()


# Typer merkt sich je App genau einen Callback; ein zweites @app.callback() ersetzt diesen stillschweigend,
# dann liefen Logging und Tracing nie (Issue #426). tests/test_cli_startup.py sichert das ab.
@app.callback()
def main() -> None:
    """
    Mandari OParl Ingestor - High-performance sync service for municipal data.

    Runs before every command: sets up logging (LOG_FORMAT/LOG_LEVEL) and tracing
    (OTEL_EXPORTER_OTLP_ENDPOINT). The help text shown by ``--help`` comes from ``typer.Typer(help=...)``.
    """
    from src.observability import setup_logging, setup_opentelemetry

    setup_logging()
    setup_opentelemetry()


def print_banner() -> None:
    """Print the application banner."""
    console.print(
        Panel.fit(
            "[bold blue]Mandari OParl Ingestor[/bold blue]\n"
            "[dim]High-performance sync service for municipal data[/dim]",
            border_style="blue",
        )
    )
    console.print()


#: Höchstens so viele Quellen desselben Servers nennt der Hinweis zu einer unbekannten Adresse
SERVER_SOURCES_SHOWN = 5


def _address_key(url: str) -> tuple[str, str, str]:
    """Adresse zum Vergleich mit registrierten Quellen: ohne Schema, Port und Schrägstrich am Ende."""
    parts = urlsplit(url)
    return host_of(url), parts.path.rstrip("/"), parts.query


def _print_sync_hint(source: Any, body_filter: str | None = None) -> None:
    """Befehl für eine registrierte Quelle; für eine inaktive keiner, denn ``sync`` fragt auch sie ab."""
    if not source.is_active:
        console.print(
            "[yellow]Die Quelle ist inaktiv. Bitte nicht von Hand abgleichen: sync fragt auch eine abgeschaltete "
            "Quelle ab. Erst klären, warum sie inaktiv ist.[/yellow]"
        )
        return
    command = f"mandari-ingestor sync --source {shlex.quote(source.url)}"
    if body_filter:
        command += f" --filter {shlex.quote(body_filter)}"
    console.print(f"  {command}", soft_wrap=True)


async def print_unknown_source(storage: Any, url: str) -> None:
    """
    Abweisung einer Adresse, die keine registrierte Quelle ist: Der Ingestor legt keine Quellen an (Issue #555).

    Die Meldung nennt bewusst keinen Befehl mit der abgewiesenen Adresse. Oft ist sie nur eine andere Schreibweise einer
    vorhandenen Quelle oder die Adresse einer ihrer Kommunen; eine zweite Quelle dafür hätte nicht deren Einstellungen
    (Takt, Dateiabruf). Deshalb nennt sie, wenn erkennbar, die registrierte Adresse.
    """
    console.print(f"[red]Keine registrierte Quelle:[/red] {url}", soft_wrap=True)

    body = await storage.get_body_source(url)
    if body is not None:
        external_id, source = body
        console.print(f"Das ist eine Kommune der Quelle {source.url}.", soft_wrap=True)
        _print_sync_hint(source, external_id)
        return

    sources = await storage.get_all_sources(active_only=False)
    same = next((source for source in sources if _address_key(source.url) == _address_key(url)), None)
    if same is not None:
        console.print(f"Registriert ist die Adresse {same.url}.", soft_wrap=True)
        _print_sync_hint(same)
        return

    # Auf einem Server liegen oft viele Quellen: die mit dem längsten gemeinsamen Anfang zuerst
    on_server = sorted(
        (str(source.url) for source in sources if host_of(source.url) == host_of(url)),
        key=lambda other: (-len(commonprefix([other, url])), other),
    )
    if on_server:
        console.print("Auf diesem Server sind registriert:")
        for other in on_server[:SERVER_SOURCES_SHOWN]:
            console.print(f"  {other}", soft_wrap=True)
        if len(on_server) > SERVER_SOURCES_SHOWN:
            console.print(f"  und {len(on_server) - SERVER_SOURCES_SHOWN} weitere (list-sources)")
    console.print(
        "Neue Quellen legt der Ingestor nicht an. Neuanlage nach Prüfung im Container der Anwendung "
        "(manage.py add_oparl_source) oder im Admin, siehe docs/ABRUFREGELN.md."
    )


@app.command()
def sync(
    body_url: list[str] | None = typer.Option(  # noqa: B008 – Typer-Konvention für Optionen
        None,
        "--body",
        "-b",
        help="Adresse(n) registrierter Quellen; erkennt System, Kommunenliste oder einzelne Kommune.",
    ),
    source_url: str | None = typer.Option(
        None,
        "--source",
        "-s",
        help="Basis-URL einer Quelle (wie im Admin); Abgleich wie im Daemon, auch für Scraper-Quellen",
    ),
    full: bool = typer.Option(False, "--full", "-f", help="Perform full sync (ignore last sync timestamp)"),
    all_sources: bool = typer.Option(False, "--all", "-a", help="Sync all registered sources"),
    body_filter: str | None = typer.Option(
        None, "--filter", help="Filter by body name when using --source (partial match)"
    ),
    max_concurrent: int = typer.Option(10, "--concurrent", "-c", help="Maximum concurrent HTTP requests"),
) -> None:
    """
    Synchronize OParl data.

    Supports three input modes, all through the daemon's entry point (``sync_body_url``, Issue #554):
    1. --body URL: Adresse einer registrierten Quelle, auch mehrere
    2. --source URL: Basis-URL einer Quelle (System, Kommunenliste oder Scraper-Quelle), optional mit --filter
    3. --all: Sync all registered sources

    Eine Adresse, die keine registrierte Quelle ist, lehnen --body und --source ohne Abruf ab (Issue #555): Neue
    Quellen legt ``manage.py add_oparl_source`` an. Registrierte Adressen zeigt ``list-sources``.

    Eine Quelle mit Abruffenster (``sync_config["sync_window"]``, Issue #1186) gleicht der Befehl außerhalb des
    Fensters nicht ab, ohne Übersteuerung: Meldung mit dem nächsten Fenster, kein Sync-Protokoll, Rückgabewert 1.

    Examples:

        # Sync a source by its base URL (as registered)
        mandari-ingestor sync --source https://example.oparl.org/oparl/system

        # Nur eine Kommune der Quelle
        mandari-ingestor sync --source https://example.oparl.org/oparl/system --filter Musterstadt

        # Sync multiple sources
        mandari-ingestor sync --body URL1 --body URL2

        # Full sync
        mandari-ingestor sync --source URL --full

        # Sync all registered sources
        mandari-ingestor sync --all
    """
    print_banner()

    if not body_url and not source_url and not all_sources:
        console.print("[red]Error:[/red] Please specify --body URL, --source URL, or --all")
        console.print("\nExamples:")
        console.print("  mandari-ingestor sync --source https://example.oparl.org/oparl/system")
        console.print("  mandari-ingestor sync --body https://example.oparl.org/oparl/system")
        console.print("  mandari-ingestor sync --all")
        raise typer.Exit(1)

    mode = "[bold green]Full Sync[/bold green]" if full else "[bold cyan]Incremental Sync[/bold cyan]"
    console.print(f"Mode: {mode}")
    console.print(f"Concurrent requests: {max_concurrent}")
    console.print()

    async def run_sync() -> int:
        from datetime import datetime

        start_time = datetime.now(UTC)
        sync_type = "full" if full else "incremental"

        async with SyncOrchestrator(max_concurrent=max_concurrent) as orchestrator:
            if not all_sources:
                # Vor dem ersten Abruf: sync_body_url legte eine unbekannte Adresse sonst als Quelle an (Issue #555)
                # und riefe ohne deren Einstellungen ab (Takt, Dateiabruf). Auch die Adresse einer Kommune einer
                # registrierten Quelle zählt nicht als Quelle; dafür gibt es --source mit --filter.
                adressen = body_url or [source_url or ""]
                unbekannt = [url for url in adressen if await orchestrator.storage.get_source_by_url(url) is None]
                for url in unbekannt:
                    await print_unknown_source(orchestrator.storage, url)
                if unbekannt:
                    return 1

            results = []
            # Quellen außerhalb ihres Abruffensters (sync_window, Issue #1186): nichts abgerufen, kein Protokoll
            outside_window = False
            if all_sources:
                console.print("[blue]Syncing all registered sources...[/blue]")
                results = await orchestrator.sync_all(full=full)
                for result in results:
                    orchestrator.print_result(result)
            elif body_url:
                for url in body_url:
                    console.print(f"[blue]Syncing: {url}[/blue]")
                    result = await orchestrator.sync_body_url(
                        url=url,
                        full=full,
                        max_concurrent=max_concurrent,
                    )
                    if result.outside_window:
                        outside_window = True
                        for error in result.errors:
                            console.print(error, style="red", markup=False, soft_wrap=True)
                        continue
                    orchestrator.print_result(result)
                    results.append(result)
            else:
                assert source_url is not None
                # Derselbe Einstieg wie im Daemon (Issue #554)
                result = await orchestrator.sync_body_url(
                    url=source_url,
                    full=full,
                    max_concurrent=max_concurrent,
                    body_filter=body_filter,
                )
                if result.filter_without_match or result.outside_window:
                    # Kein Lauf und damit kein Sync-Protokoll; die Quelle blieb unverändert
                    for error in result.errors:
                        console.print(error, style="red", markup=False, soft_wrap=True)
                    return 1
                orchestrator.print_result(result)
                results.append(result)

            # SyncLog in Django's Tabelle schreiben
            if results:
                await orchestrator.write_results_to_synclog(
                    results,
                    start_time,
                    sync_type,
                    triggered_by="cli",
                )
        return 1 if outside_window else 0

    try:
        code = asyncio.run(run_sync())
    except KeyboardInterrupt:
        console.print("\n[yellow]Sync interrupted by user[/yellow]")
        raise typer.Exit(130) from None
    except Exception as e:
        console.print(f"\n[red]Sync failed: {e}[/red]")
        raise typer.Exit(1) from e
    if code:
        raise typer.Exit(code)


def _format_sync_time(value: Any) -> str:
    return value.strftime("%Y-%m-%d %H:%M") if value else "nie"


@app.command("list-sources")
def list_sources() -> None:
    """
    Registrierte OParl-Quellen auflisten (auch inaktive).

    Zeigt je Quelle Name, URL, Betriebsstatus (aktiv, inaktiv, Fehler, Schonung), letzten Sync,
    letzten Vollsync und die Zahl der Kommunen. Die Kommunen selbst listet ``list-bodies``.
    """
    from collections import Counter

    from src.sync.orchestrator import source_status_label

    print_banner()

    async def run_list() -> None:
        async with SyncOrchestrator() as orchestrator:
            sources = await orchestrator.storage.get_all_sources(active_only=False)

            if not sources:
                console.print("[yellow]Noch keine Quelle registriert.[/yellow]")
                console.print()
                console.print("[dim]Quelle anlegen (im Container der Anwendung):[/dim]")
                console.print("  python manage.py add_oparl_source https://example.oparl.org/oparl/system")
                return

            bodies_per_source = Counter(body.source_id for body in await orchestrator.storage.get_all_bodies())

            table = Table(title="Registrierte Quellen")
            table.add_column("Name", style="green")
            table.add_column("URL", style="dim", overflow="fold")
            table.add_column("Status")
            table.add_column("Letzter Sync")
            table.add_column("Letzter Vollsync")
            table.add_column("Kommunen", justify="right")

            for source in sources:
                table.add_row(
                    source.name,
                    source.url,
                    source_status_label(source),
                    _format_sync_time(source.last_sync),
                    _format_sync_time(source.last_full_sync),
                    str(bodies_per_source.get(source.id, 0)),
                )

            console.print(table)

    asyncio.run(run_list())


@app.command("list-bodies")
def list_bodies() -> None:
    """
    Kommunen (OParl-Bodies) aller Quellen mit letztem Sync auflisten.

    Früher zeigte ``list-sources`` diese Liste; die Quellen selbst listet jetzt ``list-sources``.
    """
    print_banner()

    async def run_list() -> None:
        async with SyncOrchestrator() as orchestrator:
            bodies = await orchestrator.storage.get_all_bodies()

            if not bodies:
                console.print("[yellow]Noch keine Kommune synchronisiert.[/yellow]")
                console.print()
                console.print("[dim]Registrierte Quellen anzeigen:[/dim]")
                console.print("  mandari-ingestor list-sources")
                return

            table = Table(title="Kommunen")
            table.add_column("Name", style="green")
            table.add_column("Externe ID", style="dim")
            table.add_column("Letzter Sync")
            table.add_column("Klassifikation")

            for body in bodies:
                table.add_row(
                    body.name,
                    body.external_id[:50] + "..." if len(body.external_id) > 50 else body.external_id,
                    _format_sync_time(body.last_sync),
                    body.classification or "-",
                )

            console.print(table)

    asyncio.run(run_list())


@app.command()
def status() -> None:
    """
    Show sync status and database statistics.

    Displays counts for all entity types and database connection status.
    """
    print_banner()

    async def run_status() -> None:
        try:
            async with SyncOrchestrator() as orchestrator:
                status_data = await orchestrator.get_status()
                stats = status_data["database_stats"]

                console.print("[bold]Database Statistics:[/bold]")
                console.print()

                table = Table(show_header=True, header_style="bold")
                table.add_column("Entity Type", style="cyan")
                table.add_column("Count", justify="right", style="green")

                for entity_type, count in stats.items():
                    table.add_row(entity_type.replace("_", " ").title(), f"{count:,}")

                console.print(table)
                console.print()

                # Calculate totals
                total = sum(stats.values())
                console.print(f"[bold]Total entities:[/bold] {total:,}")

        except Exception as e:
            console.print(f"[red]Could not connect to database: {e}[/red]")

    # Verbindungs-URLs tragen im Betrieb Benutzer und Passwort; angezeigt wird nur Schema, Host und Pfad.
    console.print("[bold]Configuration:[/bold]")
    console.print(f"  Database: {mask_credentials(settings.database_url)}")
    console.print(f"  Redis: {mask_credentials(settings.redis_url)}")
    console.print(f"  Elasticsearch: {mask_credentials(settings.elasticsearch_url)}")
    console.print()

    asyncio.run(run_status())


@app.command()
def daemon(
    interval: int = typer.Option(
        10, "--interval", "-i", help="Grundtakt in Minuten werktags 07–19 Uhr (je Quelle über sync_schedule)"
    ),
    full_sync_hour: int = typer.Option(
        3,
        "--full-sync-hour",
        help="Beginn des Standardfensters für Vollabgleiche (Ortszeit, 5 Stunden lang); außerhalb 0–23 aus",
    ),
    max_concurrent: int = typer.Option(10, "--concurrent", "-c", help="Maximum concurrent HTTP requests je Lauf"),
    metrics_port: int = typer.Option(9090, "--metrics-port", help="Port for Prometheus metrics server"),
    pool: int | None = typer.Option(
        None, "--pool", help="Quellen gleichzeitig (Standard INGESTOR_SYNC_POOL_SIZE, sonst 4)"
    ),
) -> None:
    """
    Start the sync scheduler daemon (Takt je Quelle, Issue #1026).

    Jede Quelle hat ihren eigenen Takt: werktags 07–19 Uhr im Grundtakt (--interval), sonst stündlich, am
    Wochenende alle 2 Stunden, an Sitzungstagen und am Vortag alle 5 Minuten; nach Läufen ohne Änderung länger.
    Bis zu --pool Quellen laufen gleichzeitig, je Quelle höchstens ein Lauf. Vollabgleiche je Quelle in ihrem
    Zeitfenster, sonst im Standardfenster ab --full-sync-hour. Exposes Prometheus metrics on /metrics.

    Use Ctrl+C to stop the daemon gracefully.

    Examples:

        # Start with default settings
        mandari-ingestor daemon

        # Grundtakt 15 Minuten, Vollabgleiche ab 01:00 Uhr
        mandari-ingestor daemon --interval 15 --full-sync-hour 1

        # Höchstens zwei Quellen gleichzeitig
        mandari-ingestor daemon --pool 2
    """
    print_banner()

    pool_size = pool if pool is not None else settings.sync_pool_size
    console.print("[bold]Starting Sync Daemon[/bold]")
    console.print(f"  Grundtakt werktags 07–19 Uhr: {interval} min (je Quelle sync_schedule)")
    if 0 <= full_sync_hour <= 23:
        console.print(f"  Vollabgleich: Standardfenster ab {full_sync_hour:02d}:00 (5 h), je Quelle full_sync_window")
    else:
        console.print("  Vollabgleich: geplanter Vollabgleich aus")
    console.print(f"  Quellen gleichzeitig: {pool_size}")
    console.print(f"  Concurrent requests: {max_concurrent}")
    console.print(f"  Metrics server: http://0.0.0.0:{metrics_port}/metrics")
    console.print()

    from src.scheduler import run_scheduler

    try:
        asyncio.run(
            run_scheduler(
                sync_interval=interval,
                full_sync_hour=full_sync_hour,
                max_concurrent=max_concurrent,
                metrics_port=metrics_port,
                pool_size=pool_size,
            )
        )
    except KeyboardInterrupt:
        console.print("\n[yellow]Daemon stopped by user[/yellow]")
        raise typer.Exit(130) from None


@app.command("extract-daemon")
def extract_daemon(
    interval: int = typer.Option(10, "--interval", "-i", help="Minutes to sleep when no files are pending"),
) -> None:
    """
    Start the standalone text-extraction worker (separate from the sync daemon).

    Continuously processes files with text_extraction_status='pending'.
    Runs as its own container so OCR memory spikes never impact the
    OParl data sync. Disable inline extraction in the sync daemon via
    TEXT_EXTRACTION_ENABLED=false when this worker is deployed.

    Examples:

        # Start worker (checks every 10 minutes when idle)
        mandari-ingestor extract-daemon

        # Shorter idle interval
        mandari-ingestor extract-daemon --interval 5
    """
    print_banner()

    console.print("[bold]Starting Text-Extraction Worker[/bold]")
    console.print(f"  Idle interval: {interval} minutes")
    console.print(f"  Concurrency: {settings.text_extraction_concurrency}")
    console.print(f"  Max file size: {settings.text_extraction_max_size_mb} MB")
    console.print(f"  Batch size: {settings.text_extraction_batch_size}")
    console.print(
        f"  OCR limits: {settings.ocr_max_megapixels:g} MP/page, {settings.ocr_memory_limit_mb} MB/subprocess, "
        f"stale after {settings.text_extraction_stale_minutes} min, give up after "
        f"{settings.text_extraction_max_attempts} aborts"
    )
    if (settings.text_extraction_runner or "").strip().lower() == "worker":
        # Issue #530: Die Aufträge file.extract_text der Anwendung erkennen den Text; dieser Worker ruht
        console.print(
            "[yellow]  TEXT_EXTRACTION_RUNNER=worker: text recognition runs in the app worker, idle here[/yellow]"
        )
    console.print()

    async def run_worker() -> None:
        from src.extraction.extractor import TextExtractor

        async with SyncOrchestrator() as orchestrator:
            extractor = TextExtractor(orchestrator.storage)
            while True:
                total = 0
                bodies = await orchestrator.storage.get_all_bodies()
                for body in bodies:
                    try:
                        total += await extractor.extract_pending_files(body.id)
                    except Exception as e:
                        console.print(f"[red]Extraction error for body {body.id}: {e}[/red]")
                if total:
                    console.print(f"[green]{total} files extracted — continuing with next batch[/green]")
                else:
                    await asyncio.sleep(interval * 60)

    try:
        asyncio.run(run_worker())
    except KeyboardInterrupt:
        console.print("\n[yellow]Extraction worker stopped by user[/yellow]")
        raise typer.Exit(130) from None


@app.command()
def test_connection(
    url: str = typer.Argument(..., help="OParl API URL to test"),
) -> None:
    """
    Test connection to an OParl API.

    Fetches the system endpoint and displays information.
    Does not modify the database.
    """
    print_banner()
    console.print(f"[blue]Testing connection to:[/blue] {url}")
    console.print()

    async def run_test() -> None:
        from src.client.oparl_client import OParlClient

        async with OParlClient(max_concurrent=1) as client:
            system_data = await client.fetch_system(url)

            if not system_data:
                console.print("[red]Failed to fetch system data[/red]")
                raise typer.Exit(1)

            console.print("[green]Connection successful![/green]")
            console.print()

            console.print("[bold]System Information:[/bold]")
            console.print(f"  Name: {system_data.get('name', 'Unknown')}")
            console.print(f"  OParl Version: {system_data.get('oparlVersion', 'Unknown')}")
            console.print(f"  Contact Email: {system_data.get('contactEmail', 'N/A')}")
            console.print(f"  Contact Name: {system_data.get('contactName', 'N/A')}")
            console.print(f"  Website: {system_data.get('website', 'N/A')}")
            console.print()

            body_url = system_data.get("body")
            if body_url:
                console.print(f"[dim]Body list URL: {body_url}[/dim]")

                # Fetch bodies
                bodies = await client.fetch_list_all(body_url)
                console.print(f"[bold]Found {len(bodies)} bodies:[/bold]")
                for body in bodies[:5]:
                    console.print(f"  - {body.get('name', 'Unknown')}")
                if len(bodies) > 5:
                    console.print(f"  ... and {len(bodies) - 5} more")

    try:
        asyncio.run(run_test())
    except Exception as e:
        console.print(f"[red]Connection failed: {e}[/red]")
        raise typer.Exit(1) from e


@app.command("probe-ris")
def probe_ris(
    url: list[str] | None = typer.Argument(None, help="Startseite(n) des Ratsinformationssystems"),  # noqa: B008
    batch: str | None = typer.Option(None, "--batch", "-b", help="Datei mit einer URL je Zeile (Kommentare mit #)"),
    fmt: str = typer.Option("json", "--format", help="json oder csv"),
    out: str | None = typer.Option(None, "--out", "-o", help="Zieldatei (Standard: Ausgabe auf der Konsole)"),
    store: bool = typer.Option(
        False, "--store", help="Ergebnis in sync_config['probe'] einer registrierten Quelle ablegen"
    ),
) -> None:
    """
    Zensus: Hersteller, robots-Status, Bot-Gate und OParl-Endpunkt je Kommune (Issue #114).

    Höchstens fünf Anfragen je Kommune im Takt je Host wie der Abgleich (Drossel über Redis, Standard eine
    Anfrage je Sekunde, bei einer registrierten Quelle auf dem Host mit größerem Abstand dieser), robots.txt gilt
    auch für Ziele von Weiterleitungen, keine Umgehung von Gates.
    Der Batch-Lauf liefert zusätzlich zwei Listen: „ohne OParl, robots-frei“ und
    „OParl vorhanden, nicht registriert“ (Abgleich mit den registrierten Quellen).
    """
    import csv
    import io

    import httpx
    from mandari_oparl.pacing import host_intervals

    from src.probe import ris_probe

    ziele = list(url or [])
    if batch:
        for zeile in Path(batch).read_text(encoding="utf-8").splitlines():
            zeile = zeile.strip()
            if zeile and not zeile.startswith("#"):
                ziele.append(zeile.split(",")[0].strip())
    if not ziele:
        console.print("[red]Keine URL angegeben (Argument oder --batch).[/red]")
        raise typer.Exit(1)

    async def quellen_lesen() -> list[tuple[Any, str, Any, bool]]:
        """Registrierte Quellen (auch inaktive) als (id, url, sync_config, aktiv); ohne Datenbank leer."""
        try:
            async with SyncOrchestrator() as orchestrator:
                quellen = await orchestrator.storage.get_all_sources(active_only=False)
                return [(q.id, str(q.url), q.sync_config, bool(q.is_active)) for q in quellen]
        except Exception as e:  # ohne Datenbank bleibt der Zensus nutzbar, im Standardtakt
            console.print(
                f"[yellow]Registrierte Quellen nicht lesbar ({type(e).__name__}), es gilt der Standardtakt[/yellow]"
            )
            return []

    async def run_probe() -> tuple[list[ris_probe.ProbeResult], set[str]]:
        quellen = await quellen_lesen()
        # Hat eine registrierte Quelle auf dem Host einen größeren Abstand, gilt er auch hier (Issue #1027)
        takte = host_intervals((quell_url, sync_config) for _, quell_url, sync_config, _ in quellen)
        results: list[ris_probe.ProbeResult] = []
        async with httpx.AsyncClient(headers={"User-Agent": settings.user_agent}) as client:
            for ziel in ziele:
                results.append(
                    await ris_probe.probe_url(ziel, client, user_agent=settings.user_agent, host_intervals=takte)
                )
                await asyncio.sleep(2)  # Politeness: eine Kommune nach der anderen, nicht gleichzeitig
        aktive = [(quell_id, quell_url.rstrip("/")) for quell_id, quell_url, _, aktiv in quellen if aktiv]
        registriert = {quell_url for _, quell_url in aktive}
        if store and aktive:
            try:
                async with SyncOrchestrator() as orchestrator:
                    for quell_id, quell_url in aktive:
                        treffer = next(
                            (r for r in results if r.oparl_endpoint and r.oparl_endpoint.rstrip("/") == quell_url),
                            None,
                        )
                        if treffer is not None:
                            # Nur den eigenen Schlüssel setzen: Der Zensus läuft lange, ein ganzes sync_config
                            # aus dem Stand vom Start überschriebe, was der Ingestor inzwischen gepflegt hat
                            await orchestrator.storage.set_source_sync_config_value(
                                quell_id, "probe", treffer.to_dict()
                            )
            except Exception as e:  # ohne Datenbank bleibt der Zensus trotzdem nutzbar
                console.print(f"[yellow]Ergebnis nicht gespeichert: {type(e).__name__}[/yellow]")
        return results, registriert

    try:
        results, registriert = asyncio.run(run_probe())
    except KeyboardInterrupt:
        raise typer.Exit(130) from None

    if fmt == "csv":
        puffer = io.StringIO()
        zeilen = ris_probe.to_csv_rows(results)
        writer = csv.DictWriter(puffer, fieldnames=list(zeilen[0].keys()))
        writer.writeheader()
        writer.writerows(zeilen)
        text = puffer.getvalue()
    else:
        daten: dict[str, Any] = {"ergebnisse": [r.to_dict() for r in results]}
        if len(results) > 1 or batch:
            daten["listen"] = ris_probe.classify_batch(results, registriert)
        text = json.dumps(daten, ensure_ascii=False, indent=2)

    if out:
        Path(out).write_text(text, encoding="utf-8")
        console.print(f"[green]{len(results)} Kommune(n) geprüft → {out}[/green]")
    else:
        console.print(text)


@app.command("datenabgleich")
def datenabgleich_befehl(
    source_url: str | None = typer.Option(None, "--source", "-s", help="Nur diese Quelle (URL wie in list-sources)"),
    kommune: str = typer.Option("", "--kommune", "-k", help="Nur Kommunen, deren Name oder Kennung den Text enthält"),
    nur_anzeigen: bool = typer.Option(False, "--nur-anzeigen", help="Ergebnis nicht an der Quelle ablegen"),
) -> None:
    """
    Datenabgleich mit den Schnittstellen der Kommunen (Issue #1525): totalElements der Hauptlisten gegen den Bestand.

    Je Kommune die erste Seite von Vorlagen, Sitzungen, Beratungen, TOPs und Dateien, ein Versuch je Liste, mit Takt,
    robots.txt, User-Agent und Abruffenster der Quelle; Quellen außerhalb ihres Fensters oder in Schonung werden
    übersprungen. Ohne ``--source`` alle aktiven Quellen nacheinander. Das Ergebnis (``sync_config["datenabgleich_
    quelle"]``) bewertet die Anwendung im Betriebsmonitor; ``manage.py datenabgleich`` zeigt beides zusammen.
    """
    from rich.markup import escape

    from src.sync import datenabgleich

    async def run_abgleich() -> int:
        async with SyncOrchestrator() as orchestrator:
            if source_url:
                source = await orchestrator.storage.get_source_by_url(source_url)
                if source is None:
                    await print_unknown_source(orchestrator.storage, source_url)
                    return 1
                sources = [source]
            else:
                sources = await orchestrator.storage.get_all_sources()
            table = Table(title="Datenabgleich mit der Quelle (totalElements / Bestand)")
            table.add_column("Quelle / Kommune", style="green", overflow="fold")
            for typ in datenabgleich.LISTEN:
                table.add_column(typ, justify="right")
            abrufe = 0
            for source in sources:
                ergebnis = await datenabgleich.gleiche_ab(
                    orchestrator.storage, source, kommune=kommune, speichern=not nur_anzeigen
                )
                abrufe += ergebnis.abrufe
                if ergebnis.hinweis:
                    hinweis = escape(f"{ergebnis.quelle}: {ergebnis.hinweis}")
                    table.add_row(hinweis, *["" for _ in datenabgleich.LISTEN])
                for eintrag in ergebnis.kommunen.values():
                    zellen = (_zelle(eintrag["listen"].get(typ)) for typ in datenabgleich.LISTEN)
                    table.add_row(escape(str(eintrag["name"])), *zellen)
            console.print(table)
            ablage = "nicht abgelegt" if nur_anzeigen else "abgelegt, Bewertung: manage.py datenabgleich"
            console.print(f"[dim]{abrufe} Abrufe; {ablage}[/dim]")
        return 0

    code = asyncio.run(run_abgleich())
    if code:
        raise typer.Exit(code)


def _zelle(werte: dict[str, Any] | None) -> str:
    """Zelle der Tabelle ``datenabgleich``: ``Quelle / Bestand``, Fehlbestand rot, Fehler gekürzt."""
    from rich.markup import escape

    if not werte:
        return "-"
    if werte.get("fehler"):
        return f"[yellow]{escape(str(werte['fehler'])[:30])}[/yellow]"
    quelle, bestand = werte.get("quelle"), werte.get("bestand")
    if not isinstance(quelle, int):
        return f"? / {bestand}"
    farbe = "red" if isinstance(bestand, int) and bestand < quelle else "white"
    return f"[{farbe}]{quelle} / {bestand}[/{farbe}]"


@app.command("top-kennungen-zurueck")
def top_kennungen_zurueck(
    source_url: str = typer.Option(..., "--source", "-s", help="URL der SessionNet-Quelle (wie in list-sources)"),
    ausfuehren: bool = typer.Option(False, "--ausfuehren", help="Umschreiben; ohne den Schalter nur zählen"),
    neue_punkte: bool = typer.Option(
        False,
        "--neue-punkte",
        help="Auch seit der Umstellung angelegte Punkte umschreiben (nur für einen dauerhaften Rückfall)",
    ),
) -> None:
    """
    Rückweg vor einem Rückfall auf einen Ingestor von vor Issue #863 (Kennungen der Tagesordnungspunkte).

    Schreibt die Kennungen der Punkte einer SessionNet-Quelle auf die bisherige Form (Nummer) zurück, ``id`` bleibt.
    Ohne diesen Schritt bricht ein älterer Ingestor den Abruf der Quelle ab (Primärschlüssel vergeben). Vorher den
    Daemon für die Quelle anhalten (``is_active = false``), danach das ältere Image starten. Endet mit Fehler, wenn
    umgeschriebene Punkte ohne Rückweg bleiben: dann nicht zurückfallen. Punkte, die seit der Umstellung angelegt
    wurden, legt der ältere Abruf ein zweites Mal an; ``--neue-punkte`` verhindert das, macht aber ein späteres
    erneutes Umstellen unsicher (docs/SCRAPER_SOURCES.md).
    """
    from src.scrapers.top_kennungen import revert_agenda_item_ids

    async def run_revert() -> int:
        async with SyncOrchestrator() as orchestrator:
            source = await orchestrator.storage.get_source_by_url(source_url)
            if source is None:
                console.print(f"[red]Quelle nicht gefunden: {source_url}[/red]")
                return 1
            if str((source.sync_config or {}).get("source_type") or "") != "scraper:sessionnet":
                console.print("[red]Keine SessionNet-Quelle (source_type scraper:sessionnet): nichts zu tun.[/red]")
                return 1
            report = await revert_agenda_item_ids(orchestrator.storage, source, apply=ausfuehren, new_items=neue_punkte)
        verb = "zurückgeschrieben" if ausfuehren else "zurückzuschreiben (Probelauf, --ausfuehren schreibt)"
        console.print(
            f"Sitzungen: {report.meetings}, Punkte mit abgelöster Kennung: {report.restore}, "
            f"seit der Umstellung angelegt: {report.translate} – {verb}"
            + (f", geschrieben: {report.written}" if ausfuehren else "")
        )
        if report.new_items_left:
            console.print(
                f"[yellow]{report.new_items_left} seit der Umstellung angelegte Punkte bleiben in der neuen Form; "
                "der ältere Abruf legt sie ein zweites Mal an (--neue-punkte schreibt sie um).[/yellow]"
            )
        if report.unresolved:
            console.print(
                f"[red]{len(report.unresolved)} umgeschriebene Punkte ohne Rückweg, nicht zurückfallen:[/red] "
                + ", ".join(report.unresolved[:10])
            )
            return 1
        return 0

    code = asyncio.run(run_revert())
    if code:
        raise typer.Exit(code)


@app.command("beratungen-verknuepfen")
def beratungen_verknuepfen(
    source_url: str | None = typer.Option(
        None, "--source", "-s", help="Nur diese Quelle (URL wie in list-sources); ohne Angabe alle Quellen"
    ),
    ausfuehren: bool = typer.Option(False, "--ausfuehren", help="Schreiben; ohne den Schalter nur zählen"),
) -> None:
    """
    Rückverweise Tagesordnungspunkt → Beratung im Bestand nachziehen (Issue #1523).

    Beratungen ohne Tagesordnungspunkt, die ein Punkt derselben Quelle nennt (``AgendaItem.consultation``), bekommen
    diesen Punkt (und seine Sitzung, wenn sie keine nennen), mit Ereignis wie im Abgleich. Seit #1523 macht das der
    Abgleich selbst; der Befehl holt den Bestand nach. Idempotent: Ein zweiter Lauf findet nichts mehr. Ohne
    ``--ausfuehren`` nur Zählung je Quelle (Probelauf).
    """

    async def run_link() -> int:
        async with SyncOrchestrator() as orchestrator:
            source_id = None
            if source_url is not None:
                # Eine leere Angabe ist ein Fehler, nicht „alle Quellen“
                source = await orchestrator.storage.get_source_by_url(source_url) if source_url.strip() else None
                if source is None:
                    console.print(f"[red]Quelle nicht gefunden: {source_url}[/red]")
                    return 1
                source_id = source.id
            counts = await orchestrator.storage.link_pending_consultations(source_id, apply=ausfuehren)
        table = Table(title="Beratungen mit nachgetragenem Tagesordnungspunkt")
        table.add_column("Quelle")
        table.add_column("Beratungen", justify="right")
        for name, count in sorted(counts.items(), key=lambda entry: (-entry[1], entry[0])):
            table.add_row(name, str(count))
        console.print(table)
        verb = "geschrieben" if ausfuehren else "zu schreiben (Probelauf, --ausfuehren schreibt)"
        console.print(f"Zusammen: {sum(counts.values())} Beratungen in {len(counts)} Quellen {verb}")
        return 0

    code = asyncio.run(run_link())
    if code:
        raise typer.Exit(code)


@app.command("beratungsschritte")
def beratungsschritte_nachtragen(
    source_url: str = typer.Option(..., "--source", "-s", help="URL der Quelle (wie in list-sources)"),
    ausfuehren: bool = typer.Option(False, "--ausfuehren", help="Schreiben; ohne den Schalter nur zählen"),
) -> None:
    """
    Vertagte Beratungen im ganzen Bestand einer Quelle nachtragen (docs/ABRUFREGELN.md, „Vertagte Beratungen“).

    Dasselbe wie im Vollabgleich, aber ohne Abrufe. Idempotent: Ein zweiter Lauf findet nichts mehr. Ohne
    ``--ausfuehren`` nur Zählung je Kommune (Probelauf).
    """

    async def run_steps() -> int:
        async with SyncOrchestrator() as orchestrator:
            source = await orchestrator.storage.get_source_by_url(source_url)
            if source is None:
                console.print(f"[red]Quelle nicht gefunden: {source_url}[/red]")
                return 1
            # Kennungen wie im Abgleich, auch bei umgezogenen Quellen (``id_base``)
            orchestrator._register_id_base(source.url, source)
            table = Table(title="Vertagte Beratungen")
            table.add_column("Kommune")
            table.add_column("ergänzt", justify="right")
            table.add_column("überholt", justify="right")
            for body in await orchestrator.storage.get_all_bodies():
                if body.source_id != source.id:
                    continue
                ergaenzt, ueberholt = await orchestrator.storage.sync_consultation_steps(
                    body.id, orchestrator.processor.process_consultation, apply=ausfuehren
                )
                table.add_row(body.name, str(ergaenzt), str(ueberholt))
        console.print(table)
        if not ausfuehren:
            console.print("Probelauf, --ausfuehren schreibt")
        return 0

    code = asyncio.run(run_steps())
    if code:
        raise typer.Exit(code)


@app.command("sitzungsverweise")
def sitzungsverweise_nachziehen(
    ausfuehren: bool = typer.Option(False, "--ausfuehren", help="Schreiben; ohne den Schalter nur zählen"),
    source_url: str | None = typer.Option(None, "--source", "-s", help="URL einer Quelle; ohne Angabe alle"),
) -> None:
    """
    Beratungen auf die heutige Kennung ihrer Sitzung umstellen (docs/ABRUFREGELN.md, „Sitzung unter neuer Kennung“).

    more! rubin führt eine Sitzung nach dem Termin unter neuer Kennung, ihre Beratungen nennen weiter die alte. Neue
    Fassungen stellt jeder Abgleich um; dieser Lauf holt den Bestand nach, ohne Abrufe. Er verbindet auch Beratungen,
    die vor ihrer Vorlage in den Bestand kamen, mit ihr. Idempotent: Ein zweiter Lauf findet nichts mehr. Ohne
    ``--ausfuehren`` nur Zählung (Probelauf).
    """

    async def run_relink() -> int:
        async with SyncOrchestrator() as orchestrator:
            source = None
            if source_url is not None:
                # Eine leere Angabe ist ein Fehler, nicht „alle Quellen“
                source = await orchestrator.storage.get_source_by_url(source_url) if source_url.strip() else None
                if source is None:
                    console.print(f"[red]Quelle nicht gefunden: {source_url}[/red]")
                    return 1
            quellen = [source] if source is not None else await orchestrator.storage.get_all_sources()
            for quelle in quellen:
                # Kennungen wie im Abgleich, auch bei umgezogenen Quellen (``id_base``)
                orchestrator._register_id_base(quelle.url, quelle)
            table = Table(title="Beratungen mit alter Kennung der Sitzung")
            table.add_column("Kommune")
            table.add_column("Beratungen", justify="right")
            for body in await orchestrator.storage.get_all_bodies():
                if body.source_id not in {quelle.id for quelle in quellen}:
                    continue
                zahl = await orchestrator.storage.relink_renamed_meetings(
                    body.id, orchestrator.processor.process_consultation, apply=ausfuehren
                )
                if zahl:
                    table.add_row(body.name, str(zahl))
            vorlagen = 0
            for quelle in quellen:
                vorlagen += await orchestrator.storage.link_consultations_to_papers(quelle.id, apply=ausfuehren)
        console.print(table)
        console.print(f"Beratungen ohne Verbindung zu ihrer vorhandenen Vorlage: {vorlagen}")
        if not ausfuehren:
            console.print("Probelauf, --ausfuehren schreibt")
        return 0

    code = asyncio.run(run_relink())
    if code:
        raise typer.Exit(code)


if __name__ == "__main__":
    app()
