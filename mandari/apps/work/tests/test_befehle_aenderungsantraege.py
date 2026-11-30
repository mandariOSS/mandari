# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Änderungsanträge als Befehle (Issue #1590): einreichen, zurückziehen, genehmigen, ablehnen.

Jeder Befehl aus ``apps/work/befehle/aenderungsantraege.py`` auf beiden Wegen: über Profil › Anträge und über
``POST /api/mandari/v1/work/<organisation>/befehle/<befehl>/v1``. Dazu: Entscheiden nur mit Recht (403), Anträge
anderer zurückziehen oder fremde entscheiden ist 404, die Rechteausweitung über den Antragsweg mit dem Satz der Seite,
ungültiger Inhalt und das Änderungsprotokoll ohne Begründung.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.urls import reverse

from apps.common.tests.factories import OrganizationFactory
from apps.tenants.models import Role
from apps.work.befehle import aenderungsantraege as antraege
from apps.work.organization.models import MemberChangeRequest

from .befehlshilfen import angemeldet, api, ist_freigegebene_fachfunktion, meldungen, mit_token, protokoll

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def mitglied(org: Any, make_member: Any) -> Any:
    return make_member(org, ["dashboard.view"], email="m@example.org")


@pytest.fixture
def admin(org: Any, make_member: Any) -> Any:
    return make_member(org, [], email="admin@example.org", is_admin=True)


@pytest.fixture
def pressesprecher(org: Any) -> Role:
    return Role.objects.create(organization=org, name="Presse")


def _seite(user: Any, org: Any, **daten: Any) -> Any:
    return angemeldet(user).post(reverse("work:profile_requests", kwargs={"org_slug": org.slug}), daten)


def _antrag(org: Any, mitglied: Any, role: Role) -> MemberChangeRequest:
    return MemberChangeRequest.objects.create(
        organization=org,
        requester=mitglied,
        request_type="role_change",
        request_data={"requested_roles": [str(role.pk)]},
        reason="Ich übernehme die Pressearbeit.",
    )


def test_alle_befehle_sind_freigegeben() -> None:
    for name, fachfunktion in (
        (antraege.EINREICHEN, antraege.einreichen),
        (antraege.ZURUECKZIEHEN, antraege.zurueckziehen),
        (antraege.GENEHMIGEN, antraege.genehmigen),
        (antraege.ABLEHNEN, antraege.ablehnen),
    ):
        assert ist_freigegebene_fachfunktion(name, fachfunktion), name


class TestEinreichenUndZurueckziehen:
    def test_ueber_die_seite(self, org: Any, mitglied: Any, admin: Any, pressesprecher: Role) -> None:
        antwort = _seite(
            mitglied.user,
            org,
            action="submit_request",
            request_type="role_change",
            requested_roles=[str(pressesprecher.pk)],
            reason=" Ich übernehme die Pressearbeit. ",
        )
        assert meldungen(antwort) == ["Antrag eingereicht."]
        antrag = MemberChangeRequest.objects.get(requester=mitglied)
        assert (antrag.reason, antrag.request_data) == (
            "Ich übernehme die Pressearbeit.",
            {"requested_roles": [str(pressesprecher.pk)]},
        )
        assert protokoll(org, antrag, "create").changes == {"art": "role_change", "weg": "oberflaeche"}

        zurueck = _seite(mitglied.user, org, action="withdraw_request", request_id=str(antrag.pk))
        assert meldungen(zurueck) == ["Antrag zurückgezogen."]
        antrag.refresh_from_db()
        assert antrag.status == "withdrawn"

    def test_ueber_die_schnittstelle(self, org: Any, mitglied: Any, pressesprecher: Role) -> None:
        antwort = api(
            mitglied.user,
            org,
            antraege.EINREICHEN,
            {"request_type": "permission_request", "reason": "Für die Pressearbeit", "permissions": ["motions.view"]},
        )
        assert antwort.status_code == 201, antwort.content
        antrag = MemberChangeRequest.objects.get(pk=antwort.json()["aggregate_id"])
        assert antrag.request_data == {"requested_permissions": ["motions.view"]}
        assert antwort.json()["data"] == {"status": "pending"}

        zurueck = api(mitglied.user, org, antraege.ZURUECKZIEHEN, {"change_request": str(antrag.pk)})
        assert zurueck.json()["data"] == {"status": "withdrawn"}

    def test_ohne_begruendung_mit_dem_satz_der_seite(self, org: Any, mitglied: Any) -> None:
        antwort = _seite(mitglied.user, org, action="submit_request", request_type="role_change")
        assert meldungen(antwort) == ["Antragstyp und Begründung sind erforderlich."]
        problem = api(mitglied.user, org, antraege.EINREICHEN, {"reason": "Bitte"})
        assert (problem.status_code, problem.json()["detail"]) == (422, "Antragstyp und Begründung sind erforderlich.")
        assert api(mitglied.user, org, antraege.EINREICHEN, {"request_type": "alles"}).status_code == 422
        assert not MemberChangeRequest.objects.exists()

    def test_antrag_anderer_nicht_zurueckziehen(
        self, org: Any, mitglied: Any, make_member: Any, pressesprecher: Role
    ) -> None:
        andere = make_member(org, ["dashboard.view"], email="a@example.org")
        antrag = _antrag(org, andere, pressesprecher)
        problem = api(mitglied.user, org, antraege.ZURUECKZIEHEN, {"change_request": str(antrag.pk)})
        assert (problem.status_code, problem.json()["detail"]) == (404, antraege.UNBEKANNT)
        assert _seite(mitglied.user, org, action="withdraw_request", request_id=str(antrag.pk)).status_code == 404


