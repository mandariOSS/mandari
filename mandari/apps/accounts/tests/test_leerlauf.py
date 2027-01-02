# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Leerlauf-Grenze (Issue #1885): Wer verwaltet, wird ohne Eingabe nach einiger Zeit abgemeldet. Die Grenze stellt jede
Organisation und jeder Mandant selbst ein; Abfragen im Hintergrund verlängern die Anmeldung nicht.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from apps.accounts import leerlauf
from apps.accounts.models import SecurityAuditLog, User
from apps.accounts.websocket import session_valid
from apps.common.tests.factories import MembershipFactory, OrganizationFactory, RoleFactory, UserFactory
from apps.session.models import (
    SessionRole,
    SessionTenant,
    SessionTenantGroup,
    SessionTenantGroupMembership,
    SessionUser,
)
from apps.tenants.models import Organization
from apps.work.faction.models import FactionAuditLog
from apps.work.tests.befehlshilfen import api

pytestmark = pytest.mark.django_db

AKTIV = "/accounts/aktiv/"
SEITE: Any = {"HTTP_SEC_FETCH_MODE": "navigate"}
SKRIPT: Any = {"HTTP_SEC_FETCH_MODE": "cors"}
WORK_BEFEHL = "work.organization.update_security"


@pytest.fixture(autouse=True)
def _cache_leeren(settings: Any) -> Iterator[None]:
    settings.TWO_FACTOR_ENFORCEMENT = False
    cache.clear()
    yield
    cache.clear()


def _konto(**angaben: Any) -> User:
    return cast(User, UserFactory(**angaben))  # type: ignore[no-untyped-call]


def _organisation(user: User, grenze: int = leerlauf.STANDARD_WORK, **rolle: Any) -> Organization:
    org = cast(Organization, OrganizationFactory(admin_idle_minutes=grenze))  # type: ignore[no-untyped-call]
    mitglied = cast(Any, MembershipFactory)(user=user, organization=org)
    mitglied.roles.add(cast(Any, RoleFactory)(organization=org, **{"is_admin": True, **rolle}))
    return org


def _mandant(user: User, grenze: int = leerlauf.STANDARD_SESSION, **rechte: Any) -> SessionTenant:
    nummer = SessionTenant.objects.count() + 1
    tenant = SessionTenant.objects.create(name=f"Stadt {nummer}", slug=f"stadt-{nummer}", admin_idle_minutes=grenze)
    rolle = SessionRole.objects.create(
        tenant=tenant, name="Verwaltung", **(rechte or {"can_manage_users": True, "can_manage_settings": True})
    )
    SessionUser.objects.create(user=user, tenant=tenant).roles.add(rolle)
    return tenant


def _browser(user: User, vor_minuten: float = 0) -> Client:
    """Angemeldeter Browser, letzte Eingabe vor ``vor_minuten``."""
    client = Client()
    client.force_login(user)
    _zurueck(client, vor_minuten)
    return client


def _zurueck(client: Client, minuten: float) -> None:
    sitzung = client.session
    sitzung[leerlauf.AKTIV_KEY] = int(time.time() - minuten * 60)
    sitzung.save()


def _angemeldet(client: Client) -> bool:
    return "_auth_user_id" in client.session


