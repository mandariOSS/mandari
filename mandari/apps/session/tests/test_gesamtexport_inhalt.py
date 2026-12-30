# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Beiträge von Session zum Gesamtexport (Issue #1795): Ratsdaten nach dem Schema von kommParl samt Nichtöffentlichem,
Niederschriften und Beschlüsse als PDF/A, Tabellen.
"""

from __future__ import annotations

import io
import json
from datetime import datetime
from typing import Any

import pytest
from django.utils import timezone
from pypdf import PdfReader

from apps.common.models import IdentifierBase
from apps.common.tests.pdfa_pruefung import abweichungen
from apps.session.models import (
    SessionAgendaItem,
    SessionAttendance,
    SessionMeeting,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPaper,
    SessionPerson,
    SessionProtocol,
    SessionTenant,
)
from hub.api.tests.konformitaet import pruefe_snapshot
from hub.export.tests.pakete import Export, pruefe_paket

pytestmark = pytest.mark.django_db

SITE = "https://mandari.example"


@pytest.fixture(autouse=True)
def _umgebung(settings: Any, tmp_path: Any) -> None:
    settings.MEDIA_ROOT = str(tmp_path)
    settings.SITE_URL = SITE
    # Die Ausgabe über das Netz ist aus: Der Export enthält das Nichtöffentliche trotzdem
    settings.OPARL_NONPUBLIC_ENABLED = False
    IdentifierBase.objects.update_or_create(pk=1, defaults={"url": SITE})


@pytest.fixture
def mandant() -> Any:
    mandant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")
    rat = SessionOrganization.objects.create(tenant=mandant, name="Rat", organization_type="council")
    person = SessionPerson.objects.create(
        tenant=mandant, given_name="Petra", family_name="Muster", email="p@example.org"
    )
    SessionOrganizationMembership.objects.create(organization=rat, person=person)
    sitzung = SessionMeeting.objects.create(
        tenant=mandant,
        name="Ratssitzung",
        organization=rat,
        start=timezone.make_aware(datetime(2026, 5, 4, 17, 0)),
        is_public=True,
        location="Rathaus",
    )
    SessionAttendance.objects.create(meeting=sitzung, person=person, status="present")
    radweg = SessionPaper.objects.create(
        tenant=mandant, reference="V/2026/1", name="Radweg", is_public=True, status="approved"
    )
    grundstueck = SessionPaper.objects.create(
        tenant=mandant, reference="V/2026/2", name="Grundstück", is_public=False, status="approved"
    )
    SessionPaper.objects.create(tenant=mandant, name="Unfertig", is_public=False, status="draft")
    SessionAgendaItem.objects.create(
        meeting=sitzung,
        number="1",
        name="=Radweg",
        is_public=True,
        paper=radweg,
        vote_result="approved",
        votes_yes=12,
        votes_no=1,
        resolution_text="Der Radweg wird gebaut.",
    )
    geheim: Any = SessionAgendaItem(
        meeting=sitzung,
        number="2",
        name="Grundstück",
        is_public=False,
        paper=grundstueck,
        vote_result="approved",
        order=2,
    )
    geheim.set_resolution_text_encrypted("Das Grundstück wird verkauft.")
    geheim.save()
    protokoll: Any = SessionProtocol(meeting=sitzung, content="Beginn 17 Uhr.", status="approved")
    protokoll.set_content_encrypted("Vertrauliche Aussprache.")
    protokoll.save()
    return mandant


def _text(pdf: bytes) -> str:
    return "\n".join(seite.extract_text() for seite in PdfReader(io.BytesIO(pdf)).pages)


def test_ratsdaten_nach_kommparl_samt_nichtoeffentlichem(mandant: Any) -> None:
    export = Export(mandant)
    pruefe_paket(export)
    assert export.lauf.fehler == []
    zeilen = [json.loads(zeile) for zeile in export.lesen("data/ratsdaten/ratsdaten.ndjson").splitlines()]
    assert pruefe_snapshot(zeilen) == []
    vorlagen = {zeile["reference"]: zeile for zeile in zeilen if str(zeile.get("type")).endswith("/Paper")}
    assert set(vorlagen) == {"V/2026/1", "V/2026/2"}  # der Entwurf steht nur bei den Datensätzen
    assert vorlagen["V/2026/2"]["kommparl:nonPublic"] is True
    assert "kommparl:nonPublic" not in vorlagen["V/2026/1"]
    entwurf = [vorlage for vorlage in export.json("data/session/SessionPaper.json") if vorlage["name"] == "Unfertig"]
    assert len(entwurf) == 1
    text = export.lesen("data/ratsdaten/ratsdaten.ndjson").decode("utf-8")
    assert "Das Grundstück wird verkauft." in text


def test_niederschrift_und_beschluesse_als_pdfa(mandant: Any) -> None:
    export = Export(mandant)
    assert export.im_ordner("niederschriften") == [
        "data/niederschriften/Niederschrift 2026-05-04 Ratssitzung (vollständig).pdf",
        "data/niederschriften/Niederschrift 2026-05-04 Ratssitzung (öffentliche Fassung).pdf",
    ]
    assert export.im_ordner("beschluesse") == ["data/beschluesse/Beschlüsse 2026-05-04 Ratssitzung.pdf"]
    vollstaendig, oeffentlich = (export.lesen(pfad) for pfad in export.im_ordner("niederschriften"))
    [beschluesse] = (export.lesen(pfad) for pfad in export.im_ordner("beschluesse"))
    for pdf in (vollstaendig, oeffentlich, beschluesse):
        assert abweichungen(pdf) == []
    assert "Vertrauliche Aussprache." in _text(vollstaendig)
    assert "Vertrauliche Aussprache." not in _text(oeffentlich)
    assert "Grundstück" not in _text(oeffentlich)
    for beschluss in ("Der Radweg wird gebaut.", "Das Grundstück wird verkauft."):
        assert beschluss in _text(beschluesse)


def test_entwurf_der_niederschrift_nur_vollstaendig(mandant: Any) -> None:
    SessionProtocol.objects.update(status="draft")
    assert Export(mandant).im_ordner("niederschriften") == [
        "data/niederschriften/Niederschrift 2026-05-04 Ratssitzung (Entwurf).pdf"
    ]


def test_tabellen(mandant: Any) -> None:
    export = Export(mandant)
    assert export.im_ordner("tabellen") == [
        f"data/tabellen/{name}.csv"
        for name in (
            "anwesenheit",
            "gremien",
            "mitgliedschaften",
            "personen",
            "sitzungen",
            "tagesordnungen",
            "vorlagen",
        )
    ]
    [person] = export.tabelle("personen")
    assert (person["Nachname"], person["E-Mail"], person["Aktiv"]) == ("Muster", "p@example.org", "ja")
    [sitzung] = export.tabelle("sitzungen")
    assert (sitzung["Gremium"], sitzung["Beginn"]) == ("Rat", "2026-05-04T17:00+02:00")
    radweg, grundstueck = export.tabelle("tagesordnungen")
    # Ein Betreff, den Excel als Formel ausführte, ist entschärft
    assert (radweg["Betreff"], radweg["Ja"], radweg["Beschlusstext"]) == ("'=Radweg", "12", "Der Radweg wird gebaut.")
    assert (grundstueck["Sichtbarkeit"], grundstueck["Beschlusstext"]) == (
        "nichtöffentlich",
        "Das Grundstück wird verkauft.",
    )
    [anwesend] = export.tabelle("anwesenheit")
    assert anwesend["Person"].endswith("Muster")


def test_ein_nicht_setzbares_dokument_haelt_nichts_auf(mandant: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    def kaputt(*_: Any, **__: Any) -> bytes:
        raise ValueError("Umwandler")

    monkeypatch.setattr("apps.session.gesamtexport.html_to_pdfa", kaputt)
    export = Export(mandant)
    pruefe_paket(export)
    assert export.im_ordner("niederschriften") == export.im_ordner("beschluesse") == []
    gruende = [fehler["reason"] for fehler in export.lauf.fehler]
    assert gruende.count("data/niederschriften: Dokument ließ sich nicht erzeugen") == 2
    assert export.im_ordner("tabellen")
