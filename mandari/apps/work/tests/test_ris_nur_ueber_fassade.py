# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Work liest Ratsdaten nur über die Lese-Fassade (Issue #1590, ``docs/adr/20260929-kanonisches-modell.md``).

Die Kennzahl K5 (``scripts/check_ris_access_ratchet.py``) zählt nur ``OParl*.objects``; in Work ist sie seit #1624 null.
Diese Fitnessfunktion hält darüber hinaus fest, dass Work das Tabellenschema des RIS-Bestands nicht kennt:

- **Keine Modelle zur Laufzeit:** Work importiert nichts aus ``insight_core.models``; Typen nur unter
  ``if TYPE_CHECKING:``. Fremdschlüssel nennen ihr Ziel als Text (``"insight_core.OParlMeeting"``).
- **Keine eigenen Regeln für Zurückgenommenes:** Was mandari Session zurückgenommen hat, lässt die Fassade aus
  (kein ``withdrawn_q`` in Work).
- **Keine eigenen Abfragen auf Ergebnissen der Fassade:** Was die Fassade liefert, grenzt Work nicht weiter ein, lädt
  es nicht anders (``only``, ``defer``) und sortiert es nicht um (``filter``, ``exclude``, ``annotate``, ``values`` …,
  ``order_by``, ``get`` mit Feldern) und schreibt es nie (``update``, ``delete``). Vorladen, begrenzen und zählen bleibt
  erlaubt (``select_related``, ``prefetch_related``, ``count``, ``exists``, ``first``, Ausschnitt). Filter auf
  Tabellenfelder gehören als Funktion in die Fassade (``hub/ris/selectors.py``, ``hub/ris/recherche.py``).

