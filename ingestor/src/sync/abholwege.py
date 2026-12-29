# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abholwege: woher der Ingestor die Objekte einer Quelle bekommt.

Ohne Angabe liest er die Schnittstelle der Kommune selbst (OParl oder Scraper, je nach ``source_type``). Betreibt eine
Installation einen eigenen Dienst, der die Daten schon abholt, holt der Ingestor sie dort: ``sync_config["fetch_via"]``
nennt den Weg, ein Modul der Installation bringt ihn mit. Speichern, Ereignisse, Löschmarken, Suchindex und
Texterkennung bleiben in beiden Fällen dieselben; der Weg ersetzt nur das Abrufen. Den Eintrag zu entfernen führt
zurück zum eigenen Abruf, ``source_type`` beschreibt weiter die Kommune.

Ein Modul meldet seinen Weg beim Laden an und steht in ``INGESTOR_MODULES`` (Kommaliste importierbarer Module)::

    from src.sync.abholwege import register

    register("mein-dienst", lambda orchestrator, source: MeinWeg(orchestrator, source))

Regeln:

- Kein stiller Rückfall: Ist der genannte Weg nicht angemeldet, schlägt der Lauf fehl und zählt an der Quelle. Der
  Ingestor ruft die Kommune dann nicht selbst ab, sonst fragten zwei Dienste dieselbe Quelle.
- Das Abruffenster der Quelle (``sync_window``) hält der abholende Dienst ein. Für den Lauf des Ingestors gilt es
  nicht, wohl aber weiter für Dateien, die er selbst lädt (``SourceFetchOptions.run_window``).
- Der tägliche Datenabgleich mit den Listen der Kommune (``src/sync/datenabgleich.py``) entfällt, er wäre ein zweiter
  Abruf neben dem Dienst.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Callable
from functools import lru_cache
from typing import TYPE_CHECKING, Protocol

from src.config import settings

if TYPE_CHECKING:
    from src.storage.models import OParlSource
    from src.sync.orchestrator import SyncOrchestrator, SyncResult

logger = logging.getLogger(__name__)


class Abholweg(Protocol):
    """
    Ein Lauf für eine Quelle: Objekte holen, über den Speicher des Orchestrators ablegen, Ergebnis melden.

    Den Fehlversuch an der Quelle bucht der Orchestrator, bei einer Ausnahme und bei ``success=False``, nie der Weg.
    """

    async def run(self, full: bool = False) -> SyncResult: ...


Fabrik = Callable[["SyncOrchestrator", "OParlSource"], Abholweg]

_wege: dict[str, Fabrik] = {}


class AbholwegFehltError(LookupError):
    """``sync_config["fetch_via"]`` nennt einen Weg, den kein geladenes Modul angemeldet hat."""


def register(name: str, fabrik: Fabrik) -> None:
    """Weg anmelden. Derselbe Name aus zwei Modulen ist ein Fehler der Installation, der zweite gewänne sonst still."""
    vorhanden = _wege.get(name)
    if vorhanden is not None and vorhanden is not fabrik:
        raise ValueError(f"Abholweg „{name}“ ist schon angemeldet")
    _wege[name] = fabrik


@lru_cache(maxsize=1)
def _module_laden() -> tuple[str, ...]:
    """
    ``INGESTOR_MODULES`` einmal je Prozess laden; liefert die Module, die sich nicht laden ließen.

    Ein kaputtes Modul hält den Ingestor nicht an: Die übrigen Quellen laufen weiter, die Quellen seines Weges
    schlagen fehl und nennen den Grund.
    """
    fehler = []
    for name in (teil.strip() for teil in settings.ingestor_modules.split(",")):
        if not name:
            continue
        vorher = dict(_wege)
        try:
            importlib.import_module(name)
        except Exception as e:  # noqa: BLE001 - fremder Code; ein Fehler darin betrifft nur seine Quellen
            logger.exception("Modul %s (INGESTOR_MODULES) nicht geladen", name)
            # Was ein halb geladenes Modul schon angemeldet hat, zählt nicht
            _wege.clear()
            _wege.update(vorher)
            fehler.append(f"{name}: {type(e).__name__}")
    return tuple(fehler)


def abholweg(name: str, orchestrator: SyncOrchestrator, source: OParlSource) -> Abholweg:
    """Den Weg ``name`` für eine Quelle öffnen.

    Raises:
        AbholwegFehltError: Kein geladenes Modul hat ihn angemeldet.
    """
    fehler = _module_laden()
    fabrik = _wege.get(name)
    if fabrik is None:
        grund = f"nicht ladbar: {', '.join(fehler)}" if fehler else "kein Modul in INGESTOR_MODULES meldet ihn an"
        raise AbholwegFehltError(f"Abholweg „{name}“ fehlt ({grund})")
    return fabrik(orchestrator, source)
