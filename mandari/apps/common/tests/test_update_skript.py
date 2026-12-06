# SPDX-License-Identifier: AGPL-3.0-or-later
"""
``update.sh``: Der Ingestor steht während aller Migrationen (wie ``deploy/scripts/deploy.sh``), die Worker
wechseln danach auf das neue Image (Issue #479).

Das Skript läuft gegen ein nachgebautes ``docker`` (protokolliert nur die Aufrufe), damit die CI
die Reihenfolge ohne Docker prüft: erst Worker anhalten, dann migrieren, Worker erst nach den
Post-Deploy-Migrationen mit neuem Image starten – und bei Abbruch trotzdem wieder starten.

Außerdem (Issue #698): Fehlt für die Zielversion ein Image, bricht das Skript ab, bevor es etwas verändert.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

SKRIPT = Path(__file__).resolve().parents[4] / "update.sh"

FAKE_DOCKER = """#!/usr/bin/env bash
echo "$*" >> "$DOCKER_LOG"
case "$1" in
  inspect)
    case "$2" in
      *Health*) if [ -n "${FAKE_UNHEALTHY:-}" ]; then echo unhealthy; else echo healthy; fi ;;
      *State.Status*) echo running ;;
      *Config.Image*) echo "ghcr.io/mandarioss/mandari:alt" ;;
    esac
    ;;
  manifest)
    # FAKE_FEHLT: Images, die es in der Registry nicht gibt (durch Leerzeichen getrennt)
    case " ${FAKE_FEHLT:-} " in
      *" $3 "*) echo "manifest unknown" >&2; exit 1 ;;
    esac
    ;;
  compose)
    if [ "$2" = config ] && [ "$3" = --services ]; then
      printf '%s\\n' ${FAKE_SERVICES:-postgres redis elasticsearch mandari website ingestor caddy}
      if [ -n "${FAKE_WEITERE_DIENSTE:-}" ]; then seq -f 'dienst-%g' 1 "$FAKE_WEITERE_DIENSTE"; fi
    fi
    if [ "$2" = config ] && [ "$3" = --images ]; then
      # Wie Compose: Infrastruktur-Images, Anwendungs-Images mit IMAGE_TAG (mandari zweimal: Worker)
      printf '%s\\n' postgres:16-alpine "ghcr.io/mandarioss/mandari:${IMAGE_TAG:-latest}" \\
        "ghcr.io/mandarioss/website:${IMAGE_TAG:-latest}" "ghcr.io/mandarioss/ingestor:${IMAGE_TAG:-latest}" \\
        "ghcr.io/mandarioss/mandari:${IMAGE_TAG:-latest}"
    fi
    if [ "$2" = pull ] && [ -n "${FAKE_PULL_SCHEITERT:-}" ]; then exit 1; fi
    # FAKE_STOP_FEHLER: mandari lässt sich nicht anhalten
    if [ "$2" = stop ] && [ -n "${FAKE_STOP_FEHLER:-}" ] && [ "${@: -1}" = mandari ]; then exit 1; fi
    # Rückfallprüfung wie in test_deploy_skript.py
    if [ "$2" = run ] && [[ "$*" == *"manage.py rueckfall_pruefen"* ]]; then
      echo "mit-image ${IMAGE_TAG:-} rueckfall_pruefen" >> "$DOCKER_LOG"
      if [ -n "${FAKE_RUECKFALL:-}" ]; then printf '%b\\n' "$FAKE_RUECKFALL"; exit "${FAKE_RUECKFALL_EXIT:-3}"; fi
    fi
    if [ "$2" = run ] && [[ "$*" == *"manage.py showmigrations"* ]]; then
      echo "mit-image ${IMAGE_TAG:-} showmigrations" >> "$DOCKER_LOG"
      if [ -n "${FAKE_ZIEL_MIGRATIONEN:-}" ]; then printf '%b\\n' "$FAKE_ZIEL_MIGRATIONEN"; fi
    fi
    if [ "$2" = run ] && [[ "$*" == *"UNBEKANNTE_MIGRATIONEN"* ]]; then
      echo "mit-image ${IMAGE_TAG:-} unbekannte-migrationen" >> "$DOCKER_LOG"
      if [ -n "${FAKE_UNBEKANNTE:-}" ]; then echo "UNBEKANNTE_MIGRATIONEN $FAKE_UNBEKANNTE"; fi
    fi
    ;;
  exec)
    # FAKE_DOCTOR_FEHLER: manage.py doctor meldet Fehler (Exit 1)
    case "$*" in *"manage.py doctor"*) if [ -n "${FAKE_DOCTOR_FEHLER:-}" ]; then echo "FEHLER  Mailversand" ; exit 1; fi ;; esac
    # FAKE_PRUEFUNG: Die Anwendungsprüfung (verify_deploy.py) scheitert
    case "$*" in *"verify_deploy.py"*) if [ -n "${FAKE_PRUEFUNG:-}" ]; then exit 1; fi ;; esac
    ;;
  rm)
    # FAKE_RM_FEHLT: Den Container gibt es nicht (wie Docker: Fehler)
    if [ -n "${FAKE_RM_FEHLT:-}" ]; then echo "Error response from daemon: No such container" >&2; exit 1; fi
    ;;
