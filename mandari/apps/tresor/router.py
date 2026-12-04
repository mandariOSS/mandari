# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Datenbank-Router des Schlüsseltresors (Issue #1696).

Die App ``tresor`` liegt in ``settings.TRESOR_DATENBANK`` (``tresor`` mit eigenem Server, sonst ``default``), und dort
liegt nichts anderes. Migrationen der App laufen nur dort: ``manage.py migrate --database tresor``.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings

APP = "tresor"


def tresor_datenbank() -> str:
    return str(getattr(settings, "TRESOR_DATENBANK", "default"))


class TresorRouter:
    def db_for_read(self, model: Any, **hints: Any) -> str | None:
        return tresor_datenbank() if model._meta.app_label == APP else None

    def db_for_write(self, model: Any, **hints: Any) -> str | None:
        return tresor_datenbank() if model._meta.app_label == APP else None

    def allow_relation(self, obj1: Any, obj2: Any, **hints: Any) -> bool | None:
        if APP in (obj1._meta.app_label, obj2._meta.app_label):
            return bool(obj1._meta.app_label == obj2._meta.app_label)
        return None

    def allow_migrate(self, db: str, app_label: str, **hints: Any) -> bool | None:
        ziel = tresor_datenbank()
        if app_label == APP:
            return db == ziel
        if ziel != "default" and db == ziel:
            return False  # im eigenen Tresor liegt nichts anderes
        return None
