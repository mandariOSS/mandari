# SPDX-License-Identifier: AGPL-3.0-or-later
"""„Ähnliche Vorgänge“ und Werkzeuge der KI-Antworten aus der Suche nach Bedeutung (Issue #1694)."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from django.test import Client
from django.urls import reverse

from insight_ai.services import chat_tools
from insight_ai.services.chat_tools import ToolContext, context_for, run_tool
from insight_ai.tests.musterstadt import JETZT, Musterstadt, baue_musterstadt
from insight_core.services import aehnliche_vorgaenge
from insight_search.vektor import suche as vektorsuche
from insight_search.vektor.suche import Treffer

pytestmark = pytest.mark.django_db


@pytest.fixture
def stadt() -> Musterstadt:
    return baue_musterstadt()


@pytest.fixture
def ctx(stadt: Musterstadt) -> ToolContext:
    kontext = context_for(stadt.body.pk, now=JETZT)
    assert kontext is not None
    return kontext


@pytest.fixture
def an(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vektorsuche, "aktiv", lambda: True)


def rufe(ctx: ToolContext, werkzeug: str, /, **args: Any) -> dict[str, Any]:
    ergebnis = json.loads(run_tool(werkzeug, json.dumps(args), ctx))
    assert isinstance(ergebnis, dict)
    return ergebnis


def test_werkzeuge_der_bedeutung_nur_wenn_eingeschaltet(monkeypatch: pytest.MonkeyPatch) -> None:
    namen = {t["function"]["name"] for t in chat_tools.werkzeuge()}
    assert namen.isdisjoint(chat_tools.BEDEUTUNG_WERKZEUGE)

    monkeypatch.setattr(vektorsuche, "aktiv", lambda: True)
    assert {t["function"]["name"] for t in chat_tools.werkzeuge()} >= chat_tools.BEDEUTUNG_WERKZEUGE


def test_fundstellen_ohne_schalter_mit_hinweis(ctx: ToolContext) -> None:
    assert "fehler" in rufe(ctx, "fundstellen_nach_bedeutung", text="Schulwege")


def test_fundstellen_nach_bedeutung(
    ctx: ToolContext, stadt: Musterstadt, an: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    aufrufe: list[dict[str, Any]] = []

    def finden(query: str, **angaben: Any) -> list[Treffer]:
        aufrufe.append({"query": query, **angaben})
        return [
            Treffer("paper", str(stadt.vorlage.pk), 0.2, str(stadt.datei.pk), 0, 40),
            # Datei einer anderen Kommune: kommt nie aus der Fassade
            Treffer("paper", str(stadt.fremde_vorlage.pk), 0.3, str(stadt.fremde_datei.pk), 0, 40),
        ]

    monkeypatch.setattr(vektorsuche, "bedeutung", finden)
    monkeypatch.setattr(
        vektorsuche,
        "auszuege",
        lambda treffer, laenge=0: {t.datei_id: "Sichere Wege zur Grundschule mit dem Rad" for t in treffer},
    )

    ergebnis = rufe(ctx, "fundstellen_nach_bedeutung", text="Radwege an Schulen")

    assert aufrufe == [{"query": "Radwege an Schulen", "body_ids": [str(stadt.body.pk)], "arten": ["datei"]}]
    assert ergebnis["anzahl"] == 1
    fund = ergebnis["fundstellen"][0]
    assert fund["id"] == str(stadt.datei.pk)
    assert fund["fundstelle"] == "Sichere Wege zur Grundschule mit dem Rad"
    assert fund["link"] == f"/insight/vorgaenge/{stadt.vorlage.pk}/"
    assert fund["link"] in ctx.detail_urls


def test_aehnliche_vorgaenge_als_werkzeug(
    ctx: ToolContext, stadt: Musterstadt, an: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        vektorsuche,
        "aehnliche_vorgaenge",
        lambda vorgang_id, body_ids, limit=5: [str(stadt.grundstueck.pk), str(stadt.fremde_vorlage.pk)],
    )

    ergebnis = rufe(ctx, "aehnliche_vorgaenge", id=str(stadt.vorlage.pk))

    assert [v["link"] for v in ergebnis["vorgaenge"]] == [f"/insight/vorgaenge/{stadt.grundstueck.pk}/"]
    assert "fehler" in rufe(ctx, "aehnliche_vorgaenge", id=str(uuid.uuid4()))


def test_aehnliche_vorgaenge_im_buergerportal(stadt: Musterstadt, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        vektorsuche,
        "aehnliche_vorgaenge",
        lambda vorgang_id, body_ids, limit=5: [str(stadt.grundstueck.pk), str(uuid.uuid4())],
    )

    gefunden = aehnliche_vorgaenge.fuer_vorgang(stadt.vorlage)
    antwort = Client().get(reverse("insight_core:insight:paper_detail", args=[stadt.vorlage.pk]))

    assert gefunden == [stadt.grundstueck]
    assert antwort.status_code == 200
    html = antwort.content.decode()
    assert 'data-testid="aehnliche-vorgaenge"' in html
    assert reverse("insight_core:insight:paper_detail", args=[stadt.grundstueck.pk]) in html


def test_ohne_bedeutung_kein_abschnitt(stadt: Musterstadt) -> None:
    antwort = Client().get(reverse("insight_core:insight:paper_detail", args=[stadt.vorlage.pk]))

    assert antwort.status_code == 200
    assert "aehnliche-vorgaenge" not in antwort.content.decode()