esac
exit 0
"""


def _bash() -> str | None:
    if os.name == "nt":
        # Git Bash; das bash.exe aus System32 wäre WSL
        kandidat = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Git" / "usr" / "bin" / "bash.exe"
        return str(kandidat) if kandidat.exists() else None
    return shutil.which("bash")


BASH = _bash()
pytestmark = pytest.mark.skipif(BASH is None, reason="bash nicht vorhanden")


@dataclass
class Lauf:
    rc: int
    aufrufe: list[str]
    ausgabe: str
    env: str


def _lauf(
    tmp_path: Path, *, env_zusatz: dict[str, str] | None = None, args: tuple[str, ...] = ()
) -> tuple[int, list[str]]:
    lauf = _lauf_voll(tmp_path, env_zusatz=env_zusatz, args=args)
    return lauf.rc, lauf.aufrufe


def _lauf_voll(
    tmp_path: Path,
    *,
    env_zusatz: dict[str, str] | None = None,
    args: tuple[str, ...] = (),
    anwendungspruefung: bool = False,
) -> Lauf:
    arbeit = tmp_path / "mandari"
    arbeit.mkdir()
    if anwendungspruefung:
        # update.sh prüft die Anwendung nur, wenn deploy/scripts/verify_deploy.py daneben liegt
        (arbeit / "deploy" / "scripts").mkdir(parents=True)
        (arbeit / "deploy" / "scripts" / "verify_deploy.py").write_text("# Platzhalter\n", encoding="utf-8")
    # LF erzwingen (Checkout unter Windows kann CRLF liefern)
    (arbeit / "update.sh").write_bytes(SKRIPT.read_bytes().replace(b"\r\n", b"\n"))
    (arbeit / ".env").write_text("IMAGE_TAG=v1.0.0\nDOMAIN=localhost\n", encoding="utf-8")
    (arbeit / ".env.pre-update").write_text("IMAGE_TAG=v0.9.0\nDOMAIN=localhost\n", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_bytes(FAKE_DOCKER.encode())
    docker.chmod(0o755)
    log = tmp_path / "docker.log"
    log.touch()

    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"WORKER_SERVICES", "COMPOSE_PROJECT_NAME", "IMAGE_TAG", "RUECKFALL_TROTZDEM"}
        and not k.startswith("FAKE_")
    }
    env.update({"PATH": f"{bin_dir}{os.pathsep}{env['PATH']}", "DOCKER_LOG": str(log), **(env_zusatz or {})})
    assert BASH is not None
    ergebnis = subprocess.run(  # noqa: S603 — fester Aufruf im Test
        [BASH, "update.sh", *(args or ("--tag", "v1.1.0", "--no-backup", "--no-cleanup"))],
        cwd=arbeit,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    return Lauf(
        rc=ergebnis.returncode,
        aufrufe=log.read_text(encoding="utf-8").splitlines(),
        ausgabe=ergebnis.stdout + ergebnis.stderr,
        env=(arbeit / ".env").read_text(encoding="utf-8"),
    )


def _index(zeilen: list[str], teil: str) -> int:
    treffer = [i for i, zeile in enumerate(zeilen) if teil in zeile]
    assert treffer, f"Aufruf fehlt: {teil}\n" + "\n".join(zeilen)
    return treffer[0]


def test_ingestor_steht_waehrend_aller_migrationen(tmp_path: Path) -> None:
    rc, aufrufe = _lauf(tmp_path)

    assert rc == 0, "\n".join(aufrufe)
    angehalten = _index(aufrufe, "compose stop ingestor")
    vor_migration = _index(aufrufe, "manage.py safemigrate")
    nach_migration = _index(aufrufe, "exec mandari python manage.py migrate --noinput")
    gestartet = _index(aufrufe, "compose up -d --no-deps ingestor")
    assert angehalten < vor_migration < nach_migration < gestartet
    assert sum("compose up -d --no-deps ingestor" in z for z in aufrufe) == 1


def test_worker_aus_env_nur_wenn_definiert(tmp_path: Path) -> None:
    rc, aufrufe = _lauf(tmp_path, env_zusatz={"WORKER_SERVICES": "ingestor ocr-worker"})

    assert rc == 0, "\n".join(aufrufe)
    # ocr-worker ist in dieser Installation nicht definiert und wird übersprungen
    assert _index(aufrufe, "compose stop ingestor") < _index(aufrufe, "manage.py safemigrate")
    assert not any("ocr-worker" in z for z in aufrufe)
    assert _index(aufrufe, "exec mandari python manage.py migrate --noinput") < _index(
        aufrufe, "compose up -d --no-deps ingestor"
    )


def test_abbruch_startet_worker_wieder(tmp_path: Path) -> None:
    """Scheitert das Umschalten, rollt das Skript zurück, bricht ab – und startet den Ingestor wieder."""
    rc, aufrufe = _lauf(tmp_path, env_zusatz={"FAKE_UNHEALTHY": "1"})

    assert rc != 0
    assert _index(aufrufe, "compose stop ingestor") < _index(aufrufe, "compose up -d --no-deps ingestor")
    assert not any("exec mandari python manage.py migrate --noinput" in z for z in aufrufe)


def test_worker_werden_auch_bei_langer_dienstliste_erkannt(tmp_path: Path) -> None:
    """
    Die Dienstliste ist größer als der Pipe-Puffer, die Worker stehen vorn: Endete die Suche beim ersten
    Treffer (``grep -q``), bekäme der Schreiber „Broken pipe“ und unter ``pipefail`` gälte der Dienst als
    nicht definiert – er liefe während der Migrationen weiter (Issue #695). Bei kurzer Liste hing das vom
    Zeitverhalten ab; so tritt es unter Linux verlässlich auf.
    """
    rc, aufrufe = _lauf(tmp_path, env_zusatz={"FAKE_WEITERE_DIENSTE": "20000"})

    assert rc == 0, "\n".join(aufrufe[:40])
    assert _index(aufrufe, "compose stop ingestor") < _index(aufrufe, "manage.py safemigrate")
    assert _index(aufrufe, "exec mandari python manage.py migrate --noinput") < _index(
        aufrufe, "compose up -d --no-deps ingestor"
    )


def test_worker_wechselt_auch_ohne_eintrag_in_worker_services(tmp_path: Path) -> None:
    """Eigenes WORKER_SERVICES ohne Worker: Er läuft weiter und wechselt nach den Migrationen."""
    rc, aufrufe = _lauf(tmp_path, env_zusatz={"WORKER_SERVICES": "ingestor", "FAKE_SERVICES": MIT_WORKER})

    assert rc == 0, "\n".join(aufrufe)
    assert not any("stop" in z and "worker" in z.split() for z in aufrufe)
    assert _index(aufrufe, "manage.py safemigrate") < _index(aufrufe, "compose up -d --no-deps worker")


def test_alter_orchestrator_wird_vor_der_post_deploy_migration_entfernt(tmp_path: Path) -> None:
    """``common.0016`` löscht die Tabellen der früheren Protokollierung; ihr Orchestrator darf dann nicht mehr laufen."""
    rc, aufrufe = _lauf(tmp_path)

    assert rc == 0, "\n".join(aufrufe)
    assert _index(aufrufe, "rm -f mandari-minutes-orchestrator") < _index(
        aufrufe, "exec mandari python manage.py migrate --noinput"
    )


def test_fehlender_orchestrator_ist_kein_fehler(tmp_path: Path) -> None:
    rc, aufrufe = _lauf(tmp_path, env_zusatz={"FAKE_RM_FEHLT": "1", "COMPOSE_PROJECT_NAME": "rat"})

    assert rc == 0, "\n".join(aufrufe)
    assert _index(aufrufe, "rm -f rat-minutes-orchestrator") < _index(
        aufrufe, "exec rat python manage.py migrate --noinput"
    )


def test_rueckfall_setzt_auch_den_ingestor_zurueck(tmp_path: Path) -> None:
    rc, aufrufe = _lauf(tmp_path, args=("--rollback",))

    assert rc == 0, "\n".join(aufrufe)
    assert any("compose up -d --no-deps ingestor" in z for z in aufrufe), "\n".join(aufrufe)


def test_images_der_zielversion_werden_vor_dem_herunterladen_geprueft(tmp_path: Path) -> None:
    rc, aufrufe = _lauf(tmp_path)

    assert rc == 0, "\n".join(aufrufe)
    for image in ("mandari", "ingestor", "website"):
        assert _index(aufrufe, f"manifest inspect ghcr.io/mandarioss/{image}:v1.1.0") < _index(aufrufe, "compose pull")
    assert not any("postgres:16-alpine" in z for z in aufrufe), "nur Anwendungs-Images mit dem Ziel-Tag"


def test_fehlendes_image_bricht_ab_bevor_etwas_veraendert_wird(tmp_path: Path) -> None:
    """Früher stand die neue Version schon in der .env, wenn ``docker compose pull`` am fehlenden Image scheiterte."""
    lauf = _lauf_voll(tmp_path, env_zusatz={"FAKE_FEHLT": "ghcr.io/mandarioss/website:v1.1.0"})

    assert lauf.rc != 0
    assert "IMAGE_TAG=v1.0.0" in lauf.env, "die .env bleibt unverändert"
    assert "website:v1.1.0" in lauf.ausgabe and "fehlt" in lauf.ausgabe, lauf.ausgabe
    assert "v0.11.0" in lauf.ausgabe and "/releases" in lauf.ausgabe, "die Meldung nennt gültige Werte"
    assert "nichts verändert" in lauf.ausgabe, lauf.ausgabe
    assert not any(teil in z for z in lauf.aufrufe for teil in ("compose pull", "compose stop", "safemigrate"))


def test_dry_run_meldet_fehlendes_image(tmp_path: Path) -> None:
    lauf = _lauf_voll(
        tmp_path, env_zusatz={"FAKE_FEHLT": "ghcr.io/mandarioss/website:v1.1.0"}, args=("--dry-run", "--tag", "v1.1.0")
    )

    assert lauf.rc != 0
    assert "website:v1.1.0" in lauf.ausgabe and "fehlt" in lauf.ausgabe, lauf.ausgabe
    assert "IMAGE_TAG=v1.0.0" in lauf.env


def test_scheitert_das_herunterladen_kommt_die_alte_env_zurueck(tmp_path: Path) -> None:
    lauf = _lauf_voll(tmp_path, env_zusatz={"FAKE_PULL_SCHEITERT": "1"})

    assert lauf.rc != 0
    assert "IMAGE_TAG=v1.0.0" in lauf.env, lauf.env
    assert "nichts umgeschaltet" in lauf.ausgabe, lauf.ausgabe
    assert not any(teil in z for z in lauf.aufrufe for teil in ("compose stop", "safemigrate"))


MIT_WORKER = "postgres redis elasticsearch mandari website ingestor caddy worker"


def test_worker_steht_waehrend_der_migrationen_und_startet_vor_der_anwendung(tmp_path: Path) -> None:
    """Issue #509: Migration → Worker → Web; der Worker steht wie die übrigen während der Migrationen."""
    rc, aufrufe = _lauf(tmp_path, env_zusatz={"FAKE_SERVICES": MIT_WORKER})

    assert rc == 0, "\n".join(aufrufe)
    angehalten = _index(aufrufe, "compose stop ingestor worker")
    migration = _index(aufrufe, "manage.py safemigrate")
    worker = _index(aufrufe, "compose up -d --no-deps worker")
    anwendung = _index(aufrufe, "compose up -d --no-deps mandari")
    assert angehalten < migration < worker < anwendung
    assert any("inspect" in z and "mandari-worker" in z for z in aufrufe), "Verifikation prüft den Worker"


MIT_HEAVY = f"{MIT_WORKER} worker-heavy"


def test_worker_fuer_texterkennung_wie_der_worker(tmp_path: Path) -> None:
    """worker-heavy steht während der Migrationen, startet vor der Anwendung und wird geprüft."""
    rc, aufrufe = _lauf(tmp_path, env_zusatz={"FAKE_SERVICES": MIT_HEAVY})

    assert rc == 0, "\n".join(aufrufe)
    angehalten = _index(aufrufe, "compose stop ingestor worker worker-heavy")
    migration = _index(aufrufe, "manage.py safemigrate")
    ocr = _index(aufrufe, "compose up -d --no-deps worker-heavy")
    anwendung = _index(aufrufe, "compose up -d --no-deps mandari")
    assert angehalten < migration < ocr < anwendung
    assert any("inspect" in z and "mandari-worker-heavy" in z for z in aufrufe), "Verifikation prüft ihn"


def test_ohne_worker_dienst_kein_vorstart(tmp_path: Path) -> None:
    rc, aufrufe = _lauf(tmp_path)

    assert rc == 0, "\n".join(aufrufe)
    assert not any("worker" in z.split() for z in aufrufe if "compose" in z)
    assert not any("mandari-worker" in z for z in aufrufe)


def test_abbruch_setzt_den_vorgestarteten_worker_mit_zurueck(tmp_path: Path) -> None:
    """Scheitert das Umschalten, startet der trap den Worker mit der zurückgesetzten .env neu."""
    rc, aufrufe = _lauf(tmp_path, env_zusatz={"FAKE_SERVICES": MIT_WORKER, "FAKE_UNHEALTHY": "1"})

    assert rc != 0
    vorstart = _index(aufrufe, "compose up -d --no-deps worker")
    neustarts = [i for i, z in enumerate(aufrufe) if "compose up -d --no-deps" in z and z.endswith(" worker")]
    assert neustarts[-1] > vorstart, "\n".join(aufrufe)
    assert "ingestor worker" in aufrufe[neustarts[-1]]


def test_rueckfall_setzt_auch_den_worker_zurueck(tmp_path: Path) -> None:
    rc, aufrufe = _lauf(tmp_path, args=("--rollback",), env_zusatz={"FAKE_SERVICES": MIT_WORKER})

    assert rc == 0, "\n".join(aufrufe)
    assert any("compose up -d --no-deps ingestor worker" in z for z in aufrufe)


MIT_WEB_PUBLIC = "postgres redis elasticsearch mandari website ingestor caddy web-public"


def test_prozessrolle_web_public_tauscht_nach_der_anwendung(tmp_path: Path) -> None:
    """Issue #1593: web-public (Profil aktiv) wechselt nach der geprüften Anwendung das Image, ohne Profil nie."""
    rc, aufrufe = _lauf(tmp_path, env_zusatz={"FAKE_SERVICES": MIT_WEB_PUBLIC})

    assert rc == 0, "\n".join(aufrufe)
    anwendung = _index(aufrufe, "compose up -d --no-deps mandari")
    portal = _index(aufrufe, "compose up -d --no-deps web-public")
    website = _index(aufrufe, "compose up -d --no-deps website")
    assert anwendung < portal < website
    assert any("inspect" in z and "mandari-web-public" in z for z in aufrufe), "wartet auf seine Gesundheit"

    (tmp_path / "ohne").mkdir()
    rc, aufrufe = _lauf(tmp_path / "ohne")
    assert rc == 0
    assert not any("web-public" in z for z in aufrufe)


def test_rueckfall_setzt_auch_web_public_zurueck(tmp_path: Path) -> None:
    rc, aufrufe = _lauf(tmp_path, args=("--rollback",), env_zusatz={"FAKE_SERVICES": MIT_WEB_PUBLIC})

    assert rc == 0, "\n".join(aufrufe)
    assert _index(aufrufe, "compose up -d --no-deps mandari") < _index(aufrufe, "compose up -d --no-deps web-public")


def test_scheitert_die_anwendung_bleibt_web_public_unberuehrt(tmp_path: Path) -> None:
    """Wird mandari nicht gesund, bricht das Update ab, bevor web-public das neue Image bekommt."""
    rc, aufrufe = _lauf(tmp_path, env_zusatz={"FAKE_SERVICES": MIT_WEB_PUBLIC, "FAKE_UNHEALTHY": "1"})

    assert rc != 0
    assert not any("up -d --no-deps web-public" in z for z in aufrufe), "\n".join(aufrufe)


# --- Hinweis auf Zeilen der .env, die nach dem Update gelten (Issue #962) -----------------------------------------

FAKE_DOCKER_UMGEBUNG = """#!/usr/bin/env bash
# docker inspect --format '{{range .Config.Env}}…' <container>: Umgebung des laufenden Containers
printf '%s\\n' SECRET_KEY=geheim DEBUG=false TASKS_BACKEND=journal ALLOWED_HOSTS=ris.example.net
"""

ENV_VOR_DEM_UPDATE = """SECRET_KEY=geheim
TASKS_BACKEND='journal'
POSTGRES_PASSWORD=pw
DEBUG=true
DOMAIN=ris.example.net
ADMIN_ALLOWED_NETWORKS=10.0.0.0/24
EMAIL_HOST=smtp.example.net
ALLOWED_HOSTS=portal.example.net
DATABASE_URL=postgresql://${POSTGRES_USER}:x@localhost/mandari
"""


def _funktion(name: str) -> str:
    """Quelltext einer Shell-Funktion aus ``update.sh`` (bis zur schließenden Klammer am Zeilenanfang)."""
    text = SKRIPT.read_text(encoding="utf-8").replace("\r\n", "\n")
    treffer = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.MULTILINE | re.DOTALL)
    assert treffer is not None, f"{name} fehlt in update.sh"
    return treffer.group(0)


