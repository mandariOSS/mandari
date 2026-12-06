# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Teile des Jobs "Test" und den Job "Migrationstests" zusammen prüfen (Issue #935).

    python scripts/ci_testteile.py VERZEICHNIS --teile 6 [--migrationen-noetig true|false]
                                   [--testwurzel mandari] [--dauern-ausgabe DATEI] [--zusammenfassung DATEI]

VERZEICHNIS enthält je Job ein Unterverzeichnis mit ``auswahl.json`` und ``ergebnis.json`` (geschrieben von
``mandari/apps/common/tests/testlauf.py`` mit ``--teil-protokoll``). Geprüft wird:

- Es gibt genau die Teile 1 bis N, alle mit derselben Sammlung (``alle``) und denselben Kandidaten.
- Die Teile sind überschneidungsfrei und ergeben zusammen genau die Kandidaten; Kandidaten und Migrationstests
  ergeben zusammen genau die Sammlung. So kann kein Test zwischen den Teilen verloren gehen.
- Jede Testdatei gehört je Job zu genau einem Teil (verteilt werden ganze Dateien, Issue #1113).
- Mit ``--testwurzel``: Jede Testdatei unter diesem Verzeichnis (Muster ``python_files`` aus ``pyproject.toml``, mit
  mindestens einer Testfunktion oder -klasse, ohne ``tests_e2e``) ist gesammelt worden. Eine Datei, die pytest nicht
  sammelt (falscher Name, Abbruch beim Import, übersprungenes Modul), liefe sonst in keinem Teil, ohne dass es auffällt.
- Jeder ausgewählte Test hat ein Ergebnis, keiner ist fehlgeschlagen.
- Lief der Job "Migrationstests", hat er genau die Migrationstests ausgeführt. War er nötig, muss er gelaufen sein.

Die Tabelle (Tests je Teil) geht nach stdout und, falls angegeben, an die Zusammenfassung des Laufs.
``--dauern-ausgabe`` schreibt die gemessenen Sekunden je Datei im Format von ``mandari/testdauern.json``;
die CI legt sie als Artefakt ab, damit die Aufteilung bei Bedarf erneuert werden kann.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

HAUPTTEILE = "not migrationen"
MIGRATIONSTESTS = "migrationen"
#: python_files aus mandari/pyproject.toml
TESTDATEI = re.compile(r"test_.*\.py|.*_test\.py")
#: Verzeichnisse, in die pytest nicht absteigt (norecursedirs), und die Browsertests (eigener Job, --ignore=tests_e2e)
NICHT_GESAMMELT = re.compile(r"\..*|node_modules|venv|build|dist|.*\.egg|_darcs|CVS|\{arch\}|tests_e2e|__pycache__")
#: Testfunktion oder -klasse, wie pytest sie sammelt
TESTFUNKTION = re.compile(r"^\s*(?:async\s+)?def test|^class Test", re.MULTILINE)


def _lesen(pfad: Path) -> dict[str, Any]:
    daten: dict[str, Any] = json.loads(pfad.read_text(encoding="utf-8"))
    return daten


def _protokolle(verzeichnis: Path) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    gefunden = []
    for auswahl in sorted(verzeichnis.rglob("auswahl.json")):
        ergebnis = auswahl.with_name("ergebnis.json")
        gefunden.append(
            (auswahl.parent.name, _lesen(auswahl), _lesen(ergebnis) if ergebnis.is_file() else {"ergebnisse": {}})
        )
    return gefunden


def testdateien(wurzel: Path) -> set[str]:
    """Testdateien unter ``wurzel`` (relativ, wie in den Kennungen der Tests), die mindestens einen Test definieren."""
    gefunden: set[str] = set()
    for datei in wurzel.rglob("*.py"):
        relativ = datei.relative_to(wurzel)
        if not TESTDATEI.fullmatch(datei.name) or any(NICHT_GESAMMELT.fullmatch(t) for t in relativ.parts[:-1]):
            continue
        if TESTFUNKTION.search(datei.read_text(encoding="utf-8", errors="replace")):
            gefunden.add(relativ.as_posix())
    return gefunden


def _dateien_in_mehreren_teilen(gruppe: list[tuple[str, dict[str, Any], dict[str, Any]]]) -> list[str]:
    teile_je_datei: defaultdict[str, set[str]] = defaultdict(set)
    for name, auswahl, _ in gruppe:
        for kennung in auswahl["ausgewaehlt"]:
            teile_je_datei[kennung.split("::", 1)[0]].add(name)
    return sorted(datei for datei, namen in teile_je_datei.items() if len(namen) > 1)


def pruefen(
    verzeichnis: Path, teile: int, migrationen_noetig: bool, testwurzel: Path | None = None
) -> tuple[list[str], list[str], dict[str, float], float]:
    """Fehler, Tabellenzeilen, Sekunden je Datei (Hauptteile) und mittlere Dauer je Test."""
    fehler: list[str] = []
    zeilen = [
        "| Job | Tests | bestanden | übersprungen | fehlgeschlagen | Testzeit (s) |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    haupt = []
    migration = []
    for name, auswahl, ergebnis in _protokolle(verzeichnis):
        if auswahl.get("auswahl") == HAUPTTEILE:
            haupt.append((name, auswahl, ergebnis))
        elif auswahl.get("auswahl") == MIGRATIONSTESTS:
            migration.append((name, auswahl, ergebnis))
        else:
            fehler.append(f"{name}: unerwartete Auswahl -m {auswahl.get('auswahl')!r}")

    nummern = sorted(a["teil"] for _, a, _ in haupt)
    if nummern != list(range(1, teile + 1)) or any(a["teile"] != teile for _, a, _ in haupt):
        fehler.append(f"Teile {nummern} statt 1 bis {teile}")
    if not haupt:
        return [*fehler, "Keine Protokolle der Testteile gefunden"], zeilen, {}, 0.0

    alle = haupt[0][1]["alle"]
    kandidaten = haupt[0][1]["kandidaten"]
    migrationstests = haupt[0][1]["migrationstests"]
    for name, auswahl, _ in haupt[1:] + migration:
        if auswahl["alle"] != alle:
            fehler.append(f"{name}: andere Sammlung als {haupt[0][0]} ({len(auswahl['alle'])} statt {len(alle)})")
    for name, auswahl, _ in haupt[1:]:
        if auswahl["kandidaten"] != kandidaten:
            fehler.append(f"{name}: andere Kandidaten als {haupt[0][0]}")

    zaehler = Counter(kennung for _, auswahl, _ in haupt for kennung in auswahl["ausgewaehlt"])
    doppelt = sorted(k for k, n in zaehler.items() if n > 1)
    fehlend = sorted(set(kandidaten) - set(zaehler))
    fremd = sorted(set(zaehler) - set(kandidaten))
    for text, liste in (("in mehreren Teilen", doppelt), ("in keinem Teil", fehlend), ("kein Kandidat", fremd)):
        if liste:
            fehler.append(f"{len(liste)} Tests {text}, z. B. {liste[:3]}")
    if sorted([*kandidaten, *migrationstests]) != sorted(alle):
        fehler.append("Kandidaten der Teile und Migrationstests ergeben zusammen nicht die gesammelten Tests")
    # Verteilt werden ganze Dateien: Je Job steht jede Testdatei in genau einem Teil (Issue #1113)
    for bezeichnung, gruppe in (("Test", haupt), ("Migrationstests", migration)):
        geteilt = _dateien_in_mehreren_teilen(gruppe)
        if geteilt:
            fehler.append(f"{bezeichnung}: {len(geteilt)} Testdateien in mehreren Teilen, z. B. {geteilt[:3]}")
    if testwurzel is not None:
        gesammelt = {kennung.split("::", 1)[0] for kennung in alle}
        ungesammelt = sorted(testdateien(testwurzel) - gesammelt)
        if ungesammelt:
            fehler.append(
                f"{len(ungesammelt)} Testdateien hat pytest nicht gesammelt, sie liefen in keinem Teil, "
                f"z. B. {ungesammelt[:3]}"
            )

    dauern: dict[str, float] = {}
    gesamt = Counter[str]()
    jobs = [(f"Test, Teil {a['teil']}/{a['teile']}", n, a, e) for n, a, e in sorted(haupt, key=lambda t: t[1]["teil"])]
    jobs += [("Migrationstests", n, a, e) for n, a, e in migration]
    for bezeichnung, name, auswahl, ergebnis in jobs:
        ergebnisse: dict[str, str] = ergebnis["ergebnisse"]
        ohne = sorted(set(auswahl["ausgewaehlt"]) - set(ergebnisse))
        if ohne:
            fehler.append(f"{name}: {len(ohne)} ausgewählte Tests ohne Ergebnis, z. B. {ohne[:3]}")
        stand = Counter(ergebnisse.values())
        if stand["fehlgeschlagen"] or stand["fehler"]:
            fehler.append(f"{name}: {stand['fehlgeschlagen'] + stand['fehler']} Tests fehlgeschlagen")
        sekunden = sum(ergebnis.get("dauern", {}).values())
        zeilen.append(
            f"| {bezeichnung} | {len(auswahl['ausgewaehlt'])} | {stand['bestanden']} | {stand['uebersprungen']} "
            f"| {stand['fehlgeschlagen'] + stand['fehler']} | {sekunden:.0f} |"
        )
        gesamt.update(stand)
        gesamt["tests"] += len(auswahl["ausgewaehlt"])
        if auswahl.get("auswahl") == HAUPTTEILE:
            dauern.update(ergebnis.get("dauern", {}))

    if migration:
        ausgefuehrt = sorted(k for _, a, _ in migration for k in a["ausgewaehlt"])
        if ausgefuehrt != sorted(migrationstests):
            fehler.append(
                f"Job Migrationstests: {len(ausgefuehrt)} Tests statt der {len(migrationstests)} gekennzeichneten"
            )
    elif migrationen_noetig:
        fehler.append("Der Job Migrationstests war nötig, hat aber kein Protokoll geliefert")
    else:
        zeilen.append(f"| Migrationstests (nicht nötig, nicht ausgeführt) | {len(migrationstests)} | – | – | – | – |")

    zeilen.append(
        f"| **Summe** | **{gesamt['tests']}** von {len(alle)} gesammelten | {gesamt['bestanden']} "
        f"| {gesamt['uebersprungen']} | {gesamt['fehlgeschlagen'] + gesamt['fehler']} | |"
    )
    tests_haupt = sum(len(a["ausgewaehlt"]) for _, a, _ in haupt)
    je_test = sum(dauern.values()) / tests_haupt if tests_haupt else 1.0
    return fehler, zeilen, dauern, je_test


def migrationsdauern(verzeichnis: Path) -> tuple[dict[str, float], int]:
    """Sekunden je Datei aus den Teilen des Jobs Migrationstests und die Zahl ihrer Tests (Aufteilung, Issue #1113)."""
    dauern: dict[str, float] = {}
    tests = 0
    for _name, auswahl, ergebnis in _protokolle(verzeichnis):
        if auswahl.get("auswahl") == MIGRATIONSTESTS:
            dauern.update(ergebnis.get("dauern", {}))
            tests += len(auswahl.get("ausgewaehlt", []))
    return dauern, tests


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Teile des Jobs Test und den Job Migrationstests prüfen")
    parser.add_argument("verzeichnis", type=Path)
    parser.add_argument("--teile", type=int, required=True)
    parser.add_argument("--migrationen-noetig", choices=["true", "false"], default="false")
    parser.add_argument("--testwurzel", type=Path, help="Verzeichnis, in dem pytest sammelt (mandari)")
    parser.add_argument("--dauern-ausgabe", type=Path)
    parser.add_argument("--zusammenfassung", type=Path)
    args = parser.parse_args(argv)

    fehler, zeilen, dauern, je_test = pruefen(
        args.verzeichnis, args.teile, args.migrationen_noetig == "true", args.testwurzel
    )
    text = "\n".join(["### Tests je Teil (Issue #935)", "", *zeilen, ""])
    print(text)
    if args.zusammenfassung:
        with args.zusammenfassung.open("a", encoding="utf-8") as datei:
            datei.write(text + "\n")
    if args.dauern_ausgabe and dauern:
        daten: dict[str, Any] = {
            "_hinweis": "Sekunden je Testdatei aus einem CI-Lauf (scripts/ci_testteile.py); Grundlage von --teil",
            "je_test": round(je_test, 4),
            "dateien": {datei: round(sekunden, 1) for datei, sekunden in sorted(dauern.items())},
        }
        # Job Migrationstests in Teilen (Issue #1113): eigene Laufzeiten, die Tests dort dauern bis zu Minuten
        migration, migrationstests = migrationsdauern(args.verzeichnis)
        if migration and migrationstests:
            daten["je_migrationstest"] = round(sum(migration.values()) / migrationstests, 4)
            daten["migrationen"] = {datei: round(sekunden, 1) for datei, sekunden in sorted(migration.items())}
        args.dauern_ausgabe.write_text(json.dumps(daten, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for meldung in fehler:
        print(f"::error::{meldung}")
    return 1 if fehler else 0


if __name__ == "__main__":
    sys.exit(main())
