# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mitreden im Bürgerportal (Issue #2034).

- Einwohnerfragestunde am Titel erkennen, Regel je Gremium aus den Tagesordnungen.
- Hinweise am Vorgang, an der Sitzung und am Stadtteil; Seite je Kommune; nichts behaupten, was nicht belegt ist.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client, RequestFactory
from django.urls import reverse
from django.utils import timezone

from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlMeeting,
    OParlOrganization,
    OParlPaper,
)
from insight_core.seo import get_participation_seo
from insight_core.services import mitreden

BASIS = "https://ris.beispielstadt.example/oparl"
FRAGESTUNDE = "Fragestunde für Einwohnerinnen und Einwohner"


@pytest.fixture(autouse=True)
def _ohne_zwischenspeicher() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.mark.parametrize(
    "titel",
    [
        "Einwohnerfragestunde",
        "2. Einwohner*innenfragestunde (maximal 30 Minuten)",
        "Einwohner:innen-Fragestunde",
        "Bürgerfragestunde",
        FRAGESTUNDE,
        "Fragestunde für Einwohner/innen nach § 18 der Geschäftsordnung",
        "Fragestunde für Ausschussmitglieder sowie Einwohnerinnen und Einwohner",
        "Einwohnerfragestunde / Aktuelle Stunde",
        "Fragen und Anregungen der Einwohner",
        "Mündliche Anfragen von Einwohnerinnen und Einwohnern",
        "Anfragen und Anregungen aus der Bürgerschaft",
        "Durchführung einer Einwohnerfragestunde gem. § 12 der Geschäftsordnung",
    ],
)
def test_einwohnerfragestunde_erkannt(titel: str) -> None:
    assert mitreden.ist_fragestunde(titel)


@pytest.mark.parametrize(
    "titel",
    [
        "Fragestunde",
        "Fragestunde (nur Rat)",
        "Anfragen an den Bürgermeister",
        "Anfragen der Bürgermeisterin",
        "Einwohnerfrage zur Begrünung von Schulhöfen",
        "Einwohnerfragestunde: Zukunft der Kita am Markt",
        "Einwohnerfragestunde bzgl. Sanierung der Mondstraße",
        "Einwohnerfragestunde als fester Tagesordnungspunkt - Antrag der Fraktion",
        "Stellungnahme der Verwaltung - Einwohnerfragestunde - Brückenbelag",
        "Bürgerumfrage zu Klimaschutz",
        "",
        None,
    ],
)
def test_keine_einwohnerfragestunde(titel: str | None) -> None:
    assert not mitreden.ist_fragestunde(titel)


@pytest.mark.parametrize(
    ("ags", "an", "norm"),
    [
        ("05515000", "an den Rat oder die Bezirksvertretung", "§ 24 Gemeindeordnung NRW"),
        ("05566068", "an den Rat wenden", "§ 24 Gemeindeordnung NRW"),
        ("05166", "an den Kreistag", "§ 21 Kreisordnung NRW"),
        ("03404000", "an den Rat wenden", "§ 34 Niedersächsisches Kommunalverfassungsgesetz"),
        ("03357", "an den Kreistag wenden", "§ 34 Niedersächsisches Kommunalverfassungsgesetz"),
    ],
)
def test_anregungsweg_nach_landesrecht(ags: str, an: str, norm: str) -> None:
    weg = mitreden.anregungsweg(OParlBody(name="Beispiel", ags=ags))

    assert weg is not None and weg.norm == norm and weg.quelle.startswith("https://")
    assert an in weg.text


@pytest.mark.parametrize("ags", ["06411000", "053", "05334", "03241", "", None])
def test_ohne_geprueften_text_kein_anregungsweg(ags: str | None) -> None:
    """Hessen, Bezirksregierung, Städteregion Aachen, Region Hannover und Körperschaften ohne Schlüssel."""
    assert mitreden.anregungsweg(OParlBody(name="Beispiel", ags=ags)) is None


