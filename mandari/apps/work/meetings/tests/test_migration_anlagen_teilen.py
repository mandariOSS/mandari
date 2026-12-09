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

    # Gegenfälle wie in der Anzeige: zurückgenommene Beratung, Beratung aus einer anderen Quelle
    zurueck = OParlAgendaItem.objects.create(
        external_id="https://ris.example.org/agenda/3", meeting=sitzung, number="3"
    )
    OParlConsultation.objects.create(
        external_id="https://ris.example.org/consultation/3",
        body=body,
        paper=vorlage,
        agenda_item_external_id=zurueck.external_id,
        deleted=True,
        deletion_reason="zurueckgenommen",
    )
    fremd_quelle = OParlSource.objects.create(name="Anderes RIS", url="https://ris.example.net/system")
    fremd_body = OParlBody.objects.create(external_id="https://ris.example.net/body/1", source=fremd_quelle, name="B")
    fremd = OParlAgendaItem.objects.create(external_id="https://ris.example.org/agenda/4", meeting=sitzung, number="4")
    OParlConsultation.objects.create(
        external_id="https://ris.example.net/consultation/4",
        body=fremd_body,
        paper=vorlage,
        agenda_item_external_id=fremd.external_id,
    )
    # SD.NET-Rückfall (#1523): Der TOP nennt seine Beratung, die Beratung trägt (noch) keinen TOP
    genannt = OParlAgendaItem.objects.create(
        external_id="https://ris.example.org/agenda/5",
        meeting=sitzung,
        number="5",
        raw_json={"consultation": "https://ris.example.org/consultation/5"},
    )
    OParlConsultation.objects.create(
        external_id="https://ris.example.org/consultation/5", body=body, paper=vorlage, agenda_item_external_id=None
    )

    datei, verweis, ris_datei = anlage(mit, "file"), anlage(mit, "link"), anlage(mit, "oparl")
    ohne_vorlage, an_zurueck, an_fremd = anlage(ohne, "file"), anlage(zurueck, "file"), anlage(fremd, "file")
    an_genannt = anlage(genannt, "link")

    migration.an_der_vorlage_teilen(django_apps, None)

    for doc in (datei, verweis, ris_datei, ohne_vorlage, an_zurueck, an_fremd, an_genannt):
        doc.refresh_from_db()
    assert datei.share_across_committees and verweis.share_across_committees and ris_datei.share_across_committees
    assert an_genannt.share_across_committees
    assert not ohne_vorlage.share_across_committees  # TOP ohne Vorlage: nichts zu teilen
    assert not an_zurueck.share_across_committees  # einzige Beratung zurückgenommen
    assert not an_fremd.share_across_committees  # Beratung aus einer anderen Quelle
