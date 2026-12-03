# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Auswertung der Antwortentwürfe (Issue #1488, Schritt 6): Themen und offene Punkte je Monat, ohne Bezug zu Personen.

Der Anbieter folgt einem Drehbuch (``SkriptAnbieter``); es geht kein Aufruf ins Netz.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, cast
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse

from apps.common.ki_anbieter import KiEndpunkt
from apps.work.ris import anfragen, auswertung, fragen
from apps.work.ris.models import AnfrageStatistik
from insight_ai.services import chat_service
from insight_ai.tests.anbieter import SkriptAnbieter, letztes_ergebnis, werkzeuge
from insight_ai.tests.musterstadt import JETZT, FakeSuche, Musterstadt, baue_musterstadt

pytestmark = pytest.mark.django_db

BERLIN = ZoneInfo("Europe/Berlin")
STACKIT = "https://api.openai-compat.model-serving.eu01.onstackit.cloud/v1"
ENDPUNKT = KiEndpunkt(
    anbieter="stackit",
    anzeigename="STACKIT AI Model Serving",
    verarbeitungsort="Rechenzentren in Deutschland (EU)",
    base_url=STACKIT,
    api_key="org-testschluessel-geheim",
    modell="eu-modell",
)
ANFRAGE = "Was wurde zum Radweg an der Musterstraße beschlossen, und was kostet er?"


@pytest.fixture(autouse=True)
def _freigabe(settings: Any) -> None:
    settings.KI_ERLAUBTE_HOSTS = [urlsplit(STACKIT).hostname]


@pytest.fixture
def stadt(org: Any, monkeypatch: pytest.MonkeyPatch) -> Musterstadt:
    monkeypatch.setattr("insight_core.services.search_service.get_search_service", lambda: FakeSuche())
    stadt = baue_musterstadt()
    org.body = stadt.body
    org.work_new_design = True
    org.ai_enabled = True
    org.save(update_fields=["body", "work_new_design", "ai_enabled"])
    return stadt


def anbieter(monkeypatch: pytest.MonkeyPatch, *schritte: Any) -> SkriptAnbieter:
    fake = SkriptAnbieter(list(schritte))
    monkeypatch.setattr(fragen, "endpunkt", lambda organization, stufe="mittel": ENDPUNKT)
    monkeypatch.setattr(chat_service, "OpenAIKompatiblerProvider", lambda endpunkt: fake)
    monkeypatch.setattr("django.utils.timezone.now", lambda: JETZT)
    return fake


def entwurf_mit_themen(messages: list[dict[str, Any]]) -> str:
    vorgang = letztes_ergebnis(messages)
    return (
        f"Die Verwaltung hat die [Vorlage {vorgang['az']}]({vorgang['link']}) eingebracht.\n\n"
        "OFFEN:\n"
        "- Zu den Kosten des Radwegs an der Musterstraße 12 liegt nichts vor.\n"
        "- Ob Herr Petersen einen Zuschuss bekommt, steht nicht in den Ratsdaten.\n\n"
        "THEMEN: Radverkehr, Herr Petersen, Musterstraße 12, radverkehr, Haushalt\n"
    )


def test_themen_ohne_personenbezug() -> None:
    ohne, themen = auswertung.themen_lesen("Brief.\n\nOFFEN: nichts\n\n**THEMEN:** Radverkehr, Schulbau\n")
    assert ohne == "Brief.\n\nOFFEN: nichts" and themen == ["Radverkehr", "Schulbau"]
    # Klein geschrieben und als Liste darunter: gehört dazu und verschwindet aus dem Brief
    ohne, themen = auswertung.themen_lesen("Brief.\n\nThemen:\n- Radverkehr\n- Haushalt\n\nOFFEN: nichts")
    assert "Themen" not in ohne and "OFFEN: nichts" in ohne and themen == ["Radverkehr", "Haushalt"]
    # „THEMEN:“ allein, die Themen in der Zeile darunter: gehören dazu, wenn sie nur Themen des Katalogs nennt
    ohne, themen = auswertung.themen_lesen("Brief.\n\nOFFEN: nichts\n\nTHEMEN:\nRadverkehr, Haushalt\n")
    assert ohne == "Brief.\n\nOFFEN: nichts" and themen == ["Radverkehr", "Haushalt"]
    ohne, themen = auswertung.themen_lesen("THEMEN:\n\nBitte prüfen Sie den Haushalt.")
    assert ohne == "Bitte prüfen Sie den Haushalt." and themen == []
    # Nur Themen aus dem Katalog: Namen (auch einzeln), Anreden, Straßen, Orte und Kontaktdaten fallen weg
    assert auswertung.themen_bereinigen(
        [
            "radverkehr",
            "Herr Petersen",
            "Petersen",
            "Musterstraße",
            "Münster",
            "Radverkehr",
            "nichts",
            "info@example.org",
            "**Haushalt.**",
            "Schule",
            "Kultur",
        ]
    ) == ["Radverkehr", "Haushalt", "Schule"]
    assert all(auswertung.themen_bereinigen([thema.upper()]) == [thema] for thema in auswertung.THEMEN_KATALOG)


def test_gewaehlter_monat_nur_wenn_gueltig() -> None:
    assert auswertung.monat_aus({"monat": "2026-11"}) == date(2026, 11, 1)
    for wert in ("", "2026-13", "x-1", "99999999999999999999-01", "2026"):
        assert auswertung.monat_aus({"monat": wert}) is None