class Stadt:
    """Kommune ohne geprüftes Landesrecht mit einem Rat (Fragestunde üblich) und einem Bauausschuss (nie)."""

    def __init__(self, body: OParlBody) -> None:
        self.body = body
        self.jetzt = timezone.now()
        self.rat = self.gremium("Rat")
        self.bau = self.gremium("Bauausschuss")
        for nummer in range(4):
            self.sitzung(
                self.rat, -30 * (nummer + 1), [("1", "Eröffnung"), ("2", FRAGESTUNDE)][: 1 if nummer == 3 else 2]
            )
            self.sitzung(self.bau, -30 * (nummer + 1), [("1", "Eröffnung")])

    def gremium(self, name: str) -> OParlOrganization:
        return OParlOrganization.objects.create(
            external_id=f"{BASIS}/organizations/{uuid.uuid4()}", body=self.body, name=name, organization_type="Gremium"
        )

    def sitzung(
        self, gremium: OParlOrganization, tage: int, punkte: list[tuple[str, str]], **angaben: Any
    ) -> OParlMeeting:
        sitzung = OParlMeeting.objects.create(
            external_id=f"{BASIS}/meetings/{uuid.uuid4()}",
            body=self.body,
            name=gremium.name,
            start=self.jetzt + timedelta(days=tage),
            **angaben,
        )
        sitzung.organizations.add(gremium)
        for stelle, (nummer, titel) in enumerate(punkte):
            OParlAgendaItem.objects.create(
                external_id=f"{BASIS}/agenda/{uuid.uuid4()}",
                meeting=sitzung,
                number=nummer,
                order=stelle,
                name=titel,
                public=True,
            )
        return sitzung

    def vorgang(self, sitzung: OParlMeeting | None) -> OParlPaper:
        paper = OParlPaper.objects.create(
            external_id=f"{BASIS}/papers/{uuid.uuid4()}",
            body=self.body,
            name="Neubau der Brücke",
            paper_type="Vorlage",
            date=timezone.localdate(self.jetzt) - timedelta(days=5),
        )
        if sitzung is not None:
            OParlConsultation.objects.create(
                external_id=f"{BASIS}/consultations/{uuid.uuid4()}",
                body=self.body,
                paper=paper,
                paper_external_id=paper.external_id,
                meeting_external_id=sitzung.external_id,
            )
        return paper

    @property
    def seite(self) -> str:
        return reverse("insight_core:insight:portal_participation", args=[self.body.slug])


def _mit_ags(body: OParlBody, ags: str) -> OParlBody:
    body.ags = ags
    body.save(update_fields=["ags"])
    return body


@pytest.fixture
def stadt(geo_body: OParlBody) -> Stadt:
    return Stadt(_mit_ags(geo_body, "06411000"))


def _html(client: Client, name: str, *args: Any) -> str:
    antwort = client.get(reverse(f"insight_core:insight:{name}", args=args))
    assert antwort.status_code == 200
    return " ".join(antwort.content.decode().split())


@pytest.mark.django_db
def test_regel_je_gremium(stadt: Stadt) -> None:
    """Drei von vier Sitzungen genügen; ein Gremium ohne Fragestunde oder mit zu wenigen Sitzungen hat keine Regel."""
    neu = stadt.gremium("Beirat")
    for tage in (-10, -20):
        stadt.sitzung(neu, tage, [("1", "Einwohnerfragestunde")])

    assert mitreden.berechnen(stadt.body).gremien == {stadt.rat.pk}
    assert mitreden.stand(stadt.body, rechnen=False).gremien == {stadt.rat.pk}  # gemerkt


@pytest.mark.django_db
def test_regel_endet_mit_dem_gremium(stadt: Stadt) -> None:
    OParlMeeting.objects.filter(organizations=stadt.rat).update(start=stadt.jetzt - timedelta(days=500))

    assert mitreden.berechnen(stadt.body).gremien == frozenset()


