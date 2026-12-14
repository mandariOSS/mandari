# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Prüft, dass die Versionsangaben im Repo zusammenpassen.

Vor dem Release v0.10.0 standen drei verschiedene Nummern an drei Stellen:
Git-Tag ``v0.9.0-beta``, ``mandari/pyproject.toml`` 2.0.0 und
``mandari/package.json`` 1.0.0. Keine davon sagte, was tatsächlich lief. Beim
Schließen einer Sicherheitslücke ist das nicht nur unsauber: Im Advisory steht
dann eine Commit-Kennung statt einer Version, und Selbst-Hoster können nicht
erkennen, ob ihr Stand betroffen ist.

    python scripts/check_version_consistency.py
    python scripts/check_version_consistency.py --tag v0.10.0

Ohne ``--tag`` wird geprüft, dass die Dateien übereinstimmen. Mit ``--tag``
zusätzlich, dass der Release-Tag dieselbe Version nennt.

``mandari/uv.lock`` führt die Version des Projekts mit. Wer sie in ``pyproject.toml``
anhebt, ohne ``uv lock`` auszuführen, bekäme sonst erst im Image-Build (``--locked``)
einen Abbruch – deshalb wird sie hier mitgeprüft.

``publiccode.yml`` (openCode-Softwareverzeichnis, Issue #1942) nennt Version und Datum des
Release (``softwareVersion``, ``releaseDate``). Die Version muss zu ``pyproject.toml`` passen;
hat der CHANGELOG schon einen Abschnitt für diese Version, muss sein Datum ``releaseDate`` sein.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

WURZEL = Path(__file__).resolve().parent.parent
PYPROJECT = WURZEL / "mandari" / "pyproject.toml"
PACKAGE_JSON = WURZEL / "mandari" / "package.json"
UV_LOCK = WURZEL / "mandari" / "uv.lock"
PUBLICCODE = WURZEL / "publiccode.yml"
CHANGELOG = WURZEL / "CHANGELOG.md"
UV_LOCK_PROJEKT = re.compile(r'^\[\[package\]\]\nname = "mandari"\nversion = "([^"]+)"', flags=re.MULTILINE)


def aus_pyproject() -> str:
    for zeile in PYPROJECT.read_text(encoding="utf-8").splitlines():
        treffer = re.match(r'^version\s*=\s*"([^"]+)"', zeile.strip())
        if treffer:
            return treffer.group(1)
    sys.exit(f"{PYPROJECT.name}: keine version-Zeile gefunden")


def aus_package_json() -> str:
    daten = json.loads(PACKAGE_JSON.read_text(encoding="utf-8"))
    version = daten.get("version")
    if not version:
        sys.exit(f"{PACKAGE_JSON.name}: kein version-Feld gefunden")
    return str(version)


def aus_uv_lock() -> str:
    """Version des Projekts selbst, wie sie in der Lock-Datei steht (Eintrag ``name = "mandari"``)."""
    treffer = UV_LOCK_PROJEKT.search(UV_LOCK.read_text(encoding="utf-8").replace("\r\n", "\n"))
    if not treffer:
        sys.exit(f"{UV_LOCK.name}: kein Eintrag für das Projekt mandari gefunden")
    return treffer.group(1)


def aus_publiccode() -> tuple[str, str]:
    """``softwareVersion`` und ``releaseDate`` aus publiccode.yml (nur diese beiden Schlüssel, ohne YAML-Bibliothek)."""
    werte: dict[str, str] = {}
    for zeile in PUBLICCODE.read_text(encoding="utf-8").splitlines():
        treffer = re.match(r'^(softwareVersion|releaseDate):\s*["\']?([^"\'\s#]+)', zeile)
        if treffer:
            werte[treffer.group(1)] = treffer.group(2)
    for schluessel in ("softwareVersion", "releaseDate"):
        if schluessel not in werte:
            sys.exit(f"{PUBLICCODE.name}: kein {schluessel} gefunden")
    return werte["softwareVersion"], werte["releaseDate"]


def changelog_datum(version: str) -> str | None:
    """Datum des CHANGELOG-Abschnitts ``## [<version>] – JJJJ-MM-TT`` oder None, wenn es ihn nicht gibt."""
    muster = re.compile(r"^## \[" + re.escape(version) + r"\]\s*[–-]\s*(\d{4}-\d{2}-\d{2})", flags=re.MULTILINE)
    treffer = muster.search(CHANGELOG.read_text(encoding="utf-8"))
    return treffer.group(1) if treffer else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", help="Release-Tag, z. B. v0.10.0")
    args = parser.parse_args()

    py = aus_pyproject()
    npm = aus_package_json()
    lock = aus_uv_lock()
    pc_version, pc_datum = aus_publiccode()

    probleme: list[str] = []
    if py != npm:
        probleme.append(f"mandari/pyproject.toml sagt {py}, mandari/package.json sagt {npm}")
    if py != lock:
        probleme.append(f"mandari/pyproject.toml sagt {py}, mandari/uv.lock sagt {lock}")
    if py != pc_version:
        probleme.append(f"mandari/pyproject.toml sagt {py}, publiccode.yml (softwareVersion) sagt {pc_version}")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", pc_datum):
        probleme.append(f"publiccode.yml: releaseDate {pc_datum!r} ist kein Datum JJJJ-MM-TT")
    datum = changelog_datum(py)
    if datum and datum != pc_datum:
        probleme.append(f"CHANGELOG.md datiert {py} auf {datum}, publiccode.yml (releaseDate) auf {pc_datum}")

    if args.tag:
        # Release-Tags tragen ein führendes "v", die Dateien nicht.
        tag_version = args.tag.lstrip("vV")
        if tag_version != py:
            probleme.append(f"Tag {args.tag} passt nicht zu mandari/pyproject.toml ({py})")
        if tag_version != npm:
            probleme.append(f"Tag {args.tag} passt nicht zu mandari/package.json ({npm})")

    if probleme:
        print("Versionsangaben passen nicht zusammen:\n")
        for problem in probleme:
            print(f"  - {problem}")
        print(
            "\nBeim Anheben der Version mandari/pyproject.toml, mandari/package.json und in\n"
            "publiccode.yml softwareVersion und releaseDate ändern, im Ordner mandari `uv lock`\n"
            "ausführen (mandari/uv.lock führt die Version mit) und den Tag danach setzen."
        )
        return 1

    print(
        f"OK: Version {py} in pyproject.toml, package.json, uv.lock und publiccode.yml ({pc_datum})"
        + (f", Tag {args.tag} passt." if args.tag else ".")
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
