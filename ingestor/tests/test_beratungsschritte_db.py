# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vertagte Beratungen: je Tagesordnungspunkt eine eigene Zeile (``src/storage/beratungsschritte.py``), gegen PostgreSQL.

Nachgestellt sind SessionNet (die Vorlage nennt dieselbe Beratung je Sitzung einmal, die Liste nur eine Fassung) und
ALLRIS (die Quelle hängt die Beratung an den Punkt der neuen Sitzung um, der alte nennt keine mehr).

Braucht ``INGESTOR_TEST_DATABASE_URL`` (in der CI gesetzt; lokal ohne Datenbank übersprungen). Schema und Speicher wie
in ``test_beratungen_per_titel_db.py``.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy import select, text

from src.storage.beratungsschritte import schritt_kennung
from src.storage.database import DatabaseStorage
from src.storage.models import OParlConsultation
from src.sync.orchestrator import SyncOrchestrator
from src.sync.processor import OParlProcessor
from tests.test_beratungen_per_titel_db import schema, storage  # noqa: F401

BASE = "https://ris.example.org/oparl/bodies/1"
GREMIUM = f"{BASE}/organizations/gr/4"
MAI, JULI = f"{BASE}/meetings/5", f"{BASE}/meetings/7"
TOP_MAI, TOP_JULI = f"{BASE}/agendaitems/51", f"{BASE}/agendaitems/71"
VORLAGE = f"{BASE}/papers/1"
BERATUNG = f"{BASE}/consultations/9"
TITEL = "Radweg an der Promenade"
SCHRITT_JULI = schritt_kennung(BERATUNG, TOP_JULI)

pytestmark = pytest.mark.integration


class Quelle:
    """Eine Kommune mit der Vorlage ``VORLAGE``, die im Mai vertagt und im Juli beraten wird."""

    def __init__(self, speicher: DatabaseStorage) -> None:
        self.storage = speicher
        self.processor = OParlProcessor()
        self.body_id: uuid.UUID

    async def anlegen(self) -> Quelle:
        source_id = await self.storage.upsert_source(f"{BASE}/system", "Musterstadt")
        body = self.processor.process_body({"id": BASE, "type": _typ("Body"), "name": "Musterstadt"}, BASE)
        self.body_id = await self.storage.upsert_body(body, source_id)
        return self

    async def sitzung(self, sitzung: str, start: str, punkt: str, titel: str = TITEL, **felder: Any) -> None:
        daten = {
            "id": sitzung,
            "type": _typ("Meeting"),
            "start": f"{start}T17:00:00+02:00",
            "organization": [GREMIUM],
            "agendaItem": [{"id": punkt, "type": _typ("AgendaItem"), "number": "4", "name": titel, **felder}],
        }
        await self.storage.upsert_meeting(self.processor.process_meeting(daten, BASE), self.body_id)

    async def vorlage(self, *beratungen: dict[str, Any]) -> None:
        daten = {"id": VORLAGE, "type": _typ("Paper"), "name": TITEL, "consultation": list(beratungen)}
        await self.storage.upsert_paper(self.processor.process_paper(daten, BASE), self.body_id)

    async def liste(self, **felder: Any) -> None:
        """Fassung aus der Beratungsliste."""
        orchestrator = self._orchestrator()
        daten = {"id": BERATUNG, "type": _typ("Consultation"), "paper": VORLAGE, **felder}
        beratung = self.processor.process_consultation(daten, BASE)
        assert await orchestrator._store_entity(beratung, self.body_id, "consultation")

    async def lauf(self, full: bool = True) -> dict[str, Any]:
        stats: dict[str, Any] = {}
        await self._orchestrator()._beratungsschritte(self.body_id, full, stats)
        return stats.get("beratungsschritte", {})

    def _orchestrator(self) -> SyncOrchestrator:
        orchestrator = SyncOrchestrator.__new__(SyncOrchestrator)
        orchestrator.storage, orchestrator.processor = self.storage, self.processor
        return orchestrator

    async def bestand(self) -> dict[str, tuple[str | None, str | None, str | None]]:
        """Nicht gelöschte Beratungen der Vorlage: Kennung -> Sitzung, Punkt, Rolle."""
        async with self.storage.get_session() as session:
            zeilen = await session.execute(select(OParlConsultation).where(OParlConsultation.deleted.isnot(True)))
            beratungen = zeilen.scalars().all()
        assert all(b.paper_id is not None for b in beratungen)
        return {b.external_id: (b.meeting_external_id, b.agenda_item_external_id, b.role) for b in beratungen}

    async def ereignisse(self) -> int:
        async with self.storage.get_session() as session:
            found = await session.execute(text("SELECT count(*) FROM events_event WHERE type LIKE 'ris.consultation%'"))
            return int(found.scalar_one())


