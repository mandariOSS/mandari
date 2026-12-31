# SPDX-License-Identifier: AGPL-3.0-or-later
"""Der Cache fällt aus: Seiten bleiben da, Bremsen und Sperren bleiben streng (Issue #2076, TEST.3.1.7)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
import redis
from django.core.cache import cache, caches
from django.test import Client
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from apps.common import cache_ausfall
from apps.common.cache_ausfall import AusfallsichererRedisCache, lesen_streng

#: Port 1 nimmt nie Verbindungen an
TOT = "redis://127.0.0.1:1/0"
BACKEND = "apps.common.cache_ausfall.AusfallsichererRedisCache"


class _Server:
    """Valkey im Speicher: nimmt an, was ``RedisCacheClient`` aufruft; ``weg`` stellt den Ausfall nach."""

    def __init__(self) -> None:
        self.daten: dict[str, Any] = {}
        self.fehler: Exception | None = None
        self.zugriffe = 0

    def _da(self) -> None:
        self.zugriffe += 1
        if self.fehler is not None:
            raise self.fehler

    def get(self, key: str, default: Any = None) -> Any:
        self._da()
        return self.daten.get(key, default)

    def get_many(self, keys: Any) -> dict[str, Any]:
        self._da()
        return {k: self.daten[k] for k in keys if k in self.daten}

    def set(self, key: str, value: Any, timeout: Any) -> None:
        self._da()
        self.daten[key] = value

    def set_many(self, data: dict[str, Any], timeout: Any) -> None:
        self._da()
        self.daten.update(data)

    def add(self, key: str, value: Any, timeout: Any) -> bool:
        self._da()
        return self.daten.setdefault(key, value) is value if key not in self.daten else False

    def incr(self, key: str, delta: int) -> int:
        self._da()
        if key not in self.daten:
            raise ValueError(key)
        self.daten[key] += delta
        return int(self.daten[key])

    def delete(self, key: str) -> bool:
        self._da()
        return self.daten.pop(key, None) is not None

    def delete_many(self, keys: Any) -> None:
        self._da()
        for key in keys:
            self.daten.pop(key, None)

    def has_key(self, key: str) -> bool:
        self._da()
        return key in self.daten

    def touch(self, key: str, timeout: Any) -> bool:
        self._da()
        return key in self.daten


@pytest.fixture
def server() -> _Server:
    return _Server()


class _Wecker:
    """``threading.Timer`` ohne Warten: ``klingeln`` ruft auf, was geplant ist."""

    geplant: list[Any] = []

    def __init__(self, sekunden: float, aufruf: Any) -> None:
        self.aufruf = aufruf

    def start(self) -> None:
        self.geplant.append(self.aufruf)

    @classmethod
    def klingeln(cls) -> None:
        aufrufe, cls.geplant = cls.geplant, []
        for aufruf in aufrufe:
            aufruf()


@pytest.fixture(autouse=True)
def wecker(monkeypatch: pytest.MonkeyPatch) -> type[_Wecker]:
    _Wecker.geplant = []
    monkeypatch.setattr("apps.common.cache_ausfall.threading.Timer", _Wecker)
    return _Wecker


@pytest.fixture
def ausfallcache(server: _Server, monkeypatch: pytest.MonkeyPatch) -> AusfallsichererRedisCache:
    monkeypatch.setattr(cache_ausfall, "_zustaende", {})
    backend = AusfallsichererRedisCache(TOT, {})
    backend.__dict__["_cache"] = server
    return backend


def test_verhaelt_sich_ohne_ausfall_wie_der_cache_von_django(ausfallcache: AusfallsichererRedisCache) -> None:
    ausfallcache.set("a", 1)
    ausfallcache.set_many({"b": 2, "c": 3})
    assert ausfallcache.get("a") == 1
    assert ausfallcache.get_many(["b", "c", "d"]) == {"b": 2, "c": 3}
    assert "a" in ausfallcache and "d" not in ausfallcache
    assert ausfallcache.touch("a") is True
    assert ausfallcache.add("e", 1) is True and ausfallcache.add("e", 1) is False
    assert ausfallcache.incr("e") == 2
    assert ausfallcache.delete("a") is True and ausfallcache.get("a", "leer") == "leer"
    ausfallcache.delete_many(["b", "c"])
    assert ausfallcache.get_many(["b", "c"]) == {}
    assert ausfallcache.get_or_set("f", lambda: 6) == 6 and ausfallcache.get_or_set("f", 7) == 6


@pytest.mark.parametrize("fehler", [RedisConnectionError("weg"), RedisTimeoutError("hängt")])
def test_ohne_server_gilt_der_cache_als_leer(
    ausfallcache: AusfallsichererRedisCache, server: _Server, fehler: Exception
) -> None:
    server.fehler = fehler
    ausfallcache.set("a", 1)
    ausfallcache.delete("a")
    ausfallcache.delete_many(["a"])
    assert ausfallcache.set_many({"a": 1}) == ["a"]  # wie dokumentiert: die nicht gespeicherten Schlüssel
    assert ausfallcache.get("a", "leer") == "leer"
    assert ausfallcache.get_many(["a"]) == {}
    assert "a" not in ausfallcache
    assert ausfallcache.touch("a") is False


def test_get_or_set_rechnet_genau_einmal(ausfallcache: AusfallsichererRedisCache, server: _Server) -> None:
    server.fehler = RedisConnectionError("weg")
    aufrufe: list[int] = []

    def rechnen() -> str:
        aufrufe.append(1)
        return "wert"

    assert ausfallcache.get_or_set("a", rechnen) == "wert"
    assert aufrufe == [1]


def test_zaehlen_und_sperren_bleiben_streng(ausfallcache: AusfallsichererRedisCache, server: _Server) -> None:
    """Sonst zählte eine Anmeldebremse nicht, und ein Einmal-Link ginge zweimal."""
    server.fehler = RedisConnectionError("weg")
    with pytest.raises(RedisConnectionError):
        ausfallcache.add("sperre", 1)
    with pytest.raises(RedisConnectionError):
        ausfallcache.incr("zaehler")
    with pytest.raises(RedisConnectionError):
        ausfallcache.lesen_streng("zaehler", 0)


def test_nach_einem_fehler_pausiert_der_prozess(
    ausfallcache: AusfallsichererRedisCache, server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.fehler = RedisTimeoutError("hängt")
    for _ in range(20):
        ausfallcache.get("a")
    assert server.zugriffe == 1, "Jeder Zugriff wartete sonst neu auf das Zeitlimit"
    monkeypatch.setattr(cache_ausfall, "PAUSE_SEKUNDEN", 0.0)
    ausfallcache.zustand.pause_bis = 0.0
    server.fehler = None
    server.daten[ausfallcache.make_key("a")] = 5
    assert ausfallcache.get("a") == 5


def test_verpasstes_loeschen_und_schreiben_wird_nachgeholt(
    ausfallcache: AusfallsichererRedisCache, server: _Server
) -> None:
    """Valkey behält seine Daten über einen Neustart: Eine währenddessen beendete Sitzung gälte sonst wieder."""
    ausfallcache.set("sitzung", "angemeldet")
    ausfallcache.set("einstellung", "alt")
    ausfallcache.set("unberührt", "bleibt")
    server.fehler = RedisConnectionError("weg")
    ausfallcache.delete("sitzung")
    ausfallcache.set("einstellung", "neu")
    server.fehler = None
    ausfallcache.zustand.pause_bis = 0.0
    assert ausfallcache.get("sitzung") is None
    assert ausfallcache.get("einstellung") is None, "lieber neu aus der Datenbank als der alte Wert"
    assert ausfallcache.get("unberührt") == "bleibt"
    assert not ausfallcache.zustand.nachholen


def test_nachholen_ohne_weitere_anfragen(
    ausfallcache: AusfallsichererRedisCache, server: _Server, wecker: type[_Wecker]
) -> None:
    """Die übrigen Prozesse läsen eine beendete Sitzung sonst, bis dieser wieder eine Anfrage bekommt."""
    schluessel = ausfallcache.make_key("sitzung")
    server.daten[schluessel] = "angemeldet"
    server.fehler = RedisConnectionError("weg")
    ausfallcache.delete("sitzung")
    ausfallcache.delete("sitzung")
    assert len(wecker.geplant) == 1, "ein Wecker genügt"
    wecker.klingeln()
    assert len(wecker.geplant) == 1, "noch immer weg: neu gestellt"
    server.fehler = None
    wecker.klingeln()
    assert schluessel not in server.daten
    assert wecker.geplant == []


def test_nachholen_scheitert_und_geht_nicht_verloren(ausfallcache: AusfallsichererRedisCache, server: _Server) -> None:
    server.fehler = RedisConnectionError("weg")
    ausfallcache.delete("sitzung")
    ausfallcache.zustand.pause_bis = 0.0
    ausfallcache.get("etwas")  # noch immer weg
    assert list(ausfallcache.zustand.nachholen) == [ausfallcache.make_key("sitzung")]


def test_nachholen_ist_begrenzt(
    ausfallcache: AusfallsichererRedisCache, server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cache_ausfall, "NACHHOLEN_HOECHSTENS", 3)
    server.fehler = RedisConnectionError("weg")
    for nummer in range(10):
        ausfallcache.delete(f"k{nummer}")
    assert len(ausfallcache.zustand.nachholen) == 3


def test_andere_fehler_bleiben_ausnahmen(ausfallcache: AusfallsichererRedisCache, server: _Server) -> None:
    server.fehler = redis.exceptions.ResponseError("OOM command not allowed")
    with pytest.raises(redis.exceptions.ResponseError):
        ausfallcache.get("a")


def test_lesen_streng_mit_anderem_backend() -> None:
    cache.set("zaehler-test", 4)
    assert lesen_streng("zaehler-test", 0) == 4
    assert lesen_streng("zaehler-test-fehlt", 0) == 0


@pytest.fixture
def cache_weg(settings: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Die ganze Anwendung gegen einen Cache, der keine Verbindungen annimmt."""
    monkeypatch.setattr(cache_ausfall, "_zustaende", {})
    settings.CACHES = {"default": {"BACKEND": BACKEND, "LOCATION": TOT, "OPTIONS": {"socket_connect_timeout": 1.0}}}
    settings.SESSION_ENGINE = "django.contrib.sessions.backends.cached_db"
    assert isinstance(caches["default"], AusfallsichererRedisCache)
    yield


