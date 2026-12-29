# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Seiten je Stadtteil (Issue #2030).

- Gliederung: Stadtteile und Stadtbezirke aus den Flächen, Adressen.
- Zuordnung: Nennung im Titel, verlässliche Orte, Orte aus dem Dokument nur mit dem Bezirksgremium.
- Seiten, Feed, Sitemap und Einstiege; nur was die Kommune veröffentlicht.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from insight_core.models import (
    OParlBody,
    OParlConsultation,
    OParlMeeting,
    OParlOrganization,
    OParlPaper,
    PaperLocation,
    Stadtteilflaeche,
)
from insight_core.services import search_places, stadtteile, stadtteilseiten, vorgangsauswahl
from insight_core.services.stadtteile import Flaeche
from insight_core.services.stadtteilseiten import Lage, Titelsuche, zuordnen
from insight_core.tests.conftest import CENTER_LAT, CENTER_LON

BASIS = "https://ris.beispielstadt.example/oparl"
SEITE = "insight_core:insight:portal_district"


@pytest.fixture(autouse=True)
def _ohne_zwischenspeicher() -> Iterator[None]:
    cache.clear()
    stadtteile.cache_leeren()
    yield
    cache.clear()
    stadtteile.cache_leeren()


def _ring(lat: float, lon: float, halb: float) -> list[list[float]]:
    return [
        [lon - halb, lat - halb],
        [lon + halb, lat - halb],
        [lon + halb, lat + halb],
        [lon - halb, lat + halb],
        [lon - halb, lat - halb],
    ]


def _flaeche(name: str, ebene: int | None = 10, *, lat: float = 0.0, lon: float = 0.0, halb: float = 0.4) -> Flaeche:
    ring = [(x, y) for x, y in _ring(lat, lon, halb)]
    return Flaeche(
        id=0,
        name=name,
        polygons=[[ring]],
        box=(lat - halb, lat + halb, lon - halb, lon + halb),
        mitte=(lat, lon),
        ebene=ebene,
    )


# --- Gliederung ------------------------------------------------------------------------------------------------------


def test_stadtteile_sind_die_feinere_ebene_mit_ihrem_bezirk() -> None:
    gliederung = stadtteilseiten._gliedern(
        [
            _flaeche("Porz", 9, lat=0, lon=0, halb=3),
            _flaeche("Eil", lat=0),
            _flaeche("Bocklemünd/Mengenich", lat=1),
            _flaeche("Weiß", lat=9),
            _flaeche("Gemarkung Eil", lat=1),
            _flaeche("Wohnplatz", None),
        ]
    )

    assert [(s.name, s.slug, s.bezirk_text) for s in gliederung.stadtteile] == [
        ("Bocklemünd/Mengenich", "bocklemuend-mengenich", "Stadtbezirk Porz"),
        ("Eil", "eil", "Stadtbezirk Porz"),
        ("Weiß", "weiss", ""),
    ]
    assert gliederung.bezirke == ("Porz",)


def test_ohne_feinere_ebene_sind_die_bezirke_die_stadtteile() -> None:
    gliederung = stadtteilseiten._gliedern(
        [_flaeche("Wixhausen", 9), _flaeche("Eberstadt", 9, lat=1), _flaeche("Siedlung", 10, lat=2)]
    )

    assert [s.slug for s in gliederung.stadtteile] == ["eberstadt", "wixhausen"]
    assert gliederung.bezirke == ()


# --- Nennung im Titel ------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def koeln() -> stadtteilseiten.Gliederung:
    return stadtteilseiten._gliedern(
        [
            _flaeche("Porz", 9, halb=5),
            *(
                _flaeche(name, lat=i)
                for i, name in enumerate(["Porz", "Eil", "Poll", "Weiß", "Mitte", "Sentruper Höhe", "Weidenpesch"])
            ),
        ]
    )


@pytest.mark.parametrize(
    ("titel", "sicher", "offen"),
    [
        ("Spielplatz in Weidenpesch erneuern", {"weidenpesch"}, set()),
        ("Radweg Sentruper-Höhe", {"sentruper-hoehe"}, set()),
        ("Weidenpescher Straße: Tempo 30", set(), set()),
        ("Radwege in Porz", set(), {"porz"}),
        ("Bezirksvertretung 7 (Porz): Mittelvergabe", set(), set()),
        ("Kita in Porz-Eil", {"eil"}, set()),
        ("Haltestelle Köln-Poll", {"poll"}, set()),
        ("Anfrage von Ratsmitglied Poll", set(), set()),
        ("Turnhalle Blau-Weiß", set(), set()),
        ("Weiße Fahrbahnmarkierung", set(), set()),
        ("Umbau in Mitte", set(), set()),
        ("", set(), set()),
    ],
)
def test_nennung_im_titel(koeln: stadtteilseiten.Gliederung, titel: str, sicher: set[str], offen: set[str]) -> None:
    assert Titelsuche(koeln, "Köln").finde(titel) == (sicher, offen)


