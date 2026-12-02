# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Auswertung der Antwortentwürfe (Issue #1488, Schritt 6): Themen und offene Punkte je Monat, ohne Bezug zu Personen.

Nach jedem Antwortentwurf (``apps.work.ris.anfragen.entwerfen``) zählt ``erfassen`` in der Zeile der Organisation für
Monat und Art (Bürger- oder Presseanfrage): einen Entwurf mehr, die Schlagworte aus der Zeile ``THEMEN:`` des Modells
und die offenen Punkte. Gespeichert wird nie die Anfrage, der Entwurf, die Anrede, wer den Entwurf erstellt hat oder
wann genau (``AnfrageStatistik``).

Schlagworte und offene Punkte stammen aus dem Text des Modells und damit mittelbar aus der Anfrage. Vor dem
Speichern fallen deshalb weg: alles, was die Filter des Bürgerportals als Kontaktdaten erkennen, Hausnummern
(``ortsschutz``), Anreden mit Namen („Herr Müller“) und Schlagworte, die keine kurzen Sachbegriffe sind. Zeilen älter
als ``AUFBEWAHRUNG_MONATE`` löscht die nächste Erfassung.

Die Erfassung darf einen Entwurf nie verhindern: Scheitert sie, steht das im Log, und der Entwurf kommt trotzdem.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Final

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

MAX_THEMEN: Final = 3
MAX_THEMA_ZEICHEN: Final = 40
MAX_OFFEN_JE_MONAT: Final = 100
MAX_OFFEN_ZEICHEN: Final = 200
AUFBEWAHRUNG_MONATE: Final = 13

#: Zeile des Modells mit den Schlagworten (am Ende der Antwort)
THEMEN_ZEILE: Final = re.compile(r"^\s*(?:#{1,6}\s*)?\**\s*THEMEN\s*\**\s*:\s*\**\s*(.*?)\s*\**\s*$", re.MULTILINE)
#: Anrede mit Namen: „Herr Müller“, „Frau Dr. Schulz“, „Familie Meier“
_ANREDE: Final = re.compile(r"\b(?:Herrn?|Frau|Familie|Fam\.)\s+(?:Dr\.\s*|Prof\.\s*)?[A-ZÄÖÜ]", re.UNICODE)
#: Ein Schlagwort: Buchstaben, Bindestrich, Leerzeichen; keine Ziffern, keine Satzzeichen
_SCHLAGWORT: Final = re.compile(r"^[A-Za-zÄÖÜäöüß][A-Za-zÄÖÜäöüß\- ]{1,39}$")


def themen_lesen(antwort: str) -> tuple[str, list[str]]:
    """Zeile ``THEMEN:`` aus der Antwort des Modells lösen: (Antwort ohne die Zeile, Schlagworte wie geliefert)."""
    treffer = THEMEN_ZEILE.search(antwort or "")
    if treffer is None:
        return antwort, []
    ohne = (antwort[: treffer.start()] + antwort[treffer.end() :]).strip()
    return ohne, [teil.strip() for teil in re.split(r"[,;]", treffer.group(1)) if teil.strip()]


def _unbedenklich(text: str) -> bool:
    """Kein Hinweis auf eine Person: keine Kontaktdaten (Filter des Bürgerportals), keine Anrede mit Namen."""
    from insight_ai.services.chat_filters import PII_PATTERNS

    return not _ANREDE.search(text) and not any(muster.search(text) for muster, _art in PII_PATTERNS)


def themen_bereinigen(themen: list[str]) -> list[str]:
    """Höchstens drei kurze Sachbegriffe, einheitlich geschrieben (erster Buchstabe groß); alles andere fällt weg."""
    ergebnis: list[str] = []
    for thema in themen:
        wort = " ".join(thema.strip(" .-–").split())
        if not _SCHLAGWORT.match(wort) or not _unbedenklich(wort):
            continue
        wort = wort[0].upper() + wort[1:]
        if wort.lower() not in {vorhanden.lower() for vorhanden in ergebnis}:
            ergebnis.append(wort)
    return ergebnis[:MAX_THEMEN]


