# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ratchet für Rechteprüfungen in Session außerhalb der zentralen Prüfung (Issue #773).

Sichtbarkeit von Nichtöffentlichem und Rollenrechte prüft Session an einer Stelle
(``apps/session/rechte/pruefung.py`` mit ``darf()`` und den Listenfiltern, darauf aufbauend ``visibility.py`` und
``permissions.py``; ADR ``docs/adr/20261003-rechte-mit-geltungsbereich.md``). Dieses Skript zählt je Datei, was
daneben noch selbst prüft, in zwei Abschnitten der Baseline:

- ``oe_noe``: direkte Ö/NÖ-Prüfungen im Code von Session und in der Abbildung für die Schnittstelle
  (``hub/ris/mapping/session.py``): gelesenes ``.is_public``, Suchbedingungen auf ``is_public`` (als Argument von
  ``filter``/``exclude``/``get``/``Q``/``When`` oder als Zeichenkette ``…__is_public``) und die bisherigen
  NÖ-Rechtenamen ``view_non_public_meetings``/``view_non_public_papers``.
- ``am_katalog_vorbei``: Rollenrechte, die am Rechtekatalog vorbei geprüft werden (Kommentar zu #773): Abfragen über
  ``roles__is_admin``/``roles__can_…``, ``.is_admin()``, ``role_permissions()``, ``is_admin_user()`` und
  ``has_permission()`` direkt an einer Rolle.

Nicht gezählt werden die zentralen Module selbst, Tests, Migrationen und Schreibzugriffe (``obj.is_public = …``,
``create(is_public=…)``, Modellkonstruktoren).

Die Baseline ``scripts/session_rechte_baseline.json`` hält je Abschnitt und Datei den erlaubten Höchststand fest. Das
Skript schlägt fehl, wenn eine Datei mehr Prüfungen hat als erlaubt oder eine neue Datei Prüfungen bekommt, und wenn
Prüfungen abgebaut sind, die Baseline aber noch den alten Stand hat (dann ``--update`` und mitcommitten). ``--update``
senkt nur. Wandert Code samt Prüfung in eine andere Datei, geht das nur über eine sichtbare Änderung der Baseline von
Hand; die Summe darf dabei nicht steigen. ``--json`` gibt den aktuellen Stand aus.

Aufruf aus dem Repo-Root:  python scripts/check_session_rechte_ratchet.py [--update] [--json]
"""

from __future__ import annotations

import ast
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
PROJECT = ROOT / "mandari"
BASELINE = ROOT / "scripts" / "session_rechte_baseline.json"

#: Die zentrale Prüfung (Dateien oder Verzeichnisse mit „/“ am Ende, relativ zu ``mandari/``)
ZENTRAL = (
    "apps/session/rechte/",
    "apps/session/visibility.py",
    "apps/session/permissions.py",
)
#: Weitere Dateien außerhalb von ``apps/session``, die je Abschnitt mitzählen
WEITERE: dict[str, tuple[str, ...]] = {
    "oe_noe": ("hub/ris/mapping/session.py",),
    "am_katalog_vorbei": ("apps/accounts/two_factor_policy.py",),
}
SKIPPED_DIRS = {"migrations", "tests", "tests_e2e", "node_modules", "static", "staticfiles", "media", "__pycache__"}

#: Bisherige NÖ-Rechtenamen und ihre Konstanten
NOE_NAMEN = frozenset({"view_non_public_meetings", "view_non_public_papers"})
NOE_KONSTANTEN = frozenset({"NON_PUBLIC_MEETINGS", "NON_PUBLIC_PAPERS"})
#: Aufrufe, deren Schlüsselwörter Suchbedingungen sind
SUCHAUFRUFE = frozenset({"filter", "exclude", "get", "Q", "When", "get_object_or_404", "first_or_404"})
#: Funktionen, die Rollenrechte am Katalog vorbei auflösen
ROLLENFUNKTIONEN = frozenset({"role_permissions", "is_admin_user"})


def _betrieb(relative: Path) -> bool:
    """Betriebscode: keine Tests, Migrationen, E2E-Tests oder Hilfsdateien der Tests."""
    parts = relative.parts
    if not parts or any(part in SKIPPED_DIRS or part.startswith(".") for part in parts[:-1]):
        return False
    name = parts[-1]
    return not (name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py")


def _zentral(pfad: str) -> bool:
    return any(pfad.startswith(eintrag) if eintrag.endswith("/") else pfad == eintrag for eintrag in ZENTRAL)


def _auswahl(section: str) -> Callable[[Path], bool]:
    def zaehlt(relative: Path) -> bool:
        pfad = relative.as_posix()
        if not _betrieb(relative) or _zentral(pfad):
            return False
        return pfad.startswith("apps/session/") or pfad in WEITERE[section]

    return zaehlt


def _name(func: ast.expr) -> str:
    """Name einer aufgerufenen Funktion oder Methode (``qs.filter`` → ``filter``)."""
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _empfaenger(func: ast.expr) -> str:
    """Name des Objekts, an dem eine Methode aufgerufen wird (``self.role.has_permission`` → ``role``)."""
    if not isinstance(func, ast.Attribute):
        return ""
    return _name(func.value)


def _ist_lookup(wert: str) -> bool:
    return wert == "is_public" or wert.endswith("__is_public")


def count_oe_noe(source: str) -> int:
    """Direkte Ö/NÖ-Prüfungen in einem Modul."""
    count = 0
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute) and node.attr == "is_public" and isinstance(node.ctx, ast.Load):
            count += 1
        elif isinstance(node, ast.Call) and _name(node.func) in SUCHAUFRUFE:
            count += sum(1 for kw in node.keywords if kw.arg is not None and _ist_lookup(kw.arg))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value in NOE_NAMEN or node.value.endswith("__is_public"):
                count += 1
        elif isinstance(node, ast.JoinedStr):
            teile = [t.value for t in node.values if isinstance(t, ast.Constant) and isinstance(t.value, str)]
            # f"{prefix}is_public": der letzte feste Teil endet auf „is_public“ (nicht schon als „…__is_public“ gezählt)
            if teile and teile[-1].endswith("is_public") and not teile[-1].endswith("__is_public"):
                count += 1
        elif isinstance(node, ast.Name) and node.id in NOE_KONSTANTEN and isinstance(node.ctx, ast.Load):
            count += 1
    return count


def count_am_katalog_vorbei(source: str) -> int:
    """Rollenrechte am Rechtekatalog vorbei in einem Modul."""
    count = 0
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.keyword) and node.arg and node.arg.startswith(("roles__is_admin", "roles__can_")):
            count += 1
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value.startswith(("roles__is_admin", "roles__can_")):
                count += 1
        elif isinstance(node, ast.Call):
            name = _name(node.func)
            if name == "is_admin" and isinstance(node.func, ast.Attribute) and not node.args and not node.keywords:
                count += 1
            elif name in ROLLENFUNKTIONEN:
                count += 1
            elif name == "has_permission" and any(t in _empfaenger(node.func).lower() for t in ("role", "rolle")):
                count += 1
    return count


#: Abschnitte der Baseline mit ihrer Zählregel
SECTIONS: dict[str, Callable[[str], int]] = {"oe_noe": count_oe_noe, "am_katalog_vorbei": count_am_katalog_vorbei}
#: Beschriftung je Abschnitt in der Ausgabe
LABELS = {
    "oe_noe": "Direkte Ö/NÖ-Prüfungen",
    "am_katalog_vorbei": "Rollenrechte am Rechtekatalog vorbei",
}


def measure(project: Path | None = None, section: str = "oe_noe") -> dict[str, int]:
    """Prüfungen je Datei eines Abschnitts (nur Dateien mit mindestens einer), sortiert nach Pfad."""
    project = project or PROJECT
    zaehlt, zaehlen = _auswahl(section), SECTIONS[section]
    result: dict[str, int] = {}
    for path in sorted(project.rglob("*.py")):
        relative = path.relative_to(project)
        if not zaehlt(relative):
            continue
        count = zaehlen(path.read_text(encoding="utf-8"))
        if count:
            result[relative.as_posix()] = count
    return result


def compare(current: dict[str, int], baseline: dict[str, int]) -> tuple[list[str], list[str]]:
    """(Verstöße, abgebaute Prüfungen ohne nachgezogene Baseline)."""
    violations: list[str] = []
    lowered: list[str] = []
    for name, count in current.items():
        allowed = baseline.get(name)
        if allowed is None:
            violations.append(f"{name}: {count} neue Prüfungen (Datei steht nicht in der Baseline)")
        elif count > allowed:
            violations.append(f"{name}: {count} Prüfungen, erlaubt {allowed}")
    for name, allowed in baseline.items():
        count = current.get(name, 0)
        if count < allowed:
            lowered.append(f"{name}: {count} statt {allowed}")
    return violations, lowered


def lowered_baseline(current: dict[str, int], baseline: dict[str, int]) -> dict[str, int]:
    """Neue Baseline: je Datei der kleinere Wert, Dateien ohne Prüfungen entfallen, nichts kommt hinzu."""
    return {name: min(allowed, current.get(name, 0)) for name, allowed in baseline.items() if current.get(name, 0)}


def _read(path: Path) -> dict[str, Any]:
    return dict(json.loads(path.read_text(encoding="utf-8"))) if path.exists() else {}


def load_baseline(path: Path | None = None, section: str = "oe_noe") -> dict[str, int]:
    """Erlaubter Stand je Datei eines Abschnitts; ein fehlender Abschnitt ist leer."""
    werte = _read(path or BASELINE).get(section) or {}
    return {str(name): int(count) for name, count in werte.items()}


def write_baseline(files: dict[str, int], path: Path | None = None, section: str = "oe_noe") -> None:
    """Schreibt einen Abschnitt der Baseline; die anderen Abschnitte bleiben, wie sie sind."""
    path = path or BASELINE
    data = _read(path)
    data["beschreibung"] = (
        "Rechteprüfungen in Session außerhalb der zentralen Prüfung je Datei: oe_noe direkte Ö/NÖ-Prüfungen, "
        "am_katalog_vorbei Rollenrechte am Rechtekatalog vorbei; dürfen nur sinken "
        "(scripts/check_session_rechte_ratchet.py, Issue #773)."
    )
    data[section] = dict(sorted(files.items()))
    geordnet = {key: data[key] for key in ("beschreibung", *SECTIONS) if key in data}
    path.write_text(json.dumps(geordnet, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main(argv: list[str]) -> int:
    current = {section: measure(section=section) for section in SECTIONS}
    if "--json" in argv:
        stand = {section: {"summe": sum(werte.values()), "files": werte} for section, werte in current.items()}
        print(json.dumps(stand, indent=2, ensure_ascii=False))
        return 0
    ergebnis = 0
    for section in SECTIONS:
        baseline = load_baseline(section=section)
        violations, lowered = compare(current[section], baseline)
        if "--update" in argv:
            write_baseline(lowered_baseline(current[section], baseline), section=section)
            print(f"Baseline nachgezogen ({section}): {BASELINE.relative_to(ROOT).as_posix()}")
            baseline = load_baseline(section=section)
            lowered = []
        total, allowed_total = sum(current[section].values()), sum(baseline.values())
        print(f"{LABELS[section]} außerhalb der zentralen Prüfung: {total} (Baseline {allowed_total})")
        if violations:
            print(
                "\nNeue Prüfungen – bitte die zentrale Prüfung nutzen (apps/session/rechte/pruefung.py: darf(), "
                "visible_to(), Listenfilter; bei Bedarf dort ergänzen):"
            )
            print("\n".join(f"- {line}" for line in violations))
            ergebnis = 1
        elif lowered:
            print("\nPrüfungen abgebaut, Baseline noch auf altem Stand. Bitte festschreiben:")
            print("  python scripts/check_session_rechte_ratchet.py --update  (und die Baseline mitcommitten)")
            print("\n".join(f"- {line}" for line in lowered))
            ergebnis = 1
    if ergebnis == 0:
        print("OK: keine neuen Rechteprüfungen außerhalb der zentralen Prüfung.")
    return ergebnis


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
