# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abfragen zwischen Modulen (Issue #1590, Nachtrag zu ``docs/adr/20261128-api-first-ohne-ausnahme.md``, „Lesen“).

Geschrieben wird nur über Befehle (``hub.commands``). Gelesen wird beim Eigentümer der Daten: Braucht ein Fachmodul
Daten eines anderen, stellt es dem Eigentümer eine Abfrage, statt dessen Modelle oder Dienste zu importieren (Vertrag
„Fachmodule kennen sich nicht“ in ``mandari/pyproject.toml``). Die Drehscheibe kennt die Fachmodule nicht (A1): Der
Eigentümer meldet seine Abfragen beim Start an, der Aufrufer kennt nur ihren Namen::

    # beim Eigentümer (apps/session/abfragen.py, geladen aus AppConfig.ready)
    @abfrage_handler("session.invitation.portal_list")
    def ladungen(abfrage: Abfrage) -> dict[str, Any]: ...

    # beim Aufrufer (Work)
    daten = abfragen("session.invitation.portal_list", mandant=f"session:{kennung}", akteur=f"user:{user.pk}")

- **Name** wie bei Befehlen (``<bereich>.<objekt>.<sicht>``). Der Bereich nennt den Eigentümer (``session`` gehört
  ``apps.session``, ``hub.contracts.naming.INTERNAL_DOMAINS``); der Handler liegt in dessen Paket.
- **Rechte** prüft der Eigentümer im Handler mit seinem Rechtemodell, wie bei seinen Befehlen. ``mandant`` und
  ``akteur`` haben die Form der Befehle (``session:<uuid>``, ``user:<uuid>``).
- **Fehler** als ``CommandError`` nach RFC 9457 wie bei Befehlen: 404 für Unbekanntes und für das, was der Auslöser
  nicht sehen darf, 403 ohne Recht, 422 für ungültige Parameter. 501, wenn die Installation die Abfrage nicht kennt
  (Modul abgeschaltet, ``MODUL_SESSION=aus``).
- **Ergebnis** nur aus JSON-Werten (Zeitpunkte als ISO 8601, Kennungen als Zeichenkette), in der Form, in der es auch
  über HTTP ginge; Dateien als ``Datei``. Modellobjekte verlassen den Eigentümer nie, ``abfragen`` prüft das.
- **Ohne Schreiben:** Eine Abfrage ändert nichts und braucht deshalb weder Idempotenzschlüssel noch Quittung. Sie läuft
  ohne eigene Transaktion, in der des Aufrufers, wenn er eine hat: Sie sieht dieselben Daten wie bisher das direkte
  Lesen, und Zeitpunkte (etwa „Sitzung hat begonnen“) gelten zum selben Moment.
- **Protokoll ohne Inhalte:** abgelehnte Abfragen mit Name, Mandant und Status, nie Parameter oder Daten.

Abfragen laufen im Prozess. Zwischen Installationen gibt es dafür die Wege der Schnittstelle (etwa den Rückmeldestand
der Session-API v1) mit derselben Form der Ergebnisse.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Final, TypeVar

from django.core.exceptions import ImproperlyConfigured

from hub.commands.problems import CommandError
from hub.contracts.naming import INTERNAL_DOMAINS, NAME_PATTERN

logger = logging.getLogger("hub.abfragen")

#: Meldung, wenn keine Abfrage dieses Namens angemeldet ist (fester Text)
NICHT_VERFUEGBAR: Final = "Diese Installation beantwortet die Abfrage nicht."
NICHT_VERFUEGBAR_ART: Final = "abfrage-nicht-verfuegbar"
_NAME: Final = re.compile(NAME_PATTERN)


@dataclass(frozen=True)
class Abfrage:
    """Eine Abfrage an den Eigentümer: Name, Parameter (unveränderlich), Mandant und Auslöser."""

    name: str
    parameter: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    mandant: str | None = None
    akteur: str | None = None


