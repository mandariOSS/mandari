# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ratchet für Rechteprüfungen außerhalb der zentralen Prüfung (``scripts/check_session_rechte_ratchet.py``, Issue #773):
Zählregeln an kleinen Beispielen, Umfang der Dateien und die Baseline, die nur sinken darf.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path, PurePosixPath
from types import ModuleType

import pytest

SKRIPT = Path(__file__).resolve().parents[4] / "scripts" / "check_session_rechte_ratchet.py"


@pytest.fixture(scope="module")
def ratchet() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_session_rechte_ratchet", SKRIPT)
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = modul
    spec.loader.exec_module(modul)
    return modul


@pytest.mark.parametrize(
    ("rumpf", "anzahl"),
    [
        ("if paper.is_public:\n    pass", 1),
        ("qs.filter(is_public=True)", 1),
        ("qs.exclude(meeting__is_public=False)", 1),
        ("Q(is_public=True) | Q(paper__is_public=True)", 2),
        ('Q(**{f"{prefix}is_public": True})', 1),
        ('Q(**{f"{prefix}meeting__is_public": True})', 1),
        ('qs.values_list("paper__is_public")', 1),
        ('view.has_permission("view_non_public_meetings")', 1),
        ('"view_non_public_papers" in rechte', 1),
        ("NON_PUBLIC_MEETINGS in permissions", 1),
        ("visibility.NON_PUBLIC_PAPERS in permissions", 1),
        ("qs.filter(is_public__in=[True])", 1),
        ("qs.exclude(paper__is_public__exact=False)", 1),
        ('qs.values("is_public")', 1),
        ('F("is_public")', 1),
        ('getattr(objekt, "is_public")', 1),
        # Spaltennamen in Formularen zählen mit (eine Zählung zu viel ist besser als eine Lücke)
        ('fields = ["name", "is_public"]', 1),
        # Schreibzugriffe, Anlegen und Text zählen nicht
        ("paper.is_public = False", 0),
        ("SessionPaper.objects.create(is_public=True)", 0),
        ("SessionFile(is_public=True)", 0),
        ('"""Nur mit view_non_public_papers."""', 0),
        ('"is_public_protocol_file"', 0),
    ],
)
def test_oe_noe_zaehlen(ratchet: ModuleType, rumpf: str, anzahl: int) -> None:
    assert ratchet.count_oe_noe(rumpf + "\n") == anzahl


@pytest.mark.parametrize(
    ("rumpf", "anzahl"),
    [
        ("SessionUser.objects.filter(roles__is_admin=True)", 1),
        ("Q(roles__can_approve_papers=True)", 1),
        ('qs.values("roles__can_manage_users")', 1),
        ("session_user.is_admin()", 1),
        ("role_permissions(deputy)", 1),
        ("is_admin_user(konto)", 1),
        ('role.has_permission("view_papers")', 1),
        # Prüfungen über den Zugriff bzw. den Prüfer zählen hier nicht
        ('checker.has_permission("view_papers")', 0),
        ('self.has_permission("edit_papers")', 0),
        ("rolle.is_admin", 0),
        ("is_admin(konto, 1)", 0),
    ],
)
def test_am_katalog_vorbei_zaehlen(ratchet: ModuleType, rumpf: str, anzahl: int) -> None:
    assert ratchet.count_am_katalog_vorbei(rumpf + "\n") == anzahl


@pytest.mark.parametrize(
    ("pfad", "abschnitt", "zaehlt"),
    [
        ("apps/session/views/papers.py", "oe_noe", True),
        ("apps/session/befehle/vorlagen.py", "oe_noe", True),
        ("hub/ris/mapping/session.py", "oe_noe", True),
        ("hub/ris/session_events.py", "oe_noe", True),
        ("apps/work/ris/selectors.py", "oe_noe", True),
        # Die Zweitfaktor-Pflicht prüft nur noch Rechte in Work; Session zählt in ``konten.py`` (#773)
        ("apps/accounts/two_factor_policy.py", "am_katalog_vorbei", False),
        ("apps/accounts/two_factor_policy.py", "oe_noe", False),
        # Die zentrale Prüfung, Tests, Migrationen und andere Module zählen nicht
        ("apps/session/rechte/pruefung.py", "oe_noe", False),
        ("apps/session/visibility.py", "oe_noe", False),
        ("apps/session/permissions.py", "am_katalog_vorbei", False),
        ("apps/session/tests/test_noe_sichtbarkeit.py", "oe_noe", False),
        ("apps/session/migrations/0001_initial.py", "oe_noe", False),
        ("apps/work/motions/views/list.py", "oe_noe", False),
    ],
)
def test_umfang(ratchet: ModuleType, pfad: str, abschnitt: str, zaehlt: bool) -> None:
    assert ratchet._auswahl(abschnitt)(PurePosixPath(pfad)) is zaehlt


def test_baseline_sinkt_nur(ratchet: ModuleType) -> None:
    baseline = {"a.py": 3, "b.py": 2}
    verstoesse, gesenkt = ratchet.compare({"a.py": 4, "c.py": 1}, baseline)
    assert len(verstoesse) == 2 and gesenkt == ["b.py: 0 statt 2"]
    # --update übernimmt nur kleinere Werte und nimmt nichts auf
    assert ratchet.lowered_baseline({"a.py": 1, "c.py": 5}, baseline) == {"a.py": 1}


def test_vorlagen_zaehlen_nur_noe_rechtenamen(ratchet: ModuleType) -> None:
    text = '{% if permission_checker.has_permission "view_non_public_papers" %}{% if paper.is_public %}'
    assert ratchet.count_vorlage(text) == 1


def test_basis_summe_darf_nicht_steigen(ratchet: ModuleType) -> None:
    # Verschieben zwischen Dateien geht, eine höhere Summe nicht
    assert ratchet.compare_basis({"a.py": 1, "b.py": 2}, {"a.py": 3}) == []
    assert ratchet.compare_basis({"a.py": 4}, {"a.py": 3}) == ["Summe 4 über der Basis 3"]