class TestGrenze:
    def test_wer_nichts_verwaltet_hat_keine(self) -> None:
        user = _konto()
        _organisation(user, 30, is_admin=False)
        _mandant(user, 30, can_view_meetings=True)
        assert leerlauf.minuten(user) == 0

    def test_standardwerte(self) -> None:
        work, session = _konto(), _konto()
        _organisation(work)
        _mandant(session)
        assert leerlauf.minuten(work) == 7 * 24 * 60
        assert leerlauf.minuten(session) == 8 * 60
        assert leerlauf.minuten(_konto(is_staff=True)) == 120
        assert leerlauf.minuten(_konto(is_superuser=True)) == 120

    def test_die_kuerzeste_gilt(self) -> None:
        user = _konto()
        _organisation(user, 1440)
        _organisation(user, 240)
        assert leerlauf.minuten(user) == 240
        _mandant(user, 60)
        assert leerlauf.minuten(user) == 60

    def test_leitstelle_wie_ein_mandant(self) -> None:
        user = _konto()
        gruppe = SessionTenantGroup.objects.create(name="Kreis", slug="kreis")
        SessionTenantGroupMembership.objects.create(user=user, group=gruppe)
        assert leerlauf.minuten(user) == leerlauf.STANDARD_SESSION

    def test_stillgelegte_mandanten_zaehlen_nicht(self) -> None:
        user = _konto()
        tenant = _mandant(user, 30)
        SessionTenant.objects.filter(pk=tenant.pk).update(is_active=False)
        assert leerlauf.minuten(user) == 0

    def test_demo_und_schalter(self, settings: Any) -> None:
        demo, echt = _konto(email="rat@demo.mandari.de"), _konto()
        settings.TWO_FACTOR_EXEMPT_EMAIL_DOMAINS = ["demo.mandari.de"]
        _organisation(demo, 30)
        _organisation(echt, 30)
        assert (leerlauf.minuten(demo), leerlauf.minuten(echt)) == (0, 30)
        settings.LEERLAUF_ABMELDEN = False
        assert leerlauf.minuten(echt) == 0

    def test_auswahl_deckt_vertraege_und_standards(self) -> None:
        from hub.contracts.registry import get_registry

        werte = [minuten for minuten, _text in leerlauf.AUSWAHL]
        for name in (WORK_BEFEHL, "session.two_factor_policy.save"):
            assert get_registry().get(name, 1).schema["properties"]["admin_idle_minutes"]["enum"] == werte
        assert {leerlauf.STANDARD_WORK, leerlauf.STANDARD_SESSION} <= set(werte)
        assert Organization().admin_idle_minutes == leerlauf.STANDARD_WORK
        assert SessionTenant().admin_idle_minutes == leerlauf.STANDARD_SESSION


