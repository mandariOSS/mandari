# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Auswahl der Migrationstests für einen Lauf der CI (Issue #1113).

    python scripts/ci_migrationsauswahl.py --ereignis EREIGNIS [--zielzweig ZWEIG] [--basis REF] [--release REF]
                                           [--holen] --ausgabe DATEI [--zusammenfassung DATEI] >> "$GITHUB_OUTPUT"

Lange alte Migrationstests laufen nur noch im Nachtlauf und im Pull Request gegen ``main`` bzw. eine Pflegelinie
(``release/v*``), nicht mehr im Pflicht-Check von Pull Requests und Merge-Queue gegen ``dev`` (Entscheidung vom
07.12.2026). Alt ist ein Migrationstest, der nur Migrationen prüft, die schon im letzten Release stecken, also im Stand
von ``main`` (``--release``, Vorgabe ``main``). Welche Tests das sind, entscheidet ``pytest --migrationsauswahl=DATEI``
(``mandari/apps/common/tests/testlauf.py``) anhand der Migrationen, die ihr Testmodul nennt.

DATEI (JSON) enthält die Migrationsdateien des Releases, die vom Pull Request geänderten Dateien (deren Migrationstests
laufen immer) und den Modus. Nach stdout gehen die Ausgaben für den Workflow:

- ``modus``: ``neue`` im Pull Request und in der Merge-Queue gegen ``dev``. ``alle`` bei jedem anderen Ereignis
  (Nachtlauf und manueller Start, Wochenlauf, push auf ``main``), im Pull Request gegen ``main`` oder ``release/v*`` und
  wenn der Pull Request eine Migration des Releases ändert, löscht oder umbenennt: Die kann jeden älteren Test treffen.
- ``teile``: die Teile des Jobs "Migrationstests" als JSON-Liste, ``teile_anzahl`` ihre Zahl. Alle Tests: vier Teile
  (rund 115 Minuten Testzeit). Nur die neuen: ein Teil, ab drei geänderten Testdateien mit Migrationstests zwei.

``--holen`` holt ``--release`` und ``--basis`` zuerst flach von ``origin`` (in der CI, deren Checkout nur den eigenen
Stand hat); lokal genügt etwa ``--release origin/main --basis origin/dev``. Scheitert ein Abruf (dreimal versucht),
endet das Skript mit einem Fehler: Ohne den Stand des Releases ließe sich kein Test als alt erkennen.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

WURZEL = Path(__file__).resolve().parent.parent

ALLE = "alle"
NEUE = "neue"
#: Ereignisse, in denen nur ein Teil der Jobs läuft (Pfadfilter, pr-check.yml)
EREIGNISSE_MIT_PFADFILTER = ("pull_request", "merge_group")
#: Teile des Jobs "Migrationstests": alle Tests, nur die neuen, nur die neuen bei vielen geänderten Testdateien
TEILE_ALLE = 4
TEILE_NEUE = 1
TEILE_NEUE_VIELE = 2
VIELE_GEAENDERTE_TESTDATEIEN = 3

MIGRATIONSDATEI = re.compile(r"mandari/(?:[^/]+/)*migrations/(?!__init__\.py$)[^/]+\.py")
#: python_files aus mandari/pyproject.toml
TESTDATEI = re.compile(r"mandari/(?:[^/]+/)*(?:test_[^/]*|[^/]*_test)\.py")
#: Vorprüfung und Rückfall bei Syntaxfehlern: ….migrate( oder call_command("migrate", …)
MIGRATE_AUFRUF = re.compile(r"\.migrate\(|call_command\(\s*.migrate")


