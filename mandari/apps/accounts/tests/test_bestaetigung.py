# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Erneute Bestätigung vor heiklen Schritten (Issue #1885): Rollen und Rechte, Zugänge und Token, Sicherheit der
Organisation, Datenexport, zweiter Faktor und Django-Admin. Liegen Anmeldung und letzte Bestätigung länger als eine
Viertelstunde zurück, fragt mandari nach Passwort oder Code; die abgeschickten Angaben gehen dabei nicht verloren.
"""

from __future__ import annotations

import copy
import json
import re
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import timedelta
from html import unescape
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlencode

import pytest
from django.contrib.auth import SESSION_KEY
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts import bestaetigung
from apps.accounts.models import LoginAttempt, SecurityAuditLog, TwoFactorDevice, User, WebAuthnCredential
from apps.accounts.oidc import reauth
from apps.common.tests.factories import MembershipFactory, OrganizationFactory, RoleFactory, UserFactory
from apps.session.models import SessionAPIToken, SessionTenant
from apps.tenants.models import Membership, Role, UserInvitation
from apps.work.organization.models import DataExport
from hub.commands import channel, get_dispatcher

from .test_login_2fa import current_code, enable_2fa

pytestmark = pytest.mark.django_db

PASSWORT = "Richtig-langes-Passwort-77"

#: Die vollständige Liste. Ein neuer Befehl dieser Art gehört hierher und an ``befehl(…, bestaetigung=True)``.
IMMER = {
    # Rollen und Rechte
    "session.role.create",
    "session.role.delete",
    "session.role.update",
    "session.role_assignment.create",
    "session.scoped_permissions.save",
    "session.user.assign_roles",
    "session.user.reactivate",
    "work.membership.assign_roles",
    "work.membership.update_permissions",
    "work.organization.transfer_ownership",
    "work.role.create",
    "work.role.delete",
    "work.role.reset_to_default",
    "work.role.restore_defaults",
    "work.role.update",
    # Zugänge, Token und Anwendungen
    "session.full_export.create",
    "session.mandate_access.create",
    "session.mandate_account.invite",
    "session.mandate_api.save",
    "session.mandate_rules.save",
    "session.api_token.create",
    "session.api_token.renew",
    # Zugang zu Vertraulichem (Issue #774)
    "session.confidential_access.recover",
    "work.application.create",
    "work.application.renew_secret",
    "work.application.unlock",
    "work.calendar_device.create",
    "work.public_api_access.regenerate_token",
    # Sicherheit der Organisation bzw. des Mandanten
    "session.sso.configure",
    "session.two_factor_policy.save",
    "work.organization.configure_encryption",
    "work.organization.update_security",
    # Export der eigenen Daten
    "work.data_export.create",
    "work.full_export.create",
}
#: Nur, wenn die Person damit verwalten darf
JE_NACH_INHALT = {
    "session.invitation.create",
    "work.invitation.create",
    "work.membership.approve_registration",
    "work.membership.reactivate",
}


@pytest.fixture(autouse=True)
def _cache_leeren() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _konto(**angaben: Any) -> User:
    user = cast(User, UserFactory(**angaben))  # type: ignore[no-untyped-call]
    user.set_password(PASSWORT)
    user.save()
    return user


class Browser(Client):
    """Sendet Formulare wie ein Browser ohne Dateien (der Client von Django nimmt sonst ``multipart/form-data``)."""

    def post(self, path: str, data: Any = None, **extra: Any) -> Any:  # type: ignore[override]
        if "content_type" not in extra:
            extra["content_type"] = "application/x-www-form-urlencoded"
            data = urlencode(data or {}, doseq=True)
        return super().post(path, data, **extra)


def _alte_sitzung(user: User, minuten: int = bestaetigung.MINUTEN + 1) -> Client:
    """Angemeldeter Browser, dessen Anmeldung länger zurückliegt."""
    client = Browser()
    client.force_login(user)
    sitzung = client.session
    sitzung[reauth.LOGIN_TIME_KEY] = int(time.time()) - minuten * 60
    sitzung.save()
    return client


def _versteckt(html: str) -> dict[str, list[str]]:
    felder: dict[str, list[str]] = {}
    for name, wert in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', html):
        felder.setdefault(unescape(name), []).append(unescape(wert))
    felder.pop("csrfmiddlewaretoken", None)
    return felder


def _rollennamen(org: Any) -> set[str]:
    # Namen liegen verschlüsselt in der Datenbank
    return {rolle.name for rolle in Role.objects.filter(organization=org)}


@pytest.fixture
def verwaltung(org: Any, make_member: Any) -> Membership:
    mitglied = make_member(org, permissions=["dashboard.view", "organization.manage_roles", "members.invite"])
    mitglied.user.set_password(PASSWORT)
    mitglied.user.save()
    return cast(Membership, mitglied)


@pytest.fixture
def rolle(org: Any) -> Role:
    return cast(Role, RoleFactory(organization=org, name="Vorstand"))  # type: ignore[no-untyped-call]


class TestListe:
    def test_vollstaendig_und_registriert(self) -> None:
        registriert = {name for name, _version in get_dispatcher().handlers}
        assert {name for name, regel in channel.BESTAETIGUNG.items() if regel is True} == IMMER
        assert {name for name, regel in channel.BESTAETIGUNG.items() if callable(regel)} == JE_NACH_INHALT
        assert registriert >= IMMER | JE_NACH_INHALT

    def test_anwendungen_senden_diese_befehle_nicht(self) -> None:
        # Ein Access-Token bestätigt niemand; deshalb sind sie der Person selbst vorbehalten
        assert channel.NUR_PERSON >= IMMER


class TestSchnittstelle:
    @pytest.mark.parametrize("befehl", sorted(IMMER))
    def test_jeder_schritt_braucht_die_bestaetigung(self, befehl: str, org: Any) -> None:
        user = cast(User, MembershipFactory(organization=org).user)  # type: ignore[no-untyped-call]
        tenant = SessionTenant.objects.create(name="Musterstadt", slug="musterstadt")
        bereich = f"session/{tenant.slug}" if befehl.startswith("session.") else f"work/{org.slug}"
        inhalt = copy.deepcopy(dict(get_dispatcher().registry.latest(befehl).examples[0]))

        def senden(client: Client) -> Any:
            return client.post(
                f"/api/mandari/v1/{bereich}/befehle/{befehl}/v1",
                data=json.dumps(inhalt),
                content_type="application/json",
                headers={"Idempotency-Key": str(uuid.uuid4())},
            )

        alt = senden(_alte_sitzung(user))
        assert alt.status_code == 403
        assert alt.json()["type"].endswith("bestaetigung-noetig")
        # Frisch angemeldet entscheiden wieder die Rechte
        frisch = senden(_alte_sitzung(user, minuten=1))
        assert not str(frisch.json().get("type", "")).endswith("bestaetigung-noetig")


class TestOberflaeche:
    def _loeschen(self, org: Any, rolle: Role) -> str:
        return reverse("work:role_delete", kwargs={"org_slug": org.slug, "role_id": rolle.pk})

    def _anlegen(self, org: Any) -> str:
        return reverse("work:role_create", kwargs={"org_slug": org.slug})

    def test_angaben_gehen_nicht_verloren(self, org: Any, verwaltung: Membership) -> None:
        client = _alte_sitzung(verwaltung.user)
        angaben = {"name": "Kasse & Co. <neu>", "description": "Zahlt aus", "color": "#336699"}
        seite = client.post(self._anlegen(org), angaben)
        assert seite.status_code == 403
        assert "no-store" in seite["Cache-Control"]
        assert angaben["name"] not in _rollennamen(org)
        html = seite.content.decode()
        assert f'action="{self._anlegen(org)}"' in html
        felder = _versteckt(html)
        assert {name: werte[0] for name, werte in felder.items()} == angaben

        falsch = client.post(self._anlegen(org), {**felder, bestaetigung.PASSWORT_FELD: "falsch"})
        assert falsch.status_code == 403
        assert "Das Passwort ist nicht korrekt." in falsch.content.decode()
        assert "falsch" not in _versteckt(falsch.content.decode())
        assert angaben["name"] not in _rollennamen(org)

        antwort = client.post(self._anlegen(org), {**felder, bestaetigung.PASSWORT_FELD: PASSWORT})
        assert [str(m) for m in get_messages(antwort.wsgi_request)] == ["Rolle 'Kasse & Co. <neu>' wurde erstellt."]
        assert angaben["name"] in _rollennamen(org)
        # Eine Bestätigung gilt für weitere Schritte
        client.post(self._anlegen(org), {**angaben, "name": "Zweite"})
        assert "Zweite" in _rollennamen(org)

    def test_code_der_app_statt_passwort(self, org: Any, verwaltung: Membership, rolle: Role) -> None:
        secret = enable_2fa(verwaltung.user)
        client = _alte_sitzung(verwaltung.user)
        url = self._loeschen(org, rolle)
        assert "Oder Code aus der Authenticator-App" in client.post(url).content.decode()
        falsch = client.post(url, {bestaetigung.CODE_FELD: "000000"})
        assert "Der Code ist ungültig." in falsch.content.decode()
        assert LoginAttempt.objects.filter(was_successful=False).exists()
        client.post(url, {bestaetigung.CODE_FELD: current_code(secret)})
        assert not Role.objects.filter(pk=rolle.pk).exists()

    def test_protokoll(self, org: Any, verwaltung: Membership, rolle: Role) -> None:
        client = _alte_sitzung(verwaltung.user)
        client.post(self._loeschen(org, rolle), {bestaetigung.PASSWORT_FELD: "falsch"})
        client.post(self._loeschen(org, rolle), {bestaetigung.PASSWORT_FELD: PASSWORT})
        gruende = [eintrag.details.get("grund") for eintrag in SecurityAuditLog.objects.order_by("seq")]
        assert gruende[-2:] == [bestaetigung.GRUND_FEHLVERSUCH, bestaetigung.GRUND_BESTAETIGT]

    def test_nach_fuenf_fehlversuchen_endet_die_sitzung(self, org: Any, verwaltung: Membership, rolle: Role) -> None:
        client = _alte_sitzung(verwaltung.user)
        anderer_browser = _alte_sitzung(verwaltung.user)
        url = self._loeschen(org, rolle)
        for _ in range(bestaetigung.MAX_FEHLVERSUCHE - 1):
            assert client.post(url, {bestaetigung.PASSWORT_FELD: "falsch"}).status_code == 403
        ende = client.post(url, {bestaetigung.PASSWORT_FELD: "falsch"})
        assert ende.status_code == 302
        assert ende["Location"] == reverse("accounts:login")
        assert SESSION_KEY not in client.session
        assert "Zu viele falsche Eingaben" in client.get(ende["Location"]).content.decode()
        # Die Person selbst ist in ihrem eigenen Browser nicht ausgesperrt
        anderer_browser.post(url, {bestaetigung.PASSWORT_FELD: PASSWORT})
        assert not Role.objects.filter(pk=rolle.pk).exists()

    def test_htmx_und_fetch_fuehren_zur_seite(self, org: Any, verwaltung: Membership, rolle: Role) -> None:
        client = _alte_sitzung(verwaltung.user)
        herkunft = reverse("work:roles", kwargs={"org_slug": org.slug})
        url = self._loeschen(org, rolle)
        htmx = client.post(url, headers={"HX-Request": "true", "HX-Current-URL": f"http://testserver{herkunft}"})
        ziel = f"{reverse('accounts:bestaetigen')}?next={herkunft.replace('/', '%2F')}"
        assert (htmx.status_code, htmx["HX-Redirect"]) == (204, ziel)
        skript = client.post(
            url, headers={"X-Requested-With": "XMLHttpRequest", "Referer": f"http://testserver{herkunft}"}
        )
        assert skript.status_code == 403
        assert (skript.json()["error"], skript.json()["redirect"]) == ("bestaetigung_noetig", ziel)
        # Nach der Bestätigung geht es auf der Ausgangsseite weiter
        zurueck = client.post(ziel, {bestaetigung.PASSWORT_FELD: PASSWORT})
        assert (zurueck.status_code, zurueck["Location"]) == (302, herkunft)
        client.post(url)
        assert not Role.objects.filter(pk=rolle.pk).exists()

    def test_ziel_nur_innerhalb_von_mandari(self, verwaltung: Membership) -> None:
        client = _alte_sitzung(verwaltung.user)
        url = f"{reverse('accounts:bestaetigen')}?next=https://boese.example/"
        assert 'href="https://boese.example' not in client.get(url).content.decode()
        antwort = client.post(url, {bestaetigung.PASSWORT_FELD: PASSWORT})
        assert "boese.example" not in antwort["Location"]

    def test_ohne_csrf_token_keine_pruefung(self, org: Any, verwaltung: Membership, rolle: Role) -> None:
        client = Browser(enforce_csrf_checks=True)
        client.force_login(verwaltung.user)
        antwort = client.post(self._loeschen(org, rolle), {bestaetigung.PASSWORT_FELD: "falsch"})
        assert antwort.status_code == 403
        assert not SecurityAuditLog.objects.filter(details__grund=bestaetigung.GRUND_FEHLVERSUCH).exists()

    def test_einladen_nur_mit_verwaltungsrechten_heikel(
        self, org: Any, make_member: Any, verwaltung: Membership
    ) -> None:
        einfach = RoleFactory(organization=org, name="Lesend")  # type: ignore[no-untyped-call]
        maechtig = RoleFactory(  # type: ignore[no-untyped-call]
            organization=org, name="Personal", permissions=["members.invite"]
        )
        client = _alte_sitzung(verwaltung.user)
        url = f"/api/mandari/v1/work/{org.slug}/befehle/work.invitation.create/v1"

        def einladen(email: str, rolle: Any) -> Any:
            return client.post(
                url,
                data=json.dumps({"email": email, "roles": [str(rolle.pk)]}),
                content_type="application/json",
                headers={"Idempotency-Key": str(uuid.uuid4())},
            )

        assert einladen("lesend@example.org", einfach).status_code == 201
        assert einladen("personal@example.org", maechtig).status_code == 403
        assert UserInvitation.objects.count() == 1

    @pytest.mark.parametrize("befehl", ["work.invitation.create", "work.membership.reactivate"])
    def test_verwaltung_zurueckholen_ist_heikel(
        self, befehl: str, org: Any, make_member: Any, verwaltung: Membership
    ) -> None:
        """Eine deaktivierte Mitgliedschaft lebt mit ihren alten Rechten auf, auch bei einer Einladung ohne Rollen."""
        frueher = {
            "verwaltung": make_member(org, permissions=["members.view", "organization.manage_roles"]),
            "lesend": make_member(org, permissions=["dashboard.view"]),
        }
        # Was die Person anderswo durfte, spielt keine Rolle und bleibt unerwähnt
        andere = make_member(cast(Any, OrganizationFactory)(), permissions=["organization.manage_roles"])
        Membership.objects.filter(pk=andere.pk).update(user=frueher["lesend"].user)
        Membership.objects.filter(pk__in=[eine.pk for eine in (*frueher.values(), andere)]).update(is_active=False)
        client = _alte_sitzung(verwaltung.user)
        antworten = {}
        for name, eine in frueher.items():
            inhalt = (
                {"email": eine.user.email, "roles": []}
                if befehl == "work.invitation.create"
                else {"membership": str(eine.pk)}
            )
            antworten[name] = client.post(
                f"/api/mandari/v1/work/{org.slug}/befehle/{befehl}/v1",
                data=json.dumps(inhalt),
                content_type="application/json",
                headers={"Idempotency-Key": str(uuid.uuid4())},
            )
        assert antworten["verwaltung"].status_code == 403
        assert antworten["verwaltung"].json()["type"].endswith("bestaetigung-noetig")
        assert not str(antworten["lesend"].json().get("type", "")).endswith("bestaetigung-noetig")
        frueher["verwaltung"].refresh_from_db()
        assert not frueher["verwaltung"].is_active

    @pytest.mark.parametrize("rollen", [None, 1, "x"])
    def test_ungueltiger_inhalt_bleibt_eine_absage_des_vertrags(
        self, rollen: Any, org: Any, verwaltung: Membership
    ) -> None:
        antwort = _alte_sitzung(verwaltung.user).post(
            f"/api/mandari/v1/work/{org.slug}/befehle/work.invitation.create/v1",
            data=json.dumps({"email": "neu@example.org", "roles": rollen}),
            content_type="application/json",
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        assert antwort.status_code == 422

    def test_gleichzeitige_eingaben_pruefen_nicht_oefter(
        self, org: Any, verwaltung: Membership, rolle: Role, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Die Eingabe zählt vor der Prüfung: Ist die Grenze erreicht, hilft auch das richtige Passwort nicht mehr."""
        client = _alte_sitzung(verwaltung.user)
        cache.set(f"bestaetigung-fehlversuche:{client.session.session_key}", bestaetigung.MAX_FEHLVERSUCHE)
        geprueft: list[str] = []

        def pruefen(_user: User, passwort: str) -> bool:
            geprueft.append(passwort)
            return True

        monkeypatch.setattr(User, "check_password", pruefen)
        antwort = client.post(self._loeschen(org, rolle), {bestaetigung.PASSWORT_FELD: PASSWORT})
        assert antwort["Location"] == reverse("accounts:login")
        assert geprueft == []
        assert Role.objects.filter(pk=rolle.pk).exists()

    def test_falsche_eingabe_behaelt_das_ziel(self, org: Any, verwaltung: Membership) -> None:
        client = _alte_sitzung(verwaltung.user)
        herkunft = reverse("work:roles", kwargs={"org_slug": org.slug})
        url = f"{reverse('accounts:bestaetigen')}?next={herkunft}"
        falsch = client.post(
            url, {bestaetigung.PASSWORT_FELD: "falsch"}, headers={"Referer": f"http://testserver{url}"}
        )
        assert falsch.status_code == 403
        assert f'href="{herkunft}"' in falsch.content.decode()

    @pytest.mark.parametrize("weg", ["work:export_download", "work:membership_expiry_download"])
    def test_export_herunterladen(
        self, weg: str, org: Any, verwaltung: Membership, settings: Any, tmp_path: Path
    ) -> None:
        settings.MEDIA_ROOT = tmp_path
        if weg == "work:membership_expiry_download":
            Membership.objects.filter(pk=verwaltung.pk).update(
                is_active=False, deletion_scheduled_at=timezone.now() + timedelta(days=30)
            )
        export = DataExport.objects.create(
            organization=org, membership=verwaltung, status="completed", file_path="exports/daten.json"
        )
        (tmp_path / "exports").mkdir()
        (tmp_path / "exports" / "daten.json").write_text("{}", encoding="utf-8")
        client = _alte_sitzung(verwaltung.user)
        url = reverse(weg, kwargs={"org_slug": org.slug, "export_id": export.pk})
        antwort = client.get(url)
        assert antwort.status_code == 302 and antwort["Location"].startswith(reverse("accounts:bestaetigen"))
        client.post(antwort["Location"], {bestaetigung.PASSWORT_FELD: PASSWORT})
        assert client.get(url).status_code == 200


