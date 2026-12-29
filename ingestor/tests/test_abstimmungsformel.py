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
        "Beschluss: Die Anregung wird im Rat erneut behandelt. Abstimmungsergebnis: einstimmig",
        f"{BESCHLUSS} Die Fraktion A stellt den Antrag auf Vertagung. Abstimmungsergebnis: einstimmig",
        # Über einen Änderungsantrag oder getrennt abgestimmt
        f"Über den Änderungsantrag wird abgestimmt. {BESCHLUSS} Abstimmungsergebnis: einstimmig",
        f"Über die Punkte wird getrennt abgestimmt. {BESCHLUSS} Abstimmungsergebnis: einstimmig",
        # Die Ablehnung kam nicht durch: Was aus dem Antrag wurde, steht nicht da
        "Beschluss: Dem Antrag wird nicht zugestimmt. Abstimmungsergebnis: 2 Ja-Stimmen 17 Nein-Stimmen",
        # Aussprache, kein Beschluss
        "Herr A lehnt den Antrag ab und beantragt die Verweisung in den Rat. Darüber wird gesprochen.",
        "Der Antrag wurde bereits im letzten Ausschuss abgelehnt.",
        # „Auf … verwiesen“ ist ein Hinweis
        "Auf die Niederschrift der Sitzung vom 5. Mai wird verwiesen.",
        # Teils angenommen, teils abgelehnt
        "Beschluss: Der Zuschuss für den Verein A wird bewilligt. Der Antrag des Vereins B wird abgelehnt. "
        "Abstimmungsergebnis: einstimmig",
        "Der Ausschuss beschließt, die Mittel zu verteilen. Der Antrag des Vereins B wird abgelehnt. "
        "Abstimmungsergebnis: einstimmig",
        # Widerspruch zwischen Zahlen und Wort
        f"{BESCHLUSS} Abstimmungsergebnis: Ja-Stimmen: 5 Nein-Stimmen: 8 Der Antrag wurde angenommen.",
        # Nur eine Tabelle je Fraktion, kein Ergebnis
        f"{BESCHLUSS} Abstimmungsergebnis: Ja Nein Enthaltungen CDU 6 Die Grünen 5 SPD 3",
        # Hinter der Abstimmung folgt ein Beschluss ohne Ergebnis
        f"{BESCHLUSS} Abstimmungsergebnis: einstimmig Beschlussvorschlag der Verwaltung: Der Rat lehnt ab.",
        # Zwei Entscheidungen im Text, keine Formel
        "Der Rat beschließt einstimmig die Satzung. Der Rat beschließt mehrheitlich die Gebühren.",
        "Der Rat beschließt einstimmig, die Beratung zu schließen.",
        "Der Rat beschließt einstimmig die Satzung. Der Antrag der Fraktion B wird mehrheitlich abgelehnt.",
        "Der Ausschuss nimmt die Vorlage nicht zur Kenntnis.",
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


@pytest.mark.parametrize(
    "stueck",
    [
        "Der Ausschuss für Umwelt und Die Mitglieder des Rates nehmen, der Beschluss ",
        "wird der Antrag ",
        "der rat lehnt dem ",
        "verweist an den Rat für ",
        "Der Rat nimmt den Bericht zur Kenntnis 1234567890123456789012345678901234567890x ",
        "Beschluss: Der Antrag wird abgelehnt. Abstimmungsergebnis: einstimmig ",
    ],
)
def test_laufzeit_bleibt_begrenzt(stueck: str) -> None:
    """Ein ungünstig gebauter Text der Quelle darf den Abgleich nicht aufhalten (längster gelesener Text 200.000)."""
    text = (stueck * 20_000)[:200_000]
    beginn = time.perf_counter()
    ergebnis_aus_formel(text, "Antrag auf Förderung", "7")
    assert time.perf_counter() - beginn < 10


@pytest.mark.parametrize(
    ("zeile", "erwartet", "art"),
    [
        ("einstimmig dagegen", "einstimmig abgelehnt", "abgelehnt"),
        ("einstimmig vertagt", "einstimmig vertagt", "vertagt"),
        ("einstimmig in den Rat verwiesen", "einstimmig in den Rat verwiesen", "verwiesen"),
        ("mehrheitlich zurückgestellt", "mehrheitlich zurückgestellt", "vertagt"),
        ("einstimmig ohne Beschlussempfehlung", "ohne Beschlussempfehlung", None),
        ("einstimmig bei 3 Gegenstimmen", "beschlossen bei 3 Gegenstimmen", "beschlossen"),
        (
            "12 Ja-Stimmen, 3 Enthaltungen, 15 Nein-Stimmen",
            "mehrheitlich abgelehnt (12 Ja-Stimmen, 15 Nein-Stimmen, 3 Enthaltungen)",
            "abgelehnt",
        ),
        (
            "9 Stimmen dafür 1 Enthaltung 3 Stimmen dagegen",
            "mehrheitlich angenommen (9 Ja-Stimmen, 3 Nein-Stimmen, 1 Enthaltung)",
            "beschlossen",
        ),
    ],
)
def test_ausgang_in_der_zeile(zeile: str, erwartet: str, art: str | None) -> None:
    ergebnis = ergebnis_aus_formel(f"Beschluss: Der Rat stimmt der Satzung zu. Abstimmungsergebnis: {zeile}")
    assert ergebnis == erwartet
    assert abgeleitetes_ergebnis(ergebnis) == {
        "abgelehnt": "rejected",
        "vertagt": "deferred",
        "beschlossen": "approved",
    }.get(art or "")


