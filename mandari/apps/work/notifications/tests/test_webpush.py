# SPDX-License-Identifier: AGPL-3.0-or-later
"""Web Push (Issue #1987): Verschlüsselung, Ausweis, zulässige Pushdienste und Antworten."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest
from joserfc import jwt
from joserfc.jwk import ECKey

from apps.common.models import Indexschluessel
from apps.work.notifications import webpush

from .push_hilfen import ZIEL, Browser, Pushdienst, b64, pushdienst_statt_netz

pytestmark = pytest.mark.django_db


@pytest.fixture
def dienst(monkeypatch: pytest.MonkeyPatch) -> Pushdienst:
    return pushdienst_statt_netz(monkeypatch)


def _abo(browser: Browser) -> webpush.Abo:
    return webpush.Abo.aus(browser.ziel, browser.p256dh, b64(browser.auth))


def test_nur_dieser_browser_kann_die_mitteilung_lesen(dienst: Pushdienst) -> None:
    browser = Browser()
    klartext = json.dumps({"titel": "Änderung der Hauptsatzung"}).encode()
    webpush.senden(_abo(browser), klartext, ttl=60, dringlichkeit="high", thema="thema")

    (anfrage,) = dienst.anfragen
    assert str(anfrage.url) == browser.ziel
    assert anfrage.headers["Content-Encoding"] == "aes128gcm"
    assert (anfrage.headers["TTL"], anfrage.headers["Urgency"], anfrage.headers["Topic"]) == ("60", "high", "thema")
    assert b"Hauptsatzung" not in anfrage.content
    assert browser.lesen(anfrage.content) == {"titel": "Änderung der Hauptsatzung"}
    # Jede Mitteilung mit eigenem Schlüssel: Zweimal derselbe Text ergibt verschiedene Nutzlasten
    webpush.senden(_abo(browser), klartext, ttl=60)
    assert dienst.anfragen[1].content != anfrage.content
    assert "Topic" not in dienst.anfragen[1].headers


def test_ausweis_gilt_kurz_und_nur_fuer_diesen_pushdienst(settings: Any) -> None:
    settings.SITE_URL = "https://mandari.example.org/"
    kopf = webpush.ausweis(f"{ZIEL}abc")
    token, schluessel = kopf.removeprefix("vapid t=").split(", k=")
    assert schluessel == webpush.oeffentlicher_schluessel()
    punkt = webpush._bytes(schluessel, 65)
    oeffentlich = ECKey.import_key({"kty": "EC", "crv": "P-256", "x": b64(punkt[1:33]), "y": b64(punkt[33:])})
    angaben = jwt.decode(token, oeffentlich, algorithms=["ES256"]).claims
    assert angaben["aud"] == "https://updates.push.services.mozilla.com"
    assert angaben["sub"] == "https://mandari.example.org"
    assert 0 < angaben["exp"] - time.time() <= 24 * 3600


def test_schluesselpaar_bleibt_dasselbe_und_liegt_nur_verpackt(dienst: Pushdienst) -> None:
    erster = webpush.oeffentlicher_schluessel()
    assert webpush.oeffentlicher_schluessel() == erster
    zeile = Indexschluessel.objects.get(zweck=webpush.ZWECK_SCHLUESSEL)
    privat = webpush._schluessel().private_numbers().private_value.to_bytes(32, "big")
    assert privat not in bytes(zeile.eingepackt)


@pytest.mark.parametrize(
    "ziel",
    [
        "http://fcm.googleapis.com/fcm/send/x",
        "https://fcm.googleapis.com.example.org/x",
        "https://evilfcm.googleapis.com.example.org/",
        "https://notfcm.googleapis.com/x",
        "https://example.org/fcm.googleapis.com",
        "https://user:pass@fcm.googleapis.com/x",
        "https://fcm.googleapis.com:8443/x",
        "https://fcm.googleapis.com:abc/x",
        "https://127.0.0.1/x",
        f"https://fcm.googleapis.com/{'x' * 1000}",
        "",
        None,
    ],
)
def test_andere_adressen_sind_unzulaessig(ziel: Any) -> None:
    browser = Browser()
    with pytest.raises(webpush.AboUngueltigError):
        webpush.Abo.aus(ziel, browser.p256dh, b64(browser.auth))


@pytest.mark.parametrize(
    "ziel",
    [
        "https://fcm.googleapis.com/fcm/send/abc:def",
        "https://web.push.apple.com/QOabc",
        "https://wns2-par02p.notify.windows.com/w/?token=abc",
    ],
)
def test_pushdienste_der_browser_sind_zulaessig(ziel: str) -> None:
    assert webpush.zulaessiges_ziel(ziel)


def test_betreiber_ergaenzt_einen_pushdienst(settings: Any) -> None:
    assert not webpush.zulaessiges_ziel("https://push.example.org/x")
    settings.WEB_PUSH_DIENSTE = ["push.example.org"]
    assert webpush.zulaessiges_ziel("https://push.example.org/x")


def test_unbrauchbare_schluessel_werden_abgewiesen() -> None:
    browser = Browser()
    kein_punkt = b64(b"\x04" + b"\x01" * 64)
    for p256dh, auth in (
        (kein_punkt, b64(browser.auth)),
        ("kurz", b64(browser.auth)),
        (browser.p256dh, "kurz"),
        (browser.p256dh, "nicht base64!"),
        (None, b64(browser.auth)),
    ):
        with pytest.raises(webpush.AboUngueltigError):
            webpush.Abo.aus(browser.ziel, p256dh, auth)


@pytest.mark.parametrize("status", [403, 404, 410])
def test_erloschenes_abonnement(dienst: Pushdienst, status: int) -> None:
    dienst.status = status
    with pytest.raises(webpush.AboErloschenError) as fehler:
        webpush.senden(_abo(Browser()), b"{}", ttl=60)
    assert "abc" not in str(fehler.value), "die Adresse ist ein Geheimnis"


@pytest.mark.parametrize("status", [302, 400, 413, 429, 500])
def test_pushdienst_lehnt_ab(dienst: Pushdienst, status: int) -> None:
    dienst.status = status
    with pytest.raises(webpush.PushFehlgeschlagenError):
        webpush.senden(_abo(Browser()), b"{}", ttl=60)


def test_zu_grosse_nutzlast_geht_nicht_hinaus(dienst: Pushdienst) -> None:
    with pytest.raises(ValueError, match="zu groß"):
        webpush.senden(_abo(Browser()), b"x" * (webpush.MAX_NUTZLAST + 1), ttl=60)
    assert dienst.anfragen == []
