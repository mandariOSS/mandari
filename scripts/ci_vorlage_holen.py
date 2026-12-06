# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fertig migrierte Datenbankvorlagen aus dem Vorrat der CI holen (Issue #1315).

    python scripts/ci_vorlage_holen.py NAME ZIELVERZEICHNIS

``.github/workflows/testvorlage.yml`` migriert bei jeder Änderung der Migrationen auf dev einmal und legt das
Ergebnis als Artefakt ``NAME`` ab (``testvorlage-<Prüfsumme der Migrationen, Abhängigkeiten und Einstellungen>``).
Die Jobs der CI holen das Artefakt hier ab, statt selbst rund 100 Sekunden zu migrieren. Die Prüfsumme im Namen
bestimmt, ob es zum Arbeitsstand passt; die Skripte, die die Vorlagen einspielen, prüfen zusätzlich den
Fingerabdruck der Migrationsdateien (``scripts/testdb_vorlage.py``, ``scripts/build_smoke_db_template.py``).

Angenommen wird nur ein Artefakt, das ein Lauf im eigenen Repository auf dem Zweig dev (oder main) abgelegt hat:
Ein Pull Request aus einem Fork kann ein Artefakt gleichen Namens ablegen, sein Lauf gehört aber zum Fork.

Das Skript scheitert nie: Ohne Artefakt, ohne Token oder bei einem Netzfehler endet es mit 0 und einer Meldung,
und der Job migriert wie bisher. Braucht ``GH_TOKEN`` (Recht ``actions: read``) und ``GITHUB_REPOSITORY``.

