# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Kontakt- und Bankdaten der Session-Person mit dem Personenschlüssel (Issue #1696): Umzug aus der bisherigen Ablage,
Rückweg, ausgeschaltete Verschlüsselung, Ausfall des Tresors und die Sperre der Migration.
"""

from __future__ import annotations

import importlib
import io
import json
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from django.apps import apps as django_apps
from django.core.cache import cache
from django.db import models
from django.db.models.functions import Cast
from django.test import Client, override_settings

from apps.common.encryption import TenantEncryption
from apps.common.feldverschluesselung import ART_PERSON, PRAEFIX, Unlesbar
from apps.common.management.commands.inhalte_verschluesseln import Command
from apps.session.befehle import personen
from apps.session.models import SessionPerson, SessionTenant
from apps.session.tests.test_befehle_textbausteine import konto
from apps.tresor import dienst
from apps.tresor.models import Personenschluessel

pytestmark = pytest.mark.django_db

IBAN = "DE89370400440532013000"
MIGRATION = "apps.session.migrations.0078_session_person_personenschluessel"


@pytest.fixture(autouse=True)
def _frisch() -> Iterator[None]:
    cache.clear()
    dienst.cache_leeren()
    yield
    cache.clear()
    dienst.cache_leeren()


@pytest.fixture
def tenant() -> SessionTenant:
    return SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")


def _roh(pk: Any, feld: str) -> str:
    return str(
        SessionPerson._base_manager.filter(pk=pk)
        .annotate(_roh=Cast(feld, output_field=models.TextField()))
        .values_list("_roh", flat=True)
        .get()
    )


def _person(tenant: SessionTenant, **felder: Any) -> Any:
    return SessionPerson.objects.create(tenant=tenant, given_name="Erika", family_name="Mustermann", **felder)


def _umzug(*, rueckwaerts: bool = False, dry_run: bool = False) -> str:
    ausgabe = io.StringIO()
    Command(stdout=ausgabe)._session_person_umzug(rueckwaerts, dry_run)
    return ausgabe.getvalue()


def _api(tenant: SessionTenant, befehl: str, inhalt: dict[str, Any]) -> Any:
    client = Client()
    client.force_login(konto(tenant, can_manage_organizations=True)[0])
    return client.post(
        f"/api/mandari/v1/session/{tenant.slug}/befehle/{befehl}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )


def test_bisherige_ablage_wird_umgezogen(tenant: SessionTenant) -> None:
    person = _person(tenant)
    alt = TenantEncryption(person.tenant)
    SessionPerson.objects.filter(pk=person.pk).update(
        phone_encrypted=alt.encrypt("0251 123"), bank_iban_encrypted=alt.encrypt(IBAN)
    )
    # Vor dem Umzug liest der Zugriff die bisherige Ablage
    vorher: Any = SessionPerson.objects.get(pk=person.pk)
    assert vorher.get_phone_decrypted() == "0251 123"

    assert "(Trockenlauf)" in _umzug(dry_run=True)
    assert _roh(person.pk, "telefon") == ""

    _umzug()
    geladen: Any = SessionPerson.objects.get(pk=person.pk)
    assert geladen.phone_encrypted is None and geladen.bank_iban_encrypted is None
    assert _roh(person.pk, "telefon").startswith(f"{PRAEFIX}{ART_PERSON}:")
    assert _roh(person.pk, "iban").startswith(f"{PRAEFIX}{ART_PERSON}:")
    assert geladen.get_phone_decrypted() == "0251 123"
    assert geladen.get_bank_iban_decrypted() == IBAN


def test_rueckweg_schreibt_die_bisherige_ablage(tenant: SessionTenant) -> None:
    person = _person(tenant)
    person.set_phone_encrypted("0251 123")
    person.set_bank_iban_encrypted(IBAN)
    person.save()
    with override_settings(FELDVERSCHLUESSELUNG=False):
        _umzug(rueckwaerts=True)
    geladen: Any = SessionPerson.objects.get(pk=person.pk)
    assert _roh(person.pk, "telefon") == "" and _roh(person.pk, "iban") == ""
    assert geladen.phone_encrypted and geladen.bank_iban_encrypted
    assert geladen.get_phone_decrypted() == "0251 123"
    assert geladen.get_bank_iban_decrypted() == IBAN


def test_ausgeschaltet_schreibt_mit_dem_mandantenschluessel(tenant: SessionTenant) -> None:
    """Auf dem Rückweg landen Kontaktdaten nie im Klartext, sondern wie vor #1696 in der bisherigen Ablage."""
    person = _person(tenant)
    with override_settings(FELDVERSCHLUESSELUNG=False):
        person.set_phone_encrypted("0251 123")
        person.save(update_fields=["telefon", "phone_encrypted"])
    assert _roh(person.pk, "telefon") == ""
    geladen: Any = SessionPerson.objects.get(pk=person.pk)
    assert geladen.phone_encrypted
    assert geladen.get_phone_decrypted() == "0251 123"


def test_tresor_ausfall_ueberschreibt_nichts(tenant: SessionTenant) -> None:
    person = _person(tenant, email="erika@example.org")
    person.set_phone_encrypted("0251 123")
    person.save()
    telefon, email = _roh(person.pk, "telefon"), _roh(person.pk, "email")
    Personenschluessel.objects.filter(pk=person.personenschluessel).delete()  # fehlt ohne Vernichtung
    dienst.cache_leeren()

    geladen: Any = SessionPerson.objects.get(pk=person.pk)
    assert isinstance(geladen.get_phone_decrypted(), Unlesbar)
    geladen.set_phone_encrypted("")  # etwa aus einem Formular, das den Wert leer anzeigte
    geladen.save()
    assert _roh(person.pk, "telefon") == telefon

    antwort = _api(tenant, personen.AENDERN, {"person": str(person.pk), "family_name": "Neumann"})
    assert antwort.status_code == 409, antwort.content
    assert _roh(person.pk, "telefon") == telefon and _roh(person.pk, "email") == email
    assert SessionPerson.objects.get(pk=person.pk).family_name == "Mustermann"


def test_rueckweg_der_migration_erst_nach_der_datenmigration(tenant: SessionTenant) -> None:
    migration = importlib.import_module(MIGRATION)
    with override_settings(FELDVERSCHLUESSELUNG=False):
        person = _person(tenant)  # Namen im Klartext
    migration.rueckweg_pruefen(django_apps, None)

    person.set_phone_encrypted("0251 123")
    person.save(update_fields=["telefon", "phone_encrypted"])
    with pytest.raises(RuntimeError, match="inhalte_verschluesseln --rueckwaerts"):
        migration.rueckweg_pruefen(django_apps, None)

    with override_settings(FELDVERSCHLUESSELUNG=False):
        _umzug(rueckwaerts=True)
    migration.rueckweg_pruefen(django_apps, None)


def test_rueckweg_bricht_bei_unlesbarem_ab(tenant: SessionTenant) -> None:
    person = _person(tenant)
    person.set_phone_encrypted("0251 123")
    person.save()
    telefon = _roh(person.pk, "telefon")
    Personenschluessel.objects.filter(pk=person.personenschluessel).delete()
    dienst.cache_leeren()
    with override_settings(FELDVERSCHLUESSELUNG=False), pytest.raises(Exception, match="nicht lesbar"):
        _umzug(rueckwaerts=True)
    assert _roh(person.pk, "telefon") == telefon
