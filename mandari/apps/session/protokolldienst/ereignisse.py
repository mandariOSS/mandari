# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ereignisfeed des Protokolldienstes (Issue #1592): Sitzungen und ihr Ablauf aus dem Feed statt aus Abfragen.

``GET /api/mandari/v1/protokolldienst/{tenant_slug}/ereignisse/`` (``protokolldienst.api``) gibt einem an den Mandanten
gebundenen Dienstkonto (Scope ``sitzungsereignisse:lesen``) die Ereignisse aus, die Session für diesen Mandanten meldet
(``hub.api.ereignisfeed``). Nur Öffentliches, dazu die Rückmeldung zu den eigenen Vorschlägen:

- **Sitzungen:** ``ris.meeting.scheduled``, ``ris.meeting.changed`` (auch Beginn und Ende im Cockpit über
  ``meetingState``), ``ris.agendaitem.changed``, Rücknahmen von Sitzung, TOP und Abstimmung (``ris.object.depublished``).
- **Ablauf im Cockpit:** ``ris.broadcast.agenda_item_started``, ``ris.broadcast.paused``, ``ris.broadcast.resumed``
  (``protokolldienst.meldungen``).
- **Ergebnisse:** ``ris.voting.recorded``, ``ris.resolution.adopted``, ``ris.protocol.published``.
- **Vorschläge:** ``ris.protocol.draft_proposed``, ``ris.protocol.draft_accepted``, ``ris.protocol.draft_rejected``,
  nur ``intern`` (öffentliche TOPs öffentlicher Sitzungen), nie die nichtöffentlichen.

Jeder Eintrag nennt neben der Nutzlast die OParl-Kennungen von Sitzung und TOP, unter denen der Dienst sie kennt,
soweit die Schnittstelle sie ausliefert oder ausgeliefert hat (wie der Änderungsfeed, ``api.oparl.feed_addresses``).
Ohne Session-Ereignisse (``SESSION_EVENTS`` bzw. Schalter am Mandanten ``aus``) gibt es den Feed nicht.
"""

from __future__ import annotations

import uuid
from typing import Any, Final

from apps.session import hub_events
from apps.session.models import SessionTenant
from hub.api import ereignisfeed
from hub.live import ereignisse as live
from hub.ris import session_events as ris

#: Was der Feed des Protokolldienstes ausgibt (siehe Moduldokumentation)
AUSWAHL: Final = ereignisfeed.Auswahl(
    oeffentlich=frozenset(
        {
            ris.MEETING_SCHEDULED,
            ris.MEETING_CHANGED,
            ris.AGENDA_ITEM_CHANGED,
            ris.VOTING_RECORDED,
            ris.RESOLUTION_ADOPTED,
            ris.PROTOCOL_PUBLISHED,
            live.AGENDA_ITEM_STARTED,
            live.PAUSED,
            live.RESUMED,
        }
    ),
    ruecknahmen=frozenset({"Meeting", "AgendaItem", "Voting"}),
    intern=ris.DRAFT_EVENTS,
)


def verfuegbar(tenant: SessionTenant) -> bool:
    """Meldet der Mandant Ereignisse an die Drehscheibe? Sonst bliebe der Feed leer und täuschte Ruhe vor."""
    return hub_events.enabled(tenant)


def _uuid(wert: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(wert)) if wert else None
    except ValueError:
        return None


def _bezug(eintrag: ereignisfeed.Eintrag) -> tuple[uuid.UUID | None, uuid.UUID | None]:
    """Kanonische Kennungen von Sitzung und TOP, die ein Ereignis nennt (Objekt des Ereignisses oder Nutzlast)."""
    event = eintrag.event
    nutzlast = event.payload if isinstance(event.payload, dict) else {}
    sitzung = event.aggregate_id if event.aggregate_type == "Meeting" else _uuid(nutzlast.get("meeting"))
    top = event.aggregate_id if event.aggregate_type == "AgendaItem" else _uuid(nutzlast.get("agenda_item"))
    return sitzung, top


def seite(tenant: SessionTenant, *, after: str | None, limit: int) -> dict[str, Any]:
    """
    Eine Seite des Feeds: Einträge, Stand hinter dem letzten und ob weitere vorliegen.

    Wirft wie ``hub.api.ereignisfeed.lesen``.
    """
    from apps.session.api import oparl

    gelesen = ereignisfeed.lesen(
        body_id=hub_events.events_for(tenant).body_id,
        tenant_ref=f"session:{tenant.pk}",
        auswahl=AUSWAHL,
        after=after,
        limit=limit,
    )
    bezuege = [_bezug(eintrag) for eintrag in gelesen.eintraege]
    adressen = oparl.feed_addresses(tenant)
    sitzungen = {kennung for kennung, _ in bezuege if kennung is not None}
    tops = {kennung for _, kennung in bezuege if kennung is not None}
    sitzung_url = adressen("meeting", sitzungen) if sitzungen else {}
    top_url = adressen("agendaitem", tops) if tops else {}
    daten = []
    for eintrag, (sitzung, top) in zip(gelesen.eintraege, bezuege, strict=True):
        event = eintrag.event
        daten.append(
            {
                "cursor": eintrag.cursor,
                "id": event.event_id,
                "type": event.type,
                "version": event.version,
                "occurred_at": event.occurred_at,
                "meeting": sitzung_url.get(sitzung) if sitzung is not None else None,
                "agenda_item": top_url.get(top) if top is not None else None,
                "data": dict(event.payload) if isinstance(event.payload, dict) else {},
            }
        )
    return {"data": daten, "cursor": gelesen.cursor, "weitere": gelesen.weitere}
