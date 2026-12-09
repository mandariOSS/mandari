# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Datenmigration 0090 (Issue #150): Jeder bestehende Mandant bekommt die heutigen festen Vorlagenarten als eigene Zeilen;
bestehende Vorlagen bleiben unverändert (``paper_type`` bleibt der Schlüssel, ohne Art gilt die erste zur Grundart).
"""

from __future__ import annotations

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

VORHER = ("session", "0088_entschaedigungsposten_pflichtfelder")
NACHHER = ("session", "0090_vorlagenarten_anlegen")


@pytest.mark.django_db(transaction=True)
def test_migration_legt_die_grundarten_je_mandant_an() -> None:
    executor = MigrationExecutor(connection)
    executor.migrate([VORHER])
    try:
        historisch = executor.loader.project_state([VORHER]).apps
        Tenant = historisch.get_model("session", "SessionTenant")
        Paper = historisch.get_model("session", "SessionPaper")
        erster = Tenant.objects.create(name="Stadt Alt", slug="alt")
        zweiter = Tenant.objects.create(name="Kreis Alt", slug="kreis-alt")
        vorlage = Paper.objects.create(tenant=erster, paper_type="report", has_financial_impact=False)

        executor = MigrationExecutor(connection)
        executor.migrate([NACHHER])

        neu = MigrationExecutor(connection).loader.project_state([NACHHER]).apps
        Art = neu.get_model("session", "SessionPaperKind")
        for mandant in (erster, zweiter):
            arten = list(Art.objects.filter(tenant_id=mandant.pk).order_by("order"))
            assert [a.paper_type for a in arten][:3] == ["proposal", "report", "motion"]
            assert len(arten) == 12 and all(a.is_active for a in arten)
            assert all(a.name == "" and a.rules is None for a in arten)
        vorher = neu.get_model("session", "SessionPaper").objects.get(pk=vorlage.pk)
        assert (vorher.paper_type, vorher.kind_id, vorher.content_html) == ("report", None, "")
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
