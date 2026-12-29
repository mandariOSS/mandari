# SPDX-License-Identifier: AGPL-3.0-or-later
"""CSP-Report-Endpunkt (#172): beide Meldeformate, Protokoll und Zähler, Limits."""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.common import csp

# Die Anfragen laufen durch den vollständigen Middleware-Stack; dessen Verbindungs-Aufräumen darf die DB
# berühren. Ohne Freigabe hingen die Tests von der Reihenfolge ab (unter pytest-xdist rot).
pytestmark = pytest.mark.django_db

LEGACY = {
    "csp-report": {
        "document-uri": "https://mandari.example/work/",
        "effective-directive": "script-src-elem",
        "blocked-uri": "inline",
        "source-file": "https://mandari.example/work/",
        "line-number": 42,
        "disposition": "report",
    }
}
REPORTING_API = [
    {
        "type": "csp-violation",
        "body": {
            "documentURL": "https://mandari.example/session/",
            "effectiveDirective": "style-src-attr",
            "blockedURL": "inline",
            "sourceFile": "https://mandari.example/session/",
            "lineNumber": 7,
            "disposition": "report",
        },
    }
]


@pytest.fixture(autouse=True)
def _leerer_cache() -> None:
    cache.clear()


def _zaehler(directive: str) -> float:
    return float(csp.VIOLATIONS.labels(directive=directive)._value.get())


def test_parse_beide_formate() -> None:
    legacy = csp.parse_reports(json.dumps(LEGACY).encode(), "application/csp-report")
    modern = csp.parse_reports(json.dumps(REPORTING_API).encode(), "application/reports+json")
    assert legacy[0]["effective-directive"] == "script-src-elem" and legacy[0]["line-number"] == "42"
    assert modern[0]["effective-directive"] == "style-src-attr" and modern[0]["document-uri"].endswith("/session/")
    assert csp.parse_reports(b"kein json", "application/csp-report") == []
    assert csp.parse_reports(b"[1, 2]", "application/reports+json") == []


def test_meldung_wird_protokolliert_und_gezaehlt(client: Client, caplog: pytest.LogCaptureFixture) -> None:
    vorher = _zaehler("script-src-elem")
    with caplog.at_level(logging.WARNING, logger="mandari.csp"):
        response = client.post("/csp-report/", data=json.dumps(LEGACY), content_type="application/csp-report")
    assert response.status_code == 204
    assert _zaehler("script-src-elem") == vorher + 1
    assert any("CSP-Verstoß script-src-elem" in r.getMessage() and "inline" in r.getMessage() for r in caplog.records)


def test_nur_post_und_ohne_csrf(client: Client) -> None:
    assert client.get("/csp-report/").status_code == 405
    strenger = Client(enforce_csrf_checks=True)
    assert (
        strenger.post("/csp-report/", data=json.dumps(LEGACY), content_type="application/csp-report").status_code == 204
    )


def test_zu_grosse_koerper_und_ratenlimit_werden_still_verworfen(client: Client) -> None:
    vorher = _zaehler("style-src-attr")
    riesig = json.dumps({"csp-report": {"effective-directive": "style-src-attr", "blocked-uri": "x" * csp.MAX_BODY}})
    assert client.post("/csp-report/", data=riesig, content_type="application/csp-report").status_code == 204
    assert _zaehler("style-src-attr") == vorher

    body: Any = json.dumps(REPORTING_API)
    for _ in range(csp.RATE_LIMIT + 5):
        assert client.post("/csp-report/", data=body, content_type="application/reports+json").status_code == 204
    assert _zaehler("style-src-attr") == vorher + csp.RATE_LIMIT


