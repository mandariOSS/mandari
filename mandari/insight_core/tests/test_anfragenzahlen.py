# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anfragen in Zahlen (Issue #1769): Ableitung aus den Ratsdaten, Mindestfallzahl, Zahlen der Verwaltung nur mit ihrem
Schalter und ohne nichtöffentliche Vorgänge, Seite, Verweise und Zeitplan.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.session.models import SessionApplication, SessionOrganization, SessionPaper, SessionTenant
from insight_core import schedules
from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlFile,
    OParlMeeting,
    OParlOrganization,
    OParlPaper,
)
from insight_core.services import anfragenzahlen
from insight_core.services.anfragenzahlen import Anfrage, auswerten, gewaehltes_jahr

BASIS = "https://ris.beispielstadt.example/oparl"
HEUTE = date(2026, 12, 15)
#: Abgeschlossenes Jahr: Die Werte hängen nicht vom Tag des Laufs ab
JAHR = 2025


@pytest.fixture(autouse=True)
def _ohne_zwischenspeicher() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


# =============================================================================
# Zählen
# =============================================================================


def anfrage(eingang: date, tage: int | None = None, gremium: str = "Rat", **angaben: Any) -> Anfrage:
    antwort = eingang + timedelta(days=tage) if tage is not None else None
    return Anfrage(eingang, gremium, beantwortet=tage is not None, antwort_am=antwort, **angaben)


def test_zaehlt_eingaenge_antworten_und_dauer() -> None:
    anfragen = [anfrage(date(2026, 3, 1), tage) for tage in (10, 20, 30, 40, 100)]
    anfragen += [anfrage(date(2026, 12, 1), offen=True), anfrage(date(2025, 12, 20), 30), anfrage(date(2026, 2, 1))]

    stand = auswerten(anfragen, HEUTE)

    zahlen = stand["jahre"][2026]
    assert list(stand["jahre"]) == [2026]  # 2025 hat nur eine Anfrage
    assert [m["eingaenge"] for m in zahlen["monate"]] == [0, 1, 5, 0, 0, 0, 0, 0, 0, 0, 0, 1]
    assert (zahlen["eingaenge"], zahlen["beantwortet"], zahlen["offen"], zahlen["unbekannt"]) == (7, 5, 1, 1)
    # Die Antwort auf die Anfrage aus dem Vorjahr kam 2026 und zählt bei der Dauer mit
    assert zahlen["dauer"] == {"anzahl": 6, "median": 30, "p90": 100}
    assert stand["antworten_bekannt"] and (stand["offen"], stand["alter"][0]) == (1, ("bis 4 Wochen", 1))


def test_unter_der_mindestfallzahl_keine_seite_und_keine_dauer() -> None:
    vier = [anfrage(date(2026, 3, 1), 10) for _ in range(4)]
    assert auswerten(vier, HEUTE) == {}
    dauer = auswerten([*vier, anfrage(date(2026, 3, 1))], HEUTE)["jahre"][2026]["dauer"]
    assert dauer == {"anzahl": 4, "median": None, "p90": None}


def test_kleine_gremien_stehen_zusammen() -> None:
    anfragen = [anfrage(date(2026, 3, 1), 10, "Rat") for _ in range(6)]
    anfragen += [anfrage(date(2026, 3, 1), 10, "Kulturausschuss") for _ in range(2)]
    anfragen += [anfrage(date(2026, 3, 1), 10, "Sportausschuss"), anfrage(date(2026, 3, 1), gremium="")]

    zeilen = auswerten(anfragen, HEUTE)["jahre"][2026]["gremien"]

    assert [(z["name"], z["eingaenge"], z["anteil"]) for z in zeilen] == [
        ("Rat", 6, 100),
        ("Gremien mit weniger als 5 Anfragen (2)", 3, None),
        (anfragenzahlen.OHNE_GREMIUM, 1, None),
    ]


def test_ohne_erkennbare_antworten_nur_eingaenge() -> None:
    """Fast keine Antwort in den Daten heißt: Das System veröffentlicht sie nicht, nicht: Die Verwaltung schweigt."""
    anfragen = [anfrage(date(2026, 3, 1), 10) for _ in range(5)] + [anfrage(date(2026, 3, 1)) for _ in range(30)]
    assert not auswerten(anfragen, HEUTE)["antworten_bekannt"]


@pytest.mark.parametrize(
    ("angabe", "heute", "jahr"),
    [
        ("", date(2026, 12, 1), 2026),
        ("", date(2026, 2, 1), 2025),  # im ersten Quartal das volle Jahr davor
        ("2024", date(2026, 2, 1), 2024),
        ("1999", date(2026, 12, 1), 2026),
        ("²", date(2026, 12, 1), 2026),
    ],
)
def test_gewaehltes_jahr(angabe: str, heute: date, jahr: int) -> None:
    assert gewaehltes_jahr([2026, 2025, 2024], angabe, heute) == jahr


# =============================================================================
# Ableiten aus den Ratsdaten
# =============================================================================


