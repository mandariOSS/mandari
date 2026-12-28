# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zentrale KI-Konfiguration mit Positivliste erlaubter Hosts (Issue #950, Nebius-Vorlage #1046).

- ``pruefe_basis_url`` lässt nur ``https``-Adressen mit Host aus ``KI_ERLAUBTE_HOSTS`` zu: exakter Vergleich,
  keine Tricks über Suffix, Präfix, Zugangsdaten in der Adresse oder anderen Port.
- ``KI_ERLAUBTE_HOSTS`` ist die ganze Liste; leer ist nichts erlaubt (kein Standard, auch nicht über eine Vorlage).
  Die Tests geben den Beispiel-Host ausdrücklich frei (Fixture ``_freigabe``).
- ``endpunkt_fuer_work``/``endpunkt_fuer_insight`` lösen aus den Einstellungen auf, prüfen jede Adresse bei
  jedem Aufruf und lesen nie einen Schlüssel aus der Umgebung.
- ``KiEndpunkt`` nennt den Schlüssel weder in ``repr`` noch in ``str``.
- Eine Vorlage gilt nur für ihren Host (Pfad darf abweichen), auch bei Werten direkt aus der Datenbank.
- Die Einwilligungskennung ändert sich mit Anbieter, Host, Anzeigename und Verarbeitungsort.
- Die Antwortlänge geht an Hosts, die ``max_tokens`` nicht beachten, zusätzlich als ``max_completion_tokens``.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import override_settings
from mandari_dokumente import ki_hosts

from apps.common import ki_anbieter
from apps.common.ki_anbieter import (
    ANBIETER_VORLAGEN,
    LAENGENLIMIT_AUSGABE,
    LAENGENLIMIT_KONTEXT,
    KiEndpunkt,
    KiHinweis,
    Stufe,
    endpunkt_fuer_insight,
    endpunkt_fuer_work,
    laengenlimit_hinweis,
    pruefe_basis_url,
)
from apps.common.models import AISettings

STACKIT = "https://api.openai-compat.model-serving.eu01.onstackit.cloud/v1"
IONOS_HOST = "openai.inference.de-txl.ionos.com"
IONOS = f"https://{IONOS_HOST}/v1"
STACKIT_HOST = "api.openai-compat.model-serving.eu01.onstackit.cloud"
SCHLUESSEL = "ki-testschluessel-geheim-0123456789"

ABGELEHNT = [
    pytest.param("http://api.openai-compat.model-serving.eu01.onstackit.cloud/v1", id="http"),
    pytest.param("https://api.tokenfactory.nebius.com/v1/", id="nebius"),
    pytest.param("https://api.anthropic.com/v1/", id="anthropic"),
    pytest.param("https://api.openai.com/v1/", id="openai"),
    pytest.param("https://api.mistral.ai/v1/", id="mistral"),
    pytest.param("https://oai.endpoints.kepler.ai.cloud.ovh.net/v1", id="ovh"),
    pytest.param("https://api.openai-compat.model-serving.eu01.onstackit.cloud.example.com/v1", id="suffix"),
    pytest.param("https://evil.api.openai-compat.model-serving.eu01.onstackit.cloud/v1", id="praefix"),
    pytest.param("https://api.openai-compat.model-serving.eu01.onstackit.cloud@evil.example/v1", id="userinfo"),
    pytest.param("https://api.openai-compat.model-serving.eu01.onstackit.cloud:8443/v1", id="port-8443"),
    pytest.param("https://api.openai-compat.model-serving.eu01.onstackit.cloud\\@evil.example/v1", id="backslash"),
    pytest.param("https://api.openai-compat.model-serving.eu01.onstackit.cloud /v1", id="leerraum"),
    pytest.param("", id="leer"),
]


@pytest.fixture(autouse=True)
def _frischer_cache() -> None:
    cache.delete(AISettings.CACHE_KEY)


@pytest.fixture(autouse=True)
def _freigabe() -> Iterator[None]:
    """Die Positivliste hat keinen Standard: Die Tests geben den Beispiel-Host ausdrücklich frei."""
    with override_settings(KI_ERLAUBTE_HOSTS=[STACKIT_HOST]):
        yield


