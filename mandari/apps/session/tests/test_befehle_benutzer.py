# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Benutzer und Einladungen als Befehle (Issue #1589, ``apps/session/befehle/benutzer.py``).

Jeder Befehl auf beiden Wegen: über die Seiten der Benutzerverwaltung (``/session/<mandant>/settings/users/…``) und
über die gemeinsame Schnittstelle (``POST /api/mandari/v1/session/<mandant>/befehle/<befehl>/v1``). Dazu Ablehnungen:
fehlendes Recht und Rechteausweitung (403), Objekt eines anderen Mandanten (404), ungültiger Inhalt (422) und der
letzte Administrator (409).

Die Annahme einer Einladung braucht kein Recht im Mandanten; geprüft werden Token, Adresse und der Zugang der
einladenden Person. Die Sperren und Wettläufe der Annahme prüft weiter ``test_auszahlung_vertretung_sicht.py``,
Versand und erneutes Senden ``test_user_invitations.py``, die Rechteausweitung ``test_rechtevergabe.py``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any, cast

import pytest
from django.contrib.messages import get_messages
from django.core import mail
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.oidc import catalog
from apps.accounts.tests import oidc_hilfen as h
from apps.accounts.tests.test_login_2fa import enable_2fa
from apps.common.feldverschluesselung import pks_wo
from apps.common.tests.factories import UserFactory
from apps.session import befehle
from apps.session.befehle import benutzer as b
from apps.session.models import SessionAuditLog, SessionInvitation, SessionRole, SessionTenant, SessionUser
from hub.commands import get_dispatcher

pytestmark = pytest.mark.django_db

ALLE = (b.EINLADEN, b.ERNEUT_SENDEN, b.ZURUECKZIEHEN, b.ANNEHMEN, b.ROLLEN_ZUWEISEN, b.DEAKTIVIEREN, b.REAKTIVIEREN)
PASSWORT = "Sehr-Langes-Passwort-2026!"


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


@pytest.fixture
def fremd() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Fremdstadt", slug="fremdstadt")


def konto(tenant: SessionTenant, email: str | None = None, **rechte: bool) -> SessionUser:
    user = cast(User, UserFactory(**({"email": email} if email else {})))  # type: ignore[no-untyped-call]
    session_user = SessionUser.objects.create(user=user, tenant=tenant, is_active=True)
    session_user.roles.add(rolle(tenant, **rechte))
    return session_user


def rolle(tenant: SessionTenant, **rechte: bool) -> SessionRole:
    return SessionRole.objects.create(tenant=tenant, name=f"Rolle {uuid.uuid4().hex[:8]}", **rechte)


@pytest.fixture
def verwaltung(tenant: SessionTenant) -> SessionUser:
    # Administrator: weist jede Rolle zu, auch mit Kontrollrechten
    return konto(tenant, is_admin=True, can_manage_users=True)


def _client(user: User | SessionUser) -> Client:
    client = Client()
    client.force_login(user.user if isinstance(user, SessionUser) else user)
    return client


def _seite(person: SessionUser, tenant: SessionTenant, pfad: str, daten: dict[str, Any] | None = None) -> list[str]:
    """Formular der Benutzerverwaltung abschicken; die Meldungen sind die dieser Anfrage."""
    antwort = _client(person).post(f"/session/{tenant.slug}/settings/{pfad}", daten or {})
    assert antwort.status_code == 302, antwort.status_code
    return [str(meldung) for meldung in get_messages(antwort.wsgi_request)]


def _api(client: Client, tenant: SessionTenant, befehl: str, inhalt: dict[str, Any], **kopf: str) -> Any:
    return client.post(
        f"/api/mandari/v1/session/{tenant.slug}/befehle/{befehl}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4()), **kopf},
    )


def _einladung(tenant: SessionTenant, email: str, **weitere: Any) -> SessionInvitation:
    return cast(SessionInvitation, SessionInvitation.create_for_tenant(tenant=tenant, email=email, **weitere))


