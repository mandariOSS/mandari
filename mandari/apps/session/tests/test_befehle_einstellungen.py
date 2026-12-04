# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einstellungen des Mandanten als Befehle (Issue #1589, ``apps/session/befehle/einstellungen.py``).

Jeder Befehl auf beiden Wegen, die durch dieselbe Fachfunktion laufen:

- **Oberfläche:** Die Seiten unter ``/session/<mandant>/settings/`` lesen ihr Formular und rufen ``ausfuehren``;
  Meldungen und Weiterleitungen bleiben wie bisher.
- **Schnittstelle:** ``POST /api/mandari/v1/session/<mandant>/befehle/<befehl>/v1`` mit der Browser-Sitzung oder einem
  Access-Token im Namen einer Person.

Dazu Ablehnungen: fehlendes Recht (403), Objekt eines anderen Mandanten (404), ungültiger Inhalt (422) und fachliche
Konflikte (409). Ausführlich prüfen die Regeln weiter ``test_oparl_freischaltung.py``, ``test_buergerportal_beenden.py``,
``test_ladungserinnerung_einstellbar.py``, ``test_archivpakete_frist.py`` und ``test_verwaltung_pruefungen.py``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any, cast

import pytest
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.oidc import catalog
from apps.accounts.tests import oidc_hilfen as h
from apps.accounts.tests.test_login_2fa import enable_2fa
from apps.common.feldverschluesselung import pks_wo
from apps.common.tests.factories import UserFactory
from apps.session import befehle
from apps.session.befehle import einstellungen as e
from apps.session.models import (
    SessionAPIToken,
    SessionApplication,
    SessionAuditLog,
    SessionRole,
    SessionTenant,
    SessionUser,
)
from apps.session.services import oparl_access, privacy_service
from hub.commands import channel, get_dispatcher

pytestmark = pytest.mark.django_db

TOKEN = "a" * 64
ALLE = (
    e.ERINNERUNGEN,
    e.ZWEI_FAKTOR,
    e.UMSETZUNGSSTAND,
    e.BUERGERPORTAL,
    e.OPARL_SCHNITTSTELLE,
    e.LIZENZ,
    e.DATENSCHUTZ,
    e.LOESCHLAUF,
    e.ZUGANG_ANLEGEN,
    e.ZUGANG_ERNEUERN,
    e.ZUGANG_ZURUECKZIEHEN,
)
ERINNERUNGEN = {
    "invitation_enabled": True,
    "invitation_days_before": 4,
    "paper_enabled": False,
    "paper_days_before": 3,
    "resolution_enabled": True,
    "resolution_days_before": 7,
    "rsvp_enabled": True,
    "rsvp_reason": "both",
    "rsvp_audience": "voting",
    "rsvp_days": [2, 7],
}
FRISTEN = {"persons_years": 10, "audit_years": 8, "archive_years": 30, "np_content_years": 0, "read_logging": False}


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


def konto(tenant: SessionTenant, **rechte: bool) -> tuple[User, SessionUser]:
    user = cast(User, UserFactory())  # type: ignore[no-untyped-call]
    session_user = SessionUser.objects.create(user=user, tenant=tenant, is_active=True)
    rolle = SessionRole.objects.create(tenant=tenant, name=f"Rolle {uuid.uuid4().hex[:8]}", **rechte)
    session_user.roles.add(rolle)
    return user, session_user


@pytest.fixture
def verwaltung(tenant: SessionTenant) -> User:
    return konto(tenant, can_manage_settings=True)[0]


def _client(user: User) -> Client:
    client = Client()
    client.force_login(user)
    return client


def _seite(user: User, tenant: SessionTenant, pfad: str, daten: dict[str, Any]) -> tuple[Any, list[str]]:
    """Formular der Oberfläche abschicken; die Meldungen sind die dieser Anfrage."""
    antwort = _client(user).post(f"/session/{tenant.slug}/settings/{pfad}", daten)
    return antwort, [str(meldung) for meldung in get_messages(antwort.wsgi_request)]


def _api(client: Client, tenant: SessionTenant, befehl: str, inhalt: dict[str, Any], **kopf: str) -> Any:
    return client.post(
        f"/api/mandari/v1/session/{tenant.slug}/befehle/{befehl}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4()), **kopf},
    )


def _frisch(tenant: SessionTenant) -> SessionTenant:
    return SessionTenant.objects.get(pk=tenant.pk)


