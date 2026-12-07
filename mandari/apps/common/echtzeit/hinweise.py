# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Hinweise „Thema geändert“ verschicken (Issue #1821): nach dem Commit, gebündelt je Anfrage, nie auf Kosten der Aktion.

- ``melden(*themen)`` und ``melden_ich(konten, bereich)`` merken die Themen für den Commit der laufenden Transaktion vor
  (``transaction.on_commit``). Rollt sie zurück, geht kein Hinweis hinaus.
- ``quelle(Modell, themen)`` meldet bei jedem Speichern und Löschen einer Instanz die Themen, die ``themen(instanz)``
  nennt (``post_save``/``post_delete``). Die Funktion liest nur Felder der Instanz (``meeting_id`` statt ``meeting``);
  Massenänderungen (``QuerySet.update``, ``bulk_create``) lösen keine Signale aus und melden selbst.
  ``beobachten(Modell, melder)`` ruft stattdessen einen Melder, der selbst meldet (persönliche Bereiche, Themen je
  Sichtbarkeit). ``verknuepfung(Modell, feld, melder)`` tut das für Verknüpfungen (``ManyToManyField``), deren
  ``add``/``remove``/``clear`` kein ``post_save`` auslöst.
- In einer Anfrage sammelt der ``Postausgang`` (``EchtzeitMiddleware``) alle Themen und sendet sie einmal am Ende,
  mit der Kennung des Tabs, der die Anfrage geschickt hat (Kopf ``X-Echtzeit-Tab``): Dieser Tab hat die Antwort schon
  und lädt nicht noch einmal. Hintergrundaufträge und Zustellungen der Datendrehscheibe bündeln mit ``gebuendelt``:
  der erste Hinweis sofort, weitere höchstens alle ``SAMMELN_HOECHSTENS`` Sekunden und der Rest am Ende. Sonst
  (WebSocket, Verwaltungsbefehle) geht jeder Commit sofort hinaus.
- Jeder Versand merkt sich je Gruppe den Zeitpunkt (``STAND_SEKUNDEN`` lang im Cache). Abonniert eine Seite zum ersten
  Mal, nennt sie, seit wann ihr Stand gilt; ``geaendert_seit`` liefert die Themen, die sich seitdem geändert haben (die
  Lücke zwischen dem Ausliefern der Seite und dem Abo).

Fällt die Kanalschicht aus, bleibt es bei einer Zeile im Protokoll: Die Seiten verhalten sich dann wie ohne Echtzeit.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Final

from asgiref.sync import async_to_sync
from django.core.cache import cache
from django.db import transaction
from django.db.models.signals import m2m_changed, post_delete, post_save
from django.http import HttpRequest, HttpResponse

from . import themen as _themen

logger = logging.getLogger(__name__)

#: Art der Nachricht in der Kanalschicht (Methode ``echtzeit_hinweis`` des Consumers)
NACHRICHT: Final = "echtzeit.hinweis"
#: Kopf, mit dem die Seite ihren Tab nennt (``frontend/js/echtzeit.ts``)
KOPF_TAB: Final = "HTTP_X_ECHTZEIT_TAB"
TAB_MUSTER = re.compile(r"^[A-Za-z0-9_-]{8,40}$")
#: So lange gilt der Zeitpunkt der letzten Änderung je Gruppe (Abgleich beim ersten Abo einer Seite); ist eine Seite
#: älter, gilt jedes ihrer Themen als geändert
STAND_SEKUNDEN: Final = 900
#: Seit wann (Serverzeit, ms) der Stand lückenlos gemerkt ist. Fehlt die Marke (Cache geleert, neu gestartet oder
#: verdrängt; Valkey läuft mit ``allkeys-lru``), beginnt sie beim nächsten Abgleich neu, und ältere Seiten gelten als
#: geändert.
STAND_BEGINN: Final = "echtzeit:stand:beginn"
#: Außerhalb einer Anfrage (``gebuendelt``) gehen gesammelte Hinweise höchstens so oft hinaus (Sekunden): mit dem
#: ersten Commit nach Ablauf des Abstands, sonst am Ende. Viele Commits ergeben so wenige Hinweise; ein Auftrag, der
#: danach lange ohne Commit rechnet, schickt das Gehaltene erst am Ende (kein eigener Zeitgeber)
SAMMELN_HOECHSTENS: Final = 2.0