def _ki(**werte: Any) -> AISettings:
    """KI-Einstellungen mit Schlüssel speichern (Standard: STACKIT, Work und Bürgerportal an)."""
    ki = AISettings.get_settings()
    felder = {"provider": "stackit", "enabled": True, "insight_enabled": True, "model_name": "modell-a", **werte}
    for name, wert in felder.items():
        setattr(ki, name, wert)
    ki.set_api_key(SCHLUESSEL)
    ki.save()
    return ki


# =============================================================================
# Positivliste
# =============================================================================


class TestPositivliste:
    def test_stackit_ist_erlaubt(self) -> None:
        assert pruefe_basis_url(STACKIT) == STACKIT
        assert pruefe_basis_url(STACKIT + "/") == STACKIT

    def test_port_443_und_schreibweise(self) -> None:
        url = "HTTPS://API.OPENAI-COMPAT.MODEL-SERVING.EU01.ONSTACKIT.CLOUD.:443/v1"
        assert pruefe_basis_url(url) == STACKIT

    @pytest.mark.parametrize("url", ABGELEHNT)
    def test_abgelehnt(self, url: str) -> None:
        with pytest.raises(ValidationError):
            pruefe_basis_url(url)
        assert not ki_hosts.ist_erlaubter_host(url, (STACKIT_HOST,))

    def test_hinweis_nennt_die_positivliste(self) -> None:
        with pytest.raises(ValidationError) as fehler:
            pruefe_basis_url("https://api.openai.com/v1/")
        assert "nicht freigegebener Endpunkt (KI_ERLAUBTE_HOSTS)" in str(fehler.value)

    def test_abfrage_und_fragment_abgelehnt(self) -> None:
        for url in (STACKIT + "?x=1", STACKIT + "#teil"):
            with pytest.raises(ValidationError):
                pruefe_basis_url(url)

    @override_settings(KI_ERLAUBTE_HOSTS=[IONOS_HOST])
    def test_umgebung_ersetzt_den_standard(self) -> None:
        assert pruefe_basis_url(IONOS) == IONOS
        with pytest.raises(ValidationError):
            pruefe_basis_url(STACKIT)
        assert ki_anbieter.vorlage_nutzbar("ionos") and not ki_anbieter.vorlage_nutzbar("stackit")

    @pytest.mark.parametrize("leer", [[], (), "", None])
    def test_leer_ist_nichts_erlaubt(self, leer: Any) -> None:
        """Kein Standard (fail-closed): Ohne Freigabe ist jeder Host gesperrt, auch der jeder Vorlage."""
        with override_settings(KI_ERLAUBTE_HOSTS=leer):
            assert ki_anbieter.erlaubte_hosts() == ()
            with pytest.raises(ValidationError):
                pruefe_basis_url(STACKIT)
            for anbieter, vorlage in ANBIETER_VORLAGEN.items():
                assert ki_anbieter.vorlage_nutzbar(anbieter) is (anbieter == "eigener"), anbieter
                if vorlage.basis_url:
                    with pytest.raises(ValidationError):
                        pruefe_basis_url(vorlage.basis_url)

    def test_standard_der_bibliothek_ist_leer(self) -> None:
        assert ki_hosts.STANDARD_ERLAUBTE_HOSTS == ()

    def test_aus_der_umgebungsvariable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("KI_ERLAUBTE_HOSTS", f" {IONOS_HOST.upper()}. , ,api.scaleway.ai")
        assert ki_hosts.erlaubte_hosts_aus_umgebung() == (IONOS_HOST, "api.scaleway.ai")
        monkeypatch.setenv("KI_ERLAUBTE_HOSTS", " , ")
        assert ki_hosts.erlaubte_hosts_aus_umgebung() == ()
        monkeypatch.delenv("KI_ERLAUBTE_HOSTS")
        assert ki_hosts.erlaubte_hosts_aus_umgebung() == ()
        assert ki_hosts.erlaubte_hosts_aus_umgebung("") == ()

    def test_vorlagen(self) -> None:
        """Nebius ist seit #1046 wieder eine Vorlage (ohne Freigabe); Anthropic, OpenAI und Mistral nicht."""
        assert set(ANBIETER_VORLAGEN) == {
            "hetzner",
            "stackit",
            "ionos",
            "scaleway",
            "ovh",
            "deutschlandgpt",
            "nebius",
            "eigener",
        }
        for vorlage in ANBIETER_VORLAGEN.values():
            assert "anthropic" not in vorlage.basis_url and "api.openai.com" not in vorlage.basis_url
            assert "mistral" not in vorlage.basis_url and "mistral" not in vorlage.anzeigename.lower()


