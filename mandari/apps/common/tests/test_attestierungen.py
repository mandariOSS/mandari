# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Attestierungen an den Release-Images (Issue #1956).

Beim Release hängt der Job „Attestierungen“ Stückliste, VEX, Build-Herkunft und Prüfergebnis signiert ans Image. Geprüft
werden das Herkunfts-Prädikat (``scripts/slsa_herkunft.py``), die Reihenfolge der Aufrufe in ``scripts/attestieren.sh``
gegen ein nachgebautes ``cosign`` und der Aufbau des Jobs in ``.github/workflows/release.yml``.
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

WURZEL = Path(__file__).resolve().parents[4]
HERKUNFT = WURZEL / "scripts" / "slsa_herkunft.py"
ATTESTIEREN = WURZEL / "scripts" / "attestieren.sh"
RELEASE_WORKFLOW = WURZEL / ".github" / "workflows" / "release.yml"

pytestmark = pytest.mark.skipif(not HERKUNFT.exists(), reason="Skripte nur im Repository, nicht im Image")

IMAGE = "ghcr.io/mandarioss/mandari@sha256:" + "a" * 64
VEX = "https://cyclonedx.org/vex"
SARIF = "https://www.schemastore.org/schemas/json/sarif-2.1.0.json"
UMGEBUNG = {
    "GITHUB_SERVER_URL": "https://github.com",
    "GITHUB_REPOSITORY": "mandariOSS/mandari",
    "GITHUB_REPOSITORY_ID": "1",
    "GITHUB_REPOSITORY_OWNER_ID": "2",
    "GITHUB_WORKFLOW_REF": "mandariOSS/mandari/.github/workflows/release.yml@refs/tags/v0.16.0",
    "GITHUB_REF": "refs/tags/v0.16.0",
    "GITHUB_SHA": "c" * 40,
    "GITHUB_EVENT_NAME": "release",
    "GITHUB_RUN_ID": "77",
    "GITHUB_RUN_ATTEMPT": "1",
    "RUNNER_ENVIRONMENT": "github-hosted",
}


def _herkunft() -> ModuleType:
    spec = importlib.util.spec_from_file_location("slsa_herkunft", HERKUNFT)
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


def _bash() -> str | None:
    if os.name == "nt":
        # Git Bash; das bash.exe aus System32 wäre WSL
        kandidat = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Git" / "usr" / "bin" / "bash.exe"
        return str(kandidat) if kandidat.exists() else None
    return shutil.which("bash")


def test_herkunft_nennt_workflow_commit_und_lauf() -> None:
    praedikat = _herkunft().praedikat(UMGEBUNG)

    definition = praedikat["buildDefinition"]
    assert definition["externalParameters"]["workflow"] == {
        "ref": "refs/tags/v0.16.0",
        "repository": "https://github.com/mandariOSS/mandari",
        "path": ".github/workflows/release.yml",
    }
    assert definition["resolvedDependencies"] == [
        {
            "uri": "git+https://github.com/mandariOSS/mandari@refs/tags/v0.16.0",
            "digest": {"gitCommit": "c" * 40},
        }
    ]
    assert praedikat["runDetails"]["builder"]["id"] == f"https://github.com/{UMGEBUNG['GITHUB_WORKFLOW_REF']}"
    assert praedikat["runDetails"]["metadata"]["invocationId"].endswith("/actions/runs/77/attempts/1")


def test_herkunft_nur_in_github_actions() -> None:
    with pytest.raises(ValueError, match="GITHUB_SHA"):
        _herkunft().praedikat({**UMGEBUNG, "GITHUB_SHA": ""})


