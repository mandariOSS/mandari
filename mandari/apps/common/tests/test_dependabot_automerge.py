# SPDX-License-Identifier: AGPL-3.0-or-later
"""Der Workflow für kleine Updates von Dependabot führt nur zusammen, was dafür freigegeben ist (#2072)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[4]
WORKFLOW = REPO / ".github" / "workflows" / "dependabot-automerge.yml"

pytestmark = pytest.mark.skipif(not WORKFLOW.exists(), reason="Workflow nur im Repository, nicht im Image")


def _workflow() -> dict[Any, Any]:
    daten: dict[Any, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return daten


def test_nur_dependabot_und_nur_gegen_dev() -> None:
    workflow = _workflow()
    # YAML 1.1 liest den Schlüssel „on“ als True
    ausloeser = workflow[True]
    assert set(ausloeser) == {"pull_request"}
    assert ausloeser["pull_request"]["branches"] == ["dev"]
    bedingung = workflow["jobs"]["vormerken"]["if"]
    assert "github.event.pull_request.user.login == 'dependabot[bot]'" in bedingung
    assert "github.actor == 'dependabot[bot]'" in bedingung


def test_hauptversionen_und_actions_bleiben_handarbeit() -> None:
    schritte = _workflow()["jobs"]["vormerken"]["steps"]
    zusammenfuehren = schritte[-1]
    assert "package-ecosystem != 'github_actions'" in zusammenfuehren["if"]
    assert "semver-major" not in zusammenfuehren["if"]
    # --auto wartet auf die Pflichtprüfung und die Merge-Queue
    assert zusammenfuehren["run"].strip() == 'gh pr merge "$PR_URL" --auto'


def test_versionsbereiche_bleiben_handarbeit() -> None:
    """Bei „requirement from <8,>=7 to …“ rät die Aktion die Art des Updates und hält Hauptversionen für klein."""
    bedingung = _workflow()["jobs"]["vormerken"]["steps"][-1]["if"]
    assert "!contains(github.event.pull_request.title, ' requirement') &&" in bedingung
    assert "!contains(steps.update.outputs.previous-version, ',') &&" in bedingung


def test_checkt_keinen_fremden_stand_aus() -> None:
    schritte = _workflow()["jobs"]["vormerken"]["steps"]
    assert not any("checkout" in schritt.get("uses", "") for schritt in schritte)
