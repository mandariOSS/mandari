# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rat und Verwaltung als Befehle (Issue #1590): Koalition, Verwaltungskontakte und Ratsfraktionen.

Jeder Befehl aus ``apps/work/befehle/rat_verwaltung.py`` auf beiden Wegen: über die Seiten der Ratsfraktionen und der
Verwaltungskontakte und über ``POST /api/mandari/v1/work/<organisation>/befehle/<befehl>/v1``. Dazu fehlendes Recht,
Objekte einer anderen Organisation (404), ungültiger Inhalt und die Regeln der Dienste mit ihrem Satz.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.urls import reverse

from apps.common.tests.factories import OrganizationFactory
from apps.tenants.models import AdministrationContact, CouncilParty, Organization
from apps.work import befehle
from apps.work.befehle import rat_verwaltung

from .befehlshilfen import angemeldet, api, ist_freigegebene_fachfunktion, meldungen, mit_token, protokoll

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def verwaltung(org: Any, make_member: Any) -> Any:
    return make_member(org, ["dashboard.view", "organization.view", "organization.edit"], email="v@example.org")


@pytest.fixture
def andere() -> Any:
    return OrganizationFactory(name="Andere", slug="andere")  # type: ignore[no-untyped-call]


def _seite(user: Any, org: Any, **daten: Any) -> Any:
    return angemeldet(user).post(reverse("work:council_parties", kwargs={"org_slug": org.slug}), daten)


def _kontakte(user: Any, org: Any, **daten: Any) -> Any:
    return angemeldet(user).post(reverse("work:organization_admin_contacts", kwargs={"org_slug": org.slug}), daten)


def test_alle_befehle_sind_freigegeben() -> None:
    for name, fachfunktion in (
        (rat_verwaltung.KOALITION, rat_verwaltung.koalition),
        (rat_verwaltung.KONTAKT_ANLEGEN, rat_verwaltung.kontakt_anlegen),
        (rat_verwaltung.KONTAKT_LOESCHEN, rat_verwaltung.kontakt_loeschen),
        (rat_verwaltung.FRAKTION_ANLEGEN, rat_verwaltung.fraktion_anlegen),
        (rat_verwaltung.FRAKTION_AENDERN, rat_verwaltung.fraktion_aendern),
        (rat_verwaltung.FRAKTION_LOESCHEN, rat_verwaltung.fraktion_loeschen),
    ):
        assert ist_freigegebene_fachfunktion(name, fachfunktion), name


class TestKoalition:
    def test_beide_wege(self, org: Any, verwaltung: Any) -> None:
        antwort = _seite(verwaltung.user, org, action="update_coalition", coalition_name=" Ampel ")
        assert meldungen(antwort) == ["Koalitionsname gespeichert."]
        assert Organization.objects.get(pk=org.pk).coalition_name == "Ampel"

        assert api(verwaltung.user, org, rat_verwaltung.KOALITION, {"coalition_name": ""}).status_code == 201
        assert Organization.objects.get(pk=org.pk).coalition_name == ""

    def test_ohne_recht_403(self, org: Any, make_member: Any) -> None:
        leser = make_member(org, ["dashboard.view", "organization.view"], email="l@example.org")
        problem = api(leser.user, org, rat_verwaltung.KOALITION, {"coalition_name": "Ampel"})
        assert (problem.status_code, problem.json()["detail"]) == (403, befehle.KEIN_RECHT)


class TestVerwaltungskontakte:
    def test_anlegen_und_entfernen_ueber_beide_seiten(self, org: Any, verwaltung: Any) -> None:
        antwort = _seite(
            verwaltung.user, org, action="add_admin_contact", contact_label="Ratsbüro", contact_email="rb@example.org"
        )
        assert meldungen(antwort) == ["Kontakt 'Ratsbüro' hinzugefügt."]
        kontakt = AdministrationContact.objects.get(organization=org)
        assert protokoll(org, kontakt, "create").changes == {"weg": "oberflaeche"}

        weg = _kontakte(verwaltung.user, org, action="delete_admin_contact", contact_id=str(kontakt.pk))
        assert weg["Location"] == reverse("work:organization_admin_contacts", kwargs={"org_slug": org.slug})
        assert meldungen(weg) == ["Kontakt entfernt."]
        assert not AdministrationContact.objects.exists()

    def test_ueber_die_schnittstelle(self, org: Any, verwaltung: Any) -> None:
        antwort = api(
            verwaltung.user, org, rat_verwaltung.KONTAKT_ANLEGEN, {"label": "OB-Büro", "email": "ob@example.org"}
        )
        assert antwort.status_code == 201, antwort.content
        kontakt = AdministrationContact.objects.get(pk=antwort.json()["aggregate_id"])
        assert (kontakt.organization_id, kontakt.label) == (org.pk, "OB-Büro")

        weg = api(verwaltung.user, org, rat_verwaltung.KONTAKT_LOESCHEN, {"administration_contact": str(kontakt.pk)})
        assert weg.status_code == 201
        assert not AdministrationContact.objects.exists()

    def test_leere_angaben_mit_dem_satz_der_seite(self, org: Any, verwaltung: Any) -> None:
        antwort = _seite(verwaltung.user, org, action="add_admin_contact", contact_label="", contact_email="")
        assert meldungen(antwort) == ["Bezeichnung und E-Mail sind erforderlich."]
        problem = api(verwaltung.user, org, rat_verwaltung.KONTAKT_ANLEGEN, {"label": "Ratsbüro", "email": ""})
        assert (problem.status_code, problem.json()["detail"]) == (422, "Bezeichnung und E-Mail sind erforderlich.")
        assert api(verwaltung.user, org, rat_verwaltung.KONTAKT_ANLEGEN, {"label": "x"}).status_code == 422

    def test_kontakt_einer_anderen_organisation_404(self, org: Any, verwaltung: Any, andere: Any) -> None:
        fremder = AdministrationContact.objects.create(organization=andere, label="Fremd", email="f@example.org")
        problem = api(
            verwaltung.user, org, rat_verwaltung.KONTAKT_LOESCHEN, {"administration_contact": str(fremder.pk)}
        )
        assert (problem.status_code, problem.json()["detail"]) == (404, rat_verwaltung.KONTAKT_UNBEKANNT)
        assert AdministrationContact.objects.filter(pk=fremder.pk).exists()


