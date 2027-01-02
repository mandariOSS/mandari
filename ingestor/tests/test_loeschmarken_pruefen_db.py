# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Löschmarken einzeln nachprüfen (``src/sync/loeschmarken_pruefen.py``), gegen PostgreSQL: Die Quelle hat eine Marke still
zurückgenommen, kein Abgleich nach Änderungen sieht es.

Braucht ``INGESTOR_TEST_DATABASE_URL`` (in der CI gesetzt; lokal ohne Datenbank übersprungen).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, update

from src.storage.database import DatabaseStorage
from src.storage.models import OParlAgendaItem, OParlConsultation, OParlMeeting, OParlPaper
from src.storage.ris_events import REASON_PRIVACY
from src.sync import loeschmarken_pruefen
from src.sync.orchestrator import SyncOrchestrator
from src.sync.processor import OParlProcessor
from tests.test_beratungen_nachladen_db import schema, storage  # noqa: F401 - Vorrichtungen
from tests.test_luecken_nachladen_db import BODY, Quelle, _beratung, _bestand, _sitzung, _stand, _vorlage

pytestmark = pytest.mark.integration


async def _lauf(
    storage: DatabaseStorage,  # noqa: F811
    source_id: uuid.UUID,
    body_id: uuid.UUID,
    quelle: Quelle,
    reife: timedelta | None = timedelta(hours=4),
) -> dict[str, Any]:
    orchestrator = SyncOrchestrator.__new__(SyncOrchestrator)
    orchestrator.storage = storage
    orchestrator.processor = OParlProcessor()
    quelle.tombstone_delay = reife  # type: ignore[attr-defined]
    quelle.abgerufen.clear()
    stats: dict[str, Any] = {}
    await orchestrator._loeschmarken_pruefen(quelle, source_id, body_id, BODY, "Beispiel", stats)  # type: ignore[arg-type]
    return stats


async def _loeschen(storage: DatabaseStorage, body_id: uuid.UUID, *objekte: str) -> None:  # noqa: F811
    for objekt in objekte:
        assert await storage.mark_entity_deleted(objekt.split("/")[0], f"{BODY}/{objekt}", body_id=body_id)


async def _seit(storage: DatabaseStorage, modell: Any, alter: timedelta) -> None:  # noqa: F811
    async with storage.get_session() as session:
        await session.execute(
            update(modell).where(modell.deleted.is_(True)).values(deleted_at=datetime.now(UTC) - alter)
        )
        await session.commit()


async def _geloescht(storage: DatabaseStorage, modell: Any) -> set[str]:  # noqa: F811
    async with storage.get_session() as session:
        zeilen = await session.execute(select(modell.external_id).where(modell.deleted.is_(True)))
        return {k.rsplit("/", 1)[1] for k in zeilen.scalars()}


def _marke(objekt: dict[str, Any]) -> dict[str, Any]:
    return {**objekt, "deleted": True}


async def test_was_die_quelle_wieder_anbietet_kommt_zurueck(storage: DatabaseStorage) -> None:  # noqa: F811
    """Vorlage 1 und Sitzung 7 sind wieder da, 2 trägt die Marke noch, 3 und 4 gibt die Quelle nicht heraus."""
    vorlagen = [_vorlage(n) for n in (1, 2, 3, 4)]
    source_id, body_id = await _bestand(storage, *vorlagen)
    await storage.upsert_meeting(OParlProcessor().process_meeting(_sitzung(7), BODY), body_id)
    await _loeschen(storage, body_id, *(f"paper/{n}" for n in (1, 2, 3, 4)), "meeting/7")
    quelle = Quelle(vorlagen[0], _marke(vorlagen[1]), _sitzung(7), status={"paper/4": 401})

    stats = await _lauf(storage, source_id, body_id, quelle)

    assert quelle.abgerufen == ["meeting/7", "paper/1", "paper/2", "paper/3", "paper/4"]
    assert stats["loeschmarken"] == {"abrufe": 5, "zurueckgenommen": 2}
    assert (stats["papers"], stats["meetings"]) == (1, 1)
    assert await _geloescht(storage, OParlPaper) == {"2", "3", "4"}
    assert await _geloescht(storage, OParlMeeting) == set()

    # Beide Runden sind durch: bis zur nächsten kein Abruf
    assert set(await _stand(storage, source_id)) == {
        loeschmarken_pruefen.STAND_FRISCH,
        loeschmarken_pruefen.STAND_ALLE,
    }
    assert await _lauf(storage, source_id, body_id, quelle) == {} and quelle.abgerufen == []