def vorlage(body: OParlBody, name: str, art: str, datum: date, **angaben: Any) -> OParlPaper:
    return OParlPaper.objects.create(
        external_id=f"{BASIS}/papers/{uuid.uuid4()}", body=body, name=name, paper_type=art, date=datum, **angaben
    )


def beraten(body: OParlBody, paper: OParlPaper, gremium: str, tag: date, ergebnis: str = "") -> None:
    sitzung = OParlMeeting.objects.create(
        external_id=f"{BASIS}/meetings/{uuid.uuid4()}",
        body=body,
        name=gremium,
        start=timezone.make_aware(datetime(tag.year, tag.month, tag.day, 17)),
    )
    organisation, _ = OParlOrganization.objects.get_or_create(
        external_id=f"{BASIS}/organizations/{gremium}", defaults={"body": body, "name": gremium}
    )
    sitzung.organizations.add(organisation)
    punkt = OParlAgendaItem.objects.create(
        external_id=f"{BASIS}/agenda/{uuid.uuid4()}", meeting=sitzung, number="1", order=1, public=True, result=ergebnis
    )
    OParlConsultation.objects.create(
        external_id=f"{BASIS}/consultations/{uuid.uuid4()}",
        body=body,
        paper=paper,
        paper_external_id=paper.external_id,
        meeting_external_id=sitzung.external_id,
        agenda_item_external_id=punkt.external_id,
    )


def bestand(body: OParlBody) -> None:
    """Sechs Anfragen: beantwortet als Vorlage, Dokument und in drei Sitzungen, eine ohne Antwort; dazu Fremdes."""
    mit_vorlage = vorlage(body, "Radweg am Fluss", "Anfrage", date(JAHR, 2, 1))
    antwort = vorlage(body, "Radweg am Fluss", "Stellungnahme der Verwaltung", date(JAHR, 2, 11))
    mit_vorlage.raw_json = {"subordinatedPaper": [antwort.external_id]}
    mit_vorlage.save()
    beraten(body, mit_vorlage, "Bezirksvertretung Mitte", date(JAHR, 2, 20))
    mit_dokument = vorlage(body, "Spielplatz", "Große Anfrage", date(JAHR, 2, 1))
    OParlFile.objects.create(
        external_id=f"{BASIS}/files/{uuid.uuid4()}",
        body=body,
        paper=mit_dokument,
        name="Antwort der Verwaltung",
        file_date=timezone.make_aware(datetime(JAHR, 2, 21, 9)),
    )
    for tag in (11, 12, 13):
        in_sitzung = vorlage(body, f"Laterne {tag}", "Anfrage", date(JAHR, 2, 1))
        beraten(body, in_sitzung, "Bezirksvertretung Mitte", date(JAHR, 2, tag), "beantwortet")
    vorlage(body, "Ohne Antwort", "Anfrage", date(JAHR, 2, 1))
    zurueck = vorlage(body, "Zurück", "Anfrage", date(JAHR, 2, 1))
    beraten(body, zurueck, "Rat", date(JAHR, 2, 12), "zurückgezogen")
    vorlage(body, "Neubau", "Beschlussvorlage", date(JAHR, 2, 1))
    vorlage(body, "Hauptstraße 3", "Bauvoranfrage", date(JAHR, 2, 1))
    vorlage(body, "Gelöscht", "Anfrage", date(JAHR, 2, 1), deleted=True)


def seite(client: Client, body: OParlBody, **abfrage: Any) -> str:
    antwort = client.get(reverse("insight_core:insight:portal_inquiries", args=[body.slug]), abfrage)
    assert antwort.status_code == 200
    return " ".join(antwort.content.decode().split())


@pytest.mark.django_db
def test_leitet_aus_den_ratsdaten_ab(geo_body: OParlBody, django_assert_max_num_queries: Any) -> None:
    bestand(geo_body)

    with django_assert_max_num_queries(6):
        stand = anfragenzahlen.berechnen(geo_body)

    zahlen = stand["jahre"][JAHR]
    # Zurückgezogenes, Gelöschtes, Bauvoranfragen und andere Vorlagen zählen nicht
    assert (zahlen["eingaenge"], zahlen["beantwortet"]) == (6, 5)
    assert zahlen["dauer"] == {"anzahl": 5, "median": 11, "p90": 20}
    with django_assert_max_num_queries(0):
        assert anfragenzahlen.stand(geo_body) == stand


@pytest.mark.django_db
def test_seite_aus_den_ratsdaten(geo_body: OParlBody, client: Client) -> None:
    bestand(geo_body)

    html = seite(client, geo_body, jahr=JAHR)

    assert "Anfragen an die Verwaltung" in html and f"Eingänge {JAHR}: 6" in html
    assert "5 von 6" in html and "11 Tage" in html and "leitet sie aus dem Ratsinformationssystem ab" in html
    assert 'content="noindex, follow"' in html and 'content="noindex' not in seite(client, geo_body)


