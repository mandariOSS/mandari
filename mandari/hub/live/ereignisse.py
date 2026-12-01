# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ereignisse der Live-Übertragungen in der Datendrehscheibe (Issue #915).

``ris.broadcast.started``, ``ris.broadcast.agenda_item_started``, ``ris.broadcast.speaker_changed`` und
``ris.broadcast.ended`` (je Version 1, Schemas unter ``hub/contracts/schemas``). Regeln:

- **Nur Kennungen und Codes**, nie gelesene Texte (Name, Fraktion, Titel).
- **Aggregat ``Broadcast``** (Kennung der Übertragung): ein eigener Typ, damit weder der OParl-Änderungsfeed
  (``hub.api.changes`` liest nur die OParl-Typen) noch der Suchindex (``ris.meeting.*`` usw.) reagieren.
- **Mandant wie beim Ingestor**: die Quelle der Kommune (``source:<uuid>``); eine Quelle mit
  ``sync_config["events_enabled"] = false`` bleibt ausgenommen (``hub.ris.retraction.event_source_id``).
- **In der laufenden Transaktion** (``publish()``): Der Aufrufer schreibt Zustand und Ereignis zusammen.

**Ablauf einer Sitzung aus mandari Session (Issue #1592):** Das Sitzungscockpit meldet den Ablauf einer öffentlichen
Sitzung an externe Sitzungsdienste (``sitzung_melden``): ``ris.broadcast.agenda_item_started`` (``origin``
``sitzungsleitung``), ``ris.broadcast.paused`` und ``ris.broadcast.resumed``. Mandant ist dann der Session-Mandant
(``session:<uuid>``), die Übertragung der Ablauf der Sitzung im Cockpit (Kennung aus der Adresse der Sitzung mit dem
Zusatz ``broadcast``), ein Abschnitt der einzelne Aufruf. Nur öffentlich: Den nichtöffentlichen Teil und die
Einwohnerfragestunde meldet Session als Pause, ohne den Tagesordnungspunkt. Wortmeldungen meldet Session nicht.
"""

from __future__ import annotations

import uuid
from typing import Any, Final

from apps.events import CanonicalRef, publish, tenant_ref
from apps.events.models import Visibility
from hub.ris.retraction import event_source_id

VERSION: Final = 1
STARTED: Final = "ris.broadcast.started"
AGENDA_ITEM_STARTED: Final = "ris.broadcast.agenda_item_started"
SPEAKER_CHANGED: Final = "ris.broadcast.speaker_changed"
ENDED: Final = "ris.broadcast.ended"
PAUSED: Final = "ris.broadcast.paused"
RESUMED: Final = "ris.broadcast.resumed"
AGGREGATE: Final = "Broadcast"
#: Herkunft eines Abschnitts, den die Sitzungsleitung im Sitzungscockpit von mandari Session aufruft
SITZUNGSLEITUNG: Final = "sitzungsleitung"
#: Was Session aus dem Cockpit meldet: nur öffentliche Typen, keine Wortmeldungen
SITZUNG_TYPEN: Final = frozenset({AGENDA_ITEM_STARTED, PAUSED, RESUMED})

#: Sichtbarkeit je Typ (laut Vertrag): Wortmeldungen nennen eine Person und bleiben intern
_SICHTBARKEIT: Final[dict[str, str]] = {
    STARTED: Visibility.OEFFENTLICH,
    AGENDA_ITEM_STARTED: Visibility.OEFFENTLICH,
    SPEAKER_CHANGED: Visibility.INTERN,
    ENDED: Visibility.OEFFENTLICH,
    PAUSED: Visibility.OEFFENTLICH,
    RESUMED: Visibility.OEFFENTLICH,
}


def melden(typ: str, *, broadcast_id: uuid.UUID, body_id: uuid.UUID | None, payload: dict[str, Any]) -> bool:
    """Schreibt ein Ereignis in der laufenden Transaktion; ``False``, wenn die Kommune keine Ereignisse schreibt."""
    source_id = event_source_id(body_id)
    if source_id is None:
        return False
    publish(
        typ,
        version=VERSION,
        aggregate=CanonicalRef(AGGREGATE, broadcast_id),
        tenant=tenant_ref("source", source_id),
        body_id=body_id,
        visibility=_SICHTBARKEIT[typ],
        payload={k: v for k, v in payload.items() if v is not None},
        actor_ref="system:hub.live",
    )
    return True


def sitzung_melden(
    typ: str, *, tenant_id: uuid.UUID, body_id: uuid.UUID, broadcast_id: uuid.UUID, payload: dict[str, Any]
) -> None:
    """
    Ablauf einer öffentlichen Sitzung aus dem Cockpit von mandari Session, in der laufenden Transaktion.

    ``tenant_id``: der Session-Mandant, ``body_id``: die kanonische Kennung des Body seiner Schnittstelle (wie die
    übrigen Ereignisse des Mandanten). Ob die Sitzung öffentlich ist und die Schnittstelle sie ausliefert, prüft der
    Aufrufer; hier gibt es nur die öffentlichen Typen aus ``SITZUNG_TYPEN``.
    """
    if typ not in SITZUNG_TYPEN:
        raise ValueError("Aus dem Sitzungscockpit gibt es nur Aufruf, Pause und Ende der Pause.")
    publish(
        typ,
        version=VERSION,
        aggregate=CanonicalRef(AGGREGATE, broadcast_id),
        tenant=tenant_ref("session", tenant_id),
        body_id=body_id,
        visibility=_SICHTBARKEIT[typ],
        payload={k: v for k, v in payload.items() if v is not None},
    )
