# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ausgangsadapter der Drehscheibe als Abonnements (``hub.adapters.ausgang.anmelden``, Warteschlange ``adapter``).

Geladen über ``apps.events.registry.load_subscribers`` und schon beim Start der App (``AdaptersConfig.ready``): Auch
der Webprozess muss die Adapter kennen, damit Fachmodule Anbindungen speichern und prüfen können.
"""

from __future__ import annotations

from typing import Final

from .ausgang import anmelden
from .dms.cmis import CmisAdapter
from .dms.datei import DateiAdapter
from .dms.xdomea import XdomeaAdapter
from .finanzverfahren.sap_s4 import SapS4Adapter

SAP_S4: Final = SapS4Adapter()
anmelden(SAP_S4)
DMS_CMIS: Final = CmisAdapter()
anmelden(DMS_CMIS)
DMS_XDOMEA: Final = XdomeaAdapter()
anmelden(DMS_XDOMEA)
DMS_DATEI: Final = DateiAdapter()
anmelden(DMS_DATEI)
