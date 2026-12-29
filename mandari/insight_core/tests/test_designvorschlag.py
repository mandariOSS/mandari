# SPDX-License-Identifier: AGPL-3.0-or-later
"""Vorschlag für das Erscheinungsbild aus der Website der Kommune (Epic #2040): was erkannt wird und was nicht."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from insight_core.models import Kommunenportal, OParlBody, OParlSource
from insight_core.services import designvorschlag
from insight_core.services.designvorschlag import css_auswerten, farbe_lesen, svg_ist_aktiv
from insight_core.services.safe_fetch import DeadlineExceededError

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
    # Freigeschaltet, nachdem die Seite im Admin geladen war: Es zählt der Stand in der Datenbank
    Kommunenportal.objects.filter(pk=portal.pk).update(aktiv=True)
    with pytest.raises(ValueError, match="freigeschaltet"):
        designvorschlag.uebernehmen(portal)


def test_uebernehmen_ueberschreibt_nichts_inzwischen_eingetragenes(portal: Kommunenportal, oeffentlich: None) -> None:
    _erstellen(portal, _website()[0])
    Kommunenportal.objects.filter(pk=portal.pk).update(impressum_url="https://eigene.example/impressum")
    assert "impressum_url" not in designvorschlag.uebernehmen(portal)
    portal.refresh_from_db()
    assert portal.impressum_url == "https://eigene.example/impressum"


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
        b'<s:svg xmlns:s="http://www.w3.org/2000/svg"><s:script>alert(1)</s:script></s:svg>',
        b'<svg><a><set to="&#106;avascript:alert(1)"/></a></svg>',
        "<svg><script>alert(1)</script></svg>".encode("utf-16"),
        "<svg><script>alert(1)</script></svg>".encode("utf-16-le"),
        b'<?xml version="1.0" encoding="ISO-2022-JP"?><svg><path d="M0 0"/></svg>',
        b"<svg><title>\xfc</title></svg>",
    ],
)
def test_aktives_svg_wird_kein_logo(svg: bytes, portal: Kommunenportal, oeffentlich: None) -> None:
    assert svg_ist_aktiv(svg)
    antwort = httpx.Response(200, content=svg, headers={"content-type": "image/svg+xml"})
    felder = _erstellen(portal, _website(**{"/logo.svg": antwort})[0])["felder"]
    assert "logo" not in felder


@pytest.mark.parametrize(
    "svg",
    [
        LOGO,
        b"\xef\xbb\xbf" + LOGO,
        b'<?xml version="1.0" encoding="utf-8"?>' + LOGO,
        b'<?xml version="1.0" encoding="iso-8859-1"?><svg><title>M\xfcnster</title></svg>',
        b'<svg><defs><path id="a"/></defs><use href="#a"/></svg>',
    ],
)
def test_einfaches_svg_ist_ein_logo(svg: bytes) -> None:
    assert not svg_ist_aktiv(svg)


@pytest.mark.parametrize(
    ("art", "endung"),
    [("image/png", ".png"), ("image/x-icon", ".ico"), ("image/webp", None), ("image/jpeg", None)],
)
def test_symbol_nur_in_dateiarten_des_feldes(
    art: str, endung: str | None, portal: Kommunenportal, oeffentlich: None
) -> None:
    antwort = httpx.Response(200, content=b"bild", headers={"content-type": art})
    felder = _erstellen(portal, _website(**{"/symbol.svg": antwort})[0])["felder"]
    assert (felder.get("favicon", "")[-4:] or None) == endung
    assert "farbe" in designvorschlag.uebernehmen(portal), "der Rest lässt sich in jedem Fall übernehmen"


# --- Grenzen des Abrufs --------------------------------------------------------------------------------------------


def test_weiterleitungen_halten_abstand_und_zaehlen_mit(oeffentlich: None) -> None:
    def antworten(request: httpx.Request) -> httpx.Response:
        nummer = int(request.url.path.strip("/") or 0)
        if nummer % 3 == 2:
            return httpx.Response(200, text="fertig")
        return httpx.Response(302, headers={"location": f"/{nummer + 1}"})

    pausen: list[float] = []
    with designvorschlag._Abruf(httpx.MockTransport(antworten), pausen.append) as abruf:
        assert abruf.holen(WEBSITE)[2] == WEBSITE + "2"
        assert pausen == [designvorschlag.PAUSE_SEKUNDEN] * 2
        for _ in range(3):
            abruf.holen(WEBSITE)
        with pytest.raises(designvorschlag.AbrufgrenzeError):
            abruf.holen(WEBSITE)
    assert len(pausen) == designvorschlag.MAX_ANFRAGEN - 1


def test_weiterleitung_im_kreis_endet(oeffentlich: None) -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(302, headers={"location": "/"}))
    with designvorschlag._Abruf(transport, lambda _: None) as abruf, pytest.raises(designvorschlag.AbrufgrenzeError):
        abruf.holen(WEBSITE)
    assert abruf._anfragen == designvorschlag.MAX_WEITERLEITUNGEN + 1


def test_weiterleitung_ins_eigene_netz_wird_nicht_befolgt(portal: Kommunenportal, monkeypatch: Any) -> None:
    monkeypatch.setattr(
        "insight_core.services.safe_fetch._resolve",
        lambda host: ["10.0.0.5"] if host == "intern.example" else ["93.184.216.34"],
    )
    abgerufen: list[str] = []

    def antworten(request: httpx.Request) -> httpx.Response:
        abgerufen.append(request.url.host)
        return httpx.Response(302, headers={"location": "https://intern.example/"})

    assert _erstellen(portal, httpx.MockTransport(antworten))["felder"] == {}
    assert abgerufen == ["www.beispielstadt.example"]


def test_nach_der_gesamtzeit_beginnt_keine_anfrage(oeffentlich: None) -> None:
    jetzt = [0.0]
    zeitgrenzen: list[dict[str, float]] = []

    def antworten(request: httpx.Request) -> httpx.Response:
        zeitgrenzen.append(request.extensions["timeout"])
        jetzt[0] += 56.0
        return httpx.Response(200)

    def schlafen(sekunden: float) -> None:
        jetzt[0] += sekunden

    with designvorschlag._Abruf(httpx.MockTransport(antworten), schlafen, lambda: jetzt[0]) as abruf:
        abruf.holen(WEBSITE)
        assert zeitgrenzen[0]["read"] == 15.0
        abruf.holen(WEBSITE)
        assert zeitgrenzen[1]["read"] == 3.0, "höchstens der Rest der Gesamtzeit"
        with pytest.raises(DeadlineExceededError):
            abruf.holen(WEBSITE)
    assert len(zeitgrenzen) == 2


def test_protokoll_nennt_nur_den_host(oeffentlich: None, caplog: pytest.LogCaptureFixture) -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(500))
    adresse = "https://redaktion:kennwort@www.beispielstadt.example/logo.svg"
    with (
        caplog.at_level(logging.INFO, logger=designvorschlag.logger.name),
        designvorschlag._Abruf(transport, lambda _: None) as abruf,
    ):
        assert designvorschlag._versuchen(abruf, adresse) is None
    eigene = [e.getMessage() for e in caplog.records if e.name == designvorschlag.logger.name]
    assert len(eigene) == 1 and "www.beispielstadt.example" in eigene[0]
    assert "kennwort" not in eigene[0] and "redaktion" not in eigene[0]


@pytest.mark.parametrize(
    ("ziel", "adresse"),
    [
        ("/impressum#oben", WEBSITE + "impressum"),
        ("/über uns.html", WEBSITE + "über%20uns.html"),
        ("mailto:info@beispielstadt.example", ""),
        ("javascript:alert(1)", ""),
        ("https://bei spiel.example/", ""),
        ("https://name:kennwort@www.beispielstadt.example/", ""),
        ("https://[kaputt/", ""),
        ("/" + "a" * 600, ""),
    ],
)
def test_adressen_wie_die_felder_sie_annehmen(ziel: str, adresse: str) -> None:
    assert designvorschlag._http(WEBSITE, ziel) == adresse


# --- CSS lesen -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "css",
    [
        "a" * designvorschlag.MAX_BYTES,
        "/*" * (designvorschlag.MAX_BYTES // 2),
        "{" * designvorschlag.MAX_BYTES,
        ".btn{color:rgb(" + "rgb(" * (designvorschlag.MAX_BYTES // 4),
        ":root{--a:" + "var(--a)" * 60 + "}" + ".btn{color:var(--a)}" * 100_000,
        ":root{--a:var(--b)var(--b);--b:var(--a)var(--a)}.btn{color:var(--a)}",
    ],
    ids=["ohne-klammer", "offene-kommentare", "offene-klammern", "offene-farbe", "variablen", "kreis"],
)
def test_ungewoehnliches_css_bleibt_schnell(css: str) -> None:
    beginn = time.perf_counter()
    css_auswerten(css)
    assert time.perf_counter() - beginn < 20, "Laufzeit wächst mit der Länge, nicht mit ihrem Quadrat"


def test_angaben_vor_der_ersten_regel_stoeren_nicht() -> None:
    funde = css_auswerten('@charset "utf-8"; .btn { background: #00695c; border-radius: .5rem } /* offen')
    assert funde.haupt["#00695c"] == 4 and funde.ecken == {"rund": 1}


@pytest.mark.parametrize("wert", ["..px", ".", "1.2.3px", "px", "50%"])
def test_unlesbare_ecken_zaehlen_nicht(wert: str) -> None:
    funde = css_auswerten(f".btn {{ background: #00695c; border-radius: {wert} }}")
    assert funde.haupt["#00695c"] == 4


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
