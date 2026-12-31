# SPDX-License-Identifier: AGPL-3.0-or-later
"""
``deploy/scripts/deploy.sh``: Nach dem Umschalten prüft das Skript neben den Seiten auch die Worker.

Ein Ingestor-Image, das beim Start mit einem Importfehler abbricht, fiel der reinen Seitenprüfung nicht
auf. Jetzt gilt: Jede Beendigung eines Worker-Containers mit Exit-Code ungleich 0 im Prüffenster führt
zum Rückfall wie eine fehlgeschlagene Seitenprüfung. Exit 0 ist planmäßig (die Worker enden nach jedem
Durchlauf und werden neu gestartet).

Nach bestandener Prüfung spielt das Skript die Migrationen ein, die ``safemigrate`` zurückgehalten hat
(``Safe.after_deploy`` und alles, was davon abhängt), und prüft, dass keine offen bleibt. Ohne diesen Schritt
fehlten in 0.14 die Spalten aus ``common.0017`` (Betriebskalender Nr. 508).

Das Skript läuft gegen ein nachgebautes ``docker`` (protokolliert die Aufrufe, liefert vorgegebene
Ereignisse und Zustände), damit die CI den Ablauf ohne Docker prüft.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SKRIPT = Path(__file__).resolve().parents[4] / "deploy" / "scripts" / "deploy.sh"

FAKE_DOCKER = """#!/usr/bin/env bash
echo "$*" >> "$DOCKER_LOG"
case "$1" in
  compose)
    shift
    while [ "$1" = "-f" ]; do shift 2; done
    case "$1" in
      ps)
        dienst="${@: -1}"
        if [ "$dienst" = mandari ]; then echo app-id
        elif [ -z "${FAKE_OHNE_WORKER:-}" ]; then echo "id-$dienst"
        fi
        ;;
      exec)
        [ "$3" = postgres ] && echo DUMP
        ;;
      config)
        [ "$2" = --services ] && printf '%s\\n' ${FAKE_SERVICES:-mandari ingestor postgres}
        ;;
      stop)
        # FAKE_STOP_FEHLER: Die Anwendung lässt sich nicht anhalten
        if [ -n "${FAKE_STOP_FEHLER:-}" ] && [ "${@: -1}" = mandari ]; then exit 1; fi
        ;;
      run)
        if [ -n "${FAKE_MIGRATE_FEHLER:-}" ] && [[ "$*" == *"manage.py migrate --noinput"* ]]; then exit 1; fi
        if [ -n "${FAKE_SAFEMIGRATE_FEHLER:-}" ] && [[ "$*" == *"manage.py safemigrate"* ]]; then exit 1; fi
        # Rückfallprüfung: FAKE_RUECKFALL ist die Ausgabe des laufenden Images (Exit FAKE_RUECKFALL_EXIT, Vorgabe 3),
        # FAKE_ZIEL_MIGRATIONEN die von showmigrations im Ziel-Image
        if [[ "$*" == *"manage.py rueckfall_pruefen"* ]]; then
          echo "mit-image ${IMAGE_TAG:-} rueckfall_pruefen" >> "$DOCKER_LOG"
          if [ -n "${FAKE_RUECKFALL:-}" ]; then printf '%b\\n' "$FAKE_RUECKFALL"; exit "${FAKE_RUECKFALL_EXIT:-3}"; fi
        fi
        if [[ "$*" == *"manage.py showmigrations"* ]]; then
          echo "mit-image ${IMAGE_TAG:-} showmigrations" >> "$DOCKER_LOG"
          if [ -n "${FAKE_ZIEL_MIGRATIONEN:-}" ]; then printf '%b\\n' "$FAKE_ZIEL_MIGRATIONEN"; fi
        fi
        # Ersatzprüfung im Ziel-Image (manage.py shell): FAKE_UNBEKANNTE eingespielte Migrationen, die es nicht kennt
        if [[ "$*" == *"UNBEKANNTE_MIGRATIONEN"* ]]; then
          echo "mit-image ${IMAGE_TAG:-} unbekannte-migrationen" >> "$DOCKER_LOG"
          if [ -n "${FAKE_UNBEKANNTE:-}" ]; then echo "UNBEKANNTE_MIGRATIONEN $FAKE_UNBEKANNTE"; fi
        fi
        ;;
    esac
    ;;
  exec)
    if [[ "$*" == *verify_deploy* ]]; then
      if [ -n "${FAKE_SEITEN_FEHLER:-}" ]; then echo "ERGEBNIS: 1 Prüfung(en) fehlgeschlagen"
      else echo "ERGEBNIS: alle Prüfungen bestanden"
      fi
    fi
    ;;
  events)
    if [ -n "${FAKE_EVENTS:-}" ]; then printf '%b\\n' "$FAKE_EVENTS"; fi
    ;;
  inspect)
    if [[ "$*" == *Health* ]]; then
      # Healthcheck-Zustand; leer = Container ohne Healthcheck
      echo "${FAKE_HEALTH:-}"
    else
      echo "/worker-1 ${FAKE_STATUS:-running} ${FAKE_EXIT:-0} ${FAKE_RESTARTS:-3}"
    fi
    ;;
