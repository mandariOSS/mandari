# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Suche nach Bedeutung in den eigenen Inhalten (Issue #1698): Anschluss an eine Einbettung aus dem eigenen Betrieb.

Die Vektoren selbst (Modell, Dienst, Abschnitte) baut Issue #1694 (``docs/adr/20261203-vektorsuche.md``); diese
Suche nutzt dieselbe Einbettung und baut keine zweite. Angeschlossen wird sie über die Einstellung
``WORK_SUCHE_EINBETTUNG``: der Pfad einer Funktion ohne Argumente, die ein Objekt nach ``Einbettung`` liefert (oder
``None``, wenn keine eingerichtet ist). Standard ist ``lokale_einbettung``: der Dienst im eigenen Betrieb aus #1694
(``insight_search.vektor.einbettung.lokaler_dienst``, ``VEKTOR_LOKAL_URL``) mit dessen Zerlegung in Abschnitte; ohne
ihn oder mit ``aus`` bleibt die Bedeutung bei den kommunalen Synonymen.

Die Suchanfrage wird nie zwischengespeichert (anders als im Bürgerportal, das Anfragevektoren in Valkey hält): Was
eine Fraktion sucht, ist selbst Inhalt. Scheitert der Dienst, fragt der Prozess ``PAUSE`` Sekunden lang nicht erneut
und sucht nur nach Wörtern.

**Nichts Nichtöffentliches an Dritte.** Inhalte der Organisation und die Suchanfrage selbst gehen nur an eine
Einbettung, die ``lokal`` meldet (Modell im eigenen Betrieb). Eine andere wird nicht benutzt.

Vektoren sind kein harmloser Fingerabdruck: Aus Einbettungen lässt sich Text teilweise zurückgewinnen. Sie liegen
deshalb wie der Text nur verschlüsselt im Index (ADR, Abschnitt Sicherheit).
"""

from __future__ import annotations

import importlib
import logging
import time
from collections.abc import Sequence
from functools import cache
from typing import Any, Final, Protocol, runtime_checkable

from django.conf import settings
from django.utils.module_loading import import_string

from . import kern

logger = logging.getLogger(__name__)

#: Nach einem Fehler des Dienstes so lange (Sekunden) keine Anfrage: Jede Suche wartete sonst auf die Zeitgrenze
PAUSE: Final = 60.0
#: Zeitgrenze für die Einbettung einer Suchanfrage (in der Anfrage der Seite)
ANFRAGE_TIMEOUT: Final = 1.5
_pause_bis = 0.0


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


class _Lokal:
    """Einbettung über den Dienst im eigenen Betrieb aus #1694 (``lokaler_dienst``) und dessen Abschnitte."""

    lokal = True

    def __init__(self, dienst: Any, zerlege: Any, schwelle: float) -> None:
        self._dienst = dienst
        self._zerlege = zerlege
        self.modell = str(dienst.modell)
        self.schwelle = schwelle

    def abschnitte(self, text: str) -> list[tuple[int, int, str]]:
        teile = [(a.anfang, a.ende, a.text) for a in self._zerlege(text)]
        return teile or ([(0, len(text), text)] if text.strip() else [])

    def einbetten(self, texte: Sequence[str], *, abfrage: bool = False) -> list[list[float]]:
        if abfrage:
            return list(self._dienst.einbetten(list(texte), timeout=ANFRAGE_TIMEOUT))
        return list(self._dienst.einbetten(list(texte)))


def lokale_einbettung() -> Einbettung | None:
    """Standard für ``WORK_SUCHE_EINBETTUNG``: der lokale Dienst aus #1694, sonst ``None``."""
    try:
        einbettung_ = importlib.import_module("insight_search.vektor.einbettung")
        abschnitte_ = importlib.import_module("insight_search.vektor.abschnitte")
    except ImportError:
        return None
    dienst = einbettung_.lokaler_dienst()
    if dienst is None:
        return None
    return _Lokal(dienst, abschnitte_.zerlege, float(getattr(settings, "WORK_SUCHE_SCHWELLE", 0.5)))


@cache
def einbettung() -> Einbettung | None:
    """Die eingerichtete Einbettung oder ``None`` (keine eingerichtet, nicht lokal oder fehlerhaft)."""
    pfad = str(getattr(settings, "WORK_SUCHE_EINBETTUNG", "") or "").strip()
    if not pfad or pfad.lower() == "aus":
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
    global _pause_bis
    e = einbettung()
    if e is None or not text.strip() or time.monotonic() < _pause_bis:
        return None, "", 0.0
    try:
        return list(e.einbetten([text], abfrage=True)[0]), e.modell, float(e.schwelle)
    except Exception:  # noqa: BLE001 – die Suche nach Wörtern trägt allein weiter
        _pause_bis = time.monotonic() + PAUSE
        logger.warning("Einbettung der Suchanfrage gescheitert; %s s nur Wörter", int(PAUSE))
        return None, "", 0.0
