# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vier-Augen-Prinzip, Genehmigungsweg der Niederschrift und Vertretungen als Befehle (Issue #1589,
``apps/session/befehle/freigaben.py``).

Jeder Befehl über beide Wege: die Einstellungsseiten und die gemeinsame Schnittstelle. Dazu die Ablehnungen (Recht
fehlt, fremder Mandant, Vertrag) und die Regeln der Vertretung (Zeitraum, Umfang, keine Rechteausweitung). Was die
Vertretung bewirkt, prüft ``test_vier_augen_vertretung.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.session.befehle import freigaben as fg
from apps.session.models import SessionAuditLog, SessionDelegation, SessionTenant

from .befehle_hilfen import api, formular, konto, pruefe_ablehnungen, pruefe_freigabe

pytestmark = pytest.mark.django_db

ALLE = [
    (fg.VIER_AUGEN, fg.vier_augen),
    (fg.GENEHMIGUNGSWEG, fg.genehmigungsweg),
    (fg.VERTRETUNG_EINTRAGEN, fg.vertretung_eintragen),
    (fg.VERTRETUNG_AUFHEBEN, fg.vertretung_aufheben),
]


def heute() -> date:
    """Heute, bei jedem Aufruf neu: nicht beim Import rechnen (test_testdaten_ohne_importdatum.py)."""
    return timezone.localdate()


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


def url(tenant: SessionTenant, pfad: str) -> str:
    return f"/session/{tenant.slug}{pfad}"


@pytest.mark.parametrize(("name", "fachfunktion"), ALLE)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: Any) -> None:
    pruefe_freigabe(name, fachfunktion)


@pytest.mark.parametrize("name", [name for name, _ in ALLE])
def test_ablehnungen_jedes_befehls(tenant: SessionTenant, fremd: SessionTenant, name: str) -> None:
    pruefe_ablehnungen(tenant, fremd, name, is_admin=True)


# =============================================================================
# Vier-Augen-Prinzip und Genehmigungsweg
# =============================================================================


def test_vier_augen_ueber_beide_wege(tenant: SessionTenant) -> None:
    SessionTenant.objects.filter(pk=tenant.pk).update(four_eyes_allowances=True)
    verwaltung, person = konto(tenant, can_manage_settings=True)
    antwort, meldungen = formular(
        verwaltung, url(tenant, "/settings/four-eyes/"), {"four_eyes_papers": "always", "four_eyes_protocols": "on"}
    )
    assert antwort["Location"] == url(tenant, "/settings/four-eyes/")
    assert meldungen[0] == "Einstellungen zum Vier-Augen-Prinzip gespeichert."
    assert meldungen[1].startswith("Sitzungsgeld und Pauschalen darf jetzt auch genehmigen")
    tenant.refresh_from_db()
    assert (tenant.four_eyes_papers, tenant.four_eyes_protocols, tenant.four_eyes_allowances) == ("always", True, False)
    eintrag = SessionAuditLog.objects.get(tenant=tenant, model_name="SessionTenant", user=person)
    assert eintrag.changes["four_eyes_papers"] == {"alt": "off", "neu": "always"}

    inhalt = {
        "four_eyes_papers": "off",
        "four_eyes_protocols": True,
        "four_eyes_allowances": True,
        "four_eyes_forwardings": True,
    }
    antwort = api(verwaltung, tenant, fg.VIER_AUGEN, inhalt)
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"] == {
        "geaendert": ["four_eyes_allowances", "four_eyes_forwardings", "four_eyes_papers"]
    }


def test_genehmigungsweg_ueber_beide_wege(tenant: SessionTenant) -> None:
    verwaltung, _ = konto(tenant, can_manage_settings=True)
    _, meldungen = formular(
        verwaltung, url(tenant, "/settings/protocol-approval/"), {"protocol_approval_mode": "direct"}
    )
    assert meldungen == ["Genehmigungsweg der Niederschrift gespeichert."]
    tenant.refresh_from_db()
    assert tenant.protocol_approval_mode == "direct"

    antwort = api(verwaltung, tenant, fg.GENEHMIGUNGSWEG, {"protocol_approval_mode": "follow_up"})
    assert antwort.status_code == 201
    tenant.refresh_from_db()
    assert tenant.protocol_approval_mode == "follow_up"
    _, meldungen = formular(verwaltung, url(tenant, "/settings/protocol-approval/"), {"protocol_approval_mode": "x"})
    assert meldungen == [fg.GENEHMIGUNGSWEG_UNBEKANNT]


# =============================================================================
# Vertretungen
# =============================================================================


