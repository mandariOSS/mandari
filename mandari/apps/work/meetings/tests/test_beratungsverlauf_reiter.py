# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Reiter „Beratungsverlauf“ der Sitzungsvorbereitung (Issue #1855, ``AgendaVerlaufAPIView``).

Der Weg der Vorlage eines TOPs: Stand-Satz, Einbringung, jede Beratung mit Gremium, Datum, Zustand, Ergebnis und der
Position der eigenen Organisation (nie der einer anderen), die Station dieser Sitzung gekennzeichnet, die übrigen mit
dem Weg in ihre Vorbereitung. TOP ohne Vorlage: kein Verlauf. Recht „Sitzungen vorbereiten“, Mandantengrenze.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, cast

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.common.tests.factories import OrganizationFactory
from apps.work.meetings.models import AgendaItemPosition
from apps.work.meetings.serializers import set_encrypted
from apps.work.tests.befehlshilfen import angemeldet
from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlMeeting,
    OParlOrganization,
    OParlPaper,
    OParlSource,
)

pytestmark = pytest.mark.django_db

RIS = "https://ris.example.org"
RECHTE = ["meetings.view", "meetings.prepare"]


def _koerperschaft(org: Any, kennung: str) -> OParlBody:
    quelle = OParlSource.objects.create(name=f"RIS {kennung}", url=f"{RIS}/{kennung}/system")
    body = OParlBody.objects.create(external_id=f"{RIS}/{kennung}/body", source=quelle, name=f"Stadt {kennung}")
    org.body = body
    org.save(update_fields=["body"])
    return body


def _sitzung(body: OParlBody, nr: int, gremium: str, tage: int) -> OParlMeeting:
    meeting = OParlMeeting.objects.create(
        external_id=f"{RIS}/a/meeting/{nr}", body=body, name=gremium, start=timezone.now() + timedelta(days=tage)
    )
    meeting.organizations.add(
        OParlOrganization.objects.create(external_id=f"{RIS}/a/org/{nr}", body=body, name=gremium)
    )
    return meeting


@pytest.fixture
def weg(org: Any) -> dict[str, Any]:
    """Vorlage, im Ausschuss vor zehn Tagen beraten (Ergebnis zugestimmt), in fünf Tagen im Rat zur Entscheidung."""
    body = _koerperschaft(org, "a")
    ausschuss = _sitzung(body, 1, "Ausschuss für Umwelt", -10)
    rat = _sitzung(body, 2, "Rat", 5)
    top_ausschuss = OParlAgendaItem.objects.create(
        external_id=f"{RIS}/a/agenda/1", meeting=ausschuss, number="4", name="Radweg", order=4, result="zugestimmt"
    )
    top_rat = OParlAgendaItem.objects.create(
        external_id=f"{RIS}/a/agenda/2", meeting=rat, number="7", name="Radweg", order=7
    )
    ohne_vorlage = OParlAgendaItem.objects.create(
        external_id=f"{RIS}/a/agenda/3", meeting=rat, number="8", name="Mitteilungen", order=8
    )
    vorlage = OParlPaper.objects.create(
        external_id=f"{RIS}/a/paper/1",
        body=body,
        name="Radweg Hauptstraße",
        reference="V/2026/12",
        paper_type="Beschlussvorlage",
        date=date(2026, 9, 1),
    )
    for nr, (sitzung, top, entscheidet) in enumerate(((ausschuss, top_ausschuss, False), (rat, top_rat, True)), 1):
        OParlConsultation.objects.create(
            external_id=f"{RIS}/a/consultation/{nr}",
            body=body,
            paper=vorlage,
            meeting_external_id=sitzung.external_id,
            agenda_item_external_id=top.external_id,
            role="Entscheidung" if entscheidet else "Vorberatung",
            authoritative=entscheidet,
        )
    return {
        "ausschuss": ausschuss,
        "rat": rat,
        "top_ausschuss": top_ausschuss,
        "top_rat": top_rat,
        "ohne_vorlage": ohne_vorlage,
        "vorlage": vorlage,
    }


def _url(org: Any, top: OParlAgendaItem) -> str:
    return reverse(
        "work:meeting_verlauf_api", kwargs={"org_slug": org.slug, "meeting_id": top.meeting_id, "item_id": top.id}
    )