# --- Zuordnung -------------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def zwei_bezirke() -> stadtteilseiten.Gliederung:
    """Bezirk Nordstadt mit Aue, Berg, Celle und Dorf, Bezirk Südstadt mit Esch; ein Grad je Stadtteil."""
    return stadtteilseiten._gliedern(
        [
            _flaeche("Nordstadt", 9, lat=1.5, halb=2.2),
            _flaeche("Südstadt", 9, lat=4, halb=0.5),
            *(
                _flaeche(name, lat=i)
                for i, name in enumerate(["Auental", "Bergheim", "Cellental", "Dorfheim", "Eschbach"])
            ),
        ]
    )


def _ziele(gliederung: stadtteilseiten.Gliederung, titel: str, lage: Lage, *, gremien: bool = True) -> set[str]:
    stand = zuordnen(gliederung, "Beispielstadt", [("x", titel)], {"x": lage}, mit_bezirksgremien=gremien)
    return set(stand.vorgaenge)


NORD, SUED, WEST = frozenset({"nordstadt"}), frozenset({"sudstadt"}), frozenset({"weststadt"})


def test_titel_geht_vor_orten(zwei_bezirke: stadtteilseiten.Gliederung) -> None:
    assert _ziele(zwei_bezirke, "Schulzentrum Eschbach", Lage(sicher=[(0, 0)])) == {"eschbach"}


def test_verlaessliche_orte_zaehlen_ausser_in_sammelvorlagen(zwei_bezirke: stadtteilseiten.Gliederung) -> None:
    assert _ziele(zwei_bezirke, "Tempo 30", Lage(sicher=[(0, 0), (4, 0)])) == {"auental", "eschbach"}
    viele = [(0.001 * i, 0.0) for i in range(stadtteile.SAMMEL_ORTE)]
    assert _ziele(zwei_bezirke, "Straßenliste", Lage(sicher=viele)) == set()


def test_orte_aus_dem_dokument_nur_mit_dem_bezirksgremium(zwei_bezirke: stadtteilseiten.Gliederung) -> None:
    orte: list[tuple[float, float]] = [(0, 0), (4, 0)]

    assert _ziele(zwei_bezirke, "Haushaltssatzung", Lage(aus_dokument=orte)) == set()
    assert _ziele(zwei_bezirke, "Neubau", Lage(aus_dokument=orte, bezirke={NORD})) == {"auental"}
    # In drei Bezirken beraten: stadtweit
    assert _ziele(zwei_bezirke, "Neubau", Lage(aus_dokument=orte, bezirke={NORD, SUED, WEST})) == set()
    # Mehr als drei Stadtteile: eine Liste, kein Ort
    alle = [(float(i), 0.0) for i in range(4)]
    assert _ziele(zwei_bezirke, "Neubau", Lage(aus_dokument=alle, bezirke={NORD})) == set()


def test_ohne_bezirksgremien_nur_ein_stadtteil_aus_dem_dokument(zwei_bezirke: stadtteilseiten.Gliederung) -> None:
    assert _ziele(zwei_bezirke, "Neubau", Lage(aus_dokument=[(0, 0)]), gremien=False) == {"auental"}
    assert _ziele(zwei_bezirke, "Neubau", Lage(aus_dokument=[(0, 0), (4, 0)]), gremien=False) == set()


def test_name_des_bezirks_zaehlt_erst_nach_den_orten(koeln: stadtteilseiten.Gliederung) -> None:
    assert _ziele(koeln, "Radwege in Porz", Lage()) == {"porz"}
    assert _ziele(koeln, "Radwege in Porz", Lage(sicher=[(1, 0)])) == {"eil"}


# --- Bestand ---------------------------------------------------------------------------------------------------------