esac
exit 0
"""


def _sh() -> str | None:
    if os.name == "nt":
        # Git Bash; das bash.exe aus System32 wäre WSL
        kandidat = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Git" / "usr" / "bin" / "sh.exe"
        return str(kandidat) if kandidat.exists() else None
    # Auf dem Server läuft das Skript mit sh (dash), also auch hier
    return shutil.which("sh")


SH = _sh()
pytestmark = pytest.mark.skipif(SH is None, reason="sh nicht vorhanden")


def _lauf(tmp_path: Path, *args: str, vorhanden: bool = False, **fake: str) -> tuple[int, str, list[str], Path]:
    arbeit = tmp_path / "mandari"
    arbeit.mkdir(exist_ok=vorhanden)
    skript = tmp_path / "deploy.sh"
    # LF erzwingen (Checkout unter Windows kann CRLF liefern)
    skript.write_bytes(SKRIPT.read_bytes().replace(b"\r\n", b"\n"))
    # deploy.sh gibt das Prüfskript neben sich über die Standardeingabe in den Container
    (tmp_path / "verify_deploy.py").write_text("# Platzhalter\n", encoding="utf-8")
    (arbeit / ".env").write_text("IMAGE_TAG=dev-alt\n", encoding="utf-8")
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
        if not k.startswith(("WORKER_", "VERIFY_", "NOTIFY_", "FAKE_", "MIGRATE_", "RUECKFALL_"))
    }
    env.update(
        {
            "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
            "DOCKER_LOG": str(log),
            "MANDARI_DIR": str(arbeit),
            "WORKER_SERVICES": "ingestor ocr-worker",
            "WORKER_CHECK_SECONDS": "1",
            "MIGRATE_RETRY_SECONDS": "0",
        }
    )
    env.update(fake)
    assert SH is not None
    ergebnis = subprocess.run(  # noqa: S603 — fester Aufruf im Test
        [SH, "../deploy.sh", *args],
        cwd=arbeit,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
        # Wie ein Konto mit der üblichen Vorgabe (nur POSIX): Das Skript muss seine Dateien selbst schließen
        umask=-1 if os.name == "nt" else 0o022,
    )
    ausgabe = ergebnis.stdout + ergebnis.stderr
    return ergebnis.returncode, ausgabe, log.read_text(encoding="utf-8").splitlines(), arbeit


def _tag(arbeit: Path) -> str:
    return (arbeit / ".env").read_text(encoding="utf-8").strip().removeprefix("IMAGE_TAG=")


def _deploy_log(arbeit: Path) -> str:
    return (arbeit / "deploy-log.tsv").read_text(encoding="utf-8")


def test_worker_mit_exit_0_sind_kein_fehler(tmp_path: Path) -> None:
    rc, ausgabe, aufrufe, arbeit = _lauf(
        tmp_path, "apply", "dev-neu", FAKE_EVENTS="worker-1 0\\nworker-1 0\\nworker-2 0"
    )

    assert rc == 0, ausgabe
    assert _tag(arbeit) == "dev-neu"
    assert "\tok\t" in _deploy_log(arbeit)
    assert "planmaessig" in ausgabe
    # Beobachtet werden genau die Worker-Container, nur Beendigungen
    events = next(z for z in aufrufe if z.startswith("events"))
    assert "--filter event=die" in events
    assert "--filter container=id-ingestor" in events
    assert "--filter container=id-ocr-worker" in events
    assert "--since" in events


def test_worker_mit_exit_ungleich_0_fuehrt_zum_rueckfall(tmp_path: Path) -> None:
    """Beispiel: Image bricht beim Start mit ModuleNotFoundError ab (Exit 1) und startet immer wieder."""
    rc, ausgabe, aufrufe, arbeit = _lauf(tmp_path, "apply", "dev-neu", FAKE_EVENTS="worker-1 1\\nworker-1 1")

    assert rc == 1, ausgabe
    assert _tag(arbeit) == "dev-alt", "Rückfall auf den alten Stand"
    assert "rollback-automatisch" in _deploy_log(arbeit)
    assert "FAIL worker-1 beendet mit Exit 1" in ausgabe
    assert "die Worker-Pruefung" in ausgabe
    # Nach dem Rückfall laufen die Worker wieder (mit dem alten Image)
    assert sum("up -d --no-deps ingestor ocr-worker" in z for z in aufrufe) == 2


def test_endzustand_mit_exit_ungleich_0_fuehrt_zum_rueckfall(tmp_path: Path) -> None:
    """Ohne aufgezeichnetes Ereignis zählt der Endzustand: neu startend mit Exit 1."""
    rc, ausgabe, _, arbeit = _lauf(tmp_path, "apply", "dev-neu", FAKE_STATUS="restarting", FAKE_EXIT="1")

    assert rc == 1, ausgabe
    assert _tag(arbeit) == "dev-alt"
    assert "FAIL worker-1: restarting, Exit 1" in ausgabe


def test_beendet_mit_exit_0_im_endzustand_ist_in_ordnung(tmp_path: Path) -> None:
    rc, ausgabe, _, arbeit = _lauf(tmp_path, "apply", "dev-neu", FAKE_STATUS="exited", FAKE_EXIT="0")

    assert rc == 0, ausgabe
    assert _tag(arbeit) == "dev-neu"


def test_worker_ohne_container_fuehrt_zum_rueckfall(tmp_path: Path) -> None:
    rc, ausgabe, _, arbeit = _lauf(tmp_path, "apply", "dev-neu", FAKE_OHNE_WORKER="1")

    assert rc == 1, ausgabe
    assert _tag(arbeit) == "dev-alt"
    assert "FAIL ingestor: kein Container" in ausgabe


def test_seitenpruefung_und_workerpruefung_werden_beide_genannt(tmp_path: Path) -> None:
    rc, ausgabe, _, arbeit = _lauf(tmp_path, "apply", "dev-neu", FAKE_SEITEN_FEHLER="1", FAKE_EVENTS="worker-1 1")

    assert rc == 1, ausgabe
    assert _tag(arbeit) == "dev-alt"
    assert "die Anwendungspruefung und die Worker-Pruefung" in ausgabe


def test_verify_prueft_auch_die_worker(tmp_path: Path) -> None:
    rc, ausgabe, _, _ = _lauf(tmp_path, "verify", FAKE_EVENTS="worker-1 137")
    assert rc == 1, ausgabe
    assert "FAIL worker-1 beendet mit Exit 137" in ausgabe

    (tmp_path / "zwei").mkdir()
    rc, ausgabe, _, _ = _lauf(tmp_path / "zwei", "verify", FAKE_EVENTS="worker-1 0")
    assert rc == 0, ausgabe
    assert "Pruefung bestanden" in ausgabe


def test_workerpruefung_abschaltbar(tmp_path: Path) -> None:
    rc, ausgabe, aufrufe, arbeit = _lauf(
        tmp_path, "apply", "dev-neu", WORKER_CHECK_SECONDS="0", FAKE_EVENTS="worker-1 1", FAKE_STATUS="exited"
    )

    assert rc == 0, ausgabe
    assert _tag(arbeit) == "dev-neu"
    assert not any(z.startswith(("events", "inspect")) for z in aufrufe)


def _index(aufrufe: list[str], teil: str) -> int:
    treffer = [i for i, zeile in enumerate(aufrufe) if teil in zeile]
    assert treffer, f"Aufruf fehlt: {teil}\n" + "\n".join(aufrufe)
    return treffer[0]


def test_worker_starten_nach_der_migration_vor_der_anwendung(tmp_path: Path) -> None:
    """Issue #509: Reihenfolge Migration → Worker → Web."""
    rc, ausgabe, aufrufe, _ = _lauf(tmp_path, "apply", "dev-neu", WORKER_SERVICES="worker ingestor")

    assert rc == 0, ausgabe
    angehalten = _index(aufrufe, "stop worker ingestor")
    migration = _index(aufrufe, "safemigrate")
    worker = _index(aufrufe, "up -d --no-deps worker ingestor")
    anwendung = _index(aufrufe, "up -d --no-deps --wait mandari")
    assert angehalten < migration < worker < anwendung


