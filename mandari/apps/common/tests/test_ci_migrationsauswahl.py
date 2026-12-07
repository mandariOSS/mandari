# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Auswahl der Migrationstests für einen CI-Lauf (Issue #1113): ``scripts/ci_migrationsauswahl.py``.

Im Pull Request und in der Merge-Queue gegen dev laufen nur die neuen Migrationstests (Modus ``neue``); der Nachtlauf,
jeder andere Volllauf, Pull Requests gegen main oder eine Pflegelinie und Pull Requests, die eine Migration des letzten
Releases ändern, lassen alle laufen. Geprüft an einem kleinen Git-Repository mit main (Release), dev und einem Zweig.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SKRIPT = Path(__file__).resolve().parents[4] / "scripts" / "ci_migrationsauswahl.py"

pytestmark = pytest.mark.skipif(
    not SKRIPT.exists() or shutil.which("git") is None, reason="Skript nur im Repository, braucht git"
)

ALTE_MIGRATION = "mandari/apps/a/migrations/0001_anfang.py"
NEUE_MIGRATION = "mandari/apps/a/migrations/0002_neu.py"
MIGRATIONSTEST = "mandari/apps/a/tests/test_migration.py"


def _skript() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ci_migrationsauswahl", SKRIPT)
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


def _git(repo: Path, *argumente: str) -> str:
    lauf = subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.org", *argumente],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    )
    return lauf.stdout.strip()