async def test_geloeschte_teile_fragen_ihre_vorlage_und_ihre_sitzung_ab(storage: DatabaseStorage) -> None:  # noqa: F811
    """Beratung 11 ist wieder da, 12 noch gelöscht; ebenso Punkt 711 und 712 der Sitzung 7."""
    vorlage = _vorlage(1, _beratung(11, 7), _beratung(12, 7))
    source_id, body_id = await _bestand(storage, vorlage, _vorlage(2))
    sitzung = _sitzung(7, 11, 12)
    await storage.upsert_meeting(OParlProcessor().process_meeting(sitzung, BODY), body_id)
    await _loeschen(storage, body_id, "consultation/11", "consultation/12", "agendaitem/711", "agendaitem/712")
    quelle = Quelle(
        {**vorlage, "consultation": [_beratung(11, 7), _marke(_beratung(12, 7))]},
        {**sitzung, "agendaItem": [sitzung["agendaItem"][0], _marke(sitzung["agendaItem"][1])]},
    )

    await _lauf(storage, source_id, body_id, quelle)

    assert quelle.abgerufen == ["meeting/7", "paper/1"]
    assert await _geloescht(storage, OParlConsultation) == {"12"}
    assert await _geloescht(storage, OParlAgendaItem) == {"712"}


async def test_ruecknahme_aus_datenschutzgruenden_bleibt(storage: DatabaseStorage) -> None:  # noqa: F811
    source_id, body_id = await _bestand(storage, _vorlage(1), _vorlage(2, _beratung(11, 7)))
    await _loeschen(storage, body_id, "paper/1", "paper/2", "consultation/11")
    async with storage.get_session() as session:
        await session.execute(update(OParlPaper).values(deletion_reason=REASON_PRIVACY))
        await session.commit()

    quelle = Quelle(_vorlage(1), _vorlage(2, _beratung(11, 7)))
    assert await _lauf(storage, source_id, body_id, quelle) == {}
    assert quelle.abgerufen == []
    assert await _geloescht(storage, OParlPaper) == {"1", "2"}


async def test_nur_quellen_mit_reifezeit(storage: DatabaseStorage) -> None:  # noqa: F811
    source_id, body_id = await _bestand(storage, _vorlage(1))
    await _loeschen(storage, body_id, "paper/1")
    quelle = Quelle(_vorlage(1))
    assert await _lauf(storage, source_id, body_id, quelle, reife=None) == {}
    assert quelle.abgerufen == [] and await _stand(storage, source_id) == {}


async def test_kontingent_stoerung_und_runden(
    storage: DatabaseStorage,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Alte Löschungen: je Lauf zwei Abrufe, eine Störung hält die übrigen nicht auf; frische fragt er öfter ab."""
    monkeypatch.setattr(loeschmarken_pruefen, "KONTINGENT", 2)
    source_id, body_id = await _bestand(storage, *(_vorlage(n) for n in (1, 2, 3)))
    await _loeschen(storage, body_id, "paper/1", "paper/2", "paper/3")
    await _seit(storage, OParlPaper, timedelta(days=30))
    quelle = Quelle(_vorlage(3), status={"paper/2": 503})

    stats = await _lauf(storage, source_id, body_id, quelle)
    assert quelle.abgerufen == ["paper/1", "paper/2"]
    assert stats["loeschmarken"] == {"abrufe": 2, "zurueckgenommen": 0, "abbruch": "HTTP 503"}
    await _lauf(storage, source_id, body_id, quelle)
    assert quelle.abgerufen == ["paper/3"] and await _geloescht(storage, OParlPaper) == {"1", "2"}
    assert await _lauf(storage, source_id, body_id, quelle) == {}

    # Eine neue Löschung wartet höchstens RUNDE_FRISCH, nicht die Woche der übrigen
    await _loeschen(storage, body_id, "paper/3")
    vorbei = (datetime.now(UTC) - loeschmarken_pruefen.RUNDE_FRISCH - timedelta(minutes=1)).isoformat()
    for schluessel in (loeschmarken_pruefen.STAND_FRISCH, loeschmarken_pruefen.STAND_ALLE):
        await storage.note_gap_round(source_id, BODY, schluessel, {"fertig": vorbei})
    await _lauf(storage, source_id, body_id, quelle)
    assert quelle.abgerufen == ["paper/3"] and await _geloescht(storage, OParlPaper) == {"1", "2"}
