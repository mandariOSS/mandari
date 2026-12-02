# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Arbeitsliste für Stufe 2 der Installationsprofile: Was hindert ein Modul daran, abgeschaltet ohne Tabellen zu laufen?
(Issue #1594, ``docs/adr/20261128-installationsprofile.md``, Abschnitt 3)

    python manage.py installationsprofil_stufe2            # Liste je Modul
    python manage.py installationsprofil_stufe2 --json     # dasselbe für Skripte

In Stufe 1 bleiben die Apps eines abgeschalteten Moduls installiert. Sie dürfen ``INSTALLED_APPS`` erst verlassen, wenn
nichts außerhalb des Moduls mehr auf sie angewiesen ist. Der Bericht zählt je Modul mit eigenen Apps (``Modul.pakete``)
drei Arten von Hindernissen:

- **Fremdschlüssel** von Modellen außerhalb des Moduls auf Modelle des Moduls (auch 1:1 und n:m). Ohne die Tabellen
  des Moduls schlügen ihre Migrationen und Abfragen fehl.
- **Migrationen** außerhalb des Moduls, die von einer Migration des Moduls abhängen. Ohne seine Apps ist der Graph
  der Migrationen unvollständig, ``migrate`` bricht ab.
- **Importe** aus dem Bestand der import-linter-Verträge (``ignore_imports`` in ``pyproject.toml``) von außerhalb in
  das Modul. Jeder ist eine Stelle, die ohne das Modul nicht mehr laden würde.

Das Bürgerportal hat noch keine eigene App (A11); es steht mit diesem Hinweis in der Liste. Der Befehl liest nur den
Code und den Graphen der Migrationen, keine Datenbank, und beendet sich immer mit 0: Er prüft nichts, er zählt.
"""

from __future__ import annotations

import json
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand
from django.db.migrations.loader import MigrationLoader
from django.db.models import Model

from apps.common import module


def _gehoert(name: str, pakete: Iterable[str]) -> bool:
    return any(name == paket or name.startswith(f"{paket}.") for paket in pakete)


def fremdschluessel(pakete: tuple[str, ...]) -> list[str]:
    """Beziehungsfelder außerhalb von ``pakete``, die auf Modelle in ``pakete`` zeigen."""
    funde: list[str] = []
    for modell in apps.get_models():
        if _gehoert(modell.__module__, pakete):
            continue
        for feld in modell._meta.get_fields():
            ziel = getattr(feld, "related_model", None)
            if not getattr(feld, "is_relation", False) or getattr(feld, "auto_created", False) or ziel is None:
                continue
            if isinstance(ziel, type) and issubclass(ziel, Model) and _gehoert(ziel.__module__, pakete):
                funde.append(f"{modell._meta.label}.{feld.name} -> {ziel._meta.label}")
    return sorted(funde)


def migrationen(pakete: tuple[str, ...]) -> list[str]:
    """Migrationen außerhalb von ``pakete``, die von einer Migration in ``pakete`` abhängen."""
    paket_von = {config.label: config.name for config in apps.get_app_configs()}
    graph = MigrationLoader(None, ignore_no_migrations=True).graph
    funde: set[str] = set()
    for schluessel, knoten in graph.node_map.items():
        app_label, name = schluessel
        if _gehoert(paket_von.get(app_label, app_label), pakete):
            continue
        for eltern in knoten.parents:
            if _gehoert(paket_von.get(eltern.key[0], eltern.key[0]), pakete):
                funde.add(f"{app_label}.{name} -> {eltern.key[0]}.{eltern.key[1]}")
    return sorted(funde)


def _pyproject() -> Path | None:
    for kandidat in (Path(settings.BASE_DIR) / "pyproject.toml", Path(settings.BASE_DIR).parent / "pyproject.toml"):
        if kandidat.is_file() and "importlinter" in kandidat.read_text(encoding="utf-8"):
            return kandidat
    return None


def importe(pakete: tuple[str, ...], pfad: Path | None = None) -> list[str] | None:
    """Ausnahmen der import-linter-Verträge von außerhalb in ``pakete``; ``None`` ohne ``pyproject.toml`` (Image)."""
    pfad = pfad or _pyproject()
    if pfad is None:
        return None
    daten = tomllib.loads(pfad.read_text(encoding="utf-8"))
    vertraege = daten.get("tool", {}).get("importlinter", {}).get("contracts", [])
    funde: set[str] = set()
    for vertrag in vertraege:
        for eintrag in vertrag.get("ignore_imports", []):
            quelle, _, ziel = (teil.strip() for teil in str(eintrag).partition("->"))
            if "*" in quelle or "*" in ziel:
                continue
            if _gehoert(ziel, pakete) and not _gehoert(quelle, pakete):
                funde.add(f"{quelle} -> {ziel}")
    return sorted(funde)


def bericht() -> list[dict[str, Any]]:
    """Je Fachmodul die Hindernisse für Stufe 2."""
    eintraege: list[dict[str, Any]] = []
    for kennung, modul_ in module.MODULE.items():
        if not modul_.pakete:
            eintraege.append(
                {
                    "modul": kennung,
                    "titel": modul_.titel,
                    "pakete": [],
                    "hinweis": "noch keine eigene App: erst A11 (docs/adr/20260929-portal-modul.md)",
                }
            )
            continue
        eintraege.append(
            {
                "modul": kennung,
                "titel": modul_.titel,
                "pakete": list(modul_.pakete),
                "fremdschluessel": fremdschluessel(modul_.pakete),
                "migrationen": migrationen(modul_.pakete),
                "importe": importe(modul_.pakete),
            }
        )
    return eintraege


class Command(BaseCommand):
    help = (
        "Listet je Fachmodul, was ein Abschalten ohne Tabellen (Stufe 2) verhindert: Fremdschlüssel, Migrationen und "
        "Importe von außerhalb. Ändert nichts, endet immer mit 0."
    )
    requires_system_checks: list[str] = []

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--json", action="store_true", help="Ergebnis als JSON statt als Liste.")

    def handle(self, *args: Any, **options: Any) -> None:
        eintraege = bericht()
        if options["json"]:
            self.stdout.write(json.dumps(eintraege, ensure_ascii=False, indent=2))
            return
        for eintrag in eintraege:
            self.stdout.write(self.style.MIGRATE_HEADING(f"{eintrag['titel']} ({eintrag['modul']})"))
            if "hinweis" in eintrag:
                self.stdout.write(f"  {eintrag['hinweis']}")
                continue
            for art, titel in (
                ("fremdschluessel", "Fremdschlüssel von außerhalb"),
                ("migrationen", "Migrationen von außerhalb, die davon abhängen"),
                ("importe", "Importe von außerhalb (Bestand der import-linter-Verträge)"),
            ):
                funde = eintrag[art]
                if funde is None:
                    self.stdout.write(f"  {titel}: nicht geprüft (pyproject.toml fehlt)")
                    continue
                self.stdout.write(f"  {titel}: {len(funde)}")
                for fund in funde:
                    self.stdout.write(f"    - {fund}")
