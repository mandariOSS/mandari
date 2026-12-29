# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Was nach dem Speichern kommt, wenn die Objekte einer Quelle nicht aus ihrer OParl-Schnittstelle stammen (Scraper,
eigener Abholweg): Texte neuer Dateien erkennen und den Suchindex nachziehen.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from src.config import elasticsearch_writes_enabled, settings
from src.redaction import MaskingConsole

if TYPE_CHECKING:
    from src.sync.orchestrator import SyncOrchestrator

console = MaskingConsole()


async def nachlauf(
    orchestrator: SyncOrchestrator,
    body_ids: Collection[UUID],
    *,
    start_time: datetime,
    full: bool,
    changed: bool,
    es_deletions: dict[str, list[str]],
) -> list[str]:
    """
    Texterkennung und Suchindex für die Kommunen eines Laufs; liefert die Fehler, die nichts am Gespeicherten ändern.

    ``changed``: Der Lauf hat etwas gespeichert. ``es_deletions``: Dokumente gelöschter Objekte je Index; sie gehen nur
    einmal hinaus, mit der ersten Kommune.
    """
    from src.sync.orchestrator import index_since

    errors: list[str] = []
    if settings.text_extraction_enabled and body_ids:
        try:
            from src.extraction.extractor import TextExtractor

            extractor = TextExtractor(orchestrator.storage)
            for body_id in body_ids:
                extracted = await extractor.extract_pending_files(body_id)
                if extracted:
                    console.print(f"[green]  {extracted} Dateien extrahiert[/green]")
        except Exception as e:  # noqa: BLE001 - die Objekte sind gespeichert, der nächste Lauf holt Texte nach
            errors.append(f"Text extraction: {e}")

    if elasticsearch_writes_enabled(settings) and (changed or es_deletions or full):
        pending_deletions = es_deletions
        for body_id in body_ids:
            index_stats: dict[str, Any] = {"errors": []}
            await orchestrator._index_body_elasticsearch(
                body_id, index_stats, pending_deletions, full, since=index_since(full, start_time)
            )
            errors.extend(index_stats["errors"])
            pending_deletions = {}
    return errors