class TestEntscheiden:
    def test_genehmigen_ueber_die_seite(self, org: Any, mitglied: Any, admin: Any, pressesprecher: Role) -> None:
        antrag = _antrag(org, mitglied, pressesprecher)
        antwort = _seite(admin.user, org, action="approve_request", request_id=str(antrag.pk))

        assert meldungen(antwort) == ["Antrag genehmigt und Änderung angewendet."]
        assert set(mitglied.roles.all()) == {pressesprecher}
        antrag.refresh_from_db()
        assert (antrag.status, antrag.decided_by_id) == ("approved", admin.pk)
        assert protokoll(org, antrag, "update").changes == {
            "art": "role_change",
            "status": "approved",
            "weg": "oberflaeche",
        }

    def test_ablehnen_ueber_die_schnittstelle(self, org: Any, mitglied: Any, admin: Any, pressesprecher: Role) -> None:
        antrag = _antrag(org, mitglied, pressesprecher)
        antwort = api(
            admin.user, org, antraege.ABLEHNEN, {"change_request": str(antrag.pk), "comment": "Später besprechen"}
        )
        assert antwort.status_code == 201, antwort.content
        antrag.refresh_from_db()
        assert (antrag.status, antrag.decision_comment) == ("rejected", "Später besprechen")
        assert "Später" not in str(protokoll(org, antrag, "update").changes)

    def test_ablehnen_ueber_die_seite_und_genehmigen_ueber_die_schnittstelle(
        self, org: Any, mitglied: Any, admin: Any, pressesprecher: Role
    ) -> None:
        erster = _antrag(org, mitglied, pressesprecher)
        abgelehnt = _seite(admin.user, org, action="reject_request", request_id=str(erster.pk), decision_comment="")
        assert meldungen(abgelehnt) == ["Antrag abgelehnt."]

        zweiter = _antrag(org, mitglied, pressesprecher)
        assert api(admin.user, org, antraege.GENEHMIGEN, {"change_request": str(zweiter.pk)}).status_code == 201
        assert set(mitglied.roles.all()) == {pressesprecher}

    def test_ohne_recht_403(self, org: Any, mitglied: Any, make_member: Any, pressesprecher: Role) -> None:
        andere = make_member(org, ["dashboard.view"], email="a@example.org")
        antrag = _antrag(org, andere, pressesprecher)
        for name in (antraege.GENEHMIGEN, antraege.ABLEHNEN):
            problem = api(mitglied.user, org, name, {"change_request": str(antrag.pk)})
            assert (problem.status_code, problem.json()["detail"]) == (403, antraege.KEIN_RECHT)
        seite = _seite(mitglied.user, org, action="approve_request", request_id=str(antrag.pk))
        assert meldungen(seite) == [antraege.KEIN_RECHT]
        antrag.refresh_from_db()
        assert antrag.status == "pending"

    def test_rechteausweitung_mit_dem_satz_der_seite(
        self, org: Any, mitglied: Any, make_member: Any, pressesprecher: Role
    ) -> None:
        pruefer = make_member(org, ["dashboard.view", "members.edit"], email="p@example.org")
        antrag = MemberChangeRequest.objects.create(
            organization=org,
            requester=mitglied,
            request_type="permission_request",
            request_data={"requested_permissions": ["organization.edit"]},
            reason="Mehr Rechte",
        )
        problem = api(pruefer.user, org, antraege.GENEHMIGEN, {"change_request": str(antrag.pk)})
        assert problem.status_code == 422
        assert problem.json()["detail"].startswith("Diese Genehmigung ist Administratoren vorbehalten")

    def test_antrag_einer_anderen_organisation_404(self, org: Any, admin: Any, make_member: Any) -> None:
        andere = cast(Any, OrganizationFactory)(name="Andere", slug="andere")
        fremd = make_member(andere, ["dashboard.view"], email="f@example.org")
        rolle = Role.objects.create(organization=andere, name="Fremd")
        antrag = _antrag(andere, fremd, rolle)
        problem = api(admin.user, org, antraege.GENEHMIGEN, {"change_request": str(antrag.pk)})
        assert (problem.status_code, problem.json()["detail"]) == (404, antraege.UNBEKANNT)

    def test_mit_access_token(self, org: Any, mitglied: Any, admin: Any, pressesprecher: Role) -> None:
        antrag = _antrag(org, mitglied, pressesprecher)
        antwort, client_id = mit_token(admin.user, org, antraege.ABLEHNEN, {"change_request": str(antrag.pk)})
        assert antwort.status_code == 201, antwort.content
        assert protokoll(org, antrag, "update").changes["anwendung"] == client_id