@dataclass(frozen=True)
class Datei:
    """Eine Datei als Ergebnis (etwa ein PDF): Name zum Speichern, Inhalt und Medientyp."""

    name: str
    inhalt: bytes
    typ: str


Handler = Callable[[Abfrage], Any]
H = TypeVar("H", bound=Handler)

_handler: dict[str, Handler] = {}


def eigentuemer(name: str) -> str:
    """Paket, dem die Abfrage gehört (aus dem Bereich des Namens); unbekannter Bereich: ``ImproperlyConfigured``."""
    if not _NAME.fullmatch(name) or name.count(".") != 2:
        raise ImproperlyConfigured(f"Name einer Abfrage: <bereich>.<objekt>.<sicht> in Kleinbuchstaben ({name!r})")
    paket = INTERNAL_DOMAINS.get(name.split(".", 1)[0])
    if paket is None:
        raise ImproperlyConfigured(f"Abfragen gibt es nur in den Bereichen der Fachmodule ({name!r})")
    return paket


def registrieren(name: str, handler: Handler) -> None:
    """Handler des Eigentümers für die Abfrage ``name`` anmelden (einmal je Name; der Handler liegt beim Eigentümer)."""
    paket = eigentuemer(name)
    modul = str(getattr(handler, "__module__", ""))
    if modul != paket and not modul.startswith(f"{paket}."):
        raise ImproperlyConfigured(f"Abfrage {name}: Der Handler gehört in {paket}, nicht nach {modul}")
    bisher = _handler.get(name)
    if bisher is not None and bisher is not handler:
        raise ImproperlyConfigured(f"Abfrage {name} ist schon angemeldet")
    _handler[name] = handler


def abfrage_handler(name: str) -> Callable[[H], H]:
    """Dekorator für :func:`registrieren`."""

    def anmelden(handler: H) -> H:
        registrieren(name, handler)
        return handler

    return anmelden


def angemeldet(name: str) -> bool:
    """Beantwortet diese Installation die Abfrage?"""
    return name in _handler


def abfragen(
    name: str,
    parameter: Mapping[str, Any] | None = None,
    *,
    mandant: str | None = None,
    akteur: str | None = None,
) -> Any:
    """
    Abfrage an den Eigentümer stellen und sein Ergebnis liefern (JSON-Werte oder ``Datei``).

    Fehler des Eigentümers kommen als ``CommandError`` (RFC 9457); kennt die Installation die Abfrage nicht, 501.
    """
    handler = _handler.get(name)
    if handler is None:
        raise CommandError.of(501, NICHT_VERFUEGBAR_ART, NICHT_VERFUEGBAR)
    abfrage = Abfrage(name=name, parameter=MappingProxyType(dict(parameter or {})), mandant=mandant, akteur=akteur)
    try:
        ergebnis = handler(abfrage)
    except CommandError as fehler:
        logger.info("Abfrage %s für %s abgelehnt: %s %s", name, mandant, fehler.problem.status, fehler.problem.kind)
        raise
    _pruefen(name, ergebnis, "$")
    return ergebnis


def _pruefen(name: str, wert: Any, pfad: str) -> None:
    """Nur JSON-Werte und ``Datei``; sonst ein Programmierfehler des Eigentümers (nie Modellobjekte nach außen)."""
    if wert is None or isinstance(wert, (str, bool, int, float, Datei)):
        return
    if isinstance(wert, (list, tuple)):
        for index, eintrag in enumerate(wert):
            _pruefen(name, eintrag, f"{pfad}[{index}]")
        return
    if isinstance(wert, Mapping):
        for schluessel, eintrag in wert.items():
            if not isinstance(schluessel, str):
                raise TypeError(f"Abfrage {name}: Schlüssel unter {pfad} ist keine Zeichenkette")
            _pruefen(name, eintrag, f"{pfad}.{schluessel}")
        return
    raise TypeError(f"Abfrage {name}: {pfad} ist kein JSON-Wert ({type(wert).__name__})")
