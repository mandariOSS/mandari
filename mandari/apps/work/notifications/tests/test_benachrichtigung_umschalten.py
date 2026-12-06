# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anfragewege mit Mail, die ``WORK_NOTIFICATION_SUBSCRIPTION=aktiv`` abschaltet (Issue #529).

Die Kennzahl K3c (``scripts/architektur_kennzahlen.py``, ``docs/DATENDREHSCHEIBE.md`` Abschnitt 5) zählt die
Funktionen, die eine Mail über den Mail-Dienst senden und aus einer Anfrage erreichbar sind. Ihre Einzelheit
``bei_aktiv`` rechnet die Wege dieser Liste heraus: Mit ``aktiv`` schreibt die Funktion nur ein Ereignis, die Mails
reiht das Abonnement ``benachrichtigung`` im Worker als Auftrag ein. Jeder Eintrag nennt den Test, der das belegt.
Bleibt ein alter Weg ohne Schalter, steht er weiter in ``bei_aktiv``.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

MANDARI = Path(__file__).resolve().parents[4]

#: Funktion (``pfad::ort`` relativ zu ``mandari/``) → Test, der belegt, dass sie mit ``aktiv`` keine Mail sendet
ABGESCHALTET_BEI_AKTIV = {
    "apps/work/faction/invitations.py::dispatch_invitations": (
        "apps/work/notifications/tests/test_benachrichtigung_fraktionssitzungen.py"
        "::test_einladung_wird_ereignis_und_erst_das_abonnement_versendet"
    ),
    "apps/work/faction/vorbereiten.py::offene_erinnern": (
        "apps/work/notifications/tests/test_benachrichtigung_fraktionssitzungen.py"
        "::test_offene_erinnern_wird_ereignis_und_auftrag"
    ),
}


def _funktionen(pfad: Path) -> set[str]:
    baum = ast.parse(pfad.read_text(encoding="utf-8"), filename=str(pfad))
    return {knoten.name for knoten in baum.body if isinstance(knoten, ast.FunctionDef | ast.AsyncFunctionDef)}


@pytest.mark.parametrize(("weg", "beleg"), sorted(ABGESCHALTET_BEI_AKTIV.items()))
def test_jeder_abgeschaltete_weg_ist_belegt(weg: str, beleg: str) -> None:
    pfad, funktion = weg.split("::")
    testdatei, test = beleg.split("::")
    assert funktion in _funktionen(MANDARI / pfad), f"{weg} gibt es nicht"
    assert test in _funktionen(MANDARI / testdatei), f"Beleg {beleg} fehlt"