class TestRatsfraktionen:
    def test_anlegen_aendern_loeschen_ueber_die_seite(self, org: Any, verwaltung: Any) -> None:
        angelegt = _seite(
            verwaltung.user,
            org,
            action="add_party",
            name="Fraktion Grün",
            short_name="GRÜNE",
            color="#16a34a",
            is_coalition_member="on",
            coalition_order="2",
        )
        assert meldungen(angelegt) == ["Fraktion 'Fraktion Grün' hinzugefügt."]
        fraktion = CouncilParty.objects.get(organization=org)
        assert (fraktion.short_name, fraktion.is_coalition_member, fraktion.coalition_order) == ("GRÜNE", True, 2)

        geaendert = _seite(
            verwaltung.user,
            org,
            action="update_party",
            party_id=str(fraktion.pk),
            name="Grüne",
            short_name="GRÜNE",
            color="#16a34a",
        )
        assert meldungen(geaendert) == ["Fraktion 'Grüne' aktualisiert."]
        fraktion.refresh_from_db()
        assert (fraktion.name, fraktion.is_coalition_member, fraktion.is_active) == ("Grüne", False, False)
        assert protokoll(org, fraktion, "update").changes == {"koalition": False, "aktiv": False, "weg": "oberflaeche"}

        geloescht = _seite(verwaltung.user, org, action="delete_party", party_id=str(fraktion.pk))
        assert meldungen(geloescht) == ["Fraktion 'Grüne' gelöscht."]
        assert not CouncilParty.objects.exists()

    def test_ueber_die_schnittstelle_nur_genannte_felder(self, org: Any, verwaltung: Any) -> None:
        antwort = api(
            verwaltung.user,
            org,
            rat_verwaltung.FRAKTION_ANLEGEN,
            {"name": "SPD-Fraktion", "short_name": "SPD", "contact_name": "Mia Muster"},
        )
        assert antwort.status_code == 201, antwort.content
        fraktion = CouncilParty.objects.get(pk=antwort.json()["aggregate_id"])
        assert (fraktion.color, fraktion.contact_name) == ("#6b7280", "Mia Muster")

        geaendert = api(
            verwaltung.user,
            org,
            rat_verwaltung.FRAKTION_AENDERN,
            {"council_party": str(fraktion.pk), "color": "#ff0000"},
        )
        assert geaendert.status_code == 201
        fraktion.refresh_from_db()
        assert (fraktion.name, fraktion.color, fraktion.contact_name) == ("SPD-Fraktion", "#ff0000", "Mia Muster")

        assert (
            api(verwaltung.user, org, rat_verwaltung.FRAKTION_LOESCHEN, {"council_party": str(fraktion.pk)}).status_code
            == 201
        )
        assert not CouncilParty.objects.exists()

    def test_doppelter_kurzname_mit_dem_satz_der_seite(self, org: Any, verwaltung: Any) -> None:
        CouncilParty.objects.create(organization=org, name="SPD", short_name="SPD")
        antwort = _seite(verwaltung.user, org, action="add_party", name="Andere", short_name="SPD")
        assert meldungen(antwort) == ["Kurzname 'SPD' existiert bereits."]
        problem = api(verwaltung.user, org, rat_verwaltung.FRAKTION_ANLEGEN, {"name": "Andere", "short_name": "SPD"})
        assert (problem.status_code, problem.json()["detail"]) == (422, "Kurzname 'SPD' existiert bereits.")

    def test_zu_langer_kurzname_422(self, org: Any, verwaltung: Any) -> None:
        problem = api(verwaltung.user, org, rat_verwaltung.FRAKTION_ANLEGEN, {"name": "X", "short_name": "Y" * 21})
        assert problem.status_code == 422
        assert problem.json()["errors"][0]["pointer"] == "/short_name"

    def test_fraktion_einer_anderen_organisation_404(self, org: Any, verwaltung: Any, andere: Any) -> None:
        fremde = CouncilParty.objects.create(organization=andere, name="Fremd", short_name="F")
        for name, inhalt in (
            (rat_verwaltung.FRAKTION_AENDERN, {"council_party": str(fremde.pk), "name": "Gekapert"}),
            (rat_verwaltung.FRAKTION_LOESCHEN, {"council_party": str(fremde.pk)}),
        ):
            problem = api(verwaltung.user, org, name, inhalt)
            assert (problem.status_code, problem.json()["detail"]) == (404, rat_verwaltung.FRAKTION_UNBEKANNT)
        fremde.refresh_from_db()
        assert fremde.name == "Fremd"

    def test_mit_access_token(self, org: Any, verwaltung: Any) -> None:
        antwort, client_id = mit_token(
            verwaltung.user, org, rat_verwaltung.FRAKTION_ANLEGEN, {"name": "FDP", "short_name": "FDP"}
        )
        assert antwort.status_code == 201, antwort.content
        fraktion = CouncilParty.objects.get(organization=org)
        assert protokoll(org, fraktion, "create").changes == {
            "koalition": False,
            "weg": "schnittstelle",
            "anwendung": client_id,
        }
