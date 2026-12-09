# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zahlstand aus dem Finanzverfahren abgleichen (Issue #593): täglich als Zeitplan im Worker (``apps.common.schedules``).

Für jede eingeschaltete Anbindung an SAP S/4HANA fragt der Befehl die übergebenen, noch nicht ausgezahlten
Zahlungsaufträge beim Fachmodul ab, liest ihre Kreditorposten in SAP und meldet ausgeglichene als ausgezahlt zurück
(``hub.adapters.finanzverfahren.sap_s4``). Fehler einer Anbindung halten die übrigen nicht auf; ausgegeben werden nur
Anzahlen und feste Codes. Scheitert der Abgleich einer Anbindung oder nimmt Session eine Rückmeldung nicht an, endet
der Befehl danach mit einem Fehler (Exit-Code ungleich 0), damit der Zeitplan den Lauf als gescheitert meldet;
angenommene Rückmeldungen bleiben bestehen, der nächste Lauf holt die übrigen nach.

    python manage.py finanzverfahren_abgleich
"""

from __future__ import annotations

import logging
from typing import Any

from django.core.management.base import BaseCommand
from django.core.management.base import CommandError as BefehlFehler

from apps.common.einmalig import EinmaligMixin
from hub.adapters.ausgang import ZustellError
from hub.adapters.finanzverfahren.sap_s4 import NAME
from hub.adapters.models import Anbindung
from hub.adapters.subscribers import SAP_S4
from hub.commands import CommandError

logger = logging.getLogger(__name__)


class Command(EinmaligMixin, BaseCommand):
    help = "Ausgezahlte Zahlungsaufträge aus dem Finanzverfahren zurückmelden (SAP S/4HANA)"
    sperre = "finanzverfahren_abgleich"
    sperre_ttl = 1800

    def handle(self, *args: Any, **options: Any) -> None:
        anbindungen = [
            a for a in Anbindung.objects.filter(adapter=NAME, aktiv=True).order_by("erstellt_am") if a.bereit
        ]
        gemeldet = fehler = 0
        for anbindung in anbindungen:
            try:
                stand = SAP_S4.abgleichen(anbindung)
            except (ZustellError, CommandError) as exc:
                fehler += 1
                code = exc.code if isinstance(exc, ZustellError) else exc.problem.kind
                logger.warning("Abgleich mit dem Finanzverfahren für %s gescheitert: %s", anbindung.tenant_ref, code)
                continue
            gemeldet += stand.gemeldet
            if stand.gescheitert:
                fehler += 1
                logger.warning(
                    "Abgleich mit dem Finanzverfahren für %s: %s Rückmeldungen nicht angenommen",
                    anbindung.tenant_ref,
                    stand.gescheitert,
                )
        self.stdout.write(f"Anbindungen: {len(anbindungen)}, Rückmeldungen: {gemeldet}, Fehler: {fehler}")
        if fehler:
            raise BefehlFehler(
                f"Abgleich mit dem Finanzverfahren bei {fehler} von {len(anbindungen)} Anbindungen gescheitert oder "
                "unvollständig"
            )