def _typ(name: str) -> str:
    return f"https://schema.oparl.org/1.1/{name}"


def _fassung(sitzung: str, punkt: str, rolle: str, **felder: Any) -> dict[str, Any]:
    grund = {"id": BERATUNG, "type": _typ("Consultation"), "paper": VORLAGE}
    return {**grund, "meeting": sitzung, "agendaItem": punkt, "role": rolle, **felder}


@pytest.fixture
async def quelle(storage: DatabaseStorage) -> Quelle:  # noqa: F811
    angelegt = await Quelle(storage).anlegen()
    await angelegt.sitzung(MAI, "2026-05-21", TOP_MAI, consultation=BERATUNG, result="vertagt")
    await angelegt.sitzung(JULI, "2026-07-02", TOP_JULI, consultation=BERATUNG)
    return angelegt


async def test_sessionnet_nennt_dieselbe_beratung_je_sitzung(quelle: Quelle) -> None:
    fassungen = [_fassung(MAI, TOP_MAI, "Vorberatung"), _fassung(JULI, TOP_JULI, "Entscheidung")]
    beide = {BERATUNG: (MAI, TOP_MAI, "Vorberatung"), SCHRITT_JULI: (JULI, TOP_JULI, "Entscheidung")}
    await quelle.vorlage(*fassungen)
    assert await quelle.bestand() == beide

    # Weder die Liste, die eine beliebige Fassung nennt, noch eine andere Reihenfolge oder der Lauf danach ändern etwas
    anzahl = await quelle.ereignisse()
    await quelle.liste(meeting=JULI, agendaItem=TOP_JULI, role="Entscheidung")
    await quelle.liste(meeting=MAI, agendaItem=TOP_MAI, role="Vorberatung")
    await quelle.vorlage(*reversed(fassungen))
    assert await quelle.lauf() == {}
    assert await quelle.bestand() == beide
    assert await quelle.ereignisse() == anzahl


async def test_unbekannter_punkt_bekommt_keinen_schritt(quelle: Quelle) -> None:
    # Nichtöffentliche Sitzung: Der Bestand kennt den Punkt nicht, gleich in welcher Reihenfolge die Quelle ihn nennt
    await quelle.sitzung(MAI, "2026-05-21", TOP_MAI, titel="Verkehr")
    fremd = _fassung(f"{BASE}/meetings/6", f"{BASE}/agendaitems/61", "Vorberatung")
    for rolle, fremd_zuerst in (("Entscheidung", True), ("Anhörung", False)):
        fassungen = [fremd, _fassung(JULI, TOP_JULI, rolle)]
        await quelle.vorlage(*(fassungen if fremd_zuerst else reversed(fassungen)))
        assert await quelle.bestand() == {BERATUNG: (JULI, TOP_JULI, rolle)}
        assert await quelle.lauf() == {}


async def test_schritt_behaelt_seine_rolle_wenn_die_vorlage_vor_der_sitzung_kommt(quelle: Quelle) -> None:
    herbst, top = f"{BASE}/meetings/9", f"{BASE}/agendaitems/91"
    await quelle.vorlage(_fassung(MAI, TOP_MAI, "Vorberatung"), _fassung(herbst, top, "Entscheidung"))
    assert await quelle.bestand() == {BERATUNG: (MAI, TOP_MAI, "Vorberatung")}
    await quelle.sitzung(herbst, "2026-09-24", top, consultation=BERATUNG)
    await quelle.lauf()
    assert (await quelle.bestand())[schritt_kennung(BERATUNG, top)] == (herbst, top, "Entscheidung")


