# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zugänge und Anwendungen der Organisation als Befehle (Issue #1590): öffentliche Fraktions-API, Verbindung zur
Verwaltung und eigene Anwendungen.

Jeder Befehl aus ``apps/work/befehle/schnittstelle.py`` auf beiden Wegen: über die Seiten (API, Verwaltung,
Anwendungen) und über ``POST /api/mandari/v1/work/<organisation>/befehle/<befehl>/v1`` mit der Browser-Sitzung. Dazu
fehlendes Recht, fremde Objekte, ungültiger Inhalt, die Regeln der Dienste und dass Anwendungen nicht über ein
Access-Token verwaltet werden. Secrets stehen nie in Quittung oder Idempotenzspeicher.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.urls import reverse

from apps.accounts.oidc import catalog, registration
from apps.accounts.oidc.models import OAuthApplication
from apps.accounts.tests import oidc_hilfen as h
from apps.common.tests.factories import OrganizationFactory
from apps.events.models import IdempotencyKey
from apps.session.models import SessionAPIToken, SessionTenant
from apps.work import befehle
from apps.work.befehle import schnittstelle
from apps.work.faction.models import FactionAuditLog, FactionPublicApiAccess
from apps.work.motions import ris_submission
from apps.work.organization import anwendungen
from hub.commands import channel

from .befehlshilfen import angemeldet, api, ist_freigegebene_fachfunktion, meldungen, mit_token

pytestmark = pytest.mark.django_db

SECRET = "Ab1" * 30


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def fraktion(org: Any, make_member: Any) -> Any:
    """Verwaltet die Fraktionssitzungen (API und Verbindung zur Verwaltung)."""
    return make_member(org, ["dashboard.view", "organization.view", "faction.manage"], email="f@example.org")


@pytest.fixture
def bearbeitung(org: Any, make_member: Any) -> Any:
    """Bearbeitet die Organisation (Anwendungen)."""
    return make_member(org, ["dashboard.view", "organization.view", "organization.edit"], email="b@example.org")


@pytest.fixture
def anbieter() -> Iterator[None]:
    with h.eingeschaltet():
        yield


def _seite(user: Any, ziel: str, org: Any, **daten: Any) -> Any:
    return angemeldet(user).post(reverse(ziel, kwargs={"org_slug": org.slug}), daten)


def test_alle_befehle_sind_freigegeben() -> None:
    for name, fachfunktion in (
        (schnittstelle.API_AENDERN, schnittstelle.api_aendern),
        (schnittstelle.API_TOKEN, schnittstelle.api_token),
        (schnittstelle.VERBINDEN, schnittstelle.verbinden),
        (schnittstelle.TRENNEN, schnittstelle.trennen),
        (schnittstelle.ANWENDUNG_ANLEGEN, schnittstelle.anwendung_anlegen),
        (schnittstelle.ANWENDUNG_SPERREN, schnittstelle.anwendung_sperren),
        (schnittstelle.ANWENDUNG_ENTSPERREN, schnittstelle.anwendung_entsperren),
        (schnittstelle.ANWENDUNG_SECRET, schnittstelle.anwendung_secret),
        (schnittstelle.ANWENDUNG_LOESCHEN, schnittstelle.anwendung_loeschen),
    ):
        assert ist_freigegebene_fachfunktion(name, fachfunktion), name


# =============================================================================
# Öffentliche Fraktions-API
# =============================================================================