class TestAbmelden:
    @pytest.fixture
    def verwaltung(self) -> SimpleNamespace:
        user = _konto()
        return SimpleNamespace(user=user, org=_organisation(user, 60))

    def _seite(self, verwaltung: SimpleNamespace) -> str:
        return reverse("work:dashboard", kwargs={"org_slug": verwaltung.org.slug})

    def test_vor_der_grenze_bleibt_die_anmeldung(self, verwaltung: SimpleNamespace) -> None:
        client = _browser(verwaltung.user, 59)
        assert client.get(self._seite(verwaltung), **SEITE).status_code == 200
        # Der Aufruf zählt als Eingabe
        assert client.session[leerlauf.AKTIV_KEY] >= time.time() - 5

    def test_danach_anmeldeseite_mit_grund(self, verwaltung: SimpleNamespace) -> None:
        client = _browser(verwaltung.user, 61)
        antwort = client.get(self._seite(verwaltung), **SEITE)
        assert antwort.status_code == 302 and antwort["Location"].startswith(reverse("accounts:login"))
        assert not _angemeldet(client)
        # Eine Abfrage im Hintergrund landet auch auf der Anmeldeseite, verbraucht den Hinweis aber nicht
        assert "längere Zeit" not in client.get(antwort["Location"], **SKRIPT).content.decode()
        seite = client.get(antwort["Location"], **SEITE).content.decode()
        assert "längere Zeit" in seite
        # Der Hinweis erscheint einmal
        assert "längere Zeit" not in client.get(antwort["Location"]).content.decode()

    def test_wer_nichts_verwaltet_bleibt(self) -> None:
        user = _konto()
        org = _organisation(user, 30, is_admin=False)
        client = _browser(user, 60 * 24 * 20)
        client.get(reverse("work:dashboard", kwargs={"org_slug": org.slug}), **SEITE)
        assert _angemeldet(client)

    def test_abfragen_im_hintergrund_zaehlen_nicht(self, verwaltung: SimpleNamespace) -> None:
        client = _browser(verwaltung.user, 50)
        vorher = client.session[leerlauf.AKTIV_KEY]
        client.get(self._seite(verwaltung), **SKRIPT)
        client.get(self._seite(verwaltung), HTTP_HX_REQUEST="true", HTTP_ACCEPT="text/html")
        client.get(self._seite(verwaltung), HTTP_X_REQUESTED_WITH="XMLHttpRequest", HTTP_ACCEPT="text/html")
        client.get(AKTIV)
        assert client.session[leerlauf.AKTIV_KEY] == vorher
        # Alte Browser ohne Sec-Fetch-Mode: Ein Seitenaufruf zählt trotzdem
        client.get(self._seite(verwaltung), HTTP_ACCEPT="text/html,*/*")
        assert client.session[leerlauf.AKTIV_KEY] > vorher

    def test_laufende_sitzung_ohne_stand_beginnt_jetzt(self, verwaltung: SimpleNamespace) -> None:
        # Sitzungen von vor dem Update haben noch keinen Zeitpunkt: Niemand fliegt beim Ausrollen hinaus
        client = Client()
        client.force_login(verwaltung.user)
        assert client.get(self._seite(verwaltung), **SKRIPT).status_code == 200
        assert client.session[leerlauf.AKTIV_KEY] >= time.time() - 5

    def test_neue_grenze_gilt_nach_fuenf_minuten(self, verwaltung: SimpleNamespace) -> None:
        client = _browser(verwaltung.user, 40)
        client.get(AKTIV)
        Organization.objects.filter(pk=verwaltung.org.pk).update(admin_idle_minutes=30)
        assert client.get(AKTIV).status_code == 200
        sitzung = client.session
        sitzung[leerlauf.GRENZE_KEY] = {**sitzung[leerlauf.GRENZE_KEY], "at": int(time.time()) - 301}
        sitzung.save()
        assert client.get(AKTIV).status_code == 401

    def test_anderes_konto_in_derselben_sitzung(self, verwaltung: SimpleNamespace) -> None:
        anfrage = SimpleNamespace(user=verwaltung.user, session={})
        assert leerlauf.grenze(anfrage) == 60
        anfrage.user = _konto()
        assert leerlauf.grenze(anfrage) == 0

    def test_dialog_nur_mit_grenze(self, verwaltung: SimpleNamespace) -> None:
        html = _browser(verwaltung.user).get(self._seite(verwaltung), **SEITE).content.decode()
        assert "data-leerlauf data-url" in html and 'data-rest="60"' in html
        user = _konto()
        org = _organisation(user, 30, is_admin=False)
        ohne = _browser(user).get(reverse("work:dashboard", kwargs={"org_slug": org.slug}), **SEITE).content.decode()
        assert "data-leerlauf" not in ohne


class TestMeldungDerSeite:
    def test_stand_und_verlaengern(self) -> None:
        user = _konto()
        _organisation(user, 60)
        client = _browser(user, 58)
        stand = client.get(AKTIV).json()
        assert stand["konto"] == str(user.pk) and 100 <= stand["rest"] <= 120
        assert client.post(AKTIV).json()["rest"] == 3600
        assert client.get(AKTIV).json()["rest"] > 3590

    def test_nach_der_grenze_verlaengert_nichts_mehr(self) -> None:
        user = _konto()
        _organisation(user, 60)
        client = _browser(user, 61)
        assert client.post(AKTIV).status_code == 401
        assert not _angemeldet(client)

    def test_ohne_anmeldung_und_ohne_grenze(self) -> None:
        assert Client().get(AKTIV).status_code == 401
        assert Client().post(AKTIV).status_code == 401
        assert _browser(_konto()).get(AKTIV).json()["rest"] is None

    def test_nicht_im_zwischenspeicher(self) -> None:
        assert "no-store" in _browser(_konto()).get(AKTIV)["Cache-Control"]

    def test_websocket_endet_mit(self) -> None:
        user = _konto()
        _organisation(user, 60)
        client = _browser(user, 10)
        client.get(AKTIV)
        verbindung = SimpleNamespace(scope={"session": client.session})
        assert session_valid(verbindung, user)
        _zurueck(client, 61)
        assert not session_valid(verbindung, user)

    def test_websocket_mit_inzwischen_kuerzerer_grenze(self) -> None:
        """Bleibt nur die Verbindung offen, schreibt niemand den Stand der Sitzung fort."""
        user = _konto()
        org = _organisation(user, 240)
        client = _browser(user, 0)
        client.get(AKTIV)
        _zurueck(client, 90)
        verbindung = SimpleNamespace(scope={"session": client.session})
        assert session_valid(verbindung, user)

        org.admin_idle_minutes = 60
        org.save()
        assert session_valid(verbindung, user), "der gemerkte Stand gilt noch einen Moment"
        sitzung = client.session
        sitzung[leerlauf.GRENZE_KEY]["at"] -= leerlauf.GRENZE_SEKUNDEN
        sitzung.save()
        cache.clear()
        assert not session_valid(SimpleNamespace(scope={"session": client.session}), user)