def offen_bereinigen(punkte: list[str]) -> list[str]:
    """Offene Punkte ohne Hausnummern und ohne Sätze mit Hinweis auf eine Person, gekürzt."""
    from insight_core.services.ortsschutz import hausnummern_auslassen

    ergebnis = []
    for punkt in punkte:
        satz = " ".join(hausnummern_auslassen(str(punkt)).split())[:MAX_OFFEN_ZEICHEN]
        if satz and _unbedenklich(satz):
            ergebnis.append(satz)
    return ergebnis


def _monat(now: datetime) -> date:
    lokal = timezone.localtime(now) if timezone.is_aware(now) else now
    return date(lokal.year, lokal.month, 1)


def _monat_davor(monat: date, anzahl: int) -> date:
    index = monat.year * 12 + monat.month - 1 - anzahl
    return date(index // 12, index % 12 + 1, 1)


def erfassen(organization: Any, art: str, themen: list[str], offen: list[str], *, now: datetime | None = None) -> None:
    """Einen Entwurf in der Zeile des Monats zählen; scheitert nie nach außen."""
    try:
        _erfassen(organization, art, themen_bereinigen(themen), offen_bereinigen(offen), now or timezone.now())
    except Exception:
        logger.exception("Auswertung der Anfragen: Erfassung gescheitert")


def _erfassen(organization: Any, art: str, themen: list[str], offen: list[str], now: datetime) -> None:
    from .models import AnfrageStatistik

    monat = _monat(now)
    with transaction.atomic():
        zeile, _neu = AnfrageStatistik.objects.select_for_update().get_or_create(
            organization=organization, monat=monat, art=art
        )
        zeile.anzahl += 1
        if offen:
            zeile.mit_offenen_punkten += 1
        zaehler = Counter({str(k): int(v) for k, v in (zeile.themen or {}).items()})
        zaehler.update(themen)
        zeile.themen = dict(zaehler)
        zeile.offene_punkte = [*(zeile.offene_punkte or []), *offen][-MAX_OFFEN_JE_MONAT:]
        zeile.save()
    AnfrageStatistik.objects.filter(
        organization=organization, monat__lt=_monat_davor(monat, AUFBEWAHRUNG_MONATE - 1)
    ).delete()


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
    """Auswertung der letzten zwölf Monate: Zahlen je Monat, häufigste Themen, offene Punkte des gewählten Monats."""

    monate: list[Monat]
    themen: list[tuple[str, int]]
    offene_punkte: list[str]
    gewaehlt: date | None

    @property
    def anzahl(self) -> int:
        return sum(m.anzahl for m in self.monate)


def uebersicht(organization: Any, *, gewaehlt: date | None = None, now: datetime | None = None) -> Uebersicht:
    """Letzte zwölf Monate; ``gewaehlt``: Themen und offene Punkte nur dieses Monats, sonst Themen aller Monate."""
    from .models import AnfrageStatistik

    bis = _monat(now or timezone.now())
    ab = _monat_davor(bis, 11)
    zeilen = list(AnfrageStatistik.objects.filter(organization=organization, monat__gte=ab, monat__lte=bis))
    monate: dict[date, dict[str, int]] = {}
    for zeile in zeilen:
        eintrag = monate.setdefault(zeile.monat, {"buerger": 0, "presse": 0, "offen": 0})
        eintrag["presse" if zeile.art == "presse" else "buerger"] += zeile.anzahl
        eintrag["offen"] += zeile.mit_offenen_punkten
    themen: Counter[str] = Counter()
    offene_punkte: list[str] = []
    for zeile in zeilen:
        if gewaehlt is None or zeile.monat == gewaehlt:
            themen.update({str(k): int(v) for k, v in (zeile.themen or {}).items()})
        if zeile.monat == (gewaehlt or bis):
            offene_punkte.extend(zeile.offene_punkte or [])
    return Uebersicht(
        monate=[
            Monat(monat, werte["buerger"], werte["presse"], werte["offen"])
            for monat, werte in sorted(monate.items(), reverse=True)
        ],
        themen=themen.most_common(15),
        offene_punkte=offene_punkte[-30:][::-1],
        gewaehlt=gewaehlt,
    )