#: Eintrag im Postausgang: (Gruppe der Kanalschicht, Thema, wie die Seite es abonniert hat)
Eintrag = tuple[str, str]


@dataclass
class Postausgang:
    """
    Hinweise einer Anfrage (gesendet nach der Antwort) oder eines Hintergrundauftrags (``gebuendelt``: mit ``abstand``
    der erste sofort, weitere höchstens alle ``abstand`` Sekunden, der Rest am Ende).
    """

    tab: str = ""
    eintraege: set[Eintrag] = field(default_factory=set)
    abstand: float | None = None
    gesendet_um: float = float("-inf")

    def aufnehmen(self, eintraege: Iterable[Eintrag]) -> None:
        self.eintraege |= set(eintraege)
        if self.abstand is None:
            return
        jetzt = time.monotonic()
        if jetzt - self.gesendet_um >= self.abstand:
            self.gesendet_um = jetzt
            self.leeren()

    def leeren(self) -> None:
        eintraege, self.eintraege = self.eintraege, set()
        if eintraege:
            senden(eintraege, self.tab)


_postausgang: ContextVar[Postausgang | None] = ContextVar("echtzeit_postausgang", default=None)


@contextmanager
def gebuendelt() -> Iterator[None]:
    """
    Hinweise eines Hintergrundauftrags oder einer Zustellung der Datendrehscheibe bündeln: Jedes Thema geht einmal
    hinaus statt je Commit. Der erste Hinweis geht sofort, weitere mit dem ersten Commit nach ``SAMMELN_HOECHSTENS``
    Sekunden, was dann noch offen ist, am Ende (auch nach einer Ausnahme; was zurückgerollt wurde, kam nie an). In einer Anfrage oder
    einem äußeren ``gebuendelt`` sammelt der vorhandene Postausgang weiter.
    """
    if _postausgang.get() is not None:
        yield
        return
    ausgang = Postausgang(abstand=SAMMELN_HOECHSTENS)
    token = _postausgang.set(ausgang)
    try:
        yield
    finally:
        _postausgang.reset(token)
        ausgang.leeren()


def melden(*themen: str) -> None:
    """Seiten, die eines der ``themen`` abonniert haben, nach dem Commit benachrichtigen."""
    eintraege: set[Eintrag] = set()
    for text in themen:
        try:
            eintraege.add((_themen.gruppe(text), text))
        except ValueError:
            logger.warning("Echtzeit: ungültiges Thema %r nicht gemeldet", text)
    _nach_commit(eintraege)


def melden_ich(konten: Iterable[Any], bereich: str) -> None:
    """Persönlichen Bereich ``ich.<bereich>`` der ``konten`` (Kennungen) nach dem Commit benachrichtigen."""
    text = f"{_themen.ICH}.{bereich}"
    eintraege: set[Eintrag] = set()
    for konto in konten:
        if konto:
            try:
                eintraege.add((_themen.gruppe(text, konto), text))
            except ValueError:
                logger.warning("Echtzeit: ungültiger persönlicher Bereich %r nicht gemeldet", bereich)
                return
    _nach_commit(eintraege)


def _nach_commit(eintraege: set[Eintrag]) -> None:
    if eintraege:
        transaction.on_commit(partial(_vormerken, frozenset(eintraege)), robust=True)


def _vormerken(eintraege: frozenset[Eintrag]) -> None:
    ausgang = _postausgang.get()
    if ausgang is not None:
        ausgang.aufnehmen(eintraege)
        return
    senden(eintraege)


def senden(eintraege: Iterable[Eintrag], tab: str = "") -> None:
    """Hinweise sofort in die Kanalschicht geben (synchron aufrufbar; Fehler nur ins Protokoll)."""
    nachrichten = [(gruppe, {"type": NACHRICHT, "thema": thema, "tab": tab}) for gruppe, thema in sorted(eintraege)]
    if not nachrichten:
        return
    from channels.layers import get_channel_layer

    layer = get_channel_layer()
    if layer is None:
        return
    # Vor dem Versand: Ein Abo, das den Hinweis verpasst, findet die Änderung im Stand (geaendert_seit)
    jetzt = _jetzt_ms()
    try:
        cache.set_many({_stand_schluessel(gruppe): jetzt for gruppe, _ in nachrichten}, timeout=STAND_SEKUNDEN)
    except Exception:  # noqa: BLE001 – ohne Cache fehlt nur der Abgleich beim Abo
        logger.warning("Echtzeit: Stand von %d Gruppe(n) nicht gemerkt", len(nachrichten), exc_info=True)
    try:
        async_to_sync(_alle_senden)(layer, nachrichten)
    except Exception:  # noqa: BLE001 – Ausfall der Kanalschicht: Seiten bleiben auf dem Stand bis zum Neuladen
        logger.warning("Echtzeit: %d Hinweis(e) nicht zugestellt", len(nachrichten), exc_info=True)


