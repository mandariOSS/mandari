# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Katalog der Scopes des OpenID-Connect-Anbieters (Issue #1206).

Der Katalog steht nur hier im Code. Jede Anwendung (Client) bekommt im Admin eine Teilmenge davon als
erlaubte Scopes; mehr kann sie weder im Namen einer Person noch als Dienst anfordern.

Ob ein Scope zu einem Ablauf passt, legt ``person`` bzw. ``service`` fest:

- ``person``: nutzbar im Code-Ablauf, also im Namen einer angemeldeten Person
- ``service``: nutzbar mit Client Credentials, also für einen Dienst ohne Person

Für Session und Work gibt es je einen Scope zum Lesen und einen zum Schreiben (Issue #1591; für Session schreibt
``sitzung:schreiben`` aus der Befehlsschicht, #1588), nur im Namen einer Person: Ein Token darf nie mehr als die Person selbst, und Nichtöffentliches gehört nicht dazu (#565). Welche
Operation der gemeinsamen Schnittstelle welchen Scope verlangt, steht an der Operation (``security`` in
``docs/schnittstelle/openapi.json``); ``writes`` kennzeichnet Scopes, die Befehle (A6) erlauben.

Zwei Merkmale schränken weiter ein (Issue #565, Profil Nichtöffentliches):

- ``bound``: nur für Anwendungen, die an genau einen Bereich gebunden sind (``OAuthApplication.binding``, etwa einen
  Session-Mandanten). Was die Bindung bedeutet, wertet die Fachschicht aus.
- ``protected``: Tokens mit diesem Scope verlangen einen zweiten Faktor und gelten höchstens
  :data:`PROTECTED_MAX_LOGIN_AGE` nach der Anmeldung; danach gibt ein Refresh-Token keine neuen aus.

Das Modul hat keine Abhängigkeiten zu Django-Modellen, weil ``settings.py`` es liest.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Final

OPENID = "openid"
PROFILE = "profile"
EMAIL = "email"
RATSDATEN_LESEN = "ratsdaten:lesen"
EINREICHUNG_SCHREIBEN = "einreichung:schreiben"
BEREITSTELLUNG = "mandari:bereitstellung"
#: Nichtöffentliche Ratsdaten im Namen einer Person (Profil Nichtöffentliches, Issue #565)
RATSDATEN_NICHTOEFFENTLICH = "ratsdaten:nichtoeffentlich"
#: Alle Sitzungsdaten des gebundenen Mandanten einschließlich Nichtöffentlichem, nur für gebundene Dienste (#565)
SITZUNG_LESEN = "sitzung:lesen"
#: Befehle von Session im Namen einer Person, soweit sie selbst darf (Befehlsschicht, Issue #1588)
SITZUNG_SCHREIBEN = "sitzung:schreiben"
#: Entwürfe der Niederschrift als Vorschlag übergeben, nur für an einen Mandanten gebundene Protokolldienste (#1592)
NIEDERSCHRIFT_VORSCHLAGEN = "niederschrift:vorschlagen"
#: Ereignisse der Sitzungen des gebundenen Mandanten lesen (Planung, Ablauf im Cockpit, Ergebnisse, Rückmeldung zu
#: eigenen Vorschlägen), nur Öffentliches, nur für gebundene Dienste (#1592)
SITZUNGSEREIGNISSE_LESEN = "sitzungsereignisse:lesen"
#: Akten und Dokumente der Ablage des gebundenen Mandanten lesen, auch Nichtöffentliches, nur für gebundene Dienste
#: (ein DMS, das abholt; Issue #154)
ABLAGE_LESEN = "ablage:lesen"
#: Session im Namen einer Person lesen, soweit die Person es selbst darf, nie Nichtöffentliches (#1591); Schreiben
#: in Session ist ``sitzung:schreiben`` (Befehle, #1588)
SESSION_LESEN = "session:lesen"
#: Work im Namen einer Person: lesen bzw. handeln in ihren Organisationen, soweit sie es selbst darf (#1591)
WORK_LESEN = "work:lesen"
WORK_SCHREIBEN = "work:schreiben"

#: Höchstens so lange nach der Anmeldung gibt es Tokens mit einem geschützten Scope (``Scope.protected``)
PROTECTED_MAX_LOGIN_AGE: Final = timedelta(days=7)
#: Höchstdauer jeder Refresh-Kette ab der Anmeldung, aus der sie stammt (``auth_time``), auch ohne geschützten
#: Scope: Danach meldet sich die Person neu an. Ohne Grenze liefe eine Kette, die alle 30 Tage genutzt wird, für
#: immer (Sicherheitsprüfung #1206).
REFRESH_MAX_CHAIN_AGE: Final = timedelta(days=90)


@dataclass(frozen=True)
class Scope:
    """Ein Scope des Katalogs mit dem Text, den die Zustimmungsseite zeigt."""

    name: str
    description: str
    person: bool
    service: bool
    #: nur für Anwendungen mit Bindung an genau einen Bereich (``OAuthApplication.binding``)
    bound: bool = False
    #: zweiter Faktor Pflicht, höchstens ``PROTECTED_MAX_LOGIN_AGE`` nach der Anmeldung
    protected: bool = False
    #: erlaubt Befehle (schreibende Aufrufe nach A6); Operationen mit Befehl verlangen einen solchen Scope
    writes: bool = False


CATALOG: tuple[Scope, ...] = (
    Scope(OPENID, "Anmeldung mit deinem mandari-Konto (eine Kennung, die dich wiedererkennt)", True, False),
    Scope(PROFILE, "Deinen Namen", True, False),
    Scope(EMAIL, "Deine E-Mail-Adresse", True, False),
    Scope(
        RATSDATEN_LESEN,
        "Ratsdaten lesen, die du selbst lesen darfst; Nichtöffentliches gehört nicht dazu",
        True,
        True,
    ),
    Scope(EINREICHUNG_SCHREIBEN, "Anträge in deinem Namen einreichen", True, True, writes=True),
    Scope(
        SESSION_LESEN,
        "In Session lesen, was du dort selbst sehen darfst, etwa Anträge; Nichtöffentliches gehört nicht dazu",
        True,
        False,
    ),
    Scope(
        WORK_LESEN,
        "In Work lesen, was du in deinen Organisationen selbst sehen darfst; Nichtöffentliches gehört nicht dazu",
        True,
        False,
    ),
    # Geschützt wie sitzung:schreiben: Work-Befehle reichen bis zu Rollen und Einladungen (Sicherheitsprüfung #1206)
    Scope(
        WORK_SCHREIBEN,
        "In Work in deinem Namen handeln, soweit du es selbst darfst",
        True,
        False,
        protected=True,
        writes=True,
    ),
    Scope(BEREITSTELLUNG, "Organisationen und Mandanten bereitstellen (nur für Dienste)", False, True, writes=True),
    Scope(
        RATSDATEN_NICHTOEFFENTLICH,
        "Nichtöffentliche Sitzungen, Tagesordnungspunkte, Vorlagen und Anlagen lesen, soweit du sie selbst sehen darfst",
        True,
        False,
        protected=True,
    ),
    Scope(
        SITZUNG_LESEN,
        "Alle Sitzungsdaten des gebundenen Mandanten lesen, auch Nichtöffentliches (nur für gebundene Dienste)",
        False,
        True,
        bound=True,
    ),
    Scope(
        SITZUNG_SCHREIBEN,
        "In Session in deinem Namen ändern, was du dort selbst ändern darfst (Befehle der Schnittstelle)",
        True,
        False,
        protected=True,
        writes=True,
    ),
    Scope(
        NIEDERSCHRIFT_VORSCHLAGEN,
        "Entwürfe der Niederschrift des gebundenen Mandanten als Vorschlag übergeben (nur für gebundene "
        "Protokolldienste)",
        False,
        True,
        bound=True,
        writes=True,
    ),
    Scope(
        SITZUNGSEREIGNISSE_LESEN,
        "Ereignisse der Sitzungen des gebundenen Mandanten lesen: Planung, Ablauf im Sitzungscockpit, Ergebnisse und "
        "Rückmeldungen zu eigenen Vorschlägen; Nichtöffentliches gehört nicht dazu (nur für gebundene Dienste)",
        False,
        True,
        bound=True,
    ),
    Scope(
        ABLAGE_LESEN,
        "Akten und Dokumente der Ablage des gebundenen Mandanten lesen und abholen, auch Nichtöffentliches (nur für "
        "gebundene Dienste wie ein DMS)",
        False,
        True,
        bound=True,
    ),
)

#: Name → Beschreibung, wie django-oauth-toolkit es in ``SCOPES`` erwartet
DESCRIPTIONS: dict[str, str] = {scope.name: scope.description for scope in CATALOG}

_BY_NAME: dict[str, Scope] = {scope.name: scope for scope in CATALOG}


def get(name: str) -> Scope | None:
    return _BY_NAME.get(name)


def allowed_for(names: list[str] | tuple[str, ...], *, person: bool, bound: bool = False) -> list[str]:
    """
    Die Scopes aus ``names``, die es gibt und die zum Ablauf passen, in der Reihenfolge des Katalogs.

    ``bound``: Die Anwendung ist an einen Bereich gebunden; nur dann gelten Scopes mit ``Scope.bound``.
    """
    wanted = set(names)
    return [
        scope.name
        for scope in CATALOG
        if scope.name in wanted and (scope.person if person else scope.service) and (bound or not scope.bound)
    ]


#: Scopes mit erhöhtem Schutz (``Scope.protected``)
PROTECTED: Final[frozenset[str]] = frozenset(scope.name for scope in CATALOG if scope.protected)
#: Scopes, die Befehle erlauben (``Scope.writes``)
WRITES: Final[frozenset[str]] = frozenset(scope.name for scope in CATALOG if scope.writes)


def protected_in(names: object) -> bool:
    """Ist unter den Scopes (Liste oder durch Leerzeichen getrennt) einer mit erhöhtem Schutz?"""
    values = names.split() if isinstance(names, str) else list(names) if isinstance(names, list | tuple | set) else []
    return any(str(name) in PROTECTED for name in values)