def _hinweis(tmp_path: Path, env_datei: str, docker: str) -> subprocess.CompletedProcess[str]:
    assert BASH is not None
    (tmp_path / ".env").write_text(env_datei, encoding="utf-8")
    skript = tmp_path / "pruefung.sh"
    kopf = f'set -euo pipefail\n{docker}\nAPP_CONTAINER=mandari\nwarn() {{ echo "$1"; }}\n'
    skript.write_bytes(f"{kopf}{_funktion('warn_newly_effective_env')}warn_newly_effective_env\necho fertig\n".encode())
    return subprocess.run(  # noqa: S603 — fester Aufruf im Test
        [BASH, str(skript)], cwd=tmp_path, capture_output=True, text=True, timeout=60, check=False
    )


def test_hinweis_auf_zeilen_die_nach_dem_update_gelten(tmp_path: Path) -> None:
    """Bisher wirkungslose Zeilen (ADMIN_ALLOWED_NETWORKS, EMAIL_*, fest überschriebene Hosts) nennt update.sh vorab."""
    fake = tmp_path / "fake-docker"
    fake.write_bytes(FAKE_DOCKER_UMGEBUNG.encode())
    fake.chmod(0o755)

    ergebnis = _hinweis(tmp_path, ENV_VOR_DEM_UPDATE, f'docker() {{ "{fake.as_posix()}" "$@"; }}')

    assert ergebnis.returncode == 0, ergebnis.stderr
    assert ergebnis.stdout.rstrip().endswith("fertig")
    genannt = set(next(z for z in ergebnis.stdout.splitlines() if z.startswith(" ")).split())
    assert genannt == {"ADMIN_ALLOWED_NETWORKS", "EMAIL_HOST", "ALLOWED_HOSTS"}, ergebnis.stdout


