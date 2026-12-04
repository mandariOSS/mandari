# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Relative Zeitangaben auf Deutsch (#1789): „vor 4 Stunden“, „vor 1 Tag, 4 Stunden“, „in 2 Tagen“.

Ersatz für Djangos ``naturaltime``: Dessen deutsche Übersetzung (django.contrib.humanize, Django 6.1) liefert ab einem
Tag „1 Tage, 4 Stunden her“. Der Filter hängt deshalb an keiner Übersetzung und steht immer im Dativ, der nach „vor“
und „in“ verlangt ist.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from django import template
from django.utils.timezone import is_aware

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
