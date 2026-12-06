# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Hinweise „Thema geändert“ verschicken (Issue #1821): nach dem Commit, gebündelt je Anfrage, nie auf Kosten der Aktion.

- ``melden(*themen)`` und ``melden_ich(konten, bereich)`` merken die Themen für den Commit der laufenden Transaktion vor
  (``transaction.on_commit``). Rollt sie zurück, geht kein Hinweis hinaus.
- ``quelle(Modell, themen)`` meldet bei jedem Speichern und Löschen einer Instanz die Themen, die ``themen(instanz)``
  nennt (``post_save``/``post_delete``). Die Funktion liest nur Felder der Instanz (``meeting_id`` statt ``meeting``);
  Massenänderungen (``QuerySet.update``, ``bulk_create``) lösen keine Signale aus und melden selbst.
- In einer Anfrage sammelt der ``Postausgang`` (``EchtzeitMiddleware``) alle Themen und sendet sie einmal am Ende,
  mit der Kennung des Tabs, der die Anfrage geschickt hat (Kopf ``X-Echtzeit-Tab``): Dieser Tab hat die Antwort schon
  und lädt nicht noch einmal. Außerhalb einer Anfrage (Worker, WebSocket) geht jeder Commit sofort hinaus.

Fällt die Kanalschicht aus, bleibt es bei einer Zeile im Protokoll: Die Seiten verhalten sich dann wie ohne Echtzeit.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable, Iterable
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Final

from asgiref.sync import async_to_sync
from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.http import HttpRequest, HttpResponse

from . import themen as _themen

logger = logging.getLogger(__name__)

#: Art der Nachricht in der Kanalschicht (Methode ``echtzeit_hinweis`` des Consumers)
NACHRICHT: Final = "echtzeit.hinweis"
#: Kopf, mit dem die Seite ihren Tab nennt (``frontend/js/echtzeit.ts``)
KOPF_TAB: Final = "HTTP_X_ECHTZEIT_TAB"
TAB_MUSTER = re.compile(r"^[A-Za-z0-9_-]{8,40}$")

#: Eintrag im Postausgang: (Gruppe der Kanalschicht, Thema, wie die Seite es abonniert hat)
Eintrag = tuple[str, str]


@dataclass
class Postausgang:
    """Hinweise einer Anfrage, gesendet nach der Antwort."""

    tab: str = ""
    eintraege: set[Eintrag] = field(default_factory=set)


_postausgang: ContextVar[Postausgang | None] = ContextVar("echtzeit_postausgang", default=None)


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
        ausgang.eintraege |= eintraege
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
    try:
        async_to_sync(_alle_senden)(layer, nachrichten)
    except Exception:  # noqa: BLE001 – Ausfall der Kanalschicht: Seiten bleiben auf dem Stand bis zum Neuladen
        logger.warning("Echtzeit: %d Hinweis(e) nicht zugestellt", len(nachrichten), exc_info=True)


async def _alle_senden(layer: Any, nachrichten: list[tuple[str, dict[str, str]]]) -> None:
    await asyncio.gather(*(layer.group_send(gruppe, nachricht) for gruppe, nachricht in nachrichten))


# =============================================================================
# Quellen: Modelle melden ihre Themen selbst
# =============================================================================


def quelle(
    modell: type[Any],
    themen: Callable[[Any], Iterable[str]],
    *,
    ignorieren: Iterable[str] = (),
) -> None:
    """
    Jedes Speichern und Löschen einer Instanz von ``modell`` meldet ``themen(instanz)``.

    ``ignorieren``: Felder, deren alleinige Änderung (``save(update_fields=…)``) nichts meldet, etwa ein Zeitstempel
    „zuletzt angesehen“. Ein Fehler in ``themen`` bricht nie das Speichern.
    """
    still = frozenset(ignorieren)
    name = f"{modell._meta.label}"

    def _melden(instanz: Any) -> None:
        try:
            liste = [text for text in themen(instanz) if text]
        except Exception:  # noqa: BLE001 – die Aktion ist wichtiger als der Hinweis
            logger.warning("Echtzeit: Themen von %s nicht bestimmt", name, exc_info=True)
            return
        if liste:
            melden(*liste)

    def gespeichert(sender: Any, instance: Any, raw: bool = False, update_fields: Any = None, **kwargs: Any) -> None:
        if raw:
            return
        if still and update_fields is not None and set(update_fields) <= still:
            return
        _melden(instance)

    def geloescht(sender: Any, instance: Any, **kwargs: Any) -> None:
        _melden(instance)

    post_save.connect(gespeichert, sender=modell, weak=False, dispatch_uid=f"echtzeit-speichern-{name}")
    post_delete.connect(geloescht, sender=modell, weak=False, dispatch_uid=f"echtzeit-loeschen-{name}")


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
