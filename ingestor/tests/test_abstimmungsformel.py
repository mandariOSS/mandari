# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ergebnis aus der festen Schlussformel eines Beschlusses (Issue #2041, ``mandari_oparl.abstimmungsformel``).

Die Texte folgen dem Wortlaut veröffentlichter Beschlüsse (Castrop-Rauxel, Gladbeck, Mettmann, Ochtrup, Altenbeken,
Kreis Recklinghausen, Regionalverband Ruhr, Herzogenrath), gekürzt und ohne Namen.
"""

from __future__ import annotations

import time
from typing import Any

import pytest
from mandari_oparl.abstimmungsformel import ergebnis_aus_formel
from mandari_oparl.beschlussdatei import ergebnis_aus_beschlussdatei, ergebnistext
from mandari_oparl.ergebnistext import abgeleitetes_ergebnis

TITEL = "Nutzungsordnung des Bike-Parks"
BESCHLUSS = "Beschluss: Die Nutzungsordnung wird beschlossen."


@pytest.mark.parametrize(
    ("text", "erwartet"),
    [
        (f"{BESCHLUSS} Abstimmungsergebnis: einstimmig", "einstimmig beschlossen"),
        (f"{BESCHLUSS} Abstimmungsergebnis: - E i n s t i m m i g - 15/0134", "einstimmig beschlossen"),
        (f"{BESCHLUSS} Abstimmungsergebnis (11.06.2024): mehrheitlich", "mehrheitlich beschlossen"),
        (
            f"{BESCHLUSS} Abstimmungsergebnis: einstimmig angenommen Ja-Stimmen: 45 Nein-Stimmen: - Enthaltungen: -",
            "einstimmig angenommen",
        ),
        (f"{BESCHLUSS} Abstimmungsergebnis: Ja-Stimmen 24 Nein-Stimmen keine", "einstimmig angenommen (24 Ja-Stimmen)"),
        (
            f"{BESCHLUSS} Abstimmungsergebnis: 13 Ja-Stimmen 6 Nein-Stimmen 1 Stimmenthaltung",
            "mehrheitlich angenommen (13 Ja-Stimmen, 6 Nein-Stimmen, 1 Enthaltung)",
        ),
        (
            f"{BESCHLUSS} Abstimmungsergebnis: 11 Stimmen dagegen, 6 Stimmen dafür - Fraktion Ja Nein Enthaltung SPD 8",
            "mehrheitlich abgelehnt (6 Ja-Stimmen, 11 Nein-Stimmen)",
        ),
        (
            f"{BESCHLUSS} Abstimmungsergebnis: Ja-Stimmen: 8 Nein-Stimmen: 8",
            "mehrheitlich abgelehnt (8 Ja-Stimmen, 8 Nein-Stimmen)",
        ),
        (
            f"{BESCHLUSS} Abstimmungsergebnis: Ja Nein Enthaltung CDU 8 - - SPD - 4 - Dem Beschlussvorschlag wird "
            "mehrheitlich zugestimmt.",
            "mehrheitlich zugestimmt",
        ),
        (
            f"{BESCHLUSS} Abstimmungsergebnis ja nein Enth. CDU 5 SPD 3 Der Antrag ist damit mehrheitlich abgelehnt.",
            "mehrheitlich abgelehnt",
        ),
        (
            "Die Verwaltung wird beauftragt, Mittel zu beantragen. Die Beschlussfassung erfolgt einstimmig.",
            "einstimmig beschlossen",
        ),
        (
            "Der Rat der Stadt beschließt einstimmig die Friedhofssatzung in der vorliegenden Fassung.",
            "einstimmig beschlossen",
        ),
        (
            "Der Kreistag beschließt mehrheitlich bei Enthaltung der Fraktion A: Der Kreis stellt 30.000 Euro bereit.",
            "mehrheitlich beschlossen bei Enthaltung der Fraktion A",
        ),
        (
            "Der Ausschuss für Bildung beschließt einstimmig: Dem Kreistag wird empfohlen: Zum 01.08. …",
            "einstimmig empfohlen",
        ),
        (
            "Der Ausschuss nimmt die Vorlage zur Kenntnis und empfiehlt der Verbandsversammlung einstimmig folgenden "
            "Beschluss: Die Verbandsversammlung stimmt zu.",
            "einstimmig empfohlen",
        ),
    ],
)
def test_ergebnis_aus_der_formel(text: str, erwartet: str) -> None:
    assert ergebnis_aus_formel(text) == erwartet


@pytest.mark.parametrize(
    "text",
    [
        "Die Verbandsversammlung nimmt die Anfrage der Fraktion A zur Kenntnis.",
        "Der Betriebsausschuss von Ruhr Grün nimmt den Bericht zur Kenntnis. 13/0929 %anl%; %anl%; 43008101009",
        "Die Mitglieder des Jugendhilfeausschusses nehmen den Bericht zur Kenntnis.",
        "Der Bericht wird vom Ausschuss ohne weitere Anmerkungen zur Kenntnis genommen.",
        # Was in der Aussprache zur Sprache kam, ändert nichts am letzten Satz
        "Der Vorsitzende verweist auf die Vorlage. Fragen folgen in der nächsten Sitzung. Der Ausschuss nimmt den "
        "Bericht zur Kenntnis.",
        # Einstimmig zur Kenntnis genommen ist nichts beschlossen
        "Beschluss: Der Bericht der Verwaltung wird zur Kenntnis genommen. Abstimmungsergebnis: - Einstimmig -",
        "Beschluss: Kenntnisnahme. Abstimmungsergebnis: einstimmig",
        "Beschluss: Der Ausschuss nimmt den Bericht zur Kenntnis. Abstimmungsergebnis:",
    ],
)
def test_kenntnisnahme(text: str) -> None:
    assert ergebnis_aus_formel(text) == "zur Kenntnis genommen"
    assert abgeleitetes_ergebnis(ergebnis_aus_formel(text)) == "noted"


def test_kenntnisnahme_und_beschluss_ist_ein_beschluss() -> None:
    text = (
        "Beschluss: Die Ergebnisse der Prüfungen werden zur Kenntnis genommen und beschlossen. Der Bebauungsplan wird "
        "geändert. Abstimmungsergebnis: 13 Ja-Stimmen 6 Nein-Stimmen"
    )
    assert ergebnis_aus_formel(text) == "mehrheitlich angenommen (13 Ja-Stimmen, 6 Nein-Stimmen)"


@pytest.mark.parametrize(
    "text",
    [
        "Es entsteht eine umfangreiche politische Debatte.",
        # Über das Verfahren abgestimmt, nicht über die Sache
        "Beschluss: Die Anregung wird in den Ausschuss für Umwelt verwiesen. Abstimmungsergebnis: einstimmig",
        "Beschluss: Der Antrag wird zunächst zurückgestellt. Abstimmungsergebnis: einstimmig",
        "Beschluss: Der Punkt wird von der Tagesordnung abgesetzt. Abstimmungsergebnis: 13 Ja-Stimmen",
        "Beschluss: Die Anregung wird im Rat erneut behandelt. Abstimmungsergebnis: einstimmig",
        f"{BESCHLUSS} Die Fraktion A stellt den Antrag auf Vertagung. Abstimmungsergebnis: einstimmig",
        # Über einen Änderungsantrag oder getrennt abgestimmt
        f"Über den Änderungsantrag wird abgestimmt. {BESCHLUSS} Abstimmungsergebnis: einstimmig",
        f"Über die Punkte wird getrennt abgestimmt. {BESCHLUSS} Abstimmungsergebnis: einstimmig",
        # Mehr Ja-Stimmen für die Ablehnung heißen nicht angenommen
        "Beschluss: Der Antrag auf Förderung wird abgelehnt. Abstimmungsergebnis: Ja-Stimmen 25 Nein-Stimmen keine",
        "Beschluss: Der Antrag wird abgelehnt. Abstimmungsergebnis: einstimmig",
        # Widerspruch zwischen Zahlen und Wort
        f"{BESCHLUSS} Abstimmungsergebnis: Ja-Stimmen: 5 Nein-Stimmen: 8 Der Antrag wurde angenommen.",
        # Nur eine Tabelle je Fraktion, kein Ergebnis
        f"{BESCHLUSS} Abstimmungsergebnis: Ja Nein Enthaltungen CDU 6 Die Grünen 5 SPD 3",
        # Hinter der Abstimmung folgt ein Beschluss ohne Ergebnis
        f"{BESCHLUSS} Abstimmungsergebnis: einstimmig Beschlussvorschlag der Verwaltung: Der Rat lehnt ab.",
        # Zwei Entscheidungen im Text, keine Formel
        "Der Rat beschließt einstimmig die Satzung. Der Rat beschließt mehrheitlich die Gebühren.",
    ],
)
def test_ohne_eindeutige_formel_kein_ergebnis(text: str) -> None:
    assert ergebnis_aus_formel(text) is None


@pytest.mark.parametrize(
    ("erste", "zweite", "erwartet"),
    [
        ("einstimmig", "29 Ja-Stimmen 5 Stimmenthaltungen", "einstimmig beschlossen"),
        ("mehrheitlich", "20 Ja-Stimmen 3 Nein-Stimmen", "mehrheitlich beschlossen"),
        ("einstimmig", "20 Ja-Stimmen 3 Nein-Stimmen", "beschlossen"),
        ("einstimmig", "3 Ja-Stimmen 20 Nein-Stimmen", None),
        ("einstimmig", "Ja Nein CDU 4", None),
    ],
)
def test_mehrere_abstimmungen(erste: str, zweite: str, erwartet: str | None) -> None:
    """Bei Bauleitplänen stimmt der Rat über Anregungen und Satzung einzeln ab; alle angenommen heißt beschlossen."""
    text = (
        f"1. Anregungen Beschluss: Den Stellungnahmen wird gefolgt. Abstimmungsergebnis: {erste} "
        f"2. Satzung Beschluss: Der Plan wird als Satzung beschlossen. Abstimmungsergebnis: {zweite}"
    )
    assert ergebnis_aus_formel(text) == erwartet


def punkt(text: str, **angaben: Any) -> dict[str, Any]:
    return {"number": "7", "name": TITEL, "public": True, "resolutionFile": {"text": text}, **angaben}


@pytest.mark.parametrize(
    ("kopf", "angaben", "passt"),
    [
        (f"TOP 7. {TITEL} in Schwaney", {}, True),
        (f"I.7 {TITEL}", {}, True),
        ("7. Anfrage der Fraktion A zum Bike-Park", {}, True),
        (f"16a. {TITEL} (Neufassung)", {"number": "16a"}, True),
        (f"TOP 9 Anträge TOP 9.1. {TITEL}", {"number": "9.1"}, True),
        (f"Die Sitzung wurde eröffnet. TOP 1. {TITEL}", {"number": None}, True),
        # Datei eines anderen Punkts oder der ganzen Sitzung
        ("14. Schuldnerberatung", {}, False),
        ("Schuldnerberatung", {}, False),
        (f"N I E D E R S C H R I F T über die Sitzung des Rates am 08.06.2026 7. {TITEL}", {}, False),
    ],
)
def test_der_auszug_muss_zum_punkt_gehoeren(kopf: str, angaben: dict[str, Any], passt: bool) -> None:
    text = f"{kopf} {BESCHLUSS} Abstimmungsergebnis: einstimmig"
    assert ergebnis_aus_beschlussdatei(punkt(text, **angaben)) == ("einstimmig beschlossen" if passt else None)


def test_beschlusstext_der_quelle() -> None:
    """ALLRIS (Herzogenrath) nennt das Ergebnis am Ende von ``resolutionText``; eine Angabe in ``result`` geht vor."""
    daten = {"name": TITEL, "public": True, "resolutionText": f"{BESCHLUSS}\n\nAbstimmungsergebnis:\neinstimmig"}
    assert ergebnistext(daten) == ("einstimmig beschlossen", True)
    assert ergebnistext({**daten, "result": "vertagt"}) == ("vertagt", False)
    assert ergebnistext({**daten, "public": False}) == (None, False)
    assert ergebnistext({**daten, "resolutionText": BESCHLUSS}) == (None, False)
    assert ergebnistext({**daten, "resolutionText": f"{daten['resolutionText']} {'x' * 200_000}"}) == (None, False)


def test_laufzeit_bleibt_begrenzt() -> None:
    text = "Der Ausschuss für Umwelt und Die Mitglieder des Rates nehmen, der Beschluss " * 2_500
    beginn = time.perf_counter()
    ergebnis_aus_formel(text)
    assert time.perf_counter() - beginn < 5


@pytest.mark.parametrize(
    "zeile",
    [
        "einstimmig dagegen",
        "einstimmig vertagt",
        "einstimmig in den Rat verwiesen",
        "mehrheitlich zurückgestellt",
        "einstimmig ohne Beschlussempfehlung",
        "einstimmig bei 3 Gegenstimmen",
        "12 Ja-Stimmen, 3 Enthaltungen, 15 Nein-Stimmen",
        "9 Stimmen dafür 1 Enthaltung 3 Stimmen dagegen",
    ],
)
def test_zeile_mit_verfahren_oder_gegenrichtung_bleibt_offen(zeile):
    assert ergebnis_aus_formel(f"Beschluss: Der Rat stimmt der Satzung zu. Abstimmungsergebnis: {zeile}") is None


@pytest.mark.parametrize(
    "text",
    [
        "Der Rat beschließt einstimmig, den Antrag abzulehnen.",
        "Der Rat beschließt mehrheitlich, dem Antrag nicht zuzustimmen.",
        "Der Ausschuss empfiehlt einstimmig, den Antrag abzulehnen.",
        "Der Ausschuss stimmt einstimmig gegen den Antrag.",
        "Der Ausschuss stimmt dem Antrag mehrheitlich nicht zu.",
        "Der Rat beschließt einstimmig, die Beratung zu schließen.",
        "Der Rat beschließt einstimmig, den Punkt von der Tagesordnung zu nehmen.",
        "Der Rat beschließt einstimmig die Satzung. Der Antrag der Fraktion B wird mehrheitlich abgelehnt.",
        "Der Ausschuss nimmt die Vorlage nicht zur Kenntnis.",
        "Beschluss: Der Antrag findet keine Mehrheit. Abstimmungsergebnis: 5 Ja-Stimmen",
        "Beschluss: Dem Antrag wird nicht zugestimmt. Abstimmungsergebnis: einstimmig",
        "Beschluss: Der Anregung wird nicht gefolgt. Abstimmungsergebnis: 14 Ja-Stimmen 2 Nein-Stimmen",
        "Beschluss: Der Antrag wird zurückgewiesen. Abstimmungsergebnis: einstimmig",
    ],
)
def test_abgewiesenes_anliegen_gilt_nicht_als_beschlossen(text):
    assert ergebnis_aus_formel(text) is None


@pytest.mark.parametrize(
    "text",
    [
        # Erst die Anregungen, dann die Satzung: in einer Abstimmung und in zweien
        "Beschluss: Der Anregung wird nicht gefolgt. Der Bebauungsplan wird als Satzung beschlossen. "
        "Abstimmungsergebnis: einstimmig",
        "Beschluss: Der Anregung wird nicht gefolgt. Abstimmungsergebnis: einstimmig "
        "Beschluss: Der Bebauungsplan wird als Satzung beschlossen. Abstimmungsergebnis: einstimmig",
        # Der Änderungsantrag davor ist abgelehnt, die Sache selbst beschlossen
        "Der Antrag der Fraktion B wird mehrheitlich abgelehnt. Der Rat der Stadt beschließt einstimmig die Satzung.",
    ],
)
def test_vorabstimmung_aendert_den_beschluss_nicht(text):
    assert ergebnis_aus_formel(text) == "einstimmig beschlossen"


def test_grosse_mehrheit_heisst_mehrheitlich():
    assert ergebnis_aus_formel("Abstimmungsergebnis: mit Mehrheit abgelehnt") == "mehrheitlich abgelehnt"
