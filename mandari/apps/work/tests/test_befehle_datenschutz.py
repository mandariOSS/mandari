# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Daten und Datenschutz der Person als Befehle (Issue #1590): Export anstoßen und löschen, Organisation verlassen.

Jeder Befehl aus ``apps/work/befehle/datenschutz.py`` auf beiden Wegen: über Profil › Daten & Datenschutz (und die
Auslauf-Seite) und über ``POST /api/mandari/v1/work/<organisation>/befehle/<befehl>/v1``. Dazu: laufender Export als
Hinweis (409), Exporte anderer sind 404, falsches Passwort und Eigentümer mit dem Satz der Seite, der Export im Auslauf
ohne Rechte und dass im Auslauf sonst kein Befehl geht. Das Passwort steht nie lesbar im Idempotenzspeicher.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.urls import reverse

from apps.events.models import IdempotencyKey
from apps.tenants.models import Membership
from apps.work import befehle
from apps.work.befehle import datenschutz, profil
from apps.work.organization import auslauf
from apps.work.organization.models import DataExport

from .befehlshilfen import angemeldet, api, ist_freigegebene_fachfunktion, meldungen, protokoll

pytestmark = pytest.mark.django_db

PASSWORT = "Sicheres-Passwort-123"


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def mitglied(org: Any, make_member: Any) -> Any:
    member = make_member(org, ["dashboard.view"], email="m@example.org")
    member.user.set_password(PASSWORT)
    member.user.save(update_fields=["password"])
    return member


@pytest.fixture
def admin(org: Any, make_member: Any) -> Any:
    verwaltung = make_member(org, [], email="admin@example.org", is_admin=True)
    org.owner = verwaltung.user
    org.save(update_fields=["owner"])
    return verwaltung


def _daten(user: Any, org: Any, **daten: Any) -> Any:
    return angemeldet(user).post(reverse("work:profile_data", kwargs={"org_slug": org.slug}), daten)


def test_alle_befehle_sind_freigegeben() -> None:
    for name, fachfunktion in (
        (datenschutz.EXPORT, datenschutz.export),
        (datenschutz.EXPORT_LOESCHEN, datenschutz.export_loeschen),
        (datenschutz.AUSTRETEN, datenschutz.austreten),
    ):
        assert ist_freigegebene_fachfunktion(name, fachfunktion), name


