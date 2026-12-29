# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mobile Navigation in Variante C (Issue #783, Stufe 3): Leiste unten mit fünf Zielen (Start, Sitzungen, Vorgänge,
Karte, Mehr), Blatt „Mehr“ als modaler Dialog mit den übrigen Bereichen, Kommunenwechsel, Dunkelmodus und Konto,
Safe-Area unten. Die Seitenleiste bleibt dem Desktop vorbehalten.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from insight_core.models import OParlBody, OParlSource

pytestmark = pytest.mark.django_db


@pytest.fixture
def kommune(db: Any) -> OParlBody:
    source = OParlSource.objects.create(name="Test-RIS", url="https://ris.example.org/system")
    return OParlBody.objects.create(
        external_id="https://ris.example.org/body/1",
        source=source,
        name="Stadt Beispielstadt",
        display_name="Beispielstadt",
        slug="beispielstadt",
        last_sync=timezone.now(),
    )


@pytest.fixture
def besucher(client: Client, kommune: OParlBody) -> Client:
    client.get(reverse("insight_core:insight:set_body", args=[kommune.id]))
    return client


def _seite(client: Client, name: str) -> str:
    antwort = client.get(reverse(f"insight_core:insight:{name}"))
    assert antwort.status_code == 200
    return antwort.content.decode()


def _leiste(html: str) -> str:
    treffer = re.search(r'<nav aria-label="Hauptbereiche"[^>]*>(.*?)</nav>', html, re.S)
    assert treffer, "Leiste unten fehlt"
    return treffer.group(0)


def _blatt(html: str) -> str:
    start = html.index('<div id="insight-mehr"')
    ende = re.compile(r"</ul>\s*</div>\s*</div>").search(html, start)
    assert ende, "Ende des Blatts nicht gefunden"
    return html[start : ende.start()]


def test_fuenf_ziele_in_fester_folge(besucher: Client) -> None:
    leiste = _leiste(_seite(besucher, "paper_list"))
    beschriftungen = re.findall(r'<span class="max-w-full truncate">(.*?)</span>', leiste) + ["Mehr"]
    assert beschriftungen == ["Start", "Sitzungen", "Vorgänge", "Karte", "Mehr"]
    assert "lg:hidden fixed inset-x-0 bottom-0" in leiste
    assert "pb-[env(safe-area-inset-bottom)]" in leiste, "Safe-Area unten"


@pytest.mark.parametrize(
    ("seite", "ziel"), [("meeting_list", "Sitzungen"), ("paper_list", "Vorgänge"), ("map", "Karte")]
)
def test_aktives_ziel_mit_aria_current(besucher: Client, seite: str, ziel: str) -> None:
    leiste = _leiste(_seite(besucher, seite))
    aktiv = re.findall(
        r'<a href="[^"]*" aria-current="page".*?<span class="max-w-full truncate">(.*?)</span>', leiste, re.S
    )
    assert aktiv == [ziel]


@pytest.mark.parametrize("seite", ["organization_list", "person_list", "chat", "saved"])
def test_mehr_markiert_bereiche_im_blatt(besucher: Client, seite: str) -> None:
    html = _seite(besucher, seite)
    leiste = _leiste(html)
    assert 'aria-current="page"' not in leiste
    assert "enthält den aktuellen Bereich" in leiste
    assert 'aria-current="page"' in _blatt(html), "im Blatt ist der Bereich hervorgehoben"


def test_blatt_mehr_inhalt(besucher: Client) -> None:
    blatt = _blatt(_seite(besucher, "paper_list"))
    for eintrag in (
        "Beschlüsse",
        "Gremien",
        "Personen",
        "KI-Assistent",
        "Gespeichert",
        "Kommune wechseln",
        "Dunkler Modus",
        "Anmelden",
    ):
        assert eintrag in blatt, eintrag
    assert "Ratsfragen" not in blatt, "nur mit Inhalten; Beschlüsse stehen seit #1270 immer im Blatt"
    assert "pb-[max(1.25rem,env(safe-area-inset-bottom))]" in blatt
    assert 'aria-label="Schließen"' in blatt


@override_settings(INSIGHT_QUESTIONS_ENABLED=True, INSIGHT_SUBSCRIPTIONS_ENABLED=True)
def test_blatt_mit_ratsfragen_und_benachrichtigungen(besucher: Client) -> None:
    blatt = _blatt(_seite(besucher, "paper_list"))
    assert "Ratsfragen" in blatt and "Benachrichtigungen" in blatt


def test_kopfzeile_am_handy_ohne_menue(besucher: Client) -> None:
    html = _seite(besucher, "paper_list")
    kopf = html[html.index("<header") : html.index("</header>")]
    assert "Menü" not in kopf and "openMenu" not in kopf
    assert re.search(r'<button[^>]*data-kommune-wechseln[^>]*>\s*<span class="truncate">Beispielstadt</span>', kopf)
    assert 'aria-label="Suche"' in kopf


def test_inhalt_nicht_unter_der_leiste(besucher: Client) -> None:
    html = _seite(besucher, "paper_list")
    assert "pb-[calc(4rem+env(safe-area-inset-bottom))] lg:pb-0" in html