@pytest.mark.django_db
def test_aufgeloestes_gremium_hat_keine_regel(stadt: Stadt, client: Client) -> None:
    """Sonst führte der Fuß auf eine Seite, die es nicht mehr gibt."""
    OParlOrganization.objects.filter(pk=stadt.rat.pk).update(end_date=timezone.localdate() - timedelta(days=1))

    assert mitreden.berechnen(stadt.body).gremien == frozenset()
    assert mitreden.adresse(stadt.body) == "" and client.get(stadt.seite).status_code == 404


@pytest.mark.django_db
def test_angesetzte_fragestunde_genuegt_ohne_regel(stadt: Stadt, client: Client) -> None:
    """Der Bauausschuss hat sonst keine: Steht sie auf der Tagesordnung, gibt es Seite, Verweis und Hinweis."""
    OParlMeeting.objects.filter(organizations=stadt.rat).delete()
    sitzung = stadt.sitzung(stadt.bau, 10, [("4", FRAGESTUNDE)])

    berechnet = mitreden.berechnen(stadt.body)

    assert berechnet == mitreden.stand(stadt.body, rechnen=False) == mitreden.Stand(frozenset(), sitzung.start)
    assert client.get(stadt.seite).status_code == 200
    assert "(TOP 4)" in _html(client, "paper_detail", stadt.vorgang(sitzung).pk)
    assert mitreden.adresse(stadt.body) == stadt.seite
    assert mitreden.adresse(stadt.body, stadt.jetzt + timedelta(days=11)) == ""  # vorbei


@pytest.mark.django_db
def test_nichtoeffentliche_tagesordnung_liegt_vor(stadt: Stadt) -> None:
    """Hat die Sitzung nur nichtöffentliche Punkte, gilt „in der Regel“ nicht mehr."""
    sitzung = stadt.sitzung(stadt.rat, 10, [("1", "Grundstück")])
    ueblich = mitreden.berechnen(stadt.body).gremien
    OParlAgendaItem.objects.filter(meeting=sitzung).update(public=False)

    assert mitreden.termine([sitzung], ueblich) == []


@pytest.mark.django_db
def test_hinweis_am_bezirksgremium(stadt: Stadt) -> None:
    mitreden.berechnen(stadt.body)
    offen = stadt.sitzung(stadt.rat, 10, [])
    ohne = stadt.sitzung(stadt.rat, 20, [("1", "Eröffnung")])

    def hinweis(*sitzungen: OParlMeeting) -> mitreden.Hinweis | None:
        return mitreden.am_gremium(stadt.body, stadt.rat.pk, sitzungen)

    assert hinweis(offen) == mitreden.Hinweis(stadt.seite)  # „in der Regel“ gilt für alle
    assert hinweis() == mitreden.Hinweis(stadt.seite)
    gemischt = hinweis(offen, ohne)
    assert gemischt is not None and [termin.sitzung for termin in gemischt.termine] == [offen]
    assert hinweis(ohne) is None  # die Tagesordnung steht fest, ohne Fragestunde


@pytest.mark.django_db
def test_seite_nennt_sitzungen_und_gremien(stadt: Stadt, client: Client) -> None:
    fest = stadt.sitzung(stadt.bau, 5, [("1", "Eröffnung"), ("3", FRAGESTUNDE)])
    ueblich = stadt.sitzung(stadt.rat, 10, [])
    ohne = stadt.sitzung(stadt.rat, 15, [("1", "Eröffnung")])  # Tagesordnung steht fest, ohne Fragestunde
    abgesagt = stadt.sitzung(stadt.rat, 20, [("2", FRAGESTUNDE)], cancelled=True)

    html = _html(client, "portal_participation", stadt.body.slug)

    assert "Einwohnerfragestunde: TOP 3" in html and str(fest.pk) in html
    assert "In der Regel mit Einwohnerfragestunde" in html and str(ueblich.pk) in html
    assert str(ohne.pk) not in html and str(abgesagt.pk) not in html
    assert 'data-testid="mitreden-gremien"' in html and str(stadt.rat.pk) in html
    assert "regelt die Geschäftsordnung" in html
    assert 'data-testid="mitreden-anregung"' not in html  # Hessen: Regelung nicht geprüft


