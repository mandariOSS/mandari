# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sitzung einer Beratung bei more! rubin unter ihrer heutigen Kennung (Issue #2000), ohne Datenbank."""

from __future__ import annotations

from typing import Any

import pytest

from src.client.oparl_compat import consultation_meeting
from src.sync.processor import OParlProcessor

GI = "https://gladbeck.gremien.info/oparl"
ALT = f"{GI}/meeting/2026-UKEA-6"
NEU = f"{GI}/meeting/ni_2026-UKEA-6"


@pytest.mark.parametrize(
    ("meeting", "agenda_item", "erwartet"),
    [
        (ALT, f"{GI}/agendaItem/ni_2026-UKEA-6%7C13%7C1", NEU),
        (ALT, f"{GI}/agendaItem/ni_2026-UKEA-6%7c13%7c1", NEU),
        (ALT, f"{GI}/agendaItem/ni_2026-UKEA-6|13|1", NEU),
        # Vor dem Termin tragen Sitzung und Punkt die alte Kennung
        (ALT, f"{GI}/agendaItem/2026-UKEA-6%7C13%7C1", ALT),
        # Schon umgestellt
        (NEU, f"{GI}/agendaItem/ni_2026-UKEA-6%7C13%7C1", NEU),
        # Punkt einer anderen Sitzung, auch wenn deren Kennung mit derselben Zeichenfolge beginnt
        (ALT, f"{GI}/agendaItem/ni_2026-UKEA-61%7C13%7C1", ALT),
        # Punkt einer anderen Quelle
        (ALT, "https://mettmann.gremien.info/oparl/agendaItem/ni_2026-UKEA-6%7C13%7C1", ALT),
        (ALT, None, ALT),
        (None, f"{GI}/agendaItem/ni_2026-UKEA-6%7C13%7C1", None),
        ({"id": ALT}, None, None),
        ("https://ris.example.org/meetings/12", "https://ris.example.org/agendaItems/7", "https://ris.example.org/meetings/12"),
    ],
)  # fmt: skip
def test_sitzung_der_beratung(meeting: Any, agenda_item: str | None, erwartet: str | None) -> None:
    daten = {"meeting": meeting, "agendaItem": agenda_item}
    assert consultation_meeting(daten) == erwartet


def test_kein_objekt() -> None:
    assert consultation_meeting(None) is None
    assert consultation_meeting("x") is None


def test_rohdaten_bleiben_wie_geliefert() -> None:
    daten = {
        "id": f"{GI}/consultation/1",
        "type": "https://schema.oparl.org/1.0/Consultation",
        "meeting": ALT,
        "agendaItem": f"{GI}/agendaItem/ni_2026-UKEA-6%7C13%7C1",
    }
    beratung = OParlProcessor().process_consultation(daten)
    assert beratung.meeting_external_id == NEU
    assert beratung.raw_json["meeting"] == ALT
