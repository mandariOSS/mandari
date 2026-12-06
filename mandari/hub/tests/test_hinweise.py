# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hinweise zwischen Modulen im Prozess (``hub.hinweise``, Issue #1590)."""

from __future__ import annotations

import logging

import pytest
from django.core.exceptions import ImproperlyConfigured

from hub import hinweise
from hub.hinweise import Hinweis

NAME = "session.application.feedback_changed"


@pytest.fixture(autouse=True)
def _leer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hinweise, "_empfaenger", {})


def test_empfaenger_in_der_reihenfolge_der_anmeldung_mit_unveraenderlichen_daten() -> None:
    gerufen: list[tuple[str, Hinweis]] = []

    def erster(hinweis: Hinweis) -> None:
        gerufen.append(("erster", hinweis))

    def zweiter(hinweis: Hinweis) -> None:
        gerufen.append(("zweiter", hinweis))

    hinweise.empfangen(NAME, erster)
    hinweise.empfangen(NAME, zweiter)
    hinweise.empfangen(NAME, erster)  # derselbe Handler nur einmal

    hinweise.melden(NAME, application="a1")

    assert [name for name, _ in gerufen] == ["erster", "zweiter"]
    hinweis = gerufen[0][1]
    assert hinweis.name == NAME and dict(hinweis.daten) == {"application": "a1"}
    with pytest.raises(TypeError):
        hinweis.daten["application"] = "anders"  # type: ignore[index]
    assert hinweise.angemeldet(NAME) == 2


def test_ohne_empfaenger_passiert_nichts() -> None:
    hinweise.melden(NAME, application="a1")

    assert hinweise.angemeldet(NAME) == 0


def test_fehler_eines_empfaengers_erreicht_den_absender_nicht(caplog: pytest.LogCaptureFixture) -> None:
    gerufen: list[str] = []

    def kaputt(hinweis: Hinweis) -> None:
        raise RuntimeError("geheimer Wert")

    def danach(hinweis: Hinweis) -> None:
        gerufen.append(str(hinweis.daten["application"]))

    hinweise.empfangen(NAME, kaputt)
    hinweise.empfangen(NAME, danach)

    with caplog.at_level(logging.ERROR, logger="hub.hinweise"):
        hinweise.melden(NAME, application="a1")

    assert gerufen == ["a1"], "die übrigen Empfänger laufen weiter"
    assert any(NAME in record.getMessage() for record in caplog.records)
    assert not any("geheimer Wert" in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize("name", ["application.changed", "fremd.application.changed", "Session.Application.Changed"])
def test_namen_nur_in_den_bereichen_der_fachmodule(name: str) -> None:
    with pytest.raises(ImproperlyConfigured):
        hinweise.melden(name)
    with pytest.raises(ImproperlyConfigured):
        hinweise.empfangen(name, lambda hinweis: None)