def _git(repo: Path, *argumente: str, versuche: int = 1) -> str:
    for versuch in range(1, versuche + 1):
        lauf = subprocess.run(  # noqa: S603 - feste Befehle, Argumente aus dem Workflow
            ["git", "-C", str(repo), *argumente],  # noqa: S607 - git aus dem PATH wie im Workflow
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if lauf.returncode == 0:
            return lauf.stdout
        if versuch < versuche:
            time.sleep(3 * versuch)
    raise SystemExit(f"git {' '.join(argumente)} ist gescheitert: {lauf.stderr.strip()}")


def commit(repo: Path, ref: str, holen: bool) -> str:
    """Kennung des Commits zu ``ref``; mit ``holen`` erst flach von origin geholt."""
    if holen:
        _git(repo, "fetch", "--no-tags", "--depth=1", "origin", ref, versuche=3)
        return _git(repo, "rev-parse", "FETCH_HEAD").strip()
    return _git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").strip()


def migrationsdateien(repo: Path, stand: str) -> list[str]:
    """Migrationsdateien (Pfade relativ zum Repository) im Stand ``stand``."""
    dateien = _git(repo, "ls-tree", "-r", "-z", "--name-only", stand, "--", "mandari").split("\0")
    return sorted(datei for datei in dateien if MIGRATIONSDATEI.fullmatch(datei))


def geaenderte_dateien(repo: Path, basis: str, kopf: str = "HEAD") -> list[str]:
    """Geänderte, neue und gelöschte Dateien; eine Umbenennung zählt als Löschen und Anlegen."""
    return sorted(
        datei for datei in _git(repo, "diff", "-z", "--name-only", "--no-renames", basis, kopf).split("\0") if datei
    )


def _ist_migrate_aufruf(knoten: ast.AST) -> bool:
    """Wie ``_ist_migrate_aufruf`` in testlauf.py: ``….migrate(...)`` oder ``call_command("migrate", ...)``."""
    if not isinstance(knoten, ast.Call):
        return False
    ziel = knoten.func
    if isinstance(ziel, ast.Attribute) and ziel.attr == "migrate":
        return True
    name = ziel.id if isinstance(ziel, ast.Name) else ziel.attr if isinstance(ziel, ast.Attribute) else ""
    erstes = knoten.args[0] if knoten.args else None
    return name == "call_command" and isinstance(erstes, ast.Constant) and erstes.value == "migrate"


def _ist_kennzeichen_migrationen(knoten: ast.AST) -> bool:
    """``pytest.mark.migrationen`` bzw. ``mark.migrationen`` im Code, nicht in einer Zeichenkette."""
    if not isinstance(knoten, ast.Attribute) or knoten.attr != "migrationen":
        return False
    wert = knoten.value
    return (isinstance(wert, ast.Attribute) and wert.attr == "mark") or (
        isinstance(wert, ast.Name) and wert.id == "mark"
    )


def ist_migrationstest_datei(repo: Path, datei: str) -> bool:
    """
    Enthält die Testdatei einen Test, den testlauf.py als Migrationstest kennzeichnet?

    Wie dort: Eine Testfunktion ruft selbst ``….migrate(...)`` oder ``call_command("migrate", ...)`` auf, oder die
    Datei setzt ``pytest.mark.migrationen``. Zeichenketten zählen nicht, sonst zählten die Tests der CI-Werkzeuge mit
    (Issue #1113). Lässt sich die Datei nicht zerlegen, entscheidet die Textsuche: lieber ein Teil zu viel.
    """
    pfad = repo / datei
    if not TESTDATEI.fullmatch(datei) or not pfad.is_file():
        return False
    text = pfad.read_text(encoding="utf-8", errors="replace")
    if "migrat" not in text:
        return False
    try:
        baum = ast.parse(text)
    except SyntaxError:
        return bool(MIGRATE_AUFRUF.search(text))
    for knoten in ast.walk(baum):
        if _ist_kennzeichen_migrationen(knoten):
            return True
        if (
            isinstance(knoten, ast.FunctionDef | ast.AsyncFunctionDef)
            and knoten.name.startswith("test")
            and any(_ist_migrate_aufruf(teil) for teil in ast.walk(knoten))
        ):
            return True
    return False


def auswahl(
    repo: Path, ereignis: str, zielzweig: str = "", basis: str = "", release: str = "main", holen: bool = False
) -> dict[str, Any]:
    release_stand = commit(repo, release, holen)
    release_migrationen = migrationsdateien(repo, release_stand)
    if not release_migrationen:
        raise SystemExit(f"Im Release {release} ({release_stand}) stehen keine Migrationen unter mandari/")
    geaendert: list[str] = []
    if ereignis in EREIGNISSE_MIT_PFADFILTER:
        if not basis:
            raise SystemExit(f"--basis fehlt (Ereignis {ereignis})")
        geaendert = geaenderte_dateien(repo, commit(repo, basis, holen))
    alte_geaendert = sorted(set(geaendert) & set(release_migrationen))
    geaenderte_tests = [datei for datei in geaendert if ist_migrationstest_datei(repo, datei)]

    if ereignis not in EREIGNISSE_MIT_PFADFILTER:
        modus, grund = ALLE, f"Ereignis {ereignis}"
    elif zielzweig == "main" or zielzweig.startswith("release/v"):
        modus, grund = ALLE, f"Pull Request gegen {zielzweig}"
    elif alte_geaendert:
        modus, grund = ALLE, f"Migrationen des letzten Releases geändert: {', '.join(alte_geaendert[:3])}"
    else:
        modus, grund = NEUE, "gegen dev: alte Migrationstests nur im Nachtlauf und im Pull Request gegen main"
    if modus == ALLE:
        teile = TEILE_ALLE
    else:
        teile = TEILE_NEUE_VIELE if len(geaenderte_tests) >= VIELE_GEAENDERTE_TESTDATEIEN else TEILE_NEUE
    return {
        "_hinweis": "Auswahl der Migrationstests (scripts/ci_migrationsauswahl.py, Issue #1113)",
        "modus": modus,
        "grund": grund,
        "release": release_stand,
        "release_migrationen": release_migrationen,
        "geaenderte_dateien": geaendert,
        "geaenderte_migrationstests": geaenderte_tests,
        "alte_migrationen_geaendert": alte_geaendert,
        "teile": teile,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Migrationstests für einen CI-Lauf auswählen (alt/neu)")
    parser.add_argument("--ereignis", required=True, help="github.event_name")
    parser.add_argument("--zielzweig", default="", help="github.base_ref (Pull Request)")
    parser.add_argument("--basis", default="", help="Basisstand des Pull Requests bzw. des Queue-Eintrags")
    parser.add_argument("--release", default="main", help="Stand des letzten Releases (Vorgabe: main)")
    parser.add_argument("--holen", action="store_true", help="--release und --basis erst von origin holen")
    parser.add_argument("--repo", type=Path, default=WURZEL)
    parser.add_argument("--ausgabe", type=Path, required=True)
    parser.add_argument("--zusammenfassung", type=Path)
    args = parser.parse_args(argv)

    daten = auswahl(args.repo, args.ereignis, args.zielzweig, args.basis, args.release, args.holen)
    args.ausgabe.parent.mkdir(parents=True, exist_ok=True)
    args.ausgabe.write_text(json.dumps(daten, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    teile = list(range(1, daten["teile"] + 1))
    print(f"modus={daten['modus']}")
    print(f"teile={json.dumps(teile)}")
    print(f"teile_anzahl={daten['teile']}")
    zeilen = [
        "### Migrationstests (Issue #1113)",
        "",
        f"- Modus: **{daten['modus']}** ({daten['grund']}), {daten['teile']} Teil(e)",
        f"- Letztes Release: `{daten['release'][:12]}` mit {len(daten['release_migrationen'])} Migrationen",
        f"- Geänderte Testdateien mit Migrationstests: {len(daten['geaenderte_migrationstests'])}",
        "",
    ]
    print("\n".join(zeilen), file=sys.stderr)
    if args.zusammenfassung:
        with args.zusammenfassung.open("a", encoding="utf-8") as datei:
            datei.write("\n".join(zeilen) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
