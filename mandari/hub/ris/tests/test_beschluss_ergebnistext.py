# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Beschlüsse fremder Quellen über den Ergebnistext (Issue #538).

Fremde Ratsinformationssysteme liefern das Ergebnis nur als Text in OParl ``result``. ``vote_result_derived`` hält
das daraus abgeleitete Ergebnis; die Beschlusskontrolle zählt es, wenn die Quelle kein ``mandari:vote`` nennt. Eine
Angabe der Quelle geht immer vor, und die Ausgabe der Erweiterungen nennt das abgeleitete Ergebnis nie.
"""

from __future__ import annotations

from dataclasses import dataclass
from io import StringIO

import pytest
from django.core.management import call_command
from django.utils import timezone
from mandari_oparl.ergebnistext import abgeleitetes_ergebnis

from hub.ris import selectors as ris
from hub.ris import uebernahme
from hub.ris.tests.test_beschlusskontrolle import _gremium, _kennung, _punkt, _sitzung
from insight_core.models import OParlAgendaItem, OParlBody, OParlSource

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("text", "erwartet"),
    [
        ("Einstimmig beschlossen", "approved"),
        ("ungeändert beschlossen", "approved"),
        ("- mit großer Mehrheit beschlossen -", "approved"),
        ("einstimmig, 0 Enthaltung(en)", "approved"),
        ("Einstimmigja 19nein 0enthaltungen 0", "approved"),
        ("17 Ja-Stimme(n), 0 Gegenstimme(n), 0 Stimmenthaltung(en)", "approved"),
        ("15 Stimmen dafür, 2 dagegen, 0 Enthaltungen", "approved"),
        ("9 Ja-Stimme(n), 9 Gegenstimme(n), 0 Stimmenthaltung(en)", "rejected"),
        ("17 Ja-Stimmen, 2 Nein-Stimmen", "approved"),
        ("Abstimmung: Ja-Stimmen: 17 Nein-Stimmen: 2", "approved"),
        ("Abstimmung: Ja-Stimmen: 2 Nein-Stimmen: 17", "rejected"),
        ("mehrheitlich dafür bei 1 Gegenstimme", "approved"),
        ("genehmigt", "approved"),
        ("nicht genehmigt", "rejected"),
        ("einstimmig dagegen", "rejected"),
        ("mehrheitlich dagegen", "rejected"),
        ("mehrheitlich abgelehnt", "rejected"),
        ("einstimmig abgelehnt", "rejected"),
        ("nicht beschlossen", "rejected"),
        ("zur Kenntnis genommen", "noted"),
        ("Kenntnisnahme", "noted"),
        ("einstimmig zur Kenntnis genommen", "noted"),
        ("vertagt", "deferred"),
        ("ohne Beschlussfassung geschoben", "deferred"),
        ("zurückgezogen", "withdrawn"),
        ("von der Tagesordnung abgesetzt", "withdrawn"),
        # Keine Entscheidung dieses Gremiums oder nicht eindeutig
        ("einstimmig empfohlen", None),
        ("Empfehlung einstimmig beschlossen", None),
        ("an den Rat verwiesen", None),
        ("zurückverwiesen", None),
        ("1. Lesung", None),
        ("ohne Votum", None),
        ("teilweise beschlossen", None),
        ("Ziffer 1 beschlossen, Ziffer 2 abgelehnt", None),
        ("Abstimmung: Ja-Stimmen : 0 Nein-Stimmen : 0", None),
        ("Ja-Stimmen: 10 Nein-Stimmen: 2; Ja-Stimmen: 1 Nein-Stimmen: 11", None),
        ("Antrag A: 12 Ja-Stimmen, 3 Nein-Stimmen; Antrag B: 2 Ja-Stimmen, 13 Nein-Stimmen", None),
        ("10 Ja-Stimmen, 2 Nein-Stimmen; 2 Stimmen dafür, 11 dagegen", None),
        ("Ja-Stimmen: 10 Nein-Stimmen: 2; 1 Ja-Stimmen, 11 Nein-Stimmen", None),
        ("mehrheitlich: 10 Ja-Stimmen, 2 Nein-Stimmen; 1 Ja-Stimmen, 11 Nein-Stimmen", None),
        ("beschlossen: 10 Ja-Stimmen, 2 Nein-Stimmen; abgelehnt: 1 Ja-Stimme, 11 Nein-Stimmen", None),
        ("ja 19 nein 0 enthaltungen 0", "approved"),
        ("nicht abgelehnt", None),
        ("nicht zurückgezogen", None),
        ("beantwortet", None),
        ("(kein Text vorhanden)", None),
        ("", None),
        (None, None),
    ],
)
def test_ableitung(text: str | None, erwartet: str | None) -> None:
    assert abgeleitetes_ergebnis(text) == erwartet


def test_nur_der_anfang_zaehlt() -> None:
    """Ein angehängter Beschlusstext mit „abgelehnt“ macht aus „einstimmig beschlossen“ kein abgelehntes Ergebnis."""
    text = (
        "Einstimmig beschlossen. "
        + "Der Rat bestätigt den Ausschuss. " * 10
        + "Der Antrag der Fraktion wird abgelehnt."
    )
    assert abgeleitetes_ergebnis(text) == "approved"


@dataclass
class Kommune:
    body: OParlBody
    abgeleitet: OParlAgendaItem
    leer: OParlAgendaItem
    quelle_geht_vor: OParlAgendaItem


@pytest.fixture
def kommune() -> Kommune:
    quelle = OParlSource.objects.create(name="Fremd-RIS", url="https://ris.example/oparl/system")
    body = OParlBody.objects.create(external_id=_kennung("bodies"), source=quelle, name="Fremdstadt")
    rat = _gremium(body, "Rat")
    sitzung = _sitzung(body, timezone.now(), rat)
    abgeleitet = _punkt(sitzung, "1", "Radweg", result="einstimmig beschlossen", vote_result_derived="approved")
    _punkt(sitzung, "2", "Bericht", result="zur Kenntnis genommen", vote_result_derived="noted")
    _punkt(sitzung, "3", "Haushalt", result="vertagt", vote_result_derived="deferred")
    leer = _punkt(sitzung, "4", "Verweisung", result="an den Rat verwiesen")
    # Die Quelle nennt „vertagt“, der Text sagt „beschlossen“: Die Quelle gilt
    quelle_geht_vor = _punkt(
        sitzung, "5", "Schulhof", result="beschlossen", vote_result="deferred", vote_result_derived="approved"
    )
    return Kommune(body=body, abgeleitet=abgeleitet, leer=leer, quelle_geht_vor=quelle_geht_vor)


def test_beschlusskontrolle_zaehlt_abgeleitete_ergebnisse(kommune: Kommune) -> None:
    namen = [item.name for item in ris.decided_agenda_items([kommune.body])]

    assert namen == ["Radweg", "Bericht"]
    zahlen = ris.implementation_stats(ris.decided_agenda_items([kommune.body]), timezone.localdate())
    assert zahlen["total"] == 2
    # Ohne veröffentlichten Stand erscheinen fremde Beschlüsse nie im Bürgerportal
    assert list(ris.decided_agenda_items([kommune.body], published_only=True)) == []


def test_geltendes_ergebnis_mit_kennzeichnung(kommune: Kommune) -> None:
    abgeleitet = OParlAgendaItem.objects.get(pk=kommune.abgeleitet.pk)
    quelle = OParlAgendaItem.objects.get(pk=kommune.quelle_geht_vor.pk)

    assert (abgeleitet.beschluss_ergebnis, abgeleitet.beschluss_ergebnis_abgeleitet) == ("approved", True)
    assert abgeleitet.beschluss_ergebnis_label == "Angenommen"
    assert (quelle.beschluss_ergebnis, quelle.beschluss_ergebnis_abgeleitet) == ("deferred", False)


def test_nachziehen_fuellt_und_leert(kommune: Kommune) -> None:
    OParlAgendaItem.objects.update(vote_result_derived=None)
    ohne_text = OParlAgendaItem.objects.filter(pk=kommune.leer.pk)
    ohne_text.update(result=None, vote_result_derived="approved")

    ausgabe = StringIO()
    call_command("beschlussergebnisse_ableiten", "--nur-zaehlen", stdout=ausgabe)
    assert not OParlAgendaItem.objects.filter(vote_result_derived__isnull=False).exclude(pk=kommune.leer.pk)
    call_command("beschlussergebnisse_ableiten", stdout=ausgabe)

    werte = dict(OParlAgendaItem.objects.values_list("name", "vote_result_derived"))
    assert werte == {
        "Radweg": "approved",
        "Bericht": "noted",
        "Haushalt": "deferred",
        "Verweisung": None,
        "Schulhof": "approved",
    }
    ausgabe = StringIO()
    call_command("beschlussergebnisse_ableiten", stdout=ausgabe)
    assert "davon geändert: 0" in ausgabe.getvalue(), "ein zweiter Lauf ändert nichts"


def test_uebernahme_schreibt_das_abgeleitete_ergebnis_mit() -> None:
    spalten = uebernahme.agenda_item({"name": "Radweg", "result": "mehrheitlich beschlossen"})

    assert spalten["vote_result"] is None
    assert spalten["vote_result_derived"] == "approved"
    assert set(spalten) == set(uebernahme.SPALTEN["agendaitem"])