class TestVorlagen:
    """Verarbeitungsort nur mit Beleg; die vorbereiteten Vorlagen sind ohne Freigabe ihres Hosts nicht nutzbar."""

    def test_verarbeitungsorte(self) -> None:
        orte = {anbieter: vorlage.verarbeitungsort for anbieter, vorlage in ANBIETER_VORLAGEN.items()}
        assert orte == {
            "hetzner": "Eigene Rechenzentren von Hetzner, Verarbeitung nur in der EU – laut Anbieter",
            "stackit": "Rechenzentren in Deutschland und Österreich (EU)",
            "ionos": "Rechenzentren in Deutschland (EU)",
            "scaleway": "Speicherung in Paris, Frankreich, Verarbeitung in Europa (EU) – laut Anbieter",
            "ovh": "Rechenzentrum Gravelines, Frankreich (EU) – Angabe des Anbieters",
            "deutschlandgpt": "Speicherung in Deutschland, Verarbeitung in der EU/im EWR – laut AVV des Anbieters",
            "nebius": (
                "je nach Modell innerhalb und außerhalb der EU, auch in den USA – laut "
                "Unterauftragsverarbeiterliste des Anbieters"
            ),
            "eigener": "",
        }

    @pytest.mark.parametrize(
        ("anbieter", "host", "basis"),
        [
            ("ovh", "oai.endpoints.kepler.ai.cloud.ovh.net", "https://oai.endpoints.kepler.ai.cloud.ovh.net/v1"),
            ("deutschlandgpt", "api.deutschlandgpt.de", "https://api.deutschlandgpt.de/v2"),
            ("nebius", "api.tokenfactory.nebius.com", "https://api.tokenfactory.nebius.com/v1"),
        ],
    )
    def test_vorbereitet_aber_nicht_freigegeben(self, anbieter: str, host: str, basis: str) -> None:
        assert ANBIETER_VORLAGEN[anbieter].basis_url == basis
        assert ki_anbieter.vorlage_nutzbar(anbieter) is False
        with override_settings(KI_ERLAUBTE_HOSTS=[host]):
            assert ki_anbieter.vorlage_nutzbar(anbieter) is True
            assert pruefe_basis_url(basis) == basis

    def test_hetzner_mit_stufen(self) -> None:
        """Hetzner: OpenAI-kompatibel, Modelle der drei Stufen mit Listenpreisen ohne Umsatzsteuer."""
        vorlage = ANBIETER_VORLAGEN["hetzner"]
        assert (vorlage.anzeigename, vorlage.vertragspartner) == ("Hetzner Inference API", "Hetzner Online GmbH")
        assert vorlage.basis_url == "https://inference.hetzner.com/v1"
        assert vorlage.auch_max_completion_tokens is False
        stufen = {s.stufe: (s.modell, s.preis.eingabe, s.preis.ausgabe) for s in vorlage.stufen}
        assert stufen == {
            Stufe.HOCH: ("zai-org/GLM-5.3", Decimal("0.63"), Decimal("2.52")),
            Stufe.MITTEL: ("zai-org/GLM-5.3-Flash", Decimal("0.10"), Decimal("0.40")),
            Stufe.NIEDRIG: ("Aleph-Alpha/Kolibri-1", Decimal("0.07"), Decimal("0.28")),
        }
        assert ki_anbieter.vorlage_nutzbar("hetzner") is False
        with override_settings(KI_ERLAUBTE_HOSTS=["inference.hetzner.com"]):
            assert ki_anbieter.vorlage_nutzbar("hetzner") is True

    def test_stufen_nur_mit_vollstaendigen_vorschlaegen(self) -> None:
        """Eine Vorlage schlägt alle drei Stufen vor oder keine; Preise nie negativ."""
        for anbieter, vorlage in ANBIETER_VORLAGEN.items():
            if not vorlage.stufen:
                continue
            assert sorted(s.stufe for s in vorlage.stufen) == sorted(Stufe), anbieter
            for vorschlag in vorlage.stufen:
                assert vorschlag.modell.strip() == vorschlag.modell and vorschlag.modell, anbieter
                assert vorschlag.preis.eingabe >= 0 and vorschlag.preis.ausgabe >= 0, anbieter
        # Die Standardpreise der KI-Einstellungen sind die Listenpreise der Scaleway-Vorlage
        for vorschlag in ANBIETER_VORLAGEN["scaleway"].stufen:
            stufe = vorschlag.stufe.value
            standard = AISettings()
            assert getattr(standard, f"preis_{stufe}_eingabe") == vorschlag.preis.eingabe
            assert getattr(standard, f"preis_{stufe}_ausgabe") == vorschlag.preis.ausgabe

    def test_anzeigenamen(self) -> None:
        assert ANBIETER_VORLAGEN["ovh"].anzeigename == "OVHcloud AI Endpoints"
        assert ANBIETER_VORLAGEN["deutschlandgpt"].anzeigename == "DeutschlandGPT Platform API"
        assert ANBIETER_VORLAGEN["nebius"].anzeigename == "Nebius Token Factory"

    def test_nebius_behauptet_keine_eu(self) -> None:
        """
        Unterauftragsverarbeiter der Token Factory verarbeiten auch in den USA (Issue #1046). Die Einwilligung im
        KI-Assistenten setzt den Ort hinter „Ihre Fragen werden dorthin übermittelt und verarbeitet:“.
        """
        ort = ANBIETER_VORLAGEN["nebius"].verarbeitungsort
        assert "USA" in ort and "außerhalb der EU" in ort
        assert "(EU)" not in ort and "nur in der EU" not in ort
        assert ort[0].islower(), "steht in der Einwilligung nach einem Doppelpunkt mitten im Satz"

    def test_orte_passen_ins_feld(self) -> None:
        """Jeder Verarbeitungsort einer Vorlage ließe sich ins Feld „Verarbeitungsort“ übernehmen."""
        laenge = AISettings._meta.get_field("verarbeitungsort").max_length
        assert laenge is not None
        for anbieter, vorlage in ANBIETER_VORLAGEN.items():
            assert len(vorlage.verarbeitungsort) <= laenge, anbieter

    def test_auswahl_als_aufruf(self) -> None:
        """Neue Vorlagen brauchen keine Migration: Die Modellfelder bekommen die Auswahl als Aufruf."""
        from apps.tenants.models import Organization

        _name, _pfad, _args, plattform = AISettings._meta.get_field("provider").deconstruct()
        _name, _pfad, _args, organisation = Organization._meta.get_field("ai_provider").deconstruct()
        assert plattform["choices"] is ki_anbieter.auswahl_ki_einstellungen
        assert organisation["choices"] is ki_anbieter.auswahl_organisation
        assert ("nebius", "Nebius Token Factory") in ki_anbieter.auswahl_ki_einstellungen()
        assert ki_anbieter.auswahl_ki_einstellungen()[0] == ("", "Nicht eingerichtet (KI aus)")
        assert ki_anbieter.auswahl_organisation()[0] == ("", "Plattform-Einstellung")

    def test_max_completion_tokens_nur_fuer_deutschlandgpt(self) -> None:
        mit = {anbieter for anbieter, vorlage in ANBIETER_VORLAGEN.items() if vorlage.auch_max_completion_tokens}
        assert mit == {"deutschlandgpt"}
        assert ki_anbieter.auch_max_completion_tokens("api.deutschlandgpt.de") is True
        assert ki_anbieter.auch_max_completion_tokens(STACKIT_HOST) is False
        assert ki_anbieter.auch_max_completion_tokens("") is False

    def test_denkaufwand_bei_scaleway_und_hetzner(self) -> None:
        """
        Denkende Modelle antworten ohne ``reasoning_effort`` leer: bei Scaleway (Issue #1641), bei Hetzner denken die
        GLM-Modelle ohne Angabe auf der höchsten Stufe.
        """
        mit = {anbieter: vorlage.denkaufwand for anbieter, vorlage in ANBIETER_VORLAGEN.items() if vorlage.denkaufwand}
        assert mit == {"scaleway": "low", "hetzner": "low"}
        assert ki_anbieter.denkaufwand("api.scaleway.ai") == "low"
        assert ki_anbieter.denkaufwand("inference.hetzner.com") == "low"
        assert ki_anbieter.denkaufwand(STACKIT_HOST) == "" and ki_anbieter.denkaufwand("") == ""

    def test_strukturierte_antworten_nur_wo_geprueft(self) -> None:
        """JSON nach Schema verlangt die Zusammenfassung nur von Hosts, deren Modelle es können (Issue #2028)."""
        assert {anbieter for anbieter, vorlage in ANBIETER_VORLAGEN.items() if vorlage.strukturiert} == {"hetzner"}
        assert ki_anbieter.strukturiert("inference.hetzner.com") is True
        assert ki_anbieter.strukturiert(STACKIT_HOST) is False and ki_anbieter.strukturiert("") is False

    def test_denkaufwand_je_modell_nur_kolibri_bei_hetzner(self) -> None:
        """Kolibri 1 denkt auf „low“ zu lang, GLM kennt „none“ nicht (Issue #1757): Abweichung nur je Modell."""
        mit = {a: v.denkaufwand_je_modell for a, v in ANBIETER_VORLAGEN.items() if v.denkaufwand_je_modell}
        assert mit == {"hetzner": (("aleph-alpha/kolibri", "none"),)}
        assert ki_anbieter.denkaufwand_je_modell("inference.hetzner.com") == (("aleph-alpha/kolibri", "none"),)
        assert ki_anbieter.denkaufwand_je_modell("api.scaleway.ai") == ()