def test_meldungen_von_browser_erweiterungen_werden_verworfen(client: Client, caplog: pytest.LogCaptureFixture) -> None:
    vorher = _zaehler("font-src")
    erweiterung = {
        "csp-report": {
            "effective-directive": "font-src",
            "blocked-uri": "https://cdn.example/font.woff2",
            "source-file": "moz-extension://1234/content.js",
        }
    }
    with caplog.at_level(logging.WARNING, logger="mandari.csp"):
        response = client.post("/csp-report/", data=json.dumps(erweiterung), content_type="application/csp-report")
    assert response.status_code == 204
    assert _zaehler("font-src") == vorher
    assert not any("CSP-Verstoß" in r.getMessage() for r in caplog.records)
    assert csp.from_extension({"source-file": "", "blocked-uri": "chrome-extension://abc/x.js"})
    assert not csp.from_extension({"source-file": "https://mandari.example/x.js", "blocked-uri": "eval"})


@pytest.mark.parametrize(
    "quelle", ["moz-extension", "chrome-extension", "user-script", "pptr:evaluate", "sandbox eval code"]
)
def test_meldungen_mit_blossem_schema_der_erweiterung_werden_verworfen(client: Client, quelle: str) -> None:
    """Firefox nennt als Quelle nur noch das Schema, ohne Doppelpunkt und Adresse (Produktion, 24. bis 29.12.2026)."""
    vorher = _zaehler("script-src-elem")
    meldung = {"csp-report": {"effective-directive": "script-src-elem", "blocked-uri": "inline", "source-file": quelle}}
    client.post("/csp-report/", data=json.dumps(meldung), content_type="application/csp-report")
    assert _zaehler("script-src-elem") == vorher


@pytest.mark.parametrize("quelle", ["", "data", "about", "https://mandari.example/static/app.js"])
def test_eigene_verstoesse_zaehlen_weiter(client: Client, quelle: str) -> None:
    vorher = _zaehler("script-src-elem")
    meldung = {"csp-report": {"effective-directive": "script-src-elem", "blocked-uri": "inline", "source-file": quelle}}
    client.post("/csp-report/", data=json.dumps(meldung), content_type="application/csp-report")
    assert _zaehler("script-src-elem") == vorher + 1


def _meldung(direktive: str) -> str:
    return json.dumps({"csp-report": {**LEGACY["csp-report"], "effective-directive": direktive}})


def _reihen() -> int:
    return sum(len(metrik.samples) for metrik in csp.VIOLATIONS.collect())


def test_fremde_direktiven_legen_keine_eigenen_reihen_an(client: Client) -> None:
    """Die Meldungen kommen ohne Anmeldung: Nur bekannte Direktiven werden zum Label der Metrik."""
    client.post("/csp-report/", data=_meldung("fantasie-0"), content_type="application/csp-report")
    vorher_reihen, vorher_unbekannt = _reihen(), _zaehler(csp.UNKNOWN_DIRECTIVE)

    for nummer in range(1, 40):
        client.post("/csp-report/", data=_meldung(f"fantasie-{nummer}"), content_type="application/csp-report")

    assert _reihen() == vorher_reihen
    assert _zaehler(csp.UNKNOWN_DIRECTIVE) == vorher_unbekannt + 39
    assert csp.directive_label("IMG-SRC https://example.org") == "img-src"
    assert csp.directive_label("") == csp.UNKNOWN_DIRECTIVE


def test_einzelnes_surrogat_stoert_die_metrikausgabe_nicht(client: Client) -> None:
    from prometheus_client import generate_latest

    surrogat = chr(0xD800)
    antwort = client.post("/csp-report/", data=_meldung(surrogat), content_type="application/csp-report")

    assert antwort.status_code == 204
    assert b"mandari_csp_violations_total" in generate_latest()
    gelesen = csp.parse_reports(_meldung(surrogat).encode(), "application/csp-report")
    assert gelesen[0]["effective-directive"] == "?"


def test_ratenlimit_zaehlt_jede_meldung_einer_anfrage(client: Client) -> None:
    """Das Limit gilt je Meldung: Sammelanfragen mit 20 Meldungen zählen nicht nur einmal."""
    vorher = _zaehler("style-src-attr")
    sammel = json.dumps(REPORTING_API * 20)
    for _ in range(5):
        assert client.post("/csp-report/", data=sammel, content_type="application/reports+json").status_code == 204

    assert _zaehler("style-src-attr") == vorher + csp.RATE_LIMIT
