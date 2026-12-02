# SPDX-License-Identifier: AGPL-3.0-or-later
"""
KI-Credits und Modellstufen in Work (Issue #1641): Umrechnung, Reihenfolge Monatskontingent vor Guthaben,
Berichtigung nach dem Aufruf, eigener Schlüssel ohne Credits, Aufladen (je Referenz einmal), Provisioning-API v2 und
die Seite Einstellungen › Organisation › KI-Credits. HTTP zum Anbieter läuft nur über ``httpx.MockTransport``.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from apps.common.ki_anbieter import Preis, Stufe, endpunkt_fuer_work
from apps.common.models import AISettings
from apps.tenants.models import Organization, PartyGroup
from apps.work.motions import ki_credits
from apps.work.motions.models import KiGuthabenBuchung, KiGuthabenkonto, OrganizationAITokenUsage
from apps.work.motions.services import MotionAIService
from apps.work.motions.views import bereitstellung
from insight_core.models import OParlBody, OParlSource

pytestmark = pytest.mark.django_db

STACKIT = "https://api.openai-compat.model-serving.eu01.onstackit.cloud/v1"
KEY = "test-provisioning-v2-schluessel"


@pytest.fixture(autouse=True)
def _plattform(settings: Any) -> None:
    """Plattform-Endpunkt mit drei Stufen; 1.000 Credits sind 1 EUR wert, damit die Zahlen glatt bleiben."""
    settings.KI_ERLAUBTE_HOSTS = [urlsplit(STACKIT).hostname]
    cache.delete(AISettings.CACHE_KEY)
    ki = AISettings.get_settings()
    ki.provider = "stackit"
    ki.enabled = True
    ki.model_name = "modell-work"
    ki.modell_hoch = "modell-gross"
    ki.modell_mittel = ""
    ki.modell_niedrig = "modell-klein"
    ki.preis_hoch_eingabe, ki.preis_hoch_ausgabe = Decimal("2"), Decimal("6")
    ki.preis_mittel_eingabe, ki.preis_mittel_ausgabe = Decimal("1"), Decimal("2")
    ki.preis_niedrig_eingabe, ki.preis_niedrig_ausgabe = Decimal("0.1"), Decimal("0.5")
    ki.ki_credits_monat = 1000
    ki.ki_credit_wert = Decimal("1")
    ki.set_api_key("work-testschluessel-geheim-0123456789")
    ki.save()


@pytest.fixture
def mitglied(org: Organization, make_member: Any) -> Any:
    org.ai_enabled = True
    org.save(update_fields=["ai_enabled"])
    return make_member(org, ["motions.view", "organization.view"], email="ki-credits@example.org")


def _anbieter(eingabe: int, ausgabe: int) -> tuple[httpx.MockTransport, list[dict[str, Any]]]:
    """Ersatz für den Anbieter mit getrenntem Verbrauch; liefert die gesendeten Nutzlasten."""
    nutzlasten: list[dict[str, Any]] = []

    def antwort(request: httpx.Request) -> httpx.Response:
        nutzlasten.append(json.loads(request.content))
        usage = {"prompt_tokens": eingabe, "completion_tokens": ausgabe, "total_tokens": eingabe + ausgabe}
        return httpx.Response(200, json={"choices": [{"message": {"content": "Kurzer Titel"}}], "usage": usage})

    return httpx.MockTransport(antwort), nutzlasten


def _monat(org: Organization) -> OrganizationAITokenUsage | None:
    return OrganizationAITokenUsage.objects.filter(
        organization=org, period_type=OrganizationAITokenUsage.PERIOD_MONTH
    ).first()


# ---------------------------------------------------------------------------
# Umrechnung und Stufen
# ---------------------------------------------------------------------------


def test_credits_aus_token_und_preis() -> None:
    # 1 Mio. Eingabe zu 1 EUR und 0,5 Mio. Ausgabe zu 2 EUR: 2 EUR, also 2.000 Credits zu 1 EUR je 1.000
    assert ki_credits.credits_fuer(Preis(Decimal(1), Decimal(2)), eingabe=1_000_000, ausgabe=500_000) == 2000
    assert ki_credits.credits_fuer(None, eingabe=1_000_000, ausgabe=1_000_000) == 0
    # Aufgerundet auf Tausendstel, nie zu wenig
    assert ki_credits.credits_fuer(Preis(Decimal(1), Decimal(1)), eingabe=1, ausgabe=0) == Decimal("0.001")
    assert ki_credits.aufteilen(9000) == (8000, 1000)


def test_stufen_waehlen_modell_und_preis(org: Organization) -> None:
    org.ai_enabled = True
    hoch = endpunkt_fuer_work(org, Stufe.HOCH)
    mittel = endpunkt_fuer_work(org, Stufe.MITTEL)
    niedrig = endpunkt_fuer_work(org, Stufe.NIEDRIG)
    assert hoch is not None and mittel is not None and niedrig is not None
    assert (hoch.modell, hoch.preis) == ("modell-gross", Preis(Decimal(2), Decimal(6)))
    # Leeres Modell der Stufe: das Modell für Work, mit dem Preis der Stufe
    assert (mittel.modell, mittel.preis) == ("modell-work", Preis(Decimal(1), Decimal(2)))
    assert (niedrig.modell, niedrig.stufe) == ("modell-klein", "niedrig")


def test_eigener_schluessel_kostet_keine_credits(org: Organization, mitglied: Any) -> None:
    org.ai_provider = "stackit"
    org.ai_model = "eigenes-modell"
    org.set_ai_api_key("eigener-schluessel-0123456789abcdef")
    org.save()
    endpunkt = endpunkt_fuer_work(org, Stufe.HOCH)
    assert endpunkt is not None and endpunkt.modell == "eigenes-modell" and endpunkt.preis is None

    transport, _ = _anbieter(100_000, 10_000)
    antwort = MotionAIService(organization=org, user_id=mitglied.user_id, transport=transport).generate_title("Radweg")

    assert antwort.success
    zeile = _monat(org)
    assert zeile is not None and zeile.tokens_used == 110_000 and zeile.credits_frei == 0
    assert MotionAIService(organization=org).get_quota_status()["limit"] is None


# ---------------------------------------------------------------------------
# Verbrauch im Dienst
# ---------------------------------------------------------------------------


def test_aufruf_bucht_echte_credits_mit_dem_modell_der_stufe(org: Organization, mitglied: Any) -> None:
    transport, nutzlasten = _anbieter(200_000, 20_000)
    dienst = MotionAIService(organization=org, user_id=mitglied.user_id, transport=transport)

    antwort = dienst.generate_title("Antrag zum Radweg an der Hauptstraße")

    assert antwort.success and nutzlasten[0]["model"] == "modell-klein"
    # 0,2 Mio. × 0,1 + 0,02 Mio. × 0,5 = 0,03 EUR = 30 Credits
    zeile = _monat(org)
    assert zeile is not None and zeile.credits_frei == Decimal(30) and zeile.credits_guthaben == 0
    assert dienst.get_quota_status() == {"limit": 1000, "used": 30, "remaining": 970, "monat": 1000, "guthaben": 0}

    dienst.expand_bullet_points("- Radweg\n- Beleuchtung")
    assert nutzlasten[1]["model"] == "modell-gross"


def test_erst_der_monat_dann_das_guthaben_dann_schluss(org: Organization, mitglied: Any) -> None:
    org.ki_credits_monat = 20
    org.save(update_fields=["ki_credits_monat"])
    ki_credits.aufladen(org, credits=15, referenz="RE-1")
    transport, nutzlasten = _anbieter(200_000, 20_000)  # 30 Credits auf niedriger Stufe
    dienst = MotionAIService(organization=org, user_id=mitglied.user_id, transport=transport)

    assert dienst.generate_title("Radweg").success
    aktuell = ki_credits.stand(org)
    assert (aktuell.monat_verbraucht, aktuell.guthaben, aktuell.aus_guthaben_verbraucht) == (
        Decimal(20),
        Decimal(5),
        Decimal(10),
    )

    # 5 Credits übrig, die Schätzung des nächsten Aufrufs passt nicht: kein Aufruf beim Anbieter
    ki_credits.aufladen(org, credits=Decimal("-5"), referenz="KO-1", art="korrektur")
    abgelehnt = dienst.generate_title("Radweg")
    assert abgelehnt.error == ki_credits.AUFGEBRAUCHT and len(nutzlasten) == 1


def test_belegung_vorab_und_rueckgabe_ans_guthaben(org: Organization) -> None:
    org.ki_credits_monat = 10
    ki_credits.aufladen(org, credits=100, referenz="RE-2")

    belegung = ki_credits.reservieren(org, Decimal(50))
    assert belegung is not None and (belegung.aus_frei, belegung.aus_guthaben) == (Decimal(10), Decimal(40))
    assert ki_credits.reservieren(org, Decimal(61)) is None

    # Weniger verbraucht als geschätzt: zuerst zurück ins Guthaben
    neu = ki_credits.berichtigen(org, belegung, Decimal(12))
    assert (neu.aus_frei, neu.aus_guthaben) == (Decimal(10), Decimal(2))
    assert ki_credits.stand(org).guthaben == 98

    # Mehr verbraucht, als da ist: der Rest zählt als Überzug des Monats, das Guthaben wird nie negativ
    ki_credits.berichtigen(org, neu, Decimal(500))
    aktuell = ki_credits.stand(org)
    # 500 verbraucht: 10 aus dem Monat, 100 aus dem Guthaben (2 + 98), 390 Überzug auf den Monat
    assert aktuell.guthaben == 0 and aktuell.monat_verbraucht == 400 and ki_credits.ueberzogen(org)


def test_gescheiterter_aufruf_gibt_credits_zurueck(org: Organization, mitglied: Any) -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(500, json={"error": "weg"}))
    antwort = MotionAIService(organization=org, user_id=mitglied.user_id, transport=transport).generate_title("Radweg")

    assert not antwort.success
    assert ki_credits.stand(org).monat_verbraucht == 0


# ---------------------------------------------------------------------------
# Aufladen
# ---------------------------------------------------------------------------


def test_aufladen_je_referenz_einmal_und_nie_negativ(org: Organization) -> None:
    buchung, neu = ki_credits.aufladen(org, credits=10_000, referenz="RE-2026-0001", notiz="Paket S")
    wieder, nochmal = ki_credits.aufladen(org, credits=10_000, referenz="RE-2026-0001")

    assert neu and not nochmal and wieder.pk == buchung.pk
    assert KiGuthabenkonto.objects.get(organization=org).stand == 10_000
    with pytest.raises(ki_credits.AufladungError):
        ki_credits.aufladen(org, credits=0, referenz="RE-0")
    with pytest.raises(ki_credits.AufladungError):
        ki_credits.aufladen(org, credits=-1, referenz="RE-negativ")
    with pytest.raises(ki_credits.AufladungError):
        ki_credits.aufladen(org, credits=-10_001, referenz="KO-zu-viel", art="korrektur")
    assert KiGuthabenBuchung.objects.filter(organization=org).count() == 1


# ---------------------------------------------------------------------------
# Provisioning-API v2
# ---------------------------------------------------------------------------


@pytest.fixture
def api(settings: Any, org: Organization) -> Client:
    settings.PROVISIONING_V2_API_KEY = KEY
    settings.PROVISIONING_V2_ALLOWED_NETWORKS = []
    org.provisioning_ref = "BS-00001"
    org.save(update_fields=["provisioning_ref"])
    return Client(HTTP_AUTHORIZATION=f"Bearer {KEY}")


def _gutschreiben(api: Client, ref: str, daten: Any) -> Any:
    return api.post(
        f"/api/provisioning/v2/work/{ref}/ai-credits", data=json.dumps(daten), content_type="application/json"
    )


def test_api_schreibt_guthaben_gut_und_wiederholt_ohne_doppelte_buchung(api: Client, org: Organization) -> None:
    erste = _gutschreiben(api, "BS-00001", {"credits": 10000, "reference": "RE-2026-0042", "note": "Paket S"})
    wieder = _gutschreiben(api, "BS-00001", {"credits": 10000, "reference": "RE-2026-0042"})
    anders = _gutschreiben(api, "BS-00001", {"credits": 5000, "reference": "RE-2026-0042"})

    assert erste.status_code == 201 and erste.json()["created"] is True
    assert erste.json()["ai_credits"]["balance"] == 10000 and erste.json()["balance_after"] == 10000
    assert wieder.status_code == 200 and wieder.json()["created"] is False
    assert anders.status_code == 409 and anders.json()["error"] == "reference_conflict"
    assert KiGuthabenkonto.objects.get(organization=org).stand == 10000

    zustand = api.get("/api/provisioning/v2/work/BS-00001/ai-credits").json()
    assert zustand["ai_credits"] == {"month": 1000, "month_used": 0, "month_remaining": 1000, "balance": 10000}
    assert zustand["ai_monthly_credits"] is None and zustand["ref"] == "BS-00001"
    # Der Ist-Zustand der Plattform nennt nur die freien Credits je Monat, den Stand führt Work
    ist = api.get("/api/provisioning/v2/work/BS-00001").json()
    assert ist["ai_monthly_credits"] is None and "ai_credits" not in ist


def test_api_prueft_eingaben(api: Client) -> None:
    assert _gutschreiben(api, "BS-unbekannt", {"credits": 1, "reference": "R"}).status_code == 404
    assert api.get("/api/provisioning/v2/work/BS-unbekannt/ai-credits").status_code == 404
    kaputt = api.post("/api/provisioning/v2/work/BS-00001/ai-credits", data="{", content_type="application/json")
    assert kaputt.status_code == 400 and kaputt.json()["error"] == "invalid_json"
    falsch = _gutschreiben(api, "BS-00001", {"credits": "10", "reference": "", "rabatt": 3})
    assert falsch.status_code == 400
    assert set(falsch.json()["fields"]) == {"credits", "reference", "rabatt"}
    assert _gutschreiben(api, "BS-00001", {"credits": 0, "reference": "R"}).status_code == 400
    ohne_schluessel = Client().post(
        "/api/provisioning/v2/work/BS-00001/ai-credits", data="{}", content_type="application/json"
    )
    assert ohne_schluessel.status_code == 401


def test_api_gibt_keinen_ausnahmetext_aus(api: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    def ablehnen(*args: Any, **kwargs: Any) -> Any:
        raise ki_credits.AufladungError("interner Grund")

    monkeypatch.setattr(ki_credits, "aufladen", ablehnen)
    antwort = _gutschreiben(api, "BS-00001", {"credits": 10, "reference": "RE-1"})

    assert antwort.status_code == 400
    assert antwort.json()["fields"] == {"credits": bereitstellung.AUFLADUNG_ABGELEHNT}
    assert "interner Grund" not in antwort.content.decode()


def test_api_setzt_freie_credits_je_monat(api: Client, org: Organization) -> None:
    # Aktive Organisationen brauchen Kommune und Partei (Organization.clean)
    quelle = OParlSource.objects.create(name="Test-RIS", url="https://ris.example.org/system")
    org.body = OParlBody.objects.create(
        external_id="https://ris.example.org/body/1", source=quelle, name="Stadt 1", ags="01234567"
    )
    org.party_group = PartyGroup.objects.create(name="Beispielpartei", slug="beispielpartei")
    org.save(update_fields=["body", "party_group"])
    antwort = api.put(
        "/api/provisioning/v2/work/BS-00001",
        data=json.dumps({"ai_monthly_credits": 25000}),
        content_type="application/json",
    )
    assert antwort.status_code == 200 and antwort.json()["ai_monthly_credits"] == 25000
    org.refresh_from_db()
    assert org.ki_credits_monat == 25000
    assert api.get("/api/provisioning/v2/work/BS-00001/ai-credits").json()["ai_credits"]["month"] == 25000


# ---------------------------------------------------------------------------
# Einstellungen › Organisation › KI-Credits
# ---------------------------------------------------------------------------


def test_seite_zeigt_stand_und_nachkaufen(org: Organization, mitglied: Any, client_for: Any, settings: Any) -> None:
    org.work_new_design = True
    org.provisioning_ref = "BS-00001"
    org.save(update_fields=["work_new_design", "provisioning_ref"])
    ki_credits.aufladen(org, credits=2500, referenz="RE-7")
    adresse = reverse("work:organization_ki_credits", kwargs={"org_slug": org.slug})
    client = client_for(mitglied.user)

    settings.KI_CREDITS_KAUFEN_URL = ""
    ohne = client.get(adresse).content.decode()
    assert "Credits nachkaufen" not in ohne and 'data-testid="ki-credits-guthaben">2.500 Credits' in ohne

    settings.KI_CREDITS_KAUFEN_URL = "https://kunden.example.org/kunden/ki-credits"
    mit = client.get(adresse).content.decode()
    assert "https://kunden.example.org/kunden/ki-credits?organisation=BS-00001" in mit
    assert 'data-testid="ki-credits-rest">1.000 Credits' in mit

    org.work_new_design = False
    org.save(update_fields=["work_new_design"])
    bisher = client.get(adresse)
    assert bisher.status_code == 200 and "Credits nachkaufen" in bisher.content.decode()