def _position(org: Any, top: OParlAgendaItem, code: str, begruendung: str = "", **felder: Any) -> AgendaItemPosition:
    position = AgendaItemPosition(organization=org, agenda_item=top, position=code, **felder)
    if begruendung:
        set_encrypted(position, "reasoning", begruendung)
    position.save()
    return position


def test_weg_der_vorlage_mit_stationen_und_positionen(org: Any, weg: dict[str, Any], make_member: Any) -> None:
    ich = make_member(org, RECHTE, email="verlauf@example.org")
    _position(org, weg["top_ausschuss"], "for", "Gut für den Radverkehr.", is_final=True)

    antwort = angemeldet(ich.user).get(_url(org, weg["top_rat"]))

    assert antwort.status_code == 200, antwort.content
    daten = antwort.json()
    assert daten["vorlage"] == {
        "name": "Radweg Hauptstraße",
        "reference": "V/2026/12",
        "paperType": "Beschlussvorlage",
        "url": reverse("work:ris_paper_detail", kwargs={"org_slug": org.slug, "paper_id": weg["vorlage"].pk}),
    }
    assert daten["stand"]
    assert daten["eingebracht"] == {"datum": "01.09.2026", "art": "Beschlussvorlage"}
    vorberatung, entscheidung = daten["stationen"]
    assert vorberatung["gremium"] == "Ausschuss für Umwelt"
    assert vorberatung["zustand"] == "latest" and vorberatung["zustandText"] == "zuletzt beraten"
    assert vorberatung["ergebnis"] == "zugestimmt"
    assert vorberatung["detail"] == "TOP 4, Vorberatung"
    assert vorberatung["hier"] is False and vorberatung["entscheidet"] is False
    assert vorberatung["vorbereitungUrl"] == (
        f"/work/{org.slug}/meetings/{weg['ausschuss'].id}/prepare/#top-{weg['top_ausschuss'].id}"
    )
    position = cast(dict[str, Any], vorberatung["position"])
    assert position["code"] == "for" and position["endgueltig"] is True
    assert position["label"] and position["begruendung"] == "Gut für den Radverkehr."
    # Die Station dieser Sitzung: gekennzeichnet, ohne Weg in die eigene Vorbereitung
    assert entscheidung["gremium"] == "Rat" and entscheidung["hier"] is True
    assert entscheidung["vorbereitungUrl"] == "" and entscheidung["entscheidet"] is True
    assert entscheidung["zustand"] == "upcoming" and entscheidung["position"] is None


def test_position_einer_anderen_organisation_bleibt_verborgen(org: Any, weg: dict[str, Any], make_member: Any) -> None:
    ich = make_member(org, RECHTE, email="verlauf@example.org")
    andere = cast(Any, OrganizationFactory)(name="Andere Fraktion", slug="andere-fraktion")
    andere.body = org.body
    andere.save(update_fields=["body"])
    _position(andere, weg["top_ausschuss"], "against", "Interne Begründung der anderen.")

    daten = angemeldet(ich.user).get(_url(org, weg["top_rat"])).json()

    assert [station["position"] for station in daten["stationen"]] == [None, None]
    assert "Interne Begründung" not in str(daten)


def test_top_ohne_vorlage_hat_keinen_verlauf(org: Any, weg: dict[str, Any], make_member: Any) -> None:
    ich = make_member(org, RECHTE, email="verlauf@example.org")

    daten = angemeldet(ich.user).get(_url(org, weg["ohne_vorlage"])).json()

    assert daten == {"vorlage": None, "stand": "", "eingebracht": None, "stationen": []}


def test_ohne_recht_zum_vorbereiten_kein_verlauf(org: Any, weg: dict[str, Any], make_member: Any) -> None:
    ich = make_member(org, ["meetings.view"], email="lesen@example.org")

    antwort = angemeldet(ich.user).get(_url(org, weg["top_rat"]))

    assert antwort.status_code in (302, 403)
    assert "Radweg Hauptstraße" not in antwort.content.decode()


def test_fremde_sitzung_404(org: Any, weg: dict[str, Any], make_member: Any) -> None:
    andere = cast(Any, OrganizationFactory)(name="Andere Fraktion", slug="andere-fraktion")
    _koerperschaft(andere, "b")
    fremd = make_member(andere, RECHTE, email="fremd@example.org")

    antwort = angemeldet(fremd.user).get(_url(andere, weg["top_rat"]))

    assert antwort.status_code == 404
