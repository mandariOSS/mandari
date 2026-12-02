# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ratchet für Klartext-Inhalte einer Organisation (Issue #1695): Die offene Liste darf nur kürzer werden.

``mandari/apps/common/klartext_offen.json`` nennt die Inhaltsfelder der Mandantenmodelle, die noch im Klartext
stehen. Ein neues Inhaltsfeld wird verschlüsselt angelegt, nie in diese Liste aufgenommen. Das Skript vergleicht die
Liste mit dem Basisstand (``--basis``, etwa ``origin/dev``) und schlägt fehl, sobald ein Eintrag dazukommt.

Neue Einträge in ``KLARTEXT_BEGRUENDET`` (``mandari/apps/common/crypto_inventar.py``) sind erlaubt, wenn es sich um
technisch zwingende Metadaten handelt; das Skript nennt sie, damit die Prüfung im Review sie sieht.

Dass jedes Inhaltsfeld an einer der Stellen steht, prüft ``apps/common/tests/test_crypto_inventar.py`` mit Django.
Dieses Skript braucht weder Django noch eine Datenbank.

Aufruf aus dem Repo-Root:  python scripts/check_klartext_ratchet.py [--basis REF]
"""

from __future__ import annotations

import argparse
import ast
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OFFEN = "mandari/apps/common/klartext_offen.json"
INVENTAR = "mandari/apps/common/crypto_inventar.py"


def _git_show(ref: str, pfad: str) -> str | None:
    ergebnis = subprocess.run(
        ["git", "show", f"{ref}:{pfad}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    return ergebnis.stdout if ergebnis.returncode == 0 else None


def _begruendet(quelltext: str) -> set[str]:
    """Schlüssel von ``KLARTEXT_BEGRUENDET`` aus dem Quelltext, ohne das Modul zu importieren."""
    for knoten in ast.walk(ast.parse(quelltext)):
        ziel = None
        if isinstance(knoten, ast.AnnAssign) and isinstance(knoten.target, ast.Name):
            ziel, wert = knoten.target.id, knoten.value
        elif isinstance(knoten, ast.Assign) and len(knoten.targets) == 1 and isinstance(knoten.targets[0], ast.Name):
            ziel, wert = knoten.targets[0].id, knoten.value
        if ziel == "KLARTEXT_BEGRUENDET" and isinstance(wert, ast.Dict):
            return {schluessel.value for schluessel in wert.keys if isinstance(schluessel, ast.Constant)}
    return set()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--basis", help="Git-Ref des Basisstands, etwa origin/dev")
    args = parser.parse_args(argv)

    aktuell = json.loads((ROOT / OFFEN).read_text(encoding="utf-8"))
    if aktuell != sorted(set(aktuell)):
        print(f"FEHLER: {OFFEN} sortiert und ohne Dubletten halten.")
        return 1
    if not args.basis:
        print(f"{len(aktuell)} Inhaltsfelder noch im Klartext; ohne --basis kein Vergleich.")
        return 0

    basis_text = _git_show(args.basis, OFFEN)
    if basis_text is None:
        print(f"Hinweis: {OFFEN} gibt es in {args.basis} noch nicht; Vergleich entfällt.")
        return 0
    basis = set(json.loads(basis_text))
    neu = sorted(set(aktuell) - basis)
    erledigt = sorted(basis - set(aktuell))

    inventar_basis = _git_show(args.basis, INVENTAR)
    if inventar_basis is not None:
        neu_begruendet = sorted(
            _begruendet((ROOT / INVENTAR).read_text(encoding="utf-8")) - _begruendet(inventar_basis)
        )
        for label in neu_begruendet:
            print(f"Hinweis: neu als Klartext begründet (im Review prüfen): {label}")

    if erledigt:
        print(f"{len(erledigt)} Felder gegenüber {args.basis} verschlüsselt oder entfallen.")
    if neu:
        print("FEHLER: Die Liste der Klartext-Inhalte darf nur kürzer werden. Neu aufgenommen:")
        for label in neu:
            print(f"  {label}")
        print("Neue Inhaltsfelder verschlüsselt anlegen (apps/common/crypto_registry.py), siehe docs/KRYPTOKONZEPT.md.")
        return 1
    print(f"{len(aktuell)} Inhaltsfelder noch im Klartext (Basis {len(basis)}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
