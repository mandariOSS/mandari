# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Prüfprotokoll je Token (Issue #1591, ``apps/accounts/oidc/usage.py``).

- Jeder Aufruf mit einem gültigen Access-Token steht mit Anwendung, Person, Token, Methode, Pfad (ohne
  Abfrageparameter), Status und Adresse im Protokoll, auch abgewiesene (403). Ungültige Tokens, Anfragen ohne Token und
  Abweisungen wegen der Grenze der Anwendung (429) nicht.
- Auch ``/oauth/userinfo/`` zählt; alle Tokens einer Anmeldung tragen dieselbe Kette (Familie der Refresh-Tokens).
- Nach Frist löscht ``oidc_zugriffe_aufraeumen`` die Einträge.
- Die Person sieht die Aufrufe unter „Verbundene Anwendungen“, der Bereich je registrierter Anwendung mit Person.
- Das Token selbst steht nie im Protokoll.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from io import StringIO
from typing import Any

import pytest
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.oidc import bindings, catalog, registration, usage
from apps.accounts.oidc.models import OAuthApplication, OAuthRefreshToken, OAuthTokenUse
from apps.accounts.tests import oidc_hilfen as h
from apps.accounts.tests.test_login_2fa import make_user
from apps.common.feldverschluesselung import fuer_update
from apps.session.models import SessionTenant

pytestmark = pytest.mark.django_db

MEETINGS = "/api/v1/session/musterstadt/meetings/"


@pytest.fixture(autouse=True)
def _umgebung() -> Iterator[None]:
    cache.clear()
    with h.eingeschaltet():
        yield
    cache.clear()


@pytest.fixture
def kommune() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt", oparl_public_since=timezone.now())


@pytest.fixture
def person() -> User:
    return make_user("person@example.org")


def _abruf(token: str, pfad: str = MEETINGS, **kopf: str) -> Any:
    return Client().get(pfad, {"limit": 5}, headers={"Authorization": f"Bearer {token}", **kopf})


class TestErfassung:
    def test_aufruf_mit_token(self, kommune: SessionTenant, person: User) -> None:
        app, _secret = h.anwendung()
        token = h.access_token(app, person)
        assert _abruf(token, HTTP_X_FORWARDED_FOR="203.0.113.7").status_code == 200

        eintrag = OAuthTokenUse.objects.get()
        assert eintrag.client_id == app.client_id and eintrag.application_id == app.pk
        assert eintrag.user_id == person.pk
        assert (eintrag.method, eintrag.path, eintrag.status) == ("GET", MEETINGS, 200)
        assert eintrag.scopes == catalog.RATSDATEN_LESEN
        assert eintrag.token_id > 0 and eintrag.chain is None
        assert "limit" not in eintrag.path and token not in str(eintrag.__dict__)

    def test_abgewiesen_wegen_scope_steht_im_protokoll(self, kommune: SessionTenant, person: User) -> None:
        app, _secret = h.anwendung(scopes=[catalog.OPENID, catalog.PROFILE])
        token = h.access_token(app, person, scope=catalog.PROFILE)
        assert _abruf(token).status_code == 403
        assert OAuthTokenUse.objects.get().status == 403

    def test_nicht_protokolliert(self, kommune: SessionTenant, person: User) -> None:
        assert _abruf("mandari_at_unbekannt").status_code == 401
        assert Client().get(MEETINGS).status_code == 200
        abgelaufen = h.access_token(h.anwendung()[0], person, gueltig=-10)
        assert _abruf(abgelaufen).status_code == 401
        assert not OAuthTokenUse.objects.exists()

    def test_grenze_der_anwendung_ohne_eintrag(self, kommune: SessionTenant, person: User) -> None:
        app, _secret = h.anwendung()
        OAuthApplication.objects.filter(pk=app.pk).update(rate_limit_per_minute=1)
        token = h.access_token(app, person)
        assert _abruf(token).status_code == 200
        assert _abruf(token).status_code == 429
        assert OAuthTokenUse.objects.count() == 1

    def test_ohne_middleware_kein_eintrag(self, person: User) -> None:
        """Außerhalb einer Anfrage (Befehl, Test) notiert ``note`` nichts."""
        from apps.accounts.oidc.models import OAuthAccessToken

        app, _secret = h.anwendung()
        h.access_token(app, person)
        usage.note(OAuthAccessToken.objects.get(application=app))
        assert not OAuthTokenUse.objects.exists()

    def test_header_in_anderer_schreibweise(self, kommune: SessionTenant, person: User) -> None:
        """Ressourcen nehmen ``Bearer`` mit mehreren Leerzeichen an; protokolliert wird es trotzdem."""
        token = h.access_token(h.anwendung()[0], person)
        antwort = Client().get(MEETINGS, headers={"Authorization": f"Bearer  {token}"})
        assert antwort.status_code == 200 and OAuthTokenUse.objects.count() == 1

    def test_userinfo_nie_mit_token_in_der_adresse(self, person: User) -> None:
        token = h.access_token(h.anwendung()[0], person, scope="openid")
        assert Client().get("/oauth/userinfo/", {"access_token": token}).status_code == 400
        assert not OAuthTokenUse.objects.exists()

    def test_userinfo_und_kette_einer_anmeldung(self, person: User) -> None:
        app, secret = h.anwendung(vertrauenswuerdig=True)
        client = Client()
        client.force_login(person)
        verifier, challenge = h.pkce()
        code = h.code_holen(client, app, challenge)
        tokens = h.tokens_holen(Client(), app, secret, code, verifier)
        # Der Refresh widerruft das bisherige Access-Token: erst damit abrufen
        assert _abruf(tokens["access_token"], "/oauth/userinfo/").status_code == 200
        erneuert = (
            Client()
            .post(
                "/oauth/token/",
                {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]},
                **h.basic(app, secret),
            )
            .json()
        )
        assert _abruf(erneuert["access_token"], "/oauth/userinfo/").status_code == 200

        eintraege = list(OAuthTokenUse.objects.order_by("created", "id"))
        assert [eintrag.path for eintrag in eintraege] == ["/oauth/userinfo/", "/oauth/userinfo/"]
        assert eintraege[0].token_id != eintraege[1].token_id
        familie = OAuthRefreshToken.objects.filter(application=app).values_list("token_family", flat=True).first()
        assert familie and eintraege[0].chain == eintraege[1].chain == familie


