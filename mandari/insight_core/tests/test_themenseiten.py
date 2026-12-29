# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Seiten je Thema im Bürgerportal (Issue #2032).

- Regeln am Titel (``services/themen.py``): was zählt, was nicht (Straßen, Gremien, Formalien), Begründung.
- Zuordnung, Seite, Übersicht, Feed, Sitemap und Einstiege; Zurückgenommenes verschwindet sofort.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from hub.ris import selectors as ris_selectors
from insight_core.models import OParlBody, OParlConsultation, OParlMeeting, OParlOrganization, OParlPaper
from insight_core.services import themen, themenseiten, vorgangsauswahl

BASIS = "https://ris.beispielstadt.example/oparl"


@pytest.fixture(autouse=True)
def _ohne_zwischenspeicher() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _slugs(titel: str) -> list[str]:
    return [fund.thema.slug for fund in themen.finde(titel)]


@pytest.mark.parametrize(
    ("titel", "erwartet"),
    [
        ("Neubau einer Kindertageseinrichtung im Auental", ["kita-und-schule"]),
        ("Erweiterung des Gymnasiums Paulinum für die Umstellung auf G9", ["kita-und-schule"]),
        ("Schulden der Stadt und Umschuldung", ["haushalt-und-steuern"]),
        ("Umwidmung der Lindenstraße zu einer Fahrradstraße", ["rad-und-fussverkehr"]),
        ("Tempo 30 auf der Hauptstraße", ["strassen-und-parken"]),
        ("Barrierefreier Umbau der Haltestellen der Linie 13", ["bus-und-bahn", "soziales-und-gesundheit"]),
        ("Bebauungsplan Nr. 648 – Satzungsbeschluss", ["bauen-und-wohnen"]),
        ("Umbau des Spielplatzes am Ring", ["kinder-und-jugend"]),
        ("Hitzeschutz: mehr Trinkbrunnen", ["klima-und-energie"]),
        ("Nachhaltigkeitsstrategie der Stadt", ["klima-und-energie"]),
        ("Den Sozialdienst nachhaltig stärken", ["soziales-und-gesundheit"]),
        ("Mehr Mülleimer am Markt", ["sauberkeit-und-abfall"]),
        ("Neubau der Feuerwache", ["sicherheit-und-feuerwehr"]),
        ("Belebung der Innenstadt", ["wirtschaft-und-handel"]),
        # Straßen, Ortsnamen, Gremien und Fraktionen sind keine Themen
        ("Kanalstraße 12, Schulstraße 3 und Bahnhofstraße", []),
        ("Jubiläum in Bad Godesberg", []),
        ("Anfrage der Tierschutzpartei zur Beantwortung im Ausschuss für Umwelt, Klima und Verkehr", []),
        ("Verfügungsmittel der Bezirksvertretung Innenstadt", []),
        ("Fest in Kinderhaus", []),
        ("Berufung hinzugewählter Mitglieder für den Schul- und Sportausschuss", []),
        # Hinter dem Namen des Ausschusses zählt die Sache, ein Fachamt oder ein Beirat kann selbst die Sache sein
        ("Bericht des Schulausschusses: Radweg am Fluss", ["rad-und-fussverkehr"]),
        ("Einsatz von KI im Jugendamt", ["digitales-und-buergerservice", "kinder-und-jugend"]),
        ("Antrag zur Einrichtung eines Inklusionsbeirates", ["soziales-und-gesundheit"]),
        # Formalien
        ("Bestellung von Ombudspersonen nach dem Wohn- und Teilhabegesetz", []),
        ("Bestellung von Feuerwehrfahrzeugen", ["sicherheit-und-feuerwehr"]),
        ("Umbesetzung im Schulausschuss", []),
        ("Bestellung der Schriftführung für den Sportausschuss", []),
        ("", []),
    ],
)
def test_themen_im_titel(titel: str, erwartet: list[str]) -> None:
    assert sorted(_slugs(titel)) == sorted(erwartet)


def test_park_and_ride_ist_kein_park() -> None:
    assert _slugs("Park & Ride am Nordrand") == ["bus-und-bahn"]
    assert _slugs("Beleuchtung im Park am Nordrand") == ["natur-und-umwelt"]


def test_hoechstens_drei_themen_mit_begruendung() -> None:
    funde = themen.finde("Radweg, Fahrradstraße und Zebrastreifen an Schule, Sportplatz, Museum und Feuerwehr")

    assert len(funde) == themen.HOECHSTENS
    assert funde[0].thema.slug == "rad-und-fussverkehr"  # die meisten Nennungen zuerst
    assert funde[0].begruendung == "Im Titel: Radweg, Fahrradstraße, Zebrastreifen"
    assert [fund.thema.slug for fund in funde[1:]] == ["kita-und-schule", "sport-und-baeder"]  # dann nach der Stelle


