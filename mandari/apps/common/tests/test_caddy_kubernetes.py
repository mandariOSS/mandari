# SPDX-License-Identifier: AGPL-3.0-or-later
"""Der Webserver im Helm-Chart folgt dem Caddyfile von Compose (Issue #963).

Im Cluster sitzt Caddy als Container ``proxy`` im Pod der Anwendung (``deploy/kubernetes/helm/mandari/templates/
proxy.yaml``). Scanner-Sperre und Sicherheits-Header müssen dort dieselben sein wie im ``Caddyfile`` im
Wurzelverzeichnis, sonst schützt eine Installation in Kubernetes weniger als eine mit Compose.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]
CADDYFILE = REPO / "Caddyfile"
PROXY = REPO / "deploy" / "kubernetes" / "helm" / "mandari" / "templates" / "proxy.yaml"

pytestmark = pytest.mark.skipif(not PROXY.exists(), reason="Chart nur im Repository, nicht im Image")


def _block(text: str, kopf: str) -> str:
    """Inhalt des Blocks ``kopf {`` bis zur schließenden Klammer auf derselben Einrückung."""
    treffer = re.search(rf"^(?P<einzug>[ \t]*){re.escape(kopf)} \{{\n(?P<rumpf>.*?)\n(?P=einzug)\}}", text, re.M | re.S)
    assert treffer, f"Block {kopf} nicht gefunden"
    return treffer.group("rumpf")


def _scanner_pfade(text: str) -> list[str]:
    pfade: list[str] = []
    for zeile in _block(text, "@scanner").splitlines():
        teile = zeile.split("#", 1)[0].split()
        if teile and teile[0] == "path":
            pfade.extend(teile[1:])
    return pfade


def _header_zeilen(text: str) -> set[str]:
    """Zeilen des ersten ``header``-Blocks und die einzelnen ``header ?…``-Anweisungen, ohne Kommentare."""
    zeilen = {z.strip() for z in _block(text, "header").splitlines() if z.strip() and not z.strip().startswith("#")}
    zeilen |= {z.strip() for z in text.splitlines() if z.strip().startswith("header ?")}
    return zeilen


def test_scanner_sperre_wie_im_caddyfile() -> None:
    compose = _scanner_pfade(CADDYFILE.read_text(encoding="utf-8"))
    assert compose, "Scanner-Sperre im Caddyfile nicht gefunden"
    assert _scanner_pfade(PROXY.read_text(encoding="utf-8")) == compose


def test_sicherheits_header_wie_im_caddyfile() -> None:
    compose = _header_zeilen(CADDYFILE.read_text(encoding="utf-8"))
    assert any(z.startswith("header ?Permissions-Policy") for z in compose)
    assert _header_zeilen(PROXY.read_text(encoding="utf-8")) == compose


def test_dokumentauslieferung_wie_im_caddyfile() -> None:
    """X-Accel-Redirect: dieselben übernommenen Kopfzeilen und derselbe Präfix wie in Compose."""

    def auslieferung(text: str) -> tuple[str, str]:
        kopf = re.search(r"@dokument header X-Accel-Redirect (\S+)", text)
        felder = re.search(r"copy_response_headers \{\s*\n\s*include ([^\n]+)", text)
        assert kopf and felder
        return kopf.group(1), " ".join(felder.group(1).split())

    assert auslieferung(PROXY.read_text(encoding="utf-8")) == auslieferung(CADDYFILE.read_text(encoding="utf-8"))
