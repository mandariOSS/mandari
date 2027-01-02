# SPDX-License-Identifier: AGPL-3.0-or-later
"""Erkennung von Markup, das einen Baustein nachbaut (scripts/check_work_bausteine_ratchet.py, Issue #951)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

SKRIPT = Path(__file__).resolve().parents[4] / "scripts" / "check_work_bausteine_ratchet.py"


def _skript() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_work_bausteine_ratchet", SKRIPT)
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    sys.modules["check_work_bausteine_ratchet"] = modul
    spec.loader.exec_module(modul)
    return modul


skript = _skript()


@pytest.mark.parametrize(
    ("tag", "attribute", "erwartet"),
    [
        ("button", ' type="button" class="px-3 py-1.5 rounded-md bg-primary text-primary-foreground"', "knopf"),
        ("a", ' href="/x/" class="inline-flex px-3 h-8 rounded-md border border-gray-300"', "knopf"),
        ("div", ' class="rounded-lg border border-gray-200 bg-white p-4"', "flaeche"),
        ("p", ' class="rounded-md border bg-amber-50 px-3 py-2 text-sm"', "hinweis"),
        ("input", ' type="text" name="q" class="h-9 rounded-md border border-gray-300 px-3"', "feld"),
        ("div", ' class="fixed inset-0 z-50 bg-black/40"', "ueberlagerung"),
        # Keine Funde: Textlink, Kontrollkästchen, Fläche ohne Rahmen, Klassen mit Template-Ausdruck
        ("a", ' href="/x/" class="text-sm underline underline-offset-4"', None),
        ("input", ' type="checkbox" class="h-4 w-4 rounded border-gray-300"', None),
        ("div", ' class="rounded-md bg-muted px-5 py-4"', None),
        ("button", ' class="{{ klasse }} px-3 rounded-md border"', None),
    ],
)
def test_art(tag: str, attribute: str, erwartet: str | None) -> None:
    assert skript.art(tag, attribute) == erwartet


def test_stand_nicht_ueber_der_baseline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Der Lauf über die Vorlagen bleibt bei der Baseline (wie der Schritt der CI)."""
    monkeypatch.chdir(SKRIPT.parents[1])
    assert skript.main([]) == 0
