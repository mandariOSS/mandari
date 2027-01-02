# SPDX-License-Identifier: AGPL-3.0-or-later
"""Früherer VACUUM für ``oparl_files`` (Migration ``insight_core.0087``, Issue #1113)."""

from __future__ import annotations

import importlib

import pytest
from django.db import connection

migration = importlib.import_module("insight_core.migrations.0087_oparl_files_autovacuum")

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.skipif(connection.vendor != "postgresql", reason="Speicheroptionen gibt es nur in PostgreSQL"),
]


def _optionen() -> set[str]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT reloptions FROM pg_class WHERE relname = %s", [migration.TABLE])
        zeile = cursor.fetchone()
    return set(zeile[0] or ()) if zeile else set()


def test_oparl_files_hat_den_frueheren_vacuum() -> None:
    assert _optionen() >= {f"{name}={migration.WERT}" for name in migration.OPTIONEN}


def test_rueckweg_entfernt_die_optionen() -> None:
    with connection.schema_editor() as editor:
        migration.zuruecksetzen(None, editor)
    assert not any(option.startswith(migration.OPTIONEN) for option in _optionen())

    with connection.schema_editor() as editor:
        migration.setzen(None, editor)
    assert _optionen() >= {f"{name}={migration.WERT}" for name in migration.OPTIONEN}