# =============================================================================
# Endpunkt
# =============================================================================


class TestEndpunkt:
    def _endpunkt(self) -> KiEndpunkt:
        return KiEndpunkt(
            anbieter="stackit",
            anzeigename="STACKIT",
            verarbeitungsort="Deutschland",
            base_url=STACKIT,
            api_key=SCHLUESSEL,
            modell="m",
        )

    def test_schluessel_nie_in_repr_und_str(self) -> None:
        endpunkt = self._endpunkt()
        assert SCHLUESSEL not in repr(endpunkt) and SCHLUESSEL not in str(endpunkt)
        assert SCHLUESSEL not in repr(endpunkt.hinweis())
        assert "api.openai-compat.model-serving.eu01.onstackit.cloud" in repr(endpunkt)

    def test_adresse_der_chat_schnittstelle(self) -> None:
        assert self._endpunkt().chat_url == STACKIT + "/chat/completions"

    def test_laengengrenze(self) -> None:
        assert self._endpunkt().laengengrenze(512) == {"max_tokens": 512}
        endpunkt = KiEndpunkt(
            anbieter="deutschlandgpt",
            anzeigename="D",
            verarbeitungsort="EU",
            base_url="https://api.deutschlandgpt.de/v2",
            api_key=SCHLUESSEL,
            modell="m",
            auch_max_completion_tokens=True,
        )
        assert endpunkt.laengengrenze(512) == {"max_tokens": 512, "max_completion_tokens": 512}
        denkend = KiEndpunkt(
            anbieter="scaleway",
            anzeigename="S",
            verarbeitungsort="EU",
            base_url="https://api.scaleway.ai/v1",
            api_key=SCHLUESSEL,
            modell="glm-5.3",
            denkaufwand="low",
        )
        assert denkend.laengengrenze(180) == {"max_tokens": 180, "reasoning_effort": "low"}

    def test_laengengrenze_mit_denkaufwand_je_modell(self) -> None:
        endpunkt = KiEndpunkt(
            anbieter="hetzner",
            anzeigename="H",
            verarbeitungsort="EU",
            base_url="https://inference.hetzner.com/v1",
            api_key=SCHLUESSEL,
            modell="Aleph-Alpha/Kolibri-1",
            ausweichmodell="zai-org/GLM-5.3-Flash",
            denkaufwand="low",
            denkaufwand_je_modell=(("aleph-alpha/kolibri", "none"),),
        )
        assert endpunkt.laengengrenze(180) == {"max_tokens": 180, "reasoning_effort": "none"}
        assert endpunkt.laengengrenze(180, "zai-org/GLM-5.3-Flash") == {"max_tokens": 180, "reasoning_effort": "low"}
        assert endpunkt.denkaufwand_fuer(" ALEPH-ALPHA/Kolibri-2 ") == "none"

    def test_einwilligungskennung_je_anbieter_host_name_und_ort(self) -> None:
        basis = KiHinweis(anbieter="stackit", anzeigename="STACKIT", verarbeitungsort="Deutschland", host="a.example")
        kennung = basis.einwilligungskennung
        for geaendert in (
            KiHinweis(anbieter="eigener", anzeigename="STACKIT", verarbeitungsort="Deutschland", host="a.example"),
            KiHinweis(anbieter="stackit", anzeigename="STACKIT", verarbeitungsort="Deutschland", host="b.example"),
            KiHinweis(anbieter="stackit", anzeigename="Anderer", verarbeitungsort="Deutschland", host="a.example"),
            KiHinweis(anbieter="stackit", anzeigename="STACKIT", verarbeitungsort="USA", host="a.example"),
        ):
            assert geaendert.einwilligungskennung != kennung
        assert KiHinweis(**vars(basis)).einwilligungskennung == kennung