@pytest.mark.django_db
@pytest.mark.parametrize("pfad", ["/insight/", "/insight/suche/?q=Haushalt", "/accounts/login/", "/health/live/"])
def test_oeffentliche_seiten_ohne_cache(cache_weg: None, pfad: str) -> None:
    assert Client().get(pfad, follow=True).status_code == 200


@pytest.mark.django_db
def test_bereitschaft_ohne_cache(cache_weg: None) -> None:
    """Die Prüfung meldet den Ausfall weiter; nur wer ihn ausdrücklich hinnimmt, bekommt 200."""
    antwort = Client().get("/health/ready/")
    assert antwort.status_code == 503
    assert antwort.json()["checks"]["cache"]["ok"] is False
    duldsam = Client().get("/health/ready/?ohne=cache,elasticsearch,database")
    assert duldsam.json()["checks"]["cache"] | {"ms": 0, "detail": ""} == {
        "ok": False,
        "optional": True,
        "ms": 0,
        "detail": "",
    }
    assert duldsam.json()["checks"]["database"]["optional"] is False, "auf die Datenbank kann niemand verzichten"


@pytest.mark.django_db
def test_seite_mit_sperre_antwortet_503_statt_500(cache_weg: None, settings: Any) -> None:
    """Der Link im Anmeldebereich zählt Versuche; ohne Cache kann er das nicht."""
    from django.core.handlers.exception import response_for_exception
    from django.test import RequestFactory

    from apps.common.middleware import DatabaseErrorMiddleware

    anfrage = RequestFactory().get("/accounts/login/")
    antwort = DatabaseErrorMiddleware(lambda _: None).process_exception(anfrage, RedisConnectionError("geheim"))  # type: ignore[arg-type,return-value]
    assert antwort is not None and antwort.status_code == 503
    assert b"geheim" not in antwort.content
    try:
        raise RedisConnectionError("geheim")
    except RedisConnectionError as fehler:
        assert response_for_exception(anfrage, fehler).status_code == 503
