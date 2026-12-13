# SPDX-License-Identifier: AGPL-3.0-or-later
"""Daten des Bürgerportals, an denen ältere Images scheitern (``apps.common.rueckfall``, ``manage.py rueckfall_pruefen``)."""

from __future__ import annotations

from apps.common.rueckfall import sperre


@sperre(
    "insight_core",
    "0086_textpruefung_stadtteilflaechen",
    "Neuerkennung(en) mit Verweis auf eine Datei: Ein älteres Image kennt den Verweis nicht, das harte Löschen dieser "
    "Dateien (purge_deleted) scheiterte am Fremdschlüssel (Issue #940)",
)
def neuerkennungen_mit_datei() -> int:
    from insight_core.models import TextNeuerkennung

    return TextNeuerkennung.objects.filter(file__isnull=False).count()


@sperre(
    "insight_core",
    "0086_textpruefung_stadtteilflaechen",
    "Stadtteilfläche(n): Ein älteres Image kennt sie nicht, das harte Löschen ihrer Kommune scheiterte am "
    "Fremdschlüssel (Issue #940)",
)
def stadtteilflaechen() -> int:
    from insight_core.models import Stadtteilflaeche

    return Stadtteilflaeche.objects.count()
