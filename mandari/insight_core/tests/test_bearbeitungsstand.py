# SPDX-License-Identifier: AGPL-3.0-or-later
"""
„Was wurde daraus?“ (Issue #2024): Stand eines Antrags nach dem Bericht der Verwaltung.

- Leseregel für den Bericht (``bearbeitungsstand_lesen``): Stand, Begründung, Zeitpunkt, Seite; lieber leer als falsch.
- Zuordnung zum Antrag nur bei passender Nummer und passendem Titel, Abonnement mit doppelter Zustellung, Befehl.
- Vorgangsseite: Stand im Kopf, Wortlaut mit Fundstelle, was als Nächstes kommt; Eintrag im Feed.

Bericht, Personen und Vorgänge sind erfunden; der Aufbau folgt den Berichten der Stadt Münster.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from io import StringIO
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from django.core.management import call_command
from django.test import Client
from django.urls import reverse

from apps.events import registry
from apps.events.dispatch import deliver_batch, ensure_subscription
from apps.events.models import ParkedEvent
from apps.events.registry import get
from apps.events.tests.hilfen import nummeriert
from insight_core import subscribers
from insight_core.models import (
    Bearbeitungsstand,
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlFile,
    OParlMeeting,
    OParlPaper,
    OParlSource,
)
from insight_core.services import bearbeitungsstand, vorgang_weg
from insight_core.services import bearbeitungsstand_lesen as leseregel
from insight_core.services.paper_status import paper_status

BERLIN = ZoneInfo("Europe/Berlin")
RIS = "https://ris.beispielstadt.example/oparl/"
Stand = Bearbeitungsstand.Stand

BERICHT = """V/0900/2026
Öffentliche Berichtsvorlage
Betrifft
Bearbeitungsstand der Ratsanträge - 2. Halbjahr 2026
Bericht:
I.)  Vorbemerkung:
Unter Ziffer II. sind die Anträge aufgeführt, die nicht erledigt sind.
A-R/0001/2026
steht hier nur als Verweis.

- 2 -
V/0900/2026
II.)  Folgende Anträge wurden in den Sitzungen des Rates ab dem 05.11.2025 gestellt und sind
nicht erledigt:

Antragsnummer/
Sitzung
Antragsteller Betreff
A-R/0011/2026
18.03.2026
Fraktion Beispiel
Mehr Trinkbrunnen für die Innen-
stadt
Begründung zum Bearbeitungsstand:
Die Verwaltung prüft fünf Standorte. Für zwei davon liegt das Ein-
verständnis der Stadtwerke vor. Siehe auch
A-R/0099/2020 (Beispiel): Brunnen im Park.

- 3 -
V/0900/2026
Die Kosten je Brunnen sind noch zu klären.
Voraussichtlich abgearbeitet:  4. Quartal 2027
Antragsnummer/
Sitzung
Antragsteller Betreff
A-R/0012/2026
18.03.2026
Fraktion Muster
Bäume am Hafenplatz pflanzen
Begründung zum Bearbeitungsstand:
Der Antrag ist in Bearbeitung.
voraussichtlich abgearbeitet am: offen
Anregungen des Jugendrates (jetzt Ausschuss für Beteiligung)
an den Rat
III.)  Folgende Anträge sind mit dieser Vorlage durch die genannte separate Beschlussfassung
damit erledigt:
Antragsnummer Antragsteller Betreff Vorlage
A-R/0013/2025
Fraktion Beispiel
Radweg an der Uferstraße sanieren
V/0444/2026
Rat, 01.07.2026
einstimmig beschlossen

