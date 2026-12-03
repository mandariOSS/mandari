# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Auswertung der Antwortentwürfe (Issue #1488, Schritt 6): Themen und offene Punkte je Monat, ohne Bezug zu Personen.

Nach jedem Antwortentwurf (``apps.work.ris.anfragen.entwerfen``) zählt ``erfassen`` in der Zeile der Organisation für
Monat und Art (Bürger- oder Presseanfrage): einen Entwurf mehr, ob er offene Punkte hatte, und die Schlagworte aus der
Zeile ``THEMEN:`` des Modells, bei offenen Punkten auch als „Thema mit offenen Punkten“. Gespeichert wird nie die
Anfrage, der Entwurf, die Anrede, die offenen Punkte als Sätze, wer den Entwurf erstellt hat oder wann genau
(``AnfrageStatistik``).

Schlagworte stammen aus dem Text des Modells und damit mittelbar aus der Anfrage. Gespeichert wird deshalb je
Schlagwort nur ein Wort aus Buchstaben (Bindestrich erlaubt), ohne Kontaktdaten und ohne Anrede; die Seite zeigt ein
Schlagwort erst, wenn es in mindestens ``MIN_ANZEIGE`` Entwürfen vorkommt. Zeilen älter als ``AUFBEWAHRUNG_MONATE``
löschen ``aufraeumen`` (bei jeder Erfassung und im Zeitplan ``befehl:anfragen_abholen``).

Die Erfassung darf einen Entwurf nie verhindern: Scheitert sie, steht das im Log, und der Entwurf kommt trotzdem.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Final

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

MAX_THEMEN: Final = 3
#: Ein Schlagwort erscheint auf der Seite erst ab so vielen Entwürfen
MIN_ANZEIGE: Final = 2
AUFBEWAHRUNG_MONATE: Final = 13

#: Zeile des Modells mit den Schlagworten (am Ende der Antwort, Groß- und Kleinschreibung gleich)
THEMEN_ZEILE: Final = re.compile(
    # Nur Leerzeichen und Tabulatoren, nie ein Zeilenumbruch: Sonst rutschte die erste Zeile einer Liste darunter hinein
    r"^[ \t]*(?:#{1,6}[ \t]*)?\**[ \t]*THEMEN[ \t]*\**[ \t]*:[ \t]*\**[ \t]*(.*?)[ \t]*\**[ \t]*$",
    re.MULTILINE | re.IGNORECASE,
)
#: Anrede mit Namen: „Herr Müller“, „Hr. Müller“, „Frau Dr. Schulz“, „Familie Meier“
_ANREDE: Final = re.compile(r"\b(?:Herrn?|Hr\.|Frau|Fr\.|Familie|Fam\.)\s*(?:Dr\.\s*|Prof\.\s*)?[A-ZÄÖÜ]", re.UNICODE)
#: Ein Schlagwort: ein Wort aus Buchstaben, Bindestrich erlaubt („Radverkehr“, „Kita-Plätze“); keine Namen mit
#: Vor- und Nachnamen, keine Ziffern, keine Satzzeichen
_SCHLAGWORT: Final = re.compile(r"^[A-Za-zÄÖÜäöüß][A-Za-zÄÖÜäöüß\-]{2,29}$")


def themen_lesen(antwort: str) -> tuple[str, list[str]]:
    """
    Zeile ``THEMEN:`` aus der Antwort des Modells lösen (die letzte, falls mehrere): (Antwort ohne die Zeile,
    Schlagworte wie geliefert). Folgen ihr Listenpunkte statt Kommas, gehören sie dazu.
    """
    treffer = list(THEMEN_ZEILE.finditer(antwort or ""))
    if not treffer:
        return antwort, []
    letzter = treffer[-1]
    teile = [letzter.group(1)]
    ende = letzter.end()
    for zeile in antwort[ende:].split("\n")[1:]:
        punkt = re.match(r"^\s*[-*•–]\s+(.*)$", zeile)
        if not punkt:
            break
        teile.append(punkt.group(1))
        ende += len(zeile) + 1
    ohne = re.sub(r"\n{3,}", "\n\n", antwort[: letzter.start()] + antwort[ende:]).strip()
    return ohne, [stueck.strip() for teil in teile for stueck in re.split(r"[,;]", teil) if stueck.strip()]


def _unbedenklich(text: str) -> bool:
    """Kein Hinweis auf eine Person: keine Kontaktdaten (Filter des Bürgerportals), keine Anrede mit Namen."""
    from insight_ai.services.chat_filters import PII_PATTERNS

    return not _ANREDE.search(text) and not any(muster.search(text) for muster, _art in PII_PATTERNS)


def themen_bereinigen(themen: list[str]) -> list[str]:
    """Höchstens drei Sachbegriffe aus je einem Wort, einheitlich geschrieben (erster Buchstabe groß); sonst nichts."""
    ergebnis: list[str] = []
    for thema in themen:
        wort = " ".join(thema.strip(" .-–").split())
        if not _SCHLAGWORT.match(wort) or not _unbedenklich(wort):
            continue
        wort = wort[0].upper() + wort[1:]
        if wort.lower() not in {vorhanden.lower() for vorhanden in ergebnis}:
            ergebnis.append(wort)
    return ergebnis[:MAX_THEMEN]


