# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anbindung der Fachmodule an die Konten der Plattform (Issue #1588, K7): Die Plattform importiert keine Fachmodule,
Session meldet seine Prüfungen an. Das Verhalten mit echten Session-Mandanten prüfen die Tests der Kontoregeln
(``test_two_factor_policy``, ``test_verwaiste_konten``, ``apps/session/tests/test_protokollierung.py``).
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from typing import Any

import pytest
from django.utils import timezone

from apps.accounts import anbindungen
from apps.accounts.anbindungen import Anbindung


@pytest.fixture
def leer(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Anbindung]]:
    """Register ohne Anbindungen; die echten kehren nach dem Test zurück."""
    register: dict[str, Anbindung] = {}
    monkeypatch.setattr(anbindungen, "_anbindungen", register)
    yield register


def test_session_ist_angemeldet() -> None:
    session = {a.name: a for a in anbindungen.angemeldet()}["session"]
    assert session.zugang is not None
    assert session.offene_einladung is not None
    assert session.zweitfaktor_gruende is not None
    assert session.anmeldeereignis is not None


def test_ohne_anbindung_gilt_nichts(leer: dict[str, Anbindung]) -> None:
    assert not anbindungen.hat_zugang(object())
    assert not anbindungen.offene_einladung("a@example.org", timezone.now())
    assert anbindungen.zweitfaktor_gruende(object()) == []
    assert not anbindungen.anmeldeereignis("login", None, object(), "")


def test_fragen_gehen_an_alle_anbindungen(leer: dict[str, Anbindung]) -> None:
    protokolliert: list[str] = []

    def protokoll(name: str, ergebnis: bool) -> Any:
        def schreiben(event: str, request: Any, user: Any, reason: str) -> bool:
            protokolliert.append(f"{name}:{event}:{reason}")
            return ergebnis

        return schreiben

    def einladung(email: str, jetzt: datetime) -> bool:
        return email == "eingeladen@example.org"

    anbindungen.anmelden(
        Anbindung(name="a", zweitfaktor_gruende=lambda user: ["Verwaltung A"], anmeldeereignis=protokoll("a", False))
    )
    anbindungen.anmelden(
        Anbindung(
            name="b",
            zugang=lambda user: True,
            offene_einladung=einladung,
            zweitfaktor_gruende=lambda user: ["Leitstelle B"],
            anmeldeereignis=protokoll("b", True),
        )
    )

    assert anbindungen.hat_zugang(object())
    assert anbindungen.offene_einladung("eingeladen@example.org", timezone.now())
    assert not anbindungen.offene_einladung("andere@example.org", timezone.now())
    assert anbindungen.zweitfaktor_gruende(object()) == ["Verwaltung A", "Leitstelle B"]
    assert anbindungen.anmeldeereignis("login", None, object(), "grund")
    assert protokolliert == ["a:login:grund", "b:login:grund"], "jedes Modul protokolliert, auch nach einem Treffer"


def test_erneute_anmeldung_ersetzt(leer: dict[str, Anbindung]) -> None:
    anbindungen.anmelden(Anbindung(name="a", zugang=lambda user: True))
    anbindungen.anmelden(Anbindung(name="a", zugang=lambda user: False))
    assert len(anbindungen.angemeldet()) == 1
    assert not anbindungen.hat_zugang(object())
