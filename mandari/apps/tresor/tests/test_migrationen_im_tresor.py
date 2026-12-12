# SPDX-License-Identifier: AGPL-3.0-or-later
"""
``migrate --database tresor`` mit eigenem Tresor-Server (Issue #1696).

Auf der Tresor-Datenbank lässt der Router nur die App ``tresor`` migrieren. Alle anderen Migrationen laufen dort ohne
Wirkung durch, auch solche mit eigenen Operationen: Eine eigene Operation fragt den Router, bevor sie die Datenbank
anfasst. common/0015 fragte vorher die Spalten von ``common_sitesettings`` ab, die es im Tresor nicht gibt; das
brach den Deploy von 0.15.0 in Produktion ab.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import suppress
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest
from django.db import connections
from django.db.migrations.loader import MigrationLoader
from django.test import override_settings

VORHER = ("common", "0014_zusammenfassung_claude")
MIGRATION = ("common", "0015_systemeinstellungen_spalten_entfernen")


@pytest.fixture
def _tresor_verbindung() -> Iterator[None]:
    """Ein Alias ``tresor`` wie mit ``TRESOR_DATABASE_URL``; verbunden wird nie."""
    with mock.patch.dict(connections.settings, {"tresor": dict(connections.settings["default"])}):
        try:
            yield
        finally:
            with suppress(AttributeError):  # nur da, wenn ein Test den Alias angefasst hat
                del connections["tresor"]


def _schema_editor_ohne_abfragen(alias: str) -> Any:
    verbindung = mock.Mock()
    verbindung.alias = alias
    verbindung.vendor = "postgresql"
    verbindung.cursor.side_effect = AssertionError(
        f"Abfrage auf {alias}, obwohl der Router die App dort nicht migriert"
    )
    return SimpleNamespace(connection=verbindung)


def _operationen_ausfuehren(alias: str, rueckwaerts: bool = False) -> None:
    loader = MigrationLoader(None, ignore_no_migrations=True)
    migration = loader.get_migration(*MIGRATION)
    schema_editor = _schema_editor_ohne_abfragen(alias)
    zustand = loader.project_state([VORHER], at_end=True)
    schritte = []
    for operation in migration.operations:
        neu = zustand.clone()
        operation.state_forwards(MIGRATION[0], neu)
        schritte.append((operation, zustand, neu))
        zustand = neu
    if rueckwaerts:
        for operation, vorher, nachher in reversed(schritte):
            operation.database_backwards(MIGRATION[0], schema_editor, nachher, vorher)
    else:
        for operation, vorher, nachher in schritte:
            operation.database_forwards(MIGRATION[0], schema_editor, vorher, nachher)


@pytest.mark.usefixtures("_tresor_verbindung")
@override_settings(TRESOR_DATENBANK="tresor")
@pytest.mark.parametrize("rueckwaerts", [False, True], ids=["vorwaerts", "rueckwaerts"])
def test_systemeinstellungen_0015_fragt_den_tresor_nicht_ab(rueckwaerts: bool) -> None:
    _operationen_ausfuehren("tresor", rueckwaerts=rueckwaerts)


@pytest.mark.usefixtures("_tresor_verbindung")
@override_settings(TRESOR_DATENBANK="tresor")
def test_systemeinstellungen_0015_fragt_die_hauptdatenbank_weiter_ab() -> None:
    # Gegenprobe: Auf der Hauptdatenbank prüft die Operation die Spalten wie bisher
    with pytest.raises(AssertionError, match="Abfrage auf default"):
        _operationen_ausfuehren("default")
