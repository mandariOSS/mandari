# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anfragewege mit Mail, die ``INSIGHT_NOTIFICATION_SUBSCRIPTION=aktiv`` abschaltet (Issue #529).

Die Kennzahl K3c (``scripts/architektur_kennzahlen.py``, ``docs/DATENDREHSCHEIBE.md`` Abschnitt 5) rechnet in ihrer
Einzelheit ``bei_aktiv`` die Wege dieser Liste heraus: Mit ``aktiv`` meldet die Funktion nur ein Ereignis (das
Kontaktformular reiht einen Auftrag ein), die Mail versendet das Abonnement ``insight.benachrichtigung`` im Worker.
Jeder Eintrag nennt den Test, der das belegt. Der Digest und die Erinnerungen per Befehl laufen ohnehin im Worker.
Die Einzelheit beschreibt den störungsfreien Betrieb: Den Rückfall, mit dem die Anfrage selbst versendet, wenn das
Ereignis nicht geschrieben werden kann oder das Abonnement fehlt bzw. pausiert ist, zählt sie nicht.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

MANDARI = Path(__file__).resolve().parents[2]

#: Funktion (``pfad::ort`` relativ zu ``mandari/``) → Test, der belegt, dass sie mit ``aktiv`` keine Mail sendet
ABGESCHALTET_BEI_AKTIV = {
    "insight_core/services/question_service.py::eingereicht_melden": (
        "insight_core/tests/test_benachrichtigung_portal.py"
        "::test_frage_einreichen_wird_ereignis_und_erst_das_abonnement_versendet"
    ),
    "insight_core/services/question_service.py::zur_moderation_melden": (
        "insight_core/tests/test_benachrichtigung_portal.py"
        "::test_frage_einreichen_wird_ereignis_und_erst_das_abonnement_versendet"
    ),
    "insight_core/services/question_service.py::freigeschaltet_melden": (
        "insight_core/tests/test_benachrichtigung_portal.py"
        "::test_freischalten_erinnern_und_antworten_ueber_das_abonnement"
    ),
    "insight_core/services/question_service.py::antwort_freigeschaltet_melden": (
        "insight_core/tests/test_benachrichtigung_portal.py"
        "::test_freischalten_erinnern_und_antworten_ueber_das_abonnement"
    ),
    "insight_core/services/question_service.py::erinnern": (
        "insight_core/tests/test_benachrichtigung_portal.py"
        "::test_freischalten_erinnern_und_antworten_ueber_das_abonnement"
    ),
    "insight_core/services/abos.py::bestaetigung_anfordern": (
        "insight_core/tests/test_benachrichtigung_portal.py"
        "::test_abo_bestaetigung_wird_ereignis_und_erst_das_abonnement_versendet"
    ),
    "insight_core/services/vorgang_abo.py::bestaetigung_anfordern": (
        "insight_core/tests/test_benachrichtigung_portal.py"
        "::test_vorgangs_abo_bestaetigung_wird_ereignis_und_erst_das_abonnement_versendet"
    ),
    "insight_core/services/decision_tracking.py::send_confirmation": (
        "insight_core/tests/test_benachrichtigung_portal.py"
        "::test_beschluss_abo_bestaetigung_wird_ereignis_und_erst_das_abonnement_versendet"
    ),
    "insight_core/services/decision_tracking.py::notify_status_change": (
        "insight_core/tests/test_benachrichtigung_portal.py"
        "::test_neuer_umsetzungsstand_wird_ereignis_und_erst_das_abonnement_versendet"
    ),
    "insight_core/services/kontakt.py::eingegangen": (
        "insight_core/tests/test_benachrichtigung_portal.py::test_kontaktformular_mit_aktiv_reiht_nur_die_kennung_ein"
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
