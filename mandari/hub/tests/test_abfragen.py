# SPDX-License-Identifier: AGPL-3.0-or-later
"""Abfragen zwischen Modulen (``hub.abfragen``, Issue #1590): Anmeldung beim Eigentümer, Aufruf, Form der Ergebnisse."""

from __future__ import annotations

import datetime
from typing import Any

import pytest
from django.core.exceptions import ImproperlyConfigured

from hub import abfragen as modul
from hub.abfragen import Abfrage, Datei, abfragen, registrieren
from hub.commands import CommandError

NAME = "session.beispiel.liste"


@pytest.fixture(autouse=True)
def _leer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Jeder Test mit eigenem Register (die Abfragen der Installation bleiben unberührt)."""
    monkeypatch.setattr(modul, "_handler", {})


def _beim_eigentuemer(handler: Any, modulname: str = "apps.session.beispiel") -> Any:
    handler.__module__ = modulname
    return handler


def test_unbekannte_abfrage_ergibt_501() -> None:
    with pytest.raises(CommandError) as fehler:
        abfragen(NAME)

    assert fehler.value.problem.status == 501
    assert fehler.value.problem.kind == modul.NICHT_VERFUEGBAR_ART


def test_aufruf_mit_parametern_mandant_und_ausloeser() -> None:
    gesehen: list[Abfrage] = []

    def handler(abfrage: Abfrage) -> dict[str, Any]:
        gesehen.append(abfrage)
        return {"zahl": abfrage.parameter["zahl"], "liste": [1, "zwei", None, True, 2.5], "leer": {}}

    registrieren(NAME, _beim_eigentuemer(handler))

    ergebnis = abfragen(NAME, {"zahl": 3}, mandant="session:abc", akteur="user:xyz")

    assert ergebnis == {"zahl": 3, "liste": [1, "zwei", None, True, 2.5], "leer": {}}
    assert gesehen[0].mandant == "session:abc" and gesehen[0].akteur == "user:xyz"
    with pytest.raises(TypeError):
        gesehen[0].parameter["zahl"] = 4  # type: ignore[index]  # Parameter sind unveränderlich


def test_datei_als_ergebnis() -> None:
    registrieren(NAME, _beim_eigentuemer(lambda abfrage: Datei(name="a.pdf", inhalt=b"%PDF", typ="application/pdf")))

    assert abfragen(NAME) == Datei(name="a.pdf", inhalt=b"%PDF", typ="application/pdf")


@pytest.mark.parametrize(
    "ergebnis",
    [
        object(),
        {"zeit": datetime.datetime(2026, 12, 6, tzinfo=datetime.UTC)},
        {1: "Schlüssel ohne Zeichenkette"},
        [{"tief": {"modell": object()}}],
    ],
)
def test_nur_json_werte_verlassen_den_eigentuemer(ergebnis: Any) -> None:
    registrieren(NAME, _beim_eigentuemer(lambda abfrage: ergebnis))

    with pytest.raises(TypeError, match=NAME):
        abfragen(NAME)


def test_fehler_des_eigentuemers_kommen_als_problem() -> None:
    def handler(abfrage: Abfrage) -> Any:
        raise CommandError.of(404, "nicht-gefunden", "Gibt es nicht.")

    registrieren(NAME, _beim_eigentuemer(handler))

    with pytest.raises(CommandError) as fehler:
        abfragen(NAME)
    assert fehler.value.problem.status == 404


@pytest.mark.parametrize(
    "name",
    ["ris.paper.liste", "core.user.liste", "session.liste", "Session.Beispiel.Liste", "session.a.b.c"],
)
def test_nur_bereiche_der_fachmodule_mit_drei_teilen(name: str) -> None:
    with pytest.raises(ImproperlyConfigured):
        registrieren(name, _beim_eigentuemer(lambda abfrage: None))


def test_handler_gehoert_zum_eigentuemer() -> None:
    with pytest.raises(ImproperlyConfigured, match="apps.session"):
        registrieren(NAME, _beim_eigentuemer(lambda abfrage: None, "apps.work.beispiel"))
    with pytest.raises(ImproperlyConfigured):
        registrieren(NAME, _beim_eigentuemer(lambda abfrage: None, "apps.sessionfremd"))

    registrieren("work.beispiel.liste", _beim_eigentuemer(lambda abfrage: None, "apps.work.beispiel"))
    assert modul.angemeldet("work.beispiel.liste")


def test_ein_handler_je_name() -> None:
    erster = _beim_eigentuemer(lambda abfrage: 1)
    registrieren(NAME, erster)
    registrieren(NAME, erster)  # derselbe Handler erneut (Import zweimal): unverändert

    with pytest.raises(ImproperlyConfigured, match="schon angemeldet"):
        registrieren(NAME, _beim_eigentuemer(lambda abfrage: 2))
    assert abfragen(NAME) == 1
