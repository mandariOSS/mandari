# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Offene Editoren eines Dokuments neu laden lassen (Live-Bearbeitung).

Nutzt das Ereignis ``doc.reload`` der Gruppe des Dokuments (``DocumentCollaborationConsumer.doc_reload``), etwa nach
dem Wiederherstellen einer Fassung, nach einem neuen Inhalt oder nach einem Statuswechsel über die Sperrgrenze:
Die Editoren laden neu und erhalten dabei ihre (ggf. herabgestufte) Zugriffsstufe. Die Befehle von Work rufen es
nach dem Festschreiben auf (``nach_dem_festschreiben``), damit kein Editor einen Stand lädt, der noch zurückrollen
kann. Fehler beim Senden brechen nichts ab.
"""

from __future__ import annotations

import logging
from typing import Any

from django.db import transaction

logger = logging.getLogger("apps.work.motions")


def editoren_neu_laden(motion: Any, version: int | None = None, ausser_fenster: str = "") -> None:
    """
    Alle verbundenen Editoren des Dokuments zum Neuladen auffordern.

    ``ausser_fenster``: Kennung des Editorfensters, das die Aktion ausgelöst hat (#1018). Es lädt selbst neu und
    bekommt keine Aufforderung; sein letztes Sichern beim Verlassen verwirft der Server dann nicht. Nur für Aktionen,
    die den Inhalt nicht ändern (Statuswechsel) – nach einem neuen Inhalt muss jedes Fenster als veraltet gelten.
    """
    try:
        from asgiref.sync import async_to_sync
        from channels.layers import get_channel_layer

        channel_layer = get_channel_layer()
        if channel_layer is not None:
            event: dict[str, Any] = {"type": "doc.reload", "version": version}
            if ausser_fenster:
                event["ausser_fenster"] = ausser_fenster
            async_to_sync(channel_layer.group_send)(f"doc_{motion.id}", event)
    except Exception as e:
        logger.warning(f"[DocumentEditor] Reload-Broadcast fehlgeschlagen: {e}")


def nach_dem_festschreiben(motion: Any, version: int | None = None, ausser_fenster: str = "") -> None:
    """Editoren neu laden, sobald die laufende Transaktion festgeschrieben ist (sofort ohne Transaktion)."""
    transaction.on_commit(lambda: editoren_neu_laden(motion, version=version, ausser_fenster=ausser_fenster))