class Stadt:
    """Beispielstadt mit drei Stadtteilen im Stadtbezirk Westend und Vorgängen dazu."""

    NAMEN = ("Auental", "Bergheim", "Cellental")

    def __init__(self, body: OParlBody) -> None:
        self.body = body
        self.jetzt = timezone.now()
        for i, name in enumerate(self.NAMEN):
            self._flaeche(name, 10, CENTER_LAT + 0.02 * i, 0.005, i + 1)
        self._flaeche("Westend", 9, CENTER_LAT + 0.02, 0.05, 99)
        self.bv = self.gremium("Bezirksvertretung Westend")
        for i in range(stadtteilseiten.MIN_VORGAENGE):
            self.vorgang(f"Vorhaben {i} in {self.NAMEN[i % 3]}", tage=300)

    def _flaeche(self, name: str, ebene: int, lat: float, halb: float, osm_id: int) -> None:
        Stadtteilflaeche.objects.create(
            body=self.body,
            osm_type="relation",
            osm_id=osm_id,
            name=name,
            admin_level=ebene,
            geometry={"type": "Polygon", "coordinates": [_ring(lat, CENTER_LON, halb)]},
            min_lat=lat - halb,
            max_lat=lat + halb,
            min_lon=CENTER_LON - halb,
            max_lon=CENTER_LON + halb,
            center_lat=lat,
            center_lon=CENTER_LON,
        )

    def gremium(self, name: str) -> OParlOrganization:
        return OParlOrganization.objects.create(
            external_id=f"{BASIS}/organizations/{uuid.uuid4()}", body=self.body, name=name
        )

    def vorgang(self, name: str, *, tage: int = 10, ort: float | None = None, **felder: Any) -> OParlPaper:
        paper = OParlPaper.objects.create(
            external_id=f"{BASIS}/papers/{uuid.uuid4()}",
            body=self.body,
            name=name,
            reference=f"V/{uuid.uuid4().hex[:6]}",
            paper_type="Vorlage",
            date=timezone.localdate(self.jetzt) - timedelta(days=tage),
            **felder,
        )
        if ort is not None:
            PaperLocation.objects.create(paper=paper, body=self.body, name=name, latitude=ort, longitude=CENTER_LON)
        return paper

    def beratung(self, paper: OParlPaper, beginn: datetime, gremium: OParlOrganization | None = None) -> OParlMeeting:
        meeting = OParlMeeting.objects.create(
            external_id=f"{BASIS}/meetings/{uuid.uuid4()}", body=self.body, name="Sitzung", start=beginn
        )
        meeting.organizations.add(gremium or self.bv)
        OParlConsultation.objects.create(
            external_id=f"{BASIS}/consultations/{uuid.uuid4()}",
            body=self.body,
            paper=paper,
            paper_external_id=paper.external_id,
            meeting_external_id=meeting.external_id,
        )
        return meeting

    def seite(self, stadtteil: str = "auental") -> str:
        return reverse(SEITE, kwargs={"slug": self.body.slug, "stadtteil": stadtteil})


@pytest.fixture
def stadt(geo_body: OParlBody) -> Stadt:
    return Stadt(geo_body)


@pytest.mark.django_db
def test_zuordnung_aus_dem_bestand(stadt: Stadt) -> None:
    ohne_bv = stadt.vorgang("Neue Bänke", ort=CENTER_LAT)
    mit_bv = stadt.vorgang("Neue Laternen", ort=CENTER_LAT)
    stadt.beratung(mit_bv, stadt.jetzt - timedelta(days=5))
    bestaetigt = stadt.vorgang("Neuer Brunnen", ort=CENTER_LAT)
    PaperLocation.objects.filter(paper=bestaetigt).update(status=PaperLocation.STATUS_CONFIRMED)
    im_titel = stadt.vorgang(
        "Tempo 30 in der Lindenstraße",
        ort=CENTER_LAT,
        locations=[{"lat": CENTER_LAT, "lon": CENTER_LON, "name": "Lindenstraße", "fundstelle": "titel"}],
    )
    versteckt = stadt.vorgang("Bauantrag", ort=CENTER_LAT)
    PaperLocation.objects.filter(paper=versteckt).update(status=PaperLocation.STATUS_HIDDEN)
    alt = stadt.vorgang("Altes Vorhaben in Auental", tage=900)

    stand = stadtteilseiten.zuordnung(stadt.body)
    auental = set(stand.vorgaenge["auental"])

    assert {str(p.pk) for p in (mit_bv, bestaetigt, im_titel)} <= auental
    assert not {str(p.pk) for p in (ohne_bv, versteckt, alt)} & auental
    assert stadtteilseiten.genug(stand) and stand.anzahl["auental"] == stadtteilseiten.MIN_VORGAENGE // 3 + 3
    assert [b.name for b in stadtteilseiten.uebersicht(stadt.body)] == ["Stadtbezirk Westend"]


