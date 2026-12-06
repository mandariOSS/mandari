# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Hinweise zwischen Modulen im Prozess (Issue #1590): Ein Modul meldet, dass sich bei ihm etwas geändert hat, und andere
Module führen ihren eigenen Stand sofort nach, ohne das meldende Modul zu importieren.

Gegenstück zu den Abfragen (``hub.abfragen``) und den Ereignissen der Drehscheibe (``apps.events``):

- Ein **Ereignis** geht nach dem Festschreiben in den Ausgang und erreicht Abonnements im Worker, auch in anderen
  Installationen. Es ist der Weg für alles, was warten darf.
- Ein **Hinweis** läuft im selben Prozess und in derselben Transaktion wie die Änderung, die ihn auslöst, so wie
  bisher ein Django-Signal auf dem Modell des anderen Moduls. Er ist für Wege gedacht, deren Zeitpunkt sich nicht
  verschieben darf (etwa die Rückmeldung der Verwaltung an die Fraktion, Issue #316, die nach dem Commit im selben
  Request läuft). Der Empfänger entscheidet selbst, was er sofort und was er nach dem Commit tut
  (``transaction.on_commit``).

Regeln:

- Name ``<bereich>.<objekt>.<was>`` wie bei Abfragen; der Bereich nennt das Modul, das meldet (``session``, ``work``,
  ``portal``). Melden darf nur dieses Modul; ``lint-imports`` sorgt dafür, dass die anderen seine Namen nicht kennen.
- Daten sind JSON-Werte (Kennungen als Text), nie Modellobjekte: Der Empfänger liest nach, was er braucht, über die
  Abfragen des Absenders.
- Empfänger melden sich in ``AppConfig.ready`` an (``empfangen``), jeder Handler einmal je Name; gerufen wird in der
  Reihenfolge der Anmeldung.
- Ein Fehler eines Empfängers wird protokolliert und nie an den Absender weitergereicht: Das meldende Modul speichert
  ungestört (wie ``Signal.send_robust``).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from .abfragen import eigentuemer

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Hinweis:
    """Ein Hinweis mit Name und Daten (unveränderlich)."""

    name: str
    daten: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))


Empfaenger = Callable[[Hinweis], None]

_empfaenger: dict[str, list[Empfaenger]] = {}


def empfangen(name: str, handler: Empfaenger) -> None:
    """``handler`` für Hinweise ``name`` anmelden (in ``AppConfig.ready``); derselbe Handler nur einmal."""
    eigentuemer(name)
    liste = _empfaenger.setdefault(name, [])
    if handler not in liste:
        liste.append(handler)


def melden(name: str, **daten: Any) -> None:
    """Hinweis ``name`` an alle Empfänger, synchron im laufenden Prozess (ungültiger Name: ``ImproperlyConfigured``)."""
    eigentuemer(name)
    hinweis = Hinweis(name=name, daten=MappingProxyType(dict(daten)))
    for handler in list(_empfaenger.get(name, ())):
        try:
            handler(hinweis)
        except Exception:
            # Nie an den Absender weiterreichen; Name und Empfänger, keine Daten
            logger.exception("Hinweis %s: Empfänger %s fehlgeschlagen", name, getattr(handler, "__qualname__", "?"))


def angemeldet(name: str) -> int:
    """Zahl der Empfänger für ``name`` (für Prüfungen und Tests)."""
    return len(_empfaenger.get(name, ()))
