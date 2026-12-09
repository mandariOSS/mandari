# SPDX-License-Identifier: AGPL-3.0-or-later
"""Datenmigration ``work.0123``: Anlagen an TOPs mit Vorlage als geteilt kennzeichnen (Issue #1875)."""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from django.apps import apps as django_apps
from django.utils import timezone

from apps.work.meetings.models import AgendaSupplementaryDocument
from insight_core.models import OParlAgendaItem, OParlBody, OParlConsultation, OParlMeeting, OParlPaper, OParlSource


@pytest.mark.django_db
def test_datenmigration_teilt_anlagen_an_tops_mit_vorlage(org: Any, make_member: Any) -> None:
    migration = importlib.import_module("apps.work.migrations.0123_anlagen_an_der_vorlage_teilen")
    member = make_member(org, ["meetings.prepare"], email="vorbereiter@example.org")
    source = OParlSource.objects.create(name="Test-RIS", url="https://ris.example.org/system")
    body = OParlBody.objects.create(external_id="https://ris.example.org/body/1", source=source, name="Stadt Test")
    sitzung = OParlMeeting.objects.create(
        external_id="https://ris.example.org/meeting/1", body=body, name="Rat", start=timezone.now()
    )
    ohne = OParlAgendaItem.objects.create(external_id="https://ris.example.org/agenda/1", meeting=sitzung, number="1")
    mit = OParlAgendaItem.objects.create(external_id="https://ris.example.org/agenda/2", meeting=sitzung, number="2")
    vorlage = OParlPaper.objects.create(external_id="https://ris.example.org/paper/1", body=body, name="Vorlage")
    OParlConsultation.objects.create(
        external_id="https://ris.example.org/consultation/1",
        body=body,
        paper=vorlage,
        agenda_item_external_id=mit.external_id,
        meeting_external_id=sitzung.external_id,
    )

    def anlage(top: OParlAgendaItem, art: str) -> AgendaSupplementaryDocument:
        return AgendaSupplementaryDocument.objects.create(
            organization=org, added_by=member, agenda_item=top, document_type=art, title=art, url="https://x.example"
        )

    datei, verweis, ris_datei = anlage(mit, "file"), anlage(mit, "link"), anlage(mit, "oparl")
    ohne_vorlage = anlage(ohne, "file")

    migration.an_der_vorlage_teilen(django_apps, None)

    for doc in (datei, verweis, ris_datei, ohne_vorlage):
        doc.refresh_from_db()
    assert datei.share_across_committees and verweis.share_across_committees and ris_datei.share_across_committees
    assert not ohne_vorlage.share_across_committees  # TOP ohne Vorlage: nichts zu teilen