def _attestieren(tmp_path: Path, dateien: list[str], image: str = IMAGE) -> tuple[int, list[str], str]:
    bash = _bash()
    if bash is None:
        pytest.skip("bash nicht vorhanden")
    nachweise = tmp_path / "nachweise"
    nachweise.mkdir()
    for datei in dateien:
        (nachweise / datei).write_text(json.dumps({"datei": datei}), encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    cosign = bin_dir / "cosign"
    cosign.write_bytes(b'#!/usr/bin/env bash\necho "$*" >> cosign.log\n')
    cosign.chmod(0o755)
    (tmp_path / "cosign.log").touch()
    (tmp_path / "attestieren.sh").write_bytes(ATTESTIEREN.read_bytes().replace(b"\r\n", b"\n"))
    ergebnis = subprocess.run(  # noqa: S603 — fester Aufruf im Test
        [bash, "--noprofile", "--norc", "attestieren.sh", image, "nachweise"],
        cwd=tmp_path,
        env={**os.environ, **UMGEBUNG, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    aufrufe = (tmp_path / "cosign.log").read_text(encoding="utf-8").splitlines()
    return ergebnis.returncode, aufrufe, ergebnis.stdout + ergebnis.stderr


ALLE = ["sbom-image.cdx.json", "sbom-mandari-npm.cdx.json", "vex.cdx.json", "herkunft.json", "befund.sarif"]


def test_jeder_nachweis_wird_attestiert_und_danach_geprueft(tmp_path: Path) -> None:
    rc, aufrufe, ausgabe = _attestieren(tmp_path, ALLE)

    assert rc == 0, ausgabe
    attestiert = [a for a in aufrufe if a.startswith("attest ")]
    geprueft = [a for a in aufrufe if a.startswith("verify-attestation ")]
    assert [a.split("--type ")[1].split()[0] for a in attestiert] == [
        "cyclonedx",
        "cyclonedx",
        VEX,
        "slsaprovenance1",
        SARIF,
    ]
    assert [a.split("--type ")[1].split()[0] for a in geprueft] == ["cyclonedx", VEX, "slsaprovenance1", SARIF]
    # openCode liest nur das Format „sha256-<digest>.att“
    assert all("--new-bundle-format=false" in a and a.endswith(IMAGE) for a in attestiert)
    # Ein wiederholter Lauf ersetzt; die zweite Stückliste darf die erste nicht verdrängen
    assert ["--replace=true" in a for a in attestiert] == [True, False, True, True, True]
    assert all(f"--certificate-identity https://github.com/{UMGEBUNG['GITHUB_WORKFLOW_REF']} " in a for a in geprueft)


@pytest.mark.parametrize("fehlt", ["vex.cdx.json", "herkunft.json", "befund.sarif"])
def test_fehlt_ein_nachweis_wird_nichts_signiert(tmp_path: Path, fehlt: str) -> None:
    """Ein Eintrag im Transparenzprotokoll lässt sich nicht zurücknehmen: erst alles prüfen, dann signieren."""
    rc, aufrufe, ausgabe = _attestieren(tmp_path, [d for d in ALLE if d != fehlt])

    assert rc != 0
    assert fehlt in ausgabe
    assert aufrufe == []


def test_ohne_digest_wird_nichts_signiert(tmp_path: Path) -> None:
    """Ein Tag kann wandern, attestiert wird nur ein fester Inhalt; auch ein leerer Digest fällt hier auf."""
    rc, aufrufe, _ = _attestieren(tmp_path, ALLE, image="ghcr.io/mandarioss/mandari@")

    assert rc != 0
    assert aufrufe == []


def _jobs() -> dict[str, Any]:
    daten: dict[Any, Any] = yaml.safe_load(RELEASE_WORKFLOW.read_text(encoding="utf-8"))
    jobs: dict[str, Any] = daten["jobs"]
    return jobs


def test_job_signiert_die_gebauten_images_nur_bei_releases() -> None:
    jobs = _jobs()
    job = jobs["attestierungen"]
    assert job["if"] == "github.event_name == 'release'"
    assert set(job["needs"]) == {"build", "sbom"}
    assert job["permissions"] == {"contents": "read", "packages": "write", "id-token": "write"}
    assert job["strategy"]["matrix"]["image"] == ["mandari", "ingestor"]
    for image in ("mandari", "ingestor"):
        assert f"needs.build.outputs.{image}_digest" in job["env"]["IMAGE"]
        assert jobs["build"]["outputs"][f"{image}_digest"] == f"${{{{ steps.{image}.outputs.digest }}}}"
    # Nur dieser Job darf im Namen des Repositorys signieren
    assert [name for name, j in jobs.items() if "id-token" in j.get("permissions", {})] == ["attestierungen"]


def test_images_sind_ein_einzelnes_manifest() -> None:
    """Mit der Voreinstellung von Buildx zeigte das Tag auf einen Index mit einer unsignierten Herkunft."""
    bauten = [s for s in _jobs()["build"]["steps"] if str(s.get("uses", "")).startswith("docker/build-push-action@")]
    assert [s["id"] for s in bauten] == ["mandari", "ingestor"]
    assert all(s["with"]["provenance"] is False for s in bauten)
