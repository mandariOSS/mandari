# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Suche nach Bedeutung in den eigenen Inhalten (Issue #1698): Anschluss an eine Einbettung aus dem eigenen Betrieb.

Die Vektoren selbst (Modell, Dienst, Abschnitte) baut Issue #1694 (``docs/adr/20261203-vektorsuche.md``); diese
Suche nutzt dieselbe Einbettung und baut keine zweite. Angeschlossen wird sie über die Einstellung
``WORK_SUCHE_EINBETTUNG``: der Pfad einer Funktion ohne Argumente, die ein Objekt nach ``Einbettung`` liefert (oder
``None``, wenn keine eingerichtet ist). Leer (Standard) heißt: Bedeutung nur über die kommunalen Synonyme.

**Nichts Nichtöffentliches an Dritte.** Inhalte der Organisation und die Suchanfrage selbst gehen nur an eine
Einbettung, die ``lokal`` meldet (Modell im eigenen Betrieb). Eine andere wird nicht benutzt.

Vektoren sind kein harmloser Fingerabdruck: Aus Einbettungen lässt sich Text teilweise zurückgewinnen. Sie liegen
deshalb wie der Text nur verschlüsselt im Index (ADR, Abschnitt Sicherheit).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from functools import cache
from typing import Protocol, runtime_checkable

from django.conf import settings
from django.utils.module_loading import import_string

from . import kern

logger = logging.getLogger(__name__)


@runtime_checkable
class Einbettung(Protocol):
    """Was diese Suche von einer Einbettung braucht."""

    #: Name und Fassung des Modells; ein Wechsel macht gespeicherte Vektoren unbrauchbar (Neuaufbau)
    modell: str
    #: True nur, wenn das Modell im eigenen Betrieb läuft
    lokal: bool
    #: Mindest-Kosinus für einen Treffer nach Bedeutung (modellabhängig)
    schwelle: float

    def abschnitte(self, text: str) -> list[tuple[int, int, str]]:
        """Text in Abschnitte für die Einbettung: (Anfang, Ende, Text), wie die Vektorsuche des RIS."""
        ...

    def einbetten(self, texte: Sequence[str], *, abfrage: bool = False) -> list[list[float]]:
        """Vektoren zu Texten; ``abfrage=True`` für die Suchanfrage (manche Modelle unterscheiden)."""
        ...


@cache
def einbettung() -> Einbettung | None:
    """Die eingerichtete Einbettung oder ``None`` (keine eingerichtet, nicht lokal oder fehlerhaft)."""
    pfad = str(getattr(settings, "WORK_SUCHE_EINBETTUNG", "") or "").strip()
    if not pfad:
        return None
    try:
        objekt = import_string(pfad)()
    except Exception:  # noqa: BLE001 – ohne Einbettung bleibt die Suche nach Wörtern
        logger.exception("WORK_SUCHE_EINBETTUNG %s nicht ladbar; Suche ohne Vektoren", pfad)
        return None
    if objekt is None:
        return None
    if not isinstance(objekt, Einbettung) or not getattr(objekt, "lokal", False):
        logger.error("WORK_SUCHE_EINBETTUNG %s ist nicht lokal oder unvollständig; Suche ohne Vektoren", pfad)
        return None
    return objekt


def vektoren(text: str, titel: str = "") -> tuple[tuple[kern.Vektor, ...], str]:
    """Vektoren der Abschnitte eines Textes (mit Titel als Kopf) und der Modellname; ohne Einbettung leer."""
    e = einbettung()
    if e is None or not (text or titel).strip():
        return (), ""
    abschnitte = e.abschnitte(text) or [(0, 0, "")]
    kopf = titel.strip()
    texte = [f"{kopf}\n{stueck}".strip() for _a, _e, stueck in abschnitte]
    werte = e.einbetten(texte)
    return (
        tuple(kern.quantisieren(w, anfang, ende) for w, (anfang, ende, _t) in zip(werte, abschnitte, strict=True)),
        e.modell,
    )


def abfragevektor(text: str) -> tuple[list[float] | None, str, float]:
    """Vektor der Suchanfrage, Modellname und Schwelle; ``None``, wenn keine Einbettung da ist oder sie scheitert."""
    e = einbettung()
    if e is None or not text.strip():
        return None, "", 0.0
    try:
        return list(e.einbetten([text], abfrage=True)[0]), e.modell, float(e.schwelle)
    except Exception:  # noqa: BLE001 – die Suche nach Wörtern trägt allein weiter
        logger.warning("Einbettung der Suchanfrage gescheitert; nur Wörter", exc_info=True)
        return None, "", 0.0
