# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungsgeld, Stammdaten als Befehle (Issue #1589, ``apps/session/befehle/sitzungsgeld.py``).

Die Oberfläche prüfen die bisherigen Tests (``test_auftraggeberkonto_protokoll.py``, ``test_sepa_export.py``,
``test_neues_design_teil2a.py`` u. a.); sie rufen jetzt dieselben Befehle auf. Hier steht der Weg über die gemeinsame
Schnittstelle: Sätze, Auftraggeberkonto, Monatspauschalen und ihre Zuordnung, dazu Rechte, Mandantentrennung und
Regelverstöße (422 ``unzulaessig`` mit dem Satz der Oberfläche).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any, cast

import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts.models import User
from apps.common.tests.factories import UserFactory
from apps.session import befehle
from apps.session.befehle import sitzungsgeld as s
from apps.session.models import (
    SessionAllowanceRate,
    SessionMonthlyRate,
    SessionOrganization,
    SessionPerson,
    SessionPersonMonthlyRate,
    SessionRole,
    SessionTenant,
    SessionUser,
)
from hub.commands import get_dispatcher

pytestmark = pytest.mark.django_db

IBAN = "DE89370400440532013000"


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


def konto(tenant: SessionTenant, **rechte: bool) -> User:
    user = cast(User, UserFactory())  # type: ignore[no-untyped-call]
    session_user = SessionUser.objects.create(user=user, tenant=tenant, is_active=True)
    rolle = SessionRole.objects.create(tenant=tenant, name=f"Rolle {uuid.uuid4().hex[:8]}", **rechte)
    session_user.roles.add(rolle)
    return user


@pytest.fixture
def kaemmerei(tenant: SessionTenant) -> User:
    return konto(tenant, can_manage_allowances=True)


def api(user: User, tenant: SessionTenant, befehl: str, inhalt: dict[str, Any]) -> Any:
    client = Client()
    client.force_login(user)
    return client.post(
        f"/api/mandari/v1/session/{tenant.slug}/befehle/{befehl}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )


ALLE = [
    (s.SATZ_SETZEN, s.satz_setzen),
    (s.SATZ_LOESCHEN, s.satz_loeschen),
    (s.AUFTRAGGEBER_SETZEN, s.auftraggeber_setzen),
    (s.PAUSCHALE_ANLEGEN, s.pauschale_anlegen),
    (s.PAUSCHALE_AENDERN, s.pauschale_aendern),
    (s.PAUSCHALE_LOESCHEN, s.pauschale_loeschen),
    (s.ZUORDNEN, s.zuordnen),
    (s.ZUORDNUNG_LOESCHEN, s.zuordnung_loeschen),
]


@pytest.mark.parametrize(("name", "fachfunktion"), ALLE)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: Any) -> None:
    assert get_dispatcher().handlers[(name, 1)].__wrapped__ is fachfunktion  # type: ignore[attr-defined]
    assert get_dispatcher().exposure(name, 1) == befehle.FREIGABE


def test_satz_setzen_aendern_loeschen(tenant: SessionTenant, kaemmerei: User) -> None:
    rat = SessionOrganization.objects.create(tenant=tenant, name="Rat")
    antwort = api(kaemmerei, tenant, s.SATZ_SETZEN, {"organization": str(rat.pk), "role": "member", "amount": "25,50"})
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"] == {"betrag": "25,50"}
    # Derselbe Satz ändert sich statt doppelt zu entstehen
    assert api(kaemmerei, tenant, s.SATZ_SETZEN, {"organization": str(rat.pk), "amount": "30.00"}).status_code == 201
    satz = SessionAllowanceRate.objects.get(organization=rat, role="member")
    assert satz.amount == Decimal("30.00")

    falsch = api(kaemmerei, tenant, s.SATZ_SETZEN, {"organization": str(rat.pk), "amount": "viel"})
    assert falsch.status_code == 422 and falsch.json()["detail"] == s.SATZ_BETRAG

    assert api(kaemmerei, tenant, s.SATZ_LOESCHEN, {"allowance_rate": str(satz.pk)}).status_code == 201
    assert not SessionAllowanceRate.objects.exists()


