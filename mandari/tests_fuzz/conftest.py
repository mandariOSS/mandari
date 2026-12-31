# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fuzzing der Einlesewege von Work und Session (Issue #2076, Grundschutz++ TEST.3.1.9).

Nur auf Wunsch, damit die übrigen Tests nicht warten: ``MANDARI_FUZZ=1 pytest tests_fuzz`` (Workflow
``fuzzing.yml``). Umfang und Bausteine: ``scripts/zufallsdaten.py``.
"""

import os
import sys
from pathlib import Path

if os.environ.get("MANDARI_FUZZ") == "1":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

    from zufallsdaten import profil_laden

    profil_laden()
else:
    collect_ignore_glob = ["test_*.py"]