def test_ausgeschlossene_namen_aendern_die_reihenfolge_nicht() -> None:
    titel = "Tempo 30, Kita, Oper und Sport"
    themen_ohne_namen = _slugs(titel)

    assert themen_ohne_namen == ["strassen-und-parken", "kita-und-schule", "kultur-und-geschichte"]
    assert _slugs(f"Bürgerzentrum Alte Feuerwache: {titel}") == themen_ohne_namen


def test_adressen_der_themen_sind_eindeutig() -> None:
    assert len({thema.slug for thema in themen.THEMEN}) == len(themen.THEMEN)
    assert themen.nach_slug("kita-und-schule") is not None and themen.nach_slug("unbekannt") is None


class Bestand:
    """Vorgänge zu drei Themen, je genug für eine Seite, und einer ohne Thema."""

    TITEL = ("Radweg {} am Fluss", "Sanierung der Grundschule {}", "Sportplatz {} mit Flutlicht")

    def __init__(self, body: OParlBody) -> None:
        self.body = body
        self.jetzt = timezone.now()
        for nummer in range(themenseiten.MIN_JE_THEMA):
            for titel in self.TITEL:
                self.vorgang(titel.format(nummer))
        self.vorgang("Verfügungsmittel")

    def vorgang(self, name: str, *, beratung_in: int | None = None) -> OParlPaper:
        paper = OParlPaper.objects.create(
            external_id=f"{BASIS}/papers/{uuid.uuid4()}",
            body=self.body,
            name=name,
            paper_type="Vorlage",
            date=timezone.localdate(self.jetzt) - timedelta(days=30),
        )
        if beratung_in is not None:
            gremium, _ = OParlOrganization.objects.get_or_create(
                external_id=f"{BASIS}/organizations/1", defaults={"body": self.body, "name": "Rat"}
            )
            sitzung = OParlMeeting.objects.create(
                external_id=f"{BASIS}/meetings/{uuid.uuid4()}",
                body=self.body,
                name="Sitzung",
                start=self.jetzt + timedelta(days=beratung_in),
            )
            sitzung.organizations.add(gremium)
            OParlConsultation.objects.create(
                external_id=f"{BASIS}/consultations/{uuid.uuid4()}",
                body=self.body,
                paper=paper,
                paper_external_id=paper.external_id,
                meeting_external_id=sitzung.external_id,
            )
        return paper

    def seite(self, thema: str = "rad-und-fussverkehr", name: str = "portal_topic") -> str:
        return reverse(f"insight_core:insight:{name}", kwargs={"slug": self.body.slug, "thema": thema})

    @property
    def uebersicht(self) -> str:
        return reverse("insight_core:insight:portal_topic_list", args=[self.body.slug])


@pytest.fixture
def bestand(geo_body: OParlBody) -> Bestand:
    return Bestand(geo_body)


@pytest.mark.django_db
def test_seite_und_uebersicht(bestand: Bestand, client: Client) -> None:
    kommt = bestand.vorgang("Radweg an der Brücke", beratung_in=9)
    war = bestand.vorgang("Radweg am Wehr", beratung_in=-9)

    antwort = client.get(bestand.seite())
    text = antwort.content.decode()
    uebersicht = client.get(bestand.uebersicht).content.decode()

    assert antwort.status_code == 200 and '<meta name="robots" content="index, follow">' in text
    inhalt = antwort.context["inhalt"]
    assert [e.vorgang.pk for e in inhalt.angesetzt] == [kommt.pk] and inhalt.angesetzt[0].gremium == "Rat"
    assert inhalt.zuletzt[0].vorgang.pk == war.pk and inhalt.anzahl == themenseiten.MIN_JE_THEMA + 2
    assert bestand.seite("kita-und-schule") in text  # weitere Themen
    assert bestand.seite() in uebersicht and bestand.seite("bus-und-bahn") not in uebersicht
    assert "sessionid" not in antwort.cookies