FACHFUNKTIONEN = {
    b.EINLADEN: b.einladen,
    b.ERNEUT_SENDEN: b.erneut_senden,
    b.ZURUECKZIEHEN: b.zurueckziehen,
    b.ROLLEN_ZUWEISEN: b.rollen_zuweisen,
    b.DEAKTIVIEREN: b.deaktivieren,
    b.REAKTIVIEREN: b.reaktivieren,
}


@pytest.mark.parametrize("name", ALLE)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str) -> None:
    """Oberfläche und Schnittstelle rufen denselben Handler; die Annahme ist ohne ``@befehl`` registriert."""
    handler = get_dispatcher().handlers[(name, 1)]
    if name == b.ANNEHMEN:
        assert handler is b.annehmen
    else:
        assert handler.__wrapped__ is FACHFUNKTIONEN[name]  # type: ignore[attr-defined]
    assert get_dispatcher().exposure(name, 1) == befehle.FREIGABE


# =============================================================================
# Einladen, erneut senden, zurückziehen
# =============================================================================


class TestEinladen:
    def test_oberflaeche(self, tenant: SessionTenant, verwaltung: SessionUser) -> None:
        sachbearbeitung = rolle(tenant, can_edit_papers=True)
        mail.outbox = []

        meldungen = _seite(
            verwaltung, tenant, "users/invite/", {"email": " Neu@Example.org ", "roles": [str(sachbearbeitung.pk)]}
        )

        assert meldungen == ["Einladung an neu@example.org wurde versendet."]
        einladung = SessionInvitation.objects.get(tenant=tenant)
        assert (einladung.email, list(einladung.roles.all())) == ("neu@example.org", [sachbearbeitung])
        assert len(mail.outbox) == 1
        eintrag = SessionAuditLog.objects.get(tenant=tenant, object_id=einladung.pk, action="create")
        assert eintrag.user_id == verwaltung.pk
        assert (eintrag.changes["angelegt"], eintrag.changes["weg"]) == (True, "oberflaeche")

    def test_schnittstelle(self, tenant: SessionTenant, verwaltung: SessionUser) -> None:
        antwort = _api(_client(verwaltung), tenant, b.EINLADEN, {"email": "api@example.org"})

        assert antwort.status_code == 201, antwort.content
        einladung = SessionInvitation.objects.get(tenant=tenant)
        assert antwort.json()["aggregate_id"] == str(einladung.pk)
        assert antwort.json()["data"] == {"versendet": True}
        # Die Quittung nennt keine Adresse
        assert "api@example.org" not in antwort.content.decode()

    def test_schon_mitglied_oder_eingeladen(self, tenant: SessionTenant, verwaltung: SessionUser) -> None:
        mitglied = konto(tenant, "mitglied@example.org", can_view_meetings=True)
        _einladung(tenant, "offen@example.org")

        doppelt = _api(_client(verwaltung), tenant, b.EINLADEN, {"email": mitglied.user.email})
        meldungen = _seite(verwaltung, tenant, "users/invite/", {"email": "offen@example.org"})

        assert doppelt.status_code == 409
        assert doppelt.json()["detail"] == "mitglied@example.org ist bereits Mitglied dieses Mandanten."
        assert meldungen == ["Für offen@example.org ist bereits eine Einladung offen."]
        assert SessionInvitation.objects.filter(tenant=tenant).count() == 1

    def test_ungueltige_adresse_und_fremde_rolle(
        self, tenant: SessionTenant, fremd: SessionTenant, verwaltung: SessionUser
    ) -> None:
        fremde_rolle = rolle(fremd, can_view_meetings=True)

        adresse = _api(_client(verwaltung), tenant, b.EINLADEN, {"email": "ohne-at"})
        fremd_api = _api(
            _client(verwaltung), tenant, b.EINLADEN, {"email": "a@example.org", "roles": [str(fremde_rolle.pk)]}
        )
        seite = _seite(verwaltung, tenant, "users/invite/", {"email": "a@example.org", "roles": ["kaputt"]})

        assert adresse.status_code == 422
        assert adresse.json()["errors"] == [{"pointer": "/email", "detail": b.ADRESSE_UNGUELTIG}]
        assert fremd_api.status_code == 422
        assert fremd_api.json()["detail"] == b.ROLLE_UNBEKANNT
        assert seite == [b.ROLLE_UNBEKANNT]
        assert not SessionInvitation.objects.exists()

    def test_keine_rechteausweitung(self, tenant: SessionTenant) -> None:
        nur_benutzer = konto(tenant, can_manage_users=True)
        revision = rolle(tenant, can_view_audit_log=True)

        antwort = _api(
            _client(nur_benutzer), tenant, b.EINLADEN, {"email": "a@example.org", "roles": [str(revision.pk)]}
        )

        assert antwort.status_code == 403
        assert antwort.json()["detail"] == b.AUSSERHALB
        assert not SessionInvitation.objects.exists()

    def test_ohne_recht(self, tenant: SessionTenant) -> None:
        leser = konto(tenant, can_view_meetings=True)
        antwort = _api(_client(leser), tenant, b.EINLADEN, {"email": "a@example.org"})
        assert antwort.status_code == 403
        assert antwort.json()["detail"] == befehle.KEIN_RECHT


