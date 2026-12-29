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
    monkeypatch.setattr(vektorsuche, "aktiv", lambda *_: True)


def rufe(ctx: ToolContext, werkzeug: str, /, **args: Any) -> dict[str, Any]:
    ergebnis = json.loads(run_tool(werkzeug, json.dumps(args), ctx))
    assert isinstance(ergebnis, dict)
    return ergebnis


def test_werkzeuge_der_bedeutung_nur_wenn_eingeschaltet(monkeypatch: pytest.MonkeyPatch) -> None:
    namen = {t["function"]["name"] for t in chat_tools.werkzeuge()}
    assert namen.isdisjoint(chat_tools.BEDEUTUNG_WERKZEUGE)

    monkeypatch.setattr(vektorsuche, "aktiv", lambda *_: True)
    assert {t["function"]["name"] for t in chat_tools.werkzeuge()} >= chat_tools.BEDEUTUNG_WERKZEUGE


def test_werkzeuge_der_bedeutung_in_der_vorschau_eines_portals(
    stadt: Musterstadt, monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    """Der Schalter eines noch nicht freigeschalteten Kommunenportals (Epic #2040) geht ``SUCHE_HYBRID`` vor."""
    monkeypatch.setattr(vektorsuche, "verfuegbar", lambda: True)
    monkeypatch.setattr(vektorsuche, "bedeutung", lambda *_, **__: [])
    for schalter, bedeutung in (("aus", True), ("aktiv", False)):
        settings.SUCHE_HYBRID = schalter
        kontext = context_for(stadt.body.pk, now=JETZT, bedeutung=bedeutung)
        assert kontext is not None
        namen = {t["function"]["name"] for t in kontext.werkzeuge()}
        assert (namen >= chat_tools.BEDEUTUNG_WERKZEUGE) is bedeutung
        assert ("fehler" in rufe(kontext, "fundstellen_nach_bedeutung", text="Schulwege")) is not bedeutung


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
        lambda vorgang_id, body_ids, limit=5, vorgabe=None: [str(stadt.grundstueck.pk), str(stadt.fremde_vorlage.pk)],
    )

    ergebnis = rufe(ctx, "aehnliche_vorgaenge", id=str(stadt.vorlage.pk))

    assert [v["link"] for v in ergebnis["vorgaenge"]] == [f"/insight/vorgaenge/{stadt.grundstueck.pk}/"]
    assert "fehler" in rufe(ctx, "aehnliche_vorgaenge", id=str(uuid.uuid4()))


def test_aehnliche_vorgaenge_im_buergerportal(stadt: Musterstadt, monkeypatch: pytest.MonkeyPatch) -> None:
    """Vorgänge und Tagesordnungspunkte ohne Vorlage; nichtöffentliche, fremde und unbekannte Punkte fehlen."""
    monkeypatch.setattr(
        vektorsuche,
        "aehnliche",
        lambda vorgang_id, body_ids, limit=5, vorgabe=None: vektorsuche.Aehnliche(
            vorgaenge=[str(stadt.grundstueck.pk), str(uuid.uuid4())],
            tagesordnungspunkte=[str(stadt.top_eroeffnung.pk), str(stadt.top_nichtoeffentlich.pk), str(uuid.uuid4())],
        ),
    )

    gefunden = aehnliche_vorgaenge.fuer_vorgang(stadt.vorlage)
    antwort = Client().get(reverse("insight_core:insight:paper_detail", args=[stadt.vorlage.pk]))

    assert gefunden.vorgaenge == [stadt.grundstueck]
    assert gefunden.tagesordnungspunkte == [stadt.top_eroeffnung]
    assert antwort.status_code == 200
    html = antwort.content.decode()
    assert 'data-testid="aehnliche-vorgaenge"' in html
    assert reverse("insight_core:insight:paper_detail", args=[stadt.grundstueck.pk]) in html
    sprung = (
        reverse("insight_core:insight:meeting_detail", args=[stadt.rat_sitzung.pk]) + f"#top-{stadt.top_eroeffnung.pk}"
    )
    assert sprung in html and "TOP 1: Eröffnung der Sitzung" in html
    assert html.count('data-testid="aehnlicher-top"') == 1


