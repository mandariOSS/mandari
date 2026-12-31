# SPDX-License-Identifier: AGPL-3.0-or-later
"""Lastgrenze je Konto und Adresse (apps/common/lastgrenze.py, Issue #2076, KONF.15.2 und KONF.15.3)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from django.conf import settings as einstellungen
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.http import HttpRequest, HttpResponse
from django.test import Client, RequestFactory

from apps.common import lastgrenze
from apps.common.lastgrenze import LastgrenzeMiddleware

#: Öffentliche Adressen aus den Dokumentationsnetzen
FREMD, ANDERE = "203.0.113.7", "203.0.113.8"


class Uhr:
    """Zeit unter Kontrolle des Tests: ``dauer`` ist die Bearbeitungszeit jeder Anfrage in Sekunden."""

    def __init__(self) -> None:
        self.jetzt, self.dauer = 1_800_000_000.0, 0.0

    def time(self) -> float:
        return self.jetzt

    perf_counter = time


@pytest.fixture
def uhr(monkeypatch: pytest.MonkeyPatch, settings: Any) -> Iterator[Uhr]:
    stand = Uhr()
    monkeypatch.setattr(lastgrenze, "time", stand)
    settings.LASTGRENZE_GAST_SEKUNDEN = settings.LASTGRENZE_KONTO_SEKUNDEN = 1  # 10 Anfragen zu je 100 ms
    cache.clear()
    yield stand
    cache.clear()


@pytest.fixture
def anwendung(uhr: Uhr) -> Callable[..., int]:
    def view(request: HttpRequest) -> HttpResponse:
        uhr.jetzt += uhr.dauer
        konto = getattr(request, "konto", None)
        request._cached_user = SimpleNamespace(pk=konto, is_authenticated=True) if konto else AnonymousUser()  # type: ignore[attr-defined]
        return HttpResponse("ok")

    middleware = LastgrenzeMiddleware(view)

    def aufrufen(adresse: str = FREMD, *, sitzung: str = "", konto: int | None = None, pfad: str = "/insight/") -> int:
        request = RequestFactory().get(pfad, HTTP_X_FORWARDED_FOR=adresse)
        request.konto = konto  # type: ignore[attr-defined]
        if sitzung:
            request.COOKIES[einstellungen.SESSION_COOKIE_NAME] = sitzung
        return middleware(request).status_code

    return aufrufen


def test_viele_anfragen_einer_adresse_werden_abgewiesen(anwendung: Callable[..., int], uhr: Uhr) -> None:
    assert [anwendung() for _ in range(12)] == [200] * 10 + [429] * 2
    assert anwendung(ANDERE) == 200, "andere Adressen bleiben unberührt"
    uhr.jetzt += 60
    assert anwendung() == 200, "in der nächsten Minute geht es weiter"


def test_wenige_teure_anfragen_werden_abgewiesen(anwendung: Callable[..., int], uhr: Uhr) -> None:
    uhr.dauer = 0.6
    assert [anwendung() for _ in range(3)] == [200, 200, 429]


def test_ipv6_zaehlt_je_anschluss(anwendung: Callable[..., int]) -> None:
    assert [anwendung(f"2001:db8:1:2::{i:x}") for i in range(1, 12)] == [200] * 10 + [429]
    assert anwendung("2001:db8:1:3::1") == 200
    # IPv4 in IPv6-Schreibweise ist dieselbe Adresse
    assert [anwendung(f"::ffff:{FREMD}" if i % 2 else FREMD) for i in range(11)][-1] == 429


def test_angemeldete_zaehlen_je_konto_statt_je_adresse(anwendung: Callable[..., int]) -> None:
    # Eine Fraktion hinter einem Anschluss: je Person die erste Anfrage auf die Adresse, alle weiteren aufs Konto
    for person in range(1, 6):
        assert {anwendung(sitzung=f"s{person}", konto=person) for _ in range(10)} == {200}
    # Zwei Sitzungen und zwei Adressen eines Kontos teilen sich ein Guthaben
    assert anwendung(ANDERE, sitzung="s1-handy", konto=1) == 200
    assert [anwendung(ANDERE, sitzung="s1-handy", konto=1) for _ in range(2)] == [200, 429]
    assert anwendung(sitzung="s1", konto=1) == 429
    assert anwendung(sitzung="s2", konto=2) == 200


def test_erfundene_sitzung_umgeht_die_grenze_nicht(anwendung: Callable[..., int]) -> None:
    assert [anwendung(sitzung=f"erfunden-{i}") for i in range(11)][-1] == 429


def test_eigene_dienste_und_betriebsadressen_zaehlen_nicht(anwendung: Callable[..., int], settings: Any) -> None:
    for adresse in ("127.0.0.1", "10.1.2.3", "172.18.0.5", "fd00::5"):
        assert {anwendung(adresse) for _ in range(15)} == {200}
    for pfad in ("/health/", "/health/ready/", "/metrics/", "/_intern/portal-domain/"):
        assert {anwendung(pfad=pfad) for _ in range(15)} == {200}
    settings.LASTGRENZE_AUSNAHMEN = ["127.0.0.1/32"]
    assert [anwendung("10.1.2.3") for _ in range(11)][-1] == 429


def test_null_schaltet_die_grenze_ab(anwendung: Callable[..., int], settings: Any) -> None:
    settings.LASTGRENZE_GAST_SEKUNDEN = 0
    assert {anwendung() for _ in range(15)} == {200}
    assert [anwendung(sitzung="s", konto=1) for _ in range(12)] == [200] * 11 + [429], "Konten zählen weiter"


def test_ohne_cache_bleibt_die_anwendung_offen(anwendung: Callable[..., int], monkeypatch: pytest.MonkeyPatch) -> None:
    def kaputt(*args: Any, **kwargs: Any) -> None:
        raise ConnectionError("Redis fehlt")

    for name in ("get", "set", "add", "incr"):
        monkeypatch.setattr(cache, name, kaputt)
    assert {anwendung(sitzung="s", konto=1) for _ in range(15)} == {200}


@pytest.mark.django_db
def test_antwort_im_ganzen_stapel(uhr: Uhr, client: Client, django_assert_num_queries: Any) -> None:
    kopf = {"X-Forwarded-For": FREMD}
    cache.set(lastgrenze._zaehler(f"adresse:{FREMD}"), 1000, 120)
    with django_assert_num_queries(0):  # abgewiesen vor Sitzung und Datenbank
        seite = client.get("/insight/", headers=kopf)
        daten = client.get("/oparl/v1/system", headers=kopf)
    assert seite.status_code == daten.status_code == 429
    assert 0 < int(seite["Retry-After"]) <= 60 and seite["Cache-Control"] == "no-store"
    assert "Zu viele Anfragen auf einmal" in seite.content.decode()
    assert daten.json()["error"] == "too_many_requests"


def test_ab_werk_an_und_vor_der_sitzung() -> None:
    stapel = einstellungen.MIDDLEWARE
    eigene = stapel.index("apps.common.lastgrenze.LastgrenzeMiddleware")
    assert eigene < stapel.index("django.contrib.sessions.middleware.SessionMiddleware")
    # Messung und Dateien davor: Abweisungen stehen in den Metriken, statische Dateien kosten kein Guthaben
    for davor in ("apps.common.metrics.RequestMetricsMiddleware", "whitenoise.middleware.WhiteNoiseMiddleware"):
        assert stapel.index(davor) < eigene
    from pathlib import Path

    quelle = (Path(einstellungen.BASE_DIR) / "mandari" / "settings.py").read_text(encoding="utf-8")
    assert 'os.environ.get("LASTGRENZE_KONTO_SEKUNDEN") or 120' in quelle
    assert 'os.environ.get("LASTGRENZE_GAST_SEKUNDEN") or 180' in quelle
