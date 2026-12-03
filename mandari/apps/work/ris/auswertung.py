# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Auswertung der Antwortentwürfe (Issue #1488, Schritt 6): Themen und offene Punkte je Monat, ohne Bezug zu Personen.

Nach jedem Antwortentwurf (``apps.work.ris.anfragen.entwerfen``) zählt ``erfassen`` in der Zeile der Organisation für
Monat und Art (Bürger- oder Presseanfrage): einen Entwurf mehr, ob er offene Punkte hatte, und die Schlagworte aus der
Zeile ``THEMEN:`` des Modells, bei offenen Punkten auch als „Thema mit offenen Punkten“. Gespeichert wird nie die
Anfrage, der Entwurf, die Anrede, die offenen Punkte als Sätze, wer den Entwurf erstellt hat oder wann genau
(``AnfrageStatistik``).

Schlagworte stammen aus dem Text des Modells und damit mittelbar aus der Anfrage. Gespeichert wird deshalb nur, was im
festen ``THEMEN_KATALOG`` steht; ein Name, eine Straße oder ein Ort aus der Anfrage fällt immer weg. Die Seite zeigt
ein Schlagwort erst, wenn es in mindestens ``MIN_ANZEIGE`` Entwürfen vorkommt. Zeilen älter als
``AUFBEWAHRUNG_MONATE`` löscht ``aufraeumen`` bei jeder Erfassung und im Zeitplan ``befehl:anfragen_abholen``.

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
#: Feste Themen: Das Modell wählt aus dieser Liste, alles andere fällt weg. So kann kein Name, keine Straße und kein
#: Ort aus einer Anfrage als Schlagwort gespeichert werden, und gleiche Themen heißen in jedem Entwurf gleich.
THEMEN_KATALOG: Final = (
    "Abfall",
    "Bauen",
    "Beteiligung",
    "Digitalisierung",
    "Energie",
    "Feuerwehr",
    "Friedhöfe",
    "Gesundheit",
    "Grünflächen",
    "Haushalt",
    "Integration",
    "Jugend",
    "Kinderbetreuung",
    "Klimaschutz",
    "Kultur",
    "Lärm",
    "Nahverkehr",
    "Ordnung",
    "Parken",
    "Radverkehr",
    "Schule",
    "Senioren",
    "Soziales",
    "Sport",
    "Stadtentwicklung",
    "Steuern",
    "Straßen",
    "Tierschutz",
    "Tourismus",
    "Umwelt",
    "Verkehr",
    "Verwaltung",
    "Wasser",
    "Wirtschaft",
    "Wohnen",
)
_KATALOG: Final = {thema.casefold(): thema for thema in THEMEN_KATALOG}
_LISTENPUNKT: Final = re.compile(r"^\s*[-*•–]\s+(.*)$")


def _katalog(text: str) -> str | None:
    return _KATALOG.get(" ".join(text.strip(" .-–*").split()).casefold())


def _stuecke(text: str) -> list[str]:
    return [stueck.strip() for stueck in re.split(r"[,;]", text) if stueck.strip()]


def themen_lesen(antwort: str) -> tuple[str, list[str]]:
    """
    Zeile ``THEMEN:`` aus der Antwort des Modells lösen (die letzte, falls mehrere): (Antwort ohne die Zeile,
    Schlagworte wie geliefert). Folgen ihr Listenpunkte statt Kommas, gehören sie dazu; steht nach „THEMEN:“ nichts,
    gehört die nächste Zeile dazu, wenn sie nur Themen aus dem Katalog nennt.
    """
    treffer = list(THEMEN_ZEILE.finditer(antwort or ""))
    if not treffer:
        return antwort, []
    letzter = treffer[-1]
    teile = [letzter.group(1)]
    ende = letzter.end()
    zeilen = antwort[ende:].split("\n")[1:]
    if not letzter.group(1).strip():
        # „THEMEN:“ allein, die Themen darunter (wie bei „OFFEN:“): Leerzeilen davor zählen mit, wenn sie folgt
        leer = 0
        while leer < len(zeilen) and not zeilen[leer].strip():
            leer += 1
        if leer < len(zeilen) and not _LISTENPUNKT.match(zeilen[leer]):
            stuecke = _stuecke(zeilen[leer])
            if stuecke and all(_katalog(stueck) for stueck in stuecke):
                teile.append(zeilen[leer])
                ende += sum(len(zeile) + 1 for zeile in zeilen[: leer + 1])
                zeilen = zeilen[leer + 1 :]
    for zeile in zeilen:
        punkt = _LISTENPUNKT.match(zeile)
        if not punkt:
            break
        teile.append(punkt.group(1))
        ende += len(zeile) + 1
    ohne = re.sub(r"\n{3,}", "\n\n", antwort[: letzter.start()] + antwort[ende:]).strip()
    return ohne, [stueck for teil in teile for stueck in _stuecke(teil)]


def themen_bereinigen(themen: list[str]) -> list[str]:
    """Höchstens drei Themen aus ``THEMEN_KATALOG``, so geschrieben wie dort; alles andere fällt weg."""
    ergebnis: list[str] = []
    for thema in themen:
        treffer = _katalog(thema)
        if treffer and treffer not in ergebnis:
            ergebnis.append(treffer)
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
    except (TypeError, ValueError, OverflowError):
        return None


def _zaehler_lesbar(zeile: Any, feld: str) -> dict[str, int]:
    """Zähler einer Zeile für die Seite; lässt sie sich nicht entschlüsseln, fehlen nur ihre Schlagworte."""
    from apps.common.encryption import DecryptionError

    try:
        zaehler: dict[str, int] = zeile.zaehler(feld)
    except DecryptionError:
        logger.warning("Auswertung der Anfragen: Schlagworte einer Zeile nicht lesbar (%s)", zeile.pk)
        return {}
    return zaehler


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
            themen.update(_zaehler_lesbar(zeile, "themen"))
            themen_offen.update(_zaehler_lesbar(zeile, "themen_offen"))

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