def test_viewport_fit_cover_fuer_die_safe_area(besucher: Client) -> None:
    """Ohne ``viewport-fit=cover`` liefert ``env(safe-area-inset-*)`` auf iOS überall 0."""
    html = _seite(besucher, "paper_list")
    (meta,) = re.findall(r'<meta name="viewport" content="([^"]*)">', html)
    assert {teil.strip() for teil in meta.split(",")} >= {"width=device-width", "viewport-fit=cover"}


def test_safe_area_seitlich_und_oben(besucher: Client) -> None:
    html = _seite(besucher, "paper_list")
    seitlich = "pl-[env(safe-area-inset-left)] pr-[env(safe-area-inset-right)]"
    # lg:pl-64 = 16rem, die Breite der Leiste
    rahmen = re.search(r'<div class="([^"]*lg:pl-64[^"]*)">', html)
    assert rahmen and seitlich in rahmen.group(1), "Kopfzeile, Inhalt und Fuß im Querformat neben der Aussparung"
    assert seitlich in _leiste(html)
    assert seitlich in _blatt(html)
    kopf = re.search(r"<header ([^>]*)>", html)
    assert kopf and "pt-[env(safe-area-inset-top)]" in kopf.group(1)
    assert "rand-sicher" in html, "Dokumentansicht mit Abstand zur Safe-Area"


@pytest.mark.parametrize(
    ("seite", "einstellungen"),
    [
        ("question_portal", {"INSIGHT_QUESTIONS_ENABLED": False}),
    ],
)
def test_mehr_nur_hervorgehoben_wenn_das_blatt_den_bereich_zeigt(
    besucher: Client, settings: Any, seite: str, einstellungen: dict[str, bool]
) -> None:
    for name, wert in einstellungen.items():
        setattr(settings, name, wert)
    antwort = besucher.get(reverse(f"insight_core:insight:{seite}"))
    assert antwort.status_code == 200
    leiste = _leiste(antwort.content.decode())
    assert "enthält den aktuellen Bereich" not in leiste, "der Eintrag fehlt im Blatt"
    assert "bg-primary-100" not in leiste


def test_mehr_hervorgehoben_auf_den_beschluessen(besucher: Client) -> None:
    # Beschlüsse stehen seit Issue #1270 immer im Blatt „Mehr“
    leiste = _leiste(_seite(besucher, "decision_list"))
    assert "enthält den aktuellen Bereich" in leiste


@override_settings(INSIGHT_QUESTIONS_ENABLED=True)
def test_mehr_hervorgehoben_bei_eingeschalteten_ratsfragen(besucher: Client) -> None:
    leiste = _leiste(_seite(besucher, "question_portal"))
    assert "enthält den aktuellen Bereich" in leiste


def test_bedingte_bereiche_im_blatt() -> None:
    from insight_core.navigation import menue

    alle, ohne_ratsfragen = menue(None), menue(None, ausgeblendet={"ratsfragen"})
    for bereich in ("gremien", "gespeichert", "beschluesse"):
        assert ohne_ratsfragen.im_blatt(bereich, benachrichtigungen=False), bereich
    assert not alle.im_blatt("vorgaenge", benachrichtigungen=True), "Leiste, nicht Blatt"
    assert alle.im_blatt("ratsfragen", benachrichtigungen=False)
    assert not ohne_ratsfragen.im_blatt("ratsfragen", benachrichtigungen=True)
    assert alle.im_blatt("benachrichtigungen", benachrichtigungen=True)
    assert not alle.im_blatt("benachrichtigungen", benachrichtigungen=False)


def test_leiste_behaelt_fuenf_ziele_wenn_ein_bereich_fehlt() -> None:
    from insight_core.navigation import menue

    ohne_karte = menue(None, ausgeblendet={"karte"})
    assert [ziel.name for ziel in ohne_karte.leiste] == ["Start", "Sitzungen", "Vorgänge", "Beschlüsse"]
    assert not ohne_karte.im_blatt("beschluesse", benachrichtigungen=False), "steht jetzt in der Leiste"


def test_kopfzeile_nennt_die_kommune_der_seite(besucher: Client, kommune: OParlBody) -> None:
    from insight_core.models import OParlPaper

    andere = OParlBody.objects.create(
        external_id="https://ris.example.org/body/2",
        source=kommune.source,
        name="Gemeinde Musterhausen",
        display_name="Musterhausen",
        logo="logos/musterhausen.png",
    )
    vorgang = OParlPaper.objects.create(external_id="https://ris.example.org/paper/9", body=andere, name="Radweg")
    antwort = besucher.get(reverse("insight_core:insight:paper_detail", args=[vorgang.pk]))
    kopf = antwort.content.decode()
    kopf = kopf[kopf.index("<header") : kopf.index("</header>")]
    knopf = re.search(r"<button[^>]*data-kommune-wechseln[^>]*>(.*?)</button>", kopf, re.S)
    assert knopf and '<span class="truncate">Musterhausen</span>' in knopf.group(1)
    assert "Beispielstadt" not in knopf.group(1), "nicht die gewählte Kommune aus der Sitzung"
    logo = re.search(r'<img [^>]*src="[^"]*musterhausen\.png"[^>]* class="([^"]*)">', knopf.group(1))
    assert logo and "hidden min-[390px]:block" in logo.group(1), "Logo erst ab 390 px"