async def test_kein_schritt_in_einer_geloeschten_sitzung(storage: DatabaseStorage, quelle: Quelle) -> None:  # noqa: F811
    async with storage.get_session() as session:
        await session.execute(text("UPDATE oparl_meetings SET deleted = true WHERE external_id = :m"), {"m": JULI})
        await session.commit()
    await quelle.vorlage(_fassung(MAI, TOP_MAI, "Vorberatung"), _fassung(JULI, TOP_JULI, "Entscheidung"))
    assert await quelle.bestand() == {BERATUNG: (MAI, TOP_MAI, "Vorberatung")}


async def test_schritt_aus_der_vorlage_braucht_keinen_verweis_des_punkts(quelle: Quelle) -> None:
    await quelle.sitzung(MAI, "2026-05-21", TOP_MAI, titel="Verkehr")
    await quelle.sitzung(JULI, "2026-07-02", TOP_JULI, titel="Verkehr")
    fassungen = [_fassung(MAI, TOP_MAI, "Vorberatung"), _fassung(JULI, TOP_JULI, "Entscheidung")]
    for _ in range(2):
        await quelle.vorlage(*fassungen)
        assert await quelle.lauf() == {}
        assert len(await quelle.bestand()) == 2


async def test_allris_haengt_die_beratung_um(quelle: Quelle) -> None:
    await quelle.vorlage({"id": BERATUNG, "role": "Entscheidung"})
    await quelle.liste(meeting=MAI, agendaitem=TOP_MAI, role="Entscheidung")
    await quelle.sitzung(MAI, "2026-05-21", TOP_MAI, titel=f" {TITEL.upper()}\n", result="vertagt")

    await quelle.liste(meeting=JULI, agendaitem=TOP_JULI, role="Entscheidung")

    beide = {BERATUNG: (MAI, TOP_MAI, "Entscheidung"), SCHRITT_JULI: (JULI, TOP_JULI, "Entscheidung")}
    assert await quelle.bestand() == beide
    assert await quelle.lauf() == {}
    assert await quelle.bestand() == beide


async def test_punkt_nennt_eine_beratung_die_woanders_steht(quelle: Quelle) -> None:
    # Die Quelle hat die Beratung umgehängt, ohne ihren Zeitstempel zu ändern: Nur der neue Punkt nennt sie
    await quelle.vorlage(_fassung(MAI, TOP_MAI, "Entscheidung"))
    probe = await quelle.storage.sync_consultation_steps(
        quelle.body_id, quelle.processor.process_consultation, apply=False
    )
    assert probe == (1, 0) and len(await quelle.bestand()) == 1
    assert await quelle.lauf() == {"ergaenzt": 1, "ueberholt": 0}
    assert (await quelle.bestand())[SCHRITT_JULI] == (JULI, TOP_JULI, "Entscheidung")
    assert await quelle.lauf() == {}


async def test_inkrementell_nur_sitzungen_der_letzten_monate(quelle: Quelle) -> None:
    await quelle.sitzung(JULI, "2020-07-02", TOP_JULI, consultation=BERATUNG)
    await quelle.vorlage(_fassung(MAI, TOP_MAI, "Entscheidung"))
    assert await quelle.lauf(full=False) == {}
    assert await quelle.lauf() == {"ergaenzt": 1, "ueberholt": 0}