def _letzter_eintrag(tenant: SessionTenant, **filter: Any) -> SessionAuditLog:
    # Die Änderungen sind verschlüsselt (#1695): der Schlüssel wird nach dem Laden geprüft
    schluessel = filter.pop("changes__has_key", None)
    darstellung = filter.pop("object_repr", None)
    eintraege = SessionAuditLog.objects.filter(tenant=tenant, **filter).order_by("-seq")
    eintrag = next(
        (
            e
            for e in eintraege
            if (schluessel is None or schluessel in (e.changes or {}))
            and (darstellung is None or e.object_repr == darstellung)
        ),
        None,
    )
    assert eintrag is not None
    return eintrag


FACHFUNKTIONEN = {
    e.ERINNERUNGEN: e.erinnerungen,
    e.ZWEI_FAKTOR: e.zwei_faktor,
    e.UMSETZUNGSSTAND: e.umsetzungsstand,
    e.BUERGERPORTAL: e.buergerportal,
    e.OPARL_SCHNITTSTELLE: e.oparl_schnittstelle,
    e.LIZENZ: e.lizenz,
    e.DATENSCHUTZ: e.datenschutz,
    e.LOESCHLAUF: e.loeschlauf,
    e.ZUGANG_ANLEGEN: e.zugang_anlegen,
    e.ZUGANG_ERNEUERN: e.zugang_erneuern,
    e.ZUGANG_ZURUECKZIEHEN: e.zugang_zurueckziehen,
}


@pytest.mark.parametrize("name", ALLE)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str) -> None:
    """Oberfläche und Schnittstelle rufen denselben registrierten Handler: die Fachfunktion hinter ``@befehl``."""
    handler = get_dispatcher().handlers[(name, 1)]
    assert handler.__wrapped__ is FACHFUNKTIONEN[name]  # type: ignore[attr-defined]
    assert get_dispatcher().exposure(name, 1) == befehle.FREIGABE


# =============================================================================
# Allgemein
# =============================================================================


class TestErinnerungen:
    def test_oberflaeche(self, tenant: SessionTenant, verwaltung: User) -> None:
        antwort, meldungen = _seite(
            verwaltung, tenant, "reminders/", {"rsvp_enabled": "on", "rsvp_reason": "both", "rsvp_days": "2, 7"}
        )

        assert antwort.status_code == 302
        assert meldungen == ["Erinnerungs-Einstellungen gespeichert."]
        config = _frisch(tenant).reminder_config()
        assert (config["rsvp_reason"], config["rsvp_days"], config["rsvp_days_before"]) == ("both", [7, 2], 7)
        assert config["invitation_enabled"] is False
        eintrag = _letzter_eintrag(tenant, changes__has_key="erinnerungen")
        assert eintrag.changes["weg"] == "oberflaeche"

    def test_ohne_gueltige_zeitpunkte_bleiben_die_bisherigen(self, tenant: SessionTenant, verwaltung: User) -> None:
        _seite(verwaltung, tenant, "reminders/", {"rsvp_enabled": "on", "rsvp_days": "7, 3"})
        _, meldungen = _seite(verwaltung, tenant, "reminders/", {"rsvp_enabled": "on", "rsvp_days": "x"})

        assert meldungen[0].startswith("Keine gültigen Zeitpunkte angegeben")
        assert _frisch(tenant).reminder_config()["rsvp_days"] == [7, 3]

    def test_formular_mit_nur_einem_vorlauf(self, tenant: SessionTenant, verwaltung: User) -> None:
        """Formulare vor Issue #619 nennen nur ``rsvp_days_before``: ein Zeitpunkt, auf 60 Tage begrenzt."""
        _seite(verwaltung, tenant, "reminders/", {"rsvp_enabled": "on", "rsvp_days_before": "99"})

        config = _frisch(tenant).reminder_config()
        assert (config["rsvp_days"], config["rsvp_days_before"]) == ([60], 60)

    def test_schnittstelle(self, tenant: SessionTenant, verwaltung: User) -> None:
        antwort = _api(_client(verwaltung), tenant, e.ERINNERUNGEN, ERINNERUNGEN)

        assert antwort.status_code == 201, antwort.content
        config = _frisch(tenant).reminder_config()
        assert (config["invitation_days_before"], config["paper_enabled"], config["rsvp_audience"]) == (
            4,
            False,
            "voting",
        )
        assert config["rsvp_days"] == [7, 2]

    def test_ungueltiger_inhalt(self, tenant: SessionTenant, verwaltung: User) -> None:
        zu_spaet = _api(_client(verwaltung), tenant, e.ERINNERUNGEN, {**ERINNERUNGEN, "invitation_days_before": 61})
        ohne_pflicht = _api(_client(verwaltung), tenant, e.ERINNERUNGEN, {"rsvp_days": [3]})

        assert zu_spaet.status_code == ohne_pflicht.status_code == 422
        assert {fehler["pointer"] for fehler in zu_spaet.json()["errors"]} == {"/invitation_days_before"}
        assert _frisch(tenant).reminder_settings in ({}, None)