def test_ohne_laufende_anwendung_kein_hinweis(tmp_path: Path) -> None:
    ergebnis = _hinweis(tmp_path, ENV_VOR_DEM_UPDATE, "docker() { return 1; }")

    assert ergebnis.returncode == 0, ergebnis.stderr
    assert ergebnis.stdout.strip() == "fertig"


@pytest.mark.parametrize("doctor_fehler", [False, True])
def test_doctor_am_ende_ein_fehler_kippt_das_update_nicht(tmp_path: Path, doctor_fehler: bool) -> None:
    """Issue #964: Nach der Verifikation prüft manage.py doctor Konfiguration und Integrationen samt .env-Abgleich."""
    lauf = _lauf_voll(tmp_path, env_zusatz={"FAKE_DOCTOR_FEHLER": "1"} if doctor_fehler else {})

    assert lauf.rc == 0, lauf.ausgabe
    doctor = _index(lauf.aufrufe, "manage.py doctor")
    assert "--env-datei -" in lauf.aufrufe[doctor] and lauf.aufrufe[doctor].startswith("exec -i ")
    assert doctor > _index(lauf.aufrufe, "migrate --noinput")
    assert ("doctor meldet Fehler" in lauf.ausgabe) is doctor_fehler


# --- Rückfall gesperrt, wenn das Ziel vorhandene Daten falsch läse (Befund 4815796786 in #1807) --------------------

