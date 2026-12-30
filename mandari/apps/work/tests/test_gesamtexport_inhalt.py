# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Beiträge von Work zum Gesamtexport (Issue #1795): Dokumente als HTML, Niederschriften als PDF/A, Tabellen; Privates und
der Papierkorb bleiben draußen.
"""

from __future__ import annotations

import io
from datetime import datetime
from typing import Any

import pytest
from django.utils import timezone
from pypdf import PdfReader

from apps.common.tests.factories import MembershipFactory, OrganizationFactory
from apps.common.tests.pdfa_pruefung import abweichungen
from apps.work.faction.models import FactionAgendaItem, FactionDecision, FactionMeeting, FactionProtocolEntry
from apps.work.motions.models import Motion
from apps.work.tasks.models import Task
from apps.work.termine.models import Termin
from hub.export.tests.pakete import Export, pruefe_paket

#: Fabriken ohne Typangaben
neue_mitgliedschaft: Any = MembershipFactory
neue_organisation: Any = OrganizationFactory
pytestmark = pytest.mark.django_db

BEGINN = timezone.make_aware(datetime(2026, 11, 9, 18, 30))


@pytest.fixture(autouse=True)
def _ablage(settings: Any, tmp_path: Any) -> None:
    settings.MEDIA_ROOT = str(tmp_path)


@pytest.fixture
def organisation() -> Any:
    organisation: Any = neue_organisation(name="Fraktion Grün", slug="gruen")
    mitglied: Any = neue_mitgliedschaft(organization=organisation)
    for sichtbarkeit in ("organization", "private"):
        antrag: Any = Motion(
            organization=organisation,
            author=mitglied,
            title=f"Bänke {sichtbarkeit}",
            visibility=sichtbarkeit,
            summary="Mehr Sitzplätze",
        )
        antrag.set_content_encrypted(f"<p>Text <strong>{sichtbarkeit}</strong></p><script>alert(1)</script>")
        antrag.save()
        Task.objects.create(
            organization=organisation, created_by=mitglied, title=f"Aufgabe {sichtbarkeit}", visibility=sichtbarkeit
        )
        Termin.objects.create(
            organization=organisation,
            created_by=mitglied,
            title=f"Termin {sichtbarkeit}",
            start=BEGINN,
            end=BEGINN,
            visibility="private" if sichtbarkeit == "private" else Termin.ALLE,
        )
    Motion.objects.create(
        organization=organisation, author=mitglied, title="Weg damit", visibility="organization", deleted_at=BEGINN
    )
    sitzung = FactionMeeting.objects.create(
        organization=organisation,
        title="Fraktionssitzung",
        start=BEGINN,
        status="completed",
        protocol_status="approved",
    )
    oeffentlich = FactionAgendaItem.objects.create(meeting=sitzung, number="1", title="Haushalt", visibility="public")
    FactionDecision.objects.create(
        agenda_item=oeffentlich,
        votes_yes=5,
        votes_no=1,
        votes_abstain=0,
        result="accepted",
        decision_text="Wir stimmen zu.",
    )
    intern = FactionAgendaItem.objects.create(
        meeting=sitzung, number="2", title="Personal", visibility="internal", order=2
    )
    eintrag: Any = FactionProtocolEntry(meeting=sitzung, agenda_item=intern, entry_type="note")
    eintrag.set_content_encrypted("Vertraulich besprochen.")
    eintrag.save()
    FactionMeeting.objects.create(organization=organisation, title="Nächste Sitzung", start=BEGINN, status="planned")
    return organisation


def test_dokumente_als_html(organisation: Any) -> None:
    export = Export(organisation)
    pruefe_paket(export)
    assert export.lauf.fehler == []
    [pfad] = export.im_ordner("dokumente")
    assert pfad.endswith("Bänke organization.html")
    seite = export.lesen(pfad).decode("utf-8")
    assert "<p>Text <strong>organization</strong></p>" in seite
    assert "Mehr Sitzplätze" in seite
    assert "script" not in seite


def test_niederschrift_als_pdfa(organisation: Any) -> None:
    export = Export(organisation)
    [pfad] = export.im_ordner("niederschriften")
    assert pfad == "data/niederschriften/Niederschrift 2026-11-09 Fraktionssitzung.pdf"
    pdf = export.lesen(pfad)
    assert abweichungen(pdf) == []
    text = "\n".join(seite.extract_text() for seite in PdfReader(io.BytesIO(pdf)).pages)
    assert "Vertraulich besprochen." in text


def test_tabellen(organisation: Any) -> None:
    export = Export(organisation)
    assert export.im_ordner("tabellen") == [
        f"data/tabellen/{name}.csv"
        for name in ("aufgaben", "dokumente", "mitglieder", "sitzungen", "tagesordnungen", "termine")
    ]
    assert [zeile["Titel"] for zeile in export.tabelle("dokumente")] == ["Bänke organization"]
    assert [zeile["Titel"] for zeile in export.tabelle("aufgaben")] == ["Aufgabe organization"]
    [termin] = export.tabelle("termine")
    assert (termin["Titel"], termin["Beginn"]) == ("Termin organization", "2026-11-09T18:30+01:00")
    haushalt, personal = export.tabelle("tagesordnungen")
    assert (haushalt["Beschlusstext"], haushalt["Ja"]) == ("Wir stimmen zu.", "5")
    assert (personal["Sichtbarkeit"], personal["Beschlusstext"]) == ("Nicht-öffentlich", "")
    [mitglied] = export.tabelle("mitglieder")
    assert "@" in mitglied["E-Mail"]


def test_leere_organisation_ohne_leere_ordner() -> None:
    export = Export(neue_organisation())
    pruefe_paket(export)
    assert export.lauf.beigetragen == []
