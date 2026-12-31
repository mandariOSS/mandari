# SPDX-License-Identifier: AGPL-3.0-or-later
"""
CI-Workflow mit Pfadfilter und Sammel-Ergebnis (Issue #621), Link-Prüfung und Badges (Issue #690).

Die Jobs in ``.github/workflows/pr-check.yml`` laufen nur, wenn der Job ``changes`` ihren Bereich
als betroffen meldet; ``ci-ergebnis`` fasst alles zusammen und soll später der einzige Pflicht-Check
sein. Fehler in dieser Verdrahtung fallen in keinem Lauf auf – ein Tippfehler im Bereichsnamen lässt
einen Job nie mehr starten, ein vergessener Eintrag unter ``needs`` lässt einen roten Job am
Pflicht-Check vorbei. Diese Tests halten die Verdrahtung fest.

Dazu prüfen sie die Zuordnung selbst: Die Muster werden wie bei ``dorny/paths-filter`` (picomatch mit
``dot: true``, Quantor ``some-with-excludes``) ausgewertet. Für alle Dateien des Repositorys ist das
gegen picomatch 2.3.1 abgeglichen; die Nachbildung deckt nur die hier genutzten Formen ab (``**``,
``*``, ``?``, einfache ``{a,b}``, führendes ``!``).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[4]
WORKFLOW = REPO / ".github" / "workflows" / "pr-check.yml"

pytestmark = pytest.mark.skipif(not WORKFLOW.exists(), reason="Workflow nur im Repository, nicht im Image")


def _workflow() -> dict[Any, Any]:
    daten: dict[Any, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return daten


def _jobs() -> dict[str, Any]:
    jobs: dict[str, Any] = _workflow()["jobs"]
    return jobs


def _needs(job: dict[str, Any]) -> set[str]:
    needs = job.get("needs", [])
    return {needs} if isinstance(needs, str) else set(needs)


def _schritt(job: str, schritt_id: str) -> dict[str, Any]:
    for schritt in _jobs()[job]["steps"]:
        if schritt.get("id") == schritt_id:
            return dict(schritt)
    raise AssertionError(f"Schritt {schritt_id} fehlt im Job {job}")


def _filter() -> dict[str, list[str]]:
    filter_: dict[str, list[str]] = yaml.safe_load(_schritt("changes", "filter")["with"]["filters"])
    return filter_


def _bereiche_im_ergebnis_schritt() -> list[str]:
    skript = _schritt("changes", "ergebnis")["run"]
    treffer = re.search(r"for bereich in ([a-z0-9_ ]+); do", skript)
    assert treffer, "Schleife über die Bereiche nicht gefunden"
    return treffer.group(1).split()


def _klammern_aufloesen(muster: str) -> list[str]:
    """``a/{b,c}.py`` → ``a/b.py``, ``a/c.py`` (picomatch kennt nur diese einfache Form)."""
    treffer = re.search(r"\{([^{}]*)\}", muster)
    if not treffer:
        return [muster]
    return [
        aufgeloest
        for teil in treffer.group(1).split(",")
        for aufgeloest in _klammern_aufloesen(muster[: treffer.start()] + teil + muster[treffer.end() :])
    ]


def _als_regex(muster: str) -> re.Pattern[str]:
    """Glob wie bei picomatch mit ``dot: true``: ``**`` über Verzeichnisse, ``*``/``?`` innerhalb."""
    teile: list[str] = []
    segmente = muster.split("/")
    for nummer, segment in enumerate(segmente):
        letztes = nummer == len(segmente) - 1
        if segment == "**":
            teile.append(".*" if letztes else "(?:[^/]+/)*")
            continue
        regex = "".join("[^/]*" if z == "*" else "[^/]" if z == "?" else re.escape(z) for z in segment)
        teile.append(regex if letztes else regex + "/")
    return re.compile("".join(teile))


def _passt(pfad: str, muster: str) -> bool:
    # Klassen und Extglobs bildet _als_regex nicht nach; dann lieber scheitern als falsch zuordnen
    assert not re.search(r"[\[\]()]", muster), f"Glob-Form nicht nachgebildet, Test erweitern: {muster}"
    return any(_als_regex(einzeln).fullmatch(pfad) for einzeln in _klammern_aufloesen(muster))


def _bereiche(pfad: str) -> set[str]:
    """Filter, denen die Datei zugeordnet wird (Quantor some-with-excludes von dorny/paths-filter)."""
    bereiche = set()
    for name, muster in _filter().items():
        positiv = [m for m in muster if not m.startswith("!")]
        negativ = [m[1:] for m in muster if m.startswith("!")]
        if any(_passt(pfad, m) for m in positiv) and not any(_passt(pfad, m) for m in negativ):
            bereiche.add(name)
    return bereiche


def test_ci_ergebnis_laeuft_immer_und_wartet_auf_alle_jobs() -> None:
    jobs = _jobs()
    ergebnis = jobs["ci-ergebnis"]
    assert ergebnis["if"] == "always()"
    assert _needs(ergebnis) == set(jobs) - {"ci-ergebnis"}, "Neuer Job fehlt unter ci-ergebnis.needs"


def test_jeder_job_haengt_am_pfadfilter() -> None:
    for name, job in _jobs().items():
        if name == "changes":
            continue
        assert "changes" in _needs(job), f"{name} braucht needs: changes"


def test_jobs_fragen_nur_vorhandene_bereiche_ab() -> None:
    ausgaben = set(_jobs()["changes"]["outputs"])
    abgefragt = set(re.findall(r"needs\.changes\.outputs\.([a-z0-9_]+)", WORKFLOW.read_text(encoding="utf-8")))
    assert abgefragt, "Keine Bereichsabfragen gefunden"
    assert abgefragt <= ausgaben, f"Unbekannte Bereiche: {sorted(abgefragt - ausgaben)}"


#: Ausgaben mit eigener Regel außerhalb der Schleife über die Bereiche: die CodeQL-Sprachliste, der
#: Kubernetes-Rauchtest (Issue #963) und die frische Compose-Installation (Issue #962), die weder dem Sicherheitsnetz
#: noch der Merge-Queue folgen, und die Kennungen der Artefakte mit den Laufzeiten für die Aufteilung von "Test" und
#: der Datenbankvorlage (Issue #1113)
_EIGENE_REGEL = {
    "codeql",
    "kubernetes_rauchtest",
    "compose_installation",
    "testdauern",
    "vorlage",
    # Auswahl der Migrationstests (Issue #1113, Schritt "Migrationstests auswählen")
    "migrationstests_modus",
    "migrationsteile",
    "migrationsteile_anzahl",
}


def test_jeder_bereich_hat_filter_und_ausgabe() -> None:
    ausgaben = set(_jobs()["changes"]["outputs"]) - _EIGENE_REGEL
    schleife = set(_bereiche_im_ergebnis_schritt())
    filter_ = set(_filter())
    assert schleife == ausgaben, "Ausgaben von changes und Schleife im Ergebnis-Schritt laufen auseinander"
    assert schleife <= filter_, f"Bereiche ohne Filter: {sorted(schleife - filter_)}"
    # Übrige Filter: das Sicherheitsnetz, die CodeQL-Sprachen, die zur Sprachliste werden, und der Rauchtest
    assert filter_ - schleife == {
        "sicherheitsnetz",
        "codeql_python",
        "codeql_js",
        "kubernetes_rauchtest",
        "compose_installation",
    }


def test_pull_requests_ohne_workflow_weiten_pfadfilter() -> None:
    pull_request = _ausloeser()["pull_request"] or {}
    assert "paths" not in pull_request and "paths-ignore" not in pull_request, (
        "Ein paths-Filter am pull_request lässt ci-ergebnis ausbleiben; Pfade gehören in den Job changes"
    )


def _ausloeser() -> dict[str, Any]:
    # PyYAML liest den Schlüssel "on" als True (YAML 1.1)
    workflow = _workflow()
    ausloeser: dict[str, Any] = workflow.get("on") or workflow[True]
    return ausloeser


def test_merge_queue_loest_die_ci_aus() -> None:
    """Issue #737: Ohne merge_group berichtet "CI-Ergebnis" in der Queue nie, und kein PR würde gemergt."""
    merge_group = _ausloeser()["merge_group"] or {}
    assert merge_group.get("types", ["checks_requested"]) == ["checks_requested"]
    assert "paths" not in merge_group and "paths-ignore" not in merge_group
    assert "branches" not in merge_group, "Die Queue jedes geschützten Zweigs soll prüfen"
    # Läufe der Queue werden nicht von einem neueren Push abgebrochen (eigene Ref je Eintrag)
    concurrency = _workflow()["concurrency"]
    assert concurrency["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"


def _bash() -> str | None:
    if os.name == "nt":
        kandidat = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Git" / "usr" / "bin" / "bash.exe"
        return str(kandidat) if kandidat.exists() else None
    return shutil.which("bash")


def _ergebnis_schritt_ausfuehren(
    tmp_path: Path, ereignis: str, filter_json: str, migrationstests: str = "", zielzweig: str = ""
) -> dict[str, str]:
    """Führt das Skript des Schritts "Ergebnis festlegen" wie in GitHub Actions aus (bash, jq)."""
    bash = _bash()
    if bash is None or shutil.which("jq") is None:
        pytest.skip("bash oder jq nicht vorhanden (in der CI beides da)")
    tmp_path.mkdir(parents=True, exist_ok=True)
    skript = tmp_path / "ergebnis.sh"
    skript.write_text(_schritt("changes", "ergebnis")["run"], encoding="utf-8", newline="\n")
    ausgabe = tmp_path / "output"
    env = {
        **os.environ,
        "EREIGNIS": ereignis,
        "ZIELZWEIG": zielzweig,
        "FILTER": filter_json,
        "MIGRATIONSTESTS": migrationstests,
        "CODEQL_ERWEITERT": "",
        "GITHUB_OUTPUT": str(ausgabe),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
    }
    subprocess.run([bash, "-e", str(skript)], env=env, check=True, capture_output=True, timeout=60)  # noqa: S603
    return dict(zeile.split("=", 1) for zeile in ausgabe.read_text(encoding="utf-8").splitlines())


@pytest.mark.parametrize("ereignis", ["pull_request", "merge_group"])
def test_pfadfilter_gilt_im_pull_request_und_in_der_merge_queue(tmp_path: Path, ereignis: str) -> None:
    """Issue #1315: Die Queue lässt nur die Jobs laufen, deren Bereich der Eintrag berührt (früher immer alle)."""
    bereiche = _bereiche_im_ergebnis_schritt()

    werte = _ergebnis_schritt_ausfuehren(tmp_path / "text", ereignis, '{"verweise": "true"}')
    assert {b: werte[b] for b in bereiche} == {b: "true" if b == "verweise" else "false" for b in bereiche}

    # Sicherheitsnetz: Änderungen an .github/ oder an Abhängigkeitsdateien lassen alles laufen
    werte = _ergebnis_schritt_ausfuehren(tmp_path / "netz", ereignis, '{"sicherheitsnetz": "true"}')
    assert {werte[b] for b in bereiche} == {"true"}


@pytest.mark.parametrize("zielzweig", ["main", "release/v0.12"])
def test_pull_requests_gegen_main_und_pflegelinien_laufen_voll(tmp_path: Path, zielzweig: str) -> None:
    """Issue #1341: Rückportierungen in eine Pflegelinie prüft die ganze CI, nicht nur der Pfadfilter."""
    bereiche = _bereiche_im_ergebnis_schritt()
    werte = _ergebnis_schritt_ausfuehren(tmp_path, "pull_request", '{"verweise": "true"}', zielzweig=zielzweig)
    assert {werte[b] for b in bereiche} == {"true"}


def test_pflegelinien_loesen_die_ci_aus() -> None:
    """Ohne den Zweig im Auslöser liefe für Pull Requests gegen release/v0.12 gar keine Prüfung."""
    assert "release/v*" in (_ausloeser()["pull_request"] or {})["branches"]


def test_e2e_in_der_merge_queue_bei_jeder_aenderung_am_anwendungscode(tmp_path: Path) -> None:
    """Der E2E-Filter ist im Pull Request eng; vor dem Merge laufen die Browsertests mit dem Bereich smoke."""
    anwendungscode = '{"test": "true", "smoke": "true"}'
    assert _ergebnis_schritt_ausfuehren(tmp_path / "queue", "merge_group", anwendungscode)["e2e"] == "true"
    assert _ergebnis_schritt_ausfuehren(tmp_path / "pr", "pull_request", anwendungscode)["e2e"] == "false"
    # Ohne Anwendungscode (Text, Ingestor, reine Tests) auch in der Queue nicht
    assert _ergebnis_schritt_ausfuehren(tmp_path / "text", "merge_group", '{"test": "true"}')["e2e"] == "false"


def _codeql_sprachen(tmp_path: Path, ereignis: str, filter_json: str) -> list[str]:
    bash = _bash()
    if bash is None or shutil.which("jq") is None:
        pytest.skip("bash oder jq nicht vorhanden (in der CI beides da)")
    tmp_path.mkdir(parents=True, exist_ok=True)
    skript = tmp_path / "ergebnis.sh"
    skript.write_text(_schritt("changes", "ergebnis")["run"], encoding="utf-8", newline="\n")
    ausgabe = tmp_path / "output"
    env = {
        **os.environ,
        "EREIGNIS": ereignis,
        "ZIELZWEIG": "dev",
        "FILTER": filter_json,
        "MIGRATIONSTESTS": "",
        "CODEQL_ERWEITERT": "true",
        "GITHUB_OUTPUT": str(ausgabe),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
    }
    subprocess.run([bash, "-e", str(skript)], env=env, check=True, capture_output=True, timeout=60)  # noqa: S603
    werte = dict(zeile.split("=", 1) for zeile in ausgabe.read_text(encoding="utf-8").splitlines())
    sprachen: list[str] = json.loads(werte["codeql"])
    return sprachen


def test_codeql_im_pull_request_aber_nicht_in_der_merge_queue(tmp_path: Path) -> None:
    """Issue #1113: In der Queue hält CodeQL keinen Merge auf, kostete aber Runner und warf Einträge hinaus."""
    python = '{"codeql_python": "true", "codeql_js": "true"}'
    assert _codeql_sprachen(tmp_path / "pr", "pull_request", python) == ["javascript-typescript", "python"]
    assert _codeql_sprachen(tmp_path / "queue", "merge_group", python) == []
    # Auch das Sicherheitsnetz (Änderung an .github/) startet CodeQL in der Queue nicht
    assert _codeql_sprachen(tmp_path / "netz", "merge_group", '{"sicherheitsnetz": "true"}') == []
    assert "actions" in _codeql_sprachen(tmp_path / "netz-pr", "pull_request", '{"sicherheitsnetz": "true"}')


def test_installationsprofile_in_einem_job_mit_allen_profilen() -> None:
    """Issue #1113: Die vier Profile migrieren gleichzeitig auf einem Runner statt auf vier."""
    job = _jobs()["installationsprofile"]
    assert "strategy" not in job
    assert job["env"]["PROFILE"].split() == ["alle", "session", "work", "portal"]
    skripte = "\n".join(s.get("run", "") for s in job["steps"])
    for befehl in ("manage.py check", "manage.py migrate", "manage.py collectstatic", "installationsprofil_pruefen"):
        assert befehl in skripte, f"{befehl} fehlt im Job Installationsprofile"
    for profil, schalter in {
        "alle": "session=an; work=an; portal=an",
        "session": "session=an",
        "work": "work=an",
        "portal": "portal=an",
    }.items():
        assert f"{profil}) {schalter}" in skripte


@pytest.mark.parametrize("ereignis", ["pull_request", "merge_group"])
@pytest.mark.parametrize(
    ("filter_json", "migrationstests", "erwartet"),
    [
        ('{"test": "true"}', "false", "false"),
        ('{"test": "true", "migrationen": "true"}', "false", "true"),
        ('{"test": "true"}', "true", "true"),  # geänderte Testdatei mit Migrationstest (Schritt davor)
        ('{"sicherheitsnetz": "true"}', "false", "true"),
    ],
)
def test_migrationstests_im_pull_request_und_in_der_queue_nach_derselben_regel(
    tmp_path: Path, ereignis: str, filter_json: str, migrationstests: str, erwartet: str
) -> None:
    werte = _ergebnis_schritt_ausfuehren(tmp_path, ereignis, filter_json, migrationstests)
    assert werte["migrationen"] == erwartet


@pytest.mark.parametrize(
    ("ereignis", "filter_json", "zielzweig", "erwartet"),
    [
        # Nachtlauf (workflow_dispatch auf dev) und Wochenlauf
        ("workflow_dispatch", "{}", "", "true"),
        ("schedule", "{}", "", "true"),
        # Pull Request, der Chart oder Installer ändert
        ("pull_request", '{"kubernetes": "true", "kubernetes_rauchtest": "true"}', "dev", "true"),
        # Compose oder Dockerfile: nur die statische Prüfung, der Rauchtest nutzt veröffentlichte Images
        ("pull_request", '{"kubernetes": "true"}', "dev", "false"),
        # Sicherheitsnetz (Dependabot, .github/): kein Rauchtest
        ("pull_request", '{"sicherheitsnetz": "true"}', "dev", "false"),
        # Release-PR gegen main: ja; Merge-Queue und push auf main: nein
        ("pull_request", '{"verweise": "true"}', "main", "true"),
        ("merge_group", '{"kubernetes": "true", "kubernetes_rauchtest": "true"}', "", "false"),
        ("push", "{}", "", "false"),
    ],
)
def test_kubernetes_rauchtest_nach_eigener_regel(
    tmp_path: Path, ereignis: str, filter_json: str, zielzweig: str, erwartet: str
) -> None:
    """Issue #963: Der Rauchtest mit k3d (rund 15 Minuten) läuft nachts und bei Änderungen am Chart."""
    werte = _ergebnis_schritt_ausfuehren(tmp_path, ereignis, filter_json, zielzweig=zielzweig)
    assert werte["kubernetes_rauchtest"] == erwartet


@pytest.mark.parametrize(
    ("ereignis", "filter_json", "zielzweig", "erwartet"),
    [
        ("workflow_dispatch", "{}", "", "true"),
        ("pull_request", '{"compose_installation": "true"}', "dev", "true"),
        ("pull_request", '{"sicherheitsnetz": "true"}', "dev", "false"),
        ("pull_request", '{"verweise": "true"}', "main", "true"),
        ("merge_group", '{"compose_installation": "true"}', "", "false"),
    ],
)
def test_compose_installation_nach_eigener_regel(
    tmp_path: Path, ereignis: str, filter_json: str, zielzweig: str, erwartet: str
) -> None:
    """Issue #962: Die frische Installation mit install.sh läuft nachts und bei Änderungen an Installer und Compose."""
    werte = _ergebnis_schritt_ausfuehren(tmp_path, ereignis, filter_json, zielzweig=zielzweig)
    assert werte["compose_installation"] == erwartet


def test_compose_installation_nutzt_install_und_update() -> None:
    job = _jobs()["compose-installation"]
    assert job["if"] == "needs.changes.outputs.compose_installation == 'true'"
    assert "deploy/scripts/installation_rauchtest.sh" in " ".join(s.get("run", "") for s in job["steps"])
    skript = (REPO / "deploy" / "scripts" / "installation_rauchtest.sh").read_text(encoding="utf-8")
    assert "./install.sh --unattended" in skript and "./update.sh" in skript and "manage.py doctor" in skript


def test_kubernetes_rauchtest_nutzt_das_skript_und_den_installer() -> None:
    job = _jobs()["kubernetes-rauchtest"]
    assert job["if"] == "needs.changes.outputs.kubernetes_rauchtest == 'true'"
    schritte = " ".join(s.get("run", "") for s in job["steps"])
    assert "deploy/kubernetes/rauchtest.sh" in schritte
    assert "install-k8s.sh" in (REPO / "deploy" / "kubernetes" / "rauchtest.sh").read_text(encoding="utf-8")
    # Feste Versionen mit Prüfsumme wie im Job "Kubernetes-Chart"
    assert job["env"]["K3D_SHA256"] and job["env"]["HELM_SHA256"] == _jobs()["kubernetes"]["env"]["HELM_SHA256"]


@pytest.mark.parametrize("ereignis", ["push", "schedule", "workflow_dispatch"])
def test_volllaeufe_fuehren_auch_die_migrationstests_aus(tmp_path: Path, ereignis: str) -> None:
    werte = _ergebnis_schritt_ausfuehren(tmp_path, ereignis, "{}")
    assert werte["migrationen"] == "true" and werte["test"] == "true"


def test_kein_lauf_bei_push_auf_dev() -> None:
    """Issue #935: Die Queue hat genau das Commit geprüft, das auf dev landet; main läuft weiter bei jedem Push."""
    push = _ausloeser()["push"]
    assert push["branches"] == ["main"]
    assert "workflow_dispatch" in _ausloeser() and "schedule" in _ausloeser()
    nachtlauf = yaml.safe_load((REPO / ".github" / "workflows" / "nachtlauf.yml").read_text(encoding="utf-8"))
    schritte = [s["run"] for job in nachtlauf["jobs"].values() for s in job["steps"] if "run" in s]
    assert schritte == ['gh workflow run pr-check.yml --repo "$GITHUB_REPOSITORY" --ref dev']
    assert (nachtlauf.get("on") or nachtlauf[True])["schedule"], "Nachtlauf braucht einen Zeitplan"


def _pytest_aufruf(job: str) -> str:
    aufrufe = [s["run"] for s in _jobs()[job]["steps"] if re.search(r"^\s*pytest ", s.get("run", ""), re.M)]
    assert len(aufrufe) == 1, f"{job}: genau ein pytest-Aufruf erwartet"
    return " ".join(aufrufe[0].replace("\\\n", " ").split())


def test_test_job_in_teilen_ohne_migrationstests_mit_vorlage() -> None:
    job = _jobs()["test"]
    teile = job["strategy"]["matrix"]["teil"]
    assert teile == list(range(1, len(teile) + 1)) and len(teile) >= 2
    assert job["strategy"]["fail-fast"] is False
    aufruf = _pytest_aufruf("test")
    assert '-m "not migrationen"' in aufruf
    assert f"--teil=${{{{ matrix.teil }}}}/{len(teile)}" in aufruf
    # Mit "=": Ohne Pfadangaben hielte pytest den Wert sonst vor dem Laden der Erweiterung für einen Pfad
    assert "--teil-protokoll=" in aufruf and "--cov=apps" in aufruf
    vorlage = [s for s in job["steps"] if "MANDARI_TEST_DB_VORLAGE" in s.get("env", {})]
    assert len(vorlage) == 1 and "pytest " in vorlage[0]["run"]
    # Das Ergebnis prüft genau so viele Teile, wie die Matrix startet, und dass jede Testdatei gesammelt wurde
    pruefung = [s["run"] for s in _jobs()["test-ergebnis"]["steps"] if "ci_testteile.py" in s.get("run", "")]
    assert len(pruefung) == 1 and f"--teile {len(teile)}" in pruefung[0]
    assert "--testwurzel mandari" in pruefung[0]


def test_e2e_in_teilen_wie_die_matrix() -> None:
    """Issue #1113: Jeder Teil der Browsertests rechnet mit der Zahl der Teile, die die Matrix startet."""
    job = _jobs()["e2e"]
    teile = job["strategy"]["matrix"]["teil"]
    assert teile == list(range(1, len(teile) + 1)) and len(teile) >= 2
    assert job["strategy"]["fail-fast"] is False
    aufruf = next(s["run"] for s in job["steps"] if "pytest tests_e2e" in s.get("run", ""))
    assert f"--teil=${{{{ matrix.teil }}}}/{len(teile)}" in aufruf


def test_migrationstests_im_eigenen_job() -> None:
    job = _jobs()["migrationstests"]
    assert job["if"] == "needs.changes.outputs.migrationen == 'true'"
    aufruf = _pytest_aufruf("migrationstests")
    assert "-m migrationen" in aufruf and "--teil-protokoll=" in aufruf and "--cov=apps" in aufruf
    assert "postgres" in job["services"]


def test_migrationstests_pruefen_die_betriebs_settings_auch_bei_rotem_test() -> None:
    """Issue #1113: Teil 1 migriert nebenher mit settings.py; scheitert das, ist der Job rot, auch wenn Tests scheitern."""
    schritt = next(s for s in _jobs()["migrationstests"]["steps"] if re.search(r"^\s*pytest ", s.get("run", ""), re.M))
    befehle = schritt["run"]
    assert schritt["env"]["TEIL"] == "${{ matrix.teil }}"
    start = befehle.index("python manage.py migrate --noinput")
    assert "DJANGO_SETTINGS_MODULE" not in befehle, "Betriebs-Settings, nicht die Test-Settings"
    # Gestartet vor pytest, abgewartet danach; der Fehlercode von pytest bricht den Schritt nicht vorher ab
    assert start < befehle.index("pytest ") < befehle.index('wait "$betrieb"')
    assert "|| tests=$?" in befehle and 'exit "$tests"' in befehle
    assert befehle.index('wait "$betrieb"') < befehle.index('exit "$tests"')
    # Die Coverage-Daten nur nach bestandenen Tests (wie bisher); ohne sie fehlte der Teil im Ergebnis nicht
    assert befehle.index('exit "$tests"') < befehle.index("mv .coverage")


def test_migrationstests_nehmen_die_vorlage_aus_dem_vorrat() -> None:
    """Issue #1113: Wie der Job Test: exakte Vorlage oder Basis von dev, eingespielt mit pg_restore im Container."""
    for name in ("test", "migrationstests"):
        job = _jobs()[name]
        holen = [
            s for s in job["steps"] if "ci_vorlage_holen.py" in s.get("run", "") and "$RUNNER_TEMP/vorrat" in s["run"]
        ]
        assert len(holen) == 1 and "--vorlage-nach-kennung" in holen[0]["run"], name
        vorlage = [s for s in job["steps"] if "testdb_vorlage.py" in s.get("run", "")]
        assert len(vorlage) == 1 and "--aus-abbild" in vorlage[0]["run"], name
        assert vorlage[0]["env"]["MANDARI_PG_CONTAINER"] == "${{ job.services.postgres.id }}", name
        assert job["permissions"]["actions"] == "read", name


def test_migrationstests_in_teilen_nach_den_gewaehlten_laufzeiten() -> None:
    """Issue #1113: Teile mit denselben Laufzeiten wie "Test"; jeder Teil legt sein eigenes Protokoll ab."""
    job = _jobs()["migrationstests"]
    # Zahl der Teile je nach Modus, gewählt im Job "Geänderte Bereiche" (alle: vier, neue: einer oder zwei)
    assert job["strategy"]["matrix"]["teil"] == "${{ fromJSON(needs.changes.outputs.migrationsteile) }}"
    assert job["strategy"]["fail-fast"] is False
    aufruf = _pytest_aufruf("migrationstests")
    schritt = next(s for s in job["steps"] if re.search(r"^\s*pytest ", s.get("run", ""), re.M))
    assert schritt["env"]["TEILE"] == "${{ needs.changes.outputs.migrationsteile_anzahl }}"
    # Matrixwert über die Umgebung, nicht als Ausdruck im Befehl (Issue #1887, zizmor template-injection)
    assert schritt["env"]["TEIL"] == "${{ matrix.teil }}"
    assert '--teil="$TEIL"/"$TEILE"' in aufruf and '--testdauern="$TESTDAUERN"' in aufruf
    holen = [s for s in job["steps"] if "--nach-kennung" in s.get("run", "")]
    assert len(holen) == 1 and holen[0]["env"]["KENNUNG"] == "${{ needs.changes.outputs.testdauern }}"
    assert job["permissions"]["actions"] == "read"
    ablegen = [s for s in job["steps"] if str(s.get("with", {}).get("name", "")).startswith("testteil-")]
    assert len(ablegen) == 1 and ablegen[0]["with"]["name"] == "testteil-migrationstests-${{ matrix.teil }}"
    # Test-Ergebnis sammelt alle Protokolle, auch die der Teile der Migrationstests
    sammeln = [s for s in _jobs()["test-ergebnis"]["steps"] if s.get("with", {}).get("pattern") == "testteil-*"]
    assert len(sammeln) == 1


def test_alte_migrationstests_nur_im_nachtlauf_und_gegen_main() -> None:
    """
    Issue #1113: Der Job "Geänderte Bereiche" wählt einmal je Lauf, ob alle Migrationstests laufen oder nur die neuen,
    und in wie vielen Teilen; alle Teile nehmen dieselbe Auswahl, Test-Ergebnis prüft sie gegen den gewählten Modus.
    """
    changes = _jobs()["changes"]
    schritt = _schritt("changes", "migrationsauswahl")
    assert schritt["if"] == "steps.ergebnis.outputs.migrationen == 'true'"
    befehl = " ".join(schritt["run"].split())
    assert befehl.startswith("python3 scripts/ci_migrationsauswahl.py ")
    for teil in ('--ereignis "$EREIGNIS"', '--zielzweig "$ZIELZWEIG"', '--basis "$BASIS"', "--release main", "--holen"):
        assert teil in befehl
    assert befehl.endswith('>> "$GITHUB_OUTPUT"')
    assert schritt["env"]["EREIGNIS"] == "${{ github.event_name }}"
    assert schritt["env"]["ZIELZWEIG"] == "${{ github.base_ref }}"
    assert "merge_group.base_sha" in schritt["env"]["BASIS"] and "pull_request.base.sha" in schritt["env"]["BASIS"]
    schritte = [s.get("id") or s.get("name") for s in changes["steps"]]
    assert schritte.index("ergebnis") < schritte.index("migrationsauswahl")
    ablegen = [s for s in changes["steps"] if s.get("with", {}).get("name") == "migrationsauswahl"]
    assert len(ablegen) == 1 and ablegen[0]["with"]["if-no-files-found"] == "error"
    assert ablegen[0]["if"] == schritt["if"]
    for ausgabe, quelle in {
        "migrationstests_modus": "modus",
        "migrationsteile": "teile",
        "migrationsteile_anzahl": "teile_anzahl",
    }.items():
        assert changes["outputs"][ausgabe] == f"${{{{ steps.migrationsauswahl.outputs.{quelle} }}}}"

    job = _jobs()["migrationstests"]
    holen = [s for s in job["steps"] if s.get("with", {}).get("name") == "migrationsauswahl"]
    assert len(holen) == 1 and holen[0]["uses"].startswith("actions/download-artifact@")
    assert '--migrationsauswahl="$RUNNER_TEMP/migrationsauswahl/migrationsauswahl.json"' in _pytest_aufruf(
        "migrationstests"
    )

    # Ein leerer Teil (Modus "neue") endet mit 5 und ist nur in Ordnung, wenn sein Protokoll keinen Test nennt
    befehle = next(s["run"] for s in job["steps"] if re.search(r"^\s*pytest ", s.get("run", ""), re.M))
    assert "[ \"$tests\" -eq 5 ] && jq -e '.ausgewaehlt == []'" in befehle
    assert befehle.index('[ "$tests" -eq 5 ]') < befehle.index('exit "$tests"')
    # Nur einem leeren Teil dürfen die Coverage-Daten fehlen (Prüfung zu #1113)
    assert 'if [ "$leer" = false ] || [ -f .coverage ]; then' in befehle

    ergebnis = _jobs()["test-ergebnis"]
    assert ergebnis["env"]["MIGRATIONEN_MODUS"] == "${{ needs.changes.outputs.migrationstests_modus }}"
    pruefung = next(s["run"] for s in ergebnis["steps"] if "ci_testteile.py" in s.get("run", ""))
    assert '--migrationen-modus "$MIGRATIONEN_MODUS"' in pruefung


def test_test_ergebnis_prueft_coverage_auch_ohne_migrationsjob() -> None:
    """Ohne !cancelled() übersprünge GitHub den Job mit dem nicht nötigen Migrationsjob – samt Coverage-Grenze."""
    job = _jobs()["test-ergebnis"]
    assert _needs(job) == {"changes", "test", "migrationstests"}
    assert job["if"].startswith("${{ !cancelled() && (")
    assert "needs.changes.outputs.test == 'true' || needs.changes.outputs.journal == 'true'" in job["if"]
    befehle = "\n".join(s.get("run", "") for s in job["steps"])
    grenze = re.search(r"coverage (?:report|xml) .*--fail-under=(\d+)", befehle)
    assert grenze, "Coverage-Grenze fehlt im Job Test-Ergebnis"
    # Issue #157: Die Schwelle darf nur steigen
    assert int(grenze.group(1)) >= 38


def _ci_ergebnis_ausfuehren(tmp_path: Path, ergebnisse: dict[str, str], test: str, migrationen: str) -> int:
    bash = _bash()
    if bash is None or shutil.which("jq") is None:
        pytest.skip("bash oder jq nicht vorhanden (in der CI beides da)")
    skript = tmp_path / "ci_ergebnis.sh"
    skript.write_text(_jobs()["ci-ergebnis"]["steps"][0]["run"], encoding="utf-8", newline="\n")
    alle = dict.fromkeys(_needs(_jobs()["ci-ergebnis"]), "skipped") | {"changes": "success"} | ergebnisse
    env = {
        **os.environ,
        "ERGEBNISSE": json.dumps({job: {"result": ergebnis} for job, ergebnis in alle.items()}),
        "TEST_NOETIG": test,
        "MIGRATIONEN_NOETIG": migrationen,
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
    }
    lauf = subprocess.run([bash, str(skript)], env=env, capture_output=True, timeout=60, check=False)  # noqa: S603
    return lauf.returncode


def test_ci_ergebnis_verlangt_noetige_test_jobs(tmp_path: Path) -> None:
    gruen = {"test": "success", "test-ergebnis": "success"}
    assert _ci_ergebnis_ausfuehren(tmp_path, gruen, "true", "false") == 0
    # Übersprungen zählt nicht, wenn der Job nötig war
    assert _ci_ergebnis_ausfuehren(tmp_path, {"test": "success"}, "true", "false") == 1
    assert _ci_ergebnis_ausfuehren(tmp_path, gruen, "true", "true") == 1
    assert _ci_ergebnis_ausfuehren(tmp_path, gruen | {"migrationstests": "success"}, "true", "true") == 0
    # Nicht nötig: übersprungen ist in Ordnung, ein Fehlschlag nie
    assert _ci_ergebnis_ausfuehren(tmp_path, {}, "false", "false") == 0
    assert _ci_ergebnis_ausfuehren(tmp_path, {"migrationstests": "failure"}, "false", "false") == 1


@pytest.mark.parametrize(
    ("ergebnis", "erwartet"),
    [
        ("success", 0),
        ("skipped", 0),
        # Issue #879: Job ohne Runner meldet GitHub als "abandoned", nicht als "cancelled"
        ("abandoned", 1),
        ("cancelled", 1),
        ("failure", 1),
        # Positivliste: auch ein künftiger, unbekannter Wert lässt das Sammel-Ergebnis scheitern
        ("etwas-neues", 1),
    ],
)
def test_ci_ergebnis_laesst_nur_success_und_skipped_durch(tmp_path: Path, ergebnis: str, erwartet: int) -> None:
    assert _ci_ergebnis_ausfuehren(tmp_path, {"docker-build": ergebnis}, "false", "false") == erwartet


def test_filter_nennen_nur_vorhandene_dateien() -> None:
    # Eine umbenannte Datei fiele still aus dem Filter (Sicherheitsnetz, Views der E2E-Seiten …)
    assert ".github/**" in _filter()["sicherheitsnetz"]
    for bereich, muster_liste in _filter().items():
        for muster in muster_liste:
            for einzeln in _klammern_aufloesen(muster.removeprefix("!")):
                if "*" in einzeln or "?" in einzeln:
                    continue
                assert (REPO / einzeln).is_file(), f"{bereich}: {einzeln} existiert nicht – umbenannt?"


def test_pfadfilter_action_ist_auf_einen_commit_gepinnt() -> None:
    # Die Action entscheidet, welche Prüfungen überhaupt starten; ein verschobener Tag wirkt sofort
    uses = _schritt("changes", "filter")["uses"]
    assert re.fullmatch(r"dorny/paths-filter@[0-9a-f]{40}", uses), uses


def _link_pruefungen() -> list[dict[str, Any]]:
    return [dict(s) for s in _jobs()["verweise"]["steps"] if "lychee" in s.get("uses", "")]


def test_link_pruefung_ist_auf_commit_und_version_gepinnt() -> None:
    # Issue #690: Drittanbieter-Action wie dorny/paths-filter auf den Commit, lychee auf eine feste Version
    schritte = _link_pruefungen()
    assert len(schritte) == 2, "Erwartet: interne Verweise (offline) und externe Verweise"
    for schritt in schritte:
        assert re.fullmatch(r"lycheeverse/lychee-action@[0-9a-f]{40}", schritt["uses"]), schritt["uses"]
        assert re.fullmatch(r"v\d+\.\d+\.\d+", schritt["with"]["lycheeVersion"]), schritt["with"]


def test_link_pruefung_intern_offline_extern_nicht_bei_push() -> None:
    intern, extern = _link_pruefungen()
    assert "--offline" in intern["with"]["args"] and "--include-fragments" in intern["with"]["args"]
    assert "--offline" not in extern["with"]["args"]
    # Externe Verweise nicht bei jedem push auf dev/main abrufen (sparsam, keine Flake-Quelle)
    assert "github.event_name != 'push'" in extern["if"]
    # und nicht in der Merge-Queue: ein langsamer fremder Server soll keinen Merge aufhalten (Issue #737)
    assert "github.event_name != 'merge_group'" in extern["if"]


def _verweise_bewerten(tmp_path: Path, eintraege: list[dict[str, Any]], total: int = 9) -> tuple[int, str]:
    bericht = tmp_path / "verweise.json"
    bericht.write_text(
        json.dumps({"total": total, "error_map": {"README.md": eintraege} if eintraege else {}}), "utf-8"
    )
    ergebnis = subprocess.run(  # noqa: S603 — fester Aufruf im Test
        [sys.executable, str(REPO / "scripts" / "verweise_pruefen.py"), str(bericht)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        check=False,
    )
    return ergebnis.returncode, ergebnis.stdout


def test_externe_link_pruefung_nimmt_ausgefallene_server_hin(tmp_path: Path) -> None:
    # Am 31.12.2026 nahm oparl.org keine Verbindungen an, und jeder PR mit Änderung am CHANGELOG war rot
    _, extern = _link_pruefungen()
    assert extern["with"]["fail"] is False and extern["with"]["format"] == "json"
    schritte = _jobs()["verweise"]["steps"]
    danach = schritte[schritte.index(extern) + 1]
    assert danach["if"] == extern["if"] and extern["with"]["output"] in danach["run"]

    weg = {
        "url": "https://oparl.org/",
        "status": {"text": "Network error: …", "details": "Network unreachable. Check …"},
    }
    nochmal = {"url": "https://oparl.org/", "status": {"text": "Error (cached)", "details": "Error (cached)"}}
    rc, ausgabe = _verweise_bewerten(tmp_path, [weg, nochmal])
    assert rc == 0, ausgabe
    assert ausgabe.count("::warning::") == 2

    assert _verweise_bewerten(tmp_path, [])[0] == 0
    assert _verweise_bewerten(tmp_path, [], total=0)[0] == 1, "keine Verweise gefunden"
    leer = {"url": "https://example.org/x", "status": {"text": "Rejected status code: 404 Not Found", "code": 404}}
    unbekannt = {
        "url": "https://x.invalid/",
        "status": {"text": "…", "details": "DNS resolution failed - check hostname"},
    }
    datei = {"url": "file:///x.md", "status": {"text": "File not found.", "details": "File not found."}}
    for fehler in (leer, unbekannt, datei, {**nochmal, "url": "https://example.org/x"}):
        rc, ausgabe = _verweise_bewerten(tmp_path, [weg, fehler])
        assert rc == 1, ausgabe
        assert ausgabe.count("::error::") == 1


def test_externe_link_pruefung_nennt_vorhandene_dateien_des_auftritts() -> None:
    dateien = _link_pruefungen()[1]["with"]["args"].split()
    for datei in dateien:
        assert (REPO / datei).is_file(), f"{datei} existiert nicht – umbenannt?"
    pflicht = {
        "README.md",
        "CONTRIBUTING.md",
        "SECURITY.md",
        ".github/PULL_REQUEST_TEMPLATE.md",
        ".github/ISSUE_TEMPLATE/config.yml",
    }
    vorlagen = {f".github/ISSUE_TEMPLATE/{p.name}" for p in (REPO / ".github" / "ISSUE_TEMPLATE").iterdir()}
    assert pflicht | vorlagen <= set(dateien), sorted((pflicht | vorlagen) - set(dateien))


def test_readme_badges_zeigen_einen_pruefbaren_stand() -> None:
    # Issue #690: Ein statischer Badge „REUSE konform“ verlinkte ins Leere und stimmte nicht.
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    workflows = set(re.findall(r"actions/workflows?/(?:status/mandariOSS/mandari/)?([\w.-]+\.yml)", readme))
    assert "pr-check.yml" in workflows
    # REUSE: Status des eigenen Workflows oder, nach der Anmeldung beim Dienst der FSFE, deren Live-Badge
    live_badge = "https://api.reuse.software/badge/github.com/mandariOSS/mandari"
    assert "reuse.yml" in workflows or live_badge in readme
    for name in workflows:
        assert (REPO / ".github" / "workflows" / name).is_file(), f"Badge zeigt auf fehlenden Workflow {name}"
    # Statische Badges dürfen keinen Zustand behaupten (nur die Lizenz ist eine feste Angabe)
    statisch = re.findall(r"img\.shields\.io/badge/([^\"?]+)", readme)
    assert all(badge.startswith("License-") for badge in statisch), statisch


def test_reuse_workflow_prueft_blockierend() -> None:
    workflow = yaml.safe_load((REPO / ".github" / "workflows" / "reuse.yml").read_text(encoding="utf-8"))
    schritte = workflow["jobs"]["reuse"]["steps"]
    lint = [s for s in schritte if "reuse lint" in s.get("run", "")]
    assert len(lint) == 1
    # Der Badge zeigt den Status dieses Workflows; mit continue-on-error wäre er immer grün
    assert not lint[0].get("continue-on-error") and not workflow["jobs"]["reuse"].get("continue-on-error")
    assert re.search(r"pip install reuse==\d", lint[0]["run"]), "reuse auf eine feste Version pinnen"


@pytest.mark.parametrize(
    ("pfad", "erwartet"),
    [
        ("README.md", {"verweise"}),
        ("docs/RELEASE_POLITIK.md", {"verweise"}),
        ("lychee.toml", {"qualitaet", "verweise", "test"}),
        (
            "mandari/apps/session/services/insight_service.py",
            {"qualitaet", "python", "test", "smoke", "oparl", "codeql_python"},
        ),
        # OParl-Ausgaben: externer Validator gegen die Testinstanz
        ("mandari/hub/api/serialization.py", {"qualitaet", "python", "test", "smoke", "oparl", "codeql_python"}),
        (
            "mandari/apps/session/api/oparl.py",
            {"qualitaet", "python", "test", "smoke", "oparl", "e2e", "codeql_python"},
        ),
        ("scripts/oparl_validator.py", {"qualitaet", "test", "oparl", "codeql_python"}),
        ("docs/OPARL_API.md", {"verweise"}),
        ("mandari/apps/session/tests/test_meetings.py", {"qualitaet", "python", "test", "codeql_python"}),
        ("ingestor/src/sync/orchestrator.py", {"qualitaet", "vertrag", "ingestor", "codeql_python"}),
        # Journal der Ereignistechnik auf der Seite des Ingestors: zusätzlich die Django-Tests (PostgreSQL)
        ("ingestor/src/storage/models.py", {"qualitaet", "vertrag", "ingestor", "journal", "codeql_python"}),
        ("ingestor/src/storage/events.py", {"qualitaet", "vertrag", "ingestor", "journal", "codeql_python"}),
        ("ingestor/src/storage/database.py", {"qualitaet", "vertrag", "ingestor", "codeql_python"}),
        ("ingestor/tests/test_loeschmarkierung.py", {"qualitaet", "ingestor", "codeql_python"}),
        # Ereignisverträge sind JSON: Sie lösen die Prüfung der Verträge aus (Issue #519), dazu die Befehlsparität
        # der Schnittstelle, weil im Register auch die Befehle stehen (Issue #1205)
        (
            "mandari/hub/contracts/schemas/ris.paper.changed/v1.json",
            {"qualitaet", "vertrag", "test", "smoke", "oparl", "schnittstelle"},
        ),
        # Eingecheckte OpenAPI-Beschreibung, Prüfskript und Liste ohne Scopes: Job "Schnittstelle" (Issue #1205)
        ("docs/schnittstelle/openapi.json", {"qualitaet", "test", "schnittstelle"}),
        ("scripts/check_schnittstelle.py", {"qualitaet", "test", "schnittstelle", "codeql_python"}),
        (
            "mandari/hub/api/openapi/operationen_ohne_scope.json",
            {"qualitaet", "test", "smoke", "oparl", "schnittstelle"},
        ),
        ("scripts/check_event_contracts.py", {"qualitaet", "vertrag", "test", "codeql_python"}),
        ("scripts/smoke_tombstones.py", {"qualitaet", "test", "smoke", "codeql_python"}),
        ("mandari/Dockerfile", {"qualitaet", "docker", "kubernetes"}),
        # Chart und Installer: statische Prüfung und Rauchtest mit k3d (Issue #963)
        ("deploy/kubernetes/helm/mandari/values.yaml", {"qualitaet", "test", "kubernetes", "kubernetes_rauchtest"}),
        ("install-k8s.sh", {"qualitaet", "test", "kubernetes", "kubernetes_rauchtest"}),
        # Installer und Caddyfile: frische Installation mit Compose (Issue #962)
        ("install.sh", {"qualitaet", "test", "compose_installation"}),
        # Backup-Stack: Rundlauf mit Zeitpunkt-Probe (Issue #1303)
        ("deploy/backup/scripts/mandari-backup.sh", {"qualitaet", "test", "sicherung"}),
        ("deploy/backup/Dockerfile", {"qualitaet", "kubernetes", "sicherung"}),
        # Migrationen und die Werkzeuge der Migrationstests lösen den Job "Migrationstests" aus (Issue #935)
        (
            "mandari/apps/tenants/migrations/0001_initial.py",
            {"qualitaet", "python", "test", "migrationen", "smoke", "codeql_python"},
        ),
        ("mandari/conftest.py", {"qualitaet", "python", "test", "migrationen", "smoke", "e2e", "codeql_python"}),
        # Holen, Prüfen und Einspielen der Datenbankvorlage, die auch die Migrationstests nehmen (Issue #1113)
        ("scripts/testdb_vorlage.py", {"qualitaet", "test", "migrationen", "codeql_python"}),
        ("scripts/ci_vorlage_holen.py", {"qualitaet", "test", "migrationen", "codeql_python"}),
        ("scripts/_smoke_db.py", {"qualitaet", "test", "migrationen", "smoke", "oparl", "codeql_python"}),
        # Auswahl der Migrationstests, alt oder neu (Issue #1113)
        ("scripts/ci_migrationsauswahl.py", {"qualitaet", "test", "migrationen", "codeql_python"}),
        (".github/workflows/pr-check.yml", {"sicherheitsnetz", "qualitaet", "test"}),
        # Lock-Datei der Django-Anwendung und ihr Export: Daraus installieren alle Jobs (Sicherheitsnetz); dazu
        # die SHACL-Prüfung der Datenkataloge, weil ein Update von rdflib die Serialisierung ändern kann
        ("mandari/uv.lock", {"sicherheitsnetz", "qualitaet", "test", "smoke", "oparl"}),
        ("scripts/export_requirements.sh", {"sicherheitsnetz", "qualitaet", "test", "audit"}),
        (
            "mandari/templates/work/base_work.html",
            {"qualitaet", "templates", "test", "smoke", "e2e", "codeql_js"},
        ),
        (
            "mandari/frontend/js/main.ts",
            {"qualitaet", "frontend", "test", "smoke", "e2e", "docker", "codeql_js"},
        ),
        # Views der Seiten, die E2E aufruft
        (
            "mandari/apps/work/meetings/views/prepare.py",
            {"qualitaet", "python", "test", "smoke", "e2e", "codeql_python"},
        ),
        (
            "mandari/apps/session/views/resolutions.py",
            {"qualitaet", "python", "test", "smoke", "e2e", "codeql_python"},
        ),
        (
            "mandari/insight_core/views/decisions.py",
            {"qualitaet", "python", "test", "smoke", "e2e", "codeql_python"},
        ),
        # Andere Views nicht: Die deckt E2E erst auf dev ab
        ("mandari/apps/session/views/voting.py", {"qualitaet", "python", "test", "smoke", "codeql_python"}),
    ],
)
def test_zuordnung_ausgewaehlter_dateien(pfad: str, erwartet: set[str]) -> None:
    assert _bereiche(pfad) == erwartet


def test_journal_des_ingestors_loest_die_django_tests_aus() -> None:
    """
    Der Ingestor schreibt ins Journal der Ereignistechnik. Ob seine INSERT-Anweisung zur Tabelle aus
    den Django-Migrationen passt (Trigger, Prüfbedingungen), prüft ein Test, der PostgreSQL braucht
    und deshalb nur im Job ``test`` läuft. Reine Ingestor-Änderungen lösen diesen Job sonst nicht aus.
    """
    bedingung = _jobs()["test"]["if"]
    assert "needs.changes.outputs.test == 'true'" in bedingung
    assert "needs.changes.outputs.journal == 'true'" in bedingung
    assert "||" in bedingung and "&&" not in bedingung
    # Der Job hat die Datenbank, und der Test steht dort, wo pytest ihn findet.
    assert "postgres" in _jobs()["test"]["services"]
    vertragstest = REPO / "mandari" / "insight_core" / "tests" / "test_schema_contract.py"
    assert "def test_ingestor_insert_gegen_das_journal_aus_den_migrationen" in vertragstest.read_text(encoding="utf-8")
    # Das Journal beschreibt der Ingestor in genau diesen Dateien.
    assert "class JournalEvent" in (REPO / "ingestor/src/storage/models.py").read_text(encoding="utf-8")
    assert "JournalEvent" in (REPO / "ingestor/src/storage/events.py").read_text(encoding="utf-8")


def _pfade_im_skript(quelltext: str) -> set[str]:
    """Repo-Pfade der Form ``ROOT / "a" / "b"`` (ROOT = ``Path(__file__).resolve().parent.parent``)."""
    zeichenketten = r"((?:\s*/\s*\"[^\"]+\")+)"

    def teile(kette: str) -> list[str]:
        return re.findall(r'"([^"]+)"', kette)

    basis: dict[str, list[str]] = {
        name: [] for name in re.findall(r"^(\w+) = Path\(__file__\)\.resolve\(\)\.parent\.parent$", quelltext, re.M)
    }
    for name, von, kette in re.findall(rf"^(\w+) = (\w+){zeichenketten}$", quelltext, re.M):
        if von in basis:
            basis[name] = basis[von] + teile(kette)
    pfade = set()
    for von, kette in re.findall(rf"\b(\w+){zeichenketten}", quelltext):
        if von in basis:
            pfade.add("/".join(basis[von] + teile(kette)))
    return pfade


def test_smoke_skripte_lesen_nur_dateien_aus_dem_smoke_bereich() -> None:
    # Ein Smoke-Skript, das etwa Ingestor-Quelltext liest, liefe bei einer reinen Ingestor-Änderung
    # nicht mit; die Regression fiele erst nach dem Merge auf. Solche Prüfungen gehören in die Tests
    # des jeweiligen Bereichs (so wie ingestor/tests/test_loeschmarkierung.py).
    skripte = [p for p in sorted((REPO / "scripts").glob("*.py")) if "smoke" in _bereiche(f"scripts/{p.name}")]
    assert len(skripte) > 50, "Smoke-Skripte nicht gefunden"
    ausserhalb = {
        f"{skript.name}: {pfad}"
        for skript in skripte
        for pfad in _pfade_im_skript(skript.read_text(encoding="utf-8"))
        if (REPO / pfad).is_file() and "smoke" not in _bereiche(pfad)
    }
    assert not ausserhalb, (
        f"Smoke-Skripte lesen Dateien, deren Änderung keinen Smoke-Lauf auslöst: {sorted(ausserhalb)}"
    )
