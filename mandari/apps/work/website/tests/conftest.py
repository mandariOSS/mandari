# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gemeinsames der Tests der Website-Verwaltung (Issue #1961): eine nachgebaute Website statt Netz (``fake.FakeWebsite``),
Adressprüfung ohne DNS (``intern.example`` gilt als internes Netz), leerer Zwischenspeicher und eine Organisation im
neuen Erscheinungsbild mit verbundener Website.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import pytest
from django.core.cache import cache

from apps.work.website import dienste, verbindung

from . import fake

#: Rechte von Fraktionspersonal (Standardrolle faction_staff) auf der Website
PERSONAL = ["dashboard.view", "website.view", "website.edit", "website.publish"]


@pytest.fixture(autouse=True)
def _ohne_netz(monkeypatch: pytest.MonkeyPatch) -> None:
    from insight_core.services import safe_fetch

    def pruefen(url: str) -> None:
        if (urlsplit(url).hostname or "").endswith("intern.example"):
            raise safe_fetch.BlockedDestinationError("Ziel liegt nicht im öffentlichen Netz")

    monkeypatch.setattr(safe_fetch, "check_url_strict", pruefen)


@pytest.fixture(autouse=True)
def _frischer_cache() -> Any:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def seite(monkeypatch: pytest.MonkeyPatch) -> fake.FakeWebsite:
    """Die nachgebaute Website; alle Aufrufe von mandari gehen an sie."""
    website = fake.FakeWebsite()
    monkeypatch.setattr(verbindung, "transport", website.fabrik())
    return website


@pytest.fixture
def org(org: Any) -> Any:
    org.work_new_design = True
    org.save(update_fields=["work_new_design"])
    return org


@pytest.fixture
def admin(org: Any, make_member: Any) -> Any:
    return make_member(org, is_admin=True, first_name="Ada", last_name="Admin")


@pytest.fixture
def personal(org: Any, make_member: Any) -> Any:
    return make_member(org, PERSONAL, first_name="Paul", last_name="Personal")


@pytest.fixture
def website(org: Any, admin: Any, seite: fake.FakeWebsite) -> Any:
    """Mit der nachgebauten Website verbunden (über den Dienst, ohne Befehl)."""
    return dienste.verbinden(org, admin, fake.DOMAIN, fake.SCHLUESSEL)
