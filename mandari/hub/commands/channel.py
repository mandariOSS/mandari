# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Weg, auf dem ein Befehl ankommt: eigene Oberfläche, Schnittstelle oder ein anderes Modul.

Fachliche Prüfungen und Wirkung sind auf allen Wegen gleich. Nur den Zugang über Anwendungen darf ein Modul an ein
eigenes Recht knüpfen (Session: „API-Zugang“), damit der Mandant entscheidet, ob seine Leute über Anwendungen arbeiten.
Das Prüfprotokoll des Eigentümers nennt den Weg mit, bei der Schnittstelle auch die Anwendung (Client-ID des
OpenID-Connect-Anbieters), damit sich nachvollziehen lässt, welche Anwendung im Namen einer Person gehandelt hat:

    with channel(Channel(SCHNITTSTELLE, client_id=access.client_id)):
        dispatch(command)

    current_channel().audit_details()   # {"weg": "schnittstelle", "anwendung": "…"}
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Final

OBERFLAECHE: Final = "oberflaeche"
SCHNITTSTELLE: Final = "schnittstelle"
INTERN: Final = "intern"

#: Immer (``True``) oder je nach Inhalt des Befehls
type Bestaetigungsregel = bool | Callable[[Mapping[str, Any], str], bool]


@dataclass(frozen=True)
class Channel:
    """Weg eines Befehls; ``client_id`` nur bei der Schnittstelle mit Access-Token."""

    kind: str
    client_id: str | None = None

    def audit_details(self) -> dict[str, str]:
        """Angaben für das Prüfprotokoll: Weg und gegebenenfalls Anwendung, nie Inhalte."""
        details = {"weg": self.kind}
        if self.client_id:
            details["anwendung"] = self.client_id
        return details


_current: ContextVar[Channel | None] = ContextVar("hub_commands_channel", default=None)


@contextmanager
def channel(value: Channel) -> Iterator[Channel]:
    token = _current.set(value)
    try:
        yield value
    finally:
        _current.reset(token)


def current_channel() -> Channel:
    """Weg des laufenden Befehls; ohne Angabe ein anderes Modul (``intern``)."""
    return _current.get() or Channel(INTERN)


#: Befehle, die nur die Person selbst sendet, über die Oberfläche oder die Schnittstelle mit ihrer Browser-Sitzung, nie
#: eine Anwendung mit Access-Token in ihrem Namen: Zugänge und Token, Rollen und Rechte, Einladungen, Sicherheits- und
#: Löscheinstellungen, Datenexporte, Bankverbindungen (Sicherheitsprüfung des OpenID-Connect-Anbieters, Issue #1206).
#: Sonst könnte eine Anwendung, der eine Person mit Verwaltungsrechten zugestimmt hat, sich einen Zugang anlegen, der
#: den Widerruf der Anwendung übersteht, oder die Zwei-Faktor-Pflicht abschalten. Die Module tragen ihre Befehle über
#: ``befehl(…, nur_person=True)`` ein; ``apps/common/tests/test_nur_person.py`` hält die Liste fest.
NUR_PERSON: Final[set[str]] = set()
NUR_PERSON_MELDUNG: Final = (
    "Diesen Befehl sendet nur die Person selbst in mandari, nicht eine Anwendung in ihrem Namen."
)


def nur_person(name: str) -> None:
    """Befehl ``name`` nur für die Person selbst freigeben (siehe ``NUR_PERSON``)."""
    NUR_PERSON.add(name)


#: Befehle, die mit Browser-Sitzung eine frische Anmeldung oder Bestätigung der Person brauchen (Issue #1885,
#: ``apps.accounts.bestaetigung``): Rollen und Rechte, Zugänge und Token, Sicherheitseinstellungen. Die Module tragen
#: sie über ``befehl(…, bestaetigung=True)`` ein; mit einer Funktion statt ``True`` hängt es am Befehl: Sie
#: bekommt seinen Inhalt und den Mandanten (``org:<uuid>``, ``session:<uuid>``).
BESTAETIGUNG: Final[dict[str, Bestaetigungsregel]] = {}


def bestaetigung(name: str, regel: Bestaetigungsregel) -> None:
    """Befehl ``name`` nur nach frischer Anmeldung oder Bestätigung zulassen (siehe ``BESTAETIGUNG``)."""
    BESTAETIGUNG[name] = regel


def braucht_bestaetigung(name: str, inhalt: Mapping[str, Any], mandant: str) -> bool:
    """Verlangt der Befehl mit diesem Inhalt für diesen Mandanten eine Bestätigung?"""
    regel = BESTAETIGUNG.get(name, False)
    return regel if isinstance(regel, bool) else regel(inhalt, mandant)


def von_anwendung() -> bool:
    """Kommt der laufende Befehl von einer Anwendung mit Access-Token (Client-ID des OpenID-Connect-Anbieters)?"""
    return bool(current_channel().client_id)
