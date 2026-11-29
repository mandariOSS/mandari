# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Eine Anfrage im Test ausführen und ihre Änderungen danach zurückrollen, auch wenn sie Befehle ausführt.

Befehle öffnen ihre eigene, äußerste Transaktion (``apps.events.idempotency.run_once``, ``durable``): Die Quittung ist
festgeschrieben, bevor der Aufrufer sie erhält. Ein ``transaction.atomic()`` um die Anfrage wäre deshalb ein
verschachtelter Block, und der Befehl scheiterte mit ``NestedTransactionError``. Unter ``django.test.TestCase`` ist ein
durable Block erlaubt, weil Django die Testtransaktionen markiert; dieselbe Markierung trägt der Block hier. Nur für
Tests, die viele Formulare nacheinander abschicken und jede Wirkung verwerfen (Seitenrundgänge).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from django.db import transaction


@contextmanager
def zuruecksetzen() -> Iterator[None]:
    """Block, dessen Änderungen am Ende verworfen werden; Befehle darin laufen wie unter ``TestCase``."""
    block = transaction.atomic()
    # Wie Django in TestCase._enter_atomics: durable Blöcke (Befehle) dürfen darin stehen
    block._from_testcase = True  # type: ignore[attr-defined]
    with block:
        yield
        transaction.set_rollback(True)
