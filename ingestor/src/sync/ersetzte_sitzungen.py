# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungen, die die Quelle unter neuer Kennung weiterführt, als gelöscht markieren (Issue #868).

more! rubin (``*.gremien.info``, ``ruhrparlament.de``) gibt einer Sitzung nach dem Termin eine neue Kennung: Aus
``…/oparl/meeting/2026-UKEA-6`` wird ``…/oparl/meeting/ni_2026-UKEA-6``, aus ihren Punkten
``…/oparl/agendaItem/ni_2026-UKEA-6%7C13%7C1``. Die alte Fassung liefert die Quelle danach nicht mehr, meldet sie aber
auch nicht als gelöscht (``deleted: true``). Ohne Markierung stand die Sitzung im Bestand doppelt: im Bürgerportal
zweimal, in der Schnittstelle zweimal, und was Work an der alten Fassung festhielt (Vorbereitung, Redebeiträge,
Aufgaben, Notizen an Punkten), fand den Weg zur neuen nicht. Befund in Produktion am 09.12.2026: 134 Sitzungen in elf
Quellen, alle schon vergangen.

Nach den Listen einer Kommune markiert der Abgleich deshalb eine Sitzung samt ihren Punkten wie einen Tombstone der
Quelle (``mark_entity_deleted``: Grund ``quelle_geloescht``, Ereignis ``ris.object.depublished``, Suchindex), wenn

- eine nicht markierte Sitzung derselben Kommune unter ihrer Kennung mit ``ni_`` vor dem letzten Teil steht,
- beide am selben Tag beginnen und
- die Quelle die alte Fassung zuletzt vor der neuen geändert hat (``modified``). Liefert sie beide weiter, tragen
  beide denselben Tagesstempel, und nichts wird markiert; eine Markierung, die ein späterer Abruf der alten Fassung
  aufhöbe, entsteht so nicht.

Was in Work an der alten Fassung hängt, übernimmt danach der Abgleich der Verknüpfungen (``WORK_RIS_RELINK``,
``hub/ris/neuveroeffentlichung.py``): Die gelöschte Sitzung findet ihre neue Fassung, ihre Punkte die neuen Punkte.

Nur Bestand, keine Abrufe. Aus mit ``sync_config["ersetzte_sitzungen"]`` ``false`` (oder ``0``).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from src.client.oparl_compat import RENAMED_MEETING_PREFIX

#: Schlüssel in ``sync_config``: ``false`` schaltet das Markieren für die Quelle aus
SCHALTER = "ersetzte_sitzungen"
#: Vorsatz, den more! rubin der Kennung einer Sitzung und ihrer Punkte nach dem Termin gibt
VORSATZ = RENAMED_MEETING_PREFIX


def eingeschaltet(sync_config: Mapping[str, Any] | None) -> bool:
    """Standard ja; aus mit ``sync_config[SCHALTER]`` ``false`` (oder ``0``)."""
    if not isinstance(sync_config, Mapping):
        return True
    wert = sync_config.get(SCHALTER, True)
    return not (wert is False or (isinstance(wert, int) and wert == 0))
