# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Signierte Freigabeerklärung im Release-Tag (Issue #2076, Grundschutz++ TEST.4.2): ``scripts/freigabe.py`` nimmt nur einen
Tag an, den ein Schlüssel aus ``allowed_signers`` signiert hat und dessen Erklärung genau diesen Commit nennt. Ohne sie
baut der Release-Workflow keine Images.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[4]
SKRIPT = REPO / "scripts" / "freigabe.py"

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("ssh-keygen") is None, reason="git oder ssh-keygen nicht vorhanden"
)


@pytest.fixture(scope="module")
def freigabe() -> ModuleType:
    spec = importlib.util.spec_from_file_location("freigabe", SKRIPT)
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


def _schluessel(ordner: Path, name: str) -> Path:
    datei = ordner / name
    subprocess.run(  # noqa: S603
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(datei)],  # noqa: S607
        check=True,
        stdin=subprocess.DEVNULL,
    )
    return datei


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Repository mit zwei Commits der Version 0.16.0, dem erlaubten Schlüssel „leitung“ und einem fremden."""
    # Einstellungen des Rechners (Signaturschlüssel, Hooks) bleiben außen vor
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    ordner = tmp_path / "repo"
    (ordner / "mandari").mkdir(parents=True)
    monkeypatch.chdir(ordner)
    _git("init", "-q")
    for name, wert in (
        ("user.name", "Leitung"),
        ("user.email", "leitung@example.org"),
        ("gpg.format", "ssh"),
        ("core.autocrlf", "false"),
    ):
        _git("config", name, wert)
    (ordner / "mandari" / "pyproject.toml").write_text('[project]\nversion = "0.16.0"\n', encoding="utf-8")
    (ordner / "CHANGELOG.md").write_text("## [0.16.0] – 2027-01-12\n", encoding="utf-8")
    _git("add", ".")
    _git("commit", "-q", "-m", "eins")
    _git("commit", "-q", "--allow-empty", "-m", "zwei")
    signaturen = tmp_path / "sicherheit"
    signaturen.mkdir()
    oeffentlich = _schluessel(tmp_path, "leitung").with_suffix(".pub").read_text(encoding="utf-8").strip()
    _schluessel(tmp_path, "fremd")
    (signaturen / "allowed_signers").write_text(f'leitung namespaces="git" {oeffentlich}\n', encoding="utf-8")
    (signaturen / "revoked_signers").write_text("", encoding="utf-8")
    return tmp_path


def _git(*argumente: str, eingabe: str | None = None) -> str:
    return subprocess.run(  # noqa: S603
        ["git", *argumente],  # noqa: S607
        input=eingabe,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout.strip()


def _ci(monkeypatch: pytest.MonkeyPatch, freigabe: ModuleType, *ergebnisse: str) -> None:
    """Antwort der GitHub-API: Läufe in zeitlicher Reihenfolge."""
    laeufe = [
        {
            "app": {"slug": "github-actions"},
            "status": "completed",
            "conclusion": ergebnis,
            "started_at": f"2027-01-0{tag}T08:00:00Z",
            "completed_at": f"2027-01-0{tag}T09:00:00Z",
            "html_url": f"https://github.com/lauf/{tag}",
        }
        for tag, ergebnis in enumerate(ergebnisse, start=7)
    ]
    echt = freigabe._aufruf

    def aufruf(*befehl: str) -> str:
        return json.dumps({"check_runs": laeufe}) if befehl[0] == "gh" else echt(*befehl)

    monkeypatch.setattr(freigabe, "_aufruf", aufruf)


def _signieren(
    repo: Path, text: str, *, schluessel: str = "leitung", commit: str = "HEAD", tag: str = "v0.16.0"
) -> None:
    _git("-c", f"user.signingkey={repo / schluessel}", "tag", "-f", "-s", tag, commit, "-F", "-", eingabe=text)


def test_erklaerung_und_signatur_passen(
    repo: Path, freigabe: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Ein Fehllauf vorher zählt nicht, der jüngste Lauf entscheidet
    _ci(monkeypatch, freigabe, "failure", "success")
    text = freigabe.erklaeren("v0.16.0", "HEAD", "seit 08.01.2027", "Leitung")
    _signieren(repo, text)

    angaben = freigabe.pruefen("v0.16.0", repo / "sicherheit")
    assert angaben["Commit"] == _git("rev-parse", "HEAD")
    assert angaben["Prüfung"] == "CI-Ergebnis bestanden am 2027-01-08 (https://github.com/lauf/8)"
    assert angaben["Produktion"] == "seit 08.01.2027"
    assert angaben["Freigegeben von"] == "Leitung, Projektleitung"
    assert freigabe.main(["pruefen", "v0.16.0", "--signaturen", str(repo / "sicherheit")]) == 0


def test_erklaert_wird_nur_ein_gepruefter_stand_dieser_version(
    repo: Path, freigabe: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    for ergebnisse in ((), ("success", "failure")):
        with monkeypatch.context() as umgebung:
            _ci(umgebung, freigabe, *ergebnisse)
            with pytest.raises(freigabe.Abgelehnt, match="CI-Ergebnis"):
                freigabe.erklaeren("v0.16.0", "HEAD", "seit gestern", "Leitung")
    _ci(monkeypatch, freigabe, "success")
    for tag, grund in (("v0.17.0", "Version 0.17.0"), ("0.16.0", "kein Release-Tag")):
        with pytest.raises(freigabe.Abgelehnt, match=grund):
            freigabe.erklaeren(tag, "HEAD", "seit gestern", "Leitung")


def test_abgelehnt_ohne_gueltige_signatur_oder_erklaerung(
    repo: Path, freigabe: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ci(monkeypatch, freigabe, "success")
    text = freigabe.erklaeren("v0.16.0", "HEAD", "seit 08.01.2027", "Leitung")

    def grund() -> str:
        with pytest.raises(freigabe.Abgelehnt) as fehler:
            freigabe.pruefen("v0.16.0", repo / "sicherheit")
        return str(fehler.value)

    _git("tag", "v0.16.0")
    assert "weder Nachricht noch Signatur" in grund()
    _git("tag", "-f", "-a", "v0.16.0", "-F", "-", eingabe=text)
    assert "verify-tag" in grund() or "signature" in grund(), "ohne Signatur"
    _signieren(repo, text, schluessel="fremd")
    grund()
    _signieren(repo, "mandari 0.16.0\n")
    assert "keine Freigabeerklärung" in grund()
    _signieren(repo, text.replace("seit 08.01.2027", ""))
    assert "Produktion" in grund()
    # Erklärung zu einem anderen Commit
    _signieren(repo, text, commit="HEAD~1")
    assert "der Tag v0.16.0 zeigt auf" in grund()

    _signieren(repo, text)
    freigabe.pruefen("v0.16.0", repo / "sicherheit")
    # Widerrufener Schlüssel
    oeffentlich = (repo / "leitung.pub").read_text(encoding="utf-8")
    (repo / "sicherheit" / "revoked_signers").write_text(oeffentlich, encoding="utf-8")
    grund()


def test_release_workflow_prueft_die_freigabe_vor_dem_bau() -> None:
    workflow: dict[Any, Any] = yaml.safe_load(
        (REPO / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    )
    schritte = workflow["jobs"]["build"]["steps"]
    pruefung = next(i for i, schritt in enumerate(schritte) if "scripts/freigabe.py pruefen" in schritt.get("run", ""))
    anmeldung = next(i for i, schritt in enumerate(schritte) if "docker/login-action" in schritt.get("uses", ""))
    assert pruefung < anmeldung
    schritt = schritte[pruefung]
    assert schritt["if"] == "github.event_name == 'release'"
    assert "${{" not in schritt["run"]
    # actions/checkout legt annotierte Tags ohne Nachricht an, deshalb holt der Schritt den Tag selbst
    assert "git fetch" in schritt["run"] and "--force" in schritt["run"]
