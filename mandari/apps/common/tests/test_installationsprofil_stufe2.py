# SPDX-License-Identifier: AGPL-3.0-or-later
"""
``manage.py installationsprofil_stufe2`` (Issue #1594): Arbeitsliste für Stufe 2 der Installationsprofile.

Der Bericht zählt je Modul die Fremdschlüssel, Migrationen und Importe von außerhalb. Die Tests halten fest, dass
bekannte Kopplungen gefunden werden (Gegenprobe), dass nichts aus dem Modul selbst zählt und dass der Bestand der
import-linter-Verträge gelesen wird. Fremdschlüssel und Migrationen dürfen nur weniger werden (``OBERGRENZEN``, Stand
der ADR); die Importe bewacht der Ratchet von import-linter.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

from django.core.management import call_command

from apps.common.management.commands import installationsprofil_stufe2 as stufe2

SESSION = ("apps.session",)
WORK = ("apps.work",)
#: Stand 06.12.2026 (ADR „Installationsprofile“, Abschnitt 3): sinkt ein Wert, hier und in der ADR nachziehen
OBERGRENZEN = {"session": {"fremdschluessel": 3, "migrationen": 2}, "work": {"fremdschluessel": 0, "migrationen": 0}}


def test_hindernisse_werden_nicht_mehr() -> None:
    for kennung, pakete in (("session", SESSION), ("work", WORK)):
        assert len(stufe2.fremdschluessel(pakete)) <= OBERGRENZEN[kennung]["fremdschluessel"], kennung
        assert len(stufe2.migrationen(pakete)) <= OBERGRENZEN[kennung]["migrationen"], kennung


def test_fremdschluessel_von_aussen_auf_session() -> None:
    funde = stufe2.fremdschluessel(SESSION)
    # Beschluss-Abos des Bürgerportals zeigen auf Tagesordnungspunkte in Session (ADR A11)
    assert "insight_core.DecisionSubscription.agenda_item -> session.SessionAgendaItem" in funde
    # Nichts aus Session selbst
    assert not [fund for fund in funde if fund.startswith("session.")]


def test_migrationen_von_aussen_haengen_an_session() -> None:
    funde = stufe2.migrationen(SESSION)
    assert funde, "Gegenprobe: Work hängt mit Anträgen an Migrationen von Session"
    assert all(not fund.startswith("session.") for fund in funde)
    assert all(" -> session." in fund for fund in funde)


def test_work_ohne_fremdschluessel_und_migrationen_von_aussen() -> None:
    """Seit #1594 verweist die Kontaktanfrage des Bürgerportals nur mit einer Kennung auf das Support-Ticket."""
    assert stufe2.fremdschluessel(WORK) == []
    assert stufe2.migrationen(WORK) == []


def test_importe_aus_dem_bestand_der_vertraege(tmp_path: Path) -> None:
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        """
[[tool.importlinter.contracts]]
id = "beispiel"
ignore_imports = [
    "**.tests.** -> **",
    "apps.work.x -> apps.session.models",
    "apps.session.y -> apps.session.models",
    "insight_core.z -> apps.session.services.a",
    "apps.session.b -> apps.work.models",
]
""",
        encoding="utf-8",
    )
    assert stufe2.importe(SESSION, pyproject) == [
        "apps.work.x -> apps.session.models",
        "insight_core.z -> apps.session.services.a",
    ]


def test_bericht_als_json_mit_hinweis_fuer_das_buergerportal() -> None:
    ausgabe = io.StringIO()
    call_command("installationsprofil_stufe2", "--json", stdout=ausgabe)
    daten = {eintrag["modul"]: eintrag for eintrag in json.loads(ausgabe.getvalue())}
    assert set(daten) == {"session", "work", "portal"}
    assert "A11" in daten["portal"]["hinweis"]
    for kennung in ("session", "work"):
        assert {"fremdschluessel", "migrationen", "importe"} <= set(daten[kennung])
    # Im Repository liegt pyproject.toml: Der Bestand ist gelesen
    assert daten["session"]["importe"]


def test_liste_ist_lesbar() -> None:
    ausgabe = io.StringIO()
    call_command("installationsprofil_stufe2", stdout=ausgabe, no_color=True)
    text = ausgabe.getvalue()
    assert "Session (session)" in text and "Fremdschlüssel von außerhalb:" in text