class _Cache:
    def __init__(self) -> None:
        self.werte: dict[str, Any] = {}

    def get(self, schluessel: str) -> Any:
        return self.werte.get(schluessel)

    def set(self, schluessel: str, wert: Any, dauer: int) -> None:
        self.werte[schluessel] = wert


def test_aehnliche_mit_tagesordnungspunkten_aus_einer_suche(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Ein Punkt mit Vorlage zählt für die Vorlage, Punkte ohne Vorlage getrennt; ein Punkt einer Sitzung, in der der
    Vorgang selbst beraten wird, fehlt (sein eigener Punkt ohne Verknüpfung). Das Ergebnis liegt im Cache.
    """
    from insight_core.services import search_projection
    from insight_search.vektor import speicher

    vorgang, andere, dritte, punkt = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    eigene_sitzung = uuid.uuid4()
    gesucht: list[dict[str, Any]] = []
    gefragt: list[uuid.UUID] = []

    def suche(vektor: Any, **angaben: Any) -> list[speicher.Fund]:
        gesucht.append(angaben)
        return [
            speicher.Fund(1, "top", uuid.uuid4(), andere, uuid.uuid4(), 0, 0, 0.1),
            speicher.Fund(6, "top", uuid.uuid4(), None, eigene_sitzung, 0, 0, 0.15),
            speicher.Fund(2, "top", punkt, None, uuid.uuid4(), 0, 0, 0.2),
            speicher.Fund(3, "vorgang", andere, andere, None, 0, 0, 0.3),
            speicher.Fund(4, "datei", uuid.uuid4(), dritte, None, 0, 100, 0.4),
            speicher.Fund(5, "datei", uuid.uuid4(), None, uuid.uuid4(), 0, 100, 0.5),
        ]

    monkeypatch.setattr(vektorsuche, "aktiv", lambda *_: True)
    monkeypatch.setattr(speicher, "schwerpunkt_des_vorgangs", lambda kennung: [1.0, 0.0])
    monkeypatch.setattr(speicher, "suche", suche)
    monkeypatch.setattr(vektorsuche, "cache", _Cache())

    def sitzungen(kennung: uuid.UUID) -> set[uuid.UUID]:
        gefragt.append(kennung)
        return {eigene_sitzung}

    monkeypatch.setattr(search_projection, "meetings_of_paper", sitzungen)

    ergebnis = vektorsuche.aehnliche(vorgang, ["K1"])
    nochmal = vektorsuche.aehnliche(vorgang, ["K1"])

    assert (
        ergebnis
        == nochmal
        == vektorsuche.Aehnliche(vorgaenge=[str(andere), str(dritte)], tagesordnungspunkte=[str(punkt)])
    )
    assert vektorsuche.aehnliche_vorgaenge(vorgang, ["K1"]) == [str(andere), str(dritte)]
    assert len(gesucht) == 1 and gefragt == [vorgang]
    assert gesucht[0]["arten"] == ["vorgang", "top", "datei"] and gesucht[0]["ohne_vorgang"] == vorgang


def test_sitzungen_eines_vorgangs(stadt: Musterstadt) -> None:
    from insight_core.services.search_projection import meetings_of_paper

    assert meetings_of_paper(stadt.vorlage.pk) == {stadt.vergangene_sitzung.pk, stadt.rat_sitzung.pk}
    assert meetings_of_paper(uuid.uuid4()) == set()


def test_ohne_bedeutung_kein_abschnitt(stadt: Musterstadt) -> None:
    antwort = Client().get(reverse("insight_core:insight:paper_detail", args=[stadt.vorlage.pk]))

    assert antwort.status_code == 200
    assert "aehnliche-vorgaenge" not in antwort.content.decode()
