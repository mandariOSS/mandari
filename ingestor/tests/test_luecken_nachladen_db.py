# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungen und Beratungen nachladen, die der Bestand nennt und die ihm fehlen (``src/sync/luecken_nachladen.py``), gegen
PostgreSQL: Die Sitzungsliste der Quelle ist unvollständig, die Vorlagen nennen die Sitzungen aber.

Braucht ``INGESTOR_TEST_DATABASE_URL`` (in der CI gesetzt; lokal ohne Datenbank übersprungen).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select

from src.client.oparl_client import FetchResult
from src.storage.database import SYNC_CONFIG_GAP_ROUNDS_KEY, DatabaseStorage
from src.storage.models import OParlAgendaItem, OParlConsultation, OParlMeeting, OParlPaper
from src.sync import luecken_nachladen
from src.sync.orchestrator import SyncOrchestrator
from src.sync.processor import OParlProcessor
from tests.test_beratungen_nachladen_db import schema, storage  # noqa: F401 - Vorrichtungen

RIS = "https://ris.example.org/webservice/oparl/v1.1"
BODY = f"{RIS}/body/1"
TYP = "https://schema.oparl.org/1.1"

pytestmark = pytest.mark.integration


def _sitzung(nr: int, *beratungen: int) -> dict[str, Any]:
    return {
        "id": f"{BODY}/meeting/{nr}",
        "type": f"{TYP}/Meeting",
        "name": f"Rat ({nr}. Sitzung)",
        "start": "2024-05-20T17:00:00+02:00",
        "agendaItem": [
            {
                "id": f"{BODY}/agendaitem/{nr}{b}",
                "type": f"{TYP}/AgendaItem",
                "number": str(i),
                "name": "Haushalt",
                "consultation": f"{BODY}/consultation/{b}",
            }
            for i, b in enumerate(beratungen, 1)
        ],
    }


def _beratung(nr: int, sitzung: int, vorlage: int | None = None) -> dict[str, Any]:
    werte = {
        "id": f"{BODY}/consultation/{nr}",
        "type": f"{TYP}/Consultation",
        "meeting": f"{BODY}/meeting/{sitzung}",
        "agendaItem": f"{BODY}/agendaitem/{sitzung}{nr}",
    }
    return werte if vorlage is None else {**werte, "paper": f"{BODY}/paper/{vorlage}"}


def _vorlage(nr: int, *beratungen: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": f"{BODY}/paper/{nr}",
        "type": f"{TYP}/Paper",
        "name": f"Vorlage {nr}",
        "reference": f"2024/{nr}",
        "consultation": list(beratungen),
    }


class Quelle:
    """Liefert jedes Objekt einzeln, auch wenn es in keiner Liste steht; ``status``: Absage je Kennung."""

    def __init__(self, *objekte: dict[str, Any], status: dict[str, int] | None = None) -> None:
        self.objekte = {o["id"]: o for o in objekte}
        self.status = status or {}
        self.abgerufen: list[str] = []

    def deadline_passed(self) -> bool:
        return False

    async def fetch_optional(self, url: str) -> FetchResult:
        self.abgerufen.append(url.removeprefix(f"{BODY}/"))
        if url in self.objekte:
            return FetchResult(url=url, data=self.objekte[url], status_code=200)
        status = self.status.get(url.removeprefix(f"{BODY}/"), 404)
        return FetchResult(url=url, data=None, status_code=status, error=f"HTTP {status}")


async def _bestand(storage: DatabaseStorage, *vorlagen: dict[str, Any]) -> tuple[uuid.UUID, uuid.UUID]:  # noqa: F811
    processor = OParlProcessor()
    source_id = await storage.upsert_source(f"{RIS}/system", "Stadt Beispiel")
    body = processor.process_body({"id": BODY, "type": f"{TYP}/Body", "name": "Stadt Beispiel"}, BODY)
    body_id = await storage.upsert_body(body, source_id)
    for vorlage in vorlagen:
        await storage.upsert_paper(processor.process_paper(vorlage, BODY), body_id)
    return source_id, body_id


async def _lauf(
    storage: DatabaseStorage,  # noqa: F811
    source_id: uuid.UUID,
    body_id: uuid.UUID,
    quelle: Quelle,
) -> dict[str, Any]:
    orchestrator = SyncOrchestrator.__new__(SyncOrchestrator)
    orchestrator.storage = storage
    orchestrator.processor = OParlProcessor()
    stats: dict[str, Any] = {}
    quelle.abgerufen.clear()
    await orchestrator._luecken_nachladen(quelle, source_id, body_id, BODY, "Beispiel", stats)  # type: ignore[arg-type]
    return stats


async def _kennungen(storage: DatabaseStorage, modell: Any) -> set[str]:  # noqa: F811
    async with storage.get_session() as session:
        return {k.rsplit("/", 1)[1] for k in (await session.execute(select(modell.external_id))).scalars()}


async def _stand(storage: DatabaseStorage, source_id: uuid.UUID) -> dict[str, Any]:  # noqa: F811
    return (await storage.source_sync_config(source_id)).get(SYNC_CONFIG_GAP_ROUNDS_KEY, {}).get(BODY, {})


