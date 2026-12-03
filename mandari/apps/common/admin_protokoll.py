# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Admin-Protokoll ohne Klartext (Teil von #1695).

Django schreibt bei jeder Änderung im Admin ``str(obj)`` nach ``django_admin_log.object_repr``. Für Modelle mit
verschlüsselten Inhalten stünde dort Klartext (Sitzungstitel, Namen, Betreffe), unverschlüsselt und in jeder
Sicherung. ``einschalten()`` (aus ``CommonConfig.ready``) ersetzt deshalb ``LogEntryManager.log_actions``, über das
``ModelAdmin.log_addition``, ``log_change`` und ``log_deletions`` schreiben: Es trägt für jedes Modell nur Art und
Kennung ein („Sitzung 3f2a…“). Den Bestand bereinigt ``manage.py admin_protokoll_neutralisieren``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from django.contrib.admin.models import LogEntry, LogEntryManager
from django.contrib.contenttypes.models import ContentType
from django.db import models


def neutrale_bezeichnung(modell: type[models.Model] | None, kennung: Any, *, ersatz: str = "Eintrag") -> str:
    """Art und Kennung statt ``str(obj)``, gekürzt auf die Länge von ``object_repr``."""
    art = str(modell._meta.verbose_name) if modell is not None else ersatz
    return f"{art} {kennung}"[:200]


def _log_actions(
    self: LogEntryManager,
    user_id: Any,
    queryset: Iterable[models.Model],
    action_flag: int,
    change_message: str | list[Any] = "",
    *,
    single_object: bool = False,
) -> LogEntry | list[LogEntry]:
    """Wie ``LogEntryManager.log_actions`` (Django 6.1), aber mit ``neutrale_bezeichnung`` statt ``str(obj)``."""
    if isinstance(change_message, list):
        change_message = json.dumps(change_message)
    eintraege = [
        LogEntry(
            user_id=user_id,
            content_type_id=ContentType.objects.get_for_model(obj, for_concrete_model=False).id,
            object_id=obj.pk,
            object_repr=neutrale_bezeichnung(type(obj), obj.pk),
            action_flag=action_flag,
            change_message=change_message,
        )
        for obj in queryset
    ]
    if len(eintraege) == 1:
        eintraege[0].save()
        return eintraege[0] if single_object else eintraege
    return LogEntry.objects.bulk_create(eintraege)


def einschalten() -> None:
    """Admin-Protokoll ab jetzt ohne Klartext (einmal beim Start)."""
    LogEntryManager.log_actions = _log_actions  # type: ignore[assignment,method-assign]