def test_vorgabe_nimmt_den_worker_nur_wenn_die_compose_datei_ihn_kennt(tmp_path: Path) -> None:
    rc, ausgabe, aufrufe, _ = _lauf(
        tmp_path, "apply", "dev-neu", WORKER_SERVICES="", FAKE_SERVICES="postgres mandari worker ingestor"
    )
    assert rc == 0, ausgabe
    assert any(z.endswith("stop worker ingestor") for z in aufrufe), "\n".join(aufrufe)

    (tmp_path / "alt").mkdir()
    rc, ausgabe, aufrufe, _ = _lauf(tmp_path / "alt", "apply", "dev-neu", WORKER_SERVICES="")
    assert rc == 0, ausgabe
    assert any(z.endswith("stop ingestor") for z in aufrufe), "ältere Compose-Datei ohne Dienst worker"
    assert not any("worker" in z.split() for z in aufrufe)


def test_vorgabe_nimmt_auch_den_worker_fuer_texterkennung(tmp_path: Path) -> None:
    """worker-heavy (Warteschlangen ocr, ai) steht wie worker während der Migration und startet vor der Anwendung."""
    rc, ausgabe, aufrufe, _ = _lauf(
        tmp_path, "apply", "dev-neu", WORKER_SERVICES="", FAKE_SERVICES="postgres mandari worker worker-heavy ingestor"
    )

    assert rc == 0, ausgabe
    angehalten = _index(aufrufe, "stop worker worker-heavy ingestor")
    migration = _index(aufrufe, "safemigrate")
    worker = _index(aufrufe, "up -d --no-deps worker worker-heavy ingestor")
    anwendung = _index(aufrufe, "up -d --no-deps --wait mandari")
    assert angehalten < migration < worker < anwendung


