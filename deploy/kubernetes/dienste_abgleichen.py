# SPDX-License-Identifier: AGPL-3.0-or-later
"""Dienste aus docker-compose.yml mit den Bausteinen des Helm-Charts abgleichen (Issue #963).

    python deploy/kubernetes/dienste_abgleichen.py

Braucht helm im PATH (oder HELM=/pfad/zu/helm). Gerendert wird das Chart mit allen optionalen Bausteinen
(Website, Gotenberg, Proxy, Prozessrolle web-public). Geprüft wird:

- Jeder Dienst aus docker-compose.yml hat im Chart eine Entsprechung (Komponente oder Container, ``ZUORDNUNG``)
  oder steht mit Begründung in ``AUSNAHMEN``. Ein neuer Dienst in Compose fällt so in der PR-Prüfung auf.
- Die Worker bedienen in Compose und im Chart (Standardwerte) dieselben Warteschlangen und Plätze.

Nur Standardbibliothek: Compose wird zeilenweise gelesen (Dienste auf zwei Leerzeichen Einzug unter
``services:``), das gerenderte Chart über die Zeilen ``app.kubernetes.io/component`` und ``- name:``.
Exit 1 bei einer Abweichung.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

HIER = Path(__file__).resolve().parent
WURZEL = HIER.parent.parent
CHART = HIER / "helm" / "mandari"
COMPOSE = WURZEL / "docker-compose.yml"

#: Dienst in docker-compose.yml → Komponente (Label app.kubernetes.io/component) oder Container im Chart
ZUORDNUNG = {
    "mandari": "app",
    # Prozessrolle für das Bürgerportal (Issue #1593), im Chart mit webPublic.enabled
    "web-public": "web-public",
    "worker": "worker",
    "worker-heavy": "worker-heavy",
    "worker-live": "worker-live",
    "ingestor": "ingestor",
    "website": "website",
    "postgres": "postgres",
    "redis": "redis",
    "elasticsearch": "elasticsearch",
    "gotenberg": "gotenberg",
    # Caddy: Container "proxy" im Pod der Anwendung; TLS übernimmt der Ingress
    "caddy": "proxy",
}

#: Dienste ohne Entsprechung im Chart, mit Begründung
AUSNAHMEN = {
    "pgbouncer": (
        "Pooler nur für die Webanwendung auf einem Server (Profil pgbouncer). Im Cluster: verwaltete Datenbank mit "
        "eigenem Pooler oder ein eigener PgBouncer über externalDatabase.url (deploy/kubernetes/README.md)"
    ),
    "einbettung": (
        "Einbettungsdienst der Vektorsuche (Profil vektor, #1694), standardmäßig aus. Im Cluster: eigener "
        "text-embeddings-inference-Dienst oder ein Anbieter, Adresse über VEKTOR_LOKAL_URL; ein Chart-Baustein folgt"
    ),
}

#: Warteschlangen und Plätze je Worker: Compose-Dienst → Deployment im Chart
WORKER = {"worker": "mandari-worker", "worker-heavy": "mandari-worker-heavy", "worker-live": "mandari-worker-live"}


def compose_dienste(text: str) -> dict[str, list[str]]:
    """Dienstname → Zeilen seines Blocks (nur der Abschnitt ``services:``)."""
    dienste: dict[str, list[str]] = {}
    aktuell: str | None = None
    in_services = False
    for zeile in text.replace("\r\n", "\n").split("\n"):
        if re.match(r"^\S", zeile):
            in_services = zeile.startswith("services:")
            aktuell = None
            continue
        if not in_services:
            continue
        if (treffer := re.match(r"^  ([a-z][a-z0-9-]*):", zeile)) is not None:
            aktuell = treffer.group(1)
            dienste[aktuell] = []
        elif aktuell is not None:
            dienste[aktuell].append(zeile)
    return dienste


def _argument(zeilen: list[str], schalter: str) -> str | None:
    """Wert hinter ``- --schalter`` in einer Befehlsliste (nächste Listenzeile)."""
    werte = [z.strip()[2:].strip().strip('"') for z in zeilen if z.strip().startswith("- ")]
    for nummer, eintrag in enumerate(werte[:-1]):
        if eintrag == schalter:
            return werte[nummer + 1]
    return None


def compose_warteschlangen(dienste: dict[str, list[str]]) -> dict[str, tuple[str | None, str | None]]:
    """Worker-Dienst → (--queues, --concurrency) aus docker-compose.yml."""
    return {name: (_argument(dienste[name], "--queues"), _argument(dienste[name], "--concurrency")) for name in WORKER}


def rendern() -> str:
    helm = os.environ.get("HELM", "helm")
    befehl = [
        helm,
        "template",
        "mandari",
        str(CHART),
        "--namespace",
        "mandari",
        "--set",
        "website.enabled=true",
        "--set",
        "website.host=www.example.org",
        "--set",
        "gotenberg.enabled=true",
        "--set",
        "webPublic.enabled=true",
    ]
    return subprocess.run(befehl, check=True, capture_output=True, text=True, encoding="utf-8").stdout


def chart_bausteine(gerendert: str) -> set[str]:
    """Komponenten-Labels und Containernamen aller gerenderten Objekte."""
    komponenten = set(re.findall(r"app\.kubernetes\.io/component: ([a-z0-9-]+)", gerendert))
    container = set(re.findall(r"^\s+- name: ([a-z0-9-]+)\s*$", gerendert, re.M))
    return komponenten | container


def chart_warteschlangen(gerendert: str) -> dict[str, tuple[str | None, str | None]]:
    """Deployment des Workers → (--queues, --concurrency) aus dem gerenderten Chart."""
    ergebnis: dict[str, tuple[str | None, str | None]] = {}
    for dokument in re.split(r"(?m)^---\s*$", gerendert.replace("\r\n", "\n")):
        if "kind: Deployment" not in dokument:
            continue
        name = re.search(r"^  name: (\S+)$", dokument, re.M)
        if name is None or name.group(1) not in WORKER.values():
            continue
        zeilen = dokument.split("\n")
        ergebnis[name.group(1)] = (_argument(zeilen, "--queues"), _argument(zeilen, "--concurrency"))
    return ergebnis


def abweichungen(compose_text: str, gerendert: str) -> list[str]:
    meldungen: list[str] = []
    dienste = compose_dienste(compose_text)
    bausteine = chart_bausteine(gerendert)
    for dienst in sorted(dienste):
        if dienst in AUSNAHMEN:
            continue
        ziel = ZUORDNUNG.get(dienst)
        if ziel is None:
            meldungen.append(
                f"Compose-Dienst „{dienst}“ hat im Chart keine Entsprechung: in ZUORDNUNG oder AUSNAHMEN eintragen"
            )
        elif ziel not in bausteine:
            meldungen.append(f"Compose-Dienst „{dienst}“: Baustein „{ziel}“ fehlt im gerenderten Chart")
    for dienst in sorted(set(AUSNAHMEN) | set(ZUORDNUNG)):
        if dienst not in dienste:
            meldungen.append(f"„{dienst}“ steht in der Zuordnung, aber nicht mehr in docker-compose.yml")

    compose_ws = compose_warteschlangen(dienste)
    chart_ws = chart_warteschlangen(gerendert)
    for dienst, deployment in WORKER.items():
        if deployment not in chart_ws:
            meldungen.append(f"Deployment {deployment} fehlt im Chart")
            continue
        if compose_ws[dienst] != chart_ws[deployment]:
            meldungen.append(
                f"{dienst}: Compose bedient (--queues, --concurrency) {compose_ws[dienst]}, "
                f"das Chart {chart_ws[deployment]}"
            )
    return meldungen


def main() -> int:
    meldungen = abweichungen(COMPOSE.read_text(encoding="utf-8"), rendern())
    for meldung in meldungen:
        print(meldung)
    if meldungen:
        print("Compose und Helm-Chart laufen auseinander (deploy/kubernetes/dienste_abgleichen.py).", file=sys.stderr)
        return 1
    print("Compose-Dienste und Chart-Bausteine stimmen überein.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
