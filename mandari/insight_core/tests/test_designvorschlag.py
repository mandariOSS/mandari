# SPDX-License-Identifier: AGPL-3.0-or-later
"""Vorschlag für das Erscheinungsbild aus der Website der Kommune (Epic #2040): was erkannt wird und was nicht."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from insight_core.models import Kommunenportal, OParlBody, OParlSource
from insight_core.services import designvorschlag
from insight_core.services.designvorschlag import css_auswerten, farbe_lesen, svg_ist_aktiv

WEBSITE = "https://www.beispielstadt.example/"
LOGO = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><path d="M0 0h10v10z"/></svg>'
SEITE = """<!doctype html><html lang="de"><head>
<link rel="stylesheet" href="/css/haupt.css"><link rel="stylesheet" media="print" href="/css/druck.css">
<link rel="icon" sizes="32x32" href="/klein.png"><link rel="icon" href="/symbol.svg">
<style>:root { --brand-primary: #a3195b; }</style></head><body>
<header><a href="/"><img class="site-logo" src="/logo.svg" alt="Logo Beispielstadt"></a>
<img src="/buehne.jpg" alt="Marktplatz"></header>
<a href="/leicht"><img src="/ls.svg" alt="" class="symbol"></a>
<a href="/leicht" title="Leichte Sprache"><svg></svg></a>
<footer><a href="/impressum">Impressum</a> <a href="/datenschutz#oben">Datenschutzerklärung</a>
<a href="https://www.beispielstadt.example/barriere">Erklärung zur Barrierefreiheit</a>
<a href="mailto:info@beispielstadt.example">Kontakt</a></footer></body></html>"""
STIL = """
/* .header { background: #ff0000 } */
body { font-family: "Source Sans Pro", Arial, sans-serif; color: #333; }
h1, h2 { font-family: 'Hausschrift', serif; color: var(--brand-primary); }
a { color: var(--brand-primary); }
.site-header { background: #003366; } .footer { background-color: rgb(0, 51, 102); }
.btn { background: var(--brand-primary); border-radius: 0; }
.badge-info { background: #0dcaf0; } .hinweis { background: #ffcc00; } .teaser { background: #ffcc00; }
@media (min-width: 60em) { .btn { border-radius: 0px; } }
"""


@pytest.fixture
def portal(db: Any, settings: Any, tmp_path: Path) -> Kommunenportal:
    settings.MEDIA_ROOT = tmp_path
    source = OParlSource.objects.create(name="RIS", url="https://ris.example.org/system")
    body = OParlBody.objects.create(
        external_id="https://ris.example.org/body/1", source=source, name="Stadt Beispielstadt", website=WEBSITE
    )
    return Kommunenportal.objects.create(body=body)


def _website(**abweichend: httpx.Response) -> tuple[httpx.MockTransport, list[str]]:
    antworten = {
        "/": httpx.Response(200, html=SEITE),
        "/css/haupt.css": httpx.Response(200, text=STIL, headers={"content-type": "text/css"}),
        "/logo.svg": httpx.Response(200, content=LOGO, headers={"content-type": "image/svg+xml"}),
        "/symbol.svg": httpx.Response(200, content=LOGO, headers={"content-type": "image/svg+xml"}),
        **abweichend,
    }
    abgerufen: list[str] = []

    def antworten_mit(request: httpx.Request) -> httpx.Response:
        abgerufen.append(request.url.path)
        return antworten.get(request.url.path, httpx.Response(404))

    return httpx.MockTransport(antworten_mit), abgerufen


@pytest.fixture
def oeffentlich(monkeypatch: pytest.MonkeyPatch) -> None:
    """Die Beispieladressen lösen nicht auf; die Prüfung der Ziele hat eigene Tests (test_safe_fetch)."""
    monkeypatch.setattr("insight_core.services.safe_fetch._resolve", lambda host: ["93.184.216.34"])


def _erstellen(portal: Kommunenportal, transport: httpx.BaseTransport) -> dict[str, Any]:
    pausen: list[float] = []
    schlafen: Callable[[float], None] = pausen.append
    return designvorschlag.erstellen(portal, transport=transport, schlafen=schlafen)


def test_erkennt_farben_schrift_logo_und_links(portal: Kommunenportal, oeffentlich: None) -> None:
    transport, abgerufen = _website()
    felder = _erstellen(portal, transport)["felder"]

    assert felder["farbe"] == "#a3195b"
    assert felder["streifen_farbe"] == "#ffcc00"
    assert felder["kopf_farbe"] == felder["fuss_farbe"] == "#003366"
    assert felder["ecken"] == "eckig"
    assert felder["schrift"] == "open-sans", "verwandt mit Source Sans, das mandari nicht mitliefert"
    assert felder["impressum_url"] == WEBSITE + "impressum"
    assert felder["datenschutz_url"] == WEBSITE + "datenschutz"
    assert felder["barrierefreiheit_url"] == WEBSITE + "barriere"
    assert felder["leichte_sprache_url"] == WEBSITE + "leicht"
    assert "kontakt_url" not in felder, "mailto ist keine Seite"
    assert felder["logo"].startswith("bodies/portale/vorschlag/") and felder["favicon"].endswith(".svg")
    portal.refresh_from_db()
    assert portal.vorschlag_am is not None and portal.vorschlag is not None
    hinweise = " ".join(portal.vorschlag["hinweise"])
    assert "„Source Sans Pro“" in hinweise and "„Hausschrift“" in hinweise
    assert abgerufen == ["/", "/css/haupt.css", "/logo.svg", "/symbol.svg"], "wenige Abrufe, nichts Unnötiges"


def test_uebernehmen_laesst_eingetragenes_stehen(portal: Kommunenportal, oeffentlich: None) -> None:
    portal.impressum_url = "https://eigene.example/impressum"
    portal.save()
    _erstellen(portal, _website()[0])
    geaendert = designvorschlag.uebernehmen(portal)
    portal.refresh_from_db()
    assert portal.farbe == "#a3195b" and str(portal.logo.name).endswith(".svg")
    assert portal.impressum_url == "https://eigene.example/impressum" and "impressum_url" not in geaendert


def test_freigeschaltetes_portal_bleibt_unveraendert(portal: Kommunenportal, oeffentlich: None) -> None:
    _erstellen(portal, _website()[0])
    portal.aktiv = True
    with pytest.raises(ValueError, match="freigeschaltet"):
        designvorschlag.uebernehmen(portal)


def test_nicht_lesbare_website_ergibt_einen_hinweis(portal: Kommunenportal, oeffentlich: None) -> None:
    vorschlag = _erstellen(portal, _website(**{"/": httpx.Response(503)})[0])
    assert vorschlag["felder"] == {} and "ließ sich nicht lesen" in vorschlag["hinweise"][0]


def test_internes_ziel_wird_nicht_abgerufen(portal: Kommunenportal, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("insight_core.services.safe_fetch._resolve", lambda host: ["10.0.0.5"])
    transport, abgerufen = _website()
    assert _erstellen(portal, transport)["felder"] == {}
    assert abgerufen == []


@pytest.mark.parametrize(
    "svg",
    [
        b"<svg><script>alert(1)</script></svg>",
        b'<svg onload="alert(1)"></svg>',
        b"<svg><foreignObject/></svg>",
        b'<svg><image href="https://fremd.example/x.png"/></svg>',
        b'<!DOCTYPE svg [<!ENTITY x "y">]><svg/>',
    ],
)
def test_aktives_svg_wird_kein_logo(svg: bytes, portal: Kommunenportal, oeffentlich: None) -> None:
    assert svg_ist_aktiv(svg)
    antwort = httpx.Response(200, content=svg, headers={"content-type": "image/svg+xml"})
    felder = _erstellen(portal, _website(**{"/logo.svg": antwort})[0])["felder"]
    assert "logo" not in felder


@pytest.mark.parametrize(
    ("wert", "farbe"),
    [
        ("#ABC", "#aabbcc"),
        ("#A3195B", "#a3195b"),
        ("#a3195bff", "#a3195b"),
        ("rgb(163, 25, 91)", "#a3195b"),
        ("rgb(163 25 91 / 100%)", "#a3195b"),
        ("rgba(163, 25, 91, 0.5)", None),
        ("#a3195b80", None),
        ("rebeccapurple", None),
        ("inherit", None),
    ],
)
def test_farbe_lesen(wert: str, farbe: str | None) -> None:
    assert farbe_lesen(wert) == farbe


@pytest.mark.parametrize(
    "stapel", ["system-ui, Roboto", "'Glyphicons Regular'", "-apple-system, Arial", "sans-serif", ""]
)
def test_system_und_symbolschriften_sind_keine_hausschrift(stapel: str) -> None:
    assert designvorschlag._schrift(stapel) == ("", "")


def test_baukastenfarben_zaehlen_nicht() -> None:
    funde = css_auswerten(".btn { background: #0d6efd } .btn-x { background: #0d6efd } a { color: #00695c }")
    assert designvorschlag._haupt_und_zweite(funde.haupt, None) == ("#00695c", "")