class TestLaengenlimit:
    @pytest.mark.parametrize(
        "text",
        [
            '{"error": {"message": "max_tokens must be less than or equal to 8192"}}',
            '{"detail": "max_completion_tokens is too large"}',
            # vLLM: verlangte Antwortlänge passt nicht neben die Eingabe; senken hilft
            "'max_tokens' or 'max_completion_tokens' is too large: 16000. This model's maximum context length is "
            "131072 tokens and your request has 120000 input tokens (16000 > 131072 - 120000).",
        ],
    )
    def test_antwortlaenge(self, text: str) -> None:
        assert laengenlimit_hinweis(400, text) == LAENGENLIMIT_AUSGABE
        assert "Max. Output-Tokens" in LAENGENLIMIT_AUSGABE

    @pytest.mark.parametrize(
        "text",
        [
            "This model's maximum context length is 131072 tokens. However, your messages resulted in 140000 tokens.",
            '{"error": {"code": "context_length_exceeded"}}',
            "Input is too long for the context window of this model",
        ],
    )
    def test_eingabe_zu_lang(self, text: str) -> None:
        """Eine zu lange Eingabe empfiehlt Kürzen bzw. ein größeres Kontextfenster, nicht „Max. Output-Tokens“."""
        assert laengenlimit_hinweis(400, text) == LAENGENLIMIT_KONTEXT
        assert "Max. Output-Tokens" not in LAENGENLIMIT_KONTEXT and "kürzen" in LAENGENLIMIT_KONTEXT

    def test_andere_fehler_nicht(self) -> None:
        assert laengenlimit_hinweis(400, '{"error": "model not found"}') is None
        assert laengenlimit_hinweis(500, "max_tokens") is None
        assert laengenlimit_hinweis(400, "") is None

    def test_standard_der_antwortlaenge_im_buergerportal(self) -> None:
        # STACKIT dokumentiert für openai/gpt-oss-120b höchstens 8192 Tokens je Antwort
        assert AISettings().insight_max_output_tokens == 8192


