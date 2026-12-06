# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Migriertes Schema für die Smoke-Skripte bereitstellen.

Jedes Smoke-Skript lief bisher gegen eine frische SQLite-Datei und spielte dafür
alle Migrationen ab. Das dauert rund 38 Sekunden — bei 42 Skripten in der CI also
etwa 26 Minuten, in denen 42-mal exakt dasselbe Schema entsteht. Die eigentliche
Prüfarbeit eines Skripts dauert wenige Sekunden.

Deshalb: einmal migrieren, das Ergebnis als Vorlage ablegen, danach kopieren.
``scripts/build_smoke_db_template.py`` erzeugt die Vorlage und trägt ihren Pfad
in ``MANDARI_SMOKE_DB_TEMPLATE`` ein.

Ohne gesetzte Umgebungsvariable wird ganz normal migriert — die Abkürzung ist
also ausdrücklich einzuschalten und ändert für niemanden etwas ungefragt.

**Nicht** verwendbar für Skripte, die Datenmigrationen prüfen (erst auf einen
alten Stand migrieren, Altdaten anlegen, dann weitermigrieren):
``smoke_session_encryption.py`` und ``smoke_session_applications.py`` migrieren
weiterhin echt.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

FINGERPRINT_SUFFIX = ".migrations"
#: Prüfsummen der Eingaben neben einem Abbild der Testvorlage (JSON, ``template_manifest``)
MANIFEST_SUFFIX = ".eingaben"
#: Eingaben der Testvorlage außer den Migrationen, relativ zum Repository: dieselben Muster wie im Namen des
#: Vorrats (hashFiles in .github/workflows/testvorlage.yml und pr-check.yml; ein Test hält beide gleich)
TEMPLATE_INPUTS = (
    "mandari/uv.lock",
    "mandari/mandari/settings*.py",
    "scripts/testdb_vorlage.py",
    "scripts/build_smoke_db_template.py",
    "scripts/_smoke_db.py",
)


def migration_fingerprint(project_dir: Path) -> str:
    """Fingerabdruck über alle Migrationsdateien.

    Schützt davor, dass eine Vorlage nach einer neuen Migration stillschweigend
    ein veraltetes Schema unterschiebt. Passt der Fingerabdruck nicht, wird
    normal migriert statt kopiert.
    """
    digest = hashlib.sha256()
    for path in sorted(project_dir.glob("**/migrations/*.py")):
        digest.update(path.relative_to(project_dir).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def template_manifest(repo_root: Path) -> dict[str, dict[str, str]]:
    """Prüfsummen (SHA-256) der Eingaben der Testvorlage: je Migrationsdatei (dieselben wie ``migration_fingerprint``,
    relativ zu ``mandari/``) und je übriger Eingabe (``TEMPLATE_INPUTS``, relativ zum Repository).

    Grundlage für eine Vorlage als Basis (Issue #1113, ``usable_as_base``).
    """
    project_dir = repo_root / "mandari"
    return {
        "migrationen": {
            path.relative_to(project_dir).as_posix(): _sha256(path)
            for path in sorted(project_dir.glob("**/migrations/*.py"))
        },
        "eingaben": {
            path.relative_to(repo_root).as_posix(): _sha256(path)
            for pattern in TEMPLATE_INPUTS
            for path in sorted(repo_root.glob(pattern))
        },
    }


def usable_as_base(base: object, current: dict[str, dict[str, str]]) -> bool:
    """Taugt die Vorlage mit dem Manifest ``base`` als Basis für den Stand ``current``?

    Ja, wenn seither nur Migrationen hinzugekommen sind: jede Migrationsdatei der Basis unverändert vorhanden, alle
    übrigen Eingaben (Abhängigkeiten, Einstellungen, Werkzeuge der Vorlage) gleich. Dann ergibt die Basis plus
    ``migrate`` dasselbe Schema wie frisches Migrieren. Eine geänderte, umbenannte oder entfernte Migration oder jede
    andere geänderte Eingabe schließt das aus; dann wird wie bisher ganz migriert.
    """
    if not isinstance(base, dict):
        return False
    migrationen, eingaben = base.get("migrationen"), base.get("eingaben")
    if not isinstance(migrationen, dict) or not migrationen or not isinstance(eingaben, dict) or not eingaben:
        return False
    jetzt = current["migrationen"]
    return eingaben == current["eingaben"] and all(jetzt.get(pfad) == wert for pfad, wert in migrationen.items())


def _usable_template(project_dir: Path) -> Path | None:
    raw = os.environ.get("MANDARI_SMOKE_DB_TEMPLATE", "").strip()
    if not raw:
        return None
    template = Path(raw)
    fingerprint = template.with_suffix(template.suffix + FINGERPRINT_SUFFIX)
    if not template.is_file() or not fingerprint.is_file():
        return None
    if fingerprint.read_text(encoding="utf-8").strip() != migration_fingerprint(project_dir):
        return None
    return template


def prepare_database(project_dir: Path) -> bool:
    """Schema bereitstellen. Liefert ``True``, wenn die Vorlage benutzt wurde."""
    from django.core.management import call_command
    from django.db import connections

    template = _usable_template(project_dir)
    if template is None:
        call_command("migrate", verbosity=0, interactive=False)
        return False

    target = Path(connections["default"].settings_dict["NAME"])
    connections.close_all()
    shutil.copyfile(template, target)
    # Schlüssel aus Datenmigrationen (Indexschlüssel der Konto-Adressen, #1696) packte der Hauptschlüssel der Vorlage
    # ein; jedes Skript setzt seinen eigenen. Sie entstehen beim ersten Bedarf neu.
    from apps.common.models import Indexschluessel

    Indexschluessel.objects.all().delete()
    return True