def test_auftraggeberkonto_mit_pruefziffer(tenant: SessionTenant, kaemmerei: User) -> None:
    falsch = api(
        kaemmerei, tenant, s.AUFTRAGGEBER_SETZEN, {"debtor_name": "Kasse", "debtor_iban": "DE00 1234", "debtor_bic": ""}
    )
    assert falsch.status_code == 422 and falsch.json()["detail"] == s.IBAN_UNGUELTIG

    antwort = api(
        kaemmerei,
        tenant,
        s.AUFTRAGGEBER_SETZEN,
        {"debtor_name": " Stadtkasse ", "debtor_iban": "de89 3704 0044 0532 0130 00", "debtor_bic": "cobadeffxxx"},
    )
    assert antwort.status_code == 201, antwort.content
    tenant.refresh_from_db()
    assert tenant.settings["allowances"] == {
        "debtor_name": "Stadtkasse",
        "debtor_iban": IBAN,
        "debtor_bic": "COBADEFFXXX",
    }
    assert IBAN not in antwort.content.decode()


def test_monatspauschale_anlegen_aendern_loeschen(tenant: SessionTenant, kaemmerei: User) -> None:
    antwort = api(kaemmerei, tenant, s.PAUSCHALE_ANLEGEN, {"name": "Fraktionsvorsitz", "amount": "150,00"})
    assert antwort.status_code == 201, antwort.content
    pauschale = SessionMonthlyRate.objects.get(pk=antwort.json()["reference"])
    assert pauschale.is_active and pauschale.amount == Decimal("150.00")

    doppelt = api(kaemmerei, tenant, s.PAUSCHALE_ANLEGEN, {"name": "fraktionsvorsitz", "amount": "1"})
    assert doppelt.status_code == 422 and "gibt es bereits" in doppelt.json()["detail"]
    zu_hoch = api(kaemmerei, tenant, s.PAUSCHALE_ANLEGEN, {"name": "Teuer", "amount": "100000"})
    assert zu_hoch.status_code == 422 and zu_hoch.json()["detail"] == s.PAUSCHALE_BETRAG

    deaktiviert = api(kaemmerei, tenant, s.PAUSCHALE_AENDERN, {"monthly_rate": str(pauschale.pk), "is_active": False})
    assert deaktiviert.status_code == 201 and deaktiviert.json()["data"] == {"aktiv": False}
    pauschale.refresh_from_db()
    assert not pauschale.is_active and pauschale.amount == Decimal("150.00")

    assert api(kaemmerei, tenant, s.PAUSCHALE_LOESCHEN, {"monthly_rate": str(pauschale.pk)}).status_code == 201
    assert not SessionMonthlyRate.objects.exists()


def test_zuordnen_und_entfernen(tenant: SessionTenant, kaemmerei: User) -> None:
    person = SessionPerson.objects.create(tenant=tenant, given_name="Erika", family_name="Muster")
    pauschale = SessionMonthlyRate.objects.create(tenant=tenant, name="Vorsitz", amount=Decimal("100"))
    inhalt = {"person": str(person.pk), "monthly_rate": str(pauschale.pk), "start_date": "2026-11-01"}

    antwort = api(kaemmerei, tenant, s.ZUORDNEN, inhalt)
    assert antwort.status_code == 201, antwort.content
    assert api(kaemmerei, tenant, s.ZUORDNEN, {**inhalt, "end_date": "2027-10-31"}).status_code == 201
    zuordnung = SessionPersonMonthlyRate.objects.get(person=person)
    assert str(zuordnung.end_date) == "2027-10-31"

    fremd = SessionPerson.objects.create(
        tenant=SessionTenant.objects.create(name="Fremd", slug="fremd"), given_name="F", family_name="F"
    )
    abgelehnt = api(kaemmerei, tenant, s.ZUORDNEN, {**inhalt, "person": str(fremd.pk)})
    assert abgelehnt.status_code == 422 and abgelehnt.json()["detail"] == s.PERSON_ODER_PAUSCHALE

    assert api(kaemmerei, tenant, s.ZUORDNUNG_LOESCHEN, {"assignment": str(zuordnung.pk)}).status_code == 201
    assert not SessionPersonMonthlyRate.objects.exists()


def test_nur_mit_recht_und_im_eigenen_mandanten(tenant: SessionTenant) -> None:
    pauschale = SessionMonthlyRate.objects.create(tenant=tenant, name="Vorsitz", amount=Decimal("100"))
    leser = konto(tenant, can_view_meetings=True)
    assert api(leser, tenant, s.PAUSCHALE_LOESCHEN, {"monthly_rate": str(pauschale.pk)}).status_code == 403

    fremd = SessionTenant.objects.create(name="Fremd", slug="fremd")
    fremde_kaemmerei = konto(fremd, can_manage_allowances=True)
    assert api(fremde_kaemmerei, fremd, s.PAUSCHALE_LOESCHEN, {"monthly_rate": str(pauschale.pk)}).status_code == 404
    assert SessionMonthlyRate.objects.filter(pk=pauschale.pk).exists()
