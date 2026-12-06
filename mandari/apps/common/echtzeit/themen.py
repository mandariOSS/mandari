# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Themen der Echtzeit-Hinweise (Issue #1821): was eine Seite abonnieren darf und welche Gruppe der Kanalschicht dazu gehört.

Ein Thema ist ``<art>.<kennung>``, etwa ``fraktionssitzung.<uuid>``. Die Art meldet ihr Fachmodul beim Start an, mit einer
Prüfung, welche Kennungen ein Konto abonnieren darf (``registrieren``). Die Plattform kennt die Fachmodule nicht.

Persönliche Themen heißen ``ich.<bereich>`` (``ich.benachrichtigungen``). Die Seite nennt nie eine Kennung: Die Gruppe
bildet der Server aus dem angemeldeten Konto (``echtzeit.ich.<bereich>.<konto>``). Bereiche meldet das Fachmodul mit
``ich_bereich`` an.

Über ein Thema geht nie Inhalt, nur der Hinweis „geändert“. Die Prüfung schützt trotzdem: Wer eine Sitzung nicht sehen
darf, erfährt auch nicht, wann sich dort etwas ändert.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Final

logger = logging.getLogger(__name__)

#: Präfix aller Gruppen der Kanalschicht (Gruppennamen: Buchstaben, Ziffern, ``-_.``, unter 100 Zeichen)
GRUPPE: Final = "echtzeit"
#: Art der persönlichen Themen
ICH: Final = "ich"
#: Höchstzahl der Themen je Verbindung (eine Seite braucht wenige; schützt vor Riesenlisten)
MAX_THEMEN: Final = 64

_NAME = r"[a-z][a-z_]{1,30}"
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_THEMA = re.compile(rf"^({_NAME})\.({_UUID}|{_NAME})$")
_NAME_RE = re.compile(rf"^{_NAME}$")

#: Prüfung einer Art: bekommt das Konto und die angefragten Kennungen, liefert die erlaubten. Läuft synchron (Datenbank)
#: und einmal je Art und Abo, nicht je Kennung: Eine Abfrage für alle Kennungen.
Pruefung = Callable[[Any, list[uuid.UUID]], Iterable[uuid.UUID]]


@dataclass(frozen=True)
class Art:
    name: str
    pruefen: Pruefung


_arten: dict[str, Art] = {}
_ich_bereiche: set[str] = set()


def registrieren(name: str, pruefen: Pruefung) -> Art:
    """Art ``name`` anmelden (aus ``AppConfig.ready``). Ein zweites Anmelden ersetzt die Prüfung (Neuladen in Tests)."""
    if not _NAME_RE.match(name) or name == ICH:
        raise ValueError(f"Ungültiger Name einer Echtzeit-Art: {name!r}")
    art = Art(name=name, pruefen=pruefen)
    _arten[name] = art
    return art


def ich_bereich(name: str) -> str:
    """Persönlichen Bereich ``ich.<name>`` anmelden; gibt das Thema zurück."""
    if not _NAME_RE.match(name):
        raise ValueError(f"Ungültiger Name eines persönlichen Bereichs: {name!r}")
    _ich_bereiche.add(name)
    return f"{ICH}.{name}"


def thema(art: str, kennung: Any) -> str:
    """Thema ``<art>.<uuid>`` für Vorlagen und Quellen (``kennung`` als UUID oder Text)."""
    return f"{art}.{uuid.UUID(str(kennung))}"


def zerlegen(text: Any) -> tuple[str, str] | None:
    """``(art, schlüssel)`` eines gültig geschriebenen Themas, sonst ``None`` (die Art muss nicht angemeldet sein)."""
    if not isinstance(text, str) or len(text) > 80:
        return None
    treffer = _THEMA.match(text)
    if treffer is None:
        return None
    art, schluessel = treffer.group(1), treffer.group(2)
    # Persönliche Themen tragen einen Bereich, alle anderen eine UUID (nur sie enthält „-“)
    mit_uuid = "-" in schluessel
    if (art == ICH) == mit_uuid:
        return None
    return art, schluessel


def gruppe(text: str, konto_id: Any = None) -> str:
    """Gruppe der Kanalschicht zu einem gültigen Thema; persönliche Themen brauchen das Konto."""
    teile = zerlegen(text)
    if teile is None:
        raise ValueError(f"Ungültiges Thema: {text!r}")
    art, schluessel = teile
    if art == ICH:
        if konto_id is None:
            raise ValueError("Persönliche Themen brauchen das Konto")
        return f"{GRUPPE}.{ICH}.{schluessel}.{uuid.UUID(str(konto_id))}"
    return f"{GRUPPE}.{art}.{schluessel}"


def erlaubte(konto: Any, themen: Iterable[Any]) -> set[str]:
    """
    Die Themen, die ``konto`` abonnieren darf (synchron, liest die Datenbank).

    Unbekannte Arten und ungültig geschriebene Themen fallen weg, ebenso alles für Konten ohne Anmeldung oder inaktive
    Konten. Scheitert die Prüfung einer Art, fallen nur ihre Themen weg.
    """
    if konto is None or not getattr(konto, "is_authenticated", False) or not getattr(konto, "is_active", False):
        return set()
    erlaubt: set[str] = set()
    je_art: dict[str, dict[uuid.UUID, str]] = defaultdict(dict)
    for text in themen:
        teile = zerlegen(text)
        if teile is None:
            continue
        art, schluessel = teile
        if art == ICH:
            if schluessel in _ich_bereiche:
                erlaubt.add(text)
        elif art in _arten:
            je_art[art][uuid.UUID(schluessel)] = text
    for art, kennungen in je_art.items():
        try:
            freigegeben = set(_arten[art].pruefen(konto, list(kennungen)))
        except Exception:
            # Nie eine Verbindung an einer Prüfung scheitern lassen: Dann bekommt die Seite eben keine Hinweise dazu
            logger.warning("Echtzeit: Prüfung der Art %s gescheitert", art, exc_info=True)
            continue
        erlaubt |= {text for kennung, text in kennungen.items() if kennung in freigegeben}
    return erlaubt


def angemeldet() -> tuple[set[str], set[str]]:
    """Angemeldete Arten und persönliche Bereiche (für Tests und die Doku)."""
    return set(_arten), set(_ich_bereiche)