def _schreiben(repo: Path, dateien: dict[str, str]) -> str:
    for name, inhalt in dateien.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(inhalt, encoding="utf-8")
    _git(repo, "add", *dateien)
    _git(repo, "commit", "-q", "--no-gpg-sign", "-m", "Stand")
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """main = letztes Release mit einer Migration; dev mit einer neuen Migration; HEAD ist ein Zweig von dev."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _schreiben(
        repo,
        {
            "mandari/apps/a/migrations/__init__.py": "",
            ALTE_MIGRATION: "# alt\n",
            MIGRATIONSTEST: "def test_m(executor):\n    executor.migrate([])\n",
            "mandari/apps/a/tests/test_normal.py": "def test_n():\n    pass\n",
        },
    )
    _git(repo, "checkout", "-q", "-b", "dev")
    _schreiben(repo, {NEUE_MIGRATION: "# neu\n"})
    _git(repo, "checkout", "-q", "-b", "zweig")
    return repo


def _auswahl(repo: Path, ereignis: str = "pull_request", zielzweig: str = "dev") -> dict[str, Any]:
    daten: dict[str, Any] = _skript().auswahl(repo, ereignis, zielzweig, basis="dev", release="main")
    return daten


def test_pull_request_gegen_dev_nur_neue_migrationstests(repo: Path) -> None:
    _schreiben(repo, {"mandari/apps/a/views.py": "X = 1\n"})
    daten = _auswahl(repo)
    assert (daten["modus"], daten["teile"]) == ("neue", 1)
    # Die Migrationen des Releases: nur die auf main, ohne __init__.py
    assert daten["release_migrationen"] == [ALTE_MIGRATION]
    assert daten["release"] == _git(repo, "rev-parse", "main")
    assert daten["geaenderte_dateien"] == ["mandari/apps/a/views.py"]
    assert daten["geaenderte_migrationstests"] == [] and daten["alte_migrationen_geaendert"] == []


def test_geaenderter_migrationstest_steht_in_der_auswahl(repo: Path) -> None:
    _schreiben(repo, {MIGRATIONSTEST: "def test_m(executor):\n    executor.migrate([('a', None)])\n"})
    daten = _auswahl(repo, ereignis="merge_group", zielzweig="")
    assert daten["modus"] == "neue" and daten["geaenderte_migrationstests"] == [MIGRATIONSTEST]
    assert MIGRATIONSTEST in daten["geaenderte_dateien"]


def test_ab_drei_geaenderten_migrationstests_zwei_teile(repo: Path) -> None:
    tests = {
        "mandari/apps/a/tests/test_m0.py": "def test_m():\n    call_command('migrate', 'a')\n",
        "mandari/apps/a/tests/test_m1.py": "class TestM:\n    def test_m(self, e):\n        e.migrate([])\n",
        "mandari/apps/a/tests/test_m2.py": "import pytest\n\npytestmark = pytest.mark.migrationen\n",
    }
    _schreiben(repo, tests)
    daten = _auswahl(repo)
    assert daten["teile"] == 2 and daten["geaenderte_migrationstests"] == sorted(tests)


def test_migrate_nur_in_zeichenketten_oder_hilfsfunktionen_zaehlt_nicht(repo: Path) -> None:
    """Wie testlauf.py: Nur eine Testfunktion mit eigenem migrate-Aufruf oder das Kennzeichen macht den Migrationstest."""
    tests = {
        "mandari/apps/a/tests/test_w0.py": 'QUELLE = "executor.migrate([])"\n\ndef test_w():\n    assert QUELLE\n',
        "mandari/apps/a/tests/test_w1.py": "def hilfe(e):\n    e.migrate([])\n\ndef test_w():\n    pass\n",
        "mandari/apps/a/tests/test_w2.py": "def test_w():\n    assert 'pytest.mark.migrationen'\n",
    }
    _schreiben(repo, tests)
    daten = _auswahl(repo)
    assert daten["geaenderte_migrationstests"] == [] and daten["teile"] == 1


@pytest.mark.parametrize("aenderung", ["aendern", "loeschen", "umbenennen"])
def test_geaenderte_migration_des_releases_laesst_alle_laufen(repo: Path, aenderung: str) -> None:
    if aenderung == "aendern":
        _schreiben(repo, {ALTE_MIGRATION: "# geändert\n"})
    else:
        ziel = [] if aenderung == "loeschen" else ["mandari/apps/a/migrations/0001_umbenannt.py"]
        if ziel:
            _git(repo, "mv", ALTE_MIGRATION, ziel[0])
        else:
            _git(repo, "rm", "-q", ALTE_MIGRATION)
        _git(repo, "commit", "-q", "--no-gpg-sign", "-m", aenderung)
    daten = _auswahl(repo)
    assert (daten["modus"], daten["teile"]) == ("alle", 4)
    assert daten["alte_migrationen_geaendert"] == [ALTE_MIGRATION]
    assert ALTE_MIGRATION in daten["grund"]


def test_neue_migration_im_pull_request_bleibt_beim_modus_neue(repo: Path) -> None:
    _schreiben(repo, {"mandari/apps/a/migrations/0003_im_pr.py": "# neu im Pull Request\n"})
    assert _auswahl(repo)["modus"] == "neue"


@pytest.mark.parametrize(
    ("ereignis", "zielzweig"),
    [
        ("workflow_dispatch", ""),  # Nachtlauf und manueller Start
        ("schedule", ""),
        ("push", ""),
        ("pull_request", "main"),
        ("pull_request", "release/v0.14"),
    ],
)
def test_volllaeufe_und_pull_requests_gegen_main_lassen_alle_laufen(repo: Path, ereignis: str, zielzweig: str) -> None:
    daten = _auswahl(repo, ereignis, zielzweig)
    assert (daten["modus"], daten["teile"]) == ("alle", 4)
    if ereignis != "pull_request":
        assert daten["geaenderte_dateien"] == []


def test_ohne_basis_oder_release_scheitert_das_skript(repo: Path) -> None:
    with pytest.raises(SystemExit, match="--basis fehlt"):
        _skript().auswahl(repo, "pull_request", "dev", basis="", release="main")
    with pytest.raises(SystemExit, match="gescheitert"):
        _skript().auswahl(repo, "workflow_dispatch", release="gibt-es-nicht")


def test_ausgaben_fuer_den_workflow(repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ausgabe = tmp_path / "auswahl" / "migrationsauswahl.json"
    zusammenfassung = tmp_path / "zusammenfassung.md"
    argumente = ["--ereignis", "workflow_dispatch", "--repo", str(repo), "--release", "main"]
    assert _skript().main([*argumente, "--ausgabe", str(ausgabe), "--zusammenfassung", str(zusammenfassung)]) == 0
    zeilen = dict(z.split("=", 1) for z in capsys.readouterr().out.splitlines())
    assert zeilen == {"modus": "alle", "teile": "[1, 2, 3, 4]", "teile_anzahl": "4"}
    daten = json.loads(ausgabe.read_text(encoding="utf-8"))
    assert daten["modus"] == "alle" and daten["release_migrationen"] == [ALTE_MIGRATION]
    assert "Modus: **alle**" in zusammenfassung.read_text(encoding="utf-8")