class TestZweiFaktor:
    def test_oberflaeche(self, tenant: SessionTenant, verwaltung: User) -> None:
        _, meldungen = _seite(verwaltung, tenant, "two-factor/", {"require_2fa": "1"})

        assert _frisch(tenant).require_2fa is True
        assert meldungen[0].startswith("Zwei-Faktor-Authentifizierung ist jetzt für alle Nutzer verpflichtend.")
        eintrag = _letzter_eintrag(tenant, changes__has_key="require_2fa")
        assert eintrag.changes == {"require_2fa": {"alt": False, "neu": True}, "weg": "oberflaeche"}

    def test_schnittstelle(self, tenant: SessionTenant, verwaltung: User) -> None:
        client = _client(verwaltung)
        erste = _api(client, tenant, e.ZWEI_FAKTOR, {"required": True})
        zweite = _api(client, tenant, e.ZWEI_FAKTOR, {"required": True})

        assert erste.status_code == zweite.status_code == 201
        assert (erste.json()["data"]["status"], zweite.json()["data"]["status"]) == ("eingeschaltet", "unveraendert")
        assert (
            SessionAuditLog.objects.filter(
                pk__in=pks_wo(
                    SessionAuditLog.objects.filter(tenant=tenant),
                    "changes",
                    lambda w: isinstance(w, dict) and ("require_2fa") in w,
                )
            ).count()
            == 1
        )

    def test_ohne_recht(self, tenant: SessionTenant) -> None:
        leser = konto(tenant, can_view_meetings=True)[0]

        antwort = _api(_client(leser), tenant, e.ZWEI_FAKTOR, {"required": True})
        _seite(leser, tenant, "two-factor/", {"require_2fa": "1"})

        assert antwort.status_code == 403
        assert antwort.json()["detail"] == befehle.KEIN_RECHT
        assert _frisch(tenant).require_2fa is False


class TestUmsetzungsstand:
    def test_oberflaeche(self, tenant: SessionTenant, verwaltung: User) -> None:
        _, an = _seite(verwaltung, tenant, "implementation-publish/", {"publish": "1"})
        _, nochmal = _seite(verwaltung, tenant, "implementation-publish/", {"publish": "1"})
        _, aus = _seite(verwaltung, tenant, "implementation-publish/", {"publish": "0"})

        assert an[0].startswith("Umsetzungsstand wird veröffentlicht")
        assert nochmal == []
        assert aus == ["Der Umsetzungsstand wird nicht mehr im Bürgerportal gezeigt."]
        assert _frisch(tenant).implementation_publish is False
        assert _letzter_eintrag(tenant, action="publish", changes__has_key="implementation_publish")

    def test_schnittstelle(self, tenant: SessionTenant, verwaltung: User) -> None:
        antwort = _api(_client(verwaltung), tenant, e.UMSETZUNGSSTAND, {"publish": True})

        assert antwort.status_code == 201, antwort.content
        assert antwort.json()["data"] == {"status": "veroeffentlicht"}
        assert _frisch(tenant).implementation_publish is True


# =============================================================================
# Bürgerportal und OParl
# =============================================================================


