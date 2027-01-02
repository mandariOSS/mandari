# SPDX-License-Identifier: AGPL-3.0-or-later
"""Zeitplan des Gesamtexports (``apps.events.schedule``, Issue #1795): stündlich abgelaufene Pakete löschen."""

from __future__ import annotations

from django.tasks import task

from apps.events.schedule import cron


@cron("35 * * * *")
@task
def gesamtexporte_aufraeumen() -> int:
    """Pakete nach ihrer Frist löschen; liefert ihre Zahl. Idempotent."""
    from .auftrag import abgelaufene_loeschen

    return abgelaufene_loeschen()