BRAUCHT = "BRAUCHT work 0120_freigabe_personen_koalitionen\\n  3× persönliche Freigabe(n)"
KENNT = "work\\n [X] 0120_freigabe_personen_koalitionen"


def _gestartet(aufrufe: list[str]) -> list[int]:
    return [i for i, z in enumerate(aufrufe) if z.endswith("compose up -d --no-deps mandari")]


def _angehalten(aufrufe: list[str]) -> list[int]:
    return [i for i, z in enumerate(aufrufe) if z.endswith("compose stop mandari")]


@pytest.mark.parametrize("ausloeser", ["FAKE_UNHEALTHY", "FAKE_PRUEFUNG"])
def test_kein_automatischer_rueckfall_auf_ein_image_das_daten_falsch_liest(tmp_path: Path, ausloeser: str) -> None:
    """
    Persönliche Freigaben (#582): Das vorherige Image startet nicht, die neue Version bleibt, Abbruch mit Fehler –
    ob mandari nach dem Tausch ungesund ist oder die Anwendungsprüfung scheitert. Geprüft wird bei angehaltener
    Anwendung (während der Prüfung entsteht nichts Neues); danach startet sie wieder mit der neuen Version.
    """
    lauf = _lauf_voll(tmp_path, env_zusatz={ausloeser: "1", "FAKE_RUECKFALL": BRAUCHT}, anwendungspruefung=True)

    assert lauf.rc != 0
    assert "IMAGE_TAG=v1.1.0" in lauf.env, "die neue Version bleibt"
    assert "gesperrt" in lauf.ausgabe
    pruefung = _index(lauf.aufrufe, "mit-image v1.1.0 rueckfall_pruefen")
    assert _angehalten(lauf.aufrufe)[0] < pruefung < _index(lauf.aufrufe, "mit-image v1.0.0 showmigrations")
    assert len(_gestartet(lauf.aufrufe)) == 2, "Tausch auf die neue Version, nach der Prüfung wieder gestartet"
    assert _gestartet(lauf.aufrufe)[-1] > pruefung


