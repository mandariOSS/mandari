# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rollenprüfungen über den Rechtekatalog (Issue #773, ``apps.session.rechte.rollen``): Die Umstellung der Abfragen
auf Häkchen und Administrator-Rolle ändert nicht, wen sie treffen – Freigabe-Mails, Zweitfaktor-Pflicht, letzter
Administrator-Zugang.
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from django.db.models import Q

from apps.common.tests.factories import UserFactory
from apps.session.konten import ZWEITFAKTOR_RECHTE
from apps.session.models import SessionRole, SessionTenant, SessionUser
from apps.session.permissions import is_admin_user
from apps.session.rechte import katalog
from apps.session.rechte.rollen import (
    administration_q,
    hat_rolle_mit_recht,
    ist_administration,
    rolle_mit_recht_q,
    rollen_mit_recht_q,
)


def test_jede_herkunft_ist_ein_haekchen_der_rolle() -> None:
    felder = {feld.name for feld in SessionRole._meta.concrete_fields}
    for recht in katalog.RECHTE:
        if recht.herkunft:
            assert f"can_{recht.herkunft}" in felder, recht.kennung


@pytest.mark.parametrize("rechte", [(), ("vorlage.fliegen",), ("vorlage.freigeben", "Vorlage.Freigeben")])
def test_unbekannte_rechte_sind_ein_fehler(rechte: tuple[str, ...]) -> None:
    with pytest.raises(ValueError):
        rolle_mit_recht_q(*rechte)


def test_kontrollrechte_nicht_ueber_die_vollmacht() -> None:
    bedingung = str(rollen_mit_recht_q("pruefprotokoll.sehen"))
    assert "is_admin" not in bedingung and "can_view_audit_log" in bedingung
    assert "is_admin" in str(rollen_mit_recht_q("vorlage.freigeben"))


@pytest.fixture
def personen(db: Any) -> dict[str, SessionUser]:
    tenant = SessionTenant.objects.create(name="Stadt Rollen", slug="stadt-rollen")
    rollen = {
        "admin": {"is_admin": True},
        "freigabe": {"can_approve_papers": True},
        "lesen": {"can_view_papers": True, "can_view_meetings": True},
        "benutzer": {"can_manage_users": True},
        "einstellungen": {"can_manage_settings": True},
        "revision": {"can_view_audit_log": True},
        "export": {"can_export_audit_log": True},
    }
    personen: dict[str, SessionUser] = {}
    for name, haekchen in rollen.items():
        felder = {"can_access_oparl_api": False, **haekchen}
        rolle = SessionRole.objects.create(tenant=tenant, name=name, **felder)
        konto = SessionUser.objects.create(user=cast(Any, UserFactory)(), tenant=tenant)
        konto.roles.add(rolle)
        personen[name] = konto
    personen["ohne"] = SessionUser.objects.create(user=cast(Any, UserFactory)(), tenant=tenant)
    return personen


def _treffer(bedingung: Q) -> set[str]:
    return {str(pk) for pk in SessionUser.objects.filter(bedingung).values_list("pk", flat=True).distinct()}


def _namen(personen: dict[str, SessionUser], treffer: set[str]) -> set[str]:
    return {name for name, konto in personen.items() if str(konto.pk) in treffer}


def test_freigabe_empfaenger_wie_bisher(personen: dict[str, SessionUser]) -> None:
    bisher = _treffer(Q(roles__is_admin=True) | Q(roles__can_approve_papers=True))
    assert _treffer(rolle_mit_recht_q("vorlage.freigeben")) == bisher
    assert _namen(personen, bisher) == {"admin", "freigabe"}


def test_zweitfaktor_wie_bisher(personen: dict[str, SessionUser]) -> None:
    bisher = _treffer(
        Q(roles__is_admin=True)
        | Q(roles__can_manage_users=True)
        | Q(roles__can_manage_settings=True)
        | Q(roles__can_view_audit_log=True)
        | Q(roles__can_export_audit_log=True)
    )
    assert _treffer(rolle_mit_recht_q(*ZWEITFAKTOR_RECHTE)) == bisher
    assert _namen(personen, bisher) == {"admin", "benutzer", "einstellungen", "revision", "export"}


def test_administration(personen: dict[str, SessionUser]) -> None:
    assert _namen(personen, _treffer(administration_q())) == {"admin"}
    for name, konto in personen.items():
        assert ist_administration(konto) is (name == "admin")
        assert is_admin_user(konto) is (name == "admin")
    assert not ist_administration(None)


def _rolle(tenant: Any, name: str) -> SessionRole:
    """Rolle mit diesem Namen; er ist verschlüsselt (#1695), deshalb nach dem Laden verglichen."""
    (rolle,) = [rolle for rolle in SessionRole.objects.filter(tenant=tenant) if rolle.name == name]
    return rolle


def test_mehrere_rollen_einmal_getroffen(personen: dict[str, SessionUser]) -> None:
    konto = personen["freigabe"]
    konto.roles.add(_rolle(konto.tenant, "admin"))
    treffer = list(SessionUser.objects.filter(rolle_mit_recht_q("vorlage.freigeben")).distinct())
    bisher = list(SessionUser.objects.filter(Q(roles__is_admin=True) | Q(roles__can_approve_papers=True)).distinct())
    assert sorted(str(k.pk) for k in treffer) == sorted(str(k.pk) for k in bisher)
    assert sum(1 for k in treffer if k.pk == konto.pk) == 1


def test_frisch_haengt_nicht_am_vorgeladenen_stand(personen: dict[str, SessionUser]) -> None:
    konto = SessionUser.objects.prefetch_related("roles").get(pk=personen["admin"].pk)
    assert ist_administration(konto)
    SessionRole.objects.filter(pk=_rolle(konto.tenant, "admin").pk).update(is_admin=False)
    assert ist_administration(konto)  # vorgeladener Stand
    assert not ist_administration(konto, frisch=True)


def test_geladene_person_wie_die_suchbedingung(personen: dict[str, SessionUser]) -> None:
    """``hat_rolle_mit_recht`` beantwortet für eine Person dieselbe Frage wie ``rolle_mit_recht_q`` für die Liste."""
    for recht in katalog.KATALOG:
        treffer = set(SessionUser.objects.filter(rolle_mit_recht_q(recht)).values_list("pk", flat=True))
        for name, person in personen.items():
            assert hat_rolle_mit_recht(person, recht) == (person.pk in treffer), (name, recht)
    assert not hat_rolle_mit_recht(None, "antrag.sehen")
    with pytest.raises(ValueError):
        hat_rolle_mit_recht(personen["admin"], "antrag.fliegen")
