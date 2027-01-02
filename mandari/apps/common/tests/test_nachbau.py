# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Nachbaubare Images (Issue #2076, Grundschutz++ DEV.4.7): ``scripts/nachbau.py`` erkennt jede Abweichung zwischen zwei
Images, und Release-Workflow, Dockerfiles und Skript bauen mit denselben Angaben. Den Bau selbst prüft
``.github/workflows/nachbau.yml``.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import re
import tarfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[4]


@pytest.fixture(scope="module")
def nachbau() -> ModuleType:
    spec = importlib.util.spec_from_file_location("nachbau", REPO / "scripts" / "nachbau.py")
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


def _tar(dateien: dict[str, bytes], *, zeit: int = 1000, rechte: int = 0o644) -> bytes:
    puffer = io.BytesIO()
    with tarfile.open(fileobj=puffer, mode="w") as archiv:
        for name, inhalt in dateien.items():
            eintrag = tarfile.TarInfo(name)
            eintrag.size, eintrag.mtime, eintrag.mode = len(inhalt), zeit, rechte
            archiv.addfile(eintrag, io.BytesIO(inhalt))
    return puffer.getvalue()


def _image(pfad: Path, *schichten: bytes, **config: Any) -> Path:
    """OCI-Archiv wie von ``docker buildx build --output type=oci``."""
    blobs: dict[str, bytes] = {}

    def ablegen(inhalt: bytes) -> str:
        summe = hashlib.sha256(inhalt).hexdigest()
        blobs[f"blobs/sha256/{summe}"] = inhalt
        return f"sha256:{summe}"

    summen = [ablegen(schicht) for schicht in schichten]
    angaben = {
        "created": "2027-01-12T09:00:00Z",
        "config": {"Labels": {"a": "b"}},
        "rootfs": {"type": "layers", "diff_ids": summen},
        "history": [{"created_by": f"RUN Schritt {i}"} for i in range(1, len(summen) + 1)],
        **config,
    }
    manifest = {
        "config": {"digest": ablegen(json.dumps(angaben).encode())},
        "layers": [{"digest": summe} for summe in summen],
    }
    index = {"manifests": [{"digest": ablegen(json.dumps(manifest).encode())}]}
    pfad.write_bytes(_tar({**blobs, "index.json": json.dumps(index).encode()}))
    return pfad


def _vergleichen(nachbau: ModuleType, eins: Path, zwei: Path) -> list[str]:
    # Der Umweg über JSON wie in der CI
    links, rechts = (json.loads(json.dumps(nachbau.aus_datei(pfad))) for pfad in (eins, zwei))
    zeilen: list[str] = nachbau.unterschiede(links, rechts)
    return zeilen


def test_gleiche_images_sind_bitgleich(tmp_path: Path, nachbau: ModuleType) -> None:
    schichten = _tar({"etc/a": b"1"}), _tar({"app/b": b"2"})
    eins, zwei = _image(tmp_path / "1.tar", *schichten), _image(tmp_path / "2.tar", *schichten)
    assert _vergleichen(nachbau, eins, zwei) == []


@pytest.mark.parametrize(
    ("abweichung", "erwartet"),
    [
        ({"dateien": {"app/b": b"3"}}, ["Schicht 2 (RUN Schritt 2): 1 Dateien verschieden", "app/b", "Inhalt"]),
        ({"dateien": {"app/b": b"2", "app/neu": b""}}, ["app/neu", "fehlt"]),
        ({"dateien": {"app/b": b"2"}, "zeit": 1001}, ["app/b", "Zeit 1001"]),
        ({"dateien": {"app/b": b"2"}, "rechte": 0o755}, ["app/b", "Rechte 755"]),
    ],
)
def test_jede_abweichung_nennt_die_datei(
    tmp_path: Path, nachbau: ModuleType, abweichung: dict[str, Any], erwartet: list[str]
) -> None:
    basis = _tar({"etc/a": b"1"})
    eins = _image(tmp_path / "1.tar", basis, _tar({"app/b": b"2"}))
    zwei = _image(tmp_path / "2.tar", basis, _tar(abweichung.pop("dateien"), **abweichung))
    bericht = "\n".join(_vergleichen(nachbau, eins, zwei))
    for teil in erwartet:
        assert teil in bericht
    assert "etc/a" not in bericht and "Schicht 1" not in bericht


