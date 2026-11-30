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
  (``apps.accounts.two_factor_policy``).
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
    zweitfaktor_gruende: Callable[[Any], list[str]] | None = None
    #: ``(ereignis, request, user, grund)`` → ``True``, wenn das Ereignis in den Protokollen des Moduls steht
    anmeldeereignis: Callable[[str, Any, Any, str], bool] | None = None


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


def zweitfaktor_gruende(user: Any) -> list[str]:
    """Gründe aller Fachmodule, aus denen das Konto einen zweiten Faktor braucht."""
    gruende: list[str] = []
    for anbindung in _anbindungen.values():
        if anbindung.zweitfaktor_gruende is not None:
            gruende.extend(anbindung.zweitfaktor_gruende(user))
    return gruende


def anmeldeereignis(event: str, request: Any, user: Any, reason: str) -> bool:
    """Ereignis in den Protokollen aller betroffenen Fachmodule festhalten; ``True``, wenn es mindestens eines tat."""
    erledigt = [
        anbindung.anmeldeereignis(event, request, user, reason)
        for anbindung in _anbindungen.values()
        if anbindung.anmeldeereignis is not None
    ]
    return any(erledigt)