def test_vertretung_eintragen_und_aufheben_ueber_beide_wege(tenant: SessionTenant) -> None:
    benutzerverwaltung, _ = konto(tenant, can_manage_users=True)
    _, leitung = konto(tenant, can_approve_papers=True)
    _, vertretung = konto(tenant, can_approve_papers=True)
    ende = heute() + timedelta(days=7)

    antwort, meldungen = formular(
        benutzerverwaltung,
        url(tenant, "/settings/delegations/create/"),
        {
            "principal": str(leitung.pk),
            "deputy": str(vertretung.pk),
            "start_date": heute().isoformat(),
            "end_date": ende.isoformat(),
            "scopes": ["approvals", "unbekannt"],
        },
    )
    assert antwort["Location"] == url(tenant, "/settings/delegations/")
    delegation = SessionDelegation.objects.get(tenant=tenant)
    assert meldungen == [f"Vertretung eingetragen: {fg.beschreibung(delegation)}."]
    assert (delegation.scope_approvals, delegation.scope_worklist) == (True, False)

    _, meldungen = formular(benutzerverwaltung, url(tenant, f"/settings/delegations/{delegation.pk}/revoke/"))
    assert meldungen == [f"Vertretung aufgehoben: {fg.beschreibung(delegation)}."]
    _, meldungen = formular(benutzerverwaltung, url(tenant, f"/settings/delegations/{delegation.pk}/revoke/"))
    assert meldungen == [fg.SCHON_AUFGEHOBEN]

    inhalt = {
        "principal": str(leitung.pk),
        "deputy": str(vertretung.pk),
        "start_date": heute().isoformat(),
        "end_date": ende.isoformat(),
        "scopes": ["worklist", "notifications"],
    }
    antwort = api(benutzerverwaltung, tenant, fg.VERTRETUNG_EINTRAGEN, inhalt)
    assert antwort.status_code == 201, antwort.content
    neue = SessionDelegation.objects.get(pk=antwort.json()["aggregate_id"])
    antwort = api(benutzerverwaltung, tenant, fg.VERTRETUNG_AUFHEBEN, {"delegation": str(neue.pk)})
    assert antwort.status_code == 201
    nochmal = api(benutzerverwaltung, tenant, fg.VERTRETUNG_AUFHEBEN, {"delegation": str(neue.pk)})
    assert nochmal.status_code == 409 and nochmal.json()["detail"] == fg.SCHON_AUFGEHOBEN


def test_regeln_der_vertretung(tenant: SessionTenant, fremd: SessionTenant) -> None:
    benutzerverwaltung, ich = konto(tenant, can_manage_users=True)
    _, leitung = konto(tenant, can_approve_papers=True)
    _, fremde = konto(fremd)
    zeitraum = {"start_date": heute().isoformat(), "end_date": (heute() + timedelta(days=3)).isoformat()}

    # Sich selbst als Vertretung trägt nur ein Administrator ein
    inhalt = {"principal": str(leitung.pk), "deputy": str(ich.pk), "scopes": ["worklist"], **zeitraum}
    antwort = api(benutzerverwaltung, tenant, fg.VERTRETUNG_EINTRAGEN, inhalt)
    assert antwort.status_code == 422 and antwort.json()["type"].endswith("/unzulaessig")
    # Personen eines anderen Mandanten gibt es hier nicht
    inhalt = {"principal": str(leitung.pk), "deputy": str(fremde.pk), "scopes": ["worklist"], **zeitraum}
    antwort = api(benutzerverwaltung, tenant, fg.VERTRETUNG_EINTRAGEN, inhalt)
    assert antwort.status_code == 422 and antwort.json()["detail"] == fg.PERSONEN_FEHLEN
    assert not SessionDelegation.objects.exists()

    _, meldungen = formular(
        benutzerverwaltung,
        url(tenant, "/settings/delegations/create/"),
        {"principal": str(leitung.pk), "deputy": "", "start_date": "", "end_date": ""},
    )
    assert meldungen == [fg.PERSONEN_FEHLEN]
    _, meldungen = formular(
        benutzerverwaltung,
        url(tenant, "/settings/delegations/create/"),
        {"principal": str(leitung.pk), "deputy": str(ich.pk), "start_date": "2026-02-30", "end_date": ""},
    )
    assert meldungen == [fg.ZEITRAUM_FEHLT]


def test_vertretung_eines_anderen_mandanten(tenant: SessionTenant, fremd: SessionTenant) -> None:
    _, a = konto(fremd)
    _, b = konto(fremd)
    fremde = SessionDelegation.objects.create(
        tenant=fremd, principal=a, deputy=b, start_date=heute(), end_date=heute() + timedelta(days=1)
    )
    benutzerverwaltung, _ = konto(tenant, can_manage_users=True)
    antwort = api(benutzerverwaltung, tenant, fg.VERTRETUNG_AUFHEBEN, {"delegation": str(fremde.pk)})
    assert antwort.status_code == 404
    fremde.refresh_from_db()
    assert fremde.revoked_at is None