Basis (Issue #1113): Mit ``--mit-basis`` holt das Skript, wenn es das Artefakt ``NAME`` nicht gibt, die Vorlage eines
der jüngsten Läufe von ``testvorlage.yml`` auf dev, auf deren Stand seither nur Migrationen hinzugekommen sind (Prüfsumme
je Migrationsdatei im Artefakt, ``scripts/_smoke_db.py``). ``scripts/testdb_vorlage.py`` spielt sie ein und zieht die
neuen Migrationen nach, statt ganz zu migrieren. Das betrifft jeden Pull Request und Queue-Eintrag mit neuer Migration:

    python scripts/ci_vorlage_holen.py --mit-basis NAME ZIELVERZEICHNIS

Ein Artefakt, das alle Jobs eines Laufs gleich verwenden müssen (Laufzeiten für die Aufteilung von "Test", Issue
#1113), wählt ein Job einmal und die anderen holen genau dieses:

    python scripts/ci_vorlage_holen.py --kennung NAME >> "$GITHUB_OUTPUT"      # kennung=<id> oder kennung=
    python scripts/ci_vorlage_holen.py --nach-kennung ID ZIELVERZEICHNIS        # scheitert, wenn es nicht gelingt
"""

from __future__ import annotations

import http.client
import io
import json
import os
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _smoke_db import MIGRATION_FILES_SUFFIX, migration_files, only_new_migrations  # noqa: E402

API = "https://api.github.com"
WURZEL = Path(__file__).resolve().parent.parent
#: Workflow, der den Vorrat ablegt, und wie viele seiner jüngsten Läufe als Basis in Frage kommen
VORRAT_WORKFLOW = "testvorlage.yml"
BASIS_KANDIDATEN = 3
#: Abbild der PostgreSQL-Vorlage im Artefakt (scripts/testdb_vorlage.py)
ABBILD = "testvorlage.dump"
ZWEIGE = ("dev", "main")
ZEITGRENZE = 60
#: Größtes Artefakt, das geladen wird (Bytes); die Vorlagen sind wenige Megabyte groß
HOECHSTENS = 200 * 1024 * 1024


def vertrauenswuerdig(artefakt: dict[str, Any]) -> bool:
    """Nicht abgelaufen und von einem Lauf des eigenen Repositorys auf dev oder main abgelegt."""
    lauf = artefakt.get("workflow_run") or {}
    return (
        not artefakt.get("expired", True)
        and lauf.get("head_branch") in ZWEIGE
        and lauf.get("repository_id") is not None
        and lauf.get("head_repository_id") == lauf.get("repository_id")
    )


def auswaehlen(artefakte: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Das jüngste vertrauenswürdige Artefakt."""
    passend = [a for a in artefakte if vertrauenswuerdig(a)]
    return max(passend, key=lambda a: a.get("created_at") or "") if passend else None


class _OhneTokenWeiter(urllib.request.HTTPRedirectHandler):
    """Weiterleitungen folgen, das Token aber nie an einen anderen Host geben.

    Der Abruf eines Artefakts leitet auf den Dateispeicher weiter (signierte Adresse auf einem anderen Host). urllib
    schickte die Kopfzeile ``Authorization`` sonst mit; der Speicher braucht sie nicht und lehnt sie teils ab.
    """

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        neu = super().redirect_request(req, fp, code, msg, headers, newurl)
        if neu is not None and urlsplit(newurl).netloc.lower() != urlsplit(req.full_url).netloc.lower():
            for name in list(neu.headers):
                if name.lower() == "authorization":
                    del neu.headers[name]
            neu.unredirected_hdrs.pop("Authorization", None)
        return neu


def _abruf(adresse: str, token: str) -> bytes:
    if not adresse.startswith("https://"):
        raise ValueError("Abruf nur über https")
    kopf = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "mandari-ci"}
    if token:
        kopf["Authorization"] = f"Bearer {token}"
    anfrage = urllib.request.Request(adresse, headers=kopf)  # noqa: S310 – https geprüft, Adresse der GitHub-API
    oeffner = urllib.request.build_opener(_OhneTokenWeiter)
    with oeffner.open(anfrage, timeout=ZEITGRENZE) as antwort:
        daten: bytes = antwort.read(HOECHSTENS + 1)
    if len(daten) > HOECHSTENS:
        raise ValueError("Artefakt größer als erwartet")
    return daten


def entpacken(archiv: bytes, ziel: Path) -> list[str]:
    """Nur einfache Dateinamen aus dem Archiv, nie Pfade (kein Schreiben außerhalb des Ziels)."""
    ziel.mkdir(parents=True, exist_ok=True)
    namen = []
    with zipfile.ZipFile(io.BytesIO(archiv)) as zip_datei:
        for eintrag in zip_datei.infolist():
            name = Path(eintrag.filename).name
            if eintrag.is_dir() or not name or name != eintrag.filename:
                continue
            (ziel / name).write_bytes(zip_datei.read(eintrag))
            namen.append(name)
    return sorted(namen)


def _juengstes(name: str, repository: str, token: str) -> dict[str, Any] | None:
    liste = json.loads(_abruf(f"{API}/repos/{repository}/actions/artifacts?name={name}&per_page=100", token))
    return auswaehlen(liste.get("artifacts") or [])


def _laden(artefakt: dict[str, Any], ziel: Path, repository: str, token: str) -> list[str]:
    return entpacken(_abruf(f"{API}/repos/{repository}/actions/artifacts/{int(artefakt['id'])}/zip", token), ziel)


def holen(
    name: str, ziel: Path, repository: str, token: str, *, mit_basis: bool = False, projekt: Path = WURZEL / "mandari"
) -> str:
    """Das Artefakt ``name``; ohne es mit ``mit_basis`` die jüngste taugliche Basis aus den letzten Läufen des Vorrats."""
    artefakt = _juengstes(name, repository, token)
    if artefakt is not None:
        namen = _laden(artefakt, ziel, repository, token)
        return f"Artefakt {name} vom {artefakt.get('created_at')} geholt: {', '.join(namen)}"
    if not mit_basis:
        return f"Kein Artefakt {name} im Vorrat"
    # Alle Artefakte des Vorrats heißen testvorlage-<Prüfsumme>
    praefix = name.rsplit("-", 1)[0] + "-"
    for kandidat in basis_kandidaten(repository, token, praefix):
        with tempfile.TemporaryDirectory() as zwischen:
            namen = _laden(kandidat, Path(zwischen), repository, token)
            if not als_basis_tauglich(Path(zwischen), projekt):
                print(f"{kandidat.get('name')}: seither sind Migrationen geändert oder entfernt, keine Basis")
                continue
            ziel.mkdir(parents=True, exist_ok=True)
            for datei in namen:
                shutil.move(str(Path(zwischen) / datei), str(ziel / datei))
        return (
            f"Kein Artefakt {name} im Vorrat; Basis {kandidat.get('name')} vom {kandidat.get('created_at')} geholt "
            f"(auf ihrem Stand fehlen nur neue Migrationen): {', '.join(namen)}"
        )
    return (
        f"Kein Artefakt {name} im Vorrat, keine Basis unter den letzten {BASIS_KANDIDATEN} Läufen von {VORRAT_WORKFLOW}"
    )


def basis_kandidaten(repository: str, token: str, praefix: str) -> list[dict[str, Any]]:
    """Vertrauenswürdige Vorrat-Artefakte der jüngsten erfolgreichen Läufe von testvorlage.yml auf dev, jüngste zuerst."""
    laeufe = (
        json.loads(
            _abruf(
                f"{API}/repos/{repository}/actions/workflows/{VORRAT_WORKFLOW}/runs"
                f"?branch=dev&status=success&per_page={BASIS_KANDIDATEN}",
                token,
            )
        ).get("workflow_runs")
        or []
    )
    kandidaten = []
    for lauf in sorted(laeufe, key=lambda lauf: lauf.get("created_at") or "", reverse=True)[:BASIS_KANDIDATEN]:
        artefakte = json.loads(_abruf(f"{API}/repos/{repository}/actions/runs/{int(lauf['id'])}/artifacts", token))
        kandidaten += [
            a
            for a in artefakte.get("artifacts") or []
            if str(a.get("name", "")).startswith(praefix) and vertrauenswuerdig(a)
        ]
    return kandidaten


def als_basis_tauglich(verzeichnis: Path, projekt: Path) -> bool:
    """Liegt im Verzeichnis ein Abbild, auf dessen Stand seither nur Migrationen hinzugekommen sind?"""
    dateien = verzeichnis / (ABBILD + MIGRATION_FILES_SUFFIX)
    if not (verzeichnis / ABBILD).is_file() or not dateien.is_file():
        return False
    try:
        basis = json.loads(dateien.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(basis, dict) and only_new_migrations(basis, migration_files(projekt))


def kennung(name: str, repository: str, token: str) -> str:
    """Kennung des jüngsten vertrauenswürdigen Artefakts ``name``; leer, wenn es keins gibt oder die API nicht antwortet.

    Für Artefakte, die mehrere Jobs eines Laufs gleich verwenden müssen (Laufzeiten für die Aufteilung von "Test",
    Issue #1113): Ein Job wählt, die anderen holen genau dieses mit ``--nach-kennung``.
    """
    try:
        artefakt = _juengstes(name, repository, token)
    except (OSError, ValueError, KeyError, http.client.HTTPException) as fehler:
        print(f"Artefakt {name} nicht ermittelt ({type(fehler).__name__}: {fehler})", file=sys.stderr)
        return ""
    if artefakt is None:
        print(f"Kein Artefakt {name} im Vorrat", file=sys.stderr)
        return ""
    print(
        f"Artefakt {name} vom {artefakt.get('created_at')} (Lauf {artefakt['workflow_run'].get('id')})", file=sys.stderr
    )
    return str(int(artefakt["id"]))


#: Pausen zwischen den Versuchen von ``nach_kennung`` (Sekunden): kurze Störungen und Drosselung der API überbrücken
PAUSEN = (5.0, 20.0)


def nach_kennung(artefakt_id: str, ziel: Path, repository: str, token: str, pausen: tuple[float, ...] = PAUSEN) -> str:
    """Genau das Artefakt ``artefakt_id`` holen; scheitert laut (anders als ``holen``), wenn das nicht gelingt."""
    if not artefakt_id.isdigit():
        raise ValueError(f"Kennung eines Artefakts erwartet, nicht {artefakt_id!r}")
    letzter: Exception | None = None
    versuche = len(pausen) + 1
    for versuch in range(versuche):
        if versuch:
            time.sleep(pausen[versuch - 1])
        try:
            artefakt = json.loads(_abruf(f"{API}/repos/{repository}/actions/artifacts/{artefakt_id}", token))
            if not vertrauenswuerdig(artefakt):
                raise ValueError(f"Artefakt {artefakt_id} ist abgelaufen oder stammt nicht von dev oder main")
            namen = entpacken(_abruf(f"{API}/repos/{repository}/actions/artifacts/{artefakt_id}/zip", token), ziel)
            return f"Artefakt {artefakt.get('name')} vom {artefakt.get('created_at')} geholt: {', '.join(namen)}"
        except (OSError, KeyError, http.client.HTTPException, zipfile.BadZipFile, json.JSONDecodeError) as fehler:
            letzter = fehler
    raise OSError(f"Artefakt {artefakt_id} nach {versuche} Versuchen nicht geholt: {letzter}")


def main(argv: list[str]) -> int:
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("GH_TOKEN", "")
    if len(argv) == 2 and argv[0] == "--kennung":
        # Ausgabe für $GITHUB_OUTPUT; ohne Repository oder Token bleibt die Kennung leer
        print(f"kennung={kennung(argv[1], repository, token) if repository and token else ''}")
        return 0
    if len(argv) == 3 and argv[0] == "--nach-kennung":
        print(nach_kennung(argv[1], Path(argv[2]), repository, token))
        return 0
    mit_basis = len(argv) == 3 and argv[0] == "--mit-basis"
    if mit_basis:
        argv = argv[1:]
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    name, ziel = argv[0], Path(argv[1])
    if not repository or not token:
        print("Vorrat übersprungen: GITHUB_REPOSITORY oder GH_TOKEN fehlt")
        return 0
    try:
        print(holen(name, ziel, repository, token, mit_basis=mit_basis))
    except (OSError, ValueError, KeyError, http.client.HTTPException, zipfile.BadZipFile) as fehler:
        # urllib.error.URLError ist ein OSError; json.JSONDecodeError ein ValueError
        print(f"Vorrat nicht erreichbar ({type(fehler).__name__}: {fehler}), der Job migriert selbst")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
