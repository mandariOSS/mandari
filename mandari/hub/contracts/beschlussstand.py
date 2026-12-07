# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Interner Umsetzungsstand von Beschlüssen: Vertrag zwischen Session und Work (Issue #538).

Mit ``RIS_DECISION_TRACKING=bestand`` liest die Beschlusskontrolle in Work die öffentlichen Beschlüsse aus dem
RIS-Bestand (``hub.ris.selectors``). Ist eine Kommune der Organisation mit einer aktiven Verwaltung in mandari Session
verknüpft, kommen drei Angaben dazu, die nicht im Bestand stehen: die Zuständigkeit, der interne Erledigungsvermerk
und der Umsetzungsstand auch ohne Veröffentlichung (mit Frist und Zeitpunkt der letzten Änderung). Session beantwortet
sie als Eigentümer über zwei Abfragen der Drehscheibe (``hub.abfragen``, Handler in ``apps/session/abfragen.py``);
Work liest die Ergebnisse mit den Funktionen hier. Keines der beiden Module importiert das andere.

- ``session.implementation.states`` (Parameter ``organization``, wahlweise ``query``): die Kommunen der Organisation
  mit verknüpfter Verwaltung (``bodies``), je Beschluss Stand und Frist (``items``, für Filter und Zahlen der Liste;
  Work wertet den Stand nur für angenommene aus) und mit ``query`` die Beschlüsse, deren Zuständigkeit den Text
  enthält (``matches``; das Feld ist verschlüsselt, nur Session kann darin suchen).
- ``session.implementation.details`` (``organization``, ``items``: höchstens ``MAX_ITEMS`` Kennungen): alle Angaben
  für die Beschlüsse einer Seite oder die Detailseite, auch für abgelehnte und zur Kenntnis genommene.

Beide nennen nur öffentliche, entschiedene Tagesordnungspunkte öffentlicher Sitzungen (nicht abgesetzt) von
Verwaltungen, die aktiv und mit einer Kommune der Organisation verknüpft sind; Nichtöffentliches nie. Kennung eines
Beschlusses (``id``) ist die des Tagesordnungspunkts in Session, ``body`` die Kommune seiner Verwaltung. Der Spiegel im
Bestand nennt die Kennung in seiner Adresse (``hub.ris.selectors.session_agenda_item_id``); so findet Work die Angaben
zu einem Punkt im Bestand, nur in derselben Kommune.

Das Ergebnis nennt seine Version (``version``); ``SCHEMAS`` beschreibt sie je Abfrage. Eine neue Version kommt dazu,
ohne die alte zu entfernen, wie bei Ereignissen und Befehlen (``docs/adr/20260929-ereignisvertraege.md``). Liefert
Session eine Version, die Work nicht kennt, oder passt das Ergebnis nicht zum Schema, bleibt es in Work bei den
öffentlichen Angaben (protokolliert ohne Inhalte).
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Final

from mandari_oparl.extensions import IMPLEMENTATION_LABELS

from .validation import SCHEMA_DIALECT, instance_problems, validator_for

logger = logging.getLogger(__name__)

STATES: Final = "session.implementation.states"
DETAILS: Final = "session.implementation.details"
#: Version, die Session liefert und Work liest
VERSION: Final = 1
#: So viele Beschlüsse höchstens je Abfrage ``details`` (eine Seite der Liste hat 50)
MAX_ITEMS: Final = 200
#: Längster Suchtext für ``matches``
MAX_QUERY_LENGTH: Final = 200

_KENNUNG: Final[dict[str, Any]] = {"type": "string", "format": "uuid"}
_STAND: Final[dict[str, Any]] = {
    "id": {**_KENNUNG, "description": "Tagesordnungspunkt in mandari Session"},
    "body": {**_KENNUNG, "description": "Kommune (OParl-Body im RIS-Bestand), mit der die Verwaltung verknüpft ist"},
    "status": {"enum": list(IMPLEMENTATION_LABELS), "description": "Umsetzungsstand, auch unveröffentlicht"},
    "deadline": {"type": ["string", "null"], "format": "date", "description": "Erledigungsfrist"},
}