@pytest.mark.django_db
class TestAufloesung:
    def test_ohne_einrichtung_aus(self) -> None:
        assert endpunkt_fuer_work() is None
        assert endpunkt_fuer_insight() is None

    @override_settings(KI_ERLAUBTE_HOSTS=[])
    def test_ohne_freigabeliste_aus(self, org: Any, caplog: pytest.LogCaptureFixture) -> None:
        """Vollständig eingerichtet (Plattform und Organisation), aber kein Host freigegeben: KI aus."""
        _ki()
        org.ai_provider = "stackit"
        org.set_ai_api_key("org-testschluessel-geheim")
        org.save()
        with caplog.at_level(logging.WARNING):
            assert endpunkt_fuer_work() is None and endpunkt_fuer_insight() is None
            assert endpunkt_fuer_work(org) is None
        assert "KI_ERLAUBTE_HOSTS" in caplog.text and SCHLUESSEL not in caplog.text

    def test_deutschlandgpt_mit_max_completion_tokens(self) -> None:
        with override_settings(KI_ERLAUBTE_HOSTS=["api.deutschlandgpt.de"]):
            _ki(provider="deutschlandgpt")
            endpunkt = endpunkt_fuer_work()
            assert endpunkt is not None and endpunkt.auch_max_completion_tokens is True
            assert endpunkt.base_url == "https://api.deutschlandgpt.de/v2"
            # Auch als eigener Endpunkt an diesem Host: Der Host entscheidet, nicht die Vorlage
            _ki(provider="eigener", base_url="https://api.deutschlandgpt.de/v2", anzeigename="D", verarbeitungsort="EU")
            eigener = endpunkt_fuer_work()
            assert eigener is not None and eigener.auch_max_completion_tokens is True
        _ki(provider="stackit", base_url="", anzeigename="", verarbeitungsort="")
        stackit = endpunkt_fuer_work()
        assert stackit is not None and stackit.auch_max_completion_tokens is False
        assert stackit.denkaufwand == ""

    def test_scaleway_mit_denkaufwand_auch_je_stufe(self) -> None:
        with override_settings(KI_ERLAUBTE_HOSTS=["api.scaleway.ai"]):
            _ki(provider="scaleway", model_name="deepseek-v4.1-flash-1017", modell_hoch="glm-5.3")
            hoch = endpunkt_fuer_work(stufe=Stufe.HOCH)
            assert hoch is not None and (hoch.modell, hoch.denkaufwand) == ("glm-5.3", "low")
            portal = endpunkt_fuer_insight()
            assert portal is not None and portal.laengengrenze(10)["reasoning_effort"] == "low"

    def test_hetzner_mit_denkaufwand_je_stufe(self) -> None:
        with override_settings(KI_ERLAUBTE_HOSTS=["inference.hetzner.com"]):
            _ki(
                provider="hetzner",
                model_name="zai-org/GLM-5.3-Flash",
                modell_hoch="zai-org/GLM-5.3",
                modell_niedrig="Aleph-Alpha/Kolibri-1",
            )
            for stufe, modell, aufwand in (
                (Stufe.HOCH, "zai-org/GLM-5.3", "low"),
                (Stufe.MITTEL, "zai-org/GLM-5.3-Flash", "low"),
                (Stufe.NIEDRIG, "Aleph-Alpha/Kolibri-1", "none"),
            ):
                endpunkt = endpunkt_fuer_work(stufe=stufe)
                assert endpunkt is not None and endpunkt.base_url == "https://inference.hetzner.com/v1"
                assert endpunkt.modell == modell
                assert endpunkt.laengengrenze(50) == {"max_tokens": 50, "reasoning_effort": aufwand}
                assert endpunkt.anzeigename == "Hetzner Inference API"

    def test_work_und_buergerportal(self) -> None:
        _ki(insight_model="modell-b", fallback_model="modell-c", insight_max_output_tokens=1234)
        work = endpunkt_fuer_work()
        insight = endpunkt_fuer_insight()
        assert work is not None and insight is not None
        assert (work.base_url, work.modell, work.api_key) == (STACKIT, "modell-a", SCHLUESSEL)
        assert (insight.modell, insight.ausweichmodell, insight.max_output_tokens) == ("modell-b", "modell-c", 1234)
        assert insight.anzeigename == "STACKIT AI Model Serving"
        assert insight.verarbeitungsort == "Rechenzentren in Deutschland und Österreich (EU)"

    def test_buergerportal_nur_mit_schalter(self) -> None:
        _ki(insight_enabled=False)
        assert endpunkt_fuer_insight() is None
        assert endpunkt_fuer_work() is not None

    def test_work_nur_mit_schalter(self) -> None:
        _ki(enabled=False)
        assert endpunkt_fuer_work() is None
        assert endpunkt_fuer_insight() is not None

    def test_nie_ein_schluessel_aus_der_umgebung(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("NEBIUS_API_KEY", "aus-der-umgebung")
        ki = _ki()
        ki.set_api_key("")
        ki.save()
        assert endpunkt_fuer_work() is None and endpunkt_fuer_insight() is None

    def test_gesperrter_host_wirkt_nicht_auch_aus_der_datenbank(self, caplog: pytest.LogCaptureFixture) -> None:
        _ki()
        AISettings.objects.filter(pk=1).update(provider="eigener", base_url="https://api.openai.com/v1")
        AISettings.objects.filter(pk=1).update(anzeigename="X", verarbeitungsort="Y")
        cache.delete(AISettings.CACHE_KEY)
        with caplog.at_level(logging.WARNING):
            assert endpunkt_fuer_work() is None and endpunkt_fuer_insight() is None
        assert "KI_ERLAUBTE_HOSTS" in caplog.text
        assert SCHLUESSEL not in caplog.text

    def test_vorlage_ausserhalb_der_positivliste_wirkt_nicht(self) -> None:
        _ki(provider="ionos")
        assert endpunkt_fuer_work() is None
        with override_settings(KI_ERLAUBTE_HOSTS=[IONOS_HOST]):
            endpunkt = endpunkt_fuer_work()
        assert endpunkt is not None and endpunkt.base_url == IONOS

    @override_settings(KI_ERLAUBTE_HOSTS=[STACKIT_HOST, IONOS_HOST])
    def test_vorlage_mit_fremdem_host_wirkt_nicht(self, caplog: pytest.LogCaptureFixture) -> None:
        """Sonst nennte die Einwilligung STACKIT, die Anfragen gingen aber an einen anderen Anbieter."""
        _ki()
        AISettings.objects.filter(pk=1).update(provider="stackit", base_url=IONOS)
        cache.delete(AISettings.CACHE_KEY)
        with caplog.at_level(logging.WARNING):
            assert endpunkt_fuer_work() is None and endpunkt_fuer_insight() is None
        assert "Eigener Endpunkt" in caplog.text and SCHLUESSEL not in caplog.text

    def test_vorlage_mit_anderem_pfad(self) -> None:
        _ki(base_url=STACKIT + "/v2")
        endpunkt = endpunkt_fuer_work()
        assert endpunkt is not None and endpunkt.base_url == STACKIT + "/v2"
        assert endpunkt.anzeigename == "STACKIT AI Model Serving"

    @pytest.mark.parametrize("anbieter", ["anthropic", "openai", "mistral"])
    def test_frueherer_anbieter_wirkt_nicht(self, anbieter: str) -> None:
        _ki()
        AISettings.objects.filter(pk=1).update(provider=anbieter, base_url="")
        cache.delete(AISettings.CACHE_KEY)
        assert endpunkt_fuer_work() is None

    def test_nebius_nur_mit_freigabe(self) -> None:
        """Die Vorlage gibt keinen Host frei: Ohne Eintrag in KI_ERLAUBTE_HOSTS bleibt die KI aus."""
        _ki(provider="nebius", model_name="moonshotai/Kimi-K2.6")
        assert endpunkt_fuer_work() is None and endpunkt_fuer_insight() is None
        with override_settings(KI_ERLAUBTE_HOSTS=["api.tokenfactory.nebius.com"]):
            endpunkt = endpunkt_fuer_insight()
        assert endpunkt is not None
        assert endpunkt.base_url == "https://api.tokenfactory.nebius.com/v1"
        assert endpunkt.chat_url == "https://api.tokenfactory.nebius.com/v1/chat/completions"
        assert (endpunkt.anzeigename, endpunkt.modell) == ("Nebius Token Factory", "moonshotai/Kimi-K2.6")
        assert endpunkt.auch_max_completion_tokens is False

    def test_eigener_endpunkt_braucht_name_und_ort(self) -> None:
        _ki(provider="eigener", base_url=STACKIT + "/")
        assert endpunkt_fuer_work() is None
        _ki(provider="eigener", base_url=STACKIT, anzeigename="Eigener Dienst", verarbeitungsort="Frankfurt")
        endpunkt = endpunkt_fuer_work()
        assert endpunkt is not None
        assert (endpunkt.anzeigename, endpunkt.verarbeitungsort) == ("Eigener Dienst", "Frankfurt")

    @override_settings(DEMO_INSTANCE=True)
    def test_demo_immer_aus(self) -> None:
        _ki()
        assert endpunkt_fuer_work() is None and endpunkt_fuer_insight() is None