async def _alle_senden(layer: Any, nachrichten: list[tuple[str, dict[str, str]]]) -> None:
    await asyncio.gather(*(layer.group_send(gruppe, nachricht) for gruppe, nachricht in nachrichten))


def _jetzt_ms() -> int:
    return int(time.time() * 1000)


def _stand_schluessel(gruppe: str) -> str:
    return f"echtzeit:stand:{gruppe}"


def geaendert_seit(gruppen: dict[str, str], seit_ms: int) -> list[str]:
    """
    Themen (``thema → gruppe``), deren Gruppe nach ``seit_ms`` (Millisekunden, Serverzeit) einen Hinweis bekam. Ist
    ``seit_ms`` älter als ``STAND_SEKUNDEN`` oder als die Startmarke ``STAND_BEGINN``, gelten alle als geändert: Der
    Stand dieser Zeit ist vergessen.
    """
    if not gruppen:
        return []
    jetzt = _jetzt_ms()
    if jetzt - seit_ms > STAND_SEKUNDEN * 1000:
        return sorted(gruppen)
    try:
        staende = cache.get_many([STAND_BEGINN, *(_stand_schluessel(gruppe) for gruppe in gruppen.values())])
        beginn = staende.get(STAND_BEGINN)
        if beginn is None:
            # Was davor gesendet wurde, ist unbekannt; ab jetzt merkt jeder Versand seinen Stand wieder
            cache.add(STAND_BEGINN, jetzt, timeout=None)
    except Exception:  # noqa: BLE001 – ohne Cache kein Abgleich; die Seite bleibt bis zum nächsten Hinweis
        logger.warning("Echtzeit: Stand für den Abgleich nicht lesbar", exc_info=True)
        return []
    if beginn is None or beginn > seit_ms:
        return sorted(gruppen)
    # Einzelne Stände kann der Cache verdrängen. Gefragt sind aber nur die Sekunden seit dem Ausliefern der Seite, und
    # was eben erst geschrieben wurde, verdrängt LRU zuletzt.
    return sorted(thema for thema, gruppe in gruppen.items() if staende.get(_stand_schluessel(gruppe), 0) > seit_ms)


# =============================================================================
# Quellen: Modelle melden ihre Themen selbst
# =============================================================================


def quelle(
    modell: type[Any],
    themen: Callable[[Any], Iterable[str]],
    *,
    ignorieren: Iterable[str] = (),
    nur: Iterable[str] = (),
) -> None:
    """
    Jedes Speichern und Löschen einer Instanz von ``modell`` meldet ``themen(instanz)``.

    ``ignorieren``: Felder, deren alleinige Änderung (``save(update_fields=…)``) nichts meldet, etwa ein Zeitstempel
    „zuletzt angesehen“. ``nur``: Speichern meldet nur, wenn ``update_fields`` eines dieser Felder nennt (für Modelle,
    die oft gespeichert werden, etwa ein Dokument beim Tippen, deren Seite aber nur ein Feld wie den Status zeigt);
    Löschen meldet immer. Ein Fehler in ``themen`` bricht nie das Speichern.
    """

    def _melden(instanz: Any) -> None:
        liste = [text for text in themen(instanz) if text]
        if liste:
            melden(*liste)

    beobachten(modell, _melden, ignorieren=ignorieren, nur=nur, kennung="themen")


