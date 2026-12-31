# SPDX-License-Identifier: AGPL-3.0-or-later
"""Der Workflow für kleine Updates von Dependabot führt nur zusammen, was dafür freigegeben ist (#2072)."""

from __future__ import annotations

import json
import shutil
import subprocess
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


def _schritt(name: str) -> dict[str, Any]:
    return next(dict(s) for s in _workflow()["jobs"]["vormerken"]["steps"] if s["name"] == name)


def _update(art: str | None, vorher: str = "1.2.3", oekosystem: str = "uv") -> dict[str, Any]:
    return {"packageEcosystem": oekosystem, "updateType": art, "prevVersion": vorher}


MINOR, PATCH, MAJOR = (f"version-update:semver-{art}" for art in ("minor", "patch", "major"))


def test_nur_dependabot_und_nur_gegen_dev() -> None:
    workflow = _workflow()
    # YAML 1.1 liest den Schlüssel „on“ als True
    ausloeser = workflow[True]
    assert set(ausloeser) == {"pull_request"}
    assert ausloeser["pull_request"]["branches"] == ["dev"]
    assert workflow["jobs"]["vormerken"]["if"] == "github.event.pull_request.user.login == 'dependabot[bot]'"
    # Nach einem fremden Push fehlen die Angaben, die Freigabe fällt weg und die Vormerkung wird zurückgenommen
    assert _schritt("Art des Updates lesen")["if"] == "github.actor == 'dependabot[bot]'"
    assert _schritt("Frühere Vormerkung zurücknehmen")["if"] == "steps.freigabe.outputs.ergebnis == 'nein'"


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq fehlt")
@pytest.mark.parametrize(
    ("updates", "frei"),
    [
        ([_update(MINOR), _update(PATCH)], True),
        ([_update(None, oekosystem="docker"), _update(PATCH, oekosystem="docker")], True),
        ([_update("", oekosystem="docker")], True),
        ([], False),
        ([_update(MAJOR)], False),
        ([_update(MINOR), _update(MAJOR)], False),
        # Eine Abhängigkeit ohne erkannte Art in einer Gruppe darf nicht untergehen
        ([_update(MINOR), _update(None)], False),
        # „requirement from <8.0,>=7.0 to >=8.1.1“: Die Aktion hält 8.0 für die alte Version und meldet minor
        ([_update(MINOR, vorher="8.0,>=7.0")], False),
        ([_update(MINOR, oekosystem="github_actions")], False),
        ([_update(MAJOR, oekosystem="docker")], False),
    ],
)
def test_freigabe_je_abhaengigkeit(updates: list[dict[str, Any]], frei: bool) -> None:
    filter_ = _schritt("Freigabe prüfen")["env"]["FILTER"]
    lauf = subprocess.run(["jq", "-e", filter_], input=json.dumps(updates), capture_output=True, text=True, check=False)
    assert lauf.stdout.strip() == ("true" if frei else "false"), lauf.stderr
    assert (lauf.returncode == 0) is frei


def test_zusammenfuehren_erst_nach_der_ci() -> None:
    # --auto wartet auf die Pflichtprüfung und die Merge-Queue
    assert _schritt("Nach grüner CI zusammenführen")["run"].strip() == 'gh pr merge "$PR_URL" --auto'
    assert "ergebnis == 'ja'" in _schritt("Als GitHub-App anmelden")["if"]


def test_checkt_keinen_fremden_stand_aus() -> None:
    schritte = _workflow()["jobs"]["vormerken"]["steps"]
    assert not any("checkout" in schritt.get("uses", "") for schritt in schritte)
