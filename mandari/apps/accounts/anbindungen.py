# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Was die Konten der Plattform über die Fachmodule wissen müssen (``docs/adr/20260929-schichtenmodell.md``).

Die Plattform importiert keine Fachmodule. Wo eine Kontoregel vom Zugang zu einem Fachmodul abhängt, meldet das
Fachmodul seine Prüfung in ``AppConfig.ready`` an (wie ``apps.tenants.demo.weiteren_zugang_melden``), und die
Plattform fragt alle angemeldeten Anbindungen:

- ``zugang``: Hat das Konto Zugang zum Modul, auch einen deaktivierten? Übernahme per Adresse
  (``apps.accounts.adoption``).
- ``offene_einladung``: Wartet eine gültige Einladung auf die Adresse? Verwaiste Konten
  (``apps.accounts.orphaned_accounts``).
- ``zweitfaktor_gruende``: Gründe, aus denen das Modul einen zweiten Faktor verlangt
  (``apps.accounts.two_factor_policy``). Bekommt die Sitzung der Anfrage (oder ``None``): Hat sich die Person über
  den Anmeldedienst eines Mandanten mit bestätigter Mehr-Faktor-Anmeldung angemeldet, kann das Modul dessen Gründe
  weglassen (Issue #95). Ohne Sitzung gelten alle Gründe.
- ``leerlauf_minuten``: Leerlauf-Grenzen der Mandanten, die das Konto verwaltet, in Minuten
  (``apps.accounts.leerlauf``, Issue #1885).
- ``anmeldedienste``: Knöpfe zur Anmeldung über einen Anmeldedienst (Single Sign-on) für das Ziel ``next`` auf der
  Anmeldeseite, je ``(Beschriftung, Adresse)`` (Issue #95).
- ``passwort_setzen_erlaubt``: Ein Konto ohne Passwort darf eines über „Passwort vergessen“ setzen (etwa, nachdem ein
  Mandant seinen Anmeldedienst abgeschaltet hat, Issue #95). Konten ohne Passwort bekommen sonst keinen Link.
- ``anmeldedienst``: Name des eingeschalteten Anmeldedienstes, über den sich das Konto anmelden muss; dann gilt kein
  Passwort (``forms.LoginForm``, Issue #95).
- ``fremdverwaltet``: Das Konto hat ein Anmeldedienst angelegt; es wird nie allein über seine Adresse in andere
  Bereiche übernommen (``adoption``, Issue #95).
- ``anmeldeereignis``: Ein Anmeldeereignis in den Protokollen des Moduls festhalten; ``True``, wenn es dort steht.
  Sonst schreibt ``apps.accounts.security_audit`` es ins Sicherheitsprotokoll der Plattform.

Eine Anbindung meldet nur, was das Modul betrifft; fehlt eine Prüfung, gilt sie als „nichts“.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any


@dataclass(frozen=True)
class Anbindung:
    """Prüfungen eines Fachmoduls zu Konten; ``name`` ist das Modul (z. B. ``session``)."""

    name: str
    zugang: Callable[[Any], bool] | None = None
    offene_einladung: Callable[[str, datetime], bool] | None = None
    #: ``(user, sitzung=None)`` → Gründe
    zweitfaktor_gruende: Callable[..., list[str]] | None = None
    #: ``user`` → Minuten je verwaltetem Mandanten
    leerlauf_minuten: Callable[[Any], list[int]] | None = None
    #: ``(ereignis, request, user, grund)`` → ``True``, wenn das Ereignis in den Protokollen des Moduls steht
    anmeldeereignis: Callable[[str, Any, Any, str], bool] | None = None
    #: ``next`` → ``[(Beschriftung, Adresse), …]``
    anmeldedienste: Callable[[str], list[tuple[str, str]]] | None = None
    passwort_setzen_erlaubt: Callable[[Any], bool] | None = None
    anmeldedienst: Callable[[Any], str] | None = None
    fremdverwaltet: Callable[[Any], bool] | None = None


#: Angemeldete Anbindungen je Modul, in der Reihenfolge der Anmeldung
_anbindungen: dict[str, Anbindung] = {}


def anmelden(anbindung: Anbindung) -> None:
    """Anbindung eines Fachmoduls anmelden; eine erneute Anmeldung desselben Moduls ersetzt die vorige."""
    _anbindungen[anbindung.name] = anbindung


def angemeldet() -> list[Anbindung]:
    """Alle angemeldeten Anbindungen."""
    return list(_anbindungen.values())


def hat_zugang(user: Any) -> bool:
    """Hat das Konto Zugang zu einem Fachmodul (auch einen deaktivierten)?"""
    return any(a.zugang(user) for a in _anbindungen.values() if a.zugang is not None)


def offene_einladung(email: str, jetzt: datetime) -> bool:
    """Wartet in einem Fachmodul eine gültige Einladung auf die Adresse?"""
    return any(a.offene_einladung(email, jetzt) for a in _anbindungen.values() if a.offene_einladung is not None)


def zweitfaktor_gruende(user: Any, sitzung: Any = None) -> list[str]:
    """Gründe aller Fachmodule, aus denen das Konto einen zweiten Faktor braucht (``sitzung``: siehe oben)."""
    gruende: list[str] = []
    for anbindung in _anbindungen.values():
        if anbindung.zweitfaktor_gruende is not None:
            gruende.extend(
                anbindung.zweitfaktor_gruende(user, sitzung=sitzung)
                if sitzung is not None
                else anbindung.zweitfaktor_gruende(user)
            )
    return gruende


def leerlauf_minuten(user: Any) -> list[int]:
    """Leerlauf-Grenzen aller Mandanten der Fachmodule, die das Konto verwaltet."""
    return [
        minuten
        for anbindung in _anbindungen.values()
        if anbindung.leerlauf_minuten is not None
        for minuten in anbindung.leerlauf_minuten(user)
    ]


def anmeldedienste(next_url: str) -> list[tuple[str, str]]:
    """Knöpfe aller Fachmodule zur Anmeldung über einen Anmeldedienst für das Ziel ``next_url``."""
    knoepfe: list[tuple[str, str]] = []
    for anbindung in _anbindungen.values():
        if anbindung.anmeldedienste is not None:
            knoepfe.extend(anbindung.anmeldedienste(next_url))
    return knoepfe


def anmeldedienst(user: Any) -> str:
    """Anmeldedienst, über den sich das Konto anmelden muss (leer: Anmeldung mit Passwort möglich)."""
    for anbindung in _anbindungen.values():
        name = anbindung.anmeldedienst(user) if anbindung.anmeldedienst is not None else ""
        if name:
            return name
    return ""


def fremdverwaltet(user: Any) -> bool:
    """Hat ein Anmeldedienst das Konto angelegt?"""
    return any(a.fremdverwaltet(user) for a in _anbindungen.values() if a.fremdverwaltet is not None)


def passwort_setzen_erlaubt(user: Any) -> bool:
    """Darf das Konto ohne Passwort eines über „Passwort vergessen“ setzen?"""
    return any(a.passwort_setzen_erlaubt(user) for a in _anbindungen.values() if a.passwort_setzen_erlaubt is not None)


def anmeldeereignis(event: str, request: Any, user: Any, reason: str) -> bool:
    """Ereignis in den Protokollen aller betroffenen Fachmodule festhalten; ``True``, wenn es mindestens eines tat."""
    erledigt = [
        anbindung.anmeldeereignis(event, request, user, reason)
        for anbindung in _anbindungen.values()
        if anbindung.anmeldeereignis is not None
    ]
    return any(erledigt)
