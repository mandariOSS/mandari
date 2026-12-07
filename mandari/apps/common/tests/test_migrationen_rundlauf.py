# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rundlauf der neuen Migrationen (Issue #1113): zurück auf den Stand des letzten Releases und wieder vor.

Die alten Migrationstests laufen im Pull Request gegen dev nicht mehr (nur im Nachtlauf und im Pull Request gegen
main). Sie nahmen dabei nebenher jede neuere Migration zurück und spielten sie wieder ein; ein Rückweg, der scheitert,
fiele sonst erst im Nachtlauf auf. Dieser Test macht genau diesen gemeinsamen Teil: Er nimmt jede App mit neuen
Migrationen auf ihre letzte Migration im Release zurück (eine App, die es im Release nicht gab, ganz) und spielt
danach alles wieder ein. Er gilt nie als alt (``testlauf.RUNDLAUF``), auch wenn er einmal Migrationen nennen sollte.

Den Stand des Releases kennt er aus ``--migrationsauswahl`` (``scripts/ci_migrationsauswahl.py``); ohne die Option ist
er übersprungen.
"""

from __future__ import annotations

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder

from apps.common.tests import testlauf


@pytest.mark.django_db(transaction=True)
def test_neue_migrationen_zurueck_auf_den_release_und_wieder_vor(request: pytest.FixtureRequest) -> None:
    auswahl = testlauf.migrationsauswahl(request.config)
    if auswahl is None:
        pytest.skip("Stand des letzten Releases unbekannt: nur mit --migrationsauswahl (CI, Issue #1113)")
    veroeffentlicht = auswahl.veroeffentlicht()
    executor = MigrationExecutor(connection)
    neu = {knoten for knoten in executor.loader.graph.nodes if knoten not in veroeffentlicht}
    ziele = testlauf.releasestand(executor.loader.graph, veroeffentlicht)
    if not ziele:
        assert not neu
        return
    try:
        # Im try: Scheitert der Rückweg mittendrin, stellt finally den neuesten Stand für die folgenden Tests her
        executor.migrate(ziele)
        eingespielt = set(MigrationRecorder(connection).applied_migrations())
        assert not eingespielt & neu, f"nach dem Rückweg noch eingespielt: {sorted(eingespielt & neu)[:5]}"
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
    eingespielt = set(MigrationRecorder(connection).applied_migrations())
    assert neu <= eingespielt, f"nicht wieder eingespielt: {sorted(neu - eingespielt)[:5]}"