def test_web_public_schaltet_mit_der_anwendung_um(tmp_path: Path) -> None:
    """Issue #1593: Kennt Compose web-public (Profil aktiv), schaltet er nach der Anwendung um, auch zurück."""
    rc, ausgabe, aufrufe, _ = _lauf(
        tmp_path, "apply", "dev-neu", WORKER_SERVICES="", FAKE_SERVICES="postgres mandari worker ingestor web-public"
    )
    assert rc == 0, ausgabe
    assert _index(aufrufe, "up -d --no-deps --wait mandari") < _index(aufrufe, "up -d --no-deps --wait web-public")

    (tmp_path / "rueckfall").mkdir()
    rc, ausgabe, aufrufe, _ = _lauf(
        tmp_path / "rueckfall",
        "apply",
        "dev-neu",
        WORKER_SERVICES="",
        FAKE_SERVICES="postgres mandari worker ingestor web-public",
        FAKE_SEITEN_FEHLER="1",
    )
    assert rc == 1, ausgabe
    assert sum(1 for z in aufrufe if z.endswith("up -d --no-deps --wait web-public")) == 2, "auch beim Rückfall"

    (tmp_path / "ohne").mkdir()
    rc, ausgabe, aufrufe, _ = _lauf(tmp_path / "ohne", "apply", "dev-neu", WORKER_SERVICES="")
    assert rc == 0, ausgabe
    assert not any("web-public" in z for z in aufrufe)


# -- Gesundheitsprüfung per Heartbeat (Issue #574) -------------------------------------------------


def test_worker_mit_healthcheck_muss_healthy_werden(tmp_path: Path) -> None:
    """events_worker erneuert die Heartbeat-Datei nur, solange jede Rolle arbeitet; „unhealthy“ heißt Rückfall."""
    rc, ausgabe, _, arbeit = _lauf(tmp_path, "apply", "dev-neu", WORKER_SERVICES="worker", FAKE_HEALTH="unhealthy")

    assert rc == 1, ausgabe
    assert _tag(arbeit) == "dev-alt"
    assert "FAIL worker: unhealthy (Heartbeat" in ausgabe

    (tmp_path / "gesund").mkdir()
    rc, ausgabe, _, arbeit = _lauf(
        tmp_path / "gesund", "apply", "dev-neu", WORKER_SERVICES="worker", FAKE_HEALTH="healthy"
    )
    assert rc == 0, ausgabe
    assert _tag(arbeit) == "dev-neu"
    assert "OK   worker: healthy (Heartbeat)" in ausgabe