@pytest.mark.parametrize(
    ("text", "erwartet"),
    [
        ("Der Rat beschließt einstimmig, den Antrag abzulehnen.", "einstimmig abgelehnt"),
        ("Der Rat beschließt mehrheitlich, dem Antrag nicht zuzustimmen.", "mehrheitlich abgelehnt"),
        ("Der Ausschuss stimmt einstimmig gegen den Antrag.", "einstimmig abgelehnt"),
        ("Der Ausschuss stimmt dem Antrag mehrheitlich nicht zu.", "mehrheitlich abgelehnt"),
        ("Der Antrag wird mehrheitlich abgelehnt.", "mehrheitlich abgelehnt"),
        ("Der Ausschuss empfiehlt einstimmig, den Antrag abzulehnen.", "einstimmig Ablehnung empfohlen"),
        (
            "Beschluss: Dem Antrag wird nicht zugestimmt. Abstimmungsergebnis: einstimmig",
            "einstimmig abgelehnt",
        ),
        ("Beschluss: Der Antrag wird zurückgewiesen. Abstimmungsergebnis: einstimmig", "einstimmig abgelehnt"),
        # Ja-Stimmen für die Ablehnung stehen nicht als Ja-Stimmen neben „abgelehnt“
        (
            "Beschluss: Der Anregung wird nicht gefolgt. Abstimmungsergebnis: 14 Ja-Stimmen 2 Nein-Stimmen",
            "mehrheitlich abgelehnt (14 Stimmen für die Ablehnung, 2 dagegen)",
        ),
        # Hier galten die Stimmen dem Antrag
        ("Beschluss: Der Antrag findet keine Mehrheit. Abstimmungsergebnis: 5 Ja-Stimmen", "abgelehnt"),
        (
            "Der Rat der Stadt lehnt den Antrag bei zwei Stimmen mit 42 Gegenstimmen ab.",
            "abgelehnt",
        ),
    ],
)
def test_abgewiesenes_anliegen_ist_abgelehnt(text: str, erwartet: str) -> None:
    ergebnis = ergebnis_aus_formel(text, "Antrag auf Förderung", "7")
    assert ergebnis == erwartet
    assert abgeleitetes_ergebnis(ergebnis) == (None if "empfohlen" in erwartet else "rejected")


@pytest.mark.parametrize(
    ("text", "erwartet"),
    [
        (
            "Beschluss: Die Anregung wird in den Ausschuss für Umwelt verwiesen. Abstimmungsergebnis: einstimmig",
            "einstimmig in den Ausschuss für Umwelt verwiesen",
        ),
        (
            "Beschluss: Der Punkt wird zur Beratung an den Haupt- und Finanzausschuss überwiesen. Die Verwaltung "
            "wird beauftragt, die Kosten zu ermitteln. Abstimmungsergebnis: 13 Ja-Stimmen",
            "einstimmig an den Haupt- und Finanzausschuss verwiesen (13 Ja-Stimmen)",
        ),
        ("Der Ausschuss verweist die Vorlage ohne Beschlussempfehlung an den Rat.", "an den Rat verwiesen"),
        (
            "Der Kreistag beschließt einstimmig: Der Kreistag nimmt den Entwurf gemäß § 53 Abs. 1 KrO zur Kenntnis und "
            "verweist ihn gemäß § 102 Abs. 1 GO NRW an den Rechnungsprüfungsausschuss.",
            "einstimmig an den Rechnungsprüfungsausschuss verwiesen",
        ),
        (
            "Der Ausschuss beschließt einstimmig: Dem Rat wird empfohlen: Er wird an den Bauausschuss überwiesen.",
            "einstimmig Verweisung an den Bauausschuss empfohlen",
        ),
        (
            "Der Punkt wird auf die nächste Ratssitzung am 04.04.2019, nachdem der Ausschuss getagt hat, vertagt.",
            "auf die nächste Ratssitzung am 04.04.2019 vertagt",
        ),
        ("Der Tagesordnungspunkt wird auf die nächste Sitzung verschoben.", "auf die nächste Sitzung vertagt"),
        (
            "Beschluss: Der Antrag wird zunächst zurückgestellt. Abstimmungsergebnis: einstimmig",
            "einstimmig zurückgestellt",
        ),
        (
            "Beschluss: Der Punkt wird von der Tagesordnung abgesetzt. Abstimmungsergebnis: einstimmig",
            "einstimmig abgesetzt",
        ),
        ("Der Rat beschließt einstimmig, den Punkt von der Tagesordnung zu nehmen.", "einstimmig abgesetzt"),
    ],
)
def test_verfahrensbeschluss_nennt_das_verfahren(text: str, erwartet: str) -> None:
    assert ergebnis_aus_formel(text, "Antrag auf Förderung", "7") == erwartet


