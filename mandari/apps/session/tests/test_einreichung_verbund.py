# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einreichen aus einer anderen mandari-Installation (Issue #542, ``apps/session/api/verbund.py``).

Der ``HttpClient`` der anderen Installation sendet ``submission.submit`` und ``submission.withdraw`` an
``/api/v1/befehle/…`` mit dem Einreichungs-Token der Verwaltung. Geprüft über den Django-Testclient
(``DjangoTransport``): Verbindung prüfen, Quittung, Wiederholung mit demselben Schlüssel, Pflicht-Header, Mandant aus
dem Token, nur die beiden Befehle, Ablehnungen des Tokens (unbekannt, ohne Einreichungsrecht, IP-Adresse,
Ratenlimit) und der Rückmeldestand mit demselben Token über die Session-API v1.
"""

from __future__ import annotations

import uuid
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.test import Client

from apps.session.models import SessionAPIToken, SessionApplication, SessionTenant
from hub.commands import Command, CommandError, HttpClient
from hub.commands.tests.hilfen import DjangoTransport

pytestmark = pytest.mark.django_db

BASIS = "https://ris.musterstadt.example/api/v1/befehle/"
INHALT: dict[str, Any] = {
    "application_type": "motion",
    "title": "Mehr Bänke im Stadtpark",
    "resolution_proposal": "Zehn Bänke aufstellen.",
    "justification": "Aufenthaltsqualität.",
    "submitter": {"name": "Erika Mustermann", "email": "erika@example.org"},
}


@pytest.fixture(autouse=True)
def _cache() -> Any:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


@pytest.fixture
def token(tenant: SessionTenant) -> tuple[SessionAPIToken, str]:
    return cast(
        tuple[SessionAPIToken, str], SessionAPIToken.create_token(tenant, "Fraktion A", can_submit_applications=True)
    )


def _client(roh: str) -> HttpClient:
    return HttpClient(BASIS, roh, transport=DjangoTransport())


def _befehl(
    tenant: SessionTenant, *, key: str = "schluessel-1", name: str = "submission.submit", **felder: Any
) -> Command:
    return Command(
        name=name,
        body={**INHALT, **felder} if name == "submission.submit" else felder,
        idempotency_key=key,
        tenant_ref=f"session:{tenant.pk}",
        actor_ref=None,
    )


def _abgelehnt(client: HttpClient, command: Command) -> Any:
    with pytest.raises(CommandError) as fehler:
        client.send(command)
    return fehler.value.problem


def _verbindung(roh: str | None, *, ip: str | None = None) -> Any:
    headers = {"Authorization": f"Bearer {roh}"} if roh else {}
    if ip is None:
        return Client().get("/api/v1/befehle/", headers=headers)
    return Client(REMOTE_ADDR=ip).get("/api/v1/befehle/", headers=headers)


# =============================================================================
# Verbindung prüfen
# =============================================================================


def test_verbindung_nennt_mandant_befehle_und_rueckmeldung(tenant: SessionTenant, token: Any) -> None:
    antwort = _verbindung(token[1])

    assert antwort.status_code == 200, antwort.content
    assert antwort["Cache-Control"] == "no-store"
    assert antwort.json() == {
        "mandant": f"session:{tenant.pk}",
        "name": "Stadt Musterstadt",
        "kurzname": "musterstadt",
        "befehle": ["submission.submit", "submission.withdraw"],
        "rueckmeldung": "http://testserver/api/v1/session/musterstadt/applications/{id}/feedback/",
    }


@pytest.mark.parametrize(
    ("kopf", "status"),
    [(None, 401), ("x" * 64, 401), ("zu-kurz", 401)],
)
def test_verbindung_ohne_gueltiges_token(tenant: SessionTenant, kopf: str | None, status: int) -> None:
    antwort = _verbindung(kopf)
    assert antwort.status_code == status
    assert antwort["Content-Type"].startswith("application/problem+json")
    assert "WWW-Authenticate" in antwort


def test_token_ohne_einreichungsrecht_deaktiviert_oder_mandant_aus(tenant: SessionTenant) -> None:
    _, nur_lesen = SessionAPIToken.create_token(tenant, "Lesen", can_read_meetings=True, can_submit_applications=False)
    assert _verbindung(nur_lesen).status_code == 403

    zugang, roh = SessionAPIToken.create_token(tenant, "Fraktion B", can_submit_applications=True)
    zugang.is_active = False
    zugang.save(update_fields=["is_active"])
    assert _verbindung(roh).status_code == 401

    _, roh = SessionAPIToken.create_token(tenant, "Fraktion C", can_submit_applications=True)
    tenant.is_active = False
    tenant.save(update_fields=["is_active"])
    assert _verbindung(roh).status_code == 401


def test_ip_beschraenkung_und_ratenlimit_des_tokens(tenant: SessionTenant) -> None:
    _, roh = SessionAPIToken.create_token(
        tenant, "Fraktion B", can_submit_applications=True, allowed_ips="192.0.2.10", rate_limit_per_minute=2
    )
    assert _verbindung(roh).status_code == 403
    assert _verbindung(roh, ip="192.0.2.10").status_code == 200

    _, roh = SessionAPIToken.create_token(tenant, "Fraktion C", can_submit_applications=True, rate_limit_per_minute=1)
    assert _verbindung(roh).status_code == 200
    antwort = _verbindung(roh)
    assert antwort.status_code == 429
    assert antwort["Retry-After"] == "60"


def test_nur_get(token: Any) -> None:
    antwort = Client().post("/api/v1/befehle/", headers={"Authorization": f"Bearer {token[1]}"})
    assert antwort.status_code == 405
    assert antwort["Allow"] == "GET"


# =============================================================================
# Befehle über HTTP
# =============================================================================


def test_einreichen_quittung_und_wiederholung(tenant: SessionTenant, token: Any) -> None:
    client = _client(token[1])

    quittung = client.send(_befehl(tenant))
    wiederholt = client.send(_befehl(tenant))

    assert quittung == wiederholt
    antrag = SessionApplication.objects.get(pk=str(quittung.aggregate_id))
    assert quittung.reference == antrag.reference
    # Die Einreichung gehört zum Token; eine Organisation der anderen Installation kennt Session nicht
    assert (antrag.submitted_via_token_id, antrag.submitting_organization_id) == (token[0].pk, None)
    assert SessionApplication.objects.filter(tenant=tenant).count() == 1

    problem = _abgelehnt(client, _befehl(tenant, title="Anderer Titel"))
    assert (problem.status, problem.kind) == (422, "idempotenzschluessel-wiederverwendet")


def test_idempotency_key_ist_pflicht(token: Any) -> None:
    antwort = Client().post(
        f"{BASIS.removeprefix('https://ris.musterstadt.example')}submission.submit/v1",
        data=INHALT,
        content_type="application/json",
        headers={"Authorization": f"Bearer {token[1]}"},
    )
    assert antwort.status_code == 400
    assert antwort.json()["type"].endswith("/idempotenzschluessel-fehlt")


def test_mandant_kommt_aus_dem_token(tenant: SessionTenant, token: Any) -> None:
    anderer = SessionTenant.objects.create(name="Stadt Anderswo", slug="anderswo")

    problem = _abgelehnt(_client(token[1]), _befehl(anderer))

    assert (problem.status, problem.kind) == (403, "keine-berechtigung")
    assert not SessionApplication.objects.exists()


def test_nur_einreichen_und_zuruecknehmen(tenant: SessionTenant, token: Any) -> None:
    befehl = _befehl(tenant, name="invitation.acknowledge", meeting=str(uuid.uuid4()), person=str(uuid.uuid4()))
    problem = _abgelehnt(_client(token[1]), befehl)
    assert (problem.status, problem.kind) == (403, "keine-berechtigung")


def test_zuruecknehmen_mit_demselben_token(tenant: SessionTenant, token: Any) -> None:
    client = _client(token[1])
    quittung = client.send(_befehl(tenant))

    client.send(_befehl(tenant, key="ruecknahme-1", name="submission.withdraw", submission=str(quittung.aggregate_id)))

    assert SessionApplication.objects.get(pk=str(quittung.aggregate_id)).status == "withdrawn"


def test_unbekanntes_token(tenant: SessionTenant) -> None:
    problem = _abgelehnt(_client("y" * 64), _befehl(tenant))
    assert (problem.status, problem.kind) == (401, "nicht-authentifiziert")


# =============================================================================
# Rückmeldestand mit demselben Token (Session-API v1)
# =============================================================================


def test_rueckmeldestand_mit_stabilen_kennungen(tenant: SessionTenant, token: Any) -> None:
    quittung = _client(token[1]).send(_befehl(tenant))
    adresse = _verbindung(token[1]).json()["rueckmeldung"].replace("{id}", str(quittung.aggregate_id))

    antwort = Client().get(adresse.removeprefix("http://testserver"), headers={"Authorization": f"Bearer {token[1]}"})

    assert antwort.status_code == 200, antwort.content
    stand = antwort.json()
    assert (stand["id"], stand["reference"], stand["tenant_name"]) == (
        str(quittung.aggregate_id),
        quittung.reference,
        "Stadt Musterstadt",
    )
    assert stand["status"] == "submitted"