@pytest.mark.django_db
def test_ohne_anfragen_keine_seite_und_kein_verweis(geo_body: OParlBody, client: Client) -> None:
    assert client.get(reverse("insight_core:insight:portal_inquiries", args=[geo_body.slug])).status_code == 404
    assert anfragenzahlen.adresse(geo_body) == ""
    liste = client.get(reverse("insight_core:insight:portal_paper_list", args=[geo_body.slug])).content.decode()
    assert "anfragen-in-zahlen" not in liste


@pytest.mark.django_db
def test_verweise_auf_liste_anfrage_und_sitemap(geo_body: OParlBody, client: Client) -> None:
    bestand(geo_body)
    assert anfragenzahlen.adresse(geo_body) == ""  # vor dem ersten Lauf
    schedules.anfragen_zaehlen.call()
    adresse = anfragenzahlen.adresse(geo_body)

    assert adresse == reverse("insight_core:insight:portal_inquiries", args=[geo_body.slug])
    for ziel in (
        reverse("insight_core:insight:portal_paper_list", args=[geo_body.slug]),
        reverse("insight_core:insight:paper_detail", args=[OParlPaper.objects.get(name="Spielplatz").pk]),
    ):
        assert f'href="{adresse}"' in client.get(ziel).content.decode()
    andere = reverse("insight_core:insight:paper_detail", args=[OParlPaper.objects.get(name="Neubau").pk])
    assert "vorgang-anfragen" not in client.get(andere).content.decode()


# =============================================================================
# Zahlen der Verwaltung
# =============================================================================


@pytest.fixture
def mandant(geo_body: OParlBody) -> SessionTenant:
    mandant = SessionTenant.objects.create(
        name="Verwaltung",
        slug="verwaltung",
        oparl_body=geo_body,
        insight_publish=True,
        oparl_public_since=timezone.now(),
    )
    tiefbau, kultur = (
        SessionOrganization.objects.create(tenant=mandant, name=name, organization_type="department")
        for name in ("Tiefbauamt", "Kulturamt")
    )
    for nummer in range(7):
        antrag = SessionApplication.objects.create(
            tenant=mandant,
            title="Geheimer Betreff",
            application_type="inquiry" if nummer else "motion",
            submitter_name="Erika Mustermann",
            submitter_email="erika@example.org",
            lead_department=tiefbau if nummer < 6 else kultur,
        )
        SessionApplication.objects.filter(pk=antrag.pk).update(
            submitted_at=timezone.make_aware(datetime(JAHR, 3, 1, 12)),
            status="answered",
            completed_on=date(JAHR, 3, 11),
        )
    # Der letzte wurde zu einer nichtöffentlichen Vorlage
    SessionPaper.objects.create(tenant=mandant, name="Grundstück", is_public=False, source_application=antrag)
    return mandant


def _schalten(mandant: SessionTenant, **angaben: Any) -> None:
    SessionTenant.objects.filter(pk=mandant.pk).update(**angaben)


@pytest.mark.django_db
def test_verwaltung_entscheidet_ueber_die_seite(geo_body: OParlBody, mandant: SessionTenant, client: Client) -> None:
    """Ohne Schalter gibt es auch keine aus den Ratsdaten abgeleiteten Zahlen."""
    bestand(geo_body)
    ziel = reverse("insight_core:insight:portal_inquiries", args=[geo_body.slug])
    assert client.get(ziel).status_code == 404

    _schalten(mandant, processing_statistics_publish=True)
    schedules.anfragen_zaehlen.call()
    assert anfragenzahlen.adresse(geo_body) == ziel
    html = seite(client, geo_body, jahr=JAHR)
    assert "Aus dem Sitzungsdienst der Verwaltung" in html and f"Eingänge {JAHR}: 6" in html
    assert "Tiefbauamt" in html and "10 Tage" in html
    # Nichtöffentliches zählt nicht mit, Betreff und Personen stehen nie da
    assert "Kulturamt" not in html and "Geheimer Betreff" not in html and "Mustermann" not in html

    _schalten(mandant, processing_statistics_publish=False)
    assert client.get(ziel).status_code == 404  # sofort


@pytest.mark.django_db
def test_aemter_nur_wenn_einreichende_sie_sehen(geo_body: OParlBody, mandant: SessionTenant, client: Client) -> None:
    _schalten(mandant, processing_statistics_publish=True, processing_feedback="progress")
    assert "Tiefbauamt" not in seite(client, geo_body, jahr=JAHR)


@pytest.mark.django_db
def test_mandant_ohne_buergerportal_laesst_die_ableitung_stehen(geo_body: OParlBody, mandant: SessionTenant) -> None:
    from insight_core import portal

    _schalten(mandant, insight_publish=False)
    assert portal.antragszahlen_quelle(geo_body) == anfragenzahlen.RIS
    # Eigene Schnittstelle, Veröffentlichung beendet: keine Zahlen aus dem Archiv
    geo_body.source.sync_config = {"session_tenant": mandant.slug}
    geo_body.source.save()
    assert portal.antragszahlen_quelle(OParlBody.objects.get(pk=geo_body.pk)) == ""