@pytest.mark.django_db
def test_inhalt_trennt_angesetztes_und_beratenes(stadt: Stadt) -> None:
    kommt = stadt.vorgang("Spielplatz Auental", tage=20)
    stadt.beratung(kommt, stadt.jetzt - timedelta(days=9))
    stadt.beratung(kommt, stadt.jetzt + timedelta(days=9))
    war = stadt.vorgang("Radweg Auental", tage=30)
    stadt.beratung(war, stadt.jetzt - timedelta(days=5))
    doppelt = [stadt.vorgang("Baumfällung Auental", tage=1) for _ in range(2)]
    gebiet = stadtteilseiten.gliederung(stadt.body.pk).nach_slug("auental")
    assert gebiet is not None

    stand = stadtteilseiten.zuordnung(stadt.body)
    inhalt = vorgangsauswahl.inhalt(stadt.body, stand, gebiet.slug, stadt.jetzt)

    assert [e.vorgang.pk for e in inhalt.angesetzt] == [kommt.pk]
    assert inhalt.angesetzt[0].gremium == "Bezirksvertretung Westend"
    erste, zweite = inhalt.zuletzt[:2]
    assert erste.vorgang.pk in {p.pk for p in doppelt} and erste.gleiche == 2 and erste.zeitpunkt is None
    assert zweite.vorgang.pk == war.pk
    assert len(inhalt.zuletzt) == vorgangsauswahl.ZULETZT_JE_SEITE and inhalt.seite.has_next()
    weiter = vorgangsauswahl.inhalt(stadt.body, stand, gebiet.slug, stadt.jetzt, seite="2")
    assert weiter.angesetzt == [] and weiter.zuletzt[0].vorgang.pk not in {e.vorgang.pk for e in inhalt.zuletzt}
    gremium = stadtteilseiten.bezirksgremium(stadt.body, gebiet)
    assert gremium is not None and gremium.pk == stadt.bv.pk


@pytest.mark.django_db
def test_viele_angesetzte_beratungen_stehen_vollstaendig_da(stadt: Stadt, client: Client) -> None:
    for i in range(vorgangsauswahl.ANGESETZT_OFFEN + 2):
        stadt.beratung(stadt.vorgang(f"Bauvorhaben {i:02} Auental"), stadt.jetzt + timedelta(days=9))

    antwort = client.get(stadt.seite())
    text = antwort.content.decode()

    assert len(antwort.context["inhalt"].angesetzt) == vorgangsauswahl.ANGESETZT_OFFEN
    assert "2 weitere anzeigen" in text
    assert all(f"Bauvorhaben {i:02} Auental" in text for i in range(vorgangsauswahl.ANGESETZT_OFFEN + 2))


@pytest.mark.django_db
def test_seite_zeigt_termine_karte_und_bezirksvertretung(stadt: Stadt, client: Client) -> None:
    vorgang = stadt.vorgang("Spielplatz Auental", ort=CENTER_LAT)
    sitzung = stadt.beratung(vorgang, stadt.jetzt + timedelta(days=9))
    stadt.vorgang("Radweg Auental")  # mit den übrigen mehr als eine Seite

    antwort = client.get(stadt.seite())
    text = antwort.content.decode()

    assert antwort.status_code == 200
    assert "Das steht an" in text and "Spielplatz Auental" in text and "Stadtbezirk Westend" in text
    assert reverse("insight_core:insight:meeting_detail", args=[sitzung.pk]) in text
    assert reverse("insight_core:insight:organization_detail", args=[stadt.bv.pk]) in text
    (ort,) = antwort.context["karte"]["places"]
    assert ort["at"] == [round(CENTER_LAT, 5), round(CENTER_LON, 5)]
    assert ort["papers"] == [
        {
            "title": "Spielplatz Auental",
            "url": reverse("insight_core:insight:paper_detail", args=[vorgang.pk]),
        }
    ]
    assert '<meta name="robots" content="index, follow">' in text
    assert "sessionid" not in antwort.cookies  # wie die Listen je Kommune ohne Sitzung
    folgeseite = client.get(stadt.seite(), {"page": "2"}).content.decode()
    assert "Das steht an" not in folgeseite and 'content="noindex, follow"' in folgeseite
    uebersicht = client.get(reverse("insight_core:insight:portal_district_list", args=[stadt.body.slug]))
    assert stadt.seite() in uebersicht.content.decode()