class TestExport:
    def test_ueber_die_seite_und_laufender_export_als_hinweis(self, org: Any, mitglied: Any) -> None:
        antwort = _daten(mitglied.user, org, action="export_data", format="pdf")
        assert meldungen(antwort) == ["Ihr Datenexport wird erstellt. Sie können die Datei in Kürze herunterladen."]
        export = DataExport.objects.get(membership=mitglied)
        assert export.export_format == "pdf"

        DataExport.objects.filter(pk=export.pk).update(status="pending")
        laeuft = _daten(mitglied.user, org, action="export_data")
        assert [(m.level_tag, str(m)) for m in laeuft.wsgi_request._messages] == [
            ("info", "Es läuft bereits ein Export. Bitte warten Sie, bis dieser abgeschlossen ist.")
        ]
        problem = api(mitglied.user, org, datenschutz.EXPORT, {"format": "json"})
        assert (problem.status_code, problem.json()["type"].rsplit("/", 1)[-1]) == (409, datenschutz.EXPORT_LAEUFT)

    def test_ueber_die_schnittstelle(self, org: Any, mitglied: Any) -> None:
        antwort = api(mitglied.user, org, datenschutz.EXPORT, {})
        assert antwort.status_code == 201, antwort.content
        export = DataExport.objects.get(pk=antwort.json()["aggregate_id"])
        assert (export.membership_id, export.export_format, antwort.json()["data"]) == (
            mitglied.pk,
            "json",
            {"format": "json"},
        )

    def test_unbekanntes_format_422(self, org: Any, mitglied: Any) -> None:
        assert api(mitglied.user, org, datenschutz.EXPORT, {"format": "xlsx"}).status_code == 422

    def test_loeschen_beide_wege_und_fremder_export_404(self, org: Any, mitglied: Any, make_member: Any) -> None:
        eigener = DataExport.objects.create(organization=org, membership=mitglied, status="completed")
        weg = angemeldet(mitglied.user).post(
            reverse("work:export_delete", kwargs={"org_slug": org.slug, "export_id": eigener.pk}),
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        assert weg.json() == {"ok": True}
        assert not DataExport.objects.filter(pk=eigener.pk).exists()

        anderer = make_member(org, ["dashboard.view"], email="a@example.org")
        fremder = DataExport.objects.create(organization=org, membership=anderer, status="completed")
        problem = api(mitglied.user, org, datenschutz.EXPORT_LOESCHEN, {"data_export": str(fremder.pk)})
        assert (problem.status_code, problem.json()["detail"]) == (404, datenschutz.EXPORT_UNBEKANNT)
        assert api(anderer.user, org, datenschutz.EXPORT_LOESCHEN, {"data_export": str(fremder.pk)}).status_code == 201
        assert not DataExport.objects.exists()

    def test_im_auslauf_nur_der_export(self, org: Any, mitglied: Any, admin: Any) -> None:
        auslauf.schedule_member_deletion(org, mitglied, admin.user)

        seite = angemeldet(mitglied.user).post(
            reverse("work:membership_expiry", kwargs={"org_slug": org.slug}), {"format": "json"}
        )
        assert meldungen(seite) == ["Ihr Datenexport wird erstellt. Sie können ihn gleich hier herunterladen."]
        assert DataExport.objects.filter(membership=mitglied).count() == 1

        DataExport.objects.all().delete()
        assert api(mitglied.user, org, datenschutz.EXPORT, {}).status_code == 201
        problem = api(mitglied.user, org, profil.SICHTBARKEIT, {"show_email": False})
        assert (problem.status_code, problem.json()["detail"]) == (403, befehle.KEIN_ZUGANG)


class TestOrganisationVerlassen:
    def test_ueber_die_seite(self, org: Any, mitglied: Any, admin: Any) -> None:
        antwort = _daten(mitglied.user, org, action="request_deletion", password=PASSWORT)

        assert antwort["Location"] == reverse("work:dashboard", kwargs={"org_slug": org.slug})
        assert meldungen(antwort) == [
            "Ihre Mitgliedschaft wurde deaktiviert. Kontaktieren Sie den Support für eine vollständige Kontolöschung."
        ]
        assert Membership.objects.get(pk=mitglied.pk).is_active is False
        assert protokoll(org, mitglied, "update").changes == {"ausgetreten": True, "weg": "oberflaeche"}

    def test_falsches_passwort_und_eigentuemer_mit_dem_satz_der_seite(
        self, org: Any, mitglied: Any, admin: Any
    ) -> None:
        falsch = _daten(mitglied.user, org, action="request_deletion", password="falsch")
        assert meldungen(falsch) == ["Falsches Passwort."]
        assert Membership.objects.get(pk=mitglied.pk).is_active is True

        problem = api(admin.user, org, datenschutz.AUSTRETEN, {"password": "egal"})
        assert problem.status_code == 422
        assert problem.json()["detail"].startswith("Als Eigentümer müssen Sie zuerst die Eigentümerschaft übertragen")

    def test_ueber_die_schnittstelle_ohne_lesbares_passwort(self, org: Any, mitglied: Any, admin: Any) -> None:
        antwort = api(mitglied.user, org, datenschutz.AUSTRETEN, {"password": PASSWORT})
        assert antwort.status_code == 201, antwort.content
        assert Membership.objects.get(pk=mitglied.pk).is_active is False
        for eintrag in IdempotencyKey.objects.all():
            assert PASSWORT not in str(eintrag.response) and PASSWORT not in eintrag.request_hash

    def test_ohne_passwort_422(self, org: Any, mitglied: Any) -> None:
        assert api(mitglied.user, org, datenschutz.AUSTRETEN, {}).status_code == 422
