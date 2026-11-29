# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ereignisfeed für Dienste (Issue #1592): die Ereignisse eines Erzeugers seiner Kommune, für gebundene Dienstkonten.

Der Änderungsfeed (``hub.api.changes``) nennt Objekte zum Nachlesen. Ein externer Dienst, der an Sitzungen mitarbeitet
(Protokolldienst, Übertragung, Saaltechnik), braucht dazu den Ablauf selbst: welcher Tagesordnungspunkt aufgerufen
ist, wann eine Pause beginnt, was abgestimmt wurde, was aus seinen Vorschlägen wurde. Vieles davon hat keine eigene
Adresse. Dieser Feed gibt deshalb die Ereignisse aus, mit Typ, Version, Zeitpunkt und der Nutzlast ihres Vertrags
(nur Kennungen und Codes, ``docs/EREIGNISKATALOG.md``). Der Dienst erfährt so Sitzungen und ihren Ablauf aus dem
Feed, statt Sitzungen abzufragen; Inhalte liest er über die Adressen der Schnittstelle.

**Auswahl** (``Auswahl``): Eine Ausgabe nennt die Typen, die sie ausgibt. Öffentliche Ereignisse nur dieser Typen,
Rücknahmen (``ris.object.depublished``) nur für die genannten Objekttypen und interne Ereignisse nur für eigens
genannte Typen (etwa die Rückmeldung zu den Vorschlägen des Dienstes). Nichtöffentliche und personenbezogene
Ereignisse gibt es hier nie.

**Erzeuger:** nur Ereignisse mit genau dieser Mandantenangabe (``tenant_ref``) und Kommune (``body_id``), also etwa
nur die, die ein Session-Mandant selbst meldet.

**Cursor und Aufbewahrung** wie beim Änderungsfeed: opak und verschlüsselt (``changes.encode_cursor``, mit eigenem
Abschnitt je Erzeuger, ``EPOCH``), gültig ``OPARL_CHANGES_RETENTION_DAYS`` Tage, danach, nach dem Aufräumen der
Einträge dahinter oder nach einer Wiederherstellung ``CursorExpiredError`` (``changes.cursor_expired``). Ohne Cursor
beginnt der Feed beim ältesten aufbewahrten Ereignis. Der Cursor rückt nur mit ausgegebenen Einträgen vor; jede Seite
nennt den Stand hinter ihrem letzten Eintrag.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Final

from django.db.models import Q

from apps.events import pruning
from apps.events.models import Event, Visibility
from hub.api import changes

#: Abschnitt der Cursor dieses Feeds: Ein Cursor des Änderungsfeeds gilt hier nicht und umgekehrt
EPOCH: Final = "ereignisfeed"
DEFAULT_LIMIT: Final = 100
MAX_LIMIT: Final = 1000


@dataclass(frozen=True)
class Auswahl:
    """
    Was eine Ausgabe nennt: öffentliche Ereignisse der Typen ``oeffentlich``, Rücknahmen der Objekttypen
    ``ruecknahmen`` und interne Ereignisse der Typen ``intern``.
    """

    oeffentlich: frozenset[str]
    ruecknahmen: frozenset[str] = field(default_factory=frozenset)
    intern: frozenset[str] = field(default_factory=frozenset)

    def bedingung(self) -> Q:
        """Abfrage über das Journal (Sichtbarkeit und Typ)."""
        condition = Q(visibility=Visibility.OEFFENTLICH, type__in=sorted(self.oeffentlich))
        if self.ruecknahmen:
            condition |= Q(
                visibility=Visibility.OEFFENTLICH,
                type=changes.DEPUBLISHED,
                aggregate_type__in=sorted(self.ruecknahmen),
            )
        if self.intern:
            condition |= Q(visibility=Visibility.INTERN, type__in=sorted(self.intern))
        return condition


@dataclass(frozen=True)
class Eintrag:
    """Ein ausgegebenes Ereignis mit dem Cursor hinter ihm."""

    event: Event
    cursor: str


@dataclass(frozen=True)
class Seite:
    """Höchstens ``limit`` Einträge, der Stand hinter dem letzten und ob weitere vorliegen."""

    eintraege: list[Eintrag]
    cursor: str
    weitere: bool


def _epoch(tenant_ref: str) -> str:
    return f"{EPOCH}:{tenant_ref}"


def lesen(*, body_id: uuid.UUID, tenant_ref: str, auswahl: Auswahl, after: str | None, limit: int) -> Seite:
    """
    Eine Seite des Feeds hinter dem Cursor ``after`` (ohne: ab dem ältesten aufbewahrten Ereignis).

    Wirft ``hub.api.http.BadRequestError``, wenn ``after`` kein Cursor ist, und ``changes.CursorExpiredError``, wenn er
    nicht (mehr) gilt.
    """
    limit = max(1, min(int(limit), MAX_LIMIT))
    epoch = _epoch(tenant_ref)
    day = changes.today()
    changes.retention_days()  # falsch eingestellt: Fehler vor jeder Antwort
    if after:
        cursor = changes.decode_cursor(body_id, after, epoch)
        if changes.cursor_expired(cursor):
            raise changes.CursorExpiredError
        start = cursor.seq
    else:
        horizon = pruning.horizon()
        start = 0 if horizon is None else horizon.through_seq
    gefunden = list(
        Event.objects.filter(auswahl.bedingung(), body_id=body_id, tenant_ref=tenant_ref, seq__gt=start)
        .order_by("seq")
        .only(
            "event_id", "type", "version", "aggregate_type", "aggregate_id", "occurred_at", "payload", "seq", "body_id"
        )[: limit + 1]
    )
    weitere = len(gefunden) > limit
    eintraege = [
        Eintrag(event, changes.encode_cursor(body_id, int(event.seq or 0), day, epoch)) for event in gefunden[:limit]
    ]
    stand = eintraege[-1].cursor if eintraege else changes.encode_cursor(body_id, start, day, epoch)
    return Seite(eintraege=eintraege, cursor=stand, weitere=weitere)