def test_abweichende_konfiguration_faellt_auf(tmp_path: Path, nachbau: ModuleType) -> None:
    schicht = _tar({"etc/a": b"1"})
    eins = _image(tmp_path / "1.tar", schicht)
    zwei = _image(tmp_path / "2.tar", schicht, config={"Labels": {"a": "c"}})
    assert _vergleichen(nachbau, eins, zwei)[1:] == ["Konfiguration config.Labels.a: 'b' / 'c'"]
    drei = _image(tmp_path / "3.tar", schicht, schicht)
    assert "1 / 2 Schichten" in _vergleichen(nachbau, eins, drei)


def test_release_und_nachbau_benutzen_dieselben_angaben(nachbau: ModuleType) -> None:
    jobs = yaml.safe_load((REPO / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8"))["jobs"]
    schritte = jobs["build"]["steps"]
    angaben = next(schritt for schritt in schritte if schritt.get("id") == "nachbau")["run"]
    release, sonst = angaben.split("else")
    assert "rewrite-timestamp=true" in release and "rewrite-timestamp" not in sonst
    assert f"label={nachbau.STAND}=$stand" in release
    assert {"SOURCE_DATE_EPOCH", "DEBIAN_STAND"} == set(re.findall(r'echo "([A-Z_]+)=', angaben))
    for image in nachbau.IMAGES:
        bau = next(s["with"] for s in schritte if s.get("with", {}).get("file") == f"./{image}/Dockerfile")
        assert bau["outputs"] == "${{ steps.nachbau.outputs.ausgabe }}"
        assert bau["build-args"] == "${{ steps.nachbau.outputs.build_args }}"
        assert "${{ steps.nachbau.outputs.label }}" in bau["labels"]
        assert f"{nachbau.COMMIT}=${{{{ github.sha }}}}" in bau["labels"]
    assert jobs["nachbau"]["needs"] == "build"
    assert jobs["nachbau"]["strategy"]["matrix"]["image"] == list(nachbau.IMAGES)


@pytest.mark.parametrize("image", ["mandari", "ingestor"])
def test_dockerfile_haelt_nichts_vom_zeitpunkt_des_baus_fest(image: str) -> None:
    text = (REPO / image / "Dockerfile").read_text(encoding="utf-8")
    fertig = text[text.rindex("\nFROM ") :]
    paketschritt = fertig.index("sh /run/debian-pakete.sh")
    for angabe in ("ARG SOURCE_DATE_EPOCH", "ARG DEBIAN_STAND"):
        assert 0 < fertig.index(angabe) < paketschritt, "sonst wirkt die Angabe im Paketschritt nicht"
    assert "apt-get" not in fertig, "Debian-Pakete nur über deploy/images/debian-pakete.sh"
    assert "npm install" not in text, "nur npm ci hält sich an die Lockfile"
    # Bytecode mit Zeitstempel passt nach dem Angleichen nicht mehr zur Quelldatei
    installationen = [
        z for z in text.splitlines() if re.search(r"\bpip install\b", z) and not z.lstrip().startswith("#")
    ]
    for zeile in installationen:
        ins_image = "/tmp/build-backend.lock" not in zeile and "/opt/build-backend/bin/pip" not in zeile
        assert not ins_image or "--no-compile" in zeile or "uv pip" in zeile, zeile


def test_protokolle_der_paketinstallation_bleiben_nicht_im_image() -> None:
    """``fontconfig.log`` unterschied sich zwischen zwei Bauten desselben Stands und machte die Images ungleich."""
    skript = (REPO / "deploy" / "images" / "debian-pakete.sh").read_text(encoding="utf-8")
    aufraeumen = skript.split("unset APT_CONFIG", 1)[1]
    assert "/var/log/*.log" in aufraeumen and "/var/log/apt/*" in aufraeumen
