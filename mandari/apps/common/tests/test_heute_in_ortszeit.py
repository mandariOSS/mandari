# SPDX-License-Identifier: AGPL-3.0-or-later
"""
„Heute“ gilt in Ortszeit, nicht in UTC (Issue #2107).

``timezone.now()`` ist ein Zeitpunkt in UTC. Sein Tag, Jahr und Tagesbeginn liegen zwischen Mitternacht und 1 Uhr (im
Sommer 2 Uhr) noch beim Vortag, seine Uhrzeit immer ein bis zwei Stunden zurück. Tag und Uhrzeit kommen deshalb aus
``timezone.localdate()`` und ``timezone.localtime()``.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from django.utils import timezone

PROJEKT = Path(__file__).resolve().parents[3]

#: Neujahr 2027, 00:30 Uhr Ortszeit: In UTC ist noch der 31.12.2026
NEUJAHR = datetime(2026, 12, 31, 23, 30, tzinfo=UTC)

#: Angaben, die vom Kalendertag oder von der Uhrzeit abhängen
_FUNKTION = (ast.FunctionDef, ast.AsyncFunctionDef)
ANGABEN = {"date", "year", "month", "day", "hour", "weekday", "isoweekday", "isocalendar", "strftime"}


def _ist_jetzt(knoten: ast.AST) -> bool:
    """``timezone.now()`` ohne Umrechnung."""
    return (
        isinstance(knoten, ast.Call)
        and isinstance(knoten.func, ast.Attribute)
        and knoten.func.attr == "now"
        and isinstance(knoten.func.value, ast.Name)
        and knoten.func.value.id == "timezone"
    )


def _im_bereich(bereich: ast.AST) -> Iterator[ast.AST]:
    """Knoten eines Moduls oder einer Funktion ohne die Rümpfe eingeschlossener Funktionen (eigene Variablen)."""
    for knoten in ast.iter_child_nodes(bereich):
        yield knoten
        if not isinstance(knoten, _FUNKTION):
            yield from _im_bereich(knoten)


def _fundstellen(quelltext: str) -> list[int]:
    """Zeilen, in denen Tag oder Uhrzeit direkt aus ``timezone.now()`` kommen, auch über eine Variable."""
    zeilen: set[int] = set()
    baum = ast.parse(quelltext)
    bereiche = [baum, *(k for k in ast.walk(baum) if isinstance(k, _FUNKTION))]
    for bereich in bereiche:
        eigene = list(_im_bereich(bereich))
        namen = {
            ziel.id
            for knoten in eigene
            if isinstance(knoten, ast.Assign) and _ist_jetzt(knoten.value)
            for ziel in knoten.targets
            if isinstance(ziel, ast.Name)
        }
        for knoten in eigene:
            if (
                isinstance(knoten, ast.Call)
                and isinstance(knoten.func, ast.Attribute)
                and knoten.func.attr == "replace"
            ):
                treffer, wert = any(k.arg == "hour" for k in knoten.keywords), knoten.func.value
            elif isinstance(knoten, ast.Attribute):
                treffer, wert = knoten.attr in ANGABEN, knoten.value
            else:
                continue
            if treffer and (_ist_jetzt(wert) or (isinstance(wert, ast.Name) and wert.id in namen)):
                zeilen.add(knoten.lineno)
    return sorted(zeilen)


def test_kein_tag_und_keine_uhrzeit_aus_utc() -> None:
    funde = [
        f"{pfad.relative_to(PROJEKT.parent).as_posix()}:{zeile}"
        for pfad in sorted([*PROJEKT.rglob("*.py"), *(PROJEKT.parent / "scripts").glob("*.py")])
        if not {".venv", "node_modules", "migrations"} & set(pfad.parts)
        and "timezone.now()" in (text := pfad.read_text(encoding="utf-8"))
        for zeile in _fundstellen(text)
    ]
    assert funde == [], "Tag und Uhrzeit aus timezone.localdate() oder timezone.localtime() nehmen"


@pytest.mark.parametrize(
    ("quelltext", "erwartet"),
    [
        ("x = timezone.now().date()", [1]),
        ("def f():\n    now = timezone.now()\n    return now.year", [3]),
        ("def f():\n    now = timezone.now()\n    return now.replace(hour=0)", [3]),
        ("def f():\n    now = timezone.now()\n    return now.replace(microsecond=0), now.isoformat()", []),
        ("def f():\n    now = timezone.localtime()\n    return now.year, timezone.localdate()", []),
        ("now = timezone.now()\nprint(now.year)", [2]),
        ("now = timezone.now()\ndef f(now):\n    return now.year", []),
        ("def f(now):\n    return now.year\n\ndef g():\n    now = timezone.now()\n    return now", []),
    ],
)
def test_pruefregel_erkennt_die_stellen(quelltext: str, erwartet: list[int]) -> None:
    assert _fundstellen(quelltext) == erwartet


# --- Kurz nach Mitternacht -------------------------------------------------------------------------------------------


@pytest.fixture
def neujahr(monkeypatch: pytest.MonkeyPatch) -> date:
    monkeypatch.setattr(timezone, "now", lambda: NEUJAHR)
    return date(2027, 1, 1)


def test_abwesenheit_beginnt_und_endet_um_mitternacht(neujahr: date) -> None:
    from apps.work.organization.models import MemberAbsence

    ab_heute = MemberAbsence(start_date=neujahr, end_date=neujahr, is_active=True)
    bis_gestern = MemberAbsence(start_date=neujahr - timedelta(days=9), end_date=neujahr - timedelta(days=1))
    assert (ab_heute.is_current, ab_heute.is_future) == (True, False)
    assert (bis_gestern.is_current, bis_gestern.is_past) == (False, True)


def test_wahlperiode_und_mitgliedschaft_wechseln_um_mitternacht(neujahr: date) -> None:
    from insight_core.models import OParlLegislativeTerm, OParlMembership

    assert OParlLegislativeTerm(start_date=neujahr).is_current is True
    assert OParlLegislativeTerm(start_date=date(2020, 1, 1), end_date=neujahr - timedelta(days=1)).is_current is False
    assert OParlMembership(end_date=neujahr - timedelta(days=1)).is_active is False
    assert OParlMembership(end_date=neujahr).is_active is True


def test_tagesbeginn_im_ratsinformationssystem(neujahr: date) -> None:
    from hub.ris.recherche import _start_of_today

    beginn = _start_of_today(NEUJAHR)
    assert (beginn.date(), beginn.hour) == (neujahr, 0)
    assert beginn == datetime(2026, 12, 31, 23, 0, tzinfo=UTC)


def test_datenexport_nennt_die_ortszeit() -> None:
    from apps.work.organization.export_service import _date, _dt

    assert _dt(NEUJAHR) == "01.01.2027 00:30"
    assert _date(NEUJAHR) == "01.01.2027"
    assert _date(date(2027, 1, 1)) == "01.01.2027"
    assert _dt(None) is None


@pytest.mark.parametrize(
    ("wert", "erwartet"),
    [("2026-12-31T23:30:00Z", "01.01.2027"), ("2026-12-31T23:30:00+00:00", "01.01.2027"), ("2026-12-31", "31.12.2026")],
)
def test_suchtreffer_nennt_den_sitzungstag_in_ortszeit(wert: str, erwartet: str) -> None:
    from insight_core.services.search_service import format_search_result

    treffer: dict[str, Any] = {"_type": "meeting", "type": "meeting", "id": "1", "name": "Rat", "start": wert}
    assert format_search_result(treffer)["subtitle"] == erwartet
