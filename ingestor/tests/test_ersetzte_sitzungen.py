# SPDX-License-Identifier: AGPL-3.0-or-later
"""Regeln für Sitzungen, die more! rubin unter neuer Kennung weiterführt (Issue #868), ohne Datenbank."""

from __future__ import annotations

import pytest

from src.sync import ersetzte_sitzungen


@pytest.mark.parametrize(
    ("sync_config", "erwartet"),
    [
        (None, True),
        ({}, True),
        ({"ersetzte_sitzungen": True}, True),
        ({"ersetzte_sitzungen": False}, False),
        ({"ersetzte_sitzungen": 0}, False),
        ("kein Objekt", True),
    ],
)
def test_schalter(sync_config: object, erwartet: bool) -> None:
    assert ersetzte_sitzungen.eingeschaltet(sync_config) is erwartet  # type: ignore[arg-type]
