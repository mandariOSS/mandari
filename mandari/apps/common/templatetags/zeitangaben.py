# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Relative Zeitangaben auf Deutsch (#1789): „vor 4 Stunden“, „vor 1 Tag, 4 Stunden“, „in 2 Tagen“.

Ersatz für Djangos ``naturaltime``: Dessen deutsche Übersetzung (django.contrib.humanize, Django 6.1) liefert ab einem
Tag „1 Tage, 4 Stunden her“. Der Filter hängt deshalb an keiner Übersetzung und steht immer im Dativ, der nach „vor“
und „in“ verlangt ist.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from django import template
from django.utils.timezone import is_aware, localtime

register = template.Library()

MINUTE = 60
STUNDE = 60 * MINUTE
TAG = 24 * STUNDE
JAHR = 365 * TAG
#: Ein Zwölftel des Jahres, damit der Rest nach vollen Jahren nie „12 Monate“ ergibt
MONAT = JAHR // 12

#: Einheiten der Angaben ab einem Tag: Sekunden, Singular, Plural im Dativ
EINHEITEN: tuple[tuple[int, str, str], ...] = (
    (JAHR, "Jahr", "Jahren"),
    (MONAT, "Monat", "Monaten"),
    (7 * TAG, "Woche", "Wochen"),
    (TAG, "Tag", "Tagen"),
    (STUNDE, "Stunde", "Stunden"),
    (MINUTE, "Minute", "Minuten"),
)


def _anzahl(zahl: int, einzahl: str, mehrzahl: str) -> str:
    """„1 Tag“, „2 Tagen“ – mit geschütztem Leerzeichen, damit Zahl und Einheit nicht umbrechen."""
    return f"{zahl}\xa0{einzahl if zahl == 1 else mehrzahl}"


def _abstand(sekunden: int) -> str:
    """Abstand ab einer Minute: unter einem Tag in einer Einheit, ab einem Tag in höchstens zwei benachbarten."""
    if sekunden < STUNDE:
        return _anzahl(sekunden // MINUTE, "Minute", "Minuten")
    if sekunden < TAG:
        return _anzahl(sekunden // STUNDE, "Stunde", "Stunden")
    # Größte passende Einheit, dazu nur die nächstkleinere („vor 1 Woche, 3 Tagen“, nie „vor 1 Jahr, 5 Tagen“)
    index = next(i for i, (laenge, _, _) in enumerate(EINHEITEN) if sekunden >= laenge)
    laenge, einzahl, mehrzahl = EINHEITEN[index]
    zahl, rest = divmod(sekunden, laenge)
    teile = [_anzahl(zahl, einzahl, mehrzahl)]
    naechst_laenge, naechst_einzahl, naechst_mehrzahl = EINHEITEN[index + 1]
    if rest >= naechst_laenge:
        teile.append(_anzahl(rest // naechst_laenge, naechst_einzahl, naechst_mehrzahl))
    return ", ".join(teile)


def relativzeit_text(wert: datetime, jetzt: datetime | None = None) -> str:
    """Abstand von ``wert`` zu ``jetzt`` als „vor …“ oder „in …“; unter einer Minute „gerade eben“ bzw. „gleich“."""
    if jetzt is None:
        jetzt = datetime.now(UTC if is_aware(wert) else None)
    sekunden = int((jetzt - wert).total_seconds())
    if abs(sekunden) < MINUTE:
        return "gerade eben" if sekunden >= 0 else "gleich"
    if sekunden > 0:
        return f"vor {_abstand(sekunden)}"
    return f"in {_abstand(-sekunden)}"


@register.filter
def relativzeit(wert: object) -> object:
    """``{{ zeitpunkt|relativzeit }}``; reine Daten und leere Werte gibt der Filter unverändert zurück wie ``naturaltime``."""
    if not isinstance(wert, datetime):
        return wert if isinstance(wert, date) else (wert or "")
    return relativzeit_text(wert)


def zeitpunkt_kurz_text(wert: datetime, jetzt: datetime | None = None) -> str:
    """
    Zeitangabe für Listen: bis zu einem Tag relativ („vor 3 Stunden“), danach der Zeitpunkt („gestern, 14:20 Uhr“,
    „19.12., 14:20 Uhr“, aus einem anderen Jahr „19.12.2025“) – „vor 3 Tagen, 23 Stunden“ muss man erst umrechnen.
    """
    # Der Abstand zählt in UTC: Zwei Ortszeiten derselben Zone zieht Python nach der Uhr an der Wand ab, an den Tagen der
    # Zeitumstellung also eine Stunde falsch
    jetzt = (jetzt or datetime.now(UTC)).astimezone(UTC)
    wert = wert.astimezone(UTC)
    if jetzt - wert < timedelta(days=1):
        return relativzeit_text(wert, jetzt)
    jetzt, wert = localtime(jetzt), localtime(wert)
    if wert.date() == jetzt.date() - timedelta(days=1):
        return f"gestern, {wert:%H:%M} Uhr"
    if wert.year == jetzt.year:
        return f"{wert:%d.%m.}, {wert:%H:%M} Uhr"
    return f"{wert:%d.%m.%Y}"


@register.filter
def zeitpunkt_kurz(wert: datetime | None) -> str:
    """``{{ notification.created_at|zeitpunkt_kurz }}``; ohne Wert leer."""
    return zeitpunkt_kurz_text(wert) if wert else ""
