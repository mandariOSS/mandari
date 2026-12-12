# SPDX-License-Identifier: AGPL-3.0-or-later
"""Vertrag der Abfragen zum internen Umsetzungsstand zwischen Session und Work (Issue #538)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any

import pytest

from hub.contracts import beschlussstand
from hub.contracts.validation import schema_problems

BESCHLUSS = str(uuid.uuid4())
KOMMUNE = str(uuid.uuid4())


def _staende(**anders: Any) -> dict[str, Any]:
    return {
        "version": 1,
        "bodies": [KOMMUNE],
        "items": [{"id": BESCHLUSS, "body": KOMMUNE, "status": "in_progress", "deadline": "2026-12-31"}],
        "matches": [BESCHLUSS],
    } | anders


def _angaben(**anders: Any) -> dict[str, Any]:
    eintrag = {
        "id": BESCHLUSS,
        "body": KOMMUNE,
        "status": "open",
        "deadline": None,
        "note": "Vermerk",
        "recipient": "Tiefbauamt",
        "updated_at": "2026-12-01T10:00:00+00:00",
    } | anders
    return {"version": 1, "items": [eintrag]}


@pytest.mark.parametrize("name", [beschlussstand.STATES, beschlussstand.DETAILS])
def test_schemas_sind_gueltiges_json_schema(name: str) -> None:
    for schema in beschlussstand.SCHEMAS[name].values():
        assert schema_problems(schema) == []


def test_staende_lesen() -> None:
    staende = beschlussstand.staende_lesen(_staende())

    assert staende == beschlussstand.Staende(
        bodies=frozenset({KOMMUNE}),
        items=(beschlussstand.Stand(id=BESCHLUSS, body=KOMMUNE, status="in_progress", deadline=date(2026, 12, 31)),),
        matches=frozenset({BESCHLUSS}),
    )


def test_angaben_lesen() -> None:
    (angaben,) = beschlussstand.angaben_lesen(_angaben()) or ()

    assert (angaben.status, angaben.deadline, angaben.note, angaben.recipient) == (
        "open",
        None,
        "Vermerk",
        "Tiefbauamt",
    )
    assert angaben.updated_at == datetime(2026, 12, 1, 10, tzinfo=UTC)


@pytest.mark.parametrize(
    "daten",
    [
        None,
        {},
        _staende(version=2),
        _staende(items=[{"id": BESCHLUSS, "body": KOMMUNE, "status": "unbekannt", "deadline": None}]),
        _staende(bodies=["keine-kennung"]),
        _staende(zusatz=True),
    ],
    ids=["leer", "ohne-version", "unbekannte-version", "unbekannter-stand", "kennung", "zusatzfeld"],
)
def test_unpassendes_ergebnis_ergibt_nichts(daten: Any, caplog: Any) -> None:
    """Passt das Ergebnis nicht zum Vertrag, bleibt Work bei den öffentlichen Angaben; das Protokoll nennt keine Werte."""
    assert beschlussstand.staende_lesen(daten) is None
    assert BESCHLUSS not in caplog.text and KOMMUNE not in caplog.text


def test_unpassende_angaben_ergeben_nichts() -> None:
    assert beschlussstand.angaben_lesen(_angaben(note=None)) is None
    assert beschlussstand.angaben_lesen(_angaben(updated_at="gestern")) is None
    zu_viele = _angaben()
    zu_viele["items"] = zu_viele["items"] * (beschlussstand.MAX_ITEMS + 1)
    assert beschlussstand.angaben_lesen(zu_viele) is None