@pytest.mark.parametrize("titel", ["Neubau der Sporthalle", TITEL])
async def test_abgesetzter_punkt_behaelt_die_beratung_nicht(quelle: Quelle, titel: str) -> None:
    # Der alte Punkt trägt jetzt ein anderes Thema bzw. eine andere Beratung: Die Zeile wechselt den Punkt wie bisher
    await quelle.vorlage({"id": BERATUNG, "role": "Entscheidung"})
    await quelle.liste(meeting=MAI, agendaItem=TOP_MAI, role="Entscheidung")
    andere = {"consultation": f"{BASE}/consultations/10"} if titel == TITEL else {}
    await quelle.sitzung(MAI, "2026-05-21", TOP_MAI, titel=titel, **andere)
    await quelle.liste(meeting=JULI, agendaItem=TOP_JULI, role="Entscheidung")
    assert await quelle.bestand() == {BERATUNG: (JULI, TOP_JULI, "Entscheidung")}


async def test_ueberholte_schritte_fallen_weg(storage: DatabaseStorage, quelle: Quelle) -> None:  # noqa: F811
    await quelle.vorlage(_fassung(MAI, TOP_MAI, "Vorberatung"), _fassung(JULI, TOP_JULI, "Entscheidung"))
    # Punkt der Beratung gelöscht: Die Zeile der Quelle übernimmt den Schritt, seine Zeile ist überholt
    await storage.mark_entity_deleted("agendaitem", TOP_MAI, body_id=quelle.body_id)
    await quelle.liste(meeting=JULI, agendaItem=TOP_JULI, role="Entscheidung")
    assert await quelle.lauf() == {"ergaenzt": 0, "ueberholt": 1}
    assert await quelle.bestand() == {BERATUNG: (JULI, TOP_JULI, "Entscheidung")}


async def test_schritte_enden_mit_der_beratung(storage: DatabaseStorage, quelle: Quelle) -> None:  # noqa: F811
    await quelle.vorlage(_fassung(MAI, TOP_MAI, "Vorberatung"), _fassung(JULI, TOP_JULI, "Entscheidung"))
    assert await storage.active_external_ids("consultation", quelle.body_id) == [BERATUNG]
    await quelle.vorlage(_fassung(MAI, TOP_MAI, "Vorberatung"), _fassung(JULI, TOP_JULI, "Entscheidung"))
    assert len(await quelle.bestand()) == 2
    # Die Vorlage nennt die Beratung nicht mehr
    await quelle.vorlage()
    assert await quelle.bestand() == {}
    assert await quelle.lauf() == {}


async def test_sitzung_ohne_gueltigen_punkt_faellt_weg(storage: DatabaseStorage, quelle: Quelle) -> None:  # noqa: F811
    await quelle.vorlage(_fassung(MAI, TOP_MAI, "Entscheidung"))
    # Eingebettet nennt ALLRIS die Sitzung nie, und solange der Punkt steht, bleibt sie auch bei der Liste
    await quelle.vorlage({"id": BERATUNG, "role": "Entscheidung"})
    await quelle.liste(role="Entscheidung")
    assert await quelle.bestand() == {BERATUNG: (MAI, TOP_MAI, "Entscheidung")}
    await storage.mark_entity_deleted("agendaitem", TOP_MAI, body_id=quelle.body_id)
    await quelle.vorlage({"id": BERATUNG, "role": "Entscheidung"})
    assert await quelle.bestand() == {BERATUNG: (MAI, TOP_MAI, "Entscheidung")}
    # Auch ein Bezug, den nur der Punkt nannte, wird als entfallen gemeldet
    anzahl = await quelle.ereignisse()
    await quelle.liste(role="Entscheidung")
    assert await quelle.bestand() == {BERATUNG: (None, None, "Entscheidung")}
    assert await quelle.ereignisse() == anzahl + 1


async def test_gremien_die_nur_sitzungen_nennen(storage: DatabaseStorage, quelle: Quelle) -> None:  # noqa: F811
    assert await storage.unknown_organizations_of_meetings(quelle.body_id) == [GREMIUM]
    daten = {"id": GREMIUM, "type": _typ("Organization"), "name": "Bauausschuss"}
    await storage.upsert_organization(quelle.processor.process_organization(daten, BASE), quelle.body_id)
    assert await storage.unknown_organizations_of_meetings(quelle.body_id) == []
