# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ereignisfeed für Dienste (``hub.api.ereignisfeed``, Issue #1592): Auswahl, Erzeuger, Cursor und Seiten.

- Nur öffentliche Ereignisse der genannten Typen, Rücknahmen nur der genannten Objekttypen, interne nur der eigens
  genannten Typen; nichtöffentliche nie.
- Nur der genannte Erzeuger (``tenant_ref``) in seiner Kommune.
- Cursor rücken nur mit ausgegebenen Einträgen vor; ein Cursor des Änderungsfeeds, eines anderen Erzeugers oder ein
  zu alter gilt nicht.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest

from apps.events.models import Event
from hub.api import changes, ereignisfeed
from hub.api.http import BadRequestError
from hub.api.tests.ereignisse import T0, ereignis, naechste_nummer, ruecknahme

pytestmark = pytest.mark.django_db

BODY = uuid.UUID("5b0e1c2d-3e4f-4a5b-8c6d-7e8f9a0b1c2d")
MANDANT = "session:2a1b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
FREMD = "session:9f8e7d6c-5b4a-4c3d-9e2f-1a0b9c8d7e6f"
AUSWAHL = ereignisfeed.Auswahl(
    oeffentlich=frozenset({"ris.meeting.changed", "ris.broadcast.paused"}),
    ruecknahmen=frozenset({"Meeting"}),
    intern=frozenset({"ris.file.text_extracted"}),
)


def _lesen(after: str | None = None, *, limit: int = 100, mandant: str = MANDANT) -> ereignisfeed.Seite:
    return ereignisfeed.lesen(body_id=BODY, tenant_ref=mandant, auswahl=AUSWAHL, after=after, limit=limit)


def _typen(seite: ereignisfeed.Seite) -> list[str]:
    return [eintrag.event.type for eintrag in seite.eintraege]


def _intern(typ: str, *, mandant: str = MANDANT) -> Event:
    """Internes Ereignis, nummeriert (ohne Vertragsprüfung: nur Sichtbarkeit und Typ zählen hier)."""
    return Event.objects.create(
        type=typ,
        version=1,
        aggregate_type="File",
        aggregate_id=uuid.uuid4(),
        tenant_ref=mandant,
        body_id=BODY,
        visibility="intern",
        occurred_at=T0,
        correlation_id=uuid.uuid4(),
        payload={},
        seq=naechste_nummer(),
    )


def test_auswahl_und_erzeuger() -> None:
    gezeigt = [
        ereignis("ris.meeting.changed", BODY, mandant=MANDANT),
        ereignis("ris.broadcast.paused", BODY, mandant=MANDANT),
        ruecknahme(BODY, "Meeting", uuid.uuid4(), "nichtoeffentlich", mandant=MANDANT),
        _intern("ris.file.text_extracted"),
    ]
    # Nicht gezeigt: nichtöffentlich, nicht genannter Typ, Rücknahme eines anderen Objekttyps, interner Typ ohne
    # Freigabe, anderer Erzeuger, andere Kommune
    ereignis("ris.meeting.changed", BODY, sichtbarkeit="nichtoeffentlich", mandant=MANDANT)
    ereignis("ris.paper.changed", BODY, mandant=MANDANT)
    ruecknahme(BODY, "Paper", uuid.uuid4(), "nichtoeffentlich", mandant=MANDANT)
    _intern("ris.broadcast.speaker_changed")
    _intern("ris.file.text_extracted", mandant=FREMD)
    ereignis("ris.meeting.changed", BODY, mandant=FREMD)
    ereignis("ris.meeting.changed", uuid.uuid4(), mandant=MANDANT)

    seite = _lesen()

    assert [eintrag.event.pk for eintrag in seite.eintraege] == [event.pk for event in gezeigt]
    assert not seite.weitere


def test_seiten_und_cursor() -> None:
    erzeugt = [ereignis("ris.meeting.changed", BODY, mandant=MANDANT) for _ in range(3)]

    erste = _lesen(limit=2)
    assert [e.event.pk for e in erste.eintraege] == [erzeugt[0].pk, erzeugt[1].pk] and erste.weitere
    assert erste.cursor == erste.eintraege[-1].cursor
    zweite = _lesen(erste.cursor, limit=2)
    assert [e.event.pk for e in zweite.eintraege] == [erzeugt[2].pk] and not zweite.weitere

    # Nichts Neues: dieselbe Stelle, auch wenn inzwischen Nichtöffentliches geschah
    ereignis("ris.meeting.changed", BODY, sichtbarkeit="nichtoeffentlich", mandant=MANDANT)
    leer = _lesen(zweite.cursor)
    assert leer.eintraege == [] and leer.cursor == zweite.cursor


def test_fremde_und_abgelaufene_cursor_gelten_nicht(monkeypatch: pytest.MonkeyPatch) -> None:
    ereignis("ris.meeting.changed", BODY, mandant=MANDANT)
    eigener = _lesen().cursor

    # Cursor eines anderen Erzeugers und des Änderungsfeeds derselben Kommune
    with pytest.raises(changes.CursorExpiredError):
        _lesen(eigener, mandant=FREMD)
    with pytest.raises(changes.CursorExpiredError):
        _lesen(changes.encode_cursor(BODY, 0, changes.today()))
    with pytest.raises(BadRequestError):
        _lesen("kein-cursor")

    # Älter als die Aufbewahrung
    spaeter = changes.today() + timedelta(days=changes.retention_days() + 1)
    monkeypatch.setattr(changes, "today", lambda: spaeter)
    with pytest.raises(changes.CursorExpiredError):
        _lesen(eigener)
