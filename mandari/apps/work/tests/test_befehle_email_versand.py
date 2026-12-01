# SPDX-License-Identifier: AGPL-3.0-or-later
"""
E-Mail-Versand der Organisation als Befehle (Issue #1590, Einstellungen › E-Mail).

``work.organization.update_mail_delivery`` und ``work.organization.send_test_mail`` auf beiden Wegen: über die Seite
(``work:organization_email_settings``) und über ``POST /api/mandari/v1/work/<organisation>/befehle/<befehl>/v1``. Dazu
die Hinweise der Seite (kein Server, verworfenes Passwort), die Regeln des Dienstes, fehlendes Recht und dass das
Passwort weder in Quittung noch Protokoll noch Idempotenzspeicher lesbar steht.
"""

from __future__ import annotations

import socket
from collections.abc import Iterator
from typing import Any

import pytest
from django.core import mail
from django.core.cache import cache
from django.urls import reverse

from apps.events.models import IdempotencyKey
from apps.tenants.models import Organization
from apps.work import befehle
from apps.work.befehle import email_versand
from apps.work.faction.models import FactionAuditLog

from .befehlshilfen import angemeldet, api, ist_freigegebene_fachfunktion, meldungen

pytestmark = pytest.mark.django_db

PASSWORT = "Geheim-Passwort-42"


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def _dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """DNS ohne Netz: der Server des Tests ist öffentlich, der interne nicht."""
    tabelle = {"mail.example.org": "93.184.216.34", "intern.example.org": "10.0.0.5"}

    def getaddrinfo(host: str, *args: Any, **kwargs: Any) -> list[Any]:
        if host not in tabelle:
            raise socket.gaierror("unbekannt")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (tabelle[host], 0))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


@pytest.fixture
def verwaltung(org: Any, make_member: Any) -> Any:
    return make_member(org, ["dashboard.view", "organization.view", "organization.edit"], email="v@example.org")


def _seite(user: Any, org: Any, **daten: Any) -> Any:
    return angemeldet(user).post(reverse("work:organization_email_settings", kwargs={"org_slug": org.slug}), daten)


def _org(org: Any) -> Organization:
    return Organization.objects.get(pk=org.pk)


SMTP = {
    "mail_sender_mode": "smtp",
    "smtp_host": "mail.example.org",
    "smtp_port": "587",
    "smtp_username": "fraktion",
    "smtp_use_tls": "on",
    "smtp_from_email": "info@example.org",
    "smtp_from_name": "Fraktion",
    "smtp_password": PASSWORT,
}


def test_beide_befehle_sind_freigegeben() -> None:
    assert ist_freigegebene_fachfunktion(email_versand.EINSTELLUNGEN, email_versand.einstellungen)
    assert ist_freigegebene_fachfunktion(email_versand.TESTMAIL, email_versand.testmail)


