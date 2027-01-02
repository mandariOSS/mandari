#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Build-Herkunft eines Release-Images als Prädikat nach SLSA 1.0 (Issue #1956).

    python scripts/slsa_herkunft.py > herkunft.json

Läuft im Job „Attestierungen“ von ``.github/workflows/release.yml`` und beschreibt aus dem Kontext von GitHub Actions,
welcher Workflow welchen Commit gebaut hat. Aufbau wie bei GitHubs eigener Attestierung
(https://actions.github.io/buildtypes/workflow/v1); ``scripts/attestieren.sh`` signiert das Prädikat und hängt es ans
Image. Nur Standardbibliothek.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from typing import Any

BUILD_TYPE = "https://actions.github.io/buildtypes/workflow/v1"
#: Aus der Umgebung jedes GitHub-Laufs (https://docs.github.com/actions/reference/variables-reference)
NOETIG = (
    "GITHUB_SERVER_URL",
    "GITHUB_REPOSITORY",
    "GITHUB_REPOSITORY_ID",
    "GITHUB_REPOSITORY_OWNER_ID",
    "GITHUB_WORKFLOW_REF",
    "GITHUB_REF",
    "GITHUB_SHA",
    "GITHUB_EVENT_NAME",
    "GITHUB_RUN_ID",
    "GITHUB_RUN_ATTEMPT",
    "RUNNER_ENVIRONMENT",
)


def praedikat(umgebung: Mapping[str, str]) -> dict[str, Any]:
    fehlt = [name for name in NOETIG if not umgebung.get(name)]
    if fehlt:
        raise ValueError(f"nur in GitHub Actions, es fehlt: {', '.join(fehlt)}")
    server, repository = umgebung["GITHUB_SERVER_URL"], umgebung["GITHUB_REPOSITORY"]
    # mandariOSS/mandari/.github/workflows/release.yml@refs/tags/v0.16.0
    pfad = umgebung["GITHUB_WORKFLOW_REF"].partition("@")[0].removeprefix(f"{repository}/")
    lauf = f"{server}/{repository}/actions/runs/{umgebung['GITHUB_RUN_ID']}/attempts/{umgebung['GITHUB_RUN_ATTEMPT']}"
    return {
        "buildDefinition": {
            "buildType": BUILD_TYPE,
            "externalParameters": {
                "workflow": {
                    "ref": umgebung["GITHUB_REF"],
                    "repository": f"{server}/{repository}",
                    "path": pfad,
                }
            },
            "internalParameters": {
                "github": {
                    "event_name": umgebung["GITHUB_EVENT_NAME"],
                    "repository_id": umgebung["GITHUB_REPOSITORY_ID"],
                    "repository_owner_id": umgebung["GITHUB_REPOSITORY_OWNER_ID"],
                    "runner_environment": umgebung["RUNNER_ENVIRONMENT"],
                }
            },
            "resolvedDependencies": [
                {
                    "uri": f"git+{server}/{repository}@{umgebung['GITHUB_REF']}",
                    "digest": {"gitCommit": umgebung["GITHUB_SHA"]},
                }
            ],
        },
        "runDetails": {
            "builder": {"id": f"{server}/{umgebung['GITHUB_WORKFLOW_REF']}"},
            "metadata": {"invocationId": lauf},
        },
    }


def main() -> int:
    try:
        ergebnis = praedikat(os.environ)
    except ValueError as exc:
        print(f"slsa_herkunft: {exc}", file=sys.stderr)
        return 2
    json.dump(ergebnis, sys.stdout, ensure_ascii=False, indent=2)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