def test_worker_der_nicht_gesund_wird_fuehrt_zum_rueckfall(tmp_path: Path) -> None:
    rc, ausgabe, _, arbeit = _lauf(
        tmp_path, "apply", "dev-neu", WORKER_SERVICES="worker", FAKE_HEALTH="starting", WORKER_HEALTH_SECONDS="0"
    )

    assert rc == 1, ausgabe
    assert _tag(arbeit) == "dev-alt"
    assert "FAIL worker: starting (Heartbeat, nach 0 s)" in ausgabe


def test_container_ohne_healthcheck_zaehlen_nur_mit_ihrem_zustand(tmp_path: Path) -> None:
    rc, ausgabe, _, _ = _lauf(tmp_path, "apply", "dev-neu", FAKE_HEALTH="")

    assert rc == 0, ausgabe
    assert "(Heartbeat" not in ausgabe


def test_sicherung_ohne_die_vektoren_der_suche(tmp_path: Path) -> None:
    """Wie die tägliche Sicherung: ``suche_abschnitt`` nur als Tabelle, ohne Daten (abgeleitet, Gigabytes)."""
    rc, ausgabe, aufrufe, _arbeit = _lauf(tmp_path, "apply", "dev-neu", FAKE_EVENTS="worker-1 0")

    assert rc == 0, ausgabe
    dumps = [aufruf for aufruf in aufrufe if "pg_dump" in aufruf]
    assert dumps
    assert all("--exclude-table-data=public.suche_abschnitt" in aufruf for aufruf in dumps)


@pytest.mark.skipif(os.name == "nt", reason="Dateirechte nach POSIX")
def test_sicherungen_und_zwischendateien_nur_fuer_das_eigene_konto(tmp_path: Path) -> None:
    """Die Sicherung enthält die ganze Datenbank: Verzeichnis 700, Dateien 600, auch die früherer Läufe."""
    alt = tmp_path / "mandari" / "backups"
    alt.mkdir(parents=True)
    frueher = alt / "pre-deploy-dev-uralt-20260101-0000.dump"
    frueher.write_text("ALT", encoding="utf-8")
    frueher.chmod(0o644)
    alt.chmod(0o755)

    rc, ausgabe, _aufrufe, arbeit = _lauf(tmp_path, "apply", "dev-neu", vorhanden=True, FAKE_EVENTS="worker-1 0")

    assert rc == 0, ausgabe
    sicherungen = sorted((arbeit / "backups").glob("pre-deploy-*.dump"))
    assert len(sicherungen) == 2
    assert (arbeit / "backups").stat().st_mode & 0o777 == 0o700
    assert {datei.stat().st_mode & 0o777 for datei in sicherungen} == {0o600}
    # Die Zwischenkopie der .env bleibt nicht liegen
    assert list(arbeit.glob(".env.neu*")) == []


def test_zurueckgehaltene_migrationen_nach_bestandener_pruefung(tmp_path: Path) -> None:
    """Betriebskalender Nr. 508: safemigrate vor dem Umschalten, migrate und migrate --check erst nach der Prüfung."""
    rc, ausgabe, aufrufe, arbeit = _lauf(tmp_path, "apply", "dev-neu")

    assert rc == 0, ausgabe
    assert _tag(arbeit) == "dev-neu"
    vorher = _index(aufrufe, "manage.py safemigrate --noinput")
    anwendung = _index(aufrufe, "up -d --no-deps --wait mandari")
    pruefung = _index(aufrufe, "verify_deploy")
    nachher = _index(aufrufe, "manage.py migrate --noinput")
    kontrolle = _index(aufrufe, "manage.py migrate --check")
    assert vorher < anwendung < pruefung < nachher < kontrolle
    assert "\tok\t" in _deploy_log(arbeit)


def test_sperrgrenze_geht_an_jeden_migrationslauf(tmp_path: Path) -> None:
    rc, ausgabe, aufrufe, _ = _lauf(tmp_path, "apply", "dev-neu")

    assert rc == 0, ausgabe
    for teil in ("safemigrate --noinput", "migrate --noinput", "migrate --check"):
        assert "-e DB_MIGRATE_LOCK_TIMEOUT=10s mandari python manage.py" in aufrufe[_index(aufrufe, teil)]

    (tmp_path / "zwei").mkdir()
    rc, ausgabe, aufrufe, _ = _lauf(tmp_path / "zwei", "apply", "dev-neu", MIGRATE_LOCK_TIMEOUT="")
    assert rc == 0, ausgabe
    assert "-e DB_MIGRATE_LOCK_TIMEOUT= mandari" in aufrufe[_index(aufrufe, "safemigrate")], "leer = unbegrenzt"


def test_nach_rueckfall_keine_zurueckgehaltenen_migrationen(tmp_path: Path) -> None:
    """Der alte Stand verträgt Safe.after_deploy-Migrationen nicht: nach einem Rückfall bleiben sie liegen."""
    rc, ausgabe, aufrufe, arbeit = _lauf(tmp_path, "apply", "dev-neu", FAKE_SEITEN_FEHLER="1")

    assert rc == 1, ausgabe
    assert _tag(arbeit) == "dev-alt"
    assert not any("manage.py migrate --noinput" in z for z in aufrufe)


def test_offene_migrationen_nach_dem_umschalten(tmp_path: Path) -> None:
    """Scheitert das Nachholen auch nach den Wiederholungen, bleibt der neue Stand und das Skript meldet einen Fehler."""
    rc, ausgabe, aufrufe, arbeit = _lauf(tmp_path, "apply", "dev-neu", FAKE_MIGRATE_FEHLER="1")

    assert rc == 1, ausgabe
    assert _tag(arbeit) == "dev-neu", "kein Rückfall: die Migrationen gehören zum neuen Stand"
    assert sum("manage.py migrate --noinput" in z for z in aufrufe) == 3, "drei Versuche"
    assert "Versuch 2 von 3 gescheitert" in ausgabe
    assert "migration-nachher-offen" in _deploy_log(arbeit)
    assert "migrate (Log" in ausgabe or "deploy.sh migrate" in ausgabe


def test_safemigrate_wird_wiederholt_und_laesst_den_alten_stand(tmp_path: Path) -> None:
    rc, ausgabe, aufrufe, arbeit = _lauf(tmp_path, "apply", "dev-neu", FAKE_SAFEMIGRATE_FEHLER="1", MIGRATE_RETRIES="2")

    assert rc == 1, ausgabe
    assert _tag(arbeit) == "dev-alt"
    assert sum("manage.py safemigrate" in z for z in aufrufe) == 2
    assert "migration-fehlgeschlagen" in _deploy_log(arbeit)


def test_modus_migrate_holt_gegen_den_laufenden_stand_nach(tmp_path: Path) -> None:
    rc, ausgabe, aufrufe, arbeit = _lauf(tmp_path, "migrate")

    assert rc == 0, ausgabe
    assert _tag(arbeit) == "dev-alt"
    assert _index(aufrufe, "manage.py migrate --noinput") < _index(aufrufe, "manage.py migrate --check")
    assert not any(
        z.startswith(("compose -f docker-compose.yml up", "compose -f docker-compose.yml stop")) for z in aufrufe
    )
    assert "keine offen (dev-alt)" in ausgabe


# -- Rückfall gesperrt, wenn das Ziel vorhandene Daten falsch läse (Befund 4815796786 in #1807) ------------------------

#: Ausgabe von ``manage.py rueckfall_pruefen``, wenn es persönliche Freigaben gibt (Issue #582)
BRAUCHT = "BRAUCHT work 0120_freigabe_personen_koalitionen\\n  3× persönliche Freigabe(n)"
KENNT = "work\\n [X] 0119_einladung_fassung\\n [X] 0120_freigabe_personen_koalitionen"


def _umgeschaltet(aufrufe: list[str]) -> list[int]:
    return [i for i, z in enumerate(aufrufe) if "up -d --no-deps --wait mandari" in z]


def _angehalten(aufrufe: list[str]) -> list[int]:
    return [i for i, z in enumerate(aufrufe) if z.endswith("stop mandari")]


def test_kein_automatischer_rueckfall_auf_ein_image_das_daten_falsch_liest(tmp_path: Path) -> None:
    """
    Persönliche Freigaben liest ein Image ohne ``work.0120`` als Freigabe an die ganze Organisation: Das alte Image
    startet nicht, der neue Stand läuft weiter (ungeprüft), Protokoll ``rollback-gesperrt``, Exit 1. Geprüft wird mit dem
    neuen Image (Daten) und dem alten (Migrationen), bei angehaltener Anwendung (während der Prüfung entsteht nichts
    Neues), danach startet die Anwendung wieder.
    """
    rc, ausgabe, aufrufe, arbeit = _lauf(tmp_path, "apply", "dev-neu", FAKE_SEITEN_FEHLER="1", FAKE_RUECKFALL=BRAUCHT)

    assert rc == 1, ausgabe
    assert _tag(arbeit) == "dev-neu", "kein Rückfall"
    assert "rollback-gesperrt" in _deploy_log(arbeit)
    assert "rollback-automatisch" not in _deploy_log(arbeit)
    assert "RUECKFALL GESPERRT" in ausgabe
    assert "FAIL dev-alt kennt work.0120_freigabe_personen_koalitionen nicht" in ausgabe
    pruefung = _index(aufrufe, "mit-image dev-neu rueckfall_pruefen")
    assert _index(aufrufe, "verify_deploy") < _angehalten(aufrufe)[0] < pruefung
    assert pruefung < _index(aufrufe, "mit-image dev-alt showmigrations") < _umgeschaltet(aufrufe)[-1]
    assert len(_umgeschaltet(aufrufe)) == 2, "Umschalten auf den neuen Stand, nach der Prüfung wieder gestartet"


def test_rueckfall_auf_ein_image_das_die_migration_kennt(tmp_path: Path) -> None:
    rc, ausgabe, aufrufe, arbeit = _lauf(
        tmp_path, "apply", "dev-neu", FAKE_SEITEN_FEHLER="1", FAKE_RUECKFALL=BRAUCHT, FAKE_ZIEL_MIGRATIONEN=KENNT
    )

    assert rc == 1, ausgabe
    assert _tag(arbeit) == "dev-alt"
    assert "rollback-automatisch" in _deploy_log(arbeit)
    zurueck = _umgeschaltet(aufrufe)[1]
    angehalten = _angehalten(aufrufe)[0]
    assert angehalten < _index(aufrufe, "mit-image dev-alt showmigrations") < zurueck, "direkt vor dem Umschalten"
    assert "OK   dev-alt kennt work.0120_freigabe_personen_koalitionen" in ausgabe


@pytest.mark.parametrize(
    ("ausgabe_pruefung", "exit_pruefung", "unbekannte", "erlaubt"),
    [
        # Älter als die Prüfung: kennt auch die Daten nicht, die sie meldet
        ("Unknown command: 'rueckfall_pruefen'\\nType 'manage.py help' for usage.", "1", "", True),
        # Nicht prüfbar: nur, wenn das Ziel jede eingespielte Migration kennt (dann gibt es nichts, was es falsch läse)
        ("django.db.utils.OperationalError: connection refused", "1", "0", True),
        ("django.db.utils.OperationalError: connection refused", "1", "2", False),
        ("django.db.utils.OperationalError: connection refused", "1", "", False),
        # Exit 3 ohne BRAUCHT-Zeile: nichts geprüft
        ("irgendetwas", "3", "0", False),
    ],
)
def test_rueckfallpruefung_ohne_ergebnis(
    tmp_path: Path, ausgabe_pruefung: str, exit_pruefung: str, unbekannte: str, erlaubt: bool
) -> None:
    # Leeres FAKE_UNBEKANNTE: Die Ersatzprüfung liefert kein Ergebnis
    rc, ausgabe, aufrufe, arbeit = _lauf(
        tmp_path,
        "apply",
        "dev-neu",
        FAKE_SEITEN_FEHLER="1",
        FAKE_RUECKFALL=ausgabe_pruefung,
        FAKE_RUECKFALL_EXIT=exit_pruefung,
        FAKE_UNBEKANNTE=unbekannte,
    )

    assert rc == 1, ausgabe
    assert _tag(arbeit) == ("dev-alt" if erlaubt else "dev-neu")
    assert ("rollback-automatisch" if erlaubt else "rollback-gesperrt") in _deploy_log(arbeit)
    if exit_pruefung == "1" and "Unknown command" not in ausgabe_pruefung:
        assert "mit-image dev-alt unbekannte-migrationen" in aufrufe