class TestFraktionsApi:
    def test_speichern_ueber_die_seite(self, org: Any, fraktion: Any) -> None:
        antwort = _seite(
            fraktion.user,
            "work:organization_api_settings",
            org,
            section="api_save",
            api_enabled="on",
            api_show_agenda="on",
            api_past_days="30",
            api_future_days="kaputt",
            api_cache_seconds="600",
            api_allowed_origins="https://a.example.org, ftp://nein\nhttps://b.example.org/",
        )

        assert meldungen(antwort) == ["API-Einstellungen gespeichert."]
        zugang = FactionPublicApiAccess.for_organization(org)
        assert (zugang.is_enabled, zugang.show_agenda, zugang.show_location) == (True, True, False)
        assert (zugang.past_days, zugang.future_days, zugang.cache_seconds) == (30, 365, 600)
        assert zugang.allowed_origins == "https://a.example.org, https://b.example.org"
        eintrag = FactionAuditLog.objects.get(organization=org, action="api_settings_changed")
        assert eintrag.membership_id == fraktion.pk

    def test_ueber_die_schnittstelle_nur_genannte_felder(self, org: Any, fraktion: Any) -> None:
        zugang = FactionPublicApiAccess.for_organization(org)
        zugang.show_location = True
        zugang.save(update_fields=["show_location"])

        antwort = api(fraktion.user, org, schnittstelle.API_AENDERN, {"future_days": 30})

        assert antwort.status_code == 201, antwort.content
        assert antwort.json()["data"] == {"is_enabled": False}
        zugang.refresh_from_db()
        assert (zugang.future_days, zugang.show_location, zugang.is_enabled) == (30, True, False)

    def test_grenzen_422(self, org: Any, fraktion: Any) -> None:
        problem = api(fraktion.user, org, schnittstelle.API_AENDERN, {"past_days": 5000})
        assert problem.status_code == 422
        assert problem.json()["errors"][0]["pointer"] == "/past_days"

    def test_token_erneuern_beide_wege(self, org: Any, fraktion: Any) -> None:
        alt = FactionPublicApiAccess.for_organization(org).token
        antwort = _seite(fraktion.user, "work:organization_api_settings", org, section="api_regenerate")
        assert meldungen(antwort)[0].startswith("API-Token erneuert.")
        mitte = FactionPublicApiAccess.for_organization(org).token
        assert mitte != alt

        quittung = api(fraktion.user, org, schnittstelle.API_TOKEN, {})
        assert quittung.status_code == 201
        neu = FactionPublicApiAccess.for_organization(org).token
        assert neu != mitte and neu not in quittung.content.decode()

    def test_ohne_recht_403(self, org: Any, bearbeitung: Any) -> None:
        problem = api(bearbeitung.user, org, schnittstelle.API_TOKEN, {})
        assert (problem.status_code, problem.json()["detail"]) == (403, befehle.KEIN_RECHT)

    def test_nicht_ueber_ein_access_token(self, org: Any, fraktion: Any) -> None:
        """Den Zugang zur öffentlichen API schaltet nur die Person selbst, nie eine Anwendung (#1206)."""
        antwort, _client_id = mit_token(fraktion.user, org, schnittstelle.API_AENDERN, {"is_enabled": True})
        assert (antwort.status_code, antwort.json()["detail"]) == (403, channel.NUR_PERSON_MELDUNG)
        assert not FactionPublicApiAccess.for_organization(org).is_enabled


# =============================================================================
# Verbindung zur Verwaltung
# =============================================================================


def _verbindung(org: Any) -> Any:
    return cast(Any, ris_submission).get_connection(org)


@pytest.fixture
def einreichungs_token() -> str:
    verwaltung = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")
    _token, roh = SessionAPIToken.create_token(verwaltung, "Fraktion Test", can_submit_applications=True)
    return str(roh)


class TestVerbindungZurVerwaltung:
    def test_verbinden_und_trennen_ueber_die_seite(self, org: Any, fraktion: Any, einreichungs_token: str) -> None:
        verbunden = _seite(fraktion.user, "work:organization_ris_settings", org, token=einreichungs_token)
        assert meldungen(verbunden) == ["Verbunden mit Stadt Musterstadt. Anträge können jetzt eingereicht werden."]
        verbindung = _verbindung(org)
        assert verbindung is not None and verbindung.connected_by_id == fraktion.pk

        getrennt = _seite(fraktion.user, "work:organization_ris_settings", org, action="disconnect")
        assert meldungen(getrennt) == ["Die Verbindung zur Verwaltung wurde getrennt."]
        assert _verbindung(org) is None
        ohne = _seite(fraktion.user, "work:organization_ris_settings", org, action="disconnect")
        assert meldungen(ohne) == []

    def test_ueber_die_schnittstelle(self, org: Any, fraktion: Any, einreichungs_token: str) -> None:
        antwort = api(fraktion.user, org, schnittstelle.VERBINDEN, {"token": einreichungs_token})
        assert antwort.status_code == 201, antwort.content
        verbindung = _verbindung(org)
        assert antwort.json()["aggregate_id"] == str(verbindung.pk)
        assert antwort.json()["data"] == {"tenant": str(verbindung.tenant_id)}
        assert einreichungs_token not in antwort.content.decode()

        getrennt = api(fraktion.user, org, schnittstelle.TRENNEN, {})
        assert (getrennt.status_code, getrennt.json()["data"]) == (201, {"disconnected": True})
        nochmal = api(fraktion.user, org, schnittstelle.TRENNEN, {})
        assert nochmal.json()["data"] == {"disconnected": False}

    def test_falscher_token_mit_dem_satz_der_seite(self, org: Any, fraktion: Any) -> None:
        satz = "Der Token muss aus 64 Zeichen bestehen. Bitte den kompletten Token einfügen."
        antwort = _seite(fraktion.user, "work:organization_ris_settings", org, token="kurz")
        assert meldungen(antwort) == [satz]
        problem = api(fraktion.user, org, schnittstelle.VERBINDEN, {"token": "a" * 64})
        assert problem.status_code == 422
        assert problem.json()["detail"].startswith("Dieser Token ist nicht bekannt.")
        assert problem.json()["errors"][0]["pointer"] == "/token"

    def test_ohne_recht_403(self, org: Any, bearbeitung: Any, einreichungs_token: str) -> None:
        assert api(bearbeitung.user, org, schnittstelle.VERBINDEN, {"token": einreichungs_token}).status_code == 403
        assert _verbindung(org) is None