Die Prüfung liest den Syntaxbaum und folgt Ergebnissen der Fassade innerhalb einer Funktion über Zuweisungen, auch über
Weiterleitungen in Work: Funktionen, die nur das Ergebnis der Fassade zurückgeben, und Namen, die eine Funktion der
Fassade übernehmen (``meetings_queryset = recherche.meetings_queryset``). Schleifen, Mehrfachzuweisungen und
Bedingungen verfolgt sie nicht (Näherung wie bei den Ratchets).
"""

from __future__ import annotations

import ast
from collections.abc import Iterator, Mapping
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
        "only",
        "defer",
        "latest",
        "earliest",
        "union",
        "intersection",
        "difference",
    }
)
#: Aufrufe, die nur mit Feldangaben eine Abfrage formen (``get(pk=…)``, ``distinct("name")``); ohne sind sie erlaubt
MIT_FELDERN = frozenset({"get", "distinct"})
#: Alle Funktionen eines Moduls (Fassade) statt einer Auswahl (Weiterleitungen in Work)
ALLE: frozenset[str] = frozenset({"*"})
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


def modulname(pfad: Path) -> str:
    """Punktname eines Moduls von Work (``apps.work.ris.selectors``, Paket ohne ``__init__``)."""
    teile = ["apps", "work", *pfad.relative_to(WORK).with_suffix("").parts]
    return ".".join(teile[:-1] if teile[-1] == "__init__" else teile)


def _absolut(knoten: ast.ImportFrom, modul: str, paket: bool) -> str:
    """Modul eines Imports, auch relativ (``from .. import selectors``)."""
    if not knoten.level:
        return knoten.module or ""
    basis = modul.split(".") if paket else modul.split(".")[:-1]
    basis = basis[: len(basis) - (knoten.level - 1)]
    return ".".join([*basis, knoten.module] if knoten.module else basis)


def _herkunft(
    baum: ast.AST, modul: str = "", paket: bool = False, weiterleitungen: Mapping[str, frozenset[str]] = {}
) -> tuple[dict[str, frozenset[str]], set[str]]:
    """
    (Namen von Modulen mit Funktionen, deren Ergebnis aus der Fassade stammt: alle (``ALLE``) oder eine Auswahl;
    Namen solcher Funktionen, direkt importiert). Fassade und Weiterleitungen in Work (``weiterleitungen``).
    """
    quellen: dict[str, frozenset[str]] = dict.fromkeys(FASSADE, ALLE) | dict(weiterleitungen)
    module: dict[str, frozenset[str]] = {}
    funktionen: set[str] = set()
    for knoten in ast.walk(baum):
        if isinstance(knoten, ast.ImportFrom):
            herkunft = _absolut(knoten, modul, paket)
            for alias in knoten.names:
                name = alias.asname or alias.name
                if f"{herkunft}.{alias.name}" in quellen:
                    module[name] = quellen[f"{herkunft}.{alias.name}"]
                elif herkunft in quellen and (quellen[herkunft] is ALLE or alias.name in quellen[herkunft]):
                    funktionen.add(name)
        elif isinstance(knoten, ast.Import):
            for alias in knoten.names:
                if alias.name in quellen and alias.asname:
                    module[alias.asname] = quellen[alias.name]
    return module, funktionen


class _Wurzel:
    """Woher ein Ausdruck stammt: aus einem Aufruf der Fassade oder aus einer lokalen Variable."""

    def __init__(self, module: Mapping[str, frozenset[str]], funktionen: set[str]) -> None:
        self.module = module
        self.funktionen = funktionen

    def __call__(self, ausdruck: ast.AST) -> str | None:
        while True:
            if isinstance(ausdruck, ast.Call):
                funktion = ausdruck.func
                if isinstance(funktion, ast.Attribute) and isinstance(funktion.value, ast.Name):
                    auswahl = self.module.get(funktion.value.id)
                    if auswahl is not None and (auswahl is ALLE or funktion.attr in auswahl):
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


def _weiterleitend(baum: ast.Module, wurzel: _Wurzel) -> set[str]:
    """
    Namen eines Moduls, die ein Ergebnis der Fassade weitergeben: Funktionen, deren ``return`` alle aus der Fassade
    stammen, und Namen, die eine Funktion der Fassade übernehmen.
    """
    namen: set[str] = set()
    for knoten in baum.body:
        if isinstance(knoten, ast.Assign) and isinstance(knoten.value, ast.Attribute):
            wert = knoten.value
            if isinstance(wert.value, ast.Name):
                auswahl = wurzel.module.get(wert.value.id)
                if auswahl is not None and (auswahl is ALLE or wert.attr in auswahl):
                    namen.update(ziel.id for ziel in knoten.targets if isinstance(ziel, ast.Name))
        elif isinstance(knoten, ast.FunctionDef | ast.AsyncFunctionDef):
            rueckgaben = [
                r.value
                for r in ast.walk(knoten)
                if isinstance(r, ast.Return)
                and r.value is not None
                and not (isinstance(r.value, ast.Constant) and r.value.value is None)
            ]
            if rueckgaben and all(wurzel(wert) == "<fassade>" for wert in rueckgaben):
                namen.add(knoten.name)
    return namen


def weiterleitungen(baeume: Mapping[str, tuple[ast.Module, bool]]) -> dict[str, frozenset[str]]:
    """Weiterleitungen je Modul von Work (Punktname -> Namen), bis sich nichts mehr ändert (auch über mehrere Stufen)."""
    gefunden: dict[str, frozenset[str]] = {}
    while True:
        neu: dict[str, frozenset[str]] = {}
        for modul, (baum, paket) in baeume.items():
            module, funktionen = _herkunft(baum, modul, paket, gefunden)
            namen = _weiterleitend(baum, _Wurzel(module, funktionen))
            if namen:
                neu[modul] = frozenset(namen)
        if neu == gefunden:
            return gefunden
        gefunden = neu


def eigene_abfragen(
    baum: ast.AST, modul: str = "", paket: bool = False, weiter: Mapping[str, frozenset[str]] = {}
) -> list[tuple[int, str]]:
    """(Zeile, Aufruf), wo Work ein Ergebnis der Fassade eingrenzt, anders lädt, umsortiert oder schreibt."""
    module, funktionen = _herkunft(baum, modul, paket, weiter)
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
            aufruf = knoten.func.attr
            if aufruf in MIT_FELDERN:
                if not knoten.keywords and not (aufruf == "distinct" and knoten.args):
                    continue  # ``dict.get(schlüssel)``, ``distinct()``
            elif aufruf not in EINGRENZEN:
                continue
            elif aufruf == "values" and not knoten.args and not knoten.keywords:
                continue  # ``dict.values()``: Die Fassade liefert auch Zuordnungen
            herkunft = wurzel(knoten.func.value)
            if herkunft == "<fassade>" or herkunft in aus_fassade:
                funde.append((knoten.lineno, aufruf))
    return sorted(set(funde))


def _baeume() -> Iterator[tuple[str, ast.Module]]:
    for pfad in betriebscode():
        yield pfad.relative_to(WORK).as_posix(), ast.parse(pfad.read_text(encoding="utf-8"))


def _work() -> dict[str, tuple[ast.Module, bool, str]]:
    """Betriebscode von Work: Punktname -> (Syntaxbaum, Paket?, Pfad)."""
    return {
        modulname(pfad): (ast.parse(pfad.read_text(encoding="utf-8")), pfad.name == "__init__.py", pfad.as_posix())
        for pfad in betriebscode()
    }


def test_work_importiert_keine_ris_modelle_zur_laufzeit() -> None:
    funde = [f"{name}:{zeile}" for name, baum in _baeume() for zeile in modelle_zur_laufzeit(baum)]
    assert funde == [], "Ratsdaten nur über hub.ris.selectors bzw. hub.ris.recherche lesen, Typen unter TYPE_CHECKING"


def test_work_kennt_keine_eigene_regel_fuer_zurueckgenommenes() -> None:
    funde = [f"{name}:{zeile}" for name, baum in _baeume() for zeile in zurueckgenommen_selbst(baum)]
    assert funde == [], "Zurückgenommenes lässt die Fassade aus (Funktion in hub.ris ergänzen)"


def test_work_grenzt_ergebnisse_der_fassade_nicht_selbst_ein() -> None:
    work = _work()
    weiter = weiterleitungen({modul: (baum, paket) for modul, (baum, paket, _) in work.items()})
    funde = [
        f"{Path(pfad).relative_to(WORK).as_posix()}:{zeile} .{aufruf}()"
        for modul, (baum, paket, pfad) in work.items()
        for zeile, aufruf in eigene_abfragen(baum, modul, paket, weiter)
    ]
    assert funde == [], "Filter auf Tabellenfelder gehören als Funktion in die Fassade"


def test_weiterleitungen_in_work_werden_erkannt() -> None:
    """Die Prüfung sieht auch Ergebnisse der Fassade, die über Module von Work kommen (Stichproben)."""
    work = _work()
    weiter = weiterleitungen({modul: (baum, paket) for modul, (baum, paket, _) in work.items()})
    assert {"meetings_queryset", "orm_search", "persons_queryset"} <= weiter["apps.work.ris.selectors"]
    assert {"meetings_between", "committee_choices"} <= weiter["apps.work.meetings.selectors"]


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


@pytest.mark.parametrize(
    ("quelltext", "funde"),
    [
        (
            "from hub.ris import selectors as ris\ndef f(p):\n    return ris.files_of_paper(p).defer('raw_json')",
            [(3, "defer")],
        ),
        ("from hub.ris import selectors as ris\ndef f(b):\n    return ris.meetings(b).get(pk=1)", [(3, "get")]),
        (
            "from hub.ris import selectors as ris\ndef f(b):\n    return ris.meetings(b).distinct('name')",
            [(3, "distinct")],
        ),
        # ``dict.get`` und ``distinct()`` ohne Felder sind erlaubt
        ("from hub.ris import selectors as ris\ndef f(b):\n    return ris.agenda_overview(b).get(1)", []),
        ("from hub.ris import selectors as ris\ndef f(b):\n    return ris.meetings(b).distinct()", []),
    ],
)
def test_erkennt_weitere_aufrufe(quelltext: str, funde: list[tuple[int, str]]) -> None:
    assert eigene_abfragen(ast.parse(quelltext)) == funde


def test_folgt_weiterleitungen_in_work() -> None:
    weiterleitend = ast.parse(
        "from hub.ris import recherche, selectors as ris\n"
        "listen = recherche.meetings_queryset\n"
        "def zwischen(b, s, e):\n    return ris.meetings_between(b, s, e)\n"
        "def leer(b):\n    if not b:\n        return None\n    return ris.meetings(b)\n"
        "def eigenes(o):\n    return Note.objects.filter(o=o)\n"
    )
    aufrufer = ast.parse(
        "from . import selectors\nfrom .selectors import zwischen\n"
        "def f(b):\n    a = selectors.listen(b).filter(x=1)\n    c = zwischen(b, 1, 2).order_by('start')\n"
        "    d = selectors.leer(b).exclude(y=2)\n    return selectors.eigenes(b).filter(z=3)\n"
    )
    weiter = weiterleitungen(
        {"apps.work.ris.selectors": (weiterleitend, False), "apps.work.ris.views": (aufrufer, False)}
    )

    assert weiter == {"apps.work.ris.selectors": frozenset({"listen", "zwischen", "leer"})}
    assert eigene_abfragen(aufrufer, "apps.work.ris.views", False, weiter) == [
        (4, "filter"),
        (5, "order_by"),
        (6, "exclude"),
    ]


def test_erkennt_withdrawn_q() -> None:
    assert zurueckgenommen_selbst(ast.parse("from x import withdrawn_q\nq = m.withdrawn_q()\nwithdrawn_q('p')")) == [
        1,
        2,
        3,
    ]