class TestZweiterFaktor:
    def test_einrichten_im_profil(self, org: Any, verwaltung: Membership) -> None:
        client = _alte_sitzung(verwaltung.user)
        url = f"/work/{org.slug}/profile/security/"
        antwort = client.post(url, {"action": "setup_2fa"}, headers={"X-Requested-With": "XMLHttpRequest"})
        assert antwort.status_code == 403
        assert antwort.json()["redirect"].startswith(reverse("accounts:bestaetigen"))
        assert not TwoFactorDevice.objects.exists()

    def test_einrichten_im_konto(self) -> None:
        client = _alte_sitzung(_konto())
        url = reverse("accounts:two_factor_enroll")
        umleitung = client.get(url)
        assert umleitung.status_code == 302
        assert umleitung["Location"] == f"{reverse('accounts:bestaetigen')}?next={url.replace('/', '%2F')}"
        zurueck = client.post(umleitung["Location"], {bestaetigung.PASSWORT_FELD: PASSWORT})
        assert zurueck["Location"] == url
        assert client.get(url).status_code == 200

    def test_mit_sicherheitsschluessel_nur_nach_neuer_anmeldung(self) -> None:
        user = _konto()
        WebAuthnCredential.objects.create(user=user, name="Schlüssel", credential_id=cast(Any, b"1"), public_key=b"2")
        client = _alte_sitzung(user)
        client.post(reverse("accounts:bestaetigen"), {bestaetigung.PASSWORT_FELD: PASSWORT})
        antwort = client.get(reverse("accounts:two_factor_enroll"))
        assert antwort.status_code == 302
        assert antwort["Location"].startswith(f"{reverse('accounts:login')}?")


