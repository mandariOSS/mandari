# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Testdaten rechnen „heute“ und „jetzt“ erst im Test, nicht beim Import der Testdatei (Issue #1113).

pytest importiert alle Testdateien beim Sammeln, Minuten bevor die Tests laufen. Eine Konstante wie
``HEUTE = timezone.localdate()`` hielt deshalb nach Mitternacht noch den Vortag fest: Eine Vertretung „ab morgen“
galt schon heute, eine „ab heute“ lag in der Vergangenheit, und die Merge-Queue warf jede Nacht Pull Requests
hinaus (``test_vier_augen_vertretung``). Stattdessen eine Funktion (``def heute() -> date``) oder eine Fixture.

Geprüft wird jeder Aufruf, der beim Import läuft: auf Modulebene, im Rumpf einer Klasse, in Dekoratoren (etwa
``@pytest.mark.parametrize``) und in Vorgabewerten von Parametern. Ausnahmen nur mit Begründung in ``AUSNAHMEN``;
die Liste darf nur kürzer werden.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

PROJEKT = Path(__file__).resolve().parents[3]

#: Aufrufe, die die aktuelle Zeit oder das aktuelle Datum liefern (letzter Teil des Namens)
ZEITQUELLEN = {"now", "localdate", "localtime", "today", "utcnow"}

#: Datei → Begründung, warum ein Wert vom Importzeitpunkt dort nichts ausmacht
AUSNAHMEN: dict[str, str] = {
    "apps/accounts/tests/test_verwaiste_konten.py": (
        "JETZT ist nur der Bezugspunkt, den jeder Test ausdrücklich an verwaiste_konten(…) übergibt"
    ),
    "apps/work/tests/test_security_matrix.py": (
        "Termine 10 bis 65 Tage in der Zukunft; ein Tag früher oder später ändert an keiner Rechteprüfung etwas"
    ),
}


def _testdateien() -> list[Path]:
    dateien = [
        p
        for p in PROJEKT.rglob("*.py")
        if ".venv" not in p.parts
        and "node_modules" not in p.parts
        and ("tests" in p.parts or "tests_e2e" in p.parts or p.name == "conftest.py")
    ]
    return sorted(dateien)


class _BeimImport(ast.NodeVisitor):
    """Sammelt Aufrufe von Zeitquellen, die beim Import ausgeführt werden (nicht in Funktions- oder Lambda-Rümpfen)."""

    def __init__(self) -> None:
        self.zeilen: list[int] = []

    def _nur_kopf(self, knoten: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        """Dekoratoren und Vorgabewerte laufen beim Import, der Rumpf erst beim Aufruf."""
        for dekorator in knoten.decorator_list:
            self.visit(dekorator)
        for vorgabe in [*knoten.args.defaults, *knoten.args.kw_defaults]:
            if vorgabe is not None:
                self.visit(vorgabe)

    def visit_FunctionDef(self, knoten: ast.FunctionDef) -> None:
        self._nur_kopf(knoten)

    def visit_AsyncFunctionDef(self, knoten: ast.AsyncFunctionDef) -> None:
        self._nur_kopf(knoten)

    def visit_Lambda(self, knoten: ast.Lambda) -> None:
        return

    def visit_Call(self, knoten: ast.Call) -> None:
        ziel = knoten.func
        name = ziel.attr if isinstance(ziel, ast.Attribute) else ziel.id if isinstance(ziel, ast.Name) else ""
        if name in ZEITQUELLEN:
            self.zeilen.append(knoten.lineno)
        self.generic_visit(knoten)


def _funde(datei: Path) -> list[int]:
    besucher = _BeimImport()
    besucher.visit(ast.parse(datei.read_text(encoding="utf-8"), filename=str(datei)))
    return besucher.zeilen


def test_keine_zeitwerte_beim_import_von_testdateien() -> None:
    funde = {}
    for datei in _testdateien():
        relativ = datei.relative_to(PROJEKT).as_posix()
        if relativ not in AUSNAHMEN and (zeilen := _funde(datei)):
            funde[relativ] = zeilen
    assert not funde, (
        "Datum oder Uhrzeit beim Import gerechnet (nach Mitternacht stimmt der Wert nicht mehr); "
        f"stattdessen eine Funktion wie def heute() -> date oder eine Fixture: {funde}"
    )


@pytest.mark.parametrize("datei", sorted(AUSNAHMEN))
def test_ausnahmen_sind_noch_noetig(datei: str) -> None:
    """Eine Ausnahme ohne Fund gehört aus der Liste (sie darf nur kürzer werden)."""
    assert _funde(PROJEKT / datei), f"{datei} rechnet nichts mehr beim Import: aus AUSNAHMEN streichen"


def test_pruefung_erkennt_die_formen() -> None:
    quelle = """
import pytest
from django.utils import timezone
HEUTE = timezone.localdate()
class TestX:
    STAND = timezone.now()
    @pytest.mark.parametrize("tag", [date.today()])
    def test_a(self, tag, vorgabe=datetime.now()):
        heute = timezone.localdate()
        f = lambda: timezone.now()
def heute():
    return timezone.localdate()
"""
    besucher = _BeimImport()
    besucher.visit(ast.parse(quelle))
    # Modulebene, Klassenrumpf, Dekorator, Vorgabewert – nicht der Rumpf von Test, Lambda und Hilfsfunktion
    assert besucher.zeilen == [4, 6, 7, 8]
