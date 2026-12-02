# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Work liest Ratsdaten nur über die Lese-Fassade (Issue #1590, ``docs/adr/20260929-kanonisches-modell.md``).

Die Kennzahl K5 (``scripts/check_ris_access_ratchet.py``) zählt nur ``OParl*.objects``; in Work ist sie seit #1624 null.
Diese Fitnessfunktion hält darüber hinaus fest, dass Work das Tabellenschema des RIS-Bestands nicht kennt:

- **Keine Modelle zur Laufzeit:** Work importiert nichts aus ``insight_core.models``; Typen nur unter
  ``if TYPE_CHECKING:``. Fremdschlüssel nennen ihr Ziel als Text (``"insight_core.OParlMeeting"``).
- **Keine eigenen Regeln für Zurückgenommenes:** Was mandari Session zurückgenommen hat, lässt die Fassade aus
  (kein ``withdrawn_q`` in Work).
- **Keine eigenen Abfragen auf Ergebnissen der Fassade:** Was die Fassade liefert, grenzt Work nicht weiter ein und
  sortiert es nicht um (``filter``, ``exclude``, ``annotate``, ``values`` …, ``order_by``) und schreibt es nie
  (``update``, ``delete``). Vorladen, begrenzen und zählen bleibt erlaubt (``select_related``, ``prefetch_related``,
  ``count``, ``exists``, ``first``, Ausschnitt). Filter auf Tabellenfelder gehören als Funktion in die Fassade
  (``hub/ris/selectors.py``, ``hub/ris/recherche.py``).

Die Prüfung liest den Syntaxbaum und folgt Ergebnissen der Fassade innerhalb einer Funktion über Zuweisungen
(Näherung wie bei den Ratchets): Was über eine Funktion von Work weitergereicht wird, sieht sie nicht.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

WORK = Path(__file__).resolve().parents[1]
#: Module der Lese-Fassade
FASSADE = ("hub.ris.selectors", "hub.ris.recherche")
#: Aufrufe, die eine Abfrage eingrenzen, umformen, umsortieren oder schreiben
EINGRENZEN = frozenset(
    {
        "filter",
        "exclude",
        "annotate",
        "alias",
        "values",
        "values_list",
        "dates",
        "datetimes",
        "aggregate",
        "extra",
        "raw",
        "order_by",
        "in_bulk",
        "update",
        "delete",
        "create",
        "get_or_create",
        "update_or_create",
        "bulk_create",
        "bulk_update",
    }
)
#: Verzeichnisse ohne Betriebscode
OHNE = frozenset({"tests", "migrations", "__pycache__"})


def betriebscode() -> list[Path]:
    """Module von Work ohne Tests und Migrationen."""
    return sorted(
        pfad
        for pfad in WORK.rglob("*.py")
        if not OHNE.intersection(pfad.relative_to(WORK).parts[:-1]) and not pfad.name.startswith("test_")
    )


def _ist_type_checking(knoten: ast.If) -> bool:
    test = knoten.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _ohne_type_checking(baum: ast.AST) -> Iterator[ast.AST]:
    """Alle Knoten außer denen in ``if TYPE_CHECKING:``."""
    stapel = [baum]
    while stapel:
        knoten = stapel.pop()
        yield knoten
        for kind in ast.iter_child_nodes(knoten):
            if isinstance(kind, ast.If) and _ist_type_checking(kind):
                stapel.extend(kind.orelse)
                continue
            stapel.append(kind)


def modelle_zur_laufzeit(baum: ast.AST) -> list[int]:
    """Zeilen mit Importen aus ``insight_core.models`` außerhalb von ``if TYPE_CHECKING:``."""
    zeilen = []
    for knoten in _ohne_type_checking(baum):
        if isinstance(knoten, ast.ImportFrom):
            modul = knoten.module or ""
            if modul == "insight_core.models" or (
                modul == "insight_core" and any(alias.name == "models" for alias in knoten.names)
            ):
                zeilen.append(knoten.lineno)
        elif isinstance(knoten, ast.Import) and any(alias.name == "insight_core.models" for alias in knoten.names):
            zeilen.append(knoten.lineno)
    return zeilen


