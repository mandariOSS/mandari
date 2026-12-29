# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ergebnis eines Tagesordnungspunkts aus dem Text seiner Beschlussdatei (Issue #2041, ``mandari_oparl.beschlussdatei``).

more! rubin nennt das Ergebnis nicht in ``AgendaItem.result``; es steht nur in ``resolutionFile.text``. Die Texte folgen
dem Wortlaut veröffentlichter Beschlussdateien der Stadt Darmstadt, ohne Namen.
"""

from __future__ import annotations

import datetime as dt
import time
from typing import Any
from uuid import UUID

import pytest
from mandari_oparl.beschlussdatei import ergebnis_aus_beschlussdatei, ergebnistext

from src.storage import ris_events
from src.sync.processor import OParlProcessor

BASIS = "https://stadt.example/oparl/"
TITEL = "Änderungen im Parlamentsinformationssystem"
MAGISTRAT = (
    "Magistratsvorlage Vorlage-Nr: 2026/0289 Beschluss des Magistrats vom 04.11.2026\n"
    "Der Vorlage wird zugestimmt.\nBegründung: Der Magistrat hat am 01.02.2025 beschlossen, das Verfahren zu ändern."
)


def punkt(text: str | None, **angaben: Any) -> dict[str, Any]:
    daten: dict[str, Any] = {
        "id": f"{BASIS}agendaItem/ni_1",
        "number": "18",
        "name": TITEL,
        "public": True,
        "consultation": f"{BASIS}consultation/1",
        **angaben,
    }
    if text is not None:
        daten["resolutionFile"] = {"id": f"{BASIS}file/be1", "name": "Beschluss - Top 18", "text": text}
    return daten


def auszug(text: str, **angaben: Any) -> str | None:
    return ergebnis_aus_beschlussdatei(punkt(f"Punkt 18: {TITEL} (V-Nr. 2026/0289) {text}", **angaben))


def test_beschlussfeld_am_tag_der_sitzung() -> None:
    assert ergebnis_aus_beschlussdatei(punkt(MAGISTRAT), dt.date(2026, 11, 4)) == "Der Vorlage wird zugestimmt"
    # Ein anderer Tag ist ein Verweis auf einen früheren Beschluss, nicht das Ergebnis dieser Sitzung
    assert ergebnis_aus_beschlussdatei(punkt(MAGISTRAT), dt.date(2026, 11, 11)) is None
    # Ohne Beginn zählt das Feld, wenn es das einzige ist
    assert ergebnis_aus_beschlussdatei(punkt(MAGISTRAT)) == "Der Vorlage wird zugestimmt"
    zwei = "Beschluss des Magistrats vom 01.02.2025 Die Vorlage wird abgelehnt. " + MAGISTRAT
    assert ergebnis_aus_beschlussdatei(punkt(zwei)) is None
    assert ergebnis_aus_beschlussdatei(punkt(zwei), dt.date(2026, 11, 4)) == "Der Vorlage wird zugestimmt"


def test_beschlussfeld_endet_am_naechsten_kopf() -> None:
    text = (
        "Beschluss des Magistrats vom 04.11.2026 Kein Beschluss. "
        "Beschluss des Magistrats vom 21.10.2026 Der Vorlage wird zugestimmt."
    )
    assert ergebnis_aus_beschlussdatei(punkt(text), dt.date(2026, 11, 4)) is None
    assert ergebnis_aus_beschlussdatei(punkt(text), dt.date(2026, 10, 21)) == "Der Vorlage wird zugestimmt"


def test_ueberlanger_text_liefert_nichts() -> None:
    """Abgeschnitten fehlte die spätere Gegenabstimmung."""
    lang = "Der Vorlage wird zugestimmt. " + "Eine Wortmeldung. " * 12_000 + "Die Vorlage wird abgelehnt."
    assert auszug(lang) is None


def test_laufzeit_bleibt_begrenzt() -> None:
    beginn = time.perf_counter()
    auszug("Der Vorlage wird zugestimmt; " + "Antrag " * 20_000)
    assert time.perf_counter() - beginn < 5


def test_der_sitzungstag_gilt_vor_ort() -> None:
    """0:30 Uhr in Deutschland ist in UTC noch der Vortag."""
    beginn = dt.datetime(2026, 11, 3, 23, 30, tzinfo=dt.UTC)
    assert ergebnis_aus_beschlussdatei(punkt(MAGISTRAT), beginn) == "Der Vorlage wird zugestimmt"


@pytest.mark.parametrize(
    ("text", "erwartet"),
    [
        ("Der Vorlage wird zugestimmt.", "Der Vorlage wird zugestimmt"),
        (
            "Der Haupt- und Finanzausschuss empfiehlt der Stadtverordnetenversammlung einstimmig, der Vorlage "
            "zuzustimmen. 2",
            "Der Haupt- und Finanzausschuss empfiehlt der Stadtverordnetenversammlung einstimmig, der Vorlage "
            "zuzustimmen",
        ),
        # Die Stimmen hinter dem Beschluss gehören dazu, das Aktenzeichen am Ende nicht
        (
            "Der Vorlage wird mit Mehrheit zugestimmt. Gegenstimmen: Fraktion A Stimmenthaltung: Fraktion B 2026/0289",
            "Der Vorlage wird mit Mehrheit zugestimmt. Gegenstimmen: Fraktion A Stimmenthaltung: Fraktion B",
        ),
        # Die Vorlage samt Ergänzung, nicht die Ergänzung allein
        (
            "Der Ausschuss empfiehlt, der Vorlage einschließlich Ergänzungsantrag zuzustimmen.",
            "Der Ausschuss empfiehlt, der Vorlage einschließlich Ergänzungsantrag zuzustimmen",
        ),
        # Silbentrennung am Zeilenende
        ("Die Vorlage wird zurückge- stellt.", "Die Vorlage wird zurückgestellt"),
        # Nach der Aussprache zählt der förmliche Satz
        (
            "Eine Rednerin fragt nach den Kosten. Der Magistrat sagt eine Antwort zu. Die Vorlage wird zur Kenntnis "
            "genommen.",
            "Die Vorlage wird zur Kenntnis genommen",
        ),
    ],
)
def test_auszug_aus_der_niederschrift(text: str, erwartet: str) -> None:
    assert auszug(text) == erwartet


@pytest.mark.parametrize(
    "text",
    [
        # Teil der Sache
        "Der Punkt 5 der Vorlage wird abgelehnt.",
        "Der Vorlage wird in Teilen zugestimmt.",
        "Der Vorlage wird teilweise zugestimmt.",
        # Antrag zu dieser Vorlage, nicht die Vorlage
        "Der Änderungsantrag zur Vorlage wird abgelehnt.",
        "Der Änderungsantrag zu der Vorlage wird abgelehnt.",
        "Der Änderungsantrag für die Vorlage wird abgelehnt.",
        "Der SPD-Änderungsantrag für die Vorlage wird abgelehnt.",
        "Der gemeinsame CDU-/SPD-Änderungsantrag für die Vorlage wird abgelehnt.",
        "Der Antrag der Fraktion A, die Vorlage zu ändern, wird abgelehnt.",
        "Bei Stimmenthaltung der Fraktion B wird der Änderungsantrag, die Vorlage zu ergänzen, abgelehnt.",
        "Der Änderungsantrag der Fraktion A wird abgelehnt.",
        # Antrag zum Verfahren: über die Sache ist nichts gesagt
        "Der Antrag, die Vorlage zurückzustellen, wird mit Mehrheit abgelehnt.",
        # Nur die Reihenfolge der Tagesordnung
        "Die Vorlage wird zur Behandlung in Teil I verwiesen.",
        # Möglichkeit statt Feststellung
        "Eine Rednerin fragt, ob die Vorlage dann abgelehnt wird.",
        # Reste einer Stimmentabelle
        "Die Fraktion A 4 - - Fraktion B 2 - - Dem Beschlussvorschlag wird mehrheitlich zugestimmt.",
        # Zweimal über die Vorlage
        "Die Vorlage wird abgelehnt. Der Vorlage wird zugestimmt.",
        "",
    ],
)
def test_ohne_eindeutigen_beschluss_kein_ergebnis(text: str) -> None:
    assert auszug(text) is None


def test_schlussabstimmung_nach_aenderungsantrag() -> None:
    text = "Der Änderungsantrag der Fraktion A wird abgelehnt. Der Vorlage wird mit Mehrheit zugestimmt."
    assert auszug(text) == "Der Vorlage wird mit Mehrheit zugestimmt"


@pytest.mark.parametrize("fuellung", [0, 8])
def test_verfahrensantrag_ist_keine_entscheidung_ueber_den_antrag(fuellung: int) -> None:
    """Der Punkt ist selbst ein Antrag: Nur der Zweck unterscheidet den Verfahrensantrag, auch in langen Sätzen."""
    titel = "Mehr Radwege, Antrag der Fraktion A"
    kopf = f"Punkt 18: {titel} (V-Nr. 2026/0289) "
    zusatz = "wegen der offenen Fragen " * fuellung
    verfahren = f"{kopf}Der Antrag der Fraktion A, {zusatz}den Punkt abzusetzen, wird abgelehnt."
    assert ergebnis_aus_beschlussdatei(punkt(verfahren, name=titel)) is None
    sache = f"{kopf}Der Antrag der Fraktion A, {zusatz}mehr Radwege zu bauen, wird abgelehnt."
    assert ergebnis_aus_beschlussdatei(punkt(sache, name=titel)) is not None


def test_der_auszug_muss_zum_punkt_gehoeren() -> None:
    text = f"Punkt 18: {TITEL} (V-Nr. 2026/0289) Der Vorlage wird zugestimmt."
    assert ergebnis_aus_beschlussdatei(punkt(text)) == "Der Vorlage wird zugestimmt"
    assert ergebnis_aus_beschlussdatei(punkt(text, number="19")) is None
    # Titel weicht ab: Die Vorlagennummer beendet den Kopf; ohne sie ist die Zuordnung offen
    assert ergebnis_aus_beschlussdatei(punkt(text, name="Anderer Titel")) == "Der Vorlage wird zugestimmt"
    ohne_nummer = f"Punkt 18: {TITEL} Der Vorlage wird zugestimmt."
    assert ergebnis_aus_beschlussdatei(punkt(ohne_nummer, name="Anderer Titel")) is None


def test_punkt_ohne_vorlage_nur_mit_reinem_beschluss() -> None:
    kopf = "Punkt 18: Feststellung der Beschlussfähigkeit "
    ohne = {"name": "Feststellung der Beschlussfähigkeit", "consultation": None}
    # Nennt, was mit anderen Punkten geschah
    lang = kopf + "Die Vorsitzende stellt die Beschlussfähigkeit fest. Der Tagesordnungspunkt wird abgesetzt."
    assert ergebnis_aus_beschlussdatei(punkt(lang, **ohne)) is None
    kurz = "Punkt 18: Niederschrift Die Niederschrift wird genehmigt."
    assert ergebnis_aus_beschlussdatei(punkt(kurz, name="Niederschrift", consultation=None)) == (
        "Die Niederschrift wird genehmigt"
    )


@pytest.mark.parametrize(
    "daten",
    [
        punkt(None),
        punkt(MAGISTRAT, public=False),
        punkt(MAGISTRAT, result="vertagt"),
        {**punkt(None), "resolutionFile": f"{BASIS}file/be1"},
        {**punkt(None), "resolutionFile": {"id": f"{BASIS}file/be1", "text": None}},
    ],
)
def test_nichtoeffentlich_ohne_text_oder_mit_angabe_der_quelle(daten: dict[str, Any]) -> None:
    assert ergebnis_aus_beschlussdatei(daten, dt.date(2026, 11, 4)) is None
    assert ergebnistext(daten, dt.date(2026, 11, 4)) == (daten.get("result"), False)


def test_ingestor_schreibt_ergebnis_mit_herkunft() -> None:
    sitzung = OParlProcessor().process_meeting(
        {
            "id": f"{BASIS}meeting/ni_1",
            "start": "2026-11-04T09:00:00+01:00",
            "agendaItem": [
                punkt(MAGISTRAT, id=f"{BASIS}agendaItem/1"),
                punkt(MAGISTRAT, id=f"{BASIS}agendaItem/2", result="vertagt"),
                punkt(None, id=f"{BASIS}agendaItem/3"),
            ],
        }
    )

    punkte = {p.external_id[-1]: p for p in sitzung.nested_entities if p.external_id.startswith(f"{BASIS}agendaItem")}
    werte = {
        nummer: (p.result, p.result_from_file, p.decision["vote_result_derived"], p.decision["vote_result"])
        for nummer, p in punkte.items()
    }
    assert werte == {
        "1": ("Der Vorlage wird zugestimmt", True, "approved", None),
        "2": ("vertagt", False, "deferred", None),
        "3": (None, False, None, None),
    }
    # Die Angabe der Quelle bleibt, wie sie ist
    assert "result" not in punkte["1"].raw_json


def test_einzeln_gelisteter_punkt_bekommt_den_sitzungstag_nach() -> None:
    """Ohne Sitzung zählt das einzige Datum im Text; mit ihrem Beginn gilt dieselbe Prüfung wie eingebettet."""
    prozessor = OParlProcessor()
    einzeln = prozessor.process_agenda_item(punkt(MAGISTRAT))
    assert (einzeln.result, einzeln.result_from_file) == ("Der Vorlage wird zugestimmt", True)

    prozessor.set_result(einzeln, dt.datetime(2026, 11, 11, 9, 0, tzinfo=dt.UTC))

    assert (einzeln.result, einzeln.result_from_file, einzeln.decision["vote_result_derived"]) == (None, False, None)


def test_neues_ergebnis_zaehlt_als_geaendertes_result() -> None:
    """Der Suchindex hört auf ``result``; die Quelle ändert nur ``resolutionFile``."""
    kennungen = {"meeting_id": UUID(int=1), "public": True}
    vorher = ris_events.Prior(raw_json=punkt(None), meeting_id=UUID(int=1))

    (ereignis,) = ris_events.agenda_item_events(UUID(int=2), punkt(MAGISTRAT), vorher, result_changed=True, **kennungen)
    assert ereignis.payload["changed"] == ["resolutionFile", "result"]
    # Auch ohne Änderung an der Quelle, etwa nach einer Änderung der Regeln
    gleich = ris_events.Prior(raw_json=punkt(MAGISTRAT), meeting_id=UUID(int=1))
    (ereignis,) = ris_events.agenda_item_events(UUID(int=2), punkt(MAGISTRAT), gleich, result_changed=True, **kennungen)
    assert ereignis.payload["changed"] == ["result"]
    assert ris_events.agenda_item_events(UUID(int=2), punkt(MAGISTRAT), gleich, **kennungen) == []
