# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Stammdaten der Organisation als Befehle (Issue #1590): Einstellungen › Allgemein.

Jeder Befehl aus ``apps/work/befehle/stammdaten.py`` auf beiden Wegen: über die Seite (``work:organization``) und über
``POST /api/mandari/v1/work/<organisation>/befehle/<befehl>/v1``, das Logo auch als Anlage über ``multipart/form-data``.
Dazu die Ablehnungen: fehlendes Recht (403 mit dem Satz der Seite), fremde Organisation, ungültiger Inhalt (422) und
die Regeln der Dienste (422 ``unzulaessig``), der Weg mit Access-Token und das Änderungsprotokoll.
"""

from __future__ import annotations

import base64
import json
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.common.tests.factories import OrganizationFactory
from apps.tenants.models import Organization, PartyGroup
from apps.work import befehle
from apps.work.befehle import stammdaten
from apps.work.faction.models import FactionAuditLog

from .befehlshilfen import angemeldet, api, ist_freigegebene_fachfunktion, meldungen, mit_token

pytestmark = pytest.mark.django_db

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def verwaltung(org: Any, make_member: Any) -> Any:
    return make_member(org, ["dashboard.view", "organization.view", "organization.edit"], email="v@example.org")


@pytest.fixture
def leser(org: Any, make_member: Any) -> Any:
    """Sieht die Einstellungen, darf sie aber nicht ändern."""
    return make_member(org, ["dashboard.view", "organization.view"], email="l@example.org")


def _seite(user: Any, org: Any, **daten: Any) -> Any:
    return angemeldet(user).post(reverse("work:organization", kwargs={"org_slug": org.slug}), daten)


def _eintraege(org: Any) -> list[FactionAuditLog]:
    return list(FactionAuditLog.objects.filter(organization=org, model_name="Organization").order_by("seq"))


def _org(org: Any) -> Organization:
    return Organization.objects.get(pk=org.pk)


def test_alle_befehle_sind_freigegeben() -> None:
    for name, fachfunktion in (
        (stammdaten.ALLGEMEIN, stammdaten.allgemein),
        (stammdaten.KONTAKT, stammdaten.kontakt),
        (stammdaten.PARTEIEN, stammdaten.parteien),
        (stammdaten.SICHERHEIT, stammdaten.sicherheit),
    ):
        assert ist_freigegebene_fachfunktion(name, fachfunktion), name


class TestAllgemein:
    def test_ueber_die_seite_mit_logo(self, org: Any, verwaltung: Any) -> None:
        antwort = _seite(
            verwaltung.user,
            org,
            action="update_general",
            name=" Fraktion Neu ",
            description="Ratsfraktion",
            primary_color="#112233",
            logo=SimpleUploadedFile("logo.png", PNG, content_type="image/png"),
        )

        assert antwort.status_code == 302
        assert meldungen(antwort) == ["Organisationseinstellungen gespeichert."]
        neu = _org(org)
        assert (neu.name, neu.description, neu.primary_color) == ("Fraktion Neu", "Ratsfraktion", "#112233")
        assert neu.logo
        eintrag = _eintraege(org)[-1]
        assert eintrag.membership_id == verwaltung.pk
        assert eintrag.changes == {"bereich": "allgemein", "logo": True, "weg": "oberflaeche"}

    def test_ueber_die_schnittstelle_nur_genannte_felder(self, org: Any, verwaltung: Any) -> None:
        org.description = "Bleibt"
        org.save(update_fields=["description"])

        antwort = api(verwaltung.user, org, stammdaten.ALLGEMEIN, {"name": "Neuer Name"})

        assert antwort.status_code == 201, antwort.content
        assert antwort.json()["reference"] == str(org.pk)
        assert (_org(org).name, _org(org).description) == ("Neuer Name", "Bleibt")

    def test_logo_als_anlage_ueber_multipart(self, org: Any, verwaltung: Any) -> None:
        import hashlib

        inhalt = {"logo": {"name": "logo.png", "size": len(PNG), "sha256": hashlib.sha256(PNG).hexdigest()}}
        antwort = angemeldet(verwaltung.user).post(
            f"/api/mandari/v1/work/{org.slug}/befehle/{stammdaten.ALLGEMEIN}/v1",
            data={"body": json.dumps(inhalt), "attachment": SimpleUploadedFile("logo.png", PNG)},
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )

        assert antwort.status_code == 201, antwort.content
        assert _org(org).logo

    def test_logo_fehlt_422_am_feld(self, org: Any, verwaltung: Any) -> None:
        inhalt = {"logo": {"name": "logo.png", "size": 3, "sha256": "a" * 64}}
        antwort = api(verwaltung.user, org, stammdaten.ALLGEMEIN, inhalt)
        assert antwort.status_code == 422
        assert antwort.json()["errors"] == [{"pointer": "/logo", "detail": "Datei fehlt"}]

    def test_leerer_name_mit_dem_satz_der_seite(self, org: Any, verwaltung: Any) -> None:
        antwort = _seite(verwaltung.user, org, action="update_general", name="  ")
        assert meldungen(antwort) == ["Der Name darf nicht leer sein."]
        problem = api(verwaltung.user, org, stammdaten.ALLGEMEIN, {"name": ""})
        assert problem.status_code == 422
        assert problem.json()["detail"] == "Der Name darf nicht leer sein."
        assert _org(org).name == "Fraktion Test"

    def test_zu_langer_name_422(self, org: Any, verwaltung: Any) -> None:
        antwort = api(verwaltung.user, org, stammdaten.ALLGEMEIN, {"name": "x" * 201})
        assert antwort.status_code == 422
        assert antwort.json()["errors"][0]["pointer"] == "/name"

    def test_ohne_recht_bearbeiten_der_satz_der_seite(self, org: Any, leser: Any) -> None:
        antwort = _seite(leser.user, org, action="update_general", name="Gekapert")
        assert antwort["Location"] == reverse("work:organization", kwargs={"org_slug": org.slug})
        assert meldungen(antwort) == [stammdaten.KEIN_BEARBEITEN]
        problem = api(leser.user, org, stammdaten.ALLGEMEIN, {"name": "Gekapert"})
        assert problem.status_code == 403
        assert problem.json()["detail"] == stammdaten.KEIN_BEARBEITEN
        assert _org(org).name == "Fraktion Test"

    def test_ohne_recht_auf_die_seite_403(self, org: Any, make_member: Any) -> None:
        ohne = make_member(org, ["dashboard.view"], email="o@example.org")
        problem = api(ohne.user, org, stammdaten.ALLGEMEIN, {"name": "Gekapert"})
        assert problem.status_code == 403
        assert problem.json()["detail"] == befehle.KEIN_RECHT

    def test_fremde_organisation_403(self, org: Any, make_member: Any) -> None:
        andere = OrganizationFactory(name="Andere", slug="andere")  # type: ignore[no-untyped-call]
        fremd = make_member(andere, [], email="f@example.org", is_admin=True)
        problem = api(fremd.user, org, stammdaten.ALLGEMEIN, {"name": "Gekapert"})
        assert problem.status_code == 403
        assert problem.json()["detail"] == befehle.KEIN_ZUGANG
        assert _org(org).name == "Fraktion Test"


class TestKontakt:
    def test_beide_wege(self, org: Any, verwaltung: Any) -> None:
        antwort = _seite(
            verwaltung.user,
            org,
            action="update_contact",
            contact_email="info@example.org",
            contact_phone="0251 1",
            website="https://example.org",
            address="Rathausplatz 1",
        )
        assert meldungen(antwort) == ["Kontaktdaten gespeichert."]
        assert (_org(org).contact_email, _org(org).address) == ("info@example.org", "Rathausplatz 1")

        assert api(verwaltung.user, org, stammdaten.KONTAKT, {"contact_phone": "0251 2"}).status_code == 201
        assert (_org(org).contact_phone, _org(org).contact_email) == ("0251 2", "info@example.org")

    def test_ungueltige_adresse_mit_dem_satz_der_seite(self, org: Any, verwaltung: Any) -> None:
        antwort = _seite(verwaltung.user, org, action="update_contact", contact_email="kaputt")
        assert meldungen(antwort) == ["Ungueltige E-Mail-Adresse."]
        problem = api(verwaltung.user, org, stammdaten.KONTAKT, {"website": "kein link"})
        assert (problem.status_code, problem.json()["detail"]) == (422, "Ungueltige Website-URL.")

    def test_mit_access_token(self, org: Any, verwaltung: Any) -> None:
        antwort, client_id = mit_token(verwaltung.user, org, stammdaten.KONTAKT, {"contact_phone": "0251 3"})
        assert antwort.status_code == 201, antwort.content
        assert _org(org).contact_phone == "0251 3"
        assert _eintraege(org)[-1].changes == {"bereich": "kontakt", "weg": "schnittstelle", "anwendung": client_id}


class TestParteienUndSicherheit:
    def test_parteien_aendert_die_organisation_nie_selbst(self, org: Any, verwaltung: Any) -> None:
        """Parteien legt nur die Plattform fest (mandari-Admin, ERP): weder Seite noch Schnittstelle ändern sie."""
        gruen = PartyGroup.objects.create(name="Grüne", slug="gruene")
        rot = PartyGroup.objects.create(name="Rote", slug="rote")
        org.parties.set([gruen])

        antwort = _seite(verwaltung.user, org, action="update_parties", parties=[str(rot.pk)], new_party="rote")
        assert "Parteizugehörigkeit gespeichert." not in meldungen(antwort)
        assert set(org.parties.all()) == {gruen}

        for inhalt in ({"parties": [str(rot.pk)]}, {"parties": [], "new_party": "Rote"}):
            problem = api(verwaltung.user, org, stammdaten.PARTEIEN, inhalt)
            assert (problem.status_code, problem.json()["detail"]) == (403, stammdaten.PARTEIEN_ZENTRAL)
        assert set(org.parties.all()) == {gruen}
        assert not [eintrag for eintrag in _eintraege(org) if eintrag.changes.get("bereich") == "parteien"]

    @pytest.mark.parametrize("neu", [True, False])
    def test_seite_zeigt_nur_die_eigenen_parteien(self, org: Any, verwaltung: Any, neu: bool) -> None:
        """Keine Auswahl, kein Namensfeld, keine anderen Parteien der Plattform; die eigenen nur lesend."""
        gruen = PartyGroup.objects.create(name="Grüne Vernetzung", slug="gruene-vernetzung")
        PartyGroup.objects.create(name="Fremde Partei", slug="fremde-partei", abbreviation="FREMD")
        org.parties.set([gruen])
        Organization.objects.filter(pk=org.pk).update(work_new_design=neu)

        adresse = reverse("work:organization", kwargs={"org_slug": org.slug})
        inhalt = angemeldet(verwaltung.user).get(adresse).content.decode()
        assert "Grüne Vernetzung" in inhalt
        assert "Fremde Partei" not in inhalt and "FREMD" not in inhalt
        assert 'name="new_party"' not in inhalt and 'name="parties"' not in inhalt
        assert 'value="update_parties"' not in inhalt

    def test_zwei_faktor_pflicht_beide_wege(self, org: Any, verwaltung: Any) -> None:
        antwort = _seite(verwaltung.user, org, action="update_security", require_2fa="on")
        assert meldungen(antwort) == ["Anmeldesicherheit gespeichert."]
        assert _org(org).require_2fa is True

        antwort = api(verwaltung.user, org, stammdaten.SICHERHEIT, {"require_2fa": False})
        assert antwort.status_code == 201
        assert antwort.json()["data"] == {"require_2fa": False}
        assert _org(org).require_2fa is False
        # Die Schnittstelle mit der Browser-Sitzung gilt als Oberfläche (hub.api.befehle)
        assert {"bereich": "sicherheit", "zwei_faktor_pflicht": False, "weg": "oberflaeche"} in [
            eintrag.changes for eintrag in _eintraege(org)
        ]

    def test_zwei_faktor_pflicht_ohne_angabe_422(self, org: Any, verwaltung: Any) -> None:
        assert api(verwaltung.user, org, stammdaten.SICHERHEIT, {}).status_code == 422