def zurueckgenommen_selbst(baum: ast.AST) -> list[int]:
    """Zeilen, die ``withdrawn_q`` nennen."""
    return [
        knoten.lineno
        for knoten in ast.walk(baum)
        if (isinstance(knoten, ast.Name) and knoten.id == "withdrawn_q")
        or (isinstance(knoten, ast.Attribute) and knoten.attr == "withdrawn_q")
        or (isinstance(knoten, ast.alias) and knoten.name == "withdrawn_q")
    ]


def _fassade(baum: ast.AST) -> tuple[set[str], set[str]]:
    """(Namen der Fassaden-Module, aus der Fassade importierte Funktionen)."""
    module: set[str] = set()
    funktionen: set[str] = set()
    for knoten in ast.walk(baum):
        if isinstance(knoten, ast.ImportFrom):
            for alias in knoten.names:
                voll = f"{knoten.module}.{alias.name}"
                if voll in FASSADE:
                    module.add(alias.asname or alias.name)
                elif knoten.module in FASSADE:
                    funktionen.add(alias.asname or alias.name)
        elif isinstance(knoten, ast.Import):
            for alias in knoten.names:
                if alias.name in FASSADE and alias.asname:
                    module.add(alias.asname)
    return module, funktionen


class _Wurzel:
    """Woher ein Ausdruck stammt: aus einem Aufruf der Fassade oder aus einer lokalen Variable."""

    def __init__(self, module: set[str], funktionen: set[str]) -> None:
        self.module = module
        self.funktionen = funktionen

    def __call__(self, ausdruck: ast.AST) -> str | None:
        while True:
            if isinstance(ausdruck, ast.Call):
                funktion = ausdruck.func
                if (
                    isinstance(funktion, ast.Attribute)
                    and isinstance(funktion.value, ast.Name)
                    and funktion.value.id in self.module
                ):
                    return "<fassade>"
                if isinstance(funktion, ast.Name):
                    return "<fassade>" if funktion.id in self.funktionen else None
                ausdruck = funktion
            elif isinstance(ausdruck, ast.Attribute | ast.Subscript):
                ausdruck = ausdruck.value
            elif isinstance(ausdruck, ast.Name):
                return ausdruck.id
            else:
                return None


def eigene_abfragen(baum: ast.AST) -> list[tuple[int, str]]:
    """(Zeile, Aufruf), wo Work ein Ergebnis der Fassade eingrenzt, umsortiert oder schreibt."""
    module, funktionen = _fassade(baum)
    if not module and not funktionen:
        return []
    wurzel = _Wurzel(module, funktionen)
    funde: list[tuple[int, str]] = []
    for funktion in ast.walk(baum):
        if not isinstance(funktion, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        aus_fassade: set[str] = set()
        for _ in range(2):  # Zuweisungen in Schleifen
            for knoten in ast.walk(funktion):
                ziele: list[ast.expr] = []
                wert: ast.expr | None = None
                if isinstance(knoten, ast.Assign):
                    ziele, wert = knoten.targets, knoten.value
                elif isinstance(knoten, ast.AnnAssign) and knoten.value is not None:
                    ziele, wert = [knoten.target], knoten.value
                if wert is None:
                    continue
                herkunft = wurzel(wert)
                if herkunft == "<fassade>" or herkunft in aus_fassade:
                    aus_fassade.update(ziel.id for ziel in ziele if isinstance(ziel, ast.Name))
        for knoten in ast.walk(funktion):
            if not (isinstance(knoten, ast.Call) and isinstance(knoten.func, ast.Attribute)):
                continue
            if knoten.func.attr not in EINGRENZEN:
                continue
            if knoten.func.attr == "values" and not knoten.args and not knoten.keywords:
                continue  # ``dict.values()``: Die Fassade liefert auch Zuordnungen

            herkunft = wurzel(knoten.func.value)
            if herkunft == "<fassade>" or herkunft in aus_fassade:
                funde.append((knoten.lineno, knoten.func.attr))
    return sorted(set(funde))


def _baeume() -> Iterator[tuple[str, ast.AST]]:
    for pfad in betriebscode():
        yield pfad.relative_to(WORK).as_posix(), ast.parse(pfad.read_text(encoding="utf-8"))


def test_work_importiert_keine_ris_modelle_zur_laufzeit() -> None:
    funde = [f"{name}:{zeile}" for name, baum in _baeume() for zeile in modelle_zur_laufzeit(baum)]
    assert funde == [], "Ratsdaten nur über hub.ris.selectors bzw. hub.ris.recherche lesen, Typen unter TYPE_CHECKING"


def test_work_kennt_keine_eigene_regel_fuer_zurueckgenommenes() -> None:
    funde = [f"{name}:{zeile}" for name, baum in _baeume() for zeile in zurueckgenommen_selbst(baum)]
    assert funde == [], "Zurückgenommenes lässt die Fassade aus (Funktion in hub.ris ergänzen)"


def test_work_grenzt_ergebnisse_der_fassade_nicht_selbst_ein() -> None:
    funde = [f"{name}:{zeile} .{aufruf}()" for name, baum in _baeume() for zeile, aufruf in eigene_abfragen(baum)]
    assert funde == [], "Filter auf Tabellenfelder gehören als Funktion in die Fassade"


# ---------------------------------------------------------------------------
# Die Prüfung selbst
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("quelltext", "zeilen"),
    [
        ("from insight_core.models import OParlMeeting", [1]),
        ("from insight_core import models", [1]),
        ("import insight_core.models", [1]),
        ("def f():\n    from insight_core.models import OParlPaper", [2]),
        ("from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from insight_core.models import OParlPaper", []),
        ("import typing\nif typing.TYPE_CHECKING:\n    from insight_core.models import OParlPaper", []),
        ("if TYPE_CHECKING:\n    pass\nelse:\n    from insight_core.models import OParlPaper", [4]),
        ("from insight_core.services import karten_punkte", []),
    ],
)
def test_erkennt_modelle_zur_laufzeit(quelltext: str, zeilen: list[int]) -> None:
    assert modelle_zur_laufzeit(ast.parse(quelltext)) == zeilen