class TestAdmin:
    def _admin(self) -> User:
        return _konto(is_staff=True, is_superuser=True)

    def test_konto_aendern_und_passwort_setzen(self) -> None:
        ziel = _konto()
        client = _alte_sitzung(self._admin())
        for name in ("change", "delete"):
            assert client.get(reverse(f"admin:accounts_user_{name}", args=[ziel.pk])).status_code == 200
            assert client.post(reverse(f"admin:accounts_user_{name}", args=[ziel.pk]), {}).status_code == 403
        passwort = reverse("admin:auth_user_password_change", args=[ziel.pk])
        assert client.post(passwort, {}).status_code == 403
        client.post(reverse("accounts:bestaetigen"), {bestaetigung.PASSWORT_FELD: PASSWORT})
        assert client.post(passwort, {}).status_code == 200

    def test_organisation_loeschen(self, org: Any) -> None:
        client = _alte_sitzung(self._admin())
        assert client.post(
            reverse("admin:tenants_organization_delete", args=[org.pk]), {"post": "yes"}
        ).status_code == (403)
        liste = reverse("admin:tenants_organization_changelist")
        auswahl = {"action": "delete_selected", "_selected_action": str(org.pk), "post": "yes"}
        assert client.post(liste, auswahl).status_code == 403
        org.refresh_from_db()

    def test_organisation_mandant_und_token(self, org: Any) -> None:
        tenant = SessionTenant.objects.create(name="Stadt", slug="stadt")
        client = _alte_sitzung(self._admin())
        adressen = [
            reverse("admin:tenants_organization_change", args=[org.pk]),
            reverse("admin:session_sessiontenant_change", args=[tenant.pk]),
            f"/admin/session/sessiontenant/{tenant.pk}/generate-token/",
        ]
        for adresse in adressen:
            # Ansehen geht, geändert oder erzeugt wird erst nach der Bestätigung
            assert client.get(adresse).status_code == 200, adresse
            assert client.post(adresse, {"name": "Fraktion A"}).status_code == 403, adresse
        assert not SessionAPIToken.objects.exists()
        client.post(reverse("accounts:bestaetigen"), {bestaetigung.PASSWORT_FELD: PASSWORT})
        assert client.post(adressen[-1], {"name": "Fraktion A"}).status_code == 200
        assert SessionAPIToken.objects.filter(tenant=tenant).count() == 1


