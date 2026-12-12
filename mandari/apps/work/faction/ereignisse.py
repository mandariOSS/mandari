# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ereignisse der Fraktionssitzungen für die Datendrehscheibe (Issue #529, ``docs/adr/20260929-ereignistechnik-postgres.md``).

Was in einer Anfrage eine Mail oder Benachrichtigung rund um eine Fraktionssitzung auslöst, meldet die Fachfunktion
hier als Ereignis. Das Ereignis entsteht in derselben Transaktion wie die Änderung; das Abonnement
``benachrichtigung`` (``apps.work.notifications.abonnement``) legt daraus die Benachrichtigungen an und reiht die
Mails als Auftrag ein. Schalter und Schreiben: ``apps.work.notifications.ereignisse``.

- ``work.factionmeeting.invited``: Einladung bzw. aktualisierte Einladung aus der Anfrage (Befehl „Einladen“,
  Freigabe nach dem geplanten Versandzeitpunkt). Der Einladungslauf im Worker versendet weiter selbst.
- ``work.factionmeeting.rsvp_reminded``: „Offene erinnern“, Erinnerung an alle Eingeladenen ohne Rückmeldung.
- ``work.factionmeeting.rescheduled``: Die Sitzungsreihe hat eine eingeladene Sitzung geändert (Issue #1227).
- ``work.factionmeeting.protocol_approved``: Das Protokoll ist genehmigt (nur Hinweis in Work).
- ``work.factionagendaitem.proposed`` und ``.proposal_decided``: TOP-Vorschlag eingereicht bzw. entschieden.

Die Nutzlast nennt nur Kennungen, Codes und Wahrheitswerte; Titel, Texte und Empfänger liest die Regel bei der
Sitzung bzw. beim TOP. Aggregat ist die Sitzung (``FactionMeeting``) bzw. der TOP (``FactionAgendaItem``).

Reihenfolge je Schalter (:func:`aktiv`): Mit ``aktiv`` entsteht das Ereignis in derselben Transaktion wie die
Änderung, und es gibt keinen bisherigen Weg. Mit ``schatten`` läuft erst der bisherige Weg (Mails mit Tagesordnung
dauern Sekunden), danach entsteht das Ereignis mit dem Zeitpunkt davor (``occurred_at``). So vergleicht das Abonnement
erst, wenn die Hinweise des bisherigen Weges da sind, und ein Worker, der beim Umschalten schon ``aktiv`` liest,
überspringt, was der bisherige Weg seit diesem Zeitpunkt versandt hat. Mit ``aus`` schreibt der Aufruf danach nichts.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Final

from django.db import transaction

from apps.events import CanonicalRef
from apps.work.notifications import ereignisse as benachrichtigung

EINGELADEN: Final = "work.factionmeeting.invited"
OFFENE_ERINNERT: Final = "work.factionmeeting.rsvp_reminded"
VERLEGT: Final = "work.factionmeeting.rescheduled"
PROTOKOLL_GENEHMIGT: Final = "work.factionmeeting.protocol_approved"
VORGESCHLAGEN: Final = "work.factionagendaitem.proposed"
VORSCHLAG_ENTSCHIEDEN: Final = "work.factionagendaitem.proposal_decided"

#: Was die Reihe an einer eingeladenen Sitzung ändert (``work.factionmeeting.rescheduled``, Feld ``changes``)
AENDERUNGEN: Final = ("termin", "beginn", "ende", "ort", "videolink", "titel")


def modus() -> str:
    return benachrichtigung.modus()


def aktiv() -> bool:
    """Übernimmt das Abonnement (``aktiv``)? Dann gehört das Ereignis in die Transaktion der Änderung."""
    return modus() == "aktiv"


def _sitzung(typ: str, meeting: Any, actor: Any, occurred_at: datetime | None = None, **felder: Any) -> bool:
    # Sicherungspunkt in der Transaktion der Änderung (Befehl, Reihe); ohne äußere Transaktion eine eigene, wie
    # ``publish`` sie verlangt
    with transaction.atomic():
        return benachrichtigung.melden(
            typ,
            aggregate=CanonicalRef("FactionMeeting", meeting.id),
            organization_id=meeting.organization_id,
            actor=actor,
            payload={"faction_meeting": meeting.id, "organization": meeting.organization_id, **felder},
            occurred_at=occurred_at,
        )


def eingeladen(meeting: Any, *, update: bool, actor: Any = None, occurred_at: datetime | None = None) -> bool:
    """``work.factionmeeting.invited``; ``True``, wenn das Abonnement Mails und Hinweise übernimmt (``aktiv``)."""
    return _sitzung(EINGELADEN, meeting, actor, occurred_at, update=update)


def offene_erinnert(meeting: Any, actor: Any = None, occurred_at: datetime | None = None) -> bool:
    """``work.factionmeeting.rsvp_reminded``; ``True``, wenn das Abonnement die Erinnerung versendet (``aktiv``)."""
    return _sitzung(OFFENE_ERINNERT, meeting, actor, occurred_at)


def verlegt(
    meeting: Any,
    *,
    schedule: Any,
    vorher: datetime,
    aenderungen: Sequence[str],
    termin_geaendert: bool,
    actor: Any = None,
    occurred_at: datetime | None = None,
) -> bool:
    """``work.factionmeeting.rescheduled`` (Issue #1227); ``True``, wenn das Abonnement die Eingeladenen informiert.

    ``vorher`` ist der bisherige Beginn, ``aenderungen`` die Codes aus :data:`AENDERUNGEN`.
    """
    unbekannt = set(aenderungen) - set(AENDERUNGEN)
    if unbekannt:
        raise ValueError(f"Unbekannte Änderungen: {sorted(unbekannt)}")
    return _sitzung(
        VERLEGT,
        meeting,
        actor,
        occurred_at,
        schedule=schedule.id,
        before=vorher.isoformat(),
        changes=list(aenderungen),
        date_changed=termin_geaendert,
    )


def protokoll_genehmigt(meeting: Any, actor: Any = None, occurred_at: datetime | None = None) -> bool:
    """``work.factionmeeting.protocol_approved``; ``True``, wenn das Abonnement die Mitglieder informiert."""
    return _sitzung(PROTOKOLL_GENEHMIGT, meeting, actor, occurred_at)


def _top(typ: str, item: Any, actor: Any, occurred_at: datetime | None = None, **felder: Any) -> bool:
    meeting = item.meeting
    with transaction.atomic():
        return benachrichtigung.melden(
            typ,
            aggregate=CanonicalRef("FactionAgendaItem", item.id),
            organization_id=meeting.organization_id,
            actor=actor,
            payload={
                "agenda_item": item.id,
                "faction_meeting": meeting.id,
                "organization": meeting.organization_id,
                **felder,
            },
            occurred_at=occurred_at,
        )


def vorgeschlagen(item: Any, actor: Any, occurred_at: datetime | None = None) -> bool:
    """``work.factionagendaitem.proposed``; ``True``, wenn das Abonnement die Genehmigenden informiert."""
    return _top(VORGESCHLAGEN, item, actor, occurred_at)


def vorschlag_entschieden(item: Any, actor: Any, *, accepted: bool, occurred_at: datetime | None = None) -> bool:
    """``work.factionagendaitem.proposal_decided``; ``True``, wenn das Abonnement Vorschlagende und Genehmigende
    informiert."""
    return _top(VORSCHLAG_ENTSCHIEDEN, item, actor, occurred_at, accepted=accepted)