def test_automatischer_rueckfall_wenn_das_vorherige_image_die_migration_kennt(tmp_path: Path) -> None:
    lauf = _lauf_voll(
        tmp_path, env_zusatz={"FAKE_UNHEALTHY": "1", "FAKE_RUECKFALL": BRAUCHT, "FAKE_ZIEL_MIGRATIONEN": KENNT}
    )

    assert lauf.rc != 0
    assert "IMAGE_TAG=v1.0.0" in lauf.env
    assert len(_gestartet(lauf.aufrufe)) == 2
    assert _angehalten(lauf.aufrufe)[0] < _index(lauf.aufrufe, "mit-image v1.0.0 showmigrations")
    assert _index(lauf.aufrufe, "mit-image v1.0.0 showmigrations") < _gestartet(lauf.aufrufe)[-1]


@pytest.mark.parametrize(
    ("ausgabe_pruefung", "exit_pruefung", "unbekannte", "erlaubt"),
    [
        ("Unknown command: 'rueckfall_pruefen'", "1", "", True),
        ("django.db.utils.OperationalError: connection refused", "1", "0", True),
        ("django.db.utils.OperationalError: connection refused", "1", "2", False),
        ("django.db.utils.OperationalError: connection refused", "1", "", False),
        ("irgendetwas", "3", "0", False),
    ],
)
def test_rueckfallpruefung_ohne_ergebnis(
    tmp_path: Path, ausgabe_pruefung: str, exit_pruefung: str, unbekannte: str, erlaubt: bool
) -> None:
    """Wie in ``test_deploy_skript.py``: nicht prüfbar nur, wenn das Ziel jede eingespielte Migration kennt."""
    zusatz = {"FAKE_UNHEALTHY": "1", "FAKE_RUECKFALL": ausgabe_pruefung, "FAKE_RUECKFALL_EXIT": exit_pruefung}
    if unbekannte:
        zusatz["FAKE_UNBEKANNTE"] = unbekannte
    lauf = _lauf_voll(tmp_path, env_zusatz=zusatz)

    assert lauf.rc != 0
    assert ("IMAGE_TAG=v1.0.0" if erlaubt else "IMAGE_TAG=v1.1.0") in lauf.env, lauf.ausgabe


