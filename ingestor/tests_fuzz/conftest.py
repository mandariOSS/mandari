# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fuzzing der Einlesewege des Ingestors (Issue #2076, Grundschutz++ TEST.3.1.9).

Läuft nicht mit ``pytest`` mit (``testpaths``), sondern im eigenen Workflow ``fuzzing.yml``:
``cd ingestor && pytest tests_fuzz``. Umfang und Bausteine: ``scripts/zufallsdaten.py``.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from zufallsdaten import profil_laden  # noqa: E402

profil_laden()