class TestEinstellungen:
    def test_ueber_die_seite(self, org: Any, verwaltung: Any) -> None:
        antwort = _seite(verwaltung.user, org, **SMTP)

        assert meldungen(antwort) == ["E-Mail-Einstellungen gespeichert."]
        neu = _org(org)
        assert (neu.mail_sender_mode, neu.smtp_host, neu.smtp_port, neu.smtp_username) == (
            "smtp",
            "mail.example.org",
            587,
            "fraktion",
        )
        assert neu.get_smtp_password() == PASSWORT
        eintrag = FactionAuditLog.objects.get(organization=org, object_id=org.pk, action="update")
        assert eintrag.changes == {
            "bereich": "email",
            "versandweg": "smtp",
            "passwort_hinterlegt": True,
            "weg": "oberflaeche",
        }
        assert PASSWORT not in str(eintrag.changes)

    def test_hinweise_der_seite(self, org: Any, verwaltung: Any) -> None:
        _seite(verwaltung.user, org, **SMTP)

        ohne_server = _seite(verwaltung.user, org, mail_sender_mode="smtp", smtp_port="587")
        assert meldungen(ohne_server) == [
            "Eigenes SMTP ist aktiviert, aber kein Server hinterlegt — bis dahin läuft der Versand über mandari.",
            "Server, Port oder Benutzer haben sich geändert – das gespeicherte Passwort wurde verworfen. "
            "Bitte geben Sie es erneut ein.",
            "E-Mail-Einstellungen gespeichert.",
        ]
        assert not _org(org).smtp_password_encrypted

    def test_ueber_die_schnittstelle_nur_genannte_felder(self, org: Any, verwaltung: Any) -> None:
        _seite(verwaltung.user, org, **SMTP)

        antwort = api(verwaltung.user, org, email_versand.EINSTELLUNGEN, {"smtp_from_name": "Neue Fraktion"})

        assert antwort.status_code == 201, antwort.content
        assert antwort.json()["data"] == {"server_missing": False, "password_discarded": False}
        neu = _org(org)
        assert (neu.smtp_from_name, neu.smtp_host) == ("Neue Fraktion", "mail.example.org")
        assert neu.get_smtp_password() == PASSWORT

    def test_passwort_nicht_lesbar_im_idempotenzspeicher(self, org: Any, verwaltung: Any) -> None:
        antwort = api(
            verwaltung.user,
            org,
            email_versand.EINSTELLUNGEN,
            {"mail_sender_mode": "smtp", "smtp_host": "mail.example.org", "smtp_password": PASSWORT},
        )
        assert antwort.status_code == 201
        assert PASSWORT not in antwort.content.decode()
        for eintrag in IdempotencyKey.objects.all():
            assert PASSWORT not in str(eintrag.response) and PASSWORT not in eintrag.request_hash

    def test_interner_server_mit_dem_satz_der_seite(self, org: Any, verwaltung: Any) -> None:
        antwort = _seite(verwaltung.user, org, **{**SMTP, "smtp_host": "intern.example.org"})
        assert meldungen(antwort)[0].startswith("Dieser SMTP-Server ist nicht möglich")
        problem = api(verwaltung.user, org, email_versand.EINSTELLUNGEN, {"smtp_host": "intern.example.org"})
        assert problem.status_code == 422
        assert problem.json()["detail"].startswith("Dieser SMTP-Server ist nicht möglich")
        assert _org(org).smtp_host == ""

    def test_ungueltiger_versandweg_und_port_422(self, org: Any, verwaltung: Any) -> None:
        assert api(verwaltung.user, org, email_versand.EINSTELLUNGEN, {"mail_sender_mode": "fax"}).status_code == 422
        assert api(verwaltung.user, org, email_versand.EINSTELLUNGEN, {"smtp_port": 0}).status_code == 422

    def test_ohne_recht_403(self, org: Any, make_member: Any) -> None:
        leser = make_member(org, ["dashboard.view", "organization.view"], email="l@example.org")
        problem = api(leser.user, org, email_versand.EINSTELLUNGEN, {"smtp_host": "mail.example.org"})
        assert (problem.status_code, problem.json()["detail"]) == (403, befehle.KEIN_RECHT)
        assert _org(org).smtp_host == ""


class TestTestmail:
    def test_ueber_die_seite(self, org: Any, verwaltung: Any) -> None:
        antwort = _seite(verwaltung.user, org, action="send_test")

        assert meldungen(antwort) == ["Testmail an v@example.org versendet (Versandweg: mandari-Standard)."]
        assert [nachricht.to for nachricht in mail.outbox] == [["v@example.org"]]

    def test_ueber_die_schnittstelle(self, org: Any, verwaltung: Any) -> None:
        antwort = api(verwaltung.user, org, email_versand.TESTMAIL, {})
        assert antwort.status_code == 201, antwort.content
        assert antwort.json()["data"] == {"route": "mandari"}
        assert len(mail.outbox) == 1

    def test_ohne_recht_keine_mail(self, org: Any, make_member: Any) -> None:
        leser = make_member(org, ["dashboard.view"], email="l@example.org")
        assert api(leser.user, org, email_versand.TESTMAIL, {}).status_code == 403
        assert mail.outbox == []
