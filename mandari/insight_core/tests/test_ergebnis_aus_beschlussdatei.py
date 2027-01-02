# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ergebnisse aus den Beschlussdateien (Issue #2041): Nachlauf über den Bestand, Verlauf der Vorgangsseite, Kennzeichnung in
der offenen Schnittstelle und Etikett für den Wortlaut einer Empfehlung.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from io import StringIO
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.test import Client

from apps.events.models import Event
from hub.ris import anreicherung
from hub.ris.tests.test_mapping_bestand import _json
from insight_core.models import OParlAgendaItem, OParlBody, OParlConsultation, OParlMeeting, OParlPaper, OParlSource
from insight_core.services import ergebnis as vokabular
from insight_core.services.ergebnis import einordnen
from insight_core.services.paper_status import DECIDED, DEFERRED, paper_status

pytestmark = pytest.mark.django_db

BERLIN = ZoneInfo("Europe/Berlin")
RIS = "https://stadt.example/oparl"
TITEL = "Änderungen im Parlamentsinformationssystem"
MAGISTRAT = (
    "Beschluss des Magistrats vom 04.11.2026 Der Vorlage wird zugestimmt. Begründung: Das Verfahren ändert sich."
)
EMPFEHLUNG = "Der Ausschuss empfiehlt der Stadtverordnetenversammlung einstimmig, der Vorlage zuzustimmen"
AUSSCHUSS = f"Punkt 18: {TITEL} (V-Nr. 2026/0289) {EMPFEHLUNG}."


@pytest.fixture(autouse=True)
def _ereignisse(settings: Any) -> None:
    settings.INGESTOR_EVENTS_ENABLED = True
    cache.clear()


@pytest.fixture
def body() -> OParlBody:
    quelle = OParlSource.objects.create(name="RIS", url=f"{RIS}/system")
    return OParlBody.objects.create(external_id=f"{RIS}/body/1", source=quelle, name="Beispielstadt")


def _beratung(vorlage: OParlPaper, nr: str, name: str, beginn: datetime, text: str | None, **felder: Any) -> Any:
    sitzung = OParlMeeting.objects.create(
        external_id=f"{RIS}/meeting/{nr}", body=vorlage.body, name=name, start=beginn, raw_json={"name": name}
    )
    roh: dict[str, Any] = {"number": "18", "name": TITEL, "public": True, "consultation": f"{RIS}/consultation/{nr}"}
    if text is not None:
        roh["resolutionFile"] = {"id": f"{RIS}/file/{nr}", "name": "Beschluss - Top 18", "text": text}
    roh |= {"result": felder["result"]} if "result" in felder else {}
    punkt = OParlAgendaItem.objects.create(
        external_id=f"{RIS}/agendaItem/{nr}", meeting=sitzung, number="18", name=TITEL, raw_json=roh, **felder
    )
    OParlConsultation.objects.create(
        external_id=f"{RIS}/consultation/{nr}",
        body=vorlage.body,
        paper=vorlage,
        meeting_external_id=sitzung.external_id,
        agenda_item_external_id=punkt.external_id,
    )
    return punkt


@pytest.fixture
def vorgang(body: OParlBody) -> dict[str, Any]:
    vorlage = OParlPaper.objects.create(
        external_id=f"{RIS}/paper/1", body=body, name=TITEL, reference="2026/0289", paper_type="Magistratsvorlage"
    )
    return {
        "vorlage": vorlage,
        "magistrat": _beratung(vorlage, "1", "Magistrat", datetime(2026, 11, 4, 0, 30, tzinfo=BERLIN), MAGISTRAT),
        "ausschuss": _beratung(vorlage, "2", "Ausschuss", datetime(2026, 12, 3, 17, 0, tzinfo=BERLIN), AUSSCHUSS),
        "quelle": _beratung(
            vorlage, "3", "Beirat", datetime(2026, 11, 20, 17, 0, tzinfo=BERLIN), AUSSCHUSS, result="vertagt"
        ),
        "offen": _beratung(vorlage, "4", "Rat", datetime(2026, 12, 15, 15, 0, tzinfo=BERLIN), None),
    }