class TestErneutSendenUndZurueckziehen:
    def test_erneut_senden_auf_beiden_wegen(self, tenant: SessionTenant, verwaltung: SessionUser) -> None:
        erste = _einladung(tenant, "erste@example.org")
        zweite = _einladung(tenant, "zweite@example.org")
        mail.outbox = []

        meldungen = _seite(verwaltung, tenant, f"invitations/{erste.pk}/resend/")
        antwort = _api(_client(verwaltung), tenant, b.ERNEUT_SENDEN, {"invitation": str(zweite.pk)})

        assert meldungen == ["Einladung an erste@example.org wurde erneut versendet."]
        assert antwort.status_code == 201, antwort.content
        assert antwort.json()["data"] == {"versendet": True}
        assert len(mail.outbox) == 2
        zweite.refresh_from_db()
        assert zweite.invited_by_id == verwaltung.pk
        eintrag = SessionAuditLog.objects.get(
            pk__in=pks_wo(
                SessionAuditLog.objects.filter(tenant=tenant, object_id=zweite.pk),
                "changes",
                lambda w: (w or {}).get("erneut_gesendet") is True,
            )
        )
        assert eintrag.changes["weg"] == "oberflaeche"

    def test_abgelaufene_einladung(self, tenant: SessionTenant, verwaltung: SessionUser) -> None:
        alt = _einladung(tenant, "alt@example.org")
        SessionInvitation.objects.filter(pk=alt.pk).update(expires_at=timezone.now() - timedelta(days=1))

        antwort = _api(_client(verwaltung), tenant, b.ERNEUT_SENDEN, {"invitation": str(alt.pk)})
        meldungen = _seite(verwaltung, tenant, f"invitations/{alt.pk}/resend/")

        assert antwort.status_code == 422
        assert antwort.json()["type"].endswith("/unzulaessig")
        assert meldungen == ["Die Einladung an alt@example.org ist abgelaufen. Bitte neu einladen."]

    def test_zurueckziehen_auf_beiden_wegen(self, tenant: SessionTenant, verwaltung: SessionUser) -> None:
        erste = _einladung(tenant, "erste@example.org")
        zweite = _einladung(tenant, "zweite@example.org")

        meldungen = _seite(verwaltung, tenant, f"invitations/{erste.pk}/cancel/")
        antwort = _api(_client(verwaltung), tenant, b.ZURUECKZIEHEN, {"invitation": str(zweite.pk)})

        assert meldungen == ["Einladung an erste@example.org wurde zurückgezogen."]
        assert antwort.status_code == 201, antwort.content
        assert not SessionInvitation.objects.filter(tenant=tenant).exists()
        geloescht = SessionAuditLog.objects.filter(
            pk__in=pks_wo(
                SessionAuditLog.objects.filter(tenant=tenant, action="delete"),
                "changes",
                lambda w: (w or {}).get("zurueckgezogen") is True,
            )
        )
        assert set(geloescht.values_list("object_id", flat=True)) == {erste.pk, zweite.pk}

    def test_einladung_eines_anderen_mandanten(
        self, tenant: SessionTenant, fremd: SessionTenant, verwaltung: SessionUser
    ) -> None:
        fremde = _einladung(fremd, "fremd@example.org")

        senden = _api(_client(verwaltung), tenant, b.ERNEUT_SENDEN, {"invitation": str(fremde.pk)})
        zurueck = _api(_client(verwaltung), tenant, b.ZURUECKZIEHEN, {"invitation": str(fremde.pk)})

        assert senden.status_code == zurueck.status_code == 404
        assert SessionInvitation.objects.filter(pk=fremde.pk).exists()


