# SPDX-License-Identifier: AGPL-3.0-or-later
"""bash für die Tests der Skripte des Betriebs."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path


def _bash() -> str | None:
    if os.name == "nt":
        # Git Bash; das bash.exe aus System32 wäre WSL
        kandidat = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Git" / "usr" / "bin" / "bash.exe"
        return str(kandidat) if kandidat.exists() else None
    return shutil.which("bash")


BASH = _bash()


def starte(
    skript: str, *argumente: str, cwd: Path, umgebung: Mapping[str, str] | None = None, eingabe: str = ""
) -> subprocess.CompletedProcess[str]:
    """``skript`` (Pfad relativ zu ``cwd``) mit bash ausführen; Ausgaben als UTF-8."""
    assert BASH is not None
    pfad = os.pathsep.join([str(Path(BASH).parent), os.environ.get("PATH", "")])
    return subprocess.run(  # noqa: S603  # festes Skript aus dem Repository
        [BASH, skript, *argumente],
        cwd=cwd,
        env={**os.environ, "PATH": pfad, "LC_ALL": "C.UTF-8", **(umgebung or {})},
        input=eingabe,
        capture_output=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )
