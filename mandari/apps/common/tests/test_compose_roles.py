# SPDX-License-Identifier: AGPL-3.0-or-later
"""Compose-Rollenprofile (#55): das Prüfskript läuft im Testlauf mit, damit die CI es ohne Docker abdeckt."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from typing import Any

SKRIPT = Path(__file__).resolve().parents[4] / "scripts" / "check_compose_roles.py"


def _lade_skript() -> Any:
    spec = importlib.util.spec_from_file_location("check_compose_roles", SKRIPT)
    assert spec and spec.loader
    modul = importlib.util.module_from_spec(spec)
    sys.modules["check_compose_roles"] = modul
    spec.loader.exec_module(modul)
    return modul


def test_rollen_decken_alle_dienste_genau_einmal() -> None:
    modul = _lade_skript()
    assert modul.pruefe() == []


def test_basisdatei_bleibt_profilfrei() -> None:
    """Außer den optionalen Diensten (PgBouncer #1060, Gotenberg #1584, web-public #1593) startet sie alles ohne Profil."""
    modul = _lade_skript()
    basis = modul._lade(modul.BASIS)["services"]
    assert modul.OPTIONAL == {
        "pgbouncer": ["pgbouncer"],
        "gotenberg": ["pdf"],
        "einbettung": ["vektor"],
        "web-public": ["web-public"],
    }
    assert basis and all("profiles" not in d for n, d in basis.items() if n not in modul.OPTIONAL)
    assert basis["pgbouncer"]["profiles"] == ["pgbouncer"]
    assert {
        "postgres",
        "redis",
        "elasticsearch",
        "mandari",
        "caddy",
        "website",
        "ingestor",
    } <= set(basis)


def test_worker_dienst_wie_die_anwendung_mit_lebenszeichen() -> None:
    """Dienst worker (Issue #509): gleiches Image und gleiche Umgebung, 1 GB, Heartbeat als Healthcheck."""
    modul = _lade_skript()
    basis = modul._lade(modul.BASIS)["services"]
    worker, anwendung = basis["worker"], basis["mandari"]

    assert worker["image"] == anwendung["image"]
    # Aufträge sehen dieselbe Konfiguration; eigen sind nur die Datenbankverbindung der Anwendung (#1060) und
    # die Zahl ihrer Prozesse (#718)
    eigen = {"DATABASE_URL", "DB_PGBOUNCER", "DB_POOL_MAX", "DB_DIRECT_URL", "APP_PROCESSES"}
    assert {k: v for k, v in anwendung["environment"].items() if k not in eigen} == {
        k: v for k, v in worker["environment"].items() if k not in eigen
    }
    assert not {"DB_PGBOUNCER", "DB_POOL_MAX", "DB_DIRECT_URL", "APP_PROCESSES"} & set(worker["environment"])
    assert worker["volumes"] == anwendung["volumes"]
    assert worker["mem_limit"] == "1536m", "Verwaltungsbefehle der Zeitpläne laufen als eigene Prozesse (#516)"
    befehl = worker["command"]
    assert befehl[:3] == ["python", "manage.py", "events_worker"]
    datei = befehl[befehl.index("--heartbeat-file") + 1]
    assert datei in " ".join(worker["healthcheck"]["test"]), "Healthcheck prüft die Datei, die der Worker erneuert"
    assert "mandari" not in worker["depends_on"], "Worker startet vor der Anwendung (Migration → Worker → Web)"
    assert worker["labels"]["mandari.autoheal"] == "true"
    for name in (
        "TASKS_BACKEND",
        "EVENTS_WORKER_REQUIRED",
        "INGESTOR_EVENTS_ENABLED",
        "SESSION_EVENTS",
        "EVENTS_DB_DIRECT_URL",
    ):
        assert name in anwendung["environment"]
    assert anwendung["environment"]["SESSION_EVENTS"] == "${SESSION_EVENTS:-aus}", "Standard bleibt aus"


def test_schalter_des_aenderungsfeeds_erreichen_die_anwendung() -> None:
    """Issue #707: Ohne Durchreichung bliebe ``OPARL_CHANGES_ENABLED`` in der ``.env`` wirkungslos."""
    modul = _lade_skript()
    umgebung = modul._lade(modul.BASIS)["services"]["mandari"]["environment"]
    for name in ("OPARL_CHANGES_ENABLED", "OPARL_CHANGES_RETENTION_DAYS", "OPARL_SNAPSHOT_PARALLEL"):
        assert name in umgebung, name
    assert umgebung["OPARL_CHANGES_ENABLED"] == "${OPARL_CHANGES_ENABLED:-false}", "Standard bleibt aus"


def test_zeitplaene_im_worker_bekommen_ihre_einstellungen() -> None:
    """Issue #516: Die Betriebsprüfungen laufen im Worker und brauchen Empfänger, Statusseite und Metriken."""
    modul = _lade_skript()
    umgebung = modul._lade(modul.BASIS)["services"]["worker"]["environment"]
    for name in ("EVENTS_SCHEDULES_DISABLED", "INSIGHT_ALERT_EMAILS", "GATUS_URL", "METRICS_URL"):
        assert name in umgebung, name
    assert umgebung["METRICS_URL"] == "${METRICS_URL:-http://mandari:8000/metrics/}", "nicht 127.0.0.1 im Worker"


def _option(befehl: list[str], name: str) -> str | None:
    return befehl[befehl.index(name) + 1] if name in befehl else None


def test_texterkennung_und_ki_in_eigenem_worker() -> None:
    """Jeder Neustart eines Runners wartet auf seinen längsten Auftrag (ocr bis 30 min): ocr und ai getrennt."""
    from django.conf import settings

    modul = _lade_skript()
    basis = modul._lade(modul.BASIS)["services"]
    haupt, ocr = basis["worker"], basis["worker-heavy"]

    assert _option(ocr["command"], "--roles") == "tasks"
    assert set(str(_option(ocr["command"], "--queues")).split(",")) == {"ocr", "ai"}
    haupt_queues = set(str(_option(haupt["command"], "--queues")).split(","))
    assert _option(haupt["command"], "--roles") is None, "der Hauptworker hat alle Rollen"
    assert not haupt_queues & {"ocr", "ai"}, "der Hauptworker wartet nie auf die Texterkennung"
    live = set(str(_option(basis["worker-live"]["command"], "--queues")).split(","))
    assert haupt_queues | {"ocr", "ai"} | live == set(settings.TASK_QUEUES), "zusammen jede Warteschlange"

    # sonst wie der Hauptworker: Image, Volumes, Lebenszeichen, Neustart bei Hängern
    for schluessel in ("image", "volumes", "healthcheck", "labels", "depends_on", "stop_grace_period"):
        assert ocr[schluessel] == haupt[schluessel], schluessel
    assert ocr["container_name"] != haupt["container_name"]
    datei = _option(ocr["command"], "--heartbeat-file")
    assert datei and datei in " ".join(ocr["healthcheck"]["test"])


def _vorgabe(wert: str) -> str:
    """Vorgabe aus ``${NAME:-vorgabe}``."""
    treffer = re.fullmatch(r"\$\{(\w+):-([^}]*)\}", wert)
    assert treffer, wert
    return treffer.group(2)


def _megabyte(wert: str) -> int:
    zahl, einheit = re.fullmatch(r"(\d+)([gm])", wert.lower()).groups()  # type: ignore[union-attr]
    return int(zahl) * (1024 if einheit == "g" else 1)


def test_dokumentkette_texterkennung_im_worker_heavy() -> None:
    """
    ADR Dokumentkette (#919), Abschnitt 8: Die Erkennung liest nur aus Ablage und Objektspeicher; worker-heavy
    braucht deshalb dieselbe Ablage und dieselben OBJ_*-Variablen wie die Anwendung, Parallelität 1 in ocr und
    eine eigene Speichergrenze, unter der Runner und ein Tesseract-Unterprozess zugleich Platz haben.
    """
    modul = _lade_skript()
    basis = modul._lade(modul.BASIS)["services"]
    haupt, ocr, anwendung = basis["worker"], basis["worker-heavy"], basis["mandari"]
    umgebung = ocr["environment"]

    assert "mandari_files:/app/files" in ocr["volumes"], "Dokumentablage eingehängt"
    assert umgebung["OPARL_FILES_ROOT"] == "/app/files"
    for name in (
        "OBJ_ENABLED",
        "OBJ_ENDPOINT",
        "OBJ_BUCKET",
        "OBJ_KEY",
        "OBJ_SECRET",
        "OBJ_REGION",
        "OBJ_CACHE_MAX_GB",
    ):
        assert umgebung[name] == anwendung["environment"][name], name
    # Umgebung wie die Anwendung; eigen ist nur der Adressraum je Tesseract-Unterprozess
    assert set(umgebung) == set(haupt["environment"])
    assert {k for k in umgebung if umgebung[k] != haupt["environment"][k]} == {"OCR_MEMORY_LIMIT_MB"}
    # Eigene Variable: OCR_MEMORY_LIMIT_MB in der .env träfe auch Anwendung (1 GB) und Ingestor (512 MB)
    assert umgebung["OCR_MEMORY_LIMIT_MB"].startswith("${WORKER_HEAVY_OCR_MEMORY_LIMIT_MB:-")
    assert ocr["mem_limit"].startswith("${WORKER_HEAVY_MEM_LIMIT:-")

    assert _option(ocr["command"], "--concurrency") == "ocr=1", "eine Erkennung zugleich"
    limit = _megabyte(_vorgabe(ocr["mem_limit"]))
    runner = int(str(_option(ocr["command"], "--max-memory-mb")))
    tesseract = int(_vorgabe(umgebung["OCR_MEMORY_LIMIT_MB"]))
    assert limit == 3 * 1024, "Richtwert des ADR"
    assert tesseract >= 2048, "Seitengrenze wie in Produktion (#817)"
    assert runner + tesseract < limit, "Runner und Tesseract passen unter das Limit, der Runner startet vorher neu"


def test_schalter_der_dokumentkette_bleiben_aus_und_gleich() -> None:
    """Standard bleibt der Ingestor; Anwendung, Worker und Ingestor lesen denselben Schalter (sonst arbeiten zwei)."""
    modul = _lade_skript()
    basis = modul._lade(modul.BASIS)["services"]
    anwendung, ingestor = basis["mandari"]["environment"], basis["ingestor"]["environment"]

    assert anwendung["TEXT_EXTRACTION_RUNNER"] == ingestor["TEXT_EXTRACTION_RUNNER"]
    assert anwendung["TEXT_EXTRACTION_RUNNER"] == "${TEXT_EXTRACTION_RUNNER:-ingestor}"
    assert anwendung["TASKS_BACKEND"] == "${TASKS_BACKEND:-immediate}"
    # Abruf im Worker schreibt in dieselbe Ablage wie der Ingestor: gleiche Schutzgrenze für freien Platz
    assert anwendung["FILE_CACHE_MIN_FREE_GB"] == ingestor["FILE_CACHE_MIN_FREE_GB"]
    assert anwendung["TEXT_EXTRACTION_QUEUE_DEPTH"] == "${TEXT_EXTRACTION_QUEUE_DEPTH:-20}"


def test_erste_stufe_der_texterkennung_im_hauptworker() -> None:
    """
    Issue #1107: Der Hauptworker bedient die Warteschlange text (nur Textebene) mit mehreren Plätzen; die Erkennung
    aus dem Bild bleibt in worker-heavy mit einem Platz. Die Einstellungen der ersten Stufe erreichen Anwendung und
    Worker über die gemeinsame Umgebung.
    """
    from django.conf import settings

    modul = _lade_skript()
    basis = modul._lade(modul.BASIS)["services"]
    haupt, ocr, anwendung = basis["worker"], basis["worker-heavy"], basis["mandari"]["environment"]
    assert "text" in settings.TASK_QUEUES
    assert "text" in str(_option(haupt["command"], "--queues")).split(",")
    assert _option(haupt["command"], "--concurrency") == "text=3"
    assert "text" not in str(_option(ocr["command"], "--queues")).split(",")
    assert _option(ocr["command"], "--concurrency") == "ocr=1"
    assert haupt["mem_limit"] == "1536m", "die Prozesse der Textebene haben eine eigene Grenze, der Worker behält seine"
    assert anwendung["TEXT_LAYER_QUEUE_DEPTH"] == "${TEXT_LAYER_QUEUE_DEPTH:-300}"
    assert anwendung["TEXT_LAYER_MEMORY_LIMIT_MB"] == "${TEXT_LAYER_MEMORY_LIMIT_MB:-512}"
    assert anwendung["TEXT_EXTRACTION_OCR_MIXED_PAGES"] == "${TEXT_EXTRACTION_OCR_MIXED_PAGES:-true}"


def test_textebene_im_ingestor_mit_eigenen_variablen() -> None:
    """
    Der Ingestor liest die Textebene in eigenen Prozessen. Ihre Grenzen haben eigene Variablen: Eine für die Anwendung
    angehobene TEXT_LAYER_MEMORY_LIMIT_MB trifft ihn nicht. Anzahl × Grenze plus Grundbedarf (200 MB) passt unter das
    Limit des Ingestors in Helm, wo der Speicherwächter den ganzen Container beendet.
    """
    import yaml

    modul = _lade_skript()
    umgebung = modul._lade(modul.BASIS)["services"]["ingestor"]["environment"]
    for name in ("TEXT_LAYER_MEMORY_LIMIT_MB", "TEXT_LAYER_TIMEOUT", "TEXT_LAYER_CONCURRENCY"):
        assert umgebung[name].startswith(f"${{INGESTOR_{name}:-"), name
    text = (SKRIPT.parents[1] / ".env.example").read_text(encoding="utf-8")
    for name in (
        "INGESTOR_TEXT_LAYER_MEMORY_LIMIT_MB",
        "INGESTOR_TEXT_LAYER_TIMEOUT",
        "INGESTOR_TEXT_LAYER_CONCURRENCY",
    ):
        assert f"# {name}=" in text, name

    werte = yaml.safe_load(
        (SKRIPT.parents[1] / "deploy" / "kubernetes" / "helm" / "mandari" / "values.yaml").read_text(encoding="utf-8")
    )
    helm = werte["ingestor"]["resources"]["limits"]["memory"]
    assert helm == "1Gi"
    grenze = int(_vorgabe(umgebung["TEXT_LAYER_MEMORY_LIMIT_MB"]))
    anzahl = int(_vorgabe(umgebung["TEXT_LAYER_CONCURRENCY"]))
    assert anzahl * grenze + 200 <= 1024


def test_env_beispiel_nennt_die_grenzen_des_worker_heavy() -> None:
    text = (SKRIPT.parents[1] / ".env.example").read_text(encoding="utf-8")
    for name in (
        "WORKER_HEAVY_MEM_LIMIT",
        "WORKER_HEAVY_OCR_MEMORY_LIMIT_MB",
        "TEXT_EXTRACTION_QUEUE_DEPTH",
        "TEXT_LAYER_QUEUE_DEPTH",
        "TEXT_LAYER_MEMORY_LIMIT_MB",
        "TEXT_EXTRACTION_OCR_MIXED_PAGES",
    ):
        assert f"# {name}=" in text, name


def test_helm_worker_heavy_mit_eigener_grenze() -> None:
    """Helm wie Compose: 3Gi, eigene Seitengrenze nur im worker-heavy (worker.heavy.ocrMemoryLimitMb)."""
    import yaml

    chart = SKRIPT.parents[1] / "deploy" / "kubernetes" / "helm" / "mandari"
    werte = yaml.safe_load((chart / "values.yaml").read_text(encoding="utf-8"))
    heavy = werte["worker"]["heavy"]
    assert heavy["resources"]["limits"]["memory"] == "3Gi"
    assert heavy["maxMemoryMb"] + int(heavy["ocrMemoryLimitMb"]) < 3 * 1024
    assert "extraEnv" not in heavy, "die Seitengrenze kommt nur über ocrMemoryLimitMb (ein Eintrag je Name)"
    assert int(werte["files"]["ocrMemoryLimitMb"]) < int(heavy["ocrMemoryLimitMb"]), "die übrigen bleiben enger"
    produktion = yaml.safe_load((chart / "values-production.yaml").read_text(encoding="utf-8"))["worker"]["heavy"]
    assert produktion["resources"]["limits"]["memory"] == "3Gi"
    vorlage = (chart / "templates" / "worker.yaml").read_text(encoding="utf-8")
    assert '"ocrMemoryLimitMb" $heavy.ocrMemoryLimitMb' in vorlage, "die Grenze erreicht nur worker-heavy"
    # Im Roh-Manifest (aus dem Chart erzeugt): worker-heavy mit 2048, die anderen Worker mit files.ocrMemoryLimitMb
    manifest = (chart.parents[1] / "manifests" / "mandari.yaml").read_text(encoding="utf-8")
    grenzen = {
        dok["metadata"]["name"]: [
            eintrag["value"]
            for eintrag in dok["spec"]["template"]["spec"]["containers"][0]["env"]
            if eintrag["name"] == "OCR_MEMORY_LIMIT_MB"
        ]
        for dok in yaml.safe_load_all(manifest)
        if dok and dok["kind"] == "Deployment" and dok["metadata"]["name"].startswith("mandari-worker")
    }
    assert grenzen == {
        "mandari-worker": [str(werte["files"]["ocrMemoryLimitMb"])],
        "mandari-worker-heavy": ["2048"],
        "mandari-worker-live": [str(werte["files"]["ocrMemoryLimitMb"])],
    }
    # Erste Stufe der Texterkennung (Issue #1107): der Hauptworker bedient text mit drei Plätzen
    argumente = {
        dok["metadata"]["name"]: dok["spec"]["template"]["spec"]["containers"][0]["command"]
        for dok in yaml.safe_load_all(manifest)
        if dok and dok["kind"] == "Deployment" and dok["metadata"]["name"].startswith("mandari-worker")
    }
    haupt = argumente["mandari-worker"]
    assert "text" in haupt[haupt.index("--queues") + 1].split(",")
    assert haupt[haupt.index("--concurrency") + 1] == "text=3"
    assert "text" not in argumente["mandari-worker-heavy"][argumente["mandari-worker-heavy"].index("--queues") + 1]


def test_helm_schalter_der_texterkennung_erreicht_auch_den_ingestor() -> None:
    """TEXT_EXTRACTION_RUNNER in der gemeinsamen Umgebung: der Ingestor kennt kein app.extraEnv.

    Genau ein Schlüssel (files.textExtractionRunner): Zwei Schlüssel ergäben zwei Einträge, und der spätere
    gewänne in Kubernetes unabhängig davon, welcher Schlüssel umgeschaltet wurde.
    """
    import yaml

    chart = SKRIPT.parents[1] / "deploy" / "kubernetes" / "helm" / "mandari"
    werte = yaml.safe_load((chart / "values.yaml").read_text(encoding="utf-8"))
    assert werte["files"]["textExtractionRunner"] == "ingestor", "Standard bleibt der Ingestor"
    assert "textExtraction" not in werte, "kein zweiter Schalter neben files.textExtractionRunner"
    hilfen = (chart / "templates" / "_helpers.tpl").read_text(encoding="utf-8")
    gemeinsam = hilfen[hilfen.index('define "mandari.commonEnv"') :]
    gemeinsam = gemeinsam[: gemeinsam.index("{{- end -}}")]
    assert gemeinsam.count("- name: TEXT_EXTRACTION_RUNNER") == 1
    assert "{{ .Values.files.textExtractionRunner | quote }}" in gemeinsam
    assert "mandari.commonEnv" in (chart / "templates" / "ingestor.yaml").read_text(encoding="utf-8")


def _lade_umgebungspruefung() -> Any:
    pfad = SKRIPT.parents[1] / "deploy" / "kubernetes" / "umgebung_pruefen.py"
    spec = importlib.util.spec_from_file_location("umgebung_pruefen", pfad)
    assert spec and spec.loader
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


def test_helm_keine_doppelten_umgebungsvariablen_in_den_manifesten() -> None:
    """Je Container jeder Name nur einmal (Roh-Manifeste = Chart mit Standardwerten, CI vergleicht beides).

    Die CI prüft dasselbe für alle Werte-Dateien direkt an der Ausgabe von helm template.
    """
    modul = _lade_umgebungspruefung()
    manifeste = SKRIPT.parents[1] / "deploy" / "kubernetes" / "manifests"
    for name in ("mandari.yaml", "job-migrate.yaml"):
        text = (manifeste / name).read_text(encoding="utf-8")
        assert "- name: TEXT_EXTRACTION_RUNNER" in text, "Prüfung sieht die Umgebung"
        assert modul.doppelte(text, name) == []


def test_umgebungspruefung_findet_doppelte_namen_je_container() -> None:
    modul = _lade_umgebungspruefung()
    manifest = """apiVersion: apps/v1
kind: Deployment
metadata:
  name: beispiel
spec:
  template:
    spec:
      initContainers:
        - name: vorab
          image: "bild"
          env:
            - name: A
              value: "1"
      containers:
        - name: haupt
          image: "bild"
          env:
            # Kommentar im Block
            - name: A
              value: "1"
            - name: GEHEIM
              valueFrom:
                secretKeyRef:
                  name: secret
                  key: geheim
            - name: B
              value: "2"
            - name: A
              value: "3"
          ports:
            - name: A
              containerPort: 80
---
kind: Job
metadata:
  name: anders
spec:
  template:
    spec:
      containers:
        - name: einzeln
          image: "bild"
          env:
          - name: A
            value: "1"
          - name: A
            value: "2"
"""
    assert modul.doppelte(manifest, "probe") == [
        "probe: Deployment/beispiel, Container haupt: A doppelt",
        "probe: Job/anders, Container einzeln: A doppelt",
    ]


def test_live_uebertragungen_in_eigenem_worker() -> None:
    """Issue #915: Leseaufträge (~50 s) warten nie hinter Texterkennung oder Mail; Schalter erreicht den Worker."""
    modul = _lade_skript()
    basis = modul._lade(modul.BASIS)["services"]
    haupt, live = basis["worker"], basis["worker-live"]

    assert _option(live["command"], "--roles") == "tasks"
    assert _option(live["command"], "--queues") == "live"
    assert "live" not in str(_option(haupt["command"], "--queues")).split(",")
    # Feste Parallelität: Der Worker startet auch bei ausgeschaltetem Schalter (Parallelität laut Einstellung 0)
    assert _option(live["command"], "--concurrency") == "live=2"
    for schluessel in ("image", "environment", "volumes", "healthcheck", "labels", "depends_on", "stop_grace_period"):
        assert live[schluessel] == haupt[schluessel], schluessel
    datei = _option(live["command"], "--heartbeat-file")
    assert datei and datei in " ".join(live["healthcheck"]["test"])
    grenze = int(str(_option(live["command"], "--max-memory-mb")))
    assert live["mem_limit"] == "512m" and grenze < 512, "eigenes Limit, Runner startet vorher neu"
    assert live["environment"]["LIVE_UEBERTRAGUNG_AKTIV"] == "${LIVE_UEBERTRAGUNG_AKTIV:-false}", "Standard aus"
    for rolle in ("web", "data"):
        assert modul._lade(modul.ROLLEN[rolle])["services"]["worker-live"]["profiles"] == ["aus"]
    assert "DATA_HOST" in modul._lade(modul.ROLLEN["worker"])["services"]["worker-live"]["environment"]["DATABASE_URL"]


def test_rollen_worker_mit_direktverbindung_fuer_den_weckruf() -> None:
    modul = _lade_skript()
    worker = modul._lade(modul.ROLLEN["worker"])["services"]["worker"]
    assert ":5432/" in worker["environment"]["EVENTS_DB_DIRECT_URL"], "am Pooler vorbei"
    ocr = modul._lade(modul.ROLLEN["worker"])["services"]["worker-heavy"]
    assert "DATA_HOST" in ocr["environment"]["DATABASE_URL"]
    for rolle in ("web", "data"):
        dienste = modul._lade(modul.ROLLEN[rolle])["services"]
        assert dienste["worker"]["profiles"] == ["aus"]
        assert dienste["worker-heavy"]["profiles"] == ["aus"]


def _direkt(url: str) -> bool:
    """Verbindungsdaten direkt zu PostgreSQL (Dienst postgres bzw. Datenserver, Port 5432)."""
    return bool(re.search(r"@(postgres|\$\{DATA_HOST:\?[^}]*\}):5432/", url))


def test_pgbouncer_nur_fuer_die_anwendung() -> None:
    """Issue #1060: Profil pgbouncer, Transaktionsmodus, nur intern; nur mandari geht darüber, alles andere direkt."""
    modul = _lade_skript()
    basis = modul._lade(modul.BASIS)["services"]
    pgbouncer, anwendung = basis["pgbouncer"], basis["mandari"]

    umgebung = pgbouncer["environment"]
    assert umgebung["POOL_MODE"] == "transaction"
    assert umgebung["DB_HOST"] == "postgres"
    assert "MAX_PREPARED_STATEMENTS" not in umgebung, "die Anwendung bereitet nichts vor (prepare_threshold=None)"
    assert "ports" not in pgbouncer, "kein Port nach außen"
    assert pgbouncer["networks"] == ["mandari"]
    assert "no-new-privileges:true" in pgbouncer["security_opt"]
    assert pgbouncer["mem_limit"] and "pg_isready" in " ".join(pgbouncer["healthcheck"]["test"])
    # Gleiches Image wie der CI-Job, der die Anwendung hinter PgBouncer prüft
    ci = (SKRIPT.parents[1] / ".github" / "workflows" / "pr-check.yml").read_text(encoding="utf-8")
    assert f"image: {pgbouncer['image']}" in ci

    # Die Anwendung: Host und Schalter einstellbar, Vorgabe direkt; Migrationen über DB_DIRECT_URL direkt
    app = anwendung["environment"]
    assert "@${MANDARI_DB_HOST:-postgres}:5432/" in app["DATABASE_URL"]
    assert app["DB_PGBOUNCER"] == "${MANDARI_DB_PGBOUNCER:-false}", "Standard bleibt aus"
    assert app["DB_POOL_MAX"] == "${MANDARI_DB_POOL_MAX:-10}", "Vorgabe wie in settings.py"
    assert _direkt(app["DB_DIRECT_URL"])
    # Ohne depends_on auf pgbouncer: depends_on.required bräuchte Compose ab 2.20, auch ohne Profil
    assert "pgbouncer" not in anwendung["depends_on"]

    # Die Prozessrolle web-public (#1593) ist ein Webprozess wie die Anwendung: dieselbe Datenbankverbindung
    portal = basis["web-public"]["environment"]
    assert {k: portal[k] for k in ("DATABASE_URL", "DB_PGBOUNCER", "DB_DIRECT_URL")} == {
        k: app[k] for k in ("DATABASE_URL", "DB_PGBOUNCER", "DB_DIRECT_URL")
    }

    # Alle anderen bleiben direkt, auch wenn sie die Umgebung über YAML-Anker erben
    for name, dienst in basis.items():
        if name in ("mandari", "web-public", "pgbouncer"):
            continue
        umgebung = dienst.get("environment") or {}
        url = umgebung.get("DATABASE_URL") or umgebung.get("WEBSITE_DATABASE_URL")
        if url:
            assert _direkt(url), name
        assert "DB_PGBOUNCER" not in umgebung, name


def test_rollen_mit_pgbouncer_nur_die_anwendung() -> None:
    """Mehr-Server-Betrieb: Nur mandari folgt DATA_PG_PORT und setzt den Schalter; Website, Worker, Ingestor direkt."""
    modul = _lade_skript()
    web = modul._lade(modul.ROLLEN["web"])["services"]
    assert "${DATA_PG_PORT:-5432}" in web["mandari"]["environment"]["DATABASE_URL"]
    assert web["mandari"]["environment"]["DB_PGBOUNCER"] == "${MANDARI_DB_PGBOUNCER:-false}"
    assert _direkt(web["mandari"]["environment"]["DB_DIRECT_URL"])
    assert _direkt(web["website"]["environment"]["WEBSITE_DATABASE_URL"])
    worker = modul._lade(modul.ROLLEN["worker"])["services"]
    for name in ("worker", "worker-heavy", "worker-live", "ingestor"):
        assert _direkt(worker[name]["environment"]["DATABASE_URL"]), name
    assert "DATA_PG_PORT" not in modul.ROLLEN["worker"].read_text(encoding="utf-8").split("services:", 1)[1]
    for rolle in ("web", "worker"):
        assert modul._lade(modul.ROLLEN[rolle])["services"]["pgbouncer"]["profiles"] == ["aus"]
    daten = modul._lade(modul.ROLLEN["data"])["services"]["pgbouncer"]
    assert daten["ports"] == ["${DATA_BIND:?DATA_BIND (private Adresse) fehlt}:6432:5432"], "nur an DATA_BIND"
    assert "image" not in daten, "Image nur in der Basisdatei"


def test_prozessrolle_web_public_fuer_das_buergerportal() -> None:
    """
    Issue #1593: Dienst web-public wie die Anwendung (Image, Umgebung, Ablagen, Liveness), aber mit eigener Rolle,
    eigenem Pool, eigenen Prozessen und eigener Speichergrenze; nur mit Profil. Caddy schickt ihm das Portal erst, wenn
    PORTAL_UPSTREAMS ihn nennt.
    """
    modul = _lade_skript()
    basis = modul._lade(modul.BASIS)["services"]
    portal, anwendung = basis["web-public"], basis["mandari"]

    assert portal["profiles"] == ["web-public"]
    assert portal["image"] == anwendung["image"]
    assert portal["env_file"] == anwendung["env_file"]
    assert portal["volumes"] == anwendung["volumes"]
    assert portal["healthcheck"]["test"] == anwendung["healthcheck"]["test"]
    assert portal["labels"] == anwendung["labels"], "autoheal wie die Anwendung"
    eigen = {"PROZESSROLLE", "DB_POOL_MAX", "APP_PROCESSES"}
    assert {k: v for k, v in portal["environment"].items() if k not in eigen} == {
        k: v for k, v in anwendung["environment"].items() if k not in eigen
    }
    assert portal["environment"]["PROZESSROLLE"] == "web-public"
    assert portal["environment"]["DB_POOL_MAX"] == "${WEB_PUBLIC_DB_POOL_MAX:-10}"
    assert portal["environment"]["APP_PROCESSES"] == "${WEB_PUBLIC_PROCESSES:-1}"
    assert portal["mem_limit"] == "${WEB_PUBLIC_MEM_LIMIT:-1g}"
    assert "PROZESSROLLE" not in anwendung["environment"], "die Anwendung bleibt web-app"

    # Caddy: Vorgabe wie bisher, die Anwendung
    assert basis["caddy"]["environment"]["PORTAL_UPSTREAMS"] == "${PORTAL_UPSTREAMS:-mandari:8000}"
    caddyfile = (SKRIPT.parents[1] / "Caddyfile").read_text(encoding="utf-8")
    assert "reverse_proxy {$PORTAL_UPSTREAMS:mandari:8000} {\n\t\t\tlb_policy first" in caddyfile
    assert caddyfile.index("handle @portal") < caddyfile.index("handle @mandari"), "Portal vor dem Rest"
    portal_pfade = re.search(r"@portal \{\n\s*path ([^\n]+)\n", caddyfile)
    assert portal_pfade and portal_pfade.group(1).split() == ["/insight/*", "/public/*", "/sitemap-insight-*"]

    # Mehrere Server: auf den web-Servern mit denselben Verbindungen wie mandari, sonst aus
    web = modul._lade(modul.ROLLEN["web"])["services"]
    for name in ("DATABASE_URL", "DB_PGBOUNCER", "DB_DIRECT_URL", "REDIS_URL", "ELASTICSEARCH_URL"):
        assert web["web-public"]["environment"][name] == web["mandari"]["environment"][name], name
    for rolle in ("data", "worker"):
        assert modul._lade(modul.ROLLEN[rolle])["services"]["web-public"]["profiles"] == ["aus"]


def test_worker_lebt_meldung_erreicht_den_worker() -> None:
    """Issue #574: Der Worker meldet sich selbst an die Statusseite, wenn eine Adresse gesetzt ist."""
    modul = _lade_skript()
    umgebung = modul._lade(modul.BASIS)["services"]["worker"]["environment"]
    assert umgebung["WORKER_PUSH_URL"] == "${WORKER_PUSH_URL:-}", "Standard: keine Meldung"
    assert "WORKER_PUSH_TOKEN" in umgebung


def test_doku_der_dokumentkette_nennt_befehle_kennzahlen_und_alarme() -> None:
    """Befehls- und Metriknamen wie im ADR Dokumentkette (#919); jeder Beispielalarm ist in MONITORING.md erklärt."""
    import yaml

    wurzel = SKRIPT.parents[1]
    deployment = (wurzel / "DEPLOYMENT.md").read_text(encoding="utf-8")
    for befehl in ("umschalten", "nacharbeiten", "zuruecksetzen"):
        assert f"manage.py dokumentkette {befehl}" in deployment, befehl
    # Stichtag vor dem Umschalten der Erkennung, sonst gälte für bisher nicht abgelegte Quellen kein Altbestand
    assert deployment.index("manage.py dokumentkette umschalten") < deployment.index("**Schritt 3: Erkennung im Worker")

    monitoring = (wurzel / "docs" / "MONITORING.md").read_text(encoding="utf-8")
    for metrik in (
        "mandari_files_fetch_queued",
        "mandari_files_fetch_retry_due",
        "mandari_files_fetch_errors_total",
        "mandari_files_stored_without_text",
        "mandari_files_awaiting_ocr",
        "mandari_files_text_outdated",
    ):
        assert f"| `{metrik}` |" in monitoring, metrik
    regeln = yaml.safe_load(
        (wurzel / "deploy" / "monitoring" / "prometheus-alerts.example.yml").read_text(encoding="utf-8")
    )
    gruppe = next(g for g in regeln["groups"] if g["name"] == "mandari-dokumentkette")
    for regel in gruppe["rules"]:
        assert f"`{regel['alert']}`" in monitoring, regel["alert"]


def _abschnitt(text: str, ueberschrift: str) -> str:
    """Text eines Markdown-Abschnitts bis zur nächsten Überschrift derselben oder höheren Ebene."""
    ebene = ueberschrift.split(" ", 1)[0]
    beginn = text.index(ueberschrift + "\n")
    rest = text[beginn + len(ueberschrift) :]
    ende = re.search(rf"^#{{1,{len(ebene)}}} ", rest, re.M)
    return rest[: ende.start()] if ende else rest


def test_doku_der_dokumentkette_passt_zu_befehl_pruefungen_und_warteschlange_ocr() -> None:
    """
    Abgleich mit der Umsetzung (#936, #942): Schritte und Optionen von ``dokumentkette`` gibt es im Befehl, die
    genannten Prüfungen in ``/health/worker/``, die Warnschwellen nennen ``dokumentabruf`` und ``dokumenttext``,
    und ``ocr`` (Parallelität 1, Tiefe ``TEXT_EXTRACTION_QUEUE_DEPTH``) hat einen eigenen Alarm statt
    „Auftragsrückstand“.
    """
    import yaml

    from apps.events.status import CHECKS
    from hub.ris.management.commands.dokumentkette import Command

    wurzel = SKRIPT.parents[1]
    deployment = (wurzel / "DEPLOYMENT.md").read_text(encoding="utf-8")
    einschalten = _abschnitt(deployment, "### Dokumentkette einschalten (Issue #919)")
    monitoring = (wurzel / "docs" / "MONITORING.md").read_text(encoding="utf-8")
    kette = _abschnitt(monitoring, "## Dokumentkette")

    parser = Command().create_parser("manage.py", "dokumentkette")
    aktion = next(a for a in parser._actions if a.dest == "schritt")
    assert isinstance(aktion.choices, dict)
    schritte: dict[str, Any] = aktion.choices
    aufrufe = re.findall(r"manage\.py dokumentkette (\w+)((?:\s+--[\w-]+)*)", einschalten)
    assert {schritt for schritt, _ in aufrufe} >= {"umschalten", "nacharbeiten", "zuruecksetzen"}
    for schritt, optionen in aufrufe:
        assert schritt in schritte, schritt
        for option in optionen.split():
            assert option in schritte[schritt]._option_string_actions, (schritt, option)
    assert "nacharbeiten --help" not in einschalten, "Die Option zum Ausführen heißt --ausfuehren"
    assert "`--ausfuehren`" in einschalten
    assert "--ausfuehren" in schritte["nacharbeiten"]._option_string_actions

    for name in re.findall(r"pruefung=(\w+)", einschalten + kette):
        assert name in CHECKS, name
    assert "?pruefung=dokumentabruf" in kette and "?pruefung=dokumenttext" in kette

    regeln = yaml.safe_load(
        (wurzel / "deploy" / "monitoring" / "prometheus-alerts.example.yml").read_text(encoding="utf-8")
    )
    alle = {r["alert"]: r for g in regeln["groups"] for r in g["rules"]}
    # ocr und die erste Stufe text (Issue #1107) je eigener Alarm statt „Auftragsrückstand“
    assert 'queue!~"ocr|text"' in alle["MandariAuftragsrueckstand"]["expr"]
    steht = alle["MandariTexterkennungSteht"]["expr"]
    assert 'mandari_tasks_oldest_queued_seconds{queue=~"ocr|text"}' in steht
    assert 'mandari_tasks_running{queue=~"ocr|text"}' in steht


def test_einbettung_optional_fest_und_ohne_zugriff_von_aussen() -> None:
    """Issue #1694: Einbettungen der Vektorsuche nur mit Profil vektor, kein Port, feste Version und Modellstand."""
    modul = _lade_skript()
    dienst = modul._lade(modul.BASIS)["services"]["einbettung"]
    assert dienst["profiles"] == ["vektor"]
    assert "ports" not in dienst
    assert dienst["networks"] == ["mandari"]
    assert "no-new-privileges:true" in dienst["security_opt"]
    assert dienst["image"].startswith("ghcr.io/huggingface/text-embeddings-inference:cpu-1.")
    assert "--revision" in dienst["command"]
    for rolle in ("data", "worker"):
        assert modul._lade(modul.ROLLEN[rolle])["services"]["einbettung"]["profiles"] == ["aus"]


def test_gotenberg_optional_und_ohne_zugriff_nach_aussen() -> None:
    """Issue #1584: PDF der Satz-Kette über Gotenberg, nur mit Profil pdf, kein Port, nur hochgeladene Dateien."""
    modul = _lade_skript()
    dienst = modul._lade(modul.BASIS)["services"]["gotenberg"]
    assert dienst["profiles"] == ["pdf"]
    assert "ports" not in dienst
    assert dienst["networks"] == ["mandari"]
    assert "no-new-privileges:true" in dienst["security_opt"]
    assert "--chromium-allow-list=^file:///tmp/.*" in dienst["command"]
    assert "--libreoffice-outbound-deny=all" in dienst["command"]
    # Image mit LibreOffice: Word-Hausvorlagen des Sitzungsdienstes als PDF (Issue #1902)
    assert dienst["image"].startswith("gotenberg/gotenberg:") and "-" not in dienst["image"].rpartition(":")[2]
    werte = (modul.BASIS.parent / "deploy/kubernetes/helm/mandari/values.yaml").read_text(encoding="utf-8")
    assert f"  image: {dienst['image']}\n" in werte
    for rolle in ("data", "worker"):
        assert modul._lade(modul.ROLLEN[rolle])["services"]["gotenberg"]["profiles"] == ["aus"]