@pytest.mark.parametrize(("unbekannte", "erlaubt"), [("0", True), ("2", False), ("", False)])
def test_rueckfall_wenn_sich_mandari_nicht_anhalten_laesst(tmp_path: Path, unbekannte: str, erlaubt: bool) -> None:
    """Wie in ``test_deploy_skript.py``: Läuft mandari weiter, nur zurück, wenn das Ziel jede Migration kennt."""
    zusatz = {"FAKE_UNHEALTHY": "1", "FAKE_STOP_FEHLER": "1", "FAKE_RUECKFALL": BRAUCHT}
    if unbekannte:
        zusatz["FAKE_UNBEKANNTE"] = unbekannte
    lauf = _lauf_voll(tmp_path, env_zusatz=zusatz)

    assert lauf.rc != 0
    assert "nicht anhalten" in lauf.ausgabe
    pruefung = _index(lauf.aufrufe, "mit-image v1.0.0 unbekannte-migrationen")
    assert not any("rueckfall_pruefen" in z for z in lauf.aufrufe)
    assert ("IMAGE_TAG=v1.0.0" if erlaubt else "IMAGE_TAG=v1.1.0") in lauf.env, lauf.ausgabe
    if not erlaubt:
        assert _gestartet(lauf.aufrufe)[-1] > pruefung, "die neue Version läuft wieder"