class TestFrist:
    def test_aufraeumen_nach_frist(self, kommune: SessionTenant, person: User) -> None:
        app, _secret = h.anwendung()
        _abruf(h.access_token(app, person))
        _abruf(h.access_token(app, person))
        alt = OAuthTokenUse.objects.order_by("id").first()
        assert alt is not None
        OAuthTokenUse.objects.filter(pk=alt.pk).update(created=timezone.now() - timedelta(days=91))

        ausgabe = StringIO()
        call_command("oidc_zugriffe_aufraeumen", "--dry-run", stdout=ausgabe)
        assert "1 älter als 90 Tage" in ausgabe.getvalue() and OAuthTokenUse.objects.count() == 2
        call_command("oidc_zugriffe_aufraeumen", stdout=StringIO())
        assert list(OAuthTokenUse.objects.values_list("pk", flat=True)) != [alt.pk]
        assert OAuthTokenUse.objects.count() == 1

    def test_frist_aus(self, settings: Any) -> None:
        settings.OIDC_TOKEN_USE_RETENTION_DAYS = 0
        ausgabe = StringIO()
        call_command("oidc_zugriffe_aufraeumen", stdout=ausgabe)
        assert "nichts gelöscht" in ausgabe.getvalue()

    def test_zeitplan(self) -> None:
        from apps.common import schedules
        from apps.events.schedule import ScheduleRegistry

        register = ScheduleRegistry()
        schedules.registrieren(register)
        assert register.get("befehl:oidc_zugriffe_aufraeumen") is not None


class TestAnzeige:
    def test_person_sieht_aufrufe_ihrer_anwendung(self, kommune: SessionTenant, person: User) -> None:
        app, _secret = h.anwendung(name="Rats-App")
        _abruf(h.access_token(app, person))
        client = Client()
        client.force_login(person)
        seite = client.get(reverse("accounts:connected_applications")).content.decode()
        assert "Rats-App" in seite and "zuletzt genutzt" in seite
        assert f"GET {MEETINGS}" in seite

    def test_bereich_sieht_aufrufe_mit_person(self, kommune: SessionTenant, person: User) -> None:
        bereich = bindings.compose(bindings.TENANT, str(kommune.pk))
        neu = registration.register(
            None,
            bereich,
            user=person,
            name="Rats-App der Stadt",
            confidential=True,
            redirect_uris=[h.REDIRECT_URI],
            scopes=[catalog.OPENID, catalog.PROFILE, catalog.RATSDATEN_LESEN],
        )
        app = neu.application
        User.objects.filter(pk=person.pk).update(**fuer_update(person, {"first_name": "Paula", "last_name": "Probe"}))
        _abruf(h.access_token(app, User.objects.get(pk=person.pk)))

        from apps.accounts.oidc.registration_views import _display

        anzeige = _display(app)
        assert [eintrag.path for eintrag in anzeige.recent_uses] == [MEETINGS]
        # Ohne Freigabe des Namens (Scope profile) nennt die Seite des Bereichs keinen Namen
        assert anzeige.recent_uses[0].person_fuer_bereich == "Person ohne Freigabe des Namens"
        _abruf(h.access_token(app, User.objects.get(pk=person.pk), scope=f"profile {catalog.RATSDATEN_LESEN}"))
        assert _display(app).recent_uses[0].person_fuer_bereich == "Paula Probe"