class TestEinstellen:
    def test_work_auf_der_seite(self) -> None:
        user = _konto()
        org = _organisation(user)
        client = _browser(user)
        url = reverse("work:organization", kwargs={"org_slug": org.slug})
        html = client.get(url, {"bereich": "sicherheit"}, **SEITE).content.decode()
        assert '<option value="10080" selected>7 Tage</option>' in html
        client.post(url, {"action": "update_security", "admin_idle_minutes": "240"})
        org.refresh_from_db()
        assert org.admin_idle_minutes == 240

    def test_work_ueber_die_schnittstelle(self) -> None:
        user = _konto()
        org = _organisation(user)
        assert api(user, org, WORK_BEFEHL, {"require_2fa": False, "admin_idle_minutes": 45}).status_code == 422
        antwort = api(user, org, WORK_BEFEHL, {"require_2fa": False, "admin_idle_minutes": 30})
        assert antwort.status_code == 201, antwort.content
        org.refresh_from_db()
        assert org.admin_idle_minutes == 30
        # Ohne Angabe bleibt die Grenze
        assert api(user, org, WORK_BEFEHL, {"require_2fa": False}).status_code == 201
        org.refresh_from_db()
        assert org.admin_idle_minutes == 30
        eintrag = FactionAuditLog.objects.filter(organization=org).order_by("seq").last()
        assert eintrag is not None and "verwaltung_abmelden_minuten" in str(eintrag.changes)

    def test_session_auf_der_seite(self) -> None:
        user = _konto()
        tenant = _mandant(user)
        client = _browser(user)
        html = client.get(reverse("session:settings", args=[tenant.slug]), **SEITE).content.decode()
        assert '<option value="480" selected>8 Stunden</option>' in html
        adresse = reverse("session:settings_two_factor", args=[tenant.slug])
        client.post(adresse, {"admin_idle_minutes": "60"})
        tenant.refresh_from_db()
        assert (tenant.admin_idle_minutes, tenant.require_2fa) == (60, False)
        # Eine fremde Angabe ändert nichts
        client.post(adresse, {"admin_idle_minutes": "7"})
        tenant.refresh_from_db()
        assert tenant.admin_idle_minutes == 60
        # Die Zwei-Faktor-Pflicht steht nicht in diesem Formular und bleibt, auch wenn sie inzwischen jemand gesetzt hat
        SessionTenant.objects.filter(pk=tenant.pk).update(require_2fa=True)
        client.post(adresse, {"admin_idle_minutes": "120"})
        tenant.refresh_from_db()
        assert (tenant.admin_idle_minutes, tenant.require_2fa) == (120, True)


def test_protokoll_nennt_den_grund() -> None:
    user = _konto()
    _organisation(user, 60)
    _browser(user, 61).get(AKTIV)
    assert SecurityAuditLog.objects.get(user_ref=user.pk, event="logout").details == {"grund": "leerlauf"}
    client = _browser(user)
    client.post(reverse("accounts:logout"))
    assert SecurityAuditLog.objects.filter(user_ref=user.pk, event="logout", details={}).count() == 1