# =============================================================================
# Annahme
# =============================================================================


class TestAnnehmen:
    def test_angemeldet_ueber_die_seite(self, tenant: SessionTenant, verwaltung: SessionUser) -> None:
        sachbearbeitung = rolle(tenant, can_edit_papers=True)
        person = cast(User, UserFactory(email="neu@example.org"))  # type: ignore[no-untyped-call]
        einladung = _einladung(tenant, "neu@example.org", invited_by=verwaltung, roles=[sachbearbeitung])

        antwort = _client(person).post(f"/session/invite/{cast(Any, einladung).plain_token}/")

        assert antwort.status_code == 302
        assert antwort["Location"] == reverse("session:dashboard", kwargs={"tenant_slug": tenant.slug})
        zugang = SessionUser.objects.get(tenant=tenant, user=person)
        assert list(zugang.roles.all()) == [sachbearbeitung]
        einladung.refresh_from_db()
        assert einladung.accepted_by_id == person.pk
        zuweisung = SessionAuditLog.objects.get(tenant=tenant, action="roles_changed", object_id=zugang.pk)
        assert zuweisung.user_id == verwaltung.pk
        assert (zuweisung.changes["anlass"], zuweisung.changes["weg"]) == ("Einladung angenommen", "oberflaeche")

    def test_aktiver_zugang_behaelt_seine_rollen(self, tenant: SessionTenant, verwaltung: SessionUser) -> None:
        lesen, sachbearbeitung = rolle(tenant, can_view_papers=True), rolle(tenant, can_edit_papers=True)
        person = cast(User, UserFactory(email="da@example.org"))  # type: ignore[no-untyped-call]
        SessionUser.objects.create(user=person, tenant=tenant).roles.add(lesen)
        einladung = _einladung(tenant, "da@example.org", invited_by=verwaltung, roles=[sachbearbeitung])

        assert _client(person).post(f"/session/invite/{cast(Any, einladung).plain_token}/").status_code == 302

        zugang = SessionUser.objects.get(tenant=tenant, user=person)
        assert set(zugang.roles.all()) == {lesen, sachbearbeitung}
        zuweisung = SessionAuditLog.objects.get(tenant=tenant, action="roles_changed", object_id=zugang.pk)
        assert zuweisung.changes["anlass"] == "Einladung angenommen"

    def test_deaktivierter_zugang_erhaelt_nur_die_rollen_der_einladung(
        self, tenant: SessionTenant, verwaltung: SessionUser
    ) -> None:
        alt, sachbearbeitung = rolle(tenant, can_manage_users=True), rolle(tenant, can_edit_papers=True)
        person = cast(User, UserFactory(email="weg@example.org"))  # type: ignore[no-untyped-call]
        frueher = SessionUser.objects.create(user=person, tenant=tenant, is_active=False)
        frueher.roles.add(alt)
        einladung = _einladung(tenant, "weg@example.org", invited_by=verwaltung, roles=[sachbearbeitung])

        assert _client(person).post(f"/session/invite/{cast(Any, einladung).plain_token}/").status_code == 302

        zugang = SessionUser.objects.get(tenant=tenant, user=person)
        assert zugang.is_active and list(zugang.roles.all()) == [sachbearbeitung]

    def test_deaktivierter_zugang_verliert_zuweisungen_mit_bereich(
        self, tenant: SessionTenant, verwaltung: SessionUser
    ) -> None:
        from apps.session.models import SessionOrganization, SessionRoleAssignment
        from apps.session.rechte import zuweisungen

        amt = SessionOrganization.objects.create(tenant=tenant, name="Bauamt", organization_type="department")
        bereich, sachbearbeitung = rolle(tenant, can_edit_papers=True), rolle(tenant, can_view_papers=True)
        person = cast(User, UserFactory(email="alt@example.org"))  # type: ignore[no-untyped-call]
        frueher = SessionUser.objects.create(user=person, tenant=tenant, is_active=False)
        alt = zuweisungen.zuweisen(frueher, bereich, bereich_art="amt", bereich_kennung=amt.pk)
        einladung = _einladung(tenant, "alt@example.org", invited_by=verwaltung, roles=[sachbearbeitung])

        assert _client(person).post(f"/session/invite/{cast(Any, einladung).plain_token}/").status_code == 302

        assert SessionRoleAssignment.objects.get(pk=alt.pk).revoked_at is not None

    def test_ohne_konto_ueber_die_seite(self, tenant: SessionTenant) -> None:
        einladung = _einladung(tenant, "frisch@example.org")
        url = f"/session/invite/{cast(Any, einladung).plain_token}/"

        antwort = Client().post(url, {"password": PASSWORT, "password_confirm": PASSWORT, "first_name": "Erika"})

        assert antwort.status_code == 302
        person = User.objects.mit_email("frisch@example.org").get()
        assert person.email_verified and person.first_name == "Erika"
        assert SessionUser.objects.filter(tenant=tenant, user=person, is_active=True).exists()

    def test_schnittstelle_mit_der_browser_sitzung(self, tenant: SessionTenant) -> None:
        person = cast(User, UserFactory(email="api@example.org"))  # type: ignore[no-untyped-call]
        einladung = _einladung(tenant, "api@example.org")

        antwort = _api(_client(person), tenant, b.ANNEHMEN, {"token": cast(Any, einladung).plain_token})

        assert antwort.status_code == 201, antwort.content
        zugang = SessionUser.objects.get(tenant=tenant, user=person)
        assert antwort.json()["aggregate_id"] == str(zugang.pk)
        assert antwort.json()["data"] == {"invitation": str(einladung.pk)}

    def test_andere_adresse_und_anderer_mandant(self, tenant: SessionTenant, fremd: SessionTenant) -> None:
        person = cast(User, UserFactory(email="jemand@example.org"))  # type: ignore[no-untyped-call]
        andere = _einladung(tenant, "andere@example.org")
        eigene = _einladung(tenant, "jemand@example.org")

        adresse = _api(_client(person), tenant, b.ANNEHMEN, {"token": cast(Any, andere).plain_token})
        mandant = _api(_client(person), fremd, b.ANNEHMEN, {"token": cast(Any, eigene).plain_token})
        seite = _client(person).post(f"/session/invite/{cast(Any, andere).plain_token}/")

        assert adresse.status_code == 403
        assert adresse.json()["detail"] == b.ANDERE_ADRESSE
        assert mandant.status_code == 404
        assert [str(m) for m in get_messages(seite.wsgi_request)] == [b.ANDERE_ADRESSE]
        assert not SessionUser.objects.filter(user=person).exists()

    def test_ungueltiges_token(self, tenant: SessionTenant) -> None:
        person = cast(User, UserFactory())  # type: ignore[no-untyped-call]

        unbekannt = _api(_client(person), tenant, b.ANNEHMEN, {"token": "gibt-es-nicht"})
        muster = _api(_client(person), tenant, b.ANNEHMEN, {"token": "mit leerzeichen"})

        assert unbekannt.status_code == 404
        assert unbekannt.json()["detail"] == b.EINLADUNG_UNGUELTIG
        assert muster.status_code == 422

    def test_access_token_nur_mit_api_zugang_aus_der_einladung(self, tenant: SessionTenant) -> None:
        mit = cast(User, UserFactory(email="mit@example.org"))  # type: ignore[no-untyped-call]
        ohne = cast(User, UserFactory(email="ohne@example.org"))  # type: ignore[no-untyped-call]
        api_rolle = rolle(tenant, can_view_meetings=True, can_access_api=True)
        mit_einladung = _einladung(tenant, "mit@example.org", roles=[api_rolle])
        ohne_einladung = _einladung(tenant, "ohne@example.org", roles=[rolle(tenant, can_view_meetings=True)])
        app = h.anwendung(name="Ratsapp", scopes=["openid", catalog.SITZUNG_SCHREIBEN])[0]
        scope = f"openid {catalog.SITZUNG_SCHREIBEN}"

        with h.eingeschaltet():
            for person in (mit, ohne):
                enable_2fa(person)
            erlaubt = _api(
                Client(),
                tenant,
                b.ANNEHMEN,
                {"token": cast(Any, mit_einladung).plain_token},
                Authorization=f"Bearer {h.access_token(app, mit, scope=scope)}",
            )
            verwehrt = _api(
                Client(),
                tenant,
                b.ANNEHMEN,
                {"token": cast(Any, ohne_einladung).plain_token},
                Authorization=f"Bearer {h.access_token(app, ohne, scope=scope)}",
            )

        assert erlaubt.status_code == 201, erlaubt.content
        assert verwehrt.status_code == 403
        assert verwehrt.json()["detail"] == befehle.KEIN_API_ZUGANG
        assert not SessionUser.objects.filter(user=ohne).exists()
        ohne_einladung.refresh_from_db()
        assert ohne_einladung.accepted_at is None

    def test_nur_rollen_im_heutigen_umfang_der_einladenden_person(self, tenant: SessionTenant) -> None:
        """Verliert die einladende Person nach dem Einladen Rechte, verleiht ihre offene Einladung sie nicht mehr."""
        einladende = konto(tenant, is_admin=True, can_manage_users=True)
        benutzer, revision = rolle(tenant, can_manage_users=True), rolle(tenant, can_view_audit_log=True)
        person = cast(User, UserFactory(email="zweit@example.org"))  # type: ignore[no-untyped-call]
        einladung = _einladung(tenant, "zweit@example.org", invited_by=einladende, roles=[benutzer, revision])
        # Herabgestuft: weiter Benutzerverwaltung, aber keine Administration mehr
        einladende.roles.set([rolle(tenant, can_manage_users=True)])

        assert _client(person).post(f"/session/invite/{cast(Any, einladung).plain_token}/").status_code == 302

        zugang = SessionUser.objects.get(tenant=tenant, user=person)
        assert list(zugang.roles.all()) == [benutzer]


