# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Der Cache darf ausfallen (Issue #2076, Grundschutz++ TEST.3.1.7).

Der Cache (Valkey) beschleunigt nur: Seiten, Sitzungen und Einstellungen stehen in der Datenbank. Mit dem Backend von
Django führte ein Ausfall trotzdem zu einem Fehler 500 auf fast jeder Seite, weil jeder Zugriff eine Ausnahme wirft.
``AusfallsichererRedisCache`` unterscheidet deshalb zwei Arten von Zugriffen:

- **Zwischenspeichern** (``get``, ``set``, ``delete``, ``get_or_set`` …): Ist der Cache nicht erreichbar, gilt er als
  leer, und die Anwendung rechnet selbst. Seiten werden langsamer, bleiben aber da.
- **Zählen und Sperren** (``add``, ``incr``, ``decr``) und ``lesen_streng``: Hier wäre „leer“ eine falsche Antwort. Eine
  Anmeldebremse zählte nicht mehr, ein Einmal-Link ginge zweimal. Diese Zugriffe werfen weiter eine Ausnahme; die Seite
  antwortet mit 503 (``apps.common.middleware``).

Nach dem ersten Fehler fragt ein Prozess den Cache ``PAUSE_SEKUNDEN`` lang nicht mehr, sonst wartete jede Seite bei jedem
Zugriff neu auf das Zeitlimit. Was während des Ausfalls geschrieben oder gelöscht werden sollte, löscht der Prozess,
sobald der Cache wieder da ist (spätestens nach ``PAUSE_SEKUNDEN``, auch ohne weitere Anfragen): Valkey behält seine Daten
über einen Neustart, und ein alter Wert, etwa eine beendete Sitzung, gälte sonst wieder.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable
from typing import Any

from django.core.cache import cache
from django.core.cache.backends.base import DEFAULT_TIMEOUT
from django.core.cache.backends.redis import RedisCache
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

logger = logging.getLogger(__name__)

#: Nicht erreichbar oder zu langsam. Andere Fehler (falscher Befehl, Speicher voll) bleiben Ausnahmen.
NICHT_ERREICHBAR = (RedisConnectionError, RedisTimeoutError)
#: So lange fragt ein Prozess den Cache nach einem Fehler nicht mehr
PAUSE_SEKUNDEN = 5.0
#: Höchstzahl gemerkter Schlüssel je Prozess, die nach dem Ausfall zu löschen sind
NACHHOLEN_HOECHSTENS = 10_000


class _Zustand:
    """Zustand eines Cache-Servers in diesem Prozess. Django legt je Thread ein eigenes Backend an, der Zustand gilt für
    alle."""

    def __init__(self) -> None:
        self.sperre = threading.Lock()
        self.pause_bis = 0.0
        self.nachholen: dict[str, None] = {}
        self.geplant = False

    def pausiert(self) -> bool:
        return time.monotonic() < self.pause_bis

    def ausfall(self, fehler: Exception) -> None:
        with self.sperre:
            erster = not self.pausiert()
            self.pause_bis = time.monotonic() + PAUSE_SEKUNDEN
        if erster:
            # Nur die Art des Fehlers: Der Text kann die Adresse samt Kennwort enthalten
            logger.warning("Cache nicht erreichbar (%s), Seiten laufen ohne ihn weiter", type(fehler).__name__)

    def merken(self, schluessel: Iterable[str]) -> None:
        with self.sperre:
            for name in schluessel:
                if len(self.nachholen) >= NACHHOLEN_HOECHSTENS:
                    logger.warning("Cache-Ausfall: mehr als %d Schlüssel nachzuholen", NACHHOLEN_HOECHSTENS)
                    return
                self.nachholen[name] = None

    def abholen(self) -> list[str]:
        with self.sperre:
            namen = list(self.nachholen)
            self.nachholen.clear()
        return namen


_zustaende: dict[tuple[str, ...], _Zustand] = {}