@pytest.mark.django_db
def test_zurueckgenommenes_verschwindet_trotz_zwischenspeicher(stadt: Stadt, client: Client) -> None:
    vorgang = stadt.vorgang("Spielplatz Auental")
    stadtteilseiten.vorberechnen()
    assert "Spielplatz Auental" in client.get(stadt.seite()).content.decode()

    OParlPaper.objects.filter(pk=vorgang.pk).update(deleted=True)

    assert "Spielplatz Auental" not in client.get(stadt.seite()).content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize("stadtteil", ["dorfheim", "westend"])
def test_unbekannte_stadtteile_gibt_es_nicht(stadt: Stadt, client: Client, stadtteil: str) -> None:
    assert client.get(stadt.seite(stadtteil)).status_code == 404


@pytest.mark.django_db
def test_zu_wenige_vorgaenge_keine_seiten(stadt: Stadt, client: Client) -> None:
    OParlPaper.objects.filter(name__endswith="Cellental").delete()

    assert client.get(stadt.seite()).status_code == 404
    assert client.get(reverse("insight_core:insight:portal_district_list", args=["beispielstadt"])).status_code == 404


@pytest.mark.django_db
def test_kommune_ohne_flaechen_hat_keine_seiten(geo_body: OParlBody, client: Client) -> None:
    assert stadtteilseiten.verweise(geo_body) == []
    assert client.get(reverse("insight_core:insight:portal_district_list", args=["beispielstadt"])).status_code == 404


@pytest.mark.django_db
def test_feed_und_anleitung(stadt: Stadt, client: Client) -> None:
    stadt.vorgang("Spielplatz Auental")
    feed = reverse("insight_core:insight:portal_district_feed", args=["beispielstadt", "auental"])

    antwort = client.get(feed)
    hilfe = client.get(reverse("insight_core:insight:feed_hilfe"), {"feed": feed})

    assert antwort.status_code == 200 and antwort["Content-Type"].startswith("application/atom+xml")
    assert "Spielplatz Auental" in antwort.content.decode() and antwort["X-Robots-Tag"] == "noindex"
    assert hilfe.context["feed"]["titel"] == "Neues aus Auental" and hilfe.context["feed"]["seite"] == stadt.seite()
    fremd = client.get(reverse("insight_core:insight:feed_hilfe"), {"feed": feed.replace("auental", "dorfheim")})
    assert fremd.context["feed"] is None


@pytest.mark.django_db
def test_abgeschaltete_kommune(stadt: Stadt, client: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    from django.http import HttpResponse

    from insight_core import publication

    stand = publication.BodyState.__new__(publication.BodyState)
    monkeypatch.setattr(publication, "body_state", lambda _: stand)
    monkeypatch.setattr(publication, "state_response", lambda request, state: HttpResponse(status=503))

    assert client.get(stadt.seite()).status_code == 503
    feed = reverse("insight_core:insight:portal_district_feed", args=["beispielstadt", "auental"])
    assert client.get(feed).status_code == 503


@pytest.mark.django_db
def test_einstiege_rechnen_nicht_selbst(stadt: Stadt, client: Client) -> None:
    vorgang = stadt.vorgang("Spielplatz Auental")
    detail = reverse("insight_core:insight:paper_detail", args=[vorgang.pk])
    start = reverse("insight_core:insight:portal_entry", args=["beispielstadt"])

    assert stadt.seite() not in client.get(detail).content.decode()
    assert stadtteilseiten.vorberechnen() == 1

    assert stadt.seite() in client.get(detail).content.decode()
    assert stadt.seite() in client.get(start).content.decode()
    assert stadt.seite() in client.get(reverse("insight_core:insight:neighborhood")).content.decode()
    assert search_places._seite_des_stadtteils(stadt.body, "Auental") == stadt.seite()
    assert search_places._seite_des_stadtteils(stadt.body, "Westend") == ""  # Stadtbezirk


@pytest.mark.django_db
def test_sitemap_nennt_stadtteile_mit_genug_vorgaengen(stadt: Stadt, client: Client) -> None:
    stadtteilseiten.vorberechnen()
    text = client.get(reverse("insight_core:body_sitemap", args=["beispielstadt"])).content.decode()

    assert stadt.seite() in text
    assert reverse("insight_core:insight:portal_district_list", args=["beispielstadt"]) + "<" in text


def test_zeitplan_stuendlich() -> None:
    from apps.events.schedule import registry
    from insight_core import schedules

    eintrag = registry.get("insight_core.schedules.stadtteile_zuordnen")
    assert eintrag is not None and eintrag.task is schedules.stadtteile_zuordnen