class TestSchnittstelleUndBuergerportal:
    def test_freischalten_ueber_die_oberflaeche(self, tenant: SessionTenant, verwaltung: User) -> None:
        _, meldungen = _seite(verwaltung, tenant, "oparl-schnittstelle/", {"public": "1"})
        _, nochmal = _seite(verwaltung, tenant, "oparl-schnittstelle/", {"public": "1"})

        assert meldungen == ["OParl-Schnittstelle freigeschaltet – öffentliche Daten sind ab sofort abrufbar."]
        assert nochmal == ["Die OParl-Schnittstelle ist bereits freigeschaltet."]
        assert _frisch(tenant).oparl_public
        eintrag = _letzter_eintrag(tenant, object_repr="OParl-Schnittstelle", action="publish")
        assert eintrag.changes["weg"] == "oberflaeche"

    def test_veroeffentlichen_erst_nach_freischaltung(self, tenant: SessionTenant, verwaltung: User) -> None:
        antwort = _api(_client(verwaltung), tenant, e.BUERGERPORTAL, {"mode": e.VEROEFFENTLICHT})
        _, meldungen = _seite(verwaltung, tenant, "insight-publish/", {"publish": "1"})

        assert antwort.status_code == 409
        assert antwort.json()["detail"] == oparl_access.RELEASE_REQUIRED
        assert meldungen == [oparl_access.RELEASE_REQUIRED]
        assert _frisch(tenant).insight_publish is False

    def test_schnittstelle_veroeffentlichen_beenden_sperren(self, tenant: SessionTenant, verwaltung: User) -> None:
        client = _client(verwaltung)
        assert _api(client, tenant, e.OPARL_SCHNITTSTELLE, {"public": True}).json()["data"] == {
            "status": "freigeschaltet"
        }

        veroeffentlicht = _api(client, tenant, e.BUERGERPORTAL, {"mode": e.VEROEFFENTLICHT})
        gesperrt_verwehrt = _api(client, tenant, e.OPARL_SCHNITTSTELLE, {"public": False})
        beendet = _api(client, tenant, e.BUERGERPORTAL, {"mode": "archived"})
        nochmal = _api(client, tenant, e.BUERGERPORTAL, {"mode": "archived"})
        gesperrt = _api(client, tenant, e.OPARL_SCHNITTSTELLE, {"public": False})

        assert veroeffentlicht.status_code == 201, veroeffentlicht.content
        assert veroeffentlicht.json()["data"]["status"] == "veroeffentlicht"
        assert gesperrt_verwehrt.status_code == 409
        assert gesperrt_verwehrt.json()["detail"] == oparl_access.LOCK_BLOCKED
        assert beendet.json()["data"]["status"] == "beendet"
        assert nochmal.json()["data"] == {"status": "unveraendert"}
        assert gesperrt.json()["data"] == {"status": "gesperrt"}
        stand = _frisch(tenant)
        assert (stand.insight_publish, stand.insight_end_mode, stand.oparl_public) == (False, "archived", False)

    def test_beenden_ueber_die_oberflaeche(self, tenant: SessionTenant, verwaltung: User) -> None:
        tenant.oparl_public_since = timezone.now()
        tenant.save(update_fields=["oparl_public_since"])
        _api(_client(verwaltung), tenant, e.BUERGERPORTAL, {"mode": e.VEROEFFENTLICHT})

        antwort, meldungen = _seite(verwaltung, tenant, "buergerportal-beenden/", {"mode": "paused", "confirm": "1"})

        assert antwort.status_code == 302
        assert meldungen == [
            "Veröffentlichung vorübergehend abgeschaltet. Die Seiten im Bürgerportal zeigen einen Hinweis."
        ]
        assert _frisch(tenant).insight_end_mode == "paused"

    def test_unbekannte_moeglichkeit(self, tenant: SessionTenant, verwaltung: User) -> None:
        antwort = _api(_client(verwaltung), tenant, e.BUERGERPORTAL, {"mode": "irgendwas"})
        assert antwort.status_code == 422
        assert antwort.json()["errors"][0]["pointer"] == "/mode"


class TestLizenz:
    def test_oberflaeche(self, tenant: SessionTenant, verwaltung: User) -> None:
        zero = oparl_access.LICENSES[0][0]
        _, meldungen = _seite(verwaltung, tenant, "oparl-lizenz/", {"license": zero})
        _, fremde = _seite(verwaltung, tenant, "oparl-lizenz/", {"license": "https://example.org/eigene"})

        assert meldungen == ["Lizenz der offenen Daten gespeichert."]
        assert fremde == [oparl_access.UNKNOWN_LICENSE]
        assert _frisch(tenant).oparl_license == zero

    def test_schnittstelle(self, tenant: SessionTenant, verwaltung: User) -> None:
        client = _client(verwaltung)
        gespeichert = _api(client, tenant, e.LIZENZ, {"license": oparl_access.LICENSES[1][0]})
        fremde = _api(client, tenant, e.LIZENZ, {"license": "https://example.org/eigene"})

        assert gespeichert.json()["data"] == {"status": "gespeichert"}
        assert fremde.status_code == 422
        assert fremde.json()["type"].endswith("/unzulaessig")
        assert fremde.json()["detail"] == oparl_access.UNKNOWN_LICENSE
        assert fremde.json()["errors"] == [{"pointer": "/license", "detail": oparl_access.UNKNOWN_LICENSE}]


