# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abfragen von Session für die Beschlusskontrolle in Work (``apps/session/abfragen.py``, Issue #538).

Mit ``RIS_DECISION_TRACKING=bestand`` liest Work die öffentlichen Beschlüsse aus dem RIS-Bestand; die internen Angaben
der Verwaltung (Zuständigkeit, Erledigungsvermerk, unveröffentlichter Stand) kommen nur hierüber. Geprüft wird die
Auswahl wie bisher in Work: nur öffentliche, entschiedene, nicht abgesetzte TOPs öffentlicher Sitzungen, nur von
aktiven Verwaltungen, die mit einer Kommune der Organisation verknüpft sind; das Ergebnis passt zum Vertrag.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, cast

import pytest
from django.utils import timezone

from apps.common.tests.factories import OrganizationFactory
from apps.session.models import SessionAgendaItem, SessionMeeting, SessionOrganization, SessionTenant
from hub.abfragen import abfragen
from hub.commands import CommandError
from hub.contracts import beschlussstand
from insight_core.models import OParlBody, OParlSource

pytestmark = pytest.mark.django_db

FRIST = date(2027, 3, 31)


def _kommune(name: str) -> OParlBody:
    quelle = OParlSource.objects.create(name=f"Quelle {name}", url=f"https://{uuid.uuid4().hex}.example/oparl")
    return OParlBody.objects.create(external_id=f"{quelle.url}/body/", source=quelle, name=name)


def _sitzung(tenant: SessionTenant, *, oeffentlich: bool = True) -> SessionMeeting:
    gremium = SessionOrganization.objects.create(
        tenant=tenant, name="Rat" if oeffentlich else "Hauptausschuss", organization_type="council"
    )
    return SessionMeeting.objects.create(
        tenant=tenant,
        name="Sitzung",
        organization=gremium,
        start=timezone.now() - timedelta(days=3),
        is_public=oeffentlich,
    )


def _top(sitzung: SessionMeeting, nummer: int, **werte: Any) -> SessionAgendaItem:
    daten: dict[str, Any] = {"meeting": sitzung, "name": f"Punkt {nummer}", "number": str(nummer), "order": nummer}
    return SessionAgendaItem.objects.create(**(daten | werte))


@dataclass
class Welt:
    fraktion: Any
    kommune: OParlBody
    beschlossen: SessionAgendaItem
    unveroeffentlicht: SessionAgendaItem
    abgelehnt: SessionAgendaItem
    verborgen: list[SessionAgendaItem]


@pytest.fixture
def welt() -> Welt:
    kommune = _kommune("Musterstadt")
    fraktion = cast(Any, OrganizationFactory)(body=kommune)
    tenant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt-beschluesse", oparl_body=kommune)
    sitzung = _sitzung(tenant)
    beschlossen = _top(
        sitzung,
        1,
        vote_result="approved",
        implementation_status="in_progress",
        implementation_deadline=FRIST,
        implementation_note="Vermerk der Verwaltung",
        implementation_recipient="Tiefbauamt",
        implementation_updated_at=timezone.now(),
    )
    unveroeffentlicht = _top(
        sitzung,
        2,
        vote_result="approved",
        implementation_status="open",
        implementation_public=False,
        implementation_recipient="Grünflächenamt",
    )
    abgelehnt = _top(sitzung, 3, vote_result="rejected")

    # Nie: nichtöffentlicher TOP, abgesetzter TOP, ohne Ergebnis, vertagt, nichtöffentliche Sitzung, fremde Kommune,
    # inaktive Verwaltung einer eigenen Kommune
    verborgen = [
        _top(sitzung, 4, vote_result="approved", is_public=False, implementation_recipient="Geheimamt"),
        _top(sitzung, 5, vote_result="approved", is_withdrawn=True),
        _top(sitzung, 6),
        _top(sitzung, 7, vote_result="deferred"),
        _top(_sitzung(tenant, oeffentlich=False), 1, vote_result="approved"),
    ]
    fremd = SessionTenant.objects.create(name="Nachbarstadt", slug="nachbarstadt-beschluesse", oparl_body=_kommune("N"))
    verborgen.append(_top(_sitzung(fremd), 1, vote_result="approved", implementation_recipient="Tiefbauamt"))
    zweite = _kommune("Zweite Kommune")
    fraktion.bodies.add(zweite)
    inaktiv = SessionTenant.objects.create(name="Alt", slug="alt-beschluesse", oparl_body=zweite, is_active=False)
    verborgen.append(_top(_sitzung(inaktiv), 1, vote_result="approved"))
    return Welt(fraktion, kommune, beschlossen, unveroeffentlicht, abgelehnt, verborgen)


