# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anfragewege mit Mail, die ``SESSION_NOTIFICATION_SUBSCRIPTION=aktiv`` abschaltet (Issue #529).

Die Kennzahl K3c (``scripts/architektur_kennzahlen.py``, ``docs/DATENDREHSCHEIBE.md`` Abschnitt 5) rechnet in ihrer
Einzelheit ``bei_aktiv`` die Wege dieser Liste heraus: Mit ``aktiv`` meldet die Funktion nur ein Ereignis, die Mail
versendet das Abonnement ``session.benachrichtigung`` im Worker. Jeder Eintrag nennt den Test, der das belegt.
Bewusst nicht in der Liste: Ladung samt Erinnerungen und die Einladung in den Sitzungsdienst (bleiben in der Anfrage).
Die Einzelheit beschreibt den störungsfreien Betrieb: Den Rückfall, mit dem die Anfrage selbst versendet, wenn das
Ereignis nicht geschrieben werden kann oder das Abonnement fehlt bzw. pausiert ist, zählt sie nicht.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

MANDARI = Path(__file__).resolve().parents[3]

#: Funktion (``pfad::ort`` relativ zu ``mandari/``) → Test, der belegt, dass sie mit ``aktiv`` keine Mail sendet
ABGESCHALTET_BEI_AKTIV = {
    "apps/session/services/paper_mail.py::vorgelegt": (
        "apps/session/tests/test_benachrichtigung_session.py"
        "::test_vorgelegt_wird_ereignis_und_erst_das_abonnement_versendet"
    ),
    "apps/session/services/paper_mail.py::zurueckgewiesen": (
        "apps/session/tests/test_benachrichtigung_session.py"
        "::test_zurueckgewiesen_wird_ereignis_ohne_anmerkung_und_erst_das_abonnement_versendet"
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