# =============================================================================
# Datenschutz
# =============================================================================


class TestDatenschutz:
    def test_oberflaeche(self, tenant: SessionTenant, verwaltung: User) -> None:
        antwort, meldungen = _seite(
            verwaltung, tenant, "privacy/", {"persons_years": "6", "audit_years": "abc", "notice": "  Hinweis  "}
        )

        assert antwort.status_code == 302
        assert meldungen == ["Datenschutz-Einstellungen gespeichert."]
        stand = privacy_service.get_privacy_settings(_frisch(tenant))
        assert (stand["persons_years"], stand["audit_years"], stand["notice"], stand["read_logging"]) == (
            6,
            0,
            "Hinweis",
            False,
        )
        eintrag = _letzter_eintrag(tenant, changes__has_key="dsgvo_einstellungen")
        assert eintrag.changes["weg"] == "oberflaeche"
        assert eintrag.changes["dsgvo_einstellungen"]["hinweisseite_geaendert"] is True

    def test_schnittstelle_laesst_den_hinweis_ohne_angabe_stehen(self, tenant: SessionTenant, verwaltung: User) -> None:
        client = _client(verwaltung)
        _api(client, tenant, e.DATENSCHUTZ, {**FRISTEN, "notice": "Bleibt."})
        antwort = _api(client, tenant, e.DATENSCHUTZ, {**FRISTEN, "audit_years": 12})

        assert antwort.status_code == 201, antwort.content
        stand = privacy_service.get_privacy_settings(_frisch(tenant))
        assert (stand["audit_years"], stand["notice"], stand["read_logging"]) == (12, "Bleibt.", False)

    def test_frist_ausserhalb(self, tenant: SessionTenant, verwaltung: User) -> None:
        antwort = _api(_client(verwaltung), tenant, e.DATENSCHUTZ, {**FRISTEN, "persons_years": 101})
        assert antwort.status_code == 422
        assert antwort.json()["errors"][0]["pointer"] == "/persons_years"

    def test_loeschlauf_auf_beiden_wegen(self, tenant: SessionTenant, verwaltung: User) -> None:
        _, meldungen = _seite(verwaltung, tenant, "privacy/purge/", {"dry_run": "1"})
        antwort = _api(_client(verwaltung), tenant, e.LOESCHLAUF, {"dry_run": False})

        assert meldungen[0].startswith("Probelauf: 0 Person(en) anonymisiert")
        assert antwort.status_code == 201, antwort.content
        daten = antwort.json()["data"]
        assert daten["probelauf"] is False and daten["personen_anonymisiert"] == 0
        assert "Personendaten (Frist deaktiviert)" in daten["uebersprungen"]
        lauf = _letzter_eintrag(tenant, changes__has_key="dsgvo_loeschlauf")
        # Die Browser-Sitzung ist der Weg der eigenen Oberfläche, auch über die HTTP-Operation
        assert lauf.changes["weg"] == "oberflaeche"

    def test_loeschlauf_braucht_die_angabe(self, tenant: SessionTenant, verwaltung: User) -> None:
        assert _api(_client(verwaltung), tenant, e.LOESCHLAUF, {}).status_code == 422


# =============================================================================
# Einreichungs-Zugänge
# =============================================================================


