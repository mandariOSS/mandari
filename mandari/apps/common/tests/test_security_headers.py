# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Erste pytest-django-Tests: Sicherheitskonfiguration, die eine Vergabestelle abfragt.

Diese Tests sichern die Härtung aus settings.py ab (CSP-Middleware, Cookie-Flags,
Passwortlänge) und dienen als Startpunkt für die Migration der Smoke-Skripte.
"""

import os
import re
import subprocess
import sys

import pytest
from django.conf import settings
from django.http import HttpResponse
from django.middleware.csp import ContentSecurityPolicyMiddleware
from django.test import Client, RequestFactory, override_settings
from django.utils.csp import CSP


def test_csp_middleware_directly_after_security_middleware():
    mw = settings.MIDDLEWARE
    sec = mw.index("django.middleware.security.SecurityMiddleware")
    assert mw[sec + 1] == "django.middleware.csp.ContentSecurityPolicyMiddleware"
    # Die Policy des Admins setzt die Middleware danach: Die Antwort erreicht sie vor der CSP-Middleware
    assert mw[sec + 2] == "apps.common.csp.AdminCspMiddleware"


def test_csp_policy_is_strict_on_frames_and_objects():
    policy = settings.CSP_RICHTLINIE
    # Nur eigene Seiten dürfen einbetten (Dokumentvorschau), fremde nie
    assert policy["frame-ancestors"] == [CSP.SELF]
    assert CSP.SELF in policy["frame-src"]
    assert policy["object-src"] == [CSP.NONE]
    assert CSP.NONCE in policy["script-src"]
    # Skripte ohne unsafe-inline und ohne unsafe-eval (Alpine als CSP-Build, #172); WebAssembly für die
    # Ende-zu-Ende-Verschlüsselung (#1697) erlaubt kein eval von JavaScript
    assert CSP.UNSAFE_INLINE not in policy["script-src"]
    assert CSP.UNSAFE_EVAL not in policy["script-src"]
    assert CSP.WASM_UNSAFE_EVAL in policy["script-src"]


def test_csp_wird_ab_werk_erzwungen():
    """Security by Default (#1948): Ohne CSP_ERZWINGEN erzwingt die Anwendung ihre Richtlinie."""
    assert settings.CSP_ERZWINGEN is True
    assert settings.SECURE_CSP == settings.CSP_RICHTLINIE
    assert settings.SECURE_CSP_REPORT_ONLY == {}


@pytest.mark.parametrize(
    ("umgebung", "erzwungen"),
    [
        ({}, True),
        ({"CSP_ERZWINGEN": ""}, True),
        ({"CSP_ERZWINGEN": "1"}, True),
        # Ein Tippfehler schaltet den Schutz nicht ab
        ({"CSP_ERZWINGEN": "flase"}, True),
        ({"CSP_ERZWINGEN": "false"}, False),
        ({"CSP_ERZWINGEN": "0"}, False),
        # Skripte des Dev-Servers von Vite kommen von einem anderen Ursprung
        ({"DJANGO_VITE_DEV_MODE": "1"}, False),
    ],
)
def test_csp_abschalten_nur_ausdruecklich(umgebung: dict[str, str], erzwungen: bool) -> None:
    env = {k: v for k, v in os.environ.items() if k not in ("CSP_ERZWINGEN", "DJANGO_VITE_DEV_MODE")}
    # Leer statt weggelassen: Eine .env im Wurzelverzeichnis ersetzt nur, was im Prozess fehlt
    env |= {"CSP_ERZWINGEN": "", "DJANGO_VITE_DEV_MODE": "", **umgebung}
    ergebnis = subprocess.run(
        [
            sys.executable,
            "-c",
            "from django.conf import settings as s; print(s.CSP_ERZWINGEN, bool(s.SECURE_CSP), bool(s.SECURE_CSP_REPORT_ONLY))",
        ],
        env=env,
        cwd=settings.BASE_DIR,
        capture_output=True,
        text=True,
        check=True,
    )
    assert ergebnis.stdout.split() == [str(erzwungen), str(erzwungen), str(not erzwungen)]


def test_csp_connect_src_allows_only_own_origin():
    # Karten nutzen den eigenen Kachel-Proxy; externe Verbindungsziele nur mit tatsächlichem Nutzer im Browser (#614)
    assert settings.CSP_RICHTLINIE["connect-src"] == [CSP.SELF]


def _durch_beide_middlewares(pfad: str) -> HttpResponse:
    from apps.common.csp import AdminCspMiddleware

    middleware = ContentSecurityPolicyMiddleware(AdminCspMiddleware(lambda request: HttpResponse("")))
    return middleware(RequestFactory().get(pfad))


@pytest.mark.parametrize("erzwingen", [False, True])
def test_admin_bekommt_unsafe_eval_nur_unter_admin(erzwingen: bool) -> None:
    """Unfold bringt ein Alpine mit eval mit: nur unter /admin/ 'unsafe-eval', überall sonst nicht (#172)."""
    richtlinie = settings.CSP_RICHTLINIE
    header = "Content-Security-Policy" if erzwingen else "Content-Security-Policy-Report-Only"
    andere = "Content-Security-Policy-Report-Only" if erzwingen else "Content-Security-Policy"
    with override_settings(
        SECURE_CSP=richtlinie if erzwingen else {}, SECURE_CSP_REPORT_ONLY={} if erzwingen else richtlinie
    ):
        admin = _durch_beide_middlewares("/admin/work/organization/")
        seite = _durch_beide_middlewares("/insight/")
    assert "'unsafe-eval'" in admin[header] and "'wasm-unsafe-eval'" in admin[header]
    assert andere not in admin.headers
    assert "'unsafe-eval'" not in seite[header].replace("'wasm-unsafe-eval'", "")
    # Die Einstellung selbst bleibt unverändert
    assert CSP.UNSAFE_EVAL not in richtlinie["script-src"]


def test_password_policy_requires_twelve_characters():
    min_length = next(
        v["OPTIONS"]["min_length"]
        for v in settings.AUTH_PASSWORD_VALIDATORS
        if v["NAME"].endswith("MinimumLengthValidator")
    )
    assert min_length >= 12


def test_cookie_and_transport_settings():
    assert settings.SESSION_COOKIE_HTTPONLY is True
    assert settings.SESSION_COOKIE_SAMESITE == "Lax"
    assert settings.CSRF_COOKIE_SAMESITE == "Lax"
    assert settings.SECURE_PROXY_SSL_HEADER == ("HTTP_X_FORWARDED_PROTO", "https")
    assert settings.SECURE_CONTENT_TYPE_NOSNIFF is True
    # pytest-django setzt settings.DEBUG zur Laufzeit auf False; maßgeblich ist der Wert beim Import
    production_like = os.environ.get("DEBUG", "true").lower() in ("false", "0", "no")
    if production_like:
        assert settings.SESSION_COOKIE_SECURE is True
        assert settings.CSRF_COOKIE_SECURE is True
        assert settings.SECURE_HSTS_SECONDS >= 60 * 60 * 24 * 180


def _run_through_csp_middleware() -> HttpResponse:
    # Middleware isoliert prüfen: unabhängig von Datenbank, Redis oder Suche einzelner Views.
    # Django fügt den Nonce nur ein, wenn ihn die Antwort tatsächlich verwendet; Templates greifen über den
    # Context-Processor auf denselben LazyNonce zu (request._csp_nonce).
    middleware = ContentSecurityPolicyMiddleware(lambda request: HttpResponse(f"nonce:{request._csp_nonce}"))
    return middleware(RequestFactory().get("/__csp-probe__/"))


def test_csp_header_is_enforced_with_nonce():
    response = _run_through_csp_middleware()
    header = response.headers.get("Content-Security-Policy", "")
    assert "frame-ancestors 'self'" in header
    assert "object-src 'none'" in header
    assert "script-src 'self' 'nonce-" in header
    assert "Content-Security-Policy-Report-Only" not in response.headers


@override_settings(SECURE_CSP={"default-src": [CSP.SELF]})
def test_enforced_policy_is_emitted_when_configured():
    response = _run_through_csp_middleware()
    assert response.headers.get("Content-Security-Policy") == "default-src 'self'"


@pytest.mark.django_db
def test_inline_scripts_carry_csp_nonce(client: Client) -> None:
    """Jedes Inline-Skript trägt die Nonce aus dem CSP-Header, sonst führt der Browser es nicht aus (#172)."""
    response = client.get("/accounts/login/")
    header = response.get("Content-Security-Policy", "")
    match = re.search(r"'nonce-([^']+)'", header)
    assert match, header
    nonce = match.group(1)
    html = response.content.decode()
    # Gross-/Kleinschreibung ignorieren: <SCRIPT> ist fuer den Browser dasselbe Tag
    # und duerfte sonst unbemerkt ohne Nonce durchrutschen.
    inline = [
        tag
        for tag in re.findall(r"<script\b[^>]*>", html, re.IGNORECASE)
        if "src=" not in tag.lower()
        and "application/json" not in tag.lower()
        and "application/ld+json" not in tag.lower()
    ]
    assert inline, "Login-Seite hat kein Inline-Skript mehr – Test anpassen"
    for tag in inline:
        assert f'nonce="{nonce}"' in tag, tag
