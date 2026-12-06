# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rückfall auf ein älteres Image (``manage.py rueckfall_pruefen``, Issue #582): Daten, die ältere Stände falsch lesen.

Migrationen sind abwärtskompatibel, ein Rückfall auf ein älteres Image ist deshalb meist unbedenklich. Manche Daten liest
ein älteres Image aber falsch, und zwar gefährlich: Eine persönliche Freigabe (``OrganizationShare.person``, Migration
``work.0120``) wäre dort eine Freigabe an die ganze Organisation. Eine App meldet solche Daten in ``<app>/rueckfall.py``
mit ``@sperre`` an: die Migration, ab der ein Image sie richtig liest, und eine Zählung.

``rueckfall_pruefen`` läuft mit dem laufenden (neueren) Image und nennt je Sperre mit Daten eine Zeile
``BRAUCHT <app> <migration>``. ``deploy/scripts/deploy.sh`` und ``update.sh`` fallen nur auf ein Image zurück, das alle
genannten Migrationen kennt (``showmigrations`` mit dem Ziel-Image); sonst bleibt der neue Stand (DEPLOYMENT.md,
Abschnitt Rollback). Die Ausgabe nennt nur Anzahlen, nie Personen oder Inhalte.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from django.utils.module_loading import autodiscover_modules

#: Exit-Code von ``rueckfall_pruefen``, wenn Daten einen Rückfall nur auf Images mit bestimmten Migrationen zulassen
GESPERRT: Final = 3

Zaehlung = Callable[[], int]


@dataclass(frozen=True)
class Sperre:
    """Daten (``zaehlen``), die erst Images mit ``app``.``migration`` richtig lesen; ``beschreibung`` ohne Personendaten."""

    app: str
    migration: str
    beschreibung: str
    zaehlen: Zaehlung


_REGISTER: dict[tuple[str, str, str], Sperre] = {}


def sperre(app: str, migration: str, beschreibung: str) -> Callable[[Zaehlung], Zaehlung]:
    """Dekorator: meldet die Zählung als Sperre für Images ohne ``app``.``migration`` an."""

    def registrieren(zaehlen: Zaehlung) -> Zaehlung:
        schluessel = (app, migration, f"{zaehlen.__module__}.{zaehlen.__qualname__}")
        _REGISTER[schluessel] = Sperre(app, migration, beschreibung, zaehlen)
        return zaehlen

    return registrieren


def registrierte() -> list[Sperre]:
    """Alle Sperren nach App und Migration; lädt ``rueckfall`` jeder App (wie ``doctor``)."""
    autodiscover_modules("rueckfall")
    return sorted(_REGISTER.values(), key=lambda s: (s.app, s.migration, s.beschreibung))


def mit_daten() -> list[tuple[Sperre, int]]:
    """Die Sperren, zu denen es gerade Daten gibt, mit ihrer Anzahl."""
    ergebnis = []
    for eintrag in registrierte():
        anzahl = eintrag.zaehlen()
        if anzahl:
            ergebnis.append((eintrag, anzahl))
    return ergebnis