@pytest.mark.parametrize(("unbekannte", "erlaubt"), [("0", True), ("2", False), ("", False)])
def test_rueckfall_wenn_sich_die_anwendung_nicht_anhalten_laesst(
    tmp_path: Path, unbekannte: str, erlaubt: bool
) -> None:
    """
    Läuft die Anwendung weiter, könnten zwischen Prüfung und Umschalten noch persönliche Freigaben entstehen: dann nur
    zurück, wenn das Ziel jede eingespielte Migration kennt (CodeRabbit 4816195110 in #1807), ohne Datenprüfung.
    """
    rc, ausgabe, aufrufe, arbeit = _lauf(
        tmp_path, "apply", "dev-neu", FAKE_SEITEN_FEHLER="1", FAKE_STOP_FEHLER="1", FAKE_UNBEKANNTE=unbekannte
    )

    assert rc == 1, ausgabe
    assert "liess sich nicht anhalten" in ausgabe
    assert "mit-image dev-alt unbekannte-migrationen" in aufrufe
    assert not any("rueckfall_pruefen" in z for z in aufrufe)
    assert _tag(arbeit) == ("dev-alt" if erlaubt else "dev-neu")
    assert ("rollback-automatisch" if erlaubt else "rollback-gesperrt") in _deploy_log(arbeit)
    if not erlaubt:
        assert "RUECKFALL GESPERRT" in ausgabe
        assert len(_umgeschaltet(aufrufe)) == 2, "der neue Stand läuft wieder"


def test_manueller_rueckfall_wenn_sich_die_anwendung_nicht_anhalten_laesst(tmp_path: Path) -> None:
    """Wie oben für ``rollback <tag>`` (laufender und Ziel-Stand in umgekehrter Rolle): geprüft wird das Ziel."""
    rc, ausgabe, aufrufe, arbeit = _lauf(tmp_path, "rollback", "dev-uralt", FAKE_STOP_FEHLER="1", FAKE_UNBEKANNTE="2")
    assert rc == 1, ausgabe
    assert _tag(arbeit) == "dev-alt"
    assert "rollback-gesperrt" in _deploy_log(arbeit)
    assert "mit-image dev-uralt unbekannte-migrationen" in aufrufe
    assert not any("rueckfall_pruefen" in z for z in aufrufe)
    assert _umgeschaltet(aufrufe), "der bisherige Stand läuft wieder"

    (tmp_path / "frei").mkdir()
    rc, ausgabe, _, arbeit = _lauf(
        tmp_path / "frei", "rollback", "dev-uralt", FAKE_STOP_FEHLER="1", FAKE_UNBEKANNTE="0"
    )
    assert rc == 0, ausgabe
    assert _tag(arbeit) == "dev-uralt"


def test_manueller_rueckfall_gesperrt_mit_bewusster_uebersteuerung(tmp_path: Path) -> None:
    rc, ausgabe, aufrufe, arbeit = _lauf(tmp_path, "rollback", "dev-uralt", FAKE_RUECKFALL=BRAUCHT)

    assert rc == 1, ausgabe
    assert _tag(arbeit) == "dev-alt"
    assert "rollback-gesperrt" in _deploy_log(arbeit)
    assert "RUECKFALL_TROTZDEM=1" in ausgabe
    pruefung = _index(aufrufe, "mit-image dev-alt rueckfall_pruefen")
    assert _angehalten(aufrufe)[0] < pruefung < _index(aufrufe, "mit-image dev-uralt showmigrations")
    # Die Anwendung läuft danach wieder, mit dem bisherigen Stand
    assert len(_umgeschaltet(aufrufe)) == 1 and _umgeschaltet(aufrufe)[0] > pruefung

    (tmp_path / "trotzdem").mkdir()
    rc, ausgabe, aufrufe, arbeit = _lauf(
        tmp_path / "trotzdem", "rollback", "dev-uralt", FAKE_RUECKFALL=BRAUCHT, RUECKFALL_TROTZDEM="1"
    )
    assert rc == 0, ausgabe
    assert _tag(arbeit) == "dev-uralt"
    assert "rollback-manuell-trotz-sperre" in _deploy_log(arbeit)
    assert not any("rueckfall_pruefen" in z for z in aufrufe)

    (tmp_path / "frei").mkdir()
    rc, ausgabe, _, arbeit = _lauf(tmp_path / "frei", "rollback", "dev-uralt")
    assert rc == 0, ausgabe
    assert _tag(arbeit) == "dev-uralt"
    assert "\trollback-manuell\t" in _deploy_log(arbeit)