# =============================================================================
# Rollen, deaktivieren, reaktivieren
# =============================================================================


class TestZugaenge:
    def test_rollen_auf_beiden_wegen(self, tenant: SessionTenant, verwaltung: SessionUser) -> None:
        ziel = konto(tenant, can_view_meetings=True)
        sachbearbeitung = rolle(tenant, can_edit_papers=True)
        revision = rolle(tenant, can_view_audit_log=True)

        meldungen = _seite(verwaltung, tenant, f"users/{ziel.pk}/roles/", {"roles": [str(sachbearbeitung.pk)]})
        antwort = _api(
            _client(verwaltung),
            tenant,
            b.ROLLEN_ZUWEISEN,
            {"user": str(ziel.pk), "roles": [str(sachbearbeitung.pk), str(revision.pk)]},
        )

        assert meldungen == [f"Rollen von {ziel.user.email} wurden aktualisiert."]
        assert antwort.status_code == 201, antwort.content
        assert set(ziel.roles.all()) == {sachbearbeitung, revision}
        eintraege = SessionAuditLog.objects.filter(tenant=tenant, action="roles_changed", object_id=ziel.pk)
        assert [eintrag.changes["weg"] for eintrag in eintraege] == ["oberflaeche", "oberflaeche"]

    def test_keine_rechteausweitung_und_letzter_admin(self, tenant: SessionTenant, verwaltung: SessionUser) -> None:
        nur_benutzer = konto(tenant, can_manage_users=True)
        revision = rolle(tenant, can_view_audit_log=True)
        ziel = konto(tenant, can_view_meetings=True)

        ausweitung = _api(
            _client(nur_benutzer), tenant, b.ROLLEN_ZUWEISEN, {"user": str(ziel.pk), "roles": [str(revision.pk)]}
        )
        letzter = _api(_client(verwaltung), tenant, b.ROLLEN_ZUWEISEN, {"user": str(verwaltung.pk), "roles": []})

        assert ausweitung.status_code == 403
        assert ausweitung.json()["detail"] == b.AUSSERHALB
        assert letzter.status_code == 409
        assert letzter.json()["detail"] == b.LETZTER_ADMIN
        assert verwaltung.is_admin()

    def test_zugang_eines_anderen_mandanten(
        self, tenant: SessionTenant, fremd: SessionTenant, verwaltung: SessionUser
    ) -> None:
        fremder = konto(fremd, can_view_meetings=True)

        rollen = _api(_client(verwaltung), tenant, b.ROLLEN_ZUWEISEN, {"user": str(fremder.pk), "roles": []})
        aus = _api(_client(verwaltung), tenant, b.DEAKTIVIEREN, {"user": str(fremder.pk)})

        assert rollen.status_code == aus.status_code == 404
        assert rollen.json()["detail"] == b.PERSON_UNBEKANNT
        fremder.refresh_from_db()
        assert fremder.is_active

    def test_deaktivieren_und_reaktivieren(self, tenant: SessionTenant, verwaltung: SessionUser) -> None:
        ziel = konto(tenant, "ziel@example.org", can_view_meetings=True)
        an_ziel = _einladung(tenant, "ziel@example.org")

        aus = _api(_client(verwaltung), tenant, b.DEAKTIVIEREN, {"user": str(ziel.pk)})
        meldungen = _seite(verwaltung, tenant, f"users/{ziel.pk}/deactivate/")

        assert aus.status_code == 201, aus.content
        assert aus.json()["data"] == {"status": "deaktiviert", "zurueckgezogen": [str(an_ziel.pk)]}
        assert meldungen == ["ziel@example.org wurde reaktiviert."]
        ziel.refresh_from_db()
        assert ziel.is_active
        api = _api(_client(verwaltung), tenant, b.REAKTIVIEREN, {"user": str(ziel.pk)})
        assert api.json()["data"] == {"status": "unveraendert"}

    def test_nicht_sich_selbst_und_nur_im_eigenen_umfang(self, tenant: SessionTenant) -> None:
        admin = konto(tenant, is_admin=True, can_manage_users=True)
        zweiter_admin = konto(tenant, is_admin=True)
        nur_benutzer = konto(tenant, can_manage_users=True)

        selbst = _api(_client(admin), tenant, b.DEAKTIVIEREN, {"user": str(admin.pk)})
        meldungen = _seite(admin, tenant, f"users/{admin.pk}/deactivate/")
        ausserhalb = _api(_client(nur_benutzer), tenant, b.DEAKTIVIEREN, {"user": str(zweiter_admin.pk)})
        erlaubt = _api(_client(admin), tenant, b.DEAKTIVIEREN, {"user": str(zweiter_admin.pk)})

        assert selbst.status_code == 422
        assert selbst.json()["detail"] == b.NICHT_SELBST
        assert meldungen == [b.NICHT_SELBST]
        assert ausserhalb.status_code == 403
        assert ausserhalb.json()["detail"] == b.KONTO_AUSSERHALB
        assert erlaubt.status_code == 201, erlaubt.content
        assert SessionUser.objects.get(pk=admin.pk).is_active
        assert not SessionUser.objects.get(pk=zweiter_admin.pk).is_active