# =============================================================================
# Eigene Anwendungen
# =============================================================================


def _anwendung(org: Any, user: Any, *, vertraulich: bool = True) -> OAuthApplication:
    return registration.register(
        None,
        anwendungen.owner(org.pk),
        user=user,
        name="Fraktions-App",
        confidential=vertraulich,
        redirect_uris=[h.REDIRECT_URI],
        scopes=[catalog.OPENID, catalog.WORK_LESEN],
    ).application


class TestAnwendungen:
    def test_anlegen_ueber_die_seite_zeigt_das_secret_einmal(self, anbieter: None, org: Any, bearbeitung: Any) -> None:
        antwort = _seite(
            bearbeitung.user,
            "work:organization_applications",
            org,
            aktion="anlegen",
            name="Fraktions-App",
            art="vertraulich",
            redirect_uris=h.REDIRECT_URI,
            scopes=[catalog.OPENID, catalog.WORK_LESEN],
        )

        assert antwort.status_code == 200
        anwendung = OAuthApplication.objects.get(name="Fraktions-App")
        assert anwendung.owner == anwendungen.owner(org.pk)
        secret = antwort.context["oidc_neu"].secret
        assert len(secret) == 128 and secret in antwort.content.decode()
        for eintrag in IdempotencyKey.objects.all():
            assert secret not in str(eintrag.response)
        protokolliert = FactionAuditLog.objects.get(organization=org, object_id=org.pk, action="update")
        assert protokolliert.changes == {
            "bereich": "anwendungen",
            "client_id": anwendung.client_id,
            "vorgang": "angelegt",
            "weg": "oberflaeche",
        }

    def test_fehler_am_formular_der_seite(self, anbieter: None, org: Any, bearbeitung: Any) -> None:
        antwort = _seite(
            bearbeitung.user,
            "work:organization_applications",
            org,
            aktion="anlegen",
            name="Unsicher",
            art="oeffentlich",
            redirect_uris="http://app.example.org/zurueck",
            scopes=[catalog.OPENID],
        )
        assert antwort.status_code == 200
        assert antwort.context["oidc_form"].errors
        assert not OAuthApplication.objects.filter(name="Unsicher").exists()

    def test_anlegen_ueber_die_schnittstelle(self, anbieter: None, org: Any, bearbeitung: Any) -> None:
        inhalt = {
            "name": "Server-App",
            "redirect_uris": [h.REDIRECT_URI],
            "scopes": [catalog.OPENID, catalog.WORK_SCHREIBEN],
            "client_secret": SECRET,
        }
        antwort = api(bearbeitung.user, org, schnittstelle.ANWENDUNG_ANLEGEN, inhalt)

        assert antwort.status_code == 201, antwort.content
        anwendung = OAuthApplication.objects.get(name="Server-App")
        assert antwort.json()["reference"] == str(anwendung.pk)
        assert antwort.json()["data"] == {"client_id": anwendung.client_id}
        assert SECRET not in antwort.content.decode()
        assert anwendung.client_type == OAuthApplication.CLIENT_CONFIDENTIAL

    def test_vertraulich_ohne_secret_und_fremder_scope_422(self, anbieter: None, org: Any, bearbeitung: Any) -> None:
        ohne = {"name": "App", "redirect_uris": [h.REDIRECT_URI], "scopes": [catalog.OPENID]}
        problem = api(bearbeitung.user, org, schnittstelle.ANWENDUNG_ANLEGEN, ohne)
        assert (problem.status_code, problem.json()["detail"]) == (422, schnittstelle.SECRET_FEHLT)
        fremd = api(bearbeitung.user, org, schnittstelle.ANWENDUNG_ANLEGEN, {**ohne, "scopes": ["session:lesen"]})
        assert fremd.status_code == 422
        assert not OAuthApplication.objects.exists()

    def test_sperren_entsperren_secret_loeschen_ueber_die_seite(
        self, anbieter: None, org: Any, bearbeitung: Any
    ) -> None:
        anwendung = _anwendung(org, bearbeitung.user)
        seite = "work:organization_applications"

        gesperrt = _seite(bearbeitung.user, seite, org, aktion="sperren", anwendung=str(anwendung.pk))
        assert meldungen(gesperrt) == ["„Fraktions-App“ ist gesperrt; alle ihre Zugänge sind widerrufen."]
        anwendung.refresh_from_db()
        assert anwendung.is_active is False
        entsperrt = _seite(bearbeitung.user, seite, org, aktion="entsperren", anwendung=str(anwendung.pk))
        assert meldungen(entsperrt) == ["„Fraktions-App“ ist wieder eingeschaltet. Personen stimmen erneut zu."]

        neu = _seite(bearbeitung.user, seite, org, aktion="secret", anwendung=str(anwendung.pk))
        assert neu.status_code == 200 and len(neu.context["oidc_neu"].secret) == 128

        geloescht = _seite(bearbeitung.user, seite, org, aktion="loeschen", anwendung=str(anwendung.pk))
        assert meldungen(geloescht) == ["„Fraktions-App“ ist gelöscht; alle ihre Zugänge sind widerrufen."]
        assert not OAuthApplication.objects.exists()

    def test_ueber_die_schnittstelle(self, anbieter: None, org: Any, bearbeitung: Any) -> None:
        anwendung = _anwendung(org, bearbeitung.user)
        kennung = {"application": anwendung.pk}

        assert api(bearbeitung.user, org, schnittstelle.ANWENDUNG_SPERREN, kennung).json()["data"] == {
            "client_id": anwendung.client_id,
            "is_active": False,
        }
        assert api(bearbeitung.user, org, schnittstelle.ANWENDUNG_ENTSPERREN, kennung).status_code == 201
        secret = api(bearbeitung.user, org, schnittstelle.ANWENDUNG_SECRET, {**kennung, "client_secret": SECRET})
        assert secret.status_code == 201 and SECRET not in secret.content.decode()
        assert api(bearbeitung.user, org, schnittstelle.ANWENDUNG_LOESCHEN, kennung).status_code == 201
        assert not OAuthApplication.objects.exists()

    def test_oeffentliche_anwendung_hat_kein_secret(self, anbieter: None, org: Any, bearbeitung: Any) -> None:
        anwendung = _anwendung(org, bearbeitung.user, vertraulich=False)
        problem = api(
            bearbeitung.user,
            org,
            schnittstelle.ANWENDUNG_SECRET,
            {"application": anwendung.pk, "client_secret": SECRET},
        )
        assert (problem.status_code, problem.json()["detail"]) == (422, schnittstelle.KEIN_SECRET)

    def test_anwendung_einer_anderen_organisation_404(self, anbieter: None, org: Any, bearbeitung: Any) -> None:
        andere = OrganizationFactory(name="Andere", slug="andere")  # type: ignore[no-untyped-call]
        fremde = _anwendung(andere, bearbeitung.user)
        problem = api(bearbeitung.user, org, schnittstelle.ANWENDUNG_LOESCHEN, {"application": fremde.pk})
        assert (problem.status_code, problem.json()["detail"]) == (404, schnittstelle.ANWENDUNG_UNBEKANNT)
        assert OAuthApplication.objects.filter(pk=fremde.pk).exists()

    def test_nicht_ueber_ein_access_token(self, org: Any, bearbeitung: Any) -> None:
        inhalt = {"name": "App", "redirect_uris": [h.REDIRECT_URI], "scopes": [catalog.OPENID], "confidential": False}
        antwort, _client_id = mit_token(bearbeitung.user, org, schnittstelle.ANWENDUNG_ANLEGEN, inhalt)
        assert (antwort.status_code, antwort.json()["detail"]) == (403, schnittstelle.NUR_PERSON)
        assert not OAuthApplication.objects.filter(name="App").exists()

    def test_ohne_anbieter_404(self, org: Any, bearbeitung: Any) -> None:
        inhalt = {"name": "App", "redirect_uris": [h.REDIRECT_URI], "scopes": [catalog.OPENID], "confidential": False}
        problem = api(bearbeitung.user, org, schnittstelle.ANWENDUNG_ANLEGEN, inhalt)
        assert (problem.status_code, problem.json()["detail"]) == (404, schnittstelle.NICHT_EINGESCHALTET)

    def test_ohne_recht_403(self, anbieter: None, org: Any, fraktion: Any) -> None:
        anwendung = _anwendung(org, fraktion.user)
        assert (
            api(fraktion.user, org, schnittstelle.ANWENDUNG_LOESCHEN, {"application": anwendung.pk}).status_code == 403
        )