def _nachtragen(*argumente: str) -> str:
    ausgabe = StringIO()
    call_command("ergebnisse_aus_beschlussdateien", *argumente, stdout=ausgabe)
    return ausgabe.getvalue()


def _stand() -> dict[str, tuple[str | None, bool, str | None]]:
    zeilen = OParlAgendaItem.objects.values_list(
        "external_id", "result", "result_from_file", "vote_result_derived"
    ).order_by("external_id")
    return {kennung[-1]: (text, aus_datei, code) for kennung, text, aus_datei, code in zeilen}


def test_nachtragen_schreibt_nur_was_sich_aendert(vorgang: dict[str, Any], body: OParlBody) -> None:
    assert "davon würden sich ändern: 2" in _nachtragen("--nur-zaehlen")
    assert _stand()["1"] == (None, False, None)
    assert "davon geändert: 0" in _nachtragen("--kommune", str(uuid.uuid4()))

    assert "davon geändert: 2" in _nachtragen("--kommune", str(body.pk))

    assert _stand() == {
        "1": ("Der Vorlage wird zugestimmt", True, "approved"),
        # Eine Empfehlung an ein anderes Gremium ist keine Entscheidung (Beschlusskontrolle, Issue #538)
        "2": (EMPFEHLUNG, True, None),
        "3": ("vertagt", False, None),
        "4": (None, False, None),
    }
    ereignisse = Event.objects.filter(type="ris.agendaitem.changed")
    assert {e.aggregate_id for e in ereignisse} == {vorgang["magistrat"].pk, vorgang["ausschuss"].pk}
    assert all(e.payload["changed"] == ["mandari_resultFromFile", "result"] for e in ereignisse)
    assert "davon geändert: 0" in _nachtragen()
    assert ereignisse.count() == 2, "ein zweiter Lauf meldet nichts"


def test_nachtragen_nimmt_zurueck_was_die_datei_nicht_mehr_sagt(vorgang: dict[str, Any]) -> None:
    _nachtragen()
    punkt = OParlAgendaItem.objects.get(pk=vorgang["magistrat"].pk)
    punkt.raw_json["resolutionFile"]["text"] = "Beschluss des Magistrats vom 04.11.2026 Begründung: folgt."
    punkt.save(update_fields=["raw_json"])

    assert "Zurückgenommen: 1" in _nachtragen()
    assert _stand()["1"] == (None, False, None)


def test_nachtragen_liest_auch_den_beschlusstext(vorgang: dict[str, Any], body: OParlBody) -> None:
    """ALLRIS (Herzogenrath) hängt keine Beschlussdatei an, das Ergebnis steht am Ende von ``resolutionText``."""
    punkt = OParlAgendaItem.objects.get(pk=vorgang["offen"].pk)
    punkt.raw_json["resolutionText"] = "Beschluss: Die Satzung wird beschlossen.\nAbstimmungsergebnis: 20 Ja-Stimmen"
    punkt.save(update_fields=["raw_json"])

    assert "davon geändert: 3" in _nachtragen("--kommune", str(body.pk))
    assert _stand()["4"] == ("einstimmig angenommen (20 Ja-Stimmen)", True, "approved")
    assert einordnen("einstimmig angenommen (20 Ja-Stimmen)") == "beschlossen"


