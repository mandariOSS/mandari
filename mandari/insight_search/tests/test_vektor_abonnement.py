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
    from insight_core.services import search_projection

    gesetzt: dict[suchindex.Target, int] = {}
    monkeypatch.setattr(suchindex, "affected", lambda events, bodies=None: (gesetzt, 0))
    # Tagesordnungspunkte der Sitzungen und Vorlagen: ohne Datenbank keine
    monkeypatch.setattr(search_projection, "agenda_item_ids", lambda *, meetings=(), papers=(): set())
    monkeypatch.setattr(projektion, "objekte_mit_vorgang", lambda index, vorgaenge: set())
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
    def __init__(
        self,
        art: str,
        nutzlast: dict[str, Any],
        sichtbarkeit: str = "oeffentlich",
        kennung: uuid.UUID | None = None,
    ) -> None:
        self.aggregate_type = art
        self.aggregate_id = kennung or uuid.uuid4()
        self.payload = nutzlast
        self.visibility = sichtbarkeit
        self.type = {"AgendaItem": "ris.agendaitem.changed", "Consultation": "ris.consultation.changed"}.get(
            art, "ris.paper.changed"
        )


def test_tagesordnungspunkte_folgen_punkt_sitzung_vorlage_und_beratung(
    ziele: Any, ablauf: dict[str, list[Any]], bereit: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Ein Punkt folgt eigenen Ereignissen (auch nichtöffentlichen: Er verliert dann seinen Abschnitt), seiner Sitzung,
    seinen Vorlagen und den Beratungen, die ihn mit einer Vorlage verbinden (Punkt und Sitzung aus der Nutzlast).
    Dazu die Punkte, deren gespeicherter Abschnitt eine der Vorlagen nennt.
    """
    from insight_core.services import search_projection

    punkt, geheim, sitzung, vorgang = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    beratungspunkt, beratungssitzung, abhaengig, gespeichert = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    ziele.update({suchindex.Target("meetings", sitzung): 1, suchindex.Target("papers", vorgang): 2})
    gefragt: list[tuple[set[uuid.UUID], set[uuid.UUID]]] = []

    def punkte_von(*, meetings: Any = (), papers: Any = ()) -> set[uuid.UUID]:
        gefragt.append((set(meetings), set(papers)))
        return {abhaengig}

    monkeypatch.setattr(search_projection, "agenda_item_ids", punkte_von)
    nach_vorgang: list[tuple[str, list[uuid.UUID]]] = []

    def mit_vorgang(index: str, vorgaenge: Any) -> set[uuid.UUID]:
        nach_vorgang.append((index, list(vorgaenge)))
        return {gespeichert}

    monkeypatch.setattr(projektion, "objekte_mit_vorgang", mit_vorgang)
    ereignisse = [
        _Ereignis("AgendaItem", {"meeting": str(sitzung)}, kennung=punkt),
        _Ereignis("AgendaItem", {"change": "deleted"}, sichtbarkeit="nichtoeffentlich", kennung=geheim),
        _Ereignis(
            "Consultation",
            {"paper": str(vorgang), "agenda_item": str(beratungspunkt), "meeting": str(beratungssitzung)},
        ),
        _Ereignis("Consultation", {"paper": str(vorgang), "agenda_item": "keine-kennung"}),
        # Nichtöffentliche Beratung: zählt nicht (wie beim Suchindex)
        _Ereignis("Consultation", {"agenda_item": str(uuid.uuid4())}, sichtbarkeit="nichtoeffentlich"),
    ]

    abonnement.vektorindex(ereignisse, _Zustellung())  # type: ignore[arg-type]

    assert gefragt == [({sitzung, beratungssitzung}, {vorgang})]
    assert nach_vorgang == [("tops", [vorgang])]
    assert ("tops", sorted({punkt, geheim, beratungspunkt, abhaengig, gespeichert})) in ablauf["abgleichen"]
    assert [index for index, _ in ablauf["abgleichen"]] == ["papers", "meetings", "tops"]


@pytest.mark.parametrize(
    ("angaben", "ganze_sitzung"),
    [
        ({"change": "added"}, False),
        ({"change": "changed", "changed": ["meeting"]}, False),
        ({"change": "changed", "changed": ["authoritative", "role"]}, False),
        # Der Punkt wechselt: Der bisherige verliert die Vorlage (ALLRIS schreibt ``agendaitem``)
        ({"change": "changed", "changed": ["agendaItem", "meeting"]}, True),
        ({"change": "scheduled", "changed": ["agendaitem", "meeting"]}, True),
        ({"change": "changed", "changed": ["paper"]}, True),
        ({"change": "changed"}, True),
        # Ohne eigenen Punkt bleibt nur die Sitzung
        ({"change": "added", "agenda_item": None}, True),
    ],
)
def test_beratung_rechnet_die_sitzung_nur_wenn_noetig(
    monkeypatch: pytest.MonkeyPatch, angaben: dict[str, Any], ganze_sitzung: bool
) -> None:
    """Issue #2004: Eine Beratung, die ihren Punkt behält, betrifft nur ihn, nicht alle Punkte der Sitzung."""
    from insight_core.services import search_projection

    punkt, sitzung, nachbar = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    monkeypatch.setattr(
        search_projection, "agenda_item_ids", lambda *, meetings=(), papers=(): {nachbar} if meetings else set()
    )
    nutzlast = {"agenda_item": str(punkt), "meeting": str(sitzung), **angaben}

    gefunden = abonnement.tagesordnungspunkte([_Ereignis("Consultation", nutzlast)], [], [])  # type: ignore[list-item]

    erwartet = {punkt} if nutzlast["agenda_item"] else set()
    assert set(gefunden) == (erwartet | {nachbar} if ganze_sitzung else erwartet)