def test_erfassen_je_monat_und_art_und_alte_zeilen_entfallen(org: Any) -> None:
    from apps.common.tests.factories import OrganizationFactory

    november = datetime(2026, 11, 20, 10, 0, tzinfo=BERLIN)
    # Zeilen von vor 13 Monaten, auch einer anderen Organisation: Jede Erfassung räumt sie weg
    andere = cast(Any, OrganizationFactory)(name="Fraktion B", slug="fraktion-b")
    for organisation in (org, andere):
        AnfrageStatistik.objects.create(organization=organisation, monat=date(2025, 10, 1), art="buerger", anzahl=1)
    auswertung.erfassen(org, "buerger", ["Radverkehr"], True, now=november)
    auswertung.erfassen(org, "buerger", ["Radverkehr", "Haushalt"], False, now=november)
    auswertung.erfassen(org, "presse", ["Haushalt"], True, now=november)

    zeile = AnfrageStatistik.objects.get(organization=org, monat=date(2026, 11, 1), art="buerger")
    assert (zeile.anzahl, zeile.mit_offenen_punkten) == (2, 1)
    assert zeile.zaehler("themen") == {"Radverkehr": 2, "Haushalt": 1}
    assert zeile.zaehler("themen_offen") == {"Radverkehr": 1}
    # Verschlüsselt gespeichert wie jeder Inhalt der Organisation (#1695)
    assert b"Radverkehr" not in bytes(zeile.themen_encrypted or b"")
    # Älter als 13 Monate: weg; die Zeilen kennen keine Person, keinen Zeitpunkt und keine Sätze
    assert not AnfrageStatistik.objects.filter(monat=date(2025, 10, 1)).exists()
    felder = {feld.name for feld in AnfrageStatistik._meta.get_fields()}
    assert felder == {
        "id",
        "organization",
        "monat",
        "art",
        "anzahl",
        "mit_offenen_punkten",
        "themen_encrypted",
        "themen_offen_encrypted",
    }

    uebersicht = auswertung.uebersicht(org, now=november)
    assert [(m.monat, m.buerger, m.presse, m.mit_offenen_punkten) for m in uebersicht.monate] == [
        (date(2026, 11, 1), 2, 1, 2)
    ]
    # Ein Schlagwort erst ab zwei Entwürfen
    assert dict(uebersicht.themen) == {"Radverkehr": 2, "Haushalt": 2}
    assert uebersicht.themen_offen == []

    # Eine Zeile, die sich nicht entschlüsseln lässt, nimmt der Seite nur ihre Schlagworte
    AnfrageStatistik.objects.filter(pk=zeile.pk).update(themen_encrypted=b"kaputt")
    kaputt = auswertung.uebersicht(org, now=november)
    assert [m.buerger for m in kaputt.monate] == [2] and dict(kaputt.themen) == {}


def test_entwurf_erfasst_themen_und_der_brief_bleibt_ohne(
    org: Any, stadt: Musterstadt, make_member: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    mitglied = make_member(org, ["ris.view"], email="auswertung@example.org")
    fake = anbieter(monkeypatch, werkzeuge(("vorgang", {"id": str(stadt.vorlage.pk)})), entwurf_mit_themen)

    entwurf = anfragen.entwerfen(org, mitglied, ANFRAGE, stadt.body, art="presse")

    assert "THEMEN" in fake.aufrufe[0]["messages"][0]["content"]
    assert "THEMEN" not in entwurf.text and "Haushalt" not in entwurf.text
    assert len(entwurf.offen) == 2
    [zeile] = AnfrageStatistik.objects.filter(organization=org)
    assert (zeile.art, zeile.anzahl, zeile.mit_offenen_punkten) == ("presse", 1, 1)
    assert zeile.zaehler("themen") == zeile.zaehler("themen_offen") == {"Radverkehr": 1, "Haushalt": 1}


def test_seite_der_auswertung(org: Any, stadt: Musterstadt, make_member: Any, client_for: Any) -> None:
    auswertung.erfassen(org, "buerger", ["Radverkehr"], True)
    auswertung.erfassen(org, "buerger", ["Radverkehr", "Schule"], True)
    mitglied = make_member(org, ["ris.view"], email="seite@example.org")
    adresse = reverse("work:ris_anfrage_auswertung", kwargs={"org_slug": org.slug})

    html = client_for(mitglied.user).get(adresse).content.decode()
    assert 'data-testid="auswertung-monate"' in html
    offen = html[html.index('data-testid="auswertung-offen"') :]
    assert "Radverkehr" in offen and "Schule" not in html  # Schule nur einmal: nicht gezeigt
    # Monat ohne Einträge: keine Schlagworte, die Tabelle bleibt
    leer = client_for(mitglied.user).get(adresse, {"monat": "2020-01"}).content.decode()
    assert "Noch kein Schlagwort aus mindestens zwei Entwürfen." in leer
    # Weg von „Anfrage beantworten“ und zurück
    anfrage = client_for(mitglied.user).get(reverse("work:ris_anfrage", kwargs={"org_slug": org.slug})).content.decode()
    assert f'href="{adresse}"' in anfrage

    ohne = make_member(org, ["dashboard.view"], email="ohne@example.org")
    assert client_for(ohne.user).get(adresse).status_code == 403