- 4 -
V/0900/2026
A-R/0014/2025
Fraktion Muster
Spielplatz im Nordviertel erneuern
V/0445/2026
V/0446/2026
Rat, 01.07.2026
beschlossen
Hauptausschuss, 24.06.2026
empfohlen
IV.)  Folgende Anträge sind aus Sicht der Verwaltung erledigt:
Antragsnummer Antragsteller Betreff Begründung
A-R/0015/2024
Fraktion Beispiel
Bücherschrank für das
Südviertel!
Der Bücherschrank steht seit Mai 2026.
gez.
Erika Beispiel
Oberbürgermeisterin
"""


class TestLeseregel:
    def test_offene_antraege_mit_begruendung_zeitpunkt_und_seite(self) -> None:
        eintraege = {e.nummer: e for e in leseregel.lesen(BERICHT)}
        assert list(eintraege) == [
            f"A-R/{n}" for n in ("0011/2026", "0012/2026", "0013/2025", "0014/2025", "0015/2024")
        ]
        brunnen = eintraege["A-R/0011/2026"]
        assert (brunnen.stand, brunnen.seite, brunnen.zeitpunkt) == (leseregel.OFFEN, 2, "4. Quartal 2027")
        # Über den Seitenwechsel hinweg, ohne Seitenkopf und Silbentrennung; der Verweis beginnt keinen neuen Eintrag
        assert brunnen.begruendung == (
            "Die Verwaltung prüft fünf Standorte. Für zwei davon liegt das Einverständnis der Stadtwerke vor. "
            "Siehe auch A-R/0099/2020 (Beispiel): Brunnen im Park. Die Kosten je Brunnen sind noch zu klären."
        )
        # Die Zwischenüberschrift vor dem nächsten Abschnitt gehört nicht zum Zeitpunkt
        assert eintraege["A-R/0012/2026"].zeitpunkt == "offen"
        assert eintraege["A-R/0012/2026"].seite == 3

    def test_erledigt_mit_vorlage_und_beratung(self) -> None:
        eintraege = {e.nummer: e for e in leseregel.lesen(BERICHT)}
        radweg = eintraege["A-R/0013/2025"]
        assert (radweg.stand, radweg.vorlage, radweg.gremium) == (leseregel.ERLEDIGT, "V/0444/2026", "Rat")
        assert (radweg.sitzung, radweg.ergebnis) == (date(2026, 7, 1), "einstimmig beschlossen")
        # Zwei Vorlagen, zwei Beratungen: Welche gilt, steht nicht fest
        spielplatz = eintraege["A-R/0014/2025"]
        assert spielplatz.stand == leseregel.ERLEDIGT
        assert (spielplatz.vorlage, spielplatz.gremium, spielplatz.sitzung, spielplatz.ergebnis) == ("", "", None, "")

    def test_begruendung_der_verwaltung_nur_hinter_dem_titel(self) -> None:
        schrank = leseregel.lesen(BERICHT)[-1]
        assert schrank.stand == leseregel.ERLEDIGT_VERWALTUNG
        assert leseregel.begruendung_nach_titel(schrank.betreff, "Bücherschrank für das Südviertel") == (
            "Der Bücherschrank steht seit Mai 2026."
        )
        assert leseregel.begruendung_nach_titel(schrank.betreff, "Bücherschrank für das Westviertel") == ""

    def test_widerspruch_im_bericht_bleibt_weg(self) -> None:
        text = BERICHT.replace("A-R/0015/2024\n", "A-R/0011/2026\n")
        assert "A-R/0011/2026" not in {e.nummer for e in leseregel.lesen(text)}

    @pytest.mark.parametrize(
        "text",
        [
            "",
            "Anlage 1: Kostenübersicht",
            "Folgende Anträge sind nicht erledigt:\nA-R/0011/2026\nTrinkbrunnen",  # ohne Abschnitt und Tabellenkopf
            "II.)  Folgende Anträge liegen vor:\nAntragsnummer Betreff\nA-R/0011/2026\nTrinkbrunnen",  # sagt keinen Stand
        ],
    )
    def test_anderer_aufbau_ergibt_nichts(self, text: str) -> None:
        assert leseregel.lesen(text) == []

    @pytest.mark.parametrize(
        ("titel", "erwartet"),
        [
            ("Bearbeitungsstand der Ratsanträge, der Anregungen an den Rat - 2. Halbjahr 2026", True),
            ("Bearbeitungsstand der Anträge", True),
            ("Bearbeitungsstand des Bebauungsplans 12", False),
            (None, False),
        ],
    )
    def test_ist_bericht(self, titel: str | None, erwartet: bool) -> None:
        assert leseregel.ist_bericht(titel) is erwartet

    def test_titel_schuetzt_vor_zahlendreher(self) -> None:
        eintrag = leseregel.lesen(BERICHT)[0]
        assert leseregel.titel_passt(eintrag, "Mehr Trinkbrunnen für die Innenstadt")
        assert not leseregel.titel_passt(eintrag, "Sanierung der Sporthalle Nord")
        assert not leseregel.titel_passt(eintrag, "")


def _stand(**felder: Any) -> SimpleNamespace:
    werte: dict[str, Any] = {
        "stand": Stand.OFFEN,
        "berichtet_am": date(2026, 9, 18),
        "zeitpunkt": "",
        "begruendung": "",
        "vorlage": "",
        "gremium": "",
        "sitzung": None,
        "ergebnis": "",
        "seite": 16,
        "datei_id": uuid.uuid4(),
        "bericht": SimpleNamespace(reference="V/0900/2026"),
        "erledigt_mit": None,
    }
    werte.update(felder)
    return SimpleNamespace(**werte)


class TestWortlaut:
    @pytest.mark.parametrize(
        ("angabe", "zeitpunkt", "offen"),
        [
            ("4. Quartal 2026", "4. Quartal 2026", False),
            ("Rat, 07.10.2026.", "Rat, 07.10.2026", False),
            ("offen", "", True),
            ("Zurzeit noch offen.", "", True),
            ("mit A-R/0074/2021", "", False),
            ("laufender Prozess", "", False),
            ("Die Verwaltung strebt eine Entscheidung im ersten Halbjahr 2027 an.", "", False),
        ],
    )
    def test_zeitpunkt_oder_satz(self, angabe: str, zeitpunkt: str, offen: bool) -> None:
        stand = _stand(zeitpunkt=angabe)
        assert bearbeitungsstand.zeitpunkt(stand) == zeitpunkt
        assert bearbeitungsstand.zeitpunkt_offen(stand) is offen

    @pytest.mark.parametrize(
        ("angabe", "heute", "erwartet"),
        [
            ("3. Quartal 2026", date(2026, 9, 30), False),
            ("3. Quartal 2026", date(2026, 10, 1), True),
            ("3. oder 4. Quartal 2026", date(2026, 12, 31), False),
            ("1. Halbjahr 2026", date(2026, 7, 1), True),
            ("Frühjahr 2026", date(2026, 12, 31), False),
            ("Ende 2026", date(2027, 1, 1), True),
            ("2025/2026", date(2026, 5, 1), False),
            ("demnächst", date(2030, 1, 1), False),
        ],
    )
    def test_verstrichen(self, angabe: str, heute: date, erwartet: bool) -> None:
        assert bearbeitungsstand.verstrichen(angabe, heute) is erwartet

    def test_satz(self) -> None:
        assert bearbeitungsstand.satz(_stand()) == "Laut Bericht der Verwaltung vom 18.09.2026 noch nicht erledigt."
        erledigt = _stand(
            stand=Stand.ERLEDIGT, vorlage="V/0444/2026", gremium="Rat", sitzung=date(2026, 7, 1), ergebnis="beschlossen"
        )
        assert bearbeitungsstand.satz(erledigt) == (
            "Laut Bericht der Verwaltung vom 18.09.2026 erledigt (mit V/0444/2026, Rat am 01.07.2026: beschlossen)."
        )
        assert bearbeitungsstand.satz(_stand(stand=Stand.ERLEDIGT_VERWALTUNG)) == (
            "Laut Bericht der Verwaltung vom 18.09.2026 aus Sicht der Verwaltung erledigt."
        )


def _verlauf(ergebnis: str, datum: datetime) -> list[dict[str, Any]]:
    return [
        {
            "consultation": None,
            "meeting": SimpleNamespace(cancelled=False, id=uuid.uuid4()),
            "agenda_item": None,
            "date": datum,
            "organization_name": "Rat",
            "organization_count": None,
            "agenda_number": None,
            "result": ergebnis,
            "public": True,
            "role": None,
            "authoritative": True,
        }
    ]


class TestNaechsterSchritt:
    JETZT = datetime(2026, 12, 28, 12, 0, tzinfo=BERLIN)

    def _weg(self, ergebnis: str = "verwiesen", datum: datetime | None = None, *berichte: Any) -> Any:
        verlauf = _verlauf(ergebnis, datum or datetime(2026, 3, 18, 17, 0, tzinfo=BERLIN))
        status = paper_status(verlauf, self.JETZT)
        bericht = vorgang_weg.geltender_bericht(berichte, status)
        offen = vorgang_weg.ist_offen(status, bericht)
        return bericht, vorgang_weg._naechster_schritt(bericht, status, self.JETZT) if offen else None, status

    def test_verwiesen_ohne_bericht(self) -> None:
        _, schritt, status = self._weg()
        assert schritt.titel == "Kein Termin bekannt" and schritt.datum_text == "Als Nächstes"
        assert vorgang_weg._nachsatz(status, None, True) == "Damit ist noch nichts entschieden."

    def test_beschlossen_ist_nicht_offen(self) -> None:
        assert self._weg("einstimmig beschlossen")[1] is None

    def test_lange_her(self) -> None:
        _, schritt, _ = self._weg("verwiesen", datetime(2019, 3, 18, 17, 0, tzinfo=BERLIN))
        assert (schritt.datum_text, schritt.titel) == ("Seitdem", "Keine weitere Beratung bekannt")

    @pytest.mark.parametrize(
        ("angabe", "titel", "zitat"),
        [
            ("4. Quartal 2027", "Voraussichtlich abgearbeitet: 4. Quartal 2027", ""),
            ("3. Quartal 2026", "Angekündigt war: 3. Quartal 2026", ""),
            ("offen", "Zeitpunkt noch offen", ""),
            ("laufender Prozess", "Zeitpunkt noch offen", "laufender Prozess"),
            ("", "Kein Termin bekannt", ""),
        ],
    )
    def test_angabe_der_verwaltung(self, angabe: str, titel: str, zitat: str) -> None:
        _, schritt, _ = self._weg("verwiesen", None, _stand(zeitpunkt=angabe))
        assert (schritt.titel, schritt.zitat) == (titel, zitat)

    def test_bericht_geht_dem_ergebnis_vor_bis_zur_naechsten_beratung(self) -> None:
        erledigt = _stand(stand=Stand.ERLEDIGT_VERWALTUNG)
        assert self._weg("verwiesen", None, erledigt)[1] is None
        # Beschlossen, aber laut Verwaltung noch nicht umgesetzt: Die Sache ist offen
        assert self._weg("beschlossen", None, _stand())[1] is not None
        # Danach wieder beraten: Der Bericht ist überholt
        bericht, schritt, _ = self._weg("abgelehnt", datetime(2026, 11, 4, 17, 0, tzinfo=BERLIN), _stand())
        assert bericht is None and schritt is None

    def test_langes_zitat_teilt_am_satzende(self) -> None:
        lang = "Der erste Satz ist lang genug für eine Teilung. " * 12
        anfang, rest = vorgang_weg._am_satzende(lang.strip())
        assert anfang.endswith("Teilung.") and len(anfang) <= vorgang_weg.ZITAT_ZEICHEN + 1
        assert f"{anfang} {rest}" == lang.strip()
        # Ohne Satzende (oder nur mit Abkürzungen) bleibt der Text ganz
        ohne = "z. B. Nr. 3 vom 21.05. und so weiter " * 15
        assert vorgang_weg._am_satzende(ohne) == (ohne, "")


@pytest.fixture
def kommune(db: None) -> OParlBody:
    quelle = OParlSource.objects.create(name="Beispielstadt", url=RIS + "system")
    return OParlBody.objects.create(
        external_id=RIS + "body/1", source=quelle, name="Beispielstadt", slug="beispielstadt", is_listed=True
    )


def _vorlage(body: OParlBody, nummer: str, name: str, **felder: Any) -> OParlPaper:
    felder.setdefault("paper_type", "Antrag")
    felder.setdefault("date", date(2026, 3, 1))
    return OParlPaper.objects.create(
        external_id=f"{RIS}paper/{nummer}", body=body, reference=nummer, name=name, **felder
    )


@pytest.fixture
def antraege(kommune: OParlBody) -> dict[str, OParlPaper]:
    return {
        "brunnen": _vorlage(kommune, "A-R/0011/2026", "Mehr Trinkbrunnen für die Innenstadt"),
        "baeume": _vorlage(kommune, "A-R/0012/2026", "Sanierung der Sporthalle Nord"),  # Nummer verrutscht
        "radweg": _vorlage(kommune, "A-R/0013/2025", "Radweg an der Uferstraße sanieren"),
        "schrank": _vorlage(kommune, "A-R/0015/2024", "Bücherschrank für das Südviertel"),
        "beschluss": _vorlage(kommune, "V/0444/2026", "Uferstraße: Radweg", paper_type="Beschlussvorlage"),
    }


@pytest.fixture
def bericht(kommune: OParlBody) -> OParlFile:
    vorlage = _vorlage(
        kommune,
        "V/0900/2026",
        "Bearbeitungsstand der Ratsanträge - 2. Halbjahr 2026",
        paper_type="Berichtsvorlage",
        date=date(2026, 9, 18),
    )
    return OParlFile.objects.create(
        external_id=RIS + "file/900",
        body=kommune,
        paper=vorlage,
        name="Berichtsvorlage",
        text_content=BERICHT,
        text_extraction_status="completed",
    )


class TestUebernahme:
    def test_nur_sicher_zugeordnete_eintraege(self, antraege: dict[str, OParlPaper], bericht: OParlFile) -> None:
        assert bearbeitungsstand.einlesen(bericht) == 3
        zeilen = {z.paper_id: z for z in Bearbeitungsstand.objects.all()}
        assert set(zeilen) == {antraege[name].pk for name in ("brunnen", "radweg", "schrank")}
        brunnen = zeilen[antraege["brunnen"].pk]
        assert (brunnen.stand, brunnen.seite, brunnen.berichtet_am) == (Stand.OFFEN, 2, date(2026, 9, 18))
        assert zeilen[antraege["schrank"].pk].begruendung == "Der Bücherschrank steht seit Mai 2026."

    def test_doppelte_nummer_bleibt_weg(
        self, kommune: OParlBody, antraege: dict[str, OParlPaper], bericht: OParlFile
    ) -> None:
        OParlPaper.objects.create(
            external_id=RIS + "paper/doppelt",
            body=kommune,
            reference="A-R/0011/2026",
            name="Mehr Trinkbrunnen für die Innenstadt",
        )
        bearbeitungsstand.einlesen(bericht)
        assert not Bearbeitungsstand.objects.filter(paper_id=antraege["brunnen"].pk).exists()

    def test_anlage_loescht_nichts(self, antraege: dict[str, OParlPaper], bericht: OParlFile) -> None:
        bearbeitungsstand.einlesen(bericht)
        anlage = OParlFile.objects.create(
            external_id=RIS + "file/901",
            body=bericht.body,
            paper=bericht.paper,
            text_content="Anlage A",
            text_extraction_status="completed",
        )
        assert bearbeitungsstand.einlesen(anlage) == 0
        assert Bearbeitungsstand.objects.count() == 3

    def test_doppelte_zustellung_liest_einmal_ein(
        self, monkeypatch: pytest.MonkeyPatch, antraege: dict[str, OParlPaper], bericht: OParlFile
    ) -> None:
        monkeypatch.setattr(registry, "_REGISTRY", {})
        subscribers.register_bearbeitungsstand()
        spec = get(bearbeitungsstand.NAME)
        ensure_subscription(spec)
        for kennung in (bericht.pk, uuid.uuid4(), bericht.pk):
            nummeriert(
                type="ris.file.text_extracted",
                aggregate_type="File",
                aggregate_id=kennung,
                tenant_ref=f"source:{uuid.uuid4()}",
                visibility="oeffentlich",
                payload={},
            )
        assert deliver_batch(spec).delivered == 3
        assert Bearbeitungsstand.objects.count() == 3
        # Ein weiterer Stapel mit demselben Ereignis ersetzt die Zeilen, statt sie zu verdoppeln
        bearbeitungsstand.bearbeitungsstand_abonnement(
            [SimpleNamespace(aggregate_id=str(bericht.pk)), SimpleNamespace(aggregate_id="keine-kennung")],  # type: ignore[list-item]
            SimpleNamespace(shadow=False),  # type: ignore[arg-type]
        )
        assert Bearbeitungsstand.objects.count() == 3
        assert not ParkedEvent.objects.exists()

    def test_befehl_mit_probe(self, antraege: dict[str, OParlPaper], bericht: OParlFile) -> None:
        ausgabe = StringIO()
        call_command("bearbeitungsstand_einlesen", "--probe", stdout=ausgabe)
        assert "V/0900/2026 vom 18.09.2026: 3 Anträge" in ausgabe.getvalue()
        assert "nichts gespeichert" in ausgabe.getvalue() and not Bearbeitungsstand.objects.exists()
        call_command("bearbeitungsstand_einlesen", stdout=ausgabe)
        assert Bearbeitungsstand.objects.count() == 3

    def test_zurueckgenommener_bericht_zaehlt_nicht_mehr(
        self, antraege: dict[str, OParlPaper], bericht: OParlFile, django_assert_num_queries: Any
    ) -> None:
        bearbeitungsstand.einlesen(bericht)
        assert [z.bericht.reference for z in bearbeitungsstand.staende(antraege["brunnen"])] == ["V/0900/2026"]
        assert bearbeitungsstand.staende(antraege["radweg"])[0].erledigt_mit == antraege["beschluss"]
        OParlFile.objects.filter(pk=bericht.pk).update(deleted=True)
        assert bearbeitungsstand.staende(antraege["brunnen"]) == []
        OParlFile.objects.filter(pk=bericht.pk).update(deleted=False)
        OParlPaper.objects.filter(reference="V/0900/2026").update(deleted=True)
        assert bearbeitungsstand.staende(antraege["brunnen"]) == []
        # Vorgänge ohne Bericht (fast alle) kosten eine Abfrage
        with django_assert_num_queries(1):
            assert bearbeitungsstand.staende(antraege["beschluss"]) == []


class TestVorgangsseite:
    def _verweisen(self, paper: OParlPaper) -> None:
        sitzung = OParlMeeting.objects.create(
            external_id=RIS + "meeting/1",
            body=paper.body,
            name="Rat",
            start=datetime(2026, 3, 18, 17, 0, tzinfo=BERLIN),
        )
        punkt = OParlAgendaItem.objects.create(
            external_id=RIS + "agenda/1", meeting=sitzung, number="5", name=paper.name, public=True, result="verwiesen"
        )
        OParlConsultation.objects.create(
            external_id=RIS + "consultation/1",
            body=paper.body,
            paper=paper,
            meeting_external_id=sitzung.external_id,
            agenda_item_external_id=punkt.external_id,
        )

    def _seite(self, paper: OParlPaper) -> str:
        return Client().get(f"/insight/vorgaenge/{paper.pk}/").content.decode()

    def test_offener_antrag_mit_wortlaut_und_fundstelle(
        self, antraege: dict[str, OParlPaper], bericht: OParlFile
    ) -> None:
        self._verweisen(antraege["brunnen"])
        bearbeitungsstand.einlesen(bericht)
        seite = self._seite(antraege["brunnen"])
        assert "Laut Bericht der Verwaltung vom 18.09.2026 noch nicht erledigt." in seite
        assert "Damit ist noch nichts entschieden." in seite
        verlauf = seite[seite.index('id="verlauf-titel"') :]
        assert verlauf.index("Wie geht es weiter?") < verlauf.index("Verwaltung: noch nicht erledigt")
        assert "„Die Verwaltung prüft fünf Standorte." in verlauf
        adresse = reverse("insight_core:insight:file_proxy", args=[bericht.pk])
        assert f'href="{adresse}#page=2"' in verlauf and "Bericht V/0900/2026, Seite 2</a>" in verlauf
        # „zuletzt“ steht am Bericht, nicht mehr an der Beratung davor
        assert verlauf.count('aria-current="step"') == 1
        assert verlauf.index("TOP 5") < verlauf.index('aria-current="step"') < verlauf.index("Verwaltung: noch nicht")
        assert "Als Nächstes" in verlauf

    def test_erledigter_antrag_verweist_auf_die_vorlage(
        self, antraege: dict[str, OParlPaper], bericht: OParlFile
    ) -> None:
        bearbeitungsstand.einlesen(bericht)
        seite = self._seite(antraege["radweg"])
        assert "erledigt (mit V/0444/2026, Rat am 01.07.2026: einstimmig beschlossen)." in seite
        verlauf = seite[seite.index('id="verlauf-titel"') :]
        assert "Wie geht es weiter?" not in verlauf and "Verwaltung: erledigt" in verlauf
        assert f'href="/insight/vorgaenge/{antraege["beschluss"].pk}/"' in verlauf

    def test_ohne_bericht_unveraendert(self, antraege: dict[str, OParlPaper]) -> None:
        seite = self._seite(antraege["beschluss"])
        assert "Bericht der Verwaltung" not in seite and "Wie geht es weiter?" not in seite

    def test_feed_nennt_den_stand(self, antraege: dict[str, OParlPaper], bericht: OParlFile) -> None:
        bearbeitungsstand.einlesen(bericht)
        feed = Client().get(f"/insight/vorgaenge/{antraege['brunnen'].pk}/feed.atom").content.decode()
        assert f"/bericht/{bericht.paper_id}" in feed
        assert "Verwaltung: noch nicht erledigt – " in feed
        assert "Voraussichtlich abgearbeitet: 4. Quartal 2027. Fundstelle: Bericht V/0900/2026, Seite 2." in feed
