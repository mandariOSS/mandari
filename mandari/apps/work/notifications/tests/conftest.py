# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gemeinsames für die Tests der Benachrichtigungen."""

from __future__ import annotations

from typing import Any

import pytest


@pytest.fixture(autouse=True)
def push_angeboten(settings: Any) -> None:
    """Push ist ab Werk aus; die Tests hier prüfen Installationen, die es anbieten, sofern sie nichts anderes setzen."""
    settings.WEB_PUSH = True