@pytest.mark.django_db
def test_mehrere_beratungen_zum_selben_beginn_zeigen_das_ergebnis(
    bestand: Bestand, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Gemeinsame Sitzung zweier Gremien: die Beratung mit Ergebnis steht in der Liste, egal in welcher Reihenfolge."""
    vorgang = bestand.vorgang("Radweg am Wehr", beratung_in=-9)
    (schritt,) = ris_selectors.public_consultation_history([vorgang.pk])[vorgang.pk]
    ausschuss = replace(schritt, organization_name="Ausschuss")
    rat = replace(schritt, organization_name="Rat", result="beschlossen")

    for schritte in ([ausschuss, rat], [rat, ausschuss]):
        monkeypatch.setattr(
            ris_selectors, "public_consultation_history", lambda _, schritte=schritte: {vorgang.pk: schritte}
        )
        inhalt = vorgangsauswahl.inhalt(bestand.body, themenseiten.zuordnung(bestand.body), "rad-und-fussverkehr")
        erster = inhalt.zuletzt[0]
        assert erster.vorgang.pk == vorgang.pk and erster.gremium == "Rat" and erster.ergebnis is not None


@pytest.mark.django_db
def test_ohne_genug_vorgaenge_keine_seite(bestand: Bestand, client: Client) -> None:
    bestand.vorgang("Neue Buslinie")

    assert client.get(bestand.seite("bus-und-bahn")).status_code == 404
    assert client.get(bestand.seite("unbekannt")).status_code == 404
    OParlPaper.objects.filter(name__startswith="Sportplatz").delete()  # nur noch zwei Themen
    cache.clear()
    assert client.get(bestand.uebersicht).status_code == 404
    assert client.get(bestand.seite()).status_code == 404


@pytest.mark.django_db
def test_zurueckgenommenes_verschwindet_trotz_zwischenspeicher(bestand: Bestand, client: Client) -> None:
    vorgang = bestand.vorgang("Radweg zum Hafen")
    assert "Radweg zum Hafen" in client.get(bestand.seite()).content.decode()

    vorgang.mark_deleted()

    assert vorgangsauswahl.gemerkt("themen", bestand.body.pk) is not None
    assert "Radweg zum Hafen" not in client.get(bestand.seite()).content.decode()


@pytest.mark.django_db
def test_feed_und_anleitung(bestand: Bestand, client: Client) -> None:
    feed = bestand.seite(name="portal_topic_feed")

    antwort = client.get(feed)
    hilfe = client.get(reverse("insight_core:insight:feed_hilfe"), {"feed": feed})

    assert antwort.status_code == 200 and antwort["X-Robots-Tag"] == "noindex"
    assert "Radweg 0 am Fluss" in antwort.content.decode() and "Grundschule" not in antwort.content.decode()
    assert hilfe.context["feed"]["titel"] == "Neues zu Rad- und Fußverkehr"
    assert hilfe.context["feed"]["seite"] == bestand.seite()


@pytest.mark.django_db
def test_einstiege_rechnen_nicht_selbst(bestand: Bestand, client: Client) -> None:
    vorgang = bestand.vorgang("Radweg und Buslinie am Wehr")
    detail = reverse("insight_core:insight:paper_detail", args=[vorgang.pk])
    start = reverse("insight_core:insight:portal_entry", args=[bestand.body.slug])
    vorher = client.get(detail).content.decode()
    assert bestand.seite() not in vorher and bestand.uebersicht not in vorher

    assert themenseiten.vorberechnen() == 1

    antwort = client.get(detail)
    # „Bus und Bahn“ hat in dieser Kommune zu wenige Vorgänge für eine Seite
    assert [(t.slug, t.begruendung) for t in antwort.context["themen"]] == [("rad-und-fussverkehr", "Im Titel: Radweg")]
    assert bestand.seite() in antwort.content.decode() and "Im Titel: Radweg" in antwort.content.decode()
    html = client.get(start).content.decode()
    assert bestand.seite() in html
    assert bestand.uebersicht in html.split('aria-label="Kommune entdecken"', 1)[1].split("</nav>", 1)[0]
    thema = client.get(bestand.seite())
    assert thema.context["insight_area_more"] and thema.context["insight_area"] == "themen"
    assert (
        bestand.uebersicht in thema.content.decode().split('aria-label="Weitere Bereiche"', 1)[1].split("</nav>", 1)[0]
    )
    OParlPaper.objects.filter(body=bestand.body).delete()
    themenseiten.berechnen(bestand.body)
    assert bestand.uebersicht not in client.get(start).content.decode()


@pytest.mark.django_db
def test_sitemap_und_robots(bestand: Bestand, client: Client) -> None:
    adresse = reverse("insight_core:body_sitemap", args=[bestand.body.slug])
    assert "/themen/" not in client.get(adresse).content.decode()  # rechnet nicht selbst

    themenseiten.vorberechnen()
    text = client.get(adresse).content.decode()

    assert bestand.seite() + "<" in text and bestand.uebersicht + "<" in text
    assert "Disallow: /insight/k/*/themen/*/feed.atom" in client.get("/robots.txt").content.decode()


def test_zeitplan_stuendlich() -> None:
    from apps.events.schedule import registry
    from insight_core import schedules

    eintrag = registry.get("insight_core.schedules.themen_zuordnen")
    assert eintrag is not None and eintrag.task is schedules.themen_zuordnen
