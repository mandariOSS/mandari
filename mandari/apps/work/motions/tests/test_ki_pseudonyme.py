# SPDX-License-Identifier: AGPL-3.0-or-later
"""Schreibhilfe in Work: Der KI-Dienst sieht weder Namen noch Kontaktdaten, die Antwort enthält sie (#2076)."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
from django.core.cache import cache

from apps.common.models import AISettings
from apps.work.motions.services import MotionAIService

pytestmark = pytest.mark.django_db

STACKIT = "https://api.openai-compat.model-serving.eu01.onstackit.cloud"


@pytest.fixture(autouse=True)
def _plattform(settings: Any) -> None:
    settings.KI_ERLAUBTE_HOSTS = [urlsplit(STACKIT).hostname]
    cache.delete(AISettings.CACHE_KEY)
    ki = AISettings.get_settings()
    ki.provider, ki.enabled, ki.model_name = "stackit", True, "modell-work"
    ki.set_api_key("work-testschluessel-geheim-0123456789")
    ki.save()


@pytest.fixture
def mitglied(org: Any, make_member: Any) -> Any:
    org.ai_enabled = True
    org.save(update_fields=["ai_enabled"])
    return make_member(org, ["motions.view"], first_name="Vera", last_name="Beispielfrau")


def _dienst(mitglied: Any, antwort: str) -> tuple[MotionAIService, list[dict[str, Any]]]:
    gesendet: list[dict[str, Any]] = []

    def anbieter(request: httpx.Request) -> httpx.Response:
        gesendet.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": antwort}}], "usage": {"total_tokens": 42}})

    dienst = MotionAIService(
        organization=mitglied.organization, user_id=mitglied.user_id, transport=httpx.MockTransport(anbieter)
    )
    return dienst, gesendet


def test_schreibhilfe_sendet_platzhalter_und_setzt_die_angaben_wieder_ein(mitglied: Any) -> None:
    dienst, gesendet = _dienst(mitglied, "[Name 1] [Name 2] und Herr [Name 3] sind unter [Telefon 1] erreichbar.")
    antwort = dienst.improve_text("Vera Beispielfrau und Herr Muster, Tel. 0251 4920123", "Kürzer, bitte")

    assert antwort.success
    assert antwort.content == "Vera Beispielfrau und Herr Muster sind unter 0251 4920123 erreichbar."
    nachrichten = gesendet[0]["messages"]
    alles = json.dumps(nachrichten, ensure_ascii=False)
    for angabe in ("Vera", "Beispielfrau", "Muster", "4920123"):
        assert angabe not in alles
    assert "[Name 1] [Name 2] und Herr [Name 3], Tel. [Telefon 1]" in alles
    # Das Modell erfährt, was die Klammern bedeuten, und behält die Reihenfolge System, Hinweis, Aufgabe
    assert [n["role"] for n in nachrichten] == ["system", "system", "user"]
    assert "Platzhalter für vertrauliche Angaben" in nachrichten[1]["content"]


def test_chat_verbirgt_dokument_markierung_und_verlauf(mitglied: Any) -> None:
    dienst, gesendet = _dienst(mitglied, "Das hat [Name 1] geschrieben.")
    antwort = dienst.chat_with_document(
        "<p>Frau Muster wohnt hier.</p>",
        "Was schreibt Muster?",
        selected_text="Muster",
        history=[{"role": "user", "content": "Wer ist Muster?"}, {"role": "assistant", "content": "Muster ist …"}],
    )
    assert antwort.content == "Das hat Muster geschrieben."
    assert "Muster" not in json.dumps(gesendet[0]["messages"], ensure_ascii=False)


def test_ohne_namen_bleibt_die_anfrage_wie_sie_ist(mitglied: Any) -> None:
    dienst, gesendet = _dienst(mitglied, "Kurz.")
    assert dienst.improve_text("Die Ampel an der Hammer Straße 12 fehlt.", "Kürzer").content == "Kurz."
    assert [n["role"] for n in gesendet[0]["messages"]] == ["system", "user"]
    assert "Hammer Straße 12" in gesendet[0]["messages"][1]["content"]