class TestAusnahmen:
    def test_gemeinsamer_demo_zugang(self, settings: Any, org: Any, verwaltung: Membership, rolle: Role) -> None:
        settings.TWO_FACTOR_EXEMPT_EMAIL_DOMAINS = [verwaltung.user.email.split("@")[1]]
        client = _alte_sitzung(verwaltung.user)
        client.post(reverse("work:role_delete", kwargs={"org_slug": org.slug, "role_id": rolle.pk}))
        assert not Role.objects.filter(pk=rolle.pk).exists()

    def test_abgeschaltet(self, settings: Any, org: Any, verwaltung: Membership, rolle: Role) -> None:
        settings.HEIKLE_SCHRITTE_BESTAETIGEN = False
        client = _alte_sitzung(verwaltung.user)
        client.post(reverse("work:role_delete", kwargs={"org_slug": org.slug, "role_id": rolle.pk}))
        assert not Role.objects.filter(pk=rolle.pk).exists()

    def test_konto_ohne_passwort_meldet_sich_neu_an(self) -> None:
        user = _konto()
        user.set_unusable_password()
        user.save()
        html = _alte_sitzung(user).get(reverse("accounts:bestaetigen")).content.decode()
        assert "Neu anmelden" in html
        assert bestaetigung.PASSWORT_FELD not in html

    def test_zeitpunkt_in_der_zukunft_zaehlt_nicht(self, client_for: Callable[[Any], Client]) -> None:
        client = _alte_sitzung(_konto())
        sitzung = client.session
        sitzung[bestaetigung.SESSION_KEY] = int(time.time()) + 3600
        sitzung.save()
        assert client.get(reverse("accounts:two_factor_enroll")).status_code == 302
