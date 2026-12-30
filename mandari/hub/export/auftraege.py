# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hintergrundauftrag des Gesamtexports (Issue #1795); Zeitgrenze in ``settings.TASKS``."""

from __future__ import annotations

import logging
from typing import Any, Final

from django.apps import apps
from django.tasks import TaskContext, task

logger = logging.getLogger(__name__)

#: Versuche insgesamt (``settings.TASKS``); nach dem letzten gilt der Export als fehlgeschlagen
VERSUCHE: Final = 2


@task(takes_context=True)
def gesamtexport_erzeugen(context: TaskContext[Any, Any], modell: str, kennung: str) -> bool:
    """Gesamtexport ``kennung`` erzeugen. Wiederholbar: Ein weiterer Versuch beginnt von vorn."""
    from .auftrag import ExportBesetztError, erzeugen, gescheitert

    auftrag = apps.get_model(modell)._base_manager.filter(pk=kennung).first()
    if auftrag is None:
        logger.info("Gesamtexport %s gibt es nicht mehr", kennung)
        return False
    try:
        return erzeugen(auftrag, context.attempt)
    except ExportBesetztError:
        raise
    except Exception:
        logger.exception("Gesamtexport %s fehlgeschlagen (Versuch %d)", kennung, context.attempt)
        if context.attempt >= VERSUCHE:
            gescheitert(auftrag)
        raise
