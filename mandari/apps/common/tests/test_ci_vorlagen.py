# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vorrat an fertig migrierten Datenbankvorlagen für die CI (Issue #1315): ``.github/workflows/testvorlage.yml`` legt
sie ab, die Jobs "Test", "Migrationstests" und "Smoke-Tests" holen sie mit ``scripts/ci_vorlage_holen.py``. Fehlt die
exakt passende Vorlage, nehmen "Test" und "Migrationstests" eine ältere als Basis und ziehen nur die neuen Migrationen
nach (Issue #1113).
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import re
import subprocess
import urllib.request
import zipfile
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import yaml

WURZEL = Path(__file__).resolve().parents[4]
CI = WURZEL / ".github" / "workflows" / "pr-check.yml"
VORRAT = WURZEL / ".github" / "workflows" / "testvorlage.yml"
SKRIPT = WURZEL / "scripts" / "ci_vorlage_holen.py"

pytestmark = pytest.mark.skipif(not VORRAT.exists(), reason="Workflows nur im Repository, nicht im Image")


def _modul() -> Any:
    spec = importlib.util.spec_from_file_location("ci_vorlage_holen", SKRIPT)
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


def _artefakt(**lauf: Any) -> dict[str, Any]:
    werte = {"head_branch": "dev", "repository_id": 7, "head_repository_id": 7, **lauf}
    return {"id": 1, "expired": False, "created_at": "2026-11-10T10:00:00Z", "workflow_run": werte}


def _archiv(dateien: dict[str, bytes]) -> bytes:
    puffer = io.BytesIO()
    with zipfile.ZipFile(puffer, "w") as zip_datei:
        for name, inhalt in dateien.items():
            zip_datei.writestr(name, inhalt)
    return puffer.getvalue()


def _namen(text: str) -> set[str]:
    """Die Dateimuster aller hashFiles-Aufrufe für den Namen des Artefakts."""
    aufrufe = re.findall(r"testvorlage-\$\{\{ hashFiles\(([^)]*)\) \}\}", text)
    assert aufrufe, "Kein Artefaktname mit hashFiles gefunden"
    return set(aufrufe)


def test_alle_stellen_bilden_den_namen_aus_denselben_dateien() -> None:
    """Weicht eine Liste ab, findet die CI das Artefakt nie und migriert still weiter selbst."""
    ablegen = _namen(VORRAT.read_text(encoding="utf-8"))
    holen = _namen(CI.read_text(encoding="utf-8"))
    assert len(ablegen) == 1 and holen == ablegen


def test_vorrat_erneuert_sich_bei_jeder_datei_im_namen() -> None:
    """Jedes Muster aus dem Namen löst den Workflow auf dev aus; sonst gäbe es zum neuen Stand kein Artefakt."""
    workflow = yaml.safe_load(VORRAT.read_text(encoding="utf-8"))
    push = (workflow.get("on") or workflow[True])["push"]
    assert push["branches"] == ["dev"]
    muster = re.findall(r"'([^']+)'", next(iter(_namen(VORRAT.read_text(encoding="utf-8")))))
    for einzeln in muster:
        erwartet = einzeln.replace("migrations/*.py", "migrations/**")
        assert erwartet in push["paths"], f"{einzeln} fehlt unter on.push.paths"
    for einzeln in muster:
        if "*" not in einzeln:
            assert (WURZEL / einzeln).is_file(), f"{einzeln} gibt es nicht"


def test_test_und_vorrat_nutzen_denselben_testschluessel() -> None:
    """Migrationen verschlüsseln Werte; die Tests lesen sie aus der eingespielten Vorlage."""
    vorrat = yaml.safe_load(VORRAT.read_text(encoding="utf-8"))["jobs"]["vorlagen"]
    jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
    schluessel = vorrat["env"]["ENCRYPTION_MASTER_KEY"]
    assert schluessel
    for name in ("test", "migrationstests"):
        assert jobs[name]["env"]["ENCRYPTION_MASTER_KEY"] == schluessel, name
        assert jobs[name]["permissions"] == {"contents": "read", "actions": "read"}, name
        # Kein Schritt setzt einen anderen Schlüssel (früher ein zufälliger je Job in den Migrationstests)
        assert all("ENCRYPTION_MASTER_KEY" not in s.get("run", "") for s in jobs[name]["steps"]), name


def test_nur_artefakte_aus_dem_eigenen_repository_auf_dev_oder_main() -> None:
    modul = _modul()
    assert modul.vertrauenswuerdig(_artefakt())
    assert modul.vertrauenswuerdig(_artefakt(head_branch="main"))
    # Pull Request aus einem Fork, dessen Zweig auch "dev" heißt
    assert not modul.vertrauenswuerdig(_artefakt(head_repository_id=99))
    assert not modul.vertrauenswuerdig(_artefakt(head_branch="feat/irgendwas"))
    assert not modul.vertrauenswuerdig({**_artefakt(), "expired": True})
    assert not modul.vertrauenswuerdig({"id": 2, "expired": False})


def test_das_juengste_passende_artefakt_gewinnt() -> None:
    modul = _modul()
    alt = {**_artefakt(), "id": 1, "created_at": "2026-11-01T00:00:00Z"}
    neu = {**_artefakt(), "id": 2, "created_at": "2026-11-09T00:00:00Z"}
    fremd = {**_artefakt(head_repository_id=99), "id": 3, "created_at": "2026-11-10T00:00:00Z"}
    assert modul.auswaehlen([alt, fremd, neu])["id"] == 2
    assert modul.auswaehlen([fremd]) is None


def test_entpacken_schreibt_nur_einfache_dateinamen(tmp_path: Path) -> None:
    modul = _modul()
    archiv = _archiv({"testvorlage.dump": b"abbild", "../ausbruch.txt": b"x", "ordner/datei.txt": b"y"})
    assert modul.entpacken(archiv, tmp_path / "ziel") == ["testvorlage.dump"]
    assert (tmp_path / "ziel" / "testvorlage.dump").read_bytes() == b"abbild"
    assert not (tmp_path / "ausbruch.txt").exists()


def test_ohne_artefakt_oder_bei_netzfehler_endet_das_skript_mit_null(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    modul = _modul()
    monkeypatch.setenv("GITHUB_REPOSITORY", "beispiel/projekt")
    monkeypatch.setenv("GH_TOKEN", "t")

    with mock.patch.object(modul, "_abruf", return_value=b'{"artifacts": []}'):
        assert modul.main(["testvorlage-abc", str(tmp_path)]) == 0
    assert "Kein Artefakt" in capsys.readouterr().out

    with mock.patch.object(modul, "_abruf", side_effect=OSError("weg")):
        assert modul.main(["testvorlage-abc", str(tmp_path)]) == 0
    assert "migriert selbst" in capsys.readouterr().out

    monkeypatch.delenv("GH_TOKEN")
    with mock.patch.object(modul, "_abruf") as abruf:
        assert modul.main(["testvorlage-abc", str(tmp_path)]) == 0
    abruf.assert_not_called()


def test_holen_laedt_und_entpackt_das_artefakt(tmp_path: Path) -> None:
    modul = _modul()
    liste = b'{"artifacts": [{"id": 5, "expired": false, "created_at": "2026-11-10T10:00:00Z", "workflow_run": {"head_branch": "dev", "repository_id": 7, "head_repository_id": 7}}]}'
    archiv = _archiv({"testvorlage.dump": b"abbild", "testvorlage.dump.migrations": b"fingerabdruck"})
    with mock.patch.object(modul, "_abruf", side_effect=[liste, archiv]) as abruf:
        meldung = modul.holen("testvorlage-abc", tmp_path, "beispiel/projekt", "t")
    assert abruf.call_args_list[1].args[0].endswith("/actions/artifacts/5/zip")
    assert "testvorlage.dump" in meldung and (tmp_path / "testvorlage.dump.migrations").read_bytes() == b"fingerabdruck"


# --- Ein Artefakt für alle Jobs eines Laufs (Laufzeiten der Aufteilung, Issue #1113) -----------------------


def test_kennung_nennt_das_juengste_passende_artefakt(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    modul = _modul()
    monkeypatch.setenv("GITHUB_REPOSITORY", "beispiel/projekt")
    monkeypatch.setenv("GH_TOKEN", "t")
    alt = {**_artefakt(), "id": 11, "created_at": "2026-12-01T00:00:00Z"}
    neu = {**_artefakt(), "id": 12, "created_at": "2026-12-02T00:00:00Z"}
    fremd = {**_artefakt(head_branch="feat/x"), "id": 13, "created_at": "2026-12-03T00:00:00Z"}
    antwort = json.dumps({"artifacts": [alt, fremd, neu]}).encode()
    with mock.patch.object(modul, "_abruf", return_value=antwort):
        assert modul.main(["--kennung", "testdauern"]) == 0
    # Die Zeile geht unverändert nach $GITHUB_OUTPUT
    assert capsys.readouterr().out == "kennung=12\n"


@pytest.mark.parametrize("antwort", [b'{"artifacts": []}', OSError("weg")])
def test_kennung_bleibt_ohne_artefakt_oder_api_leer(
    antwort: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    modul = _modul()
    monkeypatch.setenv("GITHUB_REPOSITORY", "beispiel/projekt")
    monkeypatch.setenv("GH_TOKEN", "t")
    with mock.patch.object(modul, "_abruf", side_effect=[antwort]):
        assert modul.main(["--kennung", "testdauern"]) == 0
    assert capsys.readouterr().out == "kennung=\n"


def test_nach_kennung_holt_genau_dieses_artefakt(tmp_path: Path) -> None:
    modul = _modul()
    artefakt = json.dumps({**_artefakt(), "id": 12, "name": "testdauern"}).encode()
    archiv = _archiv({"testdauern.json": b"{}"})
    with mock.patch.object(modul, "_abruf", side_effect=[artefakt, archiv]) as abruf:
        meldung = modul.nach_kennung("12", tmp_path, "beispiel/projekt", "t")
    assert [aufruf.args[0].rsplit("/actions/", 1)[1] for aufruf in abruf.call_args_list] == [
        "artifacts/12",
        "artifacts/12/zip",
    ]
    assert "testdauern.json" in meldung and (tmp_path / "testdauern.json").read_bytes() == b"{}"


def test_nach_kennung_scheitert_laut(tmp_path: Path) -> None:
    """Fiele ein Teil still auf die eingecheckte Datei zurück, rechnete er eine andere Aufteilung als die übrigen."""
    modul = _modul()
    with (
        mock.patch.object(modul, "_abruf", side_effect=OSError("weg")) as abruf,
        mock.patch.object(modul.time, "sleep") as pause,
        pytest.raises(OSError),
    ):
        modul.nach_kennung("12", tmp_path, "beispiel/projekt", "t")
    # Drei Versuche mit wachsender Pause dazwischen
    assert abruf.call_count == 3
    assert [aufruf.args[0] for aufruf in pause.call_args_list] == list(modul.PAUSEN)
    fremd = json.dumps({**_artefakt(head_repository_id=99), "id": 12}).encode()
    with mock.patch.object(modul, "_abruf", return_value=fremd), pytest.raises(ValueError, match="dev oder main"):
        modul.nach_kennung("12", tmp_path, "beispiel/projekt", "t")
    with pytest.raises(ValueError, match="Kennung"):
        modul.nach_kennung("../12", tmp_path, "beispiel/projekt", "t")


def test_alle_teile_von_test_nutzen_die_einmal_gewaehlten_laufzeiten() -> None:
    """Der Job changes wählt das Artefakt, jeder Teil holt genau dieses und übergibt es an --testdauern."""
    jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
    changes = jobs["changes"]
    assert changes["outputs"]["testdauern"] == "${{ steps.testdauern.outputs.kennung }}"
    assert changes["permissions"]["actions"] == "read"
    waehlen = next(s for s in changes["steps"] if s.get("id") == "testdauern")
    assert "--kennung testdauern" in waehlen["run"] and '>> "$GITHUB_OUTPUT"' in waehlen["run"]
    # Ohne Bedingung: Das Skript braucht den Checkout auch im nächtlichen Volllauf
    assert all("if" not in s for s in changes["steps"] if s.get("name") == "Checkout")

    holen = [s for s in jobs["test"]["steps"] if "--nach-kennung" in s.get("run", "")]
    assert len(holen) == 1 and holen[0]["env"]["KENNUNG"] == "${{ needs.changes.outputs.testdauern }}"
    aufruf = next(s["run"] for s in jobs["test"]["steps"] if re.search(r"^\s*pytest ", s.get("run", ""), re.M))
    assert '--testdauern="$TESTDAUERN"' in aufruf and "--no-loadscope-reorder" in aufruf

    ablegen = [s for s in jobs["test-ergebnis"]["steps"] if s.get("with", {}).get("name") == "testdauern"]
    assert len(ablegen) == 1 and ablegen[0]["with"]["path"].endswith("/testdauern.json")
    # Nur in Läufen auf dev oder main, deren Artefakte die Auswahl annimmt; Artefakte aus Pull Requests und der Queue
    # schöben das passende aus der ersten Seite der API. Ohne always()/!cancelled() gilt weiter success(): Unvollständige
    # Laufzeiten werden nie abgelegt.
    assert ablegen[0]["if"] == "github.ref == 'refs/heads/dev' || github.ref == 'refs/heads/main'"


# --- Abbild der PostgreSQL-Vorlage (scripts/testdb_vorlage.py) ----------------------------------------------


def _vorlage_modul() -> Any:
    spec = importlib.util.spec_from_file_location("testdb_vorlage", WURZEL / "scripts" / "testdb_vorlage.py")
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


def test_abbild_passt_nur_mit_dem_fingerabdruck_des_arbeitsstands(tmp_path: Path) -> None:
    modul = _vorlage_modul()
    abbild = tmp_path / "testvorlage.dump"
    assert not modul._abbild_passt(abbild), "ohne Datei"
    abbild.write_bytes(b"abbild")
    assert not modul._abbild_passt(abbild), "ohne Fingerabdruck"
    fingerabdruck = tmp_path / "testvorlage.dump.migrations"
    fingerabdruck.write_text("veraltet", encoding="utf-8")
    assert not modul._abbild_passt(abbild), "anderer Stand der Migrationen"
    fingerabdruck.write_text(modul.migration_fingerprint(modul.PROJEKT) + "\n", encoding="utf-8")
    assert modul._abbild_passt(abbild)


def test_abbild_schreiben_und_einspielen(tmp_path: Path) -> None:
    """Rundlauf mit pg_dump und pg_restore gegen den Server der CI: Tabelle, Daten und Erweiterung kommen an."""
    import os
    import shutil
    import uuid

    url = os.environ.get("DATABASE_URL", "")
    im_container = bool(os.environ.get("MANDARI_PG_CONTAINER", "").strip())
    if not url.startswith(("postgres://", "postgresql://")) or not (im_container or shutil.which("pg_dump")):
        pytest.skip("braucht PostgreSQL und pg_dump (in der CI beides da)")
    import psycopg
    from psycopg import sql

    modul = _vorlage_modul()
    wartung = modul._mit_datenbank(url, "postgres")
    quelle, ziel = (f"abbildtest_{uuid.uuid4().hex[:12]}_{art}" for art in ("quelle", "ziel"))
    abbild = tmp_path / "abbild.dump"
    try:
        modul._neu_anlegen(wartung, sql.Identifier(quelle), quelle)
        with psycopg.connect(modul._mit_datenbank(url, quelle), autocommit=True) as verbindung:
            verbindung.execute("CREATE TABLE probe (id integer PRIMARY KEY, wert text NOT NULL)")
            verbindung.execute("INSERT INTO probe VALUES (1, 'Köln'), (2, 'Münster')")
        modul._abbild_schreiben(abbild, modul._mit_datenbank(url, quelle))
        assert modul._abbild_passt(abbild)

        modul._neu_anlegen(wartung, sql.Identifier(ziel), ziel)
        assert modul._einspielen(abbild, modul._mit_datenbank(url, ziel)) is True
        with psycopg.connect(modul._mit_datenbank(url, ziel), autocommit=True) as verbindung:
            assert verbindung.execute("SELECT wert FROM probe ORDER BY id").fetchall() == [("Köln",), ("Münster",)]

        # Kaputtes Abbild: kein Abbruch, der Aufrufer migriert dann selbst
        abbild.write_bytes(b"kein Abbild")
        assert modul._einspielen(abbild, modul._mit_datenbank(url, ziel)) is False
    finally:
        with psycopg.connect(wartung, autocommit=True) as verbindung:
            for name in (quelle, ziel):
                verbindung.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def test_token_geht_bei_weiterleitung_nicht_an_einen_anderen_host() -> None:
    """Der Abruf eines Artefakts leitet auf den Dateispeicher weiter; dorthin gehört das Token nicht."""
    import http.server
    import threading

    gesehen: dict[str, list[str | None]] = {"ziel": [], "selber_host": []}

    class Ziel(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            gesehen["ziel" if self.path == "/datei" else "selber_host"].append(self.headers.get("Authorization"))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"inhalt")

        def log_message(self, *args: Any) -> None:
            pass

    ziel = http.server.HTTPServer(("127.0.0.1", 0), Ziel)

    class Quelle(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(302)
            # /fremd: anderer Host (anderer Port), /gleich: derselbe Host
            ort = f"http://127.0.0.1:{ziel.server_port}/datei" if self.path == "/fremd" else "/hier"
            self.send_header("Location", ort)
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            pass

    class QuelleMitZiel(Quelle):
        def do_GET(self) -> None:
            if self.path == "/hier":
                Ziel.do_GET(self)  # type: ignore[arg-type]
            else:
                super().do_GET()

    quelle = http.server.HTTPServer(("127.0.0.1", 0), QuelleMitZiel)
    for server in (ziel, quelle):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        modul = _modul()
        oeffner = urllib.request.build_opener(modul._OhneTokenWeiter)
        for pfad in ("/fremd", "/gleich"):
            anfrage = urllib.request.Request(  # noqa: S310 - lokaler Testserver
                f"http://127.0.0.1:{quelle.server_port}{pfad}", headers={"Authorization": "Bearer geheim"}
            )
            assert oeffner.open(anfrage, timeout=10).read() == b"inhalt"
    finally:
        for server in (ziel, quelle):
            server.shutdown()
            server.server_close()

    assert gesehen["ziel"] == [None], "Das Token ging an den anderen Host"
    assert gesehen["selber_host"] == ["Bearer geheim"], "Auf demselben Host bleibt die Anmeldung"

    with pytest.raises(ValueError, match="https"):
        modul._abruf("http://example.invalid/", "t")


# --- Vorlage als Basis: nur neue Migrationen nachziehen (Issue #1113) ------------------------------------------


def _smoke_db_modul() -> Any:
    spec = importlib.util.spec_from_file_location("_smoke_db", WURZEL / "scripts" / "_smoke_db.py")
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


def _manifest(migrationen: dict[str, str], eingaben: dict[str, str] | None = None) -> dict[str, dict[str, str]]:
    return {"migrationen": migrationen, "eingaben": eingaben or {"mandari/uv.lock": "lock"}}


def test_basis_taugt_nur_wenn_bloss_migrationen_hinzukamen() -> None:
    modul = _smoke_db_modul()
    basis = {"apps/a/migrations/0001_a.py": "h1", "apps/a/migrations/0002_b.py": "h2"}
    jetzt = _manifest({**basis, "apps/a/migrations/0003_c.py": "h3"})
    assert modul.usable_as_base(_manifest(basis), jetzt)
    assert modul.usable_as_base(_manifest(basis), _manifest(dict(basis)))
    # Geändert, umbenannt oder entfernt: frisch migriert entstünde ein anderes Schema
    assert not modul.usable_as_base(_manifest(basis), _manifest({**basis, "apps/a/migrations/0002_b.py": "anders"}))
    assert not modul.usable_as_base(
        _manifest(basis), _manifest({"apps/a/migrations/0001_a.py": "h1", "apps/a/migrations/0002_c.py": "h2"})
    )
    # Jede andere Eingabe geändert (Abhängigkeiten, Einstellungen, Werkzeuge der Vorlage): ganz migrieren
    assert not modul.usable_as_base(_manifest(basis), _manifest(basis, {"mandari/uv.lock": "neu"}))
    assert not modul.usable_as_base(
        _manifest(basis), _manifest(basis, {"mandari/uv.lock": "lock", "scripts/_smoke_db.py": "neu"})
    )
    # Ohne Manifest oder unvollständig nie (Artefakte von vor Issue #1113, kaputte Dateien)
    for kaputt in ({}, [1, 2], "x", {"migrationen": basis}, {"migrationen": {}, "eingaben": {"a": "b"}}):
        assert not modul.usable_as_base(kaputt, jetzt), kaputt


def test_manifest_wie_fingerabdruck_und_name_des_vorrats(tmp_path: Path) -> None:
    """Dieselben Migrationsdateien wie der Fingerabdruck, dieselben übrigen Eingaben wie hashFiles im Namen."""
    modul = _smoke_db_modul()
    dateien = {
        "mandari/apps/a/migrations/0001_a.py": b"eins",
        "mandari/apps/a/models.py": b"kein Teil",
        "mandari/uv.lock": b"lock",
        "mandari/mandari/settings_test.py": b"einstellungen",
        "scripts/_smoke_db.py": b"werkzeug",
        "scripts/anderes.py": b"kein Teil",
    }
    for name, inhalt in dateien.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(inhalt)
    manifest = modul.template_manifest(tmp_path)
    assert manifest["migrationen"] == {"apps/a/migrations/0001_a.py": hashlib.sha256(b"eins").hexdigest()}
    assert set(manifest["eingaben"]) == {"mandari/uv.lock", "mandari/mandari/settings_test.py", "scripts/_smoke_db.py"}
    assert manifest["eingaben"]["mandari/uv.lock"] == hashlib.sha256(b"lock").hexdigest()

    # Die Muster außer den Migrationen sind genau die übrigen Muster im Namen des Vorrats
    muster = re.findall(r"'([^']+)'", next(iter(_namen(VORRAT.read_text(encoding="utf-8")))))
    assert set(modul.TEMPLATE_INPUTS) == {m for m in muster if "/migrations/" not in m}
    assert set(modul.template_manifest(WURZEL)["eingaben"]) >= {"mandari/uv.lock", "scripts/testdb_vorlage.py"}


def test_abbild_als_basis_braucht_das_manifest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    modul = _vorlage_modul()
    jetzt = _manifest({"apps/a/migrations/0001_a.py": "h1", "apps/a/migrations/0002_b.py": "h2"})
    monkeypatch.setattr(modul, "template_manifest", lambda wurzel: jetzt)
    abbild = tmp_path / "testvorlage.dump"
    manifest = tmp_path / "testvorlage.dump.eingaben"
    assert not modul._abbild_als_basis(abbild), "ohne Abbild"
    abbild.write_bytes(b"abbild")
    assert not modul._abbild_als_basis(abbild), "ohne Manifest"
    manifest.write_text(json.dumps(_manifest({"apps/a/migrations/0001_a.py": "h1"})), encoding="utf-8")
    assert modul._abbild_als_basis(abbild)
    manifest.write_text(json.dumps(_manifest({"apps/a/migrations/0001_a.py": "alt"})), encoding="utf-8")
    assert not modul._abbild_als_basis(abbild), "Migration seither geändert"
    manifest.write_text(
        json.dumps(_manifest({"apps/a/migrations/0001_a.py": "h1"}, {"mandari/uv.lock": "alt"})), encoding="utf-8"
    )
    assert not modul._abbild_als_basis(abbild), "Abhängigkeiten seither geändert"
    for kaputt in ("kein JSON", "[1, 2]", '{"apps/a/migrations/0001_a.py": "h1"}'):
        manifest.write_text(kaputt, encoding="utf-8")
        assert not modul._abbild_als_basis(abbild), kaputt


def test_abbild_schreiben_legt_das_manifest_ab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    modul = _vorlage_modul()
    jetzt = _manifest({"apps/a/migrations/0001_a.py": "h1"})
    monkeypatch.setattr(modul, "template_manifest", lambda wurzel: jetzt)
    monkeypatch.setattr(modul, "migration_fingerprint", lambda projekt: "fingerabdruck")
    monkeypatch.setattr(modul.subprocess, "run", mock.MagicMock())
    abbild = tmp_path / "testvorlage.dump"
    modul._abbild_schreiben(abbild, "postgresql://t:t@localhost:5432/vorlage")
    assert json.loads((tmp_path / "testvorlage.dump.eingaben").read_text(encoding="utf-8")) == jetzt
    assert (tmp_path / "testvorlage.dump.migrations").read_text(encoding="utf-8") == "fingerabdruck"


def test_basis_einspielen_und_neue_migrationen_nachziehen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    modul = _vorlage_modul()
    monkeypatch.setenv("DATABASE_URL", "postgresql://t:t@localhost:5432/test")
    schritte: list[str] = []
    monkeypatch.setattr(modul, "psycopg", mock.MagicMock())
    monkeypatch.setattr(modul, "_neu_anlegen", lambda *args: schritte.append("anlegen"))

    def einspielen(abbild: object, ziel: object) -> bool:
        schritte.append("einspielen")
        return True

    monkeypatch.setattr(modul, "_einspielen", einspielen)
    monkeypatch.setattr(modul, "_abbild_passt", lambda abbild: False)
    monkeypatch.setattr(modul, "_abbild_als_basis", lambda abbild: True)
    fehler: list[Exception | None] = []

    def migrieren(coverage: str | None, ziel: str) -> None:
        schritte.append("migrieren")
        if fehler and (naechster := fehler.pop(0)) is not None:
            raise naechster

    monkeypatch.setattr(modul, "_migrieren", migrieren)
    abbild = str(tmp_path / "testvorlage.dump")

    assert modul.main(["--aus-abbild", abbild]) == 0
    assert schritte == ["anlegen", "einspielen", "migrieren"]
    assert "neue Migrationen nachgezogen" in capsys.readouterr().out

    # Scheitert das Nachziehen, migriert der Schritt in einer neuen, leeren Vorlage ganz
    schritte.clear()
    fehler[:] = [subprocess.CalledProcessError(1, "migrate"), None]
    assert modul.main(["--aus-abbild", abbild]) == 0
    assert schritte == ["anlegen", "einspielen", "migrieren", "anlegen", "migrieren"]
    assert "Vorlage mandari_testvorlage migriert" in capsys.readouterr().out

    # Die Probe des Vorrats (--abbild-pflicht) verlangt das exakte Abbild, eine Basis zählt dort nicht
    schritte.clear()
    assert modul.main(["--aus-abbild", abbild, "--abbild-pflicht"]) == 1
    assert schritte == ["anlegen"]


def _archiv_mit_manifest(abbild: bytes, manifest: dict[str, dict[str, str]]) -> bytes:
    return _archiv({"testvorlage.dump": abbild, "testvorlage.dump.eingaben": json.dumps(manifest).encode()})


def test_vorlage_waehlen_nimmt_die_juengste_taugliche_basis(tmp_path: Path) -> None:
    """Issue #1113: einmal je Lauf im Job changes; jüngste Läufe zuerst, nie ein fremdes Artefakt."""
    modul = _modul()
    wurzel = tmp_path / "repo"
    (wurzel / "mandari" / "apps" / "a" / "migrations").mkdir(parents=True)
    (wurzel / "mandari" / "apps" / "a" / "migrations" / "0001_a.py").write_bytes(b"eins")
    (wurzel / "mandari" / "apps" / "a" / "migrations" / "0002_b.py").write_bytes(b"zwei")
    (wurzel / "mandari" / "uv.lock").write_bytes(b"lock")
    jetzt = modul.template_manifest(wurzel)
    ohne_0002 = {
        "migrationen": {"apps/a/migrations/0001_a.py": jetzt["migrationen"]["apps/a/migrations/0001_a.py"]},
        "eingaben": jetzt["eingaben"],
    }

    def artefakt(kennung: int, **lauf: Any) -> dict[str, Any]:
        return {**_artefakt(**lauf), "id": kennung, "name": f"testvorlage-{kennung}"}

    laeufe = [
        {"id": 3, "created_at": "2026-12-06T08:00:00Z"},
        {"id": 2, "created_at": "2026-12-06T09:00:00Z"},
        {"id": 1, "created_at": "2026-12-06T10:00:00Z"},
    ]
    antworten: dict[str, Any] = {
        "/actions/artifacts?name=testvorlage-neu&per_page=100": b'{"artifacts": []}',
        "/actions/workflows/testvorlage.yml/runs?branch=dev&status=success&per_page=3": json.dumps(
            {"workflow_runs": laeufe}
        ).encode(),
        # Jüngster Lauf: seither wurde 0002 geändert; dazu ein fremdes und ein anders benanntes Artefakt
        "/actions/runs/1/artifacts": json.dumps(
            {
                "artifacts": [
                    artefakt(11),
                    artefakt(12, head_repository_id=99),
                    {**artefakt(13), "name": "testdauern"},
                ]
            }
        ).encode(),
        "/actions/runs/2/artifacts": json.dumps({"artifacts": [artefakt(21)]}).encode(),
        "/actions/runs/3/artifacts": json.dumps({"artifacts": [artefakt(31)]}).encode(),
        "/actions/artifacts/11/zip": _archiv_mit_manifest(
            b"neuer", {**jetzt, "migrationen": {**jetzt["migrationen"], "apps/a/migrations/0002_b.py": "alt"}}
        ),
        # Mittlerer Lauf: Laden scheitert, der Kandidat wird übersprungen
        "/actions/artifacts/21/zip": OSError("abgebrochen"),
        # Ältester Lauf: auf seinem Stand fehlt nur 0002
        "/actions/artifacts/31/zip": _archiv_mit_manifest(b"basis", ohne_0002),
    }

    def abruf(adresse: str, token: str) -> bytes:
        antwort = antworten[adresse.split("/repos/beispiel/projekt", 1)[1]]
        if isinstance(antwort, Exception):
            raise antwort
        assert isinstance(antwort, bytes)
        return antwort

    with mock.patch.object(modul, "_abruf", side_effect=abruf) as abrufe:
        kennung, meldung = modul.vorlage_waehlen("testvorlage-neu", "beispiel/projekt", "t", wurzel)
    assert kennung == "31" and "Basis testvorlage-31" in meldung
    geladen = [a.args[0] for a in abrufe.call_args_list if a.args[0].endswith("/zip")]
    assert [a.rsplit("/", 2)[1] for a in geladen] == ["11", "21", "31"], "jüngste zuerst, nie das fremde Artefakt"

    # Eine andere Eingabe seither geändert: keine Basis, die Teile migrieren ganz
    (wurzel / "mandari" / "uv.lock").write_bytes(b"neues lock")
    with mock.patch.object(modul, "_abruf", side_effect=abruf):
        assert modul.vorlage_waehlen("testvorlage-neu", "beispiel/projekt", "t", wurzel)[0] == ""

    # Das exakt passende Artefakt gewinnt, ohne dass eine Basis geladen wird
    antworten["/actions/artifacts?name=testvorlage-neu&per_page=100"] = json.dumps(
        {"artifacts": [{**artefakt(40), "name": "testvorlage-neu"}]}
    ).encode()
    with mock.patch.object(modul, "_abruf", side_effect=abruf) as abrufe:
        assert modul.vorlage_waehlen("testvorlage-neu", "beispiel/projekt", "t", wurzel)[0] == "40"
    assert abrufe.call_count == 1


def test_vorlage_kennung_und_holen_scheitern_nie(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ohne Vorlage migrieren die Teile selbst; ein Fehler darf weder changes noch einen Teil rot machen."""
    modul = _modul()
    monkeypatch.setattr(modul.time, "sleep", lambda sekunden: None)
    assert modul.main(["--vorlage-kennung", "testvorlage-abc"]) == 0, "ohne Token"
    assert capsys.readouterr().out == "vorlage=\n"
    monkeypatch.setenv("GITHUB_REPOSITORY", "beispiel/projekt")
    monkeypatch.setenv("GH_TOKEN", "t")
    for fehler in (OSError("weg"), ValueError("kaputt"), TypeError("unerwartet")):
        with mock.patch.object(modul, "_abruf", side_effect=fehler):
            assert modul.main(["--vorlage-kennung", "testvorlage-abc"]) == 0
        assert capsys.readouterr().out == "vorlage=\n", fehler
    with mock.patch.object(modul, "_abruf", return_value=json.dumps({"artifacts": [_artefakt()]}).encode()):
        assert modul.main(["--vorlage-kennung", "testvorlage-abc"]) == 0
    assert capsys.readouterr().out == "vorlage=1\n"

    # Holen: leere Kennung ohne Abruf, ein Fehler endet mit 0, und nichts liegt im Ziel
    with mock.patch.object(modul, "_abruf", side_effect=AssertionError("kein Abruf")):
        assert modul.main(["--vorlage-nach-kennung", "", str(tmp_path / "leer")]) == 0
    assert "migriert selbst" in capsys.readouterr().out
    with mock.patch.object(modul, "_abruf", side_effect=OSError("weg")) as abrufe:
        assert modul.main(["--vorlage-nach-kennung", "7", str(tmp_path / "fehler")]) == 0
    assert abrufe.call_count == 2 and "migriert selbst" in capsys.readouterr().out
    assert not (tmp_path / "leer").exists() and not (tmp_path / "fehler").exists()


def test_alle_teile_holen_die_einmal_gewaehlte_vorlage() -> None:
    """Issue #1113: Der Job changes wählt die Vorlage, Test und Migrationstests holen genau diese."""
    jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
    changes = jobs["changes"]
    assert changes["outputs"]["vorlage"] == "${{ steps.vorlage.outputs.vorlage }}"
    waehlen = next(s for s in changes["steps"] if s.get("id") == "vorlage")
    assert waehlen["run"] == 'python3 scripts/ci_vorlage_holen.py --vorlage-kennung "$VORLAGE" >> "$GITHUB_OUTPUT"'
    assert waehlen["env"]["VORLAGE"].startswith("testvorlage-${{ hashFiles(")
    assert "continue-on-error" not in waehlen, "das Skript scheitert nie; ein Fehler im Aufruf soll auffallen"
    # Nach dem Ergebnis-Schritt und für jeden Job, der die Vorlage braucht
    ids = [s.get("id") for s in changes["steps"]]
    assert ids.index("ergebnis") < ids.index("vorlage")
    for bereich in ("test", "journal", "migrationen"):
        assert f"steps.ergebnis.outputs.{bereich} == 'true'" in waehlen["if"], bereich
    assert "&&" not in waehlen["if"]
    assert jobs["test"]["if"] == "needs.changes.outputs.test == 'true' || needs.changes.outputs.journal == 'true'"
    assert jobs["migrationstests"]["if"] == "needs.changes.outputs.migrationen == 'true'"

    for name in ("test", "migrationstests"):
        schritte = jobs[name]["steps"]
        holen = [i for i, s in enumerate(schritte) if "--vorlage-nach-kennung" in s.get("run", "")]
        assert len(holen) == 1, name
        schritt = schritte[holen[0]]
        assert schritt["env"]["KENNUNG"] == "${{ needs.changes.outputs.vorlage }}", name
        assert schritt["run"].endswith('--vorlage-nach-kennung "$KENNUNG" "$RUNNER_TEMP/vorrat"'), name
        einspielen = next(i for i, s in enumerate(schritte) if "testdb_vorlage.py" in s.get("run", ""))
        assert holen[0] < einspielen, name
        assert all("--mit-basis" not in s.get("run", "") for s in schritte), name