def _staende(organization: Any, **parameter: Any) -> dict[str, Any]:
    daten: dict[str, Any] = abfragen(beschlussstand.STATES, {"organization": str(organization.pk), **parameter})
    assert beschlussstand.problems(beschlussstand.STATES, daten) == []
    return daten


def _angaben(organization: Any, items: list[SessionAgendaItem]) -> dict[str, Any]:
    daten: dict[str, Any] = abfragen(
        beschlussstand.DETAILS, {"organization": str(organization.pk), "items": [str(i.pk) for i in items]}
    )
    assert beschlussstand.problems(beschlussstand.DETAILS, daten) == []
    return daten


def _kennung(eintrag: dict[str, Any]) -> str:
    return str(eintrag["id"])


def test_staende_der_beschluesse(welt: Welt) -> None:
    daten = _staende(welt.fraktion)

    assert daten["version"] == beschlussstand.VERSION
    assert daten["bodies"] == [str(welt.kommune.pk)]
    erwartet: list[dict[str, Any]] = [
        {
            "id": str(welt.beschlossen.pk),
            "body": str(welt.kommune.pk),
            "status": "in_progress",
            "deadline": "2027-03-31",
        },
        # Auch ohne Veröffentlichung (Freigabe am Beschluss fehlt)
        {"id": str(welt.unveroeffentlicht.pk), "body": str(welt.kommune.pk), "status": "open", "deadline": None},
        {"id": str(welt.abgelehnt.pk), "body": str(welt.kommune.pk), "status": "open", "deadline": None},
    ]
    assert sorted(daten["items"], key=_kennung) == sorted(erwartet, key=_kennung)
    assert daten["matches"] == []


def test_suche_in_der_zustaendigkeit(welt: Welt) -> None:
    assert _staende(welt.fraktion, query="tiefbau")["matches"] == [str(welt.beschlossen.pk)]
    assert _staende(welt.fraktion, query="GRÜNFLÄCHEN")["matches"] == [str(welt.unveroeffentlicht.pk)]
    # Der nichtöffentliche TOP und die fremde Kommune bleiben auch in der Suche verborgen
    assert _staende(welt.fraktion, query="geheim")["matches"] == []


def test_angaben_nur_fuer_die_eigene_auswahl(welt: Welt) -> None:
    daten = _angaben(welt.fraktion, [welt.beschlossen, welt.unveroeffentlicht, welt.abgelehnt, *welt.verborgen])

    je_beschluss = {eintrag["id"]: eintrag for eintrag in daten["items"]}
    assert set(je_beschluss) == {str(welt.beschlossen.pk), str(welt.unveroeffentlicht.pk), str(welt.abgelehnt.pk)}
    eintrag = je_beschluss[str(welt.beschlossen.pk)]
    assert (eintrag["status"], eintrag["deadline"], eintrag["note"], eintrag["recipient"]) == (
        "in_progress",
        "2027-03-31",
        "Vermerk der Verwaltung",
        "Tiefbauamt",
    )
    assert eintrag["updated_at"] is not None and eintrag["body"] == str(welt.kommune.pk)
    assert je_beschluss[str(welt.unveroeffentlicht.pk)]["recipient"] == "Grünflächenamt"


def test_fremde_organisation_sieht_nichts(welt: Welt) -> None:
    fremd = cast(Any, OrganizationFactory)(body=_kommune("Andere Stadt"))

    assert _staende(fremd) == {"version": 1, "bodies": [], "items": [], "matches": []}
    assert _angaben(fremd, [welt.beschlossen, welt.unveroeffentlicht])["items"] == []
    assert _staende(cast(Any, OrganizationFactory)(), query="tiefbau")["items"] == []


@pytest.mark.parametrize(
    ("name", "parameter", "status"),
    [
        (beschlussstand.STATES, {"organization": str(uuid.uuid4())}, 404),
        (beschlussstand.STATES, {"organization": "keine-kennung"}, 422),
        (beschlussstand.STATES, {"query": "x" * (beschlussstand.MAX_QUERY_LENGTH + 1)}, 422),
        (beschlussstand.STATES, {"query": 5}, 422),
        (beschlussstand.DETAILS, {"items": "alle"}, 422),
        (beschlussstand.DETAILS, {"items": [str(uuid.uuid4())] * (beschlussstand.MAX_ITEMS + 1)}, 422),
    ],
    ids=["unbekannt", "kennung", "suchtext-zu-lang", "suchtext-kein-text", "keine-liste", "zu-viele"],
)
def test_ungueltige_abfragen(welt: Welt, name: str, parameter: dict[str, Any], status: int) -> None:
    with pytest.raises(CommandError) as fehler:
        abfragen(name, {"organization": str(welt.fraktion.pk), "items": []} | parameter)

    assert fehler.value.problem.status == status