@pytest.mark.django_db
def test_seite_mit_anregungsweg(geo_body: OParlBody, client: Client) -> None:
    body = _mit_ags(geo_body, "05515000")

    html = _html(client, "portal_participation", body.slug)

    assert "§ 24 Gemeindeordnung NRW" in html and "Bezirksvertretung" in html
    assert 'data-testid="mitreden-fragestunden"' not in html


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("fragestunden", "anregung", "titel", "satz"),
    [
        (True, True, "Einwohnerfragestunde", "wo Sie in einer Sitzung Fragen stellen und wie Sie eine Anregung"),
        (True, False, "Einwohnerfragestunde", "wo Sie in einer Sitzung Fragen stellen können."),
        (False, True, "Anregungen und Beschwerden", "wie Sie eine Anregung oder Beschwerde einreichen können."),
    ],
)
def test_beschreibung_nennt_nur_vorhandene_wege(
    geo_body: OParlBody, rf: RequestFactory, fragestunden: bool, anregung: bool, titel: str, satz: str
) -> None:
    seo = get_participation_seo(rf.get("/"), geo_body, fragestunden=fragestunden, anregung=anregung)

    assert seo.title.startswith(titel) and satz in seo.description


@pytest.mark.django_db
def test_ohne_angaben_keine_seite(geo_body: OParlBody, client: Client) -> None:
    body = _mit_ags(geo_body, "06411000")

    assert client.get(reverse("insight_core:insight:portal_participation", args=[body.slug])).status_code == 404
    assert mitreden.adresse(body) == ""


@pytest.mark.django_db
def test_hinweis_am_vorgang(stadt: Stadt, client: Client) -> None:
    mitreden.berechnen(stadt.body)
    sitzung = stadt.sitzung(stadt.rat, 10, [("4", FRAGESTUNDE), ("5", "Neubau der Brücke")], location_name="Rathaus")
    paper = stadt.vorgang(sitzung)
    punkt = OParlAgendaItem.objects.get(meeting=sitzung, number="5")
    frage = OParlAgendaItem.objects.get(meeting=sitzung, number="4")
    OParlConsultation.objects.filter(paper=paper).update(agenda_item_external_id=punkt.external_id)

    html = _html(client, "paper_detail", paper.pk)

    assert "Mit Einwohnerfragestunde: Rat am" in html and "(TOP 4)" in html
    kopf = html.split('data-testid="vorgang-stand"', 1)[1].split("</header>", 1)[0]
    assert "Rathaus" in kopf and "Fragestunde · TOP 4" in kopf and f"#top-{frage.pk}" in kopf
    assert "Zur Sitzung · TOP 5" in kopf and f"#top-{punkt.pk}" in kopf
    assert stadt.seite in html


@pytest.mark.django_db
def test_nichtoeffentlicher_punkt_hat_keinen_einstieg_im_kopf(stadt: Stadt, client: Client) -> None:
    sitzung = stadt.sitzung(stadt.rat, 10, [("5", "Neubau der Brücke")], location_name="Rathaus")
    punkt = OParlAgendaItem.objects.get(meeting=sitzung)
    punkt.public = False
    punkt.save(update_fields=["public"])
    paper = stadt.vorgang(sitzung)
    OParlConsultation.objects.filter(paper=paper).update(agenda_item_external_id=punkt.external_id)
    html = _html(client, "paper_detail", paper.pk)
    kopf = html.split('data-testid="vorgang-stand"', 1)[1].split("</header>", 1)[0]
    assert "Rathaus" not in kopf and "Zur Sitzung" not in kopf and "#top-" not in kopf


