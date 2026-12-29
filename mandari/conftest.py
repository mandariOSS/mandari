# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gemeinsame pytest-Fixtures für das Django-Projekt.

Settings: mandari.settings_test (siehe pyproject.toml). Fabriken: apps.common.tests.factories.
Migrationstests, Aufteilung auf CI-Teile und deren Protokoll: apps.common.tests.testlauf (Issue #935).
"""

import os
from collections.abc import Iterator

import pytest
from django.test import Client

from apps.common.tests.factories import MembershipFactory, OrganizationFactory, RoleFactory, UserFactory

pytest_plugins = ["apps.common.tests.testlauf"]


@pytest.fixture(scope="session")
def django_db_modify_db_settings(django_db_modify_db_settings_parallel_suffix):
    """Testdatenbank aus einer migrierten Vorlage kopieren statt je xdist-Worker zu migrieren (Issue #935).

    Mit ``MANDARI_TEST_DB_VORLAGE=<name>`` legt Django jede Testdatenbank per ``CREATE DATABASE … TEMPLATE
    <name>`` an (PostgreSQL, Einstellung ``TEST.TEMPLATE``); das folgende ``migrate`` findet dann nichts
    mehr zu tun. Die Vorlage erzeugt ``scripts/testdb_vorlage.py``. Fehlt darin eine neuere Migration,
    spielt ``migrate`` nur diese nach – das Ergebnis bleibt richtig, nur langsamer. Ohne die Variable
    (Standard, auch mit SQLite) migriert jede Testdatenbank wie bisher selbst.
    """
    vorlage = os.environ.get("MANDARI_TEST_DB_VORLAGE", "").strip()
    if not vorlage:
        return
    from django.conf import settings

    datenbank = settings.DATABASES["default"]
    if not datenbank["ENGINE"].endswith("postgresql"):
        pytest.fail("MANDARI_TEST_DB_VORLAGE gilt nur für PostgreSQL (DATABASE_URL=postgresql://…)", pytrace=False)
    datenbank.setdefault("TEST", {})["TEMPLATE"] = vorlage


@pytest.fixture
def org(db):
    """Eine Organisation mit angelegtem Mandantenschlüssel."""
    return OrganizationFactory(name="Fraktion Test", slug="fraktion-test")


@pytest.fixture
def make_member(db):
    """Fabrik-Fixture: make_member(org, permissions=[...], email=...) → Membership mit Rolle."""

    def _make(organization, permissions=(), email=None, is_admin=False, **user_kwargs):
        user = UserFactory(email=email) if email else UserFactory(**user_kwargs)
        role = RoleFactory(organization=organization, permissions=list(permissions), is_admin=is_admin)
        return MembershipFactory(user=user, organization=organization, roles=[role])

    return _make


@pytest.fixture
def client_for(db):
    """Fabrik-Fixture: client_for(user) → eingeloggter Test-Client."""

    def _client(user):
        client = Client()
        client.force_login(user)
        return client

    return _client


@pytest.fixture(autouse=True)
def _frische_kanalschicht() -> Iterator[None]:
    """Jeder Test bekommt eine neue Kanalschicht (Issue #1113).

    channels hält die Schicht prozessweit. Die WebSocket-Tests laufen je in einer eigenen Event-Loop
    (``asyncio.run``), Sperren und Warteschlangen der Schicht gehören aber zu der Loop, in der sie zuerst
    gewartet haben. Blieb aus einem Test etwas zurück (ein Empfang, eine Gruppe), scheiterte ein späterer Test
    im selben Worker mit „… is bound to a different event loop“ und warf Pull Requests aus der Merge-Queue.
    """
    from channels.layers import channel_layers

    channel_layers.backends = {}
    yield
    channel_layers.backends = {}


@pytest.fixture(autouse=True)
def _keine_portaldomains(monkeypatch: pytest.MonkeyPatch) -> None:
    """Jeder Test beginnt mit einer leeren, frischen Karte der eigenen Domains (insight_core.portaldomains).

    Sie liegt im Speicher des Prozesses: Sonst zählte der erste Test nach ihrem Ablauf eine Abfrage mehr. Tests mit
    eigenen Domains setzen ``portaldomains._stand`` auf ``None``.
    """
    import time

    from insight_core import portaldomains

    monkeypatch.setattr(portaldomains, "_stand", (time.monotonic(), {}))


@pytest.fixture(autouse=True)
def _robots_ohne_netz(request, monkeypatch):
    """Abrufe aus Django fragen vorher die robots.txt des Hosts (insight_core.services.robots).

    Ohne Fixture ``echte_robots`` antwortet jeder Host „keine robots.txt“ (HTTP 404, alles erlaubt), damit
    Tests nie ins Netz gehen und Abruftests keine robots.txt nachbilden müssen.
    """
    if "echte_robots" in request.fixturenames:
        return
    from insight_core.services import robots

    monkeypatch.setattr(robots, "_fetch", lambda url, *args, **kwargs: (404, b""))


@pytest.fixture(autouse=True)
def _migrationstests_im_klartext(request: pytest.FixtureRequest) -> Iterator[None]:
    """
    Migrationstests (Kennzeichen ``migrationen``, ``apps.common.tests.testlauf``) legen ihre Daten im Klartext an, wie
    vor der Verschlüsselung (#1695): Sie spielen Migrationen zurück, und mit Geheimtext hielte die Rückweg-Sperre
    (``apps/common/migration_rueckweg.py``) den Rückweg zu Recht an. Als automatische Fixture greift das vor den
    Fixtures, die Daten anlegen.
    """
    if request.node.get_closest_marker("migrationen") is None:
        yield
        return
    from django.test import override_settings

    with override_settings(FELDVERSCHLUESSELUNG=False):
        yield


@pytest.fixture
def echte_robots():
    """Echte robots.txt-Prüfung im Test; den Abruf (``robots._fetch``) bildet der Test selbst nach."""
