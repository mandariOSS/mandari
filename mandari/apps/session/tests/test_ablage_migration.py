# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Migration der Ablage (Issue #154, ``session.0089_ablage_akten_dms``): Akten für den Bestand, die Anlagen behalten jeden
Wert (der Bestand vorher gleich nachher), die neuen Spalten haben ihre Standardwerte.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

VORHER = ("session", "0088_entschaedigungsposten_pflichtfelder")
NACHHER = ("session", "0089_ablage_akten_dms")


@pytest.mark.django_db(transaction=True)
def test_migration_legt_akten_fuer_den_bestand_an_und_laesst_anlagen_gleich() -> None:
    executor = MigrationExecutor(connection)
    executor.migrate([VORHER])
    try:
        historisch = executor.loader.project_state([VORHER]).apps
        Tenant = historisch.get_model("session", "SessionTenant")
        Organization = historisch.get_model("session", "SessionOrganization")
        Paper = historisch.get_model("session", "SessionPaper")
        Meeting = historisch.get_model("session", "SessionMeeting")
        File = historisch.get_model("session", "SessionFile")

        tenant = Tenant.objects.create(name="Stadt Alt", slug="alt")
        rat = Organization.objects.create(tenant=tenant, name="Rat")
        vorlage = Paper.objects.create(tenant=tenant, name="Haushalt", status="approved")
        sitzung = Meeting.objects.create(
            tenant=tenant, name="Rat", organization=rat, start=timezone.now() - timedelta(days=3)
        )
        anlage = File.objects.create(tenant=tenant, paper=vorlage, name="plan.txt", size=4, is_public=True)
        felder = [f.attname for f in File._meta.concrete_fields]
        vorher = File.objects.filter(pk=anlage.pk).values(*felder).get()

        executor = MigrationExecutor(connection)
        executor.migrate([NACHHER])

        neu = MigrationExecutor(connection).loader.project_state([NACHHER]).apps
        Akte = neu.get_model("session", "SessionAkte")
        NeuFile = neu.get_model("session", "SessionFile")
        bestand = set(Akte.objects.values_list("art", "paper_id", "meeting_id", "organization_id", "tenant_id"))
        assert bestand == {
            ("vorgang", vorlage.pk, None, None, tenant.pk),
            ("sitzung", None, sitzung.pk, None, tenant.pk),
            ("gremium", None, None, rat.pk, tenant.pk),
        }
        nachher = NeuFile.objects.filter(pk=anlage.pk).values(*felder).get()
        assert nachher == vorher
        zusatz = (
            NeuFile.objects.filter(pk=anlage.pk)
            .values("akte_id", "dokumentart", "ablage_status", "fuehrung", "dms_kennung", "herkunft")
            .get()
        )
        assert zusatz == {
            "akte_id": None,
            "dokumentart": "",
            "ablage_status": "entwurf",
            "fuehrung": "mandari",
            "dms_kennung": "",
            "herkunft": "mandari",
        }
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