def _monat(now: datetime) -> date:
    lokal = timezone.localtime(now) if timezone.is_aware(now) else now
    return date(lokal.year, lokal.month, 1)


def _monat_davor(monat: date, anzahl: int) -> date:
    index = monat.year * 12 + monat.month - 1 - anzahl
    return date(index // 12, index % 12 + 1, 1)


def erfassen(organization: Any, art: str, themen: list[str], offen: bool, *, now: datetime | None = None) -> None:
    """Einen Entwurf (``offen``: mit offenen Punkten) in der Zeile des Monats zählen; scheitert nie nach außen."""
    try:
        _erfassen(organization, art, themen_bereinigen(themen), bool(offen), now or timezone.now())
    except Exception:
        logger.exception("Auswertung der Anfragen: Erfassung gescheitert")


def _zaehlen(bisher: dict[str, int], neu: list[str]) -> dict[str, int]:
    zaehler = Counter(bisher)
    zaehler.update(neu)
    return dict(zaehler)


def _erfassen(organization: Any, art: str, themen: list[str], offen: bool, now: datetime) -> None:
    from .models import AnfrageStatistik

    monat = _monat(now)
    with transaction.atomic():
        zeile, _neu = AnfrageStatistik.objects.select_for_update().get_or_create(
            organization=organization, monat=monat, art=art
        )
        zeile.organization = organization  # Schlüssel der Organisation ohne weitere Abfrage
        zeile.anzahl += 1
        zeile.zaehler_setzen("themen", _zaehlen(zeile.zaehler("themen"), themen))
        if offen:
            zeile.mit_offenen_punkten += 1
            zeile.zaehler_setzen("themen_offen", _zaehlen(zeile.zaehler("themen_offen"), themen))
        zeile.save()
    aufraeumen(now)


def aufraeumen(now: datetime | None = None) -> int:
    """Zeilen aller Organisationen löschen, die älter als ``AUFBEWAHRUNG_MONATE`` sind; liefert ihre Zahl."""
    from .models import AnfrageStatistik

    grenze = _monat_davor(_monat(now or timezone.now()), AUFBEWAHRUNG_MONATE - 1)
    geloescht, _arten = AnfrageStatistik.objects.filter(monat__lt=grenze).delete()
    return geloescht


# --- Lesen -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Monat:
    monat: date
    buerger: int
    presse: int
    mit_offenen_punkten: int

    @property
    def anzahl(self) -> int:
        return self.buerger + self.presse


@dataclass
class Uebersicht:
    """
    Auswertung der letzten zwölf Monate: Zahlen je Monat, häufigste Themen und Themen mit offenen Punkten (alle Monate
    oder nur ``gewaehlt``), jeweils nur Schlagworte ab ``MIN_ANZEIGE`` Entwürfen.
    """

    monate: list[Monat]
    themen: list[tuple[str, int]]
    themen_offen: list[tuple[str, int]]
    gewaehlt: date | None

    @property
    def anzahl(self) -> int:
        return sum(m.anzahl for m in self.monate)


def monat_aus(abfrage: Mapping[str, Any]) -> date | None:
    """Gewählter Monat aus ``?monat=JJJJ-MM``; alles andere gilt als „alle Monate“."""
    try:
        jahr, monat = (int(teil) for teil in str(abfrage.get("monat", "")).split("-", 1))
        return date(jahr, monat, 1)
    except (TypeError, ValueError):
        return None


def uebersicht(organization: Any, *, gewaehlt: date | None = None, now: datetime | None = None) -> Uebersicht:
    """Letzte zwölf Monate; ``gewaehlt``: Themen und offene Punkte nur dieses Monats, sonst Themen aller Monate."""
    from .models import AnfrageStatistik

    bis = _monat(now or timezone.now())
    ab = _monat_davor(bis, 11)
    zeilen = list(AnfrageStatistik.objects.filter(organization=organization, monat__gte=ab, monat__lte=bis))
    for zeile in zeilen:
        zeile.organization = organization  # Schlüssel der Organisation ohne weitere Abfrage
    monate: dict[date, dict[str, int]] = {}
    for zeile in zeilen:
        eintrag = monate.setdefault(zeile.monat, {"buerger": 0, "presse": 0, "offen": 0})
        eintrag["presse" if zeile.art == "presse" else "buerger"] += zeile.anzahl
        eintrag["offen"] += zeile.mit_offenen_punkten
    themen: Counter[str] = Counter()
    themen_offen: Counter[str] = Counter()
    for zeile in zeilen:
        if gewaehlt is None or zeile.monat == gewaehlt:
            themen.update(zeile.zaehler("themen"))
            themen_offen.update(zeile.zaehler("themen_offen"))

    def haeufig(zaehler: Counter[str]) -> list[tuple[str, int]]:
        return [(thema, zahl) for thema, zahl in zaehler.most_common(15) if zahl >= MIN_ANZEIGE]

    return Uebersicht(
        monate=[
            Monat(monat, werte["buerger"], werte["presse"], werte["offen"])
            for monat, werte in sorted(monate.items(), reverse=True)
        ],
        themen=haeufig(themen),
        themen_offen=haeufig(themen_offen),
        gewaehlt=gewaehlt,
    )