class AusfallsichererRedisCache(RedisCache):
    """``RedisCache``, der beim Zwischenspeichern ohne Server auskommt (siehe Modul)."""

    @property
    def zustand(self) -> _Zustand:
        return _zustaende.setdefault(tuple(self._servers), _Zustand())  # type: ignore[attr-defined]

    def _versuchen[T](
        self, zugriff: Callable[[], T], ersatz: T, verpasst: Iterable[str] = (), version: int | None = None
    ) -> T:
        """``zugriff`` ausführen; ohne Cache ``ersatz`` liefern und die Schlüssel ``verpasst`` später löschen."""
        zustand = self.zustand
        if not zustand.pausiert():
            offen = zustand.abholen() if zustand.nachholen else []
            try:
                if offen:
                    self._cache.delete_many(offen)
                    offen = []
                return zugriff()
            except NICHT_ERREICHBAR as fehler:
                zustand.ausfall(fehler)
                zustand.merken(offen)
        zustand.merken(self.make_and_validate_key(name, version=version) for name in verpasst)
        self._nachholen_planen()
        return ersatz

    def _nachholen_planen(self) -> None:
        """In ``PAUSE_SEKUNDEN`` nachholen: Der Prozess, der eine Sitzung beendet hat, bekommt vielleicht länger keine
        Anfrage, die übrigen läsen sie bis dahin weiter aus dem Cache."""
        zustand = self.zustand
        with zustand.sperre:
            if zustand.geplant or not zustand.nachholen:
                return
            zustand.geplant = True
        wecker = threading.Timer(PAUSE_SEKUNDEN, self._nachholen)
        wecker.daemon = True
        wecker.start()

    def _nachholen(self) -> None:
        zustand = self.zustand
        zustand.geplant = False
        offen = zustand.abholen()
        if not offen:
            return
        try:
            self._cache.delete_many(offen)
        except NICHT_ERREICHBAR as fehler:
            zustand.ausfall(fehler)
            zustand.merken(offen)
            self._nachholen_planen()

    def get(self, key: str, default: Any = None, version: int | None = None) -> Any:
        return self._versuchen(lambda: RedisCache.get(self, key, default, version), default)

    def get_many(self, keys: Iterable[str], version: int | None = None) -> dict[str, Any]:
        namen = list(keys)
        return self._versuchen(lambda: RedisCache.get_many(self, namen, version), {})

    def has_key(self, key: str, version: int | None = None) -> bool:
        return self._versuchen(lambda: bool(RedisCache.has_key(self, key, version)), False)

    def set(self, key: str, value: Any, timeout: Any = DEFAULT_TIMEOUT, version: int | None = None) -> None:
        self._versuchen(lambda: RedisCache.set(self, key, value, timeout, version), None, [key], version)

    def set_many(self, data: dict[str, Any], timeout: Any = DEFAULT_TIMEOUT, version: int | None = None) -> list[str]:
        namen = list(data)
        return self._versuchen(lambda: RedisCache.set_many(self, data, timeout, version), namen, namen, version)

    def touch(self, key: str, timeout: Any = DEFAULT_TIMEOUT, version: int | None = None) -> bool:
        return self._versuchen(lambda: bool(RedisCache.touch(self, key, timeout, version)), False)

    def delete(self, key: str, version: int | None = None) -> bool:
        return self._versuchen(lambda: bool(RedisCache.delete(self, key, version)), False, [key], version)

    def delete_many(self, keys: Iterable[str], version: int | None = None) -> None:
        namen = list(keys)
        self._versuchen(lambda: RedisCache.delete_many(self, namen, version), None, namen, version)

    def get_or_set(self, key: str, default: Any, timeout: Any = DEFAULT_TIMEOUT, version: int | None = None) -> Any:
        fehlt = object()
        wert = self.get(key, fehlt, version)
        if wert is not fehlt:
            return wert
        if callable(default):
            default = default()
        try:
            self.add(key, default, timeout, version)
        except NICHT_ERREICHBAR as fehler:
            self.zustand.ausfall(fehler)
            return default
        return self.get(key, default, version)

    def lesen_streng(self, key: str, default: Any = None) -> Any:
        return RedisCache.get(self, key, default)


def lesen_streng(schluessel: str, ersatz: Any = None) -> Any:
    """
    ``cache.get`` für Zähler, Sperren und Einmal-Merker: Ohne Cache eine Ausnahme statt ``ersatz``.

    Andere Backends (Entwicklung, Tests) lesen wie immer.
    """
    lesen = getattr(cache, "lesen_streng", None)
    return lesen(schluessel, ersatz) if lesen is not None else cache.get(schluessel, ersatz)


def ist_cache_ausfall(ausnahme: BaseException | None) -> bool:
    """Kam die Ausnahme daher, dass der Cache nicht erreichbar ist?"""
    return isinstance(ausnahme, NICHT_ERREICHBAR)
