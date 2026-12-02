# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Prüfungen der eingecheckten Schnittstellenbeschreibung, ohne Django (Issue #1205).

    python scripts/check_schnittstelle.py [--basis <git-ref>]

1. **Befehlsparität ohne Ausnahmen (#1588):** Jeder Befehl im Register
   (``mandari/hub/contracts/schemas/<name>/v<n>.json`` mit ``"x-kind": "command"``) hat einen Endpunkt mit
   ``x-mandari-command`` in ``docs/schnittstelle/openapi.json``, und jeder Endpunkt nennt einen Befehl des Registers.
   Eine Ausnahmeliste gibt es nicht mehr: Ein Befehl ohne Endpunkt bricht die Prüfung ab. Dass jede Version eines
   Befehls mit Handler eine Operation hat, prüft ``hub/api/tests/test_schnittstelle.py``.
2. **Ratchet (mit ``--basis``):** Die Liste der Operationen mit Anmeldung ohne OAuth-Scopes
   (``mandari/hub/api/openapi/operationen_ohne_scope.json``, Issue #1591) darf gegenüber dem Stand der Basis (etwa
   ``origin/dev``) nur kürzer werden. Gibt es sie dort noch nicht, entfällt der Vergleich; ob sie zur Beschreibung
   passt, prüft ``hub/api/tests/test_schnittstelle_scopes.py``.

Dass die eingecheckte Beschreibung zum Code passt, prüft ``hub/api/tests/test_schnittstelle.py``
(``manage.py schnittstelle_beschreibung --pruefen``); brechende Änderungen gegenüber der Basis erkennt die CI
mit oasdiff.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DESCRIPTION = ROOT / "docs" / "schnittstelle" / "openapi.json"
SCOPE_EXCEPTIONS = ROOT / "mandari" / "hub" / "api" / "openapi" / "operationen_ohne_scope.json"
SCHEMAS = ROOT / "mandari" / "hub" / "contracts" / "schemas"
COMMAND_EXTENSION = "x-mandari-command"
METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")


def registered_commands(schemas: Path = SCHEMAS) -> set[str]:
    """Namen der Befehle im Register (alle Versionen eines Befehls zählen als einer)."""
    found = set()
    for path in schemas.glob("*/v*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("x-kind") == "command":
            found.add(path.parent.name)
    return found


def commands_with_endpoint(document: dict[str, Any]) -> set[str]:
    found = set()
    for item in document.get("paths", {}).values():
        for method in METHODS:
            name = item.get(method, {}).get(COMMAND_EXTENSION)
            if name:
                found.add(str(name))
    return found


def exceptions(text: str, path: Path = SCOPE_EXCEPTIONS, key: str = "operationen") -> list[str]:
    data = json.loads(text)
    entries = data.get(key)
    if not isinstance(entries, list) or not all(isinstance(entry, str) for entry in entries):
        raise SystemExit(f"{path.relative_to(ROOT)}: '{key}' muss eine Liste von Namen sein")
    return entries


def parity_problems(commands: set[str], with_endpoint: set[str]) -> list[str]:
    problems = [
        f"Befehl {name} hat keinen Endpunkt in der Beschreibung ({COMMAND_EXTENSION}). Befehl mit Exposure "
        "registrieren (oder eigenen Endpunkt anbieten); Ausnahmen gibt es nicht."
        for name in sorted(commands - with_endpoint)
    ]
    problems += [
        f"Endpunkt nennt den Befehl {name}, den es im Register nicht gibt." for name in sorted(with_endpoint - commands)
    ]
    return problems


def scope_ratchet_problems(listed: list[str], base: list[str] | None) -> list[str]:
    if base is None:
        return []
    return [
        f"operationen_ohne_scope.json: {name} ist neu. Die Liste darf nur kürzer werden; die Operation braucht Scopes."
        for name in sorted(set(listed) - set(base))
    ]


def base_exceptions(ref: str, path: Path = SCOPE_EXCEPTIONS, key: str = "operationen") -> list[str] | None:
    """Ausnahmeliste im Stand ``ref``; ``None``, wenn es sie dort nicht gibt."""
    relative = path.relative_to(ROOT).as_posix()
    result = subprocess.run(  # noqa: S603 – fester Befehl, ref aus der CI
        ["git", "show", f"{ref}:{relative}"],  # noqa: S607
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if result.returncode != 0:
        print(f"Hinweis: {relative} gibt es in {ref} nicht, der Vergleich entfällt.")
        return None
    return exceptions(result.stdout, path, key)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1] if __doc__ else None)
    parser.add_argument("--basis", help="Git-Stand, gegen den die Liste ohne Scopes nur kürzer werden darf")
    args = parser.parse_args(argv)

    document = json.loads(DESCRIPTION.read_text(encoding="utf-8"))
    with_endpoint = commands_with_endpoint(document)
    problems = parity_problems(registered_commands(), with_endpoint)
    scope_listed = exceptions(SCOPE_EXCEPTIONS.read_text(encoding="utf-8"))
    if args.basis:
        problems += scope_ratchet_problems(scope_listed, base_exceptions(args.basis))
    for problem in problems:
        print(f"FEHLER: {problem}")
    if problems:
        return 1
    print(f"Befehlsparität: {len(with_endpoint)} Befehle mit Endpunkt, keine Ausnahmen.")
    print(f"Operationen mit Anmeldung ohne OAuth-Scopes: {len(scope_listed)} (Liste darf nur kürzer werden).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