async def test_genannte_sitzung_kommt_samt_tagesordnung_und_weiteren_vorlagen(storage: DatabaseStorage) -> None:  # noqa: F811
    """Vorlage 1 nennt Sitzung 7. Deren Tagesordnung nennt Beratung 12, die zur unbekannten Vorlage 2 gehört."""
    source_id, body_id = await _bestand(storage, _vorlage(1, _beratung(11, 7)))
    quelle = Quelle(_sitzung(7, 11, 12), _beratung(12, 7, 2), _vorlage(2, _beratung(12, 7)))

    stats = await _lauf(storage, source_id, body_id, quelle)

    assert quelle.abgerufen == ["meeting/7", "consultation/12", "paper/2"]
    assert stats["luecken"] == {"sitzungen": 1, "beratungen": 1, "vorlagen": 1, "abrufe": 3}
    assert (stats["meetings"], stats["consultations"], stats["papers"]) == (1, 1, 1)
    assert await _kennungen(storage, OParlMeeting) == {"7"}
    assert await _kennungen(storage, OParlAgendaItem) == {"711", "712"}
    assert await _kennungen(storage, OParlPaper) == {"1", "2"}
    assert await _kennungen(storage, OParlConsultation) == {"11", "12"}

    # Beide Runden sind durch: kein weiterer Abruf und keine Abfrage bis zur nächsten Runde
    assert set(await _stand(storage, source_id)) == {"sitzungen", "beratungen"}
    assert await _lauf(storage, source_id, body_id, quelle) == {}
    assert quelle.abgerufen == []


async def test_abgelehnte_sitzungen_halten_die_uebrigen_nicht_auf(storage: DatabaseStorage) -> None:  # noqa: F811
    """Je Lauf zwei Abrufe: Die nichtöffentlichen Sitzungen 1 und 2 kosten einen Lauf, danach geht es weiter."""
    source_id, body_id = await _bestand(storage, _vorlage(1, *(_beratung(20 + n, n) for n in (1, 2, 3, 4, 5))))
    await storage.set_source_sync_config_value(source_id, "luecken_nachladen", 2)
    quelle = Quelle(_sitzung(3), _sitzung(4), _sitzung(5), status={"meeting/1": 401, "meeting/2": 403})

    abrufe = []
    for _ in range(4):
        await _lauf(storage, source_id, body_id, quelle)
        abrufe.append(list(quelle.abgerufen))

    assert abrufe == [["meeting/1", "meeting/2"], ["meeting/3", "meeting/4"], ["meeting/5"], []]
    assert await _kennungen(storage, OParlMeeting) == {"3", "4", "5"}


async def test_stoerung_beendet_den_lauf_und_der_naechste_macht_dahinter_weiter(storage: DatabaseStorage) -> None:  # noqa: F811
    source_id, body_id = await _bestand(storage, _vorlage(1, *(_beratung(20 + n, n) for n in (1, 2, 3))))
    quelle = Quelle(_sitzung(1), _sitzung(3), status={"meeting/2": 503})

    stats = await _lauf(storage, source_id, body_id, quelle)
    assert quelle.abgerufen == ["meeting/1", "meeting/2"] and stats["luecken"]["abbruch"] == "HTTP 503"

    await _lauf(storage, source_id, body_id, quelle)
    assert quelle.abgerufen == ["meeting/3"]

    # Nächste Runde nach einer Woche: Nur was noch fehlt, wird wieder angefragt
    vorbei = (datetime.now(UTC) - luecken_nachladen.RUNDE_NACH - timedelta(minutes=1)).isoformat()
    await storage.note_gap_round(source_id, BODY, "sitzungen", {"fertig": vorbei})
    quelle.objekte[f"{BODY}/meeting/2"] = _sitzung(2)
    await _lauf(storage, source_id, body_id, quelle)
    assert quelle.abgerufen == ["meeting/2"]
    assert await _kennungen(storage, OParlMeeting) == {"1", "2", "3"}


async def test_null_schaltet_aus_und_fremde_server_bleiben_unberuehrt(storage: DatabaseStorage) -> None:  # noqa: F811
    fremd = {**_beratung(21, 1), "meeting": "https://andere.example.org/meeting/9"}
    source_id, body_id = await _bestand(storage, _vorlage(1, fremd, _beratung(22, 2)))
    quelle = Quelle(_sitzung(2))
    await storage.set_source_sync_config_value(source_id, "luecken_nachladen", 0)
    assert await _lauf(storage, source_id, body_id, quelle) == {} and quelle.abgerufen == []

    await storage.set_source_sync_config_value(source_id, "luecken_nachladen", 10)
    await _lauf(storage, source_id, body_id, quelle)
    assert quelle.abgerufen == ["meeting/2"]


async def test_umbenannte_sitzung_und_beratung_ohne_vorlage(storage: DatabaseStorage) -> None:  # noqa: F811
    """more! rubin führt Sitzung 7 nach dem Termin als ``ni_7`` weiter; Beratung 12 nennt keine Vorlage mehr."""
    source_id, body_id = await _bestand(storage, _vorlage(1, _beratung(11, 7)))
    neu = {**_sitzung(7, 11, 12), "id": f"{BODY}/meeting/ni_7"}
    await storage.upsert_meeting(OParlProcessor().process_meeting(neu, BODY), body_id)
    quelle = Quelle(neu, _beratung(12, 7))

    await _lauf(storage, source_id, body_id, quelle)

    assert quelle.abgerufen == ["consultation/12"]
    assert await _kennungen(storage, OParlConsultation) == {"11"}
    assert await _kennungen(storage, OParlMeeting) == {"ni_7"}