def beobachten(
    modell: type[Any],
    melder: Callable[[Any], None],
    *,
    ignorieren: Iterable[str] = (),
    nur: Iterable[str] = (),
    kennung: str = "melder",
) -> None:
    """
    Jedes Speichern und Löschen einer Instanz von ``modell`` ruft ``melder(instanz)``, der selbst ``melden`` oder
    ``melden_ich`` aufruft: für Quellen, deren Empfänger erst die Instanz bestimmt (persönliche Bereiche der Beteiligten
    einer privaten Aufgabe, Themen je Sichtbarkeit).

    ``ignorieren`` und ``nur`` wie bei ``quelle``. ``kennung`` unterscheidet mehrere Melder desselben Modells. Ein Fehler
    im Melder bricht nie das Speichern.
    """
    still = frozenset(ignorieren)
    gezielt = frozenset(nur)
    name = f"{modell._meta.label}"

    def _sicher(instanz: Any) -> None:
        try:
            melder(instanz)
        except Exception:  # noqa: BLE001 – die Aktion ist wichtiger als der Hinweis
            logger.warning("Echtzeit: Hinweis zu %s nicht bestimmt", name, exc_info=True)

    def gespeichert(sender: Any, instance: Any, raw: bool = False, update_fields: Any = None, **kwargs: Any) -> None:
        if raw:
            return
        if still and update_fields is not None and set(update_fields) <= still:
            return
        if gezielt and (update_fields is None or not gezielt & set(update_fields)):
            return
        _sicher(instance)

    def geloescht(sender: Any, instance: Any, **kwargs: Any) -> None:
        _sicher(instance)

    post_save.connect(gespeichert, sender=modell, weak=False, dispatch_uid=f"echtzeit-speichern-{name}-{kennung}")
    post_delete.connect(geloescht, sender=modell, weak=False, dispatch_uid=f"echtzeit-loeschen-{name}-{kennung}")


def verknuepfung(
    modell: type[Any],
    feld: str,
    melder: Callable[[Any], None],
    *,
    verknuepfte: Callable[[set[Any]], None] | None = None,
    kennung: str = "melder",
) -> None:
    """
    Verknüpfen und Lösen über das ``ManyToManyField`` ``modell.feld`` (``add``, ``remove``, ``clear``, auch von der
    Gegenseite) ruft ``melder(instanz)`` für jede betroffene Instanz von ``modell``.

    ``verknuepfte(kennungen)`` bekommt zusätzlich die Kennungen der verknüpften oder gelösten Gegenseite, etwa Personen,
    die nach dem Lösen nicht mehr beteiligt sind und es sonst nicht erführen. ``clear`` nennt die Gelösten nicht: Dann
    bleibt es bei ``melder`` (von der Gegenseite meldet ``clear`` nichts). Ein Fehler im Melder bricht nie die Änderung.
    """
    name = f"{modell._meta.label}.{feld}"

    def geaendert(sender: Any, instance: Any, action: str, reverse: bool, pk_set: Any = None, **kwargs: Any) -> None:
        if action not in ("post_add", "post_remove", "post_clear"):
            return
        try:
            if not reverse:
                melder(instance)
                if verknuepfte is not None and pk_set:
                    verknuepfte(set(pk_set))
            elif pk_set:
                for betroffen in modell._default_manager.filter(pk__in=pk_set):
                    melder(betroffen)
                if verknuepfte is not None:
                    verknuepfte({instance.pk})
        except Exception:  # noqa: BLE001 – die Aktion ist wichtiger als der Hinweis
            logger.warning("Echtzeit: Hinweis zur Verknüpfung %s nicht bestimmt", name, exc_info=True)

    through = getattr(modell, feld).through
    m2m_changed.connect(geaendert, sender=through, weak=False, dispatch_uid=f"echtzeit-verknuepfung-{name}-{kennung}")


# =============================================================================
# Postausgang je Anfrage
# =============================================================================


def tab_der_anfrage(request: HttpRequest) -> str:
    """Kennung des Tabs aus dem Kopf ``X-Echtzeit-Tab`` (nur gültig geschrieben, sonst leer)."""
    wert = str(request.META.get(KOPF_TAB, ""))
    return wert if TAB_MUSTER.match(wert) else ""


class EchtzeitMiddleware:
    """
    Sammelt die Hinweise einer Anfrage und sendet sie nach der Antwort einmal (``settings.MIDDLEWARE``).

    Die View hat ihre Transaktionen dann festgeschrieben; was zurückgerollt wurde, ist nie im Postausgang angekommen.
    Auch nach einer Ausnahme geht hinaus, was bis dahin festgeschrieben war.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        ausgang = Postausgang(tab=tab_der_anfrage(request))
        token = _postausgang.set(ausgang)
        try:
            return self.get_response(request)
        finally:
            _postausgang.reset(token)
            if ausgang.eintraege:
                senden(ausgang.eintraege, ausgang.tab)
