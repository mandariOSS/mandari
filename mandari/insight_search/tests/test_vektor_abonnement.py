# SPDX-License-Identifier: AGPL-3.0-or-later
"""Abonnement ``vektorindex`` (Issue #1694): erst abgleichen, dann einbetten; warten nur, wenn es sich lohnt."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.test import override_settings

from apps.events import TargetUnavailableError, registry
from insight_search import abonnement as suchindex
from insight_search import schedules, subscribers
from insight_search.vektor import abonnement, einbettung, projektion, speicher


class _Zustellung:
    shadow = False

    def __init__(self) -> None:
        self.lebenszeichen = 0

    def alive(self) -> None:
        self.lebenszeichen += 1


@pytest.fixture
def ziele(monkeypatch: pytest.MonkeyPatch) -> dict[suchindex.Target, int]:
    """Betroffene Dokumente wie beim Suchindex, ohne Ereignisse aus der Datenbank."""
    gesetzt: dict[suchindex.Target, int] = {}
    monkeypatch.setattr(suchindex, "affected", lambda events, bodies=None: (gesetzt, 0))
    return gesetzt


@pytest.fixture
def ablauf(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    """Abgleich und Einbetten ohne Datenbank: merkt Aufrufe, je Objekt ein ausstehender Abschnitt."""
    protokoll: dict[str, list[Any]] = {"abgleichen": [], "einbetten": []}
    monkeypatch.setattr(projektion, "quellen", lambda index, kennungen: (index, list(kennungen)))

    def abgleichen(index: str, quellen: Any, bilanz: Any, *, lebenszeichen: Any = None) -> list[tuple[int, str]]:
        protokoll["abgleichen"].append(quellen)
        return [(len(protokoll["abgleichen"]), f"{index}-text")]

    def einbetten(offen: Any, dienst: Any, bilanz: Any, lebenszeichen: Any = None) -> None:
        protokoll["einbetten"].append(list(offen))

    monkeypatch.setattr(projektion, "abgleichen", abgleichen)
    monkeypatch.setattr(projektion, "einbetten", einbetten)
    return protokoll


@pytest.fixture
def bereit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(speicher, "verfuegbar", lambda: True)
    dienst = einbettung.Einbettungsdienst(name="test", base_url="http://einbettung.invalid/v1", modell="m")
    monkeypatch.setattr(einbettung, "dienst_fuer_dokumente", lambda: dienst)


def test_ohne_ziele_nichts_zu_tun(ziele: Any, ablauf: dict[str, list[Any]], bereit: None) -> None:
    ziele[suchindex.Target("persons", uuid.uuid4())] = 3

    abonnement.vektorindex([], _Zustellung())  # type: ignore[arg-type]

    assert ablauf == {"abgleichen": [], "einbetten": []}


def test_erst_alle_abgleichen_dann_einbetten(ziele: Any, ablauf: dict[str, list[Any]], bereit: None) -> None:
    vorgang, datei, person = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    ziele.update(
        {
            suchindex.Target("files", datei): 7,
            suchindex.Target("papers", vorgang): 5,
            suchindex.Target("persons", person): 6,
        }
    )
    zustellung = _Zustellung()

    abonnement.vektorindex([], zustellung)  # type: ignore[arg-type]

    assert ablauf["abgleichen"] == [("papers", [vorgang]), ("files", [datei])]
    assert ablauf["einbetten"] == [[(1, "papers-text"), (2, "files-text")]]
    assert zustellung.lebenszeichen >= 2


def test_ohne_pgvector_nichts_und_kein_stau(ziele: Any, ablauf: dict[str, list[Any]], monkeypatch: Any) -> None:
    ziele[suchindex.Target("papers", uuid.uuid4())] = 1
    monkeypatch.setattr(speicher, "verfuegbar", lambda: False)

    abonnement.vektorindex([], _Zustellung())  # type: ignore[arg-type]

    assert ablauf == {"abgleichen": [], "einbetten": []}


def test_ohne_dienst_abgleichen_ohne_einbetten(ziele: Any, ablauf: dict[str, list[Any]], monkeypatch: Any) -> None:
    """Löschen und Rücknahmen wirken sofort, auch ohne Einbettungsdienst; Ausstehendes holt der Zeitplan nach."""
    kennung = uuid.uuid4()
    ziele[suchindex.Target("papers", kennung)] = 1
    monkeypatch.setattr(speicher, "verfuegbar", lambda: True)
    monkeypatch.setattr(einbettung, "dienst_fuer_dokumente", lambda: None)

    abonnement.vektorindex([], _Zustellung())  # type: ignore[arg-type]

    assert ablauf["abgleichen"] == [("papers", [kennung])]
    assert ablauf["einbetten"] == []


def test_dienst_voruebergehend_weg_heisst_warten(ziele: Any, ablauf: Any, bereit: None, monkeypatch: Any) -> None:
    ziele[suchindex.Target("papers", uuid.uuid4())] = 1

    def einbetten(*_: Any, **__: Any) -> None:
        raise einbettung.EinbettungNichtVerfuegbarError("HTTP 503")

    monkeypatch.setattr(projektion, "einbetten", einbetten)

    with pytest.raises(TargetUnavailableError):
        abonnement.vektorindex([], _Zustellung())  # type: ignore[arg-type]
    assert len(ablauf["abgleichen"]) == 1


def test_abgelehnt_haelt_die_zustellung_nicht_an(ziele: Any, ablauf: Any, bereit: None, monkeypatch: Any) -> None:
    ziele[suchindex.Target("papers", uuid.uuid4())] = 1

    def einbetten(*_: Any, **__: Any) -> None:
        raise einbettung.EinbettungAbgelehntError("HTTP 401")

    monkeypatch.setattr(projektion, "einbetten", einbetten)

    abonnement.vektorindex([], _Zustellung())  # type: ignore[arg-type]


def test_registrierung_nur_mit_schalter(leeres_register: dict[str, registry.Subscriber]) -> None:
    with override_settings(VEKTORSUCHE="aus"):
        assert subscribers.register_vektorindex() is False
    assert abonnement.NAME not in leeres_register

    with override_settings(VEKTORSUCHE="aktiv"):
        assert subscribers.register_vektorindex() is True
    eintrag = leeres_register[abonnement.NAME]
    assert eintrag.types == suchindex.TYPES
    assert eintrag.transactional is False
    assert eintrag.queue == "index"


def test_zeitplan_holt_nach_nur_wenn_eingeschaltet(monkeypatch: pytest.MonkeyPatch, bereit: None) -> None:
    aufrufe: list[int] = []

    def nachholen(dienst: Any, hoechstens: int) -> projektion.Bilanz:
        aufrufe.append(hoechstens)
        return projektion.Bilanz(eingebettet=7)

    monkeypatch.setattr(projektion, "nachholen", nachholen)

    with override_settings(VEKTORSUCHE="aus"):
        assert schedules.vektorindex_nachholen.func() == 0
    with override_settings(VEKTORSUCHE="aktiv"):
        assert schedules.vektorindex_nachholen.func() == 7
    assert aufrufe == [schedules.JE_LAUF]


class _Ereignis:
    def __init__(self, art: str, nutzlast: dict[str, Any], sichtbarkeit: str = "oeffentlich") -> None:
        self.aggregate_type = art
        self.payload = nutzlast
        self.visibility = sichtbarkeit
        self.type = "ris.agendaitem.changed" if art == "AgendaItem" else "ris.paper.changed"


def test_tagesordnungspunkte_gleichen_ihre_sitzung_ab(ziele: Any, ablauf: dict[str, list[Any]], bereit: None) -> None:
    neu, alt = uuid.uuid4(), uuid.uuid4()
    ereignisse = [
        _Ereignis("AgendaItem", {"agenda_item": str(uuid.uuid4()), "meeting": str(neu), "previous_meeting": str(alt)}),
        _Ereignis("AgendaItem", {"meeting": "keine-kennung"}),
        _Ereignis("Paper", {"meeting": str(uuid.uuid4())}),
    ]

    assert abonnement.sitzungen_der_tagesordnung(ereignisse) == {neu, alt}  # type: ignore[arg-type]
    abonnement.vektorindex(ereignisse, _Zustellung())  # type: ignore[arg-type]

    [(index, kennungen)] = ablauf["abgleichen"]
    assert index == "meetings" and set(kennungen) == {neu, alt}