@pytest.mark.parametrize(
    ("titel", "text", "erwartet"),
    [
        # Abgelehnt ist der Antrag einer Fraktion zur Vorlage, nicht die Vorlage
        (TITEL, "Beschluss: Der Antrag der Fraktion B wird abgelehnt. Abstimmungsergebnis: einstimmig", None),
        # Ein anderer Punkt wird abgesetzt, die Tagesordnung selbst ist beschlossen
        (TITEL, "Beschluss: TOP 12 wird von der Tagesordnung abgesetzt. Abstimmungsergebnis: einstimmig", None),
        ("Genehmigung der Tagesordnung", "Der Antrag, Punkt 5 zu tauschen, wird mehrheitlich abgelehnt.", None),
        # Zurückgewiesene Stellungnahmen gehören zum Beschluss über den Plan
        (
            "Bebauungsplan Nr. 7: I. Anregungen, II. Satzungsbeschluss",
            "Beschluss: Der Anregung wird gefolgt. Der Anregung des Kreises wird nicht gefolgt. Abstimmungsergebnis: "
            "einstimmig Beschluss: Der Plan wird als Satzung beschlossen. Abstimmungsergebnis: einstimmig",
            "einstimmig beschlossen",
        ),
        (
            "Einwendungen zum Haushalt",
            "Beschluss: Der Einwendung 1 wird nicht gefolgt. Abstimmungsergebnis: einstimmig Beschluss: Der Einwendung "
            "wird nicht gefolgt. Abstimmungsergebnis: 9 Ja-Stimmen 2 Nein-Stimmen",
            "abgelehnt",
        ),
        # Was nicht weiter verfolgt wird, ist hier Inhalt des Beschlusses
        (
            "Hochwasserschutz: Auswahl der Variante",
            "Beschluss: Die Variante A wird nicht weiter verfolgt. Abstimmungsergebnis: einstimmig",
            "einstimmig beschlossen",
        ),
        # Der Plan tritt in Kraft, nur der Bericht dazu wird zur Kenntnis genommen
        (
            "Gleichstellungsplan",
            "Der Kreistag beschließt einstimmig: Der Plan tritt in Kraft. Der Bericht wird zur Kenntnis genommen.",
            "einstimmig beschlossen",
        ),
        (
            "Bericht über Beteiligungen",
            "Der Ausschuss fasst einstimmig folgenden Beschluss: Der Ausschuss nimmt den Bericht zur Kenntnis.",
            "zur Kenntnis genommen",
        ),
    ],
)
def test_entschieden_ist_der_punkt_selbst(titel: str, text: str, erwartet: str | None) -> None:
    assert ergebnis_aus_formel(text, titel, "7") == erwartet


@pytest.mark.parametrize(
    ("text", "erwartet"),
    [
        ("der rat der stadt beschließt einstimmig, die gebührensatzung zu ändern. 2010/126", "einstimmig beschlossen"),
        ("die satzung wird beschlossen. abstimmungsergebnis: - einstimmig - 12/0285", "einstimmig beschlossen"),
        ("die verwaltung berichtet. der ausschuss nimmt den bericht zur kenntnis. %anl%;", "zur Kenntnis genommen"),
        ("der rat der stadt lehnt den antrag bei zwei stimmen mit 43 gegenstimmen ab.", "abgelehnt"),
        (
            "beschluss: der antrag wird in den ausschuss für familie, jugend, schule und sport verwiesen. "
            "abstimmungsergebnis: einstimmig",
            "einstimmig in den Ausschuss verwiesen",
        ),
        (
            "beschluss: die beratung wird in die sitzung des rates am 15. dezember 2011 verschoben. "
            "abstimmungsergebnis: einstimmig",
            "einstimmig in die Sitzung des Rates am 15. Dezember 2011 verwiesen",
        ),
    ],
)
def test_durchgehend_kleingeschriebene_alttexte(text: str, erwartet: str) -> None:
    """more! rubin liefert Beschlüsse von vor 2014 in Kleinschreibung."""
    assert ergebnis_aus_formel(text, "Antrag auf Förderung", "7") == erwartet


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
def test_vorabstimmung_aendert_den_beschluss_nicht(text: str) -> None:
    assert ergebnis_aus_formel(text) == "einstimmig beschlossen"


def test_grosse_mehrheit_heisst_mehrheitlich() -> None:
    assert ergebnis_aus_formel("Abstimmungsergebnis: mit Mehrheit abgelehnt") == "mehrheitlich abgelehnt"