def test_manueller_rueckfall_wenn_sich_mandari_nicht_anhalten_laesst(tmp_path: Path) -> None:
    lauf = _lauf_voll(tmp_path, args=("--rollback",), env_zusatz={"FAKE_STOP_FEHLER": "1", "FAKE_UNBEKANNTE": "2"})
    assert lauf.rc != 0
    assert "IMAGE_TAG=v1.0.0" in lauf.env, "bleibt"
    pruefung = _index(lauf.aufrufe, "mit-image v0.9.0 unbekannte-migrationen")
    assert _gestartet(lauf.aufrufe) and _gestartet(lauf.aufrufe)[-1] > pruefung, "läuft wieder"

    (tmp_path / "frei").mkdir()
    lauf = _lauf_voll(
        tmp_path / "frei", args=("--rollback",), env_zusatz={"FAKE_STOP_FEHLER": "1", "FAKE_UNBEKANNTE": "0"}
    )
    assert lauf.rc == 0, lauf.ausgabe
    assert "IMAGE_TAG=v0.9.0" in lauf.env


def test_manueller_rueckfall_gesperrt_mit_bewusster_uebersteuerung(tmp_path: Path) -> None:
    lauf = _lauf_voll(tmp_path, args=("--rollback",), env_zusatz={"FAKE_RUECKFALL": BRAUCHT})
    assert lauf.rc != 0
    assert "IMAGE_TAG=v1.0.0" in lauf.env, "bleibt"
    assert "RUECKFALL_TROTZDEM=1" in lauf.ausgabe
    pruefung = _index(lauf.aufrufe, "mit-image v1.0.0 rueckfall_pruefen")
    assert _angehalten(lauf.aufrufe)[0] < pruefung < _index(lauf.aufrufe, "mit-image v0.9.0 showmigrations")
    assert _gestartet(lauf.aufrufe) and _gestartet(lauf.aufrufe)[-1] > pruefung, "läuft wieder"

    (tmp_path / "trotzdem").mkdir()
    lauf = _lauf_voll(
        tmp_path / "trotzdem", args=("--rollback",), env_zusatz={"FAKE_RUECKFALL": BRAUCHT, "RUECKFALL_TROTZDEM": "1"}
    )
    assert lauf.rc == 0, lauf.ausgabe
    assert "IMAGE_TAG=v0.9.0" in lauf.env
    assert not any("rueckfall_pruefen" in z for z in lauf.aufrufe)
