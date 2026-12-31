# SPDX-License-Identifier: AGPL-3.0-or-later
"""
DMS-Anbindung von Session gegen fremde Maßstäbe prüfen (Issue #154).

    python scripts/dms_nachweis.py [--ablage VERZEICHNIS]

- **xdomea 4.0.0:** die Abgabe an das DMS (0401) und das Aussonderungspaket (0503) gegen die amtlichen
  Schemadateien aus dem XRepository, samt eingebundener Schemata (XÖV-Basisnachricht, DIN 91379).
- **CMIS 1.1:** Vorgangs- und Sitzungsakte über den Ausgangsadapter an Apache Chemistry OpenCMIS (InMemory-Server),
  dann von außen nachgesehen: Ordner, Dokumente, Inhalte, keine Doppelablage, neue Fassung.

Das Skript lädt beides in festgelegter Fassung, prüft die SHA-256, startet den Server auf diesem Rechner (Java ab
Version 8, nur ``127.0.0.1``), ruft ``pytest tests_dms`` auf und beendet ihn. Die Schemadateien liegen nicht im
Repository: Sie stehen teils unter CC BY-ND 4.0. ``--ablage`` behält die Dateien für den nächsten Lauf (in der CI der
Zwischenspeicher). Neue Fassungen übernimmt man bewusst: Adresse und Prüfsumme in ``DATEIEN`` ändern.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

WURZEL = Path(__file__).resolve().parent.parent
_XDOMEA = "https://www.xrepository.de/api/xrepository/urn:xoev-de:xdomea:kosit:standard:xdomea_4.0.0:xmlschema:datei:"
_XOEV = "http://xoev.de/schemata"
_MAVEN = "https://repo1.maven.org/maven2"

#: Name in der Ablage -> (Adresse, SHA-256)
DATEIEN: dict[str, tuple[str, str]] = {
    **{
        f"xsd/{name}": (_XDOMEA + name, pruefsumme)
        for name, pruefsumme in {
            "xdomea-Baukasten.xsd": "f48441f00bf59749b5592cdeb9d7787bebfb731ba3eee9967e53d756b737b06e",
            "xdomea-Datentypen.xsd": "e3c035f82b17d152a38e68fb892f282c60e8ba060596f0d2e49d2ee24e3aa924",
            "xdomea-Nachrichten-AbgabeDurchfuehren.xsd": (
                "518c661cfad63044a4c5bdc1298f5f040d25bd81b88ffb5cec2908223a7bd6d1"
            ),
            "xdomea-Nachrichten-AussonderungDurchfuehren.xsd": (
                "64d068521c83d77d76933ebab7a6877165e6c29b4754fd6074607a9b75617c2f"
            ),
            "xdomea-Typen-AbgabeDurchfuehren.xsd": "ef09d6d3b440dc8b5337e149156a57b01311920d355761b630a2b7a0f1fde574",
            "xdomea-Typen-AussonderungDurchfuehren.xsd": (
                "cfa2768782c9dfff28ba8628f060077a80aa8ba8e733b419710f23ea191c6638"
            ),
        }.items()
    },
    "xsd/xoev-basisnachricht-unqualified-g2g_1.1.xsd": (
        f"{_XOEV}/basisnachricht/unqualified/g2g/1_1/xoev-basisnachricht-unqualified-g2g_1.1.xsd",
        "8baa3f188b8255dcf185914441d578174d51e7fdabf57888f50f76fc734fdbb6",
    ),
    "xsd/xoev-code.xsd": (
        f"{_XOEV}/code/1_0/xoev-code.xsd",
        "afe77061aaba798b9a2f8c5156d42176cf7dae10bdce9b51d31dbe2794a34395",
    ),
    "xsd/din-norm-91379-datatypes.xsd": (
        "https://xoev.de/schemata/din/91379/2022-08/din-norm-91379-datatypes.xsd",
        "9f5d22ca5bcd1a2adb8262cae3f464269b41d0f86e188a36538fac12b9e15fd0",
    ),
    "cmis/opencmis-inmemory.war": (
        f"{_MAVEN}/org/apache/chemistry/opencmis/chemistry-opencmis-server-inmemory/1.1.0/"
        "chemistry-opencmis-server-inmemory-1.1.0.war",
        "e64213571d416a5ff03a923693b97bb32d680b353af40d6807ce007197ae71d9",
    ),
    "cmis/webapp-runner.jar": (
        f"{_MAVEN}/com/heroku/webapp-runner/9.0.125.0/webapp-runner-9.0.125.0.jar",
        "86912585c48f7ecc19c1e86fba0fab9a0c01c53ac2b0810640892c4472b84a45",
    ),
}
#: Der Server bringt auch SOAP mit, das Klassen aus Java 8 braucht; mandari nutzt nur das Browser Binding
WEB_XML = """<?xml version="1.0" encoding="UTF-8"?>
<web-app version="3.1" metadata-complete="true" xmlns="http://xmlns.jcp.org/xml/ns/javaee">
  <listener>
    <listener-class>org.apache.chemistry.opencmis.server.impl.CmisRepositoryContextListener</listener-class>
  </listener>
  <servlet>
    <servlet-name>cmisbrowser</servlet-name>
    <servlet-class>org.apache.chemistry.opencmis.server.impl.browser.CmisBrowserBindingServlet</servlet-class>
    <init-param>
      <param-name>callContextHandler</param-name>
      <param-value>org.apache.chemistry.opencmis.server.shared.BasicAuthCallContextHandler</param-value>
    </init-param>
    <load-on-startup>1</load-on-startup>
  </servlet>
  <servlet-mapping>
    <servlet-name>cmisbrowser</servlet-name>
    <url-pattern>/browser/*</url-pattern>
  </servlet-mapping>
</web-app>
"""
#: So lange darf der Server zum Starten brauchen (Sekunden)
STARTFRIST = 120


def laden(ablage: Path) -> None:
    """Fehlende oder veränderte Dateien laden; passt die Prüfsumme danach nicht, endet der Lauf."""
    for name, (adresse, pruefsumme) in DATEIEN.items():
        datei = ablage / name
        inhalt = datei.read_bytes() if datei.is_file() else b""
        if hashlib.sha256(inhalt).hexdigest() == pruefsumme:
            continue
        inhalt = _abrufen(adresse)
        if hashlib.sha256(inhalt).hexdigest() != pruefsumme:
            raise SystemExit(f"Prüfsumme stimmt nicht: {adresse}")
        datei.parent.mkdir(parents=True, exist_ok=True)
        datei.write_bytes(inhalt)


def _abrufen(adresse: str) -> bytes:
    letzter: Exception | None = None
    for versuch in range(3):
        anfrage = urllib.request.Request(  # noqa: S310 – feste Adressen aus diesem Skript
            adresse, headers={"User-Agent": "mandari-dms-nachweis"}
        )
        try:
            with urllib.request.urlopen(anfrage, timeout=120) as antwort:  # noqa: S310
                return bytes(antwort.read())
        except (urllib.error.URLError, http.client.HTTPException, ConnectionError, TimeoutError) as fehler:
            letzter = fehler
            time.sleep(2 * (versuch + 1))
    raise SystemExit(f"{adresse} nicht erreichbar: {letzter}")


def _nur_browser_binding(war: Path, ziel: Path) -> Path:
    """Kopie der Webanwendung mit ``WEB_XML``."""
    with zipfile.ZipFile(war) as quelle, zipfile.ZipFile(ziel, "w", zipfile.ZIP_DEFLATED) as kopie:
        for eintrag in quelle.infolist():
            if eintrag.filename != "WEB-INF/web.xml":
                kopie.writestr(eintrag, quelle.read(eintrag))
        kopie.writestr("WEB-INF/web.xml", WEB_XML)
    return ziel


def _java() -> str:
    """Das Java selbst: ``java`` im Pfad ist unter Windows oft nur ein Starter, dessen Kind ``terminate`` überlebt."""
    starter = shutil.which("java")
    if starter is None:
        raise SystemExit("Java fehlt (ab Version 8); der CMIS-Server braucht es.")
    angaben = subprocess.run(  # noqa: S603
        [starter, "-XshowSettings:properties", "-version"], capture_output=True, text=True, check=True
    ).stderr
    heimat = next(zeile.split("=", 1)[1].strip() for zeile in angaben.splitlines() if "java.home =" in zeile)
    return str(Path(heimat) / "bin" / "java")


def _freier_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _warten(server: subprocess.Popen[bytes], adresse: str) -> None:
    ende = time.monotonic() + STARTFRIST
    while time.monotonic() < ende:
        if server.poll() is not None:
            raise SystemExit(f"Der CMIS-Server ist beendet (Exit {server.returncode}).")
        try:
            with urllib.request.urlopen(adresse, timeout=5):  # noqa: S310 – eigener Server auf 127.0.0.1
                return
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            time.sleep(1)
    raise SystemExit(f"Der CMIS-Server antwortet nach {STARTFRIST} s nicht wie erwartet.")


def main() -> int:
    argumente = argparse.ArgumentParser(description="DMS-Anbindung gegen xdomea-Schema und CMIS-Server prüfen")
    argumente.add_argument(
        "--ablage", type=Path, help="Verzeichnis für die geladenen Dateien (sonst nur für diesen Lauf)"
    )
    args = argumente.parse_args()
    java = _java()
    # Der Server hält unter Windows seine Dateien noch einen Moment fest
    with tempfile.TemporaryDirectory(prefix="mandari_dms_", ignore_cleanup_errors=True) as arbeit:
        ablage = (args.ablage or Path(arbeit) / "ablage").resolve()
        laden(ablage)
        port = _freier_port()
        adresse = f"http://127.0.0.1:{port}/inmemory/browser"
        war = _nur_browser_binding(ablage / "cmis/opencmis-inmemory.war", Path(arbeit) / "cmis.war")
        protokoll = Path(arbeit) / "server.log"
        with protokoll.open("wb") as ausgabe:
            server = subprocess.Popen(  # noqa: S603 – feste Argumente
                [
                    java,
                    "-Xmx400m",
                    "-jar",
                    str(ablage / "cmis/webapp-runner.jar"),
                    "--port",
                    str(port),
                    "-Aaddress=127.0.0.1",
                    "--path",
                    "/inmemory",
                    str(war),
                ],
                cwd=arbeit,
                stdout=ausgabe,
                stderr=subprocess.STDOUT,
            )
            try:
                _warten(server, adresse)
                return subprocess.run(  # noqa: S603
                    [sys.executable, "-m", "pytest", "tests_dms", "-q", "-p", "no:cacheprovider", "--no-migrations"],
                    cwd=WURZEL / "mandari",
                    env=os.environ | {"DMS_NACHWEIS_SCHEMA": str(ablage / "xsd"), "DMS_NACHWEIS_CMIS": adresse},
                    check=False,
                ).returncode
            except SystemExit:
                print(protokoll.read_text("utf-8", "replace")[-4000:], file=sys.stderr)
                raise
            finally:
                server.terminate()
                server.wait(timeout=30)


if __name__ == "__main__":
    sys.exit(main())
