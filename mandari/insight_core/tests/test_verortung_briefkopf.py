# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Verortung ohne Briefkopf und ohne Stadtteilnamen.

Ein Antrag einer Fraktion nannte als Orte die Geschäftsstelle der Partei, die Wohnanschrift des
Fraktionsvorsitzenden und die Bezirksverwaltung (alle mit Postleitzahl im Briefkopf bzw. Empfängerfeld) sowie die
Straße „Kinderhaus“, weil der Antrag das „Schulzentrum Kinderhaus“ als Vergleich nennt. Gemeint war nur die Schule
im Titel. Anschriften mit Postleitzahl zählen deshalb nicht, und ein Straßenname ohne Straßen-Grundwort zählt nicht,
wenn er nur als Teil eines Einrichtungs- oder Stadtteilnamens vorkommt.

Die Neu-Verortung in Produktion zeigte weitere Briefköpfe (Formen nachgebildet, Anschriften erfunden): Leerzeilen
zwischen Straße und Postleitzahl, Aufzählungszeichen aus Symbolschriften als Trenner, zweispaltige Briefköpfe mit der
Straße mitten in der Zeile und die Postleitzahl vor der Straße. Dazu kam „Straße 4“: ein Straßenname aus OSM, der im
Volltext als Ende von „Neusser Straße 4“ gefunden wurde.
"""

from __future__ import annotations

import time
from collections.abc import Callable

import pytest

from insight_core.models import OParlBody, OParlFile, OParlPaper, Street
from insight_core.services.gazetteer import StreetGazetteer
from insight_core.services.georeferencing import (
    extract_with_gazetteer,
    ohne_anschriften,
    ortsnamen,
    process_paper_georef,
)

pytestmark = pytest.mark.django_db

#: Aufbau wie im gemeldeten Antrag (Namen und Anschriften erfunden): zweispaltiger Briefkopf, Empfängerfeld,
#: Vergleich mit anderen Schulen; der Briefkopf wiederholt sich auf Seite 2
ANTRAG = """Fraktion in der Bezirksvertretung Beispielstadt-Süd
__________________________________________________________________________________
Kreisverband Beispielstadt e.V. Erika Musterfrau
Hafenweg 10, 48153 Beispielstadt Fraktionsvorsitzende BV Süd
Tel. 0251 / 418 42-0, Fax 0251 / 418 42-44 Am Lindenhof 124, 48167 Beispielstadt
post@example.org Tel. 0251 / 614 201
Stadt Beispielstadt
Bezirksverwaltung Süd
Wolbecker Straße 7
48167 Beispielstadt
Beispielstadt, den 16.11.2026
Installation einer Videoüberwachungsanlage an der Lindenschule
Die Bezirksvertretung möge beschließen: Die Verwaltung prüft eine Videoüberwachung an der Lindenschule.
__________________________________________________________________________________
Kreisverband Beispielstadt e.V. Erika Musterfrau
Hafenweg 10, 48153 Beispielstadt Fraktionsvorsitzende BV Süd
Begründung: An anderen Schulen hat sich das bewährt.
# Schulzentrum Kinderhaus: Die Zahl der Straftaten sank von 15 auf zwei.
Zudem wurde eine Ausweitung auf die Grundschule Kinderhaus-West vorgesehen.
"""


@pytest.fixture
def kommune(geo_body: OParlBody, make_street: Callable[..., Street]) -> OParlBody:
    make_street(geo_body, "Hafenweg", 51.9540, 7.6260)
    make_street(geo_body, "Am Lindenhof", 51.9166, 7.6946)
    make_street(geo_body, "Wolbecker Straße", 51.9174, 7.7281)
    make_street(geo_body, "Kinderhaus", 51.9970, 7.6150)
    make_street(geo_body, "Rothenburg", 51.9600, 7.6270)
    return geo_body


def _datei(paper: OParlPaper, text: str) -> OParlFile:
    return OParlFile.objects.create(
        external_id=f"{paper.external_id}/file/1",
        body=paper.body,
        paper=paper,
        name="Antrag",
        text_content=text,
        text_extraction_status="completed",
    )


def _namen(text: str, kommune: OParlBody, titel: str = "") -> list[str]:
    return [ort["name"] for ort in extract_with_gazetteer(text, StreetGazetteer(kommune), set(), titel=titel)]


def test_antrag_mit_briefkopf_hat_keine_orte(kommune: OParlBody, make_paper: Callable[..., OParlPaper]) -> None:
    paper = make_paper(
        kommune, name="Installation einer Videoüberwachungsanlage an der Lindenschule", paper_type="Antrag"
    )
    _datei(paper, ANTRAG)
    ergebnis = process_paper_georef(paper, mode="regex")
    assert ergebnis["locations"] == []
    assert ergebnis["status"] == "ai_needed"


class TestOhneAnschriften:
    @pytest.mark.parametrize(
        ("text", "bleibt", "faellt_weg"),
        [
            ("Hafenweg 10, 48153 Beispielstadt Fraktionsvorsitzende", "Fraktionsvorsitzende", "Hafenweg"),
            ("Fax 0251 / 418 42-44 Am Lindenhof 124, 48167 Beispielstadt", "", "Lindenhof"),
            (
                "Bezirksverwaltung Süd\nWolbecker Straße 7 \n48167 Beispielstadt\nDatum",
                "Bezirksverwaltung",
                "Wolbecker",
            ),
            ("Bezirksverwaltung, Wolbecker Str. 7a, D-48167 Beispielstadt", "Bezirksverwaltung", "Wolbecker"),
            ("Rathaus\r\nWolbecker Straße 7\r\n48167 Beispielstadt", "Rathaus", "Wolbecker"),
            ("Rathaus\rWolbecker Straße 7\r48167 Beispielstadt\rDatum", "Rathaus\n", "Wolbecker"),
            ("Fraktionsbüro · Hafenweg 10 · 48153 Beispielstadt", "Fraktionsbüro", "Hafenweg"),
            ("Erika Musterfrau Am Lindenhof 124, 48167 Beispielstadt", "", "Lindenhof"),
            ("Kreisverband  Hafenweg 10  48153 Beispielstadt", "Kreisverband", "Hafenweg"),
            # Leerzeilen oder eine Zeile nur aus Zeichen zwischen Straße und Postleitzahl, Hausnummer mit Strich
            ("Ratsgruppe\nHafenweg 16-B  \n \n48153 Beispielstadt", "Ratsgruppe", "Hafenweg"),
            ("Geschäftsstelle\nWolbecker Straße 7-8 \n.\n 48167 Beispielstadt", "Geschäftsstelle", "Wolbecker"),
            # Aufzählungszeichen aus Symbolschriften (privater Unicode-Bereich) und deren Texterkennung als Trenner
            ("Bezirksrathaus  Hafenweg 10  48153 Beispielstadt", "Bezirksrathaus", "Hafenweg"),
            ("Bezirksrathaus + Hafenweg 10 + 48153 Beispielstadt", "Bezirksrathaus", "Hafenweg"),
            ("Geschäftsstelle, Wolbecker Straße 7-8 . 48167 Beispielstadt", "Geschäftsstelle", "Wolbecker"),
        ],
    )
    def test_anschrift_faellt_weg(self, text: str, bleibt: str, faellt_weg: str) -> None:
        ergebnis = ohne_anschriften(text)
        assert faellt_weg not in ergebnis
        assert bleibt in ergebnis
        assert "4816" not in ergebnis and "4815" not in ergebnis

    @pytest.mark.parametrize(
        "text",
        [
            "Fraktionsbüro Hafenweg 10 · Tel. 0251 41842-0",
            "Hafenweg 10, Telefax 0251 41842-44",
            "Hafenweg 10      Fon 0251 8995820",
            "Hafenweg 10 info@example.org",
            "Hafenweg 10, www.example.org",
            "Postfach 12 34, Hafenweg 10",
            # Umbrochene E-Mail-Adresse: „Mail:“ allein macht die Kontaktzeile
            "Hafenweg 10 Mail: fraktion@stadt-",
            "Hafenweg 10, Zimmer 642",
        ],
    )
    def test_kontaktzeile_faellt_ganz_weg(self, text: str, kommune: OParlBody) -> None:
        assert _namen(ohne_anschriften(f"Der Antrag:\n{text}\nEnde"), kommune) == []

    @pytest.mark.parametrize(
        "text",
        [
            "Der Hafenweg wird saniert.",
            "Die Straftaten sanken von 26 im Jahr 2017 auf drei.",
            "Im Jahr 2025 wurden 15000 Euro bereitgestellt.",
            "Die Ampel an der Wolbecker Straße 7 wird erneuert.",
            "Die Mobilität am Hafenweg 3 verbessern; Telematik prüfen.",
            # Tabelle mit laufender Nummer und fünfstelliger Spielplatznummer: keine Postleitzahl
            "Rang Nr. Spielplatz\n1 25405 Hafenweg 2. BA\n2 25117 Rothenburg Nord",
            "25117\nSP ROTHENBURG-NORD",
            "Mitte 1 25405 Hafenweg 2. BA",
            "Spielplatz 3 25117 Rothenburg Nord",
            "Wolbecker Straße 2019 14500 Kfz/24h",
            # Wörter wie „mobil“ oder „E-Mail“ im Fließtext machen keine Kontaktzeile
            "Für mobil eingeschränkte Menschen wird die Haltestelle Hafenweg umgebaut.",
            "Zebrastreifen am Hafenweg. Rückfragen per E-Mail an die Fraktion.",
            # Ein Absatz in einer einzigen Zeile ist keine Kontaktzeile, auch mit Adresse darin
            "Der Hafenweg wird saniert. " * 10 + "Kontakt: info@example.org, Tel. 0251 123",
            # Fünfstellige Zahl mit Einheit ist keine Postleitzahl
            "Für die Wolbecker Straße 7\n15000 Euro bereitstellen.",
            # Einfaches Leerzeichen: Listen von Bauvorhaben nennen so den Ort, um den es geht
            "Sanierung Turnhalle Hafenweg 13 48153 Beispielstadt",
        ],
    )
    def test_ohne_postleitzahl_bleibt_alles(self, text: str) -> None:
        assert ohne_anschriften(text) == text
        assert ohne_anschriften(text, ["Beispielstadt"]) == text

    def test_satz_vor_der_anschrift_bleibt(self, kommune: OParlBody) -> None:
        text = ohne_anschriften(
            "Die Stadt mietet für die OGS am Hafenweg Räume in der Wolbecker Straße 7, 48167 Beispielstadt an."
        )
        assert "Wolbecker" not in text
        assert _namen(text, kommune) == ["Hafenweg"]

    def test_dieselbe_strasse_ohne_postleitzahl_bleibt_ein_ort(self, kommune: OParlBody) -> None:
        text = ohne_anschriften("Stadt Beispielstadt\nHafenweg 10\n48153 Beispielstadt\n\nDer Hafenweg wird saniert.")
        assert _namen(text, kommune) == ["Hafenweg"]

    def test_titel_behaelt_die_anschrift(self, kommune: OParlBody, make_paper: Callable[..., OParlPaper]) -> None:
        paper = make_paper(kommune, name="Neubau Kita Hafenweg 10, 48153 Beispielstadt", paper_type="Vorlage")
        _datei(paper, "Die Kita wird größer.")
        orte = process_paper_georef(paper, mode="regex")["locations"]
        assert [ort["name"] for ort in orte] == ["Hafenweg 10"]

    def test_lange_zeile_ohne_umbruch_bleibt_schnell(self) -> None:
        text = ("Wort " * 20_000) + "Hafenweg 10, 48153 Beispielstadt " + ("1  48153 Beispielstadt " * 5_000)
        beginn = time.perf_counter()
        ergebnis = ohne_anschriften(text)
        # Großzügige Grenze für langsame CI-Rechner; quadratischer Aufwand bräuchte hier Minuten
        assert time.perf_counter() - beginn < 5
        assert "Hafenweg" not in ergebnis and ergebnis.startswith("Wort Wort")


class TestBriefkopfMitEigenemOrt:
    """Steht hinter der Postleitzahl der eigene Ort, fallen Straßen mit Hausnummer auch mitten in der Zeile weg."""

    ORTE = ("Beispielstadt",)

    @pytest.mark.parametrize(
        ("text", "faellt_weg"),
        [
            # Zweispaltig: Empfänger links, Rathaus rechts; die Straße steht mitten in der Zeile
            (
                "Herrn Bezirksbürgermeister Frau Oberbürgermeisterin\nErika Musterfrau Max Muster\n"
                "Hafenweg 10 Hist. Rathaus\n48153 Beispielstadt 48143 Beispielstadt\nEingang beim Bürgermeister",
                "Hafenweg",
            ),
            (
                "Fraktion in der Bezirksvertretung\n48153 Beispielstadt - Wolbecker Straße 7\nGleichlautend an:",
                "Wolbecker",
            ),
            ("Bezirksrathaus\n48153 Beispielstadt (Süd)\nWolbecker Str.7a, Zimmer 3", "Wolbecker"),
            # Zwei Zeilen über der Postleitzahl, Abkürzung ohne Leerzeichen vor der Hausnummer
            (
                "Max Muster\nWolbecker Str.7-9\n- Haus 1 - Hist. Rathaus\n48167 Beispielstadt 48143 Beispielstadt",
                "Wolbecker",
            ),
        ],
    )
    def test_strasse_im_briefkopf_faellt_weg(self, text: str, faellt_weg: str, kommune: OParlBody) -> None:
        assert faellt_weg not in ohne_anschriften(text, self.ORTE)
        assert _namen(ohne_anschriften(text, self.ORTE), kommune) == []

    def test_ohne_eigenen_ort_bleibt_die_strasse_mitten_in_der_zeile(self) -> None:
        text = "Hafenweg 10 Hist. Rathaus\n33602 Bielefeld 48143 Beispielstadt"
        assert "Hafenweg 10" in ohne_anschriften(text, self.ORTE)
        assert "Hafenweg 10" in ohne_anschriften("Hafenweg 10 Hist. Rathaus\n48153 Beispielstadt")

    @pytest.mark.parametrize(
        "text",
        [
            "11016 Musikschule Hafenweg 57 141\n"
            "21040 Beispielstadt-Kolleg; Wolbecker Str. 6 323\n"
            "21224 Gymnasium Rothenburg 3 557",
            # Auch allein: Hinter dem Ort mit Bindestrich geht die Zeile weiter, das ist ein Name
            "21040 Beispielstadt-Kolleg; Wolbecker Str. 6 323",
        ],
    )
    def test_tabelle_mit_kennziffern_bleibt(self, text: str) -> None:
        assert ohne_anschriften(text, self.ORTE) == text

    @pytest.mark.parametrize(
        ("text", "orte"),
        [
            # Ort aus zwei Wörtern: der Rest der Zeile beginnt erst hinter dem ganzen Namen
            ("Fraktion\n53604 Bad Honnef - Wolbecker Straße 7\nGleichlautend an:", ("Bad Honnef",)),
            # Stadtteil mit Bindestrich allein in der Zeile bleibt eine Anschriftenzeile
            ("Wolbecker Straße 7 Hist. Rathaus\n48165 Beispielstadt-Hiltrup\nTelefon", ("Beispielstadt",)),
        ],
    )
    def test_ortsname_aus_mehreren_teilen(self, text: str, orte: tuple[str, ...]) -> None:
        assert "Wolbecker" not in ohne_anschriften(text, orte)

    def test_wiederholte_postleitzahl_ist_keine_tabelle(self) -> None:
        text = "Bezirksrathaus\n  Wolbecker Str.  419-421\n 48167 Beispielstadt\n\n48167 Beispielstadt fraktion@example"
        assert "Wolbecker" not in ohne_anschriften(text, self.ORTE)

    def test_antrag_mit_briefkopf_ueber_den_ort_der_kommune(
        self, kommune: OParlBody, make_paper: Callable[..., OParlPaper]
    ) -> None:
        paper = make_paper(kommune, name="Spielplatz Rothenburg sanieren", paper_type="Antrag")
        _datei(
            paper,
            "Herrn Bürgermeister Frau Oberbürgermeisterin\nHafenweg 10 Hist. Rathaus\n"
            "48153 Beispielstadt 48143 Beispielstadt\nDer Spielplatz an der Rothenburg wird saniert.",
        )
        orte = process_paper_georef(paper, mode="regex")["locations"]
        assert [ort["name"] for ort in orte] == ["Rothenburg"]


@pytest.mark.parametrize(
    ("name", "anzeigename", "erwartet"),
    [
        ("Stadt Köln, kreisfreie Stadt", "Köln", ("Köln",)),
        ("Bundesstadt Bonn", "Bonn", ("Bonn", "Bundesstadt Bonn")),
        ("Instance 0001", "Wuppertal", ("Instance 0001", "Wuppertal")),
        ("Ortsgemeinde Herxheim", None, ("Herxheim",)),
    ],
)
def test_ortsnamen_der_kommune(name: str, anzeigename: str | None, erwartet: tuple[str, ...]) -> None:
    assert ortsnamen(OParlBody(name=name, display_name=anzeigename)) == erwartet


class TestStrasseNurAusGrundwort:
    """„Straße 4“ (so heißen in OSM manche Wege) ist im Volltext das Ende eines anderen Namens."""

    @pytest.fixture
    def koeln(self, geo_body: OParlBody, make_street: Callable[..., Street]) -> OParlBody:
        make_street(geo_body, "Neusser Straße", 50.9600, 6.9500)
        make_street(geo_body, "Straße 4", 50.9238, 6.9272)
        make_street(geo_body, "Allee J", 50.9240, 6.9270)
        return geo_body

    @pytest.mark.parametrize(
        ("text", "orte"),
        [
            ("Die Ampel an der Neusser Straße 4 wird erneuert.", ["Neusser Straße 4"]),
            ("Umbau Neusser Straße 4-6", ["Neusser Straße 4"]),
            ("Parken in der Lindenthaler Allee J. Müller ruft an.", []),
            ("Die Frankfurter Straße 41 bekommt Bäume.", []),
        ],
    )
    def test_grundwort_mit_nummer_wird_nicht_im_volltext_gefunden(
        self, text: str, orte: list[str], koeln: OParlBody
    ) -> None:
        assert _namen(text, koeln) == orte


class TestEinrichtungsname:
    @pytest.mark.parametrize(
        "text",
        [
            "Im Schulzentrum Kinderhaus sank die Zahl der Straftaten.",
            "Ausweitung auf die Grundschule Kinderhaus-West",
            "Neue Wohnungen in Kinderhaus",
            "Der Stadtteil Kinderhaus wächst.",
        ],
    )
    def test_nur_als_einrichtung_kein_ort(self, text: str, kommune: OParlBody) -> None:
        assert _namen(text, kommune) == []

    @pytest.mark.parametrize(
        ("text", "ort"),
        [
            ("Das Museum liegt an der Straße Kinderhaus.", "Kinderhaus"),
            ("Grundschule Kinderhaus, Zufahrt über die Straße Kinderhaus", "Kinderhaus"),
            ("Das Museum, Kinderhaus 15, öffnet wieder.", "Kinderhaus 15"),
            ("Die Rothenburg wird Fußgängerzone.", "Rothenburg"),
            ("Grundschule Wolbecker Straße", "Wolbecker Straße"),
            # Spielplätze heißen nach ihrer Straße, auch mit Himmelsrichtung
            ("Sanierung SP Rothenburg-Nord", "Rothenburg"),
            ("Spielplatz Rothenburg Mitte", "Rothenburg"),
        ],
    )
    def test_strasse_bleibt_ein_ort(self, text: str, ort: str, kommune: OParlBody) -> None:
        assert _namen(text, kommune) == [ort]