#: JSON Schema 2020-12 je Abfrage und Version
SCHEMAS: Final[dict[str, dict[int, dict[str, Any]]]] = {
    STATES: {
        1: {
            "$schema": SCHEMA_DIALECT,
            "title": "Umsetzungsstand der Beschlüsse einer Organisation (Filter und Zahlen)",
            "type": "object",
            "additionalProperties": False,
            "required": ["version", "bodies", "items", "matches"],
            "properties": {
                "version": {"const": 1},
                "bodies": {"type": "array", "items": _KENNUNG, "uniqueItems": True},
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": list(_STAND),
                        "properties": _STAND,
                    },
                },
                "matches": {"type": "array", "items": _KENNUNG},
            },
        }
    },
    DETAILS: {
        1: {
            "$schema": SCHEMA_DIALECT,
            "title": "Interne Angaben der Verwaltung zu einzelnen Beschlüssen",
            "type": "object",
            "additionalProperties": False,
            "required": ["version", "items"],
            "properties": {
                "version": {"const": 1},
                "items": {
                    "type": "array",
                    "maxItems": MAX_ITEMS,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": [*_STAND, "note", "recipient", "updated_at"],
                        "properties": {
                            **_STAND,
                            "note": {"type": "string", "description": "interner Erledigungsvermerk"},
                            "recipient": {"type": "string", "description": "zuständige Stelle"},
                            "updated_at": {
                                "type": ["string", "null"],
                                "format": "date-time",
                                "description": "Umsetzungsstand zuletzt geändert",
                            },
                        },
                    },
                },
            },
        }
    },
}


@dataclass(frozen=True)
class Stand:
    """Umsetzungsstand eines Beschlusses in der Verwaltung, auch unveröffentlicht."""

    id: str
    body: str
    status: str
    deadline: date | None


@dataclass(frozen=True)
class Staende:
    """Ergebnis von ``session.implementation.states``."""

    #: Kommunen der Organisation mit aktiver, verknüpfter Verwaltung (leer: keine)
    bodies: frozenset[str]
    #: Stand je Beschluss
    items: tuple[Stand, ...]
    #: Beschlüsse, deren Zuständigkeit den Suchtext enthält
    matches: frozenset[str]


@dataclass(frozen=True)
class Angaben(Stand):
    """Ergebnis von ``session.implementation.details`` je Beschluss: Stand mit Vermerk und Zuständigkeit."""

    note: str = ""
    recipient: str = ""
    updated_at: datetime | None = None


def problems(name: str, daten: object) -> list[str]:
    """Verstöße eines Ergebnisses gegen das Schema seiner Version (Meldungen ohne Werte)."""
    version = daten.get("version") if isinstance(daten, Mapping) else None
    schema = SCHEMAS.get(name, {}).get(version) if isinstance(version, int) else None
    if schema is None:
        return [f"Version {version!r} ist für {name} nicht bekannt"]
    return instance_problems(_validator(name, version), daten)


def staende_lesen(daten: object) -> Staende | None:
    """Ergebnis von ``session.implementation.states``; ``None``, wenn es nicht zum Vertrag passt."""
    if not _gueltig(STATES, daten):
        return None
    assert isinstance(daten, Mapping)
    return Staende(
        bodies=frozenset(str(body) for body in daten["bodies"]),
        items=tuple(_stand(eintrag) for eintrag in daten["items"]),
        matches=frozenset(str(kennung) for kennung in daten["matches"]),
    )


def angaben_lesen(daten: object) -> tuple[Angaben, ...] | None:
    """Ergebnis von ``session.implementation.details``; ``None``, wenn es nicht zum Vertrag passt."""
    if not _gueltig(DETAILS, daten):
        return None
    assert isinstance(daten, Mapping)
    return tuple(
        Angaben(
            **vars(_stand(eintrag)),
            note=str(eintrag["note"]),
            recipient=str(eintrag["recipient"]),
            updated_at=datetime.fromisoformat(eintrag["updated_at"]) if eintrag["updated_at"] else None,
        )
        for eintrag in daten["items"]
    )


def _stand(eintrag: Mapping[str, Any]) -> Stand:
    return Stand(
        id=str(eintrag["id"]),
        body=str(eintrag["body"]),
        status=str(eintrag["status"]),
        deadline=date.fromisoformat(eintrag["deadline"]) if eintrag["deadline"] else None,
    )


def _gueltig(name: str, daten: object) -> bool:
    gefunden = problems(name, daten)
    if gefunden:
        logger.warning("Abfrage %s: Ergebnis passt nicht zum Vertrag (%s)", name, "; ".join(gefunden[:3]))
    return not gefunden


@functools.cache
def _validator(name: str, version: int) -> Any:
    return validator_for(SCHEMAS[name][version])