def test_ohne_ereignis_kein_ergebnis(vorgang: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """Sonst fehlte das Ergebnis im Suchindex, und ein zweiter Lauf fände nichts mehr zu ändern."""

    def scheitern(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError

    monkeypatch.setattr(anreicherung, "publish", scheitern)
    with pytest.raises(RuntimeError):
        _nachtragen()
    assert _stand()["1"] == (None, False, None)

    monkeypatch.undo()
    assert "davon geändert: 2" in _nachtragen()


def test_kommune_braucht_eine_kennung() -> None:
    with pytest.raises(CommandError):
        _nachtragen("--kommune", "Darmstadt")


def test_verlauf_zeigt_die_ergebnisse(vorgang: dict[str, Any]) -> None:
    _nachtragen()

    seite = Client().get(f"/insight/vorgaenge/{vorgang['vorlage'].pk}/").content.decode()
    verlauf = seite[seite.index('id="verlauf-titel"') :]

    assert "Der Vorlage wird zugestimmt" in verlauf
    assert EMPFEHLUNG in verlauf
    assert verlauf.count('data-ergebnis="beschlossen"') >= 2


def test_schnittstelle_kennzeichnet_die_herkunft(vorgang: dict[str, Any]) -> None:
    _nachtragen()

    aus_datei = _json(f"/oparl/v1/agendaitem/{vorgang['magistrat'].pk}")
    quelle = _json(f"/oparl/v1/agendaitem/{vorgang['quelle'].pk}")

    assert (aus_datei["result"], aus_datei["mandari:resultFromFile"]) == ("Der Vorlage wird zugestimmt", True)
    assert quelle["result"] == "vertagt" and "mandari:resultFromFile" not in quelle


@pytest.mark.parametrize(
    ("text", "erwartet"),
    [
        ("Der Vorlage wird zugestimmt", vokabular.BESCHLOSSEN),
        (EMPFEHLUNG, vokabular.BESCHLOSSEN),
        ("Der Ausschuss empfiehlt der Stadtverordnetenversammlung, den Antrag abzulehnen", vokabular.ABGELEHNT),
        ("Der Ausschuss empfiehlt der Stadtverordnetenversammlung, der Vorlage nicht zuzustimmen", vokabular.ABGELEHNT),
        ("Der Ausschuss empfiehlt, den Antrag nicht abzulehnen", vokabular.NEUTRAL),
        ("Der Ausschuss empfiehlt, den Antrag nicht erneut abzulehnen", vokabular.NEUTRAL),
        ("Der Ausschuss empfiehlt, der Vorlage nicht erneut zuzustimmen", vokabular.ABGELEHNT),
        # Der Infinitiv allein beschreibt nur den Antrag
        ("Der Antrag, der Vorlage zuzustimmen, wurde zurückgezogen", vokabular.NEUTRAL),
        ("Der Antrag, die Vorlage abzulehnen, wurde zurückgezogen", vokabular.NEUTRAL),
        ("Der Magistrat nimmt die Vorlage zur Kenntnis", vokabular.KENNTNIS),
        ("Die Vorlage wird zurückgestellt", vokabular.VERTAGT),
    ],
)
def test_etikett_fuer_den_wortlaut(text: str, erwartet: str) -> None:
    assert einordnen(text) == erwartet


@pytest.mark.parametrize(
    ("text", "art", "satz"),
    [
        ("Der Vorlage wird zugestimmt", DECIDED, "Ergebnis: Der Vorlage wird zugestimmt."),
        (
            "Die Vorlage wird mit Mehrheit zurückgestellt. Gegenstimmen: Fraktion A",
            DEFERRED,
            "Ergebnis: Die Vorlage wird mit Mehrheit zurückgestellt. Gegenstimmen: Fraktion A. "
            "Ein neuer Termin ist nicht bekannt.",
        ),
        (
            "Die Vorlage wird nicht erneut zurückgestellt, sondern beschlossen",
            DECIDED,
            "Ergebnis: Die Vorlage wird nicht erneut zurückgestellt, sondern beschlossen.",
        ),
    ],
)
def test_stand_nennt_den_wortlaut(text: str, art: str, satz: str) -> None:
    eintrag = {
        "date": datetime(2026, 11, 4, 9, 0, tzinfo=BERLIN),
        "organization_name": "Magistrat",
        "result": text,
        "public": True,
    }
    stand = paper_status([eintrag], datetime(2026, 11, 7, tzinfo=BERLIN))
    assert (stand.kind, stand.text) == (art, f"Am 04.11.2026 im Magistrat beraten. {satz}")
