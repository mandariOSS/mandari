# SPDX-License-Identifier: AGPL-3.0-or-later
"""
``install-k8s.sh`` und das Helm-Chart passen zusammen (Issue #963).

``--storage-class`` muss für jedes Volume des Charts gelten: Fehlte ein ``className``, bliebe dessen Volume auf einem
Cluster ohne Standard-Speicherklasse ungebunden, und ``helm install --wait`` bräche nach 15 Minuten ab (Befund der
Prüfung von #1692 für das Sicherungs-Volume).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[4]
INSTALLER = REPO / "install-k8s.sh"
WERTE = REPO / "deploy" / "kubernetes" / "helm" / "mandari" / "values.yaml"

pytestmark = pytest.mark.skipif(not INSTALLER.exists(), reason="Installer nur im Repository, nicht im Image")


def _classname_pfade(knoten: Any, praefix: str = "") -> list[str]:
    if not isinstance(knoten, dict):
        return []
    pfade = [f"{praefix}className" for schluessel in knoten if schluessel == "className"]
    for schluessel, wert in knoten.items():
        pfade += _classname_pfade(wert, f"{praefix}{schluessel}.")
    return pfade


def test_storage_class_gilt_fuer_jedes_volume_des_charts() -> None:
    werte = yaml.safe_load(WERTE.read_text(encoding="utf-8"))
    # ingress.className ist die Ingress-Klasse, keine Speicherklasse
    erwartet = {pfad for pfad in _classname_pfade(werte) if pfad != "ingress.className"}
    assert {"postgres.storage.className", "backup.storage.className", "persistence.files.className"} <= erwartet
    gesetzt = set(re.findall(r'--set "([\w.]+\.className)=\$STORAGE_CLASS"', INSTALLER.read_text(encoding="utf-8")))
    assert gesetzt == erwartet, (
        f"fehlt im Installer: {sorted(erwartet - gesetzt)}, zu viel: {sorted(gesetzt - erwartet)}"
    )