@pytest.mark.django_db
def test_kopf_nennt_nur_die_naechste_sitzung(stadt: Stadt, client: Client) -> None:
    frueh = stadt.sitzung(stadt.bau, 5, [("1", "Eröffnung")], location_name="Schule")
    spaet = stadt.sitzung(stadt.rat, 10, [("4", FRAGESTUNDE)], location_name="Rathaus")
    paper = stadt.vorgang(spaet)
    OParlConsultation.objects.create(
        external_id=f"{BASIS}/consultations/{uuid.uuid4()}",
        body=stadt.body,
        paper=paper,
        paper_external_id=paper.external_id,
        meeting_external_id=frueh.external_id,
    )
    mitreden.berechnen(stadt.body)
    html = _html(client, "paper_detail", paper.pk)
    kopf = html.split('data-testid="vorgang-stand"', 1)[1].split("</header>", 1)[0]
    assert str(frueh.pk) in kopf and "Schule" in kopf
    assert "Rathaus" not in kopf and "#top-" not in kopf and "Fragestunde" not in kopf
    assert "Mit Einwohnerfragestunde: Rat am" in html


@pytest.mark.django_db
def test_hinweis_am_vorgang_ohne_fragestunde(stadt: Stadt, client: Client) -> None:
    """Im Bauausschuss gibt es keine: Der Vorgang nennt nur den Weg zur Seite."""
    mitreden.berechnen(stadt.body)
    paper = stadt.vorgang(stadt.sitzung(stadt.bau, 10, []))

    html = _html(client, "paper_detail", paper.pk)

    assert "Mit Einwohnerfragestunde" not in html
    assert 'data-testid="vorgang-mitreden"' in html


@pytest.mark.django_db
def test_hinweis_an_der_sitzung(stadt: Stadt, client: Client) -> None:
    mitreden.berechnen(stadt.body)
    fest = stadt.sitzung(stadt.rat, 10, [("2", FRAGESTUNDE)])
    punkt = OParlAgendaItem.objects.get(meeting=fest)
    offen = stadt.sitzung(stadt.rat, 20, [])
    vorbei = OParlMeeting.objects.filter(organizations=stadt.rat, start__lt=stadt.jetzt).order_by("-start")[0]

    assert f'href="#top-{punkt.pk}"' in _html(client, "meeting_detail", fest.pk)
    assert "In der Regel mit Einwohnerfragestunde" in _html(client, "meeting_detail", offen.pk)
    assert 'data-testid="fragestunde"' not in _html(client, "meeting_detail", vorbei.pk)


@pytest.mark.django_db
def test_sitemap_und_fuss(stadt: Stadt, client: Client) -> None:
    adresse = reverse("insight_core:body_sitemap", args=[stadt.body.slug])
    assert stadt.seite not in client.get(adresse).content.decode()  # rechnet nicht selbst

    mitreden.vorberechnen()

    assert stadt.seite in client.get(adresse).content.decode()
    assert stadt.seite in _html(client, "portal_entry", stadt.body.slug)


@pytest.mark.django_db
def test_abfragen_der_seite_wachsen_nicht(stadt: Stadt, client: Client, django_assert_max_num_queries: Any) -> None:
    mitreden.berechnen(stadt.body)
    for tage in range(1, 9):
        stadt.sitzung(stadt.rat, tage, [("2", FRAGESTUNDE)])

    with django_assert_max_num_queries(10):
        client.get(stadt.seite)


def test_zeitplan() -> None:
    from apps.events.schedule import registry
    from insight_core import schedules

    eintrag = registry.get("insight_core.schedules.fragestunden_zaehlen")
    assert eintrag is not None and eintrag.task is schedules.fragestunden_zaehlen
