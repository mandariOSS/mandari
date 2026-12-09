# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ausgangsadapter der Drehscheibe als Abonnements (``hub.adapters.ausgang.anmelden``, Warteschlange ``adapter``).

Geladen über ``apps.events.registry.load_subscribers`` und schon beim Start der App (``AdaptersConfig.ready``): Auch
der Webprozess muss die Adapter kennen, damit Fachmodule Anbindungen speichern und prüfen können.
"""

from __future__ import annotations

from typing import Final

from .ausgang import anmelden
from .finanzverfahren.sap_s4 import SapS4Adapter

SAP_S4: Final = SapS4Adapter()
anmelden(SAP_S4)