@pytest.mark.parametrize(
    ("quelltext", "funde"),
    [
        ("from hub.ris import selectors as ris\ndef f(b):\n    return ris.meetings(b).filter(x=1)", [(3, "filter")]),
        (
            "from hub.ris import selectors as ris\ndef f(b):\n    return ris.meetings(b).order_by('x')[:3]",
            [(3, "order_by")],
        ),
        (
            "from hub.ris import selectors as ris\ndef f(b):\n    q = ris.papers(b)\n    return q.exclude(x=1)",
            [(4, "exclude")],
        ),
        (
            "from hub.ris import selectors as ris\ndef f(b):\n    q = ris.papers(b)[:5]\n    r = q\n    return r.values('x')",
            [(5, "values")],
        ),
        (
            "from hub.ris.recherche import meetings_in_bodies\ndef f(b):\n    return meetings_in_bodies(b).update(x=1)",
            [(3, "update")],
        ),
        ("import hub.ris.selectors as fassade\ndef f(b):\n    return fassade.files(b).delete()", [(3, "delete")]),
        # erlaubt: vorladen, begrenzen, zählen; andere Abfragen
        (
            "from hub.ris import selectors as ris\ndef f(b):\n    return ris.meetings(b).prefetch_related('o').select_related('b')[:5]",
            [],
        ),
        (
            "from hub.ris import selectors as ris\ndef f(b):\n    return ris.meetings(b).count() + ris.papers(b).exists()",
            [],
        ),
        (
            "from hub.ris import selectors as ris\ndef f(m):\n    return Note.objects.filter(meeting=ris.meeting(1, 2))",
            [],
        ),
        (
            "from hub.ris import selectors as ris\ndef f(ids):\n    punkte = ris.agenda_overview(ids)\n    return punkte.values()",
            [],
        ),
        (
            "from hub.ris import selectors as ris\ndef f(b):\n    s = ris.meeting(b, 1)\n    return s.organizations.filter(x=1)",
            [(4, "filter")],
        ),
        ("def f(b):\n    return ris.meetings(b).filter(x=1)", []),
    ],
)
def test_erkennt_eigene_abfragen(quelltext: str, funde: list[tuple[int, str]]) -> None:
    assert eigene_abfragen(ast.parse(quelltext)) == funde


def test_erkennt_withdrawn_q() -> None:
    assert zurueckgenommen_selbst(ast.parse("from x import withdrawn_q\nq = m.withdrawn_q()\nwithdrawn_q('p')")) == [
        1,
        2,
        3,
    ]