class TestZugaenge:
    def test_anlegen_ueber_die_oberflaeche(self, tenant: SessionTenant, verwaltung: User) -> None:
        client = _client(verwaltung)
        antwort = client.post(
            f"/session/{tenant.slug}/settings/api-tokens/create/",
            {"name": " Fraktion A ", "can_read_meetings": "on", "expires_at": "2027-12-31"},
        )

        assert antwort.status_code == 302
        zugang = SessionAPIToken.objects.get(tenant=tenant)
        neu = client.session["session_api_token_once"]
        assert neu["name"] == "Fraktion A"
        # Gespeichert ist nur der Hash; dass er zum Token passt, prüft der Weg über die Schnittstelle unten
        assert len(neu["token"]) == len(zugang.token) == 64 and zugang.token != neu["token"]
        assert zugang.token_prefix == neu["token"][:8]
        assert (zugang.can_read_meetings, zugang.can_read_papers) == (True, False)
        assert timezone.localtime(zugang.expires_at).date().isoformat() == "2027-12-31"
        eintrag = _letzter_eintrag(tenant, action="create", model_name="SessionAPIToken")
        assert eintrag.changes["weg"] == "oberflaeche"
        assert neu["token"] not in json.dumps(eintrag.changes)

    def test_ohne_name_und_mit_ungueltigem_datum(self, tenant: SessionTenant, verwaltung: User) -> None:
        url = f"/session/{tenant.slug}/settings/api-tokens/create/"
        ohne = _client(verwaltung).post(url, {"name": "  "})
        datum = _client(verwaltung).post(url, {"name": "Fraktion", "expires_at": "31.12.2027"})

        assert [str(m) for m in get_messages(ohne.wsgi_request)] == [e.NAME_FEHLT]
        assert [str(m) for m in get_messages(datum.wsgi_request)] == ["Das Ablaufdatum ist ungültig."]
        assert not SessionAPIToken.objects.exists()

    def test_schnittstelle_nennt_das_token_nie(self, tenant: SessionTenant, verwaltung: User) -> None:
        client = _client(verwaltung)
        antwort = _api(client, tenant, e.ZUGANG_ANLEGEN, {"name": "Fraktion B", "token": TOKEN})
        doppelt = _api(client, tenant, e.ZUGANG_ANLEGEN, {"name": "Fraktion C", "token": TOKEN})

        assert antwort.status_code == 201, antwort.content
        assert TOKEN not in antwort.content.decode()
        zugang = SessionAPIToken.objects.get(tenant=tenant)
        assert antwort.json()["aggregate_id"] == str(zugang.pk)
        assert zugang.token == SessionAPIToken.hash_token(TOKEN)
        assert doppelt.status_code == 409
        assert doppelt.json()["detail"] == e.TOKEN_VERGEBEN

    def test_token_braucht_das_muster(self, tenant: SessionTenant, verwaltung: User) -> None:
        antwort = _api(_client(verwaltung), tenant, e.ZUGANG_ANLEGEN, {"name": "Fraktion", "token": "kurz"})
        assert antwort.status_code == 422
        assert antwort.json()["errors"][0]["pointer"] == "/token"

    def test_zurueckziehen_auf_beiden_wegen(self, tenant: SessionTenant, verwaltung: User) -> None:
        erster, _ = SessionAPIToken.create_token(tenant=tenant, name="Erster")
        zweiter, _ = SessionAPIToken.create_token(tenant=tenant, name="Zweiter")

        seite = _client(verwaltung).post(f"/session/{tenant.slug}/settings/api-tokens/{erster.pk}/revoke/")
        api = _api(_client(verwaltung), tenant, e.ZUGANG_ZURUECKZIEHEN, {"api_token": str(zweiter.pk)})

        assert [str(m) for m in get_messages(seite.wsgi_request)] == [
            "Zugang „Erster“ wurde zurückgezogen. Einreichungen damit sind nicht mehr möglich."
        ]
        assert api.json()["data"] == {"status": "zurueckgezogen"}
        assert not SessionAPIToken.objects.filter(is_active=True).exists()

    def test_erneuern_behaelt_den_zugang_und_seine_einreichungen(self, tenant: SessionTenant, verwaltung: User) -> None:
        """Issue #542: neues Token, derselbe Zugang; der Rückmeldestand bleibt mit dem neuen Token abrufbar."""
        from apps.session.services.application_feedback import application_for_token

        zugang, alt = SessionAPIToken.create_token(tenant=tenant, name="Fraktion A", can_submit_applications=True)
        antrag = SessionApplication.objects.create(
            tenant=tenant,
            title="Radweg",
            submitter_name="Erika",
            submitter_email="erika@example.org",
            submitted_via_token=zugang,
        )
        client = _client(verwaltung)

        seite = client.post(f"/session/{tenant.slug}/settings/api-tokens/{zugang.pk}/renew/")

        neu = client.session["session_api_token_once"]
        assert [str(m) for m in get_messages(seite.wsgi_request)] == [
            "Zugang „Fraktion A“ erneuert. Der bisherige Token gilt nicht mehr; der neue wird nur jetzt angezeigt."
        ]
        erneuert = SessionAPIToken.objects.get(pk=zugang.pk)
        assert erneuert.token == SessionAPIToken.hash_token(neu["token"]) != SessionAPIToken.hash_token(alt)
        assert erneuert.token_prefix == neu["token"][:8]
        assert application_for_token(erneuert, antrag.pk) == antrag
        eintrag = _letzter_eintrag(tenant, action="update", model_name="SessionAPIToken")
        assert eintrag.changes["erneuert"] is True and neu["token"] not in json.dumps(eintrag.changes)
        # Das alte Token meldet sich nicht mehr an
        abruf = Client().get(
            f"/api/v1/session/{tenant.slug}/applications/{antrag.pk}/feedback/",
            headers={"Authorization": f"Bearer {alt}"},
        )
        assert abruf.status_code == 401

    def test_erneuern_ueber_die_schnittstelle(self, tenant: SessionTenant, verwaltung: User) -> None:
        zugang, _ = SessionAPIToken.create_token(tenant=tenant, name="Fraktion B")
        anderer = SessionAPIToken.create_with_token(tenant, "Fraktion C", "c" * 64)
        client = _client(verwaltung)

        antwort = _api(client, tenant, e.ZUGANG_ERNEUERN, {"api_token": str(zugang.pk), "token": TOKEN})
        vergeben = _api(client, tenant, e.ZUGANG_ERNEUERN, {"api_token": str(zugang.pk), "token": "c" * 64})

        assert antwort.status_code == 201, antwort.content
        assert TOKEN not in antwort.content.decode()
        assert antwort.json()["data"] == {"status": "erneuert"}
        assert SessionAPIToken.objects.get(pk=zugang.pk).token == SessionAPIToken.hash_token(TOKEN)
        assert vergeben.status_code == 409 and vergeben.json()["detail"] == e.TOKEN_VERGEBEN
        assert anderer.is_active

    def test_abgelaufenen_zugang_nicht_erneuern(self, tenant: SessionTenant, verwaltung: User) -> None:
        zugang, roh = SessionAPIToken.create_token(tenant=tenant, name="Fraktion E")
        SessionAPIToken.objects.filter(pk=zugang.pk).update(expires_at=timezone.now() - timedelta(days=1))

        antwort = _api(_client(verwaltung), tenant, e.ZUGANG_ERNEUERN, {"api_token": str(zugang.pk), "token": TOKEN})

        assert antwort.status_code == 409
        assert antwort.json()["detail"] == e.ZUGANG_ABGELAUFEN
        assert SessionAPIToken.objects.get(pk=zugang.pk).token == SessionAPIToken.hash_token(roh)

    def test_frei_gewordener_hash_einer_verbindung_bleibt_vergeben(
        self, tenant: SessionTenant, verwaltung: User
    ) -> None:
        """Nach dem Erneuern behält die Verbindung in Work den alten Hash; ein Zugang damit hinge sich an sie."""
        from apps.common.tests.factories import MembershipFactory, OrganizationFactory, RoleFactory
        from apps.work.motions.ris_submission import connect_with_token

        zugang, alt = SessionAPIToken.create_token(tenant=tenant, name="Fraktion F", can_submit_applications=True)
        fraktion = OrganizationFactory()  # type: ignore[no-untyped-call]
        rolle = RoleFactory(organization=fraktion, permissions=["faction.manage"])  # type: ignore[no-untyped-call]
        connect_with_token(fraktion, alt, MembershipFactory(organization=fraktion, roles=[rolle]))  # type: ignore[no-untyped-call]
        client = _client(verwaltung)
        assert _api(client, tenant, e.ZUGANG_ERNEUERN, {"api_token": str(zugang.pk), "token": TOKEN}).status_code == 201

        wieder = _api(client, tenant, e.ZUGANG_ANLEGEN, {"name": "Kopie", "token": alt})

        assert wieder.status_code == 409 and wieder.json()["detail"] == e.TOKEN_VERGEBEN

    def test_zugang_eines_anderen_mandanten_nicht_erneuern(
        self, tenant: SessionTenant, fremd: SessionTenant, verwaltung: User
    ) -> None:
        fremder, roh = SessionAPIToken.create_token(tenant=fremd, name="Fremd")

        antwort = _api(_client(verwaltung), tenant, e.ZUGANG_ERNEUERN, {"api_token": str(fremder.pk), "token": TOKEN})

        assert antwort.status_code == 404
        assert SessionAPIToken.objects.get(pk=fremder.pk).token == SessionAPIToken.hash_token(roh)

    def test_zurueckgezogenen_zugang_nicht_erneuern(self, tenant: SessionTenant, verwaltung: User) -> None:
        zugang, roh = SessionAPIToken.create_token(tenant=tenant, name="Fraktion D")
        SessionAPIToken.objects.filter(pk=zugang.pk).update(is_active=False)

        antwort = _api(_client(verwaltung), tenant, e.ZUGANG_ERNEUERN, {"api_token": str(zugang.pk), "token": TOKEN})

        assert antwort.status_code == 409
        assert antwort.json()["detail"] == e.ZUGANG_ZURUECKGEZOGEN
        assert SessionAPIToken.objects.get(pk=zugang.pk).token == SessionAPIToken.hash_token(roh)

    def test_zugang_eines_anderen_mandanten(
        self, tenant: SessionTenant, fremd: SessionTenant, verwaltung: User
    ) -> None:
        fremder, _ = SessionAPIToken.create_token(tenant=fremd, name="Fremd")

        antwort = _api(_client(verwaltung), tenant, e.ZUGANG_ZURUECKZIEHEN, {"api_token": str(fremder.pk)})

        assert antwort.status_code == 404
        assert antwort.json()["detail"] == e.ZUGANG_UNBEKANNT
        fremder.refresh_from_db()
        assert fremder.is_active

    def test_access_token_braucht_api_zugang(self, tenant: SessionTenant) -> None:
        mit = konto(tenant, can_manage_settings=True, can_access_api=True)[0]
        ohne = konto(tenant, can_manage_settings=True)[0]
        app = h.anwendung(name="Ratsapp", scopes=["openid", catalog.SITZUNG_SCHREIBEN])[0]
        scope = f"openid {catalog.SITZUNG_SCHREIBEN}"

        with h.eingeschaltet():
            for person in (mit, ohne):
                enable_2fa(person)
            erlaubt = _api(
                Client(),
                tenant,
                e.ERINNERUNGEN,
                ERINNERUNGEN,
                Authorization=f"Bearer {h.access_token(app, mit, scope=scope)}",
            )
            verwehrt = _api(
                Client(),
                tenant,
                e.ERINNERUNGEN,
                ERINNERUNGEN,
                Authorization=f"Bearer {h.access_token(app, ohne, scope=scope)}",
            )

        assert erlaubt.status_code == 201, erlaubt.content
        assert verwehrt.status_code == 403
        assert verwehrt.json()["detail"] == befehle.KEIN_API_ZUGANG

    def test_sicherheit_und_zugaenge_nur_die_person_selbst(self, tenant: SessionTenant) -> None:
        """Sicherheitsprüfung OIDC (#1206): auch mit Recht und API-Zugang nie über das Token einer Anwendung."""
        mit = konto(tenant, can_manage_settings=True, can_access_api=True)[0]
        app = h.anwendung(name="Ratsapp", scopes=["openid", catalog.SITZUNG_SCHREIBEN])[0]
        scope = f"openid {catalog.SITZUNG_SCHREIBEN}"

        with h.eingeschaltet():
            enable_2fa(mit)
            antworten = [
                _api(Client(), tenant, befehl, inhalt, Authorization=f"Bearer {h.access_token(app, mit, scope=scope)}")
                for befehl, inhalt in (
                    (e.ZWEI_FAKTOR, {"required": False}),
                    (e.ZUGANG_ANLEGEN, {"name": "Fraktion", "token": TOKEN}),
                    (e.ZUGANG_ERNEUERN, {"api_token": str(uuid.uuid4()), "token": TOKEN}),
                    (e.LOESCHLAUF, {"dry_run": True}),
                )
            ]

        for antwort in antworten:
            assert antwort.status_code == 403, antwort.content
            assert antwort.json()["detail"] == channel.NUR_PERSON_MELDUNG
        assert not SessionAPIToken.objects.exists()
